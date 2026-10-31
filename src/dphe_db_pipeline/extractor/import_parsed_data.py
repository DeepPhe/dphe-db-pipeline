#!/usr/bin/env python3
"""
Import parsed concept, attribute, cancer, and tumor data into PostgreSQL tables.

Reads from:
- output/extraction/data/concepts_by_group.csv
- output/extraction/data/attributes_by_group.csv
- output/extraction/data/cancers_by_group.csv
- output/extraction/data/tumors_by_group.csv

Creates tables:
- concepts_by_group
- attributes_by_group
- cancers_by_group
- tumors_by_group
- lookup_*_by_group bitmap summary tables derived from lookup.calculated_* sources
"""

import csv
import logging
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from dphe_db_pipeline.extractor.lookup_summary_tables import (
    LOOKUP_SUMMARY_TABLE_NAMES,
    LOOKUP_SUMMARY_TABLES,
)

BitMap: Any
try:
    from pyroaring import BitMap

    BITMAP_AVAILABLE = True
except ImportError:
    BITMAP_AVAILABLE = False
    BitMap = None

# Increase CSV field size limit to handle very large patient_ids fields
csv.field_size_limit(int(1e8))  # 100 MB limit

logger = logging.getLogger(__name__)


class DatabaseImporter:
    """Import CSV data into PostgreSQL."""

    def __init__(self, database_url: str | None = None):
        """
        Initialize database importer.

        Args:
            database_url: PostgreSQL database URL
        """
        from dphe_db_pipeline.postgres import get_database_url

        self.database_url = get_database_url(database_url)
        self.conn: Any | None = None
        self.patient_id_map: dict[str, int] = {}  # Maps patient_id (string) -> sequential_id (int)
        self.next_sequential_id = 0

    def connect(self) -> bool:
        """
        Connect to the database.

        Returns:
            True if connection successful, False otherwise
        """
        try:
            from dphe_db_pipeline.postgres import connect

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

    def _get_or_create_sequential_id(self, patient_id: str) -> int:
        """
        Get or create a sequential 32-bit ID for a patient ID.

        Args:
            patient_id: Original patient ID (may be large integer as string)

        Returns:
            Sequential integer ID (0-based)
        """
        if patient_id not in self.patient_id_map:
            self.patient_id_map[patient_id] = self.next_sequential_id
            self.next_sequential_id += 1
        return self.patient_id_map[patient_id]

    def _create_patient_bitmap(self, patient_ids_str: str) -> bytes:
        """
        Convert comma-separated patient IDs to serialized RoaringBitmap.

        Uses sequential IDs (0, 1, 2, ...) instead of original patient IDs
        to avoid uint32 overflow issues.

        Args:
            patient_ids_str: Comma-separated patient ID string

        Returns:
            Serialized bitmap bytes, or empty bytes if bitmap not available
        """
        if not BITMAP_AVAILABLE:
            # Fallback: return empty bytes if library not available
            return b""

        try:
            # Parse patient IDs from CSV string
            if not patient_ids_str or patient_ids_str.strip() == "":
                return BitMap().serialize()

            # Convert to sequential IDs
            patient_ids = [pid.strip() for pid in patient_ids_str.split(",") if pid.strip()]
            sequential_ids = [self._get_or_create_sequential_id(pid) for pid in patient_ids]

            # Create and serialize bitmap
            bitmap = BitMap(sequential_ids)
            return bitmap.serialize()
        except Exception as e:
            logger.warning("Failed to create bitmap: %s", type(e).__name__)
            return b""

    def _create_patient_id_mapping_table(self) -> bool:
        """
        Create patient_id_mapping table to store the mapping between
        original patient IDs and sequential IDs used in bitmaps.

        Returns:
            True if successful, False otherwise
        """
        if not self.conn:
            logger.error("Database not connected")
            return False

        try:
            cursor = self.conn.cursor()

            # Drop and recreate mapping table
            cursor.execute("DROP TABLE IF EXISTS deepphe.patient_id_mapping")
            cursor.execute("""
                CREATE TABLE deepphe.patient_id_mapping (
                    sequential_id INTEGER PRIMARY KEY,
                    patient_id TEXT NOT NULL UNIQUE
                )
            """)

            # Create index on patient_id for reverse lookups
            cursor.execute("""
                CREATE INDEX idx_patient_id ON deepphe.patient_id_mapping(patient_id)
            """)

            # Insert all mappings
            for patient_id, sequential_id in sorted(
                self.patient_id_map.items(), key=lambda x: x[1]
            ):
                cursor.execute(
                    """
                    INSERT INTO deepphe.patient_id_mapping (sequential_id, patient_id)
                    VALUES (%s, %s)
                """,
                    (sequential_id, patient_id),
                )

            self.conn.commit()
            logger.info(f"Created patient_id_mapping table with {len(self.patient_id_map)} entries")
            logger.info(f"  Sequential IDs range: 0 to {self.next_sequential_id - 1}")
            return True

        except Exception as e:
            logger.error("Failed to create patient_id_mapping table: %s", type(e).__name__)
            self.conn.rollback()
            return False
            logger.warning("Failed to create bitmap: %s", type(e).__name__)
            return b""

    @staticmethod
    def _table_exists(conn, table_name: str, schema: str | None = None) -> bool:
        """Return True when a table exists in PostgreSQL."""
        from dphe_db_pipeline.postgres import table_exists

        return table_exists(conn, table_name, schema=schema)

    @staticmethod
    def _normalize_label(value: Any, default: str = "Unknown") -> str:
        """Normalize a grouped label value."""
        if value is None:
            return default
        text = str(value).strip()
        return text if text else default

    def _create_lookup_summary_table(
        self,
        table_name: str,
        value_column: str,
        grouped_ids: dict[str, set[int]],
        sort_numeric: bool = False,
    ) -> int:
        """
        Create one lookup summary bitmap table from grouped sequential IDs.

        Returns:
            Number of rows inserted.
        """
        if not self.conn:
            logger.error("Database not connected")
            return 0

        cursor = self.conn.cursor()
        cursor.execute(f"DROP TABLE IF EXISTS deepphe.{table_name}")
        cursor.execute(
            f"""
            CREATE TABLE deepphe.{table_name} (
                id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                {value_column} TEXT NOT NULL,
                num_patients INTEGER NOT NULL,
                patient_bitmap bytea NOT NULL
            )
            """
        )
        cursor.execute(
            f"CREATE INDEX idx_{table_name}_{value_column} ON deepphe.{table_name}({value_column})"
        )

        def sort_key(item: tuple[str, set[int]]):
            value, _ = item
            if not sort_numeric:
                return (1, value)
            try:
                return (0, float(value))
            except (TypeError, ValueError):
                return (1, value)

        inserted = 0
        for value, seq_ids in sorted(grouped_ids.items(), key=sort_key):
            if not seq_ids:
                continue
            if BITMAP_AVAILABLE:
                bitmap_blob = BitMap(seq_ids).serialize()
            else:
                bitmap_blob = b""

            cursor.execute(
                f"""
                INSERT INTO deepphe.{table_name} ({value_column}, num_patients, patient_bitmap)
                VALUES (%s, %s, %s)
                """,
                (value, len(seq_ids), bitmap_blob),
            )
            inserted += 1

        return inserted

    def create_and_import_lookup_summary_tables(self) -> bool:
        """
        Build lookup summary bitmap tables in deepphe using lookup.calculated_* source tables.

        Returns:
            True if successful or skipped due missing source tables; False on failure.
        """
        if not self.conn:
            logger.error("Database not connected")
            return False

        try:
            if not self._table_exists(
                self.conn, "calculated_patient_data", "lookup"
            ) or not self._table_exists(self.conn, "calculated_dx_data", "lookup"):
                logger.warning("Calculated lookup source tables missing; creating them empty.")
                from dphe_db_pipeline.omop import create_lookup_tables

                create_lookup_tables(self.conn)

            if not self.patient_id_map:
                logger.warning(
                    "patient_id_map is empty; lookup summary tables will be empty or skipped."
                )

            gender_groups: defaultdict[str, set[int]] = defaultdict(set)
            race_groups: defaultdict[str, set[int]] = defaultdict(set)
            ethnicity_groups: defaultdict[str, set[int]] = defaultdict(set)
            age_groups: defaultdict[str, set[int]] = defaultdict(set)
            cancer_groups: defaultdict[str, set[int]] = defaultdict(set)

            patient_rows = self.conn.execute(
                "SELECT person_id, gender, race, ethnicity FROM lookup.calculated_patient_data WHERE person_id IS NOT NULL"
            )
            for person_id, gender, race, ethnicity in patient_rows:
                seq_id = self.patient_id_map.get(str(person_id))
                if seq_id is None:
                    continue
                gender_groups[self._normalize_label(gender)].add(seq_id)
                race_groups[self._normalize_label(race)].add(seq_id)
                ethnicity_groups[self._normalize_label(ethnicity)].add(seq_id)

            dx_rows = self.conn.execute(
                "SELECT person_id, age_at_dx, cancer FROM lookup.calculated_dx_data WHERE person_id IS NOT NULL"
            )
            for person_id, age_at_dx, cancer in dx_rows:
                seq_id = self.patient_id_map.get(str(person_id))
                if seq_id is None:
                    continue
                if age_at_dx is not None and str(age_at_dx).strip() != "":
                    age_groups[str(age_at_dx).strip()].add(seq_id)
                if cancer is not None and str(cancer).strip() != "":
                    cancer_groups[str(cancer).strip()].add(seq_id)

            age_count = self._create_lookup_summary_table(
                LOOKUP_SUMMARY_TABLES["age_at_dx"][0],
                "age_at_dx",
                age_groups,
                sort_numeric=True,
            )
            gender_count = self._create_lookup_summary_table(
                LOOKUP_SUMMARY_TABLES["gender"][0],
                "gender",
                gender_groups,
            )
            race_count = self._create_lookup_summary_table(
                LOOKUP_SUMMARY_TABLES["race"][0],
                "race",
                race_groups,
            )
            ethnicity_count = self._create_lookup_summary_table(
                LOOKUP_SUMMARY_TABLES["ethnicity"][0],
                "ethnicity",
                ethnicity_groups,
            )
            cancer_count = self._create_lookup_summary_table(
                LOOKUP_SUMMARY_TABLES["cancer"][0],
                "cancer",
                cancer_groups,
            )

            self.conn.commit()
            logger.info("Created lookup summary bitmap tables:")
            logger.info("  %s: %d row(s)", LOOKUP_SUMMARY_TABLES["age_at_dx"][0], age_count)
            logger.info("  %s: %d row(s)", LOOKUP_SUMMARY_TABLES["gender"][0], gender_count)
            logger.info("  %s: %d row(s)", LOOKUP_SUMMARY_TABLES["race"][0], race_count)
            logger.info("  %s: %d row(s)", LOOKUP_SUMMARY_TABLES["ethnicity"][0], ethnicity_count)
            logger.info("  %s: %d row(s)", LOOKUP_SUMMARY_TABLES["cancer"][0], cancer_count)
            return True
        except Exception as e:
            logger.error("Failed to create lookup summary bitmap tables: %s", type(e).__name__)
            self.conn.rollback()
            return False

    def drop_all_tables(self) -> bool:
        """
        Drop all existing *_by_group tables and patient_id_mapping.

        Returns:
            True if successful, False otherwise
        """
        if not self.conn:
            logger.error("Database not connected")
            return False

        try:
            cursor = self.conn.cursor()
            tables = [
                "patient_id_mapping",
                "concepts_by_group",
                "attributes_by_group",
                "cancers_by_group",
                "tumors_by_group",
                *LOOKUP_SUMMARY_TABLE_NAMES,
            ]

            logger.info("Dropping existing tables...")
            for table in tables:
                cursor.execute(f"DROP TABLE IF EXISTS deepphe.{table}")
                logger.info(f"  Dropped {table}")

            self.conn.commit()
            logger.info("All existing tables dropped successfully\n")
            return True

        except Exception as e:
            logger.error("Failed to drop tables: %s", type(e).__name__)
            self.conn.rollback()
            return False

    def read_csv(self, csv_path: Path) -> list[dict[str, Any]]:
        """
        Read CSV file into list of dictionaries.

        Args:
            csv_path: Path to CSV file

        Returns:
            List of dictionaries with CSV data
        """
        data = []
        try:
            with open(csv_path, encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    data.append(row)
            logger.info(f"Read {len(data)} rows from {csv_path.name}")
            return data
        except Exception as e:
            logger.error("Failed to read %s: %s", csv_path.name, type(e).__name__)
            return []

    def create_and_import_concepts(self, csv_path: Path) -> bool:
        """
        Create concepts_by_group table and import data.

        Args:
            csv_path: Path to concepts_by_group.csv

        Returns:
            True if successful, False otherwise
        """
        if not self.conn:
            logger.error("Database not connected")
            return False

        try:
            cursor = self.conn.cursor()

            # Create table with bitmap column
            cursor.execute("""
                CREATE TABLE deepphe.concepts_by_group (
                    id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    dpheGroup TEXT NOT NULL,
                    classUri TEXT NOT NULL,
                    negated BOOLEAN NOT NULL,
                    num_patients INTEGER NOT NULL,
                    patient_bitmap bytea NOT NULL
                )
            """)

            # Create indexes for common queries
            cursor.execute("""
                CREATE INDEX idx_concepts_dpheGroup ON deepphe.concepts_by_group(dpheGroup)
            """)
            cursor.execute("""
                CREATE INDEX idx_concepts_classUri ON deepphe.concepts_by_group(classUri)
            """)
            cursor.execute("""
                CREATE INDEX idx_concepts_negated ON deepphe.concepts_by_group(negated)
            """)

            # Read CSV data
            data = self.read_csv(csv_path)
            if not data:
                return False

            # Insert data with bitmaps
            for row in data:
                patient_ids_str = row.get("patient_ids", "")
                bitmap_bytes = self._create_patient_bitmap(patient_ids_str)

                cursor.execute(
                    """
                    INSERT INTO deepphe.concepts_by_group
                    (dpheGroup, classUri, negated, num_patients, patient_bitmap)
                    VALUES (%s, %s, %s, %s, %s)
                """,
                    (
                        row.get("dpheGroup", ""),
                        row.get("classUri", ""),
                        row.get("negated", "false").lower() == "true",
                        int(row.get("num_patients", 0)),
                        bitmap_bytes,
                    ),
                )

            self.conn.commit()
            logger.info(f"Successfully imported {len(data)} records into concepts_by_group table")
            return True

        except Exception as e:
            logger.error("Failed to import concepts data: %s", type(e).__name__)
            self.conn.rollback()
            return False

    def _create_attributes_table(self, cursor) -> None:
        """Create attributes_by_group (bitmap column) and its indexes."""
        cursor.execute("""
            CREATE TABLE deepphe.attributes_by_group (
                id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                attribute_name TEXT NOT NULL,
                classUri TEXT NOT NULL,
                negated BOOLEAN NOT NULL,
                uncertain BOOLEAN NOT NULL,
                historic BOOLEAN NOT NULL,
                num_patients INTEGER NOT NULL,
                patient_bitmap bytea NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX idx_attributes_name ON deepphe.attributes_by_group(attribute_name)"
        )
        cursor.execute(
            "CREATE INDEX idx_attributes_classUri ON deepphe.attributes_by_group(classUri)"
        )
        cursor.execute(
            "CREATE INDEX idx_attributes_modifiers "
            "ON deepphe.attributes_by_group(negated, uncertain, historic)"
        )

    def _create_empty_attributes_table(self) -> bool:
        if not self.conn:
            logger.error("Database not connected")
            return False
        try:
            self._create_attributes_table(self.conn.cursor())
            self.conn.commit()
            return True
        except Exception as e:
            logger.error("Failed to create empty attributes_by_group: %s", type(e).__name__)
            self.conn.rollback()
            return False

    def create_and_import_attributes(self, csv_path: Path) -> bool:
        """
        Create attributes_by_group table and import data.

        Args:
            csv_path: Path to attributes_by_group.csv

        Returns:
            True if successful, False otherwise
        """
        if not self.conn:
            logger.error("Database not connected")
            return False

        try:
            cursor = self.conn.cursor()

            self._create_attributes_table(cursor)

            # Read CSV data
            data = self.read_csv(csv_path)
            if not data:
                # An empty extraction is valid, but dphe-data-api refuses to start without
                # this table, so keep the empty table instead of rolling it back.
                self.conn.commit()
                logger.warning("attributes_by_group.csv has no rows; created an empty table")
                return True

            # Insert data with bitmaps
            for row in data:
                patient_ids_str = row.get("patient_ids", "")
                bitmap_bytes = self._create_patient_bitmap(patient_ids_str)

                cursor.execute(
                    """
                    INSERT INTO deepphe.attributes_by_group
                    (attribute_name, classUri, negated, uncertain, historic, num_patients, patient_bitmap)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                    (
                        row.get("attribute_name", ""),
                        row.get("classUri", ""),
                        row.get("negated", "false").lower() == "true",
                        row.get("uncertain", "false").lower() == "true",
                        row.get("historic", "false").lower() == "true",
                        int(row.get("num_patients", 0)),
                        bitmap_bytes,
                    ),
                )

            self.conn.commit()
            logger.info(f"Successfully imported {len(data)} records into attributes_by_group table")
            return True

        except Exception as e:
            logger.error("Failed to import attributes data: %s", type(e).__name__)
            self.conn.rollback()
            return False

    def create_and_import_cancers(self, csv_path: Path) -> bool:
        """
        Create cancers_by_group table and import data.

        Args:
            csv_path: Path to cancers_by_group.csv

        Returns:
            True if successful, False otherwise
        """
        if not self.conn:
            logger.error("Database not connected")
            return False

        try:
            cursor = self.conn.cursor()

            # Create table with bitmap column
            cursor.execute("""
                CREATE TABLE deepphe.cancers_by_group (
                    id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    classUri TEXT NOT NULL,
                    negated BOOLEAN NOT NULL,
                    uncertain BOOLEAN NOT NULL,
                    historic BOOLEAN NOT NULL,
                    num_patients INTEGER NOT NULL,
                    patient_bitmap bytea NOT NULL
                )
            """)

            # Create indexes for common queries
            cursor.execute("""
                CREATE INDEX idx_cancers_classUri ON deepphe.cancers_by_group(classUri)
            """)
            cursor.execute("""
                CREATE INDEX idx_cancers_modifiers ON deepphe.cancers_by_group(negated, uncertain, historic)
            """)

            # Read CSV data
            data = self.read_csv(csv_path)
            if not data:
                return False

            # Insert data with bitmaps
            for row in data:
                patient_ids_str = row.get("patient_ids", "")
                bitmap_bytes = self._create_patient_bitmap(patient_ids_str)

                cursor.execute(
                    """
                    INSERT INTO deepphe.cancers_by_group
                    (classUri, negated, uncertain, historic, num_patients, patient_bitmap)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """,
                    (
                        row.get("classUri", ""),
                        row.get("negated", "false").lower() == "true",
                        row.get("uncertain", "false").lower() == "true",
                        row.get("historic", "false").lower() == "true",
                        int(row.get("num_patients", 0)),
                        bitmap_bytes,
                    ),
                )

            self.conn.commit()
            logger.info(f"Successfully imported {len(data)} records into cancers_by_group table")
            return True

        except Exception as e:
            logger.error("Failed to import cancers data: %s", type(e).__name__)
            self.conn.rollback()
            return False

    def create_and_import_tumors(self, csv_path: Path) -> bool:
        """
        Create tumors_by_group table and import data.

        Args:
            csv_path: Path to tumors_by_group.csv

        Returns:
            True if successful, False otherwise
        """
        if not self.conn:
            logger.error("Database not connected")
            return False

        try:
            cursor = self.conn.cursor()

            # Create table with bitmap column
            cursor.execute("""
                CREATE TABLE deepphe.tumors_by_group (
                    id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    classUri TEXT NOT NULL,
                    negated BOOLEAN NOT NULL,
                    uncertain BOOLEAN NOT NULL,
                    historic BOOLEAN NOT NULL,
                    num_patients INTEGER NOT NULL,
                    patient_bitmap bytea NOT NULL
                )
            """)

            # Create indexes for common queries
            cursor.execute("""
                CREATE INDEX idx_tumors_classUri ON deepphe.tumors_by_group(classUri)
            """)
            cursor.execute("""
                CREATE INDEX idx_tumors_modifiers ON deepphe.tumors_by_group(negated, uncertain, historic)
            """)

            # Read CSV data
            data = self.read_csv(csv_path)
            if not data:
                return False

            # Insert data with bitmaps
            for row in data:
                patient_ids_str = row.get("patient_ids", "")
                bitmap_bytes = self._create_patient_bitmap(patient_ids_str)

                cursor.execute(
                    """
                    INSERT INTO deepphe.tumors_by_group
                    (classUri, negated, uncertain, historic, num_patients, patient_bitmap)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """,
                    (
                        row.get("classUri", ""),
                        row.get("negated", "false").lower() == "true",
                        row.get("uncertain", "false").lower() == "true",
                        row.get("historic", "false").lower() == "true",
                        int(row.get("num_patients", 0)),
                        bitmap_bytes,
                    ),
                )

            self.conn.commit()
            logger.info(f"Successfully imported {len(data)} records into tumors_by_group table")
            return True

        except Exception as e:
            logger.error("Failed to import tumors data: %s", type(e).__name__)
            self.conn.rollback()
            return False

    def import_all(self, data_dir: Path) -> bool:
        """
        Import all four CSV files into database tables.

        Args:
            data_dir: Path to directory containing CSV files

        Returns:
            True if all imports successful, False otherwise
        """
        logger.info("=" * 80)
        logger.info("IMPORTING PARSED DATA INTO DATABASE (WITH BITMAP OPTIMIZATION)")
        logger.info("=" * 80)
        logger.info(f"Data directory: {data_dir}")
        logger.info(
            f"Bitmap support: {'Enabled' if BITMAP_AVAILABLE else 'Disabled (install pyroaring)'}\n"
        )

        if not BITMAP_AVAILABLE:
            logger.warning("pyroaring library not found. Install with: pip install pyroaring")
            logger.warning("Continuing with empty bitmaps...\n")

        csv_files = {
            "concepts": data_dir / "concepts_by_group.csv",
            "attributes": data_dir / "attributes_by_group.csv",
            "cancers": data_dir / "cancers_by_group.csv",
            "tumors": data_dir / "tumors_by_group.csv",
        }
        required_csv_names = {"concepts", "cancers", "tumors"}

        # Warn about missing CSVs but do not abort -- an empty extraction is valid.
        missing_names = [name for name, path in csv_files.items() if not path.exists()]
        present_files = {name: path for name, path in csv_files.items() if path.exists()}

        if missing_names:
            logger.warning(
                "The following CSV files are absent and will be skipped: %s",
                ", ".join(f"{n}_by_group.csv" for n in missing_names),
            )

        missing_required = sorted(required_csv_names.intersection(missing_names))
        if missing_required:
            logger.error(
                "Required CSV files are missing: %s",
                ", ".join(f"{n}_by_group.csv" for n in missing_required),
            )
            return False

        if not present_files:
            logger.error("No CSV files found in %s -- nothing to import.", data_dir)
            return False

        logger.info("Found %d/%d CSV file(s) to import", len(present_files), len(csv_files))
        logger.info("")

        # Drop all existing tables first
        if not self.drop_all_tables():
            return False

        # Import only the CSVs that exist
        results = {}

        if "concepts" in present_files:
            logger.info("Importing concepts_by_group.csv...")
            results["concepts"] = self.create_and_import_concepts(csv_files["concepts"])
            logger.info("")

        if "attributes" in present_files:
            logger.info("Importing attributes_by_group.csv...")
            results["attributes"] = self.create_and_import_attributes(csv_files["attributes"])
            logger.info("")
        else:
            # No attributes in the source: still create the table the API requires.
            logger.info("No attributes_by_group.csv; creating an empty attributes_by_group table")
            results["attributes"] = self._create_empty_attributes_table()
            logger.info("")

        if "cancers" in present_files:
            logger.info("Importing cancers_by_group.csv...")
            results["cancers"] = self.create_and_import_cancers(csv_files["cancers"])
            logger.info("")

        if "tumors" in present_files:
            logger.info("Importing tumors_by_group.csv...")
            results["tumors"] = self.create_and_import_tumors(csv_files["tumors"])
            logger.info("")

        # Create patient ID mapping table
        logger.info("Creating patient_id_mapping table...")
        mapping_success = self._create_patient_id_mapping_table()
        logger.info("")

        logger.info("Creating lookup summary bitmap tables...")
        lookup_summary_success = self.create_and_import_lookup_summary_tables()
        logger.info("")

        # Summary
        logger.info("=" * 80)
        logger.info("IMPORT SUMMARY")
        logger.info("=" * 80)
        skipped = len(missing_names)
        successful = sum(1 for v in results.values() if v)
        logger.info(
            f"Successfully imported: {successful}/{len(present_files)} tables (skipped {skipped})"
        )
        for name, success in results.items():
            status = "ok" if success else "FAILED"
            logger.info(f"  [{status}] {name}_by_group")
        for name in missing_names:
            logger.info(f"  [skip] {name}_by_group (no CSV)")

        mapping_status = "ok" if mapping_success else "FAILED"
        logger.info(
            f"  [{mapping_status}] patient_id_mapping ({len(self.patient_id_map)} patients)"
        )
        lookup_summary_status = "ok" if lookup_summary_success else "FAILED"
        logger.info(f"  [{lookup_summary_status}] lookup summary bitmap tables")
        logger.info("=" * 80)

        return (
            bool(results) and all(results.values()) and mapping_success and lookup_summary_success
        )


def run_import(
    database_url: str | None,
    data_dir: Path,
) -> bool:
    """Import grouped CSVs and lookup summary bitmap tables into PostgreSQL."""
    from dphe_db_pipeline.postgres import get_database_url

    data_dir = data_dir.resolve()
    database_url = get_database_url(database_url)

    if not data_dir.exists():
        logger.error("Data directory not found: %s", data_dir)
        return False

    importer = DatabaseImporter(database_url)

    if not importer.connect():
        return False

    try:
        return importer.import_all(data_dir)
    finally:
        importer.disconnect()


def main() -> bool:
    """Main entry point."""
    import argparse

    from dphe_db_pipeline.paths import DEFAULT_EXTRACTION_DATA_DIR

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - [%(levelname)-8s] - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    parser = argparse.ArgumentParser(description="Import parsed CSV data into PostgreSQL.")
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL DATABASE_URL.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_EXTRACTION_DATA_DIR,
        help=f"Directory containing extracted CSV files (default: {DEFAULT_EXTRACTION_DATA_DIR}).",
    )
    args = parser.parse_args()

    return run_import(args.database_url, args.data_dir)


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
