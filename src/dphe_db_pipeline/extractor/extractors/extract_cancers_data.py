#!/usr/bin/env python3
"""
Extract cancer and concept data directly from the DeepPhe PostgreSQL database.

Reads _Cancers.json and _Concepts.json files from the database 'files' table
and exports processed data to CSV files.

Output files:
- extracted_tumors.csv: One row per tumor with tumor-level attributes
- extracted_attributes.csv: One row per attribute instance across all levels
- extracted_cancers.csv: One row per top-level cancer/lesion
- extracted_concepts.csv: One row per unique concept with patient linkage
"""

import csv
import json
import logging
import queue
from collections.abc import Iterator
from pathlib import Path
from threading import Thread
from typing import Any, NamedTuple

from dphe_db_pipeline.extractor.stored_content import decode_stored_content
from dphe_db_pipeline.postgres import (
    DEEPPHE_SCHEMA,
    connect,
    fetchone_required,
    get_database_url,
    table_ref,
)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - [%(levelname)-8s] - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger(__name__)


class ConceptInfo(NamedTuple):
    """Container for concept information."""
    dpheGroup: str
    preferredText: str
    classUri: str
    negated: bool
    uncertain: bool
    historic: bool
    confidence: int


class ExtractionError(RuntimeError):
    """Stage 3 skipped data; the message carries counts only (no ids or file names)."""


