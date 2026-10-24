#!/usr/bin/env python3
"""
Script to extract patients grouped by cancer type from CALCULATED_DX_DATA table.

Queries the CALCULATED_DX_DATA table and returns all patients for each distinct CANCER value.
Exports summary bitmaps to output/extraction/data/lookup_age_at_dx_by_group.csv and
output/extraction/data/lookup_cancers_by_group.csv.
"""

import csv
from collections import defaultdict
from pathlib import Path

from dphe_db_pipeline.extractor.lookup_summary_tables import LOOKUP_SUMMARY_TABLES
from dphe_db_pipeline.postgres import connect, get_database_url, mask_database_url


def get_patients_by_cancer(database_url: str) -> dict[str, list[dict]]:
    """
    Query lookup.calculated_dx_data and group patients by cancer type.

    Args:
        database_url: PostgreSQL connection URL

    Returns:
        Dictionary mapping CANCER values to list of patient records
    """
    with connect(database_url) as conn:
        cursor = conn.execute(
            """
            SELECT person_id, code, vocab, cancer, date, age_at_dx
            FROM lookup.calculated_dx_data
            WHERE cancer IS NOT NULL
            ORDER BY cancer, person_id, date
            """
        )
        records = cursor.fetchall()

    # Group records by cancer type
    patients_by_cancer: dict[str, list[dict]] = {}
    for record in records:
        cancer = record[3]
        if cancer not in patients_by_cancer:
            patients_by_cancer[cancer] = []

        patients_by_cancer[cancer].append(
            {
                "PERSON_ID": record[0],
                "CODE": record[1],
                "VOCAB": record[2],
                "DATE": record[4],
                "AGE_AT_DX": record[5],
            }
        )

    return patients_by_cancer


def get_unique_patients_by_cancer(database_url: str) -> dict[str, list[str]]:
    """
    Get unique patients grouped by cancer type.

    Args:
        database_url: PostgreSQL connection URL

    Returns:
        Dictionary mapping CANCER values to list of unique PERSON_IDs
    """
    with connect(database_url) as conn:
        cursor = conn.execute(
            """
            SELECT cancer, array_agg(DISTINCT person_id ORDER BY person_id)
            FROM lookup.calculated_dx_data
            WHERE cancer IS NOT NULL
            GROUP BY cancer
            ORDER BY cancer
            """
        )
        return {str(row[0]): [str(person_id) for person_id in row[1]] for row in cursor.fetchall()}


def group_patients_by_age(patients: list[dict]) -> dict[str, set[str]]:
    """Group patients by their AGE_AT_DX value."""
    age_groups: defaultdict[str, set[str]] = defaultdict(set)

    for patient in patients:
        raw_age = patient.get("AGE_AT_DX")
        age_value = "UNKNOWN" if raw_age is None else str(raw_age)
        age_groups[age_value].add(str(patient["PERSON_ID"]))

    return dict(age_groups)


def aggregate_age_groups(patients_by_cancer: dict[str, list[dict]]) -> dict[str, set[str]]:
    """Aggregate age groups across all cancers."""
    all_patients = [
        patient for patient_list in patients_by_cancer.values() for patient in patient_list
    ]
    return group_patients_by_age(all_patients)


def aggregate_cancer_groups(patients_by_cancer: dict[str, list[dict]]) -> dict[str, set[str]]:
    """Aggregate unique patients by CANCER value."""
    cancer_groups: dict[str, set[str]] = {}
    for cancer, patients in patients_by_cancer.items():
        if cancer is None:
            continue
        if cancer not in cancer_groups:
            cancer_groups[cancer] = set()
        for patient in patients:
            cancer_groups[cancer].add(str(patient["PERSON_ID"]))
    return cancer_groups


def sort_age_groups(age_groups: dict[str, set[str]]):
    """Return age groups sorted numerically when possible, otherwise lexicographically."""

    def sort_key(item):
        age_value, _ = item
        try:
            return (0, float(age_value))
        except (TypeError, ValueError):
            return (1, age_value)

    return sorted(age_groups.items(), key=sort_key)


def sort_cancer_groups(cancer_groups: dict[str, set[str]]) -> list[tuple[str, set[str]]]:
    """Return cancer groups sorted lexicographically by cancer code/value."""
    return sorted(cancer_groups.items(), key=lambda item: item[0])


