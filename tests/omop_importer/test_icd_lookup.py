from pathlib import Path

from dphe_db_pipeline.omop_importer import run
from dphe_db_pipeline.omop_importer.db.omop.lookup_table_ops import create_lookup_tables
from dphe_db_pipeline.postgres import connect


def test_default_icd_lookup_loads_only_runtime_fields(pg_database_url: str) -> None:
    importer_dir = (
        Path(__file__).resolve().parents[2] / "src" / "dphe_db_pipeline" / "omop_importer"
    )
    tasks_config = run.load_tasks_config(importer_dir / "omop-config.js")
    lookup_config = tasks_config["before_update"]["add_lookup_tables"]
    lookup_config["lookup_tables_dir"] = str(importer_dir / "lookup_tables")

    conn = connect(pg_database_url)
    try:
        create_lookup_tables({"lookup": conn.cursor()}, {"lookup": conn}, lookup_config)
        columns = [
            row[0]
            for row in conn.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'lookup'
                  AND table_name = 'icd_codes'
                ORDER BY ordinal_position
                """
            )
        ]
        row_count = conn.execute("SELECT COUNT(*) FROM lookup.icd_codes").fetchone()[0]
    finally:
        conn.close()

    assert columns == ["code", "vocab", "cancer"]
    assert row_count == 52
