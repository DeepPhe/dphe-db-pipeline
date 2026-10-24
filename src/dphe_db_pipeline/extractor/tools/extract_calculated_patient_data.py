#!/usr/bin/env python3
"""
Extract patient demographics (gender, race, ethnicity) from CALCULATED_PATIENT_DATA
and emit bitmap CSV summaries under output/extraction/data/.

Outputs:
- output/extraction/data/lookup_gender_by_group.csv
- output/extraction/data/lookup_race_by_group.csv
- output/extraction/data/lookup_ethnicity_by_group.csv
"""

import csv
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from dphe_db_pipeline.extractor.lookup_summary_tables import LOOKUP_SUMMARY_TABLES
from dphe_db_pipeline.postgres import connect, get_database_url, mask_database_url


def fetch_patient_records(database_url: str) -> list[dict]:
    """Fetch patient records from lookup.calculated_patient_data."""
    with connect(database_url) as conn:
        cursor = conn.execute(
            """
            SELECT person_id, gender, race, ethnicity
            FROM lookup.calculated_patient_data
            WHERE person_id IS NOT NULL
            ORDER BY person_id
            """
        )
        return [
            {
                "PERSON_ID": row[0],
                "GENDER": row[1],
                "RACE": row[2],
                "ETHNICITY": row[3],
            }
            for row in cursor.fetchall()
        ]


def group_patients_by_field(
    patients: Iterable[dict], field_name: str, unknown_label: str = "UNKNOWN"
) -> dict[str, set[str]]:
    """Group patient PERSON_IDs by a specific field value."""
    groups: defaultdict[str, set[str]] = defaultdict(set)
    for patient in patients:
        value = patient.get(field_name)
        group_key = unknown_label if value in (None, "") else str(value)
        groups[group_key].add(str(patient["PERSON_ID"]))
    return dict(groups)


def sort_group_items(groups: dict[str, set[str]]) -> list[tuple[str, set[str]]]:
    """Sort groups numerically when possible, otherwise lexicographically."""

    def sort_key(item: tuple[str, set[str]]):
        key, _ = item
        try:
            return (0, float(key))
        except (TypeError, ValueError):
            return (1, key)

    return sorted(groups.items(), key=sort_key)


def export_groups_to_csv(groups: dict[str, set[str]], output_file: Path, field_label: str) -> None:
    """Export grouped patient IDs to a CSV with bitmap-style patient lists."""
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, "w", newline="", encoding="utf-8") as csvfile:
        fieldnames = [field_label, "num_patients", "patient_ids"]
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()

        for value, patient_ids in sort_group_items(groups):
            writer.writerow(
                {
                    field_label: value,
                    "num_patients": len(patient_ids),
                    "patient_ids": ", ".join(sorted(patient_ids)),
                }
            )


def display_summary(groups: dict[str, set[str]], title: str) -> None:
    """Print a brief summary of grouped patient counts."""
    print(f"\n{title}")
    print("-" * len(title))
    for value, patient_ids in sort_group_items(groups):
        print(f"  {value}: {len(patient_ids)} patients")


def main() -> None:
    """Entry point for extracting CALCULATED_PATIENT_DATA demographics."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Extract patient demographics from CALCULATED_PATIENT_DATA."
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL connection URL. Defaults to DATABASE_URL or the local Compose database.",
    )
    args = parser.parse_args()

    database_url = get_database_url(args.database_url)
    print(f"Connecting to database: {mask_database_url(database_url)}")
    patients = fetch_patient_records(database_url)
    if not patients:
        print("No patient records found in CALCULATED_PATIENT_DATA.")
        return

    base_dir = Path(__file__).resolve().parents[4] / "output" / "extraction" / "data"

    gender_groups = group_patients_by_field(patients, "GENDER")
    race_groups = group_patients_by_field(patients, "RACE")
    ethnicity_groups = group_patients_by_field(patients, "ETHNICITY")

    display_summary(gender_groups, "GENDER groups")
    display_summary(race_groups, "RACE groups")
    display_summary(ethnicity_groups, "ETHNICITY groups")

    gender_file = base_dir / f"{LOOKUP_SUMMARY_TABLES['gender'][0]}.csv"
    race_file = base_dir / f"{LOOKUP_SUMMARY_TABLES['race'][0]}.csv"
    ethnicity_file = base_dir / f"{LOOKUP_SUMMARY_TABLES['ethnicity'][0]}.csv"

    export_groups_to_csv(gender_groups, gender_file, "gender")
    export_groups_to_csv(race_groups, race_file, "race")
    export_groups_to_csv(ethnicity_groups, ethnicity_file, "ethnicity")

    print("\nCSV outputs:")
    print(f"  {gender_file}")
    print(f"  {race_file}")
    print(f"  {ethnicity_file}")


if __name__ == "__main__":
    main()
