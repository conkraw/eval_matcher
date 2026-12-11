"""Reusable column profiles for unfamiliar rectangular schedule exports."""

from __future__ import annotations

import csv
import io
from copy import deepcopy
from datetime import date, datetime

from parsers import read_tables


PROFILE_FIELDS = {
    "residents": {
        "required": ["Resident", "Rotation", "Start date", "End date"],
        "optional": ["Block", "Block start", "Block end", "Role", "Program"],
    },
    "teams": {
        "required": ["Resident", "Team", "Start date", "End date"],
        "optional": ["Notes"],
    },
    "qgenda": {"required": ["Date", "Staff", "Task"], "optional": []},
}


def cell_text(value):
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return str(value).replace("\xa0", " ").strip()


def profile_choices(settings, kind):
    return [
        name
        for name, profile in settings.get("import_profiles", {}).items()
        if isinstance(profile, dict) and profile.get("kind") == kind
    ]


def parse_with_profile(payload, parser, profile=None, profile_name=""):
    """Apply an explicit column profile, preserving the original row references."""
    if not profile:
        return parser(payload["data"], payload["name"])
    tables = read_tables(payload["data"], payload["name"])
    sheet_name = profile.get("sheet", "")
    selected = next((table for table in tables if table["name"] == sheet_name), None)
    if selected is None:
        if len(tables) == 1:
            selected = tables[0]
        else:
            raise ValueError(f"The saved worksheet '{sheet_name}' is not in this file.")
    rows = selected["rows"]
    header_row = int(profile.get("header_row", 1))
    if header_row < 1 or header_row > len(rows):
        raise ValueError("The saved header row is outside this file.")
    headers = [cell_text(value) for value in rows[header_row - 1]]
    columns = profile.get("columns", {})
    output_headers = list(columns)
    if not output_headers:
        raise ValueError("This import profile has no mapped columns.")
    resolved_columns = {}
    for field, mapping in columns.items():
        if isinstance(mapping, int):
            index, expected = mapping, ""
        else:
            index = int(mapping.get("index", -1))
            expected = cell_text(mapping.get("header", ""))
        if expected:
            matches = [i for i, header in enumerate(headers) if header.casefold() == expected.casefold()]
            if len(matches) == 1:
                index = matches[0]
            elif len(matches) > 1 and index in matches:
                pass
            else:
                raise ValueError(f"The saved column '{expected}' for {field} could not be identified.")
        if index < 0 or index >= len(headers):
            raise ValueError(f"The saved column for {field} is outside this file.")
        resolved_columns[field] = index
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(output_headers)
    for row in rows[header_row:]:
        writer.writerow([cell_text(row[index]) if index < len(row) else "" for index in resolved_columns.values()])
    result = parser(stream.getvalue().encode("utf-8-sig"), payload["name"] + ".mapped.csv")
    result = deepcopy(result)
    source = f"{payload['name']} [{selected['name']}]"
    for record in result.get("records", []):
        record["source"] = source
        try:
            record["source_row"] = int(record.get("source_row", 0)) + header_row - 1
        except (TypeError, ValueError):
            record["source_row"] = str(record.get("source_row", ""))
    for issue in result.get("issues", []):
        issue["source"] = source
    result.setdefault("meta", {})["layout"] = f"Saved column profile: {profile_name}"
    result["meta"]["profile"] = profile_name
    result["meta"]["original_filename"] = payload["name"]
    return result


def combine_results(results):
    combined = {"records": [], "issues": [], "meta": {"files": []}}
    for result in results:
        combined["records"].extend(result.get("records", []))
        combined["issues"].extend(result.get("issues", []))
        meta = result.get("meta", {})
        combined["meta"]["files"].append(meta)
        for key in ("coverage_dates", "assignment_dates", "roster", "schedule_notes"):
            combined["meta"].setdefault(key, [])
            combined["meta"][key].extend(meta.get(key, []))
    for key in ("coverage_dates", "assignment_dates", "roster"):
        combined["meta"][key] = sorted(set(combined["meta"].get(key, [])))
    dates = combined["meta"].get("assignment_dates", [])
    if not dates:
        dates = sorted(
            {record.get(key) for record in combined["records"] for key in ("start_date", "end_date", "date") if record.get(key)}
        )
    if dates:
        combined["meta"].update({"date_start": min(dates), "date_end": max(dates)})
    return combined
