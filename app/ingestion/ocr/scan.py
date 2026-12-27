"""OCR for the scanned reception register.

RapidOCR reads the page. A value is kept only when it matches the expected
shape: an employee id like E007, a clock time HH:MM, or a known status word.
Handwriting that fails that check is stored as unconfirmed. A smudged
check-out is left empty rather than guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from threading import Lock

import numpy as np
from PIL import Image, ImageOps
from rapidocr_onnxruntime import RapidOCR
from rapidocr_onnxruntime.utils.infer_engine import ONNXRuntimeError

from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.errors import IngestError, OCRUnavailable
from app.ingestion.fields import REVIEW_THRESHOLD, STATUS_MAP, TIME_TEXT
from app.ingestion.limits import MAX_IMAGE_PIXELS

MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
SMUDGE_CONFIDENCE = 0.42
SMUDGE_NOTE = (
    "Check-out is smudged. Keep status present only if the mark is readable, "
    "and do not invent a check-out time."
)
_ENGINE: RapidOCR | None = None
_OCR_LOCK = Lock()


@dataclass(frozen=True)
class Token:
    text: str
    score: float
    x: float
    y: float


def parse_attendance_image(
    path: Path,
    context: RequestContext,
    *,
    source_file: str | None = None,
) -> list[AttendanceRecord]:
    label = source_file or path.as_posix()
    try:
        with Image.open(path) as opened:
            if opened.width * opened.height > MAX_IMAGE_PIXELS:
                raise IngestError("attendance scan exceeds the image size limit", source_file=label)
            image = opened.convert("RGB")
    except (OSError, Image.DecompressionBombError):
        raise IngestError("invalid attendance scan", source_file=label) from None

    try:
        tokens = _read(image)
        if not any("reception" in token.text.lower() for token in tokens):
            raise IngestError("scan is not a reception register", source_file=label, source_page_or_row="page 1")

        attendance_date, date_score = _date(image, tokens)
        if attendance_date is None:
            raise IngestError("scan date could not be read", source_file=label, source_page_or_row="page 1")

        rows = _rows(tokens)
        if not rows:
            raise IngestError("scan did not contain attendance lines", source_file=label, source_page_or_row="page 1")

        records: list[AttendanceRecord] = []
        for index, row in enumerate(rows, start=1):
            records.append(
                _record(
                    image=image,
                    row=row,
                    line_number=index,
                    attendance_date=attendance_date,
                    date_score=date_score,
                    context=context,
                    source_file=label,
                )
            )
        return records
    except (ONNXRuntimeError, MemoryError):
        raise OCRUnavailable("OCR inference could not complete; retry the scan or provide a smaller image", source_file=label) from None


def _engine() -> RapidOCR:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1, det_limit_type="max")
    return _ENGINE


def _read(image: Image.Image) -> list[Token]:
    # The supported register's title, date and rows occupy the top 950 pixels.
    # Preserve the original page recognition scale while omitting its footer.
    prepared = ImageOps.autocontrast(image.convert("L")).crop((0, 0, image.width, min(image.height, 950)))
    scale = min(2.0, 2000 / max(image.size))
    width, height = max(1, round(prepared.width * scale)), max(1, round(prepared.height * scale))
    x_scale, y_scale = width / prepared.width, height / prepared.height
    prepared = prepared.resize((width, height), Image.Resampling.LANCZOS)
    with _OCR_LOCK:
        result, _elapsed = _engine()(np.array(prepared))
    tokens: list[Token] = []
    for box, text, score in result or []:
        x = min(point[0] for point in box) / x_scale
        y = min(point[1] for point in box) / y_scale
        if str(text).strip():
            tokens.append(Token(text=str(text).strip(), score=float(score), x=x, y=y))
    return tokens


def _date_text(words: str) -> str | None:
    day_match = re.search(r"\b(\d{1,2})\b", words)
    month_match = re.search(r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\b", words, re.I)
    year_match = re.search(r"\b(20\d{2})\b", words)
    if day_match is None or month_match is None or year_match is None:
        return None
    try:
        return date(int(year_match.group(1)), MONTHS[month_match.group(1).lower()], int(day_match.group(1))).isoformat()
    except ValueError:
        return None


def _date(image: Image.Image, tokens: list[Token]) -> tuple[str | None, float]:
    band = [token for token in tokens if 150 <= token.y <= 250]
    words = " ".join(token.text for token in band)
    if found := _date_text(words):
        return found, min(token.score for token in band)
    crop_text, crop_score = _cell(image, (70, 160, 780, 270))
    return _date_text(crop_text), crop_score


def _rows(tokens: list[Token]) -> list[list[Token]]:
    data = sorted((token for token in tokens if token.y >= 400), key=lambda item: (item.y, item.x))
    groups: list[list[Token]] = []
    for token in data:
        if not groups or token.y - groups[-1][0].y > 45:
            groups.append([token])
        else:
            groups[-1].append(token)
    kept = []
    for group in groups:
        if min(token.y for token in group) > 900:
            continue
        if all(_is_header(token.text) for token in group):
            continue
        kept.append(group)
    return kept


def _is_header(text: str) -> bool:
    return text.lower() in {"emp id", "name", "status", "in", "out", "hours"}


def _record(
    *,
    image: Image.Image,
    row: list[Token],
    line_number: int,
    attendance_date: str,
    date_score: float,
    context: RequestContext,
    source_file: str,
) -> AttendanceRecord:
    top = min(token.y for token in row) - 15
    bottom = max(token.y for token in row) + 55
    employee_id, id_score, id_corrected = _employee_id(image, row, line_number)
    if id_corrected and id_score < REVIEW_THRESHOLD:
        employee_id = "unreadable"
    # Status is a separate column and its OCR box can start just left of x=520.
    name, name_score = _join(row, 180, 500)
    if not name:
        name, name_score = _cell(image, (200, top, 500, bottom))
    status, raw_status, status_score = _status(image, row, top, bottom)
    check_in, in_score, in_rejected = _clock(image, row, top, bottom, 640, 800)
    # Leave space before the Hours column because OCR boxes can start left of the printed column.
    check_out, out_score, out_rejected = _clock(image, row, top, bottom, 800, 960)
    hours = _hours_between(check_in, check_out)
    smudged = in_rejected or out_rejected
    scores = [
        score
        for score in (date_score, id_score, name_score, status_score, in_score, out_score)
        if score is not None and score > 0
    ]
    confidence = min(scores) if scores else SMUDGE_CONFIDENCE
    if smudged:
        confidence = min(confidence, SMUDGE_CONFIDENCE)
    confirmed = (
        not id_corrected
        and bool(name)
        and re.fullmatch(r"E\d{3}", employee_id) is not None
        and status is not None
        and not smudged
        and confidence >= REVIEW_THRESHOLD
    )
    note = SMUDGE_NOTE if smudged else None
    if id_corrected and note is None:
        note = "Employee id was read with a corrected character and needs review."
    return AttendanceRecord(
        attendance_date=attendance_date,
        employee_id=employee_id,
        employee_name=name,
        department="Reception",
        entity_id=context.entity_id,
        status=status,  # type: ignore[arg-type]
        check_in=check_in,
        check_out=check_out,
        total_hours=hours,
        source_file=source_file,
        source_page_or_row=f"page 1, line {line_number}",
        extraction_confidence=round(confidence, 2),
        review_status="accepted" if confirmed else "needs_review",
        product_id=context.product_id,
        tenant_id=context.tenant_id,
        module=context.module,
        classification=context.classification,
        raw_status=raw_status,
        note=note,
    )


ID_BOXES = (
    (60, 430, 230, 540),
    (60, 545, 230, 655),
    (55, 655, 230, 770),
)


def _employee_id(image: Image.Image, row: list[Token], line_number: int) -> tuple[str, float, bool]:
    text, score = _join(row, 0, 220)
    found = _best_id([text], score)
    if found is not None and not found[2]:
        return found
    if line_number > len(ID_BOXES):
        return "unreadable", 0.0, False
    box = ID_BOXES[line_number - 1]
    cell_text, cell_score = _cell(image, box)
    binary_text, binary_score = _cell(image, box, threshold=140)
    for candidate, candidate_score in ((cell_text, cell_score), (binary_text, binary_score), (text, score)):
        chosen = _best_id([candidate], candidate_score)
        if chosen is not None and not chosen[2]:
            return chosen
    for candidate, candidate_score in ((binary_text, binary_score), (cell_text, cell_score), (text, score)):
        chosen = _best_id([candidate], candidate_score)
        if chosen is not None:
            return chosen
    return "unreadable", 0.0, False


def _best_id(texts: list[str], score: float) -> tuple[str, float, bool] | None:
    for text in texts:
        match = re.search(r"E\d{3}", text.upper())
        if match:
            return match.group(0), score, False
        normalized, corrected = _normalize_id(text)
        if corrected and re.fullmatch(r"E\d{3}", normalized):
            return normalized, score, True
    return None


def _normalize_id(text: str) -> tuple[str, bool]:
    compact = re.sub(r"[^A-Za-z0-9]", "", text).upper()
    if re.fullmatch(r"E\d{3}", compact):
        return compact, False
    if compact.startswith("E"):
        mapped = "E" + "".join({"D": "0", "O": "0", "Q": "0", "I": "1", "L": "1"}.get(char, char) for char in compact[1:])
        if re.fullmatch(r"E\d{3}", mapped):
            return mapped, True
    return compact, False


def _status(image: Image.Image, row: list[Token], top: float, bottom: float) -> tuple[str | None, str | None, float | None]:
    text, score = _join(row, 500, 660)
    if text.lower() not in STATUS_MAP:
        text, score = _cell(image, (500, top, 680, bottom))
    status = STATUS_MAP.get(text.lower())
    if status is None:
        return None, text or None, None
    return status, text, score


def _clock(
    image: Image.Image,
    row: list[Token],
    top: float,
    bottom: float,
    left: float,
    right: float,
) -> tuple[str | None, float | None, bool]:
    text, score = _join(row, left, right)
    if TIME_TEXT.fullmatch(text):
        return text, score, False
    cell_text, cell_score = _cell(image, (left, top, right, bottom))
    if TIME_TEXT.fullmatch(cell_text):
        return cell_text, cell_score, False
    rejected = bool(text or cell_text)
    return None, None, rejected


def _hours_between(check_in: str | None, check_out: str | None) -> float | None:
    if check_in is None or check_out is None:
        return None
    start_hour, start_minute = (int(part) for part in check_in.split(":"))
    end_hour, end_minute = (int(part) for part in check_out.split(":"))
    minutes = (end_hour * 60 + end_minute) - (start_hour * 60 + start_minute)
    if minutes < 0:
        return None
    return round(minutes / 60, 2)


def _join(row: list[Token], left: float, right: float) -> tuple[str, float]:
    chosen = [token for token in row if left <= token.x < right and not _is_header(token.text)]
    if not chosen:
        return "", 0.0
    chosen.sort(key=lambda token: token.x)
    return " ".join(token.text for token in chosen), min(token.score for token in chosen)


def _cell(
    image: Image.Image,
    box: tuple[float, float, float, float],
    *,
    threshold: int | None = None,
) -> tuple[str, float]:
    left, top, right, bottom = (int(value) for value in box)
    left = max(left, 0)
    top = max(top, 0)
    right = min(right, image.width)
    bottom = min(bottom, image.height)
    if right <= left or bottom <= top:
        return "", 0.0
    crop = image.crop((left, top, right, bottom)).convert("L")
    if threshold is not None:
        crop = crop.point(lambda pixel: 0 if pixel < threshold else 255)
    crop = ImageOps.autocontrast(crop)
    crop = crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS)
    with _OCR_LOCK:
        result, _elapsed = _engine()(np.array(crop))
    if not result:
        return "", 0.0
    pieces = sorted(result, key=lambda item: min(point[0] for point in item[0]))
    text = " ".join(str(item[1]).strip() for item in pieces if str(item[1]).strip())
    score = min(float(item[2]) for item in pieces)
    return text, score
