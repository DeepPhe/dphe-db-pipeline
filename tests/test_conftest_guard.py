from __future__ import annotations

import pytest

from tests.conftest import require_test_database


def test_guard_refuses_database_without_test_in_name() -> None:
    with pytest.raises(RuntimeError):
        require_test_database("postgresql://u:p@localhost:5432/dphe_4906_rel")


def test_guard_accepts_test_database() -> None:
    require_test_database("postgresql://u:p@localhost:5432/dphe_test")
