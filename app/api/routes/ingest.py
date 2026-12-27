"""Upload a file and report the job. Parsing stays synchronous for this slice."""

from __future__ import annotations

import hashlib
import re
import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel

from app.api.deps import PROTECTED_RESPONSES, AuthorizedCall, require_context
from app.ingestion.errors import IngestError
from app.ingestion.ingest import ingest_file
from app.ingestion.limits import MAX_UPLOAD_BYTES
from app.stores.metadata.store import MetadataStore, StoredJob
from app.stores.vector.index import IndexFailure, VectorIndex

router = APIRouter()


class IngestResponse(BaseModel):
    job_id: str
    request_id: str
    validation_result: str
    checksum: str | None
    status: str
    record_count: int
    failures: list[str]


class JobStatusResponse(BaseModel):
    job_id: str
    request_id: str
    stage: str
    error: str | None
    checksum: str | None
    normalized_record_count: int
    completion_state: str
    status: str


@router.post(
    "/ingest",
    response_model=IngestResponse,
    responses={
        **PROTECTED_RESPONSES,
        400: {"description": "The file could not be ingested. The body has detail and request_id."},
        409: {"description": "The upload conflicts with retained source evidence."},
        413: {"description": "The upload exceeds the attendance file size limit."},
        503: {"description": "Attendance metadata is temporarily unavailable."},
    },
)
def ingest(
    request: Request,
    file: UploadFile = File(..., json_schema_extra={"format": "binary", "contentMediaType": "application/octet-stream"}),
    authorized: AuthorizedCall = Depends(require_context),
) -> IngestResponse:
    store: MetadataStore = request.app.state.store
    job_id = str(uuid.uuid4())
    store.create_job(
        job_id=job_id,
        request_id=authorized.request_id,
        key_id=authorized.key_id,
        context=authorized.context,
    )
    request.state.ingest_job_id = job_id
    directory = Path(tempfile.mkdtemp())
    source_name = "upload.bin"
    target = directory / source_name
    checksum = None
    try:
        try:
            source_name = _upload_name(file.filename)
            target = directory / source_name
            payload = file.file.read(MAX_UPLOAD_BYTES + 1)
            if len(payload) > MAX_UPLOAD_BYTES:
                store.finish_job(
                    job_id, status="failed", stage="failed", checksum=None, record_count=0,
                    error_text="upload exceeds the file size limit", source_file=source_name,
                )
                raise HTTPException(status_code=413, detail="attendance_upload_too_large")
            target.write_bytes(payload)
            checksum = hashlib.sha256(payload).hexdigest()
            result = ingest_file(store, target, authorized.context, root=directory)
        except IngestError as exc:
            store.finish_job(
                job_id,
                status="failed",
                stage="failed",
                checksum=checksum,
                record_count=0,
                error_text=str(exc),
                source_file=source_name,
            )
            raise
        except HTTPException:
            raise
        except Exception:
            store.finish_job(
                job_id,
                status="failed",
                stage="failed",
                checksum=None,
                record_count=0,
                error_text="ingest failed",
                source_file=source_name,
            )
            raise
        status = "unchanged" if result.status == "unchanged" else "completed"
        index: VectorIndex = request.app.state.vector_index
        try:
            # A metadata marker can survive a reset of the vector store.
            index.index_document(
                store,
                authorized.context,
                result.document_id,
                store.superseded_document_ids(authorized.context, result.source_file),
            )
        except IndexFailure as exc:
            store.finish_job(
                job_id,
                status="index_failed",
                stage="index_failed",
                checksum=result.checksum,
                record_count=result.record_count,
                error_text=exc.reason,
                source_file=result.source_file,
            )
            return IngestResponse(
                job_id=job_id,
                request_id=authorized.request_id,
                validation_result="valid",
                checksum=result.checksum,
                status="index_failed",
                record_count=result.record_count,
                failures=[exc.reason],
            )
        store.finish_job(
            job_id,
            status=status,
            stage=status,
            checksum=result.checksum,
            record_count=result.record_count,
            error_text=None,
            source_file=result.source_file,
        )
        return IngestResponse(
            job_id=job_id,
            request_id=authorized.request_id,
            validation_result="valid",
            checksum=result.checksum,
            status=status,
            record_count=result.record_count,
            failures=[],
        )
    finally:
        target.unlink(missing_ok=True)
        directory.rmdir()


@router.get(
    "/ingest/{job_id}",
    response_model=JobStatusResponse,
    responses={
        **PROTECTED_RESPONSES,
        404: {"description": "No job with this id is visible in the caller's scope."},
    },
)
def ingest_status(
    job_id: str,
    request: Request,
    authorized: AuthorizedCall = Depends(require_context),
) -> JobStatusResponse:
    store: MetadataStore = request.app.state.store
    job = store.get_job(authorized.context, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return _status(job)


def _upload_name(filename: str | None) -> str:
    """Keep the uploaded name, but never a path that leaves the temp directory."""

    candidate = (filename or "upload.bin").replace(chr(92), "/").rsplit("/", 1)[-1]
    if candidate in {"", ".", ".."}:
        return "upload.bin"
    if (len(candidate.encode("utf-8", errors="replace")) > 240
        or re.search(r'[<>:"|?*\x00-\x1f]', candidate)
        or candidate.endswith((".", " "))
        or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", candidate.split(".", 1)[0])):
        raise IngestError("invalid attendance filename", source_file="upload.bin")
    return candidate


def _status(job: StoredJob) -> JobStatusResponse:
    if job.status in {"completed", "unchanged"}:
        completion = "complete"
    elif job.status in {"failed", "index_failed"}:
        completion = "failed"
    else:
        completion = "in_progress"
    return JobStatusResponse(
        job_id=job.id,
        request_id=job.request_id,
        stage=job.stage,
        error=job.error_text,
        checksum=job.checksum,
        normalized_record_count=job.record_count,
        completion_state=completion,
        status=job.status,
    )
