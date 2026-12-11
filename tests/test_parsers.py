"""Boundary cases that change who can be matched."""

import csv
import io
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from parsers import parse_qgenda, parse_resident_schedule, parse_team_schedule, read_tables


def csv_bytes(rows, encoding="utf-8-sig"):
    buffer = io.StringIO()
    csv.writer(buffer).writerows(rows)
    return buffer.getvalue().encode(encoding)


class ResidentParserTests(unittest.TestCase):
    def test_continuation_rows_and_new_year_use_block_context(self):
        data = csv_bytes([
            ["Person", "Block 7 (12/14/2026 - 01/10/2027)"],
            ["R1", ""], ["(Pediatrics)", ""],
            ["Example, Alex", "Ward\u00a0A\u00a0Intern (12/14 - 12/27)"],
            ["", "Other (12/28 - 1/3)"],
            ["", "Ward A Intern (1/4 - 1/10)"],
            ["Sample, Robin", "Ward A Intern"],
        ])
        result = parse_resident_schedule(data, "resident.csv")
        self.assertEqual([], result["issues"])
        self.assertEqual(4, len(result["records"]))
        self.assertEqual("2027-01-04", result["records"][2]["start_date"])
        self.assertEqual("Example, Alex", result["records"][2]["resident"])
        self.assertEqual("Ward A Intern", result["records"][0]["rotation"])
        self.assertEqual("2026-12-14", result["records"][3]["start_date"])
        self.assertEqual("R1", result["records"][0]["role"])
        self.assertEqual("Pediatrics", result["records"][0]["program"])

    def test_section_break_does_not_attach_rotations_to_previous_person(self):
        data = csv_bytes([
            ["Person", "Block 1 (07/01/2026 - 07/26/2026)"],
            ["Example, Alex", "Ward A Intern"],
            ["R2", ""], ["(Pediatrics)", ""], ["", "Ward A Sr"],
        ])
        result = parse_resident_schedule(data, "resident.csv")
        self.assertEqual(1, len(result["records"]))
        self.assertTrue(any(item["code"] == "missing_resident" for item in result["issues"]))

    def test_out_of_block_interval_is_not_silently_clamped(self):
        data = csv_bytes([
            ["Person", "Block 1 (07/01/2026 - 07/26/2026)"],
            ["Example, Alex", "Ward A Intern (7/20 - 8/3)"],
        ])
        result = parse_resident_schedule(data, "resident.csv")
        self.assertEqual([], result["records"])
        self.assertTrue(any(item["code"] == "invalid_rotation_dates" for item in result["issues"]))

    def test_row_table_requires_explicit_years(self):
        data = csv_bytes([
            ["Resident", "Rotation", "Start date", "End date"],
            ["Example, Alex", "Ward A", "12/14", "1/10"],
            ["Sample, Robin", "Ward A", "2026-12-14", "2027-01-10"],
        ])
        result = parse_resident_schedule(data, "resident.csv")
        self.assertEqual(1, len(result["records"]))
        self.assertEqual("Sample, Robin", result["records"][0]["resident"])
        self.assertEqual("invalid_resident_row", result["issues"][0]["code"])


