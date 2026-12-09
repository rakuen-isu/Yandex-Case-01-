"""Экспорт результатов по запросам, без исходного HTML."""
import json
import sqlite3
import sys
from contextlib import closing

with closing(sqlite3.connect(sys.argv[1])) as db:
    db.row_factory = sqlite3.Row
    results = {}
    for row in db.execute("SELECT id,query,platform,city,category,source_url,round_date,fetched_at,status FROM snapshot ORDER BY id"):
        item = dict(row)
        query = item.pop("query")
        cards = db.execute("SELECT source_rank,organic_rank,name,profile_url,raw_text,is_ad FROM card WHERE snapshot_id=? ORDER BY source_rank", (item.pop("id"),))
        item["top5"] = [None] * 5 if item["status"] in ("ok", "empty") else None
        item["ads"] = []
        for card in map(dict, cards):
            if card["is_ad"]:
                item["ads"].append(card)
            else:
                item["top5"][card["organic_rank"] - 1] = card
        results.setdefault(query, []).append(item)
    print(json.dumps(results, ensure_ascii=False, indent=2))
