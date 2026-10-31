"""Doc JSON date repair (plan section 4.4).

DeepPhe 0.7.0 writes the run day as every Doc's ``date``. Each Doc's ``name`` still ends in
``-yyyymmdd`` (the note date), so the date is set to ``yyyymmdd0000``. Port of
``deep-ops/viz/fix_doc_dates.py`` (``last_date``, ``derive``, ``plan``) as pure functions.
"""

from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

DATE_RE = re.compile(r"-(\d{8})(?!\d)")
TOP_DATE_RE = re.compile(r'"date"\s*:\s*"[^"]*"')

Status = Literal["already_ok", "fixed", "fixed_no_date", "underivable", "undecodable"]


@dataclass(frozen=True)
class DateFix:
    status: Status
    old: str | None
    new: str | None
    raw_out: bytes
    fallback: bool = False


def last_date(text: object) -> str | None:
    for cand in reversed(DATE_RE.findall(str(text or ""))):
        try:
            datetime.datetime.strptime(cand, "%Y%m%d")
        except ValueError:
            continue
        return str(cand)
    return None


def derive(doc: dict[str, Any], key: str) -> str | None:
    """yyyymmdd from ``name``, else ``id``, else the file name; None if none is a real date."""
    for text in (doc.get("name"), doc.get("id"), key.rsplit("/", 1)[-1]):
        day = last_date(text)
        if day:
            return day
    return None


def fix(raw: bytes, doc: dict[str, Any] | None, key: str) -> DateFix:
    """Return the date outcome for one Doc; ``raw_out`` equals ``raw`` unless it was fixed.

    ``doc`` is the parsed JSON of ``raw``; pass None to have it parsed here.
    """
    try:
        text = raw.decode("utf-8")
        if doc is None:
            doc = json.loads(text)
        if not isinstance(doc, dict):
            raise ValueError("not an object")
    except Exception:
        return DateFix("undecodable", None, None, raw)
    day = derive(doc, key)
    if day is None:
        return DateFix("underivable", None, None, raw)
    new = day + "0000"
    old = doc.get("date")
    if old == new:
        return DateFix("already_ok", new, new, raw)
    new_text = None
    m = TOP_DATE_RE.search(text)
    if m and "date" in doc:
        cand = text[: m.start()] + f'"date":"{new}"' + text[m.end() :]
        prefix = text[: m.start()]
        if prefix.count("{") == 1 and "[" not in prefix and isinstance(old, str):
            new_text = cand
        else:
            try:
                check = json.loads(cand)
                expect = dict(doc)
                expect["date"] = new
                if check == expect and list(check) == list(doc):
                    new_text = cand
            except ValueError:
                pass
    fallback = new_text is None
    if new_text is None:
        doc = dict(doc)
        doc["date"] = new
        new_text = json.dumps(doc, separators=(",", ":"), ensure_ascii=False)
    return DateFix(
        "fixed" if old is not None else "fixed_no_date",
        None if old is None else str(old),
        new,
        new_text.encode("utf-8"),
        fallback,
    )
