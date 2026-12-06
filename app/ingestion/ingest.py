"""Ingest one attendance file. The same checksum in the same scope is not stored twice."""

from __future__ import annotations

import hashlib
from csv import Error as CsvError
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from zipfile import BadZipFile

from docx.opc.exceptions import PackageNotFoundError
from lxml.etree import XMLSyntaxError
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel
from pypdf.errors import PdfReadError

from app.domain.models import AttendanceRecord, RequestContext

from app.ingestion.errors import IngestError
from app.ingestion.extractors.csv_extractor import parse_attendance_csv
from app.ingestion.extractors.docx_extractor import parse_attendance_docx
from app.ingestion.extractors.pdf_extractor import parse_attendance_pdf
from app.ingestion.extractors.xlsx_extractor import parse_attendance_xlsx
from app.ingestion.ocr.scan import parse_attendance_image
if TYPE_CHECKING:
    from app.stores.metadata.store import MetadataStore

IngestStatus = Literal["created", "unchanged", "replaced", "restored"]


class IngestResult(BaseModel):
    document_id: str
    checksum: str
    status: IngestStatus
    version: int
    record_count: int
    source_file: str


PARSERS = {
    ".csv": parse_attendance_csv,
    ".xlsx": parse_attendance_xlsx,
    ".docx": parse_attendance_docx,
    ".pdf": parse_attendance_pdf,
    ".png": parse_attendance_image,
    ".jpg": parse_attendance_image,
    ".jpeg": parse_attendance_image,
}


def ingest_file(
    store: MetadataStore,
    path: Path,
    context: RequestContext,
    *,
    root: Path | None = None,
) -> IngestResult:
    parser = PARSERS.get(path.suffix.lower())
    if parser is None:
        raise IngestError(f"unsupported file type {path.suffix}", source_file=path.name)
    source_file = _source_label(path, root)
    try:
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        raise IngestError("could not read attendance file", source_file=source_file) from None
    active = store.find_active_document(context, checksum)
    if active is not None:
        return IngestResult(
            document_id=active.id,
            checksum=checksum,
            status="unchanged",
            version=active.version,
            record_count=active.record_count,
            source_file=active.source_file,
        )

    try:
        records = parser(path, context, source_file=source_file)
    except UnicodeError:
        raise IngestError("invalid attendance file encoding", source_file=source_file) from None
    except (BadZipFile, CsvError, InvalidFileException, PackageNotFoundError, PdfReadError, XMLSyntaxError):
        raise IngestError("invalid attendance file content", source_file=source_file) from None
    saved = store.save_document(
        context,
        source_file=source_file,
        checksum=checksum,
        records=records,
    )
    return IngestResult(
        document_id=saved.id,
        checksum=checksum,
        status=saved.status,  # type: ignore[arg-type]
        version=saved.version,
        record_count=saved.record_count,
        source_file=saved.source_file,
    )


def _source_label(path: Path, root: Path | None) -> str:
    resolved = path.resolve()
    if root is not None:
        try:
            return resolved.relative_to(root.resolve()).as_posix()
        except ValueError:
            return resolved.as_posix()
    return path.as_posix()
