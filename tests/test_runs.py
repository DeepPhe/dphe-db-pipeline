from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from dphe_db_pipeline.runs import RunDiscoveryError, discover
from tests.fixtures import PATIENT_IDS, make_run

PIDS = [900000001, 900000002, 900000003]


def _all_paths(runs) -> list[Path]:
    return [s.path for run in runs for s in run.json_sources]


@pytest.mark.parametrize("layout", ["deep", "flat"])
def test_zip_layouts_found_and_decoys_ignored(tmp_path: Path, layout: str) -> None:
    root = make_run(tmp_path, "r1", PIDS, layout=layout, table_rows=["1|a"])
    (run,) = discover([root])
    assert len(run.json_sources) == 3
    assert all(s.kind == "zip" for s in run.json_sources)
    for path in _all_paths([run]):
        rel = path.relative_to(root).as_posix()
        assert "smoke" not in rel and ".attempt_" not in rel
    assert [t.name for t in run.table_files] == ["DeepPhe_Table_Protocol_x.bsv.zip"]


def test_loose_layout_is_one_dir_source(tmp_path: Path) -> None:
    root = make_run(tmp_path, "r1", PIDS, layout="loose")
    (run,) = discover([root])
    assert len(run.json_sources) == 1
    assert run.json_sources[0].kind == "dir"
    assert run.json_sources[0].path == root


def test_deep_run_never_returns_smoke_or_merged(tmp_path: Path) -> None:
    root = make_run(tmp_path, "r1", PIDS, decoys=True)
    (run,) = discover([root])
    assert (root / "smoke").exists() and (root / "output_merged").exists()
    assert run.table_files == []
    assert all("smoke" not in str(p) for p in _all_paths([run]))


def test_rank_follows_run_order_then_path(tmp_path: Path) -> None:
    a = make_run(tmp_path, "a", PIDS)
    b = make_run(tmp_path, "b", PIDS[:2])
    runs = discover([b, a])
    ranks = [(s.run_label, s.rank) for run in runs for s in run.json_sources]
    assert ranks == [("b", 0), ("b", 1), ("a", 2), ("a", 3), ("a", 4)]
    for run in runs:
        rel = [s.relative_path for s in run.json_sources]
        assert rel == sorted(rel)


def test_zips_and_loose_files_together_is_an_error(tmp_path: Path) -> None:
    root = make_run(tmp_path, "r1", PIDS, layout="deep")
    (root / "output" / "extra.json").write_text("{}")
    with pytest.raises(RunDiscoveryError, match="both"):
        discover([root])


def test_empty_run_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    with pytest.raises(RunDiscoveryError, match="no DeepPhe"):
        discover([tmp_path / "empty"])


def test_missing_run_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(RunDiscoveryError, match="not a readable"):
        discover([tmp_path / "nope"])


def test_duplicate_label_is_an_error(tmp_path: Path) -> None:
    a = make_run(tmp_path / "x", "same", PIDS[:1])
    b = make_run(tmp_path / "y", "same", PIDS[:1])
    with pytest.raises(RunDiscoveryError, match="same folder name"):
        discover([a, b])


def test_fixture_zip_contents_use_numeric_ids(tmp_path: Path) -> None:
    root = make_run(tmp_path, "r1", [PATIENT_IDS["patient_X"]], decoys=False)
    (run,) = discover([root])
    with zipfile.ZipFile(run.json_sources[0].path) as zf:
        names = zf.namelist()
    assert f"{PATIENT_IDS['patient_X']}.json" in names
    assert not any("patient_X" in n for n in names)
