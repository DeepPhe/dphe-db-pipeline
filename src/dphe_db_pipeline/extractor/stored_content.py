"""Decode content blobs stored by the Stage 1 loader."""

from __future__ import annotations

from typing import Any, cast

zstd: Any
try:
    import zstandard as zstd
    ZSTD_AVAILABLE = True
except ImportError:
    ZSTD_AVAILABLE = False
    zstd = None


def stored_content_bytes(content: Any, encoding: str) -> bytes:
    """Return the original bytes of a stored blob; only decompresses, never decodes.

    Accepts only raw, none and zstd; raises LookupError for any other encoding name.
    """
    if isinstance(content, str):
        return content.encode("utf-8")
    if isinstance(content, memoryview):
        content = content.tobytes()
    if isinstance(content, bytearray):
        content = bytes(content)
    if not isinstance(content, bytes):
        return str(content).encode("utf-8")

    normalized_encoding = (encoding or "").lower()
    if normalized_encoding == "zstd":
        if not ZSTD_AVAILABLE:
            raise ImportError(
                "zstandard library required for zstd decompression. "
                "Install with: pip install zstandard"
            )
        decompressor = zstd.ZstdDecompressor()
        return cast(bytes, decompressor.decompress(content))

    if normalized_encoding not in ("raw", "none"):
        raise LookupError(f"unknown stored content encoding: {encoding!r}")
    return content


def decode_stored_content(content: Any, encoding: str) -> str:
    """Return text content from a raw or compressed database blob value.

    Strict: invalid UTF-8 raises UnicodeDecodeError, an unknown encoding raises LookupError.
    """
    if isinstance(content, str):
        return content
    return stored_content_bytes(content, encoding).decode("utf-8")
