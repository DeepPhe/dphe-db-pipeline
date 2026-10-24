# Vendored OHDSI OMOP CDM 5.5 DDL (PostgreSQL)

These four SQL files are vendored **verbatim** from the OHDSI CommonDataModel project and
are the authoritative base structure for the `omop` schema.

| Property | Value |
|---|---|
| Upstream | https://github.com/OHDSI/CommonDataModel |
| Path | `inst/ddl/5.5/postgresql/` |
| CDM version | 5.5 |
| Release | v5.5.0 |
| Pinned commit | `ba3dc1b651cc243279052bca3d051485c3ec1136` |
| License | Apache-2.0 (see `NOTICE`) |

## Files
- `OMOPCDM_postgresql_5.5_ddl.sql` — the 42 CDM tables (`CREATE TABLE`).
- `OMOPCDM_postgresql_5.5_primary_keys.sql` — primary keys.
- `OMOPCDM_postgresql_5.5_constraints.sql` — foreign-key constraints (every `*_concept_id`
  references `concept`, so the Standardized Vocabulary must be loaded before these are applied).
- `OMOPCDM_postgresql_5.5_indices.sql` — indexes, including `CLUSTER` statements (apply **after**
  the bulk load, not on empty tables).

## Do not edit
The files keep the upstream `@cdmDatabaseSchema` placeholder intact. The application substitutes the
target schema at apply time via `cdm.schema.render_ddl` — do not hand-edit the schema name here.

## Re-vendoring
To move to a newer upstream revision, replace the four files from the same upstream path at the new
commit and update the **Pinned commit** / **Release** rows above. No application code change is
required as long as the `@cdmDatabaseSchema` placeholder and file names are unchanged.