class DatabaseReader:
    """Read JSON files from the DeepPhe PostgreSQL database."""

    def __init__(self, database_url: str | None = None):
        """
        Initialize database reader.

        Args:
            database_url: PostgreSQL database URL
        """
        self.database_url = get_database_url(database_url)
        self.conn: Any | None = None
        self.skipped_files = 0

    def connect(self) -> bool:
        """
        Connect to the database.

        Returns:
            True if connection successful, False otherwise
        """
        try:
            self.conn = connect(self.database_url)
            logger.info("Connected to PostgreSQL")
            return True
        except Exception as e:
            logger.error("Failed to connect to database: %s", type(e).__name__)
            return False

    def disconnect(self):
        """Disconnect from the database."""
        if self.conn:
            self.conn.close()
            logger.info("Disconnected from database")

    def get_cancer_files(
        self,
        limit: int | None = None,
        chunk_size: int = 1000,
    ) -> Iterator[dict[str, Any]]:
        """
        Get cancer JSON files from database in chunks.

        Args:
            limit: Maximum number of files to retrieve (None for all)
            chunk_size: Number of rows to fetch at a time (default 1000)

        Returns:
            Generator yielding dictionaries of patient_id -> parsed JSON content
        """
        if not self.conn:
            raise RuntimeError("Database not connected")

        logger.info("Executing query to retrieve cancer files from database...")
        cursor = self.conn.cursor()
        query = (
            f"SELECT filename, content, encoding FROM {table_ref('files', DEEPPHE_SCHEMA)} "
            "WHERE filename LIKE '%_Cancers.json' ORDER BY filename"
        )

        cursor.execute(query)
        total_files = 0
        success_count = 0
        error_count = 0
        chunk_num = 0

        while True:
            chunk_num += 1
            logger.info(f"Fetching chunk {chunk_num} ({chunk_size} rows)...")
            rows = cursor.fetchmany(chunk_size)

            if not rows:
                logger.info("All files retrieved from database")
                break

            cancer_files: dict[str, Any] = {}
            total_files += len(rows)

            if limit and total_files > limit:
                rows = rows[:limit - (total_files - len(rows))]
                logger.info(f"Reached limit of {limit} files, stopping retrieval")

            for filename, content, encoding in rows:
                try:
                    # Extract patient_id from the file's basename, ignoring any
                    # directory prefix (e.g. "fake_patient1/fake_patient1_Cancers.json").
                    patient_id = Path(filename).name.replace('_Cancers.json', '').replace('.json', '')

                    # Decompress/decode content
                    content_str = decode_stored_content(content, encoding)

                    # Parse JSON
                    json_content = json.loads(content_str)

                    cancer_files[patient_id] = json_content
                    success_count += 1

                except Exception as e:
                    logger.warning("Skipped one file: %s", type(e).__name__)
                    error_count += 1
                    self.skipped_files += 1

            logger.info(f"Chunk {chunk_num} complete: {len(cancer_files)} loaded, {len(rows)-len(cancer_files)} skipped")
            yield cancer_files

            if limit and total_files >= limit:
                logger.info(f"Cancer file loading complete: {success_count} succeeded, {error_count} skipped")
                break

        if not limit:
            logger.info(f"Cancer file loading complete: {success_count} succeeded, {error_count} skipped")

    def get_concept_files(
        self,
        limit: int | None = None,
        chunk_size: int = 1000,
    ) -> Iterator[dict[str, Any]]:
        """
        Get concept JSON files from database in chunks.

        Args:
            limit: Maximum number of files to retrieve (None for all)
            chunk_size: Number of rows to fetch at a time (default 1000)

        Returns:
            Generator yielding dictionaries of patient_id -> parsed JSON content
        """
        if not self.conn:
            raise RuntimeError("Database not connected")

        logger.info("Executing query to retrieve concept files from database...")
        cursor = self.conn.cursor()
        query = (
            f"SELECT filename, content, encoding FROM {table_ref('files', DEEPPHE_SCHEMA)} "
            "WHERE filename LIKE '%_Concepts.json' "
            "AND filename NOT LIKE 'all_concepts_%' ORDER BY filename"
        )

        cursor.execute(query)
        total_files = 0
        success_count = 0
        error_count = 0
        chunk_num = 0

        while True:
            chunk_num += 1
            logger.info(f"Fetching chunk {chunk_num} ({chunk_size} rows)...")
            rows = cursor.fetchmany(chunk_size)

            if not rows:
                logger.info("All files retrieved from database")
                break

            concept_files: dict[str, Any] = {}
            total_files += len(rows)

            if limit and total_files > limit:
                rows = rows[:limit - (total_files - len(rows))]
                logger.info(f"Reached limit of {limit} files, stopping retrieval")

            for filename, content, encoding in rows:
                try:
                    # Extract patient_id from the file's basename, ignoring any
                    # directory prefix (e.g. "fake_patient1/fake_patient1_Concepts.json").
                    patient_id = Path(filename).name.replace('_Concepts.json', '').replace('.json', '')

                    # Decompress/decode content
                    content_str = decode_stored_content(content, encoding)

                    # Parse JSON
                    json_content = json.loads(content_str)

                    concept_files[patient_id] = json_content
                    success_count += 1

                except Exception as e:
                    logger.warning("Skipped one file: %s", type(e).__name__)
                    error_count += 1
                    self.skipped_files += 1

            logger.info(f"Chunk {chunk_num} complete: {len(concept_files)} loaded, {len(rows)-len(concept_files)} skipped")
            yield concept_files

            if limit and total_files >= limit:
                logger.info(f"Concept file loading complete: {success_count} succeeded, {error_count} skipped")
                break

        if not limit:
            logger.info(f"Concept file loading complete: {success_count} succeeded, {error_count} skipped")


    def iter_patient_outputs(
        self,
        chunk_size: int = 500,
    ) -> Iterator[tuple[str, Any | None, Any | None]]:
        """Yield (patient_id, concepts_json, cancers_json), one tuple per patient.

        Only file names are held for the whole cohort; contents are read chunk_size
        patients at a time. A file that can't be read is an error, not a missing file:
        a summary silently built without it would look like a patient with no findings.
        """
        if not self.conn:
            raise RuntimeError("Database not connected")

        files = table_ref('files', DEEPPHE_SCHEMA)
        names = [row[0] for row in self.conn.execute(
            f"SELECT filename FROM {files} "
            "WHERE (filename LIKE '%_Concepts.json' AND filename NOT LIKE 'all_concepts_%') "
            "OR filename LIKE '%_Cancers.json'"
        ).fetchall()]

        by_patient: dict[str, dict[str, str]] = {}
        for filename in sorted(names):
            basename = Path(filename).name
            for suffix in ('_Concepts.json', '_Cancers.json'):
                if basename.endswith(suffix):
                    by_patient.setdefault(basename[:-len(suffix)], {})[suffix] = filename

        patient_ids = sorted(by_patient)
        for start in range(0, len(patient_ids), chunk_size):
            chunk = patient_ids[start:start + chunk_size]
            wanted = [name for pid in chunk for name in by_patient[pid].values()]
            parsed: dict[str, Any] = {}
            unreadable = 0
            for filename, content, encoding in self.conn.execute(
                f"SELECT filename, content, encoding FROM {files} WHERE filename = ANY(%s)",
                (wanted,),
            ).fetchall():
                try:
                    parsed[filename] = json.loads(decode_stored_content(content, encoding))
                except Exception:
                    unreadable += 1
            if unreadable:
                raise ExtractionError(f"{unreadable} DeepPhe output file(s) could not be read")

            for pid in chunk:
                found = by_patient[pid]
                yield (
                    pid,
                    parsed.get(found.get('_Concepts.json', '')),
                    parsed.get(found.get('_Cancers.json', '')),
                )


