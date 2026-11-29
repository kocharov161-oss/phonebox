#!/usr/bin/python3
"""Single-registry collector. Exposes Prometheus metrics on loopback and a display-only snapshot."""

import concurrent.futures
import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import logging
import math
import os
from pathlib import Path
import re
import shlex
import ssl
import subprocess
import sys
from threading import Thread
import time
import urllib.error
import urllib.parse
import urllib.request

from linux_reader import read as read_linux
from dashboard import current as dashboard

STATE = Path("/var/lib/icc-collector")
VIEW = Path("/run/icc-view/panel.json")
LOG = logging.getLogger("icc")
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,38}\Z")
ADDRESS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}\Z")
UNIT = re.compile(r"[a-zA-Z0-9@_.-]{1,128}\.service\Z")
STATUS = {
    "ok": ("Доступен", "ok"),
    "unreachable": ("Недоступен", "error"),
    "http-error": ("Ошибка HTTP", "error"),
    "auth": ("Сбой авторизации", "error"),
    "identity": ("Ключ хоста не совпал или отсутствует", "error"),
    "timeout": ("Тайм-аут", "warn"),
    "missing": ("Нет данных", "warn"),
    "stale": ("Данные устарели", "warn"),
    "pending": ("Ожидает подключения", "info"),
}
HTTP = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ssl.create_default_context()))


class ObservationError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HTTP.add_handler(NoRedirect())


def registry(path):
    if path.stat().st_size > 128 * 1024:
        raise ValueError("registry too large")
    doc = json.loads(path.read_bytes())
    if doc.get("schema") != 1 or not isinstance(doc.get("targets"), list) or len(doc["targets"]) > 40:
        raise ValueError("registry schema or target count")
    targets = {}
    for node in doc["targets"]:
        code = node["id"]
        if (not ID.fullmatch(code) or code in targets or not 1 <= len(node["name"]) <= 60
                or code in {"infrastructure", "network", "backups", "sites", "events", "beget"}):
            raise ValueError("target ID/name")
        if node["lifecycle"] not in {"active", "pending", "disabled"}:
            raise ValueError("target lifecycle")
        if node["kind"] not in {"local", "ssh", "router", "https", "unconfigured"}:
            raise ValueError("target kind")
        if node["lifecycle"] == "active" and node["kind"] == "unconfigured":
            raise ValueError("active target is unconfigured")
        if not isinstance(node["interval"], int) or not 10 <= node["interval"] <= 3600:
            raise ValueError("target interval")
        if node["kind"] == "ssh":
            if not ADDRESS.fullmatch(node["address"]) or not 1 <= node["port"] <= 65535:
                raise ValueError("SSH destination")
            if node["credential"] != "icc-reader" or node["account"] != "icc-reader":
                raise ValueError("unsupported SSH credential reference")
        if node["kind"] == "router":
            if (not ADDRESS.fullmatch(node["relay_address"]) or not ADDRESS.fullmatch(node["address"])
                    or node["account"] != "root" or node["credential"] != "icc-netcraze"):
                raise ValueError("router relay or credential reference")
        if node["kind"] == "https":
            uri = urllib.parse.urlsplit(node["url"])
            if uri.scheme != "https" or not uri.hostname or uri.username or uri.fragment:
                raise ValueError("HTTPS destination")
        if any(not UNIT.fullmatch(u) for u in node.get("services", [])):
            raise ValueError("service unit")
        targets[code] = node
    return targets


