"""Post-processing must not make claims DeepPhe did not make."""

from __future__ import annotations

from typing import Any

import pytest

from dphe_db_pipeline.extractor.patient_summaries.models import _ALL_BUCKETS, PatientSummary
from dphe_db_pipeline.extractor.patient_summaries.postprocess import dedup_and_merge


def _process(**buckets: list[dict[str, Any]]) -> PatientSummary:
    return dedup_and_merge(PatientSummary(patient_id="p", sequential_id=0, **buckets))  # type: ignore[arg-type]


@pytest.mark.parametrize("negated_first", [False, True])
def test_affirmed_and_negated_are_both_kept(negated_first: bool) -> None:
    items = [{"name": "Nausea"}, {"name": "Nausea", "negated": True}]
    if negated_first:
        items.reverse()
    expected = [dict(item) for item in items]
    result = _process(findings=items)
    assert result.findings == expected
    assert all("conflicted" not in item for item in result.findings)


def test_exact_duplicates_collapse_to_the_richest_entry() -> None:
    result = _process(
        findings=[
            {"name": "Nausea", "historic": True},
            {"name": "Nausea", "historic": True},
            {"name": "Nausea", "negated": True},
            {"name": "Nausea", "negated": True},
        ]
    )
    assert result.findings == [
        {"name": "Nausea", "historic": True},
        {"name": "Nausea", "negated": True},
    ]


@pytest.mark.parametrize("negated", [False, True])
def test_treatment_is_not_absorbed_by_opposite_twin(negated: bool) -> None:
    treatment: dict[str, Any] = {"name": "Radiation", "historic": True}
    finding: dict[str, Any] = {"name": "Radiation"}
    (treatment if negated else finding)["negated"] = True
    result = _process(treatments=[dict(treatment)], findings=[dict(finding)])
    assert result.treatments == [treatment]
    assert result.findings == [finding]


def test_treatment_with_identically_tagged_twin_is_deduplicated() -> None:
    item = {"name": "Radiation", "negated": True, "historic": True}
    result = _process(treatments=[dict(item)], findings=[dict(item)])
    assert result.treatments == []
    assert result.findings == [item]


@pytest.mark.parametrize("tag", ["historic", "uncertain"])
def test_differently_tagged_entries_are_both_kept(tag: str) -> None:
    items = [{"name": "Nausea"}, {"name": "Nausea", tag: True}]
    result = _process(findings=[dict(i) for i in items])
    assert result.findings == items


def test_historic_and_uncertain_entries_do_not_merge() -> None:
    items = [{"name": "Nausea", "historic": True}, {"name": "Nausea", "uncertain": True}]
    result = _process(findings=[dict(i) for i in items])
    assert result.findings == items


@pytest.mark.parametrize("tag", ["historic", "uncertain"])
def test_tags_are_not_copied_between_buckets(tag: str) -> None:
    result = _process(
        treatments=[{"name": "Radiation", tag: True}], findings=[{"name": "Radiation"}]
    )
    assert result.treatments == [{"name": "Radiation", tag: True}]
    assert result.findings == [{"name": "Radiation"}]


@pytest.mark.parametrize("tag", ["historic", "uncertain"])
def test_tags_are_not_copied_from_cancers_to_diagnoses(tag: str) -> None:
    result = _process(
        diagnoses=[{"name": "Breast Carcinoma"}], cancers=[{"name": "Breast Carcinoma", tag: True}]
    )
    assert result.diagnoses == [
        {"name": "Breast Carcinoma"},
        {"name": "Breast Carcinoma", tag: True, "source": "cancer"},
    ]


def test_negated_gene_product_moves_next_to_affirmed_biomarker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "dphe_db_pipeline.extractor.patient_summaries.postprocess.IHC_STAINS", {"Stain X"}
    )
    result = _process(
        treatments=[{"name": "Stain X", "negated": True}], biomarkers=[{"name": "Stain X"}]
    )
    assert result.treatments == []
    assert result.biomarkers == [{"name": "Stain X"}, {"name": "Stain X", "negated": True}]


def test_negated_receptor_finding_moves_next_to_affirmed_biomarker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "dphe_db_pipeline.extractor.patient_summaries.postprocess.RECEPTOR_STATUS_NAMES",
        {"Receptor X"},
    )
    result = _process(
        findings=[{"name": "Receptor X", "negated": True}], biomarkers=[{"name": "Receptor X"}]
    )
    assert result.findings == []
    assert result.biomarkers == [{"name": "Receptor X"}, {"name": "Receptor X", "negated": True}]


@pytest.mark.parametrize(("bucket", "source"), [("cancers", "cancer"), ("tumors", "tumor")])
def test_negated_cancer_or_tumor_joins_diagnoses_beside_affirmed_twin(
    bucket: str, source: str
) -> None:
    result = _process(
        diagnoses=[{"name": "Breast Carcinoma"}],
        **{bucket: [{"name": "Breast Carcinoma", "negated": True}]},
    )
    assert result.diagnoses == [
        {"name": "Breast Carcinoma"},
        {"name": "Breast Carcinoma", "negated": True, "source": source},
    ]


def test_no_bucket_gains_a_conflicted_key() -> None:
    pair = [{"name": "X"}, {"name": "X", "negated": True}]
    result = _process(**{b: [dict(i) for i in pair] for b in _ALL_BUCKETS})
    for bucket in _ALL_BUCKETS:
        assert all("conflicted" not in item for item in getattr(result, bucket))
