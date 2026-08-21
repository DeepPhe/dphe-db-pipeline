"""Tests for loading an Athena vocabulary export into the omop schema."""

from __future__ import annotations

from pathlib import Path

from dphe_db_pipeline import postgres as pg
from dphe_db_pipeline.omop_importer import cdm
from dphe_db_pipeline.omop_importer.cdm.vocabulary import load_vocabulary

# Tab-delimited fixtures in CDM column order (as Athena exports them).
_CONCEPT_ROWS = [
    "concept_id\tconcept_name\tdomain_id\tvocabulary_id\tconcept_class_id\tstandard_concept\tconcept_code\tvalid_start_date\tvalid_end_date\tinvalid_reason",
    "0\tNo matching concept\tMetadata\tNone\tUndefined\t\tNo matching concept\t19700101\t20991231\t",
    "8507\tMALE\tGender\tGender\tGender\tS\tM\t19700101\t20991231\t",
    "8532\tFEMALE\tGender\tGender\tGender\tS\tF\t19700101\t20991231\t",
]
_VOCAB_ROWS = [
    "vocabulary_id\tvocabulary_name\tvocabulary_reference\tvocabulary_version\tvocabulary_concept_id",
    "None\tOMOP Standardized Vocabularies\tOHDSI\tv5.0\t44819096",
    "Gender\tOMOP Gender\tOMOP\t\t44819108",
]


def _write_vocab_dir(tmp_path: Path) -> Path:
    vocab = tmp_path / "vocab"
    vocab.mkdir()
    (vocab / "CONCEPT.csv").write_text("\n".join(_CONCEPT_ROWS) + "\n", encoding="utf-8")
    (vocab / "VOCABULARY.csv").write_text("\n".join(_VOCAB_ROWS) + "\n", encoding="utf-8")
    return vocab


def test_load_vocabulary_copies_files(pg_database_url: str, tmp_path: Path) -> None:
    vocab_dir = _write_vocab_dir(tmp_path)
    conn = pg.connect(pg_database_url)
    try:
        cdm.reset_omop(conn)
        cdm.apply_ddl(conn)

        loaded = load_vocabulary(conn, vocab_dir)
        assert loaded == {"concept": 3, "vocabulary": 2}

        # concept 0 must exist so unmapped *_concept_id = 0 satisfies foreign keys later.
        row = conn.execute("SELECT concept_name FROM omop.concept WHERE concept_id = 0").fetchone()
        assert row is not None and row[0] == "No matching concept"

        # Empty trailing field loaded as NULL, not empty string.
        invalid = conn.execute(
            "SELECT invalid_reason FROM omop.concept WHERE concept_id = 8507"
        ).fetchone()[0]
        assert invalid is None
    finally:
        conn.close()


def test_load_vocabulary_skips_absent_files(pg_database_url: str, tmp_path: Path) -> None:
    vocab = tmp_path / "vocab"
    vocab.mkdir()
    (vocab / "CONCEPT.csv").write_text("\n".join(_CONCEPT_ROWS) + "\n", encoding="utf-8")
    conn = pg.connect(pg_database_url)
    try:
        cdm.reset_omop(conn)
        cdm.apply_ddl(conn)
        loaded = load_vocabulary(conn, vocab)
        # Only CONCEPT present; other vocabulary tables silently skipped.
        assert set(loaded) == {"concept"}
    finally:
        conn.close()
