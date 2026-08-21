#!/usr/bin/env python3
"""
Query patients with both Adenocarcinoma and BreastLump tumors.

Demonstrates bitmap intersection using the patient_id_mapping table.
"""

from typing import Any

from dphe_db_pipeline.postgres import connect, get_database_url, mask_database_url

BitMap: Any
try:
    from pyroaring import BitMap
    BITMAP_AVAILABLE = True
except ImportError:
    BITMAP_AVAILABLE = False
    BitMap = None


def _deserialize_bitmap(blob: bytes | bytearray | memoryview):
    """Deserialize a PostgreSQL bytea value into a pyroaring bitmap."""
    if isinstance(blob, memoryview):
        blob = blob.tobytes()
    elif isinstance(blob, bytearray):
        blob = bytes(blob)
    return BitMap.deserialize(blob)


def query_patients_with_tumor_types(
    database_url: str,
    tumor_types: list[str],
    negated: bool = False,
    uncertain: bool = False,
    historic: bool = False
) -> list[str]:
    """
    Query patients that have ALL specified tumor types.

    Args:
        database_url: PostgreSQL connection URL
        tumor_types: List of tumor classUri patterns to search for
        negated: Filter by negated status
        uncertain: Filter by uncertain status
        historic: Filter by historic status

    Returns:
        List of original patient IDs
    """
    if not BITMAP_AVAILABLE:
        print("ERROR: pyroaring not installed. Install with: pip install pyroaring")
        return []

    conn = connect(database_url)
    cursor = conn.cursor()

    bitmaps = []

    for tumor_type in tumor_types:
        # Query for tumors matching this type
        query = """
            SELECT patient_bitmap
            FROM deepphe.tumors_by_group
            WHERE classUri LIKE %s
              AND negated = %s
              AND uncertain = %s
              AND historic = %s
        """

        rows = cursor.execute(
            query,
            (f'%{tumor_type}%', negated, uncertain, historic)
        ).fetchall()

        if not rows:
            print(f"No matches found for tumor type: {tumor_type}")
            conn.close()
            return []

        # Deserialize bitmaps for this tumor type
        tumor_bitmaps = [_deserialize_bitmap(row[0]) for row in rows]

        # Union all bitmaps for this tumor type (OR operation)
        # Multiple rows might exist for the same tumor type
        if len(tumor_bitmaps) == 1:
            combined_bitmap = tumor_bitmaps[0]
        else:
            combined_bitmap = tumor_bitmaps[0]
            for bm in tumor_bitmaps[1:]:
                combined_bitmap |= bm

        bitmaps.append(combined_bitmap)
        print(f"Found {len(combined_bitmap)} patients with {tumor_type}")

    # Intersect all tumor type bitmaps (AND operation)
    # Patients must have ALL tumor types
    if len(bitmaps) == 0:
        conn.close()
        return []

    result_bitmap = bitmaps[0]
    for bm in bitmaps[1:]:
        result_bitmap &= bm

    # Get sequential IDs from bitmap
    sequential_ids = list(result_bitmap)

    if not sequential_ids:
        print("\nNo patients found with ALL specified tumor types")
        conn.close()
        return []

    print(f"\nFound {len(sequential_ids)} patients with ALL tumor types")

    # Convert sequential IDs to original patient IDs
    patient_rows = cursor.execute("""
        SELECT patient_id
        FROM deepphe.patient_id_mapping
        WHERE sequential_id = ANY(%s)
        ORDER BY sequential_id
    """, (sequential_ids,)).fetchall()

    patient_ids = [row[0] for row in patient_rows]

    conn.close()
    return patient_ids


def main() -> None:
    """Main entry point."""
    database_url = get_database_url()

    print("="*80)
    print("QUERY: Patients with Adenocarcinoma AND BreastLump tumors")
    print("="*80)
    print(f"Database: {mask_database_url(database_url)}\n")

    # Query for both tumor types
    tumor_types = ['Adenocarcinoma', 'BreastLump']

    patient_ids = query_patients_with_tumor_types(
        database_url,
        tumor_types,
        negated=False,
        uncertain=False,
        historic=False
    )

    print("\n" + "="*80)
    print("RESULTS")
    print("="*80)

    if patient_ids:
        print(f"Total patients: {len(patient_ids)}")
        print("\nPatient IDs:")
        for i, patient_id in enumerate(patient_ids, 1):
            print(f"  {i:3}. {patient_id}")

        # Show first 10 for preview
        if len(patient_ids) > 10:
            print(f"\n  ... and {len(patient_ids) - 10} more patients")
    else:
        print("No patients found matching the criteria")

    print("="*80)


if __name__ == "__main__":
    main()
