
import argparse
import json
import sqlite3

from contextlib import closing
from pathlib import Path

from openpyxl import load_workbook

from export_blind import load_pairs
from import_annotations import calculate_full_match


SCORES = {"0", "1", "2", "unknown"}
RESULTS = {"yes", "no", "unknown"}


def require_text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}: пустое или неверное поле")

    return value.strip()


def make_evidence(quote, raw_text, field):
    if quote is None or quote == "":
        return []

    if not isinstance(quote, str):
        raise ValueError(f"{field}: цитата должна быть текстом")

    if not quote.strip():
        return []

    if quote not in raw_text:
        raise ValueError(
            f"{field}: цитата отсутствует в raw_text"
        )

    return [{
        "path": "card.raw_text",
        "quote": quote
    }]


def convert(db, input_path, annotator_id,
            annotator_kind, calibration=False):

    expected = {}
    expected_constraints = {}

    for row in load_pairs(db, calibration):
        (
            pair_id, platform, query,
            operation, obj, conditions,
            name, raw_text, profile_url
        ) = row

        expected[pair_id] = (
            pair_id,
            platform,
            query,
            operation,
            obj,
            name,
            raw_text
        )

        for condition in json.loads(conditions):
            key = (pair_id, condition["key"])

            if key in expected_constraints:
                raise ValueError(
                    f"Повтор ограничения в БД: {key}"
                )

            expected_constraints[key] = (
                pair_id,
                query,
                condition["key"],
                condition["value"],
                raw_text
            )

    if not expected:
        raise ValueError("В БД нет ожидаемых пар")

    wb = load_workbook(
        input_path,
        read_only=True,
        data_only=False
    )

    records = {}
    seen_constraints = set()

    try:
        for sheet in ("Операции", "Ограничения"):
            if sheet not in wb.sheetnames:
                raise ValueError(f"Отсутствует лист: {sheet}")

        for number, row in enumerate(
            wb["Операции"].iter_rows(
                min_row=2,
                max_col=10,
                values_only=True
            ),
            start=2
        ):
            if all(value is None for value in row):
                continue

            pair_id = row[0]
            field = f"Операции, строка {number}"

            if pair_id not in expected:
                raise ValueError(
                    f"{field}: неизвестная пара {pair_id}"
                )

            if pair_id in records:
                raise ValueError(
                    f"{field}: повтор пары {pair_id}"
                )

            if tuple(row[:7]) != expected[pair_id]:
                raise ValueError(
                    f"{field}: изменены исходные данные"
                )

            score = str(row[7]).strip()

            if score not in SCORES:
                raise ValueError(
                    f"{field}: неверная оценка {score}"
                )

            evidence = make_evidence(
                row[8],
                row[6],
                field
            )

            reason = require_text(
                row[9],
                f"{field}, обоснование"
            )

            records[pair_id] = {
                "pair_id": pair_id,
                "annotator_id": annotator_id,
                "annotator_kind": annotator_kind,
                "rubric_version": "1.1",
                "operation_score": score,
                "operation_evidence": evidence,
                "operation_reason": reason,
                "constraints": []
            }

        if set(records) != set(expected):
            missing = set(expected) - set(records)

            raise ValueError(
                f"Отсутствуют пары: {sorted(missing)}"
            )

        for number, row in enumerate(
            wb["Ограничения"].iter_rows(
                min_row=2,
                max_col=8,
                values_only=True
            ),
            start=2
        ):
            if all(value is None for value in row):
                continue

            pair_id = row[0]
            constraint_key = row[2]

            key = (pair_id, constraint_key)
            field = f"Ограничения, строка {number}"

            if key not in expected_constraints:
                raise ValueError(
                    f"{field}: неизвестное ограничение {key}"
                )

            if key in seen_constraints:
                raise ValueError(
                    f"{field}: повтор ограничения {key}"
                )

            if tuple(row[:5]) != expected_constraints[key]:
                raise ValueError(
                    f"{field}: изменены исходные данные"
                )

            result = str(row[5]).strip()

            if result not in RESULTS:
                raise ValueError(
                    f"{field}: неверная оценка {result}"
                )

            evidence = make_evidence(
                row[6],
                row[4],
                field
            )

            reason = require_text(
                row[7],
                f"{field}, обоснование"
            )

            records[pair_id]["constraints"].append({
                "constraint_key": constraint_key,
                "expected_value": row[3],
                "result": result,
                "evidence": evidence,
                "reason": reason
            })

            seen_constraints.add(key)

        if seen_constraints != set(expected_constraints):
            missing = (
                set(expected_constraints) - seen_constraints
            )

            raise ValueError(
                f"Отсутствуют ограничения: {sorted(missing)}"
            )

        for record in records.values():
            constraints = [
                (
                    c["constraint_key"],
                    c["expected_value"],
                    c["result"]
                )
                for c in record["constraints"]
            ]

            record["full_match"] = calculate_full_match(
                record["operation_score"],
                constraints
            )

        return list(records.values())

    finally:
        wb.close()


def main():
    parser = argparse.ArgumentParser(
        description="Конвертация ручной разметки Excel в JSONL"
    )

    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--annotator-id", required=True)

    parser.add_argument(
        "--kind",
        choices=["human", "gold"],
        default="human"
    )

    parser.add_argument(
        "--calibration",
        action="store_true"
    )

    args = parser.parse_args()

    if not args.db.is_file():
        parser.error("База данных не найдена")

    if not args.input.is_file():
        parser.error("Excel-файл не найден")

    if args.output.exists():
        parser.error("Выходной файл уже существует")

    if args.output.suffix.lower() != ".jsonl":
        parser.error("Ожидается выходной файл .jsonl")

    annotator_id = require_text(
        args.annotator_id,
        "annotator_id"
    )

    uri = args.db.resolve().as_uri() + "?mode=ro"

    with closing(sqlite3.connect(uri, uri=True)) as db:
        records = convert(
            db,
            args.input,
            annotator_id,
            args.kind,
            args.calibration
        )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with args.output.open("x", encoding="utf-8") as file:
        for record in records:
            file.write(
                json.dumps(record, ensure_ascii=False) + "\n"
            )

    print(f"Разметчик: {annotator_id}")
    print(f"Тип: {args.kind}")
    print(f"Пар: {len(records)}")
    print(
        "Ограничений:",
        sum(len(r["constraints"]) for r in records)
    )
    print(f"Файл: {args.output}")


if __name__ == "__main__":
    main()
