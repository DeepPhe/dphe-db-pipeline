from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from dphe_db_pipeline.extractor.stored_content import decode_stored_content
from dphe_db_pipeline.loader.stage1 import Stage1Error, load_sources
from dphe_db_pipeline.postgres import connect
from dphe_db_pipeline.runs import discover
from tests.fixtures import _write_zip, make_run

P1, P2, P3 = 900000001, 900000002, 900000003


def _files(url: str) -> dict[str, bytes]:
    with connect(url) as conn:
        rows = conn.execute("SELECT filename, content, encoding FROM deepphe.files").fetchall()
    out = {}
    for r in rows:
        body = decode_stored_content(bytes(r[1]), r[2])
        out[r[0]] = body.encode() if isinstance(body, str) else body
    return out


def _raw_files(url: str) -> dict[str, tuple[bytes, str]]:
    with connect(url) as conn:
        rows = conn.execute("SELECT filename, content, encoding FROM deepphe.files").fetchall()
    return {r[0]: (bytes(r[1]), r[2]) for r in rows}


def _load(url: str, roots: list[Path], processes: int = 1):
    return load_sources(url, discover(roots), processes)


def _cancers(files: dict[str, bytes], pid: int) -> bytes:
    return files[f"{pid}_Cancers.json"]


def test_later_run_wins_and_reverse(tmp_path: Path, pg_database_url: str) -> None:
    a = make_run(tmp_path, "a", [P1, P2], doc_date="202601010101")
    b = make_run(tmp_path, "b", [P2, P3], doc_date="202602020202")
    # make run b's content for P2 differ
    zb = b / "output" / "1_000" / "json_000000001.json.zip"  # not the same-named decoy
    _write_zip(zb, [(f"{P2}_Cancers.json", b'{"from":"b"}')])
    _load(pg_database_url, [a, b])
    assert _cancers(_files(pg_database_url), P2) == b'{"from":"b"}'

    with connect(pg_database_url) as conn:
        conn.execute("DROP SCHEMA deepphe CASCADE")
        conn.commit()
    _load(pg_database_url, [b, a])
    assert _cancers(_files(pg_database_url), P2) != b'{"from":"b"}'


def test_later_zip_path_wins_inside_run(tmp_path: Path, pg_database_url: str) -> None:
    root = make_run(tmp_path, "r", [P1], decoys=False)
    out = root / "output"
    _write_zip(
        out / "1_000" / "json_000000009.json.zip", [(f"{P1}_Cancers.json", b'{"v":"first"}')]
    )
    _write_zip(
        out / "1_001" / "json_000000001.json.zip", [(f"{P1}_Cancers.json", b'{"v":"later"}')]
    )
    _load(pg_database_url, [root], processes=2)
    assert _cancers(_files(pg_database_url), P1) == b'{"v":"later"}'


def test_conflicts_distinct_contents_and_accounting(tmp_path: Path, pg_database_url: str) -> None:
    a = make_run(tmp_path, "a", [P1], decoys=False)
    b = make_run(tmp_path, "b", [P1], decoys=False)
    zb = next((b / "output").rglob("*.zip"))
    entries = []
    import zipfile

    with zipfile.ZipFile(zb) as zf:
        for n in zf.namelist():
            data = b'{"x":1}' if n.endswith("_Cancers.json") else zf.read(n)
            entries.append((n, data))
    _write_zip(zb, entries)
    result = _load(pg_database_url, [a, b])
    assert result.conflicts > 0 and result.conflicts_differing == 1
    with connect(pg_database_url) as conn:
        rows = dict(
            conn.execute(
                "SELECT filename, distinct_contents FROM deepphe.load_conflicts"
            ).fetchall()
        )
        assert rows[f"{P1}_Cancers.json"] == 2
        assert rows[f"{P1}_Concepts.json"] == 1
        stage = conn.execute("SELECT to_regclass('deepphe.load_multi_stage')").fetchone()[0]
        assert stage is None
    assert (
        result.files_rows == result.entries - result.staged_superseded - result.intra_source_dupes
    )


def test_duplicate_inside_zip_counted(tmp_path: Path, pg_database_url: str) -> None:
    root = tmp_path / "r"
    _write_zip(
        root / "json_000000001.json.zip",
        [("5.json", b'{"a":1}'), ("sub/5.json", b'{"a":2}')],
    )
    result = _load(pg_database_url, [root])
    assert result.intra_source_dupes == 1
    assert _files(pg_database_url)["5.json"] == b'{"a":2}'
    with connect(pg_database_url) as conn:
        row = conn.execute(
            "SELECT candidates, distinct_contents FROM deepphe.load_conflicts"
        ).fetchone()
        assert row == (2, 2)


def test_doc_dates_fixed_at_load(tmp_path: Path, pg_database_url: str) -> None:
    root = make_run(tmp_path, "r", [P1], note_names=True, doc_date="202601010101")
    _load(pg_database_url, [root])
    files = _files(pg_database_url)
    docs = {k: v for k, v in files.items() if k.endswith("_Doc.json")}
    assert docs
    assert len(docs) > 1
    expected = {}
    for key, body in docs.items():
        doc = json.loads(body)
        expected[key] = doc["name"].rsplit("-", 1)[1] + "0000"
        assert doc["date"] == expected[key]
    assert len(set(expected.values())) > 1  # each Doc has its own date
    with connect(pg_database_url) as conn:
        audit = conn.execute(
            "SELECT filename, old_date, new_date FROM deepphe.doc_date_fix"
        ).fetchall()
        assert {r[0] for r in audit} == set(docs)
        assert {r[1] for r in audit} == {"202601010101"}
        assert {r[0]: r[2] for r in audit} == expected


