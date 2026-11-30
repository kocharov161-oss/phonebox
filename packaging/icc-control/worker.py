"""Unprivileged ICC worker behind the systemd-activated local socket."""

import json
from pathlib import Path
import re
import socket
import socketserver
import struct

from actions import action_available, action_catalog, registered
from fleet_protocol import active_grant, operation as fleet_operation
from fleet_reads import catalogue as fleet_read_catalogue
from laboratory_pilot import operation as laboratory_operation
from operations import OperationConflict, OperationForbidden, OperationJournal, OperationUnavailable, observation_catalog
from probes import read_probe_catalog


def dispatch(journal, envelope, uid=None):
    if isinstance(envelope, dict) and "owner" in envelope:
        if uid != 0:
            return 403, {}
        return owner_request(journal, envelope)
    fields = {"device", "method", "request"}
    if not isinstance(envelope, dict) or not (set(envelope) == fields or set(envelope) == fields | {"confirmation"}):
        return 422, {}
    supports_confirmation = envelope.get("confirmation") is True
    device = envelope["device"]
    if not isinstance(device, str) or not re.fullmatch(r"[a-f0-9]{64}", device):
        return 403, {}
    if envelope["method"] == "GET" and envelope["request"] is None:
        if not journal.is_authorized(device):
            return 403, {}
        operations = [op for op in journal.catalog(device) if supports_confirmation or not op.get("confirmation")]
        return 200, dict(operations=operations, entries=journal.recent(device))
    if envelope["method"] != "POST":
        return 422, {}
    request = envelope["request"]
    fields = {"id", "target", "code"}
    if not isinstance(request, dict) or not (set(request) == fields
            or set(request) == fields | {"confirm"} and request.get("confirm") is True):
        return 422, {}
    try:
        args = (device, request["id"], request["target"], request["code"])
        if "confirm" in request:
            if not supports_confirmation:
                return 422, {}
            return 200, journal.confirm(*args)
        return 200, journal.request(*args, supports_confirmation=supports_confirmation)
    except OperationConflict:
        return 409, {}
    except OperationForbidden:
        return 403, {}
    except (OperationUnavailable, ValueError):
        return 422, {}


def owner_request(journal, envelope):
    try:
        args = {key: value for key, value in envelope.items() if key != "owner"}
        if envelope["owner"] == "claim" and set(args) == {"actor", "id", "target", "code", "binding", "deadline", "critical"}:
            args["request_id"] = args.pop("id")
            journal.owner_claim(**args)
        elif envelope["owner"] == "finish" and set(args) == {"id", "state", "result", "error"}:
            args["request_id"] = args.pop("id")
            journal.owner_finish(**args)
        else:
            return 422, {}
    except OperationForbidden:
        return 403, {}
    except OperationConflict:
        return 409, {}
    except (ValueError, TypeError):
        return 422, {}
    return 200, {}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        try:
            data = self.rfile.read(1025)
            if len(data) > 1024:
                return
            _, uid, _ = struct.unpack("3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            status, body = dispatch(self.server.journal, json.loads(data), uid)
        except (ValueError, TypeError):
            status, body = 422, {}
        except Exception:
            status, body = 503, {}
        try:
            self.wfile.write(json.dumps(dict(status=status, body=body), ensure_ascii=False).encode())
        except OSError:
            pass  # Client may time out after this request was durably accepted.


def main():
    registry = Path("/etc/icc/registry.json")
    panel = Path("/run/icc-view/panel.json")
    catalogue = observation_catalog(registry, panel) + read_probe_catalog(registry, Path("/run/icc-journal/summary.json"))
    catalogue += fleet_read_catalogue(registry)
    try:
        catalogue += action_catalog()
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        print("ICC owner policy unavailable; read-only operations enabled", flush=True)
    def delegated():
        grant = active_grant()
        operation = fleet_operation(grant) if grant is not None else laboratory_operation()
        if operation is None:
            return None
        try:
            targets = json.loads(registry.read_bytes())["targets"]
            kinds = {"ssh", "local"} if grant is not None and grant["action"] != "reboot" else {"ssh"}
            if any(target.get("id") == operation.target and target.get("kind") in kinds
                   and target.get("lifecycle") == "active" for target in targets):
                return operation
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            pass
        return None

    journal = OperationJournal(Path("/var/lib/icc-control/operations.db"), catalogue, is_authorized=registered,
                               action_available=action_available, delegated_operation=delegated)
    try:
        with socketserver.ThreadingUnixStreamServer("", Handler, bind_and_activate=False) as server:
            server.socket.close()
            server.socket = socket.socket(fileno=3)
            server.journal = journal
            server.serve_forever()
    finally:
        journal.close()


if __name__ == "__main__":
    main()
