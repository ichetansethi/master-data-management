# Milestone 6: 100M-row scale test

Run on 2027-01-01 on one laptop: Docker limited to 10 CPUs and 7.75 GB, ClickHouse 25.8.
The figures describe that machine, not production.

XLSX export was removed after this run, so the XLSX figures below are historical.

## Result

| Pass mark | Result |
|---|---|
| 1.6M-row query under 5 s | Pass: 0.76 s unmerged, 0.48 s merged (median, lead and audit columns) |
| Every size generated within 900 s | Pass: slowest was 331 s (5M rows, zipped XLSX) |
| Writer memory under 500 MB | Pass: peak 222 MiB |
| Consumer at least 2,000 events/s | Pass: about 20,000 at batch 500, 59,000 at batch 5,000 |

One failure outside the pass marks: **four 5M-row reports at once, with parts unmerged, exceeded
ClickHouse's memory limit.** The default `REPORT_WORKER_CONCURRENCY=2` stayed within it.

## Data

105M `call_core` rows (7.6 GiB) and 105M `call_audit_parameters` rows (2.5 GiB), including 5%
corrections and re-analyses. 50 orgs; five sized for the report sizes below, 45 small ones. Dates are
spread evenly over 12 months, so there are no daily or seasonal peaks. Loading took 555 s.

## Queries (`last_30_days`)

Median of five runs after a first run, and peak ClickHouse memory. "Unmerged" had 744 and 730 parts;
"merged" had 12 each, after `OPTIMIZE FINAL`.

| Rows | Columns | Unmerged | Merged |
|---|---|---|---|
| 10k | lead + audit | 35 ms, 19 MiB | 18 ms, 16 MiB |
| 100k | lead + audit | 69 ms, 78 MiB | 61 ms, 42 MiB |
| 500k | lead + audit | 375 ms, 232 MiB | 224 ms, 205 MiB |
| 1.6M | plain | 144 ms, 188 MiB | 59 ms, 129 MiB |
| 1.6M | lead + audit | 758 ms, 694 MiB | 479 ms, 648 MiB |
| 5M | plain | 520 ms, 403 MiB | 292 ms, 195 MiB |
| 5M | lead + audit | 5.7 s, 1554 MiB | 2.8 s, 1448 MiB |

Reports at once (lead + audit), wall time:

| | 1 | 2 | 4 |
|---|---|---|---|
| 1.6M unmerged | 1.7 s | 1.6 s | 4.7 s |
| 1.6M merged | 0.8 s | 2.0 s | 2.9 s |
| 5M unmerged | 6.5 s | 12.1 s | out of memory |
| 5M merged | 2.8 s | 5.3 s | 14.4 s |

## File writing (lead + audit columns)

| Rows | CSV | CSV zipped | XLSX | CSV / zipped / XLSX size |
|---|---|---|---|---|
| 10k | 0.1 s | 0.2 s | 0.7 s | 1.0 / 0.3 / 0.6 MiB |
| 100k | 0.7 s | 0.9 s | 6.3 s | 9.5 / 3.0 / 6.1 MiB |
| 500k | 3.1 s | 4.3 s | 32 s | 48 / 15 / 30 MiB |
| 1.6M | 9.4 s | 13.5 s | 102 s | 153 / 49 / 98 MiB |
| 5M | 29 s | 41 s | 317 s | 482 / 154 / 306 MiB |

- XLSX is about ten times slower than CSV. Zipping it saves almost nothing.
- Past about 500k rows a zipped CSV is over the 20 MB email limit, so use S3 delivery.

## Consumer

1M preloaded events (3 `call.completed` per `call.analyzed`), 3 partitions, one consumer.

| `KAFKA_CONSUMER_MAX_RECORDS` | Events/s | Average batch | New ClickHouse parts |
|---|---|---|---|
| 500 | 20,000 | 499 | 4,002 |
| 5,000 | 59,000 | 4,878 | 410 |
| 20,000 | 59,000 | 4,878 | 410 |

The default is now 5,000. Going higher does nothing: Kafka's per-partition fetch size caps a batch
near 4,900 events.

## Not measured

- Delivery: no email send or S3 upload of large files.
- The full arq worker, or several files being written at once. Writing was timed by calling the
  worker's generate step, one process per case.
- Queries while the consumer is inserting.
- A cold operating-system cache.

## Reproduce

```
docker compose up -d
python scripts/scale_seed.py          # about 10 minutes, about 10 GiB
python scripts/scale_query.py
python scripts/scale_query.py --merge
python scripts/scale_write.py
python scripts/scale_consumer.py
```

Everything is in the `call_reporting_scale` database and the `scale-*` Kafka topics. Remove them with
`DROP DATABASE call_reporting_scale` and by deleting the topics.

## Decisions after the test

- **Consumer batch size:** the default `KAFKA_CONSUMER_MAX_RECORDS` went from 500 to 5,000.
- **Memory cap:** each report query is limited to `CLICKHOUSE_REPORT_MAX_MEMORY_MB` (3072). A report
  over its own cap fails without retry; a server-wide out-of-memory error is retried. The capacity rule is in the README.
- **XLSX:** measured and dropped. Reports are CSV only: XLSX was about ten times slower, and one
  sheet holds at most 1,048,576 rows.

