"""Независимый расчёт по исходным результатам и проверки обновления SQLite."""
import argparse
import itertools
import json
import sqlite3
import tempfile
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from analyze import METADATA, ROOT, connect, update

FIRST = ROOT / "data/first_slice/snapshots/yandex/2026-12-20"
SECOND = ROOT / "data/repeat_slice/snapshots/yandex/2026-12-21"


def reference(sources):
    types = {x["query"]: x["query_type"] for x in json.loads(METADATA.read_text(encoding="utf-8"))}
    counts = {}
    seen = {}
    for batch, folder in sources:
        manifest = folder / "experiment.json"
        cohort = json.loads(manifest.read_text(encoding="utf-8"))["anchor_date"] if manifest.exists() else None
        results = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        journal = {row["query"]: row for row in map(json.loads, (folder / "downloads.jsonl").read_text(
            encoding="utf-8").splitlines())}
        for query, row in results.items():
            status = row["status"]
            organic = row["top5"]
            profiles = set()
            for card in organic:
                url = urlsplit(card["profile_url"])
                profiles.add((url.scheme.lower(), url.netloc.lower(), url.path.rstrip("/") or "/"))
            key = batch, types.get(query, "unclassified")
            counts.setdefault(key, Counter()).update(
                observed=1, ok=status == "ok", empty=status == "empty",
                short=status == "ok" and 1 <= len(organic) <= 4,
                ads_only=status == "ok" and not organic,
                download=status not in {"ok", "empty", "parse_error"},
                parse=status == "parse_error", organic=len(organic), ads=len(row["ads"]),
                duplicates=len(organic) - len(profiles),
            )
            if status in {"ok", "empty"}:
                key = (query, row["city"], journal[query]["category"], row["source_url"], cohort)
                seen.setdefault(key, []).append((batch, profiles))
    counters = sorted((*key, *row.values()) for key, row in counts.items())
    overlaps = sorted((left, right, key[0], len(a & b), len(a | b))
                      for key, rounds in seen.items()
                      for (left, a), (right, b) in itertools.combinations(sorted(rounds), 2))
    return counters, overlaps


def read_metrics(db):
    return (db.execute("SELECT * FROM serp_counter ORDER BY batch_id, query_type").fetchall(),
            db.execute("SELECT * FROM serp_overlap ORDER BY batch_a, batch_b, query").fetchall())


def fixture(folder, mode, variants):
    folder.mkdir(parents=True, exist_ok=True)
    records, journal = {}, []
    for query, (status, ids, ads) in variants.items():
        def cards(values, start=1):
            return [{"source_rank": rank, "name": f"Тест {rank}",
                     "profile_url": f"https://uslugi.yandex.ru/profile/{value}", "raw_text": "Тест"}
                    for rank, value in enumerate(values, start)]

        row = dict(city="Санкт-Петербург", source_url=f"https://uslugi.yandex.ru/test/{query}",
                   parsed_at=f"{folder.name}T09:00:00Z", status=status)
        records[query] = dict(row, top5=cards(ids), ads=cards(ads, len(ids) + 1))
        journal.append(dict(row, query=query, platform_id="yandex", source_kind="search",
                            category="Тесты", round_date=folder.name, mode=mode))
    (folder / "result.json").write_text(json.dumps(records), encoding="utf-8")
    (folder / "downloads.jsonl").write_text("\n".join(map(json.dumps, journal)), encoding="utf-8")


