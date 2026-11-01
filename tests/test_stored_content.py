from __future__ import annotations

import pytest
import zstandard

from dphe_db_pipeline.extractor.stored_content import (
    decode_stored_content,
    stored_content_bytes,
)


def test_invalid_utf8_raw_raises() -> None:
    with pytest.raises(UnicodeDecodeError):
        decode_stored_content(b"\xff\xfe", "raw")


def test_invalid_utf8_none_raises() -> None:
    with pytest.raises(UnicodeDecodeError):
        decode_stored_content(b"\xff\xfe", "none")


def test_unknown_encoding_raises() -> None:
    with pytest.raises(LookupError):
        decode_stored_content(b"abc", "no-such-encoding")
    with pytest.raises(LookupError):
        stored_content_bytes(b"abc", "no-such-encoding")


def test_stored_content_bytes_same_for_raw_and_zstd() -> None:
    payload = b'{"a": "caf\xc3\xa9"}'
    compressed = zstandard.ZstdCompressor(level=1).compress(payload)
    assert stored_content_bytes(payload, "raw") == payload
    assert stored_content_bytes(compressed, "zstd") == payload
    assert decode_stored_content(compressed, "zstd") == payload.decode("utf-8")
    assert decode_stored_content(payload, "none") == payload.decode("utf-8")


@pytest.mark.parametrize("name", ["latin-1", "zlib", "base64", "lz4", ""])
def test_only_raw_none_and_zstd_are_accepted(name: str) -> None:
    with pytest.raises(LookupError):
        stored_content_bytes(b"abc", name)
    with pytest.raises(LookupError):
        decode_stored_content(b"abc", name)


@pytest.mark.parametrize("name", ["RAW", "None", "ZSTD"])
def test_encoding_names_are_case_insensitive(name: str) -> None:
    payload = b"abc"
    data = zstandard.ZstdCompressor().compress(payload) if name == "ZSTD" else payload
    assert stored_content_bytes(data, name) == payload
    assert decode_stored_content(data, name) == "abc"
