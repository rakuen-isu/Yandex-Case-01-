
import argparse
import json
import sqlite3

from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree as ET


TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"

QUERY_TYPES = {
    "general_service",
    "specific_operation",
    "object_or_brand",
    "constrained",
}

CONSTRAINT_TYPES = {
    "home_visit",
    "brand",
    "model",
    "city",
    "district",
    "budget",
    "deadline",
    "free_diagnostics",
    "other",
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def read_ods(path):
    with ZipFile(path) as archive:
        root = ET.fromstring(archive.read("content.xml"))

    sheet = next(root.iter(TABLE + "table"))
    queries = set()

    for row in sheet.iter(TABLE + "table-row"):
        values = []

        for cell in row:
            if cell.tag not in (
                TABLE + "table-cell",
                TABLE + "covered-table-cell",
            ):
                continue

            value = " ".join(
                "".join(p.itertext())
                for p in cell.iter(TEXT + "p")
            ).strip()

            repeat = int(
                cell.get(TABLE + "number-columns-repeated", "1")
            )

            values.extend([value] * min(repeat, 2))

            if len(values) >= 2:
                break

        if len(values) < 2:
            continue

        code, query = values[:2]

        if not code.startswith("S") or not code[1:].isdigit():
            continue

        if not query:
            raise ValueError(f"Пустой запрос: {code}")

        if query in queries:
            raise ValueError(f"Повтор запроса: {query}")

        queries.add(query)

    if not queries:
        raise ValueError("В ODS не найдено сценариев")

    return queries


def load_metadata(path):
    data = json.loads(path.read_text(encoding="utf-8"))

    if not isinstance(data, list):
        raise ValueError("Ожидается JSON-массив сценариев")

    result = {}

    for item in data:
        for field in ("query", "operation", "object"):
            if not isinstance(item[field], str) or not item[field].strip():
                raise ValueError(f"Некорректное поле: {field}")

        query = item["query"]

        if query in result:
            raise ValueError(f"Дубликат сценария: {query}")

        if item["query_type"] not in QUERY_TYPES:
            raise ValueError(f"Некорректный query_type: {query}")

        tags = item["additional_tags"]

        if not isinstance(tags, list):
            raise ValueError(f"Некорректные теги: {query}")

        if any(tag not in QUERY_TYPES for tag in tags):
            raise ValueError(f"Неизвестный тег: {query}")

        constraints = item["constraints"]

        if not isinstance(constraints, list):
            raise ValueError(f"Некорректные ограничения: {query}")

        for constraint in constraints:
            if constraint["key"] not in CONSTRAINT_TYPES:
                raise ValueError(f"Неизвестное ограничение: {query}")

            if not isinstance(constraint["value"], str):
                raise ValueError(f"Некорректное значение: {query}")

            if not constraint["value"].strip():
                raise ValueError(f"Пустое ограничение: {query}")

        result[query] = item

    return result


def import_scenarios(db, metadata):
    inserted = 0
    skipped = 0

    with db:
        for query, item in metadata.items():
            values = (
                query,
                item["query_type"],
                encode(item["additional_tags"]),
                item["operation"],
                item["object"],
                encode(item["constraints"]),
            )

            existing = db.execute(
                """
                SELECT query, query_type, additional_tags,
                       operation, object, constraints_json
                FROM scenario
                WHERE query = ?
                """,
                (query,),
            ).fetchone()

            if existing is not None:
                existing = list(existing)
                existing[2] = encode(json.loads(existing[2]))
                existing[5] = encode(json.loads(existing[5]))

                if tuple(existing) != values:
                    raise ValueError(
                        f"Конфликт метаданных: {query}"
                    )

                skipped += 1
                continue

            db.execute(
                """
                INSERT INTO scenario (
                    query,
                    query_type,
                    additional_tags,
                    operation,
                    object,
                    constraints_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                values,
            )

            inserted += 1

    return inserted, skipped


def main():
    parser = argparse.ArgumentParser(
        description="Импорт сценариев в SQLite"
    )

    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--ods", type=Path)
    parser.add_argument("--metadata", required=True, type=Path)

    args = parser.parse_args()

    metadata = load_metadata(args.metadata)

    if args.ods:
        queries = read_ods(args.ods)

        missing = queries - metadata.keys()
        extra = metadata.keys() - queries

        if missing or extra:
            raise ValueError(
                f"Несовпадение сценариев:\n"
                f"Нет метаданных: {sorted(missing)}\n"
                f"Лишние метаданные: {sorted(extra)}"
            )

    if not args.db.is_file():
        raise FileNotFoundError(args.db)

    db = sqlite3.connect(args.db)

    try:
        db.execute("PRAGMA foreign_keys = ON")
        inserted, skipped = import_scenarios(db, metadata)
    finally:
        db.close()

    print(f"Добавлено: {inserted}")
    print(f"Пропущено: {skipped}")
    print(f"Всего обработано: {inserted + skipped}")


if __name__ == "__main__":
    main()