def collect(node):
    if node["kind"] == "local":
        return read_linux()
    if node["kind"] == "https":
        t0 = time.monotonic()
        try:
            with HTTP.open(urllib.request.Request(node["url"], method="GET"), timeout=7) as response:
                response.read(512)
                status = response.status
        except urllib.error.HTTPError as error:
            status = error.code
        except (TimeoutError, urllib.error.URLError) as error:
            cause = getattr(error, "reason", error)
            raise ObservationError("timeout" if isinstance(cause, TimeoutError) else "unreachable") from None
        return {"http": status, "latency": time.monotonic() - t0}
    settings = ["/usr/bin/ssh", "-F", "/dev/null", "-T",
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={STATE / 'known_hosts'}", "-o", "UpdateHostKeys=no",
            "-o", "ConnectTimeout=4", "-o", "ClearAllForwardings=yes", "-o", "RequestTTY=no"]
    if node["kind"] == "router":
        jump = [*settings, "-i", str(STATE / "id_ed25519"), "icc-router-relay@" + node["relay_address"]]
        args = [*settings, "-i", str(STATE / "id_router"), "-o", "ProxyCommand=" + shlex.join(jump),
                "-o", "HostKeyAlias=icc-netcraze", f"root@{node['address']}"]
    else:
        args = [*settings, "-i", str(STATE / "id_ed25519"), "-p", str(node["port"]), f"{node['account']}@{node['address']}"]
    t0 = time.monotonic()
    try:
        result = subprocess.run(args, capture_output=True, timeout=8)
    except subprocess.TimeoutExpired:
        raise ObservationError("timeout") from None
    if result.returncode:
        error = result.stderr.lower()
        state = "identity" if b"host key verification failed" in error or b"identification has changed" in error else (
            "auth" if b"permission denied" in error else
            "timeout" if b"timed out" in error else "unreachable")
        raise ObservationError(state)
    if len(result.stdout) > 96 * 1024:
        raise ObservationError("missing")
    try:
        value = json.loads(result.stdout)
        if not isinstance(value, dict) or not {"cpu_total", "cpu_busy", "uptime"} <= value.keys():
            raise ValueError("reader schema")
    except (ValueError, UnicodeError):
        raise ObservationError("missing") from None
    value["collection_duration_seconds"] = time.monotonic() - t0
    return value


def ratio(delta, total):
    return 100 * delta / total if total > 0 and 0 <= delta <= total else None


def observation(node, value, previous, now):
    metrics = {}
    if node["kind"] == "https":
        metrics["http_status"] = value["http"]
        metrics["http_response_seconds"] = value["latency"]
        return metrics
    for field in ("mem_total", "mem_available", "uptime"):
        if value.get(field) is not None:
            metrics[{"mem_total": "memory_total_bytes", "mem_available": "memory_available_bytes",
                     "uptime": "uptime_seconds"}[field]] = value[field]
    interface = node.get("interface") or value.get("interface")
    if previous:
        before, at = previous
        cpu = ratio(value["cpu_busy"] - before["cpu_busy"], value["cpu_total"] - before["cpu_total"])
        if cpu is not None:
            metrics["cpu_percent"] = cpu
        if interface in value.get("links", {}) and interface in before.get("links", {}) and now > at:
            old = before["links"][interface]
            new = value["links"][interface]
            for i, direction in enumerate(("receive", "transmit")):
                if new[i] >= old[i]:
                    metrics[direction + "_bytes_per_second"] = (new[i] - old[i]) / (now - at)
    for mount, disk in value.get("disks", {}).items():
        if mount in ("/", "/mnt/backup-hdd", "/opt"):
            metrics[("filesystem_size_bytes", "mount", mount)] = disk[0]
            metrics[("filesystem_available_bytes", "mount", mount)] = disk[1]
    if interface in value.get("links", {}):
        link = value["links"][interface]
        for index, metric in enumerate(("receive_bytes_total", "transmit_bytes_total", "receive_errors_total",
                                        "transmit_errors_total", "receive_dropped_total", "transmit_dropped_total")):
            metrics[(metric, "interface", interface)] = link[index]
    for name, temp in value.get("temperatures", {}).items():
        metrics[("temperature_celsius", "sensor", name)] = temp
    for name, busy in value.get("gpus", {}).items():
        metrics[("gpu_percent", "device", name)] = busy
    for key in ("collection_duration_seconds", "cpu_frequency_hertz", "gpu_frequency_hertz", "gpu_power_watts"):
        if value.get(key) is not None:
            metrics[key] = value[key]
    for unit in node.get("services", []):
        if unit in value.get("services", {}):
            metrics[("service_active", "unit", unit)] = int(value["services"][unit] == "active")
    for tunnel in node.get("tunnels", []):
        if tunnel in value.get("links", {}):
            metrics[("tunnel_receive_bytes_total", "interface", tunnel)] = value["links"][tunnel][0]
            metrics[("tunnel_transmit_bytes_total", "interface", tunnel)] = value["links"][tunnel][1]
    if node.get("backup"):
        health = value.get("health", {})
        backup = health.get("backup", {})
        if 0 <= now - backup.get("at", 0) < 7 * 3600:
            metrics["backup_repository_readable"] = int(backup.get("status") == "ok")
            if backup.get("last_snapshot"):
                metrics["backup_last_snapshot_seconds"] = backup["last_snapshot"]
        for disk, report in health.get("smart", {}).items():
            if 0 <= now - report.get("at", 0) < 70 * 60:
                if isinstance(report.get("passed"), bool):
                    metrics[("smart_passed", "device", disk)] = int(report["passed"])
                elif report.get("status") == "standby":
                    metrics[("smart_standby", "device", disk)] = 1
    return metrics


