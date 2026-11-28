"""BIFF8 XLS export of the 44-column daily timesheet structure tested in TESTDEV."""

import base64
import hashlib
from io import BytesIO

import xlwt

from .errors import ConnectorError
from .models import Request


def export(request: Request):
    if request.operation != "timesheet.export":
        raise ConnectorError("CAPABILITY_UNAVAILABLE")
    workbook = xlwt.Workbook(encoding="utf-8")
    sheet = workbook.add_sheet("pontaj")
    heading = xlwt.easyxf(
        "font: bold on; pattern: pattern solid, fore_colour ice_blue; align: horiz center"
    )
    cell = xlwt.easyxf("align: horiz center")
    headers = [
        "An",
        "Luna",
        "Simbol formatie",
        "Identificator formatie",
        "Marca",
        *range(1, 32),
        "AVANS",
        "",
        "",
        "",
        "LICHIDARE",
        "",
        "",
        "",
    ]
    second = [""] * 36 + ["Zile lucrate", "Ore suplim. I", "Ore suplim. II", "Ore noapte"] * 2
    for col, value in enumerate(headers):
        sheet.write(0, col, value, heading)
        sheet.write(1, col, second[col], heading)
        sheet.col(col).width = 3000 if col < 5 or col > 35 else 1100
    totals = []
    for index, employee in enumerate(request.payload["employees"], 2):
        days = employee["days"] + [""] * (31 - len(employee["days"]))
        advance = sum(type(v) is int for v in days[:15])
        remainder = sum(type(v) is int for v in days[15:])
        values = [
            request.year,
            request.month,
            employee["team"],
            "",
            employee["number"],
            *days,
            advance,
            0,
            0,
            0,
            remainder,
            0,
            0,
            0,
        ]
        for col, value in enumerate(values):
            sheet.write(index, col, value, cell)
        totals.append(
            {
                "employee": employee["number"],
                "hours": sum(v for v in days if type(v) is int),
                "worked_days": advance + remainder,
                "holiday_days": days.count("Co"),
            }
        )
    sheet.set_panes_frozen(True)
    sheet.set_horz_split_pos(2)
    sheet.set_vert_split_pos(5)
    output = BytesIO()
    workbook.save(output)
    raw = output.getvalue()
    return {
        "verification": "artifact_generated",
        "imported": False,
        "filename": f"pontaj-{request.year:04}-{request.month:02}.xls",
        "mime_type": "application/vnd.ms-excel",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "content_base64": base64.b64encode(raw).decode(),
        "start_row": 3,
        "start_column": 1,
        "columns": 44,
        "totals": totals,
        "warnings": [
            "ACTIVE_DAYS_NOT_VALIDATED",
            "MANUAL_WINMENTOR_IMPORT_REQUIRED",
            "PAYROLL_NOT_VALIDATED",
        ],
    }
