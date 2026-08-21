"""End-to-end DeepPhe -> CDM ETL conformance test.

Builds the CDM tables, loads a small *internally consistent* vocabulary, stages a synthetic
patient + document, runs the ETL, and then applies primary keys + foreign-key constraints. The
constraints applying without error is the proof that the generated instance is referentially valid.
"""

from __future__ import annotations

import json
from pathlib import Path

from dphe_db_pipeline import postgres as pg
from dphe_db_pipeline.omop_importer import cdm
from dphe_db_pipeline.omop_importer.cdm import concepts
from dphe_db_pipeline.omop_importer.cdm.build import build_cdm
from dphe_db_pipeline.omop_importer.cdm.vocabulary import load_vocabulary
from dphe_db_pipeline.omop_importer.etl.ids import IdAllocator
from dphe_db_pipeline.omop_importer.etl.notes import build_notes
from dphe_db_pipeline.omop_importer.etl.person import build_person
from dphe_db_pipeline.omop_importer.etl.pipeline import run_etl

_NOTE_TEXT = "Patient has metastatic disease."  # 'metastatic' spans [12:22]


def _write_consistent_vocab(tmp_path: Path) -> Path:
    """Write a minimal, self-consistent Athena export covering every concept the ETL emits."""
    vocab = tmp_path / "vocab"
    vocab.mkdir()

    concept_header = (
        "concept_id\tconcept_name\tdomain_id\tvocabulary_id\tconcept_class_id\t"
        "standard_concept\tconcept_code\tvalid_start_date\tvalid_end_date\tinvalid_reason"
    )
    concept_lines = [concept_header]
    for cid in sorted(concepts.required_concept_ids()):
        concept_lines.append(
            f"{cid}\tConcept {cid}\tMetadata\tNone\tUndefined\tS\t{cid}\t19700101\t20991231\t"
        )
    (vocab / "CONCEPT.csv").write_text("\n".join(concept_lines) + "\n", encoding="utf-8")

    # Supporting vocabulary tables referenced by concept.* (and back to concept 0).
    (vocab / "DOMAIN.csv").write_text(
        "domain_id\tdomain_name\tdomain_concept_id\nMetadata\tMetadata\t0\n", encoding="utf-8"
    )
    (vocab / "VOCABULARY.csv").write_text(
        "vocabulary_id\tvocabulary_name\tvocabulary_reference\tvocabulary_version\tvocabulary_concept_id\n"
        "None\tNo vocabulary\tref\tv-test\t0\n",
        encoding="utf-8",
    )
    (vocab / "CONCEPT_CLASS.csv").write_text(
        "concept_class_id\tconcept_class_name\tconcept_class_concept_id\nUndefined\tUndefined\t0\n",
        encoding="utf-8",
    )
    return vocab


def _stage_source_data(conn) -> None:
    # Demographics + dx staging (as json_demographics_processor would create them).
    conn.execute(
        "CREATE TABLE lookup.calculated_patient_data ("
        "person_id text PRIMARY KEY, gender text, race text, ethnicity text, date_of_birth date)"
    )
    conn.execute(
        "INSERT INTO lookup.calculated_patient_data VALUES "
        "('fake_patient1','female','white',NULL,'1960-04-01')"
    )
    conn.execute(
        "CREATE TABLE lookup.calculated_dx_data ("
        "person_id text PRIMARY KEY, code text, vocab text, date date, cancer text, age_at_dx int)"
    )
    conn.execute(
        "INSERT INTO lookup.calculated_dx_data (person_id, cancer, age_at_dx) "
        "VALUES ('fake_patient1','B',50)"
    )

    # A stored DeepPhe document with one mention.
    doc = {
        "id": "fake_patient1_26062026160543_D_1",
        "name": "doc1_RAD",
        "type": "Radiology Report",
        "date": "201001231045",
        "text": _NOTE_TEXT,
        "mentions": [
            {"begin": 12, "end": 22, "id": "fake_patient1_26062026160543_M_1",
             "classUri": "Metastatic", "negated": False, "uncertain": False,
             "historic": True, "confidence": 90}
        ],
    }
    conn.execute(
        "CREATE TABLE deepphe.files (filename text PRIMARY KEY, content bytea NOT NULL, encoding text NOT NULL DEFAULT 'raw')"
    )
    conn.execute(
        "INSERT INTO deepphe.files (filename, content, encoding) VALUES (%s, %s, 'raw')",
        ("fake_patient1_26062026160543_D_1_Doc.json", json.dumps(doc).encode("utf-8")),
    )
    conn.commit()


