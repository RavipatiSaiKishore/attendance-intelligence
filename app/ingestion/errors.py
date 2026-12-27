"""Failures while reading a source file. Nothing is saved when parsing fails."""


class IngestError(Exception):
    def __init__(self, message: str, *, source_file: str, source_page_or_row: str | None = None) -> None:
        self.source_file = source_file
        self.source_page_or_row = source_page_or_row
        location = source_file if source_page_or_row is None else f"{source_file} {source_page_or_row}"
        super().__init__(f"{location}: {message}")


class IngestConflict(IngestError):
    """The upload would reuse evidence outside its original source scope."""


class OCRUnavailable(IngestError):
    """OCR could not complete because the inference engine was unavailable."""
