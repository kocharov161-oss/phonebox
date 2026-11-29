"""Run a single owner-authorized Laboratory Oracle request from New Oracle."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time

from actions import bridge, registered
from laboratory_pilot import CODE, LEASE, TARGET, operation


PRIVATE = Path("/run/icc-lab-pilot")
DATABASE = Path("/var/lib/icc-control/operations.db")
KEY = PRIVATE / "identity"
HOST_KEY = PRIVATE / "known_hosts"
ACCOUNT = "icc-lab-pilot@10.0.0.82"


def ssh(command):
    return subprocess.run(
        ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-n",
         "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "GlobalKnownHostsFile=/dev/null",
         "-o", f"UserKnownHostsFile={HOST_KEY}", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
         "-o", "PreferredAuthentications=publickey", "-o", "HostKeyAlgorithms=ssh-ed25519",
         "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=4",
         "-o", "ServerAliveCountMax=2", "-b", "10.0.0.94", "-i", str(KEY), ACCOUNT, command],
        capture_output=True, encoding="utf-8", errors="replace", timeout=65,
    )


def proposal(grant):
    with sqlite3.connect(f"file:{DATABASE}?mode=ro", uri=True, timeout=3) as db:
        return db.execute("""SELECT operation.id FROM operation JOIN operation_approval USING(id)
                              WHERE actor=? AND target=? AND code=? AND binding=? AND state='awaiting-approval'
                              ORDER BY created,id LIMIT 1""",
                          (grant.approved_actor, TARGET, CODE, grant.binding)).fetchone()


def main():
    state, result, error, request_id, claimed = "failed", None, "target-unverified", None, False
    try:
        if os.geteuid() != 0:
            raise RuntimeError("root-owned service required")
        lease = json.loads(LEASE.read_bytes())
        while time.time() < lease["activated"]:
            time.sleep(.25)
        grant = operation()
        if grant is None or not registered(grant.approved_actor):
            raise RuntimeError("pilot scope inactive")
        guard = ssh("icc-pilot-deny")
        if guard.returncode != 77 or guard.stdout.strip() != "ICC operation refused":
            raise RuntimeError("forced command guard not verified")

        while not (entry := proposal(grant)) and time.time() < grant.deadline:
            time.sleep(.6)
        if not entry or operation() != grant or not registered(grant.approved_actor):
            raise RuntimeError("no valid authorized request")
        request_id = entry[0]
        claim = dict(owner="claim", actor=grant.approved_actor, id=request_id, target=TARGET, code=CODE,
                     binding=grant.binding, deadline=grant.deadline, critical=False)
        bridge(claim)
        claimed = True
        if operation() != grant or not registered(grant.approved_actor):
            raise RuntimeError("owner authorization revoked")
        try:
            bridge(claim)
        except RuntimeError as denied:
            if str(denied) != "Owner request refused":
                raise
        else:
            raise RuntimeError("duplicate claim accepted")
        if operation() != grant or not registered(grant.approved_actor):
            raise RuntimeError("owner authorization invalidated")

        receipt = ssh("icc-timesyncd-restart")
        if receipt.returncode:
            raise RuntimeError("target restart result unavailable")
        target = json.loads(receipt.stdout)
        if (set(target) != {"before", "after", "service", "ntp", "observed", "revoked"}
                or type(target["before"]) is not int or type(target["after"]) is not int
                or not 0 < target["before"] or not 0 < target["after"] or target["before"] == target["after"]
                or target["service"] != "active" or target["ntp"] != "synchronized" or target["revoked"] is not True):
            raise RuntimeError("target restart receipt invalid")
        duplicate = ssh("icc-timesyncd-restart")
        if duplicate.returncode != 255 or "Permission denied (publickey" not in duplicate.stderr:
            raise RuntimeError("target key revocation not verified")
        state, error = "succeeded", None
        result = dict(status="Служба активна, получена новая синхронизация времени",
                      observed=target["observed"], previousPid=target["before"], currentPid=target["after"],
                      source="New Oracle", target="Laboratory Oracle", replayDenied=True, accessRevoked=True)
    except (OSError, RuntimeError, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError):
        print("ICC Laboratory pilot stopped without a verified receipt", flush=True)
    finally:
        if os.geteuid() == 0:
            LEASE.unlink(missing_ok=True)
            KEY.unlink(missing_ok=True)
            KEY.with_suffix(".pub").unlink(missing_ok=True)
        if claimed:
            bridge(dict(owner="finish", id=request_id, state=state, result=result, error=error))
    if state != "succeeded":
        raise SystemExit(1)
    print("ICC Laboratory pilot verified and revoked", flush=True)


if __name__ == "__main__":
    main()
