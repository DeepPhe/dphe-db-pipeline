#!/usr/bin/env python3
"""
End-to-end pipeline test using bundled test fixtures.

Stage 1: Load tests/resources/JSON_000000001.json.zip into PostgreSQL.
Stage 2: Import bundled example OMOP demographics JSON into lookup tables.
Stage 3: Run the extractor pipeline against PostgreSQL.

The Stage 3 extractor writes intermediate CSVs to a temporary data directory,
then imports the results back into deepphe_test.
"""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from dphe_db_pipeline.extractor.lookup_summary_tables import LOOKUP_SUMMARY_TABLE_NAMES
from dphe_db_pipeline.postgres import connect

_REPO_ROOT = Path(__file__).resolve().parent.parent
_TEST_FIXTURES_DIR = _REPO_ROOT / "tests" / "resources"
_ZIP = _TEST_FIXTURES_DIR / "JSON_000000001.json.zip"
_DEMOGRAPHICS = (
    _REPO_ROOT
    / "src"
    / "dphe_db_pipeline"
    / "resources"
    / "example"
    / "omop_data"
    / "patient_demographics.json"
)


@pytest.fixture(autouse=True)
def _require_fixtures():
    if not _ZIP.exists():
        pytest.skip(f"Test fixture not found: {_ZIP}")
    if not _DEMOGRAPHICS.exists():
        pytest.skip(f"Test fixture not found: {_DEMOGRAPHICS}")


def test_full_pipeline(tmp_path, pg_database_url: str):
    data_dir = tmp_path / "extraction_data"

    # ------------------------------------------------------------------
    # Stage 1: load raw DeepPhe zip into PostgreSQL
    # ------------------------------------------------------------------
    from dphe_db_pipeline.loader.load_to_postgres import load_files_to_db

    loaded, errors = load_files_to_db(
        input_dir=str(tmp_path),
        database_url=pg_database_url,
        zip_file=str(_ZIP),
    )

    assert errors == 0, f"Stage 1: {errors} file(s) failed to load"
    assert loaded > 0, "Stage 1: no files were loaded from the zip"

    conn = connect(pg_database_url)
    persisted_files = conn.execute("SELECT COUNT(*) FROM deepphe.files").fetchone()[0]
    # Timestamped DeepPhe document entries are normalized to stable filenames, so
    # multiple input ZIP entries can intentionally replace the same files row.
    assert 0 < persisted_files <= loaded
    conn.close()

    # ------------------------------------------------------------------
    # Stage 2: import patient demographics (JSON mode) into deepphe_test
    # ------------------------------------------------------------------
    from dphe_db_pipeline.omop_importer.run import _open_postgres
    from dphe_db_pipeline.omop_importer.source.json_demographics_processor import run_json_import

    conn = _open_postgres(pg_database_url)
    cursor = conn.cursor()
    run_json_import(str(_DEMOGRAPHICS), conn, cursor)
    cursor.close()
    conn.close()

    conn = connect(pg_database_url)
    tables = {
        r[0]
        for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'lookup'"
        )
    }
    pt_count = conn.execute("SELECT COUNT(*) FROM lookup.calculated_patient_data").fetchone()[0]
    dx_count = conn.execute("SELECT COUNT(*) FROM lookup.calculated_dx_data").fetchone()[0]
    conn.close()

    assert "calculated_patient_data" in tables, "Stage 2: calculated_patient_data missing"
    assert "calculated_dx_data" in tables, "Stage 2: calculated_dx_data missing"
    assert pt_count > 0, "Stage 2: CALCULATED_PATIENT_DATA is empty"
    assert dx_count > 0, "Stage 2: CALCULATED_DX_DATA is empty"

    # ------------------------------------------------------------------
    # Stage 3: run the extractor pipeline
    # Lookup summary bitmap tables and NLP blobs live in separate schemas in one database.
    # ------------------------------------------------------------------
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "dphe_db_pipeline.extractor.regenerate_data_pipeline",
            "--database-url",
            pg_database_url,
            "--data-dir",
            str(data_dir),
        ],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, (
        f"Stage 3 failed (exit {result.returncode}):\n"
        f"--- stdout ---\n{result.stdout}\n"
        f"--- stderr ---\n{result.stderr}"
    )

    # Core grouped tables and patient summaries must be in deepphe_test.
    # attributes_by_group is only created when attribute data exists in the source.
    conn = connect(pg_database_url)
    tables = {
        r[0]
        for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'deepphe'"
        )
    }
    lookup_summary_counts = {
        name: conn.execute(f"SELECT COUNT(*) FROM deepphe.{name}").fetchone()[0]
        for name in LOOKUP_SUMMARY_TABLE_NAMES
        if name in tables
    }
    conn.close()
    for table in ("concepts_by_group", "cancers_by_group", "tumors_by_group", "patient_summaries"):
        assert table in tables, f"Stage 3: expected table {table!r} missing from deepphe"
    for table in LOOKUP_SUMMARY_TABLE_NAMES:
        assert table in tables, f"Stage 3: expected table {table!r} missing from deepphe"
        assert lookup_summary_counts[table] > 0, f"Stage 3: expected table {table!r} to have rows"

    # Patient summaries JSONL must exist and be non-empty
    summaries_path = data_dir / "patient_summaries.jsonl"
    assert summaries_path.exists(), f"Stage 3: {summaries_path} was not written"
    lines = [ln for ln in summaries_path.read_text().splitlines() if ln.strip()]
    assert len(lines) > 0, "Stage 3: patient_summaries.jsonl is empty"

    # Spot-check: every line must be valid JSON with a patient_id
    for line in lines:
        record = json.loads(line)
        assert "patient_id" in record, f"Summary record missing patient_id: {line[:120]}"


def test_default_example_uses_bundled_omop_demographics():
    from dphe_db_pipeline.paths import DEFAULT_OMOP_DEMOGRAPHICS
    from dphe_db_pipeline.pipeline import _apply_default_example_omop, build_parser

    args = build_parser().parse_args([])
    assert args.demographics is None
    assert args.source_type is None

    _apply_default_example_omop(args)

    assert args.demographics == DEFAULT_OMOP_DEMOGRAPHICS
    assert args.source_type == "json"


def test_source_dir_prevents_bundled_omop_demographics():
    from dphe_db_pipeline.pipeline import _apply_default_example_omop, build_parser

    args = build_parser().parse_args(["--source-dir", "/tmp/source-csvs"])

    _apply_default_example_omop(args)

    assert args.demographics is None
    assert args.source_type is None


def test_run_importer_threads_source_dir():
    from dphe_db_pipeline.pipeline import _run_importer

    config = Path("/tmp/omop-config.js")
    database_url = "postgresql://example"
    source_dir = Path("/tmp/source-csvs")

    with patch("dphe_db_pipeline.pipeline.run_omop_import") as mock_run:
        _run_importer(
            config=config,
            source_type="csv",
            database_url=database_url,
            source_dir=source_dir,
            demographics=None,
        )

    mock_run.assert_called_once_with(
        config,
        source_type="csv",
        database_url=database_url,
        source_dir=source_dir,
        json_source_path=None,
    )


def test_pipeline_csv_without_source_dir_errors_before_running(tmp_path):
    from dphe_db_pipeline import pipeline

    with (
        patch.dict("os.environ", {}, clear=True),
        patch("sys.argv", ["dphe-pipeline", "--input-dir", str(tmp_path)]),
    ):
        with pytest.raises(SystemExit) as exc_info:
            pipeline.main()

    assert exc_info.value.code == 2
