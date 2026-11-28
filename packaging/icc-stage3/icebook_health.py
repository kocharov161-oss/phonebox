#!/usr/bin/python3
"""Publish only disk health and the latest local Restic snapshot timestamp."""

import datetime
import json
import os
from pathlib import Path
import subprocess
import time

STATUS = Path("/var/lib/icc-health/status.json")
REPO = "/mnt/backup-hdd/icebook-backups"


def command(args, timeout):
    try:
        process = subprocess.run(args, capture_output=True, timeout=timeout)
        return process.returncode, json.loads(process.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return -1, None


def run():
    now = int(time.time())
    previous = {}
    try:
        previous = json.loads(STATUS.read_bytes())
    except (OSError, ValueError):
        pass
    data = {"at": now, "smart": {}}
    for label, device in (("NVMe", "/dev/nvme0n1"), ("Backup HDD", "/dev/sda")):
        _, result = command(["/usr/sbin/smartctl", "-j", "-H", "-n", "standby,3", device], 12)
        passed = result.get("smart_status", {}).get("passed") if isinstance(result, dict) else None
        if isinstance(passed, bool):
            data["smart"][label] = {"passed": passed, "at": now}
        elif isinstance(result, dict) and result.get("smartctl", {}).get("exit_status") == 3:
            data["smart"][label] = {"status": "standby", "at": now}
    backup = previous.get("backup", {})
    if now - backup.get("at", 0) >= 6 * 3600:
        backup = {"at": now}
        if not os.path.ismount("/mnt/backup-hdd"):
            backup["status"] = "unmounted"
        else:
            code, result = command(["/usr/bin/restic", "--no-cache", "--no-lock", "-r", REPO,
                                    "--password-file", "/etc/restic/icebook.pass",
                                    "snapshots", "--json", "--latest", "1"], 55)
            if code == 0 and isinstance(result, list):
                snapshots = [datetime.datetime.fromisoformat(item["time"]).timestamp() for item in result]
                backup["status"] = "ok" if snapshots else "missing"
                if snapshots:
                    backup["last_snapshot"] = int(max(snapshots))
            else:
                backup["status"] = "error"
    data["backup"] = backup
    temp = STATUS.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, separators=(",", ":"))
        os.fchmod(stream.fileno(), 0o644)
    os.replace(temp, STATUS)


if __name__ == "__main__":
    run()
