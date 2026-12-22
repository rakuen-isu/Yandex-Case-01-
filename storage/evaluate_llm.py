
import argparse
import json
import sqlite3
from pathlib import Path
from collections import Counter
from contextlib import closing


VALID_STATUSES = {"valid", "retried_valid"}


def calculate_metrics(gold, predicted, labels):
    if not gold:
        raise ValueError("Пустая эталонная выборка")

    matrix = {
        a: {b: 0 for b in labels}
        for a in labels
    }

    valid = 0
    correct = 0

    for key, expected in gold.items():
        actual = predicted.get(key)

        if expected not in labels:
            raise ValueError(f"Неизвестный класс Gold: {expected}")

        if actual is None:
            continue

        if actual not in labels:
            raise ValueError(f"Неизвестный класс LLM: {actual}")

        valid += 1
        matrix[expected][actual] += 1

        if expected == actual:
            correct += 1

    per_class = {}
    f1_values = []

    for label in labels:
        tp = matrix[label][label]
        fp = sum(matrix[x][label] for x in labels if x != label)
        support = sum(x == label for x in gold.values())
        fn = support - tp

        precision = tp / (tp + fp) if tp + fp else 0
        recall = tp / (tp + fn) if tp + fn else 0

        f1 = (
            2 * precision * recall / (precision + recall)
            if precision + recall else 0
        )

        per_class[label] = {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "support": support,
        }

        if support:
            f1_values.append(f1)

    return {
        "total": len(gold),
        "valid": valid,
        "correct": correct,
        "coverage": valid / len(gold),
        "accuracy": correct / valid if valid else None,
        "end_to_end_accuracy": correct / len(gold),
        "macro_f1": sum(f1_values) / len(f1_values),
        "confusion_matrix": matrix,
        "per_class": per_class,
    }


def load_annotations(db, kind, annotator_id, rubric,
                     model_version="", prompt_version=""):
    rows = db.execute("""
        SELECT
            a.id,
            a.pair_id,
            a.operation_score,
            a.full_match,
            a.validation_status,
            a.operation_reason,
            s.platform,
            s.query,
            c.name,
            c.raw_text
        FROM annotation a
        JOIN pair p ON p.pair_id = a.pair_id
        JOIN snapshot s ON s.id = p.snapshot_id
        JOIN card c
            ON c.snapshot_id = p.snapshot_id
            AND c.source_rank = p.source_rank
        WHERE a.annotator_kind = ?
          AND a.annotator_id = ?
          AND a.rubric_version = ?
          AND a.model_version = ?
          AND a.prompt_version = ?
          AND p.split_tag = 'double_check_25'
          AND c.is_ad = 0
          AND s.status = 'ok'
    """, (
        kind, annotator_id, rubric,
        model_version, prompt_version
    )).fetchall()

    result = {}

    for row in rows:
        item = dict(row)
        pair_id = item["pair_id"]

        if pair_id in result:
            raise ValueError(f"Повторная разметка: {pair_id}")

        if kind == "llm":
            if item["validation_status"] not in VALID_STATUSES:
                continue

        item["constraints"] = {
            r["constraint_key"]: r["result"]
            for r in db.execute("""
                SELECT constraint_key, result
                FROM annotation_constraint
                WHERE annotation_id = ?
            """, (item["id"],))
        }

        result[pair_id] = item

    return result


def evaluate(gold, llm):
    gold_operations = {
        k: v["operation_score"] for k, v in gold.items()
    }
    llm_operations = {
        k: v["operation_score"] for k, v in llm.items()
    }

    gold_full = {
        k: v["full_match"] for k, v in gold.items()
    }
    llm_full = {
        k: v["full_match"] for k, v in llm.items()
    }

    gold_constraints = {
        (k, name): value
        for k, item in gold.items()
        for name, value in item["constraints"].items()
    }

    llm_constraints = {
        (k, name): value
        for k, item in llm.items()
        for name, value in item["constraints"].items()
    }

    result = {
        "operation": calculate_metrics(
            gold_operations, llm_operations,
            ["0", "1", "2", "unknown"]
        ),
        "full_match": calculate_metrics(
            gold_full, llm_full,
            ["exact", "not_exact", "unknown"]
        ),
        "constraints": (
            calculate_metrics(
                gold_constraints, llm_constraints,
                ["yes", "no", "unknown"]
            )
            if gold_constraints else None
        ),
    }

    errors = []
    error_types = Counter()

    for pair_id, g in gold.items():
        q = llm.get(pair_id)

        if q is None:
            error_types["missing_valid_answer"] += 1
            errors.append({
                "pair_id": pair_id,
                "platform": g["platform"],
                "query": g["query"],
                "name": g["name"],
                "raw_text": g["raw_text"],
                "types": ["missing_valid_answer"],
            })
            continue

        types = []

        if g["operation_score"] != q["operation_score"]:
            types.append("operation_mismatch")

        if g["operation_score"] == "1" and q["operation_score"] == "2":
            types.append("operation_1_to_2")

        if g["operation_score"] == "unknown" and q["operation_score"] == "2":
            types.append("unknown_to_2")

        if g["full_match"] != q["full_match"]:
            types.append("full_match_mismatch")

        if g["full_match"] != "exact" and q["full_match"] == "exact":
            types.append("false_exact")

        constraint_errors = []

        for key, expected in g["constraints"].items():
            actual = q["constraints"].get(key)

            if expected != actual:
                constraint_errors.append({
                    "key": key,
                    "gold": expected,
                    "llm": actual,
                })

                error_types["constraint_mismatch"] += 1

                if expected == "no" and actual == "yes":
                    error_types["constraint_no_to_yes"] += 1

        if types or constraint_errors:
            error_types.update(types)

            errors.append({
                "pair_id": pair_id,
                "platform": g["platform"],
                "query": g["query"],
                "name": g["name"],
                "raw_text": g["raw_text"],
                "gold_operation": g["operation_score"],
                "llm_operation": q["operation_score"],
                "gold_reason": g["operation_reason"],
                "llm_reason": q["operation_reason"],
                "gold_full_match": g["full_match"],
                "llm_full_match": q["full_match"],
                "constraint_errors": constraint_errors,
                "types": types,
            })

    result["error_counts"] = dict(error_types)
    result["errors"] = errors

    return result


