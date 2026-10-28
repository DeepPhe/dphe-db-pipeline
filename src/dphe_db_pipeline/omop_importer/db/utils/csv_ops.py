import csv
import logging
import os

from dphe_db_pipeline.postgres import STAGING_SCHEMA, placeholders, quote_ident, table_ref

from .delete_ops import drop_table
from .query_utils import execute_many_query, execute_query

logger = logging.getLogger(__name__)


def _insert_csv_batch(
    cursor,
    conn,
    destination_table,
    headers,
    data,
    commit=False,
    destination_schema: str | None = STAGING_SCHEMA,
):
    """
    Insert a batch of CSV data into a table.
    """
    columns = ", ".join(quote_ident(h) for h in headers)
    insert_sql = (
        f"INSERT INTO {table_ref(destination_table, destination_schema)} ({columns}) "
        f"VALUES ({placeholders(len(headers))})"
    )

    execute_many_query(cursor, conn, insert_sql, data, commit)


def process_a_csv_file(
    cursor,
    conn,
    csv_path,
    batch_size=50000,
    destination_schema: str | None = STAGING_SCHEMA,
):
    """
    Process a CSV file by creating a table based on its name and headers, then inserting the data.
    """
    destination_table = os.path.splitext(os.path.basename(csv_path))[0]
    logger.info("Processing file: %s into table: %s", csv_path, destination_table)

    # Read header row
    with open(csv_path, newline="", encoding="utf-8") as csvfile:
        reader = csv.reader(csvfile)
        headers = next(reader)

    columns_definition = ", ".join([f"{quote_ident(col)} TEXT" for col in headers])

    # Drop the table if it exists
    drop_table(cursor, conn, destination_table, commit=True, schema=destination_schema)

    query = (
        f"CREATE TABLE IF NOT EXISTS {table_ref(destination_table, destination_schema)} "
        f"({columns_definition})"
    )
    execute_query(cursor=cursor, conn=conn, query=query, commit=True)

    # get line count of csv
    with open(csv_path, encoding="utf-8") as csvfile:
        line_count = sum(1 for _ in csvfile)
        logger.info("Total lines in CSV: %d", line_count)

    # Insert data in batches
    with open(csv_path, newline="", encoding="utf-8") as csvfile:
        reader = csv.reader(csvfile)
        next(reader)  # Skip header
        data = []
        batch_number = 0
        logger.info(
            "Inserting %d batches into %s, %d inserts at a time",
            line_count // batch_size,
            destination_table,
            batch_size,
        )
        for row in reader:
            data.append(row)
            if len(data) >= batch_size:
                _insert_csv_batch(
                    cursor,
                    conn=conn,
                    destination_table=destination_table,
                    headers=headers,
                    data=data,
                    commit=True,
                    destination_schema=destination_schema,
                )
                logger.debug("Inserted batch %04d", batch_number)
                batch_number += 1

                data = []
        if data:
            _insert_csv_batch(
                cursor,
                conn,
                destination_table,
                headers,
                data,
                commit=True,
                destination_schema=destination_schema,
            )
            logger.debug("Inserted final batch %d", batch_number)

        conn.commit()
        logger.info("Data insertion completed.")

        logger.info("Processed file: %s into table: %s", csv_path, destination_table)
