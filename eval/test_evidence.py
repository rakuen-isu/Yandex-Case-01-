"""Новые формулировки для проверки правил. Ответы Ollama не требуются."""
import unittest

import evidence
import score_cards as sc


def operation(text, action="установка", obj="ванна", value=2, name="Мастер"):
    card = dict(name=name, raw_text=text)
    initial = dict(operation_score=value, operation_reason="Первичная оценка",
                   operation_evidence=evidence.evidence(text))
    checked = evidence.check_operation(card, action, obj, initial)
    sc.check_quotes(checked["operation_evidence"], text, checked["operation_score"])
    return checked["operation_score"]


def condition(text, key, value, predicted):
    item = dict(type=key, value=value, result=predicted, reason="Первичная оценка",
                evidence=evidence.evidence(text))
    result = evidence.check_condition(dict(raw_text=text), item)
    sc.check_quotes(result["evidence"], text, result["result"])
    return result["result"]


class TestEvidence(unittest.TestCase):
    def test_generic_and_specific(self):
        self.assertEqual(operation("Монтаж сантехники по договору"), 1)
        self.assertEqual(operation("Монтаж сантехники, в том числе ванн."), 2)
        self.assertEqual(operation("Монтаж сантехники, установка джакузи"), 2)

    def test_name_is_not_a_service(self):
        self.assertEqual(operation("Установка ванн Магазин. 5 оценок", name="Установка ванн"), "unknown")

    def test_name_only(self):
        self.assertEqual(operation("Ремонт ванн", name="Ремонт ванн"), "unknown")

    def test_shop_or_refusal(self):
        self.assertEqual(operation("Магазин стройматериалов", value=0), "unknown")
        self.assertEqual(operation("Магазин. Монтаж ванны не выполняем.", value=0), 0)
        self.assertEqual(operation("Магазин. Только продажа ванн.", value=0), 0)
        self.assertEqual(operation("Магазин. Устанавливаем ванны.", value=2), 2)

    def test_category_without_operation(self):
        self.assertEqual(operation("Монтажная компания. Водоснабжение.", "замена", "трубы"), "unknown")
        self.assertEqual(operation("Проектная компания. Оценок нет."), "unknown")

    def test_appliance_type(self):
        self.assertEqual(operation("Ремонт техники", "ремонт", "стиральная машина"), "unknown")
        self.assertEqual(operation("Ремонт бытовой техники, СМА", "ремонт", "стиральная машина"), 2)
        self.assertEqual(operation("Ремонт только холодильников", "ремонт", "стиральная машина", 0), 0)

    def test_positive_evidence(self):
        listing = "Ремонт стиральных машин · Холодильники"
        self.assertEqual(operation(listing, "ремонт", "стиральная машина", 1), 2)
        self.assertEqual(operation(listing, "подключение", "стиральная машина", 1), 1)
        self.assertEqual(operation("Не выполняем " + listing, "ремонт", "стиральная машина", 0), 0)

    def test_replacement(self):
        self.assertEqual(operation("Монтаж водопровода.", "замена", "трубы"), 1)
        self.assertEqual(operation("Монтаж труб. Меняем трубы.", "замена", "трубы"), 2)
        self.assertEqual(operation("Монтаж сантехники.", "замена", "смеситель"), "unknown")

    def test_specialty_does_not_prove_callout(self):
        self.assertEqual(operation("Ремонт труб", "вызов сантехника", "сантехника"), 1)
        self.assertEqual(operation("Ремонт труб с выездом", "вызов сантехника", "сантехника"), 2)

    def test_outside_scope(self):
        self.assertEqual(operation("Компания. Закрыто", "печать", "визитки", 1), 1)

    def test_time(self):
        self.assertEqual(condition("Открыто до 17 часов", "deadline", "срочно", "no"), "unknown")
        self.assertEqual(condition("Закрыто. Выезжаем только через 3 дня", "deadline", "сегодня", "no"), "no")

    def test_area(self):
        for label in ["yes","no"]:
            self.assertEqual(condition("Улица Мира, 10, Омск", "city", "Омск", label), "unknown")
        self.assertEqual(condition("Улица Мира, 10. Выезжаем по Омску.", "city", "Омск", "yes"), "yes")

    def test_brand(self):
        self.assertEqual(condition("Мастерская сантехники", "brand", "Roca", "no"), "unknown")
        self.assertEqual(condition("Все марки, кроме Roca", "brand", "Roca", "no"), "no")
        self.assertEqual(condition("Любые марки", "brand", "Roca", "yes"), "yes")

    def test_postprocessing_does_not_change_raw_cache(self):
        class Client:
            settings = {"options": {"seed": 42}, "postprocess": evidence.VERSION, "archive_sha256": "test"}
        self.assertEqual(sc.stage_settings(Client, "operation"), {"options": {"seed": 42}})
        self.assertEqual(sc.stage_settings(Client, "score"), Client.settings)