def export_age_groups_to_csv(age_groups: dict[str, set[str]], output_file: Path) -> None:
    """Export AGE_AT_DX groups to CSV with patient ID bitmap."""
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, "w", newline="", encoding="utf-8") as csvfile:
        fieldnames = ["age_at_dx", "num_patients", "patient_ids"]
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()

        for age_value, patient_ids in sort_age_groups(age_groups):
            writer.writerow(
                {
                    "age_at_dx": age_value,
                    "num_patients": len(patient_ids),
                    "patient_ids": ", ".join(sorted(patient_ids)),
                }
            )


def export_cancer_groups_to_csv(cancer_groups: dict[str, set[str]], output_file: Path) -> None:
    """Export CANCER groups to CSV with patient ID bitmap."""
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, "w", newline="", encoding="utf-8") as csvfile:
        fieldnames = ["cancer", "num_patients", "patient_ids"]
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()

        for cancer_value, patient_ids in sort_cancer_groups(cancer_groups):
            writer.writerow(
                {
                    "cancer": cancer_value,
                    "num_patients": len(patient_ids),
                    "patient_ids": ", ".join(sorted(patient_ids)),
                }
            )


def display_results(patients_by_cancer: dict[str, list[dict]]) -> None:
    """
    Display the extracted data in a readable format.

    Args:
        patients_by_cancer: Dictionary mapping CANCER values to patient records
    """
    print("=" * 80)
    print("CALCULATED_DX_DATA - PATIENTS GROUPED BY CANCER TYPE")
    print("=" * 80)

    total_cancers = len(patients_by_cancer)
    total_records = sum(len(patients) for patients in patients_by_cancer.values())

    print(f"\nTotal Cancer Types: {total_cancers}")
    print(f"Total Records: {total_records}")
    print("\n" + "=" * 80)

    for cancer, patients in patients_by_cancer.items():
        print(f"\nCANCER: {cancer}")
        print("-" * 80)
        print(f"  Number of records: {len(patients)}")

        # Get unique patients
        unique_patients = list({p["PERSON_ID"] for p in patients})
        print(f"  Unique patients: {len(unique_patients)}")

        age_groups = group_patients_by_age(patients)
        print("\n  AGE_AT_DX -> Patients")
        for age_value, patient_ids in sort_age_groups(age_groups):
            patient_list = ", ".join(sorted(patient_ids))
            print(f"    Age {age_value:>6}: {len(patient_ids):3} patients | {patient_list}")

        print("\n  Patients:")
        for patient in patients[:10]:  # Show first 10 records
            print(f"    - PERSON_ID: {patient['PERSON_ID']}")
            print(f"      CODE: {patient['CODE']}")
            print(f"      VOCAB: {patient['VOCAB']}")
            print(f"      DATE: {patient['DATE']}")
            print(f"      AGE_AT_DX: {patient['AGE_AT_DX']}")

        if len(patients) > 10:
            print(f"    ... and {len(patients) - 10} more records")

    print("\n" + "=" * 80)


def main():
    """Main entry point."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Extract patients grouped by cancer type from CALCULATED_DX_DATA."
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL connection URL. Defaults to DATABASE_URL or the local Compose database.",
    )
    args = parser.parse_args()

    database_url = get_database_url(args.database_url)
    print(f"Connecting to database: {mask_database_url(database_url)}")

    # Get patients by cancer
    patients_by_cancer = get_patients_by_cancer(database_url)

    # Display results
    display_results(patients_by_cancer)

    # Export AGE_AT_DX groups across all cancers
    age_groups = aggregate_age_groups(patients_by_cancer)
    base_dir = Path(__file__).resolve().parents[4] / "output" / "extraction" / "data"
    age_file = base_dir / f"{LOOKUP_SUMMARY_TABLES['age_at_dx'][0]}.csv"
    export_age_groups_to_csv(age_groups, age_file)
    print(f"\nCSV written to: {age_file}")

    # Export CANCER groups across all cancers
    cancer_groups = aggregate_cancer_groups(patients_by_cancer)
    cancer_file = base_dir / f"{LOOKUP_SUMMARY_TABLES['cancer'][0]}.csv"
    export_cancer_groups_to_csv(cancer_groups, cancer_file)
    print(f"CSV written to: {cancer_file}")


if __name__ == "__main__":
    main()
