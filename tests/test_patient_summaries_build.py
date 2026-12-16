"""Patient summaries must be DeepPhe's output as DeepPhe emitted it (visualizer issue 13)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import dphe_db_pipeline
from dphe_db_pipeline.extractor import generate_patient_summaries as gps
from dphe_db_pipeline.extractor.patient_summaries.build import build_patient_summary
from dphe_db_pipeline.postgres import connect

EXAMPLES = Path(dphe_db_pipeline.__file__).parent / "resources" / "example" / "dphe_output"
PATIENTS = sorted(p.parent.name for p in EXAMPLES.glob("*/*_Cancers.json"))


def _read(patient: str, kind: str) -> Any:
    return json.loads((EXAMPLES / patient / f"{patient}_{kind}.json").read_text())


@pytest.mark.parametrize("patient", PATIENTS)
def test_example_output_is_unchanged(patient: str) -> None:
    concepts = _read(patient, "Concepts")
    cancers = _read(patient, "Cancers")
    summary = build_patient_summary(
        patient, 0, {}, _read(patient, "Concepts"), _read(patient, "Cancers")
    )
    assert summary["cancers"] == cancers
    assert summary["concepts"] == [
        {k: v for k, v in c.items() if k != "mentionIds"} for c in concepts["concepts"]
    ]


def test_codifications_are_kept() -> None:
    concepts = _read(PATIENTS[0], "Concepts")
    expected = [c.get("codifications") for c in concepts["concepts"]]
    assert any(expected)
    summary = build_patient_summary(PATIENTS[0], 0, {}, concepts, [])
    assert [c.get("codifications") for c in summary["concepts"]] == expected


@pytest.mark.parametrize(
    "concepts",
    [
        [{"preferredText": "Physical Examination", "dpheGroup": "Intervention or Procedure"}],
        [{"classUri": "T2StageFinding"}, {"classUri": "PT2StageFinding"}],
        [{"classUri": "Nausea", "negated": False}, {"classUri": "Nausea", "negated": True}],
        [{"classUri": "Nausea"}, {"classUri": "Nausea"}],
        [{"classUri": "EstrogenReceptor", "dpheGroup": "Pharmacologic Substance"}],
    ],
    ids=["routine-procedure", "clinical-and-pathologic", "negated-twin", "duplicates", "group"],
)
def test_no_item_is_dropped_moved_or_relabeled(concepts: list[dict[str, Any]]) -> None:
    summary = build_patient_summary("p", 0, {}, {"concepts": concepts}, [])
    assert summary["concepts"] == concepts
    assert set(summary) == {"patient_id", "sequential_id", "demographics", "cancers", "concepts"}


def test_missing_files_give_empty_lists() -> None:
    summary = build_patient_summary("p", 0, {}, None, None)
    assert summary["cancers"] == [] and summary["concepts"] == []


def test_generator_writes_a_line_for_a_mapped_patient_with_no_files(
    tmp_path: Path, pg_database_url: str
) -> None:
    with connect(pg_database_url) as conn:
        conn.execute("CREATE SCHEMA IF NOT EXISTS deepphe")
        conn.execute(
            "CREATE TABLE deepphe.patient_id_mapping (sequential_id integer, patient_id text)"
        )
        conn.execute("INSERT INTO deepphe.patient_id_mapping VALUES (0, 'has'), (1, 'none')")
        conn.execute(
            "CREATE TABLE deepphe.files "
            "(filename text, content bytea, encoding text NOT NULL DEFAULT 'raw')"
        )
        for kind, payload in (
            ("Concepts", {"concepts": [{"preferredText": "Metastatic", "mentionIds": ["m"]}]}),
            ("Cancers", [{"classUri": "BreastCancer"}]),
        ):
            conn.execute(
                "INSERT INTO deepphe.files (filename, content) VALUES (%s, %s)",
                (f"has/has_{kind}.json", json.dumps(payload).encode()),
            )
        conn.commit()

    output = tmp_path / "out.jsonl"
    assert gps.generate_patient_summaries(pg_database_url, output) == 2
    lines = {r["patient_id"]: r for r in map(json.loads, output.read_text().splitlines())}
    assert lines["has"]["concepts"] == [{"preferredText": "Metastatic"}]
    assert lines["has"]["cancers"] == [{"classUri": "BreastCancer"}]
    assert lines["none"]["concepts"] == [] and lines["none"]["cancers"] == []
