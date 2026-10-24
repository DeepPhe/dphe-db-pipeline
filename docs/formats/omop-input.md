# OMOP input format

Stage 2 imports patient demographics and diagnosis data into PostgreSQL. It supports
three source modes:

| Source mode | Required input | Destination |
|---|---|---|
| JSON | `JSON_SOURCE_PATH` or pipeline demographics JSON | `lookup.calculated_patient_data`, `lookup.calculated_dx_data` |
| CSV | Directory of source CSV tables | `staging` schema, then calculated `lookup` tables |
| MySQL | Read-only MySQL connection details | `staging` schema, then calculated `lookup` tables |

All modes write to the PostgreSQL database selected by `DATABASE_URL` or
`--database-url`.

## Calculated patient data

The extractor expects `lookup.calculated_patient_data` with these logical fields:

| Field | Meaning |
|---|---|
| `person_id` | Patient identifier that matches DeepPhe file naming. |
| `gender` | Gender value used for downstream facets. |
| `race` | Race value used for downstream facets. |
| `ethnicity` | Ethnicity value used for downstream facets. |

## Calculated diagnosis data

The extractor expects `lookup.calculated_dx_data` with these logical fields:

| Field | Meaning |
|---|---|
| `person_id` | Patient identifier. |
| `code` | Diagnosis code. |
| `vocab` | Coding vocabulary. |
| `cancer` | Cancer grouping value after ICD lookup/translation. |
| `date` | Diagnosis date, when available. |
| `age_at_dx` | Age at diagnosis, when available. |

## JSON mode

JSON mode is the simplest path when the project already has demographics and diagnosis
records in JSON form. Configure:

```env
SOURCE_TYPE=json
DATABASE_URL=postgresql://dphe:dphe@localhost:55432/dphe
JSON_SOURCE_PATH=input/omop/demographics.json
```

The importer reads the JSON and upserts directly into the `lookup` schema.

## CSV mode

CSV mode copies source tables into the `staging` schema using lowercase PostgreSQL
identifiers. The configured importer rules then build the calculated `lookup` tables.

```env
SOURCE_TYPE=csv
DATABASE_URL=postgresql://dphe:dphe@localhost:55432/dphe
SOURCE_DIR=input/omop/csv
```

## MySQL mode

MySQL remains a read-only source. The importer selects rows from MySQL and recreates the
needed source tables in PostgreSQL `staging` before running the same transform steps used for CSV.

```env
SOURCE_TYPE=mysql
DATABASE_URL=postgresql://dphe:dphe@localhost:55432/dphe
MYSQL_HOST=...
MYSQL_PORT=3306
MYSQL_DATABASE=...
MYSQL_USER=...
MYSQL_PASSWORD=...
```

## Verification

```bash
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM lookup.calculated_patient_data;"
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM lookup.calculated_dx_data;"
```

If either table is empty, check the selected `SOURCE_TYPE`, source paths, and importer
configuration.
