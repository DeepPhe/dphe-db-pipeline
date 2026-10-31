from __future__ import annotations

from pathlib import Path

import pytest

from dphe_db_pipeline.loader.stage1 import patient_id_of, prescan
from dphe_db_pipeline.runs import discover
from tests.fixtures import _write_zip, make_run


@pytest.mark.parametrize(
    ("name", "pid"),
    [
        ("123.json", "123"),
        ("dir/123_Cancers.json", "123"),
        ("123_Concepts.json", "123"),
        ("123_20240101120000_D_7_Doc.json", "123"),
        ("123_Doc.json", None),
        ("notes.txt", None),
    ],
)
def test_patient_id_of(name: str, pid: str | None) -> None:
    assert patient_id_of(name) == pid


def test_patient_in_two_runs_is_multi_source(tmp_path: Path) -> None:
    a = make_run(tmp_path, "a", [900000001, 900000002])
    b = make_run(tmp_path, "b", [900000002, 900000003])
    runs = discover([a, b])
    scan = prescan([s for r in runs for s in r.json_sources], processes=2)
    assert scan.multi_source_pids() == {"900000002"}


def test_doc_and_patient_json_in_different_zips_is_multi_source(tmp_path: Path) -> None:
    z1 = tmp_path / "r" / "json_000000001.json.zip"
    z2 = tmp_path / "r" / "json_000000002.json.zip"
    _write_zip(z1, [("55_20240101120000_D_1_Doc.json", b"{}")])
    _write_zip(z2, [("55.json", b"{}"), ("66.json", b"{}")])
    (run,) = discover([tmp_path / "r"])
    scan = prescan(run.json_sources)
    assert scan.multi_source_pids() == {"55"}


def test_os_junk_ignored_and_keys_tracked(tmp_path: Path) -> None:
    z1 = tmp_path / "r" / "json_000000001.json.zip"
    z2 = tmp_path / "r" / "json_000000002.json.zip"
    entries = [(".DS_Store", b""), ("__MACOSX/x.json", b""), ("meta.txt", b"1")]
    _write_zip(z1, entries)
    _write_zip(z2, [("meta.txt", b"2")])
    (run,) = discover([tmp_path / "r"])
    scan = prescan(run.json_sources)
    assert scan.pid_sources == {}
    assert scan.multi_source_keys() == {"meta.txt"}
    assert scan.entries == {0: 1, 1: 1}


def test_ranks_stable_and_loose_dir_source(tmp_path: Path) -> None:
    root = make_run(tmp_path, "l", [900000001, 900000002], layout="loose")
    (run,) = discover([root])
    scan = prescan(run.json_sources)
    assert set(scan.pid_sources) == {"900000001", "900000002"}
    assert all(r == {0} for r in scan.pid_sources.values())
    again = prescan(run.json_sources)
    assert again.pid_sources == scan.pid_sources
