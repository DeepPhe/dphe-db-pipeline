"""Render and apply the vendored OHDSI OMOP CDM 5.4 PostgreSQL DDL.

The four DDL files under ``ddl/5.4/postgresql/`` are vendored verbatim from OHDSI with the
upstream ``@cdmDatabaseSchema`` placeholder intact. This module substitutes the target schema
and applies the scripts in the OHDSI-canonical order.

Canonical build order (see the pipeline orchestration in ``run.py``)::

    reset_omop -> apply_ddl -> load vocabulary -> ETL
                -> apply_primary_keys -> apply_constraints -> apply_indices

Constraints are applied *after* the vocabulary and data load because every ``*_concept_id``
column is a foreign key into ``concept``; indices (which include ``CLUSTER`` statements) come
last so they are built against populated tables.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from psycopg import Connection

from dphe_db_pipeline.postgres import OMOP_SCHEMA, quote_ident

logger = logging.getLogger(__name__)

CDM_VERSION = "5.4"
CDM_RELEASE = "v5.4.2"
CDM_COMMIT = "aa047a3c620b5c842b4370a0c965e2aa72203b1d"

_PLACEHOLDER = "@cdmDatabaseSchema"
_DDL_DIR = Path(__file__).resolve().parent / "ddl" / CDM_VERSION / "postgresql"

DDL_FILE = f"OMOPCDM_postgresql_{CDM_VERSION}_ddl.sql"
PRIMARY_KEYS_FILE = f"OMOPCDM_postgresql_{CDM_VERSION}_primary_keys.sql"
CONSTRAINTS_FILE = f"OMOPCDM_postgresql_{CDM_VERSION}_constraints.sql"
INDICES_FILE = f"OMOPCDM_postgresql_{CDM_VERSION}_indices.sql"


def ddl_path(filename: str) -> Path:
    """Return the on-disk path of a vendored DDL file (also used to locate packaged data)."""
    return _DDL_DIR / filename


def _read(filename: str) -> str:
    return ddl_path(filename).read_text(encoding="utf-8")


def render_ddl(sql: str, schema: str = OMOP_SCHEMA) -> str:
    """Substitute the upstream ``@cdmDatabaseSchema`` placeholder with a validated schema.

    ``schema`` is normalized and safely quoted via :func:`quote_ident`, which rejects empty,
    NUL-containing, or injection-style identifiers. The result contains no remaining placeholder.
    """
    quoted = quote_ident(schema)  # validates + quotes, e.g. "omop"
    return sql.replace(_PLACEHOLDER, quoted)


def _split_statements(sql: str) -> list[str]:
    """Split a vendored DDL script into individual executable statements.

    The vendored CDM files use plain ``CREATE TABLE`` / ``ALTER TABLE`` / ``CREATE INDEX`` /
    ``CLUSTER`` statements terminated by ``;`` with ``--`` line comments and no dollar-quoting
    or string literals containing semicolons, so a simple split on ``;`` is safe. Chunks that
    are only whitespace or comments are dropped.
    """
    statements: list[str] = []
    for chunk in sql.split(";"):
        body = "\n".join(
            line for line in chunk.splitlines() if not line.strip().startswith("--")
        ).strip()
        if body:
            statements.append(chunk.strip())
    return statements


def _run_script(conn: Connection, sql: str, *, label: str) -> int:
    """Execute every statement in a rendered script; return the statement count."""
    statements = _split_statements(sql)
    with conn.cursor() as cur:
        for statement in statements:
            cur.execute(statement)  # type: ignore[arg-type]
    if not conn.autocommit:
        conn.commit()
    logger.info("Applied %s: %d statement(s)", label, len(statements))
    return len(statements)


def cdm_table_names() -> list[str]:
    """Return the CDM table names declared in the vendored DDL (lowercased, no schema)."""
    ddl = _read(DDL_FILE)
    pattern = re.compile(
        rf"CREATE TABLE\s+{re.escape(_PLACEHOLDER)}\.([A-Za-z_][A-Za-z0-9_]*)",
        re.IGNORECASE,
    )
    return [m.group(1).lower() for m in pattern.finditer(ddl)]


def reset_omop(conn: Connection, schema: str = OMOP_SCHEMA) -> None:
    """Drop and recreate ONLY the given (omop) schema.

    Unlike ``postgres.reset_application_schemas`` this never touches ``deepphe`` or ``lookup``,
    so the DeepPhe source data (e.g. ``deepphe.files``) that the ETL reads is preserved.
    """
    ident = quote_ident(schema)
    conn.execute(f"DROP SCHEMA IF EXISTS {ident} CASCADE")
    conn.execute(f"CREATE SCHEMA {ident}")
    if not conn.autocommit:
        conn.commit()
    logger.info("Reset schema %s (omop-only; deepphe/lookup untouched)", schema)


def apply_ddl(conn: Connection, schema: str = OMOP_SCHEMA) -> int:
    """Create the 39 CDM tables in ``schema``."""
    return _run_script(conn, render_ddl(_read(DDL_FILE), schema), label="CDM ddl")


def apply_primary_keys(conn: Connection, schema: str = OMOP_SCHEMA) -> int:
    """Apply CDM primary keys (after data load)."""
    return _run_script(conn, render_ddl(_read(PRIMARY_KEYS_FILE), schema), label="CDM primary keys")


def apply_constraints(conn: Connection, schema: str = OMOP_SCHEMA) -> int:
    """Apply CDM foreign-key constraints.

    Requires the Standardized Vocabulary and CDM data to be loaded first, since every
    ``*_concept_id`` references ``concept``.
    """
    return _run_script(conn, render_ddl(_read(CONSTRAINTS_FILE), schema), label="CDM constraints")


def apply_indices(conn: Connection, schema: str = OMOP_SCHEMA) -> int:
    """Apply CDM indexes and CLUSTER statements (after the bulk load)."""
    return _run_script(conn, render_ddl(_read(INDICES_FILE), schema), label="CDM indices")
