#!/usr/bin/env python3
"""Investigate filename structure to understand patient grouping."""

from __future__ import annotations

import argparse
from collections import defaultdict

from dphe_db_pipeline.postgres import connect, fetchone_required, get_database_url


def investigate_structure(database_url: str | None = None) -> None:
    conn = connect(get_database_url(database_url))
    cursor = conn.cursor()
    try:
        total = fetchone_required(conn.execute("SELECT COUNT(*) FROM deepphe.files"))[0]
        print(f"Total files: {total:,}\n")

        no_underscore = fetchone_required(conn.execute(
            "SELECT COUNT(DISTINCT filename) FROM deepphe.files WHERE POSITION('_' IN filename) = 0"
        ))[0]
        print(f"Filenames WITHOUT underscores: {no_underscore}")

        with_underscore = fetchone_required(conn.execute(
            "SELECT COUNT(DISTINCT filename) FROM deepphe.files WHERE POSITION('_' IN filename) > 0"
        ))[0]
        print(f"Filenames WITH underscores: {with_underscore:,}\n")

        print("Sample filenames WITHOUT underscores:")
        samples_no_underscore = [
            row[0]
            for row in conn.execute(
                """
                SELECT DISTINCT filename
                FROM deepphe.files
                WHERE POSITION('_' IN filename) = 0
                ORDER BY filename
                LIMIT 10
                """
            )
        ]
        for index, filename in enumerate(samples_no_underscore, 1):
            print(f"  {index}. {filename}")

        print("\n" + "=" * 80)
        print("Checking if files WITH underscores are related to files WITHOUT underscores:")
        print("=" * 80)
        for patient_id in samples_no_underscore[:3]:
            print(f"\nPatient ID: {patient_id}")
            related_count = fetchone_required(conn.execute(
                "SELECT COUNT(*) FROM deepphe.files WHERE filename LIKE %s",
                (patient_id + "_%",),
            ))[0]
            print(f"  Files starting with '{patient_id}_': {related_count}")
            if related_count > 0:
                related = [
                    row[0]
                    for row in conn.execute(
                        """
                        SELECT filename
                        FROM deepphe.files
                        WHERE filename LIKE %s
                        ORDER BY filename
                        LIMIT 5
                        """,
                        (patient_id + "_%",),
                    )
                ]
                for filename in related:
                    print(f"    - {filename}")

        print("\n" + "=" * 80)
        print("Analyzing structure of filenames WITH underscores:")
        print("=" * 80)
        samples_with = [
            row[0]
            for row in conn.execute(
                """
                SELECT filename
                FROM deepphe.files
                WHERE POSITION('_' IN filename) > 0
                ORDER BY filename
                LIMIT 20
                """
            )
        ]
        print("\nFirst 20 filenames WITH underscores:")
        for index, filename in enumerate(samples_with, 1):
            parts = filename.split("_")
            print(f"  {index}. {filename}")
            print(f"      Parts: {parts}")
            print(f"      First part (patient ID?): {parts[0]}")

        print("\n" + "=" * 80)
        print("Analyzing first part of filenames (before first underscore):")
        print("=" * 80)
        cursor.execute("SELECT filename FROM deepphe.files WHERE POSITION('_' IN filename) > 0")
        first_parts: defaultdict[str, int] = defaultdict(int)
        for (filename,) in cursor:
            first_parts[filename.split("_")[0]] += 1

        print(f"\nTotal unique 'first parts': {len(first_parts):,}")
        print("\nTop 10 'first parts' by file count:")
        for index, (part, count) in enumerate(
            sorted(first_parts.items(), key=lambda item: item[1], reverse=True)[:10],
            1,
        ):
            print(f"  {index}. '{part}' - {count:,} files")
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default=None, help="PostgreSQL DATABASE_URL.")
    args = parser.parse_args()
    investigate_structure(args.database_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
