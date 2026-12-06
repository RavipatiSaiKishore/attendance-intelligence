"""List or record interrupted query audits after draining query workers."""

import argparse
from datetime import datetime

from sqlalchemy.exc import SQLAlchemyError

from app.audit.store import AuditUnavailable, QueryAuditStore
from app.auth.keys import AuthSettings
from app.stores.metadata.store import MetadataStore


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", required=True, help="ISO 8601 cutoff with timezone")
    parser.add_argument("--limit", type=int, default=100, help="Maximum starts examined in this batch")
    parser.add_argument("--apply", action="store_true", help="Append interrupted terminal events to the drained store")
    args = parser.parse_args()
    try:
        before = datetime.fromisoformat(args.before)
    except ValueError:
        parser.error("Provide an ISO 8601 cutoff with timezone.")
    if before.tzinfo is None or before.utcoffset() is None or not 1 <= args.limit <= 1000:
        parser.error("Provide a timezone-aware cutoff and a limit from 1 to 1000.")
    settings = AuthSettings()
    if ":memory:" in settings.attendance_database_url:
        parser.error("Recovery requires the same durable metadata database as the API.")
    try:
        store = MetadataStore(settings.attendance_database_url, timeout_seconds=settings.retrieval_metadata_timeout_seconds)
        audit = QueryAuditStore(store.engine)
        if args.apply:
            print(f"Recorded {audit.mark_interrupted(before, limit=args.limit)} interrupted queries.")
        else:
            for request_id in audit.interrupted_ids(before, limit=args.limit):
                print(request_id)
    except (AuditUnavailable, SQLAlchemyError):
        raise SystemExit("Query audit storage is temporarily unavailable.") from None


if __name__ == "__main__":
    main()
