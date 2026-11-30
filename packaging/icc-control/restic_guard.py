"""Serialize ICEBOOK's existing scheduled script and a snapshot-only manual path."""

import fcntl
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time


CONFIG = Path("/etc/icc-control/restic.json")
LOCK = Path("/run/icc-restic/backup.lock")
SCHEDULED = Path("/usr/local/sbin/icebook-backup")
RESTIC = "/usr/bin/restic"
ENV = {"PATH": "/usr/sbin:/usr/bin:/bin", "LC_ALL": "C"}
SNAPSHOT = re.compile(r"[a-f0-9]{8,64}\Z")


class BackupBusy(Exception):
    """A scheduled or manual run owns the shared lock."""


def trusted(path):
    info = path.stat()
    return path.is_file() and not path.is_symlink() and info.st_uid == 0 and not info.st_mode & 0o022


def run(mode, deadline=None):
    if mode not in ("scheduled", "manual"):
        raise ValueError("Unknown backup mode")
    LOCK.parent.mkdir(mode=0o700, exist_ok=True)
    parent = LOCK.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o077:
        raise ValueError("Unsafe backup lock directory")
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if info.st_uid != 0 or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_nlink != 1:
            raise ValueError("Unsafe backup lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if mode == "manual" else 0))
        except BlockingIOError as error:
            raise BackupBusy from error
        if mode == "scheduled":
            # Keep the routine backup independent of ICC configuration or the signing key.
            if not trusted(SCHEDULED):
                raise ValueError("Unsafe scheduled backup script")
            subprocess.run([str(SCHEDULED)], env=ENV, pass_fds=(fd,), check=True)
            return None
        return manual(fd, deadline)
    finally:
        # Do not explicitly unlock. A child still writing after its parent died retains this open file description.
        os.close(fd)


def manual(fd, deadline):
    if not trusted(CONFIG) or not 0 < CONFIG.stat().st_size <= 4096:
        raise ValueError("Invalid manual backup policy")
    config = json.loads(CONFIG.read_bytes())
    if set(config) != {"script_sha256", "mount", "mount_source", "repository", "password_file", "paths", "excludes", "tags"}:
        raise ValueError("Invalid manual backup recipe")
    if not trusted(SCHEDULED) or hashlib.sha256(SCHEDULED.read_bytes()).hexdigest() != config["script_sha256"]:
        raise ValueError("Scheduled backup recipe has changed")
    mount = Path(config["mount"])
    repo = Path(config["repository"])
    password = Path(config["password_file"])
    paths, excludes, tags = config["paths"], config["excludes"], config["tags"]
    if (not mount.is_absolute() or mount.is_symlink() or not mount.is_mount()
            or not repo.is_absolute() or repo.resolve() != repo or not repo.is_relative_to(mount) or repo == mount
            or not password.is_absolute() or not trusted(password) or password.stat().st_mode & 0o077
            or not isinstance(paths, list) or not 1 <= len(paths) <= 20
            or any(not isinstance(p, str) or not Path(p).is_absolute() or "\x00" in p or "\n" in p for p in paths)
            or not all(isinstance(seq, list) and len(seq) <= 24 and all(isinstance(v, str) and 0 < len(v) <= 256
                       and "\x00" not in v and "\n" not in v for v in seq) for seq in (excludes, tags))):
        raise ValueError("Unsafe manual backup recipe")
    source = config["mount_source"]
    if not isinstance(source, str) or not source:
        raise ValueError("Invalid backup mount identity")
    by_uuid = source.startswith("UUID=")
    actual_mount = subprocess.check_output(["/usr/bin/findmnt", "-rn", "-o", "UUID" if by_uuid else "SOURCE",
                                           "--mountpoint", str(mount)],
                                           text=True, env=ENV, timeout=5).strip()
    if not actual_mount or actual_mount != (source.removeprefix("UUID=") if by_uuid else source):
        raise ValueError("Backup mount identity changed")
    base = [RESTIC, "--no-cache", "-r", str(repo), "--password-file", str(password)]
    # Each option is joined to its value, so a path or filter cannot introduce a new flag.
    argv = [*base, "--json", "backup", "--one-file-system", *(f"--exclude={v}" for v in excludes),
            *(f"--tag={v}" for v in tags), "--", *paths]
    with tempfile.TemporaryFile() as output:
        if deadline is not None and time.time() >= deadline:
            raise ValueError("Manual backup grant expired before execution")
        subprocess.run(argv, stdout=output, stderr=subprocess.DEVNULL, env=ENV, pass_fds=(fd,),
                       check=True, timeout=1800)
        output.seek(0)
        snapshot = None
        for line in output:
            item = json.loads(line)
            if item.get("message_type") == "summary":
                snapshot = item.get("snapshot_id")
        if not isinstance(snapshot, str) or not SNAPSHOT.fullmatch(snapshot):
            raise RuntimeError("Manual Restic snapshot not verified")
    read = subprocess.check_output([*base, "--json", "snapshots", snapshot], env=ENV, pass_fds=(fd,),
                                   stderr=subprocess.DEVNULL, timeout=40)
    entries = json.loads(read)
    if len(entries) != 1 or not entries[0]["id"].startswith(snapshot):
        raise RuntimeError("New snapshot is missing from the repository")
    return dict(status="Новый снимок подтверждён", observed=time.time(),
                snapshot=datetime.fromisoformat(entries[0]["time"]).timestamp(), snapshotId=entries[0]["id"][:12])


if __name__ == "__main__":
    if os.geteuid() != 0 or sys.argv[1:] != ["scheduled"]:
        raise SystemExit(77)
    run("scheduled")
