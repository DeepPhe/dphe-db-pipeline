"""Top-level DeepPhe pipeline orchestration."""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

from dphe_db_pipeline.loader.load_to_postgres import load_files_to_db
from dphe_db_pipeline.omop_importer.run import run_omop_import
from dphe_db_pipeline.paths import (
    DEFAULT_EXTRACTION_DATA_DIR,
    DEFAULT_IMPORTER_CONFIG,
    DEFAULT_INPUT_DIR,
    DEFAULT_OMOP_DEMOGRAPHICS,
)
from dphe_db_pipeline.postgres import (
    advisory_lock,
    connect,
    foreign_cdm_schemas,
    get_database_url,
    mask_database_url,
    reset_application_schemas,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - [%(levelname)-8s] - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def _reset_postgres_output(database_url: str) -> None:
    """Reset the application schemas before a full PostgreSQL rebuild."""
    logger.info("Resetting PostgreSQL application schemas.")
    conn = connect(database_url, ensure=False)
    try:
        with advisory_lock(conn):
            foreign = foreign_cdm_schemas(conn)
            if foreign:
                raise RuntimeError(
                    "Refusing to reset: this database holds "
                    f"{', '.join(foreign)}, which the reset would not protect if it shared "
                    "a name with an application schema. Use a dedicated database."
                )
            reset_application_schemas(conn, allow_unsafe=True)
    finally:
        conn.close()


def _run_loader(
    input_dir: Path | None,
    input_zip: Path | None,
    input_zipdir: Path | None,
    database_url: str,
    max_error_fraction: float,
) -> None:
    logger.info("=" * 60)
    logger.info("STAGE 1 - Loader: loading DeepPhe files into PostgreSQL")
    logger.info("=" * 60)

    if input_zip:
        loaded, errors = load_files_to_db(".", database_url, zip_file=str(input_zip))
    elif input_zipdir:
        loaded, errors = load_files_to_db(".", database_url, zipdir=str(input_zipdir))
    else:
        if input_dir is None:
            raise ValueError("Stage 1 requires an input directory, zip file, or zip directory.")
        loaded, errors = load_files_to_db(str(input_dir), database_url)

    if loaded == 0:
        raise RuntimeError("Stage 1 did not load any files.")

    if errors:
        total = loaded + errors
        error_fraction = errors / total
        logger.warning(
            "Stage 1 loaded %d file(s) with %d error(s) (%.1f%% of %d).",
            loaded,
            errors,
            error_fraction * 100,
            total,
        )
        if error_fraction > max_error_fraction:
            raise RuntimeError(
                f"Stage 1 error rate {error_fraction:.1%} exceeds the allowed maximum of "
                f"{max_error_fraction:.1%} ({errors} of {total} file(s) failed). "
                "Raise --max-load-error-fraction to tolerate more errors."
            )

    logger.info("Stage 1 complete: loaded %d file(s).", loaded)


def _run_importer(
    config: Path,
    source_type: str | None,
    database_url: str,
    source_dir: Path | None,
    demographics: Path | None,
) -> None:
    logger.info("=" * 60)
    logger.info("STAGE 2 - Source importer: building staging/lookup schemas in PostgreSQL")
    logger.info("=" * 60)

    run_omop_import(
        config,
        source_type=source_type,
        database_url=database_url,
        source_dir=source_dir,
        json_source_path=demographics,
    )
    logger.info("Stage 2 complete.")


def _run_extractor(
    database_url: str,
    output_dir: Path,
    skip_clean: bool,
) -> None:
    from dphe_db_pipeline.extractor.regenerate_data_pipeline import run_regeneration

    logger.info("=" * 60)
    logger.info("STAGE 3 - Concept extractor")
    logger.info("=" * 60)

    run_regeneration(
        database_url=database_url,
        data_dir=output_dir,
        skip_clean=skip_clean,
    )
    logger.info("Stage 3 complete.")


def _run_cdm_build(database_url: str, vocab_dir: Path | None) -> None:
    from dphe_db_pipeline.omop_importer.cdm.build import build_cdm

    logger.info("=" * 60)
    logger.info("STAGE 4 - OMOP CDM 5.5 build")
    logger.info("=" * 60)

    build_cdm(database_url, vocab_dir=str(vocab_dir) if vocab_dir else None)
    logger.info("Stage 4 complete.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Full DeepPhe pipeline: raw NLP output -> PostgreSQL schemas -> extracted concepts."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--skip-loader",
        action="store_true",
        help="Skip Stage 1 loader. Use when deepphe.files already exists.",
    )
    parser.add_argument(
        "--skip-importer",
        action="store_true",
        help="Skip Stage 2 importer. Use when staging/lookup schemas already exist.",
    )
    parser.add_argument(
        "--skip-extractor",
        action="store_true",
        help="Skip Stage 3 extractor.",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help=(
            "Before Stage 1, DROP SCHEMA ... CASCADE on deepphe, staging, lookup and omop and "
            "recreate them. Off by default: without it Stage 1 adds to what is already there."
        ),
    )
    parser.add_argument(
        "--only-loader",
        action="store_true",
        help="Run Stage 1 loader only, then stop.",
    )
    parser.add_argument(
        "--only-importer",
        action="store_true",
        help="Run through Stage 2 importer, then stop.",
    )

    input_group = parser.add_mutually_exclusive_group()
    input_group.add_argument(
        "--input-dir",
        type=Path,
        default=DEFAULT_INPUT_DIR,
        metavar="DIR",
        help=(
            "Directory of DeepPhe NLP output files to load in Stage 1 "
            f"(default: {DEFAULT_INPUT_DIR})."
        ),
    )
    input_group.add_argument(
        "--input-zip",
        type=Path,
        default=None,
        metavar="FILE",
        help="Single zip archive of DeepPhe output files to load in Stage 1.",
    )
    input_group.add_argument(
        "--input-zipdir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Directory tree of zip archives to load in Stage 1.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL DATABASE_URL (default: env DATABASE_URL or local Docker Compose URL).",
    )

    parser.add_argument(
        "--omop-config",
        dest="omop_config",
        type=Path,
        default=DEFAULT_IMPORTER_CONFIG,
        help=f"Path to the OMOP importer config file (default: {DEFAULT_IMPORTER_CONFIG}).",
    )
    parser.add_argument(
        "--source-type",
        choices=("csv", "mysql", "json"),
        default=None,
        help="Override SOURCE_TYPE for Stage 2 (csv | mysql | json).",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Directory of Stage 2 CSV source tables. Sets SOURCE_DIR for --source-type csv.",
    )
    parser.add_argument(
        "--demographics",
        type=Path,
        default=None,
        metavar="PATH",
        help=(
            "Path to the Stage 2 demographics JSON file. Sets JSON_SOURCE_PATH. "
            "Defaults to bundled example demographics JSON when using the bundled example input."
        ),
    )

    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_EXTRACTION_DATA_DIR,
        metavar="DIR",
        help=(
            "Directory for Stage 3 CSVs and patient_summaries.jsonl "
            f"(default: {DEFAULT_EXTRACTION_DATA_DIR})."
        ),
    )
    parser.add_argument(
        "--skip-clean",
        action="store_true",
        help="Pass --skip-clean to Stage 3 (do not delete existing extracted CSVs).",
    )
    parser.add_argument(
        "--max-load-error-fraction",
        type=float,
        default=0.0,
        metavar="FRACTION",
        help=(
            "Maximum fraction of Stage 1 files that may fail to load before the stage is "
            "treated as failed (default: 0.0 -- fail on any error). Raise toward 1 to "
            "tolerate more errors; 1 ignores errors as long as at least one file loads."
        ),
    )
    parser.add_argument(
        "--build-cdm",
        action="store_true",
        help=(
            "Run Stage 4: build the canonical OMOP CDM 5.5 instance in the omop schema "
            "(structure + ETL). Foreign-key constraints require --vocab-dir."
        ),
    )
    parser.add_argument(
        "--vocab-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help=(
            "Directory of Athena vocabulary CSVs for Stage 4. Loading a vocabulary is required "
            "to apply CDM foreign-key constraints; implies --build-cdm."
        ),
    )
    return parser


