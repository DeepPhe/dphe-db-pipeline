from dphe_db_pipeline.postgres import table_ref

from .query_utils import execute_query


def truncate_table(cursor, conn, table_name, commit: bool = True, schema: str | None = None):
    """
    Truncate a table.
    """
    tbl = table_ref(table_name, schema)
    query = f"TRUNCATE TABLE {tbl};"
    execute_query(cursor=cursor, conn=conn, query=query, commit=commit)


def drop_table(cursor, conn, table_name, commit: bool = True, schema: str | None = None):
    """
    Drop a table if it exists.
    """
    tbl = table_ref(table_name, schema)
    query = f"DROP TABLE IF EXISTS {tbl};"
    execute_query(cursor=cursor, conn=conn, query=query, commit=commit)