class CancerDataExtractor:
    """Extract and process cancer data from parsed JSON data."""

    def __init__(self, output_dir: Path, patients_per_file: int = 1000):
        """
        Initialize the extractor.

        Args:
            output_dir: Directory for output CSV files
            patients_per_file: Number of patients per output file (default 1000)
        """
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.patients_per_file = patients_per_file

        self.tumors_data: list[dict[str, Any]] = []
        self.attributes_data: list[dict[str, Any]] = []
        self.cancers_data: list[dict[str, Any]] = []

        # Track unique patients in order
        self.patient_order: list[str] = []
        self.patient_set: set = set()

        # Track current file number and last written file
        self.current_file_num = 1
        self.last_written_file_num = 0

    def extract_from_data(self, data: Any, patient_id: str) -> None:
        """
        Extract data from parsed cancer JSON data.

        Args:
            data: Parsed cancer JSON data (should be list of cancers)
            patient_id: Patient ID
        """

        if not isinstance(data, list):
            logger.warning(f"Expected list, got {type(data).__name__}")
            return

        # Track patient order and check if we need to write
        patient_is_new = patient_id not in self.patient_set
        if patient_is_new:
            # The current batch is full - write it before this patient's rows start the next one
            if self.patient_order and len(self.patient_order) % self.patients_per_file == 0:
                self._write_csv_files()
                logger.info(f"✓ Wrote CSV files for patients 1-{len(self.patient_order)}")

            self.patient_order.append(patient_id)
            self.patient_set.add(patient_id)

        # Process each cancer in the data
        for cancer_idx, cancer in enumerate(data):
            # Extract top-level cancer data
            self._extract_cancer(cancer, patient_id, cancer_idx)

            # Extract tumor data
            if 'tumors' in cancer:
                for tumor_idx, tumor in enumerate(cancer['tumors']):
                    self._extract_tumor(tumor, patient_id, cancer_idx, tumor_idx)

                    # Extract tumor-level attributes
                    if 'attributes' in tumor:
                        for attr_idx, attr in enumerate(tumor['attributes']):
                            self._extract_attribute(attr, patient_id, cancer_idx, tumor_idx, 'tumor', attr_idx)

            # Extract cancer-level attributes
            if 'attributes' in cancer:
                for attr_idx, attr in enumerate(cancer['attributes']):
                    self._extract_attribute(attr, patient_id, cancer_idx, None, 'cancer', attr_idx)

    def _extract_cancer(self, cancer: dict[str, Any], patient_id: str, cancer_idx: int) -> None:
        """Extract top-level cancer data."""
        record = {
            'patient_id': patient_id,
            'cancer_index': cancer_idx,
            'cancer_id': cancer.get('id', ''),
            'classUri': cancer.get('classUri', ''),
            'negated': cancer.get('negated', False),
            'uncertain': cancer.get('uncertain', False),
            'historic': cancer.get('historic', False),
            'confidence': cancer.get('confidence', ''),
        }
        self.cancers_data.append(record)

    # ...existing code...

    def _write_csv_files(self) -> None:
        """Write accumulated data to CSV files for current patient group."""
        if not self.tumors_data and not self.attributes_data and not self.cancers_data:
            return

        # Every batch gets the next file number, so the final partial batch never
        # reuses (and overwrites) the number of the last full batch
        file_num = self.last_written_file_num + 1

        # Create subdirectories
        tumors_dir = self.output_dir / 'extracted_tumors'
        attributes_dir = self.output_dir / 'extracted_attributes'
        cancers_dir = self.output_dir / 'extracted_cancers'

        tumors_dir.mkdir(parents=True, exist_ok=True)
        attributes_dir.mkdir(parents=True, exist_ok=True)
        cancers_dir.mkdir(parents=True, exist_ok=True)

        # Write tumors
        if self.tumors_data:
            tumors_file = tumors_dir / f'extracted_tumors_{file_num}.csv'
            with open(tumors_file, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=self.tumors_data[0].keys())
                writer.writeheader()
                writer.writerows(self.tumors_data)
            logger.info(f"  Wrote {len(self.tumors_data)} tumor records to extracted_tumors/{tumors_file.name}")

        # Write attributes
        if self.attributes_data:
            attributes_file = attributes_dir / f'extracted_attributes_{file_num}.csv'
            with open(attributes_file, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=self.attributes_data[0].keys())
                writer.writeheader()
                writer.writerows(self.attributes_data)
            logger.info(f"  Wrote {len(self.attributes_data)} attribute records to extracted_attributes/{attributes_file.name}")

        # Write cancers
        if self.cancers_data:
            cancers_file = cancers_dir / f'extracted_cancers_{file_num}.csv'
            with open(cancers_file, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=self.cancers_data[0].keys())
                writer.writeheader()
                writer.writerows(self.cancers_data)
            logger.info(f"  Wrote {len(self.cancers_data)} cancer records to extracted_cancers/{cancers_file.name}")

        # Clear accumulated data for next batch
        self.tumors_data = []
        self.attributes_data = []
        self.cancers_data = []
        self.last_written_file_num = file_num

    def _extract_tumor(self, tumor: dict[str, Any], patient_id: str, cancer_idx: int, tumor_idx: int) -> None:
        """Extract tumor-level data."""
        concept_ids = tumor.get('conceptIds', [])
        concept_ids_str = '|'.join(concept_ids) if concept_ids else ''

        record = {
            'patient_id': patient_id,
            'cancer_index': cancer_idx,
            'tumor_index': tumor_idx,
            'tumor_id': tumor.get('id', ''),
            'classUri': tumor.get('classUri', ''),
            'conceptIds': concept_ids_str,
            'negated': tumor.get('negated', False),
            'uncertain': tumor.get('uncertain', False),
            'historic': tumor.get('historic', False),
            'confidence': tumor.get('confidence', ''),
        }
        self.tumors_data.append(record)

    def _extract_attribute(self, attr: dict[str, Any], patient_id: str, cancer_idx: int,
                          tumor_idx: Any, level: str, attr_idx: int) -> None:
        """Extract attribute values."""
        attr_name = attr.get('name', '')
        attr_id = attr.get('id', '')
        values = attr.get('values', [])

        for value_obj in values:
            record = {
                'patient_id': patient_id,
                'cancer_index': cancer_idx,
                'tumor_index': tumor_idx if level == 'tumor' else '',
                'level': level,
                'attribute_name': attr_name,
                'attribute_id': attr_id,
                'classUri': value_obj.get('classUri', ''),
                'value': '' if value_obj.get('value') is None else value_obj['value'],
                'value_id': value_obj.get('id', ''),
                'negated': value_obj.get('negated', False),
                'uncertain': value_obj.get('uncertain', False),
                'historic': value_obj.get('historic', False),
                'confidence': value_obj.get('confidence', ''),
            }
            self.attributes_data.append(record)

    def save_to_csv(self) -> None:
        """Save any remaining extracted data to CSV files."""
        # Write remaining data if any
        if self.tumors_data or self.attributes_data or self.cancers_data:
            logger.info(f"Writing remaining cancer data for patients {self.last_written_file_num * self.patients_per_file + 1}-{len(self.patient_order)}...")
            self._write_csv_files()
            logger.info("✓ Final cancer data written")


