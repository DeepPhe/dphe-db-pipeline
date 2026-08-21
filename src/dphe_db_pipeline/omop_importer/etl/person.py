"""Map DeepPhe demographics staging (``lookup.calculated_patient_data``) to ``omop.person``.

OHDSI requires ``person.year_of_birth`` (NOT NULL). We take year/month/day from the staged
``date_of_birth`` (DOB-first). When a patient has no birth date we follow the OHDSI convention and
drop the person rather than fabricate a birth year, counting and logging the drops.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from psycopg import Connection

from dphe_db_pipeline.omop_importer.cdm import concepts
from dphe_db_pipeline.omop_importer.etl import ids
from dphe_db_pipeline.postgres import LOOKUP_SCHEMA, OMOP_SCHEMA, table_ref

logger = logging.getLogger(__name__)


@dataclass
class PersonResult:
    inserted: int
    dropped_no_birth_year: int


def build_person(
    conn: Connection,
    allocator: ids.IdAllocator,
    *,
    schema: str = OMOP_SCHEMA,
    staging_schema: str = LOOKUP_SCHEMA,
) -> PersonResult:
    """Populate ``omop.person`` from the demographics staging table.

    ``allocator`` assigns each source patient a stable integer ``person_id``.
    """
    person_table = table_ref("person", schema)
    staging = table_ref("calculated_patient_data", staging_schema)

    rows = conn.execute(
        f"SELECT person_id, gender, race, ethnicity, date_of_birth FROM {staging} "
        f"WHERE person_id IS NOT NULL"
    ).fetchall()

    inserted = 0
    dropped = 0
    for source_person_id, gender, race, ethnicity, dob in rows:
        if dob is None:
            dropped += 1
            logger.warning(
                "Dropping person %s: no date_of_birth (OHDSI requires year_of_birth)",
                source_person_id,
            )
            continue

        person_id = allocator.allocate(ids.PERSON, str(source_person_id))
        conn.execute(
            f"""
            INSERT INTO {person_table} (
                person_id, gender_concept_id, year_of_birth, month_of_birth, day_of_birth,
                birth_datetime, race_concept_id, ethnicity_concept_id,
                person_source_value, gender_source_value, race_source_value, ethnicity_source_value
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                person_id,
                concepts.gender_concept_id(gender),
                dob.year,
                dob.month,
                dob.day,
                dob,
                concepts.race_concept_id(race),
                concepts.ethnicity_concept_id(ethnicity),
                str(source_person_id),
                gender,
                race,
                ethnicity,
            ),
        )
        inserted += 1

    if not conn.autocommit:
        conn.commit()
    logger.info("person: inserted=%d, dropped(no birth year)=%d", inserted, dropped)
    return PersonResult(inserted=inserted, dropped_no_birth_year=dropped)
