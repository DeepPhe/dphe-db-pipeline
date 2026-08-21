from __future__ import annotations

import os

import psycopg
import pytest

from dphe_db_pipeline.postgres import (
    DEFAULT_DATABASE_URL,
    connect,
    get_database_url,
    reset_application_schemas,
)


@pytest.fixture
def pg_database_url() -> str:
    """Return a clean PostgreSQL database URL for one test."""
    database_url = get_database_url(os.getenv("DPHE_TEST_DATABASE_URL") or DEFAULT_DATABASE_URL)
    try:
        conn = connect(database_url)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL test database is not available: {exc}")

    try:
        reset_application_schemas(conn, allow_unsafe=True)
    finally:
        conn.close()
    return database_url
