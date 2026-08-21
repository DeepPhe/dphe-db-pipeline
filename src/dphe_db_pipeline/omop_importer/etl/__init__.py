"""DeepPhe -> OMOP CDM 5.4 ETL.

Maps DeepPhe demographics staging (``lookup.calculated_*``) and NLP output (``deepphe.files``)
onto canonical CDM tables in the ``omop`` schema. Integer primary keys are allocated
deterministically via :mod:`.ids` so re-runs are stable and cross-table references line up.
"""
