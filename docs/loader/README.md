# DeepPheOutputLoader

A Python toolkit to load files from directories or zip archives into PostgreSQL, where the key is the filename and the value is the (optionally compressed) file content.

For the DeepPhe NLP output this stage expects — file kinds, JSON shapes, and the naming rules
that later stages depend on — see [DeepPhe input format](../formats/deepphe-input.md).

## Installation

1. Install the project dependencies:

```bash
uv sync
```

## Usage

### Load Files into PostgreSQL

**Load all files from a directory recursively:**
```bash
docker compose up -d postgres
uv run python -m dphe_db_pipeline.loader.load_to_postgres /path/to/input/files
```

**Load from a zip file:**
```bash
uv run python -m dphe_db_pipeline.loader.load_to_postgres --zip archive.zip
```

**Load from a directory of zip files (recursive):**
```bash
uv run python -m dphe_db_pipeline.loader.load_to_postgres --zipdir /path/to/zips
```

### Options

- `input_dir`: Directory containing files to load (optional positional, default `.`; ignored if `--zip`/`--zipdir` is used)
- `--database-url`: PostgreSQL connection URL (defaults to `DATABASE_URL` or local Compose)
- `--zip`: Path to a single zip file to load
- `--zipdir`: Directory tree to scan for zip files; each zip's contents are added to the database
- `--no-recursive`: Do not recursively scan subdirectories (directory mode only)
- `--processes`: Number of parallel worker processes when using `--zipdir` (default: number of CPUs)
- `--compress`: Compression algorithm for content values — `zstd` (default), `lz4`, `none`/`raw`
- `--level`: Compression level for the chosen algorithm (default: `1`)
- `--min-compress-bytes`: Only compress values at least this many bytes (default: `512`)
- `--vacuum`: Run `VACUUM ANALYZE` after loading `deepphe.files`

### Examples

**Load files recursively (default):**
```bash
uv run python -m dphe_db_pipeline.loader.load_to_postgres ./data
```

**Load a single zip:**
```bash
uv run python -m dphe_db_pipeline.loader.load_to_postgres --zip archive.zip
```

**Load all zips under a directory tree:**
```bash
uv run python -m dphe_db_pipeline.loader.load_to_postgres --zipdir /path/to/zips
```

## How It Works

- The script scans the input directory (or zip archive) for files
- For each file:
  - **Key** (`filename`): Relative path from the input directory
  - **Value** (`content`): Complete file content, optionally compressed (zstd or lz4)
  - **Encoding**: Tracks whether content is `raw`, `zstd`, or `lz4`
- Files are stored in `deepphe.files`
- When loading from a zip directory, one worker process per CPU is used by default (override with `--processes`)
- Each zip worker opens its own PostgreSQL connection

## Database Schema

```sql
CREATE TABLE files (
    filename TEXT PRIMARY KEY,
    content  bytea NOT NULL,
    encoding TEXT NOT NULL DEFAULT 'raw'
)
```

Writing the same key twice overwrites the existing row with PostgreSQL `ON CONFLICT`.

Stage 3 later adds its own tables to the `deepphe` schema. See
[Output database](../formats/output-database.md) for the complete schema.

## Querying the Database

Use `psql` or any PostgreSQL client to verify and retrieve data.

### Count total files
```bash
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM deepphe.files;"
```

### List files
```bash
# First 10 (default)
psql "$DATABASE_URL" -c "SELECT filename FROM deepphe.files ORDER BY filename LIMIT 10;"

# First 50
psql "$DATABASE_URL" -c "SELECT filename FROM deepphe.files ORDER BY filename LIMIT 50;"
```

### Retrieve a specific file
```bash
# Display content preview
psql "$DATABASE_URL" -c "SELECT filename, encoding FROM deepphe.files WHERE filename = 'path/to/file.json';"

# Extract to disk
uv run python -m dphe_db_pipeline.loader.tools.query_postgres get "path/to/file.json" -o output.json
```

### Query by prefix
```bash
psql "$DATABASE_URL" -c "SELECT filename FROM deepphe.files WHERE filename LIKE 'PATIENT_ID_%';"
```

## Extract a Sample Database

To extract a sample of patients into a separate PostgreSQL database/schema, use a dedicated
test database and rerun the loader on the sampled input set.

```bash
createdb dphe_sample
DATABASE_URL=postgresql://dphe:dphe@localhost:5432/dphe_sample \
  uv run dphe-pipeline --input-dir /path/to/sample/deepphe/output
```

See [EXTRACT_100_PATIENTS.md](EXTRACT_100_PATIENTS.md) for full details.

## Output

The load script provides a summary showing:
- Total files found
- Successfully loaded files
- Number of errors
- Total bytes loaded
- Database URL
