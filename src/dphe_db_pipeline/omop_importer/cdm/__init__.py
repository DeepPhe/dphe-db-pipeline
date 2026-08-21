"""OMOP CDM 5.4 support: vendored DDL, schema application, and vocabulary loading.

The `omop` schema's base structure is the OHDSI Common Data Model 5.4, vendored verbatim
under `ddl/5.4/postgresql/`. See `schema.py` for rendering/applying the DDL and `vocabulary.py`
for loading the Standardized Vocabularies (which must be present before foreign-key constraints
are applied).
"""

from dphe_db_pipeline.omop_importer.cdm.schema import (
    CDM_COMMIT,
    CDM_RELEASE,
    CDM_VERSION,
    apply_constraints,
    apply_ddl,
    apply_indices,
    apply_primary_keys,
    cdm_table_names,
    render_ddl,
    reset_omop,
)
from dphe_db_pipeline.omop_importer.cdm.vocabulary import (
    VOCAB_FILE_TABLES,
    load_vocabulary,
)

__all__ = [
    "CDM_COMMIT",
    "CDM_RELEASE",
    "CDM_VERSION",
    "VOCAB_FILE_TABLES",
    "apply_constraints",
    "apply_ddl",
    "apply_indices",
    "apply_primary_keys",
    "cdm_table_names",
    "load_vocabulary",
    "render_ddl",
    "reset_omop",
]
