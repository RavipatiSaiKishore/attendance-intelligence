"""Turn source files into canonical attendance records."""

from app.ingestion.errors import IngestError
from app.ingestion.ingest import IngestResult, ingest_file

__all__ = ["IngestError", "IngestResult", "ingest_file"]
