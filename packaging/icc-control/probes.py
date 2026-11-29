"""Active read-only checks for destinations in the administrator-owned registry."""

from functools import partial
import http.client
from ipaddress import ip_address
import json
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import time
from urllib.parse import urlsplit

from operations import Operation, OperationUnavailable


ADDRESS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}\Z")
PACKAGE = re.compile(r"[a-zA-Z0-9.+:-]{1,120}\Z")
VERSION = re.compile(r"[a-zA-Z0-9.+:~_-]{1,140}\Z")
VPN_POLICY = Path("/etc/icc-control/vpn-probes.json")
TUNNEL = re.compile(r"(?:awg|wg|tun|tap|ppp)[a-zA-Z0-9_-]{0,12}\Z")


def read_probe_catalog(registry_path: Path, journal_path: Path):
    targets = json.loads(registry_path.read_bytes())["targets"]
    valid = [t for t in targets if t["lifecycle"] == "active"]
    catalogue = []
    for target in valid:
        target_id, kind = target["id"], target["kind"]
        if kind == "https":
            site = site_address(target.get("url", ""))
            if site and shutil.which("getent"):
                catalogue.append(Operation(target_id, "https-probe", "Проверить HTTPS сейчас", "sites", partial(https_probe, site)))
        elif kind == "local":
            if Path("/proc/loadavg").is_file() and Path("/proc/meminfo").is_file():
                catalogue.append(Operation(target_id, "host-probe", "Проверить New Oracle сейчас", "diagnostic", host_probe))
            if shutil.which("apt-get") and Path("/var/lib/apt/lists").is_dir():
                catalogue.append(Operation(target_id, "apt-candidates", "Проверить доступные обновления", "updates", apt_candidates))
            if journal_path.is_file():
                catalogue.append(Operation(target_id, "journal-summary", "Прочитать системный журнал", "logs", partial(journal_events, journal_path)))
        elif kind == "ssh" and valid_endpoint(target.get("address"), target.get("port")) and shutil.which("getent"):
            destination = (target["address"], target["port"])
            catalogue.append(Operation(target_id, "ssh-reachability", "Проверить доступность SSH", "network", partial(tcp_probe, destination)))
            if shutil.which("ip"):
                catalogue.append(Operation(target_id, "route-probe", "Проверить маршрут с New Oracle", "network", partial(route_probe, destination[0])))
        elif kind == "router" and target.get("relay_address") in ("127.0.0.1", "localhost"):
            catalogue.append(Operation(target_id, "netcraze-relay", "Проверить ретранслятор Netcraze", "router",
                                       partial(tcp_probe, ("127.0.0.1", 22022), relay=True)))
    if VPN_POLICY.is_file():
        catalogue += vpn_operations(valid)
    return catalogue


def vpn_operations(targets):
    policy_info = VPN_POLICY.stat()
    if (VPN_POLICY.is_symlink() or policy_info.st_uid != 0 or policy_info.st_mode & 0o022
            or policy_info.st_size > 4096 or not shutil.which("ip")):
        return []
    try:
        policy = json.loads(VPN_POLICY.read_bytes())
        if policy["schema"] != 1 or len(policy["tunnels"]) > 8:
            return []
        by_id = {node["id"]: node for node in targets if node["kind"] == "ssh"}
        selected = {}
        for item in policy["tunnels"]:
            node = by_id.get(item["target"])
            interface = item["interface"]
            if not node or not TUNNEL.fullmatch(interface) or not (Path("/sys/class/net") / interface).exists():
                continue
            host, port = node["address"], node["port"]
            tcp = (str(ip_address(host)), port)
            if valid_endpoint(*tcp) and route_probe(tcp[0]).get("interface") == interface:
                selected[node["id"]] = Operation(node["id"], "vpn-tcp", "Проверить TCP через VPN", "network",
                                                partial(vpn_probe, tcp, interface))
        return list(selected.values())
    except (OSError, KeyError, TypeError, ValueError):
        return []


def vpn_probe(destination, interface):
    start = time.monotonic()
    if route_probe(destination[0]).get("interface") != interface:
        return measured(start, "Маршрут через ожидаемый туннель отсутствует", interface=interface, tcp=False)
    try:
        # Binding is part of the evidence. A kernel denial never falls back to the default interface.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.settimeout(3)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b"\0")
            listener.connect(destination)
        return measured(start, "TCP через заданный интерфейс подтверждён", interface=interface, tcp=True)
    except (OSError, AttributeError):
        return measured(start, "TCP через заданный интерфейс не подтверждён", interface=interface, tcp=False)


def valid_endpoint(host, port):
    return isinstance(host, str) and ADDRESS.fullmatch(host) and type(port) is int and 1 <= port <= 65535


