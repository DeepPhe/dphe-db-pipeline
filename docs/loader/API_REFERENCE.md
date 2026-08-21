# PostgreSQL API Usage

Stage 1 stores DeepPhe source files in PostgreSQL table `deepphe.files`. The
`content` column is `bytea` and may contain raw, zstd-compressed, or lz4-compressed
bytes. Use the `encoding` column to decide how to decode each row.

## Connect from Python

```python
import zstandard as zstd

from dphe_db_pipeline.postgres import connect

with connect("postgresql://dphe:dphe@localhost:55432/dphe") as conn:
    row = conn.execute(
        """
        SELECT content, encoding
        FROM deepphe.files
        WHERE filename = %s
        """,
        ("example.json",),
    ).fetchone()

content, encoding = row
if encoding == "zstd":
    content = zstd.ZstdDecompressor().decompress(content)
elif encoding == "lz4":
    import lz4.frame

    content = lz4.frame.decompress(content)

text = content.decode("utf-8")
```

## Load files

```bash
uv run python -m dphe_db_pipeline.loader.load_to_postgres \
  --input-dir input/deepphe \
  --database-url postgresql://dphe:dphe@localhost:55432/dphe
```

If `--database-url` is omitted, the loader uses `DATABASE_URL` and then the local
Docker Compose default.

## Inspect files

```bash
uv run python -m dphe_db_pipeline.loader.tools.query_postgres count
uv run python -m dphe_db_pipeline.loader.tools.query_postgres list --limit 20
uv run python -m dphe_db_pipeline.loader.tools.query_postgres get "example.json"
uv run python -m dphe_db_pipeline.loader.tools.query_postgres prefix "patient_"
```

## Table shape

`deepphe.files` has these columns:

| Column | Type | Notes |
|---|---|---|
| `filename` | `text` | Primary key. |
| `content` | `bytea` | Raw or compressed file bytes. |
| `encoding` | `text` | `raw`, `zstd`, or `lz4`. |
