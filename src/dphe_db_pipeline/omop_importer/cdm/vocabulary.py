"""Load the OMOP Standardized Vocabularies (Athena CSV export) into the ``omop`` schema.

OHDSI treats the vocabulary as the foundation of the CDM: every ``*_concept_id`` column is a
foreign key into ``concept``, so the vocabulary must be present *before* the CDM foreign-key
constraints are applied and before the ETL maps source codes to standard concepts.

Athena delivers tab-delimited files (``CONCEPT.csv``, ``CONCEPT_RELATIONSHIP.csv``, ...) whose
columns follow the CDM order. We bulk-load them with ``COPY`` using the standard OHDSI recipe
(tab delimiter, backspace as the quote character so quoting is effectively disabled, empty field
= NULL). The loader is agnostic to *which* vocabularies the export contains — load a targeted
subset or the full set.
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path

from psycopg import Connection

from dphe_db_pipeline.postgres import OMOP_SCHEMA, quote_ident, table_ref

logger = logging.getLogger(__name__)

# Athena file stem (uppercase) -> CDM table name. Only the standardized-vocabulary tables.
VOCAB_FILE_TABLES: dict[str, str] = {
    "CONCEPT": "concept",
    "VOCABULARY": "vocabulary",
    "DOMAIN": "domain",
    "CONCEPT_CLASS": "concept_class",
    "CONCEPT_RELATIONSHIP": "concept_relationship",
    "RELATIONSHIP": "relationship",
    "CONCEPT_SYNONYM": "concept_synonym",
    "CONCEPT_ANCESTOR": "concept_ancestor",
    "DRUG_STRENGTH": "drug_strength",
}


def _find_file(vocab_dir: Path, stem: str) -> Path | None:
    """Case-insensitively locate ``<stem>.csv`` in the vocabulary directory."""
    target = f"{stem.lower()}.csv"
    for path in vocab_dir.iterdir():
        if path.is_file() and path.name.lower() == target:
            return path
    return None


def _copy_file(conn: Connection, path: Path, table: str, schema: str) -> int:
    """COPY one Athena vocabulary file into its CDM table; return the row count loaded."""
    with open(path, newline="", encoding="utf-8") as fh:
        header = next(csv.reader(fh, delimiter="\t"))
    columns = ", ".join(quote_ident(col) for col in header)
    ref = table_ref(table, schema)

    copy_sql = (
        f"COPY {ref} ({columns}) FROM STDIN "
        r"WITH (FORMAT csv, DELIMITER E'\t', HEADER true, QUOTE E'\b')"
    )
    with conn.cursor() as cur:
        cur.execute(f"TRUNCATE {ref}")
        with open(path, "r", encoding="utf-8") as fh, cur.copy(copy_sql) as copy:
            while chunk := fh.read(1 << 20):
                copy.write(chunk)
        count = cur.execute(f"SELECT count(*) FROM {ref}").fetchone()[0]
    logger.info("Loaded vocabulary %s: %d row(s) from %s", table, count, path.name)
    return int(count)


def load_vocabulary(
    conn: Connection,
    vocab_dir: str | Path,
    *,
    schema: str = OMOP_SCHEMA,
) -> dict[str, int]:
    """Load every recognised Athena vocabulary file present in ``vocab_dir`` into ``schema``.

    Files that are absent are skipped (a targeted subset export is expected). Returns
    ``{table: row_count}`` for the tables that were loaded. The CDM vocabulary tables must
    already exist (see :func:`cdm.schema.apply_ddl`).
    """
    vocab_dir = Path(vocab_dir)
    if not vocab_dir.is_dir():
        raise NotADirectoryError(f"Vocabulary directory not found: {vocab_dir}")

    loaded: dict[str, int] = {}
    for stem, table in VOCAB_FILE_TABLES.items():
        path = _find_file(vocab_dir, stem)
        if path is None:
            logger.info("Vocabulary file %s.csv not present; skipping %s", stem, table)
            continue
        loaded[table] = _copy_file(conn, path, table, schema)

    if not conn.autocommit:
        conn.commit()

    if "concept" not in loaded:
        logger.warning(
            "No CONCEPT.csv loaded; foreign-key constraints will fail without a vocabulary. "
            "Provide an Athena export via --vocab-dir."
        )
    return loaded
