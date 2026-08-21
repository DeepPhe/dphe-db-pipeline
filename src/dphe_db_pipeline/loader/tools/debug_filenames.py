#!/usr/bin/env python3
"""Debug what filenames look like in deepphe.files."""

from __future__ import annotations

import argparse

from dphe_db_pipeline.postgres import connect, fetchone_required, get_database_url


def debug_filenames(database_url: str | None = None) -> None:
    conn = connect(get_database_url(database_url))
    try:
        total = fetchone_required(conn.execute("SELECT COUNT(*) FROM deepphe.files"))[0]
        print(f"Total files: {total:,}\n")

        print("First 20 filenames:")
        for index, (filename,) in enumerate(
            conn.execute("SELECT filename FROM deepphe.files ORDER BY filename LIMIT 20"),
            1,
        ):
            has_underscore = "_" in filename
            print(f"  {index}. {filename} {'(has underscore)' if has_underscore else '(NO underscore)'}")

        print("\nCounting filenames without underscores using Python...")
        no_underscore_count = 0
        no_underscore_samples: list[str] = []
        for (filename,) in conn.execute("SELECT filename FROM deepphe.files LIMIT 100000"):
            if "_" not in filename:
                no_underscore_count += 1
                if len(no_underscore_samples) < 10:
                    no_underscore_samples.append(filename)

        print(f"Found {no_underscore_count} filenames without underscores (in first 100K files)")
        if no_underscore_samples:
            print("\nSamples of filenames without underscores:")
            for sample in no_underscore_samples:
                print(f"  - {sample}")

        sql_count = fetchone_required(conn.execute(
            "SELECT COUNT(*) FROM deepphe.files WHERE POSITION('_' IN filename) = 0"
        ))[0]
        print(f"\nSQL no-underscore count: {sql_count}")

        samples = conn.execute(
            """
            SELECT filename
            FROM deepphe.files
            WHERE POSITION('_' IN filename) = 0
            ORDER BY filename
            LIMIT 10
            """
        ).fetchall()
        print(f"Found {len(samples)} samples:")
        for (sample,) in samples:
            print(f"  - {sample}")
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default=None, help="PostgreSQL DATABASE_URL.")
    args = parser.parse_args()
    debug_filenames(args.database_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
