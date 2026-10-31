from __future__ import annotations

from pathlib import Path

import pytest

from dphe_db_pipeline.cancer_types import (
    BUILTIN_CANCER_TYPES,
    CancerTypeError,
    load_cancer_map,
    parse_cancer_types,
)


def test_builtin_labels_and_breast_icd9() -> None:
    assert [t.label for t in BUILTIN_CANCER_TYPES] == [
        "Lung", "Prostate", "Bladder", "Pancreatic", "Liver", "Glioblastoma",
        "Esophageal", "Gastric", "Cervical", "Breast", "Ovarian", "Melanoma",
    ]  # fmt: skip
    breast = next(t for t in BUILTIN_CANCER_TYPES if t.label == "Breast")
    assert breast.icd9 == ("174", "175") and breast.icd10 == ("C50",)


def test_default_is_all_twelve() -> None:
    assert len(parse_cancer_types(None)) == 12
    assert len(parse_cancer_types("")) == 12


def test_subset_keeps_order() -> None:
    assert [t.label for t in parse_cancer_types("Melanoma, lung")] == ["Melanoma", "Lung"]


def test_unknown_name_lists_valid() -> None:
    with pytest.raises(CancerTypeError, match="Valid types: Lung"):
        parse_cancer_types("Lung,Nope")


def test_duplicate_in_list() -> None:
    with pytest.raises(CancerTypeError, match="more than once"):
        parse_cancer_types("Lung,Lung")


def _map(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "map.tsv"
    p.write_text(text)
    return p


def test_cancer_map_ok(tmp_path: Path) -> None:
    types = load_cancer_map(
        _map(tmp_path, "label\ticd10_prefixes\ticd9_prefixes\nThyroid\tC73\t193\nX\tC1,C2.1\t\n")
    )
    assert [t.label for t in types] == ["Thyroid", "X"]
    assert types[1].icd10 == ("C1", "C2.1") and types[1].icd9 == ()


def test_cancer_map_bad_prefix(tmp_path: Path) -> None:
    with pytest.raises(CancerTypeError, match="invalid ICD prefix"):
        load_cancer_map(_map(tmp_path, "A\tc34\t162\n"))
    with pytest.raises(CancerTypeError, match="invalid ICD prefix"):
        load_cancer_map(_map(tmp_path, "A\tC3'4\t\n"))


def test_cancer_map_duplicate_and_empty(tmp_path: Path) -> None:
    with pytest.raises(CancerTypeError, match="duplicate label"):
        load_cancer_map(_map(tmp_path, "A\tC1\t1\na\tC2\t2\n"))
    with pytest.raises(CancerTypeError, match="empty"):
        load_cancer_map(_map(tmp_path, "label\ticd10\ticd9\n# nothing\n"))
    with pytest.raises(CancerTypeError, match="no ICD prefixes"):
        load_cancer_map(_map(tmp_path, "A\t\t\n"))
