from __future__ import annotations

# --------------------- Translation Tasks ---------------------
from dphe_db_pipeline.postgres import quote_ident, table_ref

from ...omop_mappers.demographics import (
    get_ethnicity_readable,
    get_gender_readable,
    get_race_readable,
)
from ..utils.column_ops import create_destination_column


def _placeholder(conn) -> str:
    return "%s"


def _qualify_table(schema, table):
    return table_ref(table, schema)


def _get_translator(concept):
    """Return the appropriate translator function for a given concept."""
    concept = str(concept).upper()
    if concept == "GENDER":
        return get_gender_readable
    if concept == "RACE":
        return get_race_readable
    if concept == "ETHNICITY":
        return get_ethnicity_readable
    return lambda x: "Unknown"


def _safe_translate_value(translator, source_value):
    """Preserve old behavior while avoiding crashes on NULL/blank/non-int values."""
    if source_value is None:
        return None

    if isinstance(source_value, str) and source_value.strip() == "":
        return None

    try:
        translated_value = translator(int(source_value))
    except (TypeError, ValueError):
        try:
            translated_value = translator(source_value)
        except Exception:
            translated_value = "Unknown"

    return translated_value


def process_translation(cursors, conns, config):
    """Process each translation mapping defined in the JSON config."""
    mappings = config.get("after_update", {}).get("translate_concepts", [])
    if not mappings:
        print("No translation mappings found under after_update.translate_concepts")
        return

    for mapping in mappings:
        source_tables_raw = mapping["source_tables"]
        source_schema = mapping.get("source_schema")
        dest_table = mapping["destination_table"]
        dest_column = mapping["destination_column"]
        dest_schema = mapping.get("destination_schema")
        source_column = mapping["source_column"]
        concept = mapping["concept"]

        dest_cursor = cursors[dest_schema]
        dest_conn = conns[dest_schema]
        source_cursor = cursors.get(source_schema, dest_cursor)

        translator = _get_translator(concept)
        create_destination_column(dest_cursor, dest_conn, mapping)

        source_tables = [t.strip() for t in str(source_tables_raw).split(",") if t.strip()]
        if not source_tables:
            print(f"No source tables for translation mapping: {mapping}")
            continue

        for source_table in source_tables:
            print(
                f"Translating {concept}: {source_table}.{source_column} "
                f"--> {dest_table}.{dest_column}"
            )

            src_table_sql = _qualify_table(source_schema, source_table)
            dest_table_sql = _qualify_table(dest_schema, dest_table)
            distinct_sql = (
                f"SELECT DISTINCT {quote_ident(source_column)} "
                f"FROM {src_table_sql};"
            )
            source_cursor.execute(distinct_sql)
            distinct_values = source_cursor.fetchall()

            ph = _placeholder(dest_conn)
            for row in distinct_values:
                if not row:
                    continue
                source_value = row[0]
                translated_value = _safe_translate_value(translator, source_value)
                if translated_value is None:
                    continue

                print(
                    f"Updating rows where {source_column} = {source_value!r} "
                    f"to {translated_value!r}"
                )

                update_sql = f"""
                UPDATE {dest_table_sql} AS d
                SET {quote_ident(dest_column)} = {ph}
                FROM {src_table_sql} AS s
                WHERE d.{quote_ident("PERSON_ID")} = s.{quote_ident("PERSON_ID")}
                  AND s.{quote_ident(source_column)} = {ph};
                """
                dest_cursor.execute(update_sql, (translated_value, source_value))

            dest_conn.commit()
