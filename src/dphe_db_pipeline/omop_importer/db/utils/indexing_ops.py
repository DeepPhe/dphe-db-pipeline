from dphe_db_pipeline.postgres import canonical_identifier, quote_ident, table_ref

from .query_utils import execute_query


def loop_indexes(cursors, conns, config, before: bool = True):
    """
    Add indexes configured in config['before_update']['add_indexes'] or
    config['after_update']['add_indexes'].
    """
    key = "before_update" if before else "after_update"

    add_indexes = config.get(key, {}).get("add_indexes", [])
    for index in add_indexes:
        destination_schema = index.get("destination_schema", None)
        cursor = cursors[destination_schema]
        conn = conns[destination_schema]
        _add_index(cursor, conn, index)


def _normalize_index_name(destination_table: str, column: str) -> str:
    """
    Build a stable index name and keep it simple/portable.
    """
    # If caller passes dotted table, use the final segment for index naming.
    tbl_name = canonical_identifier(str(destination_table).split(".")[-1])
    col_name = canonical_identifier(str(column).split(".")[-1])
    return f"{tbl_name}_{col_name}_idx"


def add_index(
    cursor,
    conn,
    destination_table,
    column,
    key_length=255,
    commit: bool = False,
    schema: str | None = None,
):
    """
    Add an index on a table if it doesn't already exist.

    PostgreSQL ignores legacy MySQL prefix-index key_length values.
    """
    index_name = _normalize_index_name(destination_table, column)

    if check_index_exists(cursor, conn, destination_table, index_name, schema=schema):
        print(f"Index {index_name} already exists on table {destination_table}. Skipping creation.")
        return

    q_table = table_ref(destination_table, schema)
    q_col = quote_ident(column)
    q_index = quote_ident(index_name)
    query = f"CREATE INDEX {q_index} ON {q_table} ({q_col});"

    execute_query(cursor=cursor, conn=conn, query=query, commit=commit)


def check_index_exists(
    cursor,
    conn,
    destination_table,
    index_name,
    commit: bool = False,
    schema: str | None = None,
):
    """
    Check if an index exists on a table.

    Returns:
        bool
    """
    cursor.execute(
        """
        SELECT 1
        FROM pg_indexes
        WHERE schemaname = COALESCE(%s, schemaname)
          AND tablename = %s
          AND indexname = %s
        LIMIT 1
        """,
        (
            canonical_identifier(schema) if schema else None,
            canonical_identifier(str(destination_table).split(".")[-1]),
            canonical_identifier(index_name),
        ),
    )
    return cursor.fetchone() is not None


def _add_index(cursor, conn, index):
    """
    Add one index config entry, which may target one table or multiple tables.
    """
    destination_table = index.get("destination_table", None)
    destination_tables = index.get("destination_tables", None)
    column = index["destination_column"]
    key_length = index.get("key_length", 255)

    if destination_tables is not None:
        tables = [t.strip() for t in str(destination_tables).split(",") if t.strip()]
        for table in tables:
            add_index(cursor, conn, table, column, key_length, commit=True, schema=index.get("destination_schema"))
    else:
        add_index(
            cursor,
            conn,
            destination_table,
            column,
            key_length,
            commit=True,
            schema=index.get("destination_schema"),
        )


def add_indexes_before_insert(cursors, config, conns):
    """
    Public wrapper to add configured indexes before insert/update phase.
    """
    loop_indexes(cursors, conns, config, before=True)


def add_indexes_after_insert(cursors, config, conns):
    """
    Public wrapper to add configured indexes after insert/update phase.
    """
    loop_indexes(cursors, conns, config, before=False)
