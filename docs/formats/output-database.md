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
| `omop` | Source OMOP-style CSV/MySQL tables copied into PostgreSQL. JSON-only runs may not populate this schema. |
| `lookup` | Calculated patient and diagnosis lookup tables used by extraction. |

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
| `deepphe.attributes_by_group` | `attribute_name`, `classuri`, `negated`, `uncertain`, `historic` |
| `deepphe.cancers_by_group` | `classuri`, `negated`, `uncertain`, `historic` |
| `deepphe.tumors_by_group` | `classuri`, `negated`, `uncertain`, `historic` |
| `deepphe.omop_gender` | `gender` |
| `deepphe.omop_race` | `race` |
| `deepphe.omop_ethnicity` | `ethnicity` |
| `deepphe.omop_age_at_dx` | `age_at_dx` |
| `deepphe.omop_cancers` | `cancer` |

Each grouped table stores `num_patients` plus a `patient_bitmap bytea` value.
`deepphe.patient_id_mapping` maps bitmap sequential IDs back to original patient IDs.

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

The full pipeline rebuild resets the application schemas before loading unless you
explicitly skip the loader stage.
