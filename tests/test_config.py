"""Settings migration preserves existing rules and makes peer controls explicit."""
from copy import deepcopy
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from config import DEFAULT_SETTINGS, FACULTY_DIRECTIONS, RESIDENT_TO_RESIDENT, load_settings, upgrade_settings, validate_settings


def legacy_settings():
    settings = deepcopy(DEFAULT_SETTINGS)
    rule = settings["rotations"]["Ward A"]
    del rule["peer_min_overlap_days"]
    rule["directions"] = [FACULTY_DIRECTIONS[0]]
    rule["min_overlap_days"] = 4
    settings["name_aliases"]["residents"] = {"Example": "Example, Resident"}
    return settings


def test_legacy_settings_upgrade_preserves_existing_controls():
    settings = legacy_settings()
    before = deepcopy(settings)
    upgraded = upgrade_settings(settings)
    assert settings == before
    assert upgraded["rotations"]["Ward A"]["directions"] == [FACULTY_DIRECTIONS[0], RESIDENT_TO_RESIDENT]
    assert upgraded["rotations"]["Ward A"]["min_overlap_days"] == 4
    assert upgraded["rotations"]["Ward A"]["peer_min_overlap_days"] == 1
    assert upgraded["name_aliases"] == settings["name_aliases"]
    assert validate_settings(upgraded) == []


def test_new_settings_preserve_explicitly_disabled_peers():
    settings = deepcopy(DEFAULT_SETTINGS)
    settings["rotations"]["Ward A"]["directions"] = FACULTY_DIRECTIONS.copy()
    assert upgrade_settings(settings) == settings


def test_saved_legacy_settings_load_with_peer_defaults():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "settings.json"
        path.write_text(json.dumps(legacy_settings()))
        with patch.dict("os.environ", {"WARD_A_DATA_DIR": directory}):
            loaded = load_settings()
        assert RESIDENT_TO_RESIDENT in loaded["rotations"]["Ward A"]["directions"]
        assert loaded["rotations"]["Ward A"]["min_overlap_days"] == 4


def test_peer_threshold_validation_and_fixed_faculty_direction_guard():
    for invalid in [0, -1, 367, True, 1.5, "2"]:
        settings = deepcopy(DEFAULT_SETTINGS)
        settings["rotations"]["Ward A"]["peer_min_overlap_days"] = invalid
        assert any("minimum peer" in message for message in validate_settings(settings))
    settings = deepcopy(DEFAULT_SETTINGS)
    settings["rotations"]["Ward A"]["fixed_assignments"][0]["directions"].append(RESIDENT_TO_RESIDENT)
    assert any("fixed attending" in message for message in validate_settings(settings))


def test_upgrade_does_not_hide_invalid_directions():
    settings = legacy_settings()
    settings["rotations"]["Ward A"]["directions"] = []
    assert any("supported evaluation direction" in message for message in validate_settings(upgrade_settings(settings)))


def test_night_upgrade_preserves_existing_choices_and_adds_defaults_once():
    settings = deepcopy(DEFAULT_SETTINGS)
    rule = settings["rotations"]["Ward A"]
    del rule["night_call"]
    rule["peer_min_overlap_days"] = 3
    rule["directions"] = FACULTY_DIRECTIONS.copy()
    upgraded = upgrade_settings(settings)
    night = upgraded["rotations"]["Ward A"]["night_call"]
    assert night["enabled"] is True
    assert night["task_labels"] == ["Night Call", "Night Call 9p-7a"]
    assert upgraded["rotations"]["Ward A"]["directions"] == FACULTY_DIRECTIONS
    assert upgraded["rotations"]["Ward A"]["peer_min_overlap_days"] == 3
    night["enabled"] = False
    night["include_saturday_cross_cover"] = True
    assert upgrade_settings(upgraded) == upgraded
    assert validate_settings(upgraded) == []


def test_night_settings_validate_without_changing_day_rules():
    for field, value in [("enabled", "yes"), ("task_labels", []), ("rotation_aliases", [""]),
                         ("min_overlap_days", 0), ("peer_min_overlap_days", 1.5),
                         ("include_saturday_cross_cover", "false"), ("peer_mode", "guess")]:
        settings = deepcopy(DEFAULT_SETTINGS)
        settings["rotations"]["Ward A"]["night_call"][field] = value
        assert validate_settings(settings), (field, value)
