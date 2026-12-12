import csv
from copy import deepcopy
from datetime import datetime
import io
from pathlib import Path
import sys
import unittest

import openpyxl
from openpyxl.comments import Comment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from peds_em_parsers import parse_em_schedule


def csv_bytes(rows):
    output = io.StringIO()
    csv.writer(output).writerows(rows)
    return output.getvalue().encode()


def workbook_bytes(rows, comments=None):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Page 1"
    for address, value in rows.items():
        sheet[address] = value
    for address, value in (comments or {}).items():
        sheet[address].comment = Comment(value, "Schedule")
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def calendar(notes=()):
    values = {
        "A1": "Emergency Medicine",
        "A4": "Monday", "C4": "Tuesday",
        "A5": "November 16, 2026", "C5": "November 17, 2026",
        "A6": "Peds, OSR", "B6": "Peds Res 6a-3p",
        "C6": "Peds 2, OSR", "D6": "Peds Res 10p-7a",
        "A7": "Faculty, Alex", "B7": "Peds Day 6a-2p",
        "C7": "Faculty, Blair", "D7": "Peds ON 10p-6a",
        "A9": "Schedule Notes:",
    }
    values.update({f"A{row}": note for row, note in enumerate(notes, 10)})
    return values


class PedsEMParserTests(unittest.TestCase):
    def test_all_five_resident_shift_intervals(self):
        tasks = ["Peds Res 6a-3p", "Peds Res 9a-6p", "Peds Res 2p-11p", "Peds Res 5p-2a", "Peds Res 10p-7a"]
        data = csv_bytes([["Date", "Staff", "Task"]] + [["2026-11-16", f"Resident, Example {letter}", task] for letter, task in zip("ABCDE", tasks)])
        result = parse_em_schedule(data, "shifts.csv")
        self.assertEqual(result["meta"]["role_counts"], {"resident": 5, "faculty": 0})
        expected = [("06:00", "2026-11-16T15:00"), ("09:00", "2026-11-16T18:00"), ("14:00", "2026-11-16T23:00"), ("17:00", "2026-11-17T02:00"), ("22:00", "2026-11-17T07:00")]
        for row, (start, end) in zip(result["records"], expected):
            self.assertEqual(row["start_datetime"], "2026-11-16T" + start)
            self.assertEqual(row["end_datetime"], end)
            self.assertEqual((datetime.fromisoformat(end) - datetime.fromisoformat(row["start_datetime"])).total_seconds(), 9 * 3600)

    def test_footer_names_use_date_staff_and_task_key(self):
        result = parse_em_schedule(workbook_bytes(calendar([
            "11/16/2026 Mon Peds, OSR Peds Res 6a-3p Robin Resident",
            "11/17/2026 Tue Peds 2, OSR Peds Res 10p-7a Casey Resident",
        ])), "combined.xlsx")
        residents = [row for row in result["records"] if row["role"] == "resident"]
        self.assertEqual([row["person_raw"] for row in residents], ["Robin Resident", "Casey Resident"])
        self.assertTrue(all(row["is_local_placeholder"] and not row["needs_review"] for row in residents))
        self.assertTrue(all(len(row["source_refs"]) == 2 for row in residents))
        self.assertEqual(result["meta"]["detected_role"], "combined")
        self.assertEqual(result["meta"]["role_counts"], {"resident": 2, "faculty": 2})
        self.assertEqual(len(result["meta"]["schedule_notes"]), 2)

    def test_neighboring_dates_or_different_slots_cannot_fill_missing_name(self):
        result = parse_em_schedule(workbook_bytes(calendar([
            "11/15/2026 Sun Peds, OSR Peds Res 6a-3p Wrong Date",
            "11/16/2026 Mon Peds 2, OSR Peds Res 6a-3p Wrong Slot",
            "11/16/2026 Mon Peds, OSR Peds Res 9a-6p Wrong Shift",
        ])), "missing.xlsx")
        residents = [row for row in result["records"] if row["role"] == "resident"]
        self.assertTrue(all(row["person_raw"] == "" and row["needs_review"] for row in residents))
        self.assertEqual(len(result["meta"]["unresolved_resident_shifts"]), 2)
        self.assertTrue(all(row["review_codes"] == ["em_missing_resident_name"] for row in residents))
        notices = [issue for issue in result["issues"] if issue["code"] == "em_missing_resident_name"]
        self.assertEqual({(issue["shift_key"], issue["date"], issue["role"]) for issue in notices},
                         {(row["shift_key"], row["date"], row["role"]) for row in residents})

    def test_conflicting_notes_do_not_pick_a_name(self):
        result = parse_em_schedule(workbook_bytes(calendar([
            "11/16/2026 Mon Peds, OSR Peds Res 6a-3p Robin Resident",
            "11/16/2026 Mon Peds, OSR Peds Res 6a-3p Casey Resident",
        ])), "conflict.xlsx")
        row = next(row for row in result["records"] if row["staff_raw"] == "Peds, OSR")
        self.assertEqual(row["person_raw"], "")
        self.assertEqual(row["review_codes"], ["em_conflicting_resident_names"])
        self.assertTrue(row["needs_review"])
        self.assertIn("Robin Resident", next(issue["message"] for issue in result["issues"] if issue["code"] == "em_conflicting_resident_names"))

    def test_shift_key_is_filename_independent_and_duplicate_rows_merge_refs(self):
        data = csv_bytes([["Date", "Staff", "Task"], ["2026-11-16", "Faculty, Alex", "Peds Day 6a-2p"], ["2026-11-16", "Faculty, Alex", "Peds Day 6a-2p"]])
        first, second = parse_em_schedule(data, "one.csv"), parse_em_schedule(data, "two.csv")
        self.assertEqual(len(first["records"]), 1)
        self.assertEqual(first["records"][0]["shift_key"], second["records"][0]["shift_key"])
        self.assertEqual(len(first["records"][0]["source_refs"]), 2)
        self.assertEqual(first["meta"]["detected_role"], "faculty")

    def test_table_resident_and_notes_columns_are_explicit_names(self):
        data = csv_bytes([
            ["Date", "Staff", "Task", "Resident", "Notes"],
            ["2026-11-16", "Peds, OSR", "Peds Res 6a-3p", "Robin Resident", ""],
            ["2026-11-17", "Peds 2, OSR", "Peds Res 9a-6p", "", "Casey Resident"],
        ])
        result = parse_em_schedule(data, "residents.csv")
        self.assertEqual([row["person_raw"] for row in result["records"]], ["Robin Resident", "Casey Resident"])
        self.assertEqual(result["meta"]["detected_role"], "resident")
        self.assertFalse(any(row["needs_review"] for row in result["records"]))

    def test_table_can_use_resident_column_without_staff(self):
        data = csv_bytes([["Date", "Resident", "Task"], ["2026-11-16", "Robin Resident", "Peds Res 6a-3p"]])
        row = parse_em_schedule(data, "resident.csv")["records"][0]
        self.assertEqual(row["staff_raw"], "Robin Resident")
        self.assertEqual(row["person_raw"], "Robin Resident")

    def test_duplicate_explicit_names_are_preserved_for_conflict_review(self):
        data = csv_bytes([["Date", "Staff", "Task", "Resident"], ["2026-11-16", "Peds, OSR", "Peds Res 6a-3p", "Robin Resident"], ["2026-11-16", "Peds, OSR", "Peds Res 6a-3p", "Casey Resident"]])
        rows = parse_em_schedule(data, "conflict.csv")["records"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({row["shift_key"] for row in rows}), 1)
        self.assertEqual({row["person_raw"] for row in rows}, {"Robin Resident", "Casey Resident"})
        self.assertTrue(all(row["needs_review"] and "em_conflicting_resident_names" in row["review_codes"] for row in rows))

    def test_other_resident_groups_are_preserved_for_roster_filtering(self):
        data = csv_bytes([["Date", "Staff", "Task", "Notes"], ["2026-11-16", "Resident, UPMC", "Peds Res 6a-3p", "External Resident"], ["2026-11-16", "Visitor, Alex", "Peds Res 9a-6p", ""]])
        rows = parse_em_schedule(data, "external.csv")["records"]
        self.assertEqual({row["person_raw"] for row in rows}, {"External Resident", "Visitor, Alex"})
        self.assertTrue(all(not row["is_local_placeholder"] for row in rows))

    def test_numbered_and_med_peds_local_placeholders(self):
        settings = {"rotations": {"Peds EM": {"resident_placeholders": ["Peds, OSR", "Peds 2, OSR", "Peds 3, OSR"]}}}
        data = csv_bytes([["Date", "Staff", "Task", "Notes"], ["2026-11-16", "Peds 4, OSR", "Peds Res 6a-3p", "Robin Resident"], ["2026-11-16", "Med-Peds (Peds), OSR", "Peds Res 2p-11p", "Casey Resident"]])
        rows = parse_em_schedule(data, "family.csv", settings)["records"]
        self.assertTrue(all(row["is_local_placeholder"] and row["is_placeholder"] for row in rows))

    def test_native_cell_comment_can_supply_a_name(self):
        result = parse_em_schedule(workbook_bytes(calendar(), {"A6": "Resident: Robin Resident"}), "comments.xlsx")
        row = next(row for row in result["records"] if row["staff_raw"] == "Peds, OSR")
        self.assertEqual(row["person_raw"], "Robin Resident")
        self.assertTrue(any("cell comment" in ref for ref in row["source_refs"]))

    def test_bad_clock_and_missing_year_are_rejected(self):
        data = csv_bytes([["Date", "Staff", "Task"], ["11/16", "Robin Resident", "Peds Res 6a-3p"], ["2026-11-16", "Robin Resident", "Peds Res 6-3"], ["2026-11-16", "Robin Resident", "Peds Res 6a-25p"]])
        result = parse_em_schedule(data, "bad.csv")
        self.assertEqual(result["records"], [])
        self.assertEqual({issue["code"] for issue in result["issues"] if issue["severity"] == "error"}, {"em_invalid_shift_date", "em_invalid_shift_time"})

    def test_changed_hours_need_enabled_rule_and_can_be_configured(self):
        data = csv_bytes([["Date", "Staff", "Task"], ["2026-11-16", "Robin Resident", "Peds Res 7a-4p"]])
        result = parse_em_schedule(data, "new.csv")
        self.assertEqual(result["records"], [])
        self.assertTrue(any(issue["code"] == "em_unconfigured_shift_task" for issue in result["issues"]))
        result = parse_em_schedule(data, "new.csv", {"rotations": {"Peds EM": {"resident_tasks": ["Peds Res 7a-4p"]}}})
        self.assertEqual(result["records"][0]["start_datetime"], "2026-11-16T07:00")

    def test_exact_role_mapping_excludes_unrequested_faculty_duties(self):
        data = csv_bytes([["Date", "Staff", "Task"], ["2026-11-16", "Faculty, Alex", "Peds Call 6a-6a"], ["2026-11-16", "Faculty, Alex", "Peds 2 2p-2a"], ["2026-11-16", "Faculty, Blair", "Peds ON 10p-6a"]])
        result = parse_em_schedule(data, "faculty.csv")
        self.assertEqual(len(result["records"]), 1)
        self.assertEqual(result["records"][0]["end_datetime"], "2026-11-17T06:00")


if __name__ == "__main__":
    unittest.main()
