"""Built-in cancer types and ICD prefix rules (plan sections 1 D1 and 4.5)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

PREFIX_RE = re.compile(r"^[A-Z0-9.]+$")


class CancerTypeError(ValueError):
    """Raised for an unknown type name or an invalid cancer map."""


@dataclass(frozen=True)
class CancerType:
    label: str
    icd10: tuple[str, ...]
    icd9: tuple[str, ...]


BUILTIN_CANCER_TYPES: tuple[CancerType, ...] = (
    CancerType("Lung", ("C34",), ("162",)),
    CancerType("Prostate", ("C61",), ("185",)),
    CancerType("Bladder", ("C67",), ("188",)),
    CancerType("Pancreatic", ("C25",), ("157",)),
    CancerType("Liver", ("C22",), ("155",)),
    CancerType("Glioblastoma", ("C71",), ("191",)),
    CancerType("Esophageal", ("C15",), ("150",)),
    CancerType("Gastric", ("C16",), ("151",)),
    CancerType("Cervical", ("C53",), ("180",)),
    CancerType("Breast", ("C50",), ("174", "175")),
    CancerType("Ovarian", ("C56",), ("183",)),
    CancerType("Melanoma", ("C43",), ("172",)),
)


def builtin_labels() -> list[str]:
    return [t.label for t in BUILTIN_CANCER_TYPES]


def parse_cancer_types(
    spec: str | None, available: list[CancerType] | None = None
) -> list[CancerType]:
    """Choose types from a comma-separated list; None or empty selects all of ``available``.

    ``available`` defaults to the 12 built-in types.
    """
    pool = list(BUILTIN_CANCER_TYPES) if available is None else list(available)
    if spec is None or not spec.strip():
        return pool
    by_label = {t.label.lower(): t for t in pool}
    chosen: list[CancerType] = []
    for raw in spec.split(","):
        name = raw.strip()
        if not name:
            raise CancerTypeError("Empty cancer type name in list.")
        found = by_label.get(name.lower())
        if found is None:
            raise CancerTypeError(
                f"Unknown cancer type {name!r}. Valid types: {', '.join(t.label for t in pool)}"
            )
        if found in chosen:
            raise CancerTypeError(f"Cancer type {found.label!r} listed more than once.")
        chosen.append(found)
    return chosen


def _prefixes(cell: str, line_no: int) -> tuple[str, ...]:
    out = tuple(p.strip() for p in cell.split(",") if p.strip())
    for prefix in out:
        if not PREFIX_RE.match(prefix):
            raise CancerTypeError(f"Line {line_no}: invalid ICD prefix {prefix!r}.")
    return out


def load_cancer_map(path: Path) -> list[CancerType]:
    """Read a TSV of ``label``, ``icd10_prefixes``, ``icd9_prefixes`` (comma-separated).

    The result replaces the built-in table. A first line starting with ``label`` is a header.
    """
    types: list[CancerType] = []
    seen: set[str] = set()
    for line_no, line in enumerate(Path(path).read_text().splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cells = line.split("\t")
        if line_no == 1 and cells[0].strip().lower() == "label":
            continue
        if len(cells) not in (2, 3):
            raise CancerTypeError(f"Line {line_no}: expected 3 tab-separated columns.")
        label = cells[0].strip()
        if not label:
            raise CancerTypeError(f"Line {line_no}: empty label.")
        if label.lower() in seen:
            raise CancerTypeError(f"Line {line_no}: duplicate label {label!r}.")
        seen.add(label.lower())
        icd10 = _prefixes(cells[1], line_no)
        icd9 = _prefixes(cells[2], line_no) if len(cells) == 3 else ()
        if not icd10 and not icd9:
            raise CancerTypeError(f"Line {line_no}: {label!r} has no ICD prefixes.")
        types.append(CancerType(label, icd10, icd9))
    if not types:
        raise CancerTypeError("Cancer map is empty.")
    return types
