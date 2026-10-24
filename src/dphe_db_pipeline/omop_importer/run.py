import argparse
import json
import logging
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from dotenv import dotenv_values, load_dotenv

from dphe_db_pipeline.postgres import (
    LOOKUP_SCHEMA,
    STAGING_SCHEMA,
    connect,
    get_database_url,
    mask_database_url,
    placeholders,
    quote_ident,
    table_ref,
)

from .db.omop.lookup_table_ops import create_lookup_tables
from .db.omop.translate_ops import process_translation
from .db.utils.delete_ops import drop_table
from .source.config_processor import (
    add_indexes_after_update,
    add_indexes_before_update,
    change_column_types,
    create_columns,
    process_csv_file,
)
from .source.json_demographics_processor import run_json_import

# Load environment variables from .env file (used as a fallback when explicit
# overrides are not threaded in by the caller).
load_dotenv()

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Valid source types
# ---------------------------------------------------------------------------
VALID_SOURCE_TYPES = ("csv", "mysql", "json")


def load_tasks_config(config_path: str | Path) -> dict:
    """Load importer task config from a JSON file or JS module exporting a JSON object."""
    config_path = Path(config_path)
    text = config_path.read_text(encoding="utf-8")

    if config_path.suffix == ".json":
        return json.loads(text)

    if config_path.suffix == ".js":
        body = text.strip()
        match = re.match(r"^(?:module\.exports\s*=|export\s+default)\s*", body)
        if not match:
            raise ValueError(
                f"Unsupported JS config format in {config_path}. Expected 'export default {{...}}' "
                "or 'module.exports = {...}'."
            )
        body = body[match.end() :].strip()
        if body.endswith(";"):
            body = body[:-1].strip()
        return json.loads(body)

    raise ValueError(f"Unsupported config format for {config_path}. Use .json or .js.")


def print_env_instructions():
    """Log instructions for creating a valid .env file."""
    instructions = (
        "Please create a .env file in your project root with the following content:\n\n"
        "# Ingestion source: csv | mysql | json\n"
        "SOURCE_TYPE=csv\n\n"
        "# Destination database (defaults to local Docker Compose if omitted)\n"
        "DATABASE_URL=postgresql://dphe:dphe@localhost:55432/dphe\n\n"
        "# Required for SOURCE_TYPE=csv (or pass it at runtime)\n"
        "SOURCE_DIR=<your_source_directory>\n\n"
        "# Required for SOURCE_TYPE=json\n"
        "JSON_SOURCE_PATH=<path_to_json_file_or_folder>\n\n"
        "# Required for SOURCE_TYPE=mysql (read-only source)\n"
        "MYSQL_HOST=<your_mysql_host>\n"
        "MYSQL_PORT=<your_mysql_port>\n"
        "MYSQL_USER=<your_mysql_user>\n"
        "MYSQL_PASSWORD=<your_mysql_password>\n"
        "MYSQL_DATABASE=<your_mysql_database>\n\n"
        "Replace the placeholders with your actual configuration."
    )
    logger.info(instructions)


