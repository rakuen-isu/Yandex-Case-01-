import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import run_scoring
from score_cards import score_pair
from storage_adapter import load_jobs, save_annotation

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
HAS_DASHBOARD = (ROOT / "demo/render_dashboard.py").is_file()
if HAS_DASHBOARD:
    from importlib.util import module_from_spec, spec_from_file_location
    spec = spec_from_file_location("render_dashboard", ROOT / "demo/render_dashboard.py")
    dashboard = module_from_spec(spec)
    spec.loader.exec_module(dashboard)


def fixture(db):
    """Два снимка, три пары, рекламная карточка и две разные даты сбора/разбора."""
    db.executescript((ROOT / "storage/schema.sql").read_text(encoding="utf-8"))
    db.executescript("""
        INSERT INTO scenario (query, query_type, operation, object, constraints_json)
        VALUES ('Сантехник на дом', 'constrained', 'вызов', 'сантехник',
                '[{"key":"home_visit","value":"на дом"}]'),
               ('Установка ванны', 'specific_operation', 'установка', 'ванна', '[]');
        INSERT INTO snapshot (id, query, platform, city, category, source_url, round_date, status)
        VALUES (1,'Сантехник на дом','Яндекс Исполнители','СПб','Сантехника',
                'https://example.org/1','2026-12-20','ok'),
               (2,'Установка ванны','2ГИС','СПб','Сантехника',
                'https://example.org/2','2026-12-21','ok');
        INSERT INTO log (snapshot_id, at, stage, status, message)
        VALUES (1,'2026-12-22T00:01:00Z','parse','ok',''),
               (2,'2026-12-22T00:02:00Z','parse','ok','');
        INSERT INTO card VALUES
            (1,1,NULL,1,'https://example.org/ad','ad','Реклама','Реклама'),
            (1,2,1,0,'https://example.org/a','a','А','Вызов сантехника на дом'),
            (1,3,2,0,'https://example.org/b','b','Б','Замена труб'),
            (2,1,1,0,'https://example.org/c','c','В','Установка ванны');
        INSERT INTO pair (pair_id, snapshot_id, source_rank)
        VALUES ('1:2',1,2), ('1:3',1,3), ('2:1',2,1);
    """)


class TestDryRun(unittest.TestCase):
    def test_read_only_with_and_without_schema(self):
        for installed in (False, True):
            with self.subTest(installed=installed), tempfile.TemporaryDirectory() as td:
                path = Path(td) / "база #1.sqlite"
                with closing(sqlite3.connect(path)) as db:
                    fixture(db)
                    if installed:
                        db.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))
                before = path.read_bytes()
                args = ["run_scoring.py", "--db", str(path), "--dry-run", "--limit", "2"]
                with patch.object(sys, "argv", args), patch.object(run_scoring, "Ollama") as model, \
                        patch("sys.stdout", new_callable=StringIO) as out:
                    self.assertEqual(run_scoring.main(), 0)
                    self.assertIn("Пар для оценки: 2", out.getvalue())
                    model.assert_not_called()
                self.assertEqual(path.read_bytes(), before)

    def test_bad_rows_do_not_enter_jobs(self):
        with closing(sqlite3.connect(":memory:")) as db:
            fixture(db)
            db.execute("INSERT INTO pair (pair_id,snapshot_id,source_rank) VALUES ('1:1',1,1)")
            db.execute("UPDATE snapshot SET status='parse_error' WHERE id=2")
            jobs = load_jobs(db, register_sources=False)
            self.assertEqual([pair["pair_id"] for _, _, pair in jobs], ["1:2", "1:3"])

    def test_timeout(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "test.sqlite"
            with closing(sqlite3.connect(path)) as db:
                fixture(db)
            args = ["run_scoring.py", "--db", str(path), "--limit", "1"]
            with patch.object(sys, "argv", args), patch.object(run_scoring, "Ollama") as model, \
                    patch.object(run_scoring, "score_pair", return_value=(
                        {"operation_score": 2, "full_match": "unknown"}, 1)), \
                    patch("sys.stdout", new_callable=StringIO):
                self.assertEqual(run_scoring.main(), 0)
                self.assertEqual(model.call_args.args[0].timeout, 90)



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
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        external = os.environ.get("CASE01_TEST_DB")
        if external:
            uri = Path(external).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as source:
                source.backup(self.db)
        else:
            fixture(self.db)

        self.db.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))
        # Очистка касается только копии в памяти.
        with self.db:
            for table in ("annotation_constraint", "annotation", "llm_attempt", "source_record"):
                self.db.execute(f"DELETE FROM {table}")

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

    def test_round_date_from_snapshot(self):
        dates = dict(self.db.execute("SELECT id, round_date FROM snapshot"))
        for _, sid, pair in self.jobs:
            self.assertEqual(pair["context"]["round_date"], dates[sid])

    def test_cache_before_round_date(self):
        record, sid, pair = self.jobs[0]
        old = dict(pair, context=dict(pair["context"]))
        old["context"].pop("round_date")
        self.score((record, sid, old))
        self.score(self.jobs[0])
        self.assertEqual(self.count("qwen_scores"), 1)
        self.assertEqual(self.count("annotation"), 1)

    def test_read_without_registration(self):
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(load_jobs(self.db, register_sources=False), self.jobs)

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

    # demo/ есть в demo-bigdata, но отсутствует в PashaBranch.
    if HAS_DASHBOARD:
        def test_dashboard_links_score_to_pair(self):
            pair_id = self.jobs[0][2]["pair_id"]
            self.assertIn("пока нет результатов", dashboard.score_section(self.db, self.client.model))
            self.score(self.jobs[0])
            html = dashboard.score_section(self.db, self.client.model)
            self.assertIn(f"Пар с валидной оценкой: 1/{len(self.jobs)}.", html)
            self.assertIn(f"<td>{pair_id}</td>", html)
            self.assertIn("<td>unknown</td>", html)
            self.db.execute("UPDATE annotation SET validation_status='retried_valid' WHERE pair_id=?", (pair_id,))
            self.assertIn(f"Пар с валидной оценкой: 1/{len(self.jobs)}.",
                          dashboard.score_section(self.db, self.client.model))
            self.assertIn("пока нет результатов", dashboard.score_section(self.db, "qwen3:8b"))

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
