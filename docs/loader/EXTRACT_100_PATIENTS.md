# Creating a 100-patient sample

The former file-copy helper has been retired because Stage 1 now stores data in
PostgreSQL instead of a standalone database file. The safest sampling workflow is to
create a small input directory, load it into a separate database, and run the normal
pipeline against that database.

## Recommended workflow

1. Create a sample DeepPhe input folder containing the patients you want to keep.
   Preserve the original file naming convention so extraction can still infer patient
   IDs.

2. Create or choose a separate PostgreSQL database. For local development you can reuse
   the Compose server and create a second database:

   ```bash
   docker compose exec postgres createdb -U dphe dphe_sample
   ```

3. Load the sample into that database:

   ```bash
   DATABASE_URL=postgresql://dphe:dphe@localhost:55432/dphe_sample \
     uv run python -m dphe_db_pipeline.loader.load_to_postgres --input-dir input/deepphe_sample
   ```

4. Inspect the sample:

   ```bash
   DATABASE_URL=postgresql://dphe:dphe@localhost:55432/dphe_sample \
     uv run python -m dphe_db_pipeline.loader.tools.query_postgres count
   ```

5. Run the full pipeline with the same `DATABASE_URL` when you are ready to generate
   extracted outputs and patient summaries.

This keeps sample data isolated without depending on database file copies.
