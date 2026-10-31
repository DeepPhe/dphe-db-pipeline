"""Discover the DeepPhe output of one or more runs (shared by ``load`` and ``phenotypes``).

Rules (plan section 4.2):

1. If ``<run>/output/`` exists, search only there. Otherwise search ``<run>``.
2. Skip any path with a component containing ``.attempt_``.
3. JSON sources: every ``json_*.zip`` (sorted by relative path) is one source. With none, the
   directory of loose ``*.json`` files is a single source. Zips and loose JSON together is an error.
4. Table files: ``DeepPhe_Table*.bsv`` and ``DeepPhe_Table*.bsv.zip``, sorted. Directories whose
   name ends in ``_merged`` are skipped.
5. Rank: the global index over (run order, relative path). Higher rank wins.
6. An unreadable or empty run, or two runs with the same folder name, is an error.
"""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

ATTEMPT_MARKER = ".attempt_"
MERGED_SUFFIX = "_merged"


class RunDiscoveryError(ValueError):
    """Raised when run folders cannot be used."""


@dataclass(frozen=True)
class Source:
    rank: int
    path: Path
    kind: Literal["zip", "dir"]
    run_label: str
    relative_path: str


@dataclass
class RunSources:
    label: str
    root: Path
    search_root: Path
    json_sources: list[Source] = field(default_factory=list)
    table_files: list[Path] = field(default_factory=list)


def _walk(search_root: Path) -> list[Path]:
    """Return all files under ``search_root`` in sorted order, pruning attempt/merged dirs."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(search_root):
        dirnames[:] = sorted(
            d for d in dirnames if ATTEMPT_MARKER not in d and not d.endswith(MERGED_SUFFIX)
        )
        for name in filenames:
            if ATTEMPT_MARKER in name:
                continue
            found.append(Path(dirpath) / name)
    return sorted(found, key=lambda p: p.relative_to(search_root).as_posix())


def _discover_run(root: Path, first_rank: int) -> RunSources:
    if not root.is_dir():
        raise RunDiscoveryError(f"Run folder is not a readable directory: {root}")
    search_root = root / "output" if (root / "output").is_dir() else root
    try:
        files = _walk(search_root)
    except OSError as exc:
        raise RunDiscoveryError(f"Cannot read run folder {root}: {exc.__class__.__name__}") from exc

    label = root.name
    zips = [p for p in files if fnmatch.fnmatch(p.name, "json_*.zip")]
    loose = [p for p in files if p.suffix == ".json"]
    tables = [
        p
        for p in files
        if fnmatch.fnmatch(p.name, "DeepPhe_Table*.bsv")
        or fnmatch.fnmatch(p.name, "DeepPhe_Table*.bsv.zip")
    ]

    run = RunSources(label=label, root=root, search_root=search_root, table_files=tables)
    if zips and loose:
        raise RunDiscoveryError(
            f"Run {label} has both json_*.zip files and loose .json files; use one or the other."
        )
    if zips:
        for offset, path in enumerate(zips):
            run.json_sources.append(
                Source(
                    rank=first_rank + offset,
                    path=path,
                    kind="zip",
                    run_label=label,
                    relative_path=path.relative_to(root).as_posix(),
                )
            )
    elif loose:
        run.json_sources.append(
            Source(
                rank=first_rank,
                path=search_root,
                kind="dir",
                run_label=label,
                relative_path=search_root.relative_to(root).as_posix(),
            )
        )
    if not run.json_sources and not run.table_files:
        raise RunDiscoveryError(f"Run {label} holds no DeepPhe JSON zips, JSON files or tables.")
    return run


def discover(paths: list[Path]) -> list[RunSources]:
    """Discover the sources of each run folder; run order is precedence order."""
    if not paths:
        raise RunDiscoveryError("No run folders given.")
    labels: set[str] = set()
    runs: list[RunSources] = []
    next_rank = 0
    for raw in paths:
        root = Path(raw)
        if root.name in labels:
            raise RunDiscoveryError(f"Two runs have the same folder name: {root.name}")
        labels.add(root.name)
        run = _discover_run(root, next_rank)
        next_rank += len(run.json_sources)
        runs.append(run)
    return runs