def test_etl_produces_referentially_valid_cdm(pg_database_url: str, tmp_path: Path) -> None:
    vocab_dir = _write_consistent_vocab(tmp_path)
    conn = pg.connect(pg_database_url)
    try:
        # Structure + vocabulary + staged source.
        cdm.reset_omop(conn)
        cdm.apply_ddl(conn)
        load_vocabulary(conn, vocab_dir)
        _stage_source_data(conn)

        # ETL.
        summary = run_etl(conn)
        assert summary["person"]["inserted"] == 1
        assert summary["note"]["notes"] == 1
        assert summary["note"]["note_nlp"] == 1
        assert summary["observation_period"]["inserted"] == 1
        assert summary["condition_occurrence"]["inserted"] == 1

        # note_nlp lexical_variant is the raw span, not the preferred text.
        lexical = conn.execute("SELECT lexical_variant FROM omop.note_nlp").fetchone()[0]
        assert lexical == "metastatic"

        # nlp_date (processing 2026-06-26) differs from note_date (clinical 2010-01-23).
        nlp_date, note_date = conn.execute(
            "SELECT nlp.nlp_date, n.note_date FROM omop.note_nlp nlp JOIN omop.note n USING (note_id)"
        ).fetchone()
        assert nlp_date.year == 2026 and note_date.year == 2010

        # condition start approximated from birth year (1960) + age_at_dx (50).
        cstart = conn.execute("SELECT condition_start_date FROM omop.condition_occurrence").fetchone()[0]
        assert cstart.year == 2010

        # THE conformance proof: primary keys + foreign-key constraints apply cleanly.
        cdm.apply_primary_keys(conn)
        cdm.apply_constraints(conn)
        cdm.apply_indices(conn)

        # Joined person -> note -> note_nlp round-trips.
        row = conn.execute(
            "SELECT p.person_source_value, n.note_source_value, nlp.lexical_variant "
            "FROM omop.person p JOIN omop.note n USING (person_id) "
            "JOIN omop.note_nlp nlp USING (note_id)"
        ).fetchone()
        assert row == ("fake_patient1", "fake_patient1_26062026160543_D_1", "metastatic")
    finally:
        conn.close()


def test_build_cdm_orchestrates_full_rebuild(pg_database_url: str, tmp_path: Path) -> None:
    vocab_dir = _write_consistent_vocab(tmp_path)

    # Stage source data (loader + importer stages), then run the full CDM build.
    conn = pg.connect(pg_database_url)
    try:
        _stage_source_data(conn)
    finally:
        conn.close()

    result = build_cdm(pg_database_url, vocab_dir=str(vocab_dir))
    assert result["constraints_applied"] is True
    assert result["etl"]["person"]["inserted"] == 1
    assert result["etl"]["note"]["note_nlp"] == 1

    # Constraints are actually present in the database after the build.
    conn = pg.connect(pg_database_url)
    try:
        fk = conn.execute(
            "SELECT count(*) FROM information_schema.table_constraints "
            "WHERE table_schema='omop' AND constraint_type='FOREIGN KEY'"
        ).fetchone()[0]
        assert fk > 0
        assert conn.execute("SELECT count(*) FROM omop.note_nlp").fetchone()[0] == 1
    finally:
        conn.close()


def test_note_nlp_lexical_variant_is_truncated_to_cdm_limit(pg_database_url: str) -> None:
    """A mention span longer than varchar(250) must not break the insert."""
    conn = pg.connect(pg_database_url)
    try:
        cdm.reset_omop(conn)
        cdm.apply_ddl(conn)
        conn.execute(
            "CREATE TABLE lookup.calculated_patient_data ("
            "person_id text PRIMARY KEY, gender text, race text, ethnicity text, date_of_birth date)"
        )
        conn.execute(
            "INSERT INTO lookup.calculated_patient_data VALUES "
            "('fake_patient1','female','white',NULL,'1960-04-01')"
        )
        long_text = "x" * 400
        doc = {
            "id": "fake_patient1_26062026160543_D_1", "name": "d", "type": "t",
            "date": "201001231045", "text": long_text,
            "mentions": [{"begin": 0, "end": 400, "id": "fake_patient1_26062026160543_M_1",
                          "classUri": "X", "negated": False, "historic": False}],
        }
        conn.execute(
            "CREATE TABLE deepphe.files (filename text PRIMARY KEY, content bytea NOT NULL, encoding text NOT NULL DEFAULT 'raw')"
        )
        conn.execute(
            "INSERT INTO deepphe.files (filename, content, encoding) VALUES (%s, %s, 'raw')",
            ("fake_patient1_26062026160543_D_1_Doc.json", json.dumps(doc).encode("utf-8")),
        )
        conn.commit()

        allocator = IdAllocator(conn)
        build_person(conn, allocator)
        build_notes(conn, allocator)

        lexical = conn.execute("SELECT lexical_variant FROM omop.note_nlp").fetchone()[0]
        assert len(lexical) == 250  # truncated to the CDM varchar(250) limit
    finally:
        conn.close()


def test_build_cdm_without_vocabulary_skips_constraints(pg_database_url: str) -> None:
    conn = pg.connect(pg_database_url)
    try:
        _stage_source_data(conn)
    finally:
        conn.close()

    # No vocab dir -> CDM-shaped, constraints skipped, ETL still runs.
    result = build_cdm(pg_database_url, vocab_dir=None)
    assert result["constraints_applied"] is False
    assert result["etl"]["person"]["inserted"] == 1

    conn = pg.connect(pg_database_url)
    try:
        fk = conn.execute(
            "SELECT count(*) FROM information_schema.table_constraints "
            "WHERE table_schema='omop' AND constraint_type='FOREIGN KEY'"
        ).fetchone()[0]
        assert fk == 0
    finally:
        conn.close()
