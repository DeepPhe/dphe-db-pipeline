from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg import conninfo

from dphe_db_pipeline import load as load_module
from dphe_db_pipeline.cli import main
from dphe_db_pipeline.extractor.lookup_summary_tables import LOOKUP_SUMMARY_TABLE_NAMES
from dphe_db_pipeline.postgres import connect
from dphe_db_pipeline.verify import API_TABLES
from tests.fixtures import corrupt_one_doc, make_run
from tests.test_extractor_stage3 import _snapshot

P1, P2, P3 = 900000001, 900000002, 900000003


def _url(base: str, dbname: str) -> str:
    params = dict(conninfo.conninfo_to_dict(base))
    params["dbname"] = dbname
    return conninfo.make_conninfo(**params)


def _drop_db(base: str, dbname: str) -> None:
    params = dict(conninfo.conninfo_to_dict(base))
    params["dbname"] = "postgres"
    with psycopg.connect(conninfo.make_conninfo(**params), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')


@pytest.fixture
def new_db(pg_database_url: str):
    names = ["dphe_test_load_a", "dphe_test_load_b"]
    for n in names:
        _drop_db(pg_database_url, n)
    yield lambda i=0: _url(pg_database_url, names[i])
    for n in names:
        _drop_db(pg_database_url, n)


def _runs(tmp_path: Path) -> list[Path]:
    return [make_run(tmp_path, "a", [P1, P2]), make_run(tmp_path, "b", [P2, P3])]


def _load(url: str, runs: list[Path], work: Path, *extra: str) -> int:
    return main(["load", "--db", url, "--runs", *map(str, runs), "--work-dir", str(work), *extra])


def _omop_counts(url: str) -> list[int]:
    with psycopg.connect(url) as conn:
        return [
            conn.execute(f"SELECT count(*) FROM cdm.{t}").fetchone()[0]
            for t in ("person", "concept", "condition_occurrence")
        ]


def test_load_creates_database_and_refuses_second_run(
    tmp_path: Path, new_db, omop_database_url: str
) -> None:
    before = _omop_counts(omop_database_url)
    runs = _runs(tmp_path)
    assert _load(new_db(), runs, tmp_path / "w", "--omop", omop_database_url) == 0
    with connect(new_db()) as conn:
        for table in (*API_TABLES, "load_sources", "load_conflicts", "load_state"):
            assert conn.execute("SELECT to_regclass(%s)", (f"deepphe.{table}",)).fetchone()[0]
        statuses = dict(conn.execute("SELECT step, status FROM deepphe.load_state").fetchall())
        assert set(statuses.values()) == {"ok"}
        assert {"preflight", "stage1", "demographics", "stage3", "verify"} <= set(statuses)
        # the decoys (smoke, merged, attempt zips) were not loaded
        assert conn.execute("SELECT count(*) FROM deepphe.load_sources").fetchone()[0] == 4
        assert conn.execute("SELECT count(*) FROM deepphe.load_conflicts").fetchone()[0] > 0
    assert _load(new_db(), runs, tmp_path / "w2", "--omop", omop_database_url) == 1
    assert _omop_counts(omop_database_url) == before


def test_resume_after_stage3_failure_matches_clean_load(
    tmp_path: Path, new_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = _runs(tmp_path)
    real = load_module.run_regeneration

    def boom(*a, **k):
        raise RuntimeError("forced")

    monkeypatch.setattr(load_module, "run_regeneration", boom)
    assert _load(new_db(0), runs, tmp_path / "w") == 1
    with connect(new_db(0)) as conn:
        statuses = dict(conn.execute("SELECT step, status FROM deepphe.load_state").fetchall())
    assert statuses["stage1"] == "ok" and statuses["stage3"] == "failed"

    monkeypatch.setattr(load_module, "run_regeneration", real)
    assert _load(new_db(0), runs, tmp_path / "w") == 1  # refuses without --resume
    assert _load(new_db(0), runs, tmp_path / "w", "--resume") == 0
    assert _load(new_db(1), runs, tmp_path / "w2") == 0
    assert _snapshot(new_db(0)) == _snapshot(new_db(1))
    with connect(new_db(0)) as a, connect(new_db(1)) as b:
        q = "SELECT filename, content FROM deepphe.files ORDER BY filename"
        assert [tuple(r) for r in a.execute(q)] == [tuple(r) for r in b.execute(q)]


def test_resume_with_different_inputs_refuses(
    tmp_path: Path, new_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = _runs(tmp_path)
    monkeypatch.setattr(load_module, "run_regeneration", lambda *a, **k: 1 / 0)
    assert _load(new_db(), runs, tmp_path / "w") == 1
    other = [make_run(tmp_path, "c", [P1])]
    assert _load(new_db(), other, tmp_path / "w", "--resume") == 1


def test_target_with_cdm_schema_refuses(tmp_path: Path, pg_database_url: str) -> None:
    with connect(pg_database_url) as conn:
        conn.execute("CREATE SCHEMA IF NOT EXISTS cdm")
        conn.commit()
    try:
        assert _load(pg_database_url, _runs(tmp_path), tmp_path / "w") == 1
    finally:
        with connect(pg_database_url) as conn:
            conn.execute("DROP SCHEMA IF EXISTS cdm CASCADE")
            conn.commit()


def test_existing_empty_target_is_accepted(tmp_path: Path, pg_database_url: str, new_db) -> None:
    params = dict(conninfo.conninfo_to_dict(pg_database_url))
    params["dbname"] = "postgres"
    with psycopg.connect(conninfo.make_conninfo(**params), autocommit=True) as conn:
        conn.execute('CREATE DATABASE "dphe_test_load_a"')
    assert _load(new_db(), _runs(tmp_path), tmp_path / "w") == 0


def test_db_equal_to_omop_refuses(tmp_path: Path, omop_database_url: str) -> None:
    rc = _load(omop_database_url, _runs(tmp_path), tmp_path / "w", "--omop", omop_database_url)
    assert rc == 1


def test_work_dir_too_small_refuses(
    tmp_path: Path, new_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        load_module.shutil, "disk_usage", lambda p: SimpleNamespace(total=1, used=1, free=1)
    )
    assert _load(new_db(), _runs(tmp_path), tmp_path / "w") == 1
    with psycopg.connect(_url(new_db(), "postgres")) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = 'dphe_test_load_a'"
        ).fetchone()
    assert exists is None  # preflight writes nothing


def test_example_loads_without_omop(tmp_path: Path, new_db) -> None:
    assert main(["load", "--db", new_db(), "--example", "--work-dir", str(tmp_path / "w")]) == 0
    with connect(new_db()) as conn:
        for t in LOOKUP_SUMMARY_TABLE_NAMES:
            assert conn.execute("SELECT to_regclass(%s)", (f"deepphe.{t}",)).fetchone()[0]
        assert conn.execute("SELECT count(*) FROM deepphe.patient_id_mapping").fetchone()[0] > 0


def test_resume_on_v1_shaped_database_refuses_and_creates_nothing(tmp_path: Path, new_db) -> None:
    params = dict(conninfo.conninfo_to_dict(new_db()))
    params["dbname"] = "postgres"
    with psycopg.connect(conninfo.make_conninfo(**params), autocommit=True) as conn:
        conn.execute('CREATE DATABASE "dphe_test_load_a"')
    with psycopg.connect(new_db()) as conn:
        conn.execute("CREATE SCHEMA deepphe")
        conn.execute("CREATE TABLE deepphe.files (filename text PRIMARY KEY)")
        conn.commit()
    assert _load(new_db(), _runs(tmp_path), tmp_path / "w", "--resume") == 1
    with psycopg.connect(new_db()) as conn:
        assert conn.execute("SELECT to_regclass('deepphe.load_state')").fetchone()[0] is None
        assert (
            conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = 'lookup'").fetchone() is None
        )


def test_corrupt_concepts_file_fails_stage3_with_counts_only(
    tmp_path: Path, new_db, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real = load_module.load_sources

    def load_then_corrupt(url, *a, **k):
        result = real(url, *a, **k)
        with connect(url) as conn:
            conn.execute(
                "UPDATE deepphe.files SET content = %s, encoding = 'raw' WHERE filename = "
                "(SELECT min(filename) FROM deepphe.files WHERE filename LIKE '%%\\_Concepts.json')",
                (b"{not json",),
            )
            conn.commit()
        return result

    monkeypatch.setattr(load_module, "load_sources", load_then_corrupt)
    caplog.set_level("INFO")
    assert _load(new_db(), _runs(tmp_path), tmp_path / "w") == 1
    with connect(new_db()) as conn:
        statuses = dict(conn.execute("SELECT step, status FROM deepphe.load_state").fetchall())
        message = conn.execute(
            "SELECT detail->>'message' FROM deepphe.load_state WHERE step = 'stage3'"
        ).fetchone()[0]
    assert statuses["stage3"] == "failed"
    assert "concept files skipped 1" in message
    assert "9000000" not in caplog.text and "9000000" not in message
    assert "concept files skipped 1" in caplog.text


def test_preflight_prescan_uses_the_stage1_default_workers(
    tmp_path: Path, new_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []
    real = load_module.prescan

    def spy(sources, processes=1):
        seen.append(processes)
        return real(sources, processes)

    monkeypatch.setattr(load_module, "prescan", spy)
    assert _load(new_db(), _runs(tmp_path), tmp_path / "w") == 0
    assert seen == [load_module.default_workers(None)]
    assert seen[0] > 1


def test_resume_with_different_cancer_types_refuses(
    tmp_path: Path, new_db, omop_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = _runs(tmp_path)
    real = load_module.run_regeneration
    monkeypatch.setattr(load_module, "run_regeneration", lambda *a, **k: 1 / 0)
    args = ("--omop", omop_database_url)
    assert _load(new_db(), runs, tmp_path / "w", *args, "--cancer-types", "Lung,Prostate") == 1
    monkeypatch.setattr(load_module, "run_regeneration", real)
    assert _load(new_db(), runs, tmp_path / "w", *args, "--cancer-types", "Lung", "--resume") == 1
    with connect(new_db()) as conn:
        statuses = dict(conn.execute("SELECT step, status FROM deepphe.load_state").fetchall())
    assert statuses["stage3"] == "failed"  # the refused resume changed nothing
    ok = _load(new_db(), runs, tmp_path / "w", *args, "--cancer-types", "Lung,Prostate", "--resume")
    assert ok == 0


def test_resume_refusal_names_only_the_differing_key(
    tmp_path: Path,
    new_db,
    omop_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    runs = _runs(tmp_path)
    monkeypatch.setattr(load_module, "run_regeneration", lambda *a, **k: 1 / 0)
    args = ("--omop", omop_database_url)
    assert _load(new_db(), runs, tmp_path / "w", *args, "--cancer-types", "Lung,Prostate") == 1
    caplog.clear()
    assert _load(new_db(), runs, tmp_path / "w", *args, "--cancer-types", "Lung", "--resume") == 1
    text = " ".join(r.getMessage() for r in caplog.records if "--resume" in r.getMessage())
    assert "differ from the interrupted load in: cancer_types." in text
    for other in ("runs", "sources", "bytes", "omop"):
        assert other not in text.split("in:")[1]


def test_omop_identity_normalizes_default_port() -> None:
    a = load_module._omop_identity("postgresql://u:p@localhost/OMOP", "cdm")
    b = load_module._omop_identity("postgresql://u:p@localhost:5432/OMOP", "cdm")
    assert a == b


def _stage3_status(url: str) -> str:
    with connect(url) as conn:
        return conn.execute(
            "SELECT status FROM deepphe.load_state WHERE step = 'stage3'"
        ).fetchone()[0]


def test_bitmap_failure_fails_stage3_and_commits_no_empty_bitmap(
    tmp_path: Path, new_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dphe_db_pipeline.extractor import import_parsed_data as ipd

    def broken_bitmap(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(ipd, "BitMap", broken_bitmap)
    assert _load(new_db(), _runs(tmp_path), tmp_path / "w") == 1
    assert _stage3_status(new_db()) == "failed"
    with connect(new_db()) as conn:
        for table in ("concepts_by_group", "cancers_by_group", "tumors_by_group"):
            exists = conn.execute("SELECT to_regclass(%s)", (f"deepphe.{table}",)).fetchone()[0]
            if exists:
                assert (
                    conn.execute(
                        f"SELECT count(*) FROM deepphe.{table} WHERE length(patient_bitmap) = 0"
                    ).fetchone()[0]
                    == 0
                )


def test_unreadable_attributes_csv_fails_stage3_instead_of_empty_table(
    tmp_path: Path, new_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dphe_db_pipeline.extractor import import_parsed_data as ipd

    real = ipd.csv.DictReader

    def failing_reader(f, *a, **k):
        if f.name.endswith("attributes_by_group.csv"):
            raise OSError("unreadable")
        return real(f, *a, **k)

    monkeypatch.setattr(ipd.csv, "DictReader", failing_reader)
    assert _load(new_db(), _runs(tmp_path), tmp_path / "w") == 1
    assert _stage3_status(new_db()) == "failed"
    with connect(new_db()) as conn:
        assert (
            conn.execute("SELECT to_regclass('deepphe.attributes_by_group')").fetchone()[0] is None
        )


@pytest.mark.parametrize("target", ["build_patient_summary", "load_demographics"])
def test_summary_input_failure_fails_stage3(
    tmp_path: Path, new_db, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    from dphe_db_pipeline.extractor import generate_patient_summaries as gps

    def broken(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(gps, target, broken)
    assert _load(new_db(), _runs(tmp_path), tmp_path / "w") == 1
    assert _stage3_status(new_db()) == "failed"


def test_load_with_undecodable_doc_exits_1_and_stores_everything(
    tmp_path: Path, new_db, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_run(tmp_path, "a", [P1])
    clean = make_run(tmp_path, "c", [P1])
    corrupt_one_doc(root)
    assert _load(new_db(0), [clean], tmp_path / "w0") == 0
    capsys.readouterr()
    assert _load(new_db(1), [root], tmp_path / "w1") == 1
    out = capsys.readouterr()
    text = out.out + out.err
    assert "1 Docs could not be decoded at load" in text
    assert "9000000" not in text and ".json" not in text
    with connect(new_db(0)) as a, connect(new_db(1)) as b:
        count = "SELECT count(*) FROM deepphe.files"
        assert a.execute(count).fetchone()[0] == b.execute(count).fetchone()[0]
