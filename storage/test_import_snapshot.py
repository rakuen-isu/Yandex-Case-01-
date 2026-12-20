import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zlib

from pathlib import Path


STORAGE = Path(__file__).resolve().parent
SCHEMA = STORAGE / "schema.sql"
IMPORTER = STORAGE / "import_snapshot.py"


class TestImportSnapshot(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

        self.folder = (
            self.root / "snapshots/yandex/2026-12-20"
        )

        self.raw_folder = self.folder / "raw"
        self.raw_folder.mkdir(parents=True)

        self.db_path = self.root / "test.sqlite"
        self.db = sqlite3.connect(self.db_path)

        self.db.executescript(
            SCHEMA.read_text(encoding="utf-8")
        )

        self.query = "Услуги сантехника"

        self.db.execute(
            """
            INSERT INTO scenario (
                query, query_type, operation, object
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                self.query,
                "general_service",
                "услуги",
                "сантехника",
            ),
        )

        self.db.commit()

        self.html = b"<html>Test snapshot</html>"

        self.card_a = {
            "source_rank": 1,
            "profile_url": (
                "https://uslugi.yandex.ru/profile/123?utm=test"
            ),
            "name": "Мастер A",
            "raw_text": "Услуги сантехника",
        }

        self.card_b = {
            "source_rank": 3,
            "profile_url": (
                "https://uslugi.yandex.ru/profile/456"
            ),
            "name": "Мастер B",
            "raw_text": "Ремонт сантехники",
        }

        self.ad = {
            "source_rank": 2,
            "profile_url": (
                "https://uslugi.yandex.ru/profile/789"
            ),
            "name": "Мастер C",
            "raw_text": "Рекламная карточка",
        }

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def create_snapshot(
        self,
        status="ok",
        hour=14,
        query=None,
    ):
        if query is None:
            query = self.query

        timestamp = f"2026-12-20T{hour:02d}:00:00Z"

        entry = {
            "query": query,
            "platform": "Яндекс Исполнители",
            "city": "Санкт-Петербург",
            "category": "Сантехника",
            "source_url": "https://example.org/search",
            "round_date": "2026-12-20",
            "parsed_at": timestamp,
            "mode": "online",
            "source_kind": "search",
            "status": status,
        }

        if status != "network_error":
            raw_path = self.raw_folder / "1.html"
            raw_path.write_bytes(self.html)

            entry.update({
                "raw_file": "raw/1.html",
                "raw_sha256": hashlib.sha256(
                    self.html
                ).hexdigest(),
                "raw_bytes": len(self.html),
                "http_status": 200,
                "fetched_at": timestamp,
                "final_url": "https://example.org/search",
            })

        result = {
            "city": entry["city"],
            "source_url": entry["source_url"],
            "parsed_at": timestamp,
            "status": status,
            "top5": (
                [self.card_a, self.card_b]
                if status == "ok" else []
            ),
            "ads": [self.ad] if status == "ok" else [],
        }

        self.write_files({query: result}, [entry])

    def write_files(self, results, attempts):
        (self.folder / "result.json").write_text(
            json.dumps(results, ensure_ascii=False),
            encoding="utf-8",
        )

        (self.folder / "downloads.jsonl").write_text(
            "".join(
                json.dumps(entry, ensure_ascii=False) + "\n"
                for entry in attempts
            ),
            encoding="utf-8",
        )

    def run_import(self):
        return subprocess.run(
            [
                sys.executable,
                str(IMPORTER),
                "--db",
                str(self.db_path),
                "--folder",
                str(self.folder),
            ],
            capture_output=True,
            text=True,
        )

    def count(self, table):
        if table not in ("snapshot", "card", "log"):
            raise ValueError("Неизвестная таблица")

        return self.db.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

    def test_import_ok(self):
        self.create_snapshot()

        result = self.run_import()

        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertEqual(self.count("snapshot"), 1)
        self.assertEqual(self.count("card"), 3)
        self.assertEqual(self.count("log"), 1)

        snapshot = self.db.execute(
            """
            SELECT status, raw_html_gz, raw_sha256
            FROM snapshot
            """
        ).fetchone()

        self.assertEqual(snapshot[0], "ok")
        self.assertEqual(
            zlib.decompress(snapshot[1]),
            self.html,
        )
        self.assertEqual(
            snapshot[2],
            hashlib.sha256(self.html).hexdigest(),
        )

        cards = self.db.execute(
            """
            SELECT source_rank, organic_rank, is_ad
            FROM card
            ORDER BY source_rank
            """
        ).fetchall()

        self.assertEqual(cards, [
            (1, 1, 0),
            (2, None, 1),
            (3, 2, 0),
        ])

        url = self.db.execute(
            """
            SELECT profile_url_norm
            FROM card
            WHERE source_rank = 1
            """
        ).fetchone()[0]

        self.assertEqual(
            url,
            "https://uslugi.yandex.ru/profile/123",
        )

        self.assertEqual(
            self.db.execute(
                "PRAGMA foreign_key_check"
            ).fetchall(),
            [],
        )

    def test_duplicate(self):
        self.create_snapshot()

        first = self.run_import()
        second = self.run_import()

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)

        self.assertIn("Пропущено снимков: 1", second.stdout)

        self.assertEqual(self.count("snapshot"), 1)
        self.assertEqual(self.count("card"), 3)
        self.assertEqual(self.count("log"), 1)

    def test_retry(self):
        self.create_snapshot("network_error", hour=13)

        first = self.run_import()
        self.assertEqual(first.returncode, 0, first.stderr)

        old_id = self.db.execute(
            "SELECT id FROM snapshot"
        ).fetchone()[0]

        self.create_snapshot("ok", hour=14)

        second = self.run_import()
        self.assertEqual(second.returncode, 0, second.stderr)

        snapshot = self.db.execute(
            "SELECT id, status FROM snapshot"
        ).fetchone()

        self.assertEqual(snapshot, (old_id, "ok"))
        self.assertEqual(self.count("snapshot"), 1)
        self.assertEqual(self.count("card"), 3)
        self.assertEqual(self.count("log"), 2)

    def test_stale(self):
        self.create_snapshot("network_error", hour=14)

        first = self.run_import()
        self.assertEqual(first.returncode, 0, first.stderr)

        self.create_snapshot("network_error", hour=13)

        second = self.run_import()

        self.assertNotEqual(second.returncode, 0)
        self.assertIn("Устаревшая", second.stderr)

        logs = self.db.execute(
            "SELECT at FROM log"
        ).fetchall()

        self.assertEqual(
            logs,
            [("2026-12-20T14:00:00Z",)],
        )

    def test_hash(self):
        self.create_snapshot()

        (self.raw_folder / "1.html").write_bytes(
            b"corrupted"
        )

        result = self.run_import()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256", result.stderr)

        self.assertEqual(self.count("snapshot"), 0)
        self.assertEqual(self.count("card"), 0)
        self.assertEqual(self.count("log"), 0)

    def test_invalid_rank(self):
        self.card_b["source_rank"] = 1

        self.create_snapshot()

        result = self.run_import()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("source_rank", result.stderr)

        self.assertEqual(self.count("snapshot"), 0)
        self.assertEqual(self.count("card"), 0)

    def test_unknown_scenario(self):
        self.create_snapshot(
            query="Несуществующий сценарий"
        )

        result = self.run_import()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Неизвестный сценарий", result.stderr)

        self.assertEqual(self.count("snapshot"), 0)

    def test_rollback(self):
        self.create_snapshot()

        results = json.loads(
            (self.folder / "result.json").read_text(
                encoding="utf-8"
            )
        )

        entry = json.loads(
            (self.folder / "downloads.jsonl").read_text(
                encoding="utf-8"
            )
        )

        unknown = "Несуществующий сценарий"

        results[unknown] = results[self.query].copy()

        second_entry = entry.copy()
        second_entry["query"] = unknown

        self.write_files(
            results,
            [entry, second_entry],
        )

        result = self.run_import()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Неизвестный сценарий", result.stderr)

        self.assertEqual(self.count("snapshot"), 0)
        self.assertEqual(self.count("card"), 0)
        self.assertEqual(self.count("log"), 0)

    def test_pending(self):
        self.create_snapshot()

        (self.folder / "pending.json").write_text(
            "{}",
            encoding="utf-8",
        )

        result = self.run_import()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Сбор выдачи не завершён", result.stderr)

        self.assertEqual(self.count("snapshot"), 0)

    def test_conflict(self):
        self.create_snapshot(hour=13)

        first = self.run_import()
        self.assertEqual(first.returncode, 0, first.stderr)

        self.card_a["name"] = "Изменённый мастер"

        self.create_snapshot(hour=14)

        second = self.run_import()

        self.assertNotEqual(second.returncode, 0)
        self.assertIn(
            "Конфликт успешного снимка",
            second.stderr,
        )

        name = self.db.execute(
            """
            SELECT name FROM card
            WHERE source_rank = 1
            """
        ).fetchone()[0]

        self.assertEqual(name, "Мастер A")
        self.assertEqual(self.count("card"), 3)
        self.assertEqual(self.count("log"), 1)


if __name__ == "__main__":
    unittest.main()