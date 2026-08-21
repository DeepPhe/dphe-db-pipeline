import sys
from unittest.mock import patch

from dphe_db_pipeline.extractor.generate_patient_summaries import main as summaries_main
from dphe_db_pipeline.extractor.import_parsed_data import DatabaseImporter
from dphe_db_pipeline.postgres import connect


def test_drop_all_tables_removes_omop_bitmap_tables(pg_database_url: str) -> None:
    conn = connect(pg_database_url)
    try:
        for table_name in (
            "omop_age_at_dx",
            "omop_gender",
            "omop_race",
            "omop_ethnicity",
            "omop_cancers",
        ):
            conn.execute(f"CREATE TABLE deepphe.{table_name} (id INTEGER PRIMARY KEY)")
        conn.commit()
    finally:
        conn.close()

    importer = DatabaseImporter(pg_database_url)
    assert importer.connect()
    try:
        assert importer.drop_all_tables()
    finally:
        importer.disconnect()

    conn = connect(pg_database_url)
    try:
        remaining_tables = {
            row[0]
            for row in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'deepphe'"
            )
        }
    finally:
        conn.close()

    assert not {
        "omop_age_at_dx",
        "omop_gender",
        "omop_race",
        "omop_ethnicity",
        "omop_cancers",
    }.intersection(remaining_tables)


def test_generate_patient_summaries_cli_fails_when_no_rows_written(
    tmp_path,
    pg_database_url: str,
) -> None:
    output_path = tmp_path / "patient_summaries.jsonl"

    with patch.object(
        sys,
        "argv",
        [
            "generate_patient_summaries.py",
            "--database-url",
            pg_database_url,
            "--output",
            str(output_path),
        ],
    ):
        assert summaries_main() == 1
