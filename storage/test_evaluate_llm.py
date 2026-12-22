
import unittest

from storage.evaluate_llm import calculate_metrics


class TestMetrics(unittest.TestCase):
    def test_perfect(self):
        gold = {"a": "1", "b": "2"}
        result = calculate_metrics(gold, gold, ["1", "2"])

        self.assertEqual(result["accuracy"], 1)
        self.assertEqual(result["macro_f1"], 1)
        self.assertEqual(result["coverage"], 1)

    def test_all_wrong(self):
        result = calculate_metrics(
            {"a": "1", "b": "2"},
            {"a": "2", "b": "1"},
            ["1", "2"],
        )

        self.assertEqual(result["accuracy"], 0)
        self.assertEqual(result["macro_f1"], 0)

    def test_missing_prediction(self):
        result = calculate_metrics(
            {"a": "1", "b": "2"},
            {"a": "1"},
            ["1", "2"],
        )

        self.assertEqual(result["coverage"], 0.5)
        self.assertEqual(result["accuracy"], 1)
        self.assertEqual(result["end_to_end_accuracy"], 0.5)
        self.assertEqual(result["macro_f1"], 0.5)

    def test_no_predictions(self):
        result = calculate_metrics(
            {"a": "1"}, {}, ["1", "2"]
        )

        self.assertEqual(result["coverage"], 0)
        self.assertIsNone(result["accuracy"])
        self.assertEqual(result["end_to_end_accuracy"], 0)

    def test_empty_gold(self):
        with self.assertRaises(ValueError):
            calculate_metrics({}, {}, ["1", "2"])

    def test_invalid_gold_label(self):
        with self.assertRaises(ValueError):
            calculate_metrics(
                {"a": "invalid"}, {"a": "1"}, ["1", "2"]
            )

    def test_invalid_prediction(self):
        with self.assertRaises(ValueError):
            calculate_metrics(
                {"a": "1"}, {"a": "invalid"}, ["1", "2"]
            )

    def test_unsupported_class(self):
        result = calculate_metrics(
            {"a": "1"}, {"a": "1"}, ["0", "1", "2"]
        )

        self.assertEqual(result["macro_f1"], 1)

    def test_confusion_matrix(self):
        result = calculate_metrics(
            {"a": "1", "b": "1", "c": "2"},
            {"a": "2", "b": "1", "c": "2"},
            ["1", "2"],
        )

        self.assertEqual(
            result["confusion_matrix"],
            {
                "1": {"1": 1, "2": 1},
                "2": {"1": 0, "2": 1},
            },
        )

        self.assertAlmostEqual(result["accuracy"], 2 / 3)
        self.assertAlmostEqual(result["macro_f1"], 2 / 3)


if __name__ == "__main__":
    unittest.main()