def print_metrics(title, metrics):
    if metrics is None:
        return

    print(f"\n{title}")
    print(f"Количество: {metrics['total']}")
    print(f"Валидных: {metrics['valid']}")
    print(f"Правильных: {metrics['correct']}")
    print(f"Coverage: {metrics['coverage']:.2%}")

    accuracy = metrics["accuracy"]

    if accuracy is not None:
        print(f"Accuracy: {accuracy:.2%}")
    else:
        print("Accuracy: N/A")

    print(f"Macro-F1: {metrics['macro_f1']:.6f}")
    print(
        f"End-to-end accuracy: "
        f"{metrics['end_to_end_accuracy']:.2%}"
    )


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--gold-id", default="gold")
    parser.add_argument("--llm-id")
    parser.add_argument("--rubric", default="1.1")
    parser.add_argument("--model-version")
    parser.add_argument("--prompt-version")

    args = parser.parse_args()

    with closing(sqlite3.connect(
        args.db.resolve().as_uri() + "?mode=ro",
        uri=True
    )) as db:
        db.row_factory = sqlite3.Row

        versions = db.execute("""
            SELECT DISTINCT
                annotator_id,
                model_version,
                prompt_version
            FROM annotation
            WHERE annotator_kind = 'llm'
              AND rubric_version = ?
        """, (args.rubric,)).fetchall()

        versions = [
            tuple(v) for v in versions
            if (args.llm_id is None or v[0] == args.llm_id)
            and (args.model_version is None or v[1] == args.model_version)
            and (args.prompt_version is None or v[2] == args.prompt_version)
        ]

        if len(versions) != 1:
            raise ValueError(
                f"Необходимо выбрать один запуск LLM: {versions}"
            )

        llm_id, model_version, prompt_version = versions[0]

        gold = load_annotations(
            db, "gold", args.gold_id, args.rubric
        )

        llm = load_annotations(
            db, "llm", llm_id, args.rubric,
            model_version, prompt_version
        )

        expected_pairs = {
            r[0] for r in db.execute("""
                SELECT p.pair_id
                FROM pair p
                JOIN snapshot s ON s.id = p.snapshot_id
                JOIN card c
                    ON c.snapshot_id = p.snapshot_id
                    AND c.source_rank = p.source_rank
                WHERE p.split_tag = 'double_check_25'
                  AND c.is_ad = 0
                  AND s.status = 'ok'
            """)
        }

        if set(gold) != expected_pairs:
            raise ValueError("Gold не покрывает эталонную выборку")

        for pair_id, item in gold.items():
            expected = db.execute("""
                SELECT sc.constraints_json
                FROM pair p
                JOIN snapshot s ON s.id = p.snapshot_id
                JOIN scenario sc ON sc.query = s.query
                WHERE p.pair_id = ?
            """, (pair_id,)).fetchone()

            keys = {x["key"] for x in json.loads(expected[0])}

            if set(item["constraints"]) != keys:
                raise ValueError(
                    f"Неполная разметка ограничений: {pair_id}"
                )

        report = {
            "gold_id": args.gold_id,
            "llm_id": llm_id,
            "rubric_version": args.rubric,
            "model_version": model_version,
            "prompt_version": prompt_version,
            "overall": evaluate(gold, llm),
            "by_platform": {},
        }

        platforms = sorted({
            item["platform"] for item in gold.values()
        })

        for platform in platforms:
            subset = {
                k: v for k, v in gold.items()
                if v["platform"] == platform
            }

            predictions = {
                k: v for k, v in llm.items()
                if k in subset
            }

            report["by_platform"][platform] = evaluate(
                subset, predictions
            )

    overall = report["overall"]

    print_metrics("Операции", overall["operation"])
    print_metrics("Ограничения", overall["constraints"])
    print_metrics("Полное соответствие", overall["full_match"])

    print("\nОшибки:")
    for key, value in sorted(overall["error_counts"].items()):
        print(f"{key}: {value}")

    with args.output.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
        file.write("\n")

    print(f"\nОтчёт: {args.output}")


if __name__ == "__main__":
    main()
