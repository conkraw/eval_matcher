"""Meaningful boundary checks for date intersections and unresolved data."""

import copy
import unittest

from matching import FACULTY_TO_RESIDENT, RESIDENT_TO_FACULTY, RESIDENT_TO_RESIDENT, match_ward_a, resolve_name


def configuration():
    return {
        "schema_version": 1,
        "rotations": {"Ward A": {
            "enabled": True,
            "rotation_aliases": ["Ward A", "Ward A Intern", "Ward A Sr", "Ward A Senior"],
            "team_aliases": {"Blue": ["Blue", "Blue Team"], "White": ["White", "White Team"]},
            "tasks": {"Blue": ["Rounder 1"], "White": ["Rounder 2"]},
            "ignored_tasks": ["Rounder 3"],
            "min_overlap_days": 1,
            "peer_min_overlap_days": 1,
            "directions": [RESIDENT_TO_FACULTY, FACULTY_TO_RESIDENT],
            "fixed_assignments": [{"team": "White", "attending": "Sabeen Habib", "directions": [RESIDENT_TO_FACULTY, FACULTY_TO_RESIDENT], "enabled": True}],
            "exclude_weekends": False,
        }},
        "name_aliases": {"residents": {}, "faculty": {}},
        "import_profiles": {},
    }


def data(records, meta=None):
    return {"records": records, "issues": [], "meta": meta or {}}


def resident(name="Smith, Alex", start="2026-12-01", end="2026-12-02", rotation="Ward A"):
    return {"resident": name, "rotation": rotation, "block": "Block 6", "start_date": start, "end_date": end, "source": "rotations.xlsx", "source_row": 2}


def team(name="Alex Smith", label="Blue", start="2026-12-01", end="2026-12-02"):
    return {"resident_raw": name, "team": label, "start_date": start, "end_date": end, "source": "teams.xlsx", "source_row": 2}


def duty(day="2026-12-01", name="Jordan Brown", task="Rounder 1 7a-7p"):
    return {"attending": name, "date": day, "task": task, "source": "qgenda.xlsx", "source_row": 2}


class NameResolutionTests(unittest.TestCase):
    def test_order_accents_and_exact_spelling_are_preserved(self):
        roster = ["Thomas, Matthew", "Thomas, Mathew", "García, José"]
        self.assertEqual(resolve_name("Matthew Thomas", roster)["canonical"], "Thomas, Matthew")
        self.assertEqual(resolve_name("Mathew Thomas", roster)["canonical"], "Thomas, Mathew")
        self.assertEqual(resolve_name("Jose Garcia", roster)["canonical"], "García, José")
        partial = resolve_name("Thomas", roster)
        self.assertIsNone(partial["canonical"])
        self.assertEqual(partial["status"], "ambiguous")

    def test_unambiguous_short_name_still_requires_explicit_alias(self):
        self.assertEqual(resolve_name("Anesh", ["Anesh Patel"])["status"], "suggested")
        self.assertIsNone(resolve_name("Anesh", ["Anesh Patel"])["canonical"])
        self.assertEqual(resolve_name("Anesh", ["Anesh Patel"], {"Anesh": "Anesh Patel"})["canonical"], "Anesh Patel")

    def test_do_surname_is_not_a_removed_credential(self):
        roster = ["Do, Jane", "Doe, John"]
        self.assertEqual(resolve_name("Jane Do", roster)["canonical"], "Do, Jane")
        self.assertEqual(resolve_name("John Doe, MD", roster)["canonical"], "Doe, John")

    def test_conflicting_normalized_aliases_are_not_overwritten(self):
        roster = ["Jane Doe", "Jane Mary Doe"]
        resolution = resolve_name("Jane Doe", roster, {"Doe, Jane": "Jane Doe", "Jane Doe": "Jane Mary Doe"})
        self.assertIsNone(resolution["canonical"])
        self.assertEqual(resolution["status"], "conflicting_alias")
        self.assertEqual(resolution["candidates"], roster)
        same_target = resolve_name("Jane Doe", roster, {"Doe, Jane": "Jane Doe", "Jane Doe": "Doe, Jane"})
        self.assertEqual(same_target["canonical"], "Jane Doe")
        self.assertEqual(same_target["status"], "alias")


