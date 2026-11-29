"""Allowlisted, bounded live diagnostics on a Linux target."""

import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from actions import UNIT
from fleet_protocol import canonical, protected_json
from operations import ID
from probes import TUNNEL, apt_candidates, route_probe


POLICY = Path("/etc/icc-control/fleet-read-target.json")


def journal(units):
    if not isinstance(units, list) or not 1 <= len(units) <= 12 or not all(
            isinstance(unit, str) and UNIT.fullmatch(unit) for unit in units):
        raise ValueError("Invalid diagnostic journal policy")
    filters = [arg for unit in units for arg in ("--unit", unit)]
    lines = subprocess.check_output(["/usr/bin/journalctl", *filters, "--since", "-24h", "--lines", "24",
                                      "--output=json", "--output-fields=_SYSTEMD_UNIT,PRIORITY", "--no-pager"],
                                     text=True, stderr=subprocess.DEVNULL, timeout=8).splitlines()
    events = []
    for line in lines:
        item = json.loads(line)
        if item.get("_SYSTEMD_UNIT") in units and item.get("PRIORITY") in tuple(str(p) for p in range(8)):
            events.append(dict(unit=item["_SYSTEMD_UNIT"], priority=int(item["PRIORITY"]),
                               time=int(item["__REALTIME_TIMESTAMP"]) / 1_000_000))
    return dict(status="Сводка разрешённых служб за 24 часа", observed=time.time(), events=events)


def vpn(profile):
    if set(profile) != {"interface", "address", "port", "destination"}:
        raise ValueError("Invalid VPN policy")
    interface, address, port = profile["interface"], str(ipaddress.IPv4Address(profile["address"])), profile["port"]
    if (not TUNNEL.fullmatch(interface) or not (Path("/sys/class/net") / interface).exists()
            or type(port) is not int or not 1 <= port <= 65535 or not ID.fullmatch(profile["destination"])):
        raise ValueError("Invalid VPN interface or destination")
    result = dict(interface=interface, destination=profile["destination"], tcp=False, observed=time.time())
    if route_probe(address).get("interface") != interface:
        return dict(result, status="Маршрут через ожидаемый VPN отсутствует")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as remote:
            remote.settimeout(3)
            remote.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b"\x00")
            remote.connect((address, port))
    except OSError:
        return dict(result, status="TCP через VPN не подтверждён")
    return dict(result, tcp=True, status="TCP через заданный VPN подтверждён")


def handle(code):
    config = protected_json(POLICY, 4096)
    if set(config) - {"journal", "apt", "vpn"}:
        raise ValueError("Unknown diagnostic policy")
    if code == "journal":
        return journal(config["journal"])
    if code == "apt" and config.get("apt") is True:
        return apt_candidates()
    if code == "vpn":
        return vpn(config["vpn"])
    raise ValueError("Diagnostic is unavailable")


if __name__ == "__main__":
    try:
        if sys.argv[1:] or os.geteuid() != 0:
            raise ValueError("A fixed diagnostic entrypoint is required")
        data = sys.stdin.buffer.read(33)
        if data not in (b"journal", b"apt", b"vpn"):
            raise ValueError("Invalid diagnostic request")
        print(canonical(handle(data.decode())).decode())
    except (KeyError, ValueError, TypeError, OSError, RuntimeError, subprocess.SubprocessError):
        raise SystemExit(77) from None
