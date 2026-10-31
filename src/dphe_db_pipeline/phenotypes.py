"""Load DeepPhe summary tables (``DeepPhe_Table*.bsv``) into a new schema of an OMOP database.

Plan section 4.9. Everything is validated before anything is written, the load is one
transaction, and the tool never drops a schema. Output holds counts only.
"""

from __future__ import annotations

import io
import logging
import os
import re
import zipfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg

from dphe_db_pipeline.omop import OmopError, detect_schemas
from dphe_db_pipeline.postgres import mask_database_url, quote_ident
from dphe_db_pipeline.runs import RunSources, discover

logger = logging.getLogger(__name__)

SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
PIPELINE_VERSION = "2.0.0"
ID_BATCH = 50_000


class PhenotypesError(RuntimeError):
    """The table files or the target cannot be loaded."""


@dataclass
class TableFile:
    run: str
    root: Path
    path: Path

    @property
    def relative(self) -> str:
        return self.path.relative_to(self.root).as_posix()


@dataclass
class PhenotypesResult:
    schema: str = ""
    files: int = 0
    rows: int = 0
    patients: int = 0
    json_rows: int = 0
    rows_per_run: dict[str, int] = field(default_factory=dict)


def _open_lines(path: Path) -> Iterator[str]:
    """Yield the lines of a BSV or single-entry BSV zip without their newline."""
    if path.name.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            if len(names) != 1:
                raise PhenotypesError(
                    f"A .bsv.zip must hold exactly one entry ({len(names)} found in one file)."
                )
            with zf.open(names[0]) as raw:
                for line in io.TextIOWrapper(raw, encoding="utf-8", newline="\n"):
                    yield line.rstrip("\n")
    else:
        with open(path, encoding="utf-8", newline="\n") as handle:
            for line in handle:
                yield line.rstrip("\n")


def _table_files(runs: list[RunSources]) -> list[TableFile]:
    return [TableFile(run.label, run.root, p) for run in runs for p in run.table_files]


def _read_header(tf: TableFile) -> list[str]:
    for line in _open_lines(tf.path):
        return line.split("|")
    raise PhenotypesError("A table file is empty.")


def _check_header(header: list[str]) -> list[str]:
    if header[0] != "PatientID":
        raise PhenotypesError("The first column of a table file is not PatientID.")
    names = [h.lower() for h in header[1:]]
    if len(set(names + ["row_id", "patient_id", "person_id"])) != len(names) + 3:
        raise PhenotypesError("Column names collide once lowercased (or with a reserved name).")
    for name in names:
        if not IDENT_RE.match(name):
            raise PhenotypesError("A column name is not a plain identifier after lowercasing.")
    return names


def _scan(files: list[TableFile]) -> tuple[list[str], Counter[str], set[str]]:
    """Validate every file. Return (original header, rows per run, patient ids)."""
    header: list[str] | None = None
    per_run: Counter[str] = Counter()
    patients: set[str] = set()
    bad_ids = 0
    bad_fields = 0
    for tf in files:
        this = _read_header(tf)
        if header is None:
            header = this
        elif this != header:
            raise PhenotypesError("Table files do not all have the same header.")
        for n, line in enumerate(_open_lines(tf.path)):
            if n == 0:
                continue
            fields = line.split("|")
            if len(fields) != len(header):
                bad_fields += 1
                continue
            pid = fields[0]
            if not pid.isascii() or not pid.isdigit():
                bad_ids += 1
                continue
            patients.add(pid)
            per_run[tf.run] += 1
    assert header is not None
    if bad_fields:
        raise PhenotypesError(f"{bad_fields} data lines do not have the header's field count.")
    if bad_ids:
        raise PhenotypesError(f"{bad_ids} rows have a PatientID that is not numeric.")
    return header, per_run, patients


def _missing_persons(
    conn: psycopg.Connection, cdm: str, patients: set[str]
) -> int:
    ids = sorted(int(p) for p in patients)
    found = 0
    for i in range(0, len(ids), ID_BATCH):
        row = conn.execute(
            f"SELECT count(*) FROM {quote_ident(cdm)}.person WHERE person_id = ANY(%s)",
            (ids[i : i + ID_BATCH],),
        ).fetchone()
        found += int(row[0]) if row else 0
    return len(ids) - found


