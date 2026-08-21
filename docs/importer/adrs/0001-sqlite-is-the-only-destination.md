# ADR 0001: PostgreSQL is the pipeline destination

## Status

Accepted, replacing the earlier file-based destination decision.

## Context

The pipeline needs to load raw DeepPhe blobs, import OMOP-style source data, build lookup
tables, and create grouped bitmap indexes. Keeping those pieces in one relational server
reduces file handoff problems and makes local, CI, and deployed runs behave the same way.

## Decision

All pipeline writes go to PostgreSQL, selected by `DATABASE_URL` or `--database-url`.
Application tables are namespaced into:

- `deepphe`
- `omop`
- `lookup`

The pipeline may still read from MySQL as a source, but it does not write back to MySQL.

## Consequences

- Developers need a PostgreSQL server for full runs.
- Local development can use `docker compose up -d postgres`.
- Tests and CI run against PostgreSQL.
- Database reset is schema-scoped rather than file deletion.
