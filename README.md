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
| `app/reporting/` | Field catalog, template schemas (`schemas.py`) and template service rules (`template_service.py`) |
| `app/services/call_outcome_consumer.py` | Kafka -> ClickHouse consumer |
| `clickhouse/migrations/` | Versioned ClickHouse SQL |
| `alembic/`, `alembic_app/` | Leads DB and App/Config DB migrations |

## Report templates and schedules

Stored in the App/Config DB (`alembic_app/`). A template defines what a report
contains and how it is delivered; a schedule only says when to run one.

`report_templates` (columns added for export and delivery):

| Column | Type | Notes |
|---|---|---|
| `export_format` | enum `reportexportformat` | not null, `csv` only (the DB type still lists `xlsx`, which the app no longer accepts) |
| `package_as_zip` | boolean | not null, default `true` |
| `delivery_method` | enum `reportdeliverymethod` (`email`, `s3`) | not null, default `email`; SFTP is added later with `ALTER TYPE ... ADD VALUE` |
| `recipients` | JSONB list of emails | not null, default `[]`; the API requires at least one when `delivery_method` is `email` |
| `timezone` | varchar(50) | not null, default `UTC`; IANA name, validated in the API |
| `delivery_connector_id` | UUID, FK `connectors.id` | nullable, `ON DELETE RESTRICT`, indexed; required when `delivery_method` is `s3` (`ck_report_templates_s3_needs_connector`) |

`report_schedules` no longer has `recipients` or `timezone`; they moved to the
template. Request/response models are in `app/reporting/schemas.py`; connector ownership
and merged-update checks are in `app/reporting/template_service.py`.

### Template filters

`report_templates.filters` is validated by `app/reporting/filters.py`. Unknown keys are rejected.

```json
{"date_range": {"preset": "last_7_days"},
 "conditions": [{"field": "call_status", "op": "in", "values": ["answered", "busy"]}]}
```

| Key | Rule |
|---|---|
| `date_range.preset` | `last_day` (the previous calendar day), `last_7_days` or `last_30_days` |
| `date_range.from` / `to` | Absolute range instead of a preset (ISO dates, not combined with `preset`); `to` not before `from`, at most 366 days inclusive |
| `conditions` | At most 20. Each is `{field, op, values}`; `op` is `in` only, with 1 to 100 scalar values |
| `conditions[].field` | Any valid catalog field; it need not be one of the template's `fields` |
| `call_status` values | `answered`, `busy`, `no_answer` or `failed` |

Rules per `report_scope`, checked on create and on the merged result of an update:

| Scope | Needs |
|---|---|
| `daily` | A one-day `date_range`: `last_day`, or `from` equal to `to` |
| `campaign` | A condition on `campaign_id` |
| `custom` | A `date_range` |

An update that changes neither `report_scope` nor `filters` does not re-check these rules.

### Schedules, runs and the query engine

| Endpoint | Roles |
|---|---|
| `POST`/`PATCH`/`DELETE /report-schedules` | ADMIN, ORG_ADMIN |
| `GET /report-schedules` | ADMIN, ORG_ADMIN, SUPERVISOR, AUDITOR, CAMPAIGN_MANAGER |
| `GET /report-templates/{id}/runs` (`status`, `limit`, `offset`), `GET /report-runs` (`status`, `limit`, `offset`), `GET /report-runs/{id}` | ADMIN, ORG_ADMIN, SUPERVISOR, AUDITOR, CAMPAIGN_MANAGER |
| `POST /report-templates/{id}/runs` | ADMIN, ORG_ADMIN, SUPERVISOR, CAMPAIGN_MANAGER |

- `cron_expression` has 5 fields, parsed by `cronsim` in the template's timezone; `next_run_at` is UTC. Changing the template's timezone recomputes it.
- A schedule can run at most once an hour: the minute field must be a single number.
- Deactivating a template also deactivates its schedules. Reactivating it does not turn them back on.
- A run is created as `pending`; the report worker generates and delivers it.
- `app/reporting/query_engine.py` builds the ClickHouse query from `template_snapshot`. Date presets are whole days before the run's local date (pass the run's `created_at`, or `scheduled_for`). `audit.<id>` is the `answer` from the call's latest analysis. A missing `lead.<name>` is an empty string. `call_started_at` comes back in UTC.

### Report worker (Milestone 5)

`arq app.worker.WorkerSettings` (needs Redis). Every 10 seconds it fires due schedules and queues unfinished runs. `report_runs` is the source of truth, so losing Redis loses no runs.

- A failed attempt is retried after 1, 2 and 4 minutes (`REPORT_MAX_RETRIES=3`). After that, or on an error that retrying won't fix, the run stays `failed` with a `report.failed` audit entry. There is no re-run endpoint; trigger a new run.
- After downtime, each schedule gets one catch-up run.
- **CSV only.** XLSX was measured and dropped: it was about ten times slower to write than CSV, and one sheet holds at most 1,048,576 rows. Zip packaging is available.
- Cells that look like formulas are neutralised. A template field's `format` is not applied.
- Email goes out in batches of `SMTP_BATCH_SIZE`; a retry can resend earlier batches. Files over `EMAIL_MAX_ATTACHMENT_MB` fail. Set the `SMTP_*` variables to enable email.
- S3 delivery writes `<prefix>/reports/<run_id>/<file>` in the connector's bucket and records it in `file_s3_key`.

#### ClickHouse memory capacity

Each report query may use up to `CLICKHOUSE_REPORT_MAX_MEMORY_MB` (3072). A query that needs more fails the run without retry, and so, currently, does one that fails because the whole server is out of memory.

Keep **worker processes × reports per worker × cap** below ClickHouse's memory limit, with room left for consumer inserts and merges. A worker can run `REPORT_WORKER_CONCURRENCY + 1` reports at once (the extra slot is for the 10-second tick, which is idle most of the time). With the defaults that is 1 × 3 × 3072 MB = 9 GB, more than the 7.75 GB used in the scale test. On a server that size, set `REPORT_WORKER_CONCURRENCY=1`: 1 × 2 × 3072 MB = 6 GB.

Results of the 100M-row test: [docs/scale-test.md](docs/scale-test.md).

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
arq app.worker.WorkerSettings  # report worker
python scripts/mock_kafka_producer.py --leads 10 [--org-id N]   # test events from existing leads
pytest tests
```

ClickHouse migrations: one statement per file, safe to re-run, never edit an applied file.
