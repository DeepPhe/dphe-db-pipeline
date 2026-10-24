"""Build the canonical OMOP CDM 5.5 instance in the ``omop`` schema.

Runs the full OHDSI-canonical sequence against an existing database whose ``deepphe.files`` and
``lookup.calculated_*`` staging are already populated (loader + importer stages)::

    reset_omop -> apply_ddl -> load vocabulary -> ETL
                -> primary keys -> constraints -> indices

Constraints are applied only when a vocabulary was loaded (they reference ``concept``); without a
vocabulary the result is "CDM-shaped but not referentially finalized" and constraints are skipped
with a warning.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Any

from dphe_db_pipeline.omop_importer.cdm import schema as cdm_schema
from dphe_db_pipeline.omop_importer.cdm.vocabulary import load_vocabulary
from dphe_db_pipeline.omop_importer.etl.pipeline import run_etl
from dphe_db_pipeline.postgres import (
    OMOP_SCHEMA,
    connect,
    get_database_url,
    mask_database_url,
)

logger = logging.getLogger(__name__)

_LOCK_KEY = 0x44504845  # session-level advisory lock ("DPHE"), held across the whole rebuild


def build_cdm(
    database_url: str | None = None,
    *,
    vocab_dir: str | Path | None = None,
    apply_constraints: bool | None = None,
    schema: str = OMOP_SCHEMA,
) -> dict[str, Any]:
    """Rebuild the ``omop`` CDM instance and return a summary.

    ``apply_constraints`` defaults to True when a vocabulary is loaded, False otherwise; pass an
    explicit value to override. Never touches ``deepphe``/``lookup`` (uses an omop-only reset).
    """
    resolved_url = get_database_url(database_url)
    logger.info(
        "Building OMOP CDM %s in schema '%s' at %s",
        cdm_schema.CDM_VERSION,
        schema,
        mask_database_url(resolved_url),
    )

    conn = connect(resolved_url)
    try:
        conn.execute("SELECT pg_advisory_lock(%s)", (_LOCK_KEY,))
        try:
            cdm_schema.reset_omop(conn, schema)
            cdm_schema.apply_ddl(conn, schema)

            vocab_loaded: dict[str, int] = {}
            if vocab_dir:
                vocab_loaded = load_vocabulary(conn, vocab_dir, schema=schema)

            etl_summary = run_etl(conn, schema=schema)

            cdm_schema.apply_primary_keys(conn, schema)

            do_constraints = (
                apply_constraints
                if apply_constraints is not None
                else bool(vocab_loaded.get("concept"))
            )
            if do_constraints:
                cdm_schema.apply_constraints(conn, schema)
            else:
                logger.warning(
                    "Skipping CDM foreign-key constraints: no vocabulary loaded. The result is "
                    "CDM-shaped but not referentially finalized; provide --vocab-dir to finalize."
                )
            cdm_schema.apply_indices(conn, schema)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_KEY,))
        conn.commit()
    finally:
        conn.close()

    result = {
        "vocabulary": vocab_loaded,
        "etl": etl_summary,
        "constraints_applied": do_constraints,
    }
    logger.info("CDM build complete: %s", result)
    return result


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - [%(levelname)-8s] - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    parser = argparse.ArgumentParser(
        description="Build the OMOP CDM 5.5 instance in the omop schema."
    )
    parser.add_argument("--database-url", default=None, help="PostgreSQL URL (default: env/local).")
    parser.add_argument(
        "--vocab-dir",
        default=None,
        help="Directory of Athena vocabulary CSVs. Required to apply foreign-key constraints.",
    )
    constraints = parser.add_mutually_exclusive_group()
    constraints.add_argument(
        "--constraints",
        dest="constraints",
        action="store_true",
        default=None,
        help="Force applying foreign-key constraints (requires a complete vocabulary).",
    )
    constraints.add_argument(
        "--no-constraints",
        dest="constraints",
        action="store_false",
        help="Skip foreign-key constraints (CDM-shaped, not referentially finalized).",
    )
    args = parser.parse_args()
    build_cdm(args.database_url, vocab_dir=args.vocab_dir, apply_constraints=args.constraints)


if __name__ == "__main__":
    main()
