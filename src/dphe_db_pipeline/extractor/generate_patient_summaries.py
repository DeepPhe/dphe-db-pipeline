#!/usr/bin/env python3
"""
Generate per-patient structured summaries from the grouped PostgreSQL tables.

Reads:
  - patient_id_mapping     (sequential_id <-> patient_id)
  - files                  (each patient's _Concepts.json and _Cancers.json)
  - lookup_*_by_group      (optional -- demographic lookups)

Writes:
    output/extraction/data/patient_summaries.jsonl
  (one JSON object per line, one line per patient)
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any

from dphe_db_pipeline.extractor.extractors.extract_cancers_data import DatabaseReader
from dphe_db_pipeline.extractor.lookup_summary_tables import LOOKUP_SUMMARY_TABLE_NAMES
from dphe_db_pipeline.extractor.patient_summaries.build import build_patient_summary
from dphe_db_pipeline.extractor.patient_summaries.demographics import load_demographics
from dphe_db_pipeline.postgres import DEEPPHE_SCHEMA, connect, table_exists

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_patient_id_mapping(conn: Any) -> dict[int, str]:
    """Return {sequential_id: patient_id} from patient_id_mapping."""
    mapping: dict[int, str] = {}
    cur = conn.execute("SELECT sequential_id, patient_id FROM deepphe.patient_id_mapping")
    for seq_id, patient_id in cur:
        mapping[int(seq_id)] = str(patient_id)
    return mapping


def _table_exists(conn: Any, table: str) -> bool:
    return table_exists(conn, table, schema=DEEPPHE_SCHEMA)


def _try_load_demographics(
    conn: Any,
) -> dict[int, dict[str, str | None]]:
    """Load demographics; empty dict if tables are absent, errors propagate."""
    required = list(LOOKUP_SUMMARY_TABLE_NAMES)
    missing = [t for t in required if not _table_exists(conn, t)]
    if missing:
        logger.warning(
            "Demographic tables not found (%s) -- demographics will be empty.",
            ", ".join(missing),
        )
        return {}
    try:
        return load_demographics(conn)
    except Exception as exc:
        logger.error("Failed to load demographics: %s", type(exc).__name__)
        raise


def generate_patient_summaries(
    database_url: str | None,
    output_path: Path,
) -> int:
    """
    Generate patient_summaries.jsonl, one line per patient in patient_id_mapping.

    Returns:
        Number of patients written.
    """
    logger.info("Connecting to PostgreSQL")
    conn = connect(database_url)
    reader = DatabaseReader(database_url)

    try:
        if not _table_exists(conn, "patient_id_mapping"):
            logger.error(
                "patient_id_mapping table not found in deepphe. Run import_parsed_data.py first.",
            )
            return 0

        patient_map = _load_patient_id_mapping(conn)
        logger.info("Loaded %d patients from patient_id_mapping", len(patient_map))

        if not patient_map:
            logger.warning("patient_id_mapping is empty -- nothing to generate.")
            return 0

        demographics_map = _try_load_demographics(conn)
        remaining = {patient_id: seq_id for seq_id, patient_id in patient_map.items()}

        if not reader.connect():
            raise RuntimeError("could not connect to read DeepPhe output files")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        written = no_concepts = no_cancers = 0

        with open(output_path, "w", encoding="utf-8") as out_file:

            def write(patient_id: str, seq_id: int, concepts: Any, cancers: Any) -> None:
                nonlocal written, no_concepts, no_cancers
                no_concepts += concepts is None
                no_cancers += cancers is None
                summary = build_patient_summary(
                    patient_id, seq_id, demographics_map.get(seq_id, {}), concepts, cancers
                )
                out_file.write(json.dumps(summary, ensure_ascii=False) + "\n")
                written += 1

            for patient_id, concepts, cancers in reader.iter_patient_outputs():
                seq_id = remaining.pop(patient_id, None)
                if seq_id is not None:
                    write(patient_id, seq_id, concepts, cancers)

            for patient_id, seq_id in sorted(remaining.items()):
                write(patient_id, seq_id, None, None)

        if no_concepts or no_cancers:
            logger.warning(
                "%d patient(s) have no _Concepts.json and %d have no _Cancers.json",
                no_concepts,
                no_cancers,
            )
        logger.info("Wrote %d patient summaries to %s", written, output_path)
        return written

    finally:
        reader.disconnect()
        conn.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> int:
    from dphe_db_pipeline.paths import DEFAULT_EXTRACTION_DATA_DIR

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - [%(levelname)-8s] - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    default_out = DEFAULT_EXTRACTION_DATA_DIR / "patient_summaries.jsonl"

    parser = argparse.ArgumentParser(
        description="Generate per-patient summaries from grouped PostgreSQL tables."
    )
    parser.add_argument("--database-url", default=None, help="PostgreSQL DATABASE_URL.")
    parser.add_argument(
        "--output",
        type=Path,
        default=default_out,
        help=f"Output JSONL path (default: {default_out}).",
    )
    args = parser.parse_args()

    output_path: Path = args.output.resolve()

    written = generate_patient_summaries(args.database_url, output_path)
    return 0 if written > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
