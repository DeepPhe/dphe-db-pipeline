from dphe_db_pipeline.postgres import quote_ident, table_ref

from ..utils.delete_ops import truncate_table
from ..utils.query_utils import execute_query


def _placeholder(conn) -> str:
    return "%s"


def _table_ref(conn, schema: str, table: str) -> str:
    return table_ref(table, schema)


def _cursor_buffered_if_supported(conn):
    return conn.cursor()


def _extract_after_last_colon(value):
    if value is None:
        return None
    s = str(value)
    return s.rsplit(":", 1)[-1] if ":" in s else s


def _parent3_from_condition_value(value):
    token = _extract_after_last_colon(value)
    if token is None:
        return None
    token = token.strip()
    return token[:3] if token else None


def _load_icd_code_prefix_map(cursor, conn, dest_schema, icd_codes_table="ICD_CODES"):
    """
    Build prefix -> list[(cancer, vocab_last_char)] from lookup ICD_CODES.
    """
    table_ref = _table_ref(conn, dest_schema, icd_codes_table)
    # Avoid MySQL-specific RIGHT(); do suffix handling in Python.
    query = f"SELECT CODE, CANCER, VOCAB FROM {table_ref};"
    cursor.execute(query)

    prefix_map = {}
    for code, cancer, vocab in cursor.fetchall():
        if code is None:
            continue
        prefix = str(code)[:3]
        vocab_last = str(vocab)[-1] if vocab is not None and str(vocab) != "" else None
        prefix_map.setdefault(prefix, []).append((cancer, vocab_last))
    return prefix_map


def process_icd_operation(cursor, conn, config):
    """
    Build CALCULATED_PT_ICD_CODES from configured OMOP diagnosis source tables.

    PostgreSQL rewrite:
    - no MySQL LEFT/RIGHT/SUBSTRING_INDEX
    - raw ICD parsing happens in Python
    """
    source_tables_str = config["tables"]
    source_tables = [tbl.strip() for tbl in source_tables_str.split(",") if tbl.strip()]
    source_code_column = config["code_column"]
    source_person_id_column = config["person_id_column"]
    source_date_column = config["date_column"]
    source_date_column_type = config["date_column_type"]
    source_schema = config["source_schema"]

    dest_table = config["destination_table"]
    dest_person_id_column = config["destination_person_id_column"]
    dest_date_column = config["destination_date_column"]
    dest_parent_column = config["destination_parent_column"]
    dest_icd10_cancer_column = config["destination_cancer_column"]
    dest_vocab_column = config["destination_vocab_column"]
    dest_schema = config["destination_schema"]

    truncate_table(cursor, conn, dest_table, schema=dest_schema)

    # Load ICD_CODES once and match prefixes in Python (portable and simpler)
    icd_prefix_map = _load_icd_code_prefix_map(cursor, conn, dest_schema, "ICD_CODES")

    ph = _placeholder(conn)
    dest_table_ref = _table_ref(conn, dest_schema, dest_table)

    insert_query = f"""
    INSERT INTO {dest_table_ref}
    ({quote_ident(dest_person_id_column)}, {quote_ident(dest_parent_column)},
     {quote_ident(dest_date_column)}, {quote_ident(dest_icd10_cancer_column)},
     {quote_ident(dest_vocab_column)})
    VALUES ({ph}, {ph}, {ph}, {ph}, {ph})
    """

    for table in source_tables:
        source_table = table.strip()
        print(f"Processing source table: {source_schema}.{source_table}")

        src_ref = _table_ref(conn, source_schema, source_table)

        # Portable select: raw values only, parse ICD parts in Python
        date_expr = f"s.{quote_ident(source_date_column)}"
        if source_date_column_type != "DATE":
            date_expr = f"NULLIF(BTRIM({date_expr}::text), '')::date"
        select_query = f"""
        SELECT
            s.{quote_ident(source_person_id_column)} AS person_id,
            s.{quote_ident(source_code_column)} AS condition_source_value,
            {date_expr} AS edate
        FROM {src_ref} AS s
        WHERE s.{quote_ident(source_code_column)} LIKE '%ICD%'
        """

        print(select_query)

        buffered_cursor = _cursor_buffered_if_supported(conn)
        buffered_cursor.execute(select_query)

        batch_size = 10000
        total_inserted = 0

        while True:
            batch = buffered_cursor.fetchmany(batch_size)
            if not batch:
                break

            insert_rows = []
            for person_id, condition_source_value, edate in batch:
                parent = _parent3_from_condition_value(condition_source_value)
                if not parent:
                    continue

                matches = icd_prefix_map.get(parent, [])
                if not matches:
                    continue

                for cancer, vocab_last in matches:
                    insert_rows.append((person_id, parent, edate, cancer, vocab_last))

            if insert_rows:
                cursor.executemany(insert_query, insert_rows)
                conn.commit()

                batch_count = getattr(cursor, "rowcount", 0)
                total_inserted += batch_count if batch_count is not None else 0
                print(f"Inserted batch: {len(insert_rows)} rows (Affected rows: {batch_count})")

        print(f"Total affected rows: {total_inserted}")

        try:
            buffered_cursor.close()
        except Exception:
            pass


def update_calculated_dx_data(curr, conn, icd_versions=None, cancer_types=None):
    """
    Update CALCULATED_DX_DATA table with cancer indicators from CALCULATED_PT_ICD_CODES.
    (Portable version; args kept for compatibility even if unused.)
    """
    results = {}

    try:
        cursor = curr
        insert_query = """
            INSERT INTO lookup.calculated_dx_data (person_id, code, vocab, date, cancer)
            SELECT i.person_id, i.parent, i.vocab, MIN(i.date), i.cancer
            FROM lookup.calculated_pt_icd_codes i
            GROUP BY i.person_id, i.parent, i.vocab, i.cancer
            ORDER BY i.person_id, i.parent, i.vocab, i.cancer
        """
        execute_query(cursor, conn, insert_query, commit=True)
        return results

    except Exception as e:
        print(f"Database error: {e}")
        return None
