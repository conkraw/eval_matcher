"""Match Peds EM evaluations from actual overlapping scheduled shift times.

Resident shifts belong to the block containing their start date. Faculty
coverage may begin on an adjacent date, including the morning after the last
day of the block. Missing coverage never supplies an inferred attending.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import datetime, time, timedelta, timezone
import hashlib
from itertools import combinations
from zoneinfo import ZoneInfo

from config import DEFAULT_PEDS_EM, upgrade_settings
from matching import (
    FACULTY_DIRECTIONS, RESIDENT_TO_FACULTY, FACULTY_TO_RESIDENT,
    _coerce_issue, _complete_name, _date, _dates, _key, _name_key,
    _source, _text, resolve_name,
)
from peds_em_parsers import _clock_parts, _roles


LOCAL = ZoneInfo("America/New_York")
UTC = timezone.utc
NAME_REVIEW_CODES = {
    "em_missing_resident_name", "em_conflicting_resident_names",
    "em_resident_name_needs_resolution", "em_invalid_resident_override",
}


def _number(value):
    value = round(float(value), 6)
    return int(value) if value.is_integer() else value


def _utc(value):
    """Interpret an unzoned schedule time in the hospital's local timezone."""
    stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is not None:
        return stamp.astimezone(UTC)
    local = stamp.replace(tzinfo=LOCAL, fold=0)
    converted = local.astimezone(UTC)
    if converted.astimezone(LOCAL).replace(tzinfo=None) != stamp:
        raise ValueError("The local time does not exist during the daylight-saving change.")
    alternate = stamp.replace(tzinfo=LOCAL, fold=1)
    if alternate.utcoffset() != local.utcoffset():
        raise ValueError("The local time occurs twice during the daylight-saving change. Include its UTC offset.")
    return converted


def _local(value):
    return value.astimezone(LOCAL).isoformat(timespec="minutes")


def _merge(intervals):
    merged = []
    for start, end in sorted(set(intervals)):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _minutes(intervals):
    return _number(sum((end - start).total_seconds() / 60 for start, end in _merge(intervals)))


def _subtract(start, end, covered):
    remaining = []
    cursor = start
    for lower, upper in _merge(covered):
        if upper <= cursor or lower >= end:
            continue
        if lower > cursor:
            remaining.append((cursor, min(lower, end)))
        cursor = max(cursor, upper)
        if cursor >= end:
            break
    if cursor < end:
        remaining.append((cursor, end))
    return remaining


def _refs(record):
    refs = record.get("source_refs") or []
    if isinstance(refs, str):
        refs = [refs]
    return set(filter(None, [_source(record), *map(str, refs)]))


def _digest(*values):
    return hashlib.sha256("|".join(map(str, values)).encode()).hexdigest()[:24]


def _duty_key(task):
    parts = _clock_parts(task)
    return (_key(parts[0]), *parts[1:]) if parts else (_key(task),)


def _public(row):
    return {key: value for key, value in row.items() if not key.startswith("_")}


