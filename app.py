"""Streamlit interface for pediatric evaluation assignments."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from config import DEFAULT_SETTINGS, DIRECTIONS, FACULTY_DIRECTIONS, VERSION, load_settings, save_settings, settings_bytes, upgrade_settings, validate_settings
from export import build_assignment_csv, build_excel
from matching import resolve_name
from night_matching import match_ward_a_with_nights as match_ward_a
from parsers import parse_night_schedule, parse_qgenda, parse_resident_schedule, parse_team_schedule, read_tables
from ui_imports import PROFILE_FIELDS, cell_text, combine_results, parse_with_profile, profile_choices
from peds_em_ui import initialize_em, render_em_workflow, render_em_rules


STEPS = ["1. Residents", "2. Teams", "3. QGenda", "4. Review & export"]
KIND_LABELS = {"residents": "Resident schedule", "teams": "Team assignments", "qgenda": "QGenda schedules"}
PARSERS = {"residents": parse_resident_schedule, "teams": parse_team_schedule, "qgenda": parse_qgenda}
EMPTY_DATA = {"records": [], "issues": [], "meta": {}}
NIGHT_TEAM_SERVICES = {"Night Gen Peds": "Gen Peds", "Night Subspecialty": "Subspecialty", "Night ED Admit": "Night ED Admit"}
TEAM_CHOICES = ["Blue", "White"] + list(NIGHT_TEAM_SERVICES)


def _night_team(value):
    key = " ".join(str(value or "").split()).casefold()
    return next((team for team in NIGHT_TEAM_SERVICES if team.casefold() == key), "")


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _display_date(value):
    try:
        return _date(value).strftime("%b %d, %Y")
    except (TypeError, ValueError):
        return str(value or "Unknown")


def _lines(value):
    return list(dict.fromkeys(line.strip() for line in value.splitlines() if line.strip()))


def initialize():
    if "settings" not in st.session_state:
        try:
            st.session_state.settings = load_settings()
        except ValueError as exc:
            st.session_state.settings = deepcopy(DEFAULT_SETTINGS)
            st.session_state.settings_load_error = str(exc)
    else:
        st.session_state.settings = upgrade_settings(st.session_state.settings)
    defaults = {
        "settings_revision": 0,
        "workflow_step": 0,
        "source_payloads": {"residents": [], "teams": [], "qgenda": []},
        "source_profiles": {},
        "upload_revisions": {"residents": 0, "teams": 0, "qgenda": 0},
        "manual_teams": [],
        "manual_team_revision": 0,
        "decisions": {},
        "decisions_signature": "",
        "nav": "Match evaluations",
        "settings_notice": "",
        "active_rotation": "Ward A",
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value
    initialize_em()


def capture_upload(kind, widget_key, multiple):
    value = st.session_state.get(widget_key)
    uploaded = (value or []) if multiple else ([value] if value is not None else [])
    st.session_state.source_payloads[kind] = [
        {"name": item.name, "data": item.getvalue(), "sha256": _hash(item.getvalue())}
        for item in uploaded
    ]


def clear_uploads(kind):
    st.session_state.source_payloads[kind] = []
    st.session_state.upload_revisions[kind] += 1


def go_step(step):
    st.session_state.workflow_step = step


def go_utilities():
    st.session_state.nav = "Utilities"


def commit_settings(candidate, notice="Settings saved."):
    errors = validate_settings(candidate)
    if errors:
        for error in errors:
            st.error(error)
        return False
    try:
        save_settings(candidate)
    except (OSError, ValueError) as exc:
        st.error(f"Settings could not be saved: {exc}")
        return False
    st.session_state.settings = deepcopy(candidate)
    st.session_state.settings_revision += 1
    st.session_state.pop("settings_load_error", None)
    st.session_state.settings_notice = notice
    return True


def parse_sources(kind):
    settings = st.session_state.settings
    results = []
    night_results = []
    seen = set()
    for payload in st.session_state.source_payloads[kind]:
        if payload["sha256"] in seen:
            results.append({"records": [], "meta": {}, "issues": [{
                "severity": "info", "code": "DUPLICATE_UPLOAD", "person": "",
                "message": "An identical copy of this file was already loaded and was counted once.",
                "source": payload["name"],
            }]})
            continue
        seen.add(payload["sha256"])
        profile_key = f"{kind}:{payload['sha256']}"
        profile_name = st.session_state.source_profiles.get(profile_key, "Automatic")
        profile = settings.get("import_profiles", {}).get(profile_name) if profile_name != "Automatic" else None
        try:
            result = parse_with_profile(payload, PARSERS[kind], profile, profile_name)
        except Exception as exc:
            result = {"records": [], "meta": {"layout": "Not recognized"}, "issues": [{
                "severity": "error", "code": "IMPORT_FAILED", "person": "",
                "message": f"Could not read this file: {exc}", "source": payload["name"],
            }]}
        result.setdefault("meta", {})["filename"] = payload["name"]
        if kind == "teams":
            try:
                def night_parser(data, filename):
                    return parse_night_schedule(data, filename, default_start=st.session_state.get("period_start"), default_end=st.session_state.get("period_end"))
                night_result = parse_with_profile(payload, night_parser, profile, profile_name)
            except Exception as exc:
                night_result = {"records": [], "meta": {}, "issues": [{
                    "severity": "error", "code": "NIGHT_IMPORT_FAILED", "person": "",
                    "message": f"Could not read night assignments: {exc}", "source": payload["name"],
                }]}
            night_result.setdefault("meta", {})["filename"] = payload["name"]
            # Row-table profiles may also be recognized by the day importer.
            # Keep those duties only in the night stream.
            result["records"] = [row for row in result.get("records", []) if not _night_team(row.get("team"))]
            night_sheets = night_result.get("meta", {}).get("selected_sheets", [])
            night_sources = {item.get("source", "") for item in night_result.get("records", []) + night_result.get("issues", []) if "/ row " in item.get("source", "")}
            if night_result.get("records") or night_result.get("meta", {}).get("has_night_layout"):
                result["issues"] = [item for item in result.get("issues", []) if not (
                    any(f" / {sheet}" in item.get("source", "") for sheet in night_sheets if "night" in sheet.casefold() or "cross" in sheet.casefold())
                    or (item.get("source") in night_sources and item.get("code") in {"incomplete_team_card", "invalid_team_row"})
                    or (not result["records"] and item.get("code") == "unrecognized_team_format")
                )]
            for item in result.get("issues", []):
                if item.get("code") == "unrelated_team_sheets_skipped":
                    item["message"] = "Daytime team worksheets were read separately. Night assignments appear in the night preview below. Other rotations and setup worksheets are not used."
            night_results.append(night_result)
        results.append(result)
    if kind == "residents":
        return results[0] if results else deepcopy(EMPTY_DATA)
    combined = combine_results(results)
    if kind == "teams":
        night_combined = combine_results(night_results)
        for record in deepcopy(st.session_state.manual_teams):
            if record.get("team") in NIGHT_TEAM_SERVICES:
                record["service"] = NIGHT_TEAM_SERVICES[record["team"]]
                record.setdefault("assignment_kind", "night_ed_admit" if record["team"] == "Night ED Admit" else "night_team")
                night_combined["records"].append(record)
            else:
                combined["records"].append(record)
        combined["night_records"] = night_combined["records"]
        combined["night_issues"] = night_combined["issues"]
        combined["night_meta"] = night_combined["meta"]
        combined["night_meta"]["has_night_layout"] = bool(night_combined["records"]) or any(item.get("has_night_layout") for item in night_combined["meta"].get("files", []))
    return combined


def render_issues(issues, expanded=False):
    important = [item for item in issues if item.get("severity") in ("error", "warning")]
    if important:
        with st.expander(f"Items to review ({len(important)})", expanded=expanded):
            columns = ["Severity", "Person", "Issue", "Source"]
            rows = [[item.get("severity", "").title(), item.get("person", ""), item.get("message", ""), item.get("source", "")] for item in important]
            st.dataframe(pd.DataFrame(rows, columns=columns), hide_index=True, use_container_width=True)
    informational = [item for item in issues if item.get("severity") == "info"]
    if informational:
        with st.expander(f"Import notes ({len(informational)})"):
            st.dataframe(pd.DataFrame(informational)[[key for key in ("message", "source") if key in pd.DataFrame(informational)]], hide_index=True, use_container_width=True)


def render_uploader(kind, label, help_text):
    multiple = kind != "residents"
    widget_key = f"upload_{kind}_{st.session_state.upload_revisions[kind]}"
    st.file_uploader(
        label, type=["csv", "xlsx"], accept_multiple_files=multiple, key=widget_key,
        on_change=capture_upload, args=(kind, widget_key, multiple), help=help_text,
    )
    payloads = st.session_state.source_payloads[kind]
    if not payloads:
        return
    st.caption("Loaded: " + ", ".join(payload["name"] for payload in payloads))
    options = ["Automatic"] + profile_choices(st.session_state.settings, kind)
    if len(options) > 1:
        with st.expander("Import layouts"):
            for payload in payloads:
                profile_key = f"{kind}:{payload['sha256']}"
                saved = st.session_state.source_profiles.get(profile_key, "Automatic")
                selected = st.selectbox(
                    payload["name"], options,
                    index=options.index(saved) if saved in options else 0,
                    key=f"profile_choice_{profile_key}_{st.session_state.settings_revision}",
                )
                st.session_state.source_profiles[profile_key] = selected
    st.button("Clear loaded files", key=f"clear_{kind}", on_click=clear_uploads, args=(kind,))


def render_import_summary(data, kind):
    records = data.get("records", [])
    night_records = data.get("night_records", []) if kind == "teams" else []
    meta = data.get("meta", {})
    metas = meta.get("files", [meta])
    layouts = list(dict.fromkeys(item.get("layout", "") for item in metas if item.get("layout")))
    if records or night_records:
        if kind == "teams":
            st.success(f"Recognized {len(records):,} daytime and {len(night_records):,} night source rows.")
        else:
            st.success(f"Recognized {len(records):,} schedule rows.")
        if layouts:
            st.caption("Layout: " + ", ".join(layouts))
    elif st.session_state.source_payloads[kind]:
        st.warning("No usable rows were recognized. Check the import notes or create a column profile in Utilities.")
    render_issues(data.get("issues", []) + data.get("night_issues", []), expanded=not bool(records or night_records))
    schedule_notes = [note for item in metas for note in item.get("schedule_notes", [])]
    if schedule_notes:
        with st.expander("Source schedule notes"):
            st.caption("These notes are retained as written. They do not change the dated assignment rows automatically.")
            st.dataframe(pd.DataFrame(schedule_notes), hide_index=True, use_container_width=True)
    if night_records:
        with st.expander("Preview night assignments", expanded=False):
            frame = pd.DataFrame(night_records)
            preferred = ["resident_raw", "team", "assignment_kind", "start_date", "end_date", "notes", "source"]
            st.dataframe(frame[[column for column in preferred if column in frame]], hide_index=True, use_container_width=True)
        night_rule = st.session_state.settings["rotations"]["Ward A"].get("night_call", {})
        if not night_rule.get("enabled", True):
            st.caption("Night matching is disabled in Utilities. The uploaded night rows are retained for later use.")
        elif not night_rule.get("include_saturday_cross_cover", False):
            st.caption("Saturday cross-cover is currently off. Those source rows appear in the preview but are not used for matching. Enable them in Utilities when needed.")
    if not records:
        return
    with st.expander("Preview recognized rows", expanded=False):
        preferred = {
            "residents": ["resident", "rotation", "block", "start_date", "end_date", "role", "program"],
            "teams": ["resident_raw", "team", "start_date", "end_date", "notes", "source"],
            "qgenda": ["date", "attending", "task", "source"],
        }[kind]
        frame = pd.DataFrame(records)
        st.dataframe(frame[[column for column in preferred if column in frame]], hide_index=True, use_container_width=True)


def block_options(data):
    blocks = data.get("meta", {}).get("blocks", [])
    if blocks:
        return blocks
    unique = {}
    for row in data.get("records", []):
        label = row.get("block", "Uploaded period") or "Uploaded period"
        start = row.get("block_start") or row.get("start_date")
        end = row.get("block_end") or row.get("end_date")
        if start and end:
            key = (label, start, end)
            unique[key] = {"block": label, "start_date": start, "end_date": end}
    return list(unique.values())


def choose_period(residents, prefix=""):
    blocks = block_options(residents)
    if not blocks:
        return
    today = datetime.now(ZoneInfo("America/New_York")).date()
    default_index = next((i for i, item in enumerate(blocks) if _date(item["start_date"]) <= today <= _date(item["end_date"])), 0)
    block_key, start_key, end_key = prefix + "selected_block", prefix + "period_start", prefix + "period_end"
    previous = st.session_state.get(block_key)
    if previous:
        default_index = next((i for i, item in enumerate(blocks) if item["block"] == previous), default_index)
    signature = _hash(json.dumps(blocks, sort_keys=True).encode())[:12]
    selected = st.selectbox(
        "Evaluation block", range(len(blocks)), index=default_index,
        format_func=lambda i: f"{blocks[i]['block']} | {_display_date(blocks[i]['start_date'])} to {_display_date(blocks[i]['end_date'])}",
        key=f"{prefix}block_choice_{signature}",
    )
    block = blocks[selected]
    st.session_state[block_key] = block["block"]
    start, end = _date(block["start_date"]), _date(block["end_date"])
    default_period = (start, end)
    if previous == block["block"] and st.session_state.get(start_key) and st.session_state.get(end_key):
        saved_start, saved_end = _date(st.session_state[start_key]), _date(st.session_state[end_key])
        if start <= saved_start <= saved_end <= end:
            default_period = (saved_start, saved_end)
    period = st.date_input(
        "Dates to match", value=default_period, min_value=start, max_value=end,
        key=f"{prefix}period_{signature}_{selected}", format="MM/DD/YYYY",
    )
    if isinstance(period, (tuple, list)) and len(period) == 2:
        st.session_state[start_key] = period[0].isoformat()
        st.session_state[end_key] = period[1].isoformat()
    else:
        st.session_state.pop(start_key, None)
        st.session_state.pop(end_key, None)
        st.info("Choose both a start date and an end date.")


def render_manual_teams(residents):
    with st.expander("Add or edit manual team assignments"):
        st.caption("Use dated rows for missing assignments or team changes. Uploaded team rows remain available in the preview.")
        roster = sorted(set(residents.get("meta", {}).get("roster", []) or [row.get("resident", "") for row in residents.get("records", [])]))
        columns = ["Resident", "Team", "Start date", "End date", "Notes"]
        rows = [[row.get("resident_raw", ""), row.get("team", ""), _date(row["start_date"]), _date(row["end_date"]), row.get("notes", "")] for row in st.session_state.manual_teams]
        frame = pd.DataFrame(rows, columns=columns)
        with st.form(f"manual_team_form_{st.session_state.manual_team_revision}"):
            edited = st.data_editor(
                frame, num_rows="dynamic", hide_index=True, use_container_width=True,
                column_config={
                    "Resident": st.column_config.SelectboxColumn("Resident", options=roster, required=True),
                    "Team": st.column_config.SelectboxColumn("Team", options=TEAM_CHOICES, required=True),
                    "Start date": st.column_config.DateColumn("Start date", format="MM/DD/YYYY", required=True),
                    "End date": st.column_config.DateColumn("End date", format="MM/DD/YYYY", required=True),
                },
                key=f"manual_team_editor_{st.session_state.manual_team_revision}",
            )
            submitted = st.form_submit_button("Save manual assignments")
        if submitted:
            parsed, errors = [], []
            for index, row in edited.fillna("").iterrows():
                if not any(str(value).strip() for value in row):
                    continue
                try:
                    name, team = str(row["Resident"]).strip(), str(row["Team"]).strip()
                    start, end = _date(row["Start date"]), _date(row["End date"])
                    if not name or team not in TEAM_CHOICES or end < start:
                        raise ValueError("check the resident, team, and date order")
                    parsed.append({"resident_raw": name, "team": team, "start_date": start.isoformat(), "end_date": end.isoformat(), "source": "Manual team assignment", "source_row": int(index) + 1, "notes": str(row["Notes"]).strip()})
                except (ValueError, TypeError):
                    errors.append(f"Row {index + 1} needs a resident, team, and valid start and end dates.")
            if errors:
                for error in errors:
                    st.error(error)
            else:
                st.session_state.manual_teams = parsed
                st.session_state.manual_team_revision += 1
                st.rerun()


def show_source_periods(teams, qgenda):
    team_dates = [row[key] for row in teams.get("records", []) + teams.get("night_records", []) for key in ("start_date", "end_date") if row.get(key)]
    q_dates = qgenda.get("meta", {}).get("assignment_dates", []) or [row["date"] for row in qgenda.get("records", []) if row.get("date")]
    if not team_dates or not q_dates:
        return
    team_min, team_max, q_min, q_max = min(team_dates), max(team_dates), min(q_dates), max(q_dates)
    st.caption(f"Team dates: {_display_date(team_min)} to {_display_date(team_max)}. QGenda assignments: {_display_date(q_min)} to {_display_date(q_max)}.")
    if team_max < q_min or q_max < team_min:
        st.error("The team assignments and QGenda schedules cover different dates. Upload files for the same block to produce schedule matches.")


def source_signature(settings):
    payload = {
        "app_version": VERSION,
        "sources": {kind: [(item["name"], item["sha256"]) for item in files] for kind, files in st.session_state.source_payloads.items()},
        "profiles": st.session_state.source_profiles,
        "manual_teams": st.session_state.manual_teams,
        "settings": {"rule": settings["rotations"]["Ward A"], "name_aliases": settings.get("name_aliases", {}), "import_profiles": settings.get("import_profiles", {})},
        "start": st.session_state.get("period_start"),
        "end": st.session_state.get("period_end"),
        "block": st.session_state.get("selected_block"),
    }
    return _hash(json.dumps(payload, sort_keys=True, default=str).encode())


def render_review(residents, teams, qgenda):
    st.subheader("Review evaluation assignments")
    if not residents.get("records"):
        st.info("Load the resident schedule first.")
        return
    if not st.session_state.get("period_start") or not st.session_state.get("period_end"):
        st.info("Choose the evaluation block and both dates in the Residents step.")
        return
    settings = st.session_state.settings
    rule = settings["rotations"]["Ward A"]
    faculty_enabled = any(direction in FACULTY_DIRECTIONS for direction in rule.get("directions", DIRECTIONS))
    peer_enabled = "Resident evaluates resident" in rule.get("directions", DIRECTIONS)
    night_rule = rule.get("night_call", {})
    if not teams.get("records") and not teams.get("night_records"):
        st.warning("No team assignments are available. Upload a team file or add dated manual assignments in the Teams step.")
    if faculty_enabled and not qgenda.get("records"):
        st.warning("No hospitalist assignments are available. Upload QGenda for attending evaluations. Resident-to-resident matches can still use the rotation and team schedules.")
    if faculty_enabled:
        show_source_periods(teams, qgenda)
        st.caption(f"Daytime attending evaluations: at least {rule['min_overlap_days']} shared scheduled day(s).")
    if peer_enabled:
        st.caption(f"Daytime resident evaluations of residents: at least {rule.get('peer_min_overlap_days', 1)} shared scheduled day(s) on the same team. Both directions are included, with no self-evaluations. QGenda is not required for these matches.")
    if night_rule.get("enabled", True):
        st.caption("Night call uses the Night Team and Night ED Admit dates and the configured hospitalist Night Call tasks. Night exposure thresholds are set separately in Utilities.")
    signature = source_signature(settings)
    if st.session_state.decisions_signature != signature:
        had_decisions = bool(st.session_state.decisions_signature)
        st.session_state.decisions = {}
        st.session_state.decisions_signature = signature
        if had_decisions:
            st.info("The schedules or matching rules changed. The assignments have been recalculated and selection notes have been reset.")
    result = match_ward_a(
        residents, teams, qgenda, settings,
        st.session_state.period_start, st.session_state.period_end,
        block_label=st.session_state.get("selected_block", ""),
    )
    st.session_state.latest_result = result
    matches = result.get("matches", [])
    issues = result.get("issues", [])
    important = [item for item in issues if item.get("severity") in ("error", "warning")]
    for match in matches:
        st.session_state.decisions.setdefault(match["match_id"], {"include": match.get("status") == "Suggested", "notes": ""})
    metrics = st.columns(4)
    metrics[0].metric("Residents in scope", result.get("stats", {}).get("resident_count", len(result.get("coverage", []))))
    metrics[1].metric("Suggested assignments", sum(item.get("status") == "Suggested" for item in matches))
    metrics[2].metric("Assignments to review", sum(item.get("status") != "Suggested" for item in matches))
    metrics[3].metric("Issues to review", len(important))
    if peer_enabled:
        st.caption(f"Resident-to-resident assignments: {result.get('stats', {}).get('resident_to_resident_count', 0)}. Minimum overlap settings are editable in Utilities.")
    if important:
        st.warning("Some schedule information needs review. Matches with clear dates remain selected. Rows marked Needs review start unchecked. See the review list below for missing dates and other issues.")
    render_issues(issues, expanded=False)
    if matches:
        filter_columns = st.columns([2, 2, 1])
        with filter_columns[0]:
            directions = st.multiselect("Evaluation direction", list(dict.fromkeys(item["evaluation_direction"] for item in matches)), default=list(dict.fromkeys(item["evaluation_direction"] for item in matches)), key=f"filter_directions_{signature}")
        with filter_columns[1]:
            resident_names = sorted({item[field] for item in matches for field in ("resident", "peer_resident") if item.get(field)})
            residents_filter = st.multiselect("Resident", resident_names, key=f"filter_residents_{signature}", help="Shows assignments where the selected resident is either the evaluator or the person being evaluated.")
        with filter_columns[2]:
            team_names = sorted({part.strip() for item in matches for part in str(item.get("team", "")).split(",") if part.strip()})
            team_filter = st.selectbox("Team", ["All"] + team_names, key=f"filter_team_{signature}")
        visible = [item for item in matches if item["evaluation_direction"] in directions and (not residents_filter or any(item.get(field) in residents_filter for field in ("resident", "peer_resident"))) and (team_filter == "All" or team_filter in [part.strip() for part in str(item.get("team", "")).split(",")])]
        rows = []
        for item in visible:
            decision = st.session_state.decisions[item["match_id"]]
            rows.append({
                "match_id": item["match_id"], "Include": bool(decision["include"]),
                "Evaluator": item["evaluator"], "Person to evaluate": item["evaluatee"], "Team": item.get("team", ""),
                "Direction": item["evaluation_direction"], "Shared days": item.get("shared_days"),
                "Reason": item.get("reason", ""), "Status": item.get("status", ""), "Notes": decision.get("notes", ""),
            })
        if rows:
            filter_hash = _hash(json.dumps([directions, residents_filter, team_filter]).encode())[:10]
            edited = st.data_editor(
                pd.DataFrame(rows), hide_index=True, use_container_width=True,
                disabled=["match_id", "Evaluator", "Person to evaluate", "Team", "Direction", "Shared days", "Reason", "Status"],
                column_config={"match_id": None, "Include": st.column_config.CheckboxColumn("Include"), "Shared days": st.column_config.NumberColumn("Shared days", format="%d"), "Notes": st.column_config.TextColumn("Notes", width="medium")},
                key=f"review_editor_{signature}_{filter_hash}",
            )
            for item in edited.to_dict("records"):
                st.session_state.decisions[item["match_id"]] = {"include": bool(item["Include"]), "notes": str(item.get("Notes") or "")}
        else:
            st.info("No assignments match these filters.")
    else:
        st.info("No evaluation assignments were generated from the current inputs. The review workbook can still show the missing information.")
    selected_count = sum(st.session_state.decisions.get(item["match_id"], {}).get("include", False) for item in matches)
    st.caption(f"{selected_count} assignment rows selected for export. Filters change the view. Include controls which assignments appear in the working sheets.")
    with st.expander("Resident coverage"):
        coverage = result.get("coverage", [])
        if coverage:
            st.dataframe(pd.DataFrame(coverage), hide_index=True, use_container_width=True)
        else:
            st.write("No Ward A residents were found in the selected period.")
    with st.expander("Dates supporting attending matches"):
        if result.get("evidence"):
            st.dataframe(pd.DataFrame(result["evidence"]), hide_index=True, use_container_width=True)
        else:
            st.write("No overlapping scheduled dates are available.")
    if peer_enabled:
        with st.expander("Dates supporting resident-to-resident matches"):
            if result.get("peer_evidence"):
                st.dataframe(pd.DataFrame(result["peer_evidence"]), hide_index=True, use_container_width=True)
            else:
                st.write("No shared team dates are available for resident-to-resident matches.")
    st.caption("Shared days describe scheduled exposure. Clinic and weekend notes are retained for review and are not treated as daily attendance exclusions.")
    source_notes = []
    seen_notes = set()
    for item in teams.get("records", []) + teams.get("night_records", []):
        if item.get("notes"):
            note = {"person": item.get("resident_raw", ""), "text": item["notes"], "source": item.get("source", "")}
            identity = tuple(note.values())
            if identity not in seen_notes:
                seen_notes.add(identity)
                source_notes.append(note)
    for file_meta in qgenda.get("meta", {}).get("files", [qgenda.get("meta", {})]):
        for item in file_meta.get("schedule_notes", []):
            note = {"person": "", "text": item.get("text", ""), "source": item.get("source", "")}
            identity = tuple(note.values())
            if note["text"] and identity not in seen_notes:
                seen_notes.add(identity)
                source_notes.append(note)
    run_info = {
        "rotation": "Ward A", "block": st.session_state.get("selected_block", ""),
        "period_start": st.session_state.period_start, "period_end": st.session_state.period_end,
        "generated_at": datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="seconds"),
        "source_files": [item["name"] for files in st.session_state.source_payloads.values() for item in files],
        "sources": [{"kind": kind, "name": item["name"], "sha256": item["sha256"]} for kind, files in st.session_state.source_payloads.items() for item in files],
        "input_signature": signature, "manual_team_rows": len(st.session_state.manual_teams),
        "source_notes": source_notes,
    }
    st.subheader("Download assignments")
    st.caption("The Excel file contains only selected assignments. Each row shows the rotation, team, who evaluates, and who they evaluate. Dates, matching reasons, and review details remain in the app.")
    filename = f"Ward_A_Evaluations_{st.session_state.period_start}_to_{st.session_state.period_end}"
    try:
        workbook = build_excel(result, run_info, settings, st.session_state.decisions)
        st.download_button("Download Excel", workbook, file_name=filename + ".xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type="primary", use_container_width=True)
    except Exception as exc:
        st.error(f"The download could not be prepared: {exc}")
    with st.expander("Detailed downloads", expanded=False):
        st.caption("Optional reports with shared dates, matching reasons, review items, and source details.")
        try:
            detailed_workbook = build_excel(result, run_info, settings, st.session_state.decisions, detailed=True)
            csv_data = build_assignment_csv(result, st.session_state.decisions)
            left, right = st.columns(2)
            left.download_button("Download detailed Excel", detailed_workbook, file_name=filename + "_Detailed.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True)
            right.download_button("Download detailed CSV", csv_data, file_name=filename + "_Detailed.csv", mime="text/csv", use_container_width=True)
        except Exception as exc:
            st.error(f"The detailed download could not be prepared: {exc}")


def render_workflow():
    settings = st.session_state.settings
    residents = parse_sources("residents")
    teams = parse_sources("teams")
    qgenda = parse_sources("qgenda")
    st.title("Ward A Evaluation Matcher")
    st.caption("Prepare attending and resident-to-resident evaluations from the rotation, team, and hospitalist schedules.")
    step = st.session_state.workflow_step
    columns = st.columns(4)
    for index, label in enumerate(STEPS):
        columns[index].button(label, type="primary" if index == step else "secondary", use_container_width=True, on_click=go_step, args=(index,))
    if step != 0 and st.session_state.get("period_start"):
        st.write(f"{st.session_state.get('selected_block', 'Selected period')}: {_display_date(st.session_state.period_start)} to {_display_date(st.session_state.period_end)}")
    if not settings["rotations"]["Ward A"].get("enabled", True):
        st.warning("Ward A is disabled in Utilities. Enable it before preparing assignments.")
        return
    if step == 0:
        st.subheader("Upload the resident rotation schedule")
        st.write("Upload the full resident schedule. The app reads block dates and split rotations from the supplied layout.")
        render_uploader("residents", "Resident schedule", "Accepts the full resident schedule CSV or XLSX, or a table with Resident, Rotation, Start date, and End date columns.")
        residents = parse_sources("residents")
        render_import_summary(residents, "residents")
        if residents.get("records"):
            choose_period(residents)
            st.button("Continue to team assignments", type="primary", on_click=go_step, args=(1,), disabled=not bool(st.session_state.get("period_start")))
    elif step == 1:
        st.subheader("Upload Ward A team assignments")
        st.write("Upload the wards workbook for the selected block. The app reads Blue, White, Night Team, and Night ED Admit assignments from the same file.")
        render_uploader("teams", "Team files", "Accepts the supplied team card layout or a table with Resident, Team, Start date, and End date columns. Multiple team files can be uploaded together.")
        teams = parse_sources("teams")
        render_import_summary(teams, "teams")
        st.caption("Rotation dates define scheduled exposure. Clinic and weekend notes are shown for review and do not change those dates.")
        render_manual_teams(residents)
        st.caption("A resident missing from the White Team file is not assumed to be on Blue Team.")
        faculty_enabled = any(direction in FACULTY_DIRECTIONS for direction in settings["rotations"]["Ward A"].get("directions", DIRECTIONS))
        if faculty_enabled:
            st.button("Continue to QGenda schedules", type="primary", on_click=go_step, args=(2,))
        else:
            st.caption("Only resident-to-resident evaluations are enabled. The rotation and team schedules are sufficient.")
            st.button("Review resident evaluations", type="primary", on_click=go_step, args=(3,))
    elif step == 2:
        st.subheader("Upload the hospitalist QGenda schedule")
        st.write("Upload the calendar export for the same dates as the resident and team schedules.")
        st.caption("QGenda is used for attending evaluations. Resident-to-resident evaluations use shared rotation and team dates.")
        render_uploader("qgenda", "QGenda files", "Accepts the supplied Calendar By Staff XLSX or CSV, plus a table with Date, Staff, and Task columns.")
        qgenda = parse_sources("qgenda")
        render_import_summary(qgenda, "qgenda")
        show_source_periods(teams, qgenda)
        current_rule = settings["rotations"]["Ward A"]
        mapped = current_rule.get("tasks", {})
        st.caption("Current task labels for Blue: " + ", ".join(mapped.get("Blue", [])) + ". White: " + ", ".join(mapped.get("White", [])) + ". Change these in Utilities.")
        night_rule = current_rule.get("night_call", {})
        if night_rule.get("enabled", True):
            st.caption("Night call task labels: " + ", ".join(night_rule.get("task_labels", [])) + ". Each QGenda date identifies the night starting on that date.")
        st.button("Review assignments", type="primary", on_click=go_step, args=(3,))
    else:
        render_review(residents, teams, qgenda)


def render_rotation_rules(settings):
    st.subheader("Rotation rules")
    names = list(settings["rotations"])
    active = st.session_state.get("active_rotation", "Ward A")
    rotation = st.selectbox("Rotation", names, index=names.index(active) if active in names else 0,
                            key=f"rotation_setting_{active}_{st.session_state.settings_revision}")
    rule = deepcopy(settings["rotations"][rotation])
    if rotation == "Peds EM":
        render_em_rules(settings, commit_settings)
    elif rotation != "Ward A":
        st.info("This is a saved draft. Matching for this rotation has not been implemented.")
        with st.form(f"draft_rotation_{rotation}_{st.session_state.settings_revision}"):
            aliases = st.text_area("Names used in the resident schedule", "\n".join(rule.get("rotation_aliases", [rotation])))
            notes = st.text_area("Setup notes", rule.get("setup_notes", ""))
            submitted = st.form_submit_button("Save rotation draft")
        if submitted:
            candidate = deepcopy(settings)
            candidate["rotations"][rotation].update({"enabled": False, "rotation_aliases": _lines(aliases), "setup_notes": notes})
            if commit_settings(candidate):
                st.rerun()
    else:
        with st.form(f"ward_rules_{st.session_state.settings_revision}"):
            enabled = st.checkbox("Enable Ward A matching", value=rule.get("enabled", True))
            aliases = st.text_area("Ward A names in the resident schedule", "\n".join(rule["rotation_aliases"]), help="Enter one exact rotation name per line.")
            left, right = st.columns(2)
            with left:
                blue_tasks = st.text_area("QGenda tasks for Blue", "\n".join(rule["tasks"]["Blue"]))
                blue_aliases = st.text_area("Names used for Blue Team", "\n".join(rule["team_aliases"]["Blue"]))
            with right:
                white_tasks = st.text_area("QGenda tasks for White", "\n".join(rule["tasks"]["White"]))
                white_aliases = st.text_area("Names used for White Team", "\n".join(rule["team_aliases"]["White"]))
            ignored = st.text_area("QGenda tasks to ignore", "\n".join(rule.get("ignored_tasks", [])))
            minimum = st.number_input("Minimum shared days for attending evaluations", min_value=1, max_value=366, value=int(rule["min_overlap_days"]), step=1, help="The email does not set a Ward A threshold. The initial setting is one shared scheduled day.")
            peer_minimum = st.number_input("Minimum shared days for resident-to-resident evaluations", min_value=1, max_value=366, value=int(rule.get("peer_min_overlap_days", 1)), step=1, help="Both residents must be on Ward A and the same team on these dates. Each resident evaluates the other, with no self-evaluations.")
            directions = st.multiselect("Evaluation directions", DIRECTIONS, default=rule.get("directions", DIRECTIONS))
            exclude_weekends = st.checkbox("Exclude Saturdays and Sundays from daytime overlap", value=rule.get("exclude_weekends", False))
            st.write("Additional assignments")
            st.caption("These assignments follow a rotation rule even when the attending does not appear on the matching QGenda dates.")
            fixed_rows = [{
                "Enabled": item.get("enabled", True), "Team": item.get("team", "White"), "Attending": item.get("attending", ""),
                "Resident evaluates faculty": FACULTY_DIRECTIONS[0] in item.get("directions", []),
                "Faculty evaluates resident": FACULTY_DIRECTIONS[1] in item.get("directions", []),
            } for item in rule.get("fixed_assignments", [])]
            fixed = st.data_editor(
                pd.DataFrame(fixed_rows, columns=["Enabled", "Team", "Attending"] + list(FACULTY_DIRECTIONS)),
                num_rows="dynamic", hide_index=True, use_container_width=True,
                column_config={"Enabled": st.column_config.CheckboxColumn("Enabled", default=True), "Team": st.column_config.SelectboxColumn("Team", options=["Blue", "White"], required=True), "Attending": st.column_config.TextColumn("Attending", required=True), FACULTY_DIRECTIONS[0]: st.column_config.CheckboxColumn(FACULTY_DIRECTIONS[0], default=True), FACULTY_DIRECTIONS[1]: st.column_config.CheckboxColumn(FACULTY_DIRECTIONS[1], default=True)},
                key=f"fixed_assignments_{st.session_state.settings_revision}",
            )
            st.divider()
            st.write("Night call")
            night_rule = rule.get("night_call", {})
            night_enabled = st.checkbox("Include Ward A night call", value=night_rule.get("enabled", True))
            night_aliases = st.text_area("Night rotation names in the resident schedule", "\n".join(night_rule.get("rotation_aliases", ["NH", "NO", "Nights", "Night Float", "Night ED Admit"])), help="Enter one exact rotation name per line. The supplied schedule uses NH, NO, and Night ED Admit.")
            night_tasks = st.text_area("QGenda tasks for night call", "\n".join(night_rule.get("task_labels", ["Night Call", "Night Call 9p-7a"])))
            night_minimum = st.number_input("Minimum shared nights for attending evaluations", min_value=1, max_value=366, value=int(night_rule.get("min_overlap_days", 1)), step=1)
            night_peer_minimum = st.number_input("Minimum shared nights for resident-to-resident evaluations", min_value=1, max_value=366, value=int(night_rule.get("peer_min_overlap_days", 1)), step=1)
            include_saturday = st.checkbox("Include Saturday night cross-cover", value=night_rule.get("include_saturday_cross_cover", False))
            peer_modes = {"same_service": "Same night service", "all_night_team": "Everyone on the Night Team"}
            current_peer_mode = night_rule.get("peer_mode", "same_service")
            night_peer_mode = st.selectbox("Residents who evaluate each other at night", list(peer_modes), index=list(peer_modes).index(current_peer_mode) if current_peer_mode in peer_modes else 0, format_func=peer_modes.get, help="Same night service uses the Gen Peds and Subspecialty assignments listed in the wards workbook. Night ED Admit remains a separate assignment group.")
            st.caption("The listed QGenda date is the night starting on that date. Daytime Blue and White assignments are not automatically assigned to night-call attendings.")
            submitted = st.form_submit_button("Save Ward A rules", type="primary")
        if submitted:
            fixed_assignments = []
            for item in fixed.fillna("").to_dict("records"):
                if not str(item.get("Attending", "")).strip() and not item.get("Team"):
                    continue
                fixed_assignments.append({"enabled": bool(item.get("Enabled", True)), "team": item.get("Team", ""), "attending": str(item.get("Attending", "")).strip(), "directions": [direction for direction in FACULTY_DIRECTIONS if bool(item.get(direction))]})
            candidate = deepcopy(settings)
            candidate["rotations"]["Ward A"].update({"enabled": enabled, "rotation_aliases": _lines(aliases), "tasks": {"Blue": _lines(blue_tasks), "White": _lines(white_tasks)}, "team_aliases": {"Blue": _lines(blue_aliases), "White": _lines(white_aliases)}, "ignored_tasks": _lines(ignored), "min_overlap_days": int(minimum), "peer_min_overlap_days": int(peer_minimum), "directions": directions, "exclude_weekends": exclude_weekends, "fixed_assignments": fixed_assignments})
            candidate["rotations"]["Ward A"]["night_call"] = {**night_rule, "enabled": night_enabled, "rotation_aliases": _lines(night_aliases), "task_labels": _lines(night_tasks), "min_overlap_days": int(night_minimum), "peer_min_overlap_days": int(night_peer_minimum), "include_saturday_cross_cover": include_saturday, "peer_mode": night_peer_mode}
            if commit_settings(candidate):
                st.rerun()
    with st.expander("Save a draft for another rotation"):
        with st.form("new_rotation_draft"):
            new_name = st.text_input("Rotation name")
            new_notes = st.text_area("Rules to add later")
            submitted = st.form_submit_button("Add rotation draft")
        if submitted:
            if not new_name.strip():
                st.error("Enter a rotation name.")
            elif new_name.strip().casefold() in {name.casefold() for name in settings["rotations"]}:
                st.error("That rotation already exists.")
            else:
                candidate = deepcopy(settings)
                candidate["rotations"][new_name.strip()] = {"enabled": False, "rotation_aliases": [new_name.strip()], "team_aliases": {}, "tasks": {}, "ignored_tasks": [], "min_overlap_days": 1, "directions": DIRECTIONS.copy(), "fixed_assignments": [], "exclude_weekends": False, "setup_notes": new_notes}
                if commit_settings(candidate, "Rotation draft saved."):
                    st.rerun()


def render_name_mappings(settings):
    st.subheader("Name mappings")
    residents = parse_sources("residents")
    teams = parse_sources("teams")
    roster = sorted(set(residents.get("meta", {}).get("roster", []) or [item.get("resident", "") for item in residents.get("records", [])]))
    aliases = settings.get("name_aliases", {}).get("residents", {})
    unresolved = []
    for raw in sorted({item.get("resident_raw", "") for item in teams.get("records", []) + teams.get("night_records", []) if item.get("resident_raw")}):
        result = resolve_name(raw, roster, aliases)
        if not result.get("canonical"):
            unresolved.append({"Source name": raw, "Candidates": ", ".join(result.get("candidates", []))})
    if unresolved and roster:
        st.write("Names to resolve from the current team files")
        st.dataframe(pd.DataFrame(unresolved), hide_index=True, use_container_width=True)
        with st.form("resolve_current_resident"):
            original = st.selectbox("Name in the team file", [item["Source name"] for item in unresolved])
            canonical = st.selectbox("Resident in the master schedule", [""] + roster, format_func=lambda name: name or "Choose a resident")
            submitted = st.form_submit_button("Save this name mapping")
        if submitted:
            if not canonical:
                st.error("Choose the resident whose name should be used.")
            else:
                candidate = deepcopy(settings)
                candidate.setdefault("name_aliases", {}).setdefault("residents", {})[original] = canonical
                if commit_settings(candidate, "Resident name mapping saved."):
                    st.rerun()
    st.caption("Use a saved mapping for abbreviations or alternate spellings. Similar names remain separate until you choose a match.")
    with st.form(f"alias_tables_{st.session_state.settings_revision}"):
        edited = {}
        for group, label in [("residents", "Resident mappings"), ("faculty", "Attending mappings")]:
            st.write(label)
            frame = pd.DataFrame(list(settings.get("name_aliases", {}).get(group, {}).items()), columns=["Name in source", "Name to use"])
            edited[group] = st.data_editor(frame, num_rows="dynamic", hide_index=True, use_container_width=True, key=f"alias_{group}_{st.session_state.settings_revision}")
        submitted = st.form_submit_button("Save name mappings")
    if submitted:
        candidate = deepcopy(settings)
        mapping, errors = {}, []
        for group, frame in edited.items():
            mapping[group] = {}
            for row in frame.fillna("").to_dict("records"):
                source, target = str(row["Name in source"]).strip(), str(row["Name to use"]).strip()
                if not source and not target:
                    continue
                if not source or not target:
                    errors.append("Both names must be filled in for every saved mapping.")
                elif source in mapping[group] and mapping[group][source] != target:
                    errors.append(f"{source} has more than one target name.")
                else:
                    mapping[group][source] = target
        if errors:
            for error in dict.fromkeys(errors):
                st.error(error)
        else:
            candidate["name_aliases"] = mapping
            if commit_settings(candidate):
                st.rerun()


def render_profiles(settings):
    st.subheader("Import profiles")
    st.write("The supplied calendar and schedule layouts are recognized automatically. Save a column profile when a new export uses a regular table with different column names.")
    profiles = settings.get("import_profiles", {})
    if profiles:
        st.dataframe(pd.DataFrame([{"Profile": name, "Source": KIND_LABELS.get(item.get("kind"), item.get("kind", "")), "Worksheet": item.get("sheet", ""), "Header row": item.get("header_row", "")} for name, item in profiles.items()]), hide_index=True, use_container_width=True)
    source_kind = st.selectbox("Source type", list(KIND_LABELS), format_func=KIND_LABELS.get)
    sample = st.file_uploader("Example file for the column profile", type=["csv", "xlsx"], key="profile_sample")
    if sample:
        try:
            tables = read_tables(sample.getvalue(), sample.name)
            index = st.selectbox("Worksheet", range(len(tables)), format_func=lambda i: tables[i]["name"])
            table = tables[index]
            if not table["rows"]:
                st.warning("This worksheet is empty.")
                return
            with st.expander("Raw file preview", expanded=True):
                preview = [[cell_text(value) for value in row] for row in table["rows"][:30]]
                st.dataframe(pd.DataFrame(preview, index=range(1, len(preview) + 1)), use_container_width=True)
            header_row = int(st.number_input("Header row number", min_value=1, max_value=len(table["rows"]), value=1, step=1))
            headers = [cell_text(value) for value in table["rows"][header_row - 1]]
            mapping = {}
            fields = PROFILE_FIELDS[source_kind]
            with st.form(f"column_profile_{source_kind}_{index}_{header_row}"):
                profile_name = st.text_input("Profile name", value=f"{KIND_LABELS[source_kind]} table")
                for field in fields["required"] + fields["optional"]:
                    selected = st.selectbox(field + (" (optional)" if field in fields["optional"] else ""), [-1] + list(range(len(headers))), format_func=lambda i: "Choose a column" if i == -1 else f"Column {i + 1}: {headers[i] or '(blank header)'}", key=f"mapping_{source_kind}_{index}_{header_row}_{field}")
                    if selected >= 0:
                        mapping[field] = {"index": selected, "header": headers[selected]}
                submitted = st.form_submit_button("Save import profile")
            if submitted:
                missing = [field for field in fields["required"] if field not in mapping]
                if not profile_name.strip():
                    st.error("Enter a profile name.")
                elif missing:
                    st.error("Choose columns for " + ", ".join(missing) + ".")
                else:
                    candidate = deepcopy(settings)
                    candidate.setdefault("import_profiles", {})[profile_name.strip()] = {"kind": source_kind, "sheet": table["name"], "header_row": header_row, "columns": mapping}
                    if commit_settings(candidate, "Import profile saved. Select it below the matching upload."):
                        st.rerun()
        except Exception as exc:
            st.error(f"The example file could not be read: {exc}")
    if profiles:
        with st.expander("Remove a saved import profile"):
            name = st.selectbox("Profile to remove", list(profiles), key="remove_profile")
            if st.button("Remove selected profile"):
                candidate = deepcopy(settings)
                candidate["import_profiles"].pop(name)
                if commit_settings(candidate, "Import profile removed."):
                    st.rerun()


def render_backups(settings):
    st.subheader("Settings backup")
    st.write("Rules and name mappings are saved on the app server. Download a backup when you change them. Hosts that reset their local files may need the backup restored after a restart.")
    st.download_button("Download settings backup", settings_bytes(settings), file_name="Pediatric_Evaluation_Matcher_Settings.json", mime="application/json")
    uploaded = st.file_uploader("Restore a settings backup", type=["json"], key="restore_settings_file")
    if uploaded:
        try:
            candidate = upgrade_settings(json.loads(uploaded.getvalue().decode("utf-8-sig")))
            errors = validate_settings(candidate)
            if errors:
                for error in errors:
                    st.error(error)
            else:
                st.caption(f"Backup contains {len(candidate['rotations'])} rotation setup(s) and {sum(len(value) for value in candidate.get('name_aliases', {}).values())} name mapping(s).")
                if st.button("Restore these settings"):
                    if commit_settings(candidate, "Settings restored."):
                        st.rerun()
        except (UnicodeError, json.JSONDecodeError, TypeError) as exc:
            st.error(f"This settings file could not be read: {exc}")
    with st.expander("Reset settings"):
        st.caption("This replaces the saved rules, mappings, and import profiles with the current defaults.")
        if st.button("Restore default settings"):
            if commit_settings(deepcopy(DEFAULT_SETTINGS), "Default settings restored."):
                st.rerun()


def render_utilities():
    st.title("Utilities")
    st.caption("Adjust matching rules, resolve names, and keep working import layouts for later blocks.")
    if st.session_state.settings_notice:
        st.success(st.session_state.settings_notice)
        st.session_state.settings_notice = ""
    section = st.radio("Settings section", ["Rotation rules", "Name mappings", "Import profiles", "Backup & restore"], horizontal=True, key="utilities_section")
    settings = st.session_state.settings
    if section == "Rotation rules":
        render_rotation_rules(settings)
    elif section == "Name mappings":
        render_name_mappings(settings)
    elif section == "Import profiles":
        render_profiles(settings)
    else:
        render_backups(settings)


def main():
    st.set_page_config(page_title="Pediatric Evaluation Matcher", layout="wide", initial_sidebar_state="expanded")
    initialize()
    with st.sidebar:
        st.header("Evaluation Matcher")
        st.caption(f"Version {VERSION}")
        st.selectbox("Rotation to match", ["Ward A", "Peds EM"], key="active_rotation")
        st.radio("Menu", ["Match evaluations", "Utilities"], key="nav")
        st.divider()
        st.write("Current inputs")
        if st.session_state.active_rotation == "Peds EM":
            st.caption(f"Resident schedule: {len(st.session_state.source_payloads['residents'])} file(s)")
            for kind, label in [("resident_shifts", "Resident shift files"), ("faculty_shifts", "Faculty shift files")]:
                st.caption(f"{label}: {len(st.session_state.em_source_payloads[kind])} file(s)")
        else:
            for kind, label in KIND_LABELS.items():
                count = len(st.session_state.source_payloads[kind])
                st.caption(f"{label}: {count} file(s)")
            if st.session_state.manual_teams:
                st.caption(f"Manual team rows: {len(st.session_state.manual_teams)}")
        st.divider()
        if st.session_state.active_rotation == "Peds EM":
            st.caption("Peds EM matches residents and faculty by shared hours on separate resident shifts.")
        else:
            st.caption("Ward A resident-to-resident evaluations use overlapping dates on the same team. Rotation evaluations can be added separately.")
    if st.session_state.get("settings_load_error"):
        st.error(st.session_state.settings_load_error)
        st.info("Open Utilities and restore a valid settings backup or the default settings before matching.")
        if st.session_state.nav != "Utilities":
            st.button("Open Utilities", on_click=go_utilities)
            return
    if st.session_state.nav == "Utilities":
        render_utilities()
    elif st.session_state.active_rotation == "Peds EM":
        render_em_workflow(parse_sources, render_uploader, render_import_summary, choose_period, render_issues, commit_settings)
    else:
        render_workflow()


if __name__ == "__main__":
    main()
