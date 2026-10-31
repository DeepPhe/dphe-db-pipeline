"""
DeepPhe-derived demographic lookup summaries -- small bitmap tables, scan once.
"""

from __future__ import annotations

import logging
from typing import Any

from pyroaring import BitMap

from dphe_db_pipeline.extractor.lookup_summary_tables import LOOKUP_SUMMARY_TABLES

logger = logging.getLogger(__name__)


def _deserialize_bitmap(blob: bytes | bytearray | memoryview) -> BitMap:
    if isinstance(blob, memoryview):
        blob = blob.tobytes()
    if isinstance(blob, bytearray):
        blob = bytes(blob)
    return BitMap.deserialize(blob)


def _build_lookup_summary(
    conn: Any,
    table: str,
    value_col: str,
) -> dict[int, str]:
    """Return {sequential_id: value} for a lookup summary bitmap table."""
    lookup: dict[int, str] = {}
    cur = conn.execute(f"SELECT {value_col}, patient_bitmap FROM {table}")
    for value, blob in cur:
        bm = _deserialize_bitmap(blob)
        for sid in bm:
            if sid not in lookup:
                lookup[sid] = str(value)
    return lookup


def _build_lookup_summary_all(conn: Any, table: str, value_col: str) -> dict[int, str]:
    """Return {sequential_id: all values, sorted and joined with ', '} for a lookup table."""
    values: dict[int, set[str]] = {}
    cur = conn.execute(f"SELECT {value_col}, patient_bitmap FROM {table}")
    for value, blob in cur:
        for sid in _deserialize_bitmap(blob):
            values.setdefault(sid, set()).add(str(value))
    return {sid: ", ".join(sorted(v)) for sid, v in values.items()}


def load_demographics(conn: Any) -> dict[int, dict[str, str | None]]:
    """Build demographics dict keyed by sequential_id."""
    logger.info("Loading lookup summary demographic tables...")
    age_table, age_column = LOOKUP_SUMMARY_TABLES["age_at_dx"]
    age_map = _build_lookup_summary(conn, age_table, age_column)
    logger.info("  %s: %d entries", age_table, len(age_map))

    gender_table, gender_column = LOOKUP_SUMMARY_TABLES["gender"]
    gender_map = _build_lookup_summary(conn, gender_table, gender_column)
    logger.info("  %s: %d entries", gender_table, len(gender_map))

    race_table, race_column = LOOKUP_SUMMARY_TABLES["race"]
    race_map = _build_lookup_summary(conn, race_table, race_column)
    logger.info("  %s: %d entries", race_table, len(race_map))

    ethnicity_table, ethnicity_column = LOOKUP_SUMMARY_TABLES["ethnicity"]
    ethnicity_map = _build_lookup_summary(conn, ethnicity_table, ethnicity_column)
    logger.info("  %s: %d entries", ethnicity_table, len(ethnicity_map))

    cancer_table, cancer_column = LOOKUP_SUMMARY_TABLES["cancer"]
    cancer_map = _build_lookup_summary_all(conn, cancer_table, cancer_column)
    logger.info("  %s: %d entries", cancer_table, len(cancer_map))

    all_sids: set[int] = set()
    for m in (age_map, gender_map, race_map, ethnicity_map, cancer_map):
        all_sids.update(m.keys())

    demographics: dict[int, dict[str, str | None]] = {}
    for sid in all_sids:
        demographics[sid] = {
            "age_at_dx": age_map.get(sid),
            "gender": gender_map.get(sid),
            "race": race_map.get(sid),
            "ethnicity": ethnicity_map.get(sid),
            "cancer_type": cancer_map.get(sid),
        }
    logger.info("Demographics assembled for %d patients", len(demographics))
    return demographics
