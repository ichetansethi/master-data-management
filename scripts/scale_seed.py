"""Generate the scale-test data inside ClickHouse.

    python scripts/scale_seed.py [--scale 0.1]   # drops and rebuilds call_reporting_scale

Deterministic apart from the 12-month window, which ends yesterday.
Merges are stopped before corrections are inserted, so they stay unmerged
until scripts/scale_query.py --merge.
"""
import argparse
import re
import time
from datetime import date, timedelta

from scale_common import DATABASE, ROOT, client, org_sizes

SEED = 42
CHUNK = 5_000_000

CALLS = """
INSERT INTO call_core
WITH cityHash64({seed}, {org}, number, 1) AS h1, cityHash64({seed}, {org}, number, 2) AS h2,
     cityHash64({seed}, {org}, number, 3) AS h3,
     multiIf(h1 % 100 < 25, 'answered', h1 % 100 < 70, 'no_answer', h1 % 100 < 88, 'busy', 'failed') AS status,
     toDateTime64('{first} 00:00:00', 3, 'UTC') + h3 % (365 * 86400) AS started
SELECT lower(hex(sipHash128({seed}, {org}, number))), {org},
       reinterpretAsUUID(sipHash128({seed}, 'lead', {org}, number)),
       concat('cust-', toString(h2 % {customers})), concat('camp-', toString(h2 % 20)),
       status, if(status = 'answered', 15 + h2 % 600, 0), ['hi','en','ta','mr'][1 + h2 % 4],
       started, toDate(started), 1,
       toJSONString(map('city', ['Pune','Mumbai','Delhi','Chennai','Jaipur'][1 + h3 % 5],
                        'loan_type', ['home','personal','vehicle','gold'][1 + intDiv(h3, 5) % 4],
                        'dpd', toString(h3 % 180), 'outstanding', toString(1000 + h3 % 900000)))
FROM numbers({start}, {count})
"""

CORRECTIONS = """
INSERT INTO call_core
SELECT call_id, client_id, lead_id, customer_id, campaign_id, call_status, duration_seconds + 1,
       language, call_started_at, call_date, 2, lead_attributes
FROM call_core WHERE client_id = {org} AND cityHash64(call_id, 'fix') % 20 = 0
"""

AUDITS = """
INSERT INTO call_audit_parameters
SELECT call_id, client_id, call_date,
       arrayJoin(['greeting','identity_verification','disclosure','closing']) AS parameter,
       cityHash64(call_id, parameter) % 11 AS score, score / 10, if(score >= 5, 'yes', 'no'),
       concat(parameter, ' scored ', toString(score), ' out of 10'),
       reinterpretAsUUID(sipHash128(call_id, 1)), 1
FROM call_core WHERE client_id = {org} AND call_status = 'answered' AND event_version = 1
"""

REANALYSIS = """
INSERT INTO call_audit_parameters
SELECT call_id, client_id, call_date, audit_parameter_id, score, normalized_score, answer,
       justification, reinterpretAsUUID(sipHash128(call_id, 2)), 2
FROM call_audit_parameters
WHERE client_id = {org} AND analysis_version = 1 AND cityHash64(call_id, 'again') % 20 = 0
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=float, default=1.0)
    scale = parser.parse_args().scale
    first = date.today() - timedelta(days=365)
    began = time.monotonic()

    admin = client(database=None)
    admin.command(f"DROP DATABASE IF EXISTS {DATABASE} SYNC")
    admin.command(f"CREATE DATABASE {DATABASE}")
    db = client()
    for path in sorted((ROOT / "clickhouse" / "migrations").glob("*.sql")):
        db.command(re.sub(r";\s*$", "", path.read_text().strip()))

    sizes = org_sizes(scale)
    for org, total in sizes.items():
        for start in range(0, total, CHUNK):
            db.command(CALLS.format(seed=SEED, org=org, first=first, customers=total // 3 + 1,
                                    start=start, count=min(CHUNK, total - start)))
        db.command(AUDITS.format(org=org))
        print(f"org {org}: {total:,} calls, {time.monotonic() - began:.0f}s", flush=True)

    for table in ("call_core", "call_audit_parameters"):
        db.command(f"SYSTEM STOP MERGES {DATABASE}.{table}")
    for org in sizes:
        db.command(CORRECTIONS.format(org=org))
        db.command(REANALYSIS.format(org=org))

    for row in db.query(
        "SELECT table, sum(rows), formatReadableSize(sum(bytes_on_disk)), count() "
        f"FROM system.parts WHERE database = '{DATABASE}' AND active GROUP BY table ORDER BY table"
    ).result_rows:
        print(f"{row[0]}: {row[1]:,} rows, {row[2]}, {row[3]} parts")
    print(f"seeded in {time.monotonic() - began:.0f}s")


if __name__ == "__main__":
    main()
