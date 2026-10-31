from __future__ import annotations

import json
from pathlib import Path

import zstandard

from dphe_db_pipeline.extractor.lookup_summary_tables import LOOKUP_SUMMARY_TABLE_NAMES
from dphe_db_pipeline.extractor.regenerate_data_pipeline import run_regeneration
from dphe_db_pipeline.loader.stage1 import load_sources
from dphe_db_pipeline.omop import load_demographics
from dphe_db_pipeline.postgres import connect
from dphe_db_pipeline.runs import discover
from tests.fixtures import make_run


def _snapshot(url: str) -> dict[str, list[tuple]]:
    out: dict[str, list[tuple]] = {}
    with connect(url) as conn:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema='deepphe' "
                "AND (table_name LIKE '%_by_group' OR table_name='patient_id_mapping') "
                "ORDER BY 1"
            ).fetchall()
        ]
        for t in tables:
            cols = [
                r[0]
                for r in conn.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema='deepphe' AND table_name=%s AND column_name <> 'id' "
                    "ORDER BY ordinal_position",
                    (t,),
                ).fetchall()
            ]
            rows = conn.execute(
                f"SELECT {', '.join(cols)} FROM deepphe.{t} ORDER BY {', '.join(cols)}"
            ).fetchall()
            out[t] = [tuple(bytes(c) if isinstance(c, memoryview) else c for c in r) for r in rows]
    return out


def _summaries(url: str) -> dict[int, dict]:
    with connect(url) as conn:
        mapping = dict(
            conn.execute(
                "SELECT sequential_id, patient_id FROM deepphe.patient_id_mapping"
            ).fetchall()
        )
        rows = conn.execute(
            "SELECT patient_id, summary_json FROM deepphe.patient_summaries"
        ).fetchall()
    out = {}
    for sid, blob in rows:
        data = bytes(blob)
        try:
            data = zstandard.ZstdDecompressor().decompress(data)
        except zstandard.ZstdError:
            pass
        out[int(mapping[sid])] = json.loads(data)
    return out


def _drop(url: str) -> None:
    with connect(url) as conn:
        conn.execute("DROP SCHEMA IF EXISTS deepphe CASCADE")
        conn.commit()


def test_two_stage3_runs_are_identical(tmp_path: Path, pg_database_url: str) -> None:
    root = make_run(tmp_path, "r", note_names=True, doc_date="202601010101")
    runs = discover([root])
    load_sources(pg_database_url, runs, 3)
    load_demographics(pg_database_url)
    run_regeneration(pg_database_url, tmp_path / "w1")
    first = _snapshot(pg_database_url)
    assert first["patient_id_mapping"]

    _drop(pg_database_url)
    load_sources(pg_database_url, runs, 1)
    load_demographics(pg_database_url)
    run_regeneration(pg_database_url, tmp_path / "w2")
    assert _snapshot(pg_database_url) == first


def test_lookup_tables_exist_without_omop(tmp_path: Path, pg_database_url: str) -> None:
    root = make_run(tmp_path, "r", [900000001, 900000002])
    load_sources(pg_database_url, discover([root]), 1)
    with connect(pg_database_url) as conn:
        conn.execute("DROP SCHEMA IF EXISTS lookup CASCADE")
        conn.commit()
    run_regeneration(pg_database_url, tmp_path / "w")
    with connect(pg_database_url) as conn:
        for t in LOOKUP_SUMMARY_TABLE_NAMES:
            assert conn.execute(f"SELECT count(*) FROM deepphe.{t}").fetchone() == (0,)


def test_patient_with_two_types_lists_both(
    tmp_path: Path, pg_database_url: str, omop_database_url: str
) -> None:
    root = make_run(tmp_path, "r", [900000001, 900000002, 900000003])
    load_sources(pg_database_url, discover([root]), 1)
    load_demographics(pg_database_url, omop_database_url)
    run_regeneration(pg_database_url, tmp_path / "w")
    summaries = _summaries(pg_database_url)
    assert summaries[900000003]["demographics"]["cancer_type"] == "Breast, Melanoma"
    assert summaries[900000001]["demographics"]["cancer_type"] == "Lung"
