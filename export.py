"""Fill the packaged Excel template with reviewed assignment rows.

All cell values are written as literal values. Uploaded names and notes cannot
become spreadsheet formulas. The template supplies workbook formatting.
"""
from __future__ import annotations

from copy import deepcopy
import csv
from datetime import date, datetime
import io
import json
import math
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile
from zoneinfo import ZoneInfo

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
ET.register_namespace("x", NS)
ET.register_namespace("r", REL)

RESIDENT_FACULTY_SHEET = "Residents evaluate faculty"
FACULTY_RESIDENT_SHEET = "Faculty evaluate residents"
PEER_SHEET = "Residents evaluate residents"
REVIEW_SHEET = "Needs review"
FACULTY_DETAIL_SHEET = "Match detail"
PEER_DETAIL_SHEET = "Peer match detail"
COVERAGE_SHEET = "Coverage"
SETTINGS_SHEET = "Run settings"
ASSIGNMENT_SHEETS = (RESIDENT_FACULTY_SHEET, FACULTY_RESIDENT_SHEET, PEER_SHEET)
SIMPLE_SHEETS = list(ASSIGNMENT_SHEETS)
SIMPLE_HEADERS = [
    ["Rotation", "Team", "Resident", "Attending to evaluate"],
    ["Rotation", "Team", "Attending", "Resident to evaluate"],
    ["Rotation", "Team", "Resident", "Resident to evaluate"],
]
SHEETS = [
    *ASSIGNMENT_SHEETS, REVIEW_SHEET, FACULTY_DETAIL_SHEET,
    PEER_DETAIL_SHEET, COVERAGE_SHEET, SETTINGS_SHEET,
]
HEADERS = [
    ["Rotation", "Team", "Resident", "Attending to evaluate", "Shared scheduled days", "Match reason", "Status", "Entered", "Notes"],
    ["Rotation", "Team", "Attending", "Resident to evaluate", "Shared scheduled days", "Match reason", "Status", "Entered", "Notes"],
    ["Rotation", "Team", "Resident evaluator", "Resident to evaluate", "Shared scheduled days", "Match reason", "Status", "Entered", "Notes"],
    ["Severity", "Person", "Issue", "Source", "Code"],
    ["Resident", "Attending", "Team", "Date", "Task or rule", "Resident source", "Team source", "QGenda source"],
    ["Resident evaluator", "Resident to evaluate", "Team", "Date", "Match rule", "Evaluator rotation source", "Evaluatee rotation source", "Evaluator team source", "Evaluatee team source"],
    ["Resident", "Ward A days", "Team assigned days", "Missing team days", "Missing attending days", "Faculty status", "Peer status", "Notes"],
    ["Setting", "Value"],
]


