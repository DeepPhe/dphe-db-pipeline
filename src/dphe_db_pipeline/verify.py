"""Check a loaded viz database and report counts only (plan section 4.8)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import psycopg
from pyroaring import BitMap

from dphe_db_pipeline import docdates
from dphe_db_pipeline.extractor.lookup_summary_tables import LOOKUP_SUMMARY_TABLES
from dphe_db_pipeline.extractor.stored_content import decode_stored_content
from dphe_db_pipeline.loader.stage1 import patient_id_of
from dphe_db_pipeline.postgres import DEEPPHE_SCHEMA, configure_connection, connect
from dphe_db_pipeline.state import record_step

LOOKUP_TABLES = tuple(t for t, _ in LOOKUP_SUMMARY_TABLES.values())
API_TABLES = (
    "files",
    "patient_id_mapping",
    "concepts_by_group",
    "cancers_by_group",
    "attributes_by_group",
    "patient_summaries",
    *LOOKUP_TABLES,
)
MUST_HAVE_ROWS = (
    "files",
    "patient_id_mapping",
    "concepts_by_group",
    "cancers_by_group",
    "patient_summaries",
)
BITMAP_TABLES = (
    "concepts_by_group",
    "cancers_by_group",
    "attributes_by_group",
    "tumors_by_group",
    *LOOKUP_TABLES,
)
DATE_SAMPLE = 1000
NAME_FETCH_SIZE = 10000


@dataclass
class VerifyReport:
    counts: dict[str, Any] = field(default_factory=dict)
    table_rows: dict[str, int | None] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "counts": self.counts,
            "table_rows": self.table_rows,
            "failures": self.failures,
            "warnings": self.warnings,
        }


def format_report(report: VerifyReport) -> str:
    lines = ["VERIFY " + ("PASSED" if report.ok else "FAILED")]
    for key, value in report.counts.items():
        lines.append(f"  {key}: {value}")
    for table, rows in report.table_rows.items():
        lines.append(f"  table {table}: {'missing' if rows is None else rows}")
    lines += [f"  WARNING: {w}" for w in report.warnings]
    lines += [f"  FAIL: {f}" for f in report.failures]
    return "\n".join(lines)


def _table_exists(conn: psycopg.Connection, schema: str, table: str) -> bool:
    row = conn.execute("SELECT to_regclass(%s)", (f"{schema}.{table}",)).fetchone()
    return row is not None and row[0] is not None


def _scalar(conn: psycopg.Connection, sql: str, params: Any = None) -> Any:
    row = conn.execute(sql, params).fetchone()
    return None if row is None else row[0]


def _file_kind(name: str) -> str:
    if name.endswith("_Doc.json"):
        return "doc"
    if name.endswith("_Cancers.json"):
        return "cancers"
    if name.endswith("_Concepts.json"):
        return "concepts"
    if name.endswith(".json") and patient_id_of(name) is not None:
        return "patient_stub"
    return "other"


def _check_bitmaps(conn: psycopg.Connection, mapping_size: int, report: VerifyReport) -> None:
    bad_card = bad_range = 0
    for table in BITMAP_TABLES:
        if not _table_exists(conn, DEEPPHE_SCHEMA, table):
            continue
        for num, blob in conn.execute(
            f"SELECT num_patients, patient_bitmap FROM {DEEPPHE_SCHEMA}.{table}"
        ):
            bitmap = BitMap.deserialize(bytes(blob))
            if len(bitmap) != num:
                bad_card += 1
            if len(bitmap) and bitmap.max() >= mapping_size:
                bad_range += 1
    report.counts["bitmap_rows_wrong_cardinality"] = bad_card
    report.counts["bitmap_rows_id_out_of_range"] = bad_range
    if bad_card:
        report.failures.append(f"{bad_card} bitmap rows have cardinality != num_patients")
    if bad_range:
        report.failures.append(f"{bad_range} bitmap rows hold a sequential id >= mapping size")


def _check_doc_dates(conn: psycopg.Connection, doc_count: int, report: VerifyReport) -> None:
    pct = 100.0 if doc_count <= 5 * DATE_SAMPLE else 100.0 * 5 * DATE_SAMPLE / doc_count
    rows = conn.execute(
        f"SELECT filename, content, encoding FROM {DEEPPHE_SCHEMA}.files "
        f"TABLESAMPLE SYSTEM ({pct:.6f}) WHERE filename LIKE '%%\\_Doc.json' LIMIT {DATE_SAMPLE}"
    ).fetchall()
    checked = wrong = undecodable = 0
    for name, content, encoding in rows:
        try:
            doc = json.loads(decode_stored_content(bytes(content), encoding))
        except Exception:
            undecodable += 1
            continue
        if not isinstance(doc, dict):
            undecodable += 1
            continue
        day = docdates.derive(doc, name)
        if day is None:
            continue
        checked += 1
        if doc.get("date") != day + "0000":
            wrong += 1
    report.counts["doc_date_sample_checked"] = checked
    report.counts["doc_date_sample_wrong"] = wrong
    report.counts["doc_date_sample_undecodable"] = undecodable
    if undecodable:
        report.failures.append(f"{undecodable} sampled Docs could not be decoded")
    if wrong:
        report.failures.append(f"{wrong} of {checked} sampled Docs have a date != the derived date")


def verify(
    database_url: str,
    *,
    expect_omop: bool = False,
    record: bool = False,
) -> VerifyReport:
    """Run all checks against ``database_url``; never prints a patient id or file name.

    The connection is read-only unless ``record`` is True (only ``load`` records).
    """
    report = VerifyReport()
    if record:
        conn = connect(database_url, ensure=False)
    else:
        conn = psycopg.connect(database_url)
        conn.read_only = True
        configure_connection(conn, ensure=False)
    try:
        for table in API_TABLES:
            if _table_exists(conn, DEEPPHE_SCHEMA, table):
                report.table_rows[table] = _scalar(
                    conn, f"SELECT count(*) FROM {DEEPPHE_SCHEMA}.{table}"
                )
            else:
                report.table_rows[table] = None
        missing = [t for t, n in report.table_rows.items() if n is None]
        if missing:
            report.failures.append(f"{len(missing)} API tables are missing")
        empty = [t for t in MUST_HAVE_ROWS if report.table_rows.get(t) == 0]
        if empty:
            report.failures.append(f"{len(empty)} required tables are empty")
        if report.table_rows.get("attributes_by_group") == 0:
            report.warnings.append("attributes_by_group is empty (no relations)")
        if report.table_rows.get("lookup_cancers_by_group") == 0:
            report.warnings.append("the cancer lookup is empty")

        if report.table_rows.get("files") is None:
            return _finish(conn, report, record)

        kinds: dict[str, int] = dict.fromkeys(
            ("doc", "cancers", "concepts", "patient_stub", "other"), 0
        )
        file_pids: set[str] = set()
        # Docs are the vast majority of rows: count them in SQL and never fetch their names.
        kinds["doc"] = int(
            _scalar(
                conn,
                f"SELECT count(*) FROM {DEEPPHE_SCHEMA}.files WHERE filename LIKE '%%\\_Doc.json'",
            )
        )
        with conn.cursor(name="verify_file_names") as names:
            names.itersize = NAME_FETCH_SIZE
            names.execute(
                f"SELECT filename FROM {DEEPPHE_SCHEMA}.files "
                "WHERE filename NOT LIKE '%%\\_Doc.json'"
            )
            for (name,) in names:
                kind = _file_kind(name)
                kinds[kind] += 1
                pid = patient_id_of(name)
                if pid is not None and kind != "other":
                    file_pids.add(pid)
        report.counts["files_by_kind"] = kinds
        report.counts["patients"] = len(file_pids)

        mapping_ids: set[str] = set()
        mapping_size = 0
        if report.table_rows.get("patient_id_mapping") is not None:
            mapping_ids = {
                str(r[0])
                for r in conn.execute(f"SELECT patient_id FROM {DEEPPHE_SCHEMA}.patient_id_mapping")
            }
            mapping_size = len(mapping_ids)
            not_in_files = len(mapping_ids - file_pids)
            report.counts["mapping_ids_not_in_files"] = not_in_files
            if not_in_files:
                report.failures.append(f"{not_in_files} mapping ids are not patients in files")
            report.counts["patients_without_displayable_data"] = len(file_pids - mapping_ids)
            summaries = report.table_rows.get("patient_summaries")
            if summaries is not None and summaries != mapping_size:
                report.failures.append("patient_summaries count != patient_id_mapping count")
            _check_bitmaps(conn, mapping_size, report)

        _check_cancer_types(conn, mapping_size, report)
        _check_stage1(conn, report)
        _check_omop(conn, expect_omop, report)
        if kinds["doc"]:
            _check_doc_dates(conn, kinds["doc"], report)
        return _finish(conn, report, record)
    finally:
        conn.close()


def _check_cancer_types(conn: psycopg.Connection, mapping_size: int, report: VerifyReport) -> None:
    if not _table_exists(conn, DEEPPHE_SCHEMA, "lookup_cancers_by_group"):
        return
    per_type: dict[str, int] = {}
    with_type = BitMap()
    for label, num, blob in conn.execute(
        f"SELECT cancer, num_patients, patient_bitmap FROM {DEEPPHE_SCHEMA}.lookup_cancers_by_group"
    ):
        per_type[str(label)] = int(num)
        with_type |= BitMap.deserialize(bytes(blob))
    report.counts["patients_per_cancer_type"] = per_type
    report.counts["patients_without_cancer_type"] = max(mapping_size - len(with_type), 0)


def _check_stage1(conn: psycopg.Connection, report: VerifyReport) -> None:
    if not _table_exists(conn, DEEPPHE_SCHEMA, "load_sources"):
        report.warnings.append("load_sources is missing; Stage 1 accounting was not checked")
        return
    row = conn.execute(
        f"SELECT coalesce(sum(entries), 0), coalesce(sum(errors), 0), "
        f"coalesce(sum(dates_fixed), 0), coalesce(sum(dates_fixed_no_date), 0), "
        f"coalesce(sum(dates_already_ok), 0), coalesce(sum(dates_underivable), 0), "
        f"coalesce(sum(undecodable), 0) FROM {DEEPPHE_SCHEMA}.load_sources"
    ).fetchone()
    assert row is not None
    entries, errors, fixed, fixed_nd, ok_, underivable, undecodable = (int(x) for x in row)
    conflicts = 0
    differing = 0
    superseded = 0
    if _table_exists(conn, DEEPPHE_SCHEMA, "load_conflicts"):
        crow = conn.execute(
            f"SELECT count(*), count(*) FILTER (WHERE distinct_contents > 1), "
            f"coalesce(sum(candidates - 1), 0) FROM {DEEPPHE_SCHEMA}.load_conflicts"
        ).fetchone()
        assert crow is not None
        conflicts, differing, superseded = (int(x) for x in crow)
    files_rows = report.table_rows.get("files") or 0
    report.counts["stage1_entries"] = entries
    report.counts["stage1_errors"] = errors
    report.counts["doc_dates"] = {
        "fixed": fixed,
        "fixed_no_date": fixed_nd,
        "already_ok": ok_,
        "underivable": underivable,
        "undecodable": undecodable,
    }
    report.counts["conflicts"] = conflicts
    report.counts["conflicts_differing_content"] = differing
    if errors or entries - errors != files_rows + superseded:
        report.failures.append("Stage 1 accounting is off")
    if undecodable:
        report.failures.append(f"{undecodable} Docs could not be decoded at load")
    if underivable:
        report.warnings.append(f"{underivable} Doc dates could not be derived")
    if differing:
        report.warnings.append(f"{differing} conflicts have differing content")


def _check_omop(conn: psycopg.Connection, expect_omop: bool, report: VerifyReport) -> None:
    has_source = _table_exists(conn, "lookup", "omop_source")
    row = (
        conn.execute("SELECT found, missing FROM lookup.omop_source LIMIT 1").fetchone()
        if has_source
        else None
    )
    if row is None and not expect_omop:
        return
    if row is None:
        report.failures.append("OMOP was expected but lookup.omop_source has no record of it")
        return
    found, missing = int(row[0]), int(row[1])
    report.counts["omop_patients_found"] = found
    report.counts["omop_patients_missing"] = missing
    if found == 0:
        report.failures.append("0 patients were found in OMOP person")
    empties = [
        t
        for t in ("lookup_gender_by_group", "lookup_race_by_group", "lookup_ethnicity_by_group")
        if not report.table_rows.get(t)
    ]
    if empties:
        report.failures.append(f"{len(empties)} demographic lookup tables are empty")
    if missing:
        report.warnings.append(f"{missing} patients were not found in OMOP")


def _finish(conn: psycopg.Connection, report: VerifyReport, record: bool) -> VerifyReport:
    if record:
        try:
            conn.rollback()
            record_step(conn, "verify", "ok" if report.ok else "failed", report.to_dict())
        except psycopg.Error:
            conn.rollback()
            report.warnings.append("could not record the report in load_state")
    return report
