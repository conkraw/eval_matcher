"""Peds EM matching uses dated exposure intervals and distinct encounters."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta
import unittest

from config import DEFAULT_SETTINGS
from matching import FACULTY_DIRECTIONS, RESIDENT_TO_FACULTY
from peds_em_matching import match_peds_em


def pack(records, issues=None):
    return {"records": records, "issues": issues or [], "meta": {}}


def resident(name="Example, Alex", start="2026-12-01", end="2026-12-03", rotation="PEDS EM"):
    return {"resident": name, "rotation": rotation, "start_date": start, "end_date": end, "source": "Annual schedule / row 2"}


def shift(day="2026-12-01", role="resident", person=None, start=None, end=None, task=None, key=None, review=False, local=False):
    person = ("Alex Example" if role == "resident" else "Taylor Teacher") if person is None else person
    start = start or "06:00"
    end = end or ("15:00" if role == "resident" else "14:00")
    first = datetime.fromisoformat(day + "T" + start)
    last = datetime.fromisoformat(day + "T" + end)
    if last <= first:
        last += timedelta(days=1)
    task = task or ("Peds Res 6a-3p" if role == "resident" else "Peds Day 6a-2p")
    return {
        "role": role, "person_raw": person, "staff_raw": "Peds, OSR" if local else person,
        "date": day, "task": task, "start_datetime": first.isoformat(timespec="minutes"),
        "end_datetime": last.isoformat(timespec="minutes"), "shift_key": key or f"{role}:{day}:{person}:{task}:{start}:{end}",
        "source": "Shifts.xlsx / row 7", "source_refs": ["Shifts.xlsx / row 7"],
        "needs_review": review, "is_local_placeholder": local,
        "review_codes": ["em_missing_resident_name"] if local and not person else [],
    }


def settings(minimum=2, minutes=1):
    configured = deepcopy(DEFAULT_SETTINGS)
    configured["rotations"]["Peds EM"]["min_shared_shifts"] = minimum
    configured["rotations"]["Peds EM"]["min_overlap_minutes"] = minutes
    return configured


class PedsEMMatchingTests(unittest.TestCase):
    def run_match(self, rows=None, roster=None, configured=None, start="2026-12-01", end="2026-12-03", issues=None):
        if rows is None:
            rows = [shift(day, role) for day in ["2026-12-01", "2026-12-02"] for role in ["resident", "faculty"]]
        return match_peds_em(pack(roster if roster is not None else [resident()]), pack(rows, issues), configured or settings(), start, end, "Block 6")

    def test_two_distinct_shifts_create_reciprocal_assignments(self):
        result = self.run_match()
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual({row["evaluation_direction"] for row in result["matches"]}, set(FACULTY_DIRECTIONS))
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})
        self.assertEqual({row["shared_shifts"] for row in result["matches"]}, {2})
        self.assertEqual({row["total_overlap_minutes"] for row in result["matches"]}, {960})
        self.assertEqual(result["matches"][0]["evaluator"], result["matches"][1]["evaluatee"])
        self.assertTrue(all(row["evaluator"] != row["evaluatee"] for row in result["matches"]))

    def test_midnight_and_next_day_faculty_are_included_past_period_end(self):
        rows = []
        for day in ["2026-12-01", "2026-12-02"]:
            rows += [shift(day, start="22:00", end="07:00", task="Peds Res 10p-7a"),
                     shift(day, "faculty", person="Night, Nancy", start="22:00", end="06:00", task="Peds ON 10p-6a")]
        for day in ["2026-12-02", "2026-12-03"]:
            rows.append(shift(day, "faculty", person="Morning, Morgan"))
        result = self.run_match(rows, end="2026-12-02")
        self.assertEqual(result["stats"]["unique_pairs"], 2)
        values = {row["attending"]: row for row in result["matches"]}
        self.assertEqual(values["Morning, Morgan"]["total_overlap_hours"], 2)
        self.assertEqual(values["Night, Nancy"]["total_overlap_hours"], 16)
        self.assertTrue(any(row["overlap_end"].startswith("2026-12-03T07:00") for row in result["evidence"]))

    def test_zero_overlap_at_handoff_does_not_create_a_pair(self):
        result = self.run_match([shift(), shift(role="faculty", start="15:00", end="23:00", task="Peds Eve B 3p-11p")], configured=settings(1))
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["evidence"], [])

    def test_duplicate_uploads_and_faculty_role_fragments_do_not_inflate(self):
        rows = []
        for day in ["2026-12-01", "2026-12-02"]:
            rows += [shift(day), shift(day), shift(day, "faculty"), shift(day, "faculty"),
                     shift(day, "faculty", start="14:00", end="22:00", task="Peds Eve A 2p-10p")]
        result = self.run_match(rows)
        self.assertEqual(result["stats"]["resident_shift_count"], 2)
        self.assertEqual({row["shared_shifts"] for row in result["matches"]}, {2})
        self.assertEqual({row["total_overlap_hours"] for row in result["matches"]}, {18})
        one = self.run_match(rows[:6])
        self.assertEqual(one["matches"], [])
        self.assertEqual(one["excluded_pairs"][0]["shared_shifts"], 1)

    def test_overlap_minutes_are_unioned_for_one_resident_shift(self):
        rows = [shift(), shift(role="faculty", end="12:00"),
                shift(role="faculty", start="09:00", end="15:00", task="Peds Eve A 2p-10p")]
        result = self.run_match(rows, configured=settings(1))
        self.assertEqual({row["total_overlap_hours"] for row in result["matches"]}, {9})
        self.assertEqual({row["shared_shifts"] for row in result["matches"]}, {1})

    def test_adjacent_resident_role_fragments_count_as_one_encounter(self):
        rows = [shift(start="06:00", end="10:00", key="res-fragment-1"),
                shift(start="10:00", end="15:00", key="res-fragment-2"), shift(role="faculty")]
        result = self.run_match(rows)
        self.assertEqual(result["stats"]["resident_shift_count"], 1)
        self.assertEqual(result["matches"], [])

    def test_missing_other_coverage_keeps_supported_pairs(self):
        rows = [shift(day) for day in ["2026-12-01", "2026-12-02", "2026-12-03"]]
        rows += [shift(day, "faculty", end="15:00") for day in ["2026-12-01", "2026-12-03"]]
        result = self.run_match(rows)
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})
        self.assertEqual({row["shared_shifts"] for row in result["matches"]}, {2})
        self.assertEqual(result["coverage"][0]["uncovered_minutes"], 540)
        self.assertEqual(result["coverage"][0]["status"], "Needs review")
        self.assertFalse(result["stats"]["all_required_coverage_known"])
        self.assertNotIn("2026-12-02", result["matches"][0]["dates"])

    def test_missing_names_do_not_suppress_other_known_pairs(self):
        unknown = shift("2026-12-03", person="", local=True, review=True)
        rows = [shift(day, role) for day in ["2026-12-01", "2026-12-02"] for role in ["resident", "faculty"]] + [unknown]
        result = self.run_match(rows)
        self.assertEqual(result["stats"]["unresolved_resident_shift_count"], 1)
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})
        self.assertFalse(result["stats"]["all_required_coverage_known"])
        self.assertEqual(result["unresolved_resident_shifts"][0]["shift_key"], unknown["shift_key"])

    def test_external_trainees_are_excluded_but_partial_local_names_need_review(self):
        rows = [shift(day, person="Outside, Oliver") for day in ["2026-12-01", "2026-12-02"]]
        rows += [shift("2026-12-03", person="Alex"), shift(role="faculty")]
        result = self.run_match(rows)
        self.assertEqual(result["stats"]["external_resident_shift_count"], 2)
        self.assertEqual(result["stats"]["unresolved_resident_shift_count"], 1)
        self.assertEqual(result["unresolved_resident_shifts"][0]["candidates"], ["Example, Alex"])
        self.assertEqual(result["matches"], [])

    def test_name_aliases_and_scoped_overrides_resolve_only_intended_shifts(self):
        first = shift(person="", local=True, review=True, key="dated-slot-1")
        second = shift("2026-12-02", person="Alex", key="dated-slot-2")
        third = shift("2026-12-03", person="", local=True, review=True, key="dated-slot-3")
        cfg = settings()
        cfg["name_aliases"]["residents"]["Alex"] = "Example, Alex"
        cfg["rotations"]["Peds EM"]["resident_shift_overrides"] = {"dated-slot-1": "Example, Alex"}
        rows = [first, second, third, shift(role="faculty"), shift("2026-12-02", "faculty")]
        result = self.run_match(rows, configured=cfg)
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})
        self.assertEqual([row["shift_key"] for row in result["unresolved_resident_shifts"]], ["dated-slot-3"])
        self.assertTrue(any("dated resident assignment" in ref for ref in result["matches"][0]["source_refs"]))

    def test_period_and_rotation_start_dates_are_both_required(self):
        rows = [shift(day, role) for day in ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"] for role in ["resident", "faculty"]]
        result = self.run_match(rows, roster=[resident(start="2026-12-02", end="2026-12-03")])
        self.assertEqual(result["matches"][0]["dates"], ["2026-12-02", "2026-12-03"])
        self.assertIn("em_shift_outside_rotation", {row["code"] for row in result["issues"]})
        conflict = self.run_match(rows, roster=[resident(), resident(start="2026-12-02", end="2026-12-02", rotation="PICU")])
        self.assertEqual(conflict["matches"][0]["dates"], ["2026-12-01", "2026-12-03"])

    def test_visitor_notices_are_informational_but_known_em_date_mismatches_warn(self):
        roster = [resident(),
                  resident("Visitor, Victor", start="2026-09-01", end="2026-09-30", rotation="PEDS-PICU-EM"),
                  resident("Local, Lee", start="2026-11-01", end="2026-11-15")]
        rows = [shift(day, role) for day in ["2026-12-01", "2026-12-02"] for role in ["resident", "faculty"]]
        rows += [shift(person="Victor Visitor"), shift(person="Lee Local")]
        result = self.run_match(rows, roster=roster)
        notices = {row["person"]: row["severity"] for row in result["issues"] if row["code"] == "em_shift_outside_rotation"}
        self.assertEqual(notices, {"Visitor, Victor": "info", "Local, Lee": "warning"})
        self.assertEqual(result["stats"]["resident_shift_count"], 2)
        self.assertEqual(result["stats"]["unique_pairs"], 1)

    def test_minimum_minutes_applies_per_distinct_resident_shift(self):
        rows = [shift(day, role, end="06:30" if role == "faculty" else "15:00") for day in ["2026-12-01", "2026-12-02"] for role in ["resident", "faculty"]]
        self.assertEqual(self.run_match(rows, configured=settings(minutes=60))["matches"], [])
        self.assertEqual(len(self.run_match(rows, configured=settings(minutes=30))["matches"]), 2)
        self.assertEqual(self.run_match(rows, configured=settings(minimum=3))["matches"], [])

    def test_different_evening_roles_are_valid_concurrent_coverage(self):
        rows = []
        for day in ["2026-12-01", "2026-12-02"]:
            rows += [shift(day, start="14:00", end="23:00", task="Peds Res 2p-11p"),
                     shift(day, "faculty", person="First, Faculty", start="14:00", end="22:00", task="Peds Eve A 2p-10p"),
                     shift(day, "faculty", person="Second, Faculty", start="15:00", end="23:00", task="Peds Eve B 3p-11p")]
        result = self.run_match(rows)
        self.assertEqual(result["stats"]["unique_pairs"], 2)
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})
        self.assertNotIn("em_conflicting_faculty_duty", {row["code"] for row in result["issues"]})

    def test_same_duty_conflicts_are_held_but_explicit_split_times_are_valid(self):
        rows = []
        for day in ["2026-12-01", "2026-12-02"]:
            rows += [shift(day), shift(day, "faculty", person="First, Faculty"), shift(day, "faculty", person="Second, Faculty")]
        result = self.run_match(rows)
        self.assertEqual({row["status"] for row in result["matches"]}, {"Needs review"})
        self.assertIn("em_conflicting_faculty_duty", {row["code"] for row in result["issues"]})
        split = []
        for day in ["2026-12-01", "2026-12-02"]:
            split += [shift(day), shift(day, "faculty", person="First, Faculty", end="10:00"),
                      shift(day, "faculty", person="Second, Faculty", start="10:00", end="14:00")]
        result = self.run_match(split)
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})

    def test_two_clean_encounters_remain_usable_with_another_ambiguous_duty(self):
        rows = [shift(day, role) for day in ["2026-12-01", "2026-12-02", "2026-12-03"] for role in ["resident", "faculty"]]
        rows.append(shift("2026-12-03", "faculty", person="Conflicting, Casey"))
        result = self.run_match(rows)
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})
        self.assertEqual({row["shared_shifts"] for row in result["matches"]}, {2})
        self.assertEqual(result["matches"][0]["dates"], ["2026-12-01", "2026-12-02"])

    def test_unknown_attending_is_not_fabricated(self):
        rows = [shift(day, role, person="T Teacher" if role == "faculty" else None) for day in ["2026-12-01", "2026-12-02"] for role in ["resident", "faculty"]]
        result = self.run_match(rows)
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["stats"]["unresolved_faculty_shift_count"], 2)
        cfg = settings()
        cfg["name_aliases"]["faculty"]["T Teacher"] = "Teacher, Taylor"
        self.assertEqual(len(self.run_match(rows, configured=cfg)["matches"]), 2)

    def test_missing_roster_disabled_rule_and_single_direction(self):
        self.assertEqual(self.run_match(roster=[])["stats"]["error_count"], 1)
        cfg = settings()
        cfg["rotations"]["Peds EM"]["enabled"] = False
        self.assertEqual(self.run_match(configured=cfg)["matches"], [])
        cfg["rotations"]["Peds EM"]["enabled"] = True
        cfg["rotations"]["Peds EM"]["directions"] = [RESIDENT_TO_FACULTY]
        result = self.run_match(configured=cfg)
        self.assertEqual(result["stats"]["faculty_to_resident_count"], 0)
        self.assertEqual(result["stats"]["resident_to_faculty_count"], 1)

    def test_invalid_intervals_and_conflicting_duplicate_times_stay_out(self):
        invalid = shift()
        invalid["end_datetime"] = "not a time"
        conflicting = shift("2026-12-02", key="same")
        other = {**conflicting, "end_datetime": "2026-12-02T16:00"}
        result = self.run_match([invalid, conflicting, other, shift(role="faculty")])
        self.assertEqual(result["matches"], [])
        self.assertIn("em_invalid_shift_interval", {row["code"] for row in result["issues"]})
        self.assertIn("em_conflicting_shift_times", {row["code"] for row in result["issues"]})

    def test_explicit_utc_offsets_respect_daylight_saving_elapsed_hours(self):
        r = shift("2026-10-31", start="22:00", end="07:00", task="Peds Res 10p-7a")
        f = shift("2026-10-31", "faculty", start="22:00", end="06:00", task="Peds ON 10p-6a")
        result = self.run_match([r, f], roster=[resident(start="2026-10-31", end="2026-10-31")], configured=settings(1), start="2026-10-31", end="2026-10-31")
        self.assertEqual(result["matches"][0]["total_overlap_hours"], 9)

    def test_ids_are_stable_across_upload_order_and_duplicates(self):
        rows = [shift(day, role) for day in ["2026-12-01", "2026-12-02"] for role in ["resident", "faculty"]]
        first, second = self.run_match(rows), self.run_match(list(reversed(rows)) + rows)
        self.assertEqual({row["match_id"] for row in first["matches"]}, {row["match_id"] for row in second["matches"]})
        self.assertEqual({row["total_overlap_minutes"] for row in first["matches"]}, {row["total_overlap_minutes"] for row in second["matches"]})

    def test_equivalent_time_labels_match_consistently_with_parser(self):
        rows = [shift(day, role, task="Peds Res 6:00am-3:00pm" if role == "resident" else "Peds Day 6:00am-2:00pm")
                for day in ["2026-12-01", "2026-12-02"] for role in ["resident", "faculty"]]
        result = self.run_match(rows)
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual({row["shared_shifts"] for row in result["matches"]}, {2})

    def test_valid_override_clears_only_that_shifts_name_notices(self):
        first = shift(person="", local=True, review=True, key="needs-name")
        rows = [first, shift("2026-12-02"), shift(role="faculty"), shift("2026-12-02", "faculty")]
        cfg = settings()
        cfg["rotations"]["Peds EM"]["resident_shift_overrides"] = {"needs-name": "Example, Alex"}
        notices = [
            {"severity": "warning", "code": "em_missing_resident_name", "person": "Peds, OSR", "message": "No name", "shift_key": "needs-name"},
            {"severity": "warning", "code": "unrelated_source_note", "person": "", "message": "Review something else", "shift_key": "needs-name"},
        ]
        result = self.run_match(rows, configured=cfg, issues=notices)
        self.assertEqual(len(result["matches"]), 2)
        self.assertNotIn("em_missing_resident_name", {row["code"] for row in result["issues"]})
        self.assertIn("unrelated_source_note", {row["code"] for row in result["issues"]})


if __name__ == "__main__":
    unittest.main()