def match_peds_em(resident_data, shift_data, settings, period_start, period_end, block_label=""):
    """Return supported evaluation pairs and separately report source gaps."""
    result = {
        "matches": [], "evidence": [], "peer_evidence": [], "issues": [], "coverage": [],
        "resident_shifts": [], "faculty_shifts": [], "unresolved_resident_shifts": [],
        "unresolved_faculty_shifts": [], "excluded_pairs": [], "stats": {},
    }
    seen_issues = set()
    external = set()
    successful_overrides = set()
    settings = upgrade_settings(settings or {})
    rule = {**deepcopy(DEFAULT_PEDS_EM), **settings.get("rotations", {}).get("Peds EM", {})}
    aliases = settings.get("name_aliases", {})
    resident_aliases = aliases.get("residents", {})
    faculty_aliases = aliases.get("faculty", {})

    def issue(severity, code, person, message, source="", **extra):
        item = {"severity": severity, "code": code, "person": person or "", "message": message, "source": source or "", **extra}
        identity = tuple(str(item.get(key, "")) for key in ("severity", "code", "person", "message", "source", "shift_key"))
        if identity not in seen_issues:
            result["issues"].append(item)
            seen_issues.add(identity)

    def finish():
        matches = result["matches"]
        result["stats"] = {
            "resident_count": len(result["coverage"]), "match_count": len(matches),
            "suggested_count": sum(row["status"] == "Suggested" for row in matches),
            "needs_review_count": sum(row["status"] == "Needs review" for row in matches),
            "resident_to_faculty_count": sum(row["evaluation_direction"] == RESIDENT_TO_FACULTY for row in matches),
            "faculty_to_resident_count": sum(row["evaluation_direction"] == FACULTY_TO_RESIDENT for row in matches),
            "resident_to_resident_count": 0,
            "unique_pairs": len({(row["resident"], row["attending"]) for row in matches}),
            "resident_shift_count": len(result["resident_shifts"]),
            "faculty_shift_count": len(result["faculty_shifts"]),
            "unresolved_resident_shift_count": len(result["unresolved_resident_shifts"]),
            "unresolved_faculty_shift_count": len(result["unresolved_faculty_shifts"]),
            "external_resident_shift_count": len(external),
            "excluded_pair_count": len(result["excluded_pairs"]),
            "residents_needing_review": sum(row["status"] == "Needs review" for row in result["coverage"]),
            "error_count": sum(row["severity"] == "error" for row in result["issues"]),
            "warning_count": sum(row["severity"] == "warning" for row in result["issues"]),
            "all_required_coverage_known": bool(result["coverage"])
                and all(row["status"] == "Suggested" for row in result["coverage"])
                and not result["unresolved_resident_shifts"]
                and not result["unresolved_faculty_shifts"]
                and not any(row["severity"] == "error" for row in result["issues"]),
        }
        return result

    start_day, end_day = _date(period_start), _date(period_end)
    if start_day is None or end_day is None or end_day < start_day:
        issue("error", "em_invalid_period", "", "Select valid start and end dates for Peds EM.")
        return finish()
    if not rule.get("enabled", True):
        issue("info", "em_disabled", "", "Peds EM matching is disabled in Utilities.")
        return finish()
    try:
        minimum = rule.get("min_shared_shifts", 2)
        minimum_minutes = rule.get("min_overlap_minutes", 1)
        if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
            raise ValueError
        if isinstance(minimum_minutes, bool) or not isinstance(minimum_minutes, (int, float)) or not 0 < minimum_minutes <= 1440:
            raise ValueError
    except (TypeError, ValueError):
        issue("error", "em_invalid_threshold", "", "Set a positive whole number of shared shifts and positive overlap minutes in Utilities.")
        return finish()
    directions = list(dict.fromkeys(value for value in rule.get("directions", FACULTY_DIRECTIONS) if value in FACULTY_DIRECTIONS))
    if not directions:
        issue("error", "em_missing_directions", "", "Select at least one Peds EM evaluation direction in Utilities.")
        return finish()
    rotation_labels = {_key(value) for value in rule.get("rotation_aliases", [])}
    if not rotation_labels:
        issue("error", "em_missing_rotation_labels", "", "Add the Peds EM rotation names used in the annual schedule.")
        return finish()
    roster = {}
    for name in (resident_data or {}).get("meta", {}).get("roster", []):
        if _text(name):
            roster.setdefault(_name_key(name), _text(name))
    for row in (resident_data or {}).get("records", []):
        if _text(row.get("resident")):
            roster.setdefault(_name_key(row["resident"]), _text(row["resident"]))
    if not roster:
        issue("error", "em_missing_roster", "", "Upload the annual resident schedule to identify the program's Peds EM residents.")
        return finish()

    period = _dates(start_day, end_day)
    expected = defaultdict(set)
    other_dates = defaultdict(set)
    rotation_refs = defaultdict(lambda: defaultdict(set))
    targets = set()
    known_em_residents = set()
    roster_problems = set()
    global_roster_problem = False
    for row in (resident_data or {}).get("records", []):
        name = roster.get(_name_key(row.get("resident")))
        is_em = _key(row.get("rotation")) in rotation_labels
        if not name:
            if is_em:
                global_roster_problem = True
                issue("error", "em_missing_roster_name", "", "A Peds EM rotation row has no resident name.", _source(row))
            continue
        if is_em:
            known_em_residents.add(name)
        lower, upper = _date(row.get("start_date") or row.get("block_start")), _date(row.get("end_date") or row.get("block_end"))
        if lower is None or upper is None or upper < lower:
            if is_em:
                targets.add(name)
                roster_problems.add(name)
                issue("error", "em_invalid_rotation_dates", name, "The Peds EM rotation row needs valid dates. No whole-block assignment was inferred.", _source(row))
            continue
        dates = _dates(lower, upper) & period
        if is_em and dates:
            targets.add(name)
            expected[name].update(dates)
            for day in dates:
                rotation_refs[name][day].update(_refs(row))
            if not _complete_name(name):
                roster_problems.add(name)
                issue("warning", "em_incomplete_roster_name", name, "Confirm a complete resident name in the annual schedule.", _source(row))
        elif _text(row.get("rotation")):
            other_dates[name].update(dates)
    for original in (resident_data or {}).get("issues", []):
        item = _coerce_issue(original, "Annual resident schedule")
        issue(**item)
        if item["severity"] == "error":
            resolved = resolve_name(item["person"], roster.values(), resident_aliases)
            candidates = set(resolved["candidates"])
            if resolved["canonical"]:
                candidates.add(resolved["canonical"])
            if not item["person"]:
                global_roster_problem = True
            roster_problems.update(candidates & targets)
    for name in targets:
        conflict = expected[name] & other_dates[name]
        if conflict:
            expected[name] -= conflict
            issue("warning", "em_conflicting_rotation_dates", name,
                  "Peds EM overlaps another explicitly dated rotation. Shifts starting on these dates were excluded: " + ", ".join(day.isoformat() for day in sorted(conflict)) + ".",
                  "Annual resident schedule")
    if not targets:
        issue("error", "em_no_residents_in_period", "", "No recognized Peds EM rotation dates occur in this period. Check the block and rotation names in Utilities.")
        return finish()

    overrides = rule.get("resident_shift_overrides", {})
    window_start = datetime.combine(start_day - timedelta(days=1), time.min, LOCAL).astimezone(UTC)
    window_end = datetime.combine(end_day + timedelta(days=2), time.min, LOCAL).astimezone(UTC)
    grouped = defaultdict(list)
    for original in (shift_data or {}).get("records", []):
        role = original.get("role")
        if role not in {"resident", "faculty"}:
            continue
        row = deepcopy(original)
        recognized, _ = _roles(row.get("task", ""), {"resident": rule["resident_tasks"], "faculty": rule["faculty_tasks"]})
        if recognized != {role}:
            continue
        day = _date(row.get("date"))
        if role == "resident" and day is not None and day not in period:
            continue
        key = _text(row.get("shift_key")) or _digest(role, row.get("date"), _key(row.get("task")), _name_key(row.get("staff_raw") or row.get("person_raw")))
        row["shift_key"] = key
        try:
            lower, upper = _utc(row.get("start_datetime")), _utc(row.get("end_datetime"))
            if upper <= lower or (upper - lower).total_seconds() > 24 * 3600:
                raise ValueError("The shift must last more than zero and no more than 24 hours.")
            if day is None or lower.astimezone(LOCAL).date() != day:
                raise ValueError("The shift date does not agree with its local start time.")
        except (TypeError, ValueError) as exc:
            issue("error", "em_invalid_shift_interval", _text(row.get("person_raw")), f"This shift needs valid start and end times. {exc}", _source(row), shift_key=key)
            continue
        if role == "faculty" and (upper <= window_start or lower >= window_end):
            continue
        row.update(_start=lower, _end=upper, date=day.isoformat(), source_refs=sorted(_refs(row)))
        grouped[(role, key)].append(row)

    rows = []
    for (role, key), copies in grouped.items():
        row = deepcopy(copies[0])
        names = {_name_key(item.get("person_raw")): _text(item.get("person_raw")) for item in copies if _text(item.get("person_raw"))}
        intervals = {(item["_start"], item["_end"]) for item in copies}
        row["source_refs"] = sorted({ref for item in copies for ref in item["source_refs"]})
        row["review_codes"] = sorted({code for item in copies for code in item.get("review_codes", [])})
        row["notes"] = "\n".join(dict.fromkeys(_text(item.get("notes")) for item in copies if _text(item.get("notes"))))
        if len(intervals) > 1:
            issue("warning", "em_conflicting_shift_times", " / ".join(names.values()), "Copies of the same dated assignment have different shift times. Resolve the times before using this shift.", " | ".join(row["source_refs"]), shift_key=key, date=row["date"])
            if role == "resident" and (row.get("is_local_placeholder") or any(resolve_name(value, roster.values(), resident_aliases)["canonical"] for value in names.values())):
                row["needs_review"] = True
                row["review_codes"].append("em_conflicting_shift_times")
                result["unresolved_resident_shifts"].append(_public(row))
            continue
        if len(names) > 1:
            row["person_raw"] = ""
            row["needs_review"] = True
            code = "em_conflicting_resident_names" if role == "resident" else "em_conflicting_faculty_names"
            row["review_codes"].append(code)
            issue("warning", code, " / ".join(names.values()), "Copies of this dated assignment identify different people. Confirm the person for this exact shift.", " | ".join(row["source_refs"]), shift_key=key, date=row["date"])
        elif names:
            row["person_raw"] = next(iter(names.values()))
            # A complete copy may supply a name omitted by another copy.
            if all(not item.get("needs_review") or set(item.get("review_codes", [])) <= NAME_REVIEW_CODES for item in copies):
                row["needs_review"] = any(item.get("needs_review") for item in copies if _text(item.get("person_raw")))
        rows.append(row)

    residents = []
    for row in (item for item in rows if item["role"] == "resident"):
        raw = _text(row.get("person_raw"))
        key = row["shift_key"]
        override = _text(overrides.get(key))
        candidate = override or raw
        resolution = resolve_name(candidate, roster.values(), resident_aliases)
        name = resolution["canonical"]
        if not name:
            local = bool(row.get("is_local_placeholder") or resolution["candidates"] or override)
            if local:
                entry = _public(row)
                entry.update(candidates=resolution["candidates"], status="Needs review")
                result["unresolved_resident_shifts"].append(entry)
                code = "em_invalid_resident_override" if override else "em_resident_name_needs_resolution" if raw else "em_missing_resident_name"
                message = "Choose the resident for this exact dated shift."
                if resolution["candidates"]:
                    message += " Possible roster names: " + ", ".join(resolution["candidates"]) + "."
                issue("warning", code, candidate or _text(row.get("staff_raw")), message, _source(row), shift_key=key, date=row["date"])
            else:
                external.add(key)
            continue
        day = _date(row["date"])
        if day not in expected[name]:
            severity = "warning" if name in known_em_residents else "info"
            issue(severity, "em_shift_outside_rotation", name, f"The shift starting {day.isoformat()} is outside this resident's recognized Peds EM dates. It was excluded.", _source(row), shift_key=key, date=row["date"])
            continue
        if override:
            successful_overrides.add(key)
            codes = set(row.get("review_codes", [])) - NAME_REVIEW_CODES
            row["needs_review"] = bool(codes)
            row["review_codes"] = sorted(codes)
            row["source_refs"] = sorted(set(row["source_refs"]) | {"Utilities / Peds EM / dated resident assignment"})
        row.update(resident=name, person=name, start_datetime=_local(row["_start"]), end_datetime=_local(row["_end"]))
        row["needs_review"] = bool(row.get("needs_review") or name in roster_problems or global_roster_problem)
        row["source_refs"] = sorted(set(row["source_refs"]) | rotation_refs[name][day])
        residents.append(row)
    if external:
        issue("info", "em_external_resident_shifts", "", f"Excluded {len(external)} Peds Res assignments for people or placeholders outside the program roster.", "Peds EM resident schedule")

    # Duplicate or overlapping resident role fragments describe one continuous
    # encounter. They cannot manufacture a second shared shift.
    episodes = []
    by_resident = defaultdict(list)
    for row in residents:
        by_resident[row["resident"]].append(row)
    for name, assignments in by_resident.items():
        current = None
        for row in sorted(assignments, key=lambda item: (item["_start"], item["_end"], item["shift_key"])):
            if current is None or row["_start"] > current["_end"]:
                if current is not None:
                    episodes.append(current)
                current = deepcopy(row)
                current["shift_keys"] = [row["shift_key"]]
                current["tasks"] = [row["task"]]
            else:
                if row["_start"] < current["_end"] and (row["_start"], row["_end"]) != (current["_start"], current["_end"]):
                    current["needs_review"] = True
                    issue("warning", "em_overlapping_resident_shifts", name, "Overlapping resident assignments were treated as one encounter and need review.", _source(row), date=row["date"])
                current["_end"] = max(current["_end"], row["_end"])
                current["needs_review"] = bool(current.get("needs_review") or row.get("needs_review"))
                current["shift_keys"] = sorted(set(current["shift_keys"]) | {row["shift_key"]})
                current["tasks"] = sorted(set(current["tasks"]) | {row["task"]})
                current["source_refs"] = sorted(set(current["source_refs"]) | set(row["source_refs"]))
        if current is not None:
            episodes.append(current)
    for row in episodes:
        row["resident_shift_id"] = _digest(_name_key(row["resident"]), row["_start"].isoformat(), row["_end"].isoformat())
        row["start_datetime"], row["end_datetime"] = _local(row["_start"]), _local(row["_end"])
        row["task"] = ", ".join(row["tasks"])
    result["resident_shifts"] = [_public(row) for row in sorted(episodes, key=lambda item: (item["_start"], item["resident"]))]

    faculty_roster = {}
    for row in rows:
        if row["role"] == "faculty" and _complete_name(row.get("person_raw")):
            faculty_roster.setdefault(_name_key(row["person_raw"]), _text(row["person_raw"]))
    for name in faculty_aliases.values():
        if _complete_name(name):
            faculty_roster.setdefault(_name_key(name), _text(name))
    faculty = []
    for row in (item for item in rows if item["role"] == "faculty"):
        resolution = resolve_name(row.get("person_raw"), faculty_roster.values(), faculty_aliases)
        row["attending"] = resolution["canonical"]
        row["_conflicts"] = []
        if not row["attending"]:
            result["unresolved_faculty_shifts"].append({**_public(row), "candidates": resolution["candidates"]})
            issue("warning", "em_faculty_name_needs_resolution", _text(row.get("person_raw") or row.get("staff_raw")), "Confirm the complete attending name for this Peds EM duty.", _source(row), shift_key=row["shift_key"], date=row["date"])
        else:
            row["person"] = row["attending"]
        faculty.append(row)
    task_days = defaultdict(list)
    for row in faculty:
        task_days[(_duty_key(row["task"]), row["date"])].append(row)
    for (_, day), duties in task_days.items():
        for first, second in combinations(duties, 2):
            first_name = _name_key(first.get("attending") or first.get("staff_raw"))
            second_name = _name_key(second.get("attending") or second.get("staff_raw"))
            if first_name == second_name and first.get("attending"):
                continue
            lower, upper = max(first["_start"], second["_start"]), min(first["_end"], second["_end"])
            if upper <= lower:
                continue
            first["_conflicts"].append((lower, upper))
            second["_conflicts"].append((lower, upper))
            names = sorted({first.get("attending") or first.get("staff_raw") or "Unknown attending", second.get("attending") or second.get("staff_raw") or "Unknown attending"})
            issue("warning", "em_conflicting_faculty_duty", ", ".join(names), f"More than one attending is assigned to the same duty on {day}: {first['task']}. The overlapping portion needs review.", " | ".join(sorted(set(first["source_refs"]) | set(second["source_refs"]))), date=day)
    result["faculty_shifts"] = [{**_public(row), "start_datetime": _local(row["_start"]), "end_datetime": _local(row["_end"]),
                                  "conflicting_intervals": [{"start": _local(a), "end": _local(b)} for a, b in _merge(row["_conflicts"])]}
                                 for row in faculty]

    pairs = defaultdict(lambda: {"all": defaultdict(list), "clean": defaultdict(list), "refs": set(), "evidence": []})
    clean_coverage = defaultdict(list)
    uncertain_coverage = defaultdict(bool)
    episode_lookup = {row["resident_shift_id"]: row for row in episodes}
    for resident in episodes:
        identifier = resident["resident_shift_id"]
        for duty in faculty:
            lower, upper = max(resident["_start"], duty["_start"]), min(resident["_end"], duty["_end"])
            if upper <= lower:
                continue
            if not duty.get("attending"):
                uncertain_coverage[identifier] = True
                continue
            if _name_key(resident["resident"]) == _name_key(duty["attending"]):
                issue("warning", "em_self_pair_excluded", resident["resident"], "A resident and attending resolved to the same name. No self-evaluation was created.", _source(duty))
                continue
            clean = [] if resident.get("needs_review") or duty.get("needs_review") else _subtract(lower, upper, duty["_conflicts"])
            if _minutes(clean) < _minutes([(lower, upper)]):
                uncertain_coverage[identifier] = True
            clean_coverage[identifier].extend(clean)
            pair = pairs[(resident["resident"], duty["attending"])]
            pair["all"][identifier].append((lower, upper))
            pair["clean"][identifier].extend(clean)
            refs = set(resident["source_refs"]) | set(duty["source_refs"])
            pair["refs"].update(refs)
            entry = {
                "rotation": "Peds EM", "resident": resident["resident"], "attending": duty["attending"], "team": "Peds EM",
                "date": resident["date"], "resident_shift_id": identifier, "shift_key": resident["shift_key"],
                "resident_task": resident["task"], "faculty_task": duty["task"],
                "resident_start": _local(resident["_start"]), "resident_end": _local(resident["_end"]),
                "faculty_start": _local(duty["_start"]), "faculty_end": _local(duty["_end"]),
                "overlap_start": _local(lower), "overlap_end": _local(upper),
                "overlap_minutes": _minutes([(lower, upper)]), "verified_overlap_minutes": _minutes(clean),
                "verified_intervals": [{"start": _local(a), "end": _local(b)} for a, b in clean],
                "needs_review": _minutes(clean) < _minutes([(lower, upper)]),
                "resident_source": " | ".join(resident["source_refs"]), "qgenda_source": " | ".join(duty["source_refs"]),
                "source_refs": sorted(refs), "qualifies_for_match": False, "counts_toward_match": False,
            }
            pair["evidence"].append(entry)
            result["evidence"].append(entry)

    period_key = block_label or f"{start_day.isoformat()}_{end_day.isoformat()}"
    for (resident, attending), pair in sorted(pairs.items()):
        possible = {key: _merge(intervals) for key, intervals in pair["all"].items() if _minutes(intervals) >= minimum_minutes}
        verified = {key: _merge(intervals) for key, intervals in pair["clean"].items() if _minutes(intervals) >= minimum_minutes}
        if len(possible) < minimum:
            result["excluded_pairs"].append({"resident": resident, "attending": attending, "shared_shifts": len(possible),
                                              "total_overlap_minutes": _minutes([value for intervals in possible.values() for value in intervals]),
                                              "reason": f"Fewer than {minimum} shared resident shifts with at least {minimum_minutes:g} overlap minute(s) each.",
                                              "source_refs": sorted(pair["refs"])})
            continue
        safe = len(verified) >= minimum
        counted = verified if safe else possible
        intervals = _merge([value for values in counted.values() for value in values])
        total_minutes = _minutes(intervals)
        dates = sorted({episode_lookup[key]["date"] for key in counted})
        for entry in pair["evidence"]:
            entry["qualifies_for_match"] = True
            entry["counts_toward_match"] = entry["resident_shift_id"] in counted and (not safe or entry["verified_overlap_minutes"] > 0)
        reason = f"Overlapping hours on {len(counted)} distinct resident shifts"
        for direction in directions:
            evaluator, evaluatee = (resident, attending) if direction == RESIDENT_TO_FACULTY else (attending, resident)
            result["matches"].append({
                "match_id": _digest("Peds EM", period_key, direction, _name_key(evaluator), _name_key(evaluatee)),
                "rotation": "Peds EM", "team": "Peds EM", "resident": resident, "attending": attending,
                "evaluator": evaluator, "evaluatee": evaluatee, "evaluation_direction": direction,
                "status": "Suggested" if safe else "Needs review", "reason": reason,
                "shared_shifts": len(counted), "verified_shared_shifts": len(verified), "shared_days": len(dates),
                "total_overlap_minutes": total_minutes, "total_overlap_hours": round(total_minutes / 60, 3),
                "first_overlap": _local(intervals[0][0]), "last_overlap": _local(intervals[-1][1]),
                "dates": dates, "source_refs": sorted(pair["refs"]), "resident_shift_ids": sorted(counted),
            })

    for name in sorted(targets, key=str.casefold):
        shifts = [row for row in episodes if row["resident"] == name]
        missing = []
        fully_covered = 0
        no_coverage = 0
        uncertain = False
        for row in shifts:
            identifier = row["resident_shift_id"]
            gaps = _subtract(row["_start"], row["_end"], clean_coverage[identifier])
            fully_covered += not gaps
            no_coverage += not bool(clean_coverage[identifier])
            uncertain = uncertain or uncertain_coverage[identifier] or row.get("needs_review", False)
            missing.extend({"shift_key": row["shift_key"], "date": row["date"], "start": _local(a), "end": _local(b), "minutes": _minutes([(a, b)])} for a, b in gaps)
        if missing:
            issue("warning", "em_missing_faculty_coverage", name,
                  f"No confirmed faculty coverage was found for {_number(sum(row['minutes'] for row in missing)):g} scheduled minute(s). Known qualifying pairs remain available.",
                  "Peds EM faculty schedule")
        if not shifts:
            issue("warning", "em_no_named_resident_shifts", name, "No named Peds EM shifts were found within this resident's rotation dates. Check the resident file and unresolved shift names.", "Peds EM resident schedule")
        incomplete = bool(missing or uncertain or not shifts or name in roster_problems or global_roster_problem)
        result["coverage"].append({
            "resident": name, "rotation": "Peds EM", "block": block_label, "shift_count": len(shifts),
            "covered_shift_count": fully_covered, "partially_covered_shift_count": len(shifts) - fully_covered - no_coverage,
            "no_faculty_shift_count": no_coverage, "uncovered_minutes": _number(sum(row["minutes"] for row in missing)),
            "uncovered_intervals": missing, "status": "Needs review" if incomplete else "Suggested",
            "faculty_status": "Needs review" if incomplete else "Suggested",
            "matched_faculty_count": len({row["attending"] for row in result["matches"] if row["resident"] == name}),
        })

    # Parser warnings for a name become resolved only by a valid correction for
    # that exact shift. Unrelated source warnings remain available for review.
    for original in (shift_data or {}).get("issues", []):
        item = _coerce_issue(original, "Peds EM schedules")
        key = original.get("shift_key", "") if isinstance(original, dict) else ""
        if key in successful_overrides and item["code"] in NAME_REVIEW_CODES:
            continue
        if key and item["code"] in NAME_REVIEW_CODES and any(
            row.get("shift_key") == key and row.get("code") in NAME_REVIEW_CODES for row in result["issues"]
        ):
            continue
        issue(**item, **({key: original[key] for key in ("shift_key", "date", "role") if key in original} if isinstance(original, dict) else {}))
    result["issues"] = [row for row in result["issues"] if not (
        row.get("shift_key") in successful_overrides and row["code"] in NAME_REVIEW_CODES
    )]
    if not result["matches"]:
        issue("warning", "em_no_matches", "", "No resident-attending pairs meet the current shift and overlap rules. Check names, dates, and thresholds.")
    return finish()
