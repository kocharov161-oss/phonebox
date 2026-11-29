"""One owner grant and two signed messages: execute, then read back its receipt."""

import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time

from actions import HEX64, parse_rule, trusted
from operations import ID, REQUEST_ID, Operation


GRANT_FILE = Path("/run/icc-fleet/grant.json")
SIGNING_KEY = Path("/etc/icc-control/fleet-signing")
ALLOWED_SIGNERS = Path("/etc/icc-control/fleet-allowed-signers")
NAMESPACE = "icc-fleet-v1"
GRANT_FIELDS = {"id", "actor", "activated", "deadline", "target", "machine", "code", "action", "resource"}
RECEIPT_WINDOW = 300


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def protected_json(path, limit=16384):
    if not trusted(path) or not 0 < path.stat().st_size <= limit:
        raise ValueError("Invalid protected ICC file")
    return json.loads(path.read_bytes())


def check_grant(grant):
    if not isinstance(grant, dict) or set(grant) != GRANT_FIELDS:
        raise ValueError("Invalid grant fields")
    formats = {"id": REQUEST_ID, "actor": HEX64, "target": ID, "machine": HEX64, "code": ID}
    if any(not isinstance(grant[key], str) or not pattern.fullmatch(grant[key]) for key, pattern in formats.items()):
        raise ValueError("Invalid grant identity")
    start, deadline = grant["activated"], grant["deadline"]
    if type(start) is not int or type(deadline) is not int or not 0 < deadline - start <= 300:
        raise ValueError("Invalid grant window")
    if not grant["code"].startswith("fleet-") or not isinstance(grant["action"], str):
        raise ValueError("Invalid fleet action")
    return parse_rule(grant["target"], grant["machine"], {
        "id": grant["code"], "action": grant["action"], "resource": grant["resource"],
    })


def active_grant(path=None, now=None):
    try:
        data = protected_json(path or GRANT_FILE, 2048)
        check_grant(data)
        current = time.time() if now is None else now
        if data["activated"] <= current < data["deadline"]:
            return data
    except (OSError, TypeError, ValueError, KeyError):
        pass
    return None


def operation(grant):
    rule = check_grant(grant)
    return Operation(rule.target, rule.code, rule.name, rule.category, None, rule.risk,
                     hashlib.sha256(canonical(grant)).hexdigest(), grant["actor"], grant["deadline"],
                     confirmation=True, resource=rule.resource)


def sign(grant, request_id, purpose):
    if not trusted(SIGNING_KEY) or SIGNING_KEY.stat().st_mode & 0o077:
        raise ValueError("Invalid operator signing key")
    payload = canonical(dict(grant=grant, request=request_id, purpose=purpose))
    signed = subprocess.run(["/usr/bin/ssh-keygen", "-Y", "sign", "-n", NAMESPACE, "-f", str(SIGNING_KEY)],
                            input=payload, capture_output=True, check=True, timeout=5)
    return canonical(dict(payload=base64.b64encode(payload).decode(),
                          signature=base64.b64encode(signed.stdout).decode()))


def verify(wire):
    if not trusted(ALLOWED_SIGNERS) or not 0 < ALLOWED_SIGNERS.stat().st_size <= 4096:
        raise ValueError("Invalid owner verification policy")
    packet = json.loads(wire)
    if not isinstance(packet, dict) or set(packet) != {"payload", "signature"}:
        raise ValueError("Invalid signed packet")
    payload = base64.b64decode(packet["payload"], validate=True)
    signature = base64.b64decode(packet["signature"], validate=True)
    with tempfile.NamedTemporaryFile() as sig:
        sig.write(signature)
        sig.flush()
        subprocess.run(["/usr/bin/ssh-keygen", "-Y", "verify", "-n", NAMESPACE, "-f",
                        str(ALLOWED_SIGNERS), "-I", "icc-owner", "-s", sig.name],
                       input=payload, capture_output=True, check=True, timeout=5)
    data = json.loads(payload)
    if (not isinstance(data, dict) or set(data) != {"grant", "request", "purpose"}
            or not isinstance(data["request"], str) or not REQUEST_ID.fullmatch(data["request"])
            or data["purpose"] not in ("execute", "receipt") or payload != canonical(data)):
        raise ValueError("Invalid message")
    check_grant(data["grant"])
    return data