class ConceptExtractor:
    """Extract and process concept data from parsed JSON data."""

    def __init__(self, output_dir: Path, patients_per_file: int = 1000):
        """
        Initialize the extractor.

        Args:
            output_dir: Directory for output CSV file
            patients_per_file: Number of patients per output file (default 1000)
        """
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.patients_per_file = patients_per_file
        self.concepts_data: list[dict[str, Any]] = []

        # Track unique patients in order
        self.patient_order: list[str] = []
        self.patient_set: set = set()

        # Track current file number and last written file
        self.current_file_num = 1
        self.last_written_file_num = 0

    def extract_from_data(self, data: Any, patient_id: str) -> None:
        """
        Extract data from parsed concepts JSON data.

        Args:
            data: Parsed concepts JSON data (should be dict with 'concepts' key)
            patient_id: Patient ID
        """

        # Track patient order and check if we need to write
        patient_is_new = patient_id not in self.patient_set
        if patient_is_new:
            # The current batch is full - write it before this patient's rows start the next one
            if self.patient_order and len(self.patient_order) % self.patients_per_file == 0:
                self._write_csv_files()
                logger.info(f"✓ Wrote CSV files for patients 1-{len(self.patient_order)}")

            self.patient_order.append(patient_id)
            self.patient_set.add(patient_id)

        concepts = data.get('concepts', [])

        for concept in concepts:
            dphe_group = concept.get('dpheGroup')
            preferred_text = concept.get('preferredText')
            class_uri = concept.get('classUri')
            negated = concept.get('negated', False)
            uncertain = concept.get('uncertain', False)
            historic = concept.get('historic', False)
            confidence = concept.get('confidence', '')

            if dphe_group and preferred_text and class_uri:
                record = {
                    'patient_id': patient_id,
                    'dpheGroup': dphe_group,
                    'preferredText': preferred_text,
                    'classUri': class_uri,
                    'negated': negated,
                    'uncertain': uncertain,
                    'historic': historic,
                    'confidence': confidence
                }
                self.concepts_data.append(record)


    def _get_patient_file_num(self, patient_id: str) -> int:
        """Get the file number for a patient (1-indexed)."""
        if patient_id not in self.patient_set:
            return 1
        patient_idx = self.patient_order.index(patient_id)
        return (patient_idx // self.patients_per_file) + 1

    def save_to_csv(self) -> None:
        """Save any remaining extracted concept data to CSV files."""
        # Write remaining data if any
        if self.concepts_data:
            logger.info(f"Writing remaining concept data for patients {self.last_written_file_num * self.patients_per_file + 1}-{len(self.patient_order)}...")
            self._write_csv_files()
            logger.info("✓ Final concept data written")

    def _write_csv_files(self) -> None:
        """Write accumulated concept data to CSV file for current patient group."""
        if not self.concepts_data:
            return

        # Every batch gets the next file number, so the final partial batch never
        # reuses (and overwrites) the number of the last full batch
        file_num = self.last_written_file_num + 1

        # Create subdirectory
        concepts_dir = self.output_dir / 'extracted_concepts'
        concepts_dir.mkdir(parents=True, exist_ok=True)

        # Write concepts
        concepts_file = concepts_dir / f'extracted_concepts_{file_num}.csv'
        with open(concepts_file, 'w', newline='', encoding='utf-8') as f:
            fieldnames = ['patient_id', 'dpheGroup', 'preferredText', 'classUri', 'negated', 'uncertain', 'historic', 'confidence']
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(self.concepts_data)
        logger.info(f"  Wrote {len(self.concepts_data)} concept records to extracted_concepts/{concepts_file.name}")

        # Clear accumulated data for next batch
        self.concepts_data = []
        self.last_written_file_num = file_num



def process_cancer_data(
    database_url: str, output_dir: Path, cancer_count: queue.Queue[tuple[int, int, int, int]]
) -> None:
    """
    Thread function to process cancer data.

    Args:
        database_url: PostgreSQL database URL
        output_dir: Output directory for CSV files
        cancer_count: Queue to report completion
    """
    skipped_patients = 0
    db_reader: DatabaseReader | None = None
    try:
        logger.info("[CANCER THREAD] Starting cancer data extraction...")
        # Create own database connection for this thread
        db_reader = DatabaseReader(database_url)
        if not db_reader.connect():
            logger.error("[CANCER THREAD] FATAL: Failed to connect to database")
            cancer_count.put((0, 0, 0, 1))
            return

        cancer_extractor = None
        cancer_file_count = 0

        for cancer_files in db_reader.get_cancer_files(limit=None):
            cancer_file_count += len(cancer_files)
            logger.info(f"[CANCER THREAD] Processing cancer chunk ({len(cancer_files)} files)...")

            if cancer_extractor is None:
                cancer_extractor = CancerDataExtractor(output_dir)

            for patient_id, cancer_data in cancer_files.items():
                try:
                    cancer_extractor.extract_from_data(cancer_data, patient_id)
                except Exception as e:
                    logger.error("[CANCER THREAD] ERROR: Failed to extract cancer data for one patient: %s", type(e).__name__)
                    skipped_patients += 1

            logger.info("[CANCER THREAD] Cancer chunk extraction complete")

        if cancer_extractor:
            logger.info("[CANCER THREAD] Saving final cancer data...")
            cancer_extractor.save_to_csv()
            logger.info(f"[CANCER THREAD] SUCCESS: Cancer data extraction and save complete ({cancer_file_count} files)")
        else:
            logger.warning("[CANCER THREAD] WARNING: No cancer files found in database")

        db_reader.disconnect()
        cancer_count.put((cancer_file_count, db_reader.skipped_files, skipped_patients, 0))

    except Exception as e:
        logger.error("[CANCER THREAD] FATAL ERROR: %s", type(e).__name__)
        cancer_count.put((0, db_reader.skipped_files if db_reader else 0, skipped_patients, 1))


def process_concept_data(
    database_url: str, output_dir: Path, concept_count: queue.Queue[tuple[int, int, int, int]]
) -> None:
    """
    Thread function to process concept data.

    Args:
        database_url: PostgreSQL database URL
        output_dir: Output directory for CSV files
        concept_count: Queue to report completion
    """
    skipped_patients = 0
    db_reader: DatabaseReader | None = None
    try:
        logger.info("[CONCEPT THREAD] Starting concept data extraction...")
        # Create own database connection for this thread
        db_reader = DatabaseReader(database_url)
        if not db_reader.connect():
            logger.error("[CONCEPT THREAD] FATAL: Failed to connect to database")
            concept_count.put((0, 0, 0, 1))
            return

        concept_extractor = None
        concept_file_count = 0

        # get_concept_files is now a generator that yields chunks
        for concept_files in db_reader.get_concept_files(limit=None):
            concept_file_count += len(concept_files)
            logger.info(f"[CONCEPT THREAD] Processing concept chunk ({len(concept_files)} files)...")

            if concept_extractor is None:
                concept_extractor = ConceptExtractor(output_dir)

            for patient_id, concept_data in concept_files.items():
                try:
                    concept_extractor.extract_from_data(concept_data, patient_id)
                except Exception as e:
                    logger.error("[CONCEPT THREAD] ERROR: Failed to extract concept data for one patient: %s", type(e).__name__)
                    skipped_patients += 1

            logger.info("[CONCEPT THREAD] Concept chunk extraction complete")

        if concept_extractor:
            logger.info("[CONCEPT THREAD] Saving final concept data...")
            concept_extractor.save_to_csv()
            logger.info(f"[CONCEPT THREAD] SUCCESS: Concept data extraction and save complete ({concept_file_count} files)")
        else:
            logger.warning("[CONCEPT THREAD] WARNING: No concept files found in database")

        db_reader.disconnect()
        concept_count.put((concept_file_count, db_reader.skipped_files, skipped_patients, 0))

    except Exception as e:
        logger.error("[CONCEPT THREAD] FATAL ERROR: %s", type(e).__name__)
        concept_count.put((0, db_reader.skipped_files if db_reader else 0, skipped_patients, 1))

def _count_deepphe_json_outputs(database_url: str | None = None) -> tuple[int, int]:
    """Return counts for cancer and concept JSON outputs in the loaded files table."""
    conn = connect(database_url)
    try:
        cancer_count = fetchone_required(conn.execute(
            f"SELECT COUNT(*) FROM {table_ref('files', DEEPPHE_SCHEMA)} "
            "WHERE filename LIKE '%_Cancers.json'"
        ))[0]
        concept_count = fetchone_required(conn.execute(
            f"""
            SELECT COUNT(*)
            FROM {table_ref('files', DEEPPHE_SCHEMA)}
            WHERE filename LIKE '%_Concepts.json'
              AND filename NOT LIKE 'all_concepts_%'
            """
        ))[0]
    finally:
        conn.close()
    return int(cancer_count), int(concept_count)


def run_extraction(database_url: str | None, output_dir: Path) -> tuple[int, int]:
    """Extract cancer and concept CSV shards from a DeepPhe output PostgreSQL database."""
    database_url = get_database_url(database_url)
    output_dir = output_dir.resolve()

    expected_cancers, expected_concepts = _count_deepphe_json_outputs(database_url)
    if expected_cancers == 0 or expected_concepts == 0:
        raise ValueError(
            "DeepPhe output JSON files were not found in deepphe.files. "
            "Stage 3 requires filenames ending in *_Cancers.json and *_Concepts.json. "
            f"Found {expected_cancers} cancer file(s) and {expected_concepts} concept file(s)."
        )

    output_dir.mkdir(parents=True, exist_ok=True)

    logger.info("="*80)
    logger.info("CANCER AND CONCEPT DATA EXTRACTION - PARALLEL PROCESSING")
    logger.info("="*80)
    logger.info("Database: PostgreSQL")
    logger.info(f"Output directory: {output_dir}")
    logger.info("Processing mode: 2 parallel threads (cancer + concepts)")
    logger.info("="*80)

    cancer_count: queue.Queue[tuple[int, int, int, int]] = queue.Queue()
    concept_count: queue.Queue[tuple[int, int, int, int]] = queue.Queue()

    logger.info("\n" + "="*80)
    logger.info("STARTING PARALLEL PROCESSING THREADS")
    logger.info("="*80)

    cancer_thread = Thread(
        target=process_cancer_data,
        args=(database_url, output_dir, cancer_count),
        name="CancerThread",
        daemon=False
    )

    concept_thread = Thread(
        target=process_concept_data,
        args=(database_url, output_dir, concept_count),
        name="ConceptThread",
        daemon=False
    )

    logger.info("[MAIN] Starting cancer processing thread...")
    cancer_thread.start()
    logger.info("[MAIN] Starting concept processing thread...")
    concept_thread.start()

    logger.info("\n" + "="*80)
    logger.info("WAITING FOR THREADS TO COMPLETE")
    logger.info("="*80)

    cancer_thread.join()
    logger.info("[MAIN] Cancer thread completed")

    concept_thread.join()
    logger.info("[MAIN] Concept thread completed")

    cancer_file_count, c_files, c_patients, c_failed = cancer_count.get()
    concept_file_count, k_files, k_patients, k_failed = concept_count.get()

    if c_files or c_patients or c_failed or k_files or k_patients or k_failed:
        raise ExtractionError(
            "Stage 3 extraction skipped data: "
            f"cancer files skipped {c_files}, cancer patients skipped {c_patients}, "
            f"cancer thread failures {c_failed}; "
            f"concept files skipped {k_files}, concept patients skipped {k_patients}, "
            f"concept thread failures {k_failed}."
        )

    if cancer_file_count == 0 or concept_file_count == 0:
        raise RuntimeError(
            "Extraction did not process the required DeepPhe JSON outputs. "
            f"Processed {cancer_file_count} cancer file(s) and {concept_file_count} concept file(s)."
        )

    logger.info("\n" + "="*80)
    logger.info("EXTRACTION SUMMARY")
    logger.info("="*80)
    logger.info(f"Cancer files processed: {cancer_file_count}")
    logger.info(f"Concept files processed: {concept_file_count}")
    logger.info("\nOutput Files Created (organized by type):")
    logger.info(f"  {output_dir}/")
    logger.info("    extracted_tumors/")
    logger.info("      extracted_tumors_1.csv, extracted_tumors_2.csv, etc.")
    logger.info("    extracted_attributes/")
    logger.info("      extracted_attributes_1.csv, extracted_attributes_2.csv, etc.")
    logger.info("    extracted_cancers/")
    logger.info("      extracted_cancers_1.csv, extracted_cancers_2.csv, etc.")
    logger.info("    extracted_concepts/")
    logger.info("      extracted_concepts_1.csv, extracted_concepts_2.csv, etc.")
    logger.info("  (Each file contains data for up to 1000 patients)")

    logger.info("\n" + "="*80)
    logger.info("EXTRACTION COMPLETED SUCCESSFULLY")
    logger.info("="*80)
    return cancer_file_count, concept_file_count


def main() -> int:
    """CLI entry point."""
    import argparse

    from dphe_db_pipeline.paths import DEFAULT_EXTRACTION_DATA_DIR

    parser = argparse.ArgumentParser(
        description="Extract cancer and concept data from DeepPhe PostgreSQL tables."
    )
    parser.add_argument("--database-url", default=None, help="PostgreSQL DATABASE_URL.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_EXTRACTION_DATA_DIR,
        help=f"Directory for extracted CSV shards (default: {DEFAULT_EXTRACTION_DATA_DIR}).",
    )
    args = parser.parse_args()

    try:
        run_extraction(args.database_url, args.output_dir)
    except Exception as e:
        logger.error("FATAL ERROR: %s", type(e).__name__)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
