"""Shared PostgreSQL helpers for the DeepPhe pipeline."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import Connection

logger = logging.getLogger(__name__)

DEFAULT_DATABASE_URL = "postgresql://dphe:dphe@localhost:55432/dphe"
DEEPPHE_SCHEMA = "deepphe"
STAGING_SCHEMA = "staging"
OMOP_SCHEMA = "omop"
LOOKUP_SCHEMA = "lookup"
APP_SCHEMAS = (DEEPPHE_SCHEMA, STAGING_SCHEMA, LOOKUP_SCHEMA, OMOP_SCHEMA)
SEARCH_PATH = (DEEPPHE_SCHEMA, LOOKUP_SCHEMA, STAGING_SCHEMA, OMOP_SCHEMA, "public")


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


def column_ref(column_name: str) -> str:
    """Return a safely quoted column reference."""
    return quote_ident(column_name)


def placeholder() -> str:
    """Return psycopg's parameter placeholder."""
    return "%s"


def placeholders(n: int) -> str:
    """Return a comma-separated psycopg placeholder list."""
    if n < 1:
        raise ValueError("n must be >= 1")
    return ", ".join(["%s"] * n)


def sql_type(config_type: str | None) -> str:
    """Map legacy config type names onto PostgreSQL types."""
    if config_type is None:
        return "text"

    raw = str(config_type).strip()
    upper = raw.upper()

    simple_map = {
        "BLOB": "bytea",
        "BOOL": "boolean",
        "BOOLEAN": "boolean",
        "CHAR": "text",
        "DATE": "date",
        "DATETIME": "timestamp",
        "DOUBLE": "double precision",
        "FLOAT": "double precision",
        "INT": "integer",
        "INTEGER": "integer",
        "MEDIUMTEXT": "text",
        "TEXT": "text",
        "TINYTEXT": "text",
    }
    if upper in simple_map:
        return simple_map[upper]
    if upper.startswith("VARCHAR"):
        return raw.lower()
    if upper.startswith("CHAR("):
        return raw.lower()
    if upper.startswith("NUMERIC") or upper.startswith("DECIMAL"):
        return raw.lower()
    return raw.lower()


def default_sql(value: Any) -> str:
    """Convert a config default into a PostgreSQL DEFAULT expression."""
    if value is None:
        return "NULL"
    if not isinstance(value, str):
        return str(value)

    raw = value.strip()
    upper = raw.upper()
    if upper in {"NULL", "CURRENT_TIMESTAMP", "CURRENT_DATE", "CURRENT_TIME"}:
        return upper

    try:
        float(raw)
        return raw
    except ValueError:
        pass

    return "'" + raw.replace("'", "''") + "'"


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


def reset_application_schemas(conn: Connection, *, allow_unsafe: bool = False) -> None:
    """
    Drop and recreate the application schemas.

    This is intentionally explicit because it is destructive. Production callers
    should use it only for a full rebuild or tests.
    """
    if not allow_unsafe:
        database_name = conn.info.dbname or ""
        if "test" not in database_name.lower():
            raise RuntimeError(
                "Refusing to reset PostgreSQL schemas outside a test database. "
                "Pass allow_unsafe=True only for an intentional full rebuild."
            )

    for schema in APP_SCHEMAS:
        conn.execute(f"DROP SCHEMA IF EXISTS {quote_ident(schema)} CASCADE")
    ensure_schemas(conn)
    configure_connection(conn, ensure=False)
    if not conn.autocommit:
        conn.commit()


def foreign_cdm_schemas(conn: Connection) -> list[str]:
    """Names of non-pipeline schemas that look like a real OMOP CDM (e.g. ``cdm``)."""
    rows = conn.execute(
        "SELECT schema_name FROM information_schema.schemata WHERE schema_name = ANY(%s)",
        (["cdm"],),
    ).fetchall()
    return sorted(row[0] for row in rows)


@contextmanager
def advisory_lock(conn: Connection, key: int = 0x44504845) -> Iterator[None]:
    """Take a transaction-scoped advisory lock for full pipeline rebuilds."""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (key,))
    yield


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


def table_columns(conn: Connection, table_name: str, schema: str | None = None) -> list[str]:
    """Return column names for a table."""
    table = canonical_identifier(table_name.split(".")[-1])
    if schema:
        params: tuple[Any, ...] = (canonical_identifier(schema), table)
        schema_clause = "table_schema = %s"
    else:
        params = (list(APP_SCHEMAS), table)
        schema_clause = "table_schema = ANY(%s)"

    cur = conn.execute(
        f"""
        SELECT column_name
        FROM information_schema.columns
        WHERE {schema_clause}
          AND table_name = %s
        ORDER BY ordinal_position
        """,
        params,
    )
    return [str(row[0]) for row in cur.fetchall()]


def column_exists(
    conn: Connection,
    table_name: str,
    column_name: str,
    schema: str | None = None,
) -> bool:
    """Return True if a column exists."""
    return canonical_identifier(column_name) in table_columns(conn, table_name, schema)


def column_type(
    conn: Connection,
    table_name: str,
    column_name: str,
    schema: str | None = None,
) -> str | None:
    """Return PostgreSQL's information_schema data_type for a column."""
    table = canonical_identifier(table_name.split(".")[-1])
    column = canonical_identifier(column_name)
    if schema:
        params: tuple[Any, ...] = (canonical_identifier(schema), table, column)
        schema_clause = "table_schema = %s"
    else:
        params = (list(APP_SCHEMAS), table, column)
        schema_clause = "table_schema = ANY(%s)"

    cur = conn.execute(
        f"""
        SELECT data_type
        FROM information_schema.columns
        WHERE {schema_clause}
          AND table_name = %s
          AND column_name = %s
        ORDER BY ordinal_position
        LIMIT 1
        """,
        params,
    )
    row = cur.fetchone()
    return str(row[0]) if row else None


def rows_to_dicts(cursor: Any) -> list[dict[str, Any]]:
    """Return DB-API cursor results as dictionaries."""
    columns = [canonical_identifier(desc[0]) for desc in cursor.description or []]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def iter_fetchmany(cursor: Any, size: int) -> Iterable[list[tuple[Any, ...]]]:
    """Yield non-empty fetchmany() chunks."""
    while True:
        rows = cursor.fetchmany(size)
        if not rows:
            break
        yield rows
