"""Smoke-test a frozen DeepPheVizDbCreator executable without Python at runtime."""

from __future__ import annotations

import argparse
import os
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import psycopg


def _run(binary: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(binary), *args],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--help-only", action="store_true")
    args = parser.parse_args()
    binary = args.binary.resolve()

    help_result = _run(binary, "--help")
    if help_result.returncode != 0 or "DEEPPHE" not in help_result.stdout.upper():
        raise RuntimeError(
            f"Frozen --help failed ({help_result.returncode}).\n"
            f"stdout:\n{help_result.stdout}\nstderr:\n{help_result.stderr}"
        )

    if args.help_only:
        print(f"Help smoke test passed: {binary}")
        return 0

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required for the PostgreSQL smoke test.")

    # `load` creates its target database and refuses one that is already loaded.
    target_url = urlsplit(database_url)._replace(path="/dphe_smoke").geturl()

    with tempfile.TemporaryDirectory(prefix="DeepPheVizDbCreator-smoke-") as temp_dir:
        # Two worker processes, so frozen multiprocessing is exercised too.
        run_result = _run(
            binary,
            "load",
            "--db",
            target_url,
            "--example",
            "--processes",
            "2",
            cwd=Path(temp_dir),
        )
        if run_result.returncode != 0:
            raise RuntimeError(
                f"Frozen example load failed ({run_result.returncode}).\n"
                f"stdout:\n{run_result.stdout}\nstderr:\n{run_result.stderr}"
            )

        with psycopg.connect(target_url) as conn:
            files_count = conn.execute("SELECT COUNT(*) FROM deepphe.files").fetchone()[0]
            summary_count = conn.execute(
                "SELECT COUNT(*) FROM deepphe.patient_summaries"
            ).fetchone()[0]
        if files_count <= 0 or summary_count <= 0:
            raise RuntimeError(
                "Frozen example load did not populate PostgreSQL tables: "
                f"files={files_count}, patient_summaries={summary_count}"
            )

    print(f"Smoke test passed: {binary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
