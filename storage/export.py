
"""Экспорт снимков и подготовленных пар для разметки."""

import argparse
import json
import math
import random
import sqlite3

from contextlib import closing
from pathlib import Path


def export_serp(db: sqlite3.Connection, out_path: Path):
    results = {}

    snapshots = db.execute(
        """
        SELECT id, query, platform, city, category,
               source_url, round_date, round_tag,
               fetched_at, status
        FROM snapshot
        ORDER BY id
        """
    )

    for row in snapshots:
        item = dict(row)
        sid = item.pop("id")
        query = item.pop("query")

        cards = db.execute(
            """
            SELECT source_rank, organic_rank, name,
                   profile_url, profile_url_norm,
                   raw_text, is_ad
            FROM card
            WHERE snapshot_id = ?
            ORDER BY source_rank
            """,
            (sid,),
        )

        item["top5"] = (
            [None] * 5
            if item["status"] in ("ok", "empty")
            else None
        )

        item["ads"] = []

        for card in map(dict, cards):
            if card["is_ad"]:
                item["ads"].append(card)
            else:
                item["top5"][card["organic_rank"] - 1] = card

        results.setdefault(query, []).append(item)

    out_path.parent.mkdir(parents=True, exist_ok=True)

    out_path.write_text(
        json.dumps(
            results,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def build_and_export_pairs(
    db: sqlite3.Connection,
    out_path: Path,
    double_check_ratio: float = 0.25,
    seed: int = 42,
):
    if not 0.25 <= double_check_ratio <= 1:
        raise ValueError(
            "Доля двойной разметки должна быть от 0.25 до 1"
        )

    rng = random.Random(seed)

    with db:
        db.execute("BEGIN IMMEDIATE")

        rows = db.execute(
            """
            SELECT
                s.id AS snapshot_id,
                s.query,
                s.platform,
                s.city,
                s.source_url,
                (
                    SELECT l.at
                    FROM log l
                    WHERE l.snapshot_id = s.id
                    AND l.stage = 'parse'
                    AND l.status = 'ok'
                    ORDER BY l.at DESC, l.id DESC
                    LIMIT 1
                ) AS parsed_at,
                sc.query_type,
                sc.operation,
                sc.object,
                sc.constraints_json,
                c.source_rank,
                c.name,
                c.profile_url,
                c.raw_text,
                p.pair_id AS existing_pair_id,
                p.split_tag AS existing_split_tag
            FROM card c
            JOIN snapshot s
                ON s.id = c.snapshot_id
            JOIN scenario sc
                ON sc.query = s.query
            LEFT JOIN pair p
                ON p.snapshot_id = c.snapshot_id
               AND p.source_rank = c.source_rank
            WHERE c.is_ad = 0
              AND s.status = 'ok'
            ORDER BY s.id, c.source_rank
            """
        ).fetchall()

        by_stratum = {}
        assignments = {}

        for row in rows:
            pair_id = (
                f"{row['snapshot_id']}:{row['source_rank']}"
            )

            existing_id = row["existing_pair_id"]

            if existing_id is not None:
                if existing_id != pair_id:
                    raise ValueError(
                        f"Конфликт pair_id: {existing_id}"
                    )

                assignments[pair_id] = (
                    row["existing_split_tag"]
                )

            stratum = (
                row["platform"],
                row["query_type"],
            )

            by_stratum.setdefault(stratum, []).append(pair_id)

        for stratum, pair_ids in sorted(by_stratum.items()):
            required = math.ceil(
                len(pair_ids) * double_check_ratio
            )

            existing_double = sum(
                assignments.get(pid) == "double_check_25"
                for pid in pair_ids
            )

            new_ids = [
                pid for pid in pair_ids
                if pid not in assignments
            ]

            needed = max(0, required - existing_double)

            if needed > len(new_ids):
                raise ValueError(
                    f"Недостаточно новых пар для двойной "
                    f"разметки: {stratum}. "
                    f"Требуется {needed}, "
                    f"доступно {len(new_ids)}"
                )

            selected = set(
                rng.sample(new_ids, needed)
            )

            for pid in new_ids:
                assignments[pid] = (
                    "double_check_25"
                    if pid in selected
                    else "main"
                )

        new_pairs = []

        for row in rows:
            pair_id = (
                f"{row['snapshot_id']}:{row['source_rank']}"
            )

            if row["existing_pair_id"] is None:
                new_pairs.append((
                    pair_id,
                    row["snapshot_id"],
                    row["source_rank"],
                    assignments[pair_id],
                ))

        db.executemany(
            """
            INSERT INTO pair (
                pair_id,
                snapshot_id,
                source_rank,
                split_tag
            )
            VALUES (?, ?, ?, ?)
            """,
            new_pairs,
        )

        actual_tags = {
            row["pair_id"]: row["split_tag"]
            for row in db.execute(
                "SELECT pair_id, split_tag FROM pair"
            )
        }

        payloads = []

        for row in rows:
            pair_id = (
                f"{row['snapshot_id']}:{row['source_rank']}"
            )

            payload = {
                "pair_id": pair_id,
                "split_tag": actual_tags[pair_id],
                "query": row["query"],
                "query_type": row["query_type"],
                "operation": row["operation"],
                "object": row["object"],
                "constraints": json.loads(
                    row["constraints_json"]
                ),
                "card": {
                    "source_rank": row["source_rank"],
                    "name": row["name"],
                    "profile_url": row["profile_url"],
                    "raw_text": row["raw_text"],
                },
                "context": {
                    "platform": row["platform"],
                    "city": row["city"],
                    "source_url": row["source_url"],
                    "parsed_at": row["parsed_at"],
                },
            }

            payloads.append(payload)

    out_path.parent.mkdir(parents=True, exist_ok=True)

    with out_path.open("w", encoding="utf-8") as fh:
        for payload in payloads:
            fh.write(
                json.dumps(payload, ensure_ascii=False)
                + "\n"
            )

    double_count = sum(
        payload["split_tag"] == "double_check_25"
        for payload in payloads
    )

    total = len(payloads)
    percentage = 100 * double_count / total if total else 0

    print(f"Всего пар: {total}")
    print(f"Новых пар: {len(new_pairs)}")
    print(f"Двойная разметка: {double_count}")
    print(f"Доля двойной разметки: {percentage:.2f}%")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Экспорт выдачи и подготовка пар для разметки/Qwen."
    )

    parser.add_argument("--db", default="pilot.sqlite")

    parser.add_argument(
        "--serp-out",
        type=Path,
        default=Path("result.json"),
    )

    parser.add_argument(
        "--pairs-out",
        type=Path,
        default=Path("pairs.jsonl"),
    )

    parser.add_argument(
        "--ratio",
        type=float,
        default=0.25,
    )

    parser.add_argument(
        "--seed",
        type=int,
        default=42,
    )

    args = parser.parse_args()

    if not Path(args.db).is_file():
        parser.error(f"База данных не найдена: {args.db}")

    if not 0.25 <= args.ratio <= 1:
        parser.error("--ratio должен быть от 0.25 до 1")

    with closing(sqlite3.connect(args.db)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")

        export_serp(db, args.serp_out)

        build_and_export_pairs(
            db,
            args.pairs_out,
            args.ratio,
            args.seed,
        )

    print(f"Готово: {args.serp_out}, {args.pairs_out}")
