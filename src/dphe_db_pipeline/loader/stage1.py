"""Stage 1 planning: name helpers, pre-scan and precedence (plan sections 4.2-4.3)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import psycopg

from dphe_db_pipeline import docdates
from dphe_db_pipeline.loader.compression import build_compressor, maybe_compress
from dphe_db_pipeline.postgres import DEEPPHE_SCHEMA, connect, fetchone_required, table_ref
from dphe_db_pipeline.runs import RunSources, Source

logger = logging.getLogger(__name__)

def _basename(name: str) -> str:
    """Return just the file's basename, dropping any directory prefix.

    Zip entries always use forward slashes, and directory-walk keys are
    normalized to forward slashes via as_posix(), so splitting on '/' is
    correct regardless of the host OS.
    """
    return name.rsplit('/', 1)[-1]


_DEEPPHE_DOC_ID_RE = re.compile(r'^(?P<patient_id>.+)_\d{14}_D_(?P<document_number>\d+)$')
_DEEPPHE_DOC_FILENAME_RE = re.compile(
    r'^(?P<patient_id>.+)_\d{14}_D_(?P<document_number>\d+)_Doc\.json$'
)


def _extract_doc_parts(base_name: str, document: dict) -> tuple[str, str]:
    """Return patient id and document number from a timestamped DeepPhe document."""
    for candidate in (document.get('id'), base_name.removesuffix('_Doc.json')):
        match = _DEEPPHE_DOC_ID_RE.match(str(candidate or ''))
        if match:
            return match.group('patient_id'), match.group('document_number')

    match = _DEEPPHE_DOC_FILENAME_RE.match(base_name)
    return (match.group('patient_id'), match.group('document_number')) if match else ('', '')


def _storage_entry(name: str, content: bytes) -> str:
    """Return the storage key for an input file.

    DeepPhe document filenames include a run timestamp, so repeated pipeline
    runs can otherwise store the same source report many times under different
    keys. For timestamped ``*_Doc.json`` rows, key by patient plus stable
    document name while leaving non-document files on their basename.
    """
    base = _basename(name)
    if not base.endswith('_Doc.json'):
        return base

    try:
        document = json.loads(content.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return base

    if not isinstance(document, dict):
        return base

    patient_id, _document_number = _extract_doc_parts(base, document)
    document_name = str(document.get('name') or '').strip()
    if not patient_id or not document_name:
        return base

    stable_stem = _basename(document_name).removesuffix('.json')
    if not stable_stem:
        return base

    if stable_stem.startswith(f'{patient_id}_'):
        return f'{stable_stem.removesuffix("_Doc")}_Doc.json'

    return f'{patient_id}_{stable_stem.removesuffix("_Doc")}_Doc.json'

# OS/filesystem metadata files that should never be ingested as patient data.
_IGNORED_BASENAMES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})


def _is_metadata_file(name: str) -> bool:
    """True for OS/editor junk files that should be skipped during loading.

    ``name`` may be a full path or zip entry (forward-slash separated).
    """
    base = _basename(name)
    if base in _IGNORED_BASENAMES:
        return True
    # macOS AppleDouble resource forks ("._foo.json").
    if base.startswith("._"):
        return True
    # macOS zip resource-fork tree.
    if name == "__MACOSX" or name.startswith("__MACOSX/") or "/__MACOSX/" in name:
        return True
    return False

_PATIENT_JSON_SUFFIXES = ("_Cancers.json", "_Concepts.json")


def patient_id_of(entry_name: str) -> str | None:
    """Patient id of an entry name, or None for names that carry no patient id.

    ``<pid>.json``, ``<pid>_Cancers.json``, ``<pid>_Concepts.json`` and timestamped Docs
    (``<pid>_<14 digits>_D_<n>_Doc.json``) have one.
    """
    base = _basename(entry_name)
    if not base.endswith(".json"):
        return None
    match = _DEEPPHE_DOC_FILENAME_RE.match(base)
    if match:
        return match.group("patient_id")
    if base.endswith("_Doc.json"):
        return None
    for suffix in _PATIENT_JSON_SUFFIXES:
        if base.endswith(suffix):
            return base.removesuffix(suffix) or None
    return base.removesuffix(".json") or None


@dataclass
class Prescan:
    """Which sources (by rank) hold each patient id, and each key with no patient id."""

    pid_sources: dict[str, set[int]] = field(default_factory=dict)
    key_sources: dict[str, set[int]] = field(default_factory=dict)
    entries: dict[int, int] = field(default_factory=dict)

    def multi_source_pids(self) -> set[str]:
        return {pid for pid, ranks in self.pid_sources.items() if len(ranks) > 1}

    def multi_source_keys(self) -> set[str]:
        return {key for key, ranks in self.key_sources.items() if len(ranks) > 1}


def source_entry_names(source: Source) -> list[str]:
    """Entry names of one source (zip name list, or relative paths of a loose directory)."""
    if source.kind == "zip":
        with ZipFile(source.path) as zf:
            names = zf.namelist()
    else:
        names = []
        for dirpath, dirnames, filenames in os.walk(source.path):
            dirnames[:] = sorted(d for d in dirnames if ".attempt_" not in d)
            for fname in sorted(f for f in filenames if f.endswith(".json")):
                rel = os.path.relpath(os.path.join(dirpath, fname), source.path)
                names.append(rel.replace(os.sep, "/"))
    return [n for n in names if not n.endswith("/") and not _is_metadata_file(n)]


def default_workers(processes: int | None = None) -> int:
    """Worker count shared by the pre-scan and Stage 1: the flag, else min(cpus, 12)."""
    return processes if processes and processes > 0 else min(os.cpu_count() or 4, 12)


def _scan_one(source: Source) -> tuple[int, list[str]]:
    return source.rank, source_entry_names(source)


def prescan(sources: list[Source], processes: int = 1) -> Prescan:
    """Read name lists only, in parallel, and index patients and keys by source rank."""
    if processes > 1 and len(sources) > 1:
        try:
            with ProcessPoolExecutor(processes) as pool:
                results = list(pool.map(_scan_one, sources))
        except BrokenProcessPool as exc:
            raise Stage1Error(WORKER_DIED_MESSAGE) from exc
    else:
        results = [_scan_one(s) for s in sources]

    pids: dict[str, set[int]] = defaultdict(set)
    keys: dict[str, set[int]] = defaultdict(set)
    result = Prescan()
    for rank, names in sorted(results):
        result.entries[rank] = len(names)
        for name in names:
            pid = patient_id_of(name)
            if pid is not None:
                pids[pid].add(rank)
            else:
                keys[_basename(name)].add(rank)
    result.pid_sources = dict(pids)
    result.key_sources = dict(keys)
    return result


# ---------------------------------------------------------------------------
# Writer (plan section 4.3, steps 2-4)
# ---------------------------------------------------------------------------

BATCH_ROWS = 2000
MIN_COMPRESS_BYTES = 512


class Stage1Error(RuntimeError):
    """Stage 1 failed; the message never contains entry names."""


WORKER_DIED_MESSAGE = (
    "A Stage 1 worker process died unexpectedly (it was probably killed for using too much "
    "memory); try fewer --processes."
)


@dataclass
class Stage1Result:
    sources: int = 0
    entries: int = 0
    errors: int = 0
    rows_direct: int = 0
    rows_staged: int = 0
    intra_source_dupes: int = 0
    staged_superseded: int = 0
    conflicts: int = 0
    conflicts_differing: int = 0
    files_rows: int = 0
    docs: Counter[str] = field(default_factory=Counter)


def _t(name: str) -> str:
    return table_ref(name, DEEPPHE_SCHEMA)


def ensure_stage1_tables(conn: psycopg.Connection) -> None:
    conn.execute(f"CREATE SCHEMA IF NOT EXISTS {DEEPPHE_SCHEMA}")
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {_t('files')} (filename TEXT PRIMARY KEY, "
        "content bytea NOT NULL, encoding TEXT NOT NULL DEFAULT 'raw')"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS files_filename_pattern "
        f"ON {_t('files')} (filename text_pattern_ops)"
    )
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {_t('doc_date_fix')} "
        "(filename TEXT PRIMARY KEY, old_date TEXT, new_date TEXT)"
    )
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {_t('load_sources')} (rank INT PRIMARY KEY, run_label TEXT, "
        "run_path TEXT, source_path TEXT, kind TEXT, entries INT, rows_direct INT, "
        "rows_staged INT, docs INT, dates_fixed INT, dates_fixed_no_date INT, "
        "dates_already_ok INT, dates_underivable INT, undecodable INT, "
        "fallback_reserialised INT, intra_source_dupes INT, errors INT, raw_bytes BIGINT)"
    )
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {_t('load_conflicts')} (filename TEXT PRIMARY KEY, "
        "candidates INT, distinct_contents INT, winner_rank INT)"
    )
    conn.execute(f"DROP TABLE IF EXISTS {_t('load_multi_stage')}")
    conn.execute(
        f"CREATE UNLOGGED TABLE {_t('load_multi_stage')} (filename TEXT, rank INT, "
        "entry_index INT, sha256 bytea, content bytea, encoding TEXT, old_date TEXT, "
        "new_date TEXT)"
    )
    conn.commit()


_WORKER: dict[str, Any] = {}


def _init_worker(database_url: str, pids: frozenset[str], keys: frozenset[str]) -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO)
    _WORKER.update(url=database_url, pids=pids, keys=keys)


def _read_entries(source: Source, names: list[str]) -> Any:
    if source.kind == "zip":
        with ZipFile(source.path) as zf:
            for name in names:
                yield name, zf.read(name)
    else:
        for name in names:
            yield name, (Path(source.path) / name).read_bytes()


def _process_source(job: tuple[Source, str, str]) -> dict[str, Any]:
    source, run_path, _unused = job
    stats: Counter[str] = Counter()
    pids: frozenset[str] = _WORKER["pids"]
    keys: frozenset[str] = _WORKER["keys"]
    algo, _comp, compress_fn = build_compressor("zstd", 1)
    direct: dict[str, tuple[str, bytes, str]] = {}
    audit: dict[str, tuple[str | None, str]] = {}
    dup_info: dict[str, list[Any]] = {}
    direct_digests: dict[str, bytes] = {}
    staged: list[tuple[Any, ...]] = []
    try:
        names = source_entry_names(source)
        stats["entries"] = len(names)
        reader = _read_entries(source, names)
        for index, name in enumerate(names):
            try:
                _name, raw = next(reader)
                key = _storage_entry(name, raw)
                old = new = None
                if _basename(name).endswith("_Doc.json"):
                    stats["docs"] += 1
                    res = docdates.fix(raw, None, key)
                    stats["dates_" + res.status] += 1
                    stats["fallback_reserialised"] += int(res.fallback)
                    if res.status in ("fixed", "fixed_no_date"):
                        old, new = res.old, res.new
                        raw = res.raw_out
                stats["raw_bytes"] += len(raw)
                store, encoding = maybe_compress(raw, algo, compress_fn, MIN_COMPRESS_BYTES)
                pid = patient_id_of(name)
                is_multi = (pid in pids) if pid is not None else (_basename(name) in keys)
                digest = hashlib.sha256(raw).digest()
                if is_multi:
                    staged.append((key, source.rank, index, digest, store, encoding, old, new))
                    continue
                if key in direct:
                    stats["intra_source_dupes"] += 1
                    info = dup_info.setdefault(key, [1, {direct_digests[key]}])
                    info[0] += 1
                    info[1].add(digest)
                if new is not None:
                    audit[key] = (old, new)
                else:
                    audit.pop(key, None)
                direct[key] = (key, store, encoding)
                direct_digests[key] = digest
            except Exception as exc:
                logger.error(
                    "Entry %d of source rank %d failed: %s", index, source.rank, type(exc).__name__
                )
                stats["errors"] += 1
    except Exception as exc:
        logger.error("Source rank %d unreadable: %s", source.rank, type(exc).__name__)
        stats["errors"] += max(stats["entries"], 1)
        stats["unreadable"] = 1
        return {"rank": source.rank, "stats": dict(stats), "ok": False}

    conn = connect(_WORKER["url"])
    try:
        with conn.transaction():
            cur = conn.cursor()
            rows = list(direct.values())
            for i in range(0, len(rows), BATCH_ROWS):
                cur.executemany(
                    f"INSERT INTO {_t('files')} (filename, content, encoding) VALUES (%s, %s, %s) "
                    "ON CONFLICT (filename) DO UPDATE SET content = EXCLUDED.content, "
                    "encoding = EXCLUDED.encoding",
                    rows[i : i + BATCH_ROWS],
                )
            arows = [(k, o, n) for k, (o, n) in audit.items()]
            for i in range(0, len(arows), BATCH_ROWS):
                cur.executemany(
                    f"INSERT INTO {_t('doc_date_fix')} (filename, old_date, new_date) "
                    "VALUES (%s, %s, %s) ON CONFLICT (filename) DO NOTHING",
                    arows[i : i + BATCH_ROWS],
                )
            crows = [(k, v[0], len(v[1]), source.rank) for k, v in dup_info.items()]
            cur.executemany(
                f"INSERT INTO {_t('load_conflicts')} (filename, candidates, distinct_contents, "
                "winner_rank) VALUES (%s, %s, %s, %s) ON CONFLICT (filename) DO NOTHING",
                crows,
            )
            if staged:
                with cur.copy(
                    f"COPY {_t('load_multi_stage')} (filename, rank, entry_index, sha256, "
                    "content, encoding, old_date, new_date) FROM STDIN"
                ) as cp:
                    for row in staged:
                        cp.write_row(row)
            cur.execute(
                f"INSERT INTO {_t('load_sources')} VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
                "%s,%s,%s,%s,%s,%s) ON CONFLICT (rank) DO UPDATE SET entries = EXCLUDED.entries, "
                "rows_direct = EXCLUDED.rows_direct, rows_staged = EXCLUDED.rows_staged, "
                "docs = EXCLUDED.docs, dates_fixed = EXCLUDED.dates_fixed, "
                "dates_fixed_no_date = EXCLUDED.dates_fixed_no_date, "
                "dates_already_ok = EXCLUDED.dates_already_ok, "
                "dates_underivable = EXCLUDED.dates_underivable, "
                "undecodable = EXCLUDED.undecodable, "
                "fallback_reserialised = EXCLUDED.fallback_reserialised, "
                "intra_source_dupes = EXCLUDED.intra_source_dupes, errors = EXCLUDED.errors, "
                "raw_bytes = EXCLUDED.raw_bytes",
                (
                    source.rank,
                    source.run_label,
                    run_path,
                    source.relative_path,
                    source.kind,
                    stats["entries"],
                    len(direct),
                    len(staged),
                    stats["docs"],
                    stats["dates_fixed"],
                    stats["dates_fixed_no_date"],
                    stats["dates_already_ok"],
                    stats["dates_underivable"],
                    stats["dates_undecodable"],
                    stats["fallback_reserialised"],
                    stats["intra_source_dupes"],
                    stats["errors"],
                    stats["raw_bytes"],
                ),
            )
    except Exception as exc:
        logger.error("Writing source rank %d failed: %s", source.rank, type(exc).__name__)
        return {"rank": source.rank, "stats": dict(stats), "ok": False}
    finally:
        conn.close()
    stats["rows_direct"] = len(direct)
    stats["rows_staged"] = len(staged)
    return {"rank": source.rank, "stats": dict(stats), "ok": True}


def load_sources(
    database_url: str,
    runs: list[RunSources],
    processes: int | None = None,
    scan: Prescan | None = None,
) -> Stage1Result:
    """Load every JSON source of ``runs`` into ``deepphe.files`` with fixed precedence."""
    workers = default_workers(processes)
    sources = [s for run in runs for s in run.json_sources]
    roots = {s.rank: str(run.root) for run in runs for s in run.json_sources}
    conn = connect(database_url)
    try:
        ensure_stage1_tables(conn)
        conn.execute(f"TRUNCATE {_t('load_conflicts')}")
        files_before = fetchone_required(conn.execute(f"SELECT count(*) FROM {_t('files')}"))[0]
        conn.commit()

        if scan is None:
            try:
                scan = prescan(sources, workers)
            except Exception as exc:
                raise Stage1Error(f"Pre-scan failed: {type(exc).__name__}") from exc
        pids = frozenset(scan.multi_source_pids())
        keys = frozenset(scan.multi_source_keys())
        logger.info(
            "Stage 1: %d sources, %d multi-source patients, %d multi-source keys",
            len(sources),
            len(pids),
            len(keys),
        )

        jobs = [(s, roots[s.rank], "") for s in sources]
        if workers > 1 and len(jobs) > 1:
            try:
                with ProcessPoolExecutor(
                    workers, initializer=_init_worker, initargs=(database_url, pids, keys)
                ) as pool:
                    outcomes = list(pool.map(_process_source, jobs))
            except BrokenProcessPool as exc:
                raise Stage1Error(WORKER_DIED_MESSAGE) from exc
        else:
            _init_worker(database_url, pids, keys)
            outcomes = [_process_source(j) for j in jobs]

        result = Stage1Result(sources=len(sources))
        failed = 0
        for out in outcomes:
            st = out["stats"]
            result.entries += st.get("entries", 0)
            result.errors += st.get("errors", 0)
            result.rows_direct += st.get("rows_direct", 0)
            result.rows_staged += st.get("rows_staged", 0)
            result.intra_source_dupes += st.get("intra_source_dupes", 0)
            for k in ("docs", "dates_fixed", "dates_fixed_no_date", "dates_already_ok",
                      "dates_underivable", "dates_undecodable", "fallback_reserialised"):
                result.docs[k] += st.get(k, 0)
            failed += 0 if out["ok"] else 1
        if failed or result.errors:
            raise Stage1Error(
                f"Stage 1 failed: {failed} source(s) unusable, {result.errors} entry error(s)"
            )

        with conn.transaction():
            stage = _t("load_multi_stage")
            conn.execute(
                f"INSERT INTO {_t('files')} (filename, content, encoding) "
                f"SELECT DISTINCT ON (filename) filename, content, encoding FROM {stage} "
                "ORDER BY filename, rank DESC, entry_index DESC "
                "ON CONFLICT (filename) DO UPDATE SET content = EXCLUDED.content, "
                "encoding = EXCLUDED.encoding"
            )
            conn.execute(
                f"INSERT INTO {_t('doc_date_fix')} (filename, old_date, new_date) "
                f"SELECT filename, old_date, new_date FROM ("
                f"SELECT DISTINCT ON (filename) filename, old_date, new_date FROM {stage} "
                "ORDER BY filename, rank DESC, entry_index DESC) winner "
                "WHERE new_date IS NOT NULL "
                "ON CONFLICT (filename) DO NOTHING"
            )
            conn.execute(
                f"INSERT INTO {_t('load_conflicts')} (filename, candidates, distinct_contents, "
                f"winner_rank) SELECT filename, count(*), count(DISTINCT sha256), max(rank) "
                f"FROM {stage} GROUP BY filename HAVING count(*) > 1 "
                "ON CONFLICT (filename) DO NOTHING"
            )
            staged_distinct = fetchone_required(
                conn.execute(f"SELECT count(DISTINCT filename) FROM {stage}")
            )[0]
            conn.execute(f"DROP TABLE {stage}")
        result.staged_superseded = result.rows_staged - staged_distinct
        row = fetchone_required(
            conn.execute(
                f"SELECT count(*), count(*) FILTER (WHERE distinct_contents > 1) "
                f"FROM {_t('load_conflicts')}"
            )
        )
        result.conflicts, result.conflicts_differing = row[0], row[1]
        result.files_rows = fetchone_required(conn.execute(f"SELECT count(*) FROM {_t('files')}"))[0]
        conn.commit()
    finally:
        conn.close()

    expected = result.entries - result.intra_source_dupes - result.staged_superseded
    ok = (
        result.files_rows - files_before == expected
        if files_before == 0
        else result.files_rows >= files_before
    )
    if not ok:
        raise Stage1Error(
            f"Stage 1 accounting mismatch: expected {expected} new rows, "
            f"files holds {result.files_rows} (was {files_before})"
        )
    logger.info(
        "Stage 1 complete: %d entries, %d rows in files, %d conflicts (%d differing)",
        result.entries,
        result.files_rows,
        result.conflicts,
        result.conflicts_differing,
    )
    return result
