"""Known metadata availability failures, without dependency messages."""

import sqlite3

from sqlalchemy.exc import DBAPIError, OperationalError, TimeoutError as PoolTimeout


class MetadataUnavailable(RuntimeError):
    def __init__(self, *, timed_out: bool = False) -> None:
        super().__init__("Attendance metadata is temporarily unavailable.")
        self.timed_out = timed_out


def availability_failure(error: Exception) -> MetadataUnavailable | None:
    if isinstance(error, (PoolTimeout, TimeoutError)):
        return MetadataUnavailable(timed_out=True)
    if isinstance(error, ConnectionError):
        return MetadataUnavailable()
    if not isinstance(error, DBAPIError):
        return None
    driver_error = error.orig
    state = getattr(driver_error, "sqlstate", None) or getattr(driver_error, "pgcode", None)
    if state == "57014":
        return MetadataUnavailable(timed_out=True)
    if state is None and isinstance(error, OperationalError) and type(driver_error).__module__.startswith("psycopg"):
        return MetadataUnavailable()
    if error.connection_invalidated or (state and (state.startswith("08") or state in {"57P01", "57P02", "57P03"})):
        return MetadataUnavailable()
    sqlite_code = getattr(driver_error, "sqlite_errorcode", 0) & 255
    if sqlite_code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
        return MetadataUnavailable(timed_out=True)
    if sqlite_code in {sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN}:
        return MetadataUnavailable()
    return None