def _json_index(runs: list[RunSources]) -> Iterator[tuple[str, str, str, int]]:
    """Yield (patient_id, run, json source relative to run, doc count)."""
    from dphe_db_pipeline.loader.stage1 import _basename, _is_metadata_file, patient_id_of

    for run in runs:
        for src in run.json_sources:
            counts: Counter[str] = Counter()
            names: list[str]
            if src.kind == "zip":
                with zipfile.ZipFile(src.path) as zf:
                    names = zf.namelist()
            else:
                names = [
                    p.relative_to(src.path).as_posix()
                    for p in src.path.rglob("*.json")
                    if p.is_file()
                ]
            for name in names:
                if name.endswith("/") or _is_metadata_file(name):
                    continue
                pid = patient_id_of(name)
                if pid is None:
                    continue
                counts[pid] += 1 if _basename(name).endswith("_Doc.json") else 0
            for pid, docs in counts.items():
                yield pid, run.label, src.relative_path, docs


def load_phenotypes(
    omop_url: str,
    schema: str,
    run_paths: list[Path],
    omop_schema: str | None = None,
) -> PhenotypesResult:
    if not SCHEMA_RE.match(schema):
        raise PhenotypesError("The schema name must match ^[a-z_][a-z0-9_]*$.")
    runs = discover(run_paths)
    files = _table_files(runs)
    if not files:
        raise PhenotypesError("No DeepPhe_Table*.bsv or .bsv.zip files were found in the runs.")
    header, per_run, patients = _scan(files)
    names = _check_header(header)
    total_rows = sum(per_run.values())
    logger.info(
        "Found %d table files, %d rows, %d patients in %d runs",
        len(files),
        total_rows,
        len(patients),
        len(runs),
    )

    result = PhenotypesResult(
        schema=schema,
        files=len(files),
        rows=total_rows,
        patients=len(patients),
        rows_per_run=dict(per_run),
    )
    sch = quote_ident(schema)
    with psycopg.connect(omop_url) as conn:
        try:
            cdm, _vocab = detect_schemas(conn, omop_schema, None)
        except OmopError as exc:
            raise PhenotypesError(str(exc)) from exc
        if conn.execute(
            "SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,)
        ).fetchone():
            raise PhenotypesError(
                f"Schema {schema} already exists in {mask_database_url(omop_url)}. This tool never "
                f"drops: to replace it, run DROP SCHEMA {schema} CASCADE yourself first."
            )
        missing = _missing_persons(conn, cdm, patients)
        if missing:
            raise PhenotypesError(
                f"{missing} PatientIDs are not a {cdm}.person_id; nothing was written."
            )
        conn.rollback()

        has_doc_count = "doc_count" in names
        col_defs = ",\n".join(f"  {quote_ident(n)} text" for n in names)
        extra = (
            ",\n  doc_count_n int generated always as (nullif(doc_count, '')::int) stored"
            if has_doc_count
            else ""
        )
        with conn.transaction():
            conn.execute(f"CREATE SCHEMA {sch}")
            conn.execute(
                f"CREATE TABLE {sch}.patient_result (\n"
                "  row_id bigint primary key,\n  patient_id text not null,\n"
                "  person_id bigint generated always as (patient_id::bigint) stored,\n"
                f"{col_defs}{extra})"
            )
            conn.execute(
                f"CREATE TABLE {sch}.row_provenance (\n"
                f"  row_id bigint primary key references {sch}.patient_result(row_id),\n"
                "  patient_id text not null, run text not null, source_file text not null,\n"
                "  line int not null, rows_for_patient int not null, runs_for_patient int not null)"
            )
            conn.execute(
                f"CREATE TABLE {sch}.json_index (patient_id text not null, run text not null,\n"
                "  json_zip text not null, doc_files int not null, has_table_row boolean not null)"
            )
            conn.execute(
                f"CREATE TABLE {sch}.load_source (loaded_at timestamptz not null default now(),\n"
                "  run text not null, root text not null, file text not null, bytes bigint not null,\n"
                "  mtime timestamptz not null, rows_loaded bigint not null,\n"
                "  pipeline_version text not null)"
            )

            prov: list[tuple[int, str, str, str, int]] = []
            row_id = 0
            col_list = ", ".join(["row_id", "patient_id", *(quote_ident(n) for n in names)])
            sent: Counter[str] = Counter()
            sent_per_file: Counter[int] = Counter()
            with conn.cursor() as cur:
                with cur.copy(
                    f"COPY {sch}.patient_result ({col_list}) FROM STDIN"
                ) as copy:
                    for file_no, tf in enumerate(files):
                        for n, line in enumerate(_open_lines(tf.path)):
                            if n == 0:
                                continue
                            row_id += 1
                            fields = line.split("|")
                            copy.write_row([row_id, *fields])
                            prov.append((row_id, fields[0], tf.run, tf.relative, n + 1))
                            sent[tf.run] += 1
                            sent_per_file[file_no] += 1
            if row_id != total_rows or sum(sent.values()) != total_rows:
                raise PhenotypesError("Rows sent differ from the data lines read.")

            rows_for: Counter[str] = Counter(p[1] for p in prov)
            runs_for: dict[str, set[str]] = {}
            for _rid, pid, run, _src, _line in prov:
                runs_for.setdefault(pid, set()).add(run)
            with conn.cursor() as cur:
                with cur.copy(f"COPY {sch}.row_provenance FROM STDIN") as copy:
                    for rid, pid, run, src, line_no in prov:
                        copy.write_row(
                            [rid, pid, run, src, line_no, rows_for[pid], len(runs_for[pid])]
                        )
            json_rows = 0
            with conn.cursor() as cur:
                with cur.copy(f"COPY {sch}.json_index FROM STDIN") as copy:
                    for pid, run_label, src_rel, docs in _json_index(runs):
                        copy.write_row([pid, run_label, src_rel, docs, pid in rows_for])
                        json_rows += 1
            result.json_rows = json_rows

            for file_no, tf in enumerate(files):
                st = os.stat(tf.path)
                conn.execute(
                    f"INSERT INTO {sch}.load_source (run, root, file, bytes, mtime, rows_loaded, "
                    "pipeline_version) VALUES (%s, %s, %s, %s, to_timestamp(%s), %s, %s)",
                    (
                        tf.run,
                        str(tf.root),
                        tf.relative,
                        st.st_size,
                        st.st_mtime,
                        sent_per_file[file_no],
                        PIPELINE_VERSION,
                    ),
                )
            for orig, low in zip(header[1:], names, strict=True):
                literal = orig.replace("'", "''")
                conn.execute(
                    f"COMMENT ON COLUMN {sch}.patient_result.{quote_ident(low)} IS '{literal}'"
                )

            _invariants(conn, schema, cdm)
            _indexes_and_view(conn, schema, has_doc_count)

            count = conn.execute(f"SELECT count(*) FROM {sch}.patient_result").fetchone()
            if count is None or int(count[0]) != total_rows:
                raise PhenotypesError("The loaded row count differs from the source rows.")

        conn.autocommit = True
        for table in ("patient_result", "row_provenance", "json_index"):
            conn.execute(f"ANALYZE {sch}.{table}")
    return result


