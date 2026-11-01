from __future__ import annotations

from pathlib import Path

import pytest
from pyroaring import BitMap

from dphe_db_pipeline.cli import main
from dphe_db_pipeline.postgres import connect
from tests.test_load_e2e import _drop_db, _load, _runs, _url


@pytest.fixture
def two_dbs(tmp_path: Path, pg_database_url: str, omop_database_url: str):
    names = ["dphe_test_cmp_a", "dphe_test_cmp_b"]
    for n in names:
        _drop_db(pg_database_url, n)
    a, b = (_url(pg_database_url, n) for n in names)
    runs = _runs(tmp_path)
    assert _load(a, runs, tmp_path / "wa", "--omop", omop_database_url, "--processes", "1") == 0
    assert _load(b, runs, tmp_path / "wb", "--omop", omop_database_url, "--processes", "4") == 0
    yield a, b
    for n in names:
        _drop_db(pg_database_url, n)


def _compare(a: str, b: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = main(["compare", "--a", a, "--b", b])
    out = capsys.readouterr().out
    assert "9000000" not in out
    return code, out


def test_identical_loads_compare_equal(two_dbs, capsys) -> None:
    a, b = two_dbs
    code, out = _compare(a, b, capsys)
    assert code == 0, out
    assert "IDENTICAL" in out


def test_changed_doc_is_detected(two_dbs, capsys) -> None:
    a, b = two_dbs
    with connect(b, ensure=False) as conn:
        conn.execute(
            "UPDATE deepphe.files SET content = %s, encoding = 'raw' WHERE filename = "
            "(SELECT min(filename) FROM deepphe.files WHERE filename LIKE '%%\\_Doc.json')",
            (b'{"changed":true}',),
        )
        conn.commit()
    code, out = _compare(a, b, capsys)
    assert code == 1
    assert "files [Doc]: same" in out and "different 1," in out


def test_patient_removed_from_group_is_detected(two_dbs, capsys) -> None:
    a, b = two_dbs
    with connect(b, ensure=False) as conn:
        row = conn.execute(
            "SELECT id, patient_bitmap FROM deepphe.concepts_by_group "
            "WHERE num_patients > 1 ORDER BY id LIMIT 1"
        ).fetchone()
        assert row is not None
        bitmap = BitMap.deserialize(bytes(row[1]))
        bitmap.discard(bitmap.min())
        conn.execute(
            "UPDATE deepphe.concepts_by_group SET patient_bitmap = %s, num_patients = %s "
            "WHERE id = %s",
            (bitmap.serialize(), len(bitmap), row[0]),
        )
        conn.commit()
    code, out = _compare(a, b, capsys)
    assert code == 1
    assert "concepts_by_group: groups same" in out and "different 1," in out


def test_dropped_mapping_row_is_detected(two_dbs, capsys) -> None:
    a, b = two_dbs
    with connect(b, ensure=False) as conn:
        conn.execute(
            "DELETE FROM deepphe.patient_id_mapping WHERE sequential_id = "
            "(SELECT max(sequential_id) FROM deepphe.patient_id_mapping)"
        )
        conn.commit()
    code, out = _compare(a, b, capsys)
    assert code == 1
    assert "only in A 1, only in B 0" in out


def test_each_table_is_compared_once(two_dbs) -> None:
    from dphe_db_pipeline.compare import compare
    from dphe_db_pipeline.verify import LOOKUP_TABLES

    a, b = two_dbs
    with connect(b, ensure=False) as conn:
        conn.execute(
            "DELETE FROM deepphe.lookup_gender_by_group WHERE ctid = "
            "(SELECT min(ctid) FROM deepphe.lookup_gender_by_group)"
        )
        conn.commit()
    report = compare(a, b)
    for table in LOOKUP_TABLES:
        assert sum(1 for line in report.lines if line.startswith(f"{table}:")) == 1
    assert report.differences == 1


def test_compare_opens_both_databases_read_only(two_dbs, capsys, monkeypatch) -> None:
    from dphe_db_pipeline import compare as compare_module

    a, b = two_dbs
    seen: list[str] = []
    real_mapping = compare_module._mapping

    def spy(conn):
        seen.append(conn.execute("SHOW transaction_read_only").fetchone()[0])
        return real_mapping(conn)

    monkeypatch.setattr(compare_module, "_mapping", spy)
    code, out = _compare(a, b, capsys)
    assert code == 0, out
    assert seen == ["on", "on"]
