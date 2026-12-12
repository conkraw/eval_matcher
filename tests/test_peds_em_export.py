from copy import deepcopy
import csv
import io

import openpyxl

from config import DEFAULT_SETTINGS
from em_export import EM_SHEETS, EM_HEADERS, build_em_excel, build_em_assignment_csv, build_em_overlap_csv, to_em_workbook_data


def sample_result():
    first = {
        "match_id": "forward", "resident": "Able, Alice", "attending": "Baker, Bailey",
        "evaluator": "Able, Alice", "evaluatee": "Baker, Bailey",
        "evaluation_direction": "Resident evaluates faculty", "status": "Suggested",
        "shared_shifts": 2, "total_overlap_hours": 9,
    }
    second = {**first, "match_id": "reverse", "evaluator": "Baker, Bailey", "evaluatee": "Able, Alice", "evaluation_direction": "Faculty evaluates resident"}
    return {"matches": [first, second], "issues": [{"severity": "warning", "code": "missing_resident_name"}], "unresolved_resident_shifts": [{"shift_key": "missing"}], "stats": {"all_required_coverage_known": False}}


RUN = {"block": "Block 6", "period_start": "2026-11-16", "period_end": "2026-12-13"}


def test_known_pairs_export_despite_an_unresolved_other_shift():
    result = sample_result()
    data = to_em_workbook_data(result, RUN)
    assert data[EM_SHEETS[0]] == [["Peds EM", "Able, Alice", "Baker, Bailey"]]
    assert data[EM_SHEETS[1]] == [["Peds EM", "Baker, Bailey", "Able, Alice"]]
    assert "1 resident shift needs a name" in data["_notes"][EM_SHEETS[0]]
    book = openpyxl.load_workbook(io.BytesIO(build_em_excel(result, RUN, DEFAULT_SETTINGS)))
    assert book.sheetnames == EM_SHEETS
    for name, headers in zip(EM_SHEETS, EM_HEADERS):
        sheet = book[name]
        assert [sheet.cell(6, col).value for col in range(2, 5)] == headers
        assert sheet.freeze_panes == "A7"
        assert len(sheet.tables) == 1
        assert next(iter(sheet.tables.values())).ref == "B6:D7"
        assert str(sheet.print_area).endswith("$B$2:$D$7")
    assert book.calculation.calcMode == "autoNoTable"


def test_direction_specific_decisions_and_empty_output_remain_valid():
    result = sample_result()
    decisions = {"forward": {"include": False, "notes": "Removed"}}
    data = to_em_workbook_data(result, RUN, decisions)
    assert data[EM_SHEETS[0]] == []
    assert len(data[EM_SHEETS[1]]) == 1
    book = openpyxl.load_workbook(io.BytesIO(build_em_excel(result, RUN, DEFAULT_SETTINGS, decisions)))
    assert book[EM_SHEETS[0]]["C7"].value is None
    assert book[EM_SHEETS[1]]["C7"].value == "Baker, Bailey"
    csv_rows = list(csv.DictReader(io.StringIO(build_em_assignment_csv(result, decisions).decode("utf-8-sig"))))
    assert len(csv_rows) == 1
    assert csv_rows[0]["Evaluation direction"] == "Faculty evaluates resident"


def test_uncertain_pair_is_held_until_included_and_names_are_literal():
    result = sample_result()
    row = result["matches"][0]
    row.update(status="Needs review", evaluator="=1+1")
    assert to_em_workbook_data(result, RUN)[EM_SHEETS[0]] == []
    decisions = {"forward": {"include": True, "notes": "@reviewed"}}
    book = openpyxl.load_workbook(io.BytesIO(build_em_excel(result, RUN, DEFAULT_SETTINGS, decisions)))
    assert book[EM_SHEETS[0]]["C7"].value == "=1+1"
    assert book[EM_SHEETS[0]]["C7"].data_type == "s"
    csv_rows = list(csv.DictReader(io.StringIO(build_em_assignment_csv(result, decisions).decode("utf-8-sig"))))
    assert csv_rows[0]["Evaluator"] == "'=1+1"
    assert csv_rows[0]["Notes"] == "'@reviewed"


def test_overlap_download_keeps_source_dates_and_below_threshold_rows():
    result = sample_result()
    result["evidence"] = [{"resident": "Able, Alice", "attending": "Baker, Bailey", "resident_shift_key": "shift-1", "date": "2026-11-16", "overlap_start": "2026-11-16T22:00:00", "overlap_end": "2026-11-17T06:00:00", "overlap_minutes": 480, "qualifies_for_match": False, "source_refs": ["Resident schedule row 8", "Faculty schedule row 12"]}]
    rows = list(csv.DictReader(io.StringIO(build_em_overlap_csv(result).decode("utf-8-sig"))))
    assert rows[0]["Resident shift date"] == "2026-11-16"
    assert rows[0]["Overlap minutes"] == "480"
    assert rows[0]["Pair meets matching rule"] == "False"
    assert "Faculty schedule row 12" in rows[0]["Source refs"]
