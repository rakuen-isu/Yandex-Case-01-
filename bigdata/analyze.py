"""Инкрементальная аналитика Яндекса по result.json и downloads.jsonl."""
import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "storage"))

from parser.check_snapshot import (FIELDS, check, check_attempt, check_cards, unique_keys)
from storage.import_snapshot import map_status
from storage.url_utils import normalize_url

METADATA = ROOT / "data/first_slice/scenario_metadata.json"
SCHEMA = Path(__file__).with_name("schema.sql")
COUNTER_SQL = """
INSERT INTO serp_counter
SELECT batch_id, query_type, COUNT(*),
       SUM(status='ok'), SUM(status='empty'),
       SUM(status='ok' AND organic BETWEEN 1 AND 4),
       SUM(status='ok' AND organic=0),
       SUM(status='download_error'), SUM(status='parse_error'),
       SUM(organic), SUM(ads), SUM(organic-json_array_length(profiles))
FROM serp_fact WHERE batch_id=?
GROUP BY batch_id, query_type
"""
OVERLAP_SQL = """
INSERT INTO serp_overlap
SELECT min(a.batch_id, b.batch_id), max(a.batch_id, b.batch_id), a.query,
       (SELECT COUNT(*) FROM json_each(a.profiles) AS x
        JOIN json_each(b.profiles) AS y ON x.value=y.value),
       (SELECT COUNT(*) FROM (
            SELECT value FROM json_each(a.profiles)
            UNION SELECT value FROM json_each(b.profiles)
        ))
FROM serp_fact AS a
JOIN serp_fact AS b USING (query, city, category, source_url)
JOIN serp_batch AS ba ON ba.batch_id=a.batch_id
JOIN serp_batch AS bb ON bb.batch_id=b.batch_id AND ba.provenance=bb.provenance
LEFT JOIN serp_experiment AS ea ON ea.batch_id=a.batch_id
LEFT JOIN serp_experiment AS eb ON eb.batch_id=b.batch_id
WHERE a.batch_id=? AND b.batch_id<>a.batch_id
  AND ea.anchor_date IS eb.anchor_date
  AND a.status IN ('ok','empty') AND b.status IN ('ok','empty')
"""


def scenario_types():
    return {row["query"]: row["query_type"] for row in json.loads(METADATA.read_text(encoding="utf-8"))}


def batch_files(folder):
    check(not (folder / "pending.json").exists(), f"{folder}: незавершённая попытка")
    check(date.fromisoformat(folder.name).isoformat() == folder.name, f"{folder}: неверная дата")
    result_bytes = (folder / "result.json").read_bytes()
    log_bytes = (folder / "downloads.jsonl").read_bytes()
    check(not (folder / "pending.json").exists(), f"{folder}: незавершённая попытка")
    return result_bytes, log_bytes


def read_batch(folder, provenance, query_types, result_bytes, log_bytes):
    results = json.loads(result_bytes, object_pairs_hook=unique_keys)
    check(isinstance(results, dict) and results, f"{folder}: нужен непустой словарь")
    attempts = {}
    for line in log_bytes.splitlines():
        if not line.strip():
            continue
        entry = json.loads(line, object_pairs_hook=unique_keys)
        # Исторический архив может храниться отдельно от HTML.
        check_attempt(folder, entry, verify_raw=False)
        mode = entry.get("mode")
        platform = entry.get("platform_id")
        check(platform == "yandex" and entry.get("source_kind") == "search",
              f"{folder}: нужен поисковый срез Яндекса")
        check(entry.get("round_date") == folder.name, f"{folder}: дата не сходится с журналом")
        host = urlsplit(entry["source_url"]).hostname
        if provenance == "snapshot":
            check(mode == "online" or (mode == "import" and entry.get("date_source") == "capture"),
                  f"{folder}: нужна установленная дата сбора")
            check(host == "uslugi.yandex.ru", f"{folder}: нужен URL Яндекса")
        else:
            check(mode == "replay", f"{folder}: нужен журнал режима --replay")
        check(isinstance(entry.get("category"), str) and entry["category"], f"{folder}: нужна категория")
        attempts[entry["query"]] = entry
    check(results.keys() == attempts.keys(), f"{folder}: журнал и результат расходятся")
    rows = []
    for query, record in results.items():
        check(isinstance(record, dict) and set(record) == FIELDS, f"{query}: поля §7.1")
        entry = attempts[query]
        for field in ("city", "parsed_at", "status", "source_url"):
            check(record[field] == entry[field], f"{query}: расходится {field}")
        check_cards(query, record, ())
        organic = record["top5"]
        profiles = sorted({normalize_url(card["profile_url"]) for card in organic})
        rows.append((query, record["city"], entry["category"], record["source_url"],
                     query_types.get(query, "unclassified"), map_status(record["status"]),
                     len(organic), len(record["ads"]), json.dumps(profiles, ensure_ascii=False)))
    return rows