class TeamParserTests(unittest.TestCase):
    def test_mixed_workbook_selects_blue_white_and_skips_other_rosters(self):
        def card(team, name):
            return [
                ["BLOCK 6 WARD COVERAGE | November 16, 2026 to December 13, 2026"],
                [f"GENERAL PEDIATRICS {team.upper()} TEAM"],
                [f"{team} Intern"], ["#VALUE!"],
                [f"Name: {name}"], ["Rotation dates: 11/16-12/13"],
            ]
        tables = [
            {"name": "White Team", "rows": card("White", "Alex Example")},
            {"name": "Sheet 2", "rows": card("Blue", "Robin Sample")},
            {"name": "Heme-Onc (Ward B)", "rows": [["Name: Casey Fiction"], ["Rotation dates:"]]},
            {"name": "Night Team", "rows": [["Name: Jordan Fiction"], ["#VALUE!"]]},
            {"name": "Saturday Night XC", "rows": [["Name:"], ["#VALUE!"]]},
        ]
        with patch("parsers.read_tables", return_value=tables):
            result = parse_team_schedule(b"fixture", "mixed_workbook.xlsx")
        self.assertEqual(2, len(result["records"]))
        self.assertEqual({"Alex Example", "Robin Sample"}, {row["resident_raw"] for row in result["records"]})
        self.assertEqual({"Blue", "White"}, {row["team"] for row in result["records"]})
        self.assertEqual(["White Team", "Sheet 2"], result["meta"]["selected_sheets"])
        self.assertEqual(["Heme-Onc (Ward B)", "Night Team", "Saturday Night XC"], result["meta"]["skipped_sheets"])
        self.assertEqual(["unrelated_team_sheets_skipped"], [item["code"] for item in result["issues"]])
        self.assertEqual("info", result["issues"][0]["severity"])

    def test_unknown_ward_a_sheet_is_visible_for_review(self):
        tables = [
            {"name": "White Team", "rows": [["Resident", "Team", "Start date", "End date"], ["Alex Example", "White", "2026-11-16", "2026-12-13"]]},
            {"name": "Ward A Additional Coverage", "rows": [["Unsupported schedule layout"]]},
            {"name": "Block Setup", "rows": [["Block number", 6]]},
        ]
        with patch("parsers.read_tables", return_value=tables):
            result = parse_team_schedule(b"fixture", "mixed_workbook.xlsx")
        self.assertEqual(1, len(result["records"]))
        self.assertIn("Ward A Additional Coverage", result["meta"]["selected_sheets"])
        self.assertTrue(any(item["code"] == "unrecognized_team_sheet" for item in result["issues"]))

    def test_cards_preserve_notes_and_resolve_year_from_header(self):
        data = csv_bytes([
            ["BLOCK 7 WARD COVERAGE | December 14, 2026 \u2013 January 10, 2027", "", "", ""],
            ["GENERAL PEDIATRICS \u2014 WHITE TEAM", "", "", ""],
            ["White Senior", "", "White Intern", ""],
            ["Name: Alex Example", "", "Name: Robin Sample", ""],
            ["PGY: 3", "", "PGY: 1", ""],
            ["Rotation dates: 12/14-12/27", "", "Rotation dates:12/28-1/10", ""],
            ["Clinic: Afternoon: 12/15", "", "Weekend shifts: 1/2-3", ""],
        ], "cp1252")
        result = parse_team_schedule(data, "teams.csv")
        self.assertEqual([], result["issues"])
        self.assertEqual(2, len(result["records"]))
        self.assertEqual("2027-01-10", result["records"][1]["end_date"])
        self.assertEqual("White", result["records"][0]["team"])
        self.assertIn("Clinic: Afternoon: 12/15", result["records"][0]["notes"])
        self.assertTrue(result["meta"]["notes_not_applied"])

    def test_unknown_year_does_not_use_current_year(self):
        data = csv_bytes([["White Intern"], ["Name: Alex Example"], ["Rotation dates:11/16-11/29"]])
        result = parse_team_schedule(data, "white.csv")
        self.assertEqual([], result["records"])
        self.assertEqual("incomplete_team_card", result["issues"][0]["code"])

    def test_selected_defaults_are_explicit_and_reported(self):
        data = csv_bytes([["Resident", "Team"], ["Alex Example", "Blue"]])
        result = parse_team_schedule(data, "team.csv", default_start="2026-11-16", default_end="2026-12-13")
        self.assertEqual(1, len(result["records"]))
        self.assertEqual("2026-11-16", result["records"][0]["start_date"])
        self.assertEqual("team_dates_from_selected_period", result["issues"][0]["code"])

    def test_invalid_present_date_is_not_replaced_by_selected_default(self):
        data = csv_bytes([["Resident", "Team", "Start date", "End date"], ["Alex Example", "Blue", "bad date", "2026-12-13"]])
        result = parse_team_schedule(data, "team.csv", default_start="2026-11-16", default_end="2026-12-13")
        self.assertEqual([], result["records"])
        self.assertEqual("invalid_team_row", result["issues"][0]["code"])