def write(path, value, mode):
    temp = path.with_suffix(".tmp")
    with temp.open("wb") as stream:
        stream.write(value)
        os.fchmod(stream.fileno(), mode)
    os.replace(temp, path)


def label(value):
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def line(metric, node, value, extra=None):
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return ""
    attrs = {"node": node}
    if extra:
        attrs[extra[0]] = extra[1]
    labels = ",".join(f'{key}="{label(value)}"' for key, value in attrs.items())
    return f"icc_{metric}{{{labels}}} {value}\n"


def utc(epoch):
    if not epoch:
        return "—"
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%d.%m %H:%M:%S UTC")


def row(name, value, level=""):
    return {"label": name, "value": value, "level": level}


def pages(targets, results, counters, events, now):
    def status(code, node):
        if node["lifecycle"] != "active":
            return "pending"
        if code not in results:
            return "missing"
        state, _, _, last_attempt = results[code]
        return "stale" if now - last_attempt > 2 * node["interval"] + 10 else state

    def service_rows(code, node):
        metrics = counters.get(code, {})
        return [row(unit, "Активна" if metrics.get(("service_active", "unit", unit)) == 1 else
                    "Неактивна" if ("service_active", "unit", unit) in metrics else "Нет данных") for unit in node.get("services", [])]

    def format_nodes(items):
        return [row(node["name"], *STATUS[status(code, node)]) for code, node in items]

    items = [(code, node) for code, node in targets.items() if node["lifecycle"] != "disabled"]
    nodes = [(code, node) for code, node in items if node["kind"] != "https"]
    sites = [(code, node) for code, node in items if node["kind"] == "https"]
    result = [{"id": "infrastructure", "name": "Инфраструктура", "rows": format_nodes(nodes)}]
    for code, node in nodes:
        state = status(code, node)
        metrics = counters.get(code, {})
        good_at = results[code][2] if code in results else None
        desc, level = STATUS[state]
        info = [row("Состояние", desc, level), row("Последний успешный сбор", utc(good_at))]
        if state == "ok":
            def reading(key, unit, factor=1):
                v = metrics.get(key)
                return f"{v / factor:.2f} {unit}" if v is not None else "Нет данных"
            info.extend([
                row("CPU", reading("cpu_percent", "%")),
                row("RAM доступно", reading("memory_available_bytes", "ГиБ", 2**30)),
                row("RAM всего", reading("memory_total_bytes", "ГиБ", 2**30)),
                row("Корень свободно", reading(("filesystem_available_bytes", "mount", "/"), "ГиБ", 2**30)),
                row("Аптайм", reading("uptime_seconds", "ч", 3600)),
                row("Сеть входящая", reading("receive_bytes_per_second", "МиБ/с", 2**20)),
                row("Сеть исходящая", reading("transmit_bytes_per_second", "МиБ/с", 2**20)),
                row("Температура макс.", f"{max(temperatures):.1f} °C" if (temperatures := [
                    v for key, v in metrics.items() if isinstance(key, tuple) and key[0] == "temperature_celsius"
                ]) else "Нет данных"),
                row("GPU загрузка макс.", f"{max(gpus):.1f} %" if (gpus := [
                    v for key, v in metrics.items() if isinstance(key, tuple) and key[0] == "gpu_percent"
                ]) else "Нет данных"),
                *service_rows(code, node),
            ])
        result.append({"id": code, "name": node["name"], "rows": info})
    network = [row(node["name"], *STATUS[status(code, node)]) for code, node in nodes if node.get("network")]
    for code, node in nodes:
        if status(code, node) == "ok":
            for iface in node.get("tunnels", []):
                direction = [counters.get(code, {}).get((f"tunnel_{d}_bytes_total", "interface", iface))
                             for d in ("receive", "transmit")]
                network.append(row(f"{node['name']} · {iface}",
                                   f"{direction[0]} B / {direction[1]} B" if all(v is not None for v in direction)
                                   else "Интерфейс не наблюдается"))
            m = counters.get(code, {})
            if any(isinstance(key, tuple) and key[1] == "interface" for key in m):
                for suffix, title in (("errors_total", "ошибки"), ("dropped_total", "потери интерфейса")):
                    values = [next((v for key, v in m.items() if isinstance(key, tuple)
                                    and key[0] == f"{direction}_{suffix}"), None)
                              for direction in ("receive", "transmit")]
                    if all(v is not None for v in values):
                        network.append(row(f"{node['name']} · {title}", f"{values[0]} / {values[1]}"))
    backup = []
    for code, node in nodes:
        if node.get("backup"):
            values = counters.get(code, {}) if status(code, node) == "ok" else {}
            success = values.get("backup_repository_readable")
            last = values.get("backup_last_snapshot_seconds")
            backup.extend([row(node["name"] + " · Restic", "Снимок найден" if success == 1 else
                               "Репозиторий недоступен или пуст" if success == 0 else "Нет данных"),
                           row("Последний снимок", utc(last))])
            for disk in ("NVMe", "Backup HDD"):
                passed = values.get(("smart_passed", "device", disk))
                sleeping = values.get(("smart_standby", "device", disk)) == 1
                backup.append(row(f"SMART · {disk}", "OK" if passed == 1 else "Ошибка" if passed == 0
                                  else "Диск в режиме ожидания" if sleeping else "Нет данных"))
    beget = []
    for code, node in nodes:
        if node.get("group") == "beget":
            metric = counters.get(code, {}) if status(code, node) == "ok" else {}
            total = metric.get("memory_total_bytes")
            cpu = metric.get("cpu_percent")
            beget.append(row(node["name"], f"CPU {cpu:.1f}% · RAM {total / 2**30:.1f} ГиБ"
                             if cpu is not None and total is not None else STATUS[status(code, node)][0]))
    result.extend([
        {"id": "network", "name": "Сеть", "rows": network},
        {"id": "backups", "name": "Резервные копии", "rows": backup},
        {"id": "sites", "name": "Сайты", "rows": [
            row(node["name"], f"HTTP {counters[code]['http_status']} · {utc(results[code][3])}"
                if code in counters and status(code, node) in ("ok", "http-error") else STATUS[status(code, node)][0],
                STATUS[status(code, node)][1]) for code, node in sites]},
        {"id": "events", "name": "События", "rows": [
            row(event["name"], f"{utc(event['at'])} · {STATUS[event['state']][0]}", STATUS[event["state"]][1])
            for event in reversed(events[-30:])]},
        {"id": "beget", "name": "Сравнение Beget", "rows": beget},
    ])
    for page in result:
        if not page["rows"]:
            page["rows"].append(row("Наблюдения", "Нет данных"))
    return result


