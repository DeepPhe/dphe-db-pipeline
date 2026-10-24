# Importer troubleshooting

## Cannot connect to PostgreSQL

Start the local database:

```bash
docker compose up -d postgres
docker compose ps postgres
```

Then confirm the URL:

```bash
export DATABASE_URL=postgresql://dphe:dphe@localhost:55432/dphe
psql "$DATABASE_URL" -c "SELECT 1;"
```

## Source mode is rejected

`SOURCE_TYPE` must be one of `json`, `csv`, or `mysql`. The importer no longer accepts
legacy destination database path settings; use `DATABASE_URL`.

## CSV import creates tables but calculated output is empty

Check that `SOURCE_DIR` points to the expected CSV directory and that the table/column names
match the importer configuration:

```bash
psql "$DATABASE_URL" -c "\\dt omop.*"
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM lookup.calculated_patient_data;"
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM lookup.calculated_dx_data;"
```

CSV filenames are staged only long enough to produce `lookup.calculated_*` tables. The `omop`
schema is reserved for the official OHDSI CDM tables.

## MySQL import connects but no useful tables appear

The MySQL connection is read-only and used only as a source. Make sure the selected
`MYSQL_DATABASE` contains the expected source tables and that the configured user can run
`SELECT` against them.

## JSON import is empty

Confirm `JSON_SOURCE_PATH` points to a file or directory containing patient JSON matching
the schema in `src/dphe_db_pipeline/omop_importer/schemas/`.

## Stage 3 lacks lookup summary facets

Stage 3 reads from:

- `lookup.calculated_patient_data`
- `lookup.calculated_dx_data`

If the `deepphe.lookup_*_by_group` tables are missing or empty, verify those lookup tables first.
