
"""Импорт ручной и эталонной разметки в SQLite."""

import argparse
import json
import sqlite3

from pathlib import Path


SCORES = {"0", "1", "2", "unknown"}
MATCHES = {"exact", "not_exact", "unknown"}
RESULTS = {"yes", "no", "unknown"}
KINDS = {"human", "gold"}


def encode(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
    )


def require_text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Пустое или неверное поле: {field}")

    return value


def validate_evidence(evidence, card):
    if not isinstance(evidence, list):
        raise ValueError("evidence должен быть массивом")

    sources = {
        "card.raw_text": card["raw_text"],
        "card.name": card["name"],
        "card.profile_url": card["profile_url"],
    }

    for item in evidence:
        if not isinstance(item, dict):
            raise ValueError("Некорректный evidence")

        path = item.get("path")
        quote = require_text(
            item.get("quote"),
            "quote",
        )

        if path not in sources:
            raise ValueError(
                f"Неизвестный источник цитаты: {path}"
            )

        if quote not in sources[path]:
            raise ValueError(
                f"Цитата отсутствует в {path}: {quote}"
            )

    return encode(evidence)


def calculate_full_match(score, constraints):
    if score in ("0", "1"):
        return "not_exact"

    if any(c[2] == "no" for c in constraints):
        return "not_exact"

    if score == "unknown":
        return "unknown"

    if any(c[2] == "unknown" for c in constraints):
        return "unknown"

    return "exact"


def prepare_constraints(record, card):
    expected = {}

    for item in json.loads(card["constraints_json"]):
        key = item["key"]

        if key in expected:
            raise ValueError(
                f"Повтор ограничения сценария: {key}"
            )

        expected[key] = item["value"]

    constraints = record.get("constraints", [])

    if not isinstance(constraints, list):
        raise ValueError("constraints должен быть массивом")

    prepared = []
    seen = set()

    for item in constraints:
        if not isinstance(item, dict):
            raise ValueError("Некорректное ограничение")

        key = require_text(
            item.get("constraint_key"),
            "constraint_key",
        )

        if key in seen:
            raise ValueError(
                f"Повтор ограничения: {key}"
            )

        if key not in expected:
            raise ValueError(
                f"Ограничение отсутствует в сценарии: {key}"
            )

        seen.add(key)

        value = item.get(
            "expected_value",
            expected[key],
        )

        if value != expected[key]:
            raise ValueError(
                f"Неверное ожидаемое значение: {key}"
            )

        result = item.get("result")

        if result not in RESULTS:
            raise ValueError(
                f"Некорректная оценка ограничения: {result}"
            )

        evidence = validate_evidence(
            item.get("evidence", []),
            card,
        )

        reason = require_text(
            item.get("reason"),
            "constraint.reason",
        )

        prepared.append((
            key,
            value,
            result,
            evidence,
            reason,
        ))

    if seen != set(expected):
        missing = set(expected) - seen

        raise ValueError(
            f"Не оценены ограничения: {sorted(missing)}"
        )

    return sorted(prepared)


