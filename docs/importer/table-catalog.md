# Importer table catalog

Stage 2 writes to PostgreSQL. Tables are split by schema:

| Schema | Role |
|---|---|
| `staging` | Raw source tables copied from CSV or MySQL. |
| `lookup` | Calculated lookup tables consumed by Stage 3. |
| `omop` | Official OHDSI OMOP CDM 5.5 tables built by Stage 4. |

JSON mode writes directly to `lookup` and may not create any `staging` source tables.

## `staging` source tables

CSV filenames and MySQL table names are normalized to lowercase PostgreSQL identifiers.
Importer configuration controls which source tables and columns are used. Extra source
tables can exist in `staging`; they are ignored unless referenced by configuration.

## `lookup` calculated tables

| Table | Purpose |
|---|---|
| `lookup.icd_codes` | Curated ICD prefix mapping used to group diagnosis codes. |
| `lookup.calculated_patient_data` | Patient demographics used for gender/race/ethnicity facets. |
| `lookup.calculated_dx_data` | Diagnosis data used for cancer and age-at-diagnosis facets. |
| `lookup.calculated_pt_icd_codes` | Intermediate patient/ICD rows for CSV/MySQL mode, when configured. |

## Verification queries

```bash
psql "$DATABASE_URL" -c "\\dt staging.*"
psql "$DATABASE_URL" -c "\\dt lookup.*"
psql "$DATABASE_URL" -c "\\dt omop.*"
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM lookup.calculated_patient_data;"
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM lookup.calculated_dx_data;"
```

See [OMOP input format](../formats/omop-input.md) for the logical field expectations.
