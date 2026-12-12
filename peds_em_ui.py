"""Peds EM uploads, review, and editable matching rules."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo
import hashlib
import json

import pandas as pd
import streamlit as st

from config import FACULTY_DIRECTIONS, VERSION


EM_STEPS = ["1. Resident schedule", "2. Resident shifts", "3. Faculty shifts", "4. Review & export"]
EM_UPLOAD_LABELS = {"resident_shifts": "Resident shift files", "faculty_shifts": "Faculty shift files"}


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _key(value):
    return " ".join(str(value or "").casefold().split())


def _lines(value):
    return list(dict.fromkeys(line.strip() for line in value.splitlines() if line.strip()))


def _date_label(value):
    try:
        return datetime.fromisoformat(str(value)).strftime("%b %d, %Y")
    except (TypeError, ValueError):
        return str(value or "Date needed")


def initialize_em():
    defaults = {
        "em_workflow_step": 0,
        "em_source_payloads": {"resident_shifts": [], "faculty_shifts": []},
        "em_upload_revisions": {"resident_shifts": 0, "faculty_shifts": 0},
        "em_decisions": {},
        "em_decisions_signature": "",
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def _go_step(step):
    st.session_state.em_workflow_step = step


def _capture_upload(kind, widget_key):
    st.session_state.em_source_payloads[kind] = [
        {"name": item.name, "data": item.getvalue(), "sha256": _hash(item.getvalue())}
        for item in st.session_state.get(widget_key, [])
    ]


def _clear_uploads(kind):
    st.session_state.em_source_payloads[kind] = []
    st.session_state.em_upload_revisions[kind] += 1


def render_em_uploader(kind):
    widget_key = f"em_upload_{kind}_{st.session_state.em_upload_revisions[kind]}"
    st.file_uploader(
        EM_UPLOAD_LABELS[kind], type=["xlsx", "csv"], accept_multiple_files=True,
        key=widget_key, on_change=_capture_upload, args=(kind, widget_key),
        help="Upload Calendar By Staff exports or a Date, Staff, Task table. The app identifies resident and faculty duties from their task labels.",
    )
    loaded = st.session_state.em_source_payloads[kind]
    if loaded:
        st.caption("Loaded: " + ", ".join(item["name"] for item in loaded))
        st.button("Clear loaded shift files", key=f"em_clear_{kind}", on_click=_clear_uploads, args=(kind,))


def parse_em_sources():
    """Use task content in either upload slot and retain conflicting variants."""
    from peds_em_parsers import parse_em_schedule

    combined = {"records": [], "issues": [], "meta": {"files": [], "schedule_notes": []}}
    seen_files, records, issue_keys, notes = set(), {}, set(), {}
    for kind, payloads in st.session_state.em_source_payloads.items():
        for payload in payloads:
            if payload["sha256"] in seen_files:
                continue
            seen_files.add(payload["sha256"])
            try:
                parsed = parse_em_schedule(payload["data"], payload["name"], st.session_state.settings)
            except Exception as exc:
                parsed = {"records": [], "meta": {}, "issues": [{
                    "severity": "error", "code": "em_import_failed", "person": "",
                    "message": f"Could not read this file: {exc}", "source": payload["name"],
                }]}
            file_meta = {**parsed.get("meta", {}), "filename": payload["name"], "upload_kind": kind}
            file_meta.setdefault("role_counts", dict(Counter(row.get("role", "") for row in parsed.get("records", []))))
            combined["meta"]["files"].append(file_meta)
            for original in parsed.get("records", []):
                row = deepcopy(original)
                identity = tuple(str(row.get(key, "")) for key in (
                    "shift_key", "role", "person_raw", "start_datetime", "end_datetime", "task", "staff_raw",
                ))
                refs = set(row.get("source_refs", []))
                if row.get("source"):
                    refs.add(row["source"])
                row["source_refs"] = sorted(refs)
                if identity in records:
                    previous = records[identity]
                    previous["source_refs"] = sorted(set(previous.get("source_refs", [])) | refs)
                    previous["needs_review"] = bool(previous.get("needs_review") or row.get("needs_review"))
                else:
                    records[identity] = row
            for item in parsed.get("issues", []):
                identity = tuple(str(item.get(key, "")) for key in ("severity", "code", "person", "message", "source"))
                if identity not in issue_keys:
                    combined["issues"].append(item)
                    issue_keys.add(identity)
            for item in parsed.get("meta", {}).get("schedule_notes", []):
                if isinstance(item, dict):
                    notes[(item.get("text", ""), item.get("source", ""))] = item
    combined["records"] = list(records.values())
    combined["meta"]["schedule_notes"] = list(notes.values())
    combined["meta"]["role_counts"] = dict(Counter(row.get("role", "") for row in combined["records"]))
    combined["meta"]["assignment_dates"] = sorted({row["date"] for row in combined["records"] if row.get("date")})
    combined["meta"]["coverage_dates"] = sorted({value for meta in combined["meta"]["files"] for value in meta.get("coverage_dates", [])})
    return combined


def render_em_import_summary(shifts, render_issues):
    records = shifts.get("records", [])
    counts = shifts.get("meta", {}).get("role_counts", {})
    if records:
        st.success(f"Recognized {counts.get('resident', 0):,} resident shifts and {counts.get('faculty', 0):,} faculty shifts across the loaded files.")
        st.caption("Repeated shifts from combined exports are counted once. The resident rotation schedule determines which residents and dates belong in this run.")
    elif shifts.get("meta", {}).get("files"):
        st.warning("No Peds EM shifts were recognized. Check the file and the Peds EM task labels in Utilities.")
    file_rows = []
    for item in shifts.get("meta", {}).get("files", []):
        roles = item.get("role_counts", {})
        file_rows.append({"File": item.get("filename", ""), "Resident shifts": roles.get("resident", 0), "Faculty shifts": roles.get("faculty", 0)})
    if file_rows:
        with st.expander("Recognized file contents"):
            st.dataframe(pd.DataFrame(file_rows), hide_index=True, use_container_width=True)
    render_issues(shifts.get("issues", []), expanded=not bool(records))
    if records:
        with st.expander("Preview shift names and hours"):
            columns = ["role", "date", "person_raw", "staff_raw", "task", "start_datetime", "end_datetime", "source"]
            frame = pd.DataFrame(records)
            st.dataframe(frame[[column for column in columns if column in frame]], hide_index=True, use_container_width=True)


def _roster(residents):
    return sorted({name for name in residents.get("meta", {}).get("roster", []) if name} or
                  {row.get("resident", "") for row in residents.get("records", []) if row.get("resident")})


def _eligible_residents(residents, day, rule):
    aliases = {_key(value) for value in rule.get("rotation_aliases", [])}
    return sorted({row.get("resident", "") for row in residents.get("records", [])
                   if row.get("resident") and _key(row.get("rotation")) in aliases
                   and str(row.get("start_date", "")) <= day <= str(row.get("end_date", ""))})


def render_em_name_corrections(residents, shifts, commit_settings):
    rule = st.session_state.settings["rotations"]["Peds EM"]
    corrections = rule.get("resident_shift_overrides", {})
    start, end = st.session_state.get("em_period_start"), st.session_state.get("em_period_end")
    candidates = {}
    for row in shifts.get("records", []):
        if row.get("role") != "resident" or not row.get("shift_key"):
            continue
        if start and end and not (start <= str(row.get("date", "")) <= end):
            continue
        if not row.get("is_local_placeholder") and row["shift_key"] not in corrections:
            continue
        if not row.get("person_raw") or row.get("needs_review") or row["shift_key"] in corrections:
            candidates[row["shift_key"]] = row
    if not candidates:
        return
    unanswered = [key for key, row in candidates.items() if key not in corrections and (not row.get("person_raw") or row.get("needs_review"))]
    with st.expander(f"Resident names to confirm ({len(unanswered)})", expanded=bool(unanswered)):
        st.caption("Choose a resident for this date and shift only. This does not rename Peds OSR on other dates.")
        rows = [{"Date": row.get("date", ""), "Shift": row.get("task", ""), "Name in source": row.get("person_raw") or "Not named",
                 "Saved correction": corrections.get(key, "")} for key, row in candidates.items()]
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
        if not _roster(residents):
            st.info("Load the resident rotation schedule before assigning these names.")
            return
        keys = sorted(candidates, key=lambda key: (candidates[key].get("date", ""), candidates[key].get("task", ""), candidates[key].get("staff_raw", "")))
        selected = st.selectbox(
            "Shift to correct", keys,
            format_func=lambda key: f"{_date_label(candidates[key].get('date'))}: {candidates[key].get('task', '')} ({candidates[key].get('staff_raw', '')})",
            key=f"em_correction_shift_{st.session_state.settings_revision}",
        )
        row = candidates[selected]
        eligible = _eligible_residents(residents, row.get("date", ""), rule)
        if not eligible:
            st.warning("No resident is scheduled for Peds EM on this date in the master schedule. Check the rotation dates before assigning a name.")
        names = eligible or _roster(residents)
        previous = corrections.get(selected, "")
        if previous and previous not in names:
            names = [previous] + names
        with st.form(f"em_name_correction_{selected}_{st.session_state.settings_revision}"):
            name = st.selectbox("Resident for this shift", [""] + names,
                                index=names.index(previous) + 1 if previous in names else 0,
                                format_func=lambda value: value or "Choose a resident")
            save = st.form_submit_button("Save shift name", type="primary")
            remove = st.form_submit_button("Remove saved correction", disabled=selected not in corrections)
        if save or remove:
            if save and not name:
                st.error("Choose the resident who worked this shift.")
            else:
                candidate = deepcopy(st.session_state.settings)
                saved = candidate["rotations"]["Peds EM"].setdefault("resident_shift_overrides", {})
                if remove:
                    saved.pop(selected, None)
                else:
                    saved[selected] = name
                if commit_settings(candidate, "Peds EM shift name saved." if save else "Peds EM shift correction removed."):
                    st.rerun()


def em_source_signature(settings):
    payload = {
        "app_version": VERSION,
        "roster": [(item["name"], item["sha256"]) for item in st.session_state.source_payloads.get("residents", [])],
        "roster_profiles": {key: value for key, value in st.session_state.source_profiles.items() if key.startswith("residents:")},
        "shift_sources": {kind: [(item["name"], item["sha256"]) for item in files] for kind, files in st.session_state.em_source_payloads.items()},
        "rule": settings["rotations"]["Peds EM"],
        "name_aliases": settings.get("name_aliases", {}),
        "start": st.session_state.get("em_period_start"), "end": st.session_state.get("em_period_end"),
        "block": st.session_state.get("em_selected_block"),
    }
    return _hash(json.dumps(payload, sort_keys=True, default=str).encode())


def render_em_review(residents, shifts, render_issues, commit_settings):
    from peds_em_matching import match_peds_em
    from em_export import build_em_excel, build_em_assignment_csv, build_em_overlap_csv

    st.subheader("Review Peds EM assignments")
    if not residents.get("records"):
        st.info("Load the resident rotation schedule first.")
        return
    start, end = st.session_state.get("em_period_start"), st.session_state.get("em_period_end")
    if not start or not end:
        st.info("Choose the block and dates in the Resident schedule step.")
        return
    counts = shifts.get("meta", {}).get("role_counts", {})
    if not counts.get("resident") or not counts.get("faculty"):
        st.warning("Both resident and faculty shifts are needed. A combined export can supply both.")
    settings = st.session_state.settings
    rule = settings["rotations"]["Peds EM"]
    signature = em_source_signature(settings)
    if st.session_state.em_decisions_signature != signature:
        previous = bool(st.session_state.em_decisions_signature)
        st.session_state.em_decisions = {}
        st.session_state.em_decisions_signature = signature
        if previous:
            st.info("The Peds EM schedules or matching rules changed. Assignments were recalculated and previous selections and notes were reset.")
    result = match_peds_em(residents, shifts, settings, start, end, st.session_state.get("em_selected_block", ""))
    st.session_state.em_latest_result = result
    matches = result.get("matches", [])
    for row in matches:
        st.session_state.em_decisions.setdefault(row["match_id"], {"include": row.get("status") == "Suggested", "notes": ""})
    stats = result.get("stats", {})
    columns = st.columns(4)
    columns[0].metric("Residents", stats.get("resident_count", 0))
    columns[1].metric("Resident-attending pairs", stats.get("unique_pairs", 0))
    columns[2].metric("Evaluation assignments", len(matches))
    columns[3].metric("Resident shifts to identify", stats.get("unresolved_resident_shift_count", 0))
    st.caption(f"A pair needs at least {rule.get('min_shared_shifts', 2)} separate resident shifts with at least {rule.get('min_overlap_minutes', 1)} minute(s) of overlap per shift. Overnight hours include the following morning.")
    if any(item.get("severity") in {"warning", "error"} for item in result.get("issues", [])):
        st.warning("Some schedule information needs review. Supported matches remain selected. Rows marked Needs review start unchecked.")
    render_em_name_corrections(residents, shifts, commit_settings)
    render_issues(result.get("issues", []), expanded=False)
    if matches:
        left, middle, right = st.columns([2, 2, 2])
        with left:
            directions = st.multiselect("Evaluation direction", list(dict.fromkeys(row["evaluation_direction"] for row in matches)),
                                        default=list(dict.fromkeys(row["evaluation_direction"] for row in matches)), key=f"em_direction_{signature}")
        with middle:
            resident_filter = st.multiselect("Resident", sorted({row["resident"] for row in matches}), key=f"em_resident_filter_{signature}")
        with right:
            attending_filter = st.multiselect("Attending", sorted({row["attending"] for row in matches}), key=f"em_attending_filter_{signature}")
        visible = [row for row in matches if row["evaluation_direction"] in directions
                   and (not resident_filter or row["resident"] in resident_filter)
                   and (not attending_filter or row["attending"] in attending_filter)]
        rows = []
        for row in visible:
            decision = st.session_state.em_decisions[row["match_id"]]
            rows.append({"match_id": row["match_id"], "Include": bool(decision["include"]), "Evaluator": row["evaluator"],
                         "Person to evaluate": row["evaluatee"], "Direction": row["evaluation_direction"],
                         "Shared shifts": row.get("shared_shifts"), "Status": row.get("status", ""), "Notes": decision.get("notes", "")})
        if rows:
            filter_hash = _hash(json.dumps([directions, resident_filter, attending_filter]).encode())[:10]
            edited = st.data_editor(pd.DataFrame(rows), hide_index=True, use_container_width=True,
                                    disabled=["match_id", "Evaluator", "Person to evaluate", "Direction", "Shared shifts", "Status"],
                                    column_config={"match_id": None, "Include": st.column_config.CheckboxColumn("Include"), "Shared shifts": st.column_config.NumberColumn("Shared shifts", format="%d")},
                                    key=f"em_review_editor_{signature}_{filter_hash}")
            for row in edited.to_dict("records"):
                st.session_state.em_decisions[row["match_id"]] = {"include": bool(row["Include"]), "notes": str(row.get("Notes") or "")}
        else:
            st.info("No assignments match these filters.")
    else:
        st.info("No resident-attending pairs meet the current matching rules.")
    selected_count = sum(st.session_state.em_decisions[row["match_id"]]["include"] for row in matches)
    st.caption(f"{selected_count} assignments selected for export. Filters change the view. Include controls the exported rows.")
    with st.expander("Shift overlap details"):
        if result.get("evidence"):
            st.dataframe(pd.DataFrame(result["evidence"]), hide_index=True, use_container_width=True)
        else:
            st.write("No shared hours were found.")
    with st.expander("Coverage and pairs below the minimum"):
        if result.get("coverage"):
            st.dataframe(pd.DataFrame(result["coverage"]), hide_index=True, use_container_width=True)
        if result.get("excluded_pairs"):
            st.write("These pairs do not meet the shared-shift minimum.")
            st.dataframe(pd.DataFrame(result["excluded_pairs"]), hide_index=True, use_container_width=True)
    run_info = {
        "rotation": "Peds EM", "block": st.session_state.get("em_selected_block", ""),
        "period_start": start, "period_end": end,
        "generated_at": datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="seconds"),
        "input_signature": signature,
        "sources": [{"kind": "residents", "name": row["name"], "sha256": row["sha256"]} for row in st.session_state.source_payloads.get("residents", [])]
                   + [{"kind": kind, "name": row["name"], "sha256": row["sha256"]} for kind, files in st.session_state.em_source_payloads.items() for row in files],
    }
    st.subheader("Download Peds EM assignments")
    st.caption("The Excel file has two simple lists: residents evaluate faculty, and faculty evaluate residents. Each row contains the rotation and the two names.")
    filename = f"Peds_EM_Evaluations_{start}_to_{end}"
    try:
        workbook = build_em_excel(result, run_info, settings, st.session_state.em_decisions)
        st.download_button("Download Peds EM Excel", workbook, file_name=filename + ".xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type="primary", use_container_width=True)
        with st.expander("Additional downloads"):
            left, right = st.columns(2)
            left.download_button("Download assignment CSV", build_em_assignment_csv(result, st.session_state.em_decisions), file_name=filename + ".csv", mime="text/csv", use_container_width=True)
            right.download_button("Download shift overlap CSV", build_em_overlap_csv(result), file_name=filename + "_Overlap.csv", mime="text/csv", use_container_width=True)
    except Exception as exc:
        st.error(f"The Peds EM download could not be prepared: {exc}")


def render_em_workflow(parse_sources, render_uploader, render_import_summary, choose_period, render_issues, commit_settings):
    initialize_em()
    residents = parse_sources("residents")
    shifts = parse_em_sources()
    st.title("Peds EM Evaluation Matcher")
    st.caption("Match residents and faculty by shared shift hours, including overnight shifts.")
    if st.session_state.settings_notice:
        st.success(st.session_state.settings_notice)
        st.session_state.settings_notice = ""
    step = st.session_state.em_workflow_step
    for index, column in enumerate(st.columns(4)):
        column.button(EM_STEPS[index], key=f"em_step_{index}", type="primary" if index == step else "secondary", use_container_width=True, on_click=_go_step, args=(index,))
    if step and st.session_state.get("em_period_start"):
        st.write(f"{st.session_state.get('em_selected_block', 'Selected period')}: {_date_label(st.session_state.em_period_start)} to {_date_label(st.session_state.em_period_end)}")
    if not st.session_state.settings["rotations"]["Peds EM"].get("enabled", True):
        st.warning("Peds EM is disabled in Utilities. Enable it before preparing assignments.")
        return
    if step == 0:
        st.subheader("Upload the resident rotation schedule")
        st.write("Use the full resident schedule to identify your residents, their Peds EM dates, and the evaluation block. A schedule already loaded for Ward A is available here.")
        render_uploader("residents", "Resident schedule", "Upload the full resident rotation schedule CSV or XLSX.")
        residents = parse_sources("residents")
        render_import_summary(residents, "residents")
        if residents.get("records"):
            choose_period(residents, prefix="em_")
            st.button("Continue to resident shifts", type="primary", on_click=_go_step, args=(1,), disabled=not bool(st.session_state.get("em_period_start")))
    elif step in {1, 2}:
        kind = "resident_shifts" if step == 1 else "faculty_shifts"
        st.subheader("Upload the resident QGenda shifts" if step == 1 else "Upload the faculty QGenda shifts")
        st.write("The app reads the dated Schedule Notes to identify residents listed as Peds OSR." if step == 1 else "Use the faculty export for the same block. Include the following morning so the final overnight resident shift can be matched.")
        st.caption("Task labels identify the file contents. A combined export can provide both resident and faculty shifts, whichever upload step you use.")
        render_em_uploader(kind)
        shifts = parse_em_sources()
        render_em_import_summary(shifts, render_issues)
        render_em_name_corrections(residents, shifts, commit_settings)
        if step == 1:
            st.button("Continue to faculty shifts", type="primary", on_click=_go_step, args=(2,))
        else:
            counts = shifts.get("meta", {}).get("role_counts", {})
            if counts.get("faculty"):
                st.caption("Faculty duties are available in the loaded files. An additional copy is not required.")
            st.button("Review Peds EM assignments", type="primary", on_click=_go_step, args=(3,))
    else:
        render_em_review(residents, shifts, render_issues, commit_settings)


def render_em_rules(settings, commit_settings):
    rule = deepcopy(settings["rotations"]["Peds EM"])
    with st.form(f"em_rules_{st.session_state.settings_revision}"):
        enabled = st.checkbox("Enable Peds EM matching", value=rule.get("enabled", True))
        aliases = st.text_area("Peds EM names in the resident schedule", "\n".join(rule.get("rotation_aliases", [])))
        left, right = st.columns(2)
        with left:
            resident_tasks = st.text_area("Peds EM resident QGenda tasks", "\n".join(rule.get("resident_tasks", [])))
        with right:
            faculty_tasks = st.text_area("Peds EM faculty QGenda tasks", "\n".join(rule.get("faculty_tasks", [])))
        placeholders = st.text_area("Resident placeholders that use Schedule Notes", "\n".join(rule.get("resident_placeholders", [])),
                                    help="These are role labels such as Peds OSR. A resident is identified from a note for the exact date and shift, or a saved shift correction.")
        minimum = st.number_input("Minimum shared resident shifts", min_value=1, max_value=366, value=int(rule.get("min_shared_shifts", 2)), step=1,
                                  help="Emma's rule is more than once together, so the initial setting is two separate resident shifts. Duplicate exports count once.")
        minutes = st.number_input("Minimum overlapping minutes per shared shift", min_value=1, max_value=1440, value=int(rule.get("min_overlap_minutes", 1)), step=1,
                                  help="The initial setting accepts any positive overlap of at least one minute. Meeting only at the exact handoff time does not count.")
        directions = st.multiselect("Peds EM evaluation directions", list(FACULTY_DIRECTIONS), default=rule.get("directions", list(FACULTY_DIRECTIONS)))
        st.caption("Shift times come from the QGenda task labels. Overnight duties continue into the next date. Peds EM has no resident-to-resident evaluation rule in this version.")
        submitted = st.form_submit_button("Save Peds EM rules", type="primary")
    if submitted:
        candidate = deepcopy(settings)
        candidate["rotations"]["Peds EM"].update({"enabled": enabled, "rotation_aliases": _lines(aliases),
                                                 "resident_tasks": _lines(resident_tasks), "faculty_tasks": _lines(faculty_tasks),
                                                 "resident_placeholders": _lines(placeholders), "min_shared_shifts": int(minimum),
                                                 "min_overlap_minutes": int(minutes), "directions": directions})
        if commit_settings(candidate, "Peds EM rules saved."):
            st.rerun()
