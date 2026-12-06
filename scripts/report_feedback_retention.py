"""Report age-based feedback retention candidates without changing records."""

import json
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError
from sqlalchemy import exists, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.keys import AuthSettings
from app.stores.metadata.models import (
    FeedbackActivationRow, FeedbackActiveRow, FeedbackLifecycleReceiptRow, FeedbackVersionRow, QueryAuditEventRow,
)
from app.stores.metadata.store import MetadataStore


class RetentionPolicyError(ValueError):
    pass


def retention_report(session: Session, settings: AuthSettings, now: datetime) -> dict:
    durations = {
        "examples": settings.feedback_example_retention_days,
        "governance": settings.feedback_governance_retention_days,
        "attestations": settings.feedback_attestation_retention_days,
        "idempotency": settings.feedback_idempotency_retention_days,
        "backups": settings.feedback_backup_retention_days,
    }
    if any(days is None for days in durations.values()):
        raise RetentionPolicyError("Configure all five feedback retention windows before running the report.")
    if durations["attestations"] * 86400 < settings.feedback_reference_max_age_seconds:
        raise RetentionPolicyError("Attestation retention must cover the feedback reference window.")
    cutoff = {name: now - timedelta(days=days) for name, days in durations.items()}

    version, active, event = FeedbackVersionRow, FeedbackActiveRow, FeedbackActivationRow
    receipt, audit = FeedbackLifecycleReceiptRow, QueryAuditEventRow
    old = select(version.example_id).group_by(version.example_id).having(
        func.max(version.occurred_at) < min(cutoff["examples"], cutoff["idempotency"]),
    ).subquery()
    removable_lineages = select(old.c.example_id).where(
        ~exists(select(active.example_id).where(active.example_id == old.c.example_id)),
        ~exists(select(event.id).where(
            event.example_id == old.c.example_id, event.occurred_at >= cutoff["governance"],
        )),
        ~exists(select(receipt.event_id).join(event, receipt.event_id == event.id).where(
            event.example_id == old.c.example_id, receipt.occurred_at >= cutoff["idempotency"],
        )),
    )
    removable_attestations = select(audit.request_id).where(
        audit.event_type == "terminal", audit.occurred_at < cutoff["attestations"],
        audit.payload["response_attestation"]["digest"].as_string().is_not(None),
        ~exists(select(version.example_id).where(version.payload["query_request_id"].as_string() == audit.request_id)),
    )

    return {
        "cutoffs_utc": {name: value.isoformat() for name, value in cutoff.items()},
        "inactive_lineages": session.scalar(select(func.count()).select_from(removable_lineages.subquery())),
        "unreferenced_attestations": session.scalar(select(func.count()).select_from(removable_attestations.subquery())),
        "expired_lifecycle_receipts": session.scalar(select(func.count()).select_from(receipt).where(
            receipt.occurred_at < cutoff["idempotency"],
        )),
    }


def main() -> None:
    try:
        settings = AuthSettings()
    except ValidationError:
        raise SystemExit("Feedback retention configuration is invalid.") from None
    if not settings.attendance_database_url or ":memory:" in settings.attendance_database_url:
        raise SystemExit("Feedback retention reporting requires a persistent metadata database.")
    try:
        store = MetadataStore(
            settings.attendance_database_url, timeout_seconds=settings.retrieval_metadata_timeout_seconds,
            initialize=False,
        )
        with Session(store.engine) as session:
            print(json.dumps(retention_report(session, settings, datetime.now(UTC)), indent=2))
    except RetentionPolicyError as exc:
        raise SystemExit(str(exc)) from None
    except (SQLAlchemyError, ValueError):
        raise SystemExit("Feedback retention storage is temporarily unavailable.") from None


if __name__ == "__main__":
    main()
