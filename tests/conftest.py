from __future__ import annotations

import os

import psycopg
import pytest
from psycopg import conninfo as _conninfo

from dphe_db_pipeline.postgres import (
    APP_SCHEMAS,
    DEFAULT_DATABASE_URL,
    connect,
    get_database_url,
    quote_ident,
)

# Tests run against a dedicated database; its loader schemas are dropped before each test.
TEST_DB_NAME = "dphe_test"


def require_test_database(url: str) -> None:
    """Refuse to run destructive test setup against a database whose name lacks "test"."""
    name = str(_conninfo.conninfo_to_dict(url).get("dbname") or "")
    if "test" not in name.lower():
        raise RuntimeError(
            "Refusing to use a database whose name does not contain 'test' for tests."
        )


def _test_database_url() -> str:
    """Return the dedicated test database URL (never the persistent app database)."""
    explicit = os.getenv("DPHE_TEST_DATABASE_URL")
    if explicit:
        return explicit
    params = _conninfo.conninfo_to_dict(DEFAULT_DATABASE_URL)
    params["dbname"] = TEST_DB_NAME
    return _conninfo.make_conninfo(**params)


def _ensure_test_database(url: str) -> None:
    """Create the dedicated test database if it does not exist (CREATE DATABASE has no IF NOT EXISTS)."""
    params = _conninfo.conninfo_to_dict(url)
    dbname = params["dbname"]
    admin_params = _conninfo.conninfo_to_dict(get_database_url())  # persistent app DB as maintenance
    admin_url = _conninfo.make_conninfo(**admin_params)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)
        ).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{dbname}"')


@pytest.fixture
def pg_database_url() -> str:
    """Return a clean, dedicated PostgreSQL *test* database URL for one test."""
    database_url = _test_database_url()
    require_test_database(database_url)
    try:
        _ensure_test_database(database_url)
        conn = connect(database_url)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL test database is not available: {exc}")

    try:
        for schema in APP_SCHEMAS:  # only the loader's own schemas, in a test database
            conn.execute(f"DROP SCHEMA IF EXISTS {quote_ident(schema)} CASCADE")
        conn.commit()
    finally:
        conn.close()
    return database_url


@pytest.fixture
def omop_database_url() -> str:
    """URL of a database ``dphe_test_omop`` holding the synthetic OMOP fixture (schema cdm)."""
    from pathlib import Path

    params = _conninfo.conninfo_to_dict(_test_database_url())
    params["dbname"] = "dphe_test_omop"
    url = _conninfo.make_conninfo(**params)
    require_test_database(_test_database_url())
    require_test_database(url)
    try:
        _ensure_test_database(url)
        with psycopg.connect(url, autocommit=True) as conn:
            sql = (Path(__file__).parent / "resources" / "omop_fixture.sql").read_text()
            conn.execute(sql)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL test database is not available: {exc}")
    return url
