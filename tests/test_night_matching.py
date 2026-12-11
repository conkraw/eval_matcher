"""Night duties have their own exposure, source, and replacement rules."""
from copy import deepcopy
import unittest

from config import DEFAULT_SETTINGS
from matching import FACULTY_DIRECTIONS, RESIDENT_TO_FACULTY, RESIDENT_TO_RESIDENT
from night_matching import match_night_call, match_ward_a_with_nights


def resident(name="Example, Alex", rotation="NH", start="2026-12-01", end="2026-12-03", role="R2"):
    return {"resident": name, "rotation": rotation, "start_date": start, "end_date": end, "role": role,
            "source": "rotations.csv, row 2"}


def night(name="Alex Example", service="Gen Peds", start="2026-12-01", end="2026-12-03", role="Senior", kind="night_team", review=False):
    return {"resident_raw": name, "service": service, "team": "Night " + service if service != "Night ED Admit" else service,
            "start_date": start, "end_date": end, "role": role, "assignment_kind": kind, "needs_review": review,
            "source": "night.xlsx, row 13", "source_refs": ["night.xlsx, row 13", "night.xlsx, row 15"]}


def q(day="2026-12-01", name="Teacher, Taylor", task="Night Call 9p-7a"):
    return {"attending": name, "date": day, "task": task, "source": "qgenda.xlsx, row 7"}


def pack(records, issues=None):
    return {"records": records, "issues": issues or [], "meta": {}}


def settings():
    value = deepcopy(DEFAULT_SETTINGS)
    value["rotations"]["Ward A"]["fixed_assignments"] = []
    return value


