"""Регрессии на первом срезе. Запуск из корня: python -m unittest discover -s demo."""
import sys
import tempfile
import unittest
from pathlib import Path

import search_quality as dashboard

sys.path.insert(0, str(dashboard.ROOT / "storage"))
try:
    from search_metrics import common_metrics
finally:
    sys.path.pop(0)


class SearchQualityTests(unittest.TestCase):
    def setUp(self):
        self.report = dashboard.REPORTS / "search_metrics.json"
        self.data = dashboard.read_json(self.report)

    def test_common_queries(self):
        queries, metrics = common_metrics(self.data["scenarios"])
        self.assertEqual(queries, self.data["common_queries"])
        self.assertEqual(metrics, self.data["by_platform_common"])
        self.assertEqual(len(queries), 23)
        self.assertNotIn("Установка смесителя Grohe", queries)
        self.assertEqual(self.data["overall"]["snapshots"], 48)
        self.assertEqual(self.data["overall"]["organic_cards"], 235)
        self.assertAlmostEqual(metrics["2ГИС"]["operation"]["lower"], 8 / 115)
        self.assertAlmostEqual(metrics["2ГИС"]["full_match"]["lower"], 5 / 115)
        self.assertAlmostEqual(metrics["2ГИС"]["full_match"]["upper"], 76 / 115)
        self.assertAlmostEqual(metrics["Яндекс Исполнители"]["full_match"]["lower"], 67 / 115)

    def test_missing_evaluation_excludes_query_for_both_platforms(self):
        rows = self.data["scenarios"]
        row = next(r for r in rows if r["query"] in self.data["common_queries"])
        row["operation"] = row["full_match"] = None
        queries, metrics = common_metrics(rows)
        self.assertNotIn(row["query"], queries)
        for group in metrics.values():
            self.assertEqual(group["snapshots"], 22)
        self.assertEqual(common_metrics([row]), ([], {}))

    def test_reject_mixed_runs(self):
        with self.assertRaisesRegex(ValueError, "Разные прогоны"):
            dashboard.search_quality_section(
                evaluation_path=dashboard.REPORTS / "evaluation_final.json"
            )

    def test_reviewed_and_raw(self):
        html = dashboard.search_quality_section()
        self.assertIn("Qwen vs Gold — после evidence.py", html)
        self.assertIn("Подтверждено 5 из 115", html)
        self.assertIn("Неизвестно 71", html)
        raw = dashboard.search_quality_section(
            report_path=dashboard.REPORTS / "search_metrics_raw.json",
            evaluation_path=dashboard.REPORTS / "evaluation_final.json"
        )
        self.assertIn("Qwen vs Gold — исходный прогон", raw)
        self.assertNotIn("после evidence.py", raw)

    def test_preserve_existing_output(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "dashboard.html"
            out.write_text("original", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                dashboard.render(dashboard.TEMPLATE, self.report, out)
            self.assertEqual(out.read_text(encoding="utf-8"), "original")

    def test_profile_experiment(self):
        html = dashboard.search_quality_section()
        self.assertIn('href="#sq-gis-ab"', html)
        self.assertIn("9/115 · 7.83%", html)
        self.assertIn("25/115 · 21.74%", html)
        self.assertIn("60/115 · 52.17%", html)
        raw = dashboard.search_quality_section(
            report_path=dashboard.REPORTS / "search_metrics_raw.json",
            evaluation_path=dashboard.REPORTS / "evaluation_final.json")
        self.assertNotIn("sq-gis-ab", raw)

    def test_reject_invalid_profile_comparison(self):
        exp = dashboard.read_json(dashboard.REPORTS / "2gis_ab.json")
        exp["stats"]["B"]["exact"] += 1
        with self.assertRaises(ValueError):
            dashboard.profile_experiment(self.data, exp)
        exp["stats"]["B"]["exact"] -= 1
        exp["rows"][0]["id"] = exp["rows"][1]["id"]
        with self.assertRaises(ValueError):
            dashboard.profile_experiment(self.data, exp)
