"""The ``load`` command: DeepPhe output -> one viz database (plan section 4.7)."""

from __future__ import annotations

import dataclasses
import logging
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import conninfo

from dphe_db_pipeline.cancer_types import BUILTIN_CANCER_TYPES, CancerType, CancerTypeError
from dphe_db_pipeline.extractor.extractors.extract_cancers_data import ExtractionError
from dphe_db_pipeline.extractor.regenerate_data_pipeline import run_regeneration
from dphe_db_pipeline.loader.stage1 import Stage1Error, default_workers, load_sources, prescan
from dphe_db_pipeline.omop import (
    OmopError,
    check_vocabulary,
    detect_schemas,
    load_demographics,
    open_omop,
)
from dphe_db_pipeline.postgres import connect, mask_database_url, quote_ident
from dphe_db_pipeline.runs import RunDiscoveryError, RunSources, discover
from dphe_db_pipeline.state import ensure_load_state, record_step
from dphe_db_pipeline.verify import format_report, verify

logger = logging.getLogger(__name__)

BASE_FREE_BYTES = 2 * 1024**3
PER_PATIENT_BYTES = 30 * 1024
STEPS = ("stage1", "demographics", "stage3")


class LoadError(RuntimeError):
    """The load was refused or a step failed; messages never carry patient data."""


@dataclass
class LoadOptions:
    db_url: str
    runs: list[Path]
    omop_url: str | None = None
    omop_schema: str | None = None
    vocab_schema: str | None = None
    cancer_types: list[CancerType] | None = None
    work_dir: Path | None = None
    processes: int | None = None
    resume: bool = False


def _params(url: str) -> dict[str, Any]:
    return dict(conninfo.conninfo_to_dict(url))


def db_name(url: str) -> str:
    return str(_params(url).get("dbname") or _params(url).get("user") or "")


def same_database(a: str, b: str) -> bool:
    pa, pb = _params(a), _params(b)

    def key(p: dict[str, Any]) -> tuple[str, str, str]:
        host = str(p.get("host") or p.get("hostaddr") or "localhost")
        return host, str(p.get("port") or "5432"), str(p.get("dbname") or p.get("user") or "")

    return key(pa) == key(pb)


def _maintenance_url(url: str) -> str:
    params = _params(url)
    params["dbname"] = "postgres"
    return conninfo.make_conninfo(**params)


def _database_exists(url: str) -> bool:
    with psycopg.connect(_maintenance_url(url)) as conn:
        row = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (db_name(url),)
        ).fetchone()
    return row is not None


