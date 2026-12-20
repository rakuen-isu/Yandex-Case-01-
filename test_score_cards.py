"""Офлайн-проверки совместимости с форматом парсера. Ответы модели имитируются."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import score_cards as sc
else:
    import score_cards as sc

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PARSER = ROOT / "parser" if (ROOT / "parser" / "check_snapshot.py").is_file() else ROOT
Q = "Установка смесителя Grohe в Санкт-Петербурге"


def create_card(rank):
    return {"source_rank": rank, "name": f"Мастер {rank}",
            "profile_url": f"https://example.org/{rank}", "raw_text": "Устанавливаю смесители."}


def example():
    return json.loads((HERE / "example-for-eval.json").read_text(encoding="utf-8"))


class Stub:
    model = version = "offline-test"
    settings = sc.SETTINGS

    def __init__(self):
        self.calls = []

    def request(self, instruction, data, schema):
        self.calls.append(data)
        answer = {"reason": "Проверка формата"}
        if len(data["fragments"]) > 1:
            answer["evidence_ids"] = [1]
        if "condition" in data:
            answer["result"] = "unknown"
        else:
            answer.update(device="same", service="offered")
        return sc.encode({"done": True, "message": {"content": sc.encode(answer)}})


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def score_text(self, text, query="Замена насоса стиральной машины", constraints=None, stub=None):
        item = {"pair_id": "23:1", "query": query, "operation": "замена насоса",
                "object": "насос", "constraints": constraints or [],
                "card": dict(create_card(1), raw_text=text),
                "context": {"city": "СПб", "source_url": "https://2gis.ru/spb/search/test",
                            "platform": "2ГИС", "parsed_at": None}}
        path = self.root / "sample.jsonl"
        path.write_text(sc.encode(item) + "\n", encoding="utf-8")
        jobs = sc.load_jobs(self.db, path)
        stub = stub or Stub()
        with patch.object(sc, "Ollama", return_value=stub), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            results = sc.process(self.db, jobs, None)
        self.assertEqual(len(results), 1)
        return results[0], stub.calls

    def test_profile_without_services(self):
        item, calls = self.score_text("Мастер, рейтинг 5.0; услуг нет")
        self.assertEqual(calls, [])
        self.assertEqual(item["operation_score"], "unknown")
        self.assertEqual(item["operation_evidence"], [])
        self.assertEqual(item["full_match"], "unknown")

    def test_other_metadata(self):
        item, calls = self.score_text("Исполнитель | рейтинг 4,9 | 125 отзывов",
                                      constraints=[{"type": "brand", "value": "LG"}],
                                      query="Замена насоса стиральной машины LG")
        self.assertEqual(calls, [])
        self.assertEqual(item["constraints"][0]["result"], "unknown")

    def test_detail_without_appliance(self):
        item, calls = self.score_text("Замена насоса; тип устройства не указан")
        self.assertEqual(len(calls), 1)
        self.assertEqual(item["operation_score"], "unknown")
        self.assertEqual(item["full_match"], "unknown")
        self.assertEqual(item["operation_evidence"][0]["quote"], "Замена насоса;")

    def test_ambiguous_part_in_different_category(self):
        item, _ = self.score_text("Поменяем помпу за час", "Замена помпы посудомоечной машины")
        self.assertEqual(item["full_match"], "unknown")

    def test_part_only_request(self):
        item, _ = self.score_text("Поменяем насос", "Замена насоса")
        self.assertEqual(item["full_match"], "exact")

    def test_appliance_named_with_rating(self):
        item, calls = self.score_text("Мастер, рейтинг 4.9; меняю помпы СМА")
        self.assertEqual(len(calls), 1)
        self.assertEqual(item["full_match"], "exact")

    def test_refusal_not_hidden(self):
        class Refusal(Stub):
            def request(self, instruction, data, schema):
                self.calls.append(data)
                answer = dict(reason="Мастер отказался менять насосы.", evidence_ids=[2],
                              device="unspecified", service="refused")
                return sc.encode({"done": True, "message": {"content": sc.encode(answer)}})
        item, _ = self.score_text("Рейтинг 5; насосы не меняю", stub=Refusal())
        self.assertEqual(item["operation_score"], 0)
        self.assertEqual(item["full_match"], "not_exact")

    def test_missing_evidence_still_invalid(self):
        parts = sc.split_card("Рейтинг 5; замена насоса стиральной машины")
        with self.assertRaisesRegex(ValueError, "evidence_ids"):
            sc.interpret("operation", {"fragments": parts},
                         dict(service="offered", device="same", reason="Описание", evidence_ids=[]))

    def test_budget_end_to_end(self):
        class Optimist(Stub):
            def request(self, instruction, data, schema):
                if "condition" not in data:
                    return super().request(instruction, data, schema)
                self.calls.append(data)
                answer = dict(result="yes", reason="Начальная цена ниже лимита.")
                return sc.encode({"done": True, "message": {"content": sc.encode(answer)}})

        text = "Меняю насос стиральной машины от 1 800 ₽, детали оплачиваются отдельно"
        item, calls = self.score_text(text, query="Замена насоса стиральной машины до 4500 ₽",
                                      constraints=[{"type": "budget", "value": "4500 ₽"}],
                                      stub=Optimist())
        self.assertEqual(len(calls), 2)
        self.assertEqual(item["full_match"], "unknown")
        self.assertEqual(item["operation_score"], 2)
        c = item["constraints"][0]
        self.assertEqual(c["result"], "unknown")
        self.assertEqual(c["evidence"][0]["quote"], text)
        self.assertIn("минимальная", c["reason"])
        original = self.db.execute("SELECT raw_output FROM llm_attempt WHERE stage='constraint'").fetchone()
        self.assertEqual(json.loads(original[0])["result"], "yes")

    def test_budget_bounds(self):
        cases = [
            ("Ремонт холодильников от 1500 ₽, запчасти отдельно", "unknown"),
            ("Ремонт от 3 000 руб.", "unknown"),
            ("Ремонт от 3 001 рубля", "no"),
            ("Ремонт от 14 200 ₽", "no"),
            ("Ремонт от 2500 до 3000 ₽", "yes"),
            ("Ремонт от 1 500 ₽ до 2 000 ₽", "yes"),
            ("Ремонт под ключ 2 500 ₽", "yes"),
            ("Ремонт до 3000 рублей со всеми материалами", "yes"),
            ("Ремонт 2500 ₽. Запчасти отдельно.", "unknown"),
            ("Ремонт 2500 ₽ без учёта стоимости деталей", "unknown"),
            ("Осмотр от 900 ₽, ремонт полностью 2600 ₽", "yes"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                pair = {"query": "Ремонт до 3000 ₽", "card": {"raw_text": text}}
                item = dict(type="budget", value="до 3000 ₽", result="yes", reason="Тест",
                            evidence=[{"path": "card.raw_text", "quote": sc.split_card(text)[0]["text"]}])
                checked = sc.check_budget(pair, item)
                self.assertEqual(checked["result"], expected)
                sc.check_quotes(checked["evidence"], text, expected)
                if "Запчасти отдельно." in text:
                    self.assertIn("Запчасти отдельно", checked["evidence"][-1]["quote"])

    def test_budget_outside_scope(self):
        text = "Установка от 1700 ₽"
        pair = {"query": "Установка недорого", "card": {"raw_text": text}}
        item = dict(type="budget", value="недорого", result="yes", reason="Тест",
                    evidence=[{"path": "card.raw_text", "quote": text}])
        self.assertIs(sc.check_budget(pair, item), item)
        for override in [dict(type="brand"), dict(result="no"), dict(result="unknown"),
                         dict(evidence=[{"path": "card.raw_text", "quote": "Установка"}])]:
            other = dict(item, value="до 2000 ₽", **override)
            self.assertIs(sc.check_budget(pair, other), other)

    def test_plans(self):
        plan = sc.scenario_plan(Q)
        self.assertEqual(plan["operation"], "установка")
        self.assertEqual(plan["object"], "смеситель")
        self.assertEqual(plan["constraints"], [{"type": "brand", "value": "Grohe"},
                                                {"type": "city", "value": "в Санкт-Петербурге"}])
        for q, kind in [("Сантехник на дом", "home_visit"), ("Установка ванны недорого", "budget"),
                        ("Срочная установка смесителя", "deadline"), ("Сантехник для дачи", "other")]:
            self.assertEqual(sc.scenario_plan(q)["constraints"][0]["type"], kind)
        self.assertIsNone(sc.scenario_plan("Неизвестный запрос"))

    def test_all_parser_queries(self):
        if not (PARSER / "scenarios.json").is_file():
            self.skipTest("Нет конфигурации парсера")
        queries = json.loads((PARSER / "scenarios.json").read_text(encoding="utf-8"))
        self.assertTrue(queries)
        for query in queries:
            self.assertIsNotNone(sc.scenario_plan(query), query)

    def test_real_exporter_with_synthetic_snapshot(self):
        if not (PARSER / "check_snapshot.py").is_file():
            self.skipTest("Нет check_snapshot.py")
        folder = self.root / "snapshots/2gis/2026-12-10"
        (folder / "raw").mkdir(parents=True)
        (folder / "raw/1.html").write_text("<html>fixture</html>", encoding="utf-8")
        query = "Услуги сантехника"
        ranks = [6, 7, 8, 10, 11]
        rec = dict(city="Санкт-Петербург", status="ok", source_url="https://2gis.ru/spb/search/test",
                   parsed_at="2026-12-20T13:00:00Z", top5=list(map(create_card, ranks)),
                   ads=list(map(create_card, [1, 2, 3, 4, 5, 9])))
        entry = {k: rec[k] for k in ("city", "status", "source_url", "parsed_at")}
        entry.update(query=query, platform="2ГИС", platform_id="2gis", mode="import",
                     category=sc.CATEGORY, round_date=folder.name, raw_file="raw/1.html",
                     source_kind="search")
        (folder / "result.json").write_text(sc.encode({query: rec}), encoding="utf-8")
        log = folder / "downloads.jsonl"
        log.write_text(sc.encode(entry) + "\n", encoding="utf-8")
        jobs = sc.load_jobs(self.db, folder)
        self.assertEqual([j[2]["card"]["source_rank"] for j in jobs], ranks)
        self.assertEqual([j[2]["context"]["organic_rank"] for j in jobs], [1, 2, 3, 4, 5])
        self.assertEqual(jobs, sc.load_jobs(self.db, folder / "result.json"))
        row = self.db.execute("SELECT platform,category,round_date,fetched_at FROM snapshot").fetchone()
        self.assertEqual(row, ("2ГИС", sc.CATEGORY, folder.name, None))
        self.assertEqual(self.db.execute("SELECT sum(is_ad) FROM card").fetchone()[0], 6)
        log.write_text(sc.encode(dict(entry, source_kind="showcase")), encoding="utf-8")
        with self.assertRaises(ValueError):
            sc.load_jobs(self.db, folder)

    def test_errors_ads_and_empty(self):
        data = {}
        for status in ("captcha", "network_error", "parse_error", "empty", "http_429", "ok"):
            data[status] = dict(example()[Q], status=status, top5=[],
                                ads=[create_card(1)] if status == "ok" else [])
        with redirect_stderr(StringIO()):
            self.assertEqual(sc.import_data(self.db, data), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM source_record").fetchone()[0], 6)

    def test_exclusions_and_rank_conflict(self):
        for bad in [dict(mode="replay"), dict(source_kind="showcase"),
                    dict(source_url="https://profi.ru/catalog"), dict(ads=[create_card(2)])]:
            with self.assertRaises(ValueError):
                sc.import_data(self.db, {Q: dict(example()[Q], **bad)})

    def test_jsonl_keeps_prepared_identity_and_ignores_labels(self):
        path = self.root / "pairs.jsonl"
        item = {"pair_id": "15:6", "query": Q, "operation": "установка", "object": "смеситель",
                "constraints": [{"key": "brand", "value": "Grohe"}, {"type": "city", "value": "СПб"}],
                "card": create_card(6), "gold": "DO_NOT_SEND",
                "context": {"city": "СПб", "source_url": "https://2gis.ru/spb/search/test",
                            "platform": "2ГИС", "parsed_at": None}}
        path.write_text(sc.encode(item), encoding="utf-8")
        jobs = sc.load_jobs(self.db, path)
        stub = Stub()
        with patch.object(sc, "Ollama", return_value=stub), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            results = sc.process(self.db, jobs, None)
        self.assertEqual(results[0]["pair_id"], "15:6")
        self.assertEqual(len(stub.calls), 3)
        self.assertNotIn("DO_NOT_SEND", sc.encode(stub.calls))
        self.assertEqual(results[0]["constraints"][0]["type"], "brand")
        for changed in [dict(item, object="ванна"), dict(item, is_ad=True)]:
            path.write_text(sc.encode(changed), encoding="utf-8")
            with self.assertRaises(ValueError):
                sc.load_jobs(self.db, path)

    def test_caching_and_exact_evidence(self):
        data = example()
        data[Q] = [dict(data[Q], round_date=d) for d in ("2026-12-18", "2026-12-19")]
        jobs = sc.import_data(self.db, data)
        self.assertEqual(len({j[2]["pair_id"] for j in jobs}), 6)
        stub = Stub()
        with patch.object(sc, "Ollama", return_value=stub), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            result = sc.process(self.db, jobs, None)
            self.assertEqual(result, sc.process(self.db, jobs, None))
        self.assertEqual(len(stub.calls), 18)
        self.assertNotIn("Реклама", sc.encode(stub.calls))
        self.assertEqual(len(result), 6)
        for answer, (_, _, pair) in zip(result, jobs):
            self.assertEqual(answer["full_match"], "unknown")
            self.assertIn(answer["operation_evidence"][0]["quote"], pair["card"]["raw_text"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM eval_context").fetchone()[0], 6)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_no_writes_to_team_database(self):
        self.db.execute("CREATE TABLE scenario(query TEXT PRIMARY KEY)")
        with self.assertRaisesRegex(ValueError, "командная база"):
            sc.import_data(self.db, example())
        self.assertEqual(self.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(),
                         [("scenario",)])

    def test_dry_run(self):
        with patch.object(sc, "Ollama", side_effect=AssertionError), redirect_stdout(StringIO()) as out, \
             patch("sys.argv", ["score_cards.py", str(HERE / "example-for-eval.json"), "--dry-run"]):
            self.assertEqual(sc.main(), 0)
        self.assertIn("Grohe", out.getvalue())


if __name__ == "__main__":
    unittest.main()
