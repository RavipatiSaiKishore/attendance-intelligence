"""Generate synthetic attendance files for the four required input types.

Nothing in this output is a real employee record. Names, emails, and companies
are fictional. Emails use the reserved .example domain.

Install the generators, then run from the repository root:

    py -3 -m pip install openpyxl python-docx reportlab pillow
    py -3 scripts/generate_sample_data.py
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from docx import Document
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "sample_data"

PRODUCT_ID = "attendance_intelligence"
MODULE = "attendance"
CLASSIFICATION = "internal"

ENGINEERING = [
    ("2026-03-09", "E001", "Priya Nair", "Present", "present", "09:05", "18:02", 8.95),
    ("2026-03-09", "E002", "Arun Mehta", "WFH", "work_from_home", "09:30", "17:45", 8.25),
    ("2026-03-10", "E001", "Priya Nair", "Present", "present", "09:00", "18:10", 9.17),
    ("2026-03-10", "E002", "Arun Mehta", "Absent", "absent", None, None, 0),
    ("2026-03-11", "E001", "Priya Nair", "Present", "present", "09:12", "17:55", 8.72),
    ("2026-03-11", "E002", "Arun Mehta", "Present", "present", "09:40", "18:05", 8.42),
    ("2026-03-12", "E001", "Priya Nair", "Leave", "leave", None, None, 0),
    ("2026-03-12", "E002", "Arun Mehta", "Present", "present", "09:08", "18:00", 8.87),
    ("2026-03-13", "E001", "Priya Nair", "Present", "present", "09:01", "17:50", 8.82),
    ("2026-03-13", "E002", "Arun Mehta", "WFH", "work_from_home", "10:00", "18:00", 8.00),
]

FINANCE = [
    ("2026-03-09", "E003", "Kavya Iyer", "P", "present", "09:15", "18:00", 8.75, "kavya.iyer@northwind.example"),
    ("2026-03-09", "E004", "Rohan Das", "P", "present", "09:20", "18:10", 8.83, "rohan.das@northwind.example"),
    ("2026-03-10", "E003", "Kavya Iyer", "P", "present", "09:05", "17:40", 8.58, "kavya.iyer@northwind.example"),
    ("2026-03-10", "E004", "Rohan Das", "L", "leave", None, None, 0, "rohan.das@northwind.example"),
    ("2026-03-11", "E003", "Kavya Iyer", "WFH", "work_from_home", "09:00", "17:30", 8.50, "kavya.iyer@northwind.example"),
    ("2026-03-11", "E004", "Rohan Das", "P", "present", "09:25", "18:05", 8.67, "rohan.das@northwind.example"),
    ("2026-03-12", "E003", "Kavya Iyer", "P", "present", "09:10", "18:00", 8.83, "kavya.iyer@northwind.example"),
    ("2026-03-12", "E004", "Rohan Das", "A", "absent", None, None, 0, "rohan.das@northwind.example"),
    ("2026-03-13", "E003", "Kavya Iyer", "P", "present", "09:00", "17:45", 8.75, "kavya.iyer@northwind.example"),
    ("2026-03-13", "E004", "Rohan Das", "P", "present", "09:18", "18:00", 8.70, "rohan.das@northwind.example"),
]

PEOPLE_OPS = [
    ("9 March 2026", "2026-03-09", "E005", "Meera Shah", "Present", "present", "09:30", "18:00", 8.50),
    ("10 March 2026", "2026-03-10", "E005", "Meera Shah", "Present", "present", "09:25", "17:55", 8.50),
    ("11 March 2026", "2026-03-11", "E005", "Meera Shah", "On Leave", "leave", None, None, 0),
    ("12 March 2026", "2026-03-12", "E005", "Meera Shah", "Present", "present", "09:40", "18:10", 8.50),
    ("13 March 2026", "2026-03-13", "E005", "Meera Shah", "Work from home", "work_from_home", "10:00", "17:30", 7.50),
]

FACILITIES = [
    ("09/03/2026", "2026-03-09", "E006", "Dev Patel", "Present", "present", "09:00", "17:30", 8.50),
    ("10/03/2026", "2026-03-10", "E006", "Dev Patel", "Present", "present", "08:50", "17:40", 8.83),
    ("11/03/2026", "2026-03-11", "E006", "Dev Patel", "Holiday", "holiday", None, None, 0),
    ("12/03/2026", "2026-03-12", "E006", "Dev Patel", "Present", "present", "09:05", "17:35", 8.50),
    ("13/03/2026", "2026-03-13", "E006", "Dev Patel", "Absent", "absent", None, None, 0),
]

RECEPTION = [
    ("E007", "Sana Qureshi", "P", "present", "08:55", "17:30", 8.58, 0.86, "accepted"),
    ("E008", "Vikram Rao", "P", "present", "09:10", "17:45", 8.58, 0.86, "accepted"),
    ("E009", "Lila Fernandes", "P", "present", "09:00", None, None, 0.42, "needs_review"),
]

SALES = [
    ("2026-03-09", "E101", "Neel Kapoor", "Present", "present", "09:00", "18:00", 9.00),
    ("2026-03-09", "E102", "Tara Bose", "Present", "present", "09:15", "18:00", 8.75),
    ("2026-03-10", "E101", "Neel Kapoor", "Present", "present", "09:02", "18:05", 9.05),
    ("2026-03-10", "E102", "Tara Bose", "WFH", "work_from_home", "09:30", "17:30", 8.00),
    ("2026-03-11", "E101", "Neel Kapoor", "Present", "present", "08:55", "17:50", 8.92),
    ("2026-03-11", "E102", "Tara Bose", "Present", "present", "09:10", "18:00", 8.83),
    ("2026-03-12", "E101", "Neel Kapoor", "Present", "present", "09:00", "18:00", 9.00),
    ("2026-03-12", "E102", "Tara Bose", "Absent", "absent", None, None, 0),
    ("2026-03-13", "E101", "Neel Kapoor", "Leave", "leave", None, None, 0),
    ("2026-03-13", "E102", "Tara Bose", "Present", "present", "09:20", "18:10", 8.83),
]


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def checksum(path: Path) -> str:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return digest


def record(
    *,
    attendance_date: str,
    employee_id: str,
    employee_name: str,
    department: str,
    entity_id: str,
    status: str,
    check_in: str | None,
    check_out: str | None,
    total_hours: float | None,
    source_file: str,
    source_page_or_row: str,
    tenant_id: str,
    extraction_confidence: float,
    review_status: str,
    sensitive_email: str | None = None,
    raw_status: str | None = None,
    note: str | None = None,
) -> dict:
    return {
        "attendance_date": attendance_date,
        "employee_id": employee_id,
        "employee_name": employee_name,
        "department": department,
        "entity_id": entity_id,
        "status": status,
        "check_in": check_in,
        "check_out": check_out,
        "total_hours": total_hours,
        "source_file": source_file,
        "source_page_or_row": source_page_or_row,
        "extraction_confidence": extraction_confidence,
        "review_status": review_status,
        "product_id": PRODUCT_ID,
        "tenant_id": tenant_id,
        "module": MODULE,
        "classification": CLASSIFICATION,
        "sensitive_email": sensitive_email,
        "raw_status": raw_status,
        "note": note,
    }


def blank(value: str | None) -> str:
    return "" if value is None else value


def write_engineering_csv(path: Path) -> list[dict]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "date",
                "employee_id",
                "employee_name",
                "department",
                "status",
                "check_in",
                "check_out",
                "total_hours",
            ]
        )
        for row in ENGINEERING:
            writer.writerow(
                [
                    row[0],
                    row[1],
                    row[2],
                    "Engineering",
                    row[3],
                    blank(row[5]),
                    blank(row[6]),
                    row[7],
                ]
            )
    source = rel(path)
    return [
        record(
            attendance_date=row[0],
            employee_id=row[1],
            employee_name=row[2],
            department="Engineering",
            entity_id="ENT-ENG",
            status=row[4],
            check_in=row[5],
            check_out=row[6],
            total_hours=row[7],
            source_file=source,
            source_page_or_row=f"row {index + 2}",
            tenant_id="tenant_a",
            extraction_confidence=1.0,
            review_status="accepted",
            raw_status=row[3],
        )
        for index, row in enumerate(ENGINEERING)
    ]


def write_sales_csv(path: Path) -> list[dict]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "date",
                "employee_id",
                "employee_name",
                "department",
                "status",
                "check_in",
                "check_out",
                "total_hours",
            ]
        )
        for row in SALES:
            writer.writerow(
                [
                    row[0],
                    row[1],
                    row[2],
                    "Sales",
                    row[3],
                    blank(row[5]),
                    blank(row[6]),
                    row[7],
                ]
            )
    source = rel(path)
    return [
        record(
            attendance_date=row[0],
            employee_id=row[1],
            employee_name=row[2],
            department="Sales",
            entity_id="ENT-SALES",
            status=row[4],
            check_in=row[5],
            check_out=row[6],
            total_hours=row[7],
            source_file=source,
            source_page_or_row=f"row {index + 2}",
            tenant_id="tenant_b",
            extraction_confidence=1.0,
            review_status="accepted",
            raw_status=row[3],
        )
        for index, row in enumerate(SALES)
    ]


def write_finance_xlsx(path: Path) -> list[dict]:
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Attendance"
    headers = [
        "Attendance Date",
        "Emp ID",
        "Name",
        "Dept",
        "Attendance Status",
        "In Time",
        "Out Time",
        "Hours",
        "Email",
    ]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in FINANCE:
        sheet.append(
            [
                datetime.strptime(row[0], "%Y-%m-%d"),
                row[1],
                row[2],
                "Finance",
                row[3],
                blank(row[5]),
                blank(row[6]),
                row[7],
                row[8],
            ]
        )
    for cell in sheet["A"][1:]:
        cell.number_format = "DD-MMM-YYYY"
    sheet.auto_filter.ref = "A1:I11"
    sheet.freeze_panes = "A2"

    legend = workbook.create_sheet("Legend")
    legend.append(["Code", "Canonical status"])
    legend.append(["P", "present"])
    legend.append(["A", "absent"])
    legend.append(["L", "leave"])
    legend.append(["WFH", "work_from_home"])
    legend["A1"].font = Font(bold=True)
    legend["B1"].font = Font(bold=True)
    workbook.save(path)

    source = rel(path)
    return [
        record(
            attendance_date=row[0],
            employee_id=row[1],
            employee_name=row[2],
            department="Finance",
            entity_id="ENT-FIN",
            status=row[4],
            check_in=row[5],
            check_out=row[6],
            total_hours=row[7],
            source_file=source,
            source_page_or_row=f"Attendance!row {index + 2}",
            tenant_id="tenant_a",
            extraction_confidence=1.0,
            review_status="accepted",
            sensitive_email=row[8],
            raw_status=row[3],
            note="Email is synthetic and should be masked for roles that cannot see contact fields.",
        )
        for index, row in enumerate(FINANCE)
    ]


def write_people_ops_docx(path: Path) -> list[dict]:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = Document()
    document.add_heading("Northwind Labs — People Ops attendance", level=1)
    document.add_paragraph(
        "Synthetic sample for the week of 9 March 2026 to 13 March 2026. "
        "These are not real employee records. Upload this file as tenant_a."
    )
    table = document.add_table(rows=1, cols=8)
    table.style = "Table Grid"
    headers = ["Date", "Employee", "ID", "Department", "Status", "In", "Out", "Hours"]
    for cell, header in zip(table.rows[0].cells, headers):
        cell.text = header
    for row in PEOPLE_OPS:
        cells = table.add_row().cells
        values = [
            row[0],
            row[3],
            row[2],
            "People Ops",
            row[4],
            blank(row[6]),
            blank(row[7]),
            str(row[8]),
        ]
        for cell, value in zip(cells, values):
            cell.text = value
    document.add_paragraph(
        "Statuses in this document use full words. "
        "On Leave means leave. Work from home means work_from_home."
    )
    document.save(path)

    source = rel(path)
    return [
        record(
            attendance_date=row[1],
            employee_id=row[2],
            employee_name=row[3],
            department="People Ops",
            entity_id="ENT-HR",
            status=row[5],
            check_in=row[6],
            check_out=row[7],
            total_hours=row[8],
            source_file=source,
            source_page_or_row=f"page 1, table row {index + 2}",
            tenant_id="tenant_a",
            extraction_confidence=1.0,
            review_status="accepted",
            raw_status=row[4],
        )
        for index, row in enumerate(PEOPLE_OPS)
    ]


def write_facilities_pdf(path: Path) -> list[dict]:
    path.parent.mkdir(parents=True, exist_ok=True)
    styles = getSampleStyleSheet()
    story = [
        Paragraph("Northwind Labs — Facilities attendance log", styles["Title"]),
        Paragraph(
            "Text PDF, not a scan. Week of 9 March 2026 to 13 March 2026. "
            "Synthetic sample. 11 March 2026 is a facilities maintenance holiday "
            "for this employee only. Upload this file as tenant_a.",
            styles["BodyText"],
        ),
        Spacer(1, 12),
    ]
    data = [["Date", "Employee ID", "Employee", "Department", "Status", "In", "Out", "Hours"]]
    for row in FACILITIES:
        data.append(
            [
                row[0],
                row[2],
                row[3],
                "Facilities",
                row[4],
                blank(row[6]),
                blank(row[7]),
                str(row[8]),
            ]
        )
    table = Table(data, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E79")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#8FA6BF")),
                ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#F7F9FC")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(table)
    document = SimpleDocTemplate(str(path), pagesize=A4, title="Facilities attendance log")
    document.build(story)

    source = rel(path)
    return [
        record(
            attendance_date=row[1],
            employee_id=row[2],
            employee_name=row[3],
            department="Facilities",
            entity_id="ENT-FAC",
            status=row[5],
            check_in=row[6],
            check_out=row[7],
            total_hours=row[8],
            source_file=source,
            source_page_or_row=f"page 1, table row {index + 2}",
            tenant_id="tenant_a",
            extraction_confidence=1.0,
            review_status="accepted",
            raw_status=row[4],
        )
        for index, row in enumerate(FACILITIES)
    ]


def load_font(size: int, handwritten: bool) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            Path(r"C:\Windows\Fonts\Inkfree.ttf"),
            Path(r"C:\Windows\Fonts\segoesc.ttf"),
            Path(r"C:\Windows\Fonts\FREESCPT.TTF"),
        ]
        if handwritten
        else [
            Path(r"C:\Windows\Fonts\segoeui.ttf"),
            Path(r"C:\Windows\Fonts\arial.ttf"),
            Path(r"C:\Windows\Fonts\calibri.ttf"),
        ]
    )
    for candidate in candidates:
        if candidate.exists():
            return ImageFont.truetype(str(candidate), size)
    return ImageFont.load_default()


def write_reception_image(path: Path) -> list[dict]:
    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = 1100, 1500
    image = Image.new("RGB", (width, height), (236, 230, 214))
    draw = ImageDraw.Draw(image)
    printed = load_font(42, handwritten=False)
    small = load_font(24, handwritten=False)
    ink = load_font(34, handwritten=True)
    ink_small = load_font(28, handwritten=True)

    draw.rectangle((40, 40, width - 40, height - 40), outline=(90, 78, 60), width=3)
    draw.text((80, 80), "NORTHWIND LABS", font=printed, fill=(40, 40, 40))
    draw.text((80, 140), "Reception desk register  —  scanned copy", font=small, fill=(60, 60, 60))
    draw.text((80, 190), "Date: 12 March 2026", font=ink, fill=(25, 35, 80))
    draw.text((80, 250), "Synthetic sample. Not a real register.", font=small, fill=(80, 80, 80))

    columns = [80, 220, 520, 680, 830, 980]
    headers = ["Emp ID", "Name", "Status", "In", "Out", "Hours"]
    top = 340
    draw.line((70, top, width - 70, top), fill=(70, 60, 45), width=2)
    for x, header in zip(columns, headers):
        draw.text((x, top + 16), header, font=small, fill=(40, 40, 40))
    header_bottom = top + 70
    draw.line((70, header_bottom, width - 70, header_bottom), fill=(70, 60, 45), width=2)

    visible_rows = [
        ("E007", "Sana Qureshi", "P", "08:55", "17:30", "8.58"),
        ("E008", "Vikram Rao", "P", "09:10", "17:45", "8.58"),
        ("E009", "Lila Fernandes", "P", "09:00", "18:??", ""),
    ]
    row_top = header_bottom
    for index, values in enumerate(visible_rows):
        y = row_top + 30 + index * 110
        for x, value in zip(columns, values):
            draw.text((x, y), value, font=ink if index < 2 else ink_small, fill=(20, 30, 70))
        draw.line((70, y + 70, width - 70, y + 70), fill=(120, 110, 90), width=1)

    lila_out_box = (830, row_top + 30 + 2 * 110 - 10, 980, row_top + 30 + 2 * 110 + 55)
    for offset in range(8):
        draw.arc(
            (
                lila_out_box[0] + offset * 3,
                lila_out_box[1] + offset,
                lila_out_box[2] - offset,
                lila_out_box[3] + offset * 2,
            ),
            start=10,
            end=300,
            fill=(90, 80, 60),
            width=2,
        )

    draw.text((80, 1120), "Signed: front desk (sample)", font=ink, fill=(30, 40, 80))
    draw.ellipse((760, 1080, 980, 1280), outline=(120, 40, 40), width=4)
    draw.text((800, 1160), "SCANNED", font=small, fill=(120, 40, 40))

    random.seed(12)
    pixels = image.load()
    for _ in range(4000):
        x = random.randint(0, width - 1)
        y = random.randint(0, height - 1)
        shade = random.randint(180, 230)
        pixels[x, y] = (shade, shade - 8, shade - 16)

    image = image.rotate(1.4, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=(214, 206, 190))
    image = image.filter(ImageFilter.GaussianBlur(radius=0.4))
    image.save(path, format="PNG")

    source = rel(path)
    notes = {
        "E009": "Check-out is smudged. Keep status present only if the mark is readable, and do not invent a check-out time.",
    }
    return [
        record(
            attendance_date="2026-03-12",
            employee_id=row[0],
            employee_name=row[1],
            department="Reception",
            entity_id="ENT-REC",
            status=row[3],
            check_in=row[4],
            check_out=row[5],
            total_hours=row[6],
            source_file=source,
            source_page_or_row=f"page 1, line {index + 1}",
            tenant_id="tenant_a",
            extraction_confidence=row[7],
            review_status=row[8],
            raw_status=row[2],
            note=notes.get(row[0]),
        )
        for index, row in enumerate(RECEPTION)
    ]


def file_entry(path: Path, input_type: str, tenant_id: str, entity_id: str, row_count: int) -> dict:
    return {
        "path": rel(path),
        "input_type": input_type,
        "sha256": checksum(path),
        "row_count": row_count,
        "ingest_context": {
            "product_id": PRODUCT_ID,
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "module": MODULE,
            "classification": CLASSIFICATION,
        },
    }


def present_on(records: list[dict], tenant_id: str, day: str) -> list[str]:
    return sorted(
        row["employee_id"]
        for row in records
        if row["tenant_id"] == tenant_id
        and row["attendance_date"] == day
        and row["status"] == "present"
    )


def main() -> None:
    engineering_path = SAMPLE / "csv" / "tenant_a_engineering_week.csv"
    sales_path = SAMPLE / "csv" / "tenant_b_sales_week.csv"
    finance_path = SAMPLE / "xlsx" / "tenant_a_finance_week.xlsx"
    people_path = SAMPLE / "docx" / "tenant_a_people_ops_week.docx"
    facilities_path = SAMPLE / "pdf" / "tenant_a_facilities_week.pdf"
    reception_path = SAMPLE / "images" / "tenant_a_reception_12mar2026.png"

    records = []
    records.extend(write_engineering_csv(engineering_path))
    records.extend(write_sales_csv(sales_path))
    records.extend(write_finance_xlsx(finance_path))
    records.extend(write_people_ops_docx(people_path))
    records.extend(write_facilities_pdf(facilities_path))
    records.extend(write_reception_image(reception_path))

    files = [
        file_entry(engineering_path, "csv", "tenant_a", "ENT-ENG", len(ENGINEERING)),
        file_entry(sales_path, "csv", "tenant_b", "ENT-SALES", len(SALES)),
        file_entry(finance_path, "xlsx", "tenant_a", "ENT-FIN", len(FINANCE)),
        file_entry(people_path, "docx", "tenant_a", "ENT-HR", len(PEOPLE_OPS)),
        file_entry(facilities_path, "text_pdf", "tenant_a", "ENT-FAC", len(FACILITIES)),
        file_entry(reception_path, "scanned_image", "tenant_a", "ENT-REC", len(RECEPTION)),
    ]
    payload = {
        "description": (
            "Synthetic attendance only. Companies, people, and emails are fictional. "
            "Tenant and product are not stored inside the files. Attach ingest_context at upload time. "
            "A file must not be allowed to claim another tenant."
        ),
        "status_values": ["present", "absent", "leave", "holiday", "work_from_home"],
        "confidence_review_threshold": 0.80,
        "files": files,
        "records": records,
        "checks": {
            "tenant_a_present_on_2026-03-12": present_on(records, "tenant_a", "2026-03-12"),
            "tenant_b_present_on_2026-03-12": present_on(records, "tenant_b", "2026-03-12"),
            "needs_review": [
                row["employee_id"] for row in records if row["review_status"] == "needs_review"
            ],
        },
    }
    expected = SAMPLE / "expected" / "canonical_records.json"
    expected.parent.mkdir(parents=True, exist_ok=True)
    expected.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {len(records)} canonical records across {len(files)} files")
    for item in files:
        print(f"  {item['path']}  rows={item['row_count']}  sha256={item['sha256'][:12]}")


if __name__ == "__main__":
    main()
