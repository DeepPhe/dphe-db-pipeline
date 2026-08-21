"""Fixed OMOP standard concept IDs used by the DeepPhe -> CDM ETL.

Every ``*_concept_id`` column in the CDM is a foreign key into ``concept``, so all of the IDs
below must be present in the loaded Standardized Vocabulary. They are all standard OMOP concepts
that ship in a normal Athena download; a targeted subset export must include them (see
``cdm/vocabulary.py`` and the plan's recommended vocabulary selection).

Source strings that are not recognised map to :data:`NO_MATCHING_CONCEPT` (0), which is itself a
row in ``concept`` ("No matching concept"), so the resulting rows still satisfy foreign keys while
preserving the raw value in the corresponding ``*_source_value`` column.

NOTE: the demographic and provenance IDs are the conventional OMOP values; treat this module as the
single place to correct a concept ID if a chosen vocabulary release differs.
"""

from __future__ import annotations

# Unmapped sentinel -- "No matching concept".
NO_MATCHING_CONCEPT = 0

# --- Gender (source value -> gender_concept_id) -------------------------------------------------
MALE = 8507
FEMALE = 8532
GENDER_BY_SOURCE: dict[str, int] = {
    "m": MALE,
    "male": MALE,
    "f": FEMALE,
    "female": FEMALE,
}

# --- Race (source value -> race_concept_id) -----------------------------------------------------
WHITE = 8527
BLACK_OR_AFRICAN_AMERICAN = 8516
ASIAN = 8515
AMERICAN_INDIAN_OR_ALASKA_NATIVE = 8657
NATIVE_HAWAIIAN_OR_OTHER_PACIFIC_ISLANDER = 8557
RACE_BY_SOURCE: dict[str, int] = {
    "white": WHITE,
    "black": BLACK_OR_AFRICAN_AMERICAN,
    "black or african american": BLACK_OR_AFRICAN_AMERICAN,
    "african american": BLACK_OR_AFRICAN_AMERICAN,
    "asian": ASIAN,
    "american indian or alaska native": AMERICAN_INDIAN_OR_ALASKA_NATIVE,
    "native hawaiian or other pacific islander": NATIVE_HAWAIIAN_OR_OTHER_PACIFIC_ISLANDER,
}

# --- Ethnicity (source value -> ethnicity_concept_id) -------------------------------------------
HISPANIC_OR_LATINO = 38003563
NOT_HISPANIC_OR_LATINO = 38003564
ETHNICITY_BY_SOURCE: dict[str, int] = {
    "hispanic": HISPANIC_OR_LATINO,
    "hispanic or latino": HISPANIC_OR_LATINO,
    "not hispanic": NOT_HISPANIC_OR_LATINO,
    "not hispanic or latino": NOT_HISPANIC_OR_LATINO,
    "non-hispanic": NOT_HISPANIC_OR_LATINO,
}

# --- Type concepts (provenance of a record) -----------------------------------------------------
# "EHR" -- the DeepPhe records are derived from electronic clinical documents.
EHR = 32817
OBSERVATION_PERIOD_TYPE = EHR
NOTE_TYPE = EHR
CONDITION_TYPE = EHR
MEASUREMENT_TYPE = EHR
OBSERVATION_TYPE = EHR

# --- NOTE table provenance ----------------------------------------------------------------------
# UTF-8 encoding and English language for clinical note text.
UTF8_ENCODING = 32678
ENGLISH_LANGUAGE = 4180186


def _normalize(value: str | None) -> str:
    return (value or "").strip().lower()


def gender_concept_id(source: str | None) -> int:
    """Map a source gender string (e.g. 'female') to a gender concept id, or 0."""
    return GENDER_BY_SOURCE.get(_normalize(source), NO_MATCHING_CONCEPT)


def race_concept_id(source: str | None) -> int:
    """Map a source race string (e.g. 'white') to a race concept id, or 0."""
    return RACE_BY_SOURCE.get(_normalize(source), NO_MATCHING_CONCEPT)


def ethnicity_concept_id(source: str | None) -> int:
    """Map a source ethnicity string to an ethnicity concept id, or 0."""
    return ETHNICITY_BY_SOURCE.get(_normalize(source), NO_MATCHING_CONCEPT)


def required_concept_ids() -> set[int]:
    """Return every fixed concept id the ETL may emit (for vocabulary/consistency checks and test fixtures)."""
    ids = {
        NO_MATCHING_CONCEPT,
        EHR,
        UTF8_ENCODING,
        ENGLISH_LANGUAGE,
    }
    ids.update(GENDER_BY_SOURCE.values())
    ids.update(RACE_BY_SOURCE.values())
    ids.update(ETHNICITY_BY_SOURCE.values())
    return ids