def _uses_default_example_input(args: argparse.Namespace) -> bool:
    """Return True when Stage 1 is pointed at the bundled DeepPhe example output."""
    return (
        args.input_zip is None
        and args.input_zipdir is None
        and args.input_dir is not None
        and args.input_dir.resolve() == DEFAULT_INPUT_DIR.resolve()
    )


def _apply_default_example_omop(args: argparse.Namespace) -> None:
    """Use bundled OMOP JSON for the bundled DeepPhe example unless explicitly overridden."""
    if (
        not args.demographics
        and not args.source_dir
        and args.source_type is None
        and _uses_default_example_input(args)
    ):
        args.demographics = DEFAULT_OMOP_DEMOGRAPHICS
        args.source_type = "json"
        logger.info("Using bundled example OMOP demographics: %s", args.demographics)


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    _apply_default_example_omop(args)

    if args.demographics and args.source_type is None:
        args.source_type = "json"

    if args.source_dir and args.source_type is None:
        args.source_type = "csv"

    if args.demographics and args.source_type != "json":
        parser.error("--demographics can only be used with --source-type json.")

    if args.source_dir and args.source_type != "csv":
        parser.error("--source-dir can only be used with --source-type csv.")

    if args.only_loader and args.skip_loader:
        parser.error("--only-loader and --skip-loader cannot be used together.")
    if args.only_loader and args.only_importer:
        parser.error("--only-loader and --only-importer cannot be used together.")
    if args.reset and args.skip_loader:
        parser.error("--reset runs before Stage 1, so it cannot be combined with --skip-loader.")

    effective_source_type = (args.source_type or os.getenv("SOURCE_TYPE") or "csv").lower()
    if (
        not args.skip_importer
        and not args.only_loader
        and effective_source_type == "csv"
        and not args.source_dir
        and not os.getenv("SOURCE_DIR")
    ):
        parser.error(
            "Stage 2 SOURCE_TYPE=csv requires --source-dir or SOURCE_DIR. "
            "--input-dir only controls Stage 1 DeepPhe NLP input."
        )

    if not args.skip_loader and not (args.input_dir or args.input_zip or args.input_zipdir):
        parser.error(
            "Stage 1 requires one of --input-dir, --input-zip, or --input-zipdir. "
            "Use --skip-loader to skip the loader stage."
        )

    logger.info("=" * 60)
    logger.info("DEEPPHE FULL PIPELINE")
    logger.info("Working directory: %s", Path.cwd())
    logger.info("=" * 60)

    database_url = get_database_url(args.database_url)
    output_dir = args.output_dir.resolve()
    logger.info("Database URL: %s", mask_database_url(database_url))

    try:
        if args.reset:
            _reset_postgres_output(database_url)

        if not args.skip_loader:
            _run_loader(
                input_dir=args.input_dir.resolve() if args.input_dir else None,
                input_zip=args.input_zip.resolve() if args.input_zip else None,
                input_zipdir=args.input_zipdir.resolve() if args.input_zipdir else None,
                database_url=database_url,
                max_error_fraction=args.max_load_error_fraction,
            )
            if args.only_loader:
                logger.info("PIPELINE COMPLETE (Stage 1 only)")
                return 0

        if not args.skip_importer:
            config = args.omop_config.resolve()
            if not config.exists():
                raise FileNotFoundError(f"Config not found: {config}")
            _run_importer(
                config=config,
                source_type=args.source_type,
                database_url=database_url,
                source_dir=args.source_dir.resolve() if args.source_dir else None,
                demographics=args.demographics.resolve() if args.demographics else None,
            )
            if args.only_importer:
                logger.info("PIPELINE COMPLETE (Stage 1 and Stage 2)")
                return 0

        if not args.skip_extractor:
            _run_extractor(
                database_url=database_url,
                output_dir=output_dir,
                skip_clean=args.skip_clean,
            )

        if args.build_cdm or args.vocab_dir:
            _run_cdm_build(
                database_url=database_url,
                vocab_dir=args.vocab_dir.resolve() if args.vocab_dir else None,
            )
    except Exception as exc:
        logger.error("Pipeline failed: %s", exc, exc_info=True)
        return 1

    logger.info("=" * 60)
    logger.info("PIPELINE COMPLETE")
    logger.info("=" * 60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
