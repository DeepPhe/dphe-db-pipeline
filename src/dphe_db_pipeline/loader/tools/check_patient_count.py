#!/usr/bin/env python3
"""Check the actual number of distinct patients in deepphe.files."""

from __future__ import annotations

import argparse

from dphe_db_pipeline.postgres import connect, fetchone_required, get_database_url


def check_patients(database_url: str | None = None):
    conn = connect(get_database_url(database_url))
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT DISTINCT
                CASE
                    WHEN POSITION('_' IN filename) > 0 THEN
                        CASE
                            WHEN SUBSTRING(filename FROM GREATEST(POSITION('_' IN filename) - 5, 1) FOR 5) = '.json'
                            THEN SUBSTRING(filename FROM 1 FOR POSITION('_' IN filename) - 1)
                            ELSE SUBSTRING(filename FROM 1 FOR POSITION('_' IN filename) - 1) || '.json'
                        END
                    WHEN POSITION('.json' IN filename) > 0 THEN filename
                    ELSE filename || '.json'
                END AS patient_id
            FROM deepphe.files
            WHERE POSITION('_' IN filename) > 0
            ORDER BY patient_id
            """
        )
        patient_ids = [row[0] for row in cursor.fetchall()]

        print(f"Total unique patient IDs (with .json extension): {len(patient_ids)}")
        if patient_ids:
            print("\nFirst 10 patients:")
            for index, patient_id in enumerate(patient_ids[:10], 1):
                print(f"  {index}. {patient_id}")

            if len(patient_ids) > 10:
                print("\nLast 10 patients:")
                for index, patient_id in enumerate(patient_ids[-10:], len(patient_ids) - 9):
                    print(f"  {index}. {patient_id}")
        else:
            print("\nNo patient IDs found")

        total_files = fetchone_required(conn.execute("SELECT COUNT(*) FROM deepphe.files"))[0]
        print(f"\nTotal files in database: {total_files}")
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default=None, help="PostgreSQL DATABASE_URL.")
    args = parser.parse_args()
    check_patients(args.database_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
