# Call Reporting Platform

Ingests leads from banks (CSV upload, connector API, S3-compatible drop folder) into Postgres, and call outcomes from Kafka into ClickHouse for reporting.

## Identifiers: `org_id` vs `client_id`

They are the same value: the 10-digit `Clients.id`.
- Postgres tables, the API and connectors call it `org_id`.
- Kafka events and ClickHouse tables call it `client_id` (`UInt64`).

The consumer rejects any `client_id` outside the 10-digit range (`app/org_id.py`) and sends the event to the DLQ.

## Layout

| Path | Purpose |
|---|---|
| `app/api/leads_upload.py` | `POST /leads/upload` - CSV upload (ADMIN, ORG_ADMIN) |
| `app/api/ingest.py` | `POST /leads/ingest/{connector_id}` - connector-authenticated ingestion |
| `app/services/ingestion.py` | Shared batching, dedup and per-row fallback |
| `app/services/s3_ingestion.py` | S3 channel: polls `ingestion/`, writes `success/` and `failure/` |
| `app/services/call_outcome_consumer.py` | Kafka -> ClickHouse consumer |
| `clickhouse/migrations/` | Versioned ClickHouse SQL |
| `alembic/`, `alembic_app/` | Leads DB and App/Config DB migrations |

## Milestone 2: ingestion channels

- **CSV upload**: decoded as `utf-8-sig` through `io.StringIO`, so an Excel BOM and quoted multi-line cells are handled.
- **S3 channel** (any S3-compatible store, tested on Cloudflare R2): each connector's `connection_config` holds its bucket and credentials. `scripts/run_poller.py` checks `ingestion/` every `S3_POLL_INTERVAL_SECONDS`. Each file becomes one batch; good rows go to `success/`, bad rows (with `failure_reason`) to `failure/`. Unreadable files are archived whole under `failure/`.
- Cells beyond the header width are dropped from the output files.
- Verified end to end on R2: a mixed 5-row CSV in `ingestion/` was removed, 2 good rows landed in `success/` and 3 bad rows (invalid phone, missing `customer_id`, duplicate `customer_id`) in `failure/` with a `failure_reason` column.

## Milestone 3: Kafka + ClickHouse

Events (`schema_version` 1) on `call-outcomes`:
- `call.completed` -> `call_core` (one row per call; a correction is a higher `event_version`).
- `call.analyzed` -> `call_audit_parameters` (one run per INSERT; readers filter on the call's max `analysis_version`).

The consumer validates with Pydantic, sends invalid events to `call-outcomes-dlq` with `failure_reason`, and commits offsets only after the ClickHouse insert. Query the tables with `FINAL`.

- `call_core.lead_attributes` (JSON): snapshot of the lead's `lead_attributes` carried on `call.completed` (optional, defaults to `{}`). Query with `lead_attributes.loan_type`.
- `call_categorization` (migration 003): one category/sub-category per call (`call_id`, `client_id`, `category`, `sub_category`, `analysis_run_id`, `is_latest`, `date`). The table exists but nothing writes to it; a `call.categorized` event and consumer path are deferred until a report needs it (Milestone 4).

## Security notes

- A Cloudflare R2 key was committed in `73f2595` and `1582596` (pushed to origin). It has been revoked, so it is not a live credential. Credentials now come from `.env` / connector `connection_config` only.

## Running locally

```
cp .env.example .env            # fill in values
docker compose up -d
alembic upgrade head && alembic -c alembic_app.ini upgrade head
python scripts/init_clickhouse.py
python scripts/init_kafka.py
uvicorn app.main:app
python scripts/run_poller.py
python scripts/run_consumer.py
python scripts/mock_kafka_producer.py --leads 10 [--org-id N]   # test events from existing leads
pytest tests
```

ClickHouse migrations: one statement per file, safe to re-run, never edit an applied file.