def test_patient_split_across_runs_with_disjoint_docs(
    tmp_path: Path, pg_database_url: str
) -> None:
    """BOM's case: only the 3 patient-level keys conflict; every Doc is stored."""
    a = make_run(tmp_path, "a", [P1], decoys=False, note_names=True, note_offset=0)
    b = make_run(tmp_path, "b", [P1], decoys=False, note_names=True, note_offset=100)
    _load(pg_database_url, [a, b])
    with connect(pg_database_url) as conn:
        conflicts = {r[0] for r in conn.execute("SELECT filename FROM deepphe.load_conflicts")}
    assert conflicts == {f"{P1}.json", f"{P1}_Cancers.json", f"{P1}_Concepts.json"}
    docs_a = {n for n in _zip_names(a) if n.endswith("_Doc.json")}
    stored_docs = [k for k in _files(pg_database_url) if k.endswith("_Doc.json")]
    assert len(docs_a) > 1
    assert len(stored_docs) == 2 * len(docs_a)


def _zip_names(root: Path) -> list[str]:
    import zipfile

    out: list[str] = []
    for z in (root / "output").rglob("*.zip"):
        with zipfile.ZipFile(z) as zf:
            out += zf.namelist()
    return out


def test_second_load_is_byte_identical(tmp_path: Path, pg_database_url: str) -> None:
    root = make_run(tmp_path, "r", [P1, P2, P3], note_names=True, doc_date="202601010101")
    _load(pg_database_url, [root], processes=3)
    first = _raw_files(pg_database_url)
    with connect(pg_database_url) as conn:
        conn.execute("DROP SCHEMA deepphe CASCADE")
        conn.commit()
    _load(pg_database_url, [root], processes=1)
    assert _raw_files(pg_database_url) == first


def test_corrupt_zip_fails_without_names(
    tmp_path: Path, pg_database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    root = make_run(tmp_path, "r", [P1], decoys=False)
    bad = root / "output" / "1_001" / "json_000000099.json.zip"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"not a zip")
    caplog.set_level(logging.DEBUG)
    with pytest.raises(Stage1Error) as exc:
        _load(pg_database_url, [root])
    text = caplog.text + str(exc.value)
    assert str(P1) not in text and "9000000" not in text


def _zip_entries(path: Path) -> list[tuple[str, bytes]]:
    import zipfile

    with zipfile.ZipFile(path) as zf:
        return [(n, zf.read(n)) for n in zf.namelist()]


def test_audit_row_comes_from_the_winner_across_runs(
    tmp_path: Path, pg_database_url: str
) -> None:
    a = make_run(tmp_path, "a", [P1], decoys=False, note_names=True, doc_date="202601010101")
    b = make_run(tmp_path, "b", [P1], decoys=False, note_names=True, doc_date="202601010101")
    zb = next((b / "output").rglob("*.zip"))
    fixed = []
    for name, data in _zip_entries(zb):
        if name.endswith("_Doc.json"):
            doc = json.loads(data)
            doc["date"] = doc["name"].rsplit("-", 1)[1] + "0000"  # already correct
            data = json.dumps(doc, separators=(",", ":")).encode()
        fixed.append((name, data))
    _write_zip(zb, fixed)
    _load(pg_database_url, [a, b])  # b wins; a's copies would have been fixed
    with connect(pg_database_url) as conn:
        assert conn.execute("SELECT count(*) FROM deepphe.doc_date_fix").fetchone()[0] == 0


def test_audit_row_comes_from_the_last_duplicate_in_one_zip(
    tmp_path: Path, pg_database_url: str
) -> None:
    def doc(date: str) -> bytes:
        return json.dumps(
            {"id": "5_20260101010101_D_1", "name": "n-20200115", "date": date}
        ).encode()

    name = "5_20260101010101_D_1_Doc.json"
    root = tmp_path / "r"
    _write_zip(
        root / "json_000000001.json.zip",
        [(name, doc("202601010101")), (f"sub/{name}", doc("202001150000"))],
    )
    _load(pg_database_url, [root])
    with connect(pg_database_url) as conn:
        assert conn.execute("SELECT count(*) FROM deepphe.doc_date_fix").fetchone()[0] == 0


def test_loose_source_loads_only_json_files(tmp_path: Path, pg_database_url: str) -> None:
    root = make_run(tmp_path, "l", [P1], layout="loose", decoys=False)
    (root / str(P1) / "DeepPhe_Table_x.bsv").write_text("PatientID|Value\n1|a\n")
    (root / "run.log").write_text("log line\n")
    result = _load(pg_database_url, [root])
    names = set(_files(pg_database_url))
    assert names and all(n.endswith(".json") for n in names)
    assert not any(n.endswith((".bsv", ".log")) for n in names)
    assert result.errors == 0
