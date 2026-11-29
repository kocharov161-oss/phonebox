#!/usr/bin/python3
"""Publish structured metadata from explicitly selected ICC units."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from actions import DOCKER_INVENTORY, observed_containers


UNITS = ("icc-control.service", "icc-collector.service", "icc-prometheus.service", "phonebox-remote.service")


def main():
    cmd = ["/usr/bin/journalctl", "--no-pager", "--output=json", "--output-fields=PRIORITY,UNIT,_SYSTEMD_UNIT",
           "--since=-24h", "--lines=24", *(f"--unit={unit}" for unit in UNITS)]
    stream = subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=True)
    entries = []
    for raw in stream.stdout.splitlines():
        row = json.loads(raw)
        when, priority = row.get("__REALTIME_TIMESTAMP"), row.get("PRIORITY")
        unit = row.get("UNIT") or row.get("_SYSTEMD_UNIT")
        if unit not in UNITS or not isinstance(priority, str) or not re.fullmatch(r"[0-7]", priority):
            continue
        if not isinstance(when, str) or not re.fullmatch(r"[0-9]{10,20}", when):
            continue
        entries.append(dict(unit=unit, time=int(when) / 1_000_000, priority=int(priority)))
    store(Path("/run/icc-journal/summary.json"),
          dict(observed=time.time(), status="События разрешённых служб за 24 часа", events=entries))
    try:
        store(DOCKER_INVENTORY, observed_containers())
    except (OSError, TypeError, ValueError, KeyError):
        store(DOCKER_INVENTORY, dict(observed=time.time(), ids=[]))


def store(output, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(value, f)
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            temp.replace(output)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
