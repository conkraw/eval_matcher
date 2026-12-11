import csv
from copy import deepcopy
from datetime import date, datetime
import io
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import openpyxl
from config import DEFAULT_SETTINGS, validate_settings
from export import build_excel, build_assignment_csv, to_workbook_data, to_simple_workbook_data, SHEETS, SIMPLE_SHEETS, SIMPLE_HEADERS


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
        payload = build_excel(self.result, self.run, DEFAULT_SETTINGS, {"one": {"include": True, "notes": "=HYPERLINK(\"https://example.org\")"}}, detailed=True)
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
        payload = build_excel(self.result, self.run, DEFAULT_SETTINGS, decisions, detailed=True)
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

    def add_peer_matches(self):
        first = {
            "match_id": "peer_ab", "rotation": "Ward A", "team": "Blue",
            "resident": "Able, Alice", "peer_resident": "Baker, Bob", "attending": "",
            "evaluator": "Able, Alice", "evaluatee": "Baker, Bob",
            "evaluation_direction": "Resident evaluates resident", "shared_days": 3,
            "reason": "Same team on overlapping Ward A dates", "status": "Suggested",
            "source_refs": ["Residents row 2", "Teams row 3"],
        }
        second = {**first, "match_id": "peer_ba", "resident": "Baker, Bob", "peer_resident": "Able, Alice",
                  "evaluator": "Baker, Bob", "evaluatee": "Able, Alice"}
        self.result["matches"].extend([first, second])
        evidence = {
            "evaluator": "Able, Alice", "evaluatee": "Baker, Bob", "team": "Blue", "date": "2026-11-16",
            "evaluator_rotation_source": "Residents row 2", "evaluatee_rotation_source": "Residents row 3",
            "evaluator_team_source": "Teams row 2", "evaluatee_team_source": "Teams row 3", "qualifies_for_match": True,
        }
        self.result["peer_evidence"] = [evidence, dict(evidence)]
        self.result["coverage"] = [{
            "resident": "Able, Alice", "rotation_days": 3, "team_days": 3,
            "missing_team_dates": [], "missing_qgenda_dates": ["2026-11-16"],
            "faculty_status": "Needs review", "peer_status": "Suggested", "status": "Needs review",
            "unresolved_peer_dates": [],
        }]

    def test_peer_direction_routes_to_own_sheet_with_independent_selection(self):
        self.add_peer_matches()
        decisions = {"peer_ab": {"include": True, "notes": "Peer note"}, "peer_ba": {"include": False, "notes": "Check this direction"}}
        data = to_workbook_data(self.result, self.run, DEFAULT_SETTINGS, decisions)
        self.assertEqual(len(data["Residents evaluate faculty"]), 1)
        self.assertEqual(len(data["Faculty evaluate residents"]), 0)
        peers = data["Residents evaluate residents"]
        self.assertEqual(len(peers), 1)
        self.assertEqual(peers[0][2:5], ["Able, Alice", "Baker, Bob", 3])
        self.assertEqual(peers[0][-1], "Peer note")
        review = next(row for row in data["Needs review"] if "Baker, Bob evaluates Able, Alice" in row[2])
        self.assertIn("Check this direction", review[2])
        self.assertIn("Resident evaluates resident", review[2])
        self.assertEqual(data["Coverage"][0][5:7], ["Needs review", "Suggested"])

    def test_peer_evidence_keeps_both_sources_and_avoids_duplicate_days(self):
        self.add_peer_matches()
        data = to_workbook_data(self.result, self.run, DEFAULT_SETTINGS)
        rows = data["Peer match detail"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0:4], ["Able, Alice", "Baker, Bob", "Blue", date(2026, 11, 16)])
        self.assertEqual(rows[0][5:], ["Residents row 2", "Residents row 3", "Teams row 2", "Teams row 3"])
        self.result["peer_evidence"][0]["qualifies_for_match"] = False
        self.result["peer_evidence"] = self.result["peer_evidence"][:1]
        below = to_workbook_data(self.result, self.run, DEFAULT_SETTINGS)
        self.assertIn("below minimum peer shared days", below["Peer match detail"][0][4])

    def test_peer_workbook_preserves_literal_notes_and_native_table_controls(self):
        self.add_peer_matches()
        decisions = {"peer_ab": {"include": True, "notes": "=2+2"}}
        book = openpyxl.load_workbook(io.BytesIO(build_excel(self.result, self.run, DEFAULT_SETTINGS, decisions, detailed=True)))
        self.assertEqual(book.sheetnames, SHEETS)
        sheet = book["Residents evaluate residents"]
        self.assertEqual([sheet[f"{col}7"].value for col in "DEF"], ["Able, Alice", "Baker, Bob", 3])
        self.assertEqual([sheet[f"{col}8"].value for col in "DE"], ["Baker, Bob", "Able, Alice"])
        self.assertEqual(sheet["J7"].value, "=2+2")
        self.assertEqual(sheet["J7"].data_type, "s")
        self.assertEqual(sheet.tables["WardTable3"].ref, "B6:J8")
        self.assertEqual(sheet.freeze_panes, "A7")
        self.assertIn("I7:I8", [str(item.sqref) for item in sheet.data_validations.dataValidation])
        self.assertEqual(book["Peer match detail"]["E7"].value, datetime(2026, 11, 16))
        self.assertEqual(book["Peer match detail"]["G7"].value, "Residents row 2")
        self.assertEqual(book["Coverage"]["G7"].value, "Needs review")
        self.assertEqual(book["Coverage"]["H7"].value, "Suggested")

    def test_peer_csv_names_both_people_and_applies_review_decisions(self):
        self.add_peer_matches()
        self.result["matches"][-1]["status"] = "Needs review"
        payload = build_assignment_csv(self.result, {"peer_ab": {"include": True, "notes": "@reviewed"}})
        rows = list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))
        peers = [row for row in rows if row["Evaluation direction"] == "Resident evaluates resident"]
        self.assertEqual(len(peers), 1)
        self.assertEqual(peers[0]["Evaluator"], "Able, Alice")
        self.assertEqual(peers[0]["Person evaluated"], "Baker, Bob")
        self.assertEqual(peers[0]["Notes"], "'@reviewed")

    def test_peer_threshold_and_unresolved_teammates_are_explained(self):
        self.add_peer_matches()
        self.result["coverage"][0]["unresolved_peer_dates"] = ["2026-11-17"]
        settings = deepcopy(DEFAULT_SETTINGS)
        settings["rotations"]["Ward A"]["peer_min_overlap_days"] = 4
        data = to_workbook_data(self.result, self.run, settings)
        self.assertIn("Peer names need review: 2026-11-17", data["Coverage"][0][-1])
        run = dict(data["Run settings"])
        self.assertEqual(run["Minimum daytime peer shared days"], 4)
        self.assertIn("QGenda coverage does not determine peer matches", run["Daytime peer exposure definition"])

    def test_simple_default_has_only_four_columns_and_preserves_selection(self):
        self.add_peer_matches()
        decisions = {"one": {"include": False}, "two": {"include": True}, "peer_ba": {"include": False}}
        book = openpyxl.load_workbook(io.BytesIO(build_excel(self.result, self.run, DEFAULT_SETTINGS, decisions)))
        self.assertEqual(book.sheetnames, SIMPLE_SHEETS)
        for name, headers in zip(SIMPLE_SHEETS, SIMPLE_HEADERS):
            sheet = book[name]
            self.assertEqual([sheet.cell(6, column).value for column in range(2, 6)], headers)
            self.assertTrue(all(cell.value is None for row in sheet.iter_rows(min_col=6) for cell in row))
        self.assertEqual(book["Residents evaluate faculty"]["D7"].value, "Pending, Resident")
        self.assertEqual(book["Residents evaluate residents"]["D7"].value, "Able, Alice")
        self.assertEqual(book["Residents evaluate residents"]["E7"].value, "Baker, Bob")
        self.assertIsNone(book["Residents evaluate residents"]["D8"].value)

    def test_simple_list_sorts_people_and_discloses_held_assignments(self):
        self.add_peer_matches()
        self.result["matches"].reverse()
        data = to_simple_workbook_data(self.result, self.run, DEFAULT_SETTINGS)
        peers = data["Residents evaluate residents"]
        self.assertEqual([row[2] for row in peers], ["Able, Alice", "Baker, Bob"])
        self.assertIn("1 more assignment needs review", data["_notes"]["Residents evaluate faculty"])
        self.assertIn("Block 6 | Nov 16 to Dec 13, 2026", data["_notes"]["Residents evaluate faculty"])
        self.assertEqual(len(data["Residents evaluate faculty"]), 1)


if __name__ == "__main__":
    unittest.main()
