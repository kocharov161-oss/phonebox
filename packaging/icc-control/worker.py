"""Read-only ICC worker behind the systemd-activated local socket."""

import json
from pathlib import Path
import re
import socket
import socketserver

from operations import OperationConflict, OperationJournal, OperationUnavailable, observation_catalog


def dispatch(journal, envelope):
    if not isinstance(envelope, dict) or set(envelope) != {"device", "method", "request"}:
        return 422, {}
    device = envelope["device"]
    if not isinstance(device, str) or not re.fullmatch(r"[a-f0-9]{64}", device):
        return 403, {}
    if envelope["method"] == "GET" and envelope["request"] is None:
        return 200, dict(operations=journal.catalog(), entries=journal.recent(device))
    if envelope["method"] != "POST":
        return 422, {}
    request = envelope["request"]
    if not isinstance(request, dict) or set(request) != {"id", "target", "code"}:
        return 422, {}
    try:
        return 200, journal.request(device, request["id"], request["target"], request["code"])
    except OperationConflict:
        return 409, {}
    except (OperationUnavailable, ValueError):
        return 422, {}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        try:
            data = self.rfile.read(1025)
            if len(data) > 1024:
                return
            status, body = dispatch(self.server.journal, json.loads(data))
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
    journal = OperationJournal(Path("/var/lib/icc-control/operations.db"), observation_catalog(registry, panel))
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
