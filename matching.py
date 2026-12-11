"""Transparent, date-based Ward A evaluation suggestions.

This module does not read files or use Streamlit. Parsers supply records and
source references, and the UI supplies explicit configuration and a period.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
import hashlib
from itertools import combinations
import re
import unicodedata

from config import upgrade_settings


RESIDENT_TO_FACULTY = "Resident evaluates faculty"
FACULTY_TO_RESIDENT = "Faculty evaluates resident"
RESIDENT_TO_RESIDENT = "Resident evaluates resident"
FACULTY_DIRECTIONS = (RESIDENT_TO_FACULTY, FACULTY_TO_RESIDENT)
DIRECTIONS = FACULTY_DIRECTIONS + (RESIDENT_TO_RESIDENT,)


def _text(value):
    return " ".join(str(value or "").split())


def _key(value):
    value = unicodedata.normalize("NFKD", _text(value))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^\w]+", " ", value.casefold()).split())


def _name_key(value):
    value = _text(value)
    value = re.sub(r"\([^)]*\)", " ", value)
    # Strip credential suffixes only. A surname such as "Do" is a name.
    previous = None
    while previous != value:
        previous = value
        value = re.sub(r"(?:,\s*|\s+)(?:M\.?D\.?|D\.?O\.?|Ph\.?D\.?|MBBS|MPH|FAAP)\s*,?\s*$", "", value).strip()
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if len(parts) == 2:
        value = parts[1] + " " + parts[0]
    else:
        value = " ".join(parts)
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.replace("'", "").replace("’", "")
    value = re.sub(r"[^\w]+", " ", value.casefold())
    tokens = value.split()
    while tokens and tokens[0] in {"dr", "doctor", "prof", "professor"}:
        tokens.pop(0)
    while tokens and tokens[-1] in {"jr", "sr", "ii", "iii", "iv", "md", "phd", "mph", "faap"}:
        tokens.pop()
    return " ".join(tokens)


def _complete_name(value):
    tokens = _name_key(value).split()
    return len(tokens) >= 2 and len(tokens[0]) > 1 and len(tokens[-1]) > 1


def _partial_candidate(query, candidate):
    query_tokens = query.split()
    candidate_tokens = candidate.split()
    if not query_tokens or len(query_tokens) > len(candidate_tokens):
        return False
    available = list(candidate_tokens)
    for token in query_tokens:
        matches = [i for i, part in enumerate(available) if token == part or (len(token) == 1 and part.startswith(token))]
        if not matches:
            return False
        available.pop(matches[0])
    return True


def resolve_name(name, roster, aliases=None):
    """Resolve complete names or explicit aliases, never an inferred nickname.

    ``roster`` is an iterable of canonical names. Alias keys and values are
    matched with the same normalization as names. An alias target must exist
    in the roster. Partial matches are suggestions, never accepted matches.
    """
    normalized = _name_key(name)
    canonical = {}
    for entry in roster:
        if _text(entry):
            canonical.setdefault(_name_key(entry), _text(entry))
    alias_targets = defaultdict(dict)
    for source, target in (aliases or {}).items():
        if _text(source) and _text(target):
            alias_targets[_name_key(source)].setdefault(_name_key(target), _text(target))
    if not normalized:
        return {"canonical": None, "status": "unresolved", "candidates": []}
    if normalized in alias_targets:
        targets = alias_targets[normalized]
        if len(targets) > 1:
            candidates = sorted({canonical.get(key, display) for key, display in targets.items()}, key=str.casefold)
            return {"canonical": None, "status": "conflicting_alias", "candidates": candidates}
        target, target_display = next(iter(targets.items()))
        if target in canonical:
            return {"canonical": canonical[target], "status": "alias", "candidates": [canonical[target]]}
        return {"canonical": None, "status": "invalid_alias", "candidates": [target_display]}
    if normalized in canonical and _complete_name(name):
        return {"canonical": canonical[normalized], "status": "exact", "candidates": [canonical[normalized]]}
    candidates = sorted({display for key, display in canonical.items() if _partial_candidate(normalized, key)}, key=str.casefold)
    status = "ambiguous" if len(candidates) > 1 else "suggested" if candidates else "unresolved"
    return {"canonical": None, "status": status, "candidates": candidates}


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except (TypeError, ValueError):
        return None


def _dates(start, end):
    if not start or not end or end < start:
        return set()
    return {start + timedelta(days=offset) for offset in range((end - start).days + 1)}


def _iso_dates(values):
    return [value.isoformat() for value in sorted(values)]


def _source(record):
    source = _text(record.get("source")) or "Uploaded schedule"
    row = record.get("source_row")
    has_row_reference = bool(re.search(r"(?:^|[/,|:]\s*)row\s*(?:#\s*)?\d+\b", source, flags=re.I))
    if row is not None and str(row).strip() and not has_row_reference:
        return f"{source}, row {row}"
    return source


def _summary(values, limit=6):
    values = _iso_dates(values)
    if not values:
        return "none"
    if len(values) <= limit:
        return ", ".join(values)
    return ", ".join(values[:limit]) + f" and {len(values) - limit} more"


def _task_matches(task, label):
    """Accept exact task text or a configured label with a time suffix.

    The boundary keeps Rounder 1 distinct from Rounder 10. Arbitrary role
    suffixes are not accepted because they can identify a different duty.
    """
    task_key, label_key = _key(task), _key(label)
    if not label_key:
        return False
    if task_key == label_key:
        return True
    if not task_key.startswith(label_key + " "):
        return False
    suffix = task_key[len(label_key):].strip()
    return bool(re.match(r"^\d{1,2}(?:\s\d{2})?\s*(?:a|p|am|pm)\b", suffix) or re.match(r"^\d{1,2}\s\d{2}\b", suffix))


def _coerce_issue(item, default_source=""):
    if isinstance(item, str):
        return {"severity": "warning", "code": "source_note", "person": "", "message": item, "source": default_source}
    severity = str(item.get("severity", "warning")).lower()
    if severity not in {"error", "warning", "info"}:
        severity = "warning"
    return {
        "severity": severity,
        "code": str(item.get("code", "source_note")),
        "person": str(item.get("person", "") or ""),
        "message": str(item.get("message", item.get("detail", "Source data needs review."))),
        "source": str(item.get("source", default_source) or default_source),
    }


def match_ward_a(resident_data, team_data, qgenda_data, settings, period_start, period_end, block_label=""):
    """Return matches, dated evidence, issues, resident coverage, and stats.

    Dates are inclusive. Suggested matches rely on scheduled overlap. A
    suggested pair is not a certification of actual clinical contact.
    """
    issues = []
    issue_keys = set()
    source_errors = []
    settings = upgrade_settings(settings or {})
    rotation = settings.get("rotations", {}).get("Ward A", {})
    directions = [item for item in rotation.get("directions", list(DIRECTIONS)) if item in DIRECTIONS]
    faculty_directions = [item for item in directions if item in FACULTY_DIRECTIONS]
    peers_enabled = RESIDENT_TO_RESIDENT in directions

    def issue(severity, code, person, message, source=""):
        item = {"severity": severity, "code": code, "person": person or "", "message": message, "source": source or ""}
        key = tuple(item.values())
        if key not in issue_keys:
            issues.append(item)
            issue_keys.add(key)

    for data, source_name in ((resident_data, "Resident rotation schedule"), (team_data, "Ward A team assignments"), (qgenda_data, "QGenda schedule")):
        if source_name == "QGenda schedule" and not faculty_directions:
            continue
        for source_issue in (data or {}).get("issues", []):
            item = _coerce_issue(source_issue, source_name)
            issue(**item)
            if item["severity"] == "error":
                source_errors.append((source_name, item))

    def result(matches=None, evidence=None, coverage=None, peer_evidence=None):
        matches, evidence, coverage = matches or [], evidence or [], coverage or []
        peer_evidence = peer_evidence or []
        return {
            "matches": matches,
            "evidence": evidence,
            "peer_evidence": peer_evidence,
            "issues": issues,
            "coverage": coverage,
            "stats": {
                "resident_count": len(coverage),
                "match_count": len(matches),
                "suggested_count": sum(row["status"] == "Suggested" for row in matches),
                "needs_review_count": sum(row["status"] == "Needs review" for row in matches),
                "resident_to_faculty_count": sum(row["evaluation_direction"] == RESIDENT_TO_FACULTY for row in matches),
                "faculty_to_resident_count": sum(row["evaluation_direction"] == FACULTY_TO_RESIDENT for row in matches),
                "resident_to_resident_count": sum(row["evaluation_direction"] == RESIDENT_TO_RESIDENT for row in matches),
                "unique_pairs": len({(row["resident"], row["attending"]) for row in matches if row["evaluation_direction"] in FACULTY_DIRECTIONS}),
                "unique_peer_pairs": len({tuple(sorted((row["evaluator"], row["evaluatee"]))) for row in matches if row["evaluation_direction"] == RESIDENT_TO_RESIDENT}),
                "evidence_days": len(evidence),
                "peer_evidence_days": len(peer_evidence),
                "residents_needing_review": sum(row["status"] == "Needs review" for row in coverage),
                "error_count": sum(item["severity"] == "error" for item in issues),
                "warning_count": sum(item["severity"] == "warning" for item in issues),
                "all_required_coverage_known": bool(coverage) and all(row["status"] == "Suggested" for row in coverage),
                "all_peer_coverage_known": peers_enabled and bool(coverage) and all(row["peer_status"] == "Suggested" for row in coverage),
            },
        }

    start, end = _date(period_start), _date(period_end)
    if start is None or end is None or end < start:
        issue("error", "invalid_period", "", "Select a valid evaluation start and end date.")
        return result()
    period = _dates(start, end)
    if not rotation.get("enabled", True):
        issue("info", "rotation_disabled", "", "Ward A matching is disabled in Utilities.")
        return result()
    rotation_aliases = {_key(value) for value in rotation.get("rotation_aliases", ["Ward A", "Ward A Intern", "Ward A Sr", "Ward A Senior"])}
    if not rotation_aliases:
        issue("error", "missing_rotation_aliases", "", "Add at least one Ward A rotation label in Utilities.")
        return result()
    if not directions:
        issue("error", "missing_directions", "", "Select at least one evaluation direction in Utilities.")
        return result()
    try:
        minimum_days = int(rotation.get("min_overlap_days", 1))
        if minimum_days < 1:
            raise ValueError
    except (TypeError, ValueError):
        issue("error", "invalid_overlap_threshold", "", "Minimum shared scheduled days must be a positive integer.")
        return result()
    try:
        peer_minimum_days = int(rotation.get("peer_min_overlap_days", 1))
        if peer_minimum_days < 1:
            raise ValueError
    except (TypeError, ValueError):
        issue("error", "invalid_peer_overlap_threshold", "", "Minimum peer shared scheduled days must be a positive integer.")
        return result()
    exclude_weekends = bool(rotation.get("exclude_weekends", False))
    if exclude_weekends:
        period = {day for day in period if day.weekday() < 5}

    resident_records = (resident_data or {}).get("records", [])
    team_records = (team_data or {}).get("records", [])
    qgenda_records = (qgenda_data or {}).get("records", []) if faculty_directions else []
    name_settings = settings.get("name_aliases", {})
    resident_aliases = name_settings.get("residents", {})
    faculty_aliases = name_settings.get("faculty", {})

    roster_by_key = {}
    for record in resident_records:
        name = _text(record.get("resident"))
        if name:
            roster_by_key.setdefault(_name_key(name), name)
    roster = list(roster_by_key.values())
    ward_dates = defaultdict(set)
    other_rotation_dates = defaultdict(set)
    resident_sources = defaultdict(lambda: defaultdict(set))
    resident_problems = defaultdict(set)
    target_residents = set()
    blocks = defaultdict(set)
    for record in resident_records:
        name = roster_by_key.get(_name_key(record.get("resident")))
        is_ward = _key(record.get("rotation")) in rotation_aliases
        if not name:
            if is_ward:
                issue("error", "missing_resident_name", "", "A Ward A rotation row has no resident name.", _source(record))
            continue
        row_start = _date(record.get("start_date") or record.get("block_start"))
        row_end = _date(record.get("end_date") or record.get("block_end"))
        if row_start is None or row_end is None or row_end < row_start:
            if is_ward:
                target_residents.add(name)
                resident_problems[name].add("invalid_rotation_dates")
                issue("error", "invalid_rotation_dates", name, "Ward A rotation dates are missing or invalid. This row was not assigned the whole evaluation period.", _source(record))
            continue
        overlap = _dates(row_start, row_end) & period
        if not overlap:
            continue
        if is_ward:
            target_residents.add(name)
            ward_dates[name].update(overlap)
            if record.get("block"):
                blocks[name].add(_text(record["block"]))
            for day in overlap:
                resident_sources[name][day].add(_source(record))
            if not _complete_name(name):
                resident_problems[name].add("incomplete_roster_name")
                issue("warning", "incomplete_roster_name", name, "The resident roster name is abbreviated. Confirm a complete name before assigning evaluations.", _source(record))
        elif _text(record.get("rotation")):
            other_rotation_dates[name].update(overlap)

    if not target_residents:
        issue("error", "no_ward_a_residents", "", "No recognized Ward A rotation dates fall in the selected period. Check the period and the rotation aliases.", "Resident rotation schedule")
        return result()

    # A parser may have withheld an invalid row. Its absence must not make
    # otherwise valid rows look like a complete account of the resident.
    unscoped_source_error = False
    peer_unscoped_source_error = False
    for source_kind, source_issue in source_errors:
        if source_kind == "QGenda schedule":
            unscoped_source_error = True
            continue
        if not source_issue["person"]:
            unscoped_source_error = True
            peer_unscoped_source_error = True
            continue
        resolution = resolve_name(source_issue["person"], roster, resident_aliases)
        affected = {resolution["canonical"]} if resolution["canonical"] else set(resolution["candidates"])
        affected &= target_residents
        if not affected:
            unscoped_source_error = True
            peer_unscoped_source_error = True
        for name in affected:
            resident_problems[name].add(source_issue["code"])

    excluded_rotation_dates = defaultdict(set)
    for name in target_residents:
        conflict = ward_dates[name] & other_rotation_dates[name]
        if conflict:
            excluded_rotation_dates[name] = conflict
            ward_dates[name] -= conflict
            resident_problems[name].add("conflicting_rotation_dates")
            issue("warning", "conflicting_rotation_dates", name, f"Ward A overlaps an explicitly dated different rotation on {len(conflict)} day(s). Those dates were withheld for review: {_summary(conflict)}.", "Resident rotation schedule")

    team_aliases = rotation.get("team_aliases", {"Blue": ["Blue", "Blue Team"], "White": ["White", "White Team"]})
    team_lookup = defaultdict(set)
    for team, aliases in team_aliases.items():
        for alias in [team] + list(aliases or []):
            team_lookup[_key(alias)].add(team)
    dated_team_records = defaultdict(lambda: defaultdict(list))
    all_team_dates = set()
    unresolved_team_members = defaultdict(list)
    had_team_notes = False
    for record in team_records:
        raw_name = record.get("resident_raw", record.get("resident", ""))
        source = _source(record)
        row_start, row_end = _date(record.get("start_date")), _date(record.get("end_date"))
        if row_start is None or row_end is None or row_end < row_start:
            issue("error", "invalid_team_dates", _text(raw_name), "A team assignment has missing or invalid dates. Set its date range explicitly before matching.", source)
            resolution = resolve_name(raw_name, roster, resident_aliases)
            if resolution["canonical"] in target_residents:
                resident_problems[resolution["canonical"]].add("invalid_team_dates")
            continue
        row_dates = _dates(row_start, row_end)
        all_team_dates.update(row_dates)
        relevant = row_dates & period
        if not relevant:
            continue
        recognized_teams = team_lookup.get(_key(record.get("team")), set())
        resolution = resolve_name(raw_name, roster, resident_aliases)
        name = resolution["canonical"]
        if name is None:
            candidates = resolution["candidates"]
            suggestion = " Possible roster names: " + ", ".join(candidates) + "." if candidates else ""
            issue("warning", "resident_name_needs_resolution", _text(raw_name), f"The team name was not matched automatically.{suggestion} Confirm an alias in Utilities.", source)
            for candidate in candidates:
                if candidate in target_residents:
                    resident_problems[candidate].add("resident_name_needs_resolution")
            if len(recognized_teams) == 1:
                unresolved_team = next(iter(recognized_teams))
                for day in relevant:
                    unresolved_team_members[(day, unresolved_team)].append({"name": _text(raw_name), "source": source})
            continue
        if len(recognized_teams) != 1:
            issue("warning", "unrecognized_team", name, f"Team label '{_text(record.get('team'))}' does not identify exactly one configured team.", source)
            if name in target_residents:
                resident_problems[name].add("unrecognized_team")
            continue
        team = next(iter(recognized_teams))
        outside = relevant - ward_dates[name]
        if outside:
            issue("warning", "team_outside_rotation", name, f"The team file assigns {len(outside)} day(s) outside the resident's recognized Ward A dates in this period. Those days were excluded: {_summary(outside)}.", source)
        for day in relevant & ward_dates[name]:
            dated_team_records[name][day].append((team, source))
        had_team_notes = had_team_notes or bool(_text(record.get("notes")))
    if had_team_notes:
        issue("info", "notes_not_date_exclusions", "", "Team notes are retained for review. Weekend, clinic, and absence notes are not applied as date exclusions. Matches describe scheduled overlap.", "Ward A team assignments")

    valid_teams = defaultdict(dict)
    conflicting_team_dates = defaultdict(set)
    for name in target_residents:
        for day, assignments in dated_team_records[name].items():
            teams = {team for team, source in assignments}
            if len(teams) > 1:
                conflicting_team_dates[name].add(day)
            else:
                valid_teams[name][day] = {"team": next(iter(teams)), "sources": sorted({source for team, source in assignments})}
        if conflicting_team_dates[name]:
            resident_problems[name].add("conflicting_team_dates")
            issue("warning", "conflicting_team_dates", name, f"Conflicting team assignments were excluded on {len(conflicting_team_dates[name])} day(s): {_summary(conflicting_team_dates[name])}.", "Ward A team assignments")

    # Freeze resident/team prerequisites before any faculty-only diagnostics.
    peer_problems = {name: set(resident_problems[name]) for name in target_residents}
    peer_global_errors = peer_unscoped_source_error or any(
        item["severity"] == "error" and not item["person"]
        and item["code"] in {"missing_resident_name", "invalid_rotation_dates", "invalid_team_dates"}
        for item in issues
    )
    unresolved_peer_dates = defaultdict(set)
    if peers_enabled:
        for name in sorted(target_residents, key=str.casefold):
            unresolved_names = set()
            unresolved_sources = set()
            for day, assignment in valid_teams[name].items():
                for teammate in unresolved_team_members.get((day, assignment["team"]), []):
                    unresolved_peer_dates[name].add(day)
                    unresolved_names.add(teammate["name"])
                    unresolved_sources.add(teammate["source"])
            if unresolved_peer_dates[name]:
                issue("warning", "peer_teammate_name_needs_resolution", name,
                      f"A same-team resident name needs confirmation on {len(unresolved_peer_dates[name])} scheduled day(s): {', '.join(sorted(unresolved_names))}. Known peer matches are shown, but this resident's peer list may be incomplete. Confirm the name mapping in Utilities.",
                      " | ".join(sorted(unresolved_sources)))

    fixed_assignments = [entry for entry in rotation.get("fixed_assignments", []) if entry.get("enabled", True)] if faculty_directions else []
    faculty_roster_by_key = {}
    for record in qgenda_records:
        attending = _text(record.get("attending"))
        if _complete_name(attending):
            faculty_roster_by_key.setdefault(_name_key(attending), attending)
    for entry in fixed_assignments:
        attending = _text(entry.get("attending"))
        if attending:
            faculty_roster_by_key.setdefault(_name_key(attending), attending)
    for target in faculty_aliases.values():
        if _text(target):
            faculty_roster_by_key.setdefault(_name_key(target), _text(target))
    faculty_roster = list(faculty_roster_by_key.values())
    resolved_fixed_assignments = []
    for rule in fixed_assignments:
        rule_team = _text(rule.get("team"))
        raw_attending = _text(rule.get("attending"))
        if rule_team not in team_aliases:
            issue("warning", "unknown_fixed_team", "", f"Fixed assignment for '{raw_attending}' refers to unknown team '{rule_team}'.", "Utilities / Ward A")
            continue
        resolution = resolve_name(raw_attending, faculty_roster, faculty_aliases)
        attending = resolution["canonical"]
        if not attending or not _complete_name(attending):
            candidates = resolution["candidates"]
            suggestion = " Possible full names: " + ", ".join(candidates) + "." if candidates else ""
            issue("warning", "fixed_faculty_name_needs_resolution", raw_attending, f"A fixed {rule_team} Team assignment has no resolved complete attending name.{suggestion} Confirm the full name or an alias in Utilities. No fixed assignment was created from this rule.", "Utilities / Ward A / fixed assignments")
            for resident in target_residents:
                if any(entry["team"] == rule_team for entry in valid_teams[resident].values()):
                    resident_problems[resident].add("fixed_faculty_name_needs_resolution")
            continue
        resolved_fixed_assignments.append({
            **rule,
            "attending": attending,
            "team": rule_team,
            "directions": [value for value in rule.get("directions", faculty_directions) if value in faculty_directions],
        })
    tasks = rotation.get("tasks", {"Blue": ["Rounder 1"], "White": ["Rounder 2"]})
    ignored_tasks = rotation.get("ignored_tasks", ["Rounder 3"])
    scheduled_faculty = defaultdict(list)
    unresolved_faculty = defaultdict(set)
    all_mapped_dates = set()
    unmapped_tasks = defaultdict(set)
    unrelated_tasks = set()
    for record in qgenda_records:
        task = _text(record.get("task"))
        source = _source(record)
        day = _date(record.get("date"))
        mapped_teams = {team for team, labels in tasks.items() if any(_task_matches(task, label) for label in labels or [])}
        if not mapped_teams:
            if any(_task_matches(task, label) for label in ignored_tasks):
                continue
            if "rounder" in _key(task):
                unmapped_tasks[task].add(source)
            elif task:
                unrelated_tasks.add(task)
            continue
        if len(mapped_teams) != 1:
            issue("error", "ambiguous_task_mapping", "", f"QGenda task '{task}' maps to more than one team. Correct the task labels in Utilities.", source)
            continue
        if day is None:
            issue("error", "invalid_qgenda_date", "", f"QGenda task '{task}' has no usable date.", source)
            continue
        all_mapped_dates.add(day)
        if day not in period:
            continue
        team = next(iter(mapped_teams))
        resolution = resolve_name(record.get("attending", ""), faculty_roster, faculty_aliases)
        attending = resolution["canonical"]
        if attending is None:
            unresolved_faculty[(day, team)].add(_text(record.get("attending")) or "Missing name")
            candidates = resolution["candidates"]
            suggestion = " Possible full names: " + ", ".join(candidates) + "." if candidates else ""
            issue("warning", "faculty_name_needs_resolution", _text(record.get("attending")), f"The attending name for '{task}' was not assigned automatically.{suggestion} Confirm a full name alias in Utilities.", source)
            continue
        scheduled_faculty[(day, team)].append({"attending": attending, "source": source, "task": task})
    for task, sources in sorted(unmapped_tasks.items()):
        issue("warning", "unmapped_rounder_task", "", f"QGenda task '{task}' is not mapped or explicitly ignored. Review its team mapping in Utilities.", " | ".join(sorted(sources)))
    if unrelated_tasks:
        issue("info", "other_tasks_ignored", "", f"Ignored {len(unrelated_tasks)} other QGenda task label(s) outside the configured Ward A rounders.", "QGenda schedule")

    ambiguous_qgenda = set()
    for (day, team), assignments in scheduled_faculty.items():
        names = sorted({assignment["attending"] for assignment in assignments}, key=str.casefold)
        if len(names) > 1:
            ambiguous_qgenda.add((day, team))
            sources = " | ".join(sorted({assignment["source"] for assignment in assignments}))
            issue("warning", "multiple_attendings_same_team_date", "", f"{team} has more than one attending on {day.isoformat()}: {', '.join(names)}. Review whether this is intended split coverage or conflicting source data.", sources)

    all_ward_dates = set().union(*(ward_dates[name] for name in target_residents))
    global_mismatch = bool(faculty_directions) and not bool(all_ward_dates & all_team_dates & all_mapped_dates)
    if global_mismatch:
        issue("error", "source_period_mismatch", "", "The recognized Ward A rotation dates, team dates, and mapped QGenda assignment dates do not share a date in this period. Upload sources for the same period. Fixed policy rows, if shown, still need review.", "All uploaded schedules")
    global_errors = unscoped_source_error or any(item["severity"] == "error" and not item["person"] for item in issues)

    evidence_index = {}
    coverage = []
    coverage_by_resident = {}
    faculty_pair_status = {}
    for name in sorted(target_residents, key=str.casefold):
        expected = ward_dates[name]
        team_days = set(valid_teams[name])
        missing_team = expected - team_days - conflicting_team_dates[name]
        missing_qgenda = set()
        unknown_faculty = set()
        conflicting_qgenda = set()
        covered_qgenda = set()
        if missing_team:
            issue("warning", "missing_team_dates", name, f"No usable team assignment covers {len(missing_team)} Ward A day(s): {_summary(missing_team)}. No team was inferred.", "Ward A team assignments")
        for day, team_record in valid_teams[name].items():
            team = team_record["team"]
            faculty = scheduled_faculty.get((day, team), [])
            if faculty_directions and not faculty:
                missing_qgenda.add(day)
            if unresolved_faculty.get((day, team)):
                unknown_faculty.add(day)
            if (day, team) in ambiguous_qgenda:
                conflicting_qgenda.add(day)
            if faculty and not unresolved_faculty.get((day, team)) and (day, team) not in ambiguous_qgenda:
                covered_qgenda.add(day)
            for assignment in faculty:
                key = (name, assignment["attending"], team, day)
                refs = set(resident_sources[name][day]) | set(team_record["sources"]) | {assignment["source"]}
                if key not in evidence_index:
                    evidence_index[key] = {
                        "rotation": "Ward A", "resident": name, "attending": assignment["attending"],
                        "team": team, "date": day.isoformat(), "reason": "Scheduled overlap",
                        "resident_source": " | ".join(sorted(resident_sources[name][day])),
                        "team_source": " | ".join(team_record["sources"]),
                        "qgenda_source": assignment["source"], "qgenda_task": assignment["task"],
                        "source_refs": sorted(refs), "qualifies_for_match": False,
                    }
                else:
                    entry = evidence_index[key]
                    entry["source_refs"] = sorted(set(entry["source_refs"]) | refs)
                    entry["qgenda_source"] = " | ".join(sorted(set(entry["qgenda_source"].split(" | ")) | {assignment["source"]}))
        if missing_qgenda:
            issue("warning", "missing_qgenda_dates", name, f"No resolved attending for the resident's mapped team covers {len(missing_qgenda)} scheduled day(s): {_summary(missing_qgenda)}. A calendar header alone does not establish attending coverage.", "QGenda schedule")
        if unknown_faculty:
            resident_problems[name].add("faculty_name_needs_resolution")
        if conflicting_qgenda:
            sources = {
                assignment["source"]
                for day in conflicting_qgenda
                for assignment in scheduled_faculty[(day, valid_teams[name][day]["team"])]
            }
            issue("warning", "conflicting_qgenda_dates", name, f"More than one attending covers this resident's mapped team on {len(conflicting_qgenda)} day(s): {_summary(conflicting_qgenda)}. Confirm whether those source rows describe intended split coverage.", " | ".join(sorted(sources)))
        # A missing QGenda duty makes the assignment list incomplete, but does
        # not invalidate a pair supported by known overlapping dates.
        faculty_pair_needs_review = bool(missing_team or unknown_faculty or conflicting_qgenda or conflicting_team_dates[name] or resident_problems[name] or global_mismatch or global_errors or not expected)
        faculty_incomplete = faculty_pair_needs_review or bool(missing_qgenda)
        faculty_pair_status[name] = "Needs review" if faculty_pair_needs_review else "Suggested"
        peer_incomplete = bool(missing_team or conflicting_team_dates[name] or peer_problems[name] or peer_global_errors or unresolved_peer_dates[name] or not expected)
        incomplete = (bool(faculty_directions) and faculty_incomplete) or (peers_enabled and peer_incomplete)
        row = {
            "resident": name, "rotation": "Ward A", "block": block_label or ", ".join(sorted(blocks[name])),
            "first_date": min(expected).isoformat() if expected else "",
            "last_date": max(expected).isoformat() if expected else "",
            "teams": ", ".join(sorted({entry["team"] for entry in valid_teams[name].values()})),
            "rotation_days": len(expected), "team_days": len(team_days), "qgenda_days": len(covered_qgenda),
            "missing_team_dates": _iso_dates(missing_team),
            "conflicting_team_dates": _iso_dates(conflicting_team_dates[name]),
            "missing_qgenda_dates": _iso_dates(missing_qgenda),
            "unresolved_faculty_dates": _iso_dates(unknown_faculty),
            "conflicting_qgenda_dates": _iso_dates(conflicting_qgenda),
            "excluded_rotation_dates": _iso_dates(excluded_rotation_dates[name]),
            "unresolved_peer_dates": _iso_dates(unresolved_peer_dates[name]),
            "faculty_status": ("Needs review" if faculty_incomplete else "Suggested") if faculty_directions else "Not selected",
            "peer_status": ("Needs review" if peer_incomplete else "Suggested") if peers_enabled else "Not selected",
            "status": "Needs review" if incomplete else "Suggested",
        }
        coverage.append(row)
        coverage_by_resident[name] = row

    pairs = defaultdict(lambda: {"dates": set(), "teams": set(), "refs": set(), "fixed": defaultdict(set)})
    for (resident, attending, team, day), entry in evidence_index.items():
        pair = pairs[(resident, attending)]
        pair["dates"].add(day)
        pair["teams"].add(team)
        pair["refs"].update(entry["source_refs"])
    for rule in resolved_fixed_assignments:
        rule_team = rule["team"]
        attending = rule["attending"]
        rule_directions = rule["directions"]
        for resident in target_residents:
            if any(entry["team"] == rule_team for entry in valid_teams[resident].values()):
                pair = pairs[(resident, attending)]
                pair["teams"].add(rule_team)
                pair["refs"].add("Utilities / Ward A / fixed assignments")
                for day, entry in valid_teams[resident].items():
                    if entry["team"] == rule_team:
                        pair["refs"].update(entry["sources"])
                        pair["refs"].update(resident_sources[resident][day])
                for direction in rule_directions:
                    pair["fixed"][direction].add(f"{rule_team} Team policy")
    matches = []
    for (resident, attending), pair in sorted(pairs.items(), key=lambda item: (item[0][0].casefold(), item[0][1].casefold())):
        dates = pair["dates"]
        scheduled_qualifies = len(dates) >= minimum_days
        if dates and not scheduled_qualifies:
            issue("info", "below_minimum_overlap", resident, f"{attending} has {len(dates)} shared scheduled day(s), below the configured minimum of {minimum_days}. A separate fixed policy may still apply.", "Matching rules")
        qualifying_directions = [direction for direction in faculty_directions if scheduled_qualifies or pair["fixed"].get(direction)]
        for (ev_resident, ev_attending, team, day), entry in evidence_index.items():
            if ev_resident == resident and ev_attending == attending:
                entry["qualifies_for_match"] = bool(qualifying_directions)
        for direction in qualifying_directions:
            reasons = []
            if scheduled_qualifies:
                reasons.append("Scheduled overlap")
            reasons.extend(sorted(pair["fixed"].get(direction, set())))
            match_key = "|".join([direction, _name_key(resident), _name_key(attending), block_label or f"{start.isoformat()}_{end.isoformat()}", "Ward A"])
            evaluator, evaluatee = (resident, attending) if direction == RESIDENT_TO_FACULTY else (attending, resident)
            matches.append({
                "match_id": hashlib.sha256(match_key.encode("utf-8")).hexdigest()[:20],
                "rotation": "Ward A", "team": ", ".join(sorted(pair["teams"])),
                "resident": resident, "attending": attending, "evaluation_direction": direction,
                "evaluator": evaluator, "evaluatee": evaluatee,
                "shared_days": len(dates) if dates else None,
                "first_overlap": min(dates).isoformat() if dates else "",
                "last_overlap": max(dates).isoformat() if dates else "",
                "reason": " and ".join(reasons), "status": faculty_pair_status[resident],
                "dates": _iso_dates(dates), "source_refs": sorted(pair["refs"]),
            })
    peer_evidence = []
    if peers_enabled:
        for first, second in combinations(sorted(target_residents, key=str.casefold), 2):
            common_days = set(valid_teams[first]) & set(valid_teams[second])
            shared_dates = {day for day in common_days if valid_teams[first][day]["team"] == valid_teams[second][day]["team"]}
            if not shared_dates:
                continue
            qualifies = len(shared_dates) >= peer_minimum_days
            teams = {valid_teams[first][day]["team"] for day in shared_dates}
            refs = set()
            for evaluator, evaluatee in ((first, second), (second, first)):
                for day in sorted(shared_dates):
                    evaluator_team = valid_teams[evaluator][day]
                    evaluatee_team = valid_teams[evaluatee][day]
                    day_refs = set(resident_sources[evaluator][day]) | set(resident_sources[evaluatee][day]) | set(evaluator_team["sources"]) | set(evaluatee_team["sources"])
                    refs.update(day_refs)
                    peer_evidence.append({
                        "rotation": "Ward A", "evaluator": evaluator, "evaluatee": evaluatee,
                        "team": evaluator_team["team"], "date": day.isoformat(),
                        "reason": "Same-team scheduled overlap",
                        "evaluator_rotation_source": " | ".join(sorted(resident_sources[evaluator][day])),
                        "evaluatee_rotation_source": " | ".join(sorted(resident_sources[evaluatee][day])),
                        "evaluator_team_source": " | ".join(evaluator_team["sources"]),
                        "evaluatee_team_source": " | ".join(evaluatee_team["sources"]),
                        "source_refs": sorted(day_refs), "qualifies_for_match": qualifies,
                    })
                if qualifies:
                    match_key = "|".join([RESIDENT_TO_RESIDENT, _name_key(evaluator), _name_key(evaluatee), block_label or f"{start.isoformat()}_{end.isoformat()}", "Ward A"])
                    status = "Suggested" if all(coverage_by_resident[name]["peer_status"] == "Suggested" for name in (first, second)) else "Needs review"
                    matches.append({
                        "match_id": hashlib.sha256(match_key.encode("utf-8")).hexdigest()[:20],
                        "rotation": "Ward A", "team": ", ".join(sorted(teams)),
                        "resident": evaluator, "peer_resident": evaluatee, "attending": "",
                        "evaluation_direction": RESIDENT_TO_RESIDENT, "evaluator": evaluator, "evaluatee": evaluatee,
                        "shared_days": len(shared_dates), "first_overlap": min(shared_dates).isoformat(),
                        "last_overlap": max(shared_dates).isoformat(), "reason": "Same-team scheduled overlap",
                        "status": status, "dates": _iso_dates(shared_dates), "source_refs": sorted(refs),
                    })
            if not qualifies:
                issue("info", "below_minimum_peer_overlap", first,
                      f"{second} has {len(shared_dates)} same-team shared scheduled day(s), below the peer minimum of {peer_minimum_days}.", "Matching rules")
    evidence = [entry for key, entry in sorted(evidence_index.items(), key=lambda item: (item[0][0].casefold(), item[0][1].casefold(), item[0][3], item[0][2]))]
    if not matches:
        issue("warning", "no_matches", "", "No evaluation pairs meet the current rules. Review the source dates, team assignments, name aliases, and minimum overlap.", "Matching results")
    return result(matches, evidence, coverage, peer_evidence)
