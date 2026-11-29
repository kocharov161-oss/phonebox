"""New Oracle diagnostic transport, using a key independent of monitoring and changes."""

from functools import partial
import ipaddress
import json
import os
from pathlib import Path
import shlex
import subprocess
import time

from actions import trusted
from fleet_protocol import protected_json
from operations import Operation, OperationUnavailable


POLICY = Path("/etc/icc-control/fleet-reads.json")
HOSTS = Path("/etc/icc-control/fleet-read-known-hosts")
LABELS = {
    "journal": ("journal-remote", "Прочитать журнал узла", "logs"),
    "apt": ("apt-remote", "Проверить доступные обновления", "updates"),
    "vpn": ("vpn-remote", "Проверить TCP через VPN узла", "network"),
    "router": ("netcraze-live", "Проверить Netcraze через туннель", "router"),
}


def catalogue(registry):
    try:
        creds = Path(os.environ["CREDENTIALS_DIRECTORY"])
        identity = creds / "icc-diagnostic-key"
        if not identity.is_file() or not trusted(HOSTS):
            return []
        routes = protected_json(POLICY, 8192)
        targets = protected_json(registry, 131072)["targets"]
        operations = []
        for node in targets:
            profile = routes.get(node["id"])
            if node["lifecycle"] != "active" or profile is None:
                continue
            argv = command(node, profile, identity)
            codes = profile["operations"]
            supported = {"router"} if node["kind"] == "router" else {"journal", "apt", "vpn"}
            if not isinstance(codes, list) or not codes or len(codes) != len(set(codes)) or not set(codes) <= supported:
                raise ValueError("Invalid diagnostic capabilities")
            for code in codes:
                label, title, category = LABELS[code]
                operations.append(Operation(node["id"], label, title, category, partial(run, argv, code)))
        return operations
    except (OSError, KeyError, TypeError, ValueError):
        return []


def command(node, profile, identity):
    if not isinstance(profile, dict) or set(profile) != {"operations", "source"}:
        raise ValueError("Invalid diagnostic transport")
    source = str(ipaddress.ip_address(profile["source"]))
    options = ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-o", "StrictHostKeyChecking=yes", "-o",
               f"UserKnownHostsFile={HOSTS}", "-o", "GlobalKnownHostsFile=/dev/null", "-o", "IdentityAgent=none",
               "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", "-o", "UpdateHostKeys=no",
               "-i", str(identity)]
    if node["kind"] == "router":
        relay = str(ipaddress.ip_address(node["relay_address"]))
        jump = [*options, "-o", "HostKeyAlias=icc-diag-relay", "-b", source, f"icc-diagnostic-relay@{relay}"]
        return [*options, "-o", "HostKeyAlias=icc-diag-netcraze", "-o", "ProxyCommand=" + shlex.join(jump),
                "root@" + str(ipaddress.ip_address(node["address"])), "icc-read"]
    if node["kind"] != "ssh" or type(node["port"]) is not int or not 1 <= node["port"] <= 65535:
        raise ValueError("Invalid diagnostic target")
    address = str(ipaddress.ip_address(node["address"]))
    return [*options, "-o", "ClearAllForwardings=yes", "-o", f"HostKeyAlias=icc-diag-{node['id']}",
            "-b", source, "-p", str(node["port"]), f"icc-diagnostic@{address}", "icc-read"]


def run(argv, code):
    try:
        response = subprocess.run(argv, input=code.encode(), capture_output=True, timeout=13)
        if response.returncode or not 0 < len(response.stdout) <= 12288:
            raise OperationUnavailable
        data = json.loads(response.stdout)
        if code == "router":
            if not {"cpu_total", "cpu_busy", "uptime"} <= data.keys():
                raise OperationUnavailable
            services = [{"name": name, "up": int(data.get("services", {}).get(name) == "active")}
                        for name in ("xray.service", "autossh.service")]
            return dict(status="Ответ Netcraze получен через туннель", observed=time.time(),
                        uptime=float(data["uptime"]), services=services)
        if not isinstance(data, dict):
            raise OperationUnavailable
        return data
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        raise OperationUnavailable from error