_MYSQL_FIELDS = ("MYSQL_HOST", "MYSQL_PORT", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DATABASE")


def _validate_config_values(values: Mapping[str, str | None]) -> list[str]:
    """
    Validate a flat mapping of importer config values against the per-source rules.

    Single source of truth shared by ``load_config`` (which raises) and ``check_env``
    (which returns a bool). Returns a list of human-readable problems; empty == valid.

    Always required:
      - SOURCE_TYPE  (csv | mysql | json)
      - DATABASE_URL (or local Docker Compose default)

    SOURCE_TYPE=csv also requires SOURCE_DIR; json requires JSON_SOURCE_PATH;
    mysql requires all MYSQL_* connection fields.
    """
    problems: list[str] = []

    source_type = (values.get("SOURCE_TYPE") or "").lower()
    if not source_type:
        problems.append("SOURCE_TYPE is required (csv | mysql | json).")
    elif source_type not in VALID_SOURCE_TYPES:
        problems.append(
            f"Invalid SOURCE_TYPE '{source_type}'. Must be one of: {', '.join(VALID_SOURCE_TYPES)}."
        )

    if values.get("SQLITE_DB_PATH"):
        problems.append("SQLITE_DB_PATH is no longer supported. Use DATABASE_URL.")

    if source_type == "csv" and not values.get("SOURCE_DIR"):
        problems.append("SOURCE_DIR is required when SOURCE_TYPE=csv.")

    if source_type == "json" and not values.get("JSON_SOURCE_PATH"):
        problems.append("JSON_SOURCE_PATH is required when SOURCE_TYPE=json.")

    if source_type == "mysql":
        missing = [key for key in _MYSQL_FIELDS if not values.get(key)]
        if missing:
            problems.append(f"Missing MySQL source fields: {', '.join(missing)}.")

    return problems


def check_env() -> bool:
    """
    Validate that a .env file in the CWD satisfies the rules for its SOURCE_TYPE.

    Delegates to the shared validator so it can never drift from ``load_config``.

    Returns:
        bool: True if all required fields are present.
    """
    env_file = ".env"
    if not os.path.exists(env_file):
        logger.error(".env file not found.")
        print_env_instructions()
        return False

    problems = _validate_config_values(dotenv_values(env_file))
    if problems:
        for problem in problems:
            logger.error("%s", problem)
        print_env_instructions()
        return False

    logger.info("All required fields are present in the .env file.")
    return True


def load_config(
    *,
    source_type: str | None = None,
    database_url: str | None = None,
    source_dir: str | Path | None = None,
    json_source_path: str | Path | None = None,
) -> dict:
    """
    Build the importer configuration from explicit overrides, falling back to env vars.

    The destination is always PostgreSQL; SOURCE_TYPE controls where data is read from.
    Any argument left as None is resolved from the environment (.env / os.environ),
    so the standalone CLI keeps working while the pipeline threads config in directly.
    Validation uses the same rules as ``check_env`` via ``_validate_config_values``.

    Returns:
        dict: Configuration values.
    """
    source_type = (source_type or os.getenv("SOURCE_TYPE") or "csv").lower()
    values: dict[str, str | None] = {
        "SOURCE_TYPE": source_type,
        "DATABASE_URL": get_database_url(database_url or os.getenv("DATABASE_URL")),
        "SQLITE_DB_PATH": os.getenv("SQLITE_DB_PATH", ""),
        "SOURCE_DIR": str(source_dir) if source_dir else os.getenv("SOURCE_DIR", ""),
        "JSON_SOURCE_PATH": str(json_source_path)
        if json_source_path
        else os.getenv("JSON_SOURCE_PATH", ""),
        **{key: os.getenv(key, "") for key in _MYSQL_FIELDS},
    }

    problems = _validate_config_values(values)
    if problems:
        raise ValueError(" ".join(problems) + " Please check your configuration.")

    config: dict = {
        "SOURCE_TYPE": source_type,
        "DATABASE_URL": values["DATABASE_URL"],
    }
    if source_type in ("csv", "json"):
        config["SOURCE_DIR"] = values["SOURCE_DIR"]
    if source_type == "json":
        config["JSON_SOURCE_PATH"] = values["JSON_SOURCE_PATH"]
    if source_type == "mysql":
        for key in _MYSQL_FIELDS:
            config[key] = values[key]

    return config


def _open_postgres(database_url: str):
    """Open a PostgreSQL connection configured for the importer schemas."""
    return connect(database_url)


def process_file_worker(csv_path, config, batch_size=50000):
    """Import one CSV file into the PostgreSQL OMOP schema."""
    conn = None
    cursor = None
    try:
        conn = _open_postgres(config["DATABASE_URL"])
        cursor = conn.cursor()
        process_csv_file(cursor, conn, csv_path, batch_size=batch_size)
        logger.info("Completed processing %s", os.path.basename(csv_path))
        return csv_path, True, ""
    except Exception as e:
        message = f"Error processing {os.path.basename(csv_path)}: {e}"
        logger.error(message)
        return csv_path, False, message
    finally:
        if cursor is not None:
            cursor.close()
        if conn is not None:
            conn.close()


def run_csv_import(csv_files, config, cursor=None, conn=None):
    """Import CSV files into PostgreSQL. Runs sequentially for transactional rebuilds."""
    failures = []
    owns_connection = conn is None or cursor is None
    if owns_connection:
        conn = _open_postgres(config["DATABASE_URL"])
        cursor = conn.cursor()

    try:
        for csv_path in csv_files:
            try:
                process_csv_file(cursor, conn, csv_path, batch_size=5000)
                logger.info("Completed processing %s", os.path.basename(csv_path))
            except Exception as exc:
                message = f"Error processing {os.path.basename(csv_path)}: {exc}"
                logger.error(message)
                failures.append(message)
                try:
                    conn.rollback()
                except Exception:
                    pass
        if failures:
            raise RuntimeError(
                f"CSV import failed for {len(failures)} file(s): " + "; ".join(failures)
            )
    finally:
        if owns_connection:
            cursor.close()
            conn.close()


def run_mysql_source_import(config, pg_cursor, pg_conn):
    """
    Read source tables from MySQL (read-only) and write them into PostgreSQL.

    Uses SELECT on the MySQL source and INSERT into PostgreSQL destination,
    never committing or writing anything back to MySQL.
    """
    try:
        import mysql.connector  # conditional import — only needed for mysql source
    except ImportError as exc:
        raise RuntimeError(
            "mysql-connector-python is required for SOURCE_TYPE=mysql. Run: uv sync"
        ) from exc

    logger.info("Connecting to MySQL source (read-only)...")
    mysql_conn = mysql.connector.connect(
        host=config["MYSQL_HOST"],
        port=int(config["MYSQL_PORT"]),
        user=config["MYSQL_USER"],
        password=config["MYSQL_PASSWORD"],
        database=config["MYSQL_DATABASE"],
    )

    try:
        mysql_cursor = mysql_conn.cursor(buffered=True)
        # List all tables in the source MySQL database
        mysql_cursor.execute("SHOW TABLES;")
        tables = [row[0] for row in mysql_cursor.fetchall()]
        logger.info("Found %d tables in MySQL source: %s", len(tables), tables)

        for table_name in tables:
            logger.info("Importing MySQL source table: %s", table_name)
            mysql_cursor.execute(f"SELECT * FROM `{table_name}` LIMIT 0;")
            columns = [desc[0] for desc in mysql_cursor.description]

            dest_table = table_ref(table_name, STAGING_SCHEMA)
            col_defs = ", ".join(f"{quote_ident(c)} TEXT" for c in columns)
            pg_cursor.execute(f"DROP TABLE IF EXISTS {dest_table};")
            pg_cursor.execute(f"CREATE TABLE IF NOT EXISTS {dest_table} ({col_defs});")
            pg_conn.commit()

            # Stream rows in batches
            mysql_cursor.execute(f"SELECT * FROM `{table_name}`;")
            col_names = ", ".join(quote_ident(c) for c in columns)
            insert_sql = (
                f"INSERT INTO {dest_table} ({col_names}) VALUES ({placeholders(len(columns))})"
            )
            batch_size = 5000
            batch = []
            total = 0
            while True:
                rows = mysql_cursor.fetchmany(batch_size)
                if not rows:
                    break
                batch = [tuple(str(v) if v is not None else None for v in row) for row in rows]
                pg_cursor.executemany(insert_sql, batch)
                pg_conn.commit()
                total += len(batch)
                logger.info("  %d rows inserted into %s", total, table_name)

            logger.info("Done importing %s: %d total rows.", table_name, total)

        mysql_cursor.close()
    finally:
        mysql_conn.close()
        logger.info("MySQL source connection closed.")


def run_omop_import(
    config_path: str | Path,
    *,
    source_type: str | None = None,
    database_url: str | None = None,
    source_dir: str | Path | None = None,
    json_source_path: str | Path | None = None,
) -> None:
    """Run the OMOP importer with optional runtime overrides threaded in directly."""
    _run_omop_import(
        Path(config_path),
        source_type=source_type,
        database_url=database_url,
        source_dir=source_dir,
        json_source_path=json_source_path,
    )


def _run_omop_import(
    config_path: Path,
    *,
    source_type: str | None = None,
    database_url: str | None = None,
    source_dir: str | Path | None = None,
    json_source_path: str | Path | None = None,
) -> None:
    tasks_config = load_tasks_config(config_path)

    # Resolve lookup_tables_dir relative to the config file so it works from any CWD
    config_dir = config_path.resolve().parent
    lookup_cfg = tasks_config.get("before_update", {}).get("add_lookup_tables", {})
    if lookup_cfg and not Path(lookup_cfg.get("lookup_tables_dir", "")).is_absolute():
        lookup_cfg["lookup_tables_dir"] = str(config_dir / lookup_cfg["lookup_tables_dir"])

    config = load_config(
        source_type=source_type,
        database_url=database_url,
        source_dir=source_dir,
        json_source_path=json_source_path,
    )

    source_type = config["SOURCE_TYPE"]
    logger.info("SOURCE_TYPE: %s", source_type)
    logger.info("DATABASE_URL: %s", mask_database_url(config["DATABASE_URL"]))

    # ---------------------------------------------------------------------------
    # Destination connection — always PostgreSQL
    # ---------------------------------------------------------------------------
    pg_conn = _open_postgres(config["DATABASE_URL"])
    staging_cursor = pg_conn.cursor()
    lookup_cursor = pg_conn.cursor()

    cursors: dict[str | None, Any] = {
        STAGING_SCHEMA: staging_cursor,
        LOOKUP_SCHEMA: lookup_cursor,
    }
    conns: dict[str | None, Any] = {
        STAGING_SCHEMA: pg_conn,
        LOOKUP_SCHEMA: pg_conn,
        None: pg_conn,
    }
    cursors[None] = pg_conn.cursor()

    # ---------------------------------------------------------------------------
    # Source ingestion (what changes per mode; destination is always the same)
    # ---------------------------------------------------------------------------
    if source_type == "csv":
        source_dir = str(config.get("SOURCE_DIR", ""))
        if not os.path.isdir(source_dir):
            raise FileNotFoundError(
                f"SOURCE_DIR '{source_dir}' does not exist or is not a directory."
            )
        csv_files = [
            os.path.join(source_dir, f)
            for f in os.listdir(source_dir)
            if f.lower().endswith(".csv")
        ]
        logger.info("Found %d CSV files -- importing into PostgreSQL staging...", len(csv_files))
        run_csv_import(csv_files, config, cursor=staging_cursor, conn=pg_conn)
        logger.info("CSV import complete.")

    elif source_type == "mysql":
        run_mysql_source_import(config, staging_cursor, pg_conn)
        logger.info("MySQL source import complete.")

    elif source_type == "json":
        json_path = config.get("JSON_SOURCE_PATH", "")
        logger.info("JSON ingestion mode enabled — source: %s", json_path)

    # ---------------------------------------------------------------------------
    # Pipeline steps — always run against PostgreSQL destination
    # ---------------------------------------------------------------------------
    logger.info("Dropping calculated tables for fresh rebuild...")
    drop_table(
        cursors[LOOKUP_SCHEMA],
        conns[LOOKUP_SCHEMA],
        "calculated_dx_data",
        True,
        schema=LOOKUP_SCHEMA,
    )
    drop_table(
        cursors[LOOKUP_SCHEMA],
        conns[LOOKUP_SCHEMA],
        "calculated_pt_icd_codes",
        True,
        schema=LOOKUP_SCHEMA,
    )
    drop_table(
        cursors[LOOKUP_SCHEMA],
        conns[LOOKUP_SCHEMA],
        "calculated_patient_data",
        True,
        schema=LOOKUP_SCHEMA,
    )

    if source_type != "json":
        # Source-table-dependent steps (skipped in JSON mode where source tables don't exist)
        change_column_types(cursors, conns, tasks_config)
        add_indexes_before_update(cursors, conns, tasks_config)
        create_lookup_tables(cursors, conns, tasks_config["before_update"]["add_lookup_tables"])
        create_columns(cursors, conns, tasks_config)
        add_indexes_after_update(cursors, conns, tasks_config)
        process_translation(cursors, conns, tasks_config)
    else:
        logger.info("Skipping source-table-dependent pipeline steps in JSON mode.")
        run_json_import(config["JSON_SOURCE_PATH"], pg_conn, lookup_cursor)

    # ---------------------------------------------------------------------------
    # Cleanup
    # ---------------------------------------------------------------------------
    for cursor in cursors.values():
        cursor.close()
    pg_conn.close()

    logger.info("Pipeline complete.")


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - [%(levelname)-8s] - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    parser = argparse.ArgumentParser(
        description="OMOP data importer - destination is always PostgreSQL."
    )
    parser.add_argument(
        "--omop-config",
        dest="omop_config",
        required=True,
        help="Path to the OMOP importer configuration file (.json or .js)",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL DATABASE_URL (default: env DATABASE_URL or local Docker Compose URL)",
    )
    parser.add_argument(
        "--source-type",
        choices=VALID_SOURCE_TYPES,
        default=None,
        help="Override SOURCE_TYPE from .env (csv | mysql | json)",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Override SOURCE_DIR for SOURCE_TYPE=csv.",
    )
    args = parser.parse_args()

    if args.source_dir and args.source_type is None:
        args.source_type = "csv"
    if args.source_dir and args.source_type != "csv":
        parser.error("--source-dir can only be used with --source-type csv.")

    try:
        run_omop_import(
            args.omop_config,
            source_type=args.source_type,
            database_url=args.database_url,
            source_dir=args.source_dir.resolve() if args.source_dir else None,
        )
    except Exception as exc:
        logger.error("Error: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
