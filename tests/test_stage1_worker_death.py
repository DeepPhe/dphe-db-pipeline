from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

from tests.fixtures import make_run

SCRIPT = textwrap.dedent(
    """
    import multiprocessing, os, sys
    from pathlib import Path

    from dphe_db_pipeline.loader import stage1
    from dphe_db_pipeline.runs import discover

    multiprocessing.set_start_method("fork")  # so the patched worker function is inherited

    def die(job):
        os._exit(9)

    die.__module__ = stage1.__name__
    die.__qualname__ = "_process_source"
    stage1._process_source = die
    try:
        stage1.load_sources(sys.argv[1], discover([Path(sys.argv[2])]), 2)
    except stage1.Stage1Error as exc:
        print("STAGE1ERROR", exc)
        sys.exit(3)
    print("LOADED")
    """
)


def test_killed_worker_fails_the_load_instead_of_hanging(
    tmp_path: Path, pg_database_url: str
) -> None:
    root = make_run(tmp_path, "r", [900000001, 900000002], decoys=False)
    proc = subprocess.run(
        [sys.executable, "-c", SCRIPT, pg_database_url, str(root)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "worker process died" in proc.stdout
