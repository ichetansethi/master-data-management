"""Time report file writing and the writer's peak memory on the scale-test data.

Runs the worker's generate step (query stream -> file) in a fresh process per
case, so peak memory belongs to that case. Delivery is not included.

    python scripts/scale_write.py [--sizes 10000,100000]
"""
import argparse
import json
import os
import resource
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from scale_common import BASE_ORG, DATABASE, REPORT_SIZES, ROOT, snapshot


def child(org: int, export_format: str, zipped: bool) -> None:
    from app.services.report_runner import _generate

    snap = snapshot("both", export_format=export_format, package_as_zip=zipped)
    with tempfile.TemporaryDirectory() as tmp:
        began = time.monotonic()
        path, rows = _generate(uuid.uuid4(), org, snap, datetime.now(timezone.utc), Path(tmp))
        seconds = time.monotonic() - began
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform != "darwin":
            peak *= 1024  # Linux reports KiB, macOS bytes
        print(json.dumps({"rows": rows, "seconds": seconds, "peak": peak, "size": path.stat().st_size}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", default=",".join(map(str, REPORT_SIZES)))
    parser.add_argument("--child", nargs=3)
    args = parser.parse_args()
    if args.child:
        return child(int(args.child[0]), args.child[1], args.child[2] == "zip")

    env = dict(os.environ, CLICKHOUSE_DATABASE=DATABASE, REPORT_TIMEOUT_SECONDS="900")
    for size in map(int, args.sizes.split(",")):
        org = BASE_ORG + REPORT_SIZES.index(size)
        for export_format in ("csv", "xlsx"):
            for packaging in ("plain", "zip"):
                done = subprocess.run(
                    [sys.executable, __file__, "--child", str(org), export_format, packaging],
                    cwd=ROOT, env=env, capture_output=True, text=True,
                )
                label = f"target {size:>9,} {export_format:4} {packaging:5}"
                if done.returncode:
                    print(f"{label} FAILED {done.stderr.strip().splitlines()[-1][:200]}", flush=True)
                    continue
                r = json.loads(done.stdout.strip().splitlines()[-1])
                print(f"{label} rows {r['rows']:,}, {r['seconds']:.1f} s, "
                      f"peak {r['peak'] / 2**20:.0f} MiB, file {r['size'] / 2**20:.1f} MiB", flush=True)


if __name__ == "__main__":
    main()
