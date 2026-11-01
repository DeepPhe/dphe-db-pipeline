from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from dphe_db_pipeline import verify as verify_module
from dphe_db_pipeline.extractor.regenerate_data_pipeline import run_regeneration
from dphe_db_pipeline.loader.stage1 import load_sources
from dphe_db_pipeline.omop import load_demographics
from dphe_db_pipeline.postgres import connect
from dphe_db_pipeline.runs import discover
from dphe_db_pipeline.state import step_status
from dphe_db_pipeline.verify import format_report, verify
from tests.fixtures import corrupt_one_doc, make_run


@pytest.fixture
def loaded(tmp_path: Path, pg_database_url: str, omop_database_url: str) -> str:
    root = make_run(
        tmp_path, "r", [900000001, 900000002, 900000003], note_names=True, doc_date="202601010101"
    )
    load_sources(pg_database_url, discover([root]), 1)
    load_demographics(pg_database_url, omop_database_url)
    run_regeneration(pg_database_url, tmp_path / "w")
    return pg_database_url


def _sql(url: str, *statements: str) -> None:
    with connect(url) as conn:
        for s in statements:
            conn.execute(s)
        conn.commit()


def _fixture_doc_count(root: Path) -> int:
    total = 0
    for run in discover([root]):
        for source in run.json_sources:
            with zipfile.ZipFile(source.path) as zf:
                total += sum(1 for n in zf.namelist() if n.endswith("_Doc.json"))
    return total


def test_clean_load_passes_and_records_state(loaded: str, tmp_path: Path) -> None:
    report = verify(loaded, expect_omop=True, record=True)
    assert report.ok, report.failures
    assert report.counts["patients"] == 3
    kinds = report.counts["files_by_kind"]
    expected_docs = _fixture_doc_count(tmp_path / "r")
    assert expected_docs > 0
    assert kinds["doc"] == expected_docs
    assert kinds["cancers"] == 3
    assert kinds["concepts"] == 3
    assert report.counts["doc_date_sample_checked"] > 0
    assert set(report.counts["patients_per_cancer_type"]) == {
        "Lung",
        "Prostate",
        "Breast",
        "Melanoma",
    }
    with connect(loaded) as conn:
        assert step_status(conn, "verify") == "ok"


def test_report_text_has_no_patient_id(loaded: str) -> None:
    text = format_report(verify(loaded, expect_omop=True))
    assert "9000000" not in text and ".json" not in text


TAMPERINGS: dict[str, tuple[list[str], str]] = {
    "missing_table": (["DROP TABLE deepphe.lookup_race_by_group"], "API tables are missing"),
    "empty_required": (["DELETE FROM deepphe.concepts_by_group"], "required tables are empty"),
    "summary_count": (
        ["DELETE FROM deepphe.patient_summaries WHERE patient_id = 0"],
        "patient_summaries count",
    ),
    "cardinality": (
        ["UPDATE deepphe.cancers_by_group SET num_patients = num_patients + 1"],
        "cardinality",
    ),
    "id_range": (
        [
            "DELETE FROM deepphe.patient_summaries WHERE patient_id = 2",
            "DELETE FROM deepphe.patient_id_mapping WHERE sequential_id = 0",
        ],
        "sequential id >= mapping size",
    ),
    "mapping_not_in_files": (
        ["INSERT INTO deepphe.patient_id_mapping (sequential_id, patient_id) VALUES (999, 'zz')"],
        "mapping ids are not patients",
    ),
    "omop_none_found": (["UPDATE lookup.omop_source SET found = 0"], "0 patients were found"),
    "accounting": (["UPDATE deepphe.load_sources SET entries = entries + 1"], "accounting"),
    "doc_date": (
        [
            'UPDATE deepphe.files SET content = convert_to(\'{"name":"x-20200115",'
            "\"date\":\"1\"}', 'UTF8'), encoding = 'raw' WHERE filename LIKE '%\\_Doc.json'"
        ],
        "sampled Docs",
    ),
    "doc_undecodable": (
        [
            "UPDATE deepphe.files SET content = decode('fffe', 'hex'), encoding = 'raw' "
            "WHERE filename LIKE '%\\_Doc.json'"
        ],
        "could not be decoded",
    ),
}


@pytest.mark.parametrize("case", sorted(TAMPERINGS))
def test_each_failure_condition_is_detected(loaded: str, case: str) -> None:
    statements, expected = TAMPERINGS[case]
    _sql(loaded, *statements)
    report = verify(loaded, expect_omop=True, record=True)
    assert not report.ok
    assert any(expected in f for f in report.failures), report.failures
    with connect(loaded) as conn:
        assert step_status(conn, "verify") == "failed"


def test_omop_expected_but_no_demographics_fails(loaded: str) -> None:
    _sql(loaded, "DELETE FROM deepphe.lookup_gender_by_group")
    report = verify(loaded, expect_omop=True)
    assert any("demographic lookup tables are empty" in f for f in report.failures)


def test_verify_is_read_only_and_creates_nothing(loaded: str) -> None:
    def tables() -> set[tuple[str, str]]:
        with connect(loaded) as conn:
            return {
                (r[0], r[1])
                for r in conn.execute(
                    "SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n "
                    "ON n.oid = c.relnamespace WHERE c.relkind IN ('r', 'p') "
                    "AND n.nspname NOT IN ('pg_catalog', 'information_schema')"
                )
            }

    _sql(loaded, "DROP TABLE IF EXISTS deepphe.load_state")
    before = tables()
    verify(loaded, expect_omop=True)
    assert tables() == before
    assert ("deepphe", "load_state") not in before


@pytest.mark.parametrize("bad", [b"\xff\xfe not utf-8", b"[1, 2]"])
def test_undecodable_doc_at_load_fails_without_the_sample(
    tmp_path: Path,
    pg_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    bad: bytes,
) -> None:
    root = make_run(tmp_path, "r", [900000001], note_names=True, doc_date="202601010101")
    corrupt_one_doc(root, bad)
    load_sources(pg_database_url, discover([root]), 1)
    monkeypatch.setattr(verify_module, "_check_doc_dates", lambda *a, **k: None)
    report = verify(pg_database_url)
    assert report.counts["doc_dates"]["undecodable"] == 1
    assert "1 Docs could not be decoded at load" in report.failures
    assert "9000000" not in format_report(report)
