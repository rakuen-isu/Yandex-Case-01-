
import json
import sqlite3
import tempfile
import unittest

from pathlib import Path
from openpyxl import load_workbook

from agreement import calculate_agreement
from export_blind import export_blind, load_pairs
from xlsx_to_jsonl import convert


DB_PATH = Path("/tmp/spb-integration.sqlite")


class AgreementTests(unittest.TestCase):

    def setUp(self):
        self.labels = ["0", "1", "2", "unknown"]

    def test_perfect_agreement(self):
        a = {"a": "2", "b": "1", "c": "0"}
        result = calculate_agreement(a, a, self.labels)

        self.assertEqual(result["cohen_kappa"], 1)
        self.assertEqual(result["observed_agreement"], 1)

    def test_negative_agreement(self):
        a = {"a": "2", "b": "1", "c": "0", "d": "unknown"}
        b = {"a": "1", "b": "0", "c": "unknown", "d": "2"}

        result = calculate_agreement(a, b, self.labels)

        self.assertAlmostEqual(result["cohen_kappa"], -1 / 3)

    def test_partial_agreement(self):
        a = {"a": "2", "b": "2", "c": "1", "d": "1"}
        b = {"a": "2", "b": "1", "c": "1", "d": "1"}

        result = calculate_agreement(a, b, self.labels)

        self.assertEqual(result["observed_agreement"], 0.75)
        self.assertEqual(result["cohen_kappa"], 0.5)

    def test_undefined_kappa(self):
        a = {"a": "2", "b": "2"}

        result = calculate_agreement(a, a, self.labels)

        self.assertIsNone(result["cohen_kappa"])

    def test_different_pairs(self):
        with self.assertRaises(ValueError):
            calculate_agreement(
                {"a": "2"},
                {"b": "2"},
                self.labels
            )

    def test_invalid_score(self):
        with self.assertRaises(ValueError):
            calculate_agreement(
                {"a": "3"},
                {"a": "2"},
                self.labels
            )

    def test_empty_annotations(self):
        with self.assertRaises(ValueError):
            calculate_agreement({}, {}, self.labels)


@unittest.skipUnless(
    DB_PATH.is_file(),
    "Integration database is unavailable"
)
class BlindIntegrationTests(unittest.TestCase):

    def setUp(self):
        self.db = sqlite3.connect(
            DB_PATH.resolve().as_uri() + "?mode=ro",
            uri=True
        )

        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.xlsx = self.folder / "blind.xlsx"

        export_blind(self.db, self.xlsx)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def fill_workbook(self):
        wb = load_workbook(self.xlsx)

        for row in wb["Операции"].iter_rows(min_row=2):
            row[7].value = "unknown"
            row[9].value = "Тестовая оценка"

        for row in wb["Ограничения"].iter_rows(min_row=2):
            row[5].value = "unknown"
            row[7].value = "Тестовая оценка"

        wb.save(self.xlsx)
        wb.close()

    def convert_workbook(self):
        return convert(
            self.db,
            self.xlsx,
            "test_human",
            "human",
            False
        )

    def test_pair_count(self):
        rows = load_pairs(self.db)

        self.assertEqual(len(rows), 61)
        self.assertEqual(
            len({row[0] for row in rows}),
            61
        )

    def test_constraint_count(self):
        rows = load_pairs(self.db)

        count = sum(
            len(json.loads(row[5]))
            for row in rows
        )

        self.assertEqual(count, 39)

    def test_calibration_count(self):
        rows = load_pairs(self.db, calibration=True)

        self.assertEqual(len(rows), 10)
        self.assertEqual(
            len({row[0] for row in rows}),
            10
        )

    def test_calibration_disjoint(self):
        main = {
            row[0] for row in load_pairs(self.db)
        }

        calibration = {
            row[0]
            for row in load_pairs(
                self.db, calibration=True
            )
        }

        self.assertFalse(main & calibration)

    def test_calibration_reproducibility(self):
        a = load_pairs(self.db, calibration=True)
        b = load_pairs(self.db, calibration=True)

        self.assertEqual(a, b)

    def test_workbook_structure(self):
        wb = load_workbook(self.xlsx, read_only=True)

        try:
            self.assertEqual(
                wb.sheetnames,
                ["Операции", "Ограничения", "Инструкция"]
            )

            self.assertEqual(wb["Операции"].max_row, 62)
            self.assertEqual(wb["Операции"].max_column, 10)

            self.assertEqual(wb["Ограничения"].max_row, 40)
            self.assertEqual(wb["Ограничения"].max_column, 8)
        finally:
            wb.close()

    def test_empty_workbook_rejected(self):
        with self.assertRaises(ValueError):
            self.convert_workbook()

    def test_successful_conversion(self):
        self.fill_workbook()

        records = self.convert_workbook()

        self.assertEqual(len(records), 61)

        self.assertEqual(
            sum(len(r["constraints"]) for r in records),
            39
        )

        for record in records:
            self.assertEqual(
                record["operation_score"], "unknown"
            )

            self.assertEqual(
                record["full_match"], "unknown"
            )

            self.assertEqual(
                record["annotator_id"], "test_human"
            )

    def test_invalid_quote_rejected(self):
        self.fill_workbook()

        wb = load_workbook(self.xlsx)
        wb["Операции"]["I2"] = (
            "INVALID_QUOTE_9f18b72c"
        )
        wb.save(self.xlsx)
        wb.close()

        with self.assertRaises(ValueError):
            self.convert_workbook()

    def test_modified_source_rejected(self):
        self.fill_workbook()

        wb = load_workbook(self.xlsx)
        wb["Операции"]["G2"] = "Изменённый текст"
        wb.save(self.xlsx)
        wb.close()

        with self.assertRaises(ValueError):
            self.convert_workbook()

    def test_missing_pair_rejected(self):
        self.fill_workbook()

        wb = load_workbook(self.xlsx)
        wb["Операции"].delete_rows(2)
        wb.save(self.xlsx)
        wb.close()

        with self.assertRaises(ValueError):
            self.convert_workbook()

    def test_missing_constraint_rejected(self):
        self.fill_workbook()

        wb = load_workbook(self.xlsx)
        wb["Ограничения"].delete_rows(2)
        wb.save(self.xlsx)
        wb.close()

        with self.assertRaises(ValueError):
            self.convert_workbook()


if __name__ == "__main__":
    unittest.main()
