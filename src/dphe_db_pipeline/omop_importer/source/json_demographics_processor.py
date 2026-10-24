import json
import logging
import os
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from dphe_db_pipeline.postgres import LOOKUP_SCHEMA, table_ref

logger = logging.getLogger(__name__)

_COMMIT_BATCH = 500
_UNKNOWN_VALUES = {"", "unknown", "unk", "na", "n/a", "none", "null"}
_CANCER_MAP = {
    "breastcancer": "B",
    "ovariancancer": "O",
    "melanoma": "M",
    "b": "B",
    "o": "O",
    "m": "M",
}


def _to_clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text


def _normalize_date(value: Any) -> str | None:
    text = _to_clean_text(value)
    if text is None:
        return None

    lowered = text.lower()
    if lowered in _UNKNOWN_VALUES:
        return None

    # Prefer project-specified MM-DD-YYYY; allow ISO for convenience.
    for fmt in ("%m-%d-%Y", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _normalize_age(value: Any) -> int | None:
    if value is None:
        return None

    if isinstance(value, str) and value.strip().lower() in _UNKNOWN_VALUES:
        return None

    try:
        age = int(float(value))
    except (TypeError, ValueError):
        return None

    if age < 0:
        return None
    return age


def _normalize_cancer(value: Any) -> str | None:
    text = _to_clean_text(value)
    if text is None:
        return None

    if text.lower() in _UNKNOWN_VALUES:
        return None

    key = text.replace("_", "").replace("-", "").replace(" ", "").lower()
    # Known B/O/M aliases collapse to their single-letter codes; any other
    # label (e.g. "Lung") is kept as its cleaned text.
    return _CANCER_MAP.get(key, text)


def _ensure_json_mode_tables(cursor: Any, conn: Any) -> None:
    patient_table = table_ref("calculated_patient_data", LOOKUP_SCHEMA)
    dx_table = table_ref("calculated_dx_data", LOOKUP_SCHEMA)
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {patient_table} (
            person_id TEXT PRIMARY KEY,
            gender TEXT,
            race TEXT,
            ethnicity TEXT,
            date_of_birth DATE
        );
        """
    )
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {dx_table} (
            dx_id BIGSERIAL,
            person_id TEXT,
            code TEXT,
            vocab TEXT,
            date DATE,
            cancer TEXT,
            age_at_dx INTEGER
        );
        """
    )
    # Tables created by older versions had person_id as PRIMARY KEY (one dx row
    # per patient) and no surrogate id; relax that so a patient can have several.
    cursor.execute(f"ALTER TABLE {dx_table} DROP CONSTRAINT IF EXISTS calculated_dx_data_pkey;")
    cursor.execute(f"ALTER TABLE {dx_table} ADD COLUMN IF NOT EXISTS dx_id BIGSERIAL;")
    cursor.execute(
        f"CREATE INDEX IF NOT EXISTS calculated_dx_data_person_id_idx ON {dx_table} (person_id);"
    )
    conn.commit()


def _upsert_patient(
    cursor: Any,
    conn: Any,
    person_id: str,
    gender: str | None,
    race: str | None,
    ethnicity: str | None,
    date_of_birth: str | None,
) -> tuple[bool, bool]:
    patient_table = table_ref("calculated_patient_data", LOOKUP_SCHEMA)
    cursor.execute(
        f"""
        INSERT INTO {patient_table} (person_id, gender, race, ethnicity, date_of_birth)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (person_id) DO UPDATE
        SET gender = EXCLUDED.gender,
            race = EXCLUDED.race,
            ethnicity = EXCLUDED.ethnicity,
            date_of_birth = EXCLUDED.date_of_birth;
        """,
        (person_id, gender, race, ethnicity, date_of_birth),
    )
    return cursor.rowcount > 0, False


def _replace_dx(
    cursor: Any,
    person_id: str,
    diagnoses: list[tuple[str | None, int | None, str | None]],
) -> int:
    """Replace all of a patient's dx rows; returns the number inserted.

    ``diagnoses`` holds (cancer, age_at_dx, date) tuples. Deleting first keeps
    re-imports idempotent. The caller owns the transaction.
    """
    dx_table = table_ref("calculated_dx_data", LOOKUP_SCHEMA)
    cursor.execute(f"DELETE FROM {dx_table} WHERE person_id = %s;", (person_id,))
    for cancer, age_at_dx, dx_date in diagnoses:
        cursor.execute(
            f"""
            INSERT INTO {dx_table} (person_id, cancer, age_at_dx, date)
            VALUES (%s, %s, %s, %s);
            """,
            (person_id, cancer, age_at_dx, dx_date),
        )
    return len(diagnoses)


