from copy import deepcopy

from config import DEFAULT_SETTINGS, FACULTY_DIRECTIONS, upgrade_settings, validate_settings


def test_em_upgrade_keeps_ward_rules_and_adds_new_rotation():
    old = deepcopy(DEFAULT_SETTINGS)
    del old["rotations"]["Peds EM"]
    old["rotations"]["Ward A"]["min_overlap_days"] = 4
    old["rotations"]["Ward A"]["night_call"]["enabled"] = False
    original_ward = deepcopy(old["rotations"]["Ward A"])
    updated = upgrade_settings(old)
    assert updated["rotations"]["Ward A"] == original_ward
    assert updated["rotations"]["Peds EM"]["min_shared_shifts"] == 2
    assert updated["rotations"]["Peds EM"]["directions"] == FACULTY_DIRECTIONS
    assert "Peds EM" not in old["rotations"]
    assert validate_settings(updated) == []


def test_em_upgrade_preserves_saved_thresholds_and_dated_correction():
    settings = deepcopy(DEFAULT_SETTINGS)
    em = settings["rotations"]["Peds EM"]
    em.update(enabled=False, min_shared_shifts=3, min_overlap_minutes=60, resident_shift_overrides={"example-key": "Able, Alice"})
    assert upgrade_settings(settings) == settings
    assert validate_settings(settings) == []


def test_em_rejects_invalid_thresholds_and_peer_directions():
    for field, value in [("min_shared_shifts", 0), ("min_shared_shifts", True), ("min_overlap_minutes", 0), ("min_overlap_minutes", 1441), ("directions", ["Resident evaluates resident"])]:
        settings = deepcopy(DEFAULT_SETTINGS)
        settings["rotations"]["Peds EM"][field] = value
        assert validate_settings(settings), (field, value)


def test_em_rejects_ambiguous_task_roles_and_blank_correction():
    settings = deepcopy(DEFAULT_SETTINGS)
    em = settings["rotations"]["Peds EM"]
    em["faculty_tasks"].append(em["resident_tasks"][0])
    assert any("task labels" in message for message in validate_settings(settings))
    settings = deepcopy(DEFAULT_SETTINGS)
    settings["rotations"]["Peds EM"]["resident_shift_overrides"] = {"example-key": ""}
    assert any("shift correction" in message for message in validate_settings(settings))
