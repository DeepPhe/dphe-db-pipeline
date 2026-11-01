# dphe-db-pipeline

[![tests](https://github.com/DeepPhe/dphe-db-pipeline/actions/workflows/tests.yml/badge.svg)](https://github.com/DeepPhe/dphe-db-pipeline/actions/workflows/tests.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://www.mypy-lang.org/static/mypy_badge.svg)](https://mypy-lang.org/)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

DeepPhe pipeline for loading raw NLP output into PostgreSQL, building calculated lookup
tables, extracting cancer concepts and patient summaries, and optionally materializing the
official OHDSI OMOP CDM 5.5 schema.

## Getting started

Requires Python >=3.12, [uv](https://github.com/astral-sh/uv), and PostgreSQL.
For local development the repository includes a Docker Compose service:

```bash
uv sync
docker compose up -d postgres
uv run dphe-pipeline load --db postgresql://dphe:dphe@localhost:55432/dphe_example --example
```

The compose service uses Postgres 18 with a new volume, `dphe-db-pipeline_dphe-postgres18-data`. The old Postgres 17 volume (`dphe-db-pipeline_dphe-postgres-data`) is left in place and is never reused; the owner can remove it.

## Load DeepPhe output

`load` puts one or more DeepPhe runs into a database of its own (never the OMOP database). The
database is created if it is missing; an existing empty one is accepted; one that already has a
`deepphe` schema or looks like OMOP is refused. The order of `--runs` is the precedence: a later run
wins for a file found in more than one.

`--resume` continues an interrupted load of the same inputs; it must be given the same `--omop` URL, with the host spelled the same way (`localhost` and `127.0.0.1` count as different).

```bash
# DeepPhe output only
dphe-pipeline load --db postgresql://user:pw@host/dphe_viz --runs /data/run-1 /data/run-2

# plus demographics and cancer types from an OMOP database (opened read-only)
dphe-pipeline load --db postgresql://user:pw@host/dphe_viz --omop postgresql://user:pw@host/OMOP \
    --cancer-types Breast,Ovarian,Melanoma --runs /data/run-*

dphe-pipeline verify --db postgresql://user:pw@host/dphe_viz          # re-run the checks
dphe-pipeline phenotypes --omop postgresql://user:pw@host/OMOP --schema deepphe_bom_v2 \
    --runs /data/run-*                                                # summary tables, new schema
dphe-pipeline compare --a URL_A --b URL_B                             # counts and digests only
```

Stage 3 writes work files to `--work-dir` (default `./dphe-work/<db name>`). In Docker, mount a host
directory at `/work`, or the load refuses to start:

```bash
docker build -t dphe-pipeline:dev .
docker run --rm --network host -v $PWD/work:/work dphe-pipeline:dev \
    load --db postgresql://dphe:dphe@localhost:55432/dphe_docker --example
```

Output holds counts only: no patient IDs, file names or note text. See
[docs/plan-streamlined-loader.md](docs/plan-streamlined-loader.md) for the design.

## Pipeline stages

| Stage | Purpose | Default output |
|---|---|---|
| Stage 1 — Loader | Load raw DeepPhe JSON files, zip files, or zip directories into PostgreSQL. | `deepphe.files` |
| Stage 2 — Source importer | Import demographics/diagnosis data from JSON, CSV, or MySQL into calculated lookup tables. | `staging` and `lookup` schemas |
| Stage 3 — Extractor | Build grouped concept CSVs and patient summaries from PostgreSQL. | `output/extraction/data/` and `deepphe` tables |
| Stage 4 — OMOP CDM builder | Build the official OHDSI OMOP CDM 5.5 tables from the vendored PostgreSQL DDL. | `omop` schema |

"Extractor" here means DeepPhe concept/phenotype extraction (the final analytics step),
not ETL-style extract-from-source — so it runs after the raw files and calculated lookup
tables are loaded. Stage 4 then materializes the official OHDSI CDM in the `omop` schema.

## Demographics/diagnosis source modes

Stage 2 reads demographics/diagnosis data from one of three sources, selected with
`--source-type`:

- `json` — patient demographics JSON (used by the bundled example).
- `csv` — source tables from a CSV directory.
- `mysql` — read-only source tables copied from MySQL into PostgreSQL.

`csv` can be configured with `--source-dir` or `SOURCE_DIR`; PostgreSQL is configured with
`DATABASE_URL` (default: `postgresql://dphe:dphe@localhost:55432/dphe`); `mysql` is configured through
`.env`/environment variables as a read-only source. See [docs/importer/](docs/importer/) for the importer
architecture and configuration reference.

## Project layout

```text
src/dphe_db_pipeline/
├── pipeline.py        # Main CLI orchestration
├── loader/            # Stage 1
├── omop_importer/     # Stage 2
├── extractor/         # Stage 3
├── analysis/          # Analysis/reporting helpers
└── resources/example/ # Bundled reproducible example data
```

Each stage keeps ad-hoc helper scripts under its own `tools/` subpackage. Tests live in
`tests/`. Extracted files live under `output/` in the current working directory and are gitignored.

## Development

```bash
uv run pytest
uv run ruff check src/dphe_db_pipeline tests
uv run mypy src/dphe_db_pipeline
```

## Documentation site

The Docusaurus documentation site lives in `docs-site/` and publishes the top-level
`docs/` content to GitHub Pages at
<https://deepphe.github.io/dphe-db-pipeline/>.

```bash
npm run docs:install
npm run docs:start
npm run docs:build
```

## Standalone binaries

Unsigned one-file executables can be built with PyInstaller. See
[docs/distribution.md](docs/distribution.md) for supported artifacts, local build commands,
and CI behavior. Python does not need to be installed on the destination system.

## Security

Databases and extracted outputs may contain protected health information (PHI). They are
gitignored and must not be committed.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) for the full text.
