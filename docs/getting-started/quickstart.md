---
title: Quickstart
---

Install the project, run the full DeepPhe pipeline on the bundled example data, then
point it at your own data with a few common parameters.

## Requirements

- Python >=3.12
- [uv](https://github.com/astral-sh/uv)
- PostgreSQL. For local development, use the included Docker Compose service.

## Install

```bash
uv sync
docker compose up -d postgres
```

`uv sync` installs the runtime dependencies plus the development tools (`pytest`, `mypy`,
`ruff`), which live in the default dependency group. Add the MySQL source driver only if
you need `--source-type mysql`:

```bash
uv sync --extra mysql
```

## Run the default pipeline

```bash
uv run dphe-pipeline
```

With no arguments the pipeline runs Stages 1-3 against the bundled example data:

- DeepPhe NLP output: `src/dphe_db_pipeline/resources/example/dphe_output`
- Demographics JSON: `src/dphe_db_pipeline/resources/example/omop_data/patient_demographics.json`
- OMOP importer config: `src/dphe_db_pipeline/omop_importer/omop-config.js`

The default database URL is `postgresql://dphe:dphe@localhost:55432/dphe`.
Override it with `DATABASE_URL` or `--database-url`.

Outputs are written to PostgreSQL plus the `output/` directory:

- Stage 1 DeepPhe file store: `deepphe.files`
- Stage 2 source/calculated tables: `staging` and `lookup` schemas
- Stage 3 extraction, including CSVs and `patient_summaries.jsonl`: `output/extraction/data/`
- Stage 3 grouped bitmap and summary tables: `deepphe` schema
- Stage 4 official OHDSI OMOP CDM tables: `omop` schema when `--build-cdm` or `--vocab-dir` is used

A successful run ends with `PIPELINE COMPLETE`. The `output/` tree is gitignored and can
be deleted and regenerated at any time.

## Common parameters for your own data

The default run takes no arguments because it uses the bundled example. When you point the
pipeline at real data, these are the parameters you will typically reach for. Run
`uv run dphe-pipeline --help` for the complete list.

Before pointing the pipeline at your own data, check that it matches the expected shapes:
[DeepPhe input format](../formats/deepphe-input.md) for Stage 1 and
[OMOP input format](../formats/omop-input.md) for Stage 2. The
[Output database](../formats/output-database.md) page documents what you get back.

### Choose the Stage 1 input

By default Stage 1 reads the bundled example directory. Override it with exactly one of:

| Parameter | Use for |
|---|---|
| `--input-dir DIR` | A directory of DeepPhe NLP output files. |
| `--input-zip FILE` | A single `.zip` archive of DeepPhe output. |
| `--input-zipdir DIR` | A directory tree of many `.zip` archives, loaded in parallel. |

```bash
uv run dphe-pipeline --input-dir /path/to/deepphe/output
```

:::tip
Selecting a non-default input also turns off the automatic bundled demographics, so you
must supply your own Stage 2 source with `--demographics` for JSON or `.env` for CSV/MySQL,
or pass `--skip-importer` if the OMOP/lookup PostgreSQL tables already exist.
:::

### Choose the Stage 2 source

| Parameter | Use for |
|---|---|
| `--source-type {json,csv,mysql}` | Which demographics/diagnosis source the importer reads from. |
| `--demographics PATH` | Path to a demographics JSON file. Implies `--source-type json`. |
| `--omop-config PATH` | OMOP importer config (`.js` or `.json`). Defaults to the bundled `omop-config.js`. |

```bash
uv run dphe-pipeline \
  --input-dir /path/to/deepphe/output \
  --demographics /path/to/patient_demographics.json
```

`csv` and `mysql` sources are configured with `.env` or environment variables rather than
CLI flags. Copy the repository root
[`.env.example.importer`](https://github.com/DeepPhe/dphe-db-pipeline/blob/main/.env.example.importer)
to `.env` as a starting template, and see [Source modes](../importer/source-modes.md) for
details.

### Choose the database and output directory

| Parameter | Default |
|---|---|
| `--database-url URL` | `DATABASE_URL` or `postgresql://dphe:dphe@localhost:55432/dphe`. |
| `--output-dir DIR` | `output/extraction/data/` for Stage 3 CSVs and summaries. |

### Run only some stages

| Parameter | Effect |
|---|---|
| `--skip-loader` | Skip Stage 1. `deepphe.files` must already exist. |
| `--skip-importer` | Skip Stage 2. `omop`/`lookup` tables must already exist. |
| `--skip-extractor` | Skip Stage 3. |
| `--reset` | Before Stage 1, `DROP SCHEMA ... CASCADE` on the application schemas and recreate them. Off by default; refused if the database has a `cdm` schema. |
| `--only-loader` | Run Stage 1, then stop. |
| `--only-importer` | Run Stages 1 and 2, then stop. |
| `--skip-clean` | Keep existing Stage 3 CSVs instead of deleting them first. |

```bash
# Re-run just the extractor against databases that already exist.
uv run dphe-pipeline --skip-loader --skip-importer
```

### Tolerate Stage 1 load errors

By default Stage 1 is strict: any file that fails to load aborts the run, so you never
build a database from a silently incomplete input set. When you knowingly have some bad or
unreadable files in a large batch and want the run to proceed anyway, raise the allowed
error fraction.

| Parameter | Default | Effect |
|---|---|---|
| `--max-load-error-fraction FRACTION` | `0.0` | Maximum fraction of Stage 1 files that may fail before the stage fails. `0` means fail on any error; `0.10` tolerates up to 10% failures; `1` ignores errors as long as at least one file loads. |

```bash
# Strict default: one unreadable file aborts the run.
uv run dphe-pipeline --input-zipdir /path/to/zips

# Lenient: tolerate up to 10% of input files failing to load.
uv run dphe-pipeline --input-zipdir /path/to/zips --max-load-error-fraction 0.10
```
