import csv
from copy import deepcopy
from datetime import datetime
import io
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import openpyxl
from config import DEFAULT_SETTINGS, validate_settings
from export import build_excel, build_assignment_csv


class WorkbookExportTests(unittest.TestCase):
    def setUp(self):
        self.result = {
            "matches": [
                {"match_id": "one", "rotation": "Ward A", "team": "White", "resident": "Example, Resident", "attending": "Example, Faculty", "evaluation_direction": "Resident evaluates faculty", "evaluator": "Example, Resident", "evaluatee": "Example, Faculty", "shared_days": 2, "reason": "Scheduled overlap", "status": "Suggested"},
                {"match_id": "two", "rotation": "Ward A", "team": "White", "resident": "Pending, Resident", "attending": "Example, Faculty", "evaluation_direction": "Resident evaluates faculty", "shared_days": None, "reason": "White Team policy", "status": "Needs review"},
            ],
            "issues": [], "coverage": [], "stats": {"all_required_coverage_known": False},
            "evidence": [{"resident": "Example, Resident", "attending": "Example, Faculty", "team": "White", "date": "2026-11-16", "qgenda_task": "Rounder 2", "qualifies_for_match": True}],
        }
        self.run = {"block": "Block 6", "period_start": "2026-11-16", "period_end": "2026-12-13"}

    def test_values_filters_dates_and_literal_text_survive(self):
        payload = build_excel(self.result, self.run, DEFAULT_SETTINGS, {"one": {"include": True, "notes": "=HYPERLINK(\"https://example.org\")"}})
        book = openpyxl.load_workbook(io.BytesIO(payload))
        sheet = book["Residents evaluate faculty"]
        self.assertEqual(sheet["D7"].value, "Example, Resident")
        self.assertEqual(sheet["F7"].value, 2)
        self.assertEqual(sheet["J7"].data_type, "s")
        self.assertTrue(sheet["J7"].value.startswith("=HYPERLINK"))
        self.assertEqual(sheet.tables["WardTable1"].ref, "B6:J7")
        self.assertEqual(sheet.freeze_panes, "A7")
        self.assertIsInstance(book["Match detail"]["E7"].value, datetime)
        self.assertEqual(book["Match detail"]["F7"].value, "Rounder 2")
        self.assertEqual(book.calculation.calcMode, "autoNoTable")
        self.assertIn("Assignment not selected", book["Needs review"]["D7"].value)

    def test_exclusion_and_fixed_rule_blank_count(self):
        decisions = {"one": {"include": False, "notes": "Removed"}, "two": {"include": True, "notes": "Reviewed"}}
        payload = build_excel(self.result, self.run, DEFAULT_SETTINGS, decisions)
        book = openpyxl.load_workbook(io.BytesIO(payload))
        sheet = book["Residents evaluate faculty"]
        self.assertEqual(sheet["D7"].value, "Pending, Resident")
        self.assertIsNone(sheet["F7"].value)
        self.assertEqual(sheet["J7"].value, "Reviewed")

    def test_csv_neutralizes_formula_text_and_excludes_review_rows(self):
        self.result["matches"][0]["evaluator"] = "=1+1"
        payload = build_assignment_csv(self.result)
        rows = list(csv.reader(io.StringIO(payload.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][3], "'=1+1")

    def test_invalid_profiles_are_rejected(self):
        settings = deepcopy(DEFAULT_SETTINGS)
        settings["import_profiles"]["Broken"] = {"kind": "qgenda", "sheet": "CSV", "header_row": 0, "columns": {"Date": {"index": -1}}}
        self.assertTrue(validate_settings(settings))
        self.assertEqual(validate_settings(DEFAULT_SETTINGS), [])


if __name__ == "__main__":
    unittest.main()
