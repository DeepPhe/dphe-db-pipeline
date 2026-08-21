"""Map DeepPhe cancer/tumor attributes (``deepphe.files`` ``*_Cancers.json``) to CDM.

Each attribute value becomes one CDM fact:

* biomarker / staging / grade attributes (ER/PR/HER2 status, Stage, T/N/M Stage, Grade) -> a
  ``measurement`` row (assessment with a result);
* every other attribute (Location, Laterality, Topography, Quadrant, Genes, Treatments, ...) -> an
  ``observation`` row (a qualitative fact).

Concept resolution goes through :class:`crosswalk.ConceptResolver`; the attribute's ``classUri``
gives ``value_as_concept_id`` (and the observation concept), the attribute name is kept in the
``*_source_value`` column, and unmapped codes fall back to ``0``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from psycopg import Connection

from dphe_db_pipeline.extractor.stored_content import decode_stored_content
from dphe_db_pipeline.omop_importer.cdm import concepts
from dphe_db_pipeline.omop_importer.etl import ids
from dphe_db_pipeline.omop_importer.etl.crosswalk import ConceptResolver
from dphe_db_pipeline.postgres import DEEPPHE_SCHEMA, OMOP_SCHEMA, table_ref

logger = logging.getLogger(__name__)

# Attribute names (lowercased) that represent an assessment with a result -> measurement.
_MEASUREMENT_ATTRIBUTES = {
    "estrogen receptor status",
    "progesterone receptor status",
    "her2/neu status",
    "stage",
    "t stage",
    "n stage",
    "m stage",
    "grade",
}

_SOURCE_VALUE_MAX = 50   # *_source_value / value_source_value are varchar(50)
_VALUE_STRING_MAX = 60   # observation.value_as_string is varchar(60)


@dataclass
class AttributesResult:
    measurements: int
    observations: int
    skipped_no_person: int
    skipped_no_date: int


def _to_number(value: object) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _patient_key(filename: str) -> str:
    return filename.rsplit("/", 1)[-1].replace("_Cancers.json", "")


def build_attributes(
    conn: Connection,
    allocator: ids.IdAllocator,
    resolver: ConceptResolver,
    *,
    schema: str = OMOP_SCHEMA,
    deepphe_schema: str = DEEPPHE_SCHEMA,
) -> AttributesResult:
    """Populate ``omop.measurement`` and ``omop.observation`` from cancer/tumor attributes."""
    measurement_table = table_ref("measurement", schema)
    observation_table = table_ref("observation", schema)
    note_table = table_ref("note", schema)
    files_table = table_ref("files", deepphe_schema)

    earliest_note = dict(
        conn.execute(
            f"SELECT person_id, MIN(note_date) FROM {note_table} GROUP BY person_id"
        ).fetchall()
    )

    rows = conn.execute(
        f"SELECT filename, content, encoding FROM {files_table} WHERE filename LIKE %s",
        ("%_Cancers.json",),
    ).fetchall()

    measurements = observations = skipped_no_person = skipped_no_date = 0

    def _emit(name: str, value: dict, person_id: int, when) -> None:
        nonlocal measurements, observations
        source_key = str(value.get("id") or f"{name}:{value.get('value')}")
        value_text = value.get("value")
        concept_id = resolver.classuri(value.get("classUri"))
        source_value = name[:_SOURCE_VALUE_MAX]
        value_source = (str(value_text)[:_SOURCE_VALUE_MAX]) if value_text is not None else None

        if name.lower() in _MEASUREMENT_ATTRIBUTES:
            measurement_id = allocator.allocate(ids.MEASUREMENT, source_key)
            conn.execute(
                f"""
                INSERT INTO {measurement_table} (
                    measurement_id, person_id, measurement_concept_id, measurement_date,
                    measurement_type_concept_id, value_as_number, value_as_concept_id,
                    measurement_source_value, value_source_value
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    measurement_id, person_id, concepts.NO_MATCHING_CONCEPT, when,
                    concepts.MEASUREMENT_TYPE, _to_number(value_text), concept_id,
                    source_value, value_source,
                ),
            )
            measurements += 1
        else:
            observation_id = allocator.allocate(ids.OBSERVATION, source_key)
            conn.execute(
                f"""
                INSERT INTO {observation_table} (
                    observation_id, person_id, observation_concept_id, observation_date,
                    observation_type_concept_id, value_as_string, value_as_concept_id,
                    observation_source_value, value_source_value
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    observation_id, person_id, concept_id, when, concepts.OBSERVATION_TYPE,
                    (str(value_text)[:_VALUE_STRING_MAX] if value_text is not None else None),
                    concept_id, source_value, value_source,
                ),
            )
            observations += 1

    for filename, content, encoding in rows:
        person_id = allocator.get(ids.PERSON, _patient_key(filename))
        if person_id is None:
            skipped_no_person += 1
            continue
        when = earliest_note.get(person_id)
        if when is None:
            skipped_no_date += 1
            continue

        cancers = json.loads(decode_stored_content(content, encoding))
        for cancer in cancers:
            attribute_groups = list(cancer.get("attributes", []))
            for tumor in cancer.get("tumors", []):
                attribute_groups.extend(tumor.get("attributes", []))
            for attribute in attribute_groups:
                name = str(attribute.get("name") or "")
                for value in attribute.get("values", []):
                    _emit(name, value, person_id, when)

    if not conn.autocommit:
        conn.commit()
    logger.info(
        "attributes: measurements=%d, observations=%d, skipped(no person)=%d, skipped(no date)=%d",
        measurements, observations, skipped_no_person, skipped_no_date,
    )
    return AttributesResult(
        measurements=measurements,
        observations=observations,
        skipped_no_person=skipped_no_person,
        skipped_no_date=skipped_no_date,
    )
