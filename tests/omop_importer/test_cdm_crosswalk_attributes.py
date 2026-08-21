"""Tests for the DeepPhe concept crosswalk and the cancer/tumor attribute mappers."""

from __future__ import annotations

import json
from pathlib import Path

from dphe_db_pipeline import postgres as pg
from dphe_db_pipeline.omop_importer import cdm
from dphe_db_pipeline.omop_importer.cdm.vocabulary import load_vocabulary
from dphe_db_pipeline.omop_importer.etl.attributes import build_attributes
from dphe_db_pipeline.omop_importer.etl.crosswalk import (
    ConceptResolver,
    build_source_to_concept_map,
)
from dphe_db_pipeline.omop_importer.etl.ids import IdAllocator
from dphe_db_pipeline.omop_importer.etl.notes import build_notes
from dphe_db_pipeline.omop_importer.etl.person import build_person

_STANDARD_CUI = "C0006142"
_STANDARD_CONCEPT_ID = 4112853  # arbitrary standard concept representing the CUI in the fixture


def _write_vocab_with_cui(tmp_path: Path) -> Path:
    vocab = tmp_path / "vocab"
    vocab.mkdir()
    header = (
        "concept_id\tconcept_name\tdomain_id\tvocabulary_id\tconcept_class_id\t"
        "standard_concept\tconcept_code\tvalid_start_date\tvalid_end_date\tinvalid_reason"
    )
    lines = [
        header,
        # concept 0 keyed by its own supporting rows
        "0\tNo matching concept\tMetadata\tNone\tUndefined\t\t0\t19700101\t20991231\t",
        # a STANDARD concept whose concept_code is the DeepPhe CUI
        f"{_STANDARD_CONCEPT_ID}\tMalignant tumor of breast\tCondition\tSNOMED\tClinical Finding\tS\t{_STANDARD_CUI}\t19700101\t20991231\t",
    ]
    (vocab / "CONCEPT.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (vocab / "DOMAIN.csv").write_text(
        "domain_id\tdomain_name\tdomain_concept_id\nMetadata\tMetadata\t0\nCondition\tCondition\t0\n",
        encoding="utf-8",
    )
    (vocab / "VOCABULARY.csv").write_text(
        "vocabulary_id\tvocabulary_name\tvocabulary_reference\tvocabulary_version\tvocabulary_concept_id\n"
        "None\tNone\tr\tv\t0\nSNOMED\tSNOMED\tr\tv\t0\n",
        encoding="utf-8",
    )
    (vocab / "CONCEPT_CLASS.csv").write_text(
        "concept_class_id\tconcept_class_name\tconcept_class_concept_id\n"
        "Undefined\tUndefined\t0\nClinical Finding\tClinical Finding\t0\n",
        encoding="utf-8",
    )
    return vocab


def _store_file(conn, filename: str, payload: object) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS deepphe.files "
        "(filename text PRIMARY KEY, content bytea NOT NULL, encoding text NOT NULL DEFAULT 'raw')"
    )
    conn.execute(
        "INSERT INTO deepphe.files (filename, content, encoding) VALUES (%s, %s, 'raw')",
        (filename, json.dumps(payload).encode("utf-8")),
    )


def test_crosswalk_resolves_cui_to_standard_concept(pg_database_url: str, tmp_path: Path) -> None:
    vocab_dir = _write_vocab_with_cui(tmp_path)
    conn = pg.connect(pg_database_url)
    try:
        cdm.reset_omop(conn)
        cdm.apply_ddl(conn)
        load_vocabulary(conn, vocab_dir)

        concepts_doc = {
            "concepts": [
                {
                    "classUri": "BreastCarcinoma",
                    "preferredText": "Breast Cancer",
                    "codifications": [{"source": "CUI", "codes": [_STANDARD_CUI]}],
                }
            ]
        }
        _store_file(conn, "fake_patient1_Concepts.json", concepts_doc)
        conn.commit()

        n = build_source_to_concept_map(conn)
        assert n == 2  # one DeepPhe classUri + one CUI
        resolver = ConceptResolver(conn)
        assert resolver.cui(_STANDARD_CUI) == _STANDARD_CONCEPT_ID   # resolved via vocabulary
        assert resolver.classuri("BreastCarcinoma") == 0            # no matching code -> 0

        target = conn.execute(
            "SELECT target_concept_id FROM omop.source_to_concept_map "
            "WHERE source_vocabulary_id='UMLS' AND source_code=%s",
            (_STANDARD_CUI,),
        ).fetchone()[0]
        assert target == _STANDARD_CONCEPT_ID
    finally:
        conn.close()


def test_attributes_split_into_measurement_and_observation(pg_database_url: str) -> None:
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

        doc = {
            "id": "fake_patient1_26062026160543_D_1", "name": "d", "type": "t",
            "date": "201001231045", "text": "note", "mentions": [],
        }
        _store_file(conn, "fake_patient1_26062026160543_D_1_Doc.json", doc)
        cancers = [{
            "classUri": "InvasiveBreastCarcinoma",
            "attributes": [
                {"name": "Location", "values": [
                    {"value": "Breast", "classUri": "Breast", "id": "fake_patient1_26062026160543_AV_1"}]},
            ],
            "tumors": [{
                "attributes": [
                    {"name": "Estrogen Receptor Status", "values": [
                        {"value": "Positive", "classUri": "PositiveFinding",
                         "id": "fake_patient1_26062026160543_AV_2"}]},
                ],
            }],
        }]
        _store_file(conn, "fake_patient1_Cancers.json", cancers)
        conn.commit()

        allocator = IdAllocator(conn)
        resolver = ConceptResolver(conn)  # empty crosswalk -> concepts resolve to 0
        build_person(conn, allocator)
        build_notes(conn, allocator, resolver=resolver)  # supplies the note date used by attributes
        result = build_attributes(conn, allocator, resolver)

        assert result.measurements == 1   # Estrogen Receptor Status
        assert result.observations == 1   # Location

        meas = conn.execute(
            "SELECT measurement_source_value, value_source_value FROM omop.measurement"
        ).fetchone()
        assert meas == ("Estrogen Receptor Status", "Positive")
        obs = conn.execute(
            "SELECT observation_source_value, value_as_string FROM omop.observation"
        ).fetchone()
        assert obs == ("Location", "Breast")
    finally:
        conn.close()
