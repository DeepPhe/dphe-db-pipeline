"""Shared PostgreSQL helpers for the DeepPhe pipeline."""

from __future__ import annotations

import logging
import os
import re
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import Connection

logger = logging.getLogger(__name__)

DEFAULT_DATABASE_URL = "postgresql://dphe:dphe@localhost:55432/dphe"
DEEPPHE_SCHEMA = "deepphe"
LOOKUP_SCHEMA = "lookup"
APP_SCHEMAS = (DEEPPHE_SCHEMA, LOOKUP_SCHEMA)
SEARCH_PATH = (DEEPPHE_SCHEMA, LOOKUP_SCHEMA, "public")


def get_database_url(explicit_url: str | None = None) -> str:
    """Return the database URL from an explicit value, env var, or local default."""
    return explicit_url or os.getenv("DATABASE_URL") or DEFAULT_DATABASE_URL


def mask_database_url(database_url: str) -> str:
    """Mask passwords before logging a PostgreSQL connection URL."""
    try:
        conninfo = psycopg.conninfo.conninfo_to_dict(database_url)
    except Exception:
        return database_url

    password = conninfo.get("password")
    if not password:
        return database_url

    parsed = urlsplit(database_url)
    if parsed.scheme and parsed.netloc and parsed.password is not None:
        username = parsed.username or ""
        hostname = parsed.hostname or ""
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        port = f":{parsed.port}" if parsed.port else ""
        auth = f"{username}:***@" if username else "***@"
        return urlunsplit(
            (parsed.scheme, auth + hostname + port, parsed.path, parsed.query, parsed.fragment)
        )

    return re.sub(r"(?i)(password=)(\S+)", r"\1***", database_url)


def canonical_identifier(name: str) -> str:
    """Normalize a config/file-derived SQL identifier to PostgreSQL's lowercase convention."""
    if name is None:
        raise ValueError("Identifier cannot be None")

    normalized = str(name).strip().strip('"').strip("`").lower()
    if not normalized:
        raise ValueError("Identifier cannot be empty")
    if "\x00" in normalized:
        raise ValueError("Identifier cannot contain NUL bytes")
    return normalized


def quote_ident(name: str) -> str:
    """Safely quote a PostgreSQL identifier after canonical lowercase normalization."""
    normalized = canonical_identifier(name)
    parts = [part.strip() for part in normalized.split(".")]
    if any(not part for part in parts):
        raise ValueError(f"Invalid identifier: {name!r}")
    return ".".join(f'"{part.replace(chr(34), chr(34) * 2)}"' for part in parts)


def table_ref(table_name: str, schema: str | None = None) -> str:
    """Return a safely quoted table reference, optionally schema-qualified."""
    if "." in str(table_name):
        return quote_ident(table_name)
    if schema:
        return f"{quote_ident(schema)}.{quote_ident(table_name)}"
    return quote_ident(table_name)












def connect(
    database_url: str | None = None,
    *,
    autocommit: bool = False,
    ensure: bool = True,
) -> Connection:
    """Open a PostgreSQL connection configured for the pipeline schemas."""
    conn = psycopg.connect(get_database_url(database_url), autocommit=autocommit)
    configure_connection(conn, ensure=ensure)
    return conn


def configure_connection(conn: Connection, *, ensure: bool = True) -> None:
    """Create schemas if requested and set the schema search path."""
    if ensure:
        ensure_schemas(conn)
    search_path_sql = ", ".join(quote_ident(schema) for schema in SEARCH_PATH)
    conn.execute(f"SET search_path TO {search_path_sql}")
    if ensure and not conn.autocommit:
        conn.commit()


def ensure_schemas(conn: Connection) -> None:
    """Ensure the application's PostgreSQL schemas exist."""
    for schema in APP_SCHEMAS:
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {quote_ident(schema)}")








def fetchone_required(cursor: Any) -> tuple[Any, ...]:
    """Return one row or raise when a query unexpectedly produced no rows."""
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError("Expected query to return one row, but it returned none.")
    return cast(tuple[Any, ...], row)


def table_exists(conn: Connection, table_name: str, schema: str | None = None) -> bool:
    """Return True if a table exists in one of the application schemas."""
    table = canonical_identifier(table_name.split(".")[-1])
    if schema:
        cur = conn.execute(
            """
            SELECT 1
            FROM information_schema.tables
            WHERE table_schema = %s AND table_name = %s
            LIMIT 1
            """,
            (canonical_identifier(schema), table),
        )
    else:
        cur = conn.execute(
            """
            SELECT 1
            FROM information_schema.tables
            WHERE table_schema = ANY(%s) AND table_name = %s
            LIMIT 1
            """,
            (list(APP_SCHEMAS), table),
        )
    return cur.fetchone() is not None










