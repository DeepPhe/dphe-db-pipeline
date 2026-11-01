"""Compare two loaded viz databases by decoded content (plan section 4.10).

Raw bytes differ between two loads of the same input (zstd output, heap order, sequential patient
numbers), so this compares decoded data: sha256 of decompressed files, patient-id sets per group,
and summaries with their sequential ids removed. Output holds counts and group labels only.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import psycopg
from pyroaring import BitMap

from dphe_db_pipeline.extractor.stored_content import decode_stored_content, stored_content_bytes
from dphe_db_pipeline.postgres import DEEPPHE_SCHEMA, configure_connection
from dphe_db_pipeline.verify import BITMAP_TABLES, LOOKUP_TABLES

logger = logging.getLogger(__name__)

ITERSIZE = 2000
SKIP_COLUMNS = {"id", "num_patients", "patient_bitmap"}


@dataclass
class CompareReport:
    differences: int = 0
    lines: list[str] = field(default_factory=list)

    def note(self, text: str, diff: int = 0) -> None:
        self.lines.append(text)
        self.differences += diff

    @property
    def ok(self) -> bool:
        return self.differences == 0


def _kind(filename: str) -> str:
    if filename.endswith("_Doc.json"):
        return "Doc"
    if filename.endswith("_Cancers.json"):
        return "Cancers"
    if filename.endswith("_Concepts.json"):
        return "Concepts"
    if filename.endswith(".json"):
        return "patient stub"
    return "other"


def _merge(a: Iterator[tuple[str, Any]], b: Iterator[tuple[str, Any]]) -> Iterator[tuple[str, Any, Any]]:
    """Merge-join two key-sorted streams; yields (key, a value or None, b value or None).

    Values are never None themselves (callers wrap them), so None means "absent".
    """
    sentinel = object()
    ka = next(a, sentinel)
    kb = next(b, sentinel)
    while ka is not sentinel or kb is not sentinel:
        if kb is sentinel or (ka is not sentinel and ka[0] < kb[0]):  # type: ignore[index]
            yield ka[0], ka[1], None  # type: ignore[index]
            ka = next(a, sentinel)
        elif ka is sentinel or kb[0] < ka[0]:  # type: ignore[index]
            yield kb[0], None, kb[1]  # type: ignore[index]
            kb = next(b, sentinel)
        else:
            yield ka[0], ka[1], kb[1]  # type: ignore[index]
            ka = next(a, sentinel)
            kb = next(b, sentinel)


def _stream_files(conn: psycopg.Connection, name: str) -> Iterator[tuple[str, tuple[str]]]:
    with conn.cursor(name=name) as cur:
        cur.itersize = ITERSIZE
        cur.execute(
            f"SELECT filename, content, encoding FROM {DEEPPHE_SCHEMA}.files "
            'ORDER BY filename COLLATE "C"'
        )
        for filename, content, encoding in cur:
            data = stored_content_bytes(bytes(content), encoding)
            yield filename, (hashlib.sha256(data).hexdigest(),)


def _stream_audit(conn: psycopg.Connection, name: str) -> Iterator[tuple[str, tuple[Any, Any]]]:
    with conn.cursor(name=name) as cur:
        cur.itersize = ITERSIZE
        cur.execute(
            "SELECT filename, old_date, new_date "
            f'FROM {DEEPPHE_SCHEMA}.doc_date_fix ORDER BY filename COLLATE "C"'
        )
        for filename, old, new in cur:
            yield filename, (old, new)


def _has_table(conn: psycopg.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT to_regclass(%s)", (f"{DEEPPHE_SCHEMA}.{table}",)
    ).fetchone()
    return row is not None and row[0] is not None


def _compare_streams(
    report: CompareReport,
    label: str,
    a: Iterator[tuple[str, Any]],
    b: Iterator[tuple[str, Any]],
    by_kind: bool,
) -> None:
    stats: dict[str, Counter[str]] = {}
    for key, va, vb in _merge(a, b):
        kind = _kind(key) if by_kind else "all"
        c = stats.setdefault(kind, Counter())
        if va is None:
            c["only in B"] += 1
        elif vb is None:
            c["only in A"] += 1
        elif va == vb:
            c["same"] += 1
        else:
            c["different"] += 1
    if not stats:
        report.note(f"{label}: both empty")
    for kind in sorted(stats):
        c = stats[kind]
        diff = c["different"] + c["only in A"] + c["only in B"]
        report.note(
            f"{label} [{kind}]: same {c['same']}, different {c['different']}, "
            f"only in A {c['only in A']}, only in B {c['only in B']}",
            diff,
        )


def _mapping(conn: psycopg.Connection) -> dict[int, str]:
    return {
        int(seq): str(pid)
        for seq, pid in conn.execute(
            f"SELECT sequential_id, patient_id FROM {DEEPPHE_SCHEMA}.patient_id_mapping"
        )
    }


def _translate(bitmap: BitMap, table: list[int]) -> BitMap:
    return BitMap(table[i] for i in bitmap if i < len(table))


def _seq_to_canon(mapping: dict[int, str], canon: dict[str, int]) -> list[int]:
    size = (max(mapping) + 1) if mapping else 0
    table = [-1] * size
    for seq, pid in mapping.items():
        table[seq] = canon[pid]
    return table


def _bitmap_groups(
    conn: psycopg.Connection, table: str, translate: list[int]
) -> tuple[list[str], dict[tuple[Any, ...], BitMap]]:
    cols = [
        r[0]
        for r in conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
            (DEEPPHE_SCHEMA, table),
        )
        if r[0] not in SKIP_COLUMNS
    ]
    select = ", ".join(f'"{c}"' for c in cols)
    groups: dict[tuple[Any, ...], BitMap] = {}
    for row in conn.execute(f"SELECT {select}, patient_bitmap FROM {DEEPPHE_SCHEMA}.{table}"):
        key = tuple(row[:-1])
        bitmap = _translate(BitMap.deserialize(bytes(row[-1])), translate)
        groups[key] = groups[key] | bitmap if key in groups else bitmap
    return cols, groups


def _compare_bitmaps(
    report: CompareReport,
    ca: psycopg.Connection,
    cb: psycopg.Connection,
    ta: list[int],
    tb: list[int],
) -> None:
    for table in BITMAP_TABLES:  # includes the lookup tables
        in_a, in_b = _has_table(ca, table), _has_table(cb, table)
        if not in_a and not in_b:
            continue
        if in_a != in_b:
            report.note(f"{table}: present only in {'A' if in_a else 'B'}", 1)
            continue
        _cols, ga = _bitmap_groups(ca, table, ta)
        _cols, gb = _bitmap_groups(cb, table, tb)
        same = only_a = only_b = different = 0
        deltas: list[str] = []
        for key in sorted(set(ga) | set(gb), key=repr):
            x, y = ga.get(key), gb.get(key)
            if x is None:
                only_b += 1
            elif y is None:
                only_a += 1
            elif x == y:
                same += 1
                continue
            else:
                different += 1
            if table in LOOKUP_TABLES:
                n_a = len(x) if x is not None else 0
                n_b = len(y) if y is not None else 0
                gained = len(y - x) if x is not None and y is not None else n_b
                lost = len(x - y) if x is not None and y is not None else n_a
                deltas.append(f"    {key[0]}: A {n_a}, B {n_b} (only A {lost}, only B {gained})")
        diff = only_a + only_b + different
        report.note(
            f"{table}: groups same {same}, different {different}, "
            f"only in A {only_a}, only in B {only_b}",
            diff,
        )
        report.lines.extend(deltas)


def _normalise_summary(raw: str) -> str:
    doc = json.loads(raw)
    doc.pop("sequential_id", None)
    for key, value in list(doc.items()):
        if isinstance(value, list):
            doc[key] = sorted(json.dumps(v, sort_keys=True) for v in value)
    return json.dumps(doc, sort_keys=True)


def _summaries(conn: psycopg.Connection, mapping: dict[int, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for seq, blob in conn.execute(
        f"SELECT patient_id, summary_json FROM {DEEPPHE_SCHEMA}.patient_summaries"
    ):
        text = decode_stored_content(bytes(blob), "zstd")
        pid = mapping.get(int(seq), f"seq:{seq}")
        out[pid] = hashlib.sha256(_normalise_summary(text).encode("utf-8")).hexdigest()
    return out


def _open_read_only(url: str) -> psycopg.Connection:
    conn = psycopg.connect(url)
    conn.read_only = True
    configure_connection(conn, ensure=False)
    return conn


def compare(url_a: str, url_b: str) -> CompareReport:
    report = CompareReport()
    with _open_read_only(url_a) as ca, _open_read_only(url_b) as cb:
        _compare_streams(
            report, "files", _stream_files(ca, "cmp_a_files"), _stream_files(cb, "cmp_b_files"), True
        )
        if _has_table(ca, "doc_date_fix") and _has_table(cb, "doc_date_fix"):
            _compare_streams(
                report,
                "doc_date_fix",
                _stream_audit(ca, "cmp_a_audit"),
                _stream_audit(cb, "cmp_b_audit"),
                False,
            )
        else:
            report.note("doc_date_fix: missing on at least one side", 1)

        map_a, map_b = _mapping(ca), _mapping(cb)
        pids_a, pids_b = set(map_a.values()), set(map_b.values())
        report.note(
            f"patient_id_mapping: A {len(pids_a)}, B {len(pids_b)}, "
            f"only in A {len(pids_a - pids_b)}, only in B {len(pids_b - pids_a)}",
            len(pids_a ^ pids_b),
        )
        canon = {pid: i for i, pid in enumerate(sorted(pids_a | pids_b))}
        ta, tb = _seq_to_canon(map_a, canon), _seq_to_canon(map_b, canon)
        _compare_bitmaps(report, ca, cb, ta, tb)

        sa, sb = _summaries(ca, map_a), _summaries(cb, map_b)
        only_a, only_b = len(set(sa) - set(sb)), len(set(sb) - set(sa))
        different = sum(1 for p in sa.keys() & sb.keys() if sa[p] != sb[p])
        report.note(
            f"patient_summaries: same {len(sa.keys() & sb.keys()) - different}, "
            f"different {different}, only in A {only_a}, only in B {only_b}",
            different + only_a + only_b,
        )
    return report


def format_report(report: CompareReport) -> str:
    verdict = "IDENTICAL" if report.ok else f"DIFFERENT ({report.differences} differences)"
    return "\n".join([*report.lines, f"compare: {verdict}"])
