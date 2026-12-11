"""Ward A night assignments, kept separate from the daytime matching rules."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import hashlib
from itertools import combinations
import re

from config import DEFAULT_NIGHT_CALL, upgrade_settings
from matching import (
    FACULTY_DIRECTIONS, FACULTY_TO_RESIDENT, RESIDENT_TO_FACULTY,
    RESIDENT_TO_RESIDENT, DIRECTIONS, match_ward_a, resolve_name,
    _coerce_issue, _complete_name, _date, _dates, _iso_dates, _key,
    _name_key, _source, _summary, _task_matches, _text,
)

SERVICES = {"Gen Peds": "Night Gen Peds", "Subspecialty": "Night Subspecialty", "Night ED Admit": "Night ED Admit"}


def _empty():
    return {"matches": [], "evidence": [], "peer_evidence": [], "issues": [], "coverage": [], "stats": {}}


def _service(record):
    value = _key(record.get("service") or record.get("team"))
    if value in {"gen peds", "general pediatrics", "night gen peds", "inpatient"}:
        return "Gen Peds"
    if value in {"subspecialty", "night subspecialty"}:
        return "Subspecialty"
    if value in {"night ed admit", "pm ed admit"}:
        return "Night ED Admit"
    return None


def _role(value):
    value = _key(value)
    if "intern" in value or value in {"r1", "pgy 1", "1"}:
        return "Intern"
    if "senior" in value or re.fullmatch(r"(?:r|pgy )?[2-9]", value):
        return "Senior"
    if "ed admit" in value:
        return "Senior"
    return ""


def _peer_group(service, mode):
    return "Night Team" if mode == "all_night_team" and service in {"Gen Peds", "Subspecialty"} else SERVICES[service]


def _crosscover_issue(item):
    return "cross_cover" in item.get("code", "") or "saturday" in item.get("source", "").casefold()


def _summarize(result):
    matches, coverage, issues = result["matches"], result["coverage"], result["issues"]
    peer_coverage = [row for row in coverage if row.get("peer_status") != "Not selected"]
    result["stats"] = {
        "resident_count": len({row["resident"] for row in coverage}),
        "match_count": len(matches),
        "suggested_count": sum(row["status"] == "Suggested" for row in matches),
        "needs_review_count": sum(row["status"] == "Needs review" for row in matches),
        "resident_to_faculty_count": sum(row["evaluation_direction"] == RESIDENT_TO_FACULTY for row in matches),
        "faculty_to_resident_count": sum(row["evaluation_direction"] == FACULTY_TO_RESIDENT for row in matches),
        "resident_to_resident_count": sum(row["evaluation_direction"] == RESIDENT_TO_RESIDENT for row in matches),
        "unique_pairs": len({(row["resident"], row["attending"]) for row in matches if row["evaluation_direction"] in FACULTY_DIRECTIONS}),
        "unique_peer_pairs": len({tuple(sorted((row["evaluator"], row["evaluatee"]))) for row in matches if row["evaluation_direction"] == RESIDENT_TO_RESIDENT}),
        "evidence_days": len(result["evidence"]),
        "peer_evidence_days": len(result["peer_evidence"]),
        "residents_needing_review": len({row["resident"] for row in coverage if row["status"] == "Needs review"}),
        "error_count": sum(row["severity"] == "error" for row in issues),
        "warning_count": sum(row["severity"] == "warning" for row in issues),
        "all_required_coverage_known": bool(coverage) and all(row["status"] == "Suggested" for row in coverage),
        "all_peer_coverage_known": bool(peer_coverage) and all(row.get("peer_status") == "Suggested" for row in peer_coverage),
        "night_resident_count": len({row["resident"] for row in coverage if row.get("shift") == "Night"}),
        "night_match_count": sum(bool(row.get("night_match")) for row in matches),
    }
    return result


def match_night_call(resident_data, team_data, qgenda_data, settings, period_start, period_end, block_label=""):
    """Match explicit night duties using the QGenda date on which the shift starts.

    Regular duties must also fall on a recognized night rotation. An explicit
    cross-cover date can occur during another rotation. Uncertain dates stay
    visible, but do not displace a regular assignment or become selected rows.
    """
    result = _empty()
    settings = upgrade_settings(settings or {})
    ward = settings.get("rotations", {}).get("Ward A", {})
    night = {**DEFAULT_NIGHT_CALL, **ward.get("night_call", {})}
    if not ward.get("enabled", True) or not night.get("enabled", True):
        return _summarize(result)
    directions = [x for x in ward.get("directions", DIRECTIONS) if x in DIRECTIONS]
    faculty_directions = [x for x in directions if x in FACULTY_DIRECTIONS]
    peers_enabled = RESIDENT_TO_RESIDENT in directions
    issue_keys = set()

    def issue(severity, code, person, message, source=""):
        row = {"severity": severity, "code": code, "person": person or "", "message": message, "source": source or ""}
        identity = tuple(row.values())
        if identity not in issue_keys:
            issue_keys.add(identity)
            result["issues"].append(row)

    start, end = _date(period_start), _date(period_end)
    if not start or not end or end < start:
        issue("error", "night_invalid_period", "", "Select a valid evaluation period for night call.")
        return _summarize(result)
    period = _dates(start, end)
    if not directions:
        return _summarize(result)
    try:
        minimum = night.get("min_overlap_days", 1)
        peer_minimum = night.get("peer_min_overlap_days", 1)
        if any(isinstance(x, bool) or not isinstance(x, int) or not 1 <= x <= 366 for x in (minimum, peer_minimum)):
            raise ValueError
    except (TypeError, ValueError):
        issue("error", "night_invalid_overlap", "", "Night minimum overlap must be a whole number from 1 to 366.", "Utilities / Night call")
        return _summarize(result)
    mode = night.get("peer_mode", "same_service")
    if mode not in {"same_service", "all_night_team"}:
        issue("error", "night_invalid_peer_mode", "", "Choose a supported night resident matching rule.", "Utilities / Night call")
        return _summarize(result)
    include_crosscover = night.get("include_saturday_cross_cover", False)
    aliases = {_key(x) for x in night.get("rotation_aliases", [])}
    labels = night.get("task_labels", [])
    if not aliases or not labels:
        issue("error", "night_missing_labels", "", "Add night rotation names and Night Call task labels in Utilities.", "Utilities / Night call")
        return _summarize(result)
    resident_aliases = settings.get("name_aliases", {}).get("residents", {})
    faculty_aliases = settings.get("name_aliases", {}).get("faculty", {})
    resident_records = (resident_data or {}).get("records", [])
    roster = {}
    for row in resident_records:
        if _text(row.get("resident")):
            roster.setdefault(_name_key(row["resident"]), _text(row["resident"]))
    roster_names = list(roster.values())
    night_dates, other_dates = defaultdict(set), defaultdict(set)
    rotation_sources = defaultdict(lambda: defaultdict(set))
    master_roles = defaultdict(set)
    problems = defaultdict(set)
    targets = set()
    for row in resident_records:
        name = roster.get(_name_key(row.get("resident")))
        if not name:
            continue
        role = _role(row.get("role", ""))
        if role:
            master_roles[name].add(role)
        is_night = _key(row.get("rotation")) in aliases
        first, last = _date(row.get("start_date") or row.get("block_start")), _date(row.get("end_date") or row.get("block_end"))
        if not first or not last or last < first:
            if is_night:
                targets.add(name)
                problems[name].add("invalid_rotation_dates")
                issue("error", "night_invalid_rotation_dates", name, "A night rotation has missing or invalid dates. No whole-block dates were inferred.", _source(row))
            continue
        days = _dates(first, last) & period
        if is_night:
            if days:
                targets.add(name)
            night_dates[name].update(days)
            for day in days:
                rotation_sources[name][day].add(_source(row))
        elif _text(row.get("rotation")):
            other_dates[name].update(days)
    excluded_rotation_dates = defaultdict(set)
    for name in targets:
        conflict = night_dates[name] & other_dates[name]
        if conflict:
            night_dates[name] -= conflict
            excluded_rotation_dates[name].update(conflict)
            problems[name].add("conflicting_rotation_dates")
            issue("warning", "night_conflicting_rotation_dates", name, f"The night rotation overlaps another dated rotation on {len(conflict)} day(s). Those dates were withheld: {_summary(conflict)}.", "Resident rotation schedule")

    records = [row for row in (team_data or {}).get("night_records", []) if include_crosscover or row.get("assignment_kind") != "saturday_cross_cover"]
    global_source_error = False
    for stream, source_name in (((resident_data or {}).get("issues", []), "Resident rotation schedule"), ((team_data or {}).get("night_issues", []), "Night team assignments")):
        for item in stream:
            row = _coerce_issue(item, source_name)
            if not include_crosscover and _crosscover_issue(row):
                continue
            if row["severity"] == "info":
                issue(**row)
                continue
            if row["person"]:
                resolution = resolve_name(row["person"], roster_names, resident_aliases)
                affected = {resolution["canonical"]} if resolution["canonical"] else set(resolution["candidates"])
                for name in affected:
                    if row["severity"] == "error":
                        problems[name].add(row["code"])
            elif row["severity"] == "error":
                global_source_error = True
            issue(**row)
    assignments = defaultdict(lambda: defaultdict(list))
    replacements = defaultdict(set)
    unresolved_members = defaultdict(list)
    uncertain_slots = defaultdict(set)
    crosscover_names = defaultdict(set)
    explicit_sources = defaultdict(lambda: defaultdict(set))
    for row in records:
        raw_name = row.get("resident_raw", row.get("resident", ""))
        source = _source(row)
        sources = sorted({_text(value) for value in row.get("source_refs", []) if _text(value)} | {source})
        first, last = _date(row.get("start_date")), _date(row.get("end_date"))
        is_crosscover = row.get("assignment_kind") == "saturday_cross_cover"
        if not first or not last or last < first or (is_crosscover and first != last):
            issue("error", "night_invalid_assignment_dates", _text(raw_name), "Night duties need explicit valid dates. A cross-cover duty needs one date.", source)
            resolution = resolve_name(raw_name, roster_names, resident_aliases)
            for name in ([resolution["canonical"]] if resolution["canonical"] else resolution["candidates"]):
                problems[name].add("invalid_assignment_dates")
            continue
        days = _dates(first, last) & period
        if not days:
            continue
        service = _service(row)
        if service is None:
            issue("warning", "night_unknown_service", _text(raw_name), "This night assignment needs Gen Peds, Subspecialty, or Night ED Admit as its service.", source)
            continue
        resolution = resolve_name(raw_name, roster_names, resident_aliases)
        name = resolution["canonical"]
        role = _role(row.get("role")) or (next(iter(master_roles[name])) if name and len(master_roles[name]) == 1 else "")
        if service == "Night ED Admit":
            role = role or "Senior"
        review = bool(row.get("needs_review")) or (is_crosscover and first.weekday() != 5)
        if is_crosscover:
            for day in days:
                if review:
                    uncertain_slots[(day, service)].add(source)
                elif role:
                    replacements[(day, service, role)].add(name or _text(raw_name))
        if not name:
            suggestion = " Possible roster names: " + ", ".join(resolution["candidates"]) + "." if resolution["candidates"] else ""
            issue("warning", "night_resident_name_needs_resolution", _text(raw_name), "The night resident name needs confirmation." + suggestion + " Save a name mapping in Utilities.", source)
            for candidate in resolution["candidates"]:
                if candidate in targets:
                    problems[candidate].add("resident_name_needs_resolution")
            for day in days:
                unresolved_members[(day, _peer_group(service, mode))].append({"name": _text(raw_name), "source": source})
            continue
        if not _complete_name(name):
            problems[name].add("incomplete_roster_name")
        if is_crosscover:
            targets.add(name)
            for day in days:
                explicit_sources[name][day].update(sources)
                crosscover_names[(day, service, role)].add(name)
        else:
            outside = days - night_dates[name]
            if outside:
                issue("warning", "night_assignment_outside_rotation", name, f"Excluded {len(outside)} regular night duty date(s) outside recognized night rotation dates: {_summary(outside)}.", source)
                problems[name].add("assignment_outside_rotation")
            days &= night_dates[name]
        if review:
            problems[name].add("cross_cover_date_needs_review")
            issue("warning", "night_cross_cover_date_needs_review", name, "The cross-cover date needs review. The literal date is retained and does not replace regular coverage.", source)
        for day in days:
            assignments[name][day].append({"service": service, "team": SERVICES[service], "role": role, "source": source,
                                           "sources": sources, "crosscover": is_crosscover, "needs_review": review})

    effective_expected = {name: set(night_dates[name]) for name in targets}
    for name in targets:
        effective_expected[name].update(explicit_sources[name])
    valid = defaultdict(dict)
    conflicting = defaultdict(set)
    uncertain_dates = defaultdict(set)
    unresolved_peer_dates = defaultdict(set)
    for name in sorted(targets, key=str.casefold):
        for day, entries in assignments[name].items():
            kept = []
            for entry in entries:
                slot = (day, entry["service"], entry["role"])
                if not entry["crosscover"] and replacements.get(slot):
                    continue
                if not entry["crosscover"] and not entry["role"] and any(key[:2] == slot[:2] for key in replacements):
                    uncertain_dates[name].add(day)
                if uncertain_slots.get((day, entry["service"])):
                    uncertain_dates[name].add(day)
                if entry["crosscover"] and len(crosscover_names.get(slot, set())) > 1:
                    uncertain_dates[name].add(day)
                kept.append(entry)
            if not kept:
                effective_expected[name].discard(day)
                continue
            services = {entry["service"] for entry in kept}
            if len(services) != 1:
                conflicting[name].add(day)
                continue
            service = next(iter(services))
            valid[name][day] = {"service": service, "team": SERVICES[service], "sources": sorted({source for entry in kept for source in entry["sources"]}),
                                "needs_review": any(entry["needs_review"] for entry in kept)}
            if valid[name][day]["needs_review"]:
                uncertain_dates[name].add(day)
            if unresolved_members.get((day, _peer_group(service, mode))):
                unresolved_peer_dates[name].add(day)
        if conflicting[name]:
            issue("warning", "night_conflicting_team_dates", name, f"Conflicting night services were withheld on {len(conflicting[name])} date(s): {_summary(conflicting[name])}.", "Night team assignments")
        if uncertain_dates[name]:
            issue("warning", "night_coverage_needs_review", name, f"Night coverage needs review on {len(uncertain_dates[name])} date(s): {_summary(uncertain_dates[name])}. Review the cross-cover date or replacement role before completing this list.", "Night team assignments")
        if unresolved_peer_dates[name] and peers_enabled:
            issue("warning", "night_peer_name_needs_resolution", name, f"A same-service night teammate is unresolved on {len(unresolved_peer_dates[name])} date(s). This peer list may be incomplete.", "Night team assignments")
    if not targets:
        # A day-only upload needs no night-specific warning.
        return _summarize(result)

    faculty_roster = {}
    qrecords = (qgenda_data or {}).get("records", []) if faculty_directions else []
    for row in qrecords:
        value = _text(row.get("attending"))
        if _complete_name(value):
            faculty_roster.setdefault(_name_key(value), value)
    for value in faculty_aliases.values():
        if _complete_name(value):
            faculty_roster.setdefault(_name_key(value), _text(value))
    duties = defaultdict(list)
    unknown_faculty = defaultdict(set)
    q_source_error = False
    if faculty_directions:
        for item in (qgenda_data or {}).get("issues", []):
            row = _coerce_issue(item, "QGenda schedule")
            issue(**row)
            q_source_error = q_source_error or row["severity"] == "error"
    for row in qrecords:
        if not any(_task_matches(row.get("task", ""), label) for label in labels):
            continue
        day = _date(row.get("date"))
        if day is None:
            q_source_error = True
            issue("error", "night_invalid_qgenda_date", "", "A Night Call assignment has no usable start date.", _source(row))
            continue
        if day not in period:
            continue
        resolution = resolve_name(row.get("attending"), faculty_roster.values(), faculty_aliases)
        attending = resolution["canonical"]
        if not attending:
            unknown_faculty[day].add(_text(row.get("attending")))
            issue("warning", "night_faculty_name_needs_resolution", _text(row.get("attending")), f"The Night Call attending name needs a complete name mapping for {day.isoformat()}.", _source(row))
            continue
        duties[day].append({"attending": attending, "task": _text(row.get("task")), "source": _source(row)})
    ambiguous_dates = {day for day, rows in duties.items() if len({row["attending"] for row in rows}) > 1}
    for day in sorted(ambiguous_dates):
        issue("warning", "night_multiple_attendings", "", f"More than one Night Call attending appears on {day.isoformat()}. Confirm whether this is intended split coverage.", " | ".join(sorted({row["source"] for row in duties[day]})))
    coverage = {}
    faculty_pair_status = {}
    evidence = {}
    for name in sorted(targets, key=str.casefold):
        expected = effective_expected[name]
        duty_dates = set(valid[name])
        missing_team = expected - duty_dates - conflicting[name]
        missing_q = {day for day in duty_dates if not duties[day]} if faculty_directions else set()
        unknown_q = duty_dates & set(unknown_faculty)
        conflict_q = duty_dates & ambiguous_dates
        for day, team in valid[name].items():
            r_sources = rotation_sources[name][day] | explicit_sources[name][day]
            for assignment in duties[day]:
                key = (name, assignment["attending"], day, team["team"])
                refs = r_sources | set(team["sources"]) | {assignment["source"]}
                if key not in evidence:
                    evidence[key] = {"rotation": "Ward A", "resident": name, "attending": assignment["attending"], "team": team["team"],
                                     "date": day.isoformat(), "reason": "Night call overlap", "resident_source": " | ".join(sorted(r_sources)),
                                     "team_source": " | ".join(team["sources"]), "qgenda_source": assignment["source"],
                                     "qgenda_task": assignment["task"], "source_refs": sorted(refs), "qualifies_for_match": False, "shift": "Night"}
                else:
                    evidence[key]["source_refs"] = sorted(set(evidence[key]["source_refs"]) | refs)
                    evidence[key]["qgenda_source"] = " | ".join(sorted(set(evidence[key]["qgenda_source"].split(" | ")) | {assignment["source"]}))
        if missing_team:
            issue("warning", "night_missing_assignment_dates", name, f"No usable night team assignment covers {len(missing_team)} recognized night rotation date(s): {_summary(missing_team)}.", "Night team assignments")
        if missing_q:
            issue("warning", "night_missing_qgenda_dates", name, f"No resolved Night Call attending covers {len(missing_q)} assigned night(s): {_summary(missing_q)}.", "QGenda schedule")
        common_problem = bool(missing_team or conflicting[name] or problems[name] or uncertain_dates[name] or global_source_error or not expected)
        # Keep known night pairs usable when another Night Call date is absent.
        # Coverage still records that the resident's full list is incomplete.
        faculty_pair_bad = common_problem or bool(unknown_q or conflict_q or q_source_error)
        faculty_bad = faculty_pair_bad or bool(missing_q)
        faculty_pair_status[name] = "Needs review" if faculty_pair_bad else "Suggested"
        peer_bad = common_problem or bool(unresolved_peer_dates[name])
        row = {
            "resident": name, "rotation": "Ward A", "shift": "Night", "block": block_label,
            "first_date": min(expected).isoformat() if expected else "", "last_date": max(expected).isoformat() if expected else "",
            "teams": ", ".join(sorted({row["team"] for row in valid[name].values()})),
            "rotation_days": len(expected), "team_days": len(duty_dates),
            "qgenda_days": len(duty_dates - missing_q - unknown_q - conflict_q) if faculty_directions else 0,
            "missing_team_dates": _iso_dates(missing_team), "conflicting_team_dates": _iso_dates(conflicting[name]),
            "missing_qgenda_dates": _iso_dates(missing_q), "unresolved_faculty_dates": _iso_dates(unknown_q),
            "conflicting_qgenda_dates": _iso_dates(conflict_q), "excluded_rotation_dates": _iso_dates(excluded_rotation_dates[name]),
            "unresolved_peer_dates": _iso_dates(unresolved_peer_dates[name]), "night_source_dates": _iso_dates(uncertain_dates[name]),
            "faculty_status": ("Needs review" if faculty_bad else "Suggested") if faculty_directions else "Not selected",
            "peer_status": ("Needs review" if peer_bad else "Suggested") if peers_enabled else "Not selected",
            "status": "Needs review" if (faculty_directions and faculty_bad) or (peers_enabled and peer_bad) else "Suggested",
        }
        result["coverage"].append(row)
        coverage[name] = row

    pairs = defaultdict(lambda: {"dates": set(), "teams": set(), "refs": set()})
    for (name, attending, day, team), row in evidence.items():
        pair = pairs[(name, attending)]
        pair["dates"].add(day)
        pair["teams"].add(team)
        pair["refs"].update(row["source_refs"])
    period_key = block_label or f"{start.isoformat()}_{end.isoformat()}"

    def match_id(direction, evaluator, evaluatee):
        value = "|".join([direction, _name_key(evaluator), _name_key(evaluatee), period_key, "Ward A Night"])
        return hashlib.sha256(value.encode()).hexdigest()[:20]

    for (name, attending), pair in sorted(pairs.items()):
        dates = pair["dates"]
        qualifies = len(dates) >= minimum
        for key, row in evidence.items():
            if key[:2] == (name, attending):
                row["qualifies_for_match"] = qualifies
        if not qualifies:
            continue
        for direction in faculty_directions:
            evaluator, evaluatee = (name, attending) if direction == RESIDENT_TO_FACULTY else (attending, name)
            result["matches"].append({"match_id": match_id(direction, evaluator, evaluatee), "rotation": "Ward A",
                                      "team": ", ".join(sorted(pair["teams"])), "resident": name, "attending": attending,
                                      "evaluation_direction": direction, "evaluator": evaluator, "evaluatee": evaluatee,
                                      "shared_days": len(dates), "first_overlap": min(dates).isoformat(), "last_overlap": max(dates).isoformat(),
                                      "reason": "Night call overlap", "status": faculty_pair_status[name], "dates": _iso_dates(dates),
                                      "source_refs": sorted(pair["refs"]), "night_match": True, "contexts": ["Night"]})
    result["evidence"] = [evidence[key] for key in sorted(evidence)]
    if peers_enabled:
        for first, second in combinations(sorted(targets, key=str.casefold), 2):
            shared = {day for day in set(valid[first]) & set(valid[second]) if _peer_group(valid[first][day]["service"], mode) == _peer_group(valid[second][day]["service"], mode)}
            if not shared:
                continue
            qualifies = len(shared) >= peer_minimum
            teams = {_peer_group(valid[first][day]["service"], mode) for day in shared}
            refs = set()
            for evaluator, evaluatee in ((first, second), (second, first)):
                for day in sorted(shared):
                    r1 = rotation_sources[evaluator][day] | explicit_sources[evaluator][day]
                    r2 = rotation_sources[evaluatee][day] | explicit_sources[evaluatee][day]
                    s1, s2 = valid[evaluator][day]["sources"], valid[evaluatee][day]["sources"]
                    day_refs = r1 | r2 | set(s1) | set(s2)
                    refs.update(day_refs)
                    result["peer_evidence"].append({"rotation": "Ward A", "evaluator": evaluator, "evaluatee": evaluatee,
                                                    "team": _peer_group(valid[evaluator][day]["service"], mode), "date": day.isoformat(),
                                                    "reason": "Same night team overlap", "evaluator_rotation_source": " | ".join(sorted(r1)),
                                                    "evaluatee_rotation_source": " | ".join(sorted(r2)), "evaluator_team_source": " | ".join(s1),
                                                    "evaluatee_team_source": " | ".join(s2), "source_refs": sorted(day_refs), "qualifies_for_match": qualifies, "shift": "Night"})
                if qualifies:
                    status = "Suggested" if all(coverage[name]["peer_status"] == "Suggested" for name in (first, second)) else "Needs review"
                    result["matches"].append({"match_id": match_id(RESIDENT_TO_RESIDENT, evaluator, evaluatee), "rotation": "Ward A",
                                              "team": ", ".join(sorted(teams)), "resident": evaluator, "peer_resident": evaluatee, "attending": "",
                                              "evaluation_direction": RESIDENT_TO_RESIDENT, "evaluator": evaluator, "evaluatee": evaluatee,
                                              "shared_days": len(shared), "first_overlap": min(shared).isoformat(), "last_overlap": max(shared).isoformat(),
                                              "reason": "Same night team overlap", "status": status, "dates": _iso_dates(shared),
                                              "source_refs": sorted(refs), "night_match": True, "contexts": ["Night"]})
    return _summarize(result)


def _merge_matches(day_matches, night_matches):
    merged = {}
    for original in list(day_matches) + list(night_matches):
        key = (original["evaluation_direction"], _name_key(original["evaluator"]), _name_key(original["evaluatee"]))
        if key not in merged:
            merged[key] = deepcopy(original)
            merged[key].setdefault("contexts", ["Day"])
            continue
        row = merged[key]
        dates = sorted(set(row.get("dates", [])) | set(original.get("dates", [])))
        row["dates"] = dates
        row["shared_days"] = len(dates) if dates else None
        row["first_overlap"] = dates[0] if dates else ""
        row["last_overlap"] = dates[-1] if dates else ""
        row["source_refs"] = sorted(set(row.get("source_refs", [])) | set(original.get("source_refs", [])))
        row["team"] = ", ".join(sorted(set(row.get("team", "").split(", ")) | set(original.get("team", "").split(", "))))
        row["reason"] = " and ".join(dict.fromkeys([row.get("reason", ""), original.get("reason", "")]))
        row["status"] = "Needs review" if "Needs review" in {row.get("status"), original.get("status")} else "Suggested"
        row["night_match"] = bool(row.get("night_match") or original.get("night_match"))
        row["contexts"] = sorted(set(row.get("contexts", [])) | set(original.get("contexts", ["Night"])))
    return list(merged.values())


def match_ward_a_with_nights(resident_data, team_data, qgenda_data, settings, period_start, period_end, block_label=""):
    """Combine day and night results without duplicating a block evaluation."""
    settings = upgrade_settings(settings or {})
    day_teams = {**(team_data or {})}
    day_teams["records"] = [row for row in (team_data or {}).get("records", [])
                            if _key(row.get("team")) not in {"night gen peds", "night subspecialty", "night ed admit", "night team"}
                            and row.get("assignment_kind") not in {"night_team", "night_ed_admit", "saturday_cross_cover"}]
    day = match_ward_a(resident_data, day_teams, qgenda_data, settings, period_start, period_end, block_label)
    night = match_night_call(resident_data, team_data, qgenda_data, settings, period_start, period_end, block_label)
    result = _empty()
    result["matches"] = _merge_matches(day["matches"], night["matches"])
    result["evidence"] = day["evidence"] + night["evidence"]
    result["peer_evidence"] = day.get("peer_evidence", []) + night["peer_evidence"]
    result["coverage"] = [{**row, "shift": "Day"} for row in day["coverage"]] + night["coverage"]
    seen = set()
    for row in day["issues"] + night["issues"]:
        if row["code"] in {"no_ward_a_residents", "no_matches"} and night["coverage"]:
            continue
        if row["code"] == "other_tasks_ignored":
            row = {**row, "message": row["message"].replace("Ignored ", "Ignored for daytime matching: ", 1)}
        identity = tuple((key, str(row.get(key, ""))) for key in ("severity", "code", "person", "message", "source"))
        if identity not in seen:
            result["issues"].append(row)
            seen.add(identity)
    return _summarize(result)
