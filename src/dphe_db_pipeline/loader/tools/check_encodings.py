#!/usr/bin/env python3
"""Check encodings used in deepphe.files."""

from __future__ import annotations

import argparse

from dphe_db_pipeline.postgres import connect, get_database_url


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default=None, help="PostgreSQL DATABASE_URL.")
    args = parser.parse_args()

    conn = connect(get_database_url(args.database_url))
    try:
        results = conn.execute(
            """
            SELECT encoding, COUNT(*) AS count
            FROM deepphe.files
            WHERE filename LIKE '%_Concepts.json'
            GROUP BY encoding
            ORDER BY count DESC
            """
        ).fetchall()

        print("Encodings used in _Concepts.json files:")
        print("=" * 60)
        for encoding, count in results:
            print(f"  {encoding or 'NULL'}: {count} file(s)")

        print("\n" + "=" * 60)
        print("Sample files with each encoding:")
        print("=" * 60)
        for encoding, _ in results:
            print(f"\nEncoding: {encoding or 'NULL'}")
            rows = conn.execute(
                """
                SELECT filename
                FROM deepphe.files
                WHERE filename LIKE '%_Concepts.json' AND encoding IS NOT DISTINCT FROM %s
                LIMIT 3
                """,
                (encoding,),
            ).fetchall()
            for row in rows:
                print(f"  - {row[0]}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
