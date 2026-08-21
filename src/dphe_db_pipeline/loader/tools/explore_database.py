#!/usr/bin/env python3
"""Explore the DeepPhe PostgreSQL database structure."""

from __future__ import annotations

import argparse

from dphe_db_pipeline.postgres import connect, fetchone_required, get_database_url


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default=None, help="PostgreSQL DATABASE_URL.")
    args = parser.parse_args()

    conn = connect(get_database_url(args.database_url))
    try:
        tables = conn.execute(
            """
            SELECT table_schema, table_name
            FROM information_schema.tables
            WHERE table_schema IN ('deepphe', 'omop', 'lookup')
            ORDER BY table_schema, table_name
            """
        ).fetchall()

        print("Tables in database:")
        print("=" * 60)
        for schema, table in tables:
            print(f"  - {schema}.{table}")

        if any(schema == "deepphe" and table == "files" for schema, table in tables):
            print("\n" + "=" * 60)
            print("Schema for deepphe.files:")
            print("=" * 60)
            columns = conn.execute(
                """
                SELECT column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = 'deepphe' AND table_name = 'files'
                ORDER BY ordinal_position
                """
            ).fetchall()
            for name, data_type in columns:
                print(f"  {name} ({data_type})")

            count = fetchone_required(conn.execute(
                "SELECT COUNT(*) FROM deepphe.files WHERE filename LIKE '%_Concepts.json'"
            ))[0]
            print(f"\nFiles ending with '_Concepts.json': {count}")

            print("\n" + "=" * 60)
            print("Sample _Concepts.json filenames:")
            print("=" * 60)
            for (filename,) in conn.execute(
                "SELECT filename FROM deepphe.files WHERE filename LIKE '%_Concepts.json' LIMIT 5"
            ):
                print(f"  - {filename}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
