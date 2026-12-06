"""PDF export of the same rows the JSON export returns."""

from __future__ import annotations

import json
from io import BytesIO
from textwrap import wrap

from pypdf import PdfWriter


RECORD_ATTACHMENT = "attendance-records.json"

def build_pdf(rows: list[dict[str, object]], *, request_id: str, tenant_id: str, entity_id: str, role: str) -> bytes:
    lines = [
        f"request_id: {request_id}",
        f"tenant_id: {tenant_id}",
        f"entity_id: {entity_id}",
        f"role: {role}",
        f"record_count: {len(rows)}",
        "",
    ]
    for row in rows:
        lines.append("---")
        for name in row:
            value = "" if row[name] is None else str(row[name])
            visible = value.replace("\n", r"\n").replace("\r", r"\r").replace("\t", r"\t")
            visible = visible.encode("cp1252", errors="backslashreplace").decode("cp1252")
            lines.extend(wrap(f"{name}: {visible}", width=96, subsequent_indent="  ") or [f"{name}:"])
        lines.append("")
    writer = PdfWriter(clone_from=BytesIO(_render(lines)))
    writer.add_attachment(RECORD_ATTACHMENT, json.dumps(rows, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _render(lines: list[str]) -> bytes:
    pages = _pages(lines)
    objects: list[bytes] = []

    def add(payload: bytes) -> int:
        objects.append(payload)
        return len(objects)

    page_ids: list[int] = []
    content_ids: list[int] = []
    for lines_on_page in pages:
        content = _content_stream(lines_on_page)
        content_ids.append(
            add(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
        )
        page_ids.append(0)
    pages_id = add(b"")
    catalog_id = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)
    for index, content_id in enumerate(content_ids):
        page_ids[index] = add(
            b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
            b"/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Courier "
            b"/Encoding /WinAnsiEncoding >> >> >> >>"
            % (pages_id, content_id)
        )
    kids = b" ".join(b"%d 0 R" % page_id for page_id in page_ids)
    objects[pages_id - 1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(page_ids), kids)
    return _assemble(objects, catalog_id)


def _pages(lines: list[str]) -> list[list[str]]:
    page_size = 48
    if not lines:
        return [[]]
    return [lines[index : index + page_size] for index in range(0, len(lines), page_size)]


def _content_stream(lines: list[str]) -> bytes:
    commands = ["BT", "/F1 9 Tf", "40 760 Td", "12 TL"]
    for line in lines:
        commands.append(f"({_escape(line)}) Tj")
        commands.append("T*")
    commands.append("ET")
    return "\n".join(commands).encode("cp1252")


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _assemble(objects: list[bytes], catalog_id: int) -> bytes:
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, payload in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode("ascii"))
        output.extend(payload)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    )
    return bytes(output)
