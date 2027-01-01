"""Time report queries and their ClickHouse memory on the scale-test data.

    python scripts/scale_query.py                # with corrections still unmerged
    python scripts/scale_query.py --merge        # merge everything first

"first" is the run after dropping ClickHouse's own caches (the OS cache stays).
Results are discarded on the server (FORMAT Null).
"""
import argparse
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from scale_common import BASE_ORG, DATABASE, REPORT_SIZES, client, snapshot

from app.reporting.query_engine import build_report_query


def run(db, query, query_id: str, **settings):
    db.raw_query(query.sql, parameters=query.parameters, fmt="Null",
                 settings={"log_comment": query_id, **settings})


def stats(db, query_id: str) -> tuple[int, float]:
    db.command("SYSTEM FLUSH LOGS")
    rows = db.query(
        "SELECT query_duration_ms, memory_usage FROM system.query_log "
        "WHERE log_comment = {id:String} AND type != 'QueryStart' ORDER BY event_time_microseconds",
        parameters={"id": query_id},
    ).result_rows
    return rows[-1][0], rows[-1][1] / 2**20


def measure(db, query, **settings) -> str:
    for cache in ("MARK CACHE", "UNCOMPRESSED CACHE", "QUERY CONDITION CACHE"):
        db.command(f"SYSTEM DROP {cache}")
    times, peak = [], 0.0
    try:
        for _ in range(6):
            query_id = str(uuid.uuid4())
            run(db, query, query_id, **settings)
            ms, mib = stats(db, query_id)
            times.append(ms)
            peak = max(peak, mib)
    except Exception as exc:
        return f"FAILED {str(exc)[:160]}"
    return f"first {times[0]} ms, median {statistics.median(times[1:]):.0f} ms, peak {peak:.0f} MiB"


def concurrent(query, workers: int) -> str:
    ids = [str(uuid.uuid4()) for _ in range(workers)]
    clients = [client() for _ in ids]
    began = time.monotonic()
    try:
        with ThreadPoolExecutor(workers) as pool:
            list(pool.map(lambda pair: run(pair[0], query, pair[1]), zip(clients, ids)))
    except Exception as exc:
        return f"FAILED {str(exc)[:160]}"
    wall = time.monotonic() - began
    peaks = [stats(clients[0], i)[1] for i in ids]
    return f"wall {wall:.1f} s, sum of peaks {sum(peaks):.0f} MiB"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--merge", action="store_true")
    merge = parser.parse_args().merge
    db = client()
    for table in ("call_core", "call_audit_parameters"):
        if merge:
            db.command(f"SYSTEM START MERGES {DATABASE}.{table}")
            began = time.monotonic()
            db.command(f"OPTIMIZE TABLE {table} FINAL")
            print(f"optimized {table} in {time.monotonic() - began:.0f} s", flush=True)
        parts = db.command(f"SELECT count() FROM system.parts WHERE database='{DATABASE}' AND table='{table}' AND active")
        print(f"{table}: {parts} active parts")

    now = datetime.now(timezone.utc)
    for i, size in enumerate(REPORT_SIZES):
        for columns in ("plain", "lead", "audit", "both"):
            query = build_report_query(snapshot(columns), BASE_ORG + i, now)
            if columns == "plain":
                rows = db.query(f"SELECT count() FROM ({query.sql})", parameters=query.parameters).result_rows[0][0]
                print(f"--- target {size:,}: {rows:,} rows")
            print(f"{columns:6} {measure(db, query)}", flush=True)

    for i in (3, 4):
        query = build_report_query(snapshot("both"), BASE_ORG + i, now)
        for workers in (1, 2, 4):
            print(f"concurrent target {REPORT_SIZES[i]:,} x{workers}: {concurrent(query, workers)}", flush=True)


if __name__ == "__main__":
    main()
