"""Demographics and cancer-type ages from an OMOP database (plan section 4.5).

OMOP is opened read-only. Only labels and ages are written to the viz database: dates of birth
and diagnosis dates never leave the query.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import psycopg

from dphe_db_pipeline.cancer_types import BUILTIN_CANCER_TYPES, CancerType
from dphe_db_pipeline.loader.stage1 import patient_id_of
from dphe_db_pipeline.postgres import (
    DEEPPHE_SCHEMA,
    LOOKUP_SCHEMA,
    connect,
    mask_database_url,
    quote_ident,
)

logger = logging.getLogger(__name__)

ID_BATCH = 50_000


class OmopError(RuntimeError):
    """The OMOP database cannot be used."""


@dataclass
class DemographicsResult:
    patients: int = 0
    non_numeric: int = 0
    found: int = 0
    missing: int = 0
    missing_concepts: int = 0
    negative_ages: int = 0
    type_pairs: int = 0
    patients_without_type: int = 0


def open_omop(url: str) -> psycopg.Connection:
    """Open a read-only connection: any write raises."""
    conn = psycopg.connect(url)
    conn.read_only = True
    return conn


def _schemas_with(conn: psycopg.Connection, tables: tuple[str, ...]) -> list[str]:
    rows = conn.execute(
        "SELECT table_schema FROM information_schema.tables WHERE table_name = ANY(%s) "
        "GROUP BY table_schema HAVING count(DISTINCT table_name) = %s ORDER BY 1",
        (list(tables), len(tables)),
    ).fetchall()
    return [r[0] for r in rows]


def detect_schemas(
    conn: psycopg.Connection,
    omop_schema: str | None = None,
    vocab_schema: str | None = None,
) -> tuple[str, str]:
    """Return (CDM schema, vocabulary schema), asking for a flag when ambiguous."""
    if omop_schema is None:
        cands = _schemas_with(conn, ("person", "condition_occurrence", "concept"))
        if len(cands) != 1:
            raise OmopError(
                "Cannot detect the OMOP CDM schema (candidates: "
                f"{', '.join(cands) or 'none'}); pass --omop-schema."
            )
        omop_schema = cands[0]
    if vocab_schema is None:
        cands = _schemas_with(conn, ("concept",))
        if len(cands) == 1:
            vocab_schema = cands[0]
        elif omop_schema in cands:
            vocab_schema = omop_schema
        else:
            raise OmopError(
                "Cannot detect the vocabulary schema (candidates: "
                f"{', '.join(cands) or 'none'}); pass --vocab-schema."
            )
    return omop_schema, vocab_schema


def check_vocabulary(conn: psycopg.Connection, vocab_schema: str) -> None:
    row = conn.execute(
        f"SELECT 1 FROM {quote_ident(vocab_schema)}.concept "
        "WHERE vocabulary_id IN ('ICD10CM', 'ICD9CM') LIMIT 1"
    ).fetchone()
    if row is None:
        raise OmopError(
            f"Vocabulary schema {vocab_schema} has no ICD10CM or ICD9CM concepts, so cancer "
            "types cannot be assigned."
        )


def create_lookup_tables(conn: psycopg.Connection) -> None:
    """Create the lookup tables Stage 3 reads (empty if they do not exist yet)."""
    conn.execute(f"CREATE SCHEMA IF NOT EXISTS {LOOKUP_SCHEMA}")
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {LOOKUP_SCHEMA}.calculated_patient_data "
        "(person_id TEXT PRIMARY KEY, gender TEXT, race TEXT, ethnicity TEXT)"
    )
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {LOOKUP_SCHEMA}.calculated_dx_data "
        "(person_id TEXT, cancer TEXT, age_at_dx INTEGER)"
    )
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {LOOKUP_SCHEMA}.omop_source (omop_url TEXT, "
        "cdm_schema TEXT, vocab_schema TEXT, cancer_types TEXT, patients INT, non_numeric INT, "
        "found INT, missing INT, missing_concepts INT, negative_ages INT, type_pairs INT, "
        "patients_without_type INT)"
    )
    conn.commit()


def patient_ids_from_files(conn: psycopg.Connection) -> tuple[list[int], int]:
    """Numeric patient ids from the patient keys in ``deepphe.files``, and the non-numeric count."""
    rows = conn.execute(
        f"SELECT filename FROM {DEEPPHE_SCHEMA}.files "
        "WHERE filename LIKE '%.json' AND filename NOT LIKE '%\\_Doc.json'"
    ).fetchall()
    numeric: set[int] = set()
    bad: set[str] = set()
    for (name,) in rows:
        pid = patient_id_of(name)
        if pid is None:
            continue
        if pid.isascii() and pid.isdigit():
            numeric.add(int(pid))
        else:
            bad.add(pid)
    return sorted(numeric), len(bad)


def _chunks(ids: list[int]) -> Any:
    for i in range(0, len(ids), ID_BATCH):
        yield ids[i : i + ID_BATCH]


def fetch_labels(
    omop: psycopg.Connection,
    ids: list[int],
    cdm: str,
    vocab: str,
    result: DemographicsResult,
) -> dict[int, tuple[str | None, str | None, str | None]]:
    """Labels per person. A concept id of 0 or NULL has no label; a missing id is its own label."""
    c, v = quote_ident(cdm), quote_ident(vocab)
    sql = (
        f"SELECT p.person_id, p.gender_concept_id, g.concept_name, p.race_concept_id, "
        f"r.concept_name, p.ethnicity_concept_id, e.concept_name FROM {c}.person p "
        f"LEFT JOIN {v}.concept g ON g.concept_id = p.gender_concept_id "
        "AND g.vocabulary_id = 'Gender' "
        f"LEFT JOIN {v}.concept r ON r.concept_id = p.race_concept_id "
        "AND r.vocabulary_id = 'Race' "
        f"LEFT JOIN {v}.concept e ON e.concept_id = p.ethnicity_concept_id "
        "AND e.vocabulary_id = 'Ethnicity' WHERE p.person_id = ANY(%s)"
    )
    out: dict[int, tuple[str | None, str | None, str | None]] = {}
    for chunk in _chunks(ids):
        for row in omop.execute(sql, (chunk,)).fetchall():
            labels: list[str | None] = []
            for cid, name in ((row[1], row[2]), (row[3], row[4]), (row[5], row[6])):
                if cid is None or cid == 0:
                    labels.append(None)
                elif name is None:
                    result.missing_concepts += 1
                    labels.append(str(cid))
                else:
                    labels.append(name)
            out[row[0]] = (labels[0], labels[1], labels[2])
    if result.missing_concepts:
        logger.warning(
            "%d demographic concept ids are missing from the vocabulary; the id is used as label.",
            result.missing_concepts,
        )
    return out


def fetch_ages(
    omop: psycopg.Connection,
    ids: list[int],
    cdm: str,
    vocab: str,
    types: list[CancerType],
    result: DemographicsResult,
) -> list[tuple[int, str, int | None]]:
    """One (person, type, age) per person and type; the age is from the earliest ICD diagnosis."""
    c, v = quote_ident(cdm), quote_ident(vocab)
    values: list[str] = []
    params: list[Any] = []
    for t in types:
        for vocab_id, prefixes in (("ICD10CM", t.icd10), ("ICD9CM", t.icd9)):
            for prefix in prefixes:
                values.append("(%s::text, %s::text, %s::text)")
                params += [t.label, vocab_id, prefix]
    if not values:
        return []
    sql = (
        f"WITH wanted AS (SELECT t.label, c.concept_id FROM (VALUES {', '.join(values)}) "
        f"AS t(label, vocab, prefix) JOIN {v}.concept c ON c.vocabulary_id = t.vocab "
        "AND c.concept_code LIKE t.prefix || '%%'), "
        "first_dx AS (SELECT co.person_id, w.label, min(co.condition_start_date) AS d "
        f"FROM {c}.condition_occurrence co JOIN wanted w "
        "ON w.concept_id = co.condition_source_concept_id "
        "WHERE co.person_id = ANY(%s) GROUP BY co.person_id, w.label), "
        "dob AS (SELECT person_id, coalesce(birth_datetime::date, make_date(year_of_birth, "
        "coalesce(month_of_birth, 1), coalesce(day_of_birth, 1))) AS b "
        f"FROM {c}.person WHERE person_id = ANY(%s)) "
        "SELECT f.person_id, f.label, "
        "CASE WHEN dob.b IS NULL OR f.d < dob.b THEN NULL "
        "ELSE date_part('year', age(f.d, dob.b))::int END, "
        "(f.d < dob.b) FROM first_dx f JOIN dob ON dob.person_id = f.person_id "
        "ORDER BY f.person_id, f.label"
    )
    out: list[tuple[int, str, int | None]] = []
    for chunk in _chunks(ids):
        for pid, label, age, before_birth in omop.execute(sql, [*params, chunk, chunk]).fetchall():
            if before_birth:
                result.negative_ages += 1
            out.append((pid, label, age))
    return out


def load_demographics(
    viz_url: str,
    omop_url: str | None = None,
    *,
    omop_schema: str | None = None,
    vocab_schema: str | None = None,
    cancer_types: list[CancerType] | None = None,
) -> DemographicsResult:
    """Fill ``lookup.calculated_*`` from OMOP, or create them empty without ``omop_url``."""
    types = cancer_types if cancer_types is not None else list(BUILTIN_CANCER_TYPES)
    result = DemographicsResult()
    viz = connect(viz_url)
    try:
        create_lookup_tables(viz)
        viz.execute(
            f"TRUNCATE {LOOKUP_SCHEMA}.calculated_patient_data, "
            f"{LOOKUP_SCHEMA}.calculated_dx_data, {LOOKUP_SCHEMA}.omop_source"
        )
        viz.commit()
        if omop_url is None:
            return result

        ids, result.non_numeric = patient_ids_from_files(viz)
        result.patients = len(ids)
        if result.non_numeric:
            logger.warning(
                "%d non-numeric patient ids skipped (no OMOP lookup).", result.non_numeric
            )
        omop = open_omop(omop_url)
        try:
            cdm, vocab = detect_schemas(omop, omop_schema, vocab_schema)
            check_vocabulary(omop, vocab)
            labels = fetch_labels(omop, ids, cdm, vocab, result)
            ages = fetch_ages(omop, ids, cdm, vocab, types, result)
        finally:
            omop.close()
        result.found = len(labels)
        result.missing = len(ids) - result.found
        result.type_pairs = len(ages)
        result.patients_without_type = result.found - len({a[0] for a in ages})
        if result.missing:
            logger.warning("%d patients were not found in OMOP person.", result.missing)

        with viz.transaction():
            cur = viz.cursor()
            with cur.copy(
                f"COPY {LOOKUP_SCHEMA}.calculated_patient_data "
                "(person_id, gender, race, ethnicity) FROM STDIN"
            ) as cp:
                for pid, (g, r, e) in labels.items():
                    cp.write_row((str(pid), g, r, e))
            with cur.copy(
                f"COPY {LOOKUP_SCHEMA}.calculated_dx_data (person_id, cancer, age_at_dx) FROM STDIN"
            ) as cp:
                for pid, label, age in ages:
                    cp.write_row((str(pid), label, age))
            cur.execute(
                f"INSERT INTO {LOOKUP_SCHEMA}.omop_source VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    mask_database_url(omop_url),
                    cdm,
                    vocab,
                    ", ".join(t.label for t in types),
                    result.patients,
                    result.non_numeric,
                    result.found,
                    result.missing,
                    result.missing_concepts,
                    result.negative_ages,
                    result.type_pairs,
                    result.patients_without_type,
                ),
            )
        viz.commit()
    finally:
        viz.close()
    return result
