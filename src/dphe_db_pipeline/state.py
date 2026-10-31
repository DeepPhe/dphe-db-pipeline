"""Step bookkeeping in ``deepphe.load_state`` (plan section 4.7)."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from dphe_db_pipeline.postgres import DEEPPHE_SCHEMA


def ensure_load_state(conn: psycopg.Connection) -> None:
    conn.execute(f"CREATE SCHEMA IF NOT EXISTS {DEEPPHE_SCHEMA}")
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {DEEPPHE_SCHEMA}.load_state (step TEXT PRIMARY KEY, "
        "status TEXT NOT NULL, detail JSONB, started_at TIMESTAMPTZ DEFAULT now(), "
        "finished_at TIMESTAMPTZ)"
    )


def record_step(
    conn: psycopg.Connection,
    step: str,
    status: str,
    detail: dict[str, Any] | None = None,
) -> None:
    """Upsert a step; ``status`` 'running' starts it, anything else finishes it."""
    ensure_load_state(conn)
    finished = "NULL" if status == "running" else "now()"
    conn.execute(
        f"INSERT INTO {DEEPPHE_SCHEMA}.load_state (step, status, detail, finished_at) "
        f"VALUES (%s, %s, %s, {finished}) ON CONFLICT (step) DO UPDATE SET "
        "status = EXCLUDED.status, detail = EXCLUDED.detail, "
        f"started_at = CASE WHEN EXCLUDED.status = 'running' THEN now() "
        f"ELSE {DEEPPHE_SCHEMA}.load_state.started_at END, finished_at = EXCLUDED.finished_at",
        (step, status, Jsonb(detail) if detail is not None else None),
    )
    conn.commit()


def step_status(conn: psycopg.Connection, step: str) -> str | None:
    row = conn.execute(
        f"SELECT status FROM {DEEPPHE_SCHEMA}.load_state WHERE step = %s", (step,)
    ).fetchone()
    return None if row is None else str(row[0])
