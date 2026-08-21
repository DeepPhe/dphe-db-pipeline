# TODO

Known follow-ups after the PostgreSQL migration.

## Add a full CSV transform fixture

`src/dphe_db_pipeline/omop_importer/run.py`

The CSV ingestion step has tests, and the bundled JSON-mode end-to-end path is covered.
The full CSV transform path still deserves a minimal fixture covering source CSV tables,
lookup tables, type changes, translation, ICD grouping, and calculated lookup outputs.

## Remove `process.log` side effect from CSV import

`src/dphe_db_pipeline/omop_importer/db/utils/csv_ops.py`

CSV import still appends to `process.log` in the current working directory and prints
progress directly. Route this through logging, or make the log path configurable.
