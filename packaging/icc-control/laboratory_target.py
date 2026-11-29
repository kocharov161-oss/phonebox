"""Target-side guard for the temporary Laboratory Oracle timesyncd pilot."""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time


DIRECTORY = Path("/opt/icc-lab-pilot")
GRANT = DIRECTORY / "grant.json"
AUTH = DIRECTORY / "home/.ssh/authorized_keys"
SUDO = Path("/etc/sudoers.d/icc-lab-pilot")
USED = DIRECTORY / "claimed"
UNIT = "systemd-timesyncd.service"
SYNC = Path("/run/systemd/timesync/synchronized")
COMMAND = "icc-timesyncd-restart"


def command(*argv, timeout=8):
    return subprocess.run(argv, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, timeout=timeout).stdout


def state():
    unit = command("/usr/bin/systemctl", "show", "-p",
                   "Id,LoadState,ActiveState,SubState,MainPID,ExecMainStartTimestampMonotonic", UNIT)
    clock = command("/usr/bin/timedatectl", "show", "-p", "NTP", "-p", "NTPSynchronized")
    return dict(line.split("=", 1) for line in (unit + clock).splitlines())


def ready(current):
    return all(current.get(key) == value for key, value in (
        ("Id", UNIT), ("LoadState", "loaded"), ("ActiveState", "active"), ("SubState", "running"),
        ("NTP", "yes"), ("NTPSynchronized", "yes"),
    )) and int(current["MainPID"]) > 0


def revoke():
    AUTH.unlink(missing_ok=True)
    SUDO.unlink(missing_ok=True)
    GRANT.unlink(missing_ok=True)


def restart():
    with (DIRECTORY / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        grant = json.loads(GRANT.read_bytes())
        start, deadline = grant["activated"], grant["deadline"]
        if type(start) is not int or type(deadline) is not int or deadline != start + 300:
            raise ValueError("invalid lease")
        if not start <= time.time() < deadline or USED.exists():
            raise ValueError("inactive lease")
        before = state()
        before_sync = SYNC.stat().st_mtime
        if not ready(before) or not start <= time.time() < deadline:
            raise ValueError("service precondition")
        with USED.open("x") as used:
            used.write(str(int(time.time())) + "\n")
            used.flush()
            os.fsync(used.fileno())
        revoke()
        issued = time.time()
        if issued >= deadline:
            raise ValueError("lease expired before restart")
        command("/usr/bin/systemctl", "restart", UNIT, timeout=18)

    limit = time.monotonic() + 36
    while time.monotonic() < limit:
        after = state()
        try:
            fresh_sync = SYNC.stat().st_mtime > before_sync and SYNC.stat().st_mtime >= issued
        except FileNotFoundError:
            fresh_sync = False
        if (ready(after) and fresh_sync and after["MainPID"] != before["MainPID"]
                and int(after["ExecMainStartTimestampMonotonic"]) > int(before["ExecMainStartTimestampMonotonic"])):
            print(json.dumps(dict(before=int(before["MainPID"]), after=int(after["MainPID"]), service="active",
                                  ntp="synchronized", observed=time.time(), revoked=True)), flush=True)
            return
        time.sleep(1)
    raise ValueError("restart synchronization was not verified")


if __name__ == "__main__":
    try:
        if os.geteuid() == 0 and sys.argv[1:] == ["revoke"]:
            revoke()
        elif os.geteuid() == 0 and sys.argv[1:] == ["restart"]:
            restart()
        elif os.geteuid() != 0 and not sys.argv[1:] and os.environ.get("SSH_ORIGINAL_COMMAND") == COMMAND:
            os.execv("/usr/bin/sudo", ["sudo", "-n", "--", "/usr/bin/python3", "-I", "-B", __file__, "restart"])
        else:
            print("ICC operation refused", flush=True)
            sys.exit(77)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("ICC operation was refused or its result could not be verified", flush=True)
        sys.exit(78)
