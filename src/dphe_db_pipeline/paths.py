"""Filesystem conventions shared by the extractor scripts."""

from __future__ import annotations

from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
DEFAULT_OUTPUT_ROOT = Path.cwd() / "output"

DEFAULT_INPUT_DIR = PACKAGE_ROOT / "resources" / "example" / "dphe_output"
DEFAULT_EXTRACTION_DATA_DIR = DEFAULT_OUTPUT_ROOT / "extraction" / "data"
