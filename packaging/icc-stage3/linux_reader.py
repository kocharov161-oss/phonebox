#!/usr/bin/python3
"""Fixed, unprivileged Linux observation. No arguments or caller-selected commands."""

import json
import os
import re
from pathlib import Path
import subprocess


def numeric_file(path):
    try:
        return float(path.read_text().strip())
    except (OSError, ValueError):
        return None


def read():
    cpu = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    meminfo = Path("/proc/meminfo").read_text().splitlines()
    mem = {line.split(":")[0]: int(line.split()[1]) * 1024 for line in meminfo
           if line.startswith(("MemTotal:", "MemAvailable:"))}
    filesystems = {}
    for path in ("/", "/mnt/backup-hdd", "/opt"):
        if path != "/" and not os.path.ismount(path):
            continue
        stat = os.statvfs(path)
        filesystems[path] = [stat.f_blocks * stat.f_frsize, stat.f_bavail * stat.f_frsize]
    links = {}
    for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
        name, _, data = line.partition(":")
        name = name.strip()
        if name == "lo" or not name:
            continue
        counters = [int(x) for x in data.split()]
        links[name] = [counters[i] for i in (0, 8, 2, 10, 3, 11)]
    routes = [line.split() for line in Path("/proc/net/route").read_text().splitlines()[1:]]
    default = min((route for route in routes if len(route) >= 8 and route[1] == "00000000"
                   and int(route[3], 16) & 1), key=lambda route: int(route[6]), default=None)
    temperatures = {}
    temperature_labels = {}
    gpu_hz = gpu_watts = None
    for hwmon in sorted(Path("/sys/class/hwmon").glob("hwmon*"))[:24]:
        try:
            chip = (hwmon / "name").read_text().strip()
        except OSError:
            continue
        if chip == "drivetemp":
            continue
        if chip == "amdgpu":
            gpu_hz = numeric_file(hwmon / "freq1_input")
            power = numeric_file(hwmon / "power1_average")
            gpu_watts = power / 1e6 if power is not None else None
        for sensor in sorted(hwmon.glob("temp*_input"))[:8]:
            value = numeric_file(sensor)
            if value is not None and -40_000 <= value <= 150_000:
                key = f"{chip}/{hwmon.name}/{sensor.stem}"
                temperatures[key] = value / 1000
                try:
                    label = sensor.with_name(sensor.stem.replace("_input", "_label")).read_text().strip()
                    temperature_labels[key] = f"{chip} · {label}"
                except OSError:
                    pass
    gpus = {}
    for card in sorted(Path("/sys/class/drm").glob("card[0-9]*"))[:12]:
        busy = numeric_file(card / "device/gpu_busy_percent")
        if busy is not None and 0 <= busy <= 100:
            gpus[card.name] = busy
    services = {}
    try:
        status = subprocess.run(
            ["/usr/bin/systemctl", "list-units", "--type=service", "--all", "--no-legend",
             "--plain", "--no-pager"], capture_output=True, text=True, timeout=3, check=True)
        for line in status.stdout.splitlines():
            fields = line.split(maxsplit=4)
            if len(fields) >= 4:
                services[fields[0]] = fields[2]
    except (OSError, subprocess.SubprocessError):
        pass
    containers = []
    try:
        scopes = subprocess.run(
            ["/usr/bin/systemctl", "list-units", "--type=scope", "--state=running", "--no-legend",
             "--plain", "--no-pager", "docker-*.scope"],
            capture_output=True, text=True, timeout=2, check=True)
        containers = sorted(set(re.findall(r"^docker-([a-f0-9]{64})\.scope\s", scopes.stdout, re.MULTILINE)))[:32]
    except (OSError, subprocess.SubprocessError):
        pass
    health = {}
    try:
        path = Path("/var/lib/icc-health/status.json")
        if path.stat().st_size <= 4096:
            health = json.loads(path.read_bytes())
    except (OSError, ValueError):
        pass
    hz = numeric_file(Path("/sys/devices/system/cpu/cpufreq/policy0/scaling_cur_freq"))
    interface_meta = {}
    for name in links:
        try:
            p = Path("/sys/class/net") / name
            speed = numeric_file(p / "speed")
            interface_meta[name] = {"state": (p / "operstate").read_text().strip(),
                                    "speed": speed if speed is not None and speed > 0 else None}
        except OSError:
            continue
    return {
        "cpu_total": sum(cpu), "cpu_busy": sum(cpu) - cpu[3] - cpu[4],
        "mem_total": mem.get("MemTotal"), "mem_available": mem.get("MemAvailable"),
        "uptime": float(Path("/proc/uptime").read_text().split()[0]),
        "disks": filesystems, "links": links, "interface": default[0] if default else None,
        "temperatures": temperatures, "temperature_labels": temperature_labels,
        "interface_meta": interface_meta, "cpu_frequency_hertz": hz * 1000 if hz is not None else None,
        "gpu_frequency_hertz": gpu_hz, "gpu_power_watts": gpu_watts,
        "gpus": gpus, "services": services, "health": health, "containers": containers,
    }


if __name__ == "__main__":
    print(json.dumps(read(), separators=(",", ":"), allow_nan=False))
