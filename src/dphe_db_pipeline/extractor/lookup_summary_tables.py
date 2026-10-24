"""DeepPhe-derived lookup summary bitmap table names.

These tables live in the ``deepphe`` schema and are generated from
``lookup.calculated_patient_data`` / ``lookup.calculated_dx_data`` for fast API filtering and
summary generation. They are intentionally separate from the official OHDSI CDM tables in the
``omop`` schema.
"""

LOOKUP_SUMMARY_TABLES = {
    "age_at_dx": ("lookup_age_at_dx_by_group", "age_at_dx"),
    "gender": ("lookup_gender_by_group", "gender"),
    "race": ("lookup_race_by_group", "race"),
    "ethnicity": ("lookup_ethnicity_by_group", "ethnicity"),
    "cancer": ("lookup_cancers_by_group", "cancer"),
}

LOOKUP_SUMMARY_TABLE_NAMES = tuple(table for table, _ in LOOKUP_SUMMARY_TABLES.values())