def _create_database(url: str) -> None:
    with psycopg.connect(_maintenance_url(url), autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {quote_ident(db_name(url))}")


def _readonly(url: str) -> psycopg.Connection:
    conn = psycopg.connect(url)
    conn.read_only = True
    return conn


def _inspect_target(url: str) -> bool:
    """Return True when the target already has a deepphe schema; raise if it is not usable.

    Uses a read-only connection and the catalogs (information_schema hides objects the
    role cannot see).
    """
    with _readonly(url) as conn:
        schemas = {r[0] for r in conn.execute("SELECT nspname FROM pg_namespace").fetchall()}
        has_person = conn.execute(
            "SELECT 1 FROM pg_class WHERE relname = 'person' "
            "AND relkind IN ('r', 'p', 'v', 'm', 'f') LIMIT 1"
        ).fetchone()
    if "cdm" in schemas or has_person:
        raise LoadError(
            "The target database looks like an OMOP database (cdm schema or person table)."
        )
    return "deepphe" in schemas


def _check_resume_fingerprint(url: str, fingerprint: dict[str, Any]) -> None:
    """Refuse unless the target has a load_state whose preflight fingerprint matches."""
    with _readonly(url) as conn:
        found = conn.execute("SELECT to_regclass('deepphe.load_state')").fetchone()
        row = None
        if found is not None and found[0] is not None:
            row = conn.execute(
                "SELECT detail FROM deepphe.load_state WHERE step = 'preflight'"
            ).fetchone()
    if row is None:
        raise LoadError("--resume: the target has no load state to resume.")
    stored = row[0] if isinstance(row[0], dict) else {}
    differing = sorted(
        k for k in set(stored) | set(fingerprint) if stored.get(k) != fingerprint.get(k)
    )
    if differing or row[0] != fingerprint:
        raise LoadError(
            "--resume: the inputs differ from the interrupted load in: "
            f"{', '.join(differing) or 'unknown'}."
        )


def _nearest_existing(path: Path) -> Path:
    current = path.resolve()
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def check_work_dir(work_dir: Path, patients: int) -> None:
    anchor = _nearest_existing(work_dir)
    if Path("/.dockerenv").exists() and os.stat(anchor).st_dev == os.stat("/").st_dev:
        raise LoadError(
            "The work directory is on the container's root filesystem; mount a host directory at /work."
        )
    need = BASE_FREE_BYTES + PER_PATIENT_BYTES * patients
    free = shutil.disk_usage(anchor).free
    if free < need:
        raise LoadError(
            f"The work directory has {free // 1024**2} MB free; it needs {need // 1024**2} MB."
        )


def _omop_identity(url: str | None, cdm_schema: str | None) -> dict[str, str] | None:
    """Host, port, database and CDM schema of the OMOP source (never the password)."""
    if not url:
        return None
    p = _params(url)
    return {
        "host": str(p.get("host") or p.get("hostaddr") or "localhost"),
        "port": str(p.get("port") or "5432"),
        "dbname": str(p.get("dbname") or p.get("user") or ""),
        "cdm_schema": cdm_schema or "",
    }


def _fingerprint(
    runs: list[RunSources],
    types: list[CancerType],
    omop: dict[str, str] | None,
) -> dict[str, Any]:
    sources = [s for r in runs for s in r.json_sources]
    total = 0
    for s in sources:
        if s.kind == "zip":
            total += s.path.stat().st_size
        else:
            total += sum(p.stat().st_size for p in Path(s.path).rglob("*.json"))
    return {
        "runs": [str(r.root.resolve()) for r in runs],
        "sources": len(sources),
        "bytes": total,
        "cancer_types": [[t.label, list(t.icd10), list(t.icd9)] for t in types],
        "omop": omop,
    }


def _step(
    conn: psycopg.Connection, name: str, resume: bool, fn: Callable[[], dict[str, Any]]
) -> None:
    if resume:
        row = conn.execute(
            "SELECT status FROM deepphe.load_state WHERE step = %s", (name,)
        ).fetchone()
        if row is not None and row[0] == "ok":
            logger.info("Step %s already finished; skipping (--resume).", name)
            return
    record_step(conn, name, "running")
    try:
        detail = fn()
    except Exception as exc:
        conn.rollback()
        failure = {"error": type(exc).__name__}
        if isinstance(exc, ExtractionError):
            failure["message"] = str(exc)
        record_step(conn, name, "failed", failure)
        raise
    record_step(conn, name, "ok", detail)


def _run(opts: LoadOptions) -> None:
    runs = discover(opts.runs)
    sources = [s for r in runs for s in r.json_sources]
    logger.info("Runs: %d, JSON sources: %d", len(runs), len(sources))
    if opts.omop_url and same_database(opts.db_url, opts.omop_url):
        raise LoadError(
            "--db and --omop are the same database; use a separate database for the viz."
        )

    if opts.omop_url:
        omop = open_omop(opts.omop_url)
        try:
            cdm, vocab = detect_schemas(omop, opts.omop_schema, opts.vocab_schema)
            check_vocabulary(omop, vocab)
        finally:
            omop.close()
        logger.info(
            "OMOP: %s (CDM schema %s, vocabulary schema %s)",
            mask_database_url(opts.omop_url),
            cdm,
            vocab,
        )
        opts.omop_schema, opts.vocab_schema = cdm, vocab

    exists = _database_exists(opts.db_url)
    has_deepphe = _inspect_target(opts.db_url) if exists else False
    if has_deepphe and not opts.resume:
        raise LoadError(
            "The target database already has a deepphe schema; use --resume or a new database."
        )

    scan = prescan(sources, default_workers(opts.processes))
    work_dir = opts.work_dir or Path.cwd() / "dphe-work" / db_name(opts.db_url)
    check_work_dir(work_dir, len(scan.pid_sources))
    types = opts.cancer_types if opts.cancer_types is not None else list(BUILTIN_CANCER_TYPES)
    fingerprint = _fingerprint(runs, types, _omop_identity(opts.omop_url, opts.omop_schema))

    if has_deepphe:
        _check_resume_fingerprint(opts.db_url, fingerprint)

    if not exists:
        _create_database(opts.db_url)
        logger.info("Created database %s", db_name(opts.db_url))
    conn = connect(opts.db_url)
    try:
        conn.execute("CREATE SCHEMA IF NOT EXISTS deepphe")
        conn.execute("CREATE SCHEMA IF NOT EXISTS lookup")
        conn.commit()
        ensure_load_state(conn)
        conn.commit()
        if not has_deepphe:
            record_step(conn, "preflight", "ok", fingerprint)

        def stage1() -> dict[str, Any]:
            res = load_sources(opts.db_url, runs, opts.processes, scan)
            out = dataclasses.asdict(res)
            out["docs"] = dict(res.docs)
            return out

        def demographics() -> dict[str, Any]:
            res = load_demographics(
                opts.db_url,
                opts.omop_url,
                omop_schema=opts.omop_schema,
                vocab_schema=opts.vocab_schema,
                cancer_types=types,
            )
            return dataclasses.asdict(res)

        def stage3() -> dict[str, Any]:
            run_regeneration(opts.db_url, work_dir / "extraction")
            return {}

        for name, fn in zip(STEPS, (stage1, demographics, stage3), strict=True):
            _step(conn, name, opts.resume, fn)
    finally:
        conn.close()

    report = verify(opts.db_url, expect_omop=opts.omop_url is not None, record=True)
    print(format_report(report))
    if not report.ok:
        raise LoadError("Verification failed.")


def run_load(opts: LoadOptions) -> int:
    """Run the load; return the process exit code."""
    logger.info("Target: %s", mask_database_url(opts.db_url))
    try:
        _run(opts)
    except (
        LoadError,
        OmopError,
        Stage1Error,
        RunDiscoveryError,
        CancerTypeError,
        ExtractionError,
    ) as exc:
        logger.error("%s", exc)
        return 1
    except Exception as exc:
        logger.error("Load failed: %s", type(exc).__name__)
        return 1
    logger.info("LOAD COMPLETE")
    return 0
