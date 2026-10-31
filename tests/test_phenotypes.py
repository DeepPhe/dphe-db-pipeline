from __future__ import annotations

import zipfile
from pathlib import Path

import psycopg
import pytest

from dphe_db_pipeline.phenotypes import PhenotypesError, load_phenotypes
from tests.fixtures import make_run

SCHEMA = "pheno_test"


@pytest.fixture
def omop(omop_database_url: str):
    def clean() -> None:
        with psycopg.connect(omop_database_url, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")

    clean()
    yield omop_database_url
    clean()


def _schema_exists(url: str) -> bool:
    with psycopg.connect(url) as conn:
        return (
            conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (SCHEMA,)).fetchone()
            is not None
        )


def _bsv(root: Path, text: str, name: str = "DeepPhe_Table_x.bsv") -> None:
    out = root / "output"
    out.mkdir(parents=True, exist_ok=True)
    (out / name).write_text(text)


def _run(tmp: Path, name: str, text: str) -> Path:
    root = make_run(tmp, name, [900000001], decoys=True)
    _bsv(root, text)
    return root


def test_two_runs_load(omop: str, tmp_path: Path) -> None:
    a = make_run(tmp_path, "run-a", [900000001, 900000002], table_rows=["900000001|x", "900000002|"])
    b = make_run(tmp_path, "run-b", [900000001], table_rows=["900000001|a\\b"])
    result = load_phenotypes(omop, SCHEMA, [a, b])
    assert result.rows == 3 and result.patients == 2
    assert result.rows_per_run == {"run-a": 2, "run-b": 1}
    with psycopg.connect(omop) as conn:
        rows = conn.execute(
            f"SELECT patient_id, value FROM {SCHEMA}.patient_result ORDER BY row_id"
        ).fetchall()
        assert rows == [("900000001", "x"), ("900000002", ""), ("900000001", "a\\b")]
        prov = conn.execute(
            f"SELECT run, rows_for_patient, runs_for_patient FROM {SCHEMA}.row_provenance "
            "ORDER BY row_id"
        ).fetchall()
        assert prov[0] == ("run-a", 2, 2) and prov[2] == ("run-b", 2, 2)
        assert prov[1] == ("run-a", 1, 1)
        idx = dict(
            conn.execute(
                f"SELECT patient_id || run, has_table_row FROM {SCHEMA}.json_index"
            ).fetchall()
        )
        assert idx["900000001run-a"] is True
        # decoys (smoke, merged, attempt) are ignored
        runs = {r[0] for r in conn.execute(f"SELECT DISTINCT run FROM {SCHEMA}.json_index")}
        assert runs == {"run-a", "run-b"}
        total = conn.execute(f"SELECT count(*) FROM {SCHEMA}.patient_summary").fetchone()
        assert total == (2,)


@pytest.mark.parametrize(
    "text",
    [
        "PatientID|Value\n900000001\n",  # field count
        "PatientID|Value\nabc|x\n",  # non numeric id
        "PatientID|Value\n900000077|x\n",  # not in person
        "Other|Value\n900000001|x\n",  # first column
    ],
)
def test_bad_input_aborts_and_leaves_no_schema(omop: str, tmp_path: Path, text: str) -> None:
    root = _run(tmp_path, "r", text)
    with pytest.raises(PhenotypesError):
        load_phenotypes(omop, SCHEMA, [root])
    assert not _schema_exists(omop)


def test_header_mismatch_aborts(omop: str, tmp_path: Path) -> None:
    a = _run(tmp_path, "a", "PatientID|Value\n900000001|x\n")
    b = _run(tmp_path, "b", "PatientID|Other\n900000001|x\n")
    with pytest.raises(PhenotypesError, match="same header"):
        load_phenotypes(omop, SCHEMA, [a, b])
    assert not _schema_exists(omop)


def test_existing_schema_refuses(omop: str, tmp_path: Path) -> None:
    root = _run(tmp_path, "r", "PatientID|Value\n900000001|x\n")
    load_phenotypes(omop, SCHEMA, [root])
    with pytest.raises(PhenotypesError, match="already exists"):
        load_phenotypes(omop, SCHEMA, [root])


def test_bad_schema_name_refuses(omop: str, tmp_path: Path) -> None:
    root = _run(tmp_path, "r", "PatientID|Value\n900000001|x\n")
    with pytest.raises(PhenotypesError, match="schema name"):
        load_phenotypes(omop, "Bad-Name", [root])


def test_zip_with_two_entries_aborts(omop: str, tmp_path: Path) -> None:
    root = make_run(tmp_path, "r", [900000001])
    with zipfile.ZipFile(root / "output" / "DeepPhe_Table_y.bsv.zip", "w") as zf:
        zf.writestr("a.bsv", "PatientID|Value\n900000001|x\n")
        zf.writestr("b.bsv", "PatientID|Value\n900000001|x\n")
    with pytest.raises(PhenotypesError, match="exactly one"):
        load_phenotypes(omop, SCHEMA, [root])


def test_doc_count_column_gets_numeric_view(omop: str, tmp_path: Path) -> None:
    root = _run(tmp_path, "r", "PatientID|doc_count\n900000001|3\n900000001|4\n")
    load_phenotypes(omop, SCHEMA, [root])
    with psycopg.connect(omop) as conn:
        row = conn.execute(f"SELECT doc_count FROM {SCHEMA}.patient_summary").fetchone()
    assert row == (7,)


def test_rows_loaded_is_recorded_per_file(omop: str, tmp_path: Path) -> None:
    root = make_run(tmp_path, "run-a", [900000001], table_rows=["900000001|x", "900000001|y"])
    _bsv(root, "PatientID|Value\n900000001|z\n")
    load_phenotypes(omop, SCHEMA, [root])
    with psycopg.connect(omop) as conn:
        rows = dict(
            conn.execute(f"SELECT file, rows_loaded FROM {SCHEMA}.load_source").fetchall()
        )
    assert sorted(rows.values()) == [1, 2]
