"""Synthetic DeepPhe run folders built from the bundled example output."""

from __future__ import annotations

import json
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

EXAMPLE_DIR = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "dphe_db_pipeline"
    / "resources"
    / "example"
    / "dphe_output"
)

# example patient name -> numeric patient id
PATIENT_IDS: dict[str, int] = {f"fake_patient{i}": 900000000 + i for i in range(1, 8)}
PATIENT_IDS["patient_X"] = 900000099

Layout = Literal["deep", "flat", "loose"]


def example_files(
    example_name: str,
    pid: int,
    *,
    note_names: bool,
    doc_date: str | None,
    note_offset: int = 0,
):
    """Yield (new file name, new bytes) for one example patient rewritten to ``pid``.

    With ``note_names`` every Doc gets its own note name and date (numbered from
    ``note_offset``), so Docs of one patient have different storage keys.
    """
    src = EXAMPLE_DIR / example_name
    doc_index = note_offset
    for path in sorted(src.glob("*.json")):
        new_name = path.name.replace(example_name, str(pid))
        data = path.read_bytes().replace(example_name.encode(), str(pid).encode())
        if (note_names or doc_date) and path.name.endswith("_Doc.json"):
            doc = json.loads(data)
            if note_names:
                day = 1 + doc_index % 28
                doc["name"] = f"{pid}-NOTE{doc_index}-202001{day:02d}"
                doc_index += 1
            if doc_date:
                doc["date"] = doc_date
            data = json.dumps(doc, separators=(",", ":")).encode()
        yield new_name, data


def _write_zip(path: Path, entries: Sequence[tuple[str, bytes]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)


def make_run(
    tmp: Path,
    name: str,
    patients: Sequence[int] | None = None,
    *,
    layout: Layout = "deep",
    decoys: bool = True,
    note_names: bool = False,
    note_offset: int = 0,
    doc_date: str | None = None,
    table_rows: Sequence[str] | None = None,
) -> Path:
    """Create ``tmp/name`` as a run folder and return its path.

    ``patients`` are numeric ids from ``PATIENT_IDS`` (default: all). ``layout`` is ``deep``
    (``output/<unit>/json_*.zip``), ``flat`` (``json_*.zip`` in the run root) or ``loose``
    (one folder of ``.json`` files per patient). ``table_rows`` writes a
    ``DeepPhe_Table_Protocol_x.bsv.zip`` whose lines are the given rows after a header.
    """
    root = tmp / name
    root.mkdir(parents=True, exist_ok=True)
    by_id = {pid: example for example, pid in PATIENT_IDS.items()}
    wanted = list(patients) if patients is not None else sorted(by_id)
    content_root = root / "output" if layout == "deep" else root

    for n, pid in enumerate(wanted, start=1):
        files = list(
            example_files(
                by_id[pid],
                pid,
                note_names=note_names,
                doc_date=doc_date,
                note_offset=note_offset,
            )
        )
        if layout == "loose":
            for fname, data in files:
                target = root / str(pid) / fname
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        else:
            unit = "1_000/" if layout == "deep" else ""
            _write_zip(content_root / f"{unit}json_{n:09d}.json.zip", files)

    if table_rows is not None:
        header = "PatientID|Value"
        text = "\n".join([header, *table_rows]) + "\n"
        _write_zip(content_root / "DeepPhe_Table_Protocol_x.bsv.zip", [("DeepPhe_Table_Protocol_x.bsv", text.encode())])

    if decoys:
        first = by_id[sorted(by_id)[0]]
        decoy_files = list(example_files(first, sorted(by_id)[0], note_names=False, doc_date=None))
        merged = root / "output_merged"
        merged.mkdir(exist_ok=True)
        (merged / "DeepPhe_Table_Protocol_merged.bsv").write_text("PatientID|Value\n1|decoy\n")
        _write_zip(content_root / "1_001.attempt_x" / "json_000000001.json.zip", decoy_files)
        if layout == "deep":
            _write_zip(root / "smoke" / "output" / "1_000" / "json_000000001.json.zip", decoy_files)
            _write_zip(root / "smoke" / "fake_notes.zip", [("note.txt", b"note text")])
    return root


def corrupt_one_doc(run_root: Path, data: bytes = b"\xff\xfe not utf-8") -> None:
    """Replace the bytes of the first ``*_Doc.json`` entry of the run's first zip."""
    zip_path = sorted((run_root / "output").rglob("json_*.zip"))[0]
    with zipfile.ZipFile(zip_path) as zf:
        entries = [(i, zf.read(i)) for i in zf.infolist()]
    done = False
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as out:
        for info, raw in entries:
            if not done and info.filename.endswith("_Doc.json"):
                raw, done = data, True
            out.writestr(info.filename, raw)
    assert done
