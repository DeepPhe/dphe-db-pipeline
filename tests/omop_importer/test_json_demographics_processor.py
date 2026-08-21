import json
import os
import tempfile
import unittest

from dphe_db_pipeline.omop_importer.source.json_demographics_processor import run_json_import
from dphe_db_pipeline.postgres import (
    DEFAULT_DATABASE_URL,
    connect,
    get_database_url,
    reset_application_schemas,
)


class JsonDemographicsProcessorTests(unittest.TestCase):
    def run_import(self, payload_or_path):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        database_url = get_database_url(os.getenv("DPHE_TEST_DATABASE_URL") or DEFAULT_DATABASE_URL)
        try:
            conn = connect(database_url)
            reset_application_schemas(conn, allow_unsafe=True)
        except Exception as exc:
            raise unittest.SkipTest(f"PostgreSQL test database is not available: {exc}") from exc
        self.addCleanup(conn.close)
        cur = conn.cursor()

        if isinstance(payload_or_path, str):
            json_path = payload_or_path
        else:
            json_path = os.path.join(temp_dir.name, "patients.json")
            with open(json_path, "w", encoding="utf-8") as handle:
                json.dump(payload_or_path, handle)

        run_json_import(json_path, conn, cur)
        return conn, cur, temp_dir.name

    def test_json_import_normalizes_and_upserts(self) -> None:
        payload = {
            "patients": [
                {
                    "PatientID": "p1",
                    "Gender": "female",
                    "Race": "white",
                    "DateOfBirth": "04-01-1960",
                    "CancerType": "BreastCancer",
                    "AgeAtDiagnosis": 50,
                },
                {
                    "PatientID": "p2",
                    "Gender": "male",
                    "Race": "black",
                    "DateOfBirth": "unknown",
                    "CancerType": "Melanoma",
                    "AgeAtDiagnosis": "61",
                },
                {
                    "PatientID": "p1",
                    "Gender": "female",
                    "Race": "white",
                    "DateOfBirth": "04-01-1960",
                    "CancerType": "OvarianCancer",
                    "AgeAtDiagnosis": 51,
                },
            ]
        }

        _, cur, _ = self.run_import(payload)

        cur.execute(
            "SELECT person_id, gender, race, date_of_birth FROM lookup.calculated_patient_data ORDER BY person_id"
        )
        self.assertEqual(
            [(pid, gender, race, str(dob) if dob is not None else None) for pid, gender, race, dob in cur.fetchall()],
            [
                ("p1", "female", "white", "1960-04-01"),
                ("p2", "male", "black", None),
            ],
        )

        cur.execute(
            "SELECT person_id, cancer, age_at_dx FROM lookup.calculated_dx_data ORDER BY person_id"
        )
        self.assertEqual(cur.fetchall(), [("p1", "O", 51), ("p2", "M", 61)])

    def test_directory_ingestion_reads_multiple_json_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            payload_a = {"patients": [{"PatientID": "p1", "Gender": "female", "CancerType": "B"}]}
            payload_b = {"patients": [{"PatientID": "p2", "Gender": "male", "CancerType": "Melanoma"}]}
            with open(os.path.join(tmp_dir, "a.json"), "w", encoding="utf-8") as handle:
                json.dump(payload_a, handle)
            with open(os.path.join(tmp_dir, "b.json"), "w", encoding="utf-8") as handle:
                json.dump(payload_b, handle)
            with open(os.path.join(tmp_dir, "ignore.txt"), "w", encoding="utf-8") as handle:
                handle.write("ignore me")

            conn, cur, _ = self.run_import(tmp_dir)

            cur.execute("SELECT person_id, cancer FROM lookup.calculated_dx_data ORDER BY person_id")
            self.assertEqual(cur.fetchall(), [("p1", "B"), ("p2", "M")])

    def test_top_level_patient_array_is_accepted(self) -> None:
        payload = [
            {
                "PatientID": "p1",
                "Gender": "female",
                "CancerType": "BreastCancer",
                "AgeAtDiagnosis": 50,
            }
        ]

        _, cur, _ = self.run_import(payload)

        cur.execute("SELECT person_id, gender FROM lookup.calculated_patient_data")
        self.assertEqual(cur.fetchall(), [("p1", "female")])
        cur.execute("SELECT person_id, cancer, age_at_dx FROM lookup.calculated_dx_data")
        self.assertEqual(cur.fetchall(), [("p1", "B", 50)])

    def test_invalid_and_unknown_values_become_null_and_missing_ids_are_skipped(self) -> None:
        payload = {
            "patients": [
                {
                    "PatientID": "p1",
                    "DateOfBirth": "not-a-date",
                    "CancerType": "UnknownCancer",
                    "AgeAtDiagnosis": -1,
                    "Ethnicity": "Hispanic",
                },
                {
                    "PatientID": "p2",
                    "DateOfBirth": "1965-12-31",
                    "AgeAtDiagnosis": "n/a",
                    "CancerType": "  melanoma  ",
                },
                {
                    "Gender": "female"
                },
                "not-a-dict",
            ]
        }

        _, cur, _ = self.run_import(payload)

        cur.execute(
            "SELECT person_id, ethnicity, date_of_birth FROM lookup.calculated_patient_data ORDER BY person_id"
        )
        self.assertEqual(
            [(pid, eth, str(dob) if dob is not None else None) for pid, eth, dob in cur.fetchall()],
            [
                ("p1", "Hispanic", None),
                ("p2", None, "1965-12-31"),
            ],
        )

        cur.execute(
            "SELECT person_id, cancer, age_at_dx FROM lookup.calculated_dx_data ORDER BY person_id"
        )
        self.assertEqual(cur.fetchall(), [("p1", None, None), ("p2", "M", None)])

    def test_missing_json_source_path_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            conn = connect(get_database_url(os.getenv("DPHE_TEST_DATABASE_URL") or DEFAULT_DATABASE_URL))
            reset_application_schemas(conn, allow_unsafe=True)
            cur = conn.cursor()
            with self.assertRaises(FileNotFoundError):
                run_json_import(os.path.join(tmp_dir, "missing.json"), conn, cur)
            conn.close()

    def test_invalid_patients_shape_raises(self) -> None:
        payload = {"patients": {"PatientID": "p1"}}
        with tempfile.TemporaryDirectory() as tmp_dir:
            json_path = os.path.join(tmp_dir, "patients.json")
            with open(json_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)

            conn = connect(get_database_url(os.getenv("DPHE_TEST_DATABASE_URL") or DEFAULT_DATABASE_URL))
            reset_application_schemas(conn, allow_unsafe=True)
            cur = conn.cursor()
            with self.assertRaises(ValueError):
                run_json_import(json_path, conn, cur)
            conn.close()


if __name__ == "__main__":
    unittest.main()
