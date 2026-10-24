import json
from pathlib import Path
from typing import Any

import pytest

from dphe_db_pipeline.omop_importer.source.json_demographics_processor import run_json_import
from dphe_db_pipeline.postgres import connect


@pytest.fixture
def json_db(pg_database_url: str):
    conn = connect(pg_database_url)
    cur = conn.cursor()
    try:
        yield conn, cur
    finally:
        cur.close()
        conn.close()


def run_import(payload_or_path: Any, conn: Any, cur: Any, tmp_path: Path) -> None:
    if isinstance(payload_or_path, str | Path):
        json_path = Path(payload_or_path)
    else:
        json_path = tmp_path / "patients.json"
        json_path.write_text(json.dumps(payload_or_path), encoding="utf-8")

    run_json_import(str(json_path), conn, cur)


def test_json_import_normalizes_and_upserts(json_db, tmp_path: Path) -> None:
    conn, cur = json_db
    payload = {
        "patients": [
            {
                "PatientID": "p1",
                "Gender": "female",
                "Race": "white",
                "DateOfBirth": "04-01-1960",
                "CancerType": "BreastCancer",
                "AgeAtDiagnosis": 50,
            },
            {
                "PatientID": "p2",
                "Gender": "male",
                "Race": "black",
                "DateOfBirth": "unknown",
                "CancerType": "Melanoma",
                "AgeAtDiagnosis": "61",
            },
            {
                "PatientID": "p1",
                "Gender": "female",
                "Race": "white",
                "DateOfBirth": "04-01-1960",
                "CancerType": "OvarianCancer",
                "AgeAtDiagnosis": 51,
            },
        ]
    }

    run_import(payload, conn, cur, tmp_path)

    cur.execute(
        "SELECT person_id, gender, race, date_of_birth "
        "FROM lookup.calculated_patient_data ORDER BY person_id"
    )
    assert [
        (pid, gender, race, str(dob) if dob is not None else None)
        for pid, gender, race, dob in cur.fetchall()
    ] == [
        ("p1", "female", "white", "1960-04-01"),
        ("p2", "male", "black", None),
    ]

    cur.execute(
        "SELECT person_id, cancer, age_at_dx FROM lookup.calculated_dx_data ORDER BY person_id"
    )
    assert cur.fetchall() == [("p1", "O", 51), ("p2", "M", 61)]


def test_directory_ingestion_reads_multiple_json_files(json_db, tmp_path: Path) -> None:
    conn, cur = json_db
    payload_a = {"patients": [{"PatientID": "p1", "Gender": "female", "CancerType": "B"}]}
    payload_b = {"patients": [{"PatientID": "p2", "Gender": "male", "CancerType": "Melanoma"}]}
    (tmp_path / "a.json").write_text(json.dumps(payload_a), encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps(payload_b), encoding="utf-8")
    (tmp_path / "ignore.txt").write_text("ignore me", encoding="utf-8")

    run_import(tmp_path, conn, cur, tmp_path)

    cur.execute("SELECT person_id, cancer FROM lookup.calculated_dx_data ORDER BY person_id")
    assert cur.fetchall() == [("p1", "B"), ("p2", "M")]


def test_top_level_patient_array_is_accepted(json_db, tmp_path: Path) -> None:
    conn, cur = json_db
    payload = [
        {
            "PatientID": "p1",
            "Gender": "female",
            "CancerType": "BreastCancer",
            "AgeAtDiagnosis": 50,
        }
    ]

    run_import(payload, conn, cur, tmp_path)

    cur.execute("SELECT person_id, gender FROM lookup.calculated_patient_data")
    assert cur.fetchall() == [("p1", "female")]
    cur.execute("SELECT person_id, cancer, age_at_dx FROM lookup.calculated_dx_data")
    assert cur.fetchall() == [("p1", "B", 50)]


def test_invalid_values_become_null_unknown_labels_pass_through_and_missing_ids_are_skipped(
    json_db, tmp_path: Path
) -> None:
    conn, cur = json_db
    payload = {
        "patients": [
            {
                "PatientID": "p1",
                "DateOfBirth": "not-a-date",
                "CancerType": "UnknownCancer",
                "AgeAtDiagnosis": -1,
                "Ethnicity": "Hispanic",
            },
            {
                "PatientID": "p2",
                "DateOfBirth": "1965-12-31",
                "AgeAtDiagnosis": "n/a",
                "CancerType": "  melanoma  ",
            },
            {"Gender": "female"},
            "not-a-dict",
        ]
    }

    run_import(payload, conn, cur, tmp_path)

    cur.execute(
        "SELECT person_id, ethnicity, date_of_birth "
        "FROM lookup.calculated_patient_data ORDER BY person_id"
    )
    assert [
        (pid, eth, str(dob) if dob is not None else None) for pid, eth, dob in cur.fetchall()
    ] == [
        ("p1", "Hispanic", None),
        ("p2", None, "1965-12-31"),
    ]

    cur.execute(
        "SELECT person_id, cancer, age_at_dx FROM lookup.calculated_dx_data ORDER BY person_id"
    )
    assert cur.fetchall() == [("p1", "UnknownCancer", None), ("p2", "M", None)]


