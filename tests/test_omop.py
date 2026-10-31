from __future__ import annotations

import logging

import psycopg
import pytest

from dphe_db_pipeline.cancer_types import parse_cancer_types
from dphe_db_pipeline.omop import (
    OmopError,
    check_vocabulary,
    detect_schemas,
    load_demographics,
    open_omop,
)
from dphe_db_pipeline.postgres import connect

PIDS = [900000001, 900000002, 900000003, 900000004, 900000005, 900000006]


def _put_files(url: str, names: list[str]) -> None:
    with connect(url) as conn:
        conn.execute(
            "CREATE SCHEMA IF NOT EXISTS deepphe; CREATE TABLE IF NOT EXISTS deepphe.files "
            "(filename TEXT PRIMARY KEY, content bytea NOT NULL, encoding TEXT NOT NULL "
            "DEFAULT 'raw')"
        )
        for n in names:
            conn.execute("INSERT INTO deepphe.files (filename, content) VALUES (%s, '')", (n,))
        conn.commit()


def _pid_files(pids: list[int]) -> list[str]:
    return [f"{p}.json" for p in pids] + [f"{p}_Cancers.json" for p in pids]


def _rows(url: str, sql: str) -> list[tuple]:
    with connect(url) as conn:
        return conn.execute(sql).fetchall()


def test_labels_ages_and_types(pg_database_url, omop_database_url, caplog) -> None:
    _put_files(pg_database_url, _pid_files(PIDS))
    caplog.set_level(logging.WARNING)
    res = load_demographics(pg_database_url, omop_database_url)
    pat = {
        r[0]: r[1:]
        for r in _rows(
            pg_database_url,
            "SELECT person_id, gender, race, ethnicity FROM lookup.calculated_patient_data",
        )
    }
    assert pat["900000001"] == ("MALE", "White", "Not Hispanic or Latino")
    assert pat["900000002"][0] is None  # gender concept 0 -> no label
    assert pat["900000003"][2] is None  # ethnicity concept 0 -> no label
    assert pat["900000004"][1] == "99999999"  # race id missing from vocabulary
    assert res.missing_concepts == 1 and "missing from the vocabulary" in caplog.text
    dx = {
        (r[0], r[1]): r[2]
        for r in _rows(
            pg_database_url, "SELECT person_id, cancer, age_at_dx FROM lookup.calculated_dx_data"
        )
    }
    assert dx[("900000001", "Lung")] == 60  # earliest of ICD-9 (2010) and ICD-10 (2020)
    assert dx[("900000002", "Prostate")] == 55  # dob from year/month/day
    assert dx[("900000003", "Breast")] == 49  # dob from birth_datetime
    assert dx[("900000003", "Melanoma")] == 47  # two types -> two rows
    assert dx[("900000004", "Lung")] is None  # diagnosis before birth
    assert dx[("900000006", "Breast")] == 25  # ICD-9 174.9
    assert ("900000005", "Lung") not in dx and not any(k[0] == "900000005" for k in dx)
    assert res.negative_ages == 1
    assert res.type_pairs == 6 and res.patients_without_type == 1
    assert res.found == 6 and res.missing == 0


def test_person_not_in_omop_and_non_numeric_counted(pg_database_url, omop_database_url) -> None:
    _put_files(
        pg_database_url, _pid_files([900000001, 777]) + ["patient_X.json", "abc_Concepts.json"]
    )
    res = load_demographics(pg_database_url, omop_database_url)
    assert res.patients == 2 and res.non_numeric == 2
    assert res.found == 1 and res.missing == 1


def test_cancer_types_narrow_result(pg_database_url, omop_database_url) -> None:
    _put_files(pg_database_url, _pid_files(PIDS))
    load_demographics(
        pg_database_url,
        omop_database_url,
        cancer_types=parse_cancer_types("Breast,Ovarian,Melanoma"),
    )
    labels = {r[0] for r in _rows(pg_database_url, "SELECT cancer FROM lookup.calculated_dx_data")}
    assert labels == {"Breast", "Melanoma"}


def test_without_omop_tables_exist_and_empty(pg_database_url) -> None:
    _put_files(pg_database_url, _pid_files(PIDS))
    res = load_demographics(pg_database_url)
    assert res.found == 0
    for t in ("calculated_patient_data", "calculated_dx_data"):
        assert _rows(pg_database_url, f"SELECT count(*) FROM lookup.{t}") == [(0,)]


def test_omop_connection_is_read_only(omop_database_url) -> None:
    conn = open_omop(omop_database_url)
    try:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("CREATE TABLE cdm.nope (a int)")
    finally:
        conn.close()


def test_no_icd_vocabulary_fails_clearly(pg_database_url, omop_database_url) -> None:
    _put_files(pg_database_url, _pid_files(PIDS))
    with psycopg.connect(omop_database_url, autocommit=True) as conn:
        conn.execute("DELETE FROM cdm.concept WHERE vocabulary_id LIKE 'ICD%'")
    try:
        with pytest.raises(OmopError, match="no ICD10CM or ICD9CM"):
            load_demographics(pg_database_url, omop_database_url)
    finally:
        with psycopg.connect(omop_database_url, autocommit=True) as conn:
            conn.execute("SELECT 1")


def test_schema_detection_and_ambiguity(omop_database_url) -> None:
    conn = open_omop(omop_database_url)
    try:
        assert detect_schemas(conn) == ("cdm", "cdm")
        check_vocabulary(conn, "cdm")
    finally:
        conn.close()
    with psycopg.connect(omop_database_url, autocommit=True) as admin:
        admin.execute("CREATE SCHEMA IF NOT EXISTS cdm2")
        admin.execute("DROP TABLE IF EXISTS cdm2.concept")
        admin.execute("CREATE TABLE cdm2.concept (LIKE cdm.concept)")
    conn = open_omop(omop_database_url)
    try:
        with pytest.raises(OmopError, match="--vocab-schema"):
            detect_schemas(conn, omop_schema="nonexistent")
        assert detect_schemas(conn, "cdm") == ("cdm", "cdm")
    finally:
        conn.close()
        with psycopg.connect(omop_database_url, autocommit=True) as admin:
            admin.execute("DROP SCHEMA cdm2 CASCADE")


def test_viz_database_has_no_date_columns(pg_database_url, omop_database_url) -> None:
    _put_files(pg_database_url, _pid_files(PIDS))
    load_demographics(pg_database_url, omop_database_url)
    cols = _rows(
        pg_database_url,
        "SELECT data_type FROM information_schema.columns WHERE table_schema = 'lookup'",
    )
    assert cols and not any("date" in c[0] or "timestamp" in c[0] for c in cols)
