"""Stage 1 planning: name helpers, pre-scan and precedence (plan sections 4.2-4.3)."""

from __future__ import annotations

import json
import logging
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from multiprocessing import Pool
from zipfile import ZipFile

from dphe_db_pipeline.runs import Source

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
            for fname in sorted(filenames):
                rel = os.path.relpath(os.path.join(dirpath, fname), source.path)
                names.append(rel.replace(os.sep, "/"))
    return [n for n in names if not n.endswith("/") and not _is_metadata_file(n)]


def _scan_one(source: Source) -> tuple[int, list[str]]:
    return source.rank, source_entry_names(source)


def prescan(sources: list[Source], processes: int = 1) -> Prescan:
    """Read name lists only, in parallel, and index patients and keys by source rank."""
    if processes > 1 and len(sources) > 1:
        with Pool(processes) as pool:
            results = pool.map(_scan_one, sources, chunksize=1)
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