class QGendaParserTests(unittest.TestCase):
    def test_staff_calendar_preserves_comma_names_and_padding_dates(self):
        data = csv_bytes([
            ["Monday", "", "Tuesday", ""],
            ["January 11, 2027", "", "January 12, 2027", ""],
            ["Example, Alex", "Rounder 1 7a-7p", "", ""],
            ["Sample, Robin", "Rounder 2 7a-7p", "", ""],
        ])
        result = parse_qgenda(data, "qgenda.csv")
        self.assertEqual([], result["issues"])
        self.assertEqual(2, len(result["records"]))
        self.assertEqual("Example, Alex", result["records"][0]["attending"])
        self.assertEqual(["2027-01-11", "2027-01-12"], result["meta"]["coverage_dates"])
        self.assertEqual(["2027-01-11"], result["meta"]["assignment_dates"])
        self.assertEqual("2027-01-11", result["meta"]["date_end"])

    def test_repeated_week_headers_change_dates(self):
        data = csv_bytes([
            ["Monday", ""], ["December 28, 2026", ""], ["Example, Alex", "Rounder 1"],
            ["Monday", ""], ["January 4, 2027", ""], ["Example, Alex", "Rounder 1"],
        ])
        result = parse_qgenda(data, "qgenda.csv")
        self.assertEqual(["2026-12-28", "2027-01-04"], [r["date"] for r in result["records"]])

    def test_row_table_invalid_row_stays_visible(self):
        data = csv_bytes([
            ["Date", "Staff", "Task"],
            ["2026-12-14", "Example, Alex", "Rounder 1"],
            ["2026-12-15", "", "Rounder 2"],
        ])
        result = parse_qgenda(data, "qgenda.csv")
        self.assertEqual(1, len(result["records"]))
        self.assertEqual("invalid_qgenda_row", result["issues"][0]["code"])

    def test_arbitrary_date_document_is_not_claimed_as_calendar(self):
        result = parse_qgenda(csv_bytes([["Report date", "2026-12-14"], ["Notes", "Meeting"]]), "notes.csv")
        self.assertEqual([], result["records"])
        self.assertTrue(any(item["code"] == "unrecognized_qgenda_format" for item in result["issues"]))

    def test_unsupported_file_reports_error(self):
        result = parse_qgenda(b"not an Excel file", "qgenda.xls")
        self.assertEqual([], result["records"])
        self.assertEqual("unreadable_file", result["issues"][0]["code"])

    def test_csv_embedded_newline_is_one_cell(self):
        tables = read_tables(csv_bytes([["A", "B"], ["line one\nline two", "text"]]), "test.csv")
        self.assertEqual(2, len(tables[0]["rows"]))
        self.assertEqual("line one\nline two", tables[0]["rows"][1][0])

    def test_calendar_schedule_notes_footer_is_not_an_assignment(self):
        data = csv_bytes([
            ["Monday", "", "Tuesday", ""],
            ["November 16, 2026", "", "November 17, 2026", ""],
            ["Example, Alex", "Rounder 1 7a-7p", "Sample, Robin", "Rounder 2 7a-7p"],
            ["Schedule Notes:", "", "", ""],
            ["11/16/2026 Mon Example, Alex Off note", "", "", ""],
            ["11/17/2026 Tue Sample, Robin Rounder 2 coverage comment", "", "", ""],
        ])
        result = parse_qgenda(data, "qgenda.csv")
        self.assertEqual(2, len(result["records"]))
        self.assertEqual(2, len(result["meta"]["schedule_notes"]))
        self.assertEqual("11/17/2026 Tue Sample, Robin Rounder 2 coverage comment", result["meta"]["schedule_notes"][1]["text"])
        self.assertEqual(6, result["meta"]["schedule_notes"][1]["source_row"])
        self.assertFalse(any(item["code"] == "incomplete_calendar_assignment" for item in result["issues"]))
        self.assertEqual(["info"], [item["severity"] for item in result["issues"]])
        self.assertEqual("qgenda_schedule_notes", result["issues"][0]["code"])


if __name__ == "__main__":
    unittest.main()
