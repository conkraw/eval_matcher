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

SHEETS = [
    "Residents evaluate faculty", "Faculty evaluate residents", "Needs review",
    "Match detail", "Coverage", "Run settings",
]
HEADERS = [
    ["Rotation", "Team", "Resident", "Attending to evaluate", "Shared scheduled days", "Match reason", "Status", "Entered", "Notes"],
    ["Rotation", "Team", "Attending", "Resident to evaluate", "Shared scheduled days", "Match reason", "Status", "Entered", "Notes"],
    ["Severity", "Person", "Issue", "Source", "Code"],
    ["Resident", "Attending", "Team", "Date", "Task or rule", "Resident source", "Team source", "QGenda source"],
    ["Resident", "Ward A days", "Team assigned days", "Missing team days", "Missing attending days", "Status", "Notes"],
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


def to_workbook_data(result, run_info, settings, decisions=None):
    """Return display rows, also used by the standalone workbook renderer."""
    sheets = {name: [] for name in SHEETS}
    notes = []
    selected_count = 0
    for match in result.get("matches", []):
        include, note = _selected(match, decisions)
        if not include:
            direction = match.get("evaluation_direction", "Evaluation")
            exposure = f" {match['shared_days']} shared scheduled days." if match.get("shared_days") is not None else " Fixed assignment rule."
            notes.append(["Review" if match.get("status") == "Needs review" else "Info", match.get("resident", ""),
                          f"Assignment not selected. {direction}: {match.get('attending', '')}.{exposure} {match.get('reason', '')}" + (f" Note: {note}" if note else ""),
                          _text(match.get("source_refs", "")), "assignment_not_selected"])
            continue
        selected_count += 1
        common = [match.get("rotation", "Ward A"), match.get("team", "")]
        direction = match.get("evaluation_direction", "Resident evaluates faculty")
        people = [match.get("resident", ""), match.get("attending", "")]
        target = SHEETS[0]
        if direction == "Faculty evaluates resident":
            people.reverse()
            target = SHEETS[1]
        sheets[target].append(common + people + [match.get("shared_days"), match.get("reason", ""), match.get("status", ""), "", note])
    for issue in result.get("issues", []):
        if issue.get("severity") == "info":
            continue
        sheets[SHEETS[2]].append([str(issue.get("severity", "warning")).capitalize(), issue.get("person", ""), issue.get("message", ""), issue.get("source", ""), issue.get("code", "")])
    sheets[SHEETS[2]].extend(notes)
    seen = set()
    for row in result.get("evidence", []):
        day = row.get("date", "")
        try:
            day = date.fromisoformat(str(day)) if day else None
        except ValueError:
            pass
        reason = row.get("qgenda_task", row.get("task", row.get("reason", "")))
        if row.get("qualifies_for_match") is False:
            reason = str(reason) + " (below minimum shared days)"
        values = [row.get("resident", ""), row.get("attending", ""), row.get("team", ""), day, reason,
                  _source(row, "resident_source", "resident_sources", "rotation_source", "rotation_sources"),
                  _source(row, "team_source", "team_sources"), _source(row, "qgenda_source", "qgenda_sources", "attending_source", "source")]
        key = tuple(_text(x) for x in values)
        if key not in seen:
            sheets[SHEETS[3]].append(values)
            seen.add(key)
    for row in result.get("coverage", []):
        missing_team = row.get("missing_team_dates", [])
        missing_qgenda = row.get("missing_qgenda_dates", [])
        conflict = row.get("conflicting_team_dates", [])
        details = []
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
        missing_attending = len(missing_qgenda) if row.get("team_days") else "Team needed"
        sheets[SHEETS[4]].append([row.get("resident", ""), row.get("rotation_days", ""), row.get("team_days", ""), len(missing_team), missing_attending, row.get("status", ""), "\n".join(details)])
    rule = settings.get("rotations", {}).get("Ward A", {})
    rows = sheets[SHEETS[5]]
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
        ["Minimum shared scheduled days", rule.get("min_overlap_days", 1)],
        ["Minimum-day rule", "Prototype setting. Ward A minimum exposure has not been specified by the program."],
        ["Blue Team tasks", ", ".join(rule.get("tasks", {}).get("Blue", []))],
        ["White Team tasks", ", ".join(rule.get("tasks", {}).get("White", []))],
        ["Excluded task labels", ", ".join(rule.get("ignored_tasks", []))],
        ["Weekend setting", "Exclude weekends" if rule.get("exclude_weekends") else "Include weekends within dated rotation and team assignments"],
        ["Exposure definition", "Intersection of rotation dates, team dates, selected period, and attending dates. Clinic and weekend notes do not establish daily attendance and are not applied as exclusions."],
        ["Fixed assignment rule", "White Team fixed assignments are policy-based and do not require shared QGenda dates. Shared-day count is blank when no schedule overlap exists."],
        ["Identity matching", "Exact normalized names and saved aliases. Short or ambiguous names remain for review."],
        ["Scope", "Ward A Rounders 1 and 2. Rounder 3, night coverage, peer evaluations, and rotation evaluations are outside this version."],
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
    sheets["_notes"] = {
        SHEETS[0]: f"{len(sheets[SHEETS[0]])} selected assignments. See Needs review before entering assignments.",
        SHEETS[1]: f"{len(sheets[SHEETS[1]])} selected assignments. See Needs review before entering assignments.",
    }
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


def build_excel(result, run_info, settings, decisions=None):
    data = to_workbook_data(result, run_info, settings, decisions)
    template = Path(__file__).resolve().parent / "templates" / "assignment_workbook.xlsx"
    if not template.exists():
        raise FileNotFoundError("The Excel template is missing. Keep the templates folder with the application.")
    with ZipFile(template) as source:
        archive = {name: source.read(name) for name in source.namelist()}
    for index, sheet_name in enumerate(SHEETS, 1):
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
        rows = data[sheet_name] or [[None] * len(HEADERS[index - 1])]
        for number, values in enumerate(rows, 7):
            row = ET.SubElement(sheet_data, _tag("row"), {"r": str(number), "ht": str(_row_height(values, widths)), "customHeight": "1"})
            for offset, value in enumerate(values, 2):
                col = chr(64 + offset)
                row.append(_cell(f"{col}{number}", value, styles.get(col)))
        row5 = next(row for row in sheet_data if row.get("r") == "5")
        old = next(cell for cell in row5 if cell.get("r") == "B5")
        style = old.get("s")
        row5.remove(old)
        note = data.get("_notes", {}).get(sheet_name, data["_subtitle"])
        row5.insert(0, _cell("B5", note, style))
        last = 6 + len(rows)
        last_col = chr(65 + len(HEADERS[index - 1]))
        for node in root.findall(_tag("conditionalFormatting")):
            node.set("sqref", f"H7:H{last}")
        for node in root.findall("./" + _tag("dataValidations") + "/" + _tag("dataValidation")):
            node.set("sqref", f"I7:I{last}")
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
    workbook = ET.fromstring(archive["xl/workbook.xml"])
    names = workbook.find(_tag("definedNames"))
    if names is not None:
        for node in names:
            if node.get("name") == "_xlnm.Print_Area":
                index = int(node.get("localSheetId", "0"))
                if index < 2:
                    end = max(7, 6 + len(data[SHEETS[index]]))
                    node.text = f"'{SHEETS[index]}'!$B$2:$J${end}"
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
        values = [match.get("rotation", "Ward A"), match.get("team", ""), match.get("evaluation_direction", ""), match.get("evaluator", ""), match.get("evaluatee", ""), match.get("shared_days"), match.get("reason", ""), match.get("status", ""), "", note]
        cleaned = []
        for value in values:
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                value = "'" + value
            cleaned.append(value)
        writer.writerow(cleaned)
    return output.getvalue().encode("utf-8-sig")
