"""Excel export of the same rows the JSON export returns."""

from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook

from app.export.records import EXPORT_FIELDS


def build_xlsx(rows: list[dict[str, object]], *, request_id: str, tenant_id: str, entity_id: str, role: str) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Attendance"
    sheet["A1"] = "request_id"
    sheet["B1"] = request_id
    sheet["A2"] = "tenant_id"
    sheet["B2"] = tenant_id
    sheet["A3"] = "entity_id"
    sheet["B3"] = entity_id
    sheet["A4"] = "role"
    sheet["B4"] = role
    sheet["A5"] = "record_count"
    sheet["B5"] = len(rows)
    sheet.append([])
    sheet.append(list(EXPORT_FIELDS))
    for row_index, row in enumerate(rows, start=8):
        for column_index, name in enumerate(EXPORT_FIELDS, start=1):
            value = row[name]
            cell = sheet.cell(row=row_index, column=column_index, value=value)
            if isinstance(value, str):
                cell.data_type = "s"
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
