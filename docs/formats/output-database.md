# Output database

The pipeline writes to PostgreSQL. By default local development uses:

```text
postgresql://dphe:dphe@localhost:55432/dphe
```

Override it with `DATABASE_URL` or the CLI `--database-url` option.

## Schemas

| Schema | Purpose |
|---|---|
| `deepphe` | Raw DeepPhe files, extracted grouped tables, patient summaries, and generated bitmap indexes. |
| `staging` | Source CSV/MySQL tables copied into PostgreSQL before lookup calculation. |
| `lookup` | Calculated patient and diagnosis lookup tables used by extraction. |
| `omop` | Official OHDSI OMOP CDM 5.5 tables built from the vendored PostgreSQL DDL. |

## Main tables

### `deepphe.files`

Stage 1 stores each source file as one row.

| Column | Type | Notes |
|---|---|---|
| `filename` | `text` | Primary key. |
| `content` | `bytea` | Raw or compressed bytes. |
| `encoding` | `text` | `raw`, `zstd`, or `lz4`. |

### `lookup.calculated_patient_data`

Stage 2 normalizes one row per patient for demographics:

- `person_id`
- `gender`
- `race`
- `ethnicity`

### `lookup.calculated_dx_data`

Stage 2 normalizes diagnosis rows:

- `person_id`
- `code`
- `vocab`
- `cancer`
- `date`
- `age_at_dx`

### Extracted group tables

Stage 3 writes bitmap-backed tables in the `deepphe` schema:

| Table | Key columns |
|---|---|
| `deepphe.concepts_by_group` | `dphegroup`, `classuri`, `negated` |
| `deepphe.attributes_by_group` | `attribute_name`, `level`, `classuri`, `value`, `negated`, `uncertain`, `historic` |
| `deepphe.cancers_by_group` | `classuri`, `negated`, `uncertain`, `historic` |
| `deepphe.tumors_by_group` | `classuri`, `negated`, `uncertain`, `historic` |
| `deepphe.lookup_gender_by_group` | `gender` |
| `deepphe.lookup_race_by_group` | `race` |
| `deepphe.lookup_ethnicity_by_group` | `ethnicity` |
| `deepphe.lookup_age_at_dx_by_group` | `age_at_dx` |
| `deepphe.lookup_cancers_by_group` | `cancer` |

`attributes_by_group.level`: `cancer` when DeepPhe gives the value to a cancer, `tumor` when it gives it to
one of the cancer's tumors. A value given to both has a row for each, and a patient can be in both rows, so
adding up `num_patients` over levels counts that patient twice. Databases built before this column was added
do not say which one a value came from; reload them from DeepPhe's output to get it.

`attributes_by_group.value`: DeepPhe's `value` for the attribute value, verbatim; `''` when DeepPhe gives none.

Each grouped table stores `num_patients` plus a `patient_bitmap bytea` value.
`deepphe.patient_id_mapping` maps bitmap sequential IDs back to original patient IDs.

These `deepphe.lookup_*_by_group` tables are DeepPhe-derived bitmap summaries for fast filtering.
They are not OMOP CDM tables.

### `omop` CDM tables

Stage 4 rebuilds the `omop` schema from the official OHDSI CommonDataModel PostgreSQL DDL:

- `inst/ddl/5.5/postgresql/OMOPCDM_postgresql_5.5_ddl.sql`
- `inst/ddl/5.5/postgresql/OMOPCDM_postgresql_5.5_primary_keys.sql`
- `inst/ddl/5.5/postgresql/OMOPCDM_postgresql_5.5_constraints.sql`
- `inst/ddl/5.5/postgresql/OMOPCDM_postgresql_5.5_indices.sql`

The vendored files keep OHDSI's `@cdmDatabaseSchema` placeholder and are rendered into the
configured `omop` schema at build time.

### `deepphe.patient_summaries`

Patient summaries are imported as zstd-compressed JSON lines:

| Column | Type |
|---|---|
| `patient_id` | `text` |
| `summary_json` | `bytea` |
| `created_at` | `timestamptz` |

## Inspecting output

Use `psql` or the project helper:

```bash
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM deepphe.files;"
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM deepphe.patient_summaries;"
uv run python -m dphe_db_pipeline.loader.tools.query_postgres count
```

The pipeline no longer resets the application schemas by default. Pass `--reset` for a full
rebuild that drops and recreates them before Stage 1.
