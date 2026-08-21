"""Map DeepPhe documents (``deepphe.files`` ``*_Doc.json``) to ``omop.note`` and ``omop.note_nlp``.

Each document becomes one ``note`` row (raw text + clinical date). Each *mention* inside the
document becomes one ``note_nlp`` row: ``lexical_variant`` is the raw extracted span
(``text[begin:end]``), ``offset`` is its character position, and ``nlp_date`` is the DeepPhe
processing timestamp (encoded in the document id), which is distinct from the clinical note date.

Concept resolution (mention -> standard ``note_nlp_concept_id``) is deferred: unmapped mentions use
``0`` and keep their attributes in ``term_modifiers``. See the ETL crosswalk follow-up.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime

from psycopg import Connection

from dphe_db_pipeline.extractor.stored_content import decode_stored_content
from dphe_db_pipeline.omop_importer.cdm import concepts
from dphe_db_pipeline.omop_importer.etl import ids
from dphe_db_pipeline.omop_importer.etl.crosswalk import ConceptResolver
from dphe_db_pipeline.postgres import DEEPPHE_SCHEMA, OMOP_SCHEMA, table_ref

logger = logging.getLogger(__name__)

_SNIPPET_PAD = 40
_SNIPPET_MAX = 250
_LEXICAL_MAX = 250  # note_nlp.lexical_variant is varchar(250) in the CDM

# Document id shape: "<patient>_<14-digit processing stamp>_D_<n>".
_DOC_ID_RE = re.compile(r"^(?P<patient>.+?)_(?P<stamp>\d{14})_D_\d+$")
_STAMP_RE = re.compile(r"_(\d{14})_")


@dataclass
class NotesResult:
    notes: int
    note_nlp: int
    skipped_no_person: int


def _parse_note_datetime(value: object) -> datetime | None:
    """Parse a clinical note date like '201001231045' (YYYYMMDD[HHMM[SS]])."""
    text = str(value or "").strip()
    for fmt in ("%Y%m%d%H%M%S", "%Y%m%d%H%M", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _parse_processing_datetime(doc_id: str) -> datetime | None:
    """Parse the DeepPhe processing stamp (DDMMYYYYHHMMSS) embedded in a document id."""
    match = _STAMP_RE.search(f"_{doc_id}_")
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%d%m%Y%H%M%S")
    except ValueError:
        return None


def _patient_key(doc_id: str, filename: str) -> str:
    match = _DOC_ID_RE.match(doc_id)
    if match:
        return match.group("patient")
    # Fall back to the filename stem before the processing stamp.
    stem = filename.rsplit("/", 1)[-1]
    match = _DOC_ID_RE.match(stem.replace("_Doc.json", ""))
    return match.group("patient") if match else stem.split("_")[0]


def _term_modifiers(mention: dict) -> str:
    return (
        f"classUri={mention.get('classUri')};"
        f"negated={mention.get('negated')};"
        f"uncertain={mention.get('uncertain')};"
        f"historic={mention.get('historic')};"
        f"confidence={mention.get('confidence')}"
    )


def build_notes(
    conn: Connection,
    allocator: ids.IdAllocator,
    *,
    resolver: ConceptResolver | None = None,
    schema: str = OMOP_SCHEMA,
    deepphe_schema: str = DEEPPHE_SCHEMA,
) -> NotesResult:
    """Populate ``omop.note`` and ``omop.note_nlp`` from stored DeepPhe documents.

    ``build_person`` must have run first so patient ids resolve to allocated ``person_id`` values;
    documents for an unknown/dropped person are skipped. When a ``resolver`` is given, each mention's
    ``classUri`` is mapped to a standard ``note_nlp_concept_id`` (else it defaults to 0).
    """
    note_table = table_ref("note", schema)
    note_nlp_table = table_ref("note_nlp", schema)
    files_table = table_ref("files", deepphe_schema)

    rows = conn.execute(
        f"SELECT filename, content, encoding FROM {files_table} WHERE filename LIKE %s",
        ("%_Doc.json",),
    ).fetchall()

    note_count = 0
    nlp_count = 0
    skipped = 0

    for filename, content, encoding in rows:
        doc = json.loads(decode_stored_content(content, encoding))
        doc_id = str(doc.get("id") or filename.rsplit("/", 1)[-1].replace("_Doc.json", ""))
        patient_key = _patient_key(doc_id, filename)
        person_id = allocator.get(ids.PERSON, patient_key)
        if person_id is None:
            skipped += 1
            continue

        note_dt = _parse_note_datetime(doc.get("date"))
        processing_dt = _parse_processing_datetime(doc_id)
        note_date = (note_dt or processing_dt or datetime(1900, 1, 1)).date()
        text = doc.get("text") or ""

        note_id = allocator.allocate(ids.NOTE, doc_id)
        conn.execute(
            f"""
            INSERT INTO {note_table} (
                note_id, person_id, note_date, note_datetime, note_type_concept_id,
                note_class_concept_id, note_title, note_text, encoding_concept_id,
                language_concept_id, note_source_value
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                note_id,
                person_id,
                note_date,
                note_dt,
                concepts.NOTE_TYPE,
                concepts.NO_MATCHING_CONCEPT,  # note_class: mapped from doc.type in a follow-up
                doc.get("name"),
                text,
                concepts.UTF8_ENCODING,
                concepts.ENGLISH_LANGUAGE,
                doc_id,
            ),
        )
        note_count += 1

        nlp_date = (processing_dt or note_dt or datetime(1900, 1, 1)).date()
        for mention in doc.get("mentions", []):
            begin = mention.get("begin")
            end = mention.get("end")
            if isinstance(begin, int) and isinstance(end, int) and 0 <= begin <= end <= len(text):
                lexical = text[begin:end]
                snippet = text[max(0, begin - _SNIPPET_PAD):end + _SNIPPET_PAD][:_SNIPPET_MAX]
                offset = str(begin)
            else:
                lexical = str(mention.get("classUri") or "")
                snippet = None
                offset = None
            if not lexical:
                lexical = str(mention.get("classUri") or "UNKNOWN")
            # CDM lexical_variant is varchar(250); keep the extracted term within the limit.
            lexical = lexical[:_LEXICAL_MAX]

            concept_id = resolver.classuri(mention.get("classUri")) if resolver else concepts.NO_MATCHING_CONCEPT
            note_nlp_id = allocator.allocate(ids.NOTE_NLP, str(mention.get("id") or f"{doc_id}:{begin}:{end}"))
            conn.execute(
                f"""
                INSERT INTO {note_nlp_table} (
                    note_nlp_id, note_id, snippet, "offset", lexical_variant,
                    note_nlp_concept_id, nlp_system, nlp_date, term_exists, term_temporal,
                    term_modifiers
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    note_nlp_id,
                    note_id,
                    snippet,
                    offset,
                    lexical,
                    concept_id,
                    "DeepPhe",
                    nlp_date,
                    "N" if mention.get("negated") else "Y",
                    "historic" if mention.get("historic") else None,
                    _term_modifiers(mention),
                ),
            )
            nlp_count += 1

    if not conn.autocommit:
        conn.commit()
    logger.info(
        "notes: notes=%d, note_nlp=%d, skipped(no person)=%d", note_count, nlp_count, skipped
    )
    return NotesResult(notes=note_count, note_nlp=nlp_count, skipped_no_person=skipped)
