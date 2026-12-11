"""Exercise parser output through matching using fictional source files."""

from copy import deepcopy
import csv
import io
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import DEFAULT_SETTINGS
from matching import match_ward_a, resolve_name
from parsers import parse_qgenda, parse_resident_schedule, parse_team_schedule


def upload(rows):
    buffer = io.StringIO()
    csv.writer(buffer).writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


def settings():
    result = deepcopy(DEFAULT_SETTINGS)
    result["rotations"]["Ward A"]["fixed_assignments"] = []
    result["rotations"]["Ward A"]["directions"] = ["Resident evaluates faculty"]
    return result


def resident_table(rows):
    return parse_resident_schedule(upload([["Resident", "Rotation", "Start date", "End date"]] + rows), "residents.csv")


def team_table(rows):
    return parse_team_schedule(upload([["Resident", "Team", "Start date", "End date"]] + rows), "teams.csv")


def qgenda_table(rows):
    return parse_qgenda(upload([["Date", "Staff", "Task"]] + rows), "qgenda.csv")


class ParsedMatchingTests(unittest.TestCase):
    def test_year_rollover_and_senior_alias_keep_correct_intervals(self):
        residents = parse_resident_schedule(upload([
            ["Person", "Block 7 (12/14/2026 - 01/10/2027)"],
            ["Example, Alex", "Ward\u00a0A\u00a0Intern (12/28 - 1/10)"],
            ["Sample, Robin", "Ward A Sr (12/28 - 1/10)"],
        ]), "residents.csv")
        teams = team_table([
            ["Alex Example", "Blue", "2026-12-28", "2027-01-10"],
            ["Robin Sample", "White", "2026-12-28", "2027-01-10"],
        ])
        faculty = qgenda_table([
            ["2026-12-28", "Teacher, Taylor", "Rounder 1 7a-7p"],
            ["2027-01-10", "Teacher, Taylor", "Rounder 1 7a-7p"],
            ["2027-01-10", "Tutor, Jordan", "Rounder 2 7a-7p"],
            ["2027-01-11", "Teacher, Taylor", "Rounder 1 7a-7p"],
        ])
        result = match_ward_a(residents, teams, faculty, settings(), "2026-12-14", "2027-01-10")
        by_resident = {row["resident"]: row for row in result["matches"]}
        self.assertEqual(2, len(by_resident))
        self.assertEqual(["2026-12-28", "2027-01-10"], by_resident["Example, Alex"]["dates"])
        self.assertEqual("Tutor, Jordan", by_resident["Sample, Robin"]["attending"])

    def test_missing_blue_is_not_inferred_from_white_file(self):
        residents = resident_table([
            ["Example, Alex", "Ward A Intern", "2026-11-16", "2026-11-16"],
            ["Sample, Robin", "Ward A Sr", "2026-11-16", "2026-11-16"],
        ])
        teams = team_table([["Alex Example", "White", "2026-11-16", "2026-11-16"]])
        faculty = qgenda_table([
            ["2026-11-16", "Teacher, Taylor", "Rounder 1"],
            ["2026-11-16", "Tutor, Jordan", "Rounder 2"],
        ])
        result = match_ward_a(residents, teams, faculty, settings(), "2026-11-16", "2026-11-16")
        self.assertEqual({"Example, Alex"}, {row["resident"] for row in result["matches"]})
        self.assertTrue(any(row["code"] == "missing_team_dates" and row["person"] == "Sample, Robin" for row in result["issues"]))

    def test_surname_only_needs_explicit_alias(self):
        residents = resident_table([["Example, Alex", "Ward A Intern", "2026-11-16", "2026-11-16"]])
        teams = team_table([["Example", "Blue", "2026-11-16", "2026-11-16"]])
        faculty = qgenda_table([["2026-11-16", "Teacher, Taylor", "Rounder 1"]])
        configured = settings()
        unresolved = match_ward_a(residents, teams, faculty, configured, "2026-11-16", "2026-11-16")
        self.assertEqual([], unresolved["matches"])
        configured["name_aliases"]["residents"]["Example"] = "Example, Alex"
        resolved = match_ward_a(residents, teams, faculty, configured, "2026-11-16", "2026-11-16")
        self.assertEqual(1, len(resolved["matches"]))
        self.assertEqual("Suggested", resolved["matches"][0]["status"])

    def test_near_identical_full_names_are_not_fuzzy_matched(self):
        roster = ["Example, Jamie", "Example, Jaimie"]
        self.assertEqual("Example, Jamie", resolve_name("Jamie Example", roster)["canonical"])
        self.assertEqual("Example, Jaimie", resolve_name("Jaimie Example", roster)["canonical"])
        self.assertIsNone(resolve_name("J Example", roster)["canonical"])

    def test_different_blocks_have_no_schedule_matches(self):
        residents = resident_table([["Example, Alex", "Ward A Intern", "2026-11-16", "2026-12-13"]])
        teams = team_table([["Alex Example", "White", "2026-11-16", "2026-12-13"]])
        faculty = qgenda_table([["2026-12-14", "Teacher, Taylor", "Rounder 2"]])
        configured = settings()
        configured["rotations"]["Ward A"]["fixed_assignments"] = [{
            "team": "White", "attending": "Taylor Teacher", "enabled": True,
            "directions": ["Resident evaluates faculty"],
        }]
        result = match_ward_a(residents, teams, faculty, configured, "2026-11-16", "2026-12-13")
        self.assertTrue(any(row["code"] == "source_period_mismatch" for row in result["issues"]))
        self.assertEqual([], result["evidence"])
        self.assertEqual(1, len(result["matches"]))
        self.assertEqual("Needs review", result["matches"][0]["status"])
        self.assertIsNone(result["matches"][0]["shared_days"])
        self.assertNotIn("Scheduled overlap", result["matches"][0]["reason"])

    def test_duplicate_qgenda_rows_count_one_shared_day(self):
        residents = resident_table([["Example, Alex", "Ward A", "2026-11-16", "2026-11-16"]])
        teams = team_table([["Alex Example", "Blue", "2026-11-16", "2026-11-16"]])
        faculty = qgenda_table([
            ["2026-11-16", "Teacher, Taylor", "Rounder 1"],
            ["2026-11-16", "Teacher, Taylor", "Rounder 1"],
        ])
        result = match_ward_a(residents, teams, faculty, settings(), "2026-11-16", "2026-11-16")
        self.assertEqual(1, len(result["matches"]))
        self.assertEqual(1, result["matches"][0]["shared_days"])
        self.assertEqual(1, len(result["evidence"]))

    def test_conflicting_teams_withhold_that_date(self):
        residents = resident_table([["Example, Alex", "Ward A", "2026-11-16", "2026-11-17"]])
        teams = team_table([
            ["Alex Example", "Blue", "2026-11-16", "2026-11-17"],
            ["Alex Example", "White", "2026-11-17", "2026-11-17"],
        ])
        faculty = qgenda_table([
            ["2026-11-16", "Teacher, Taylor", "Rounder 1"],
            ["2026-11-17", "Teacher, Taylor", "Rounder 1"],
            ["2026-11-17", "Tutor, Jordan", "Rounder 2"],
        ])
        result = match_ward_a(residents, teams, faculty, settings(), "2026-11-16", "2026-11-17")
        self.assertEqual(1, len(result["matches"]))
        self.assertEqual(["2026-11-16"], result["matches"][0]["dates"])
        self.assertEqual("Needs review", result["matches"][0]["status"])
        self.assertEqual(["2026-11-17"], result["coverage"][0]["conflicting_team_dates"])

    def test_rounder_three_and_ten_do_not_match_blue(self):
        residents = resident_table([["Example, Alex", "Ward A", "2026-11-16", "2026-11-16"]])
        teams = team_table([["Alex Example", "Blue", "2026-11-16", "2026-11-16"]])
        faculty = qgenda_table([
            ["2026-11-16", "Teacher, Taylor", "Rounder 3 7a-7p"],
            ["2026-11-16", "Tutor, Jordan", "Rounder 10 7a-7p"],
        ])
        result = match_ward_a(residents, teams, faculty, settings(), "2026-11-16", "2026-11-16")
        self.assertEqual([], result["matches"])
        self.assertTrue(any(row["code"] == "unmapped_rounder_task" for row in result["issues"]))

    def test_person_specific_parser_error_keeps_resident_under_review(self):
        residents = resident_table([["Example, Alex", "Ward A", "2026-11-16", "2026-11-16"]])
        teams = team_table([
            ["Alex Example", "Blue", "2026-11-16", "2026-11-16"],
            ["Alex Example", "White", "invalid", "2026-11-16"],
        ])
        faculty = qgenda_table([["2026-11-16", "Teacher, Taylor", "Rounder 1"]])
        result = match_ward_a(residents, teams, faculty, settings(), "2026-11-16", "2026-11-16")
        self.assertEqual(1, len(result["matches"]))
        self.assertEqual("Needs review", result["matches"][0]["status"])
        self.assertFalse(result["stats"]["all_required_coverage_known"])

    def test_malformed_faculty_row_prevents_false_complete_status(self):
        residents = resident_table([["Example, Alex", "Ward A", "2026-11-16", "2026-11-16"]])
        teams = team_table([["Alex Example", "Blue", "2026-11-16", "2026-11-16"]])
        faculty = qgenda_table([
            ["2026-11-16", "Teacher, Taylor", "Rounder 1"],
            ["invalid", "Tutor, Jordan", "Rounder 1"],
        ])
        result = match_ward_a(residents, teams, faculty, settings(), "2026-11-16", "2026-11-16")
        self.assertEqual(1, len(result["matches"]))
        self.assertEqual("Needs review", result["matches"][0]["status"])
        self.assertFalse(result["stats"]["all_required_coverage_known"])

    def test_two_distinct_attendings_on_one_team_day_need_review(self):
        residents = resident_table([["Example, Alex", "Ward A", "2026-11-16", "2026-11-16"]])
        teams = team_table([["Alex Example", "Blue", "2026-11-16", "2026-11-16"]])
        faculty = qgenda_table([
            ["2026-11-16", "Teacher, Taylor", "Rounder 1"],
            ["2026-11-16", "Tutor, Jordan", "Rounder 1"],
        ])
        result = match_ward_a(residents, teams, faculty, settings(), "2026-11-16", "2026-11-16")
        self.assertEqual(2, len(result["matches"]))
        self.assertEqual({"Needs review"}, {row["status"] for row in result["matches"]})
        self.assertFalse(result["stats"]["all_required_coverage_known"])


if __name__ == "__main__":
    unittest.main()
