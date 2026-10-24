"""Tests for the vendored OMOP CDM 5.5 DDL and its application into the omop schema."""

from __future__ import annotations

import pytest

from dphe_db_pipeline import postgres as pg
from dphe_db_pipeline.omop_importer import cdm

EXPECTED_TABLE_COUNT = 42


def test_render_ddl_substitutes_placeholder() -> None:
    rendered = cdm.render_ddl("CREATE TABLE @cdmDatabaseSchema.person (x int);", "omop")
    assert "@cdmDatabaseSchema" not in rendered
    assert '"omop".person' in rendered


def test_render_ddl_rejects_empty_schema() -> None:
    with pytest.raises(ValueError):
        cdm.render_ddl("CREATE TABLE @cdmDatabaseSchema.person (x int);", "")


def test_render_ddl_quotes_schema_safely() -> None:
    # An injection-style schema name is neutralized by identifier quoting (the embedded
    # double-quote is doubled/escaped), not passed through raw.
    rendered = cdm.render_ddl("CREATE TABLE @cdmDatabaseSchema.person (x int);", 'evil";drop')
    assert "@cdmDatabaseSchema" not in rendered
    assert '"evil"";drop".person' in rendered


def test_cdm_table_names_are_the_42_cdm_tables() -> None:
    names = cdm.cdm_table_names()
    assert len(names) == EXPECTED_TABLE_COUNT
    # A representative spread across clinical, derived, vocabulary, and CDM 5.5-added groups.
    for expected in (
        "person",
        "note",
        "note_nlp",
        "condition_occurrence",
        "concept",
        "cdm_source",
        "pack_content",
        "concept_metadata",
        "concept_relationship_metadata",
    ):
        assert expected in names


def test_apply_ddl_creates_all_cdm_tables(pg_database_url: str) -> None:
    conn = pg.connect(pg_database_url)
    try:
        cdm.reset_omop(conn)
        cdm.apply_ddl(conn)

        rows = conn.execute(
            """
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'omop' AND table_type = 'BASE TABLE'
            """
        ).fetchall()
        created = {r[0] for r in rows}
        assert created == set(cdm.cdm_table_names())
        assert len(created) == EXPECTED_TABLE_COUNT
    finally:
        conn.close()


def test_omop_holds_only_cdm_tables(pg_database_url: str) -> None:
    conn = pg.connect(pg_database_url)
    try:
        cdm.reset_omop(conn)
        cdm.apply_ddl(conn)
        rows = conn.execute(
            """
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'omop' AND table_type = 'BASE TABLE'
            """
        ).fetchall()
        assert {r[0] for r in rows} == set(cdm.cdm_table_names())
    finally:
        conn.close()


def test_reset_omop_preserves_other_schemas(pg_database_url: str) -> None:
    conn = pg.connect(pg_database_url)
    try:
        # Put a marker table in deepphe, then reset omop only.
        conn.execute("CREATE TABLE IF NOT EXISTS deepphe.files (filename text)")
        conn.commit()
        cdm.reset_omop(conn)
        cdm.apply_ddl(conn)

        deepphe_present = conn.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema='deepphe' AND table_name='files'"
        ).fetchone()
        assert deepphe_present is not None, (
            "reset_omop must not drop deepphe.files (the ETL source)"
        )
    finally:
        conn.close()
