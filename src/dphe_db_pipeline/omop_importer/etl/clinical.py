"""Map DeepPhe clinical facts to CDM: ``observation_period`` and ``condition_occurrence``.

``observation_period`` is derived from the span of a person's notes (the most reliable dates we
have). ``condition_occurrence`` comes from the dx staging (``lookup.calculated_dx_data``); its
start date is approximated from the person's birth year plus ``age_at_dx`` when no explicit date is
available, falling back to the earliest note date. Condition concept resolution is deferred
(unmapped -> ``0``, raw value kept in ``condition_source_value``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

from psycopg import Connection

from dphe_db_pipeline.omop_importer.cdm import concepts
from dphe_db_pipeline.omop_importer.etl import ids
from dphe_db_pipeline.postgres import LOOKUP_SCHEMA, OMOP_SCHEMA, table_ref

logger = logging.getLogger(__name__)


@dataclass
class ObservationPeriodResult:
    inserted: int


@dataclass
class ConditionResult:
    inserted: int
    skipped_no_person: int
    skipped_no_date: int


def build_observation_period(
    conn: Connection,
    allocator: ids.IdAllocator,
    *,
    schema: str = OMOP_SCHEMA,
) -> ObservationPeriodResult:
    """One observation_period per person, spanning that person's note dates."""
    op_table = table_ref("observation_period", schema)
    note_table = table_ref("note", schema)

    spans = conn.execute(
        f"""
        SELECT person_id, MIN(note_date), MAX(note_date)
        FROM {note_table}
        WHERE note_date IS NOT NULL
        GROUP BY person_id
        """
    ).fetchall()

    inserted = 0
    for person_id, start, end in spans:
        op_id = allocator.allocate(ids.OBSERVATION_PERIOD, str(person_id))
        conn.execute(
            f"""
            INSERT INTO {op_table} (
                observation_period_id, person_id, observation_period_start_date,
                observation_period_end_date, period_type_concept_id
            ) VALUES (%s, %s, %s, %s, %s)
            """,
            (op_id, person_id, start, end, concepts.OBSERVATION_PERIOD_TYPE),
        )
        inserted += 1

    if not conn.autocommit:
        conn.commit()
    logger.info("observation_period: inserted=%d", inserted)
    return ObservationPeriodResult(inserted=inserted)


def build_conditions(
    conn: Connection,
    allocator: ids.IdAllocator,
    *,
    schema: str = OMOP_SCHEMA,
    staging_schema: str = LOOKUP_SCHEMA,
) -> ConditionResult:
    """One condition_occurrence per staged diagnosis (cancer)."""
    condition_table = table_ref("condition_occurrence", schema)
    dx_table = table_ref("calculated_dx_data", staging_schema)
    person_table = table_ref("person", schema)
    note_table = table_ref("note", schema)

    year_of_birth = {
        pid: yob
        for pid, yob in conn.execute(
            f"SELECT person_id, year_of_birth FROM {person_table}"
        ).fetchall()
    }
    earliest_note = {
        pid: start
        for pid, start in conn.execute(
            f"SELECT person_id, MIN(note_date) FROM {note_table} GROUP BY person_id"
        ).fetchall()
    }

    dx_rows = conn.execute(
        f"SELECT person_id, cancer, age_at_dx, date FROM {dx_table} WHERE person_id IS NOT NULL"
    ).fetchall()

    inserted = 0
    skipped_no_person = 0
    skipped_no_date = 0
    for source_person_id, cancer, age_at_dx, dx_date in dx_rows:
        person_id = allocator.get(ids.PERSON, str(source_person_id))
        if person_id is None:
            skipped_no_person += 1
            continue

        start = dx_date
        if start is None and age_at_dx is not None and year_of_birth.get(person_id) is not None:
            start = date(int(year_of_birth[person_id]) + int(age_at_dx), 1, 1)
        if start is None:
            start = earliest_note.get(person_id)
        if start is None:
            skipped_no_date += 1
            continue

        condition_id = allocator.allocate(
            ids.CONDITION_OCCURRENCE, f"{source_person_id}:{cancer}"
        )
        conn.execute(
            f"""
            INSERT INTO {condition_table} (
                condition_occurrence_id, person_id, condition_concept_id,
                condition_start_date, condition_type_concept_id, condition_source_value
            ) VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                condition_id,
                person_id,
                concepts.NO_MATCHING_CONCEPT,  # crosswalk follow-up
                start,
                concepts.CONDITION_TYPE,
                cancer,
            ),
        )
        inserted += 1

    if not conn.autocommit:
        conn.commit()
    logger.info(
        "condition_occurrence: inserted=%d, skipped(no person)=%d, skipped(no date)=%d",
        inserted,
        skipped_no_person,
        skipped_no_date,
    )
    return ConditionResult(
        inserted=inserted,
        skipped_no_person=skipped_no_person,
        skipped_no_date=skipped_no_date,
    )
