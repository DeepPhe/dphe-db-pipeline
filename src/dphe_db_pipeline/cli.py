"""``dphe-pipeline`` command line (plan section 4.1)."""

from __future__ import annotations

import argparse
import logging
import multiprocessing
from pathlib import Path

from dphe_db_pipeline.cancer_types import (
    BUILTIN_CANCER_TYPES,
    CancerTypeError,
    load_cancer_map,
    parse_cancer_types,
)
from dphe_db_pipeline.paths import DEFAULT_INPUT_DIR


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dphe-pipeline",
        description="Load DeepPhe output into a PostgreSQL database for the viz.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    load = sub.add_parser("load", help="Load DeepPhe run folders into a new viz database.")
    load.add_argument(
        "--db",
        required=True,
        metavar="URL",
        help="Target viz database URL (never the OMOP database).",
    )
    source = load.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--runs",
        nargs="+",
        type=Path,
        metavar="DIR",
        help="Run folders; the order is the precedence (later wins).",
    )
    source.add_argument(
        "--example", action="store_true", help="Load the bundled example patients (no OMOP)."
    )
    load.add_argument(
        "--omop",
        metavar="URL",
        help="OMOP database URL (opened read-only) for demographics and cancer types.",
    )
    load.add_argument("--omop-schema", metavar="S", help="OMOP CDM schema (detected when omitted).")
    load.add_argument(
        "--vocab-schema", metavar="S", help="OMOP vocabulary schema (detected when omitted)."
    )
    load.add_argument(
        "--cancer-types", metavar="T1,T2,...", help="Cancer types to assign (default: all)."
    )
    load.add_argument(
        "--cancer-map",
        type=Path,
        metavar="FILE",
        help="TSV of label, icd10_prefixes, icd9_prefixes; replaces the built-in types.",
    )
    load.add_argument(
        "--work-dir",
        type=Path,
        metavar="DIR",
        help="Work directory (default ./dphe-work/<db name>).",
    )
    load.add_argument(
        "--processes",
        type=int,
        metavar="N",
        help="Stage 1 worker processes (default min(cpus, 12)).",
    )
    load.add_argument(
        "--resume", action="store_true", help="Continue an interrupted load of the same inputs."
    )

    ver = sub.add_parser("verify", help="Re-run the checks on a loaded database.")
    ver.add_argument("--db", required=True, metavar="URL", help="Viz database URL.")
    ver.add_argument(
        "--omop",
        nargs="?",
        const="expected",
        metavar="URL",
        help="Also check the OMOP-derived tables.",
    )

    ph = sub.add_parser(
        "phenotypes", help="Load DeepPhe summary tables into a new schema of the OMOP database."
    )
    ph.add_argument("--omop", required=True, metavar="URL", help="OMOP database URL (writable).")
    ph.add_argument("--schema", required=True, metavar="NAME", help="New schema (must not exist).")
    ph.add_argument(
        "--runs", nargs="+", required=True, type=Path, metavar="DIR", help="Run folders, in order."
    )
    ph.add_argument("--omop-schema", metavar="S", help="OMOP CDM schema (detected when omitted).")

    cmp_ = sub.add_parser("compare", help="Compare two loaded databases (counts and digests only).")
    cmp_.add_argument("--a", required=True, metavar="URL", help="First viz database URL.")
    cmp_.add_argument("--b", required=True, metavar="URL", help="Second viz database URL.")
    return parser


def _cmd_compare(args: argparse.Namespace) -> int:
    from dphe_db_pipeline.compare import compare, format_report

    report = compare(args.a, args.b)
    print(format_report(report))
    return 0 if report.ok else 1


def _cmd_phenotypes(args: argparse.Namespace) -> int:
    from dphe_db_pipeline.omop import OmopError
    from dphe_db_pipeline.phenotypes import PhenotypesError, format_result, load_phenotypes
    from dphe_db_pipeline.runs import RunDiscoveryError

    try:
        result = load_phenotypes(args.omop, args.schema, list(args.runs), args.omop_schema)
    except (PhenotypesError, RunDiscoveryError, OmopError) as exc:
        logging.getLogger(__name__).error("%s", exc)
        return 1
    print(format_result(result))
    return 0


def _cmd_load(args: argparse.Namespace) -> int:
    from dphe_db_pipeline.load import LoadOptions, run_load

    try:
        available = (
            load_cancer_map(args.cancer_map) if args.cancer_map else list(BUILTIN_CANCER_TYPES)
        )
        types = parse_cancer_types(args.cancer_types, available)
    except (CancerTypeError, OSError) as exc:
        logging.getLogger(__name__).error("%s", exc)
        return 2
    return run_load(
        LoadOptions(
            db_url=args.db,
            runs=[DEFAULT_INPUT_DIR] if args.example else list(args.runs),
            omop_url=None if args.example else args.omop,
            omop_schema=args.omop_schema,
            vocab_schema=args.vocab_schema,
            cancer_types=types,
            work_dir=args.work_dir,
            processes=args.processes,
            resume=args.resume,
        )
    )


def _cmd_verify(args: argparse.Namespace) -> int:
    from dphe_db_pipeline.verify import format_report, verify

    report = verify(args.db, expect_omop=args.omop is not None)
    print(format_report(report))
    return 0 if report.ok else 1


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    args = build_parser().parse_args(argv)
    if args.command == "load":
        return _cmd_load(args)
    if args.command == "verify":
        return _cmd_verify(args)
    if args.command == "compare":
        return _cmd_compare(args)
    if args.command == "phenotypes":
        return _cmd_phenotypes(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
