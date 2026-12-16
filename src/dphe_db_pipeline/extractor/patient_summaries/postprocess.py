"""
Post-processing: dedup, merge, and reclassify patient summary buckets.
"""

from __future__ import annotations

from typing import Any

from .config import (
    GENE_PRODUCT_SUFFIXES,
    GENE_PRODUCTS_NOT_TREATMENTS,
    IHC_STAINS,
    RECEPTOR_STATUS_NAMES,
    ROUTINE_EXAM_PROCEDURES,
)
from .models import _ALL_BUCKETS, PatientSummary


def _dedup_bucket(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse duplicates with the same name and the same DeepPhe tags.

    The richest entry (most keys) is kept, in order of first appearance.
    A name that appears with different negated/uncertain/historic tags yields
    one entry per combination: we report what DeepPhe tagged and do not infer
    a conflict, pick a winner or combine tags.
    """
    merged: dict[_Key, dict[str, Any]] = {}
    for item in items:
        key = _key(item)
        existing = merged.get(key)
        # Same tags; keep the entry with more other keys (e.g. source).
        if existing is None or len(item) > len(existing):
            merged[key] = dict(item)

    return list(merged.values())


def _dedup_staging(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pathologic (p-prefix) wins over clinical for the same stage value."""
    names = {item["name"] for item in items}
    pathologic_bases: set[str] = set()
    for n in names:
        if n.startswith("p") and len(n) > 1:
            pathologic_bases.add(n[1:])

    if not pathologic_bases:
        return items

    return [item for item in items if item["name"] not in pathologic_bases]


def _is_gene_product(name: str) -> bool:
    """Return True if the humanized name looks like a gene product, not a drug."""
    if name in GENE_PRODUCTS_NOT_TREATMENTS:
        return True
    # Suffix heuristic
    for suffix in GENE_PRODUCT_SUFFIXES:
        if name.endswith(suffix):
            return True
    return False


_Key = tuple[str, bool, bool, bool]


def _key(item: dict[str, Any]) -> _Key:
    """Identity of an item: its name plus DeepPhe's negated/uncertain/historic tags."""
    return (
        item["name"],
        bool(item.get("negated", False)),
        bool(item.get("uncertain", False)),
        bool(item.get("historic", False)),
    )


def _keys_set(items: list[dict[str, Any]]) -> set[_Key]:
    """Return the set of identity keys in a bucket list."""
    return {_key(item) for item in items}


def dedup_and_merge(summary: PatientSummary) -> PatientSummary:
    """Post-process a patient summary: dedup, reclassify.

    Items are matched on name and all three DeepPhe tags (negated, uncertain,
    historic). An item is only dropped as a duplicate of an identically tagged
    item, and tags are never copied from one item to another.

    Execution order:
    1. Cross-bucket dedup: treatments duplicated in biomarkers/procedures/findings
    2. Gene product reclassification: treatments -> biomarkers
    3. IHC stain reclassification: treatments -> biomarkers
    4. Routine exam removal: strip non-oncology procedures + treatments
    5. Receptor status migration: findings -> biomarkers
    6. Cancer/tumor merge into diagnoses: merge + delete buckets
    7. Final intra-bucket dedup on all buckets
    """

    # --- 1. Cross-bucket dedup: treatments that exist in a more specific bucket ---
    specific_keys = (
        _keys_set(summary.biomarkers) | _keys_set(summary.procedures) | _keys_set(summary.findings)
    )
    remaining_treatments: list[dict[str, Any]] = []
    for item in summary.treatments:
        if _key(item) not in specific_keys:
            remaining_treatments.append(item)
    summary.treatments = remaining_treatments

    # --- 2. Gene product reclassification: treatments -> biomarkers ---
    remaining_treatments = []
    for item in summary.treatments:
        if item["name"] in IHC_STAINS or _is_gene_product(item["name"]):
            # Only add if not already present in biomarkers
            if _key(item) not in _keys_set(summary.biomarkers):
                summary.biomarkers.append(item)
        else:
            remaining_treatments.append(item)
    summary.treatments = remaining_treatments

    # --- 3. Routine exam removal ---
    summary.procedures = [
        item for item in summary.procedures
        if item["name"] not in ROUTINE_EXAM_PROCEDURES
    ]
    summary.treatments = [
        item for item in summary.treatments
        if item["name"] not in ROUTINE_EXAM_PROCEDURES
    ]

    # --- 4. Receptor status migration: findings -> biomarkers ---
    remaining_findings: list[dict[str, Any]] = []
    for item in summary.findings:
        if item["name"] in RECEPTOR_STATUS_NAMES:
            if _key(item) not in _keys_set(summary.biomarkers):
                summary.biomarkers.append(item)
        else:
            remaining_findings.append(item)
    summary.findings = remaining_findings

    # --- 5. Cancer/tumor merge into diagnoses ---
    dx_keys = _keys_set(summary.diagnoses)
    for source_bucket in (summary.cancers, summary.tumors):
        source_label = "cancer" if source_bucket is summary.cancers else "tumor"
        for item in source_bucket:
            key = _key(item)
            if key not in dx_keys:
                # Move into diagnoses with a source tag
                new_item = dict(item)
                new_item["source"] = source_label
                summary.diagnoses.append(new_item)
                dx_keys.add(key)
    summary.cancers = []
    summary.tumors = []

    # --- 6. Final intra-bucket dedup (since reclassification added items) ---
    for bucket_name in _ALL_BUCKETS:
        items = getattr(summary, bucket_name)
        if not items:
            continue
        deduped = _dedup_bucket(items)
        if bucket_name == "staging":
            deduped = _dedup_staging(deduped)
        setattr(summary, bucket_name, deduped)

    return summary