def _extract_diagnoses(
    record: dict[str, Any],
) -> list[tuple[str | None, int | None, str | None]]:
    """Return normalized (cancer, age_at_dx, date) tuples for a patient record.

    Uses the "Diagnoses" list when present; otherwise the legacy top-level
    CancerType/AgeAtDiagnosis pair counts as a single diagnosis.
    """
    raw = record.get("Diagnoses")
    if isinstance(raw, list):
        items = [d for d in raw if isinstance(d, dict)]
    else:
        items = [record]

    seen: set[tuple[str | None, int | None, str | None]] = set()
    result: list[tuple[str | None, int | None, str | None]] = []
    for item in items:
        entry = (
            _normalize_cancer(item.get("CancerType")),
            _normalize_age(item.get("AgeAtDiagnosis")),
            _normalize_date(item.get("DiagnosisDate")),
        )
        if entry in seen:
            continue
        seen.add(entry)
        result.append(entry)
    return result


def _load_json_files(json_path: str) -> Iterable[dict[str, Any]]:
    if os.path.isfile(json_path):
        with open(json_path, encoding="utf-8") as handle:
            yield json.load(handle)
        return

    if os.path.isdir(json_path):
        for file_name in sorted(os.listdir(json_path)):
            if not file_name.lower().endswith(".json"):
                continue
            file_path = os.path.join(json_path, file_name)
            with open(file_path, encoding="utf-8") as handle:
                yield json.load(handle)
        return

    raise FileNotFoundError(f"JSON_SOURCE_PATH does not exist: {json_path}")


def run_json_import(json_path: str, postgres_conn: Any, postgres_cursor: Any) -> None:
    """
    Import patient demographics JSON payload(s) into PostgreSQL calculated tables.

    JSON schema shape expected:
    {
      "patients": [
        {
          "PatientID": "...",
          "Gender": "...",
          "Race": "...",
          "DateOfBirth": "MM-DD-YYYY",
          "Diagnoses": [
            {"CancerType": "Lung", "AgeAtDiagnosis": 50, "DiagnosisDate": "YYYY-MM-DD"}
          ]
        }
      ]
    }
    Each diagnosis becomes one lookup.calculated_dx_data row. CancerType values
    BreastCancer/OvarianCancer/Melanoma (or B/O/M) map to B/O/M; any other
    label is kept as given. The legacy top-level "CancerType"/"AgeAtDiagnosis"
    pair (no "Diagnoses" list) is treated as one diagnosis.
    A bare top-level patient array is also accepted for compatibility with
    older packaged examples.
    """
    _ensure_json_mode_tables(postgres_cursor, postgres_conn)

    patient_inserts = patient_updates = 0
    dx_inserts = 0
    pending = 0
    skipped = 0

    for payload in _load_json_files(json_path):
        if isinstance(payload, dict):
            patients = payload.get("patients", [])
        elif isinstance(payload, list):
            patients = payload
        else:
            patients = []
        if not isinstance(patients, list):
            raise ValueError("JSON payload must contain a 'patients' array.")

        for record in patients:
            if not isinstance(record, dict):
                skipped += 1
                continue

            person_id = _to_clean_text(record.get("PatientID"))
            if not person_id:
                skipped += 1
                continue

            gender = _to_clean_text(record.get("Gender"))
            race = _to_clean_text(record.get("Race"))
            ethnicity = _to_clean_text(record.get("Ethnicity"))
            date_of_birth = _normalize_date(record.get("DateOfBirth"))
            diagnoses = _extract_diagnoses(record)

            inserted, updated = _upsert_patient(
                postgres_cursor,
                postgres_conn,
                person_id,
                gender,
                race,
                ethnicity,
                date_of_birth,
            )
            patient_inserts += int(inserted)
            patient_updates += int(updated)

            dx_inserts += _replace_dx(postgres_cursor, person_id, diagnoses)

            pending += 1
            if pending >= _COMMIT_BATCH:
                postgres_conn.commit()
                pending = 0

    postgres_conn.commit()

    logger.info(
        "JSON import complete. "
        "CALCULATED_PATIENT_DATA inserted=%d, updated=%d; "
        "CALCULATED_DX_DATA rows inserted=%d; skipped=%d",
        patient_inserts,
        patient_updates,
        dx_inserts,
        skipped,
    )
