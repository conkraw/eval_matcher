"""Dated night assignments and service boundaries that affect matching."""

import csv
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from parsers import parse_night_schedule, parse_team_schedule


def csv_bytes(rows):
    buffer = io.StringIO()
    csv.writer(buffer).writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


def parse_tables(tables, **kwargs):
    with patch("parsers.read_tables", return_value=tables):
        return parse_night_schedule(b"fixture", "wards.xlsx", **kwargs)


def setup(start="2026-11-16", end="2026-12-13"):
    return {"name": "Block Setup", "rows": [["Block start date", start], ["Block end date", end]]}


class NightParserTests(unittest.TestCase):
    def test_day_only_upload_is_quiet(self):
        data = csv_bytes([
            ["Resident", "Team", "Start date", "End date"],
            ["Alex Example", "Blue", "2026-11-16", "2026-11-29"],
        ])
        nights = parse_night_schedule(data, "teams.csv")
        days = parse_team_schedule(data, "teams.csv")
        self.assertEqual([], nights["records"])
        self.assertEqual([], nights["issues"])
        self.assertFalse(nights["meta"]["has_night_layout"])
        self.assertEqual(1, len(days["records"]))

    def test_setup_supplies_year_for_senior_and_ed_cards(self):
        nights = {"name": "Night Team", "rows": [
            ["NIGHT TEAM | SENIORS"], ["Senior"], ["#VALUE!"],
            ["Name: Alex Example"], ["PGY: 3"], ["Dates: 11/16-11/29"], ["Service: Gen Peds:"],
        ]}
        ed = {"name": "Night ED Admit", "rows": [
            ["NIGHT ED ADMIT"], ["Night ED Admit 1"], ["Name:Robin Sample"], ["Dates: 11/30-12/6"],
        ]}
        result = parse_tables([nights, ed, setup()])
        self.assertEqual([], result["issues"])
        self.assertEqual(2, len(result["records"]))
        self.assertEqual("Night Gen Peds", result["records"][0]["team"])
        self.assertEqual("night_team", result["records"][0]["assignment_kind"])
        self.assertEqual("2026-11-29", result["records"][0]["end_date"])
        self.assertEqual("Night ED Admit", result["records"][1]["service"])
        self.assertEqual("2026-12-06", result["records"][1]["end_date"])
        self.assertIn("row 6", result["records"][0]["date_source"])
        self.assertIn("Service: Gen Peds:", result["records"][0]["notes"])

    def test_intern_service_weeks_are_separate_intervals(self):
        result = parse_tables([setup(), {"name": "Night Team", "rows": [
            ["NIGHT TEAM | INTERNS"], ["Intern"], ["Name: Alex Example"],
            ["Dates: 11/16-11/29"], ["Subspecialty — week(s): 11/16-11/21"],
            ["Gen Peds — week(s): 11/22-11/29"],
        ]}])
        self.assertEqual([], result["issues"])
        self.assertEqual([
            ("Night Subspecialty", "2026-11-16", "2026-11-21"),
            ("Night Gen Peds", "2026-11-22", "2026-11-29"),
        ], [(r["team"], r["start_date"], r["end_date"]) for r in result["records"]])
        self.assertEqual(3, len(result["records"][0]["source_refs"]))

    def test_invalid_service_week_is_not_expanded_to_whole_card(self):
        result = parse_tables([setup(), {"name": "Night Team", "rows": [
            ["NIGHT TEAM | INTERNS"], ["Intern"], ["Name: Alex Example"],
            ["Dates: 11/16-11/29"], ["Subspecialty — week(s): 11/16-11/21"],
            ["Gen Peds — week(s): 11/22-12/6"],
        ]}])
        self.assertEqual(1, len(result["records"]))
        self.assertEqual("2026-11-21", result["records"][0]["end_date"])
        self.assertEqual("invalid_night_service_dates", result["issues"][0]["code"])

    def test_missing_individual_dates_never_use_selected_whole_period(self):
        data = csv_bytes([["NIGHT ED ADMIT"], ["Name: Alex Example"], ["Dates:"]])
        result = parse_night_schedule(data, "night_ed_admit.csv", default_start="2026-11-16", default_end="2026-12-13")
        self.assertEqual([], result["records"])
        self.assertEqual("invalid_night_card_dates", result["issues"][0]["code"])

    def test_year_is_not_guessed_without_header_setup_or_selected_period(self):
        data = csv_bytes([["NIGHT ED ADMIT"], ["Name: Alex Example"], ["Dates: 11/16-11/29"]])
        unknown = parse_night_schedule(data, "nights.csv")
        self.assertEqual([], unknown["records"])
        known = parse_night_schedule(data, "nights.csv", default_start="2026-11-16", default_end="2026-12-13")
        self.assertEqual("2026-11-16", known["records"][0]["start_date"])

    def test_new_year_service_span_uses_block_context(self):
        result = parse_tables([setup("2026-12-14", "2027-01-10"), {"name": "Night Team", "rows": [
            ["NIGHT TEAM | SENIORS"], ["Senior"], ["Name: Alex Example"],
            ["Dates: 12/28-1/10"], ["Service: Subspecialty"],
        ]}])
        self.assertEqual([], result["issues"])
        self.assertEqual("2026-12-28", result["records"][0]["start_date"])
        self.assertEqual("2027-01-10", result["records"][0]["end_date"])

    def test_cross_cover_roles_placeholder_skips_and_section_dates(self):
        table = {"name": "Saturday Night XC", "rows": [
            ["SATURDAY NIGHT CROSS-COVER 1 | Date: 11/21", "SATURDAY NIGHT CROSS-COVER 1 | Date: __________", "", "", ""],
            ["Inpatient Consult / Senior", "Subspecialty Senior", "Inpatient Intern", "Subspecialty Intern", "PM ED Admit"],
            ["Name: Alex Example", "Name: Robin Sample", "Name: Casey Fiction", "Name: Jordan Fiction", "Name: Taylor Sample"],
            ["PGY: 2", "PGY: 3", "PGY: 1", "PGY: 1", "PGY: 3"],
            ["SATURDAY NIGHT CROSS-COVER 2 | Date:11/29", "SATURDAY NIGHT CROSS-COVER 2 | Date: __________"],
            ["Inpatient Intern", "Subspecialty Intern"],
            ["Name: Blair Example", "Name:"],
        ]}
        result = parse_tables([table, setup()])
        self.assertEqual(6, len(result["records"]))
        self.assertEqual(["Gen Peds", "Subspecialty", "Gen Peds", "Subspecialty", "Night ED Admit"], [r["service"] for r in result["records"][:5]])
        self.assertTrue(all(r["start_date"] == "2026-11-21" and not r["needs_review"] for r in result["records"][:5]))
        self.assertEqual("2026-11-29", result["records"][-1]["start_date"])
        self.assertTrue(result["records"][-1]["needs_review"])
        self.assertEqual(1, len(result["issues"]))
        self.assertEqual("night_cross_cover_date_needs_review", result["issues"][0]["code"])
        self.assertIn("Sunday", result["issues"][0]["message"])

    def test_missing_cross_cover_date_does_not_borrow_previous_section(self):
        result = parse_tables([setup(), {"name": "Saturday Night XC", "rows": [
            ["SATURDAY NIGHT CROSS-COVER 1 | Date: 11/21"], ["Inpatient Intern"], ["Name: Alex Example"],
            ["SATURDAY NIGHT CROSS-COVER 2 | Date: __________"], ["Inpatient Intern"], ["Name: Robin Sample"],
        ]}])
        self.assertEqual(1, len(result["records"]))
        self.assertEqual("Alex Example", result["records"][0]["resident_raw"])
        self.assertEqual("invalid_night_cross_cover_card", result["issues"][0]["code"])

    def test_night_rows_keep_explicit_dates_and_skip_day_rows(self):
        result = parse_night_schedule(csv_bytes([
            ["Resident", "Team", "Start date", "End date", "Notes"],
            ["Alex Example", "Blue", "2026-11-16", "2026-11-29", "day"],
            ["Robin Sample", "Night Gen Peds", "2026-11-16", "2026-11-29", "night"],
        ]), "assignments.csv")
        self.assertEqual([], result["issues"])
        self.assertEqual(1, len(result["records"]))
        self.assertEqual("Robin Sample", result["records"][0]["resident_raw"])
        self.assertEqual("night", result["records"][0]["notes"])
        self.assertEqual("night_team", result["records"][0]["assignment_kind"])

    def test_cross_cover_row_requires_one_night_and_keeps_literal_sunday(self):
        result = parse_night_schedule(csv_bytes([
            ["Resident", "Service", "Date", "Assignment kind"],
            ["Alex Example", "Gen Peds", "2026-11-29", "saturday_cross_cover"],
        ]), "assignments.csv")
        self.assertEqual(1, len(result["records"]))
        self.assertEqual("2026-11-29", result["records"][0]["start_date"])
        self.assertTrue(result["records"][0]["needs_review"])

    def test_night_ed_data_row_does_not_reclassify_other_rows(self):
        result = parse_night_schedule(csv_bytes([
            ["Resident", "Team", "Start date", "End date"],
            ["Alex Example", "Blue", "2026-11-16", "2026-11-29"],
            ["Robin Sample", "Night Gen Peds", "2026-11-16", "2026-11-29"],
            ["Casey Fiction", "Night ED Admit", "2026-11-16", "2026-11-29"],
        ]), "assignments.csv")
        self.assertEqual([], result["issues"])
        self.assertEqual([("Robin Sample", "night_team"), ("Casey Fiction", "night_ed_admit")],
                         [(r["resident_raw"], r["assignment_kind"]) for r in result["records"]])

    def test_invalid_present_row_date_is_not_replaced_by_default(self):
        result = parse_night_schedule(csv_bytes([
            ["Resident", "Team", "Start date", "End date"],
            ["Alex Example", "Night Gen Peds", "bad date", "2026-11-29"],
        ]), "assignments.csv", default_start="2026-11-16", default_end="2026-12-13")
        self.assertEqual([], result["records"])
        self.assertEqual("invalid_night_assignment_row", result["issues"][0]["code"])


if __name__ == "__main__":
    unittest.main()
