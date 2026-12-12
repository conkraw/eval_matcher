"""Simple Peds EM assignment lists and optional overlap evidence downloads."""
from __future__ import annotations

import csv
import io
import math
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from export import _cell, _people, _period_label, _row_height, _selected, _tag, _text
from matching import RESIDENT_TO_FACULTY, FACULTY_TO_RESIDENT


EM_SHEETS = ["Residents evaluate faculty", "Faculty evaluate residents"]
EM_HEADERS = [
    ["Rotation", "Resident", "Attending to evaluate"],
    ["Rotation", "Attending", "Resident to evaluate"],
]


def to_em_workbook_data(result, run_info, decisions=None):
    sheets = {name: [] for name in EM_SHEETS}
    held = {name: 0 for name in EM_SHEETS}
    targets = {RESIDENT_TO_FACULTY: EM_SHEETS[0], FACULTY_TO_RESIDENT: EM_SHEETS[1]}
    for match in result.get("matches", []):
        target = targets.get(match.get("evaluation_direction"))
        if not target:
            continue
        include, _ = _selected(match, decisions)
        if not include:
            held[target] += match.get("status") == "Needs review"
            continue
        evaluator, evaluatee = _people(match)
        sheets[target].append(["Peds EM", evaluator, evaluatee])
    for name in EM_SHEETS:
        sheets[name].sort(key=lambda row: (row[1].casefold(), row[2].casefold()))
    unresolved = len({row.get("shift_key") or _text(row) for row in result.get("unresolved_resident_shifts", [])})
    important = any(item.get("severity") in {"warning", "error"} for item in result.get("issues", []))
    period = _period_label(run_info).replace(" | ", ": ")
    notes = {}
    for name in EM_SHEETS:
        messages = []
        if unresolved:
            messages.append(f"{unresolved} resident {'shift needs' if unresolved == 1 else 'shifts need'} a name in the app.")
        if held[name]:
            count = held[name]
            messages.append(f"{count} {'assignment needs' if count == 1 else 'assignments need'} review in the app.")
        if important and not messages:
            messages.append("Some schedule details still need review in the app.")
        notes[name] = "\n".join(part for part in (period, " ".join(messages)) if part)
    sheets["_notes"] = notes
    sheets["_subtitle"] = period
    return sheets