class MatchingTests(unittest.TestCase):
    def run_match(self, residents=None, teams=None, duties=None, config=None, start="2026-12-01", end="2026-12-02", qmeta=None):
        return match_ward_a(data(residents if residents is not None else [resident()]), data(teams if teams is not None else [team()]), data(duties if duties is not None else [duty(), duty("2026-12-02")], qmeta), config or configuration(), start, end, "Block 6")

    def test_date_team_intersection_and_duplicate_rows(self):
        result = self.run_match(duties=[duty(), duty(), duty("2026-12-02"), duty(name="Wrong Team", task="Rounder 2"), duty(name="Ignored Person", task="Rounder 3"), duty(name="Ten Rounder", task="Rounder 10")])
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual({row["attending"] for row in result["matches"]}, {"Jordan Brown"})
        self.assertEqual({row["shared_days"] for row in result["matches"]}, {2})
        self.assertEqual(len(result["evidence"]), 2)
        self.assertTrue(all(row["status"] == "Suggested" for row in result["matches"]))
        self.assertIn("unmapped_rounder_task", {row["code"] for row in result["issues"]})

    def test_white_policy_is_separate_and_deduplicates_actual_attending(self):
        result = self.run_match(teams=[team(label="White")], duties=[duty(name="Sabeen Habib", task="Rounder 2"), duty("2026-12-02", name="Sabeen Habib", task="Rounder 2")])
        self.assertEqual(len(result["matches"]), 2)
        self.assertTrue(all("White Team policy" in row["reason"] for row in result["matches"]))
        self.assertTrue(all("Scheduled overlap" in row["reason"] for row in result["matches"]))

    def test_adjacent_blocks_never_create_schedule_matches(self):
        result = self.run_match(teams=[team(label="White")], duties=[duty("2026-12-03", task="Rounder 2")])
        self.assertEqual(len(result["matches"]), 2)
        self.assertTrue(all(row["attending"] == "Sabeen Habib" and row["shared_days"] is None for row in result["matches"]))
        self.assertTrue(all(row["status"] == "Needs review" for row in result["matches"]))
        self.assertIn("source_period_mismatch", {row["code"] for row in result["issues"]})
        self.assertFalse(result["stats"]["all_required_coverage_known"])

    def test_partial_attending_schedule_keeps_known_pairs_and_flags_coverage(self):
        result = self.run_match(duties=[duty()], qmeta={"coverage_dates": ["2026-12-01", "2026-12-02"], "assignment_dates": ["2026-12-01"]})
        self.assertEqual(result["coverage"][0]["missing_qgenda_dates"], ["2026-12-02"])
        self.assertEqual(result["coverage"][0]["faculty_status"], "Needs review")
        self.assertFalse(result["stats"]["all_required_coverage_known"])
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual({row["evaluation_direction"] for row in result["matches"]}, {RESIDENT_TO_FACULTY, FACULTY_TO_RESIDENT})
        self.assertEqual({row["status"] for row in result["matches"]}, {"Suggested"})
        self.assertEqual({tuple(row["dates"]) for row in result["matches"]}, {("2026-12-01",)})
        self.assertEqual({row["date"] for row in result["evidence"]}, {"2026-12-01"})
        self.assertIn("missing_qgenda_dates", {row["code"] for row in result["issues"]})

    def test_unresolved_attending_is_not_treated_as_a_simple_schedule_gap(self):
        result = self.run_match(duties=[duty(), duty("2026-12-02", name="J Brown")])
        self.assertEqual({row["attending"] for row in result["matches"]}, {"Jordan Brown"})
        self.assertEqual({row["status"] for row in result["matches"]}, {"Needs review"})
        self.assertEqual(result["coverage"][0]["unresolved_faculty_dates"], ["2026-12-02"])

    def test_partial_resident_name_is_held_without_inferred_team(self):
        result = self.run_match(teams=[team(name="Smith")])
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["coverage"][0]["team_days"], 0)
        config = configuration()
        config["name_aliases"]["residents"]["Smith"] = "Alex Smith"
        corrected = self.run_match(teams=[team(name="Smith")], config=config)
        self.assertEqual(len(corrected["matches"]), 2)

    def test_conflicting_teams_exclude_only_conflicting_dates(self):
        result = self.run_match(teams=[team(), team(label="White", start="2026-12-02")])
        self.assertEqual(result["coverage"][0]["conflicting_team_dates"], ["2026-12-02"])
        self.assertEqual({row["shared_days"] for row in result["matches"]}, {1})
        self.assertEqual({row["attending"] for row in result["matches"]}, {"Jordan Brown"})
        self.assertTrue(all(row["status"] == "Needs review" for row in result["matches"]))

    def test_threshold_uses_unique_dates_and_can_disable_reciprocal(self):
        config = configuration()
        config["rotations"]["Ward A"]["min_overlap_days"] = 2
        config["rotations"]["Ward A"]["directions"] = [RESIDENT_TO_FACULTY]
        result = self.run_match(duties=[duty(), duty()], config=config)
        self.assertEqual(result["matches"], [])
        self.assertFalse(result["evidence"][0]["qualifies_for_match"])
        self.assertEqual(result["coverage"][0]["missing_qgenda_dates"], ["2026-12-02"])
        self.assertFalse(result["stats"]["all_required_coverage_known"])
        valid = self.run_match(config=config)
        self.assertEqual(len(valid["matches"]), 1)
        self.assertEqual(valid["matches"][0]["evaluator"], "Smith, Alex")

    def test_pair_combines_teams_without_duplicate_evaluation(self):
        result = self.run_match(teams=[team(end="2026-12-01"), team(label="White", start="2026-12-02")], duties=[duty(), duty("2026-12-02", task="Rounder 2")])
        brown = [row for row in result["matches"] if row["attending"] == "Jordan Brown"]
        self.assertEqual(len(brown), 2)
        self.assertEqual(brown[0]["team"], "Blue, White")
        self.assertEqual(brown[0]["shared_days"], 2)

    def test_ed_admit_is_not_assumed_to_be_ward_a(self):
        result = self.run_match(residents=[resident(rotation="ED Admit")])
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["coverage"], [])

    def test_full_roster_spelling_distinguishes_matthew_from_mathew(self):
        result = self.run_match(residents=[resident("Thomas, Matthew"), resident("Thomas, Mathew")], teams=[team(name="Matthew Thomas")])
        self.assertEqual({row["resident"] for row in result["matches"]}, {"Thomas, Matthew"})
        second = next(row for row in result["coverage"] if row["resident"] == "Thomas, Mathew")
        self.assertEqual(second["status"], "Needs review")

    def test_abbreviated_faculty_requires_alias(self):
        result = self.run_match(duties=[duty(name="J Brown"), duty("2026-12-02", name="J Brown")])
        self.assertEqual(result["matches"], [])
        config = configuration()
        config["name_aliases"]["faculty"]["J Brown"] = "Jordan Brown"
        corrected = self.run_match(duties=[duty(name="J Brown"), duty("2026-12-02", name="J Brown")], config=config)
        self.assertEqual({row["attending"] for row in corrected["matches"]}, {"Jordan Brown"})

    def test_notes_never_create_absence_exclusions(self):
        assignment = team()
        assignment["notes"] = "Clinic on Tuesday, weekend notes not verified"
        result = self.run_match(teams=[assignment])
        self.assertEqual(result["matches"][0]["shared_days"], 2)
        self.assertIn("notes_not_date_exclusions", {row["code"] for row in result["issues"]})

    def test_missing_team_dates_are_not_filled_with_period(self):
        assignment = team()
        assignment["start_date"] = None
        result = self.run_match(teams=[assignment])
        self.assertEqual(result["matches"], [])
        self.assertIn("invalid_team_dates", {row["code"] for row in result["issues"]})

    def test_stable_match_ids_and_inputs_are_not_mutated(self):
        config = configuration()
        before = copy.deepcopy(config)
        first, second = self.run_match(config=config), self.run_match(config=config)
        self.assertEqual(config, before)
        self.assertEqual([row["match_id"] for row in first["matches"]], [row["match_id"] for row in second["matches"]])

    def test_multiple_attendings_on_one_team_date_need_review(self):
        result = self.run_match(duties=[duty(), duty(name="Taylor Green"), duty("2026-12-02")])
        self.assertEqual(len(result["matches"]), 4)
        self.assertEqual(result["coverage"][0]["conflicting_qgenda_dates"], ["2026-12-01"])
        self.assertTrue(all(row["status"] == "Needs review" for row in result["matches"]))
        self.assertIn("multiple_attendings_same_team_date", {row["code"] for row in result["issues"]})
        review = next(row for row in result["issues"] if row["code"] == "conflicting_qgenda_dates")
        self.assertEqual(review["person"], "Smith, Alex")
        self.assertIn("qgenda.xlsx", review["source"])

    def test_fixed_attending_alias_merges_with_schedule_identity(self):
        config = configuration()
        config["rotations"]["Ward A"]["fixed_assignments"][0]["attending"] = "Sam Example"
        config["name_aliases"]["faculty"]["Sam Example"] = "Samuel Example"
        result = self.run_match(teams=[team(label="White")], duties=[duty(name="Samuel Example", task="Rounder 2"), duty("2026-12-02", name="Samuel Example", task="Rounder 2")], config=config)
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual({row["attending"] for row in result["matches"]}, {"Samuel Example"})
        self.assertTrue(all("Scheduled overlap" in row["reason"] and "White Team policy" in row["reason"] for row in result["matches"]))

    def test_incomplete_fixed_name_is_withheld_and_resident_needs_review(self):
        config = configuration()
        config["rotations"]["Ward A"]["fixed_assignments"][0]["attending"] = "Habib"
        result = self.run_match(teams=[team(label="White")], duties=[duty(task="Rounder 2"), duty("2026-12-02", task="Rounder 2")], config=config)
        self.assertEqual({row["attending"] for row in result["matches"]}, {"Jordan Brown"})
        self.assertTrue(all(row["status"] == "Needs review" for row in result["matches"]))
        self.assertIn("fixed_faculty_name_needs_resolution", {row["code"] for row in result["issues"]})

    def test_dropped_named_team_error_marks_resident_incomplete(self):
        teams = data([team()])
        teams["issues"] = [{"severity": "error", "code": "invalid_team_row", "person": "Alex Smith", "message": "The source also has a malformed White Team row.", "source": "teams.xlsx, row 3"}]
        result = match_ward_a(data([resident()]), teams, data([duty(), duty("2026-12-02")]), configuration(), "2026-12-01", "2026-12-02", "Block 6")
        self.assertTrue(all(row["status"] == "Needs review" for row in result["matches"]))
        self.assertFalse(result["stats"]["all_required_coverage_known"])

    def test_unscoped_faculty_parse_error_prevents_complete_coverage(self):
        qgenda = data([duty(), duty("2026-12-02")])
        qgenda["issues"] = [{"severity": "error", "code": "invalid_qgenda_row", "person": "Taylor Green", "message": "An attending row has an invalid date.", "source": "qgenda.xlsx, row 5"}]
        result = match_ward_a(data([resident()]), data([team()]), qgenda, configuration(), "2026-12-01", "2026-12-02", "Block 6")
        self.assertTrue(all(row["status"] == "Needs review" for row in result["matches"]))
        self.assertFalse(result["stats"]["all_required_coverage_known"])

    def test_existing_source_row_reference_is_not_repeated(self):
        row = resident()
        row["source"] = "rotations.xlsx / Schedule / row 2, column C"
        result = self.run_match(residents=[row])
        self.assertEqual(result["evidence"][0]["resident_source"], row["source"])


