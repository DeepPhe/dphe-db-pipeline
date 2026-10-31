from __future__ import annotations

import pytest

from dphe_db_pipeline.cli import build_parser, main


def test_load_help_documents_every_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["load", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for flag in (
        "--db", "--runs", "--example", "--omop", "--omop-schema", "--vocab-schema",
        "--cancer-types", "--cancer-map", "--work-dir", "--processes", "--resume",
    ):  # fmt: skip
        assert flag in out


def test_runs_or_example_is_required() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["load", "--db", "x"])
    with pytest.raises(SystemExit):
        build_parser().parse_args(["load", "--db", "x", "--runs", "a", "--example"])


def test_unknown_cancer_type_exits_2() -> None:
    assert main(["load", "--db", "x", "--example", "--cancer-types", "Nope"]) == 2


def test_command_is_required() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args([])