def import_annotation(db, record):
    pair_id = require_text(
        record.get("pair_id"),
        "pair_id",
    )

    annotator_id = require_text(
        record.get("annotator_id"),
        "annotator_id",
    )

    kind = record.get("annotator_kind")

    if kind not in KINDS:
        raise ValueError(
            "Допустимы только human и gold"
        )

    rubric = require_text(
        record.get("rubric_version", "1.1"),
        "rubric_version",
    )

    score = str(record.get("operation_score"))

    if score not in SCORES:
        raise ValueError(
            f"Некорректная оценка: {score}"
        )

    reason = require_text(
        record.get("operation_reason"),
        "operation_reason",
    )

    full_match = record.get("full_match")

    if full_match not in MATCHES:
        raise ValueError(
            f"Некорректный full_match: {full_match}"
        )

    card = db.execute(
        """
        SELECT
            c.name,
            c.raw_text,
            c.profile_url,
            sc.constraints_json
        FROM pair p
        JOIN card c
            ON c.snapshot_id = p.snapshot_id
           AND c.source_rank = p.source_rank
        JOIN snapshot s
            ON s.id = p.snapshot_id
        JOIN scenario sc
            ON sc.query = s.query
        WHERE p.pair_id = ?
          AND c.is_ad = 0
          AND s.status = 'ok'
        """,
        (pair_id,),
    ).fetchone()

    if card is None:
        raise ValueError(
            f"Неизвестная или недопустимая пара: {pair_id}"
        )

    evidence = validate_evidence(
        record.get("operation_evidence", []),
        card,
    )

    constraints = prepare_constraints(
        record,
        card,
    )

    calculated = calculate_full_match(
        score,
        constraints,
    )

    if full_match != calculated:
        raise ValueError(
            f"full_match={full_match}, "
            f"ожидалось {calculated}"
        )

    metadata = (
        kind,
        score,
        evidence,
        reason,
        full_match,
        "manual",
    )

    existing = db.execute(
        """
        SELECT
            id,
            annotator_kind,
            operation_score,
            operation_evidence,
            operation_reason,
            full_match,
            validation_status
        FROM annotation
        WHERE pair_id = ?
          AND annotator_id = ?
          AND rubric_version = ?
          AND model_version = ''
          AND prompt_version = ''
        """,
        (pair_id, annotator_id, rubric),
    ).fetchone()

    if existing is not None:
        annotation_id = existing["id"]

        old_constraints = db.execute(
            """
            SELECT
                constraint_key,
                expected_value,
                result,
                evidence,
                reason
            FROM annotation_constraint
            WHERE annotation_id = ?
            ORDER BY constraint_key
            """,
            (annotation_id,),
        ).fetchall()

        old_constraints = [
            tuple(row)
            for row in old_constraints
        ]

        if (
            tuple(existing)[1:] == metadata
            and old_constraints == constraints
        ):
            return "skipped"

        raise ValueError(
            f"Конфликт существующей разметки: "
            f"{pair_id}, {annotator_id}"
        )

    cursor = db.execute(
        """
        INSERT INTO annotation (
            pair_id,
            annotator_id,
            rubric_version,
            annotator_kind,
            operation_score,
            operation_evidence,
            operation_reason,
            full_match,
            validation_status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            pair_id,
            annotator_id,
            rubric,
            *metadata,
        ),
    )

    annotation_id = cursor.lastrowid

    db.executemany(
        """
        INSERT INTO annotation_constraint (
            annotation_id,
            constraint_key,
            expected_value,
            result,
            evidence,
            reason
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (annotation_id, *constraint)
            for constraint in constraints
        ],
    )

    return "inserted"


def main():
    parser = argparse.ArgumentParser(
        description="Импорт ручной и gold-разметки"
    )

    parser.add_argument(
        "--db",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--input",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    if not args.db.is_file():
        raise FileNotFoundError(args.db)

    inserted = 0
    skipped = 0

    db = sqlite3.connect(args.db)
    db.row_factory = sqlite3.Row

    try:
        db.execute("PRAGMA foreign_keys = ON")

        with db:
            db.execute("BEGIN IMMEDIATE")

            with args.input.open(
                encoding="utf-8"
            ) as file:

                for number, line in enumerate(
                    file,
                    start=1,
                ):
                    if not line.strip():
                        continue

                    try:
                        record = json.loads(line)

                        if not isinstance(record, dict):
                            raise ValueError(
                                "Ожидается JSON-объект"
                            )

                        status = import_annotation(
                            db,
                            record,
                        )

                    except (ValueError, KeyError, TypeError) as error:
                        raise ValueError(
                            f"Строка {number}: {error}"
                        ) from error

                    if status == "inserted":
                        inserted += 1
                    else:
                        skipped += 1

    finally:
        db.close()

    print(f"Добавлено оценок: {inserted}")
    print(f"Пропущено оценок: {skipped}")


if __name__ == "__main__":
    main()
