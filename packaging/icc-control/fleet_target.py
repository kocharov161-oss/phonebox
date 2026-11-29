"""Target-side forced SSH command. Only signed, locally allowed actions reach execution."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from actions import parse_rule, perform, prepare
from fleet_protocol import RECEIPT_WINDOW, canonical, check_grant, protected_json, verify
from restic_guard import BackupBusy, run as run_restic


POLICY = Path("/etc/icc-control/fleet-target.json")
STATE = Path("/var/lib/icc-fleet-target")
MACHINE = Path("/etc/machine-id")
BOOT = Path("/proc/sys/kernel/random/boot_id")


def authorized_rule(grant):
    rule = check_grant(grant)
    policy = protected_json(POLICY)
    machine = hashlib.sha256(MACHINE.read_bytes().strip()).hexdigest()
    if (set(policy) != {"schema", "machine", "target", "actions"} or policy["schema"] != 1
            or grant["target"] != policy["target"] or machine != policy["machine"] or machine != grant["machine"]
            or not isinstance(policy["actions"], list) or len(policy["actions"]) > 32):
        raise ValueError("Target or local capability policy differs from the grant")
    candidates = [parse_rule(rule.target, machine, item) for item in policy["actions"]]
    if (len({c.code for c in candidates}) != len(candidates) or rule not in candidates
            or rule.action == "restic-run" and rule.target != "icebook"):
        raise ValueError("Action is not locally permitted")
    return rule


def result(state, data=None, error=None):
    return dict(state=state, result=data, error=error)


def execute(db, grant, request, rule, binding):
    if not grant["activated"] <= time.time() < grant["deadline"]:
        raise ValueError("Grant expired")
    with db:
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("INSERT INTO receipts VALUES (?,?,?,?)",
                       (grant["id"], request, binding, canonical(result("running")).decode()))
        except sqlite3.IntegrityError:
            return result("failed", error="permit-already-consumed")
    with (STATE / "execution.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            answer = result("failed", error="target-busy")
            save(db, request, answer)
            return answer
        try:
            before = None if rule.action == "restic-run" else prepare(rule)
            if rule != authorized_rule(grant) or not grant["activated"] <= time.time() < grant["deadline"]:
                raise ValueError("Target policy changed")
            if rule.action == "reboot":
                issued = result("issued", dict(previousBoot=before, observed=time.time()))
                save(db, request, issued)
            if rule.action == "restic-run":
                answer = result("succeeded", run_restic("manual", grant["deadline"]))
            else:
                state, data = perform(rule, before)
                answer = result(state, data)
        except BackupBusy:
            answer = result("failed", error="backup-busy")
        except subprocess.TimeoutExpired:
            answer = result("interrupted", error="outcome-unknown")
        except (OSError, RuntimeError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
            answer = result("failed", error="target-operation-unverified")
        save(db, request, answer)
        return answer


def save(db, request, answer):
    with db:
        db.execute("UPDATE receipts SET result=? WHERE request=?", (canonical(answer).decode(), request))


def handle(message):
    grant, request, purpose = message["grant"], message["request"], message["purpose"]
    rule = authorized_rule(grant)
    now = time.time()
    latest = grant["deadline"] + (RECEIPT_WINDOW if purpose == "receipt" else 0)
    if not grant["activated"] <= now < latest:
        raise ValueError("Grant is outside its permitted time")
    info = STATE.stat()
    if not STATE.is_dir() or STATE.is_symlink() or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError("Invalid receipt directory")
    binding = hashlib.sha256(canonical(grant)).hexdigest()
    with sqlite3.connect(STATE / "receipts.db", timeout=2) as db:
        db.execute("CREATE TABLE IF NOT EXISTS receipts (grant_id TEXT PRIMARY KEY, request TEXT UNIQUE, binding TEXT, result TEXT)")
        if purpose == "execute":
            answer = execute(db, grant, request, rule, binding)
        else:
            row = db.execute("SELECT result FROM receipts WHERE grant_id=? AND request=? AND binding=?",
                             (grant["id"], request, binding)).fetchone()
            answer = json.loads(row[0]) if row is not None else result("unknown")
            if answer["state"] == "issued" and answer["result"]["previousBoot"] != BOOT.read_text().strip():
                answer = result("succeeded", dict(status="Подтверждён новый цикл загрузки", observed=time.time()))
                save(db, request, answer)
    if answer["result"] is not None:
        answer["result"].pop("previousBoot", None)
    return answer


if __name__ == "__main__":
    try:
        if os.geteuid() != 0 or sys.argv[1:]:
            raise ValueError("Target interface requires its fixed sudo command")
        os.umask(0o077)
        data = sys.stdin.buffer.read(4097)
        if not data or len(data) > 4096:
            raise ValueError("Invalid wire length")
        reply = handle(verify(data))
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, subprocess.SubprocessError):
        reply = result("failed", error="target-refused")
    print(canonical(reply).decode(), flush=True)
