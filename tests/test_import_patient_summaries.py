from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from dphe_db_pipeline.extractor.import_patient_summaries import import_patient_summaries
from dphe_db_pipeline.postgres import connect


def test_unmapped_patient_is_counted_not_named(
    tmp_path: Path, pg_database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "s.jsonl"
    path.write_text(
        "\n".join(json.dumps({"patient_id": pid}) for pid in ("900000001", "900000777")) + "\n"
    )
    with connect(pg_database_url) as conn:
        conn.execute(
            "CREATE TABLE deepphe.patient_id_mapping (sequential_id int, patient_id text)"
        )
        conn.execute("INSERT INTO deepphe.patient_id_mapping VALUES (0, '900000001')")
        caplog.set_level(logging.DEBUG)
        assert import_patient_summaries(conn, path) == 1
    assert "900000777" not in caplog.text and "900000001" not in caplog.text
    assert "Skipped 1 summary line(s)" in caplog.text