def test_missing_json_source_path_raises(json_db, tmp_path: Path) -> None:
    conn, cur = json_db
    with pytest.raises(FileNotFoundError):
        run_json_import(str(tmp_path / "missing.json"), conn, cur)


def test_invalid_patients_shape_raises(json_db, tmp_path: Path) -> None:
    conn, cur = json_db
    payload = {"patients": {"PatientID": "p1"}}
    json_path = tmp_path / "patients.json"
    json_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError):
        run_json_import(str(json_path), conn, cur)


def test_multiple_diagnoses_become_one_row_each(json_db, tmp_path: Path) -> None:
    conn, cur = json_db
    payload = {
        "patients": [
            {
                "PatientID": "p1",
                "Diagnoses": [
                    {"CancerType": "Lung", "AgeAtDiagnosis": 61, "DiagnosisDate": "2015-03-02"},
                    {"CancerType": "Prostate", "AgeAtDiagnosis": None, "DiagnosisDate": None},
                    {"CancerType": "Lung", "AgeAtDiagnosis": 61, "DiagnosisDate": "2015-03-02"},
                ],
            },
            {"PatientID": "p2", "Diagnoses": []},
        ]
    }

    run_import(payload, conn, cur, tmp_path)

    cur.execute(
        "SELECT person_id, cancer, age_at_dx, date::text, code, vocab "
        "FROM lookup.calculated_dx_data ORDER BY person_id, cancer"
    )
    assert cur.fetchall() == [
        ("p1", "Lung", 61, "2015-03-02", None, None),
        ("p1", "Prostate", None, None, None, None),
    ]
    cur.execute("SELECT person_id FROM lookup.calculated_patient_data ORDER BY person_id")
    assert cur.fetchall() == [("p1",), ("p2",)]


def test_legacy_single_diagnosis_still_supported(json_db, tmp_path: Path) -> None:
    conn, cur = json_db
    payload = {"patients": [{"PatientID": "p1", "CancerType": "Ovarian_Cancer", "AgeAtDiagnosis": 44}]}

    run_import(payload, conn, cur, tmp_path)

    cur.execute("SELECT person_id, cancer, age_at_dx FROM lookup.calculated_dx_data")
    assert cur.fetchall() == [("p1", "O", 44)]


def test_unknown_cancer_label_is_kept_as_cleaned_text(json_db, tmp_path: Path) -> None:
    conn, cur = json_db
    payload = {
        "patients": [
            {"PatientID": "p1", "Diagnoses": [{"CancerType": "  Glioblastoma "}]},
            {"PatientID": "p2", "Diagnoses": [{"CancerType": "unknown"}]},
        ]
    }

    run_import(payload, conn, cur, tmp_path)

    cur.execute("SELECT person_id, cancer FROM lookup.calculated_dx_data ORDER BY person_id")
    assert cur.fetchall() == [("p1", "Glioblastoma"), ("p2", None)]


def test_rerun_is_idempotent_and_replaces_a_patients_diagnoses(json_db, tmp_path: Path) -> None:
    conn, cur = json_db
    first = {
        "patients": [
            {
                "PatientID": "p1",
                "Diagnoses": [
                    {"CancerType": "Lung", "AgeAtDiagnosis": 60},
                    {"CancerType": "Liver", "AgeAtDiagnosis": 62},
                ],
            }
        ]
    }
    run_import(first, conn, cur, tmp_path)
    run_import(first, conn, cur, tmp_path)

    cur.execute("SELECT cancer, age_at_dx FROM lookup.calculated_dx_data ORDER BY cancer")
    assert cur.fetchall() == [("Liver", 62), ("Lung", 60)]

    second = {"patients": [{"PatientID": "p1", "Diagnoses": [{"CancerType": "Gastric"}]}]}
    run_import(second, conn, cur, tmp_path)

    cur.execute("SELECT cancer, age_at_dx FROM lookup.calculated_dx_data")
    assert cur.fetchall() == [("Gastric", None)]


def test_legacy_primary_key_table_is_migrated(json_db, tmp_path: Path) -> None:
    conn, cur = json_db
    cur.execute("CREATE SCHEMA IF NOT EXISTS lookup")
    cur.execute(
        "CREATE TABLE lookup.calculated_dx_data (person_id TEXT PRIMARY KEY, code TEXT, "
        "vocab TEXT, date DATE, cancer TEXT, age_at_dx INTEGER)"
    )
    conn.commit()
    payload = {
        "patients": [
            {"PatientID": "p1", "Diagnoses": [{"CancerType": "Lung"}, {"CancerType": "Liver"}]}
        ]
    }

    run_import(payload, conn, cur, tmp_path)

    cur.execute("SELECT cancer FROM lookup.calculated_dx_data ORDER BY cancer")
    assert cur.fetchall() == [("Liver",), ("Lung",)]
