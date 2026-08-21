from collections.abc import Iterable
from typing import Any

from dphe_db_pipeline.postgres import (
    placeholders as pg_placeholders,
)


def is_postgres_connection(conn: Any) -> bool:
    """
    Return True for DB-API-like PostgreSQL connections.
    """
    return conn is not None


def db_flavor(conn: Any) -> str:
    """
    Return the only supported destination database flavor.
    """
    return "postgres"


def placeholder_for(conn: Any) -> str:
    """
    Parameter placeholder for psycopg.
    """
    return "%s"


def placeholders(conn: Any, n: int) -> str:
    """Comma-separated psycopg placeholders."""
    return pg_placeholders(n)


def normalize_rowcount(cursor: Any) -> int:
    """
    Normalize driver rowcount values.
    """
    rc = getattr(cursor, "rowcount", None)
    return -1 if rc is None else rc


def fetchall_if_available(cursor: Any) -> Iterable | None:
    """
    Utility if you want to inspect rows after a SELECT.
    Not used by all callers, but handy for diagnostics.
    """
    try:
        return cursor.fetchall()
    except Exception:
        return None