def site_address(url):
    try:
        value = urlsplit(url)
        host, port = value.hostname, value.port or 443
        if value.scheme != "https" or value.username is not None or value.fragment or not valid_endpoint(host, port):
            return None
        path = (value.path or "/") + (f"?{value.query}" if value.query else "")
        if len(path) > 1024 or any(ord(c) < 33 or ord(c) > 126 for c in path):
            return None
        return host, port, path
    except (TypeError, ValueError):
        return None


def resolve_host(host):
    try:
        return [ip_address(host)]
    except ValueError:
        output = subprocess.run(["/usr/bin/getent", "ahosts", host], capture_output=True, text=True, timeout=3)
        values = [ip_address(line.split()[0]) for line in output.stdout.splitlines() if line]
        return list(dict.fromkeys(values))[:4]


def tcp_probe(destination, relay=False):
    hostname, port = destination
    start = time.monotonic()
    try:
        addresses = resolve_host(hostname)
        if not addresses:
            return measured(start, "Не удалось определить адрес", tcp=False, relay=relay)
        with socket.create_connection((str(addresses[0]), port), timeout=3):
            return measured(start, "TCP отвечает", tcp=True, relay=relay)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return measured(start, "TCP недоступен", tcp=False, relay=relay)


def https_probe(destination):
    host, port, request_path = destination
    start = time.monotonic()
    connection = http.client.HTTPConnection(host, port, timeout=4)
    try:
        addresses = [address for address in resolve_host(host) if address.is_global and not address.is_multicast]
        if not addresses:
            return measured(start, "Нет подтверждённого публичного адреса HTTPS", tls=False)
        with socket.create_connection((str(addresses[0]), port), timeout=4) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as secure:
                connection.sock = secure
                connection.request("GET", request_path, headers={"Connection": "close", "User-Agent": "ICC HTTPS probe"})
                response = connection.getresponse()
                status = response.status
                response.close()
        label = "HTTPS отвечает" if 200 <= status < 300 else "Получен иной статус HTTP"
        return measured(start, label, http=status, tls=True)
    except ssl.SSLError:
        return measured(start, "Проверка TLS не пройдена", tls=False)
    except (OSError, ValueError, http.client.HTTPException, subprocess.TimeoutExpired):
        return measured(start, "HTTPS недоступен", tls=False)
    finally:
        connection.close()


def route_probe(host):
    start = time.monotonic()
    try:
        addresses = resolve_host(host)
        if not addresses:
            return measured(start, "Не удалось определить адрес")
        binary = shutil.which("ip")
        if not binary:
            raise OperationUnavailable
        result = subprocess.run([binary, "-j", "route", "get", str(addresses[0])], capture_output=True, text=True, timeout=3)
        if result.returncode:
            return measured(start, "Маршрут не найден")
        info = json.loads(result.stdout)[0]
        return measured(start, "Маршрут определён ядром", interface=info.get("dev"), routeType=info.get("type", "unicast"))
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return measured(start, "Маршрут не подтверждён")


def host_probe():
    meminfo = Path("/proc/meminfo").read_text().splitlines()
    ram = {line.split(":", 1)[0]: int(line.split()[1]) * 1024 for line in meminfo
           if line.startswith(("MemTotal:", "MemAvailable:"))}
    return dict(observed=time.time(), status="Локальные показатели получены",
                load1=float(Path("/proc/loadavg").read_text().split()[0]),
                memory=ram["MemTotal"], available=ram["MemAvailable"],
                uptime=float(Path("/proc/uptime").read_text().split()[0]))


def apt_candidates():
    env = {"LC_ALL": "C", "PATH": "/usr/bin:/bin", "DEBIAN_FRONTEND": "noninteractive"}
    result = subprocess.run(["/usr/bin/apt-get", "-s", "--no-download", "-o", "Debug::NoLocking=1", "upgrade"],
                            capture_output=True, text=True, timeout=18, env=env)
    if result.returncode:
        raise OperationUnavailable
    candidates = []
    for line in result.stdout.splitlines():
        match = re.match(r"Inst (\S+) (?:\[\S+\] )?\((\S+)", line)
        if match and PACKAGE.fullmatch(match[1]) and VERSION.fullmatch(match[2]):
            candidates.append(dict(name=match[1], version=match[2]))
    caches = [entry.stat().st_mtime for entry in Path("/var/lib/apt/lists").iterdir()
              if entry.is_file() and entry.name.endswith(("_InRelease", "_Release"))]
    return dict(observed=time.time(), status="Проверены локальные индексы APT", total=len(candidates),
                metadataAt=max(caches, default=None), packages=candidates[:25])


def journal_events(path):
    if path.stat().st_size > 16 * 1024:
        raise OperationUnavailable
    document = json.loads(path.read_text())
    if not isinstance(document.get("observed"), (int, float)) or time.time() - document["observed"] > 600:
        raise OperationUnavailable
    return document


def measured(start, label, **details):
    return dict(observed=time.time(), status=label, latency=round(time.monotonic() - start, 4), **details)