def experiment_info(folder, provenance, raw):
    if raw is None:
        return None
    check(provenance == "replay", f"{folder}: условные даты допустимы только для реплея")
    meta = json.loads(raw, object_pairs_hook=unique_keys)
    check(isinstance(meta, dict) and set(meta) == {"actual_date", "anchor_date", "experiment_date", "offset_days"},
          f"{folder}: неверный формат experiment.json")
    check(meta["actual_date"] == folder.name, f"{folder}: не совпадает фактическая дата запуска")
    anchor = date.fromisoformat(meta["anchor_date"])
    condition = date.fromisoformat(meta["experiment_date"])
    offset = meta["offset_days"]
    check(meta["anchor_date"] == anchor.isoformat() and meta["experiment_date"] == condition.isoformat(),
          f"{folder}: даты эксперимента должны иметь формат YYYY-MM-DD")
    check(type(offset) is int and offset > 0 and offset == (condition - anchor).days,
          f"{folder}: условный интервал расходится с датой")
    return anchor.isoformat(), condition.isoformat(), offset


def update(db, sources, provenance, rebuild=False):
    """Пересчитывает счётчики только изменённых партий и связи с ними."""
    query_types = scenario_types()
    types_version = json.dumps(query_types, sort_keys=True).encode()
    changed = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        if rebuild:
            db.execute("DELETE FROM serp_batch WHERE provenance=?", (provenance,))
        for batch_id, folder in sources:
            result_bytes, log_bytes = batch_files(folder)
            manifest = folder / "experiment.json"
            experiment_bytes = manifest.read_bytes() if manifest.exists() else None
            fingerprint = hashlib.sha256(b"\0".join(
                (result_bytes, log_bytes, types_version, experiment_bytes or b""))).hexdigest()
            old = db.execute("SELECT provenance, round_date, fingerprint FROM serp_batch WHERE batch_id=?",
                             (batch_id,)).fetchone()
            if old:
                check(old[:2] == (provenance, folder.name), f"{batch_id}: изменилось происхождение партии")
                if old[2] == fingerprint:
                    continue
            rows = read_batch(folder, provenance, query_types, result_bytes, log_bytes)
            experiment = experiment_info(folder, provenance, experiment_bytes)
            if old:
                db.execute("DELETE FROM serp_batch WHERE batch_id=?", (batch_id,))
            db.execute("INSERT INTO serp_batch VALUES (?, ?, ?, ?)",
                       (batch_id, provenance, folder.name, fingerprint))
            if experiment:
                db.execute("INSERT INTO serp_experiment VALUES (?, ?, ?, ?)", (batch_id, *experiment))
            db.executemany("INSERT INTO serp_fact VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           ((batch_id, *row) for row in rows))
            db.execute(COUNTER_SQL, (batch_id,))
            db.execute(OVERLAP_SQL, (batch_id,))
            changed += len(rows)
    return changed


def connect(path):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA.read_text(encoding="utf-8"))
    return db


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--replay", action="store_true", help="Явно пометить партии как тестовые")
    parser.add_argument("--rebuild", action="store_true", help="Пересобрать выбранный вид данных из полного списка")
    parser.add_argument("sources", nargs="+", help="Снимки: путь к YYYY-MM-DD. Реплеи: ID=путь к YYYY-MM-DD")
    args = parser.parse_args()
    provenance = "replay" if args.replay else "snapshot"
    sources = []
    for spec in args.sources:
        if args.replay:
            batch_id, sep, path = spec.partition("=")
            if not (batch_id and sep and path):
                parser.error("Для реплея нужен аргумент ID=путь")
        else:
            path = spec
            batch_id = "yandex:" + Path(path).name
        sources.append((batch_id, Path(path)))
    if len({key for key, _ in sources}) != len(sources):
        parser.error("Повтор ID партии")
    try:
        with closing(connect(args.db)) as db:
            changed = update(db, sources, provenance, args.rebuild)
            print(f"{provenance}: обработано {changed} наблюдений")
    except (OSError, KeyError, TypeError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
