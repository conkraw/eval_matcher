"""Read resident, team, and QGenda schedules without changing their meaning.

The parsers return ordinary dictionaries with ISO dates and source row references.
They do not resolve names, assign teams, or select evaluation matches.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Any


class InputFormatError(ValueError):
    """A schedule could not be read safely."""


_NUM_DATE = r"\d{1,2}/\d{1,2}(?:/\d{2,4})?"
_RANGE = re.compile(rf"(?P<start>{_NUM_DATE})\s*(?:-|to)\s*(?P<end>{_NUM_DATE})", re.I)
_MONTH_DATE = re.compile(
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+\d{1,2},?\s+\d{4}", re.I
)
_WEEKDAYS = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value))).strip()


def _dashes(value: Any) -> str:
    return _text(value).translate(str.maketrans({"\u2013": "-", "\u2014": "-", "\u2212": "-"}))


def _key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _text(value).casefold())


def _issue(severity: str, code: str, message: str, source: str, person: str = "") -> dict:
    return {"severity": severity, "code": code, "person": person, "message": message, "source": source}


def _result() -> dict:
    return {"records": [], "issues": [], "meta": {}}


def read_tables(data: bytes, filename: str) -> list[dict]:
    """Return each sheet as {name, rows}, retaining blank cells and row numbers.

    CSV is decoded as UTF-8, then Windows-1252. XLSX is read with cached cell
    values. Legacy XLS and PDF are intentionally not guessed.
    """
    suffix = Path(filename).suffix.casefold()
    if suffix in {".csv", ".tsv", ".txt"}:
        decoded = None
        for encoding in ("utf-8-sig", "cp1252"):
            try:
                decoded = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if decoded is None or "\x00" in decoded:
            raise InputFormatError("The text file could not be decoded. Save it as UTF-8 CSV and upload it again.")
        delimiter = "\t" if suffix == ".tsv" else ","
        try:
            detected = csv.Sniffer().sniff(decoded[:32768], delimiters=",\t;")
            delimiter = detected.delimiter
        except csv.Error:
            pass
        rows = list(csv.reader(io.StringIO(decoded), delimiter=delimiter))
        return [{"name": "CSV", "rows": rows}]
    if suffix in {".xlsx", ".xlsm"}:
        try:
            import openpyxl

            workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            sheets = [{"name": sheet.title, "rows": [list(row) for row in sheet.iter_rows(values_only=True)]} for sheet in workbook]
            workbook.close()
            return sheets
        except Exception as exc:
            raise InputFormatError("The Excel file could not be read. Upload an intact XLSX file.") from exc
    raise InputFormatError("Upload an Excel XLSX file or a CSV file. This version does not read PDF, image, or legacy XLS schedules.")


def _read_or_issue(data: bytes, filename: str, result: dict) -> list[dict]:
    try:
        return read_tables(data, filename)
    except InputFormatError as exc:
        result["issues"].append(_issue("error", "unreadable_file", str(exc), filename))
        return []


def _source(filename: str, sheet: str, row: int, column: int | None = None) -> str:
    place = f"{filename} / {sheet} / row {row}"
    return place if column is None else f"{place}, column {column}"


def _full_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)
    if not text:
        return None
    # Explicit years are required unless an enclosing period supplies the year.
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ].+", text):
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        except ValueError:
            pass
    return None


def _date_candidates(value: str, context_start: date | None, context_end: date | None) -> list[date]:
    exact = _full_date(value)
    if exact is not None:
        return [exact]
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})", _text(value))
    if not match or context_start is None or context_end is None:
        return []
    candidates = []
    for year in range(context_start.year - 1, context_end.year + 2):
        try:
            candidates.append(date(year, int(match[1]), int(match[2])))
        except ValueError:
            pass
    return candidates


def _date_span(text: str, context_start: date | None = None, context_end: date | None = None) -> tuple[date, date] | None:
    cleaned = _dashes(text)
    numeric = _RANGE.search(cleaned)
    if numeric:
        starts = _date_candidates(numeric["start"], context_start, context_end)
        ends = _date_candidates(numeric["end"], context_start, context_end)
        pairs = [(start, end) for start in starts for end in ends if start <= end]
        if context_start is not None and context_end is not None:
            pairs = [(start, end) for start, end in pairs if context_start <= start <= end <= context_end]
        return pairs[0] if len(pairs) == 1 else None
    named = _MONTH_DATE.findall(cleaned)
    if len(named) >= 2:
        start, end = _full_date(named[0]), _full_date(named[1])
        if start and end and start <= end:
            if context_start is None or context_end is None or context_start <= start <= end <= context_end:
                return start, end
    return None


def _find_columns(row: list[Any], aliases: dict[str, set[str]]) -> dict[str, int]:
    found = {}
    for index, value in enumerate(row):
        label = _key(value)
        for field, names in aliases.items():
            if label in names and field not in found:
                found[field] = index
    return found


def _value(row: list[Any], columns: dict, field: str) -> Any:
    index = columns.get(field)
    return row[index] if index is not None and index < len(row) else ""


_RESIDENT_COLUMNS = {
    "resident": {"resident", "residentname", "person", "name"},
    "rotation": {"rotation", "rotationname", "assignment"},
    "start_date": {"start", "startdate", "rotationstart", "rotationstartdate", "from"},
    "end_date": {"end", "enddate", "rotationend", "rotationenddate", "to"},
    "block": {"block", "blockname", "period"},
    "block_start": {"blockstart", "blockstartdate", "periodstart"},
    "block_end": {"blockend", "blockenddate", "periodend"},
    "role": {"role", "pgy", "level"},
    "program": {"program", "specialty"},
}


def _parse_resident_matrix(rows: list[list[Any]], sheet: str, filename: str, result: dict) -> bool:
    header = None
    columns = []
    for r, row in enumerate(rows[:40]):
        if row and _key(row[0]) in {"person", "resident", "residentname"}:
            candidates = [(c, _text(value), _date_span(_text(value))) for c, value in enumerate(row[1:], 1) if re.match(r"^Block\s+\d+\b", _text(value), re.I)]
            if candidates:
                header = r
                for col, label, span in candidates:
                    if span is None:
                        result["issues"].append(_issue("error", "invalid_block_dates", f"Cannot read dates in {label}.", _source(filename, sheet, r + 1, col + 1)))
                        continue
                    block = re.match(r"Block\s+\d+", label, re.I)[0]
                    columns.append((col, block, span[0], span[1]))
                    result["meta"].setdefault("blocks", []).append({"block": block, "start_date": span[0].isoformat(), "end_date": span[1].isoformat()})
                break
    if header is None:
        return False
    current = ""
    role = ""
    program = ""
    for r in range(header + 1, len(rows)):
        row = rows[r]
        first = _text(row[0]) if row else ""
        has_assignments = any(c < len(row) and _text(row[c]) for c, *_ in columns)
        if first:
            if re.fullmatch(r"R\d+|PGY\s*[- ]?\d+", first, re.I):
                role = first
                current = ""
                continue
            if first.startswith("(") and first.endswith(")") and not has_assignments:
                program = first[1:-1].strip()
                current = ""
                continue
            if _key(first) in {"rotator", "rotators", "residents", "person"} and not has_assignments:
                current = ""
                continue
            current = first
            result["meta"].setdefault("roster", []).append(current)
        if not current:
            if has_assignments:
                result["issues"].append(_issue("error", "missing_resident", "This rotation row has no resident name above it.", _source(filename, sheet, r + 1)))
            continue
        for col, block, block_start, block_end in columns:
            cell = _text(row[col]) if col < len(row) else ""
            if not cell:
                continue
            source = _source(filename, sheet, r + 1, col + 1)
            cleaned = _dashes(cell)
            spans = list(_RANGE.finditer(cleaned))
            if len(spans) > 1:
                result["issues"].append(_issue("error", "multiple_rotation_ranges", "This cell has more than one date range. Put each rotation interval on its own row.", source, current))
                continue
            if spans:
                span = _date_span(cleaned, block_start, block_end)
                if span is None:
                    result["issues"].append(_issue("error", "invalid_rotation_dates", f"The rotation dates cannot be placed within {block}: {cell}", source, current))
                    continue
                rotation = (cleaned[:spans[0].start()] + cleaned[spans[0].end():]).strip()
                rotation = re.sub(r"\(\s*\)", "", rotation).strip()
            else:
                if re.search(r"\d{1,2}/\d{1,2}", cleaned):
                    result["issues"].append(_issue("error", "unrecognized_rotation_dates", f"A date appears in this cell but its interval is unclear: {cell}", source, current))
                    continue
                span = block_start, block_end
                rotation = cell
            if not rotation:
                result["issues"].append(_issue("error", "missing_rotation", "The rotation name is missing.", source, current))
                continue
            result["records"].append({
                "resident": current, "rotation": rotation, "block": block,
                "block_start": block_start.isoformat(), "block_end": block_end.isoformat(),
                "start_date": span[0].isoformat(), "end_date": span[1].isoformat(),
                "source": source, "source_row": r + 1, "role": role, "program": program,
            })
    return True


def _parse_resident_rows(rows: list[list[Any]], sheet: str, filename: str, result: dict) -> bool:
    header, columns = None, {}
    for r, row in enumerate(rows[:40]):
        found = _find_columns(row, _RESIDENT_COLUMNS)
        if {"resident", "rotation", "start_date", "end_date"} <= found.keys():
            header, columns = r, found
            break
    if header is None:
        return False
    for r, row in enumerate(rows[header + 1:], header + 1):
        if not any(_text(value) for value in row):
            continue
        name, rotation = _text(_value(row, columns, "resident")), _text(_value(row, columns, "rotation"))
        start, end = _full_date(_value(row, columns, "start_date")), _full_date(_value(row, columns, "end_date"))
        source = _source(filename, sheet, r + 1)
        if not name or not rotation or not start or not end or end < start:
            result["issues"].append(_issue("error", "invalid_resident_row", "Each row needs a resident, rotation, and valid start and end dates with years.", source, name))
            continue
        raw_block_start = _value(row, columns, "block_start")
        raw_block_end = _value(row, columns, "block_end")
        block_start = _full_date(raw_block_start) if _text(raw_block_start) else start
        block_end = _full_date(raw_block_end) if _text(raw_block_end) else end
        if not block_start or not block_end or not block_start <= start <= end <= block_end:
            result["issues"].append(_issue("error", "invalid_block_dates", "The rotation interval must fall within valid block dates.", source, name))
            continue
        block = _text(_value(row, columns, "block")) or f"{block_start.isoformat()} to {block_end.isoformat()}"
        result["records"].append({
            "resident": name, "rotation": rotation, "block": block,
            "block_start": block_start.isoformat(), "block_end": block_end.isoformat(),
            "start_date": start.isoformat(), "end_date": end.isoformat(), "source": source,
            "source_row": r + 1, "role": _text(_value(row, columns, "role")), "program": _text(_value(row, columns, "program")),
        })
        result["meta"].setdefault("roster", []).append(name)
        result["meta"].setdefault("blocks", []).append({"block": block, "start_date": block_start.isoformat(), "end_date": block_end.isoformat()})
    return True


def parse_resident_schedule(data: bytes, filename: str) -> dict:
    result = _result()
    layouts = []
    for table in _read_or_issue(data, filename, result):
        if _parse_resident_matrix(table["rows"], table["name"], filename, result):
            layouts.append("Resident block grid")
        elif _parse_resident_rows(table["rows"], table["name"], filename, result):
            layouts.append("Resident row table")
        elif any(_text(v) for row in table["rows"] for v in row):
            result["issues"].append(_issue("warning", "unrecognized_resident_sheet", "This sheet is not a recognized resident schedule. Use a Person and Block grid or Resident, Rotation, Start date, End date columns.", f"{filename} / {table['name']}"))
    if not layouts and not any(i["code"] == "unreadable_file" for i in result["issues"]):
        result["issues"].append(_issue("error", "unrecognized_resident_format", "No resident schedule was recognized in this file.", filename))
    result["meta"]["layout"] = ", ".join(dict.fromkeys(layouts))
    result["meta"]["roster"] = sorted(set(result["meta"].get("roster", [])), key=str.casefold)
    result["meta"]["blocks"] = list({(b["block"], b["start_date"], b["end_date"]): b for b in result["meta"].get("blocks", [])}.values())
    return result


_TEAM_COLUMNS = {
    "resident_raw": {"resident", "residentname", "residentraw", "person", "name"},
    "team": {"team", "teamname", "wardteam"},
    "start_date": {"start", "startdate", "rotationstart", "rotationstartdate", "from"},
    "end_date": {"end", "enddate", "rotationend", "rotationenddate", "to"},
    "notes": {"notes", "note", "comments"},
}


def _team_from_text(value: Any) -> str:
    text = _text(value)
    found = re.findall(r"\b(Blue|White)\b", text, re.I)
    unique = {item.title() for item in found}
    return next(iter(unique)) if len(unique) == 1 else ""


def _team_context(rows: list[list[Any]], sheet: str, filename: str) -> tuple[tuple[date, date] | None, str]:
    span = None
    team = ""
    for row in rows[:8]:
        for cell in row:
            text = _text(cell)
            if span is None:
                candidate = _date_span(text)
                if candidate:
                    span = candidate
            if "team" in text.casefold() and not team:
                team = _team_from_text(text)
    return span, team or _team_from_text(sheet) or _team_from_text(filename)


def _parse_team_cards(rows: list[list[Any]], sheet: str, filename: str, result: dict, default_start: date | None, default_end: date | None, default_team: str | None) -> bool:
    cards = [(r, c, re.sub(r"^Name\s*:\s*", "", _text(value), flags=re.I)) for r, row in enumerate(rows) for c, value in enumerate(row) if re.match(r"^Name\s*:", _text(value), re.I)]
    if not cards:
        return False
    file_span, file_team = _team_context(rows, sheet, filename)
    context = file_span or ((default_start, default_end) if default_start and default_end else None)
    for r, c, name in cards:
        source = _source(filename, sheet, r + 1, c + 1)
        team = ""
        for above in range(r - 1, -1, -1):
            value = _text(rows[above][c]) if c < len(rows[above]) else ""
            if re.match(r"^Name\s*:", value, re.I):
                break
            candidate = _team_from_text(value)
            if candidate:
                team = candidate
                break
        team = team or file_team or _text(default_team)
        date_text = ""
        notes = []
        for below in range(r + 1, len(rows)):
            value = _text(rows[below][c]) if c < len(rows[below]) else ""
            if re.match(r"^Name\s*:", value, re.I) or re.match(r"^(Blue|White)\s+(Senior|Intern)", value, re.I):
                break
            if re.match(r"^Rotation\s+dates?\s*:", value, re.I):
                date_text = value
            elif re.match(r"^(PGY|Clinic|Weekend\s+shifts?)\s*:", value, re.I):
                notes.append(value)
        span = _date_span(date_text, *(context or (None, None))) if date_text else context
        if not name or not team or span is None:
            result["issues"].append(_issue("error", "incomplete_team_card", "This card needs a name, a team, and rotation dates with an identifiable year.", source, name))
            continue
        if not date_text:
            result["issues"].append(_issue("warning", "team_dates_from_period", "No individual rotation dates were listed. The enclosing team period was applied.", source, name))
        if file_span is None and context is not None:
            result["issues"].append(_issue("info", "team_dates_from_selected_period", "The selected period supplied the year for this team assignment.", source, name))
        result["records"].append({"resident_raw": name, "team": team, "start_date": span[0].isoformat(), "end_date": span[1].isoformat(), "source": source, "source_row": r + 1, "notes": " | ".join(notes)})
    return True


def _parse_team_rows(rows: list[list[Any]], sheet: str, filename: str, result: dict, default_start: date | None, default_end: date | None, default_team: str | None) -> bool:
    header, columns = None, {}
    for r, row in enumerate(rows[:40]):
        found = _find_columns(row, _TEAM_COLUMNS)
        if "resident_raw" in found and ("team" in found or default_team):
            header, columns = r, found
            break
    if header is None:
        return False
    for r, row in enumerate(rows[header + 1:], header + 1):
        if not any(_text(value) for value in row):
            continue
        name = _text(_value(row, columns, "resident_raw"))
        team = _text(_value(row, columns, "team")) or _text(default_team)
        raw_start, raw_end = _value(row, columns, "start_date"), _value(row, columns, "end_date")
        start = _full_date(raw_start) if _text(raw_start) else default_start
        end = _full_date(raw_end) if _text(raw_end) else default_end
        source = _source(filename, sheet, r + 1)
        if not name or not team or not start or not end or end < start:
            result["issues"].append(_issue("error", "invalid_team_row", "Each row needs a resident, team, and valid start and end dates with years, or an explicitly selected period.", source, name))
            continue
        if not _text(raw_start) or not _text(raw_end):
            result["issues"].append(_issue("info", "team_dates_from_selected_period", "The selected period supplied missing team dates.", source, name))
        result["records"].append({"resident_raw": name, "team": team, "start_date": start.isoformat(), "end_date": end.isoformat(), "source": source, "source_row": r + 1, "notes": _text(_value(row, columns, "notes"))})
    return True


def _team_sheet_scope(table: dict) -> tuple[bool, bool]:
    """Identify main Blue/White sheets and other explicitly Ward A sheets.

    A workbook can also contain night, cross-cover, and other rotation rosters.
    Their Name cards do not make them Ward A team assignment sources.
    """
    sheet_name = _text(table["name"])
    name_key = _key(sheet_name)
    unrelated_name = any(token in name_key for token in ("night", "crosscover", "wardb", "wardp", "hemeonc", "pulmonology", "edadmit", "blocksetup"))
    if unrelated_name:
        return False, False
    headings = [sheet_name] + [_text(value) for row in table["rows"][:8] for value in row if _text(value)]
    colored_team = name_key in {"blue", "white", "blueteam", "whiteteam"} or any(
        re.search(r"\b(?:blue|white)\s+team\b|\bteam\s+(?:blue|white)\b", text, re.I)
        for text in headings
    )
    ward_a = any(re.search(r"\bward\s*a\b", text, re.I) for text in headings)
    return colored_team, colored_team or ward_a


def parse_team_schedule(data: bytes, filename: str, default_start=None, default_end=None, default_team=None) -> dict:
    result = _result()
    start, end = _full_date(default_start), _full_date(default_end)
    if (default_start is not None or default_end is not None) and (not start or not end or end < start):
        result["issues"].append(_issue("error", "invalid_default_period", "Selected team dates must include a valid start and end date.", filename))
        return result
    layouts = []
    tables = _read_or_issue(data, filename, result)
    skipped_sheets = []
    # Restrict a mixed workbook only when its main team sheets are explicit.
    # Single-sheet CSVs and generic tables retain the existing import behavior.
    if len(tables) > 1 and any(_team_sheet_scope(table)[0] for table in tables):
        selected = []
        for table in tables:
            if _team_sheet_scope(table)[1]:
                selected.append(table)
            else:
                skipped_sheets.append(table["name"])
        tables = selected
        if skipped_sheets:
            result["issues"].append(_issue(
                "info", "unrelated_team_sheets_skipped",
                "Used Ward A team worksheets: " + ", ".join(table["name"] for table in tables) + ". Other worksheets were skipped: " + ", ".join(skipped_sheets) + ".",
                filename,
            ))
    result["meta"]["selected_sheets"] = [table["name"] for table in tables]
    result["meta"]["skipped_sheets"] = skipped_sheets
    for table in tables:
        if _parse_team_cards(table["rows"], table["name"], filename, result, start, end, default_team):
            layouts.append("Team cards")
        elif _parse_team_rows(table["rows"], table["name"], filename, result, start, end, default_team):
            layouts.append("Team row table")
        elif any(_text(v) for row in table["rows"] for v in row):
            result["issues"].append(_issue("warning", "unrecognized_team_sheet", "This sheet is not a recognized team assignment file. Use team cards or Resident, Team, Start date, End date columns.", f"{filename} / {table['name']}"))
    if not layouts and not any(i["code"] == "unreadable_file" for i in result["issues"]):
        result["issues"].append(_issue("error", "unrecognized_team_format", "No team assignments were recognized in this file.", filename))
    result["meta"]["layout"] = ", ".join(dict.fromkeys(layouts))
    result["meta"]["date_start"] = min((r["start_date"] for r in result["records"]), default="")
    result["meta"]["date_end"] = max((r["end_date"] for r in result["records"]), default="")
    result["meta"]["notes_not_applied"] = any("clinic:" in r["notes"].casefold() or "weekend" in r["notes"].casefold() for r in result["records"])
    return result


_NIGHT_COLUMNS = {
    **_TEAM_COLUMNS,
    "service": {"service", "nightservice", "overnightservice"},
    "assignment_kind": {"assignmentkind", "assignmenttype", "kind", "coveragetype"},
    "date": {"date", "shiftdate", "nightdate"},
    "role": {"role", "level", "pgy"},
}
_NIGHT_TEAMS = {
    "Gen Peds": "Night Gen Peds",
    "Subspecialty": "Night Subspecialty",
    "Night ED Admit": "Night ED Admit",
}


def _night_service(value: Any) -> str:
    key = _key(value)
    if "subspecialty" in key:
        return "Subspecialty"
    if "edadmit" in key:
        return "Night ED Admit"
    if key in {"genpeds", "generalpediatrics", "nightgenpeds", "nightgeneralpediatrics", "inpatientintern", "inpatientconsultsenior"}:
        return "Gen Peds"
    return ""


def _night_sheet_kind(table: dict, filename: str) -> str:
    headings = [_text(table["name"])]
    for row in table["rows"][:8]:
        columns = _find_columns(row, _NIGHT_COLUMNS)
        if "resident_raw" in columns and ("date" in columns or {"start_date", "end_date"} <= columns.keys()):
            break
        headings.extend(_text(value) for value in row if _text(value))
    if table["name"] == "CSV":
        headings.append(Path(filename).stem)
    keys = [_key(value) for value in headings]
    if any("saturdaynight" in value and ("crosscover" in value or "xc" in value) for value in keys):
        return "saturday_cross_cover"
    if any("nightedadmit" in value for value in keys):
        return "night_ed_admit"
    if any("nightteam" in value for value in keys):
        return "night_team"
    return ""


def _night_book_period(tables: list[dict], defaults: tuple[date, date] | None) -> tuple[date, date] | None:
    setup = []
    headers = []
    for table in tables:
        starts, ends = [], []
        for row in table["rows"][:12]:
            for c, value in enumerate(row):
                label = _key(value)
                if label in {"blockstartdate", "blockenddate"}:
                    parsed = next((_full_date(v) for v in row[c + 1:] if _full_date(v)), None)
                    if parsed:
                        (starts if label == "blockstartdate" else ends).append(parsed)
                span = _date_span(_text(value))
                if span:
                    headers.append(span)
        if len(set(starts)) == len(set(ends)) == 1 and starts[0] <= ends[0]:
            setup.append((starts[0], ends[0]))
    for candidates in (setup, headers):
        unique = set(candidates)
        if len(unique) == 1:
            return next(iter(unique))
        if len(unique) > 1:
            return None
    return defaults


def _night_date(value: Any, context: tuple[date, date] | None) -> date | None:
    explicit = _full_date(value)
    if explicit is not None:
        return explicit
    candidates = _date_candidates(_text(value), *(context or (None, None)))
    if context:
        candidates = [day for day in candidates if context[0] <= day <= context[1]]
    return candidates[0] if len(candidates) == 1 else None


def _night_record(name: str, service: str, kind: str, span: tuple[date, date], source: str, row: int, notes: str = "", role: str = "", **extra) -> dict:
    return {
        "resident_raw": name, "team": _NIGHT_TEAMS[service], "service": service,
        "assignment_kind": kind, "start_date": span[0].isoformat(), "end_date": span[1].isoformat(),
        "source": source, "source_row": row, "notes": notes, "role": role,
        "needs_review": False, **extra,
    }


def _night_card_role(rows: list[list[Any]], r: int, c: int) -> str:
    for above in range(r - 1, -1, -1):
        value = _text(rows[above][c]) if c < len(rows[above]) else ""
        if re.match(r"^Name\s*:", value, re.I):
            break
        if re.search(r"\b(?:Senior|Intern)\b|\b(?:PM|Night)\s+ED\s+Admit", value, re.I) and not re.search(r"NIGHT\s+TEAM\s*\||CROSS.COVER", value, re.I):
            return value
    return ""


def _night_card_lines(rows: list[list[Any]], r: int, c: int) -> list[tuple[int, str]]:
    lines = []
    for below in range(r + 1, len(rows)):
        value = _text(rows[below][c]) if c < len(rows[below]) else ""
        section_break = any(re.match(r"^(?:NIGHT\s+TEAM|SATURDAY\s+NIGHT\s+CROSS.COVER)", _text(cell), re.I) for cell in rows[below])
        if re.match(r"^Name\s*:", value, re.I) or section_break:
            break
        if value and value != "#VALUE!":
            lines.append((below, value))
    return lines


def _cross_cover_section(rows: list[list[Any]], r: int) -> tuple[int, list[str]] | None:
    for above in range(r - 1, -1, -1):
        headings = [_text(value) for value in rows[above] if re.search(r"SATURDAY\s+NIGHT\s+CROSS.COVER", _text(value), re.I)]
        if headings:
            return above, headings
    return None


def _parse_night_cards(table: dict, filename: str, kind: str, context: tuple[date, date] | None, result: dict) -> bool:
    rows, sheet = table["rows"], table["name"]
    cards = [(r, c, re.sub(r"^Name\s*:\s*", "", _text(value), flags=re.I)) for r, row in enumerate(rows) for c, value in enumerate(row) if re.match(r"^Name\s*:", _text(value), re.I)]
    if not cards:
        return False
    warned_sections = set()
    local_context = _team_context(rows, sheet, filename)[0] or context
    for r, c, name in cards:
        if not name or re.fullmatch(r"[_\s-]+", name):
            continue
        source = _source(filename, sheet, r + 1, c + 1)
        role = _night_card_role(rows, r, c)
        lines = _night_card_lines(rows, r, c)
        notes = " | ".join(text for _, text in lines)
        if kind == "saturday_cross_cover":
            section = _cross_cover_section(rows, r)
            raw_dates = []
            if section:
                for heading in section[1]:
                    match = re.search(rf"\bDate\s*:\s*({_NUM_DATE})\b", heading, re.I)
                    if match:
                        raw_dates.append(match.group(1))
            raw_dates = list(dict.fromkeys(raw_dates))
            day = _night_date(raw_dates[0], local_context) if len(raw_dates) == 1 else None
            service = _night_service(role)
            if not day or not service:
                result["issues"].append(_issue("error", "invalid_night_cross_cover_card", "This cross-cover card needs one explicit section date with an identifiable year and a recognized service role.", source, name))
                continue
            date_source = _source(filename, sheet, section[0] + 1)
            review = day.weekday() != 5
            if review and section[0] not in warned_sections:
                result["issues"].append(_issue("warning", "night_cross_cover_date_needs_review", f"The Saturday cross-cover section is dated {day.isoformat()}, which is a {day:%A}. The literal date was retained and its assignments need review.", date_source))
                warned_sections.add(section[0])
            result["records"].append(_night_record(name, service, kind, (day, day), source, r + 1, notes, role, needs_review=review, date_source=date_source, source_refs=[source, date_source]))
            continue

        dated = [(row, text) for row, text in lines if re.match(r"^(?:Rotation\s+)?Dates?\s*:", text, re.I)]
        span = _date_span(dated[0][1], *(local_context or (None, None))) if len(dated) == 1 else None
        if span is None:
            result["issues"].append(_issue("error", "invalid_night_card_dates", "This night assignment needs explicit individual Dates and an identifiable year. The whole block was not substituted.", source, name))
            continue
        date_source = _source(filename, sheet, dated[0][0] + 1, c + 1)
        if kind == "night_ed_admit":
            result["records"].append(_night_record(name, "Night ED Admit", kind, span, source, r + 1, notes, role, date_source=date_source, source_refs=[source, date_source]))
            continue

        split_lines = [(row, text) for row, text in lines if re.match(r"^(?:Subspecialty|Gen\s+Peds|General\s+Pediatrics)\s*[-:]?\s*week", _dashes(text), re.I)]
        if split_lines:
            for row, text in split_lines:
                service_text = re.split(r"\s*[-:]?\s*week", _dashes(text), maxsplit=1, flags=re.I)[0]
                service = _night_service(service_text)
                service_span = _date_span(text, *span)
                if not service or service_span is None:
                    result["issues"].append(_issue("error", "invalid_night_service_dates", "This night service needs explicit dates within the resident's individual night assignment.", _source(filename, sheet, row + 1, c + 1), name))
                    continue
                service_source = _source(filename, sheet, row + 1, c + 1)
                result["records"].append(_night_record(name, service, kind, service_span, source, r + 1, notes, role, date_source=date_source, service_source=service_source, source_refs=[source, date_source, service_source]))
        else:
            service_lines = [(row, text) for row, text in lines if re.match(r"^Service\s*:", text, re.I)]
            services = {_night_service(re.sub(r"^Service\s*:\s*", "", text, flags=re.I)) for _, text in service_lines}
            services.discard("")
            if len(services) != 1:
                result["issues"].append(_issue("error", "missing_night_service", "This night card needs a Gen Peds or Subspecialty service, or dated service weeks.", source, name))
                continue
            service = next(iter(services))
            service_source = _source(filename, sheet, service_lines[0][0] + 1, c + 1)
            result["records"].append(_night_record(name, service, kind, span, source, r + 1, notes, role, date_source=date_source, service_source=service_source, source_refs=[source, date_source, service_source]))
    return True


def _parse_night_rows(table: dict, filename: str, sheet_kind: str, context: tuple[date, date] | None, result: dict) -> bool:
    rows, sheet = table["rows"], table["name"]
    header, columns = None, {}
    for r, row in enumerate(rows[:40]):
        found = _find_columns(row, _NIGHT_COLUMNS)
        if "resident_raw" in found and ("team" in found or "service" in found or sheet_kind == "night_ed_admit") and ("date" in found or {"start_date", "end_date"} <= found.keys()):
            header, columns = r, found
            break
    if header is None:
        return False
    found_night = bool(sheet_kind)
    for r, row in enumerate(rows[header + 1:], header + 1):
        if not any(_text(v) for v in row):
            continue
        raw_kind = _key(_value(row, columns, "assignment_kind"))
        kinds = {"nightteam": "night_team", "nightedadmit": "night_ed_admit", "saturdaycrosscover": "saturday_cross_cover", "saturdaynightxc": "saturday_cross_cover"}
        kind = kinds.get(raw_kind, sheet_kind)
        raw_team = _text(_value(row, columns, "team"))
        raw_service = _text(_value(row, columns, "service"))
        if not raw_kind and not raw_service and _team_from_text(raw_team):
            continue
        service = _night_service(raw_service or raw_team)
        explicit_night = bool(kind or "night" in raw_team.casefold() or "service" in columns)
        if not explicit_night:
            continue
        found_night = True
        name = _text(_value(row, columns, "resident_raw"))
        source = _source(filename, sheet, r + 1)
        if raw_kind and raw_kind not in kinds:
            result["issues"].append(_issue("error", "unrecognized_night_assignment_kind", "Use night_team, night_ed_admit, or saturday_cross_cover for the assignment kind.", source, name))
            continue
        kind = kind or ("night_ed_admit" if service == "Night ED Admit" else "night_team")
        service = service or ("Night ED Admit" if kind == "night_ed_admit" else "")
        single = _value(row, columns, "date")
        if _text(single):
            start = end = _night_date(single, context)
        else:
            start = _night_date(_value(row, columns, "start_date"), context)
            end = _night_date(_value(row, columns, "end_date"), context)
        if not name or not service or not start or not end or end < start or (kind == "saturday_cross_cover" and start != end):
            result["issues"].append(_issue("error", "invalid_night_assignment_row", "Each night row needs a resident, a recognized service, and explicit valid dates. Cross-cover rows represent one night.", source, name))
            continue
        review = kind == "saturday_cross_cover" and start.weekday() != 5
        if review:
            result["issues"].append(_issue("warning", "night_cross_cover_date_needs_review", f"The Saturday cross-cover row is dated {start.isoformat()}, which is a {start:%A}. The literal date was retained and needs review.", source, name))
        result["records"].append(_night_record(name, service, kind, (start, end), source, r + 1, _text(_value(row, columns, "notes")), _text(_value(row, columns, "role")), needs_review=review, date_source=source, source_refs=[source]))
    return found_night


def parse_night_schedule(data: bytes, filename: str, default_start=None, default_end=None) -> dict:
    """Read dated Ward A night rosters without treating them as day teams.

    A day-only upload returns an empty result without an error. Night team
    cards are split by their explicit service weeks. Defaults supply a year,
    never an individual's missing shift or rotation dates.
    """
    result = _result()
    start, end = _full_date(default_start), _full_date(default_end)
    if (default_start is not None or default_end is not None) and (not start or not end or end < start):
        result["issues"].append(_issue("error", "invalid_night_default_period", "Selected night dates must include a valid start and end date.", filename))
        return result
    tables = _read_or_issue(data, filename, result)
    context = _night_book_period(tables, (start, end) if start and end else None)
    selected, skipped, layouts = [], [], []
    for table in tables:
        kind = _night_sheet_kind(table, filename)
        if kind and _parse_night_cards(table, filename, kind, context, result):
            selected.append(table["name"])
            layouts.append("Night assignment cards")
        elif _parse_night_rows(table, filename, kind, context, result):
            selected.append(table["name"])
            layouts.append("Night assignment rows")
        elif kind:
            selected.append(table["name"])
            result["issues"].append(_issue("warning", "unrecognized_night_sheet", "This night sheet has no recognized dated assignment cards or row table.", f"{filename} / {table['name']}"))
        else:
            skipped.append(table["name"])
    result["meta"] = {
        "selected_sheets": selected, "skipped_sheets": skipped,
        "has_night_layout": bool(selected), "layout": ", ".join(dict.fromkeys(layouts)),
        "date_start": min((r["start_date"] for r in result["records"]), default=""),
        "date_end": max((r["end_date"] for r in result["records"]), default=""),
        "record_count": len(result["records"]),
        "period_start": context[0].isoformat() if context else "",
        "period_end": context[1].isoformat() if context else "",
    }
    return result


_QGENDA_COLUMNS = {
    "attending": {"attending", "attendingname", "faculty", "facultyname", "staff", "staffname", "provider", "providername", "person", "name", "employee", "employeename"},
    "task": {"task", "taskname", "shift", "shiftname", "assignment", "service", "duty"},
    "date": {"date", "scheduledate", "shiftdate", "startdate"},
}


def _parse_qgenda_rows(rows: list[list[Any]], sheet: str, filename: str, result: dict) -> bool:
    header, columns = None, {}
    for r, row in enumerate(rows[:40]):
        found = _find_columns(row, _QGENDA_COLUMNS)
        if {"attending", "task", "date"} <= found.keys():
            header, columns = r, found
            break
    if header is None:
        return False
    for r, row in enumerate(rows[header + 1:], header + 1):
        if not any(_text(v) for v in row):
            continue
        source = _source(filename, sheet, r + 1)
        day = _full_date(_value(row, columns, "date"))
        name, task = _text(_value(row, columns, "attending")), _text(_value(row, columns, "task"))
        if day:
            result["meta"].setdefault("coverage_dates", []).append(day.isoformat())
        if not day or not name or not task:
            result["issues"].append(_issue("error", "invalid_qgenda_row", "Each row needs a date with a year, a staff name, and a task.", source, name))
            continue
        result["records"].append({"attending": name, "task": task, "date": day.isoformat(), "source": source, "source_row": r + 1})
    return True


def _parse_qgenda_calendar(rows: list[list[Any]], sheet: str, filename: str, result: dict) -> bool:
    found_calendar = False
    columns: dict[int, date] = {}
    weekday_columns: set[int] = set()
    in_schedule_notes = False
    notes_start = None
    note_count = 0
    for r, row in enumerate(rows):
        if any(_key(value) in {"schedulenotes", "schedulenote"} for value in row):
            in_schedule_notes = True
            columns = {}
            notes_start = r + 1
            continue
        if in_schedule_notes:
            for col, value in enumerate(row):
                note = _text(value)
                if note:
                    result["meta"].setdefault("schedule_notes", []).append({
                        "text": note, "source": _source(filename, sheet, r + 1, col + 1), "source_row": r + 1,
                    })
                    note_count += 1
            continue
        # Calendar-by-staff exports have a date cell followed by staff/task pairs.
        dates = {c: day for c, value in enumerate(row) if (day := _full_date(value)) is not None}
        paired_date_cells = dates and all(c + 1 >= len(row) or not _text(row[c + 1]) for c in dates)
        recognized_date_row = paired_date_cells and (len(dates) >= 2 or bool(weekday_columns.intersection(dates)))
        if recognized_date_row:
            columns = dates
            found_calendar = True
            result["meta"].setdefault("coverage_dates", []).extend(day.isoformat() for day in dates.values())
            continue
        weekdays = {c for c, value in enumerate(row) if _text(value).casefold() in _WEEKDAYS}
        if weekdays:
            weekday_columns = weekdays
            columns = {}
            continue
        if not columns:
            continue
        for col, day in columns.items():
            name = _text(row[col]) if col < len(row) else ""
            task = _text(row[col + 1]) if col + 1 < len(row) else ""
            if not name and not task:
                continue
            source = _source(filename, sheet, r + 1, col + 1)
            if not name or not task:
                result["issues"].append(_issue("warning", "incomplete_calendar_assignment", "A calendar row has only a staff name or task. It was not used as an assignment.", source, name))
                continue
            result["records"].append({"attending": name, "task": task, "date": day.isoformat(), "source": source, "source_row": r + 1})
    if note_count:
        result["issues"].append(_issue(
            "info", "qgenda_schedule_notes",
            f"Retained {note_count} QGenda schedule note(s) for review. These notes were not treated as assignments or attendance exclusions.",
            _source(filename, sheet, notes_start),
        ))
    return found_calendar


def parse_qgenda(data: bytes, filename: str) -> dict:
    result = _result()
    layouts = []
    for table in _read_or_issue(data, filename, result):
        if _parse_qgenda_rows(table["rows"], table["name"], filename, result):
            layouts.append("QGenda row table")
        elif _parse_qgenda_calendar(table["rows"], table["name"], filename, result):
            layouts.append("QGenda calendar by staff")
        elif any(_text(v) for row in table["rows"] for v in row):
            result["issues"].append(_issue("warning", "unrecognized_qgenda_sheet", "This sheet is not a supported QGenda layout. Use Calendar By Staff or Date, Staff, Task columns.", f"{filename} / {table['name']}"))
    if not layouts and not any(i["code"] == "unreadable_file" for i in result["issues"]):
        result["issues"].append(_issue("error", "unrecognized_qgenda_format", "No QGenda assignments were recognized in this file.", filename))
    result["meta"]["layout"] = ", ".join(dict.fromkeys(layouts))
    result["meta"]["coverage_dates"] = sorted(set(result["meta"].get("coverage_dates", [])))
    result["meta"]["assignment_dates"] = sorted({record["date"] for record in result["records"]})
    result["meta"].setdefault("schedule_notes", [])
    result["meta"]["date_start"] = min(result["meta"]["assignment_dates"], default="")
    result["meta"]["date_end"] = max(result["meta"]["assignment_dates"], default="")
    return result