class PeerMatchingTests(unittest.TestCase):
    def run_match(self, residents=None, teams=None, duties=None, config=None, start="2026-12-01", end="2026-12-02", team_issues=None, qgenda_issues=None):
        config = config or configuration()
        config["rotations"]["Ward A"]["directions"] = config["rotations"]["Ward A"].get("directions", [])
        team_data = data(teams if teams is not None else [team(), team("Blair Jones")])
        team_data["issues"] = team_issues or []
        qgenda_data = data(duties or [])
        qgenda_data["issues"] = qgenda_issues or []
        return match_ward_a(data(residents if residents is not None else [resident(), resident("Jones, Blair")]), team_data, qgenda_data, config, start, end, "Block 6")

    def peer_config(self, faculty=False):
        config = configuration()
        config["rotations"]["Ward A"]["directions"] = ([RESIDENT_TO_FACULTY, FACULTY_TO_RESIDENT] if faculty else []) + [RESIDENT_TO_RESIDENT]
        return config

    @staticmethod
    def peers(result):
        return [row for row in result["matches"] if row["evaluation_direction"] == RESIDENT_TO_RESIDENT]

    def test_directed_same_team_pairs_clip_to_both_rotations_and_period(self):
        config = self.peer_config()
        result = self.run_match(
            residents=[resident(end="2026-12-03"), resident("Jones, Blair", start="2026-12-02", end="2026-12-04")],
            teams=[team(end="2026-12-03"), team("Blair Jones", start="2026-12-02", end="2026-12-04")],
            config=config, end="2026-12-03")
        peers = self.peers(result)
        self.assertEqual({(row["evaluator"], row["evaluatee"]) for row in peers}, {("Smith, Alex", "Jones, Blair"), ("Jones, Blair", "Smith, Alex")})
        self.assertEqual({tuple(row["dates"]) for row in peers}, {("2026-12-02", "2026-12-03")})
        self.assertEqual({row["status"] for row in peers}, {"Suggested"})
        self.assertTrue(all(row["resident"] == row["evaluator"] and row["peer_resident"] == row["evaluatee"] and row["attending"] == "" for row in peers))
        self.assertEqual(len({row["match_id"] for row in peers}), 2)
        self.assertEqual(result["stats"]["resident_to_resident_count"], 2)
        self.assertEqual(result["stats"]["unique_peer_pairs"], 1)
        self.assertEqual(result["stats"]["unique_pairs"], 0)
        self.assertEqual(len(result["peer_evidence"]), 4)
        self.assertIn("teams.xlsx", result["peer_evidence"][0]["evaluatee_team_source"])
        self.assertEqual(result["evidence"], [])

    def test_cross_team_and_nonoverlapping_residents_are_not_matched(self):
        different_team = self.run_match(teams=[team(), team("Blair Jones", label="White")], config=self.peer_config())
        self.assertEqual(self.peers(different_team), [])
        nonoverlap = self.run_match(
            residents=[resident(end="2026-12-01"), resident("Jones, Blair", start="2026-12-02")],
            teams=[team(end="2026-12-01"), team("Blair Jones", start="2026-12-02")], config=self.peer_config())
        self.assertEqual(self.peers(nonoverlap), [])
        solo = self.run_match(residents=[resident()], teams=[team()], config=self.peer_config())
        self.assertEqual(self.peers(solo), [])

    def test_boundary_date_counts_once(self):
        result = self.run_match(
            residents=[resident(), resident("Jones, Blair", start="2026-12-02", end="2026-12-03")],
            teams=[team(), team("Blair Jones", start="2026-12-02", end="2026-12-03")], config=self.peer_config(), end="2026-12-03")
        self.assertEqual({tuple(row["dates"]) for row in self.peers(result)}, {("2026-12-02",)})

    def test_duplicates_and_team_switches_do_not_duplicate_pairs_or_days(self):
        records = [team(end="2026-12-01"), team("Blair Jones", end="2026-12-01"),
                   team(label="White", start="2026-12-02"), team("Blair Jones", label="White", start="2026-12-02")]
        result = self.run_match(teams=records + records, config=self.peer_config())
        peers = self.peers(result)
        self.assertEqual(len(peers), 2)
        self.assertEqual({row["shared_days"] for row in peers}, {2})
        self.assertEqual({row["team"] for row in peers}, {"Blue, White"})
        self.assertEqual(len(result["peer_evidence"]), 4)

    def test_peer_minimum_is_independent_of_faculty_minimum(self):
        config = self.peer_config(faculty=True)
        config["rotations"]["Ward A"]["min_overlap_days"] = 3
        result = self.run_match(config=config, duties=[duty(), duty("2026-12-02")])
        self.assertEqual(len(self.peers(result)), 2)
        self.assertEqual(result["stats"]["resident_to_faculty_count"], 0)
        config["rotations"]["Ward A"]["min_overlap_days"] = 1
        config["rotations"]["Ward A"]["peer_min_overlap_days"] = 3
        result = self.run_match(config=config, duties=[duty(), duty("2026-12-02")])
        self.assertEqual(self.peers(result), [])
        self.assertEqual(result["stats"]["resident_to_faculty_count"], 2)
        self.assertFalse(any(row["qualifies_for_match"] for row in result["peer_evidence"]))

    def test_missing_qgenda_and_qgenda_errors_do_not_affect_peers(self):
        qerror = [{"severity": "error", "code": "invalid_qgenda_row", "person": "Taylor Green", "message": "Invalid date", "source": "qgenda.xlsx"}]
        mixed = self.run_match(config=self.peer_config(faculty=True), duties=[duty()], qgenda_issues=qerror)
        self.assertEqual({row["status"] for row in self.peers(mixed)}, {"Suggested"})
        self.assertEqual({row["status"] for row in mixed["matches"] if row["attending"]}, {"Needs review"})
        peer_only = self.run_match(config=self.peer_config(), qgenda_issues=qerror)
        self.assertEqual(peer_only["stats"]["error_count"], 0)
        self.assertTrue(peer_only["stats"]["all_required_coverage_known"])
        self.assertTrue(peer_only["stats"]["all_peer_coverage_known"])
        self.assertFalse({"source_period_mismatch", "missing_qgenda_dates", "invalid_qgenda_row"} & {row["code"] for row in peer_only["issues"]})
        self.assertEqual({row["faculty_status"] for row in peer_only["coverage"]}, {"Not selected"})

    def test_fixed_faculty_rules_never_create_peer_assignments_or_peer_errors(self):
        config = self.peer_config(faculty=True)
        config["rotations"]["Ward A"]["fixed_assignments"][0]["attending"] = "Habib"
        config["rotations"]["Ward A"]["fixed_assignments"][0]["directions"].append(RESIDENT_TO_RESIDENT)
        result = self.run_match(teams=[team(label="White"), team("Blair Jones", label="White")], config=config,
                                duties=[duty(task="Rounder 2"), duty("2026-12-02", task="Rounder 2")])
        self.assertEqual(len(self.peers(result)), 2)
        self.assertEqual({row["status"] for row in self.peers(result)}, {"Suggested"})
        self.assertFalse(any(row["evaluator"] == "Habib" or row["evaluatee"] == "Habib" for row in self.peers(result)))
        self.assertEqual({row["status"] for row in result["matches"] if row["attending"]}, {"Needs review"})

    def test_team_conflicts_exclude_dates_and_mark_both_peer_directions(self):
        result = self.run_match(teams=[team(), team("Blair Jones"), team(label="White", start="2026-12-02")], config=self.peer_config())
        self.assertEqual({tuple(row["dates"]) for row in self.peers(result)}, {("2026-12-01",)})
        self.assertEqual({row["status"] for row in self.peers(result)}, {"Needs review"})

    def test_missing_team_days_and_rotation_conflicts_keep_peer_lists_in_review(self):
        missing = self.run_match(teams=[team(end="2026-12-01"), team("Blair Jones")], config=self.peer_config())
        self.assertEqual({row["shared_days"] for row in self.peers(missing)}, {1})
        self.assertEqual({row["status"] for row in self.peers(missing)}, {"Needs review"})
        conflict = self.run_match(residents=[resident(), resident("Jones, Blair"), resident(start="2026-12-02", rotation="PICU")], config=self.peer_config())
        self.assertEqual({tuple(row["dates"]) for row in self.peers(conflict)}, {("2026-12-01",)})
        self.assertEqual({row["status"] for row in self.peers(conflict)}, {"Needs review"})

    def test_unresolved_teammate_flags_affected_lists_until_alias_is_saved(self):
        residents = [resident(), resident("Jones, Blair"), resident("Anesh, Fnu")]
        teams = [team(), team("Blair Jones"), team("Anesh")]
        config = self.peer_config()
        result = self.run_match(residents=residents, teams=teams, config=config)
        self.assertEqual(len(self.peers(result)), 2)
        self.assertEqual({row["status"] for row in self.peers(result)}, {"Needs review"})
        flagged = [row for row in result["issues"] if row["code"] == "peer_teammate_name_needs_resolution"]
        self.assertEqual({row["person"] for row in flagged}, {"Smith, Alex", "Jones, Blair"})
        config["name_aliases"]["residents"]["Anesh"] = "Anesh, Fnu"
        resolved = self.run_match(residents=residents, teams=teams, config=config)
        self.assertEqual(len(self.peers(resolved)), 6)
        self.assertEqual({row["status"] for row in self.peers(resolved)}, {"Suggested"})

    def test_unresolved_teammate_does_not_contaminate_other_team_or_dates(self):
        residents = [resident(), resident("Jones, Blair"), resident("Anesh, Fnu", end="2026-12-01")]
        teams = [team(), team("Blair Jones"), team("Anesh", label="White", end="2026-12-01")]
        other_team = self.run_match(residents=residents, teams=teams, config=self.peer_config())
        self.assertEqual({row["status"] for row in self.peers(other_team)}, {"Suggested"})
        residents[0]["start_date"] = residents[1]["start_date"] = "2026-12-02"
        teams[0]["start_date"] = teams[1]["start_date"] = "2026-12-02"
        teams[2]["team"] = "Blue"
        other_dates = self.run_match(residents=residents, teams=teams, config=self.peer_config())
        self.assertEqual({row["status"] for row in self.peers(other_dates)}, {"Suggested"})

    def test_named_and_unscoped_team_parse_errors_mark_peer_lists(self):
        for person in ["Alex Smith", ""]:
            with self.subTest(person=person):
                errors = [{"severity": "error", "code": "invalid_team_row", "person": person, "message": "Malformed team row", "source": "teams.xlsx"}]
                result = self.run_match(config=self.peer_config(), team_issues=errors)
                self.assertEqual({row["status"] for row in self.peers(result)}, {"Needs review"})

    def test_peer_ids_are_stable_and_settings_not_mutated(self):
        config = self.peer_config()
        before = copy.deepcopy(config)
        first = self.run_match(config=config)
        second = self.run_match(config=config)
        self.assertEqual([row["match_id"] for row in self.peers(first)], [row["match_id"] for row in self.peers(second)])
        self.assertEqual(config, before)


if __name__ == "__main__":
    unittest.main()
