
import json
import os
import sqlite3
import unittest

from pathlib import Path
from unittest.mock import patch
from contextlib import closing

from score_cards import score_pair
from storage_adapter import load_jobs, save_annotation
from demo.render_dashboard import score_section


class FakeClient:
    model = "test-model"
    version = "test-model@v1"
    settings = {"options": {"seed": 42}}


def fake_request_stage(
    db, client, stage, data,
    record_id=None, pair=None
):
    if stage == "operation":
        result = {
            "operation_score": "unknown",
            "operation_reason": "Тестовый ответ",
            "operation_evidence": [],
        }

    elif stage == "constraint":
        result = {
            **data["condition"],
            "result": "unknown",
            "reason": "Тестовый ответ",
            "evidence": [],
        }

    else:
        raise AssertionError(f"Неожиданный этап: {stage}")

    return result, 1, json.dumps(result)


class TestStorageAdapter(unittest.TestCase):

    def setUp(self):
        path = Path(os.environ.get("CASE01_TEST_DB", "/tmp/spb-integration.sqlite"))

        if not path.is_file():
            self.skipTest("Нет интеграционной БД")

        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

        with closing(sqlite3.connect(path)) as source:
            source.backup(self.db)

        self.db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        self.db.execute("PRAGMA foreign_keys = ON")

        self.db.execute("DELETE FROM annotation_constraint")
        self.db.execute("DELETE FROM annotation")
        self.db.execute("DELETE FROM llm_attempt")
        self.db.commit()

        self.jobs = load_jobs(self.db)
        self.client = FakeClient()

    def count(self, table):
        return self.db.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

    def score(self, job):
        record_id, sid, pair = job

        with patch(
            "score_cards.request_stage",
            side_effect=fake_request_stage,
        ):
            return score_pair(
                self.db,
                self.client,
                pair,
                record_id,
                sid,
                1,
                annotation_writer=save_annotation,
            )

    def test_load_jobs(self):
        expected = self.count("pair")
        self.assertGreater(expected, 0)
        self.assertEqual(len(self.jobs), expected)

    def test_unique_pairs(self):
        ids = [job[2]["pair_id"] for job in self.jobs]
        self.assertEqual(len(ids), len(set(ids)))

    def test_source_records(self):
        expected = self.db.execute("SELECT COUNT(DISTINCT snapshot_id) FROM pair").fetchone()[0]
        self.assertEqual(self.count("source_record"), expected)

    def test_repeat_load(self):
        before = self.count("source_record")
        load_jobs(self.db)
        self.assertEqual(self.count("source_record"), before)

    def test_parsed_at(self):
        for _, _, pair in self.jobs:
            self.assertTrue(pair["context"]["parsed_at"])

    def test_constraints_format(self):
        for _, _, pair in self.jobs:
            for condition in pair["constraints"]:
                self.assertEqual(
                    set(condition),
                    {"type", "value"},
                )

    def test_save_score(self):
        self.score(self.jobs[0])

        self.assertEqual(self.count("annotation"), 1)
        self.assertEqual(self.count("llm_attempt"), 1)

        kind = self.db.execute(
            "SELECT annotator_kind FROM annotation"
        ).fetchone()[0]

        self.assertEqual(kind, "llm")

    def test_duplicate_score(self):
        self.score(self.jobs[0])
        self.score(self.jobs[0])

        self.assertEqual(self.count("annotation"), 1)
        self.assertEqual(self.count("llm_attempt"), 1)

    def test_save_constraints(self):
        job = next(
            job for job in self.jobs
            if job[2]["constraints"]
        )

        self.score(job)

        self.assertEqual(
            self.count("annotation_constraint"),
            len(job[2]["constraints"]),
        )

    def test_qwen_scores_view(self):
        self.score(self.jobs[0])
        self.assertEqual(self.count("qwen_scores"), 1)

    def test_dashboard_links_score_to_pair(self):
        pair_id = self.jobs[0][2]["pair_id"]
        self.assertIn("пока нет результатов", score_section(self.db, self.client.model))
        self.score(self.jobs[0])
        html = score_section(self.db, self.client.model)
        self.assertIn(f"Пар с валидной оценкой: 1/{len(self.jobs)}.", html)
        self.assertIn(f"<td>{pair_id}</td>", html)
        self.assertIn("<td>unknown</td>", html)
        self.db.execute("UPDATE annotation SET validation_status='retried_valid' WHERE pair_id=?", (pair_id,))
        self.assertIn(f"Пар с валидной оценкой: 1/{len(self.jobs)}.",
                      score_section(self.db, self.client.model))
        self.assertIn("пока нет результатов", score_section(self.db, "qwen3:8b"))

    def test_pair_id_preserved(self):
        job = self.jobs[0]
        self.score(job)

        pair_id = self.db.execute(
            "SELECT pair_id FROM annotation"
        ).fetchone()[0]

        self.assertEqual(pair_id, job[2]["pair_id"])

    def test_ads_excluded(self):
        for _, sid, pair in self.jobs:
            is_ad = self.db.execute("""
                SELECT is_ad
                FROM card
                WHERE snapshot_id = ?
                  AND source_rank = ?
            """, (
                sid,
                pair["card"]["source_rank"],
            )).fetchone()[0]

            self.assertEqual(is_ad, 0)

    def test_integrity(self):
        self.score(self.jobs[0])

        self.assertEqual(
            self.db.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0],
            "ok",
        )

        self.assertEqual(
            self.db.execute(
                "PRAGMA foreign_key_check"
            ).fetchall(),
            [],
        )


if __name__ == "__main__":
    unittest.main()