class AnalyticsTest(unittest.TestCase):
    def assert_reference(self, db, sources, provenance):
        self.assertEqual(read_metrics(db), reference(sources))
        with closing(connect(":memory:")) as full:
            update(full, sources, provenance, rebuild=True)
            self.assertEqual(read_metrics(db), read_metrics(full))
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_archive(self):
        sources = [(FIRST.name, FIRST), (SECOND.name, SECOND)]
        with closing(connect(":memory:")) as db:
            self.assertEqual(update(db, sources[:1], "snapshot"), 24)
            # Во время добавления разрешено читать только вход новой партии.
            open_file = Path.open

            def only_new(path, *args, **kwargs):
                if FIRST in path.parents or path.suffix == ".html":
                    raise AssertionError(f"Повторное чтение {path}")
                return open_file(path, *args, **kwargs)

            with patch.object(Path, "open", only_new):
                self.assertEqual(update(db, sources[1:], "snapshot"), 8)
            self.assertEqual(update(db, sources, "snapshot"), 0)
            self.assert_reference(db, sources, "snapshot")
            self.assertEqual(db.execute("SELECT count(*) FROM serp_jaccard").fetchone(), (8,))

    def test_replays_and_correction(self):
        with tempfile.TemporaryDirectory() as work, closing(connect(":memory:")) as db:
            folders = [Path(work) / label / "replays/yandex/2000-01-01" for label in "abc"]
            sources = list(zip("abc", folders))
            fixture(folders[0], "replay", {"q": ("ok", ["1", "1/?ref=test", "2"], []),
                                           "empty": ("empty", [], []), "net": ("network_error", [], [])})
            fixture(folders[1], "replay", {"q": ("ok", ["2", "3"], ["ad"]),
                                           "empty": ("empty", [], []), "parse": ("parse_error", [], [])})
            fixture(folders[2], "replay", {"q": ("empty", [], []), "only_ads": ("ok", [], ["ad"]),
                                           "denied": ("http_429", [], [])})
            for source in sources:
                update(db, [source], "replay")
            self.assert_reference(db, sources, "replay")
            self.assertEqual(db.execute("SELECT jaccard FROM serp_jaccard WHERE query='empty'").fetchone(),
                             (None,))
            self.assertEqual(db.execute("SELECT jaccard FROM serp_jaccard WHERE batch_a='a' AND batch_b='b'"
                                        " AND query='q'").fetchone(), (1 / 3,))
            self.assertRaises(ValueError, update, db, sources[:1], "snapshot")
            before = read_metrics(db)
            missing = Path(work) / "missing/2000-01-01"
            with self.assertRaises(OSError):
                update(db, [sources[0], ("missing", missing)], "replay", rebuild=True)
            self.assertEqual(before, read_metrics(db))
            fixture(folders[1], "replay", {"q": ("ok", ["1"], [])})
            update(db, sources[1:2], "replay")
            self.assert_reference(db, sources, "replay")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM serp_overlap WHERE query='empty'").fetchone(),
                             (0,))

    def test_provenance(self):
        with tempfile.TemporaryDirectory() as work, closing(connect(":memory:")) as db:
            source = Path(work) / FIRST.name
            row = next(iter(json.loads((FIRST / "result.json").read_text(encoding="utf-8")).values()))
            query = next(iter(json.loads((FIRST / "result.json").read_text(encoding="utf-8"))))
            fixture(source, "replay", {query: ("empty", [], [])})
            journal = json.loads((source / "downloads.jsonl").read_text(encoding="utf-8"))
            journal.update(source_url=row["source_url"], category=json.loads(
                (FIRST / "downloads.jsonl").read_text(encoding="utf-8").splitlines()[0])["category"])
            (source / "downloads.jsonl").write_text(json.dumps(journal), encoding="utf-8")
            replay = json.loads((source / "result.json").read_text(encoding="utf-8"))
            replay[query]["source_url"] = row["source_url"]
            (source / "result.json").write_text(json.dumps(replay), encoding="utf-8")
            update(db, [("historical", FIRST)], "snapshot")
            update(db, [("test", source)], "replay")
            self.assertEqual(read_metrics(db)[1], [])

    def test_experiment_dates(self):
        with tempfile.TemporaryDirectory() as work, closing(connect(":memory:")) as db:
            folders = [Path(work) / label / "replays/yandex/2026-12-22" for label in "abc"]
            sources = list(zip("abc", folders))
            for folder in folders:
                fixture(folder, "replay", {"q": ("ok", ["1"], [])})
            for folder, offset, date in ((folders[1], 7, "2026-12-29"), (folders[2], 14, "2027-01-05")):
                (folder / "experiment.json").write_text(json.dumps({
                    "actual_date": folder.name, "anchor_date": "2026-12-22",
                    "experiment_date": date, "offset_days": offset,
                }), encoding="utf-8")
            for source in sources:
                self.assertEqual(update(db, [source], "replay"), 1)
            self.assertEqual(update(db, sources, "replay"), 0)
            self.assert_reference(db, sources, "replay")
            self.assertEqual(db.execute("""
                SELECT round_date, experiment_date, offset_days
                FROM serp_batch JOIN serp_experiment USING (batch_id) ORDER BY offset_days
                """).fetchall(), [("2026-12-22", "2026-12-29", 7), ("2026-12-22", "2027-01-05", 14)])
            self.assertEqual(db.execute("SELECT batch_a,batch_b,jaccard FROM serp_jaccard").fetchall(),
                             [("b", "c", 1.0)])
            manifest = folders[2] / "experiment.json"
            original = json.loads(manifest.read_text(encoding="utf-8"))
            for invalid in (dict(original, actual_date="2027-01-05"), dict(original, offset_days=15)):
                manifest.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(ValueError):
                    update(db, sources[2:], "replay")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM serp_experiment").fetchone(), (2,))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--replays", nargs="+", help="Проверить также реплеи парсера ID=каталог")
    parser.add_argument("--archive", nargs="+", type=Path, help="Сверить полный доступный архив")
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(AnalyticsTest)
    if args.replays:
        def parser_replays():
            sources = [(key, Path(path)) for key, path in (spec.split("=", 1) for spec in args.replays)]
            with closing(connect(":memory:")) as db:
                for source in sources:
                    update(db, [source], "replay")
                AnalyticsTest().assert_reference(db, sources, "replay")
                experiment = db.execute("""
                    SELECT round_date, experiment_date, offset_days, n_scenarios, n_empty_organic, n_short_top5
                    FROM serp_batch_summary JOIN serp_experiment USING (batch_id) ORDER BY offset_days
                """).fetchall()
                if experiment:
                    case = AnalyticsTest()
                    case.assertEqual([row[2:] for row in experiment], [(7, 100, 10, 20), (14, 100, 20, 20)])
                    case.assertEqual(db.execute("""
                        SELECT COUNT(*),COUNT(jaccard) FROM serp_jaccard
                        WHERE batch_a='experiment-d07' AND batch_b='experiment-d14'
                    """).fetchone(), (100, 90))

        suite.addTest(unittest.FunctionTestCase(parser_replays))
    if args.archive:
        def all_snapshots():
            sources = [(folder.name, folder) for folder in args.archive]
            with closing(connect(":memory:")) as db:
                for source in sources:
                    update(db, [source], "snapshot")
                AnalyticsTest().assert_reference(db, sources, "snapshot")

        suite.addTest(unittest.FunctionTestCase(all_snapshots))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