def _tag(name):
    return "{" + NS + "}" + name


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return "\n".join(_text(x) for x in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return str(value)


def _selected(match, decisions):
    default = match.get("status") == "Suggested"
    decision = (decisions or {}).get(match.get("match_id", ""), {})
    return bool(decision.get("include", default)), str(decision.get("notes", ""))


def _source(row, *keys):
    for key in keys:
        if row.get(key):
            return _text(row[key])
    return ""


def _people(match):
    direction = match.get("evaluation_direction", "Resident evaluates faculty")
    if direction == "Faculty evaluates resident":
        default_evaluator, default_evaluatee = match.get("attending", ""), match.get("resident", "")
    elif direction == "Resident evaluates resident":
        default_evaluator, default_evaluatee = match.get("resident", ""), match.get("peer_resident", "")
    else:
        default_evaluator, default_evaluatee = match.get("resident", ""), match.get("attending", "")
    return match.get("evaluator") or default_evaluator, match.get("evaluatee") or default_evaluatee


def _day(value):
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return value


def _generated_label(value):
    if not value:
        return ""
    try:
        stamp = datetime.fromisoformat(str(value))
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(ZoneInfo("America/New_York"))
        return stamp.strftime("%b %d, %Y at %I:%M %p %Z").strip()
    except ValueError:
        return str(value)


def _period_label(run_info):
    start, end = _day(run_info.get("period_start")), _day(run_info.get("period_end"))

    def label(value, year=True):
        if isinstance(value, (date, datetime)):
            return f"{value:%b} {value.day}" + (f", {value.year}" if year else "")
        return _text(value)

    if start and end:
        if start == end:
            dates = label(start)
        else:
            same_year = isinstance(start, (date, datetime)) and isinstance(end, (date, datetime)) and start.year == end.year
            dates = label(start, not same_year) + " to " + label(end)
    else:
        dates = label(start or end)
    return " | ".join(part for part in [str(run_info.get("block", "") or ""), dates] if part)


def to_simple_workbook_data(result, run_info, settings, decisions=None):
    """Return the selected assignments without the supporting report columns."""
    sheets = {name: [] for name in SIMPLE_SHEETS}
    withheld = {name: 0 for name in SIMPLE_SHEETS}
    targets = {
        "Resident evaluates faculty": RESIDENT_FACULTY_SHEET,
        "Faculty evaluates resident": FACULTY_RESIDENT_SHEET,
        "Resident evaluates resident": PEER_SHEET,
    }
    for match in result.get("matches", []):
        target = targets.get(match.get("evaluation_direction"), RESIDENT_FACULTY_SHEET)
        include, _ = _selected(match, decisions)
        if not include:
            if match.get("status") == "Needs review":
                withheld[target] += 1
            continue
        evaluator, evaluatee = _people(match)
        sheets[target].append([match.get("rotation", "Ward A"), match.get("team", ""), evaluator, evaluatee])
    for name in SIMPLE_SHEETS:
        sheets[name].sort(key=lambda row: tuple(_text(row[index]).casefold() for index in (1, 2, 3)))

    period = _period_label(run_info)
    incomplete = result.get("stats", {}).get("all_required_coverage_known") is False or any(
        item.get("severity") in {"warning", "error"} for item in result.get("issues", [])
    )
    notes = {}
    for name in SIMPLE_SHEETS:
        if withheld[name]:
            count = withheld[name]
            caution = f"{count} more {'assignment needs' if count == 1 else 'assignments need'} review in the app."
        elif incomplete:
            caution = "Some schedule dates or names still need review in the app."
        else:
            caution = ""
        notes[name] = "\n".join(part for part in (period, caution) if part)
    sheets["_subtitle"] = period
    sheets["_notes"] = notes
    return sheets


def to_workbook_data(result, run_info, settings, decisions=None):
    """Return display rows, also used by the standalone workbook renderer."""
    sheets = {name: [] for name in SHEETS}
    notes = []
    selected_count = 0
    for match in result.get("matches", []):
        include, note = _selected(match, decisions)
        evaluator, evaluatee = _people(match)
        direction = match.get("evaluation_direction", "Resident evaluates faculty")
        if not include:
            exposure = f" {match['shared_days']} shared scheduled days." if match.get("shared_days") is not None else " Fixed assignment rule."
            notes.append(["Review" if match.get("status") == "Needs review" else "Info", evaluator,
                          f"Assignment not selected. {direction}: {evaluator} evaluates {evaluatee}.{exposure} {match.get('reason', '')}" + (f" Note: {note}" if note else ""),
                          _text(match.get("source_refs", "")), "assignment_not_selected"])
            continue
        selected_count += 1
        common = [match.get("rotation", "Ward A"), match.get("team", "")]
        target = {
            "Resident evaluates faculty": RESIDENT_FACULTY_SHEET,
            "Faculty evaluates resident": FACULTY_RESIDENT_SHEET,
            "Resident evaluates resident": PEER_SHEET,
        }.get(direction, RESIDENT_FACULTY_SHEET)
        sheets[target].append(common + [evaluator, evaluatee] + [match.get("shared_days"), match.get("reason", ""), match.get("status", ""), "", note])
    for issue in result.get("issues", []):
        if issue.get("severity") == "info":
            continue
        sheets[REVIEW_SHEET].append([str(issue.get("severity", "warning")).capitalize(), issue.get("person", ""), issue.get("message", ""), issue.get("source", ""), issue.get("code", "")])
    sheets[REVIEW_SHEET].extend(notes)
    seen = set()
    for row in result.get("evidence", []):
        day = _day(row.get("date", ""))
        reason = row.get("qgenda_task", row.get("task", row.get("reason", "")))
        if row.get("qualifies_for_match") is False:
            reason = str(reason) + " (below minimum shared days)"
        values = [row.get("resident", ""), row.get("attending", ""), row.get("team", ""), day, reason,
                  _source(row, "resident_source", "resident_sources", "rotation_source", "rotation_sources"),
                  _source(row, "team_source", "team_sources"), _source(row, "qgenda_source", "qgenda_sources", "attending_source", "source")]
        key = tuple(_text(x) for x in values)
        if key not in seen:
            sheets[FACULTY_DETAIL_SHEET].append(values)
            seen.add(key)
    seen = set()
    for row in result.get("peer_evidence", []):
        reason = row.get("reason", "Same team on overlapping Ward A dates")
        if row.get("qualifies_for_match") is False:
            reason = str(reason) + " (below minimum peer shared days)"
        values = [row.get("evaluator", ""), row.get("evaluatee", ""), row.get("team", ""), _day(row.get("date", "")), reason,
                  _source(row, "evaluator_rotation_source"), _source(row, "evaluatee_rotation_source"),
                  _source(row, "evaluator_team_source"), _source(row, "evaluatee_team_source")]
        key = tuple(_text(x) for x in values)
        if key not in seen:
            sheets[PEER_DETAIL_SHEET].append(values)
            seen.add(key)
    for row in result.get("coverage", []):
        missing_team = row.get("missing_team_dates", [])
        missing_qgenda = row.get("missing_qgenda_dates", [])
        conflict = row.get("conflicting_team_dates", [])
        details = []
        if row.get("shift") == "Night":
            details.append("Night coverage: " + str(row.get("teams", "")))
        if missing_team:
            details.append("Missing team: " + ", ".join(map(str, missing_team)))
        if missing_qgenda:
            details.append("Missing attending: " + ", ".join(map(str, missing_qgenda)))
        if conflict:
            details.append("Conflicting teams: " + ", ".join(map(str, conflict)))
        if row.get("unresolved_faculty_dates"):
            details.append("Faculty names need review: " + ", ".join(row["unresolved_faculty_dates"]))
        if row.get("conflicting_qgenda_dates"):
            details.append("Multiple attendings need review: " + ", ".join(row["conflicting_qgenda_dates"]))
        if row.get("excluded_rotation_dates"):
            details.append("Overlapping rotations need review: " + ", ".join(row["excluded_rotation_dates"]))
        if row.get("unresolved_peer_dates"):
            details.append("Peer names need review: " + ", ".join(row["unresolved_peer_dates"]))
        missing_attending = len(missing_qgenda) if row.get("team_days") else "Team needed"
        sheets[COVERAGE_SHEET].append([row.get("resident", ""), row.get("rotation_days", ""), row.get("team_days", ""), len(missing_team), missing_attending,
                                      row.get("faculty_status", row.get("status", "")), row.get("peer_status", ""), "\n".join(details)])
    rule = settings.get("rotations", {}).get("Ward A", {})
    rows = sheets[SETTINGS_SHEET]
    rows.extend([
        ["Purpose", "Assignment worksheet for manual entry into New Innovations"],
        ["Rotation", "Ward A"],
        ["Block", run_info.get("block", "")],
        ["Period start", run_info.get("period_start", "")],
        ["Period end", run_info.get("period_end", "")],
        ["Generated", _generated_label(run_info.get("generated_at", ""))],
        ["Selected assignment rows", selected_count],
        ["Workbook view", run_info.get("view_mode", "Selected assignments")],
        ["Coverage complete", "Yes" if result.get("stats", {}).get("all_required_coverage_known") else "No. See Needs review and Coverage."],
        ["Missing attending dates", "Known matches remain selected when only other QGenda dates are missing. Missing dates remain in Needs review and Coverage. No attending is inferred for an uncovered date."],
        ["Minimum daytime faculty shared days", rule.get("min_overlap_days", 1)],
        ["Minimum daytime peer shared days", rule.get("peer_min_overlap_days", 1)],
        ["Minimum-day rule", "Prototype setting. Ward A minimum exposure has not been specified by the program."],
        ["Blue Team tasks", ", ".join(rule.get("tasks", {}).get("Blue", []))],
        ["White Team tasks", ", ".join(rule.get("tasks", {}).get("White", []))],
        ["Excluded task labels", ", ".join(rule.get("ignored_tasks", []))],
        ["Daytime weekend setting", "Exclude weekends" if rule.get("exclude_weekends") else "Include weekends within dated rotation and team assignments"],
        ["Daytime exposure definition", "Intersection of rotation dates, team dates, selected period, and attending dates. Clinic and weekend notes do not establish daily attendance and are not applied as exclusions."],
        ["Daytime peer exposure definition", "Intersection of both residents' Ward A dates and valid assignments to the same team within the selected period. QGenda coverage does not determine peer matches. Clinic and weekend notes are not applied as date exclusions."],
        ["Peer pairing rule", "Each qualifying resident evaluates the other resident. Both directions are listed, self-evaluations are excluded, and duplicate dates count once. Residents on different teams or without overlapping dates are not matched."],
        ["Fixed assignment rule", "White Team fixed assignments are policy-based and do not require shared QGenda dates. Shared-day count is blank when no schedule overlap exists."],
        ["Identity matching", "Exact normalized names and saved aliases. Short or ambiguous names remain for review."],
        ["Scope", "Ward A Rounders 1 and 2, configured hospitalist night call, and resident evaluations of residents on the same team. Rounder 3 and rotation evaluations are outside this version."],
    ])
    night_rule = rule.get("night_call", {})
    if night_rule:
        rows.extend([
            ["Night call enabled", "Yes" if night_rule.get("enabled", True) else "No"],
            ["Night rotation names", ", ".join(night_rule.get("rotation_aliases", []))],
            ["Night QGenda tasks", ", ".join(night_rule.get("task_labels", []))],
            ["Night exposure definition", "Regular nights require both a recognized night rotation and a dated night team assignment within the selected period. Attending evaluations also require a mapped Night Call duty. Enabled Saturday cross-cover uses explicit dated assignments, even during another main rotation."],
            ["Minimum nights for attending evaluations", night_rule.get("min_overlap_days", 1)],
            ["Minimum nights for peer evaluations", night_rule.get("peer_min_overlap_days", 1)],
            ["Saturday night cross-cover", "Included when explicitly dated" if night_rule.get("include_saturday_cross_cover") else "Not included"],
            ["Night peer groups", "Everyone on the Night Team, with Night ED Admit kept separate" if night_rule.get("peer_mode") == "all_night_team" else "Same night service: Gen Peds, Subspecialty, or Night ED Admit"],
            ["Night date convention", "The QGenda calendar date identifies the night starting on that date. A 9p-7a duty is counted once. Night assignments use their own dates and do not inherit the daytime weekend exclusion."],
        ])
    for source in run_info.get("sources", []):
        if isinstance(source, dict):
            rows.append(["Source " + str(source.get("kind", "file")), source.get("name", "")])
            if source.get("sha256"):
                rows.append(["Source SHA-256", source["sha256"]])
    if not run_info.get("sources"):
        for filename in run_info.get("source_files", []):
            rows.append(["Source file", filename])
    for note in run_info.get("source_notes", []):
        if isinstance(note, dict) and note.get("text"):
            label = "Source note" + (" for " + str(note["person"]) if note.get("person") else "")
            rows.append([label, str(note["text"]) + ("\nSource: " + str(note["source"]) if note.get("source") else "")])
    for fixed in rule.get("fixed_assignments", []):
        if fixed.get("enabled", True):
            rows.append(["Additional " + str(fixed.get("team", "")) + " assignment", str(fixed.get("attending", "")) + " / " + ", ".join(fixed.get("directions", []))])
    for kind, mapping in settings.get("name_aliases", {}).items():
        for raw, canonical in mapping.items():
            rows.append(["Name mapping " + kind, f"{raw} = {canonical}"])
    if run_info.get("input_signature"):
        rows.append(["Run fingerprint", run_info["input_signature"]])
    rows.append(["Settings snapshot", json.dumps(settings, ensure_ascii=False, sort_keys=True)])
    sheets["_subtitle"] = f"{run_info.get('block', 'Ward A')}, {run_info.get('period_start', '')} to {run_info.get('period_end', '')}. Coverage is incomplete." if not result.get("stats", {}).get("all_required_coverage_known") else f"{run_info.get('block', 'Ward A')}, {run_info.get('period_start', '')} to {run_info.get('period_end', '')}."
    sheets["_notes"] = {name: f"{len(sheets[name])} selected assignments. See Needs review before entering assignments." for name in ASSIGNMENT_SHEETS}
    sheets["_notes"][PEER_SHEET] = f"{len(sheets[PEER_SHEET])} selected peer assignments. Matches use shared team dates and do not require attending coverage."
    return sheets


def _cell(reference, value, style=None):
    attrs = {"r": reference}
    if style is not None:
        attrs["s"] = str(style)
    cell = ET.Element(_tag("c"), attrs)
    if value is None or value == "":
        return cell
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        value = (value - date(1899, 12, 30)).days
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        ET.SubElement(cell, _tag("v")).text = str(value)
        return cell
    cell.set("t", "inlineStr")
    element = ET.SubElement(ET.SubElement(cell, _tag("is")), _tag("t"))
    element.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    element.text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", _text(value))[:32767]
    return cell


def _row_height(values, widths):
    lines = 1
    for index, value in enumerate(values):
        width = max(8, widths.get(index + 2, 24) - 2)
        for line in _text(value).splitlines() or [""]:
            lines = max(lines, math.ceil(len(line) / width))
    return min(400, max(14, 14 * lines))


def _column_letter(number):
    letters = ""
    while number:
        number, digit = divmod(number - 1, 26)
        letters = chr(65 + digit) + letters
    return letters


def _resize_body_range(reference, last):
    ranges = []
    for part in reference.split():
        match = re.fullmatch(r"(\$?[A-Z]+)\$?7(?::(\$?[A-Z]+)\$?\d+)?", part)
        if match:
            ranges.append(f"{match[1]}7:{match[2] or match[1]}{last}")
        else:
            ranges.append(part)
    return " ".join(ranges)


def build_excel(result, run_info, settings, decisions=None, *, detailed=False):
    """Build the simple assignment list, or the optional supporting report."""
    if detailed:
        data = to_workbook_data(result, run_info, settings, decisions)
        sheet_names, headers = SHEETS, HEADERS
        template_name = "assignment_workbook.xlsx"
    else:
        data = to_simple_workbook_data(result, run_info, settings, decisions)
        sheet_names, headers = SIMPLE_SHEETS, SIMPLE_HEADERS
        template_name = "simple_assignment_workbook.xlsx"
    template = Path(__file__).resolve().parent / "templates" / template_name
    if not template.exists():
        raise FileNotFoundError("The Excel template is missing. Keep the templates folder with the application.")
    with ZipFile(template) as source:
        archive = {name: source.read(name) for name in source.namelist()}
    workbook = ET.fromstring(archive["xl/workbook.xml"])
    template_sheets = [node.get("name") for node in workbook.findall("./" + _tag("sheets") + "/" + _tag("sheet"))]
    if template_sheets != sheet_names:
        raise ValueError("The Excel template belongs to a different app version. Replace the templates folder with the one included in this update.")
    for index, sheet_name in enumerate(sheet_names, 1):
        path = f"xl/worksheets/sheet{index}.xml"
        root = ET.fromstring(archive[path])
        sheet_data = root.find(_tag("sheetData"))
        template_row = next(row for row in sheet_data if row.get("r") == "7")
        styles = {re.sub(r"\d", "", cell.get("r", "")): cell.get("s") for cell in template_row}
        widths = {}
        for col in root.findall("./" + _tag("cols") + "/" + _tag("col")):
            for number in range(int(col.get("min")), int(col.get("max")) + 1):
                widths[number] = float(col.get("width", "24"))
        for row in list(sheet_data):
            if int(row.get("r", "0")) >= 7:
                sheet_data.remove(row)
        rows = data[sheet_name] or [[None] * len(headers[index - 1])]
        for number, values in enumerate(rows, 7):
            row = ET.SubElement(sheet_data, _tag("row"), {"r": str(number), "ht": str(_row_height(values, widths)), "customHeight": "1"})
            for offset, value in enumerate(values, 2):
                col = _column_letter(offset)
                row.append(_cell(f"{col}{number}", value, styles.get(col)))
        row5 = next(row for row in sheet_data if row.get("r") == "5")
        old = next(cell for cell in row5 if cell.get("r") == "B5")
        style = old.get("s")
        row5.remove(old)
        note = data.get("_notes", {}).get(sheet_name, data["_subtitle"])
        row5.insert(0, _cell("B5", note, style))
        if not detailed:
            row5.set("ht", str(max(14, 14 * len(note.splitlines()))))
            row5.set("customHeight", "1")
        last = 6 + len(rows)
        last_col = _column_letter(1 + len(headers[index - 1]))
        for node in root.findall(_tag("conditionalFormatting")):
            node.set("sqref", _resize_body_range(node.get("sqref", ""), last))
        for node in root.findall("./" + _tag("dataValidations") + "/" + _tag("dataValidation")):
            node.set("sqref", _resize_body_range(node.get("sqref", ""), last))
        dim = root.find(_tag("dimension"))
        if dim is not None:
            dim.set("ref", f"A1:{last_col}{last}")
        archive[path] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        table_path = f"xl/tables/table{index}.xml"
        table = ET.fromstring(archive[table_path])
        table.set("ref", f"B6:{last_col}{last}")
        autofilter = table.find(_tag("autoFilter"))
        if autofilter is not None:
            autofilter.set("ref", f"B6:{last_col}{last}")
        archive[table_path] = ET.tostring(table, encoding="utf-8", xml_declaration=True)
    names = workbook.find(_tag("definedNames"))
    if names is not None:
        for node in names:
            if node.get("name") == "_xlnm.Print_Area":
                index = int(node.get("localSheetId", "0"))
                if 0 <= index < len(sheet_names):
                    end = max(7, 6 + len(data[sheet_names[index]]))
                    last_col = _column_letter(1 + len(headers[index]))
                    node.text = f"'{sheet_names[index]}'!$B$2:${last_col}${end}"
    archive["xl/workbook.xml"] = ET.tostring(workbook, encoding="utf-8", xml_declaration=True)
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as target:
        for name, value in archive.items():
            target.writestr(name, value)
    return output.getvalue()


def build_assignment_csv(result, decisions=None):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Rotation", "Team", "Evaluation direction", "Evaluator", "Person evaluated", "Shared scheduled days", "Match reason", "Status", "Entered", "Notes"])
    for match in result.get("matches", []):
        include, note = _selected(match, decisions)
        if not include:
            continue
        evaluator, evaluatee = _people(match)
        values = [match.get("rotation", "Ward A"), match.get("team", ""), match.get("evaluation_direction", ""), evaluator, evaluatee, match.get("shared_days"), match.get("reason", ""), match.get("status", ""), "", note]
        cleaned = []
        for value in values:
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                value = "'" + value
            cleaned.append(value)
        writer.writerow(cleaned)
    return output.getvalue().encode("utf-8-sig")
