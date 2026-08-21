#!/usr/bin/env python3
"""Query and verify files in the PostgreSQL DeepPhe file store."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dphe_db_pipeline.extractor.stored_content import decode_stored_content
from dphe_db_pipeline.postgres import connect, fetchone_required, get_database_url


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def query_prefix(database_url: str | None, prefix_str: str, limit: int = 10, show_values: bool = False):
    """Query all keys that start with the given prefix."""
    conn = connect(database_url)
    try:
        escaped_prefix = _escape_like(prefix_str)
        cursor = conn.execute(
            """
            SELECT filename, content, encoding
            FROM deepphe.files
            WHERE filename LIKE %s ESCAPE '\\'
            ORDER BY filename
            LIMIT %s
            """,
            (escaped_prefix + "%", limit if limit else 2147483647),
        )

        count = 0
        for filename, content, encoding in cursor:
            print(filename)
            if show_values:
                preview = decode_stored_content(content, encoding)[:100]
                raw_size = len(content.tobytes() if isinstance(content, memoryview) else content)
                print(f"  Size: {raw_size} bytes")
                print(f"  Preview: {preview}...\n")
            count += 1

        if count == 0:
            print(f"No keys found with prefix '{prefix_str}'")
        elif limit and count >= limit:
            print(f"\n... (showing first {limit} keys)")
    finally:
        conn.close()


def list_keys(database_url: str | None, limit: int = 10):
    """List keys stored in PostgreSQL."""
    conn = connect(database_url)
    try:
        print("Keys in database:")
        print("-" * 50)
        cursor = conn.execute(
            "SELECT filename FROM deepphe.files ORDER BY filename LIMIT %s",
            (limit if limit else 2147483647,),
        )
        count = 0
        for (filename,) in cursor:
            print(filename)
            count += 1

        if limit and count >= limit:
            print(f"\n... (showing first {limit} keys, use --limit to see more)")

        total = fetchone_required(conn.execute("SELECT COUNT(*) FROM deepphe.files"))[0]
        print(f"\nTotal keys: {total}")
    finally:
        conn.close()


def get_file(database_url: str | None, filename: str, output_path: str | None = None):
    """Retrieve a file from PostgreSQL."""
    conn = connect(database_url)
    try:
        row = conn.execute(
            "SELECT content, encoding FROM deepphe.files WHERE filename = %s",
            (filename,),
        ).fetchone()

        if row is None:
            print(f"File not found: {filename}")
            return False

        content, encoding = row
        text = decode_stored_content(content, encoding)

        if output_path:
            Path(output_path).write_text(text, encoding="utf-8")
            print(f"File extracted to: {output_path}")
        else:
            print(f"File found: {filename}")
            print(f"Size: {len(text.encode('utf-8'))} bytes")
            print("\nContent preview:")
            print("-" * 50)
            print(text[:500])
            if len(text) > 500:
                print("\n... (truncated)")
        return True
    finally:
        conn.close()


def count_keys(database_url: str | None):
    """Count total number of keys in the database."""
    conn = connect(database_url)
    try:
        count = fetchone_required(conn.execute("SELECT COUNT(*) FROM deepphe.files"))[0]
        print(f"Total keys in database: {count}")

        last_10 = conn.execute(
            "SELECT filename, content FROM deepphe.files ORDER BY filename DESC LIMIT 10"
        ).fetchall()
        if last_10:
            last_10.reverse()
            print(f"\nLast {len(last_10)} key/value pairs:")
            print("-" * 50)
            for filename, content in last_10:
                raw = content.tobytes() if isinstance(content, memoryview) else content
                print(f"Key: {filename}")
                print(f"  Size: {len(raw)} bytes")
                print()
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Query and verify PostgreSQL file-store contents")
    parser.add_argument("--database-url", default=None, help="PostgreSQL DATABASE_URL.")

    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    list_parser = subparsers.add_parser("list", help="List keys in the database")
    list_parser.add_argument("--limit", type=int, default=10, help="Maximum keys to display")

    get_parser = subparsers.add_parser("get", help="Get a file from the database")
    get_parser.add_argument("filename", help="Filename/key to retrieve")
    get_parser.add_argument("-o", "--output", help="Output path to save the file")

    subparsers.add_parser("count", help="Count total keys in database")

    prefix_parser = subparsers.add_parser("prefix", help="Query keys by prefix")
    prefix_parser.add_argument("prefix", help="Prefix to search for")
    prefix_parser.add_argument("--limit", type=int, default=10, help="Maximum keys to display")
    prefix_parser.add_argument("--show-values", action="store_true", help="Show value previews")

    args = parser.parse_args()
    database_url = get_database_url(args.database_url)

    if not args.command:
        parser.print_help()
        sys.exit(1)

    try:
        if args.command == "list":
            list_keys(database_url, args.limit)
        elif args.command == "get":
            get_file(database_url, args.filename, args.output)
        elif args.command == "count":
            count_keys(database_url)
        elif args.command == "prefix":
            query_prefix(database_url, args.prefix, args.limit, args.show_values)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
