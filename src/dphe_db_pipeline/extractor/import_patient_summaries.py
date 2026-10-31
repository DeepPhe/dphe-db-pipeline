#!/usr/bin/env python3
"""
Import patient_summaries.jsonl into PostgreSQL as zstd-compressed JSON blobs.

Reads per-patient JSONL produced by generate_patient_summaries.py and stores
each raw JSON line in patient_summaries(summary_json), keyed by the
sequential_id from patient_id_mapping.
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any

import zstandard as zstd

from dphe_db_pipeline.postgres import connect, get_database_url

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - [%(levelname)-8s] - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def resolve_paths(
    jsonl_path: Path | None = None,
    data_dir: Path | None = None,
) -> Path:
    """Resolve JSONL path using explicit args or repo conventions."""
    from dphe_db_pipeline.paths import DEFAULT_EXTRACTION_DATA_DIR

    resolved_data_dir = data_dir or DEFAULT_EXTRACTION_DATA_DIR
    resolved_jsonl_path = jsonl_path or (resolved_data_dir / "patient_summaries.jsonl")
    return resolved_jsonl_path


def recreate_patient_summaries_table(conn: Any) -> None:
    """Drop and recreate patient_summaries table and index."""
    conn.execute("DROP TABLE IF EXISTS deepphe.patient_summaries;")
    conn.execute(
        """
        CREATE TABLE deepphe.patient_summaries (
            patient_id INTEGER PRIMARY KEY,
            summary_json bytea NOT NULL
        );
        """
    )
    conn.execute(
        "CREATE INDEX idx_patient_summaries_patient_id ON deepphe.patient_summaries(patient_id);"
    )


def load_patient_id_mapping(conn: Any) -> dict[str, int]:
    """Load patient_id -> sequential_id mapping from patient_id_mapping table."""
    mapping: dict[str, int] = {}
    cursor = conn.execute("SELECT sequential_id, patient_id FROM deepphe.patient_id_mapping")
    for sequential_id, patient_id in cursor:
        mapping[str(patient_id)] = int(sequential_id)
    return mapping


def import_patient_summaries(conn: Any, jsonl_path: Path) -> int:
    """
    Import compressed patient summaries from JSONL into patient_summaries table.

    Returns:
        Number of rows imported.
    """
    patient_id_map = load_patient_id_mapping(conn)
    logger.info("Loaded patient_id_mapping with %d entries", len(patient_id_map))

    recreate_patient_summaries_table(conn)

    compressor = zstd.ZstdCompressor()
    imported_rows = 0
    skipped_unmapped = 0
    with open(jsonl_path, encoding="utf-8") as jsonl_file:
        for line in jsonl_file:
            if not line.strip():
                continue

            payload = json.loads(line)
            patient_id = str(payload.get("patient_id", "")).strip()
            sequential_id = patient_id_map.get(patient_id)

            if sequential_id is None:
                skipped_unmapped += 1
                continue

            compressed_line = compressor.compress(line.encode("utf-8"))
            conn.execute(
                """
                INSERT INTO deepphe.patient_summaries (patient_id, summary_json)
                VALUES (%s, %s)
                """,
                (sequential_id, compressed_line),
            )
            imported_rows += 1

    if skipped_unmapped:
        logger.warning(
            "Skipped %d summary line(s) whose patient is not in patient_id_mapping",
            skipped_unmapped,
        )
    logger.info("Imported %d row(s) into patient_summaries", imported_rows)
    return imported_rows


def run_import(database_url: str | None, jsonl_path: Path) -> bool:
    """Execute import with transaction handling and rollback on failure."""
    if not jsonl_path.exists():
        logger.error("JSONL file not found: %s", jsonl_path)
        return False

    conn = connect(get_database_url(database_url))
    try:
        import_patient_summaries(conn, jsonl_path)
        conn.commit()
        return True
    except Exception as exc:
        logger.error("Failed to import patient summaries: %s", type(exc).__name__)
        conn.rollback()
        return False
    finally:
        conn.close()


def main() -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Import output/extraction/data/patient_summaries.jsonl into PostgreSQL."
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL DATABASE_URL.",
    )
    parser.add_argument(
        "--jsonl-path",
        type=Path,
        default=None,
        help="Path to patient_summaries.jsonl (default: <data-dir>/patient_summaries.jsonl).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Base extracted data dir used to derive default JSONL path.",
    )
    args = parser.parse_args()

    jsonl_path = resolve_paths(args.jsonl_path, args.data_dir)
    logger.info("Using PostgreSQL database")
    logger.info("Using JSONL: %s", jsonl_path)

    success = run_import(args.database_url, jsonl_path)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
