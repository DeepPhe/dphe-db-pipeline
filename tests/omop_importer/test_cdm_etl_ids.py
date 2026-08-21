"""Tests for CDM concept constants and deterministic ID allocation."""

from __future__ import annotations

from dphe_db_pipeline import postgres as pg
from dphe_db_pipeline.omop_importer.cdm import concepts
from dphe_db_pipeline.omop_importer.etl import ids


def test_gender_mapping_is_case_insensitive() -> None:
    assert concepts.gender_concept_id("female") == concepts.FEMALE
    assert concepts.gender_concept_id("  MALE ") == concepts.MALE
    assert concepts.gender_concept_id("f") == concepts.FEMALE
    assert concepts.gender_concept_id("nonbinary") == concepts.NO_MATCHING_CONCEPT
    assert concepts.gender_concept_id(None) == concepts.NO_MATCHING_CONCEPT


def test_race_and_ethnicity_mapping() -> None:
    assert concepts.race_concept_id("white") == concepts.WHITE
    assert concepts.race_concept_id("Black") == concepts.BLACK_OR_AFRICAN_AMERICAN
    assert concepts.race_concept_id("martian") == concepts.NO_MATCHING_CONCEPT
    assert concepts.ethnicity_concept_id("Hispanic or Latino") == concepts.HISPANIC_OR_LATINO


def test_required_concept_ids_include_provenance_and_zero() -> None:
    required = concepts.required_concept_ids()
    for cid in (0, concepts.EHR, concepts.UTF8_ENCODING, concepts.ENGLISH_LANGUAGE,
                concepts.MALE, concepts.FEMALE, concepts.WHITE):
        assert cid in required


def test_id_allocator_is_stable_and_persistent(pg_database_url: str) -> None:
    conn = pg.connect(pg_database_url)
    try:
        alloc = ids.IdAllocator(conn)
        a = alloc.allocate(ids.PERSON, "fake_patient1")
        b = alloc.allocate(ids.PERSON, "fake_patient2")
        assert (a, b) == (1, 2)
        # Same key -> same id.
        assert alloc.allocate(ids.PERSON, "fake_patient1") == 1
        # Different entity has an independent sequence.
        assert alloc.allocate(ids.NOTE, "fake_patient1_doc1") == 1
        conn.commit()

        # A fresh allocator (new in-memory state) reuses the persisted assignments.
        alloc2 = ids.IdAllocator(conn)
        assert alloc2.get(ids.PERSON, "fake_patient2") == 2
        assert alloc2.allocate(ids.PERSON, "fake_patient3") == 3
    finally:
        conn.close()
