"""Durable query audit persistence and scoped reads."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import Engine, exists, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from app.domain.models import RequestContext
from app.retrieval.contracts import RetrievalRequest
from app.stores.metadata.models import QueryAuditEventRow

EventType = Literal["start", "terminal"]
_SCOPE_FIELDS = ("product_id", "tenant_id", "module", "entity_id", "role", "classification")
_MAX_EFFECTIVE_ENTITIES = 256


class AuditUnavailable(RuntimeError):
    """A required audit event could not be durably recorded or verified."""

    def __init__(self) -> None:
        super().__init__("Query audit storage is temporarily unavailable.")


@dataclass(frozen=True)
class AuditEvent:
    request_id: str
    event_type: str
    occurred_at: datetime
    payload: dict
    effective_entities: tuple[str, ...]


class QueryAuditStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def append(self, request: RetrievalRequest, event_type: EventType, payload: dict) -> None:
        entities = sorted(request.effective_entities)
        if len(entities) > _MAX_EFFECTIVE_ENTITIES:
            raise AuditUnavailable()
        fields = {name: getattr(request.scope, name) for name in _SCOPE_FIELDS}
        row = QueryAuditEventRow(
            request_id=request.request_id, event_type=event_type, occurred_at=datetime.now(UTC),
            effective_entities=entities, payload=payload, **fields,
        )
        self._append(row)

    def _append(self, row: QueryAuditEventRow, *, recovery: bool = False) -> bool:
        # Read these values before a failed flush can detach the pending row.
        key = row.request_id, row.event_type
        scope = tuple(getattr(row, name) for name in _SCOPE_FIELDS), tuple(row.effective_entities)
        payload = row.payload
        try:
            with Session(self._engine) as session, session.begin():
                session.add(row)
            return True
        except IntegrityError:
            try:
                with Session(self._engine) as session:
                    previous = session.get(QueryAuditEventRow, key)
                    if previous is not None and scope == (
                        tuple(getattr(previous, name) for name in _SCOPE_FIELDS), tuple(previous.effective_entities),
                    ) and (recovery or previous.payload == payload):
                        return False
            except SQLAlchemyError:
                raise AuditUnavailable() from None
            raise AuditUnavailable() from None
        except SQLAlchemyError:
            raise AuditUnavailable() from None

    def read(
        self, request_id: str, context: RequestContext, permitted_entities: Collection[str],
        *, transaction: Session | None = None,
    ) -> tuple[AuditEvent, ...]:
        """Return events only if the authorized context covers their entire recorded scope."""

        if context.entity_id not in permitted_entities:
            return ()
        statement = select(QueryAuditEventRow).where(
            QueryAuditEventRow.request_id == request_id,
            *(getattr(QueryAuditEventRow, name) == getattr(context, name) for name in _SCOPE_FIELDS),
        ).order_by(QueryAuditEventRow.event_type)
        def load(session):
            return tuple(
                AuditEvent(
                    row.request_id, row.event_type,
                    row.occurred_at.replace(tzinfo=UTC) if row.occurred_at.tzinfo is None else row.occurred_at.astimezone(UTC),
                    row.payload,
                    tuple(row.effective_entities),
                )
                for row in session.scalars(statement) if set(row.effective_entities).issubset(permitted_entities)
            )

        try:
            if transaction is not None and transaction.get_bind() is self._engine:
                return load(transaction)
            with Session(self._engine) as session:
                return load(session)
        except SQLAlchemyError:
            raise AuditUnavailable() from None

    def interrupted_ids(self, before: datetime, *, limit: int = 100) -> tuple[str, ...]:
        return tuple(row.request_id for row in self._orphaned(before, limit))

    def mark_interrupted(self, before: datetime, *, limit: int = 100) -> int:
        """Run on drained workers. Preserve a terminal event if another writer wins the race."""

        count = 0
        for start in self._orphaned(before, limit):
            row = QueryAuditEventRow(
                request_id=start.request_id, event_type="terminal", occurred_at=datetime.now(UTC),
                effective_entities=start.effective_entities, **{name: getattr(start, name) for name in _SCOPE_FIELDS},
                payload={
                    **start.payload, "outcome": "interrupted", "fallback": "interrupted",
                    "attempt_count": None, "validation_reason": None,
                    "public_sources": [], "public_source_count": 0,
                },
            )
            count += self._append(row, recovery=True)
        return count

    def _orphaned(self, before: datetime, limit: int) -> list[QueryAuditEventRow]:
        if before.tzinfo is None or before.utcoffset() is None or not 1 <= limit <= 1000:
            raise ValueError("Specify an aware cutoff and a bounded audit batch.")
        terminal = aliased(QueryAuditEventRow)
        statement = select(QueryAuditEventRow).where(
            QueryAuditEventRow.event_type == "start",
            QueryAuditEventRow.occurred_at < before.astimezone(UTC),
            ~exists(select(terminal.request_id).where(
                terminal.request_id == QueryAuditEventRow.request_id, terminal.event_type == "terminal",
            )),
        ).order_by(QueryAuditEventRow.occurred_at, QueryAuditEventRow.request_id).limit(limit)
        try:
            with Session(self._engine) as session:
                return list(session.scalars(statement))
        except SQLAlchemyError:
            raise AuditUnavailable() from None
