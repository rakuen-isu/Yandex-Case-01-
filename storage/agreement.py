
import argparse
import json
import sqlite3

from collections import Counter
from contextlib import closing
from pathlib import Path


def calculate_agreement(a, b, labels):
    if set(a) != set(b):
        raise ValueError("Наборы оценённых объектов различаются")

    if not a:
        raise ValueError("Нет оценок для сравнения")

    n = len(a)

    matrix = {
        x: {y: 0 for y in labels}
        for x in labels
    }

    for key in a:
        x, y = a[key], b[key]

        if x not in labels or y not in labels:
            raise ValueError(f"Недопустимые оценки: {x}, {y}")

        matrix[x][y] += 1

    matches = sum(a[key] == b[key] for key in a)
    observed = matches / n

    counts_a = Counter(a.values())
    counts_b = Counter(b.values())

    expected = sum(
        counts_a[label] * counts_b[label]
        for label in labels
    ) / (n * n)

    kappa = (
        (observed - expected) / (1 - expected)
        if expected != 1
        else None
    )

    return {
        "n": n,
        "matches": matches,
        "disagreements": n - matches,
        "observed_agreement": observed,
        "expected_agreement": expected,
        "cohen_kappa": kappa,
        "confusion_matrix": matrix
    }


def load_annotations(db, annotator_id, rubric):
    rows = db.execute("""
        SELECT
            a.pair_id,
            a.operation_score,
            a.full_match
        FROM annotation a
        JOIN pair p ON p.pair_id = a.pair_id
        WHERE a.annotator_id = ?
          AND a.annotator_kind = 'human'
          AND a.rubric_version = ?
          AND a.model_version = ''
          AND a.prompt_version = ''
          AND p.split_tag = 'double_check_25'
    """, (annotator_id, rubric)).fetchall()

    operations = {
        row[0]: row[1] for row in rows
    }

    full_matches = {
        row[0]: row[2] for row in rows
    }

    constraints = {
        (row[0], row[1]): row[2]
        for row in db.execute("""
            SELECT
                a.pair_id,
                ac.constraint_key,
                ac.result
            FROM annotation_constraint ac
            JOIN annotation a
                ON a.id = ac.annotation_id
            JOIN pair p
                ON p.pair_id = a.pair_id
            WHERE a.annotator_id = ?
              AND a.annotator_kind = 'human'
              AND a.rubric_version = ?
              AND a.model_version = ''
              AND a.prompt_version = ''
              AND p.split_tag = 'double_check_25'
        """, (annotator_id, rubric))
    }

    expected_pairs = set()
    expected_constraints = set()

    for pair_id, raw_constraints in db.execute("""
        SELECT p.pair_id, sc.constraints_json
        FROM pair p
        JOIN snapshot s ON s.id = p.snapshot_id
        JOIN scenario sc ON sc.query = s.query
        WHERE p.split_tag = 'double_check_25'
    """):
        expected_pairs.add(pair_id)

        for condition in json.loads(raw_constraints):
            expected_constraints.add(
                (pair_id, condition["key"])
            )

    if set(operations) != expected_pairs:
        missing = expected_pairs - set(operations)

        raise ValueError(
            f"{annotator_id}: не размечены пары "
            f"{sorted(missing)}"
        )

    if set(constraints) != expected_constraints:
        raise ValueError(
            f"{annotator_id}: неполный набор ограничений"
        )

    return operations, constraints, full_matches


def print_metrics(name, metrics):
    print(f"\n{name}")
    print(f"Количество: {metrics['n']}")
    print(f"Совпадений: {metrics['matches']}")
    print(f"Расхождений: {metrics['disagreements']}")

    print(
        f"Согласие: "
        f"{metrics['observed_agreement']:.2%}"
    )

    kappa = metrics["cohen_kappa"]

    print(
        "Cohen's kappa:",
        f"{kappa:.6f}" if kappa is not None
        else "не определён"
    )


def main():
    parser = argparse.ArgumentParser(
        description="Согласие независимых разметчиков"
    )

    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--a", required=True)
    parser.add_argument("--b", required=True)
    parser.add_argument("--rubric", default="1.1")
    parser.add_argument("--output", required=True, type=Path)

    args = parser.parse_args()

    if args.a == args.b:
        parser.error("Нужны два разных разметчика")

    if not args.db.is_file():
        parser.error("База данных не найдена")

    if args.output.exists():
        parser.error("Выходной файл уже существует")

    uri = args.db.resolve().as_uri() + "?mode=ro"

    with closing(sqlite3.connect(uri, uri=True)) as db:
        a = load_annotations(db, args.a, args.rubric)
        b = load_annotations(db, args.b, args.rubric)

    report = {
        "annotator_a": args.a,
        "annotator_b": args.b,
        "rubric_version": args.rubric,
        "split_tag": "double_check_25",

        "operation": calculate_agreement(
            a[0], b[0],
            ["0", "1", "2", "unknown"]
        ),

        "constraints": calculate_agreement(
            a[1], b[1],
            ["yes", "no", "unknown"]
        ) if a[1] or b[1] else None,

        "full_match": calculate_agreement(
            a[2], b[2],
            ["exact", "not_exact", "unknown"]
        ),

        "disagreements": {
            "operation": [
                {
                    "pair_id": key,
                    "a": a[0][key],
                    "b": b[0][key]
                }
                for key in sorted(a[0])
                if a[0][key] != b[0][key]
            ],

            "constraints": [
                {
                    "pair_id": key[0],
                    "constraint_key": key[1],
                    "a": a[1][key],
                    "b": b[1][key]
                }
                for key in sorted(a[1])
                if a[1][key] != b[1][key]
            ],

            "full_match": [
                {
                    "pair_id": key,
                    "a": a[2][key],
                    "b": b[2][key]
                }
                for key in sorted(a[2])
                if a[2][key] != b[2][key]
            ]
        }
    }

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with args.output.open("x", encoding="utf-8") as file:
        json.dump(
            report,
            file,
            ensure_ascii=False,
            indent=2
        )

    print_metrics("Операции", report["operation"])

    if report["constraints"] is not None:
        print_metrics("Ограничения", report["constraints"])

    print_metrics("Полное соответствие", report["full_match"])

    print(f"\nОтчёт: {args.output}")


if __name__ == "__main__":
    main()
