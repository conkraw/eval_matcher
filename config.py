"""Editable matching rules and local settings storage."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unicodedata

VERSION = "0.5.0"
FACULTY_DIRECTIONS = ["Resident evaluates faculty", "Faculty evaluates resident"]
RESIDENT_TO_RESIDENT = "Resident evaluates resident"
DIRECTIONS = FACULTY_DIRECTIONS + [RESIDENT_TO_RESIDENT]
DEFAULT_NIGHT_CALL = {
    "enabled": True,
    "rotation_aliases": ["NH", "NO", "Nights", "Night Float", "Night ED Admit"],
    "task_labels": ["Night Call", "Night Call 9p-7a"],
    "min_overlap_days": 1,
    "peer_min_overlap_days": 1,
    "include_saturday_cross_cover": False,
    "peer_mode": "same_service",
}
DEFAULT_PEDS_EM = {
    "enabled": True,
    "rotation_aliases": ["PEDS EM", "Peds EM", "Pediatric EM", "Pediatric Emergency Medicine"],
    "resident_tasks": ["Peds Res 6a-3p", "Peds Res 9a-6p", "Peds Res 2p-11p", "Peds Res 5p-2a", "Peds Res 10p-7a"],
    "faculty_tasks": ["Peds Day 6a-2p", "Peds Eve A 2p-10p", "Peds Eve B 3p-11p", "Peds ON 10p-6a"],
    "resident_placeholders": ["Peds, OSR", "Peds 2, OSR", "Peds 3, OSR"],
    "min_shared_shifts": 2,
    "min_overlap_minutes": 1,
    "directions": FACULTY_DIRECTIONS.copy(),
    "resident_shift_overrides": {},
}
DEFAULT_SETTINGS = {
    "schema_version": 1,
    "rotations": {
        "Ward A": {
            "enabled": True,
            "rotation_aliases": ["Ward A", "Ward A Intern", "Ward A Sr", "Ward A Senior"],
            "team_aliases": {"Blue": ["Blue", "Blue Team"], "White": ["White", "White Team"]},
            "tasks": {
                "Blue": ["Rounder 1", "Rounder 1 7a-7p", "Rounder 1 (Blue Team) 7a-7p"],
                "White": ["Rounder 2", "Rounder 2 7a-7p", "Rounder 2 (White Team) 7a-7p"],
            },
            "ignored_tasks": ["Rounder 3", "Rounder 3 7a-7p"],
            "min_overlap_days": 1,
            "peer_min_overlap_days": 1,
            "directions": DIRECTIONS.copy(),
            "fixed_assignments": [
                {"team": "White", "attending": "Sabeen Habib", "directions": FACULTY_DIRECTIONS.copy(), "enabled": True}
            ],
            "exclude_weekends": False,
            "night_call": deepcopy(DEFAULT_NIGHT_CALL),
        },
        "Peds EM": deepcopy(DEFAULT_PEDS_EM),
    },
    "name_aliases": {"residents": {}, "faculty": {}},
    "import_profiles": {},
}


def _key(value):
    return " ".join(unicodedata.normalize("NFKC", str(value)).casefold().split())


def settings_path():
    base = Path(os.environ.get("WARD_A_DATA_DIR", str(Path(__file__).resolve().parent / "data")))
    return base / "settings.json"


def upgrade_settings(settings):
    """Add newly supported matching defaults without changing saved choices.

    The new threshold also identifies settings that already include peer
    controls. Their saved direction choices, including disabled peers, stay
    unchanged on later loads.
    """
    upgraded = deepcopy(settings)
    if not isinstance(upgraded, dict) or upgraded.get("schema_version") != 1:
        return upgraded
    rotations = upgraded.get("rotations")
    rule = rotations.get("Ward A") if isinstance(rotations, dict) else None
    if isinstance(rule, dict) and "peer_min_overlap_days" not in rule:
        rule["peer_min_overlap_days"] = 1
        selected = rule.get("directions")
        if isinstance(selected, list) and selected and RESIDENT_TO_RESIDENT not in selected:
            selected.append(RESIDENT_TO_RESIDENT)
    if isinstance(rule, dict):
        if "night_call" not in rule:
            rule["night_call"] = deepcopy(DEFAULT_NIGHT_CALL)
        elif isinstance(rule["night_call"], dict):
            for key, value in DEFAULT_NIGHT_CALL.items():
                rule["night_call"].setdefault(key, deepcopy(value))
    if isinstance(rotations, dict):
        if "Peds EM" not in rotations:
            rotations["Peds EM"] = deepcopy(DEFAULT_PEDS_EM)
        elif isinstance(rotations["Peds EM"], dict):
            for key, value in DEFAULT_PEDS_EM.items():
                rotations["Peds EM"].setdefault(key, deepcopy(value))
    return upgraded


def validate_settings(settings):
    errors = []
    if not isinstance(settings, dict):
        return ["Settings must be a JSON object."]
    if settings.get("schema_version") != 1:
        errors.append("This app supports settings schema version 1.")
    rotations = settings.get("rotations")
    if not isinstance(rotations, dict) or not isinstance(rotations.get("Ward A"), dict):
        return errors + ["Settings must include Ward A rotation rules."]
    for rotation, rule in rotations.items():
        if not isinstance(rule, dict):
            errors.append(f"{rotation}: rules must be an object.")
            continue
        if rotation == "Peds EM":
            if not isinstance(rule.get("enabled", True), bool):
                errors.append("Peds EM: enabled must be true or false.")
            for field in ("rotation_aliases", "resident_tasks", "faculty_tasks", "resident_placeholders"):
                values = rule.get(field)
                if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v.strip() for v in values):
                    errors.append(f"Peds EM: {field.replace('_', ' ')} must contain nonempty text labels.")
            if isinstance(rule.get("resident_tasks"), list) and isinstance(rule.get("faculty_tasks"), list):
                overlap = {_key(v) for v in rule["resident_tasks"] if isinstance(v, str)} & {_key(v) for v in rule["faculty_tasks"] if isinstance(v, str)}
                if overlap:
                    errors.append("Peds EM: resident and faculty task labels must be different.")
            for field, maximum in (("min_shared_shifts", 366), ("min_overlap_minutes", 1440)):
                value = rule.get(field)
                if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                    errors.append(f"Peds EM: {field.replace('_', ' ')} must be a whole number from 1 to {maximum}.")
            selected = rule.get("directions")
            if not isinstance(selected, list) or not selected or any(v not in FACULTY_DIRECTIONS for v in selected):
                errors.append("Peds EM: choose resident evaluations of faculty, faculty evaluations of residents, or both.")
            overrides = rule.get("resident_shift_overrides", {})
            if not isinstance(overrides, dict) or any(not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip() for k, v in overrides.items()):
                errors.append("Peds EM: each shift correction needs a shift key and a resident name.")
            continue
        if rotation != "Ward A":
            continue
        for flag in ("enabled", "exclude_weekends"):
            if not isinstance(rule.get(flag, True if flag == "enabled" else False), bool):
                errors.append(f"{rotation}: {flag.replace('_', ' ')} must be true or false.")
        aliases = rule.get("rotation_aliases")
        if not isinstance(aliases, list) or not aliases or any(not isinstance(v, str) or not v.strip() for v in aliases):
            errors.append(f"{rotation}: enter at least one nonempty rotation name.")
        minimum = rule.get("min_overlap_days")
        if isinstance(minimum, bool) or not isinstance(minimum, int) or not 1 <= minimum <= 366:
            errors.append(f"{rotation}: minimum shared scheduled days must be a whole number from 1 to 366.")
        peer_minimum = rule.get("peer_min_overlap_days", 1)
        if isinstance(peer_minimum, bool) or not isinstance(peer_minimum, int) or not 1 <= peer_minimum <= 366:
            errors.append(f"{rotation}: minimum peer shared scheduled days must be a whole number from 1 to 366.")
        selected = rule.get("directions")
        if not isinstance(selected, list) or not selected or any(v not in DIRECTIONS for v in selected):
            errors.append(f"{rotation}: select at least one supported evaluation direction.")
        night = rule.get("night_call", DEFAULT_NIGHT_CALL)
        if not isinstance(night, dict):
            errors.append(f"{rotation}: night call rules must be an object.")
        else:
            for flag in ("enabled", "include_saturday_cross_cover"):
                if not isinstance(night.get(flag, DEFAULT_NIGHT_CALL[flag]), bool):
                    errors.append(f"{rotation}: night call {flag.replace('_', ' ')} must be true or false.")
            for field in ("rotation_aliases", "task_labels"):
                values = night.get(field, DEFAULT_NIGHT_CALL[field])
                if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v.strip() for v in values):
                    errors.append(f"{rotation}: night call {field.replace('_', ' ')} must contain nonempty text labels.")
            for field in ("min_overlap_days", "peer_min_overlap_days"):
                value = night.get(field, 1)
                if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 366:
                    errors.append(f"{rotation}: night call {field.replace('_', ' ')} must be a whole number from 1 to 366.")
            if night.get("peer_mode", "same_service") not in ("same_service", "all_night_team"):
                errors.append(f"{rotation}: choose a supported night resident matching rule.")
        tasks = rule.get("tasks", {})
        team_aliases = rule.get("team_aliases", {})
        if not isinstance(tasks, dict) or not isinstance(team_aliases, dict):
            errors.append(f"{rotation}: task and team mappings must be objects.")
            continue
        for category, mapping in [("task", tasks), ("team", team_aliases)]:
            used = {}
            for team in ("Blue", "White"):
                values = mapping.get(team, [])
                if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v.strip() for v in values):
                    errors.append(f"{rotation}: enter at least one {category} label for {team}.")
                    continue
                for label in values:
                    key = _key(label)
                    if key in used and used[key] != team:
                        errors.append(f"{rotation}: {label} cannot identify both Blue and White.")
                    used[key] = team
        ignored = rule.get("ignored_tasks", [])
        if not isinstance(ignored, list) or any(not isinstance(v, str) for v in ignored):
            errors.append(f"{rotation}: ignored task labels must be a list of text values.")
        fixed = rule.get("fixed_assignments", [])
        if not isinstance(fixed, list):
            errors.append(f"{rotation}: fixed assignments must be a list.")
        else:
            for item in fixed:
                if not isinstance(item, dict):
                    errors.append(f"{rotation}: each fixed assignment must be an object.")
                    continue
                if not item.get("enabled", True):
                    continue
                if item.get("team") not in ("Blue", "White"):
                    errors.append(f"{rotation}: choose Blue or White for each fixed assignment.")
                if not str(item.get("attending", "")).strip():
                    errors.append(f"{rotation}: each enabled fixed assignment needs an attending.")
                if not item.get("directions") or any(v not in FACULTY_DIRECTIONS for v in item.get("directions", [])):
                    errors.append(f"{rotation}: each fixed attending assignment needs a faculty evaluation direction.")
    aliases = settings.get("name_aliases", {})
    if not isinstance(aliases, dict):
        errors.append("Name aliases must be an object.")
    else:
        for group in ("residents", "faculty"):
            mapping = aliases.get(group, {})
            if not isinstance(mapping, dict):
                errors.append(f"{group}: name aliases must be an object.")
                continue
            observed = {}
            for original, canonical in mapping.items():
                if not isinstance(original, str) or not isinstance(canonical, str) or not original.strip() or not canonical.strip():
                    errors.append(f"{group}: both names in each alias must be filled in.")
                    continue
                key = _key(original)
                if key in observed and _key(observed[key]) != _key(canonical):
                    errors.append(f"{group}: {original} has conflicting saved names.")
                observed[key] = canonical
    profiles = settings.get("import_profiles", {})
    if not isinstance(profiles, dict):
        errors.append("Import profiles must be an object.")
    else:
        required = {
            "residents": {"Resident", "Rotation", "Start date", "End date"},
            "teams": {"Resident", "Team", "Start date", "End date"},
            "qgenda": {"Date", "Staff", "Task"},
        }
        for name, profile in profiles.items():
            if not isinstance(name, str) or not name.strip() or name == "Automatic":
                errors.append("Each column profile needs a nonempty name other than Automatic.")
            if not isinstance(profile, dict):
                errors.append(f"Column profile {name} must be an object.")
                continue
            kind = profile.get("kind")
            if kind not in required:
                errors.append(f"Column profile {name} has an unsupported schedule type.")
            if not isinstance(profile.get("sheet", ""), str):
                errors.append(f"Column profile {name} needs a worksheet name.")
            header = profile.get("header_row")
            if isinstance(header, bool) or not isinstance(header, int) or header < 1:
                errors.append(f"Column profile {name} needs a positive header-row number.")
            columns = profile.get("columns")
            if not isinstance(columns, dict):
                errors.append(f"Column profile {name} needs mapped columns.")
                continue
            if kind in required and not required[kind].issubset(columns):
                errors.append(f"Column profile {name} is missing required columns.")
            for field, mapping in columns.items():
                index = mapping.get("index") if isinstance(mapping, dict) else mapping
                if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                    errors.append(f"Column profile {name} has an invalid column for {field}.")
                if isinstance(mapping, dict) and not isinstance(mapping.get("header", ""), str):
                    errors.append(f"Column profile {name} has an invalid header for {field}.")
    return list(dict.fromkeys(errors))


def settings_bytes(settings):
    return (json.dumps(settings, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def load_settings():
    path = settings_path()
    if not path.exists():
        return deepcopy(DEFAULT_SETTINGS)
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read saved settings: {exc}") from exc
    settings = upgrade_settings(settings)
    errors = validate_settings(settings)
    if errors:
        raise ValueError("Saved settings need correction. " + " ".join(errors))
    return settings


def save_settings(settings):
    errors = validate_settings(settings)
    if errors:
        raise ValueError(" ".join(errors))
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix="settings_", suffix=".tmp", delete=False) as handle:
            temp_name = handle.name
            handle.write(settings_bytes(settings))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)
    return path
