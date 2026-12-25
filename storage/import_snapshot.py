import argparse
import hashlib
import json
import sqlite3
import zlib

from pathlib import Path
from datetime import date, datetime

from url_utils import normalize_url


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def load_results(folder):
    return json.loads(
        (folder / "result.json").read_text(encoding="utf-8")
    )


def load_attempts(folder):
    attempts = {}

    with (folder / "downloads.jsonl").open(encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue

            entry = json.loads(line)
            attempts.setdefault(entry["query"], []).append(entry)

    return attempts


def map_status(status):
    if status in ("ok", "empty", "parse_error"):
        return status

    if status in ("captcha", "network_error"):
        return "download_error"

    if status.startswith("http_"):
        return "download_error"

    raise ValueError(f"Неизвестный статус: {status}")


def load_raw_html(folder, entry):
    raw_file = entry.get("raw_file")

    if not raw_file:
        if entry["status"] != "network_error":
            raise ValueError("Отсутствует raw_file")

        return None, None

    path = folder / "raw" / Path(raw_file).name
    raw = path.read_bytes()

    sha256 = hashlib.sha256(raw).hexdigest()

    expected_hash = entry.get("raw_sha256")
    expected_size = entry.get("raw_bytes")

    if expected_hash is not None and sha256 != expected_hash:
        raise ValueError(f"Не совпадает SHA-256: {path}")

    if expected_size is not None and len(raw) != expected_size:
        raise ValueError(f"Не совпадает размер HTML: {path}")

    return zlib.compress(raw), sha256


def prepare_cards(result):
    cards = []
    ranks = set()

    top = result["top5"]
    ads = result["ads"]

    if not isinstance(top, list) or not isinstance(ads, list):
        raise ValueError("top5 и ads должны быть массивами")

    if len(top) > 5:
        raise ValueError("Больше пяти органических карточек")

    for is_ad, group in (
        (0, top),
        (1, ads),
    ):
        last_rank = 0

        for index, card in enumerate(group, start=1):

            if not isinstance(card, dict) or set(card) != {
                "source_rank",
                "profile_url",
                "name",
                "raw_text",
            }:
                raise ValueError("Некорректный формат карточки")

            rank = card["source_rank"]

            if (
                type(rank) is not int
                or rank <= last_rank
                or rank in ranks
            ):
                raise ValueError(
                    f"Некорректный source_rank: {rank}"
                )

            last_rank = rank
            ranks.add(rank)

            for field in ("name", "raw_text"):
                value = card[field]

                if not isinstance(value, str) or not value.strip():
                    raise ValueError(
                        f"Пустое поле {field}: позиция {rank}"
                    )

            cards.append((
                rank,
                None if is_ad else index,
                is_ad,
                card["profile_url"],
                normalize_url(card["profile_url"]),
                card["name"],
                card["raw_text"],
            ))

    if bool(cards) != (result["status"] == "ok"):
        raise ValueError("Карточки не соответствуют статусу")

    limit = (
        top[-1]["source_rank"]
        if len(top) == 5
        else max(ranks, default=0)
    )

    if sum(rank <= limit for rank in ranks) != limit:
        raise ValueError("Пропущены позиции выдачи")

    return sorted(cards)


def import_cards(db, snapshot_id, cards):
    db.executemany(
        """
        INSERT INTO card (
            snapshot_id,
            source_rank,
            organic_rank,
            is_ad,
            profile_url,
            profile_url_norm,
            name,
            raw_text
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [(snapshot_id, *card) for card in cards],
    )


def import_logs(db, snapshot_id, attempts):
    for entry in attempts:
        status = entry["status"]

        stage = (
            "parse"
            if status in ("ok", "empty", "parse_error")
            else "download"
        )

        message = encode(entry)
        timestamp = entry["parsed_at"]

        exists = db.execute(
            """
            SELECT 1 FROM log
            WHERE snapshot_id = ?
              AND stage = ?
              AND status = ?
              AND message = ?
              AND at = ?
            """,
            (snapshot_id, stage, status, message, timestamp),
        ).fetchone()

        if exists:
            continue

        db.execute(
            """
            INSERT INTO log (
                snapshot_id, at, stage, status, message
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (snapshot_id, timestamp, stage, status, message),
        )


def import_snapshot(db, folder, query, result, attempts, round_tag):
    entry = attempts[-1]

    if entry.get("mode") not in ("online", "import"):
        raise ValueError(f"Недопустимый режим: {query}")

    if entry.get("source_kind") != "search":
        raise ValueError(f"Не поисковая выдача: {query}")

    for field in ("city", "source_url", "parsed_at", "status"):
        if result[field] != entry[field]:
            raise ValueError(f"Расхождение {field}: {query}")

    if not db.execute(
        "SELECT 1 FROM scenario WHERE query = ?",
        (query,),
    ).fetchone():
        raise ValueError(f"Неизвестный сценарий: {query}")

    round_date = entry["round_date"]

    if date.fromisoformat(round_date).isoformat() != round_date:
        raise ValueError(f"Некорректная дата: {round_date}")

    if round_date != folder.name:
        raise ValueError("Дата раунда не совпадает с каталогом")

    for previous in attempts[:-1]:
        load_raw_html(folder, previous)

    raw_html, raw_sha256 = load_raw_html(folder, entry)
    cards = prepare_cards(result)

    key = (
        query,
        entry["platform"],
        result["city"],
        entry["category"],
        result["source_url"],
        round_date,
    )

    metadata = (
        round_tag,
        entry.get("fetched_at"),
        entry.get("final_url"),
        entry.get("http_status"),
        raw_html,
        raw_sha256,
        map_status(result["status"]),
    )

    existing = db.execute(
        """
        SELECT id, round_tag, fetched_at, final_url,
               http_status, raw_html_gz, raw_sha256, status
        FROM snapshot
        WHERE query = ?
          AND platform = ?
          AND city = ?
          AND category = ?
          AND source_url = ?
          AND round_date = ?
        """,
        key,
    ).fetchone()

    if existing is not None:
        snapshot_id = existing[0]

        old_cards = db.execute(
            """
            SELECT source_rank, organic_rank, is_ad,
                   profile_url, profile_url_norm, name, raw_text
            FROM card
            WHERE snapshot_id = ?
            ORDER BY source_rank
            """,
            (snapshot_id,),
        ).fetchall()

        previous_attempt = db.execute(
            """
            SELECT at FROM log
            WHERE snapshot_id = ?
              AND stage IN ('download', 'parse')
            """,
            (snapshot_id,),
        ).fetchall()

        def parse_time(value):
            return datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )

        incoming_time = parse_time(entry["parsed_at"])

        if previous_attempt:
            latest_time = max(
                parse_time(row[0]) for row in previous_attempt
            )

            if incoming_time < latest_time:
                raise ValueError(
                    f"Устаревшая или конфликтующая попытка: {query}"
                )

        if tuple(existing[1:]) == metadata and old_cards == cards:
            import_logs(db, snapshot_id, attempts)
            return "skipped"

        old_status = existing[-1]

        if old_status in ("ok", "empty"):
            raise ValueError(f"Конфликт успешного снимка: {query}")

        if existing[1] != round_tag:
            raise ValueError(f"Конфликт round_tag: {query}")

        if old_cards:
            raise ValueError(
                f"Ошибочный снимок содержит карточки: {query}"
            )

        if previous_attempt and incoming_time == latest_time:
            raise ValueError(
                f"Конфликт попыток с одинаковым временем: {query}"
            )

        db.execute(
            """
            UPDATE snapshot
            SET round_tag = ?,
                fetched_at = ?,
                final_url = ?,
                http_status = ?,
                raw_html_gz = ?,
                raw_sha256 = ?,
                status = ?
            WHERE id = ?
            """,
            (*metadata, snapshot_id),
        )

        import_cards(db, snapshot_id, cards)
        import_logs(db, snapshot_id, attempts)

        return "updated"

    cursor = db.execute(
        """
        INSERT INTO snapshot (
            query, platform, city, category,
            source_url, round_date, round_tag,
            fetched_at, final_url, http_status,
            raw_html_gz, raw_sha256, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (*key, *metadata),
    )

    snapshot_id = cursor.lastrowid

    import_cards(db, snapshot_id, cards)
    import_logs(db, snapshot_id, attempts)

    return "inserted"


def main():
    parser = argparse.ArgumentParser(
        description="Импорт результатов парсера в SQLite"
    )

    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--folder", required=True, type=Path)
    parser.add_argument(
        "--round-tag",
        choices=("part1", "part1_repeat", "part2"),
        default="part1",
    )

    args = parser.parse_args()

    if not args.db.is_file():
        raise FileNotFoundError(args.db)

    if (args.folder / "pending.json").exists():
        raise ValueError("Сбор выдачи не завершён")

    results = load_results(args.folder)
    attempts = load_attempts(args.folder)

    if set(results) != set(attempts):
        raise ValueError("Запросы в JSON и журнале различаются")

    inserted = 0
    updated = 0
    skipped = 0

    db = sqlite3.connect(args.db)

    try:
        db.execute("PRAGMA foreign_keys = ON")

        with db:
            db.execute("BEGIN IMMEDIATE")

            for query, result in results.items():
                added = import_snapshot(
                    db,
                    args.folder,
                    query,
                    result,
                    attempts[query],
                    args.round_tag,
                )

                if added == "inserted":
                    inserted += 1
                elif added == "updated":
                    updated += 1
                else:
                    skipped += 1

    finally:
        db.close()

    print(f"Добавлено снимков: {inserted}")
    print(f"Обновлено снимков: {updated}")
    print(f"Пропущено снимков: {skipped}")


if __name__ == "__main__":
    main()