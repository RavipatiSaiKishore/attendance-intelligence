"""Metadata tables. Scope columns are stored on every row so queries can filter in SQL."""

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class DocumentRow(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint(
            "product_id",
            "tenant_id",
            "module",
            "sha256",
            name="uq_document_scope_checksum",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_file: Mapped[str] = mapped_column(String(500))
    sha256: Mapped[str] = mapped_column(String(64))
    product_id: Mapped[str] = mapped_column(String(100), index=True)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True)
    entity_id: Mapped[str] = mapped_column(String(100))
    module: Mapped[str] = mapped_column(String(100), index=True)
    classification: Mapped[str] = mapped_column(String(50))
    ingested_by_role: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), index=True)
    record_count: Mapped[int] = mapped_column(Integer)


class DocumentIndexRevision(Base):
    __tablename__ = "document_index_revisions"

    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), primary_key=True)
    payload_version: Mapped[int] = mapped_column(Integer)


class IngestJobRow(Base):
    __tablename__ = "ingest_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36))
    key_id: Mapped[str] = mapped_column(String(100))
    product_id: Mapped[str] = mapped_column(String(100), index=True)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True)
    entity_id: Mapped[str] = mapped_column(String(100))
    module: Mapped[str] = mapped_column(String(100), index=True)
    role: Mapped[str] = mapped_column(String(100))
    classification: Mapped[str] = mapped_column(String(50))
    checksum: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20))
    stage: Mapped[str] = mapped_column(String(20))
    record_count: Mapped[int] = mapped_column(Integer)
    error_text: Mapped[str | None] = mapped_column(String(1000))
    source_file: Mapped[str | None] = mapped_column(String(500))


class ChunkRow(Base):
    """One piece of evidence. Scope comes from the caller that ingested the file."""

    __tablename__ = "chunks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    record_id: Mapped[int | None] = mapped_column(ForeignKey("attendance_records.id"), index=True)
    text: Mapped[str] = mapped_column(String(2000))
    employee_id: Mapped[str | None] = mapped_column(String(50))
    employee_name: Mapped[str | None] = mapped_column(String(200))
    source_file: Mapped[str] = mapped_column(String(500))
    source_page_or_row: Mapped[str] = mapped_column(String(80))
    extraction_confidence: Mapped[float]
    review_status: Mapped[str] = mapped_column(String(32))
    product_id: Mapped[str] = mapped_column(String(100), index=True)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True)
    entity_id: Mapped[str] = mapped_column(String(100))
    module: Mapped[str] = mapped_column(String(100), index=True)
    classification: Mapped[str] = mapped_column(String(50))


class AttendanceRecordRow(Base):
    __tablename__ = "attendance_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    attendance_date: Mapped[str] = mapped_column(String(10))
    employee_id: Mapped[str] = mapped_column(String(50))
    employee_name: Mapped[str] = mapped_column(String(200))
    department: Mapped[str] = mapped_column(String(200))
    entity_id: Mapped[str] = mapped_column(String(100))
    status: Mapped[str | None] = mapped_column(String(32))
    check_in: Mapped[str | None] = mapped_column(String(8))
    check_out: Mapped[str | None] = mapped_column(String(8))
    total_hours: Mapped[float | None]
    source_file: Mapped[str] = mapped_column(String(500))
    source_page_or_row: Mapped[str] = mapped_column(String(80))
    extraction_confidence: Mapped[float]
    review_status: Mapped[str] = mapped_column(String(32))
    product_id: Mapped[str] = mapped_column(String(100), index=True)
    tenant_id: Mapped[str] = mapped_column(String(100), index=True)
    module: Mapped[str] = mapped_column(String(100), index=True)
    classification: Mapped[str] = mapped_column(String(50))
    sensitive_email: Mapped[str | None] = mapped_column(String(320))
    raw_status: Mapped[str | None] = mapped_column(String(80))
    note: Mapped[str | None] = mapped_column(String(500))



class QueryAuditEventRow(Base):
    """Append-only query events. No foreign keys to mutable source records."""

    __tablename__ = "query_audit_events"

    request_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(12), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    product_id: Mapped[str] = mapped_column(String(100))
    tenant_id: Mapped[str] = mapped_column(String(100), index=True)
    module: Mapped[str] = mapped_column(String(100))
    entity_id: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(100))
    classification: Mapped[str] = mapped_column(String(50))
    effective_entities: Mapped[list[str]] = mapped_column(JSON)
    payload: Mapped[dict] = mapped_column(JSON)


class FeedbackVersionRow(Base):
    __tablename__ = "feedback_versions"
    __table_args__ = (
        UniqueConstraint("reviewer_key", "idempotency_key"),
    )

    example_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    reviewer_key: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(64))
    submission_digest: Mapped[str] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict] = mapped_column(JSON)


class FeedbackActiveRow(Base):
    __tablename__ = "feedback_active"
    __table_args__ = (ForeignKeyConstraint(
        ("example_id", "version"), ("feedback_versions.example_id", "feedback_versions.version"),
        deferrable=True, initially="DEFERRED",
    ),)

    example_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer)


class FeedbackIntentAliasRow(Base):
    """Maps a scoped intent fingerprint to a stable example lineage."""

    __tablename__ = "feedback_intent_aliases"
    __table_args__ = (ForeignKeyConstraint(
        ("example_id", "anchor_version"), ("feedback_versions.example_id", "feedback_versions.version"),
        deferrable=True, initially="DEFERRED",
    ),)

    alias_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    example_id: Mapped[str] = mapped_column(String(64), index=True)
    anchor_version: Mapped[int] = mapped_column(Integer, default=1)


class FeedbackActivationRow(Base):
    __tablename__ = "feedback_activation_events"
    __table_args__ = (ForeignKeyConstraint(
        ("example_id", "version"), ("feedback_versions.example_id", "feedback_versions.version"),
        deferrable=True, initially="DEFERRED",
    ),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    example_id: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(Integer)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict] = mapped_column(JSON)


class FeedbackLifecycleReceiptRow(Base):
    __tablename__ = "feedback_lifecycle_receipts"

    reviewer_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    submission_digest: Mapped[str] = mapped_column(String(64))
    event_id: Mapped[str] = mapped_column(ForeignKey("feedback_activation_events.id"), index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
