#!/usr/bin/env python3
"""Regression tests for keeping attribute `value` and `level` across the pipeline."""

import csv
import importlib.util
from pathlib import Path

import pytest


def _load_module(relative_path: str, module_name: str):
    """Load a Python module from a repository-relative path."""
    repo_root = Path(__file__).resolve().parent.parent
    module_path = repo_root / relative_path
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load module from {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_parse_attributes_groups_by_value(tmp_path):
    """Rows differing only by `value` should become separate grouped attributes."""
    parser_module = _load_module(
        "src/dphe_db_pipeline/extractor/parsers/parse_attributes_by_group.py",
        "parse_attributes_by_group_for_test",
    )

    input_csv = tmp_path / "extracted_attributes_1.csv"
    with open(input_csv, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "patient_id",
                "attribute_name",
                "level",
                "value",
                "classUri",
                "negated",
                "uncertain",
                "historic",
            ],
        )
        writer.writeheader()
        writer.writerow(
            {
                "patient_id": "p1",
                "attribute_name": "Course",
                "level": "cancer",
                "value": "",
                "classUri": "BulkyDisease",
                "negated": "False",
                "uncertain": "False",
                "historic": "False",
            }
        )
        writer.writerow(
            {
                "patient_id": "p2",
                "attribute_name": "Course",
                "level": "cancer",
                "value": "Bulky Disease",
                "classUri": "BulkyDisease",
                "negated": "False",
                "uncertain": "False",
                "historic": "False",
            }
        )

    grouped = parser_module.parse_attributes_csv_files(tmp_path)

    assert grouped == {
        ("Course", "cancer", "BulkyDisease", "", False, False, False): {"p1"},
        ("Course", "cancer", "BulkyDisease", "Bulky Disease", False, False, False): {"p2"},
    }

    grouped_csv = tmp_path / "attributes_by_group.csv"
    parser_module.export_to_csv(grouped, grouped_csv)
    with open(grouped_csv, encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames is not None
        assert reader.fieldnames[:4] == ["attribute_name", "level", "classUri", "value"]
        assert [row["value"] for row in reader] == ["", "Bulky Disease"]


def _write_grade_rows(path: Path, levels_by_patient: list[tuple[str, str]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["patient_id", "level", "attribute_name", "classUri", "value"]
            + ["negated", "uncertain", "historic"]
        )
        for patient_id, level in levels_by_patient:
            writer.writerow([patient_id, level, "Grade", "Grade3", "G3", "False", "False", "False"])


def test_parse_attributes_keeps_cancer_and_tumor_values_apart(tmp_path):
    """The same value given to a cancer and to a tumor is two groups, each with its own patients."""
    parser_module = _load_module(
        "src/dphe_db_pipeline/extractor/parsers/parse_attributes_by_group.py",
        "parse_attributes_by_group_for_level_test",
    )
    _write_grade_rows(
        tmp_path / "extracted_attributes_1.csv",
        [("p1", "cancer"), ("p1", "tumor"), ("p2", "cancer"), ("p3", "tumor"), ("p3", "tumor")],
    )

    assert parser_module.parse_attributes_csv_files(tmp_path) == {
        ("Grade", "cancer", "Grade3", "G3", False, False, False): {"p1", "p2"},
        ("Grade", "tumor", "Grade3", "G3", False, False, False): {"p1", "p3"},
    }


@pytest.mark.parametrize("level", ["", "Tumor", "lesion"])
def test_parse_attributes_refuses_an_unknown_level(tmp_path, level):
    parser_module = _load_module(
        "src/dphe_db_pipeline/extractor/parsers/parse_attributes_by_group.py",
        "parse_attributes_by_group_for_bad_level_test",
    )
    _write_grade_rows(tmp_path / "extracted_attributes_1.csv", [("p1", level)])

    with pytest.raises(ValueError, match="level must be one of cancer, tumor"):
        parser_module.parse_attributes_csv_files(tmp_path)


@pytest.mark.parametrize(
    ("value_fields", "expected"),
    [
        ({"value": "Positive"}, "Positive"),
        ({"value": "+;positive"}, "+;positive"),
        ({"value": " Mixed Case "}, " Mixed Case "),
        ({"value": ""}, ""),
        ({"value": None}, ""),
        ({}, ""),
    ],
)
def test_extractor_emits_value_verbatim(tmp_path, value_fields, expected):
    """CancerDataExtractor attribute output keeps `value` exactly as emitted."""
    extractor_module = _load_module(
        "src/dphe_db_pipeline/extractor/extractors/extract_cancers_data.py",
        "extract_cancers_data_for_test",
    )

    extractor = extractor_module.CancerDataExtractor(tmp_path, patients_per_file=1)
    extractor.patient_order = ["p1"]
    extractor.patient_set = {"p1"}

    extractor._extract_attribute(
        attr={
            "name": "Course",
            "id": "attr-1",
            "values": [
                {
                    **value_fields,
                    "classUri": "BulkyDisease",
                    "id": "value-1",
                    "negated": False,
                    "uncertain": False,
                    "historic": False,
                    "confidence": 42,
                }
            ],
        },
        patient_id="p1",
        cancer_idx=0,
        tumor_idx=0,
        level="tumor",
        attr_idx=0,
    )

    assert len(extractor.attributes_data) == 1
    assert extractor.attributes_data[0]["value"] == expected

    extractor._write_csv_files()

    output_csv = tmp_path / "extracted_attributes" / "extracted_attributes_1.csv"
    assert output_csv.exists()

    with open(output_csv, encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames is not None
        assert [row["value"] for row in reader] == [expected]


def test_importer_attributes_table_keeps_value(tmp_path, pg_database_url: str):
    """Importer should store `value` verbatim, with an empty CSV cell as ''."""
    importer_module = _load_module(
        "src/dphe_db_pipeline/extractor/import_parsed_data.py",
        "import_parsed_data_for_test",
    )

    csv_path = tmp_path / "attributes_by_group.csv"

    with open(csv_path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "attribute_name",
                "level",
                "classUri",
                "value",
                "negated",
                "uncertain",
                "historic",
                "num_patients",
                "patient_ids",
            ],
        )
        writer.writeheader()
        for value in ("Positive", ""):
            writer.writerow(
                {
                    "attribute_name": "Course",
                    "level": "tumor",
                    "classUri": "BulkyDisease",
                    "value": value,
                    "negated": "False",
                    "uncertain": "False",
                    "historic": "True",
                    "num_patients": "1",
                    "patient_ids": "9999999999",
                }
            )

    importer = importer_module.DatabaseImporter(pg_database_url)
    assert importer.connect() is True
    try:
        assert importer.create_and_import_attributes(csv_path) is True

        cursor = importer.conn.cursor()
        columns = [
            row[0]
            for row in cursor.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'deepphe'
                  AND table_name = 'attributes_by_group'
                ORDER BY ordinal_position
                """
            )
        ]
        assert columns.index("value") == columns.index("classuri") + 1

        rows = cursor.execute(
            "SELECT attribute_name, level, classUri, value, num_patients "
            "FROM deepphe.attributes_by_group ORDER BY id"
        ).fetchall()
        assert rows == [
            ("Course", "tumor", "BulkyDisease", "Positive", 1),
            ("Course", "tumor", "BulkyDisease", "", 1),
        ]
    finally:
        importer.disconnect()


def test_importer_creates_empty_attributes_table_when_csv_has_no_rows(
    tmp_path, pg_database_url: str
):
    """dphe-data-api refuses to start without attributes_by_group, even when it is empty."""
    importer_module = _load_module(
        "src/dphe_db_pipeline/extractor/import_parsed_data.py",
        "import_parsed_data_for_empty_test",
    )
    csv_path = tmp_path / "attributes_by_group.csv"
    csv_path.write_text(
        "attribute_name,level,classUri,value,negated,uncertain,historic,num_patients,patient_ids\n",
        encoding="utf-8",
    )

    importer = importer_module.DatabaseImporter(pg_database_url)
    assert importer.connect() is True
    try:
        assert importer.create_and_import_attributes(csv_path) is True
        assert importer.conn.execute("SELECT COUNT(*) FROM deepphe.attributes_by_group").fetchone() == (0,)
    finally:
        importer.disconnect()


def test_importer_creates_empty_attributes_table_when_csv_is_absent(pg_database_url: str):
    importer_module = _load_module(
        "src/dphe_db_pipeline/extractor/import_parsed_data.py",
        "import_parsed_data_for_absent_test",
    )
    importer = importer_module.DatabaseImporter(pg_database_url)
    assert importer.connect() is True
    try:
        assert importer._create_empty_attributes_table() is True
        assert importer.conn.execute("SELECT COUNT(*) FROM deepphe.attributes_by_group").fetchone() == (0,)
    finally:
        importer.disconnect()
