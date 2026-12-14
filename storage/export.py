"""Экспорт снимков (раздел 7.1) и подготовленных пар (раздел 7.2) с воспроизводимым разбиением на выборку 25%."""
import argparse
import json
import random
import sqlite3
from contextlib import closing
from pathlib import Path


def export_serp(db: sqlite3.Connection, out_path: Path):
    results = {}
    snapshots = db.execute(
        """
        SELECT id, query, platform, city, category, source_url, round_date, round_tag, fetched_at, status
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
            SELECT source_rank, organic_rank, name, profile_url, profile_url_norm, raw_text, is_ad
            FROM card WHERE snapshot_id=? ORDER BY source_rank
            """,
            (sid,),
        )
        item["top5"] = [None] * 5 if item["status"] in ("ok", "empty") else None
        item["ads"] = []
        for card in map(dict, cards):
            if card["is_ad"]:
                item["ads"].append(card)
            else:
                item["top5"][card["organic_rank"] - 1] = card
        results.setdefault(query, []).append(item)

    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


def build_and_export_pairs(
    db: sqlite3.Connection,
    out_path: Path,
    double_check_ratio: float = 0.25,
    seed: int = 42,
):
    rows = db.execute(
        """
        SELECT s.id AS snapshot_id, s.query, s.platform, s.city, s.source_url, s.fetched_at,
               sc.query_type, sc.operation, sc.object, sc.constraints_json,
               c.source_rank, c.name, c.profile_url, c.raw_text
        FROM card c
        JOIN snapshot s ON s.id = c.snapshot_id
        JOIN scenario sc ON sc.query = s.query
        WHERE c.is_ad = 0 AND s.status = 'ok'
        ORDER BY s.id, c.source_rank
        """
    ).fetchall()

    # Стратифицированная выборка >=25% по (platform, query_type) с фиксированным seed
    by_stratum = {}
    for r in rows:
        by_stratum.setdefault((r["platform"], r["query_type"]), []).append(f"{r['snapshot_id']}:{r['source_rank']}")

    rng = random.Random(seed)
    double_check_ids = set()
    for _, pids in sorted(by_stratum.items()):
        k = max(1, int(round(len(pids) * double_check_ratio))) if pids else 0
        double_check_ids.update(rng.sample(pids, min(k, len(pids))))

    with db, out_path.open("w", encoding="utf-8") as fh:
        for r in rows:
            pair_id = f"{r['snapshot_id']}:{r['source_rank']}"
            split_tag = "double_check_25" if pair_id in double_check_ids else "main"
            db.execute(
                """
                INSERT OR IGNORE INTO pair(pair_id, snapshot_id, source_rank, split_tag)
                VALUES(?, ?, ?, ?)
                """,
                (pair_id, r["snapshot_id"], r["source_rank"], split_tag),
            )
            payload = {
                "pair_id": pair_id,
                "split_tag": split_tag,
                "query": r["query"],
                "query_type": r["query_type"],
                "operation": r["operation"],
                "object": r["object"],
                "constraints": json.loads(r["constraints_json"]),
                "card": {
                    "source_rank": r["source_rank"],
                    "name": r["name"],
                    "profile_url": r["profile_url"],
                    "raw_text": r["raw_text"],
                },
                "context": {
                    "platform": r["platform"],
                    "city": r["city"],
                    "source_url": r["source_url"],
                    "parsed_at": r["fetched_at"],
                },
            }
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Экспорт выдачи и подготовка пар для разметки/Qwen.")
    parser.add_argument("--db", default="pilot.sqlite")
    parser.add_argument("--serp-out", type=Path, default=Path("result.json"))
    parser.add_argument("--pairs-out", type=Path, default=Path("pairs.jsonl"))
    parser.add_argument("--ratio", type=float, default=0.25)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    with closing(sqlite3.connect(args.db)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON;")
        export_serp(db, args.serp_out)
        build_and_export_pairs(db, args.pairs_out, args.ratio, args.seed)
    print(f"Готово: {args.serp_out}, {args.pairs_out}")