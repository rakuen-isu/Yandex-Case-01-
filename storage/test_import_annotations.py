
import copy
import json
import sqlite3
import tempfile
import unittest

from pathlib import Path
from import_annotations import import_annotation


class TestImportAnnotations(unittest.TestCase):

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
                query, query_type, operation,
                object, constraints_json
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                "Установка смесителя Grohe",
                "object_or_brand",
                "установка",
                "смеситель",
                json.dumps([
                    {
                        "key": "brand",
                        "value": "Grohe",
                    }
                ]),
            ),
        )

        cursor = self.db.execute(
            """
            INSERT INTO snapshot (
                query, platform, city, category,
                source_url, round_date, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "Установка смесителя Grohe",
                "Яндекс Исполнители",
                "Санкт-Петербург",
                "Сантехника",
                "https://example.org/search",
                "2026-12-20",
                "ok",
            ),
        )

        sid = cursor.lastrowid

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
                1,
                1,
                0,
                "https://example.org/profile/1",
                "https://example.org/profile/1",
                "Мастер A",
                "Установка смесителей Grohe",
            ),
        )

        self.pair_id = f"{sid}:1"

        self.db.execute(
            """
            INSERT INTO pair (
                pair_id, snapshot_id,
                source_rank, split_tag
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                self.pair_id,
                sid,
                1,
                "double_check_25",
            ),
        )

        self.db.commit()

        self.record = {
            "pair_id": self.pair_id,
            "annotator_id": "human_a",
            "annotator_kind": "human",
            "rubric_version": "1.1",
            "operation_score": "2",
            "operation_evidence": [
                {
                    "path": "card.raw_text",
                    "quote": "Установка смесителей",
                }
            ],
            "operation_reason": "Услуга совпадает",
            "full_match": "exact",
            "constraints": [
                {
                    "constraint_key": "brand",
                    "expected_value": "Grohe",
                    "result": "yes",
                    "evidence": [
                        {
                            "path": "card.raw_text",
                            "quote": "Grohe",
                        }
                    ],
                    "reason": "Бренд указан",
                }
            ],
        }

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def save(self, record):
        with self.db:
            return import_annotation(
                self.db,
                record,
            )

    def count(self, table):
        return self.db.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

    def test_import_human(self):
        result = self.save(self.record)

        self.assertEqual(result, "inserted")
        self.assertEqual(self.count("annotation"), 1)
        self.assertEqual(
            self.count("annotation_constraint"), 1
        )

        row = self.db.execute(
            "SELECT * FROM annotation"
        ).fetchone()

        self.assertEqual(row["annotator_kind"], "human")
        self.assertEqual(row["operation_score"], "2")
        self.assertEqual(row["full_match"], "exact")
        self.assertEqual(row["validation_status"], "manual")

    def test_duplicate(self):
        self.save(self.record)

        result = self.save(self.record)

        self.assertEqual(result, "skipped")
        self.assertEqual(self.count("annotation"), 1)
        self.assertEqual(
            self.count("annotation_constraint"), 1
        )

    def test_two_annotators(self):
        self.save(self.record)

        second = copy.deepcopy(self.record)
        second["annotator_id"] = "human_b"
        second["operation_score"] = "1"
        second["full_match"] = "not_exact"

        self.save(second)

        self.assertEqual(self.count("annotation"), 2)

        rows = self.db.execute(
            """
            SELECT annotator_id, operation_score
            FROM annotation
            ORDER BY annotator_id
            """
        ).fetchall()

        self.assertEqual(
            [tuple(row) for row in rows],
            [
                ("human_a", "2"),
                ("human_b", "1"),
            ],
        )

    def test_gold(self):
        self.save(self.record)

        gold = copy.deepcopy(self.record)
        gold["annotator_id"] = "gold"
        gold["annotator_kind"] = "gold"

        self.save(gold)

        self.assertEqual(self.count("annotation"), 2)

        row = self.db.execute(
            """
            SELECT annotator_kind
            FROM annotation
            WHERE annotator_id = 'gold'
            """
        ).fetchone()

        self.assertEqual(row[0], "gold")

    def test_unknown_pair(self):
        record = copy.deepcopy(self.record)
        record["pair_id"] = "999:1"

        with self.assertRaises(ValueError):
            self.save(record)

        self.assertEqual(self.count("annotation"), 0)

    def test_invalid_score(self):
        record = copy.deepcopy(self.record)
        record["operation_score"] = "3"

        with self.assertRaises(ValueError):
            self.save(record)

    def test_invalid_quote(self):
        record = copy.deepcopy(self.record)

        record["operation_evidence"][0]["quote"] = (
            "Несуществующая цитата"
        )

        with self.assertRaises(ValueError):
            self.save(record)

        self.assertEqual(self.count("annotation"), 0)

    def test_missing_constraint(self):
        record = copy.deepcopy(self.record)
        record["constraints"] = []

        with self.assertRaises(ValueError):
            self.save(record)

    def test_wrong_expected_value(self):
        record = copy.deepcopy(self.record)

        record["constraints"][0]["expected_value"] = (
            "Bosch"
        )

        with self.assertRaises(ValueError):
            self.save(record)

    def test_invalid_full_match(self):
        record = copy.deepcopy(self.record)
        record["full_match"] = "not_exact"

        with self.assertRaises(ValueError):
            self.save(record)

    def test_unknown_constraint(self):
        record = copy.deepcopy(self.record)

        record["constraints"][0]["result"] = "unknown"
        record["constraints"][0]["evidence"] = []
        record["constraints"][0]["reason"] = (
            "Недостаточно информации"
        )
        record["full_match"] = "unknown"

        self.save(record)

        row = self.db.execute(
            "SELECT full_match FROM annotation"
        ).fetchone()

        self.assertEqual(row[0], "unknown")

    def test_conflict(self):
        self.save(self.record)

        record = copy.deepcopy(self.record)
        record["operation_reason"] = "Другая оценка"

        with self.assertRaises(ValueError):
            self.save(record)

        self.assertEqual(self.count("annotation"), 1)

        row = self.db.execute(
            "SELECT operation_reason FROM annotation"
        ).fetchone()

        self.assertEqual(row[0], "Услуга совпадает")

    def test_rollback(self):
        invalid = copy.deepcopy(self.record)
        invalid["pair_id"] = "999:1"

        with self.assertRaises(ValueError):
            with self.db:
                import_annotation(
                    self.db,
                    self.record,
                )

                import_annotation(
                    self.db,
                    invalid,
                )

        self.assertEqual(self.count("annotation"), 0)
        self.assertEqual(
            self.count("annotation_constraint"), 0
        )

    def test_foreign_keys(self):
        self.save(self.record)

        errors = self.db.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
