"""New Oracle owner service. Consume a confirmed grant and send one execute message."""

import ipaddress
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from actions import REGISTRY, bridge, registered, trusted
from fleet_protocol import (GRANT_FILE, RECEIPT_WINDOW, active_grant, check_grant, operation,
                            protected_json, sign)


DB = Path("/var/lib/icc-control/operations.db")
TRANSPORTS = Path("/etc/icc-control/fleet-transport.json")
IDENTITY = Path("/etc/icc-control/fleet-ssh")
HOSTS = Path("/etc/icc-control/fleet-known-hosts")
TARGET = Path("/opt/icc-control/fleet_target.py")
TERMINAL = {"failed", "succeeded", "interrupted"}


def endpoint(grant):
    registry = protected_json(REGISTRY, 131072)["targets"]
    nodes = [t for t in registry if t["id"] == grant["target"] and t["lifecycle"] == "active"]
    if len(nodes) != 1:
        raise ValueError("The target is absent from the active registry")
    node = nodes[0]
    if node["kind"] == "local":
        if grant["action"] == "reboot":
            raise ValueError("The New Oracle reboot requires its separate local owner path")
        return [sys.executable, "-I", "-B", str(TARGET)]
    transport = protected_json(TRANSPORTS)[node["id"]]
    if node["kind"] != "ssh" or set(transport) != {"source"}:
        raise ValueError("No authorized SSH transport for this target")
    destination = str(ipaddress.ip_address(node["address"]))
    source = str(ipaddress.ip_address(transport["source"]))
    if type(node["port"]) is not int or not 1 <= node["port"] <= 65535:
        raise ValueError("Invalid target port")
    if not trusted(IDENTITY) or IDENTITY.stat().st_mode & 0o077 or not trusted(HOSTS):
        raise ValueError("Untrusted SSH identity or host pins")
    return ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes", "-o", "IdentityAgent=none",
            "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes", "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", f"UserKnownHostsFile={HOSTS}", "-o", f"HostKeyAlias=icc-fleet-{node['id']}",
            "-o", "UpdateHostKeys=no", "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=4",
            "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2", "-o", "RequestTTY=no",
            "-b", source, "-i", str(IDENTITY), "-p", str(node["port"]), f"icc-operator@{destination}", "icc-fleet"]


def exchange(command, grant, request, purpose, timeout=12):
    wire = sign(grant, request, purpose)
    try:
        if purpose == "execute" and (active_grant() != grant or not registered(grant["actor"])):
            return dict(state="failed", result=None, error="authorization-expired")
        completed = subprocess.run(command, input=wire, capture_output=True, timeout=timeout)
        if completed.returncode or not 0 < len(completed.stdout) <= 3072:
            return None
        answer = json.loads(completed.stdout)
        if (not isinstance(answer, dict) or set(answer) != {"state", "result", "error"}
                or answer["state"] not in TERMINAL | {"issued", "running", "unknown"}
                or answer["result"] is not None and not isinstance(answer["result"], dict)
                or answer["error"] is not None and not isinstance(answer["error"], str)):
            return None
        return answer
    except (ValueError, OSError, TypeError, subprocess.SubprocessError):
        return None


def confirmed(op):
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=3) as db:
        return db.execute("""SELECT operation.id FROM operation JOIN operation_approval USING(id)
                              JOIN operation_confirmation USING(id)
                              WHERE actor=? AND target=? AND code=? AND binding=? AND state='awaiting-approval'
                              ORDER BY confirmed,id LIMIT 1""",
                          (op.approved_actor, op.target, op.code, op.binding)).fetchone()


def main():
    if os.geteuid() != 0:
        raise ValueError("The ICC owner service must run as root")
    grant = active_grant()
    if grant is None:
        return
    op = operation(grant)
    request_id = None
    claimed = False
    answer = dict(state="interrupted", result=None, error="outcome-unknown")
    try:
        command = endpoint(grant)
        while active_grant() == grant and registered(op.approved_actor):
            proposal = confirmed(op)
            if proposal is not None:
                request_id = proposal[0]
                break
            time.sleep(.5)
        if request_id is None or active_grant() != grant or not registered(op.approved_actor):
            return
        bridge(dict(owner="claim", actor=op.approved_actor, id=request_id, target=op.target, code=op.code,
                    binding=op.binding, deadline=op.deadline, critical=op.risk == "critical"))
        claimed = True
        if active_grant() != grant or endpoint(grant) != command or not registered(op.approved_actor):
            answer = dict(state="failed", result=None, error="authorization-expired")
            return
        rule = check_grant(grant)
        received = exchange(command, grant, request_id, "execute", 1850 if rule.action == "restic-run" else 40)
        if received is not None and received["state"] in TERMINAL:
            answer = received
            return
        # A closed SSH session does not establish whether execute reached the target.
        # Query only the original receipt, even when the action was a reboot.
        while time.time() < op.deadline + RECEIPT_WINDOW:
            received = exchange(command, grant, request_id, "receipt")
            if received is not None and received["state"] in TERMINAL and received["error"] != "target-refused":
                answer = received
                return
            time.sleep(3)
    finally:
        try:
            if claimed:
                bridge(dict(owner="finish", id=request_id, **answer))
        finally:
            try:
                if protected_json(GRANT_FILE, 2048) == grant:
                    GRANT_FILE.unlink()
            except (OSError, ValueError):
                pass


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError):
        raise SystemExit("ICC owner service could not verify the request or its outcome")