def build_em_excel(result, run_info, settings=None, decisions=None):
    """Populate the packaged two-sheet, three-column assignment template."""
    data = to_em_workbook_data(result, run_info, decisions)
    template = Path(__file__).resolve().parent / "templates" / "peds_em_assignment_workbook.xlsx"
    if not template.exists():
        raise FileNotFoundError("The Peds EM Excel template is missing. Include the templates folder from this update.")
    with ZipFile(template) as source:
        archive = {name: source.read(name) for name in source.namelist()}
    workbook = ET.fromstring(archive["xl/workbook.xml"])
    sheet_names = [node.get("name") for node in workbook.findall("./" + _tag("sheets") + "/" + _tag("sheet"))]
    if sheet_names != EM_SHEETS:
        raise ValueError("The Peds EM template belongs to a different version. Replace the templates folder with this update.")
    for index, name in enumerate(EM_SHEETS, 1):
        path = f"xl/worksheets/sheet{index}.xml"
        root = ET.fromstring(archive[path])
        sheet_data = root.find(_tag("sheetData"))
        sample = next(row for row in sheet_data if row.get("r") == "7")
        styles = {re.sub(r"\d", "", cell.get("r", "")): cell.get("s") for cell in sample}
        widths = {}
        for col in root.findall("./" + _tag("cols") + "/" + _tag("col")):
            for number in range(int(col.get("min")), int(col.get("max")) + 1):
                widths[number] = float(col.get("width", "24"))
        for row in list(sheet_data):
            if int(row.get("r", "0")) >= 7:
                sheet_data.remove(row)
        rows = data[name] or [[None, None, None]]
        for number, values in enumerate(rows, 7):
            row = ET.SubElement(sheet_data, _tag("row"), {"r": str(number), "ht": str(_row_height(values, widths)), "customHeight": "1"})
            for column, value in zip("BCD", values):
                row.append(_cell(f"{column}{number}", value, styles.get(column)))
        row5 = next(row for row in sheet_data if row.get("r") == "5")
        old = next(cell for cell in row5 if cell.get("r") == "B5")
        note = data["_notes"][name]
        style = old.get("s")
        row5.remove(old)
        row5.insert(0, _cell("B5", note, style))
        text_width = max(20, sum(widths.get(col, 24) for col in (2, 3, 4)) - 6)
        line_count = sum(max(1, math.ceil(len(line) / text_width)) for line in note.splitlines())
        row5.set("ht", str(max(14, line_count * 14)))
        row5.set("customHeight", "1")
        last = 6 + len(rows)
        dimension = root.find(_tag("dimension"))
        if dimension is not None:
            dimension.set("ref", f"A1:D{last}")
        archive[path] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        table_path = f"xl/tables/table{index}.xml"
        table = ET.fromstring(archive[table_path])
        table.set("ref", f"B6:D{last}")
        auto_filter = table.find(_tag("autoFilter"))
        if auto_filter is not None:
            auto_filter.set("ref", f"B6:D{last}")
        archive[table_path] = ET.tostring(table, encoding="utf-8", xml_declaration=True)
    defined = workbook.find(_tag("definedNames"))
    if defined is None:
        defined = ET.Element(_tag("definedNames"))
        calc = workbook.find(_tag("calcPr"))
        position = list(workbook).index(calc) if calc is not None else len(workbook)
        workbook.insert(position, defined)
    for index, name in enumerate(EM_SHEETS):
        node = next((item for item in defined if item.get("name") == "_xlnm.Print_Area" and item.get("localSheetId") == str(index)), None)
        if node is None:
            node = ET.SubElement(defined, _tag("definedName"), {"name": "_xlnm.Print_Area", "localSheetId": str(index)})
        node.text = f"'{name}'!$B$2:$D${max(7, 6 + len(data[name]))}"
    archive["xl/workbook.xml"] = ET.tostring(workbook, encoding="utf-8", xml_declaration=True)
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as target:
        for name, value in archive.items():
            target.writestr(name, value)
    return output.getvalue()


def _csv(headers, rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(headers)
    for row in rows:
        safe = []
        for value in row:
            if isinstance(value, (list, dict, tuple, set)):
                value = _text(value)
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                value = "'" + value
            safe.append(value)
        writer.writerow(safe)
    return output.getvalue().encode("utf-8-sig")


def build_em_assignment_csv(result, decisions=None):
    headers = ["Rotation", "Evaluation direction", "Evaluator", "Person to evaluate", "Shared resident shifts", "Shared hours", "Status", "Notes"]
    rows = []
    for match in result.get("matches", []):
        if match.get("evaluation_direction") not in {RESIDENT_TO_FACULTY, FACULTY_TO_RESIDENT}:
            continue
        include, note = _selected(match, decisions)
        if include:
            evaluator, evaluatee = _people(match)
            rows.append(["Peds EM", match["evaluation_direction"], evaluator, evaluatee, match.get("shared_shifts"), match.get("total_overlap_hours"), match.get("status"), note])
    return _csv(headers, rows)


def build_em_overlap_csv(result):
    evidence = result.get("evidence", [])
    preferred = ["resident", "attending", "resident_shift_key", "date", "resident_start", "resident_end", "faculty_start", "faculty_end", "overlap_start", "overlap_end", "overlap_minutes", "overlap_hours", "resident_task", "faculty_task", "qualifies_for_match", "needs_review", "source_refs"]
    fields = [field for field in preferred if any(field in row for row in evidence)]
    fields += sorted({field for row in evidence for field in row} - set(fields))
    labels = {"resident_shift_key": "Resident shift ID", "date": "Resident shift date", "qualifies_for_match": "Pair meets matching rule"}
    headers = [labels.get(field, field.replace("_", " ").capitalize()) for field in fields]
    return _csv(headers or ["Resident", "Attending", "Overlap minutes"], [[row.get(field, "") for field in fields] for row in evidence])