def _invariants(conn: psycopg.Connection, schema: str, cdm: str) -> None:
    sch = quote_ident(schema)
    checks: list[tuple[str, str]] = [
        (
            "row_provenance is not row-aligned with the table",
            f"SELECT count(*) FROM {sch}.patient_result r JOIN {sch}.row_provenance p "
            "USING (row_id) WHERE r.patient_id <> p.patient_id",
        ),
        (
            f"result rows have a PatientID that is not a {cdm}.person_id",
            f"SELECT count(*) FROM {sch}.patient_result r WHERE NOT EXISTS "
            f"(SELECT 1 FROM {quote_ident(cdm)}.person s WHERE s.person_id = r.person_id)",
        ),
        (
            "json_index.has_table_row disagrees with the table",
            f"SELECT count(*) FROM {sch}.json_index j WHERE j.has_table_row <> EXISTS "
            f"(SELECT 1 FROM {sch}.patient_result r WHERE r.patient_id = j.patient_id)",
        ),
    ]
    for message, sql in checks:
        row: Any = conn.execute(sql).fetchone()
        if row and int(row[0]) > 0:
            raise PhenotypesError(f"{row[0]} rows: {message}")


def _indexes_and_view(conn: psycopg.Connection, schema: str, has_doc_count: bool) -> None:
    sch = quote_ident(schema)
    conn.execute(f"CREATE INDEX ON {sch}.patient_result (patient_id)")
    conn.execute(f"CREATE INDEX ON {sch}.patient_result (person_id)")
    conn.execute(f"CREATE INDEX ON {sch}.row_provenance (patient_id)")
    conn.execute(f"CREATE INDEX ON {sch}.row_provenance (run, source_file)")
    conn.execute(f"CREATE INDEX ON {sch}.json_index (patient_id)")
    doc = "sum(r.doc_count_n) as doc_count," if has_doc_count else ""
    conn.execute(
        f"CREATE VIEW {sch}.patient_summary AS SELECT r.person_id, count(*) AS result_rows, "
        f"{doc} count(DISTINCT p.run) AS runs, "
        "string_agg(DISTINCT p.run, ' ' ORDER BY p.run) AS sources "
        f"FROM {sch}.patient_result r JOIN {sch}.row_provenance p USING (row_id) "
        "GROUP BY r.person_id"
    )


def format_result(result: PhenotypesResult) -> str:
    lines = [
        f"schema {result.schema}: {result.rows} rows, {result.patients} patients, "
        f"{result.files} files, {result.json_rows} json_index rows"
    ]
    for run, n in result.rows_per_run.items():
        lines.append(f"  run {run}: {n} rows")
    return "\n".join(lines)
