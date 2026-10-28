"""CLI guard tests: --reset is opt-in and --only-loader skips Stage 2 validation."""

from pathlib import Path

import pytest

from dphe_db_pipeline import pipeline


def _run(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> int:
    monkeypatch.setattr("sys.argv", ["dphe-pipeline", *argv])
    return pipeline.main()


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    counts = {"reset": 0, "loader": 0, "importer": 0}
    monkeypatch.setattr(pipeline, "_reset_postgres_output", lambda url: counts.__setitem__("reset", counts["reset"] + 1))
    monkeypatch.setattr(pipeline, "_run_loader", lambda **kw: counts.__setitem__("loader", counts["loader"] + 1))
    monkeypatch.setattr(pipeline, "_run_importer", lambda **kw: counts.__setitem__("importer", counts["importer"] + 1))
    monkeypatch.setattr(pipeline, "get_database_url", lambda url=None: "postgresql://x/y")
    monkeypatch.delenv("SOURCE_TYPE", raising=False)
    monkeypatch.delenv("SOURCE_DIR", raising=False)
    return counts


def test_loader_does_not_reset_by_default(
    monkeypatch: pytest.MonkeyPatch, calls: dict[str, int], tmp_path: Path
) -> None:
    assert _run(monkeypatch, ["--input-dir", str(tmp_path), "--only-loader"]) == 0
    assert calls == {"reset": 0, "loader": 1, "importer": 0}


def test_reset_flag_resets_before_loader(
    monkeypatch: pytest.MonkeyPatch, calls: dict[str, int], tmp_path: Path
) -> None:
    assert _run(monkeypatch, ["--input-dir", str(tmp_path), "--only-loader", "--reset"]) == 0
    assert calls == {"reset": 1, "loader": 1, "importer": 0}


def test_only_loader_needs_no_stage2_arguments(
    monkeypatch: pytest.MonkeyPatch, calls: dict[str, int], tmp_path: Path
) -> None:
    # No --skip-importer, no --source-dir/--demographics: previously a parser error.
    assert _run(monkeypatch, ["--input-dir", str(tmp_path), "--only-loader"]) == 0


def test_reset_with_skip_loader_is_rejected(
    monkeypatch: pytest.MonkeyPatch, calls: dict[str, int]
) -> None:
    with pytest.raises(SystemExit):
        _run(monkeypatch, ["--skip-loader", "--reset"])
