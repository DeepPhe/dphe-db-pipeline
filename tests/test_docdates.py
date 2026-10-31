from __future__ import annotations

# Frozen reference: plan() copied from deep-ops/viz/fix_doc_dates.py @ ee7ae9b (codec reduced to
# raw bytes).
import datetime  # noqa: E402
import json
import re  # noqa: E402
from collections import Counter

from dphe_db_pipeline import docdates
from dphe_db_pipeline.docdates import derive, fix, last_date
from tests.fixtures import EXAMPLE_DIR

_DATE_RE = re.compile(r"-(\d{8})(?!\d)")
_TOP_DATE_RE = re.compile(r'"date"\s*:\s*"[^"]*"')


def _ref_last_date(text):
    found = _DATE_RE.findall(str(text or ""))
    for cand in reversed(found):
        try:
            datetime.datetime.strptime(cand, "%Y%m%d")
            return cand
        except ValueError:
            continue
    return None


def _ref_derive(doc, filename):
    for text in (doc.get("name"), doc.get("id"), filename.rsplit("/", 1)[-1]):
        d = _ref_last_date(text)
        if d:
            return d
    return None


def ref_plan(filename, raw, stats):
    try:
        doc = json.loads(raw.decode("utf-8"))
        if not isinstance(doc, dict):
            raise ValueError("not an object")
    except Exception:
        stats["undecodable"] += 1
        return None
    day = _ref_derive(doc, filename)
    if day is None:
        stats["underivable"] += 1
        return None
    new = day + "0000"
    old = doc.get("date")
    if old == new:
        stats["already ok"] += 1
        return None
    text = raw.decode("utf-8")
    new_text = None
    m = _TOP_DATE_RE.search(text)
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
    if new_text is None:
        doc["date"] = new
        new_text = json.dumps(doc, separators=(",", ":"), ensure_ascii=False)
    return (None if old is None else str(old), new, new_text.encode("utf-8"))


def _doc(**kw) -> bytes:
    return json.dumps(kw, separators=(",", ":")).encode()


def test_date_from_name_then_id_then_filename():
    assert (
        fix(_doc(name="x-20200115", id="y-20190101", date="1"), None, "k_Doc.json").new
        == "202001150000"
    )
    assert fix(_doc(id="y-20190101", date="1"), None, "k_Doc.json").new == "201901010000"
    assert fix(_doc(date="1"), None, "a-20180203_Doc.json").new == "201802030000"


def test_last_valid_date_wins_and_invalid_rejected():
    assert last_date("a-20200101-20210202") == "20210202"
    assert last_date("a-20200101-20201399") == "20200101"
    assert last_date("a-20201399") is None
    assert derive({"name": "a-20201399"}, "x") is None
    assert fix(_doc(name="a-20201399", date="1"), None, "z").status == "underivable"


def test_only_top_level_date_changes():
    raw = b'{"id":"a","name":"n-20200115","date":"202601010101","text":"date"}'
    out = fix(raw, None, "k")
    assert out.status == "fixed" and out.old == "202601010101" and not out.fallback
    assert out.raw_out == raw.replace(b"202601010101", b"202001150000")


def test_nested_date_before_top_level_left_alone():
    raw = b'{"meta":{"date":"keep"},"name":"n-20200115","date":"2026"}'
    out = fix(raw, None, "k")
    parsed = json.loads(out.raw_out)
    assert parsed["meta"] == {"date": "keep"}
    assert parsed["date"] == "202001150000"


def test_already_ok_and_idempotent():
    raw = b'{"name":"n-20200115","date":"2026"}'
    first = fix(raw, None, "k")
    assert first.status == "fixed"
    second = fix(first.raw_out, None, "k")
    assert second.status == "already_ok" and second.raw_out == first.raw_out


def test_missing_date_key_gets_one():
    out = fix(b'{"name":"n-20200115"}', None, "k")
    assert out.status == "fixed_no_date" and out.old is None
    assert json.loads(out.raw_out)["date"] == "202001150000"


def test_undecodable():
    assert fix(b"\xff\xfe", None, "k").status == "undecodable"
    assert fix(b"[1]", None, "k").status == "undecodable"
    assert fix(b"not json", None, "k").raw_out == b"not json"


def test_matches_reference_plan_byte_for_byte():
    cases: list[tuple[str, bytes]] = [
        ("a_Doc.json", b'{"meta":{"date":"keep"},"name":"n-20200115","date":"2026"}'),
        ("a_Doc.json", b'{"name":"n-20200115"}'),
        ("a_Doc.json", b'{"name":"n-20200115","date":5}'),
        ("a_Doc.json", b'{"name":"n-20201399","date":"1"}'),
        ("a_Doc.json", b'{"name":"n-20200115","date":"202001150000"}'),
        ("a_Doc.json", b"junk"),
    ]
    for path in sorted(EXAMPLE_DIR.glob("*/*_Doc.json")):
        cases.append((path.name, path.read_bytes()))
        doc = json.loads(path.read_bytes())
        doc["name"] = "x-NOTE-20200115"
        cases.append((path.name, json.dumps(doc).encode()))
    assert len(cases) > 6
    for key, raw in cases:
        stats: Counter = Counter()
        ref = ref_plan(key, raw, stats)
        ours = fix(raw, None, key)
        if ref is None:
            assert ours.raw_out == raw
            assert ours.status in {"already_ok", "underivable", "undecodable"}
        else:
            assert (ours.old, ours.new, ours.raw_out) == ref
            assert ours.status in {"fixed", "fixed_no_date"}
    assert docdates.TOP_DATE_RE.pattern == _TOP_DATE_RE.pattern
