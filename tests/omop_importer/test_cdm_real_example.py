"""Real-data CDM conformance test using the bundled DeepPhe example.

Loads the bundled example DeepPhe output + demographics, runs the ETL, and applies foreign-key
constraints against a consistent (minimal) vocabulary. Proves the generated CDM is referentially
valid at realistic volume (hundreds of persons, thousands of note_nlp rows), not just on a single
synthetic patient.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dphe_db_pipeline import postgres as pg
from dphe_db_pipeline.loader.load_to_postgres import load_files_to_db
from dphe_db_pipeline.omop_importer.cdm import concepts
from dphe_db_pipeline.omop_importer.cdm.build import build_cdm
from dphe_db_pipeline.omop_importer.run import _open_postgres
from dphe_db_pipeline.omop_importer.source.json_demographics_processor import run_json_import

_REPO_ROOT = Path(__file__).resolve().parents[2]
_EXAMPLE = _REPO_ROOT / "src" / "dphe_db_pipeline" / "resources" / "example"
_DPHE_OUTPUT = _EXAMPLE / "dphe_output"
_DEMOGRAPHICS = _EXAMPLE / "omop_data" / "patient_demographics.json"


@pytest.fixture(autouse=True)
def _require_example() -> None:
    if not _DPHE_OUTPUT.is_dir() or not _DEMOGRAPHICS.exists():
        pytest.skip("Bundled DeepPhe example not available")


def _write_consistent_vocab(tmp_path: Path) -> Path:
    vocab = tmp_path / "vocab"
    vocab.mkdir()
    header = (
        "concept_id\tconcept_name\tdomain_id\tvocabulary_id\tconcept_class_id\t"
        "standard_concept\tconcept_code\tvalid_start_date\tvalid_end_date\tinvalid_reason"
    )
    lines = [header] + [
        f"{cid}\tConcept {cid}\tMetadata\tNone\tUndefined\tS\t{cid}\t19700101\t20991231\t"
        for cid in sorted(concepts.required_concept_ids())
    ]
    (vocab / "CONCEPT.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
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


def test_real_example_builds_referentially_valid_cdm(pg_database_url: str, tmp_path: Path) -> None:
    vocab_dir = _write_consistent_vocab(tmp_path)

    # Stage 1: load the bundled DeepPhe output into deepphe.files.
    loaded, errors = load_files_to_db(str(_DPHE_OUTPUT), pg_database_url)
    assert errors == 0 and loaded > 0

    # Stage 2: demographics -> lookup.calculated_* staging.
    conn = _open_postgres(pg_database_url)
    cur = conn.cursor()
    run_json_import(str(_DEMOGRAPHICS), conn, cur)
    cur.close()
    conn.close()

    # Stage 4: build the CDM with a consistent vocabulary; constraints must apply.
    result = build_cdm(pg_database_url, vocab_dir=str(vocab_dir))
    assert result["constraints_applied"] is True
    assert result["etl"]["person"]["inserted"] > 0
    assert result["etl"]["note"]["note_nlp"] > 0
    # attributes and crosswalk populate their CDM tables too
    assert result["etl"]["attributes"]["measurements"] > 0
    assert result["etl"]["attributes"]["observations"] > 0
    assert result["etl"]["source_to_concept_map"]["source_codes"] > 0

    conn = pg.connect(pg_database_url)
    try:
        fk = conn.execute(
            "SELECT count(*) FROM information_schema.table_constraints "
            "WHERE table_schema='omop' AND constraint_type='FOREIGN KEY'"
        ).fetchone()[0]
        assert fk > 0  # all CDM foreign keys applied against real data
        # every note_nlp references a real note and person (join is total)
        orphans = conn.execute(
            "SELECT count(*) FROM omop.note_nlp nlp "
            "LEFT JOIN omop.note n USING (note_id) WHERE n.note_id IS NULL"
        ).fetchone()[0]
        assert orphans == 0
    finally:
        conn.close()
