"""One five-minute Laboratory timesyncd lease, with execution delegated to the existing owner transport."""

from hashlib import sha256
import json
from pathlib import Path
import re
import time

from actions import trusted
from operations import Operation


LEASE = Path("/etc/icc-control/laboratory-timesyncd.json")
TARGET = "laboratory-oracle"
CODE = "lab-timesyncd-restart"


def operation(path=LEASE, now=None):
    now = time.time() if now is None else now
    try:
        if not trusted(path) or not 1 <= path.stat().st_size <= 512:
            return None
        lease = json.loads(path.read_bytes())
        if set(lease) != {"actor", "id", "activated", "deadline"}:
            return None
        actor, token = lease["actor"], lease["id"]
        start, deadline = lease["activated"], lease["deadline"]
        if (not re.fullmatch(r"[a-f0-9]{64}", actor) or not re.fullmatch(r"[a-f0-9]{32}", token)
                or type(start) is not int or type(deadline) is not int
                or deadline != start + 300 or not start <= now < deadline):
            return None
        binding = sha256(json.dumps([TARGET, CODE, actor, token, start, deadline], separators=(",", ":")).encode()).hexdigest()
        return Operation(TARGET, CODE, "Перезапустить systemd-timesyncd.service", "services", None, "change",
                         binding, actor, deadline)
    except (OSError, TypeError, ValueError):
        return None
