import json
import sqlite3
import tempfile
import unittest

from pathlib import Path
from export import export_serp, build_and_export_pairs


class TestExport(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

        self.db = sqlite3.connect(
            self.root / "test.sqlite"
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")

        schema = Path(__file__).parent / "schema.sql"

        self.db.executescript(
            schema.read_text(encoding="utf-8")
        )

        self.db.execute(
            """
            INSERT INTO scenario (
                query, query_type, operation, object
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                "Услуги сантехника",
                "general_service",
                "услуги",
                "сантехника",
            ),
        )

        self.db.commit()

        self.pairs_path = self.root / "pairs.jsonl"
        self.serp_path = self.root / "result.json"

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def add_snapshot(
        self,
        date,
        organic=5,
        ads=0,
        platform="Яндекс Исполнители",
    ):
        cursor = self.db.execute(
            """
            INSERT INTO snapshot (
                query, platform, city, category,
                source_url, round_date, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "Услуги сантехника",
                platform,
                "Санкт-Петербург",
                "Сантехника",
                "https://example.org/search",
                date,
                "ok",
            ),
        )

        sid = cursor.lastrowid

        for i in range(1, organic + ads + 1):
            is_ad = int(i > organic)
            url = f"https://example.org/profile/{i}"

            self.db.execute(
                """
                INSERT INTO card (
                    snapshot_id, source_rank,
                    organic_rank, is_ad,
                    profile_url, profile_url_norm,
                    name, raw_text
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    i,
                    None if is_ad else i,
                    is_ad,
                    url,
                    url,
                    f"Мастер {i}",
                    "Услуги сантехника",
                ),
            )

        self.db.commit()

    def export_pairs(self, seed=42):
        build_and_export_pairs(
            self.db,
            self.pairs_path,
            seed=seed,
        )

        return [
            json.loads(line)
            for line in self.pairs_path.read_text(
                encoding="utf-8"
            ).splitlines()
        ]

    def get_tags(self):
        return {
            row["pair_id"]: row["split_tag"]
            for row in self.db.execute(
                "SELECT pair_id, split_tag FROM pair"
            )
        }

    def test_rounding(self):
        self.add_snapshot("2026-12-20", organic=5)
        self.add_snapshot("2026-12-21", organic=4)

        pairs = self.export_pairs()

        selected = sum(
            p["split_tag"] == "double_check_25"
            for p in pairs
        )

        self.assertEqual(len(pairs), 9)
        self.assertEqual(selected, 3)

    def test_repeat_export(self):
        self.add_snapshot("2026-12-20")

        first = self.export_pairs()
        old_tags = self.get_tags()

        second = self.export_pairs()

        self.assertEqual(first, second)
        self.assertEqual(old_tags, self.get_tags())
        self.assertEqual(len(old_tags), 5)

    def test_incremental(self):
        self.add_snapshot("2026-12-20", organic=5)

        self.export_pairs()
        old_tags = self.get_tags()

        self.add_snapshot("2026-12-21", organic=4)

        pairs = self.export_pairs()
        new_tags = self.get_tags()

        for pid, tag in old_tags.items():
            self.assertEqual(new_tags[pid], tag)

        selected = sum(
            p["split_tag"] == "double_check_25"
            for p in pairs
        )

        self.assertEqual(len(pairs), 9)
        self.assertEqual(selected, 3)

    def test_different_seed(self):
        self.add_snapshot("2026-12-20")

        self.export_pairs(seed=42)
        old_tags = self.get_tags()

        self.export_pairs(seed=100)

        self.assertEqual(old_tags, self.get_tags())

    def test_json_matches_database(self):
        self.add_snapshot("2026-12-20")

        pairs = self.export_pairs()
        tags = self.get_tags()

        for pair in pairs:
            self.assertEqual(
                pair["split_tag"],
                tags[pair["pair_id"]],
            )

    def test_ads_excluded(self):
        self.add_snapshot(
            "2026-12-20",
            organic=5,
            ads=3,
        )

        pairs = self.export_pairs()

        self.assertEqual(len(pairs), 5)

        for pair in pairs:
            self.assertLessEqual(
                pair["card"]["source_rank"], 5
            )

    def test_serp_ads(self):
        self.add_snapshot(
            "2026-12-20",
            organic=3,
            ads=2,
        )

        export_serp(self.db, self.serp_path)

        results = json.loads(
            self.serp_path.read_text(encoding="utf-8")
        )

        snapshot = results["Услуги сантехника"][0]

        self.assertEqual(len(snapshot["top5"]), 5)
        self.assertEqual(len(snapshot["ads"]), 2)

        self.assertIsNone(snapshot["top5"][3])
        self.assertIsNone(snapshot["top5"][4])

        for ad in snapshot["ads"]:
            self.assertEqual(ad["is_ad"], 1)
            self.assertIsNone(ad["organic_rank"])

    def test_stratification(self):
        self.add_snapshot(
            "2026-12-20",
            organic=5,
        )

        self.add_snapshot(
            "2026-12-20",
            organic=5,
            platform="2ГИС",
        )

        pairs = self.export_pairs()

        for platform in ("Яндекс Исполнители", "2ГИС"):
            group = [
                p for p in pairs
                if p["context"]["platform"] == platform
            ]

            selected = sum(
                p["split_tag"] == "double_check_25"
                for p in group
            )

            self.assertEqual(len(group), 5)
            self.assertEqual(selected, 2)

    def test_empty_database(self):
        pairs = self.export_pairs()

        self.assertEqual(pairs, [])
        self.assertEqual(self.get_tags(), {})


if __name__ == "__main__":
    unittest.main()