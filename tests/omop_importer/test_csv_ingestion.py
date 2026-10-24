"""Stage 2 CSV-mode ingestion tests.

Covers the CSV -> PostgreSQL table step behind ``--source-type csv``
(``config_processor.process_csv_file`` -> ``db.utils.csv_ops.process_a_csv_file``):
table creation from the CSV header, row insertion, and drop-and-recreate on
re-import.

The downstream config-driven lookup transforms (change_column_types, ICD lookup
loading and translation, concept translation) are a separate integration
concern and are not exercised here -- see TODO.md.
"""

from pathlib import Path

import pytest

from dphe_db_pipeline.omop_importer.source.config_processor import process_csv_file
from dphe_db_pipeline.postgres import STAGING_SCHEMA, connect


def _ingest(database_url: str, csv_path: Path) -> None:
    conn = connect(database_url)
    cur = conn.cursor()
    try:
        process_csv_file(cur, conn, str(csv_path))
    finally:
        cur.close()
        conn.close()


def test_process_csv_file_creates_table_and_inserts_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg_database_url: str
) -> None:
    # process_a_csv_file appends to ./process.log; run in tmp_path to contain it.
    monkeypatch.chdir(tmp_path)

    csv_path = tmp_path / "DEMOGRAPHIC_BRCAOVCA_VW.csv"
    csv_path.write_text(
        "PERSON_ID,GENDER_CONCEPT_ID,YEAR_OF_BIRTH\n1,8532,1960\n2,8507,1972\n",
        encoding="utf-8",
    )

    _ingest(pg_database_url, csv_path)

    conn = connect(pg_database_url)
    try:
        # Table is named after the CSV file (minus extension); all columns TEXT.
        cols = [
            r[0]
            for r in conn.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'staging'
                  AND table_name = 'demographic_brcaovca_vw'
                ORDER BY ordinal_position
                """
            )
        ]
        rows = conn.execute(
            "SELECT PERSON_ID, GENDER_CONCEPT_ID, YEAR_OF_BIRTH "
            f"FROM {STAGING_SCHEMA}.DEMOGRAPHIC_BRCAOVCA_VW ORDER BY PERSON_ID"
        ).fetchall()
        omop_leak = conn.execute(
            """
            SELECT 1
            FROM information_schema.tables
            WHERE table_schema = 'omop'
              AND table_name = 'demographic_brcaovca_vw'
            """
        ).fetchone()
    finally:
        conn.close()

    assert cols == ["person_id", "gender_concept_id", "year_of_birth"]
    assert rows == [("1", "8532", "1960"), ("2", "8507", "1972")]
    assert omop_leak is None


def test_process_csv_file_recreates_table_on_reimport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg_database_url: str
) -> None:
    monkeypatch.chdir(tmp_path)

    csv_path = tmp_path / "SRC.csv"
    csv_path.write_text("A,B\n1,2\n", encoding="utf-8")

    _ingest(pg_database_url, csv_path)
    _ingest(pg_database_url, csv_path)

    conn = connect(pg_database_url)
    try:
        count = conn.execute(f"SELECT COUNT(*) FROM {STAGING_SCHEMA}.SRC").fetchone()[0]
    finally:
        conn.close()

    # Drop-and-recreate means a re-import replaces rather than duplicates rows.
    assert count == 1
