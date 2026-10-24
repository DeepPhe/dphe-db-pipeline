"""Regression tests for Stage 3 extractor batching.

The final partial batch used to get the same file number as the last full batch
(``len(patient_order) // patients_per_file``) and overwrite it, silently dropping
up to ``patients_per_file`` patients' rows.
"""

import csv
from pathlib import Path

import pytest

from dphe_db_pipeline.extractor.extractors.extract_cancers_data import (
    CancerDataExtractor,
    ConceptExtractor,
)


def _patient_ids(n: int) -> list[str]:
    return [f"p{i:05d}" for i in range(n)]


def _concept_data(patient_idx: int) -> dict:
    # 1-3 concepts per patient so row counts differ from patient counts
    return {
        "concepts": [
            {
                "dpheGroup": "Finding",
                "preferredText": f"Concept {k}",
                "classUri": f"Concept_{k}",
                "negated": False,
            }
            for k in range(patient_idx % 3 + 1)
        ]
    }


def _cancer_data(patient_idx: int) -> list:
    attr = {"name": "Stage", "id": "a", "values": [{"classUri": "Stage_1", "id": "v"}]}
    return [
        {
            "id": f"c{c}",
            "classUri": "Breast_Carcinoma",
            "attributes": [attr],
            "tumors": [
                {"id": f"t{c}-{t}", "classUri": "Tumor", "attributes": [attr, attr]}
                for t in range(patient_idx % 2 + 1)
            ],
        }
        for c in range(patient_idx % 2 + 1)
    ]


def _expected_cancer_rows(patient_idx: int) -> tuple[int, int, int]:
    """(cancers, tumors, attributes) rows produced for one patient."""
    n = patient_idx % 2 + 1
    cancers = n
    tumors = n * n
    attributes = cancers * 1 + tumors * 2
    return cancers, tumors, attributes


def _read_dir(directory: Path, prefix: str) -> tuple[list[str], list[str]]:
    """Return (file names, patient_id of every row) for one extracted_* directory."""
    files = sorted(p.name for p in directory.glob(f"{prefix}_*.csv"))
    patient_ids: list[str] = []
    for name in files:
        with open(directory / name, encoding="utf-8") as f:
            patient_ids.extend(row["patient_id"] for row in csv.DictReader(f))
    return files, patient_ids


def _expected_files(prefix: str, n_patients: int, per_file: int) -> list[str]:
    n_files = -(-n_patients // per_file)  # ceil
    return sorted(f"{prefix}_{i}.csv" for i in range(1, n_files + 1))


CASES = [
    (3, 0), (3, 1), (3, 2), (3, 3), (3, 4), (3, 5), (3, 6), (3, 7), (3, 9), (3, 10),
    (1, 1), (1, 4),
    (1000, 999), (1000, 1000), (1000, 1001), (1000, 2500), (1000, 3000), (1000, 2345),
]


@pytest.mark.parametrize(("per_file", "n_patients"), CASES)
def test_concept_extractor_writes_every_patient_once(tmp_path, per_file, n_patients):
    patients = _patient_ids(n_patients)
    extractor = ConceptExtractor(tmp_path, patients_per_file=per_file)
    for idx, pid in enumerate(patients):
        extractor.extract_from_data(_concept_data(idx), pid)
    extractor.save_to_csv()

    files, row_pids = _read_dir(tmp_path / "extracted_concepts", "extracted_concepts")

    assert files == _expected_files("extracted_concepts", n_patients, per_file)
    assert len(files) == len(set(files))
    assert set(row_pids) == set(patients)
    assert len(row_pids) == sum(idx % 3 + 1 for idx in range(n_patients))

    # Each file holds exactly per_file patients (the last one the remainder)
    for i, name in enumerate(sorted(files, key=lambda n: int(n.rsplit("_", 1)[1][:-4]))):
        with open(tmp_path / "extracted_concepts" / name, encoding="utf-8") as f:
            in_file = {row["patient_id"] for row in csv.DictReader(f)}
        assert in_file == set(patients[i * per_file:(i + 1) * per_file])


@pytest.mark.parametrize(("per_file", "n_patients"), CASES)
def test_cancer_extractor_writes_every_patient_once(tmp_path, per_file, n_patients):
    patients = _patient_ids(n_patients)
    extractor = CancerDataExtractor(tmp_path, patients_per_file=per_file)
    for idx, pid in enumerate(patients):
        extractor.extract_from_data(_cancer_data(idx), pid)
    extractor.save_to_csv()

    expected = [_expected_cancer_rows(idx) for idx in range(n_patients)]
    for kind, col in (("cancers", 0), ("tumors", 1), ("attributes", 2)):
        prefix = f"extracted_{kind}"
        files, row_pids = _read_dir(tmp_path / prefix, prefix)

        assert files == _expected_files(prefix, n_patients, per_file), kind
        assert len(files) == len(set(files)), kind
        assert set(row_pids) == set(patients), kind
        assert len(row_pids) == sum(e[col] for e in expected), kind


def test_patient_seen_again_is_not_lost_or_duplicated(tmp_path):
    """A patient id that reappears after its batch was written still lands exactly once per row."""
    extractor = ConceptExtractor(tmp_path, patients_per_file=2)
    extractor.extract_from_data(_concept_data(0), "a")  # 1 row
    extractor.extract_from_data(_concept_data(1), "b")  # 2 rows
    extractor.extract_from_data(_concept_data(2), "c")  # 3 rows -> batch {a, b} written
    extractor.extract_from_data(_concept_data(0), "a")  # 1 more row for a, in current batch
    extractor.save_to_csv()

    files, row_pids = _read_dir(tmp_path / "extracted_concepts", "extracted_concepts")
    assert files == ["extracted_concepts_1.csv", "extracted_concepts_2.csv"]
    assert sorted(row_pids) == ["a", "a", "b", "b", "c", "c", "c"]