class NightMatchingTests(unittest.TestCase):
    def run_nights(self, residents=None, nights=None, duties=None, configured=None, start="2026-12-01", end="2026-12-03", qissues=None, nissues=None):
        data = pack([])
        data["night_records"] = nights if nights is not None else [night(), night("Robin Sample", role="Intern")]
        data["night_issues"] = nissues or []
        return match_night_call(pack(residents if residents is not None else [resident(), resident("Sample, Robin", rotation="NO", role="R1")]),
                                data, pack(duties if duties is not None else [q(), q("2026-12-02"), q("2026-12-03")], qissues),
                                configured or settings(), start, end, "Test block")

    def test_only_night_call_tasks_match_and_duplicates_count_once(self):
        duties = [q(), q(), q("2026-12-02"), q("2026-12-03"), q(name="Day, Faculty", task="Rounder 1 7a-7p"),
                  q(name="Backup, Faculty", task="Night Call Backup")]
        result = self.run_nights(duties=duties, nights=[night(), night(), night("Robin Sample", role="Intern")])
        self.assertEqual(result["stats"]["resident_to_faculty_count"], 2)
        self.assertEqual(result["stats"]["faculty_to_resident_count"], 2)
        self.assertEqual(result["stats"]["resident_to_resident_count"], 2)
        self.assertEqual({row["shared_days"] for row in result["matches"]}, {3})
        self.assertEqual({row["attending"] for row in result["matches"] if row["attending"]}, {"Teacher, Taylor"})
        self.assertTrue(all(row["status"] == "Suggested" for row in result["matches"]))
        self.assertTrue(all(row["evaluator"] != row["evaluatee"] for row in result["matches"]))
        self.assertTrue(any("row 15" in source for source in result["matches"][0]["source_refs"]))

    def test_rotation_team_and_selected_period_intersect(self):
        result = self.run_nights(residents=[resident(start="2026-12-01", end="2026-12-02")],
                                 nights=[night(start="2026-11-30", end="2026-12-06")], start="2026-12-02", end="2026-12-03")
        self.assertEqual(["2026-12-02"], result["matches"][0]["dates"])
        self.assertEqual({row["date"] for row in result["evidence"]}, {"2026-12-02"})

    def test_daytime_resident_is_not_assumed_to_work_nights(self):
        result = self.run_nights(residents=[resident(rotation="Ward A")], nights=[night()])
        self.assertEqual(result["matches"], [])
        self.assertIn("night_assignment_outside_rotation", {row["code"] for row in result["issues"]})

    def test_peers_stay_within_service_and_ed_admit_stays_separate(self):
        residents = [resident(), resident("Sample, Robin"), resident("Person, Casey", rotation="Night ED Admit")]
        nights = [night(), night("Robin Sample", service="Subspecialty"), night("Casey Person", service="Night ED Admit", kind="night_ed_admit")]
        result = self.run_nights(residents, nights)
        self.assertEqual(result["stats"]["resident_to_resident_count"], 0)
        configured = settings()
        configured["rotations"]["Ward A"]["night_call"]["peer_mode"] = "all_night_team"
        result = self.run_nights(residents, nights, configured=configured)
        peers = [row for row in result["matches"] if row["evaluation_direction"] == RESIDENT_TO_RESIDENT]
        self.assertEqual(len(peers), 2)
        self.assertEqual({row["team"] for row in peers}, {"Night Team"})
        self.assertTrue(all("Casey" not in row["evaluator"] + row["evaluatee"] for row in peers))

    def test_partial_night_schedule_keeps_known_pairs_and_flags_coverage(self):
        result = self.run_nights(duties=[q(), q("2026-12-03")])
        faculty = [row for row in result["matches"] if row["evaluation_direction"] in FACULTY_DIRECTIONS]
        peers = [row for row in result["matches"] if row["evaluation_direction"] == RESIDENT_TO_RESIDENT]
        self.assertEqual(len(faculty), 4)
        self.assertEqual({row["evaluation_direction"] for row in faculty}, set(FACULTY_DIRECTIONS))
        self.assertEqual({row["status"] for row in faculty}, {"Suggested"})
        self.assertEqual({row["shared_days"] for row in faculty}, {2})
        self.assertEqual({tuple(row["dates"]) for row in faculty}, {("2026-12-01", "2026-12-03")})
        self.assertEqual({row["date"] for row in result["evidence"]}, {"2026-12-01", "2026-12-03"})
        self.assertEqual({row["status"] for row in peers}, {"Suggested"})
        self.assertEqual(result["coverage"][0]["missing_qgenda_dates"], ["2026-12-02"])
        self.assertTrue(all(row["faculty_status"] == "Needs review" for row in result["coverage"]))
        self.assertFalse(result["stats"]["all_required_coverage_known"])

    def test_partial_night_schedule_does_not_supply_missing_exposure_days(self):
        configured = settings()
        configured["rotations"]["Ward A"]["night_call"]["min_overlap_days"] = 3
        result = self.run_nights(duties=[q(), q(), q("2026-12-03")], configured=configured)
        self.assertEqual(result["stats"]["resident_to_faculty_count"], 0)
        self.assertEqual(result["stats"]["faculty_to_resident_count"], 0)
        self.assertEqual(result["stats"]["resident_to_resident_count"], 2)
        self.assertTrue(all(not row["qualifies_for_match"] for row in result["evidence"]))

    def test_unknown_or_conflicting_night_attendings_still_need_review(self):
        cases = [
            [q(), q("2026-12-02", name="T Teacher"), q("2026-12-03")],
            [q(), q("2026-12-02"), q("2026-12-02", name="Helper, Harper"), q("2026-12-03")],
        ]
        for duties in cases:
            with self.subTest(duties=duties):
                result = self.run_nights(duties=duties)
                faculty = [row for row in result["matches"] if row["evaluation_direction"] in FACULTY_DIRECTIONS]
                self.assertTrue(faculty)
                self.assertEqual({row["status"] for row in faculty}, {"Needs review"})
                self.assertNotIn("T Teacher", {row["attending"] for row in faculty})

    def test_qgenda_errors_are_independent_of_peer_prerequisites(self):
        result = self.run_nights(qissues=[{"severity": "error", "code": "unreadable_row", "message": "Bad QGenda row"}])
        self.assertEqual(result["stats"]["suggested_count"], 2)
        self.assertTrue(all(row["peer_status"] == "Suggested" for row in result["coverage"]))
        self.assertTrue(all(row["faculty_status"] == "Needs review" for row in result["coverage"]))

    def test_independent_thresholds_and_peer_only_mode(self):
        configured = settings()
        rule = configured["rotations"]["Ward A"]
        rule["min_overlap_days"] = 20
        rule["night_call"]["peer_min_overlap_days"] = 4
        result = self.run_nights(configured=configured)
        self.assertEqual(result["stats"]["resident_to_faculty_count"], 2)
        self.assertEqual(result["stats"]["resident_to_resident_count"], 0)
        rule["directions"] = [RESIDENT_TO_RESIDENT]
        rule["night_call"]["peer_min_overlap_days"] = 1
        result = self.run_nights(configured=configured, duties=[])
        self.assertEqual(result["stats"]["match_count"], 2)
        self.assertEqual(result["stats"]["error_count"], 0)
        self.assertNotIn("night_missing_qgenda_dates", {row["code"] for row in result["issues"]})

    def test_unresolved_teammate_is_not_automatically_mapped(self):
        result = self.run_nights(nights=[night("Alex"), night("Robin Sample", role="Intern")])
        self.assertEqual(result["stats"]["resident_to_resident_count"], 0)
        robin = next(row for row in result["coverage"] if row["resident"] == "Sample, Robin")
        self.assertEqual(robin["peer_status"], "Needs review")
        configured = settings()
        configured["name_aliases"]["residents"]["Alex"] = "Example, Alex"
        result = self.run_nights(nights=[night("Alex"), night("Robin Sample", role="Intern")], configured=configured)
        self.assertEqual(result["stats"]["resident_to_resident_count"], 2)
        self.assertTrue(all(row["status"] == "Suggested" for row in result["matches"]))

    def test_missing_night_upload_does_not_fill_whole_block(self):
        result = self.run_nights(nights=[])
        self.assertEqual(result["matches"], [])
        self.assertTrue(all(row["team_days"] == 0 for row in result["coverage"]))
        self.assertTrue(all(len(row["missing_team_dates"]) == 3 for row in result["coverage"]))

    def test_valid_crosscover_replaces_service_and_role_without_double_assignment(self):
        configured = settings()
        configured["rotations"]["Ward A"]["night_call"]["include_saturday_cross_cover"] = True
        residents = [resident(rotation="Night ED Admit", start="2026-12-04", end="2026-12-06"),
                     resident("Sample, Robin", rotation="Derm", start="2026-12-04", end="2026-12-06")]
        nights = [night(service="Night ED Admit", start="2026-12-04", end="2026-12-06", role="Night ED Admit 2", kind="night_ed_admit"),
                  night(service="Subspecialty", start="2026-12-05", end="2026-12-05", role="Subspecialty Senior", kind="saturday_cross_cover"),
                  night("Robin Sample", service="Night ED Admit", start="2026-12-05", end="2026-12-05", role="PM ED Admit", kind="saturday_cross_cover")]
        result = self.run_nights(residents, nights, [q("2026-12-04"), q("2026-12-05"), q("2026-12-06")], configured, "2026-12-04", "2026-12-06")
        alex = [row for row in result["evidence"] if row["resident"] == "Example, Alex" and row["date"] == "2026-12-05"]
        self.assertEqual(len(alex), 1)
        self.assertEqual(alex[0]["team"], "Night Subspecialty")
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})
        self.assertTrue(any(row["resident"] == "Sample, Robin" for row in result["matches"]))
        self.assertNotIn("night_conflicting_team_dates", {row["code"] for row in result["issues"]})

    def test_uncertain_sunday_crosscover_keeps_literal_date_and_flags_regular_duty(self):
        configured = settings()
        configured["rotations"]["Ward A"]["night_call"]["include_saturday_cross_cover"] = True
        residents = [resident(start="2026-12-05", end="2026-12-06"), resident("Sample, Robin", rotation="Derm", start="2026-12-05", end="2026-12-06")]
        nights = [night(start="2026-12-05", end="2026-12-06"), night("Robin Sample", start="2026-12-06", end="2026-12-06", kind="saturday_cross_cover", review=True)]
        result = self.run_nights(residents, nights, [q("2026-12-05"), q("2026-12-06")], configured, "2026-12-05", "2026-12-06")
        self.assertEqual({row["date"] for row in result["evidence"] if row["resident"] == "Sample, Robin"}, {"2026-12-06"})
        self.assertEqual({row["date"] for row in result["evidence"] if row["resident"] == "Example, Alex"}, {"2026-12-05", "2026-12-06"})
        self.assertEqual({row["status"] for row in result["matches"]}, {"Needs review"})
        configured["rotations"]["Ward A"]["night_call"]["include_saturday_cross_cover"] = False
        result = self.run_nights(residents, nights, [q("2026-12-05"), q("2026-12-06")], configured, "2026-12-05", "2026-12-06")
        self.assertEqual(result["stats"]["resident_count"], 1)
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})

    def test_disabling_nights_leaves_day_results_alone(self):
        configured = settings()
        configured["rotations"]["Ward A"]["night_call"]["enabled"] = False
        result = self.run_nights(configured=configured)
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["coverage"], [])

    def test_wrapper_merges_day_night_pair_and_keeps_one_resident_count(self):
        residents = [resident(rotation="Ward A", end="2026-12-02"), resident(start="2026-12-03", end="2026-12-03")]
        teams = pack([{"resident_raw": "Alex Example", "team": "Blue", "start_date": "2026-12-01", "end_date": "2026-12-02", "source": "teams.csv"}])
        teams["night_records"] = [night(start="2026-12-03", end="2026-12-03")]
        duties = [q(task="Rounder 1"), q("2026-12-02", task="Rounder 1"), q("2026-12-03")]
        result = match_ward_a_with_nights(pack(residents), teams, pack(duties), settings(), "2026-12-01", "2026-12-03", "Test block")
        self.assertEqual(result["stats"]["match_count"], 2)
        self.assertEqual(result["stats"]["resident_count"], 1)
        self.assertEqual(len(result["coverage"]), 2)
        self.assertEqual({row["shared_days"] for row in result["matches"]}, {3})
        self.assertTrue(all(row["contexts"] == ["Day", "Night"] for row in result["matches"]))
        self.assertTrue(all(row["team"] == "Blue, Night Gen Peds" for row in result["matches"]))

    def test_wrapper_keeps_valid_pair_with_partial_day_coverage(self):
        residents = [resident(rotation="Ward A", end="2026-12-02"), resident(start="2026-12-03", end="2026-12-03")]
        teams = pack([{"resident_raw": "Alex Example", "team": "Blue", "start_date": "2026-12-01", "end_date": "2026-12-02", "source": "teams.csv"}])
        teams["night_records"] = [night(start="2026-12-03", end="2026-12-03")]
        result = match_ward_a_with_nights(pack(residents), teams, pack([q(task="Rounder 1"), q("2026-12-03")]), settings(), "2026-12-01", "2026-12-03", "Test block")
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})
        self.assertEqual({tuple(row["dates"]) for row in result["matches"]}, {("2026-12-01", "2026-12-03")})
        self.assertFalse(result["stats"]["all_required_coverage_known"])

    def test_wrapper_keeps_ambiguous_night_component_for_review(self):
        residents = [resident(rotation="Ward A", end="2026-12-02"), resident(start="2026-12-03", end="2026-12-03")]
        teams = pack([{"resident_raw": "Alex Example", "team": "Blue", "start_date": "2026-12-01", "end_date": "2026-12-02", "source": "teams.csv"}])
        teams["night_records"] = [night(start="2026-12-03", end="2026-12-03")]
        duties = [q(task="Rounder 1"), q("2026-12-02", task="Rounder 1"), q("2026-12-03"), q("2026-12-03", name="Helper, Harper")]
        result = match_ward_a_with_nights(pack(residents), teams, pack(duties), settings(), "2026-12-01", "2026-12-03", "Test block")
        merged = [row for row in result["matches"] if row["attending"] == "Teacher, Taylor"]
        self.assertEqual(len(merged), 2)
        self.assertTrue(all(row["contexts"] == ["Day", "Night"] for row in merged))
        self.assertEqual({row["status"] for row in merged}, {"Needs review"})

    def test_night_only_wrapper_does_not_request_daytime_ward_a(self):
        teams = pack([])
        teams["night_records"] = [night()]
        result = match_ward_a_with_nights(pack([resident()]), teams, pack([q(), q("2026-12-02"), q("2026-12-03")]), settings(), "2026-12-01", "2026-12-03")
        self.assertEqual(result["stats"]["error_count"], 0)
        self.assertNotIn("no_ward_a_residents", {row["code"] for row in result["issues"]})

    def test_mixed_rectangular_rows_do_not_contaminate_day_team_checks(self):
        residents = [resident(rotation="Ward A", end="2026-12-02"), resident(start="2026-12-03", end="2026-12-03")]
        night_row = night(start="2026-12-03", end="2026-12-03")
        teams = pack([{"resident_raw": "Alex Example", "team": "Blue", "start_date": "2026-12-01", "end_date": "2026-12-02"}, night_row])
        teams["night_records"] = [night_row]
        duties = [q(task="Rounder 1"), q("2026-12-02", task="Rounder 1"), q("2026-12-03")]
        result = match_ward_a_with_nights(pack(residents), teams, pack(duties), settings(), "2026-12-01", "2026-12-03")
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})
        self.assertNotIn("unrecognized_team", {row["code"] for row in result["issues"]})


if __name__ == "__main__":
    unittest.main()
