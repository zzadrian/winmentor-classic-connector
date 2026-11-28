import base64
import calendar
import json
from pathlib import Path

import pytest
import xlrd

from winmentor_connector.errors import ConnectorError
from winmentor_connector.models import Request
from winmentor_connector.timesheets import export


def fixture():
    return json.loads((Path(__file__).resolve().parents[1] / "examples/timesheet.json").read_text())


def test_biff_matches_verified_lab_input_all_44_columns():
    req = Request.parse(fixture())
    result = export(req)
    book = xlrd.open_workbook(file_contents=base64.b64decode(result["content_base64"]))
    assert book.biff_version == 80
    sheet = book.sheet_by_name("pontaj")
    assert (sheet.nrows, sheet.ncols) == (3, 44)
    expected = [
        2026,
        10,
        "TSTP",
        "",
        910001,
        *req.payload["employees"][0]["days"],
        10,
        0,
        0,
        0,
        11,
        0,
        0,
        0,
    ]
    assert sheet.row_values(2) == expected
    assert result["totals"] == [
        {"employee": 910001, "hours": 168, "worked_days": 21, "holiday_days": 1}
    ]
    assert not result["imported"]
    assert "ACTIVE_DAYS_NOT_VALIDATED" in result["warnings"]


@pytest.mark.parametrize("year,month", [(2026, 2), (2028, 2), (2026, 4)])
def test_short_month_padding_and_part_time(year, month):
    raw = fixture()
    raw.update(year=year, month=month)
    days = [4] * calendar.monthrange(year, month)[1]
    raw["payload"]["employees"][0]["days"] = days
    result = export(Request.parse(raw))
    sheet = xlrd.open_workbook(
        file_contents=base64.b64decode(result["content_base64"])
    ).sheet_by_index(0)
    assert sheet.ncols == 44
    assert sheet.row_values(2)[5:36] == days + [""] * (31 - len(days))
    assert result["totals"][0]["worked_days"] == len(days)
    assert result["totals"][0]["hours"] == 4 * len(days)


@pytest.mark.parametrize("value", ["Cm", '=HYPERLINK("bad")', True, 25, -1, 1.5])
def test_unproven_codes_and_formulas_rejected(value):
    raw = fixture()
    raw["payload"]["employees"][0]["days"][0] = value
    with pytest.raises(ConnectorError):
        Request.parse(raw)


def test_duplicate_employee_is_not_silently_overwritten():
    raw = fixture()
    raw["payload"]["employees"] *= 2
    with pytest.raises(ConnectorError, match="DUPLICATE_EMPLOYEE"):
        Request.parse(raw)