class Scrape(BaseHTTPRequestHandler):
    body = b""

    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *_args):
        pass


def run(path):
    targets = registry(path)
    source_stamp = path.stat().st_mtime_ns
    results, previous, counters, due, inflight = {}, {}, {}, {}, {}
    server = HTTPServer(("127.0.0.1", 9185), Scrape)
    Thread(target=server.serve_forever, daemon=True).start()
    event_path = STATE / "events.json"
    events = json.loads(event_path.read_bytes()) if event_path.exists() else []
    events = [event for event in events if event["at"] >= time.time() - 30 * 86400][-1000:]
    last_payload = None
    last_written = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        while True:
            now = time.time()
            try:
                stamp = path.stat().st_mtime_ns
                if stamp != source_stamp:
                    source_stamp = stamp
                    incoming = registry(path)
                    for code in targets.keys() | incoming.keys():
                        if targets.get(code) == incoming.get(code):
                            continue
                        future = inflight.pop(code, None)
                        if future:
                            future.cancel()
                        for cache in (results, previous, counters, due):
                            cache.pop(code, None)
                    targets = incoming
            except (OSError, ValueError, TypeError, KeyError):
                LOG.warning("registry reload rejected; last valid revision remains active")
            for code, node in targets.items():
                if node["lifecycle"] != "active":
                    continue
                if code in inflight and inflight[code].done():
                    completed = inflight.pop(code)
                    prior = results.get(code)
                    try:
                        sample = completed.result()
                        counters[code] = observation(node, sample, previous.get(code), now)
                        previous[code] = (sample, now)
                        state = "http-error" if node["kind"] == "https" and sample["http"] >= 400 else "ok"
                        results[code] = (state, now, now if state == "ok" else (prior[2] if prior else None), now)
                    except ObservationError as error:
                        state = str(error)
                        counters.pop(code, None)
                        results[code] = (state, now, prior[2] if prior else None, now)
                    except (OSError, ValueError, TypeError, KeyError):
                        state = "missing"
                        counters.pop(code, None)
                        results[code] = (state, now, prior[2] if prior else None, now)
                    if (prior is None and state != "ok") or (prior is not None and prior[0] != state):
                        events.append({"node": code, "name": node["name"], "state": state, "at": now})
                        events = [event for event in events if event["at"] >= now - 30 * 86400][-1000:]
                        write(event_path, json.dumps(events).encode(), 0o600)
                if code not in inflight and due.get(code, 0) <= now:
                    inflight[code] = pool.submit(collect, node)
                    due[code] = now + node["interval"]

            lines = []
            for code, node in targets.items():
                if node["lifecycle"] != "active":
                    continue
                state, _, last_ok, attempted = results.get(code, ("missing", 0, None, 0))
                if attempted and now - attempted > 2 * node["interval"] + 10:
                    state = "stale"
                lines.append(line("target_status", code, 1, ("state", state)))
                lines.append(line("target_up", code, int(state == "ok")))
                if last_ok:
                    lines.append(line("target_last_success_seconds", code, last_ok))
                metrics = counters.get(code, {})
                for key, value in metrics.items():
                    if state == "ok" or (node["kind"] == "https" and key in ("http_status", "http_response_seconds")
                                         and 0 <= now - attempted <= 2 * node["interval"] + 10):
                        metric, *extra = key if isinstance(key, tuple) else (key,)
                        lines.append(line(metric, code, value, extra))
            Scrape.body = "".join(lines).encode()
            view = pages(targets, results, counters, events, now)
            projection = dashboard(targets, results, counters, previous, events, now, STATUS)
            body = json.dumps({"pages": view, "dashboard": projection}, ensure_ascii=False,
                              separators=(",", ":")).encode()
            digest = hashlib.sha256(body).digest()
            if digest != last_payload or now - last_written >= 10:
                write(VIEW, body, 0o644)
                last_payload = digest
                last_written = now
            time.sleep(1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    if len(sys.argv) == 3 and sys.argv[1] == "--check":
        print("valid registry:", len(registry(Path(sys.argv[2]))), "targets")
    elif len(sys.argv) == 2:
        run(Path(sys.argv[1]))
    else:
        raise SystemExit("usage: collector.py [--check] registry.json")
