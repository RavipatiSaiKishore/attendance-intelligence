"""SQLite metadata store.

SQLAlchemy keeps the same tables usable against PostgreSQL later. This slice
uses SQLite so the ingest tests run without Docker. Every read and write adds
product, tenant, and module to the SQL itself.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Collection, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from threading import Lock

from sqlalchemy import create_engine, event, func, or_, select, text, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.domain.models import AttendanceRecord, AttendanceStatus, RequestContext
from app.ingestion.errors import IngestConflict, IngestError
from app.stores.metadata.errors import availability_failure
from app.stores.metadata.models import (
    AttendanceRecordRow, Base, ChunkRow, DocumentIndexRevision, DocumentRow, IngestJobRow,
)


@dataclass(frozen=True)
class StoredJob:
    id: str
    request_id: str
    key_id: str
    product_id: str
    tenant_id: str
    entity_id: str
    module: str
    role: str
    classification: str
    checksum: str | None
    status: str
    stage: str
    record_count: int
    error_text: str | None
    source_file: str | None


@dataclass(frozen=True)
class StoredChunk:
    id: str
    document_id: str
    record_id: int | None
    text: str
    employee_id: str | None
    employee_name: str | None
    source_file: str
    source_page_or_row: str
    extraction_confidence: float
    review_status: str
    product_id: str
    tenant_id: str
    entity_id: str
    module: str
    classification: str
    document_status: str
    document_version: int | None = None
    attendance_date: str | None = None
    attendance_status: AttendanceStatus | None = None
    department: str | None = None
    check_in: str | None = None
    check_out: str | None = None
    total_hours: float | None = None


@dataclass(frozen=True)
class ScopedAttendance:
    record: AttendanceRecord
    record_id: int
    document_id: str
    document_version: int


@dataclass(frozen=True)
class StoredDocument:
    id: str
    source_file: str
    version: int
    record_count: int
    status: str


class MetadataStore:
    def __init__(
        self, database_url: str = "sqlite:///:memory:", *, timeout_seconds: int = 5, initialize: bool = True,
    ) -> None:
        engine_kwargs = {}
        if database_url.startswith("sqlite"):
            engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": timeout_seconds}
            if ":memory:" in database_url:
                engine_kwargs["poolclass"] = StaticPool
        elif database_url.startswith("postgresql"):
            engine_kwargs["connect_args"] = {
                "connect_timeout": timeout_seconds, "options": f"-c statement_timeout={timeout_seconds * 1000}",
            }
            engine_kwargs["pool_timeout"] = timeout_seconds
        self.engine = create_engine(database_url, hide_parameters=True, **engine_kwargs)
        self._document_connection = Lock() if isinstance(self.engine.pool, StaticPool) else nullcontext()
        if self.engine.dialect.name == "sqlite":
            event.listen(self.engine, "connect", self._sqlite_lower)
        if initialize:
            Base.metadata.create_all(self.engine)
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    @staticmethod
    def _sqlite_lower(connection, _record) -> None:
        # SQLite's built-in lower() only handles ASCII. Match the adapter's Python lower().
        connection.create_function("lower", 1, lambda value: value.lower() if value else value, deterministic=True)

    @contextmanager
    def _session(self) -> Iterator[Session]:
        session = self._sessions()
        try:
            yield session
            session.commit()
        except Exception as exc:
            session.rollback()
            failure = availability_failure(exc)
            if failure is not None:
                raise failure from None
            raise
        finally:
            session.close()

    def find_active_document(self, context: RequestContext, checksum: str) -> StoredDocument | None:
        statement = self._scope_documents(select(DocumentRow), context).where(
            DocumentRow.sha256 == checksum,
            DocumentRow.status == "active",
        )
        with self._document_connection, self._session() as session:
            row = session.scalars(statement).one_or_none()
            if row is not None:
                self._require_document_scope(row, context, source_file="upload")
            return None if row is None else self._document(row, "unchanged")

    def save_document(
        self,
        context: RequestContext,
        *,
        source_file: str,
        checksum: str,
        records: list[AttendanceRecord],
    ) -> StoredDocument:
        """Insert a new file version, or return the active document when the checksum already exists."""

        if not records:
            raise IngestError("file contains no attendance rows", source_file=source_file)
        if len(source_file) > DocumentRow.__table__.c.source_file.type.length or "\x00" in source_file:
            raise IngestError("invalid source filename", source_file="upload")
        for record in records:
            if (record.product_id, record.tenant_id, record.module) != (context.product_id, context.tenant_id, context.module):
                raise IngestError(
                    "extracted row tried to change product, tenant, or module",
                    source_file=source_file, source_page_or_row=record.source_page_or_row,
                )
            if (record.entity_id, record.classification) != (context.entity_id, context.classification):
                raise IngestError(
                    "extracted row tried to change entity or classification",
                    source_file=source_file, source_page_or_row=record.source_page_or_row,
                )
            for column in AttendanceRecordRow.__table__.columns:
                limit = getattr(column.type, "length", None)
                value = getattr(record, column.name, None)
                if limit is not None and isinstance(value, str) and (len(value) > limit or "\x00" in value):
                    raise IngestError(
                        f"invalid length or character in {column.name}",
                        source_file=source_file, source_page_or_row=record.source_page_or_row,
                    )
        with self._document_connection, self._session() as session:
            self._lock_document_write(session, context)
            existing = session.scalars(
                self._scope_documents(select(DocumentRow), context).where(DocumentRow.sha256 == checksum)
            ).one_or_none()
            if existing is not None:
                self._require_document_scope(existing, context, source_file=source_file)
                if existing.status == "active":
                    return self._document(existing, "unchanged")
                if existing.source_file != source_file:
                    raise IngestConflict("upload conflicts with retained source evidence", source_file=source_file)
                self._supersede_source(session, context, source_file, keep_id=existing.id)
                existing.status = "active"
                return self._document(existing, "restored")

            self._supersede_source(session, context, source_file)
            version = self._next_version(session, context, source_file)
            document = DocumentRow(
                id=str(uuid.uuid4()),
                source_file=source_file,
                sha256=checksum,
                product_id=context.product_id,
                tenant_id=context.tenant_id,
                entity_id=context.entity_id,
                module=context.module,
                classification=context.classification,
                ingested_by_role=context.role,
                version=version,
                status="active",
                record_count=len(records),
            )
            session.add(document)
            # PostgreSQL requires the parent row before inserts that reference its ID.
            session.flush()
            rows = self._rows(document.id, records)
            session.add_all(rows)
            from app.ingestion.chunks import attach_chunks

            attach_chunks(session, document.id, rows, records, context)
            return self._document(document, "created" if version == 1 else "replaced")

    def list_records(
        self,
        context: RequestContext,
        *,
        active_only: bool = True,
        allowed_entities: Collection[str] | None = None,
        on_date: str | None = None,
    ) -> list[AttendanceRecord]:
        statement = self._scope_records(select(AttendanceRecordRow), context).order_by(
            AttendanceRecordRow.id
        )
        if active_only:
            statement = statement.join(
                DocumentRow, DocumentRow.id == AttendanceRecordRow.document_id
            ).where(DocumentRow.status == "active")
        if allowed_entities is not None:
            entities = _clean_entities(allowed_entities)
            if not entities:
                return []
            statement = statement.where(
                AttendanceRecordRow.entity_id.in_(entities),
                AttendanceRecordRow.classification == context.classification,
            )
            if active_only:
                statement = statement.where(
                    DocumentRow.product_id == AttendanceRecordRow.product_id,
                    DocumentRow.tenant_id == AttendanceRecordRow.tenant_id,
                    DocumentRow.module == AttendanceRecordRow.module,
                    DocumentRow.entity_id == AttendanceRecordRow.entity_id,
                    DocumentRow.classification == AttendanceRecordRow.classification,
                )
        if on_date is not None:
            statement = statement.where(AttendanceRecordRow.attendance_date == on_date)
        with self._session() as session:
            return [self._to_record(row) for row in session.scalars(statement)]

    def scoped_attendance(
        self,
        context: RequestContext,
        allowed_entities: Collection[str] | None,
        window: tuple[str, str],
        *,
        facts: Collection[tuple[str, str, str]] = (),
        record_ids: Collection[int] = (),
        transaction: Session | None = None,
    ) -> list[ScopedAttendance]:
        """Read confirmed rows within the date window and the caller's scope."""

        entities = None if allowed_entities is None else _clean_entities(allowed_entities)
        start, end = window
        if entities == [] or start > end:
            return []
        row = AttendanceRecordRow
        statement = self._scope_records(select(row, DocumentRow.version), context).join(
            DocumentRow, DocumentRow.id == row.document_id
        ).where(
            DocumentRow.status == "active",
            DocumentRow.product_id == row.product_id,
            DocumentRow.tenant_id == row.tenant_id,
            DocumentRow.module == row.module,
            DocumentRow.entity_id == row.entity_id,
            DocumentRow.classification == context.classification,
            row.classification == context.classification,
            row.review_status == "accepted",
            row.status.is_not(None),
            row.attendance_date.between(start, end),
        ).order_by(row.id)
        if entities is not None:
            statement = statement.where(row.entity_id.in_(entities))
        if facts:
            statement = statement.where(tuple_(row.entity_id, row.employee_id, row.attendance_date).in_(facts))
        if record_ids:
            statement = statement.where(row.id.in_(record_ids))
        if transaction is not None:
            statement = statement.with_for_update(of=(row, DocumentRow))
            return [
                ScopedAttendance(self._to_record(record), record.id, record.document_id, version)
                for record, version in transaction.execute(statement)
            ]
        with self._session() as session:
            return [
                ScopedAttendance(self._to_record(record), record.id, record.document_id, version)
                for record, version in session.execute(statement)
            ]

    def create_job(
        self,
        *,
        job_id: str,
        request_id: str,
        key_id: str,
        context: RequestContext,
    ) -> None:
        with self._session() as session:
            session.add(
                IngestJobRow(
                    id=job_id,
                    request_id=request_id,
                    key_id=key_id,
                    product_id=context.product_id,
                    tenant_id=context.tenant_id,
                    entity_id=context.entity_id,
                    module=context.module,
                    role=context.role,
                    classification=context.classification,
                    checksum=None,
                    status="accepted",
                    stage="accepted",
                    record_count=0,
                    error_text=None,
                    source_file=None,
                )
            )

    def finish_job(
        self,
        job_id: str,
        *,
        status: str,
        stage: str,
        checksum: str | None,
        record_count: int,
        error_text: str | None,
        source_file: str | None,
    ) -> None:
        with self._session() as session:
            job = session.get(IngestJobRow, job_id)
            if job is None:
                return
            job.status = status
            job.stage = stage
            job.checksum = checksum
            job.record_count = record_count
            job.error_text = None if error_text is None else error_text[:1000]
            job.source_file = source_file

    def get_job(self, context: RequestContext, job_id: str) -> StoredJob | None:
        statement = select(IngestJobRow).where(
            IngestJobRow.id == job_id,
            IngestJobRow.product_id == context.product_id,
            IngestJobRow.tenant_id == context.tenant_id,
            IngestJobRow.module == context.module,
            IngestJobRow.entity_id == context.entity_id,
            IngestJobRow.classification == context.classification,
            IngestJobRow.role == context.role,
        )
        with self._session() as session:
            job = session.scalars(statement).one_or_none()
            if job is None:
                return None
            return StoredJob(
                id=job.id,
                request_id=job.request_id,
                key_id=job.key_id,
                product_id=job.product_id,
                tenant_id=job.tenant_id,
                entity_id=job.entity_id,
                module=job.module,
                role=job.role,
                classification=job.classification,
                checksum=job.checksum,
                status=job.status,
                stage=job.stage,
                record_count=job.record_count,
                error_text=job.error_text,
                source_file=job.source_file,
            )

    def list_chunks(self, context: RequestContext, *, active_only: bool = True) -> list[StoredChunk]:
        statement = self._scope_chunks(select(ChunkRow, DocumentRow.status), context).order_by(ChunkRow.text)
        if active_only:
            statement = statement.where(DocumentRow.status == "active")
        with self._session() as session:
            return [self._to_chunk(chunk, document_status) for chunk, document_status in session.execute(statement)]

    def corpus_revision(self, context: RequestContext, allowed_entities: Collection[str]) -> str:
        statement = self._active_scope(
            select(DocumentRow.id, DocumentRow.version, DocumentIndexRevision.payload_version)
            .outerjoin(DocumentIndexRevision, DocumentIndexRevision.document_id == DocumentRow.id),
            context, allowed_entities,
        )
        with self._session() as session:
            sources = [tuple(row) for row in session.execute(statement)]
            row = AttendanceRecordRow
            records = self._active_scope(
                select(row.id, row.entity_id, row.employee_id, row.employee_name, row.attendance_date,
                       row.status, row.department, row.check_in, row.check_out, row.total_hours,
                       row.source_file, row.source_page_or_row, row.extraction_confidence, row.review_status)
                .join(DocumentRow, DocumentRow.id == row.document_id)
                .where(row.product_id == context.product_id, row.tenant_id == context.tenant_id,
                       row.module == context.module, row.classification == context.classification,
                       row.entity_id == DocumentRow.entity_id),
                context, allowed_entities,
            ).order_by(row.id)
            facts = [tuple(record) for record in session.execute(records)]
            chunks = self._searchable_chunks(context, _clean_entities(allowed_entities)).with_only_columns(
                ChunkRow.id, ChunkRow.record_id, ChunkRow.text, ChunkRow.employee_id,
                ChunkRow.employee_name, ChunkRow.source_file, ChunkRow.source_page_or_row,
                ChunkRow.extraction_confidence,
            ).order_by(ChunkRow.id)
            evidence = [tuple(chunk) for chunk in session.execute(chunks)]
        return hashlib.sha256(json.dumps([sources, facts, evidence]).encode()).hexdigest()

    def active_document_ids(self, context: RequestContext, allowed_entities: Collection[str]) -> list[str]:
        statement = self._active_scope(select(DocumentRow.id), context, allowed_entities)
        with self._session() as session:
            return list(session.scalars(statement))

    def _active_scope(self, statement, context: RequestContext, allowed_entities: Collection[str]):
        return self._scope_documents(statement, context).where(
            DocumentRow.status == "active",
            DocumentRow.classification == context.classification,
            DocumentRow.entity_id.in_(_clean_entities(allowed_entities)),
        ).order_by(DocumentRow.id)

    def superseded_scope_document_ids(self, context: RequestContext, allowed_entities: Collection[str]) -> list[str]:
        statement = self._scope_documents(select(DocumentRow.id), context).where(
            DocumentRow.status == "superseded",
            DocumentRow.classification == context.classification,
            DocumentRow.entity_id.in_(_clean_entities(allowed_entities)),
        )
        with self._session() as session:
            return list(session.scalars(statement))

    def mark_indexed(self, document_id: str, payload_version: int) -> None:
        try:
            with self._session() as session:
                row = session.get(DocumentIndexRevision, document_id)
                if row is None:
                    session.add(DocumentIndexRevision(document_id=document_id, payload_version=payload_version))
                elif row.payload_version < payload_version:
                    row.payload_version = payload_version
        except IntegrityError:
            # A concurrent writer can commit the same marker first.
            with self._session() as session:
                row = session.get(DocumentIndexRevision, document_id)
                if row is None or row.payload_version < payload_version:
                    raise

    def scoped_chunk_ids(
        self, context: RequestContext, allowed_entities: Collection[str],
        window: tuple[str, str] | None, employee_ids: tuple[str, ...] = (),
    ) -> list[str]:
        statement = self._constrain_search(
            self._searchable_chunks(context, _clean_entities(allowed_entities)), window, employee_ids
        ).with_only_columns(ChunkRow.id).order_by(ChunkRow.id)
        with self._session() as session:
            return list(session.scalars(statement))

    def matching_status_chunks(self, context: RequestContext, allowed_entities: Collection[str],
                               statuses: Collection[str], window: tuple[str, str] | None,
                               employee_ids: tuple[str, ...], *, limit: int) -> list[StoredChunk]:
        """Exact canonical status retrieval with the same SQL scope as vector hydration."""
        statement = self._constrain_search(self._searchable_chunks(context, _clean_entities(allowed_entities)), window, employee_ids)
        statement = statement.where(AttendanceRecordRow.status.in_(statuses)).order_by(ChunkRow.id).limit(limit)
        with self._session() as session:
            return [self._to_chunk(*row) for row in session.execute(statement)]

    @staticmethod
    def _constrain_search(statement, window, employee_ids):
        if window is not None:
            statement = statement.where(AttendanceRecordRow.attendance_date.between(*window))
        if employee_ids:
            statement = statement.where(ChunkRow.employee_id.in_(employee_ids))
        return statement

    def matching_employee_ids(
        self, context: RequestContext, allowed_entities: Collection[str],
        name: str, window: tuple[str, str] | None,
    ) -> list[str]:
        statement = self._constrain_search(
            self._searchable_chunks(context, _clean_entities(allowed_entities)), window, ()
        ).where(
            func.lower(func.coalesce(AttendanceRecordRow.employee_name, ChunkRow.employee_name)) == name.lower(),
            ChunkRow.employee_id.is_not(None),
            ChunkRow.employee_id != "",
        ).with_only_columns(ChunkRow.entity_id, ChunkRow.employee_id).distinct().limit(2)
        with self._session() as session:
            return [employee_id for _, employee_id in session.execute(statement)]

    def scoped_employee_entities(
        self, context: RequestContext, allowed_entities: Collection[str],
        employee_id: str, window: tuple[str, str] | None,
    ) -> list[str]:
        statement = self._constrain_search(
            self._searchable_chunks(context, _clean_entities(allowed_entities)), window, (employee_id,),
        ).with_only_columns(ChunkRow.entity_id).distinct().limit(2)
        with self._session() as session:
            return list(session.scalars(statement))

    def matching_chunks(
        self,
        context: RequestContext,
        allowed_entities: Collection[str],
        term: str,
        *,
        window: tuple[str, str] | None = None,
        employee_ids: tuple[str, ...] = (),
        limit: int | None = None,
    ) -> list[StoredChunk]:
        """Exact id or case-insensitive name. Scope, active documents, and accepted rows only."""

        entities = _clean_entities(allowed_entities)
        stripped = term.strip()
        if not entities or stripped == "":
            return []
        statement = (
            self._searchable_chunks(context, entities)
            .where(
                or_(
                    ChunkRow.employee_id == stripped,
                    func.lower(func.coalesce(AttendanceRecordRow.employee_name, ChunkRow.employee_name)) == stripped.lower(),
                ),
            )
            .order_by(ChunkRow.text, ChunkRow.id)
        )
        statement = self._constrain_search(statement, window, employee_ids)
        if limit is not None:
            statement = statement.limit(limit)
        with self._session() as session:
            return [self._to_chunk(*result) for result in session.execute(statement)]

    def document_chunks(self, context: RequestContext, document_id: str) -> list[StoredChunk]:
        statement = (
            self._scope_chunks(select(
                ChunkRow, DocumentRow.status, DocumentRow.version,
                AttendanceRecordRow.attendance_date, AttendanceRecordRow.status, AttendanceRecordRow.department,
                AttendanceRecordRow.check_in, AttendanceRecordRow.check_out, AttendanceRecordRow.total_hours,
                AttendanceRecordRow.employee_name, AttendanceRecordRow.extraction_confidence,
            ), context)
            .outerjoin(AttendanceRecordRow, AttendanceRecordRow.id == ChunkRow.record_id)
            .where(
                ChunkRow.document_id == document_id,
                DocumentRow.status == "active",
            )
            .order_by(ChunkRow.source_page_or_row, ChunkRow.id)
        )
        with self._session() as session:
            return [self._to_chunk(*result) for result in session.execute(statement)]

    def superseded_document_ids(self, context: RequestContext, source_file: str) -> list[str]:
        statement = self._version_scope(select(DocumentRow.id), context).where(
            DocumentRow.source_file == source_file,
            DocumentRow.status == "superseded",
        )
        with self._session() as session:
            return list(session.scalars(statement))

    def scoped_chunks_by_ids(
        self,
        context: RequestContext,
        allowed_entities: Collection[str],
        chunk_ids: list[str],
        *,
        window: tuple[str, str] | None = None,
        employee_ids: tuple[str, ...] = (),
        transaction: Session | None = None,
    ) -> list[StoredChunk]:
        """Return ids that still pass the keyword-search scope, in the caller's order."""

        entities = _clean_entities(allowed_entities)
        if not entities or not chunk_ids:
            return []
        statement = self._searchable_chunks(context, entities).where(
            ChunkRow.id.in_(chunk_ids),
        )
        statement = self._constrain_search(statement, window, employee_ids)
        def load(session, scoped_statement):
            found = {
                result[0].id: self._to_chunk(*result)
                for result in session.execute(scoped_statement)
            }
            return [found[chunk_id] for chunk_id in chunk_ids if chunk_id in found]

        if transaction is not None:
            return load(transaction, statement.with_for_update(of=(ChunkRow, DocumentRow)))
        with self._session() as session:
            return load(session, statement)

    def searchable_document_chunks(
        self, context: RequestContext, allowed_entities: Collection[str], document_id: str,
    ) -> list[StoredChunk]:
        entities = _clean_entities(allowed_entities)
        if not entities:
            return []
        statement = self._searchable_chunks(context, entities).where(ChunkRow.document_id == document_id).order_by(
            ChunkRow.source_page_or_row, ChunkRow.id,
        )
        with self._session() as session:
            return [self._to_chunk(*result) for result in session.execute(statement)]

    def _searchable_chunks(self, context: RequestContext, entities: list[str]):
        row = AttendanceRecordRow
        statement = select(
            ChunkRow, DocumentRow.status, DocumentRow.version,
            row.attendance_date, row.status, row.department, row.check_in, row.check_out, row.total_hours,
            row.employee_name, row.extraction_confidence,
        )
        return self._scope_chunks(statement, context).outerjoin(row, row.id == ChunkRow.record_id).where(
            DocumentRow.status == "active",
            DocumentRow.product_id == ChunkRow.product_id,
            DocumentRow.tenant_id == ChunkRow.tenant_id,
            DocumentRow.module == ChunkRow.module,
            DocumentRow.entity_id == ChunkRow.entity_id,
            DocumentRow.classification == context.classification,
            ChunkRow.classification == context.classification,
            ChunkRow.review_status == "accepted",
            ChunkRow.entity_id.in_(entities),
            or_(
                ChunkRow.record_id.is_(None),
                (row.document_id == ChunkRow.document_id)
                & (row.product_id == ChunkRow.product_id)
                & (row.tenant_id == ChunkRow.tenant_id)
                & (row.module == ChunkRow.module)
                & (row.entity_id == ChunkRow.entity_id)
                & (row.classification == ChunkRow.classification)
                & (row.employee_id == ChunkRow.employee_id)
                & (row.source_file == ChunkRow.source_file)
                & (row.source_page_or_row == ChunkRow.source_page_or_row)
                & (row.review_status == "accepted"),
            ),
        )

    def count_chunks(self, context: RequestContext, *, active_only: bool = True) -> int:
        statement = self._scope_chunks(select(func.count()).select_from(ChunkRow), context)
        if active_only:
            statement = statement.where(DocumentRow.status == "active")
        with self._session() as session:
            return int(session.scalar(statement) or 0)

    def count_records(self, context: RequestContext, *, active_only: bool = True) -> int:
        statement = self._scope_records(select(func.count()).select_from(AttendanceRecordRow), context)
        if active_only:
            statement = statement.join(
                DocumentRow, DocumentRow.id == AttendanceRecordRow.document_id
            ).where(DocumentRow.status == "active")
        with self._session() as session:
            return int(session.scalar(statement) or 0)

    def _lock_document_write(self, session: Session, context: RequestContext) -> None:
        if self.engine.dialect.name == "sqlite":
            session.execute(text("BEGIN IMMEDIATE"))
        elif self.engine.dialect.name == "postgresql":
            scope = json.dumps([context.product_id, context.tenant_id, context.module])
            lock_id = int.from_bytes(hashlib.sha256(scope.encode("utf-8")).digest()[:8], "big", signed=True)
            session.execute(select(func.pg_advisory_xact_lock(lock_id)))

    @staticmethod
    def _require_document_scope(row: DocumentRow, context: RequestContext, *, source_file: str) -> None:
        if (row.entity_id, row.classification) != (context.entity_id, context.classification):
            raise IngestConflict("upload conflicts with retained source evidence", source_file=source_file)

    def _version_scope(self, statement, context: RequestContext):
        return self._scope_documents(statement, context).where(
            DocumentRow.entity_id == context.entity_id, DocumentRow.classification == context.classification,
        )

    def _next_version(self, session: Session, context: RequestContext, source_file: str) -> int:
        statement = self._version_scope(select(func.max(DocumentRow.version)), context).where(
            DocumentRow.source_file == source_file
        )
        current = session.scalar(statement)
        return int(current or 0) + 1

    def _supersede_source(
        self,
        session: Session,
        context: RequestContext,
        source_file: str,
        *,
        keep_id: str | None = None,
    ) -> None:
        statement = self._version_scope(select(DocumentRow), context).where(
            DocumentRow.source_file == source_file,
            DocumentRow.status == "active",
        )
        if keep_id is not None:
            statement = statement.where(DocumentRow.id != keep_id)
        for document in session.scalars(statement):
            document.status = "superseded"

    @staticmethod
    def _scope_documents(statement, context: RequestContext):
        return statement.where(
            DocumentRow.product_id == context.product_id,
            DocumentRow.tenant_id == context.tenant_id,
            DocumentRow.module == context.module,
        )

    @staticmethod
    def _scope_chunks(statement, context: RequestContext):
        return statement.join(DocumentRow, DocumentRow.id == ChunkRow.document_id).where(
            ChunkRow.product_id == context.product_id,
            ChunkRow.tenant_id == context.tenant_id,
            ChunkRow.module == context.module,
        )

    @staticmethod
    def _scope_records(statement, context: RequestContext):
        return statement.where(
            AttendanceRecordRow.product_id == context.product_id,
            AttendanceRecordRow.tenant_id == context.tenant_id,
            AttendanceRecordRow.module == context.module,
        )

    @staticmethod
    def _rows(document_id: str, records: list[AttendanceRecord]) -> list[AttendanceRecordRow]:
        return [
            AttendanceRecordRow(
                document_id=document_id,
                attendance_date=record.attendance_date,
                employee_id=record.employee_id,
                employee_name=record.employee_name,
                department=record.department,
                entity_id=record.entity_id,
                status=record.status,
                check_in=record.check_in,
                check_out=record.check_out,
                total_hours=record.total_hours,
                source_file=record.source_file,
                source_page_or_row=record.source_page_or_row,
                extraction_confidence=record.extraction_confidence,
                review_status=record.review_status,
                product_id=record.product_id,
                tenant_id=record.tenant_id,
                module=record.module,
                classification=record.classification,
                sensitive_email=record.sensitive_email,
                raw_status=record.raw_status,
                note=record.note,
            )
            for record in records
        ]

    @staticmethod
    def _document(row: DocumentRow, status: str) -> StoredDocument:
        return StoredDocument(
            id=row.id,
            source_file=row.source_file,
            version=row.version,
            record_count=row.record_count,
            status=status,
        )

    @staticmethod
    def _to_chunk(
        row: ChunkRow,
        document_status: str,
        document_version: int | None = None,
        attendance_date: str | None = None,
        attendance_status: AttendanceStatus | None = None,
        department: str | None = None,
        check_in: str | None = None,
        check_out: str | None = None,
        total_hours: float | None = None,
        canonical_employee_name: str | None = None,
        canonical_confidence: float | None = None,
    ) -> StoredChunk:
        confidence = row.extraction_confidence
        if canonical_confidence is not None:
            confidence = min(confidence, canonical_confidence) if 0 <= canonical_confidence <= 1 else canonical_confidence
        return StoredChunk(
            id=row.id,
            document_id=row.document_id,
            record_id=row.record_id,
            text=row.text,
            employee_id=row.employee_id,
            employee_name=canonical_employee_name if canonical_employee_name is not None else row.employee_name,
            source_file=row.source_file,
            source_page_or_row=row.source_page_or_row,
            extraction_confidence=confidence,
            review_status=row.review_status,
            product_id=row.product_id,
            tenant_id=row.tenant_id,
            entity_id=row.entity_id,
            module=row.module,
            classification=row.classification,
            document_status=document_status,
            document_version=document_version,
            attendance_date=attendance_date,
            attendance_status=attendance_status,
            department=department,
            check_in=check_in,
            check_out=check_out,
            total_hours=total_hours,
        )

    @staticmethod
    def _to_record(row: AttendanceRecordRow) -> AttendanceRecord:
        return AttendanceRecord(
            attendance_date=row.attendance_date,
            employee_id=row.employee_id,
            employee_name=row.employee_name,
            department=row.department,
            entity_id=row.entity_id,
            status=row.status,  # type: ignore[arg-type]
            check_in=row.check_in,
            check_out=row.check_out,
            total_hours=None if row.total_hours is None else round(float(row.total_hours), 2),
            source_file=row.source_file,
            source_page_or_row=row.source_page_or_row,
            extraction_confidence=row.extraction_confidence,
            review_status=row.review_status,  # type: ignore[arg-type]
            product_id=row.product_id,
            tenant_id=row.tenant_id,
            module=row.module,
            classification=row.classification,
            sensitive_email=row.sensitive_email,
            raw_status=row.raw_status,
            note=row.note,
        )


def _clean_entities(allowed_entities: Collection[str]) -> list[str]:
    """Strip and drop blanks so a padded entity id matches the stored value."""

    return sorted({entity.strip() for entity in allowed_entities if entity.strip()})
