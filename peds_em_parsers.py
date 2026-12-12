"""Read Peds EM shifts and the dated notes that identify rotating residents."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
import hashlib
import io
from pathlib import Path
import re

from parsers import (
    _dashes, _find_columns, _full_date, _issue, _key, _parse_qgenda_calendar,
    _read_or_issue, _result, _source, _text, _value,
)


_DEFAULT_RESIDENT_TASKS = ["Peds Res 6a-3p", "Peds Res 9a-6p", "Peds Res 2p-11p", "Peds Res 5p-2a", "Peds Res 10p-7a"]
_DEFAULT_FACULTY_TASKS = ["Peds Day 6a-2p", "Peds Eve A 2p-10p", "Peds Eve B 3p-11p", "Peds ON 10p-6a"]
_TIME_SUFFIX = re.compile(
    r"^(?P<label>.+?)\s+(?P<sh>\d{1,2})(?::(?P<sm>\d{2}))?\s*(?P<sa>[ap](?:m)?)"
    r"\s*-\s*(?P<eh>\d{1,2})(?::(?P<em>\d{2}))?\s*(?P<ea>[ap](?:m)?)$", re.I,
)
_DATED_NOTE = re.compile(r"^(\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{2}-\d{2})\s+(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:day|sday|nesday|rsday|urday)?\s+)?(.+)$", re.I)
_COLUMNS = {
    "date": {"date", "scheduledate", "shiftdate", "startdate"},
    "staff": {"staff", "staffname", "attending", "attendingname", "faculty", "facultyname", "provider", "person", "name"},
    "task": {"task", "taskname", "shift", "shiftname", "assignment", "duty"},
    "resident": {"resident", "residentname"},
    "notes": {"note", "notes", "comment", "comments", "schedulenote", "schedulenotes"},
}


def _clock_parts(task):
    match = _TIME_SUFFIX.fullmatch(_dashes(task))
    if not match or re.search(r"\d\s*[ap](?:m)?\b", match["label"], re.I):
        return None
    values = []
    for prefix in ("s", "e"):
        hour, minute = int(match[prefix + "h"]), int(match[prefix + "m"] or 0)
        if not 1 <= hour <= 12 or not 0 <= minute <= 59:
            return None
        values.append((hour % 12 + (12 if match[prefix + "a"].lower().startswith("p") else 0)) * 60 + minute)
    if values[0] == values[1]:
        return None
    return _text(match["label"]), values[0], values[1]


def _interval(day, task):
    parts = _clock_parts(task)
    if not day or not parts:
        return None
    start = datetime.combine(day, time()) + timedelta(minutes=parts[1])
    end = datetime.combine(day, time()) + timedelta(minutes=parts[2])
    if end < start:
        end += timedelta(days=1)
    return start, end


def _task_base(task):
    parts = _clock_parts(task)
    return _key(parts[0] if parts else re.split(r"\s+\d", _dashes(task), maxsplit=1)[0])


def _roles(task, configured):
    actual = _clock_parts(task)
    found = set()
    similar = set()
    for role, labels in configured.items():
        for label in labels:
            expected = _clock_parts(label)
            if _task_base(task) == _task_base(label):
                similar.add(role)
            if _key(_dashes(task)) == _key(_dashes(label)):
                found.add(role)
            elif actual and expected and (_key(actual[0]), *actual[1:]) == (_key(expected[0]), *expected[1:]):
                found.add(role)
            elif actual and not re.search(r"\d", _text(label)) and _key(actual[0]) == _key(label):
                found.add(role)
    return found, similar


def _is_local_placeholder(staff, labels):
    name = _key(staff)
    family = r"(?:peds\d*|medpedspeds|medpeds)osr"
    configured = {_key(label) for label in labels}
    return name in configured or bool(re.fullmatch(family, name) and any(re.fullmatch(family, item) for item in configured))


def _is_placeholder(staff, local):
    return local or bool(re.search(r"\b(?:OSR|UPMC)\b", _text(staff), re.I)) or _key(staff) in {"resident", "pedsresident"}


def _simple_note_name(note):
    text = _text(note)
    labelled = re.fullmatch(r"(?:resident(?: name)?|name|schedule note)\s*:\s*(.+)", text, re.I)
    if labelled:
        text = _text(labelled[1])
    if 2 <= len(text.split()) <= 8 and not re.search(r"[\d:;=]", text) and re.fullmatch(r"[\w\s,.'’()\-/]+", text, re.UNICODE):
        return text
    return ""


def _note_name(note, day, staff, task):
    match = _DATED_NOTE.match(_dashes(note))
    if not match or _full_date(match[1]) != day:
        return ""
    prefix = _dashes(staff) + " " + _dashes(task) + " "
    body = match[2]
    return _text(body[len(prefix):]) if body.casefold().startswith(prefix.casefold()) else ""


def _comments(data, filename):
    if Path(filename).suffix.lower() not in {".xlsx", ".xlsm"}:
        return {}
    try:
        import openpyxl
        book = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
        found = {(sheet.title, cell.row, cell.column): cell.comment.text for sheet in book for row in sheet for cell in row if cell.comment}
        book.close()
        return found
    except Exception:
        return {}


def _parse_rows(table, filename, raw):
    header = None
    columns = {}
    for index, row in enumerate(table["rows"][:40]):
        found = _find_columns(row, _COLUMNS)
        if {"date", "task"} <= found.keys() and ({"staff", "resident"} & found.keys()):
            header, columns = index, found
            break
    if header is None:
        return False
    for index, row in enumerate(table["rows"][header + 1:], header + 1):
        if not any(_text(value) for value in row):
            continue
        day = _full_date(_value(row, columns, "date"))
        resident = _text(_value(row, columns, "resident"))
        staff = _text(_value(row, columns, "staff")) or resident
        note = _text(_value(row, columns, "notes"))
        source = _source(filename, table["name"], index + 1)
        raw["records"].append({"attending": staff, "task": _text(_value(row, columns, "task")), "date": day.isoformat() if day else "",
                               "source": source, "source_row": index + 1, "sheet": table["name"], "staff_column": columns.get("staff", columns.get("resident", 0)) + 1,
                               "task_column": columns["task"] + 1, "explicit_resident": resident, "row_note": note})
        if day:
            raw["meta"].setdefault("coverage_dates", []).append(day.isoformat())
        if note:
            raw["meta"].setdefault("schedule_notes", []).append({"text": note, "source": source, "source_row": index + 1})
    return True


def parse_em_schedule(data, filename, settings=None):
    """Recognize resident, faculty, or combined Peds EM QGenda exports.

    Calendar dates identify shift starts. Rotator names come only from the
    exact date, placeholder, and task note, or an explicit row name/comment.
    Roster and rotation filtering belong to the matcher.
    """
    result, raw = _result(), _result()
    rule = (settings or {}).get("rotations", {}).get("Peds EM", {})
    configured = {"resident": rule.get("resident_tasks", _DEFAULT_RESIDENT_TASKS), "faculty": rule.get("faculty_tasks", _DEFAULT_FACULTY_TASKS)}
    local_labels = rule.get("resident_placeholders", ["Peds OSR"])
    comments = _comments(data, filename)
    layouts = []
    for table in _read_or_issue(data, filename, result):
        before = len(raw["records"])
        if _parse_rows(table, filename, raw):
            layouts.append("QGenda row table")
        elif _parse_qgenda_calendar(table["rows"], table["name"], filename, raw):
            layouts.append("QGenda calendar by staff")
            for item in raw["records"][before:]:
                col = re.search(r", column (\d+)$", item["source"])
                item.update(sheet=table["name"], staff_column=int(col[1]) if col else 1, task_column=int(col[1]) + 1 if col else 2)
        elif any(_text(value) for row in table["rows"] for value in row):
            result["issues"].append(_issue("warning", "em_unrecognized_sheet", "Use Calendar By Staff or Date, Staff, Task columns for this schedule.", f"{filename} / {table['name']}"))
    result["issues"].extend(raw["issues"])
    notes = raw["meta"].get("schedule_notes", [])
    notes_by_date = defaultdict(list)
    for item in notes:
        match = _DATED_NOTE.match(_dashes(item["text"]))
        day = _full_date(match[1]) if match else None
        if day:
            notes_by_date[day].append(item)
    records = {}
    ignored_tasks = set()
    unconfigured = set()
    for item in raw["records"]:
        task, staff, source = item["task"], item["attending"], item["source"]
        roles, similar = _roles(task, configured)
        if not roles:
            if similar and not _clock_parts(task):
                result["issues"].append(_issue("error", "em_invalid_shift_time", f"Cannot read an unambiguous start and end time from '{task}'. Use explicit a.m. or p.m. times.", source, staff))
            elif similar:
                unconfigured.add(task)
            else:
                ignored_tasks.add(task)
            continue
        if len(roles) != 1:
            result["issues"].append(_issue("error", "em_ambiguous_task_role", f"Task '{task}' is configured as both a resident and faculty duty.", source, staff))
            continue
        role = next(iter(roles))
        day = _full_date(item["date"])
        span = _interval(day, task)
        if not day or not span:
            result["issues"].append(_issue("error", "em_invalid_shift_date" if not day else "em_invalid_shift_time", "Each matched shift needs an explicit date with a year and valid start/end times in its task label.", source, staff))
            continue
        local = role == "resident" and _is_local_placeholder(staff, local_labels)
        placeholder = role == "resident" and _is_placeholder(staff, local)
        matched_notes = [(entry, _note_name(entry["text"], day, staff, task)) for entry in notes_by_date[day]]
        matched_notes = [(entry, name) for entry, name in matched_notes if name]
        refs = {source}
        note_texts = []
        names = []
        for entry, name in matched_notes:
            refs.add(entry["source"])
            note_texts.append(entry["text"])
            if placeholder:
                names.append(name)
        row_note = item.get("row_note", "")
        if row_note:
            note_texts.append(row_note)
            if placeholder and not _DATED_NOTE.match(_dashes(row_note)):
                simple = _simple_note_name(row_note)
                if simple:
                    names.append(simple)
        for column in {item.get("staff_column", 1), item.get("task_column", 2)}:
            comment = comments.get((item.get("sheet", ""), item["source_row"], column), "")
            if comment:
                note_texts.append(comment)
                comment_source = _source(filename, item["sheet"], item["source_row"], column) + " / cell comment"
                refs.add(comment_source)
                if placeholder:
                    name = _note_name(comment, day, staff, task) if _DATED_NOTE.match(_dashes(comment)) else _simple_note_name(comment)
                    if name:
                        names.append(name)
        explicit = item.get("explicit_resident", "") if role == "resident" else ""
        if explicit and (not placeholder or _key(explicit) != _key(staff)):
            names.append(explicit)
        if not placeholder:
            if staff:
                names.append(staff)
        unique_names = {_key(name): name for name in names if _text(name)}
        codes = []
        if not unique_names:
            codes.append("em_missing_resident_name" if role == "resident" else "em_missing_faculty_name")
        elif len(unique_names) > 1:
            codes.append("em_conflicting_resident_names" if role == "resident" else "em_conflicting_faculty_names")
        person = next(iter(unique_names.values())) if len(unique_names) == 1 else ""
        parts = _clock_parts(task)
        identity = "|".join([day.isoformat(), _key(staff), _key(parts[0]), str(parts[1]), str(parts[2])])
        shift_key = hashlib.sha256(identity.encode()).hexdigest()[:24]
        if codes:
            message = (f"No resident name is recorded for {staff or 'this slot'} on {day.isoformat()}, {task}. Add a dated name correction." if not unique_names else
                       f"Conflicting names are recorded for {staff or 'this slot'} on {day.isoformat()}, {task}: {', '.join(sorted(unique_names.values()))}.")
            if role == "faculty" and not unique_names:
                message = f"No faculty name is recorded on {day.isoformat()}, {task}."
            result["issues"].append({**_issue("warning", codes[0], message, " | ".join(sorted(refs)), staff),
                                     "shift_key": shift_key, "date": day.isoformat(), "role": role})
        record = {"role": role, "person_raw": person, "staff_raw": staff, "task": task, "date": day.isoformat(),
                  "start_datetime": span[0].isoformat(timespec="minutes"), "end_datetime": span[1].isoformat(timespec="minutes"),
                  "shift_key": shift_key, "source": source, "source_row": item["source_row"], "source_refs": sorted(refs),
                  "notes": "\n".join(dict.fromkeys(note_texts)), "needs_review": bool(codes), "review_codes": codes,
                  "is_placeholder": placeholder, "is_local_placeholder": local}
        record_identity = (shift_key, role, person, record["start_datetime"], record["end_datetime"], tuple(codes))
        existing = records.get(record_identity)
        if not existing:
            records[record_identity] = record
        else:
            existing["source_refs"] = sorted(set(existing["source_refs"]) | set(record["source_refs"]))
            existing["notes"] = "\n".join(dict.fromkeys(filter(None, [existing["notes"], record["notes"]])))
    grouped = defaultdict(list)
    for record in records.values():
        grouped[record["shift_key"]].append(record)
    for group in grouped.values():
        names = {_key(row["person_raw"]): row["person_raw"] for row in group if row["person_raw"]}
        if len(names) > 1:
            role = group[0]["role"]
            code = "em_conflicting_resident_names" if role == "resident" else "em_conflicting_faculty_names"
            for record in group:
                record["needs_review"] = True
                record["review_codes"] = sorted(set(record["review_codes"] + [code]))
            result["issues"].append({**_issue("warning", code,
                f"Duplicate shift rows disagree about the person's name on {group[0]['date']}, {group[0]['task']}: {', '.join(sorted(names.values()))}.",
                " | ".join(sorted({ref for row in group for ref in row["source_refs"]})), group[0]["staff_raw"]),
                "shift_key": group[0]["shift_key"], "date": group[0]["date"], "role": role})
    for task in sorted(unconfigured):
        result["issues"].append(_issue("warning", "em_unconfigured_shift_task", f"'{task}' uses a Peds EM task name with hours that are not enabled in Utilities. This duty was not matched.", filename))
    result["records"] = sorted(records.values(), key=lambda row: (row["date"], row["start_datetime"], row["role"], row["staff_raw"], row["task"]))
    counts = Counter(record["role"] for record in result["records"])
    dates = sorted({record["date"] for record in result["records"]})
    role = "combined" if counts["resident"] and counts["faculty"] else "resident" if counts["resident"] else "faculty" if counts["faculty"] else "unknown"
    if not layouts and not any(item["code"] == "unreadable_file" for item in result["issues"]):
        result["issues"].append(_issue("error", "em_unrecognized_format", "No supported QGenda calendar or shift table was found.", filename))
    elif layouts and not records:
        result["issues"].append(_issue("warning", "em_no_enabled_tasks", "No enabled Peds EM resident or faculty tasks were recognized. Check the task labels in Utilities.", filename))
    result["meta"] = {"filename": filename, "layout": ", ".join(dict.fromkeys(layouts)), "record_count": len(records),
                      "role_counts": {"resident": counts["resident"], "faculty": counts["faculty"]}, "detected_role": role,
                      "coverage_dates": sorted(set(raw["meta"].get("coverage_dates", []))), "assignment_dates": dates,
                      "date_start": min(dates, default=""), "date_end": max(dates, default=""),
                      "schedule_notes": notes, "ignored_tasks": sorted(ignored_tasks), "unconfigured_tasks": sorted(unconfigured),
                      "unresolved_resident_shifts": [row for row in result["records"] if row["role"] == "resident" and row["needs_review"]]}
    return result
