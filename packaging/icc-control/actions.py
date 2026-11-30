"""The local owner can approve exact, machine-bound actions from a protected policy."""

import argparse
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time

from operations import APPROVAL_WINDOW, ID, REQUEST_ID, Operation


POLICY = Path("/etc/icc-control/actions.json")
KEYS = Path("/etc/icc-control/operators")
REGISTRY = Path("/etc/icc/registry.json")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
SOCKET = "/run/icc-control.sock"
CAPABILITIES = Path("/run/icc-journal/capabilities.json")
UNIT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]{0,95}\.service\Z")
HEX64 = re.compile(r"[a-f0-9]{64}\Z")
PROTECTED_UNITS = {
    "ssh.service", "sshd.service", "docker.service", "containerd.service", "nginx.service",
    "phonebox-remote.service", "phonebox-a1.service", "icc-control.service", "icc-collector.service",
    "icc-fleet-executor.service", "icc-journal.service", "icc-icebook-health.service",
    "icc-prometheus.service", "xray.service", "xray-cascade-egress.service", "icebook-ssh-wan.service",
    "hysteria-france-egress-server.service", "xl2tpd.service", "icebook-backup.service",
}


@dataclass(frozen=True)
class Rule:
    target: str
    code: str
    action: str
    resource: str
    name: str
    category: str
    risk: str
    binding: str


def trusted(path):
    info = path.stat()
    return not path.is_symlink() and path.is_file() and info.st_uid == 0 and not info.st_mode & 0o022


def registered(device, keys=KEYS):
    if not isinstance(device, str) or not HEX64.fullmatch(device):
        return False
    path = keys / (device + ".pub")
    try:
        if not trusted(path) or not 64 <= path.stat().st_size <= 256:
            return False
        return hashlib.sha256(base64.b64decode(path.read_bytes().strip(), validate=True)).hexdigest() == device
    except (OSError, ValueError):
        return False


def rules(path=POLICY, registry=REGISTRY, check=True):
    if not path.is_file():
        return {}
    if not trusted(path) or path.stat().st_size > 16 * 1024:
        raise ValueError("Invalid owner policy file")
    cfg = json.loads(path.read_bytes())
    local = {t["id"] for t in json.loads(registry.read_bytes())["targets"]
             if t["lifecycle"] == "active" and t["kind"] == "local"}
    machine = Path("/etc/machine-id").read_text().strip()
    if cfg.get("schema") != 1 or cfg.get("machine") != machine or cfg.get("target") not in local:
        raise ValueError("Owner policy is for another machine")
    entries = cfg["actions"]
    if not isinstance(entries, list) or len(entries) > 24:
        raise ValueError("Invalid owner action list")
    result = {}
    for item in entries:
        rule = parse_rule(cfg["target"], machine, item)
        if rule.code in result:
            raise ValueError("Duplicate owner action")
        if not check or capability_exists(rule):
            result[rule.code] = rule
    return result


def parse_rule(target, machine, item):
    if set(item) != {"id", "action", "resource"} or not ID.fullmatch(item["id"]) or not isinstance(item["resource"], str):
        raise ValueError("Malformed owner action")
    code, action, resource = item["id"], item["action"], item["resource"]
    domain, sep, verb = action.partition("-")
    verb_names = {"start": "Запустить", "stop": "Остановить", "restart": "Перезапустить"}
    if (domain == "service" and sep and verb in verb_names and UNIT.fullmatch(resource)
            and resource not in PROTECTED_UNITS and not resource.startswith(("wg-quick@", "awg-quick@", "openvpn"))):
        category, risk, name = "services", "change", f"{verb_names[verb]} {resource}"
    elif domain == "docker" and sep and verb in verb_names and HEX64.fullmatch(resource):
        category, risk, name = "docker", "change", f"{verb_names[verb]} контейнер {resource[:12]}"
    elif action == "restic-run" and resource == "icebook-backup-manual.service":
        category, risk, name = "backup", "change", "Создать снимок Restic"
    elif action == "reboot" and resource == "self":
        category, risk, name = "diagnostic", "critical", "Перезагрузить сервер"
    else:
        raise ValueError("Unknown or protected owner action")
    value = json.dumps([machine, target, code, action, resource], separators=(",", ":"))
    return Rule(target, code, action, resource, name, category, risk, hashlib.sha256(value.encode()).hexdigest())


def capability_exists(rule):
    if os.geteuid() != 0:
        try:
            if not trusted(CAPABILITIES) or CAPABILITIES.stat().st_size > 4096:
                return False
            inventory = json.loads(CAPABILITIES.read_bytes())
            return 0 <= time.time() - inventory["observed"] <= 300 and rule.binding in inventory["bindings"]
        except (OSError, ValueError, TypeError, KeyError):
            return False
    if rule.action.startswith("docker-"):
        if not shutil.which("docker"):
            return False
        docker_state(rule.resource)
        return True
    if not shutil.which("systemctl"):
        return False
    if rule.action == "reboot":
        return BOOT_ID.is_file()
    if rule.action == "restic-run" and (not shutil.which("restic") or not backup_binding_matches()):
        return False
    result = systemd_state(rule.resource)
    if result.get("LoadState") != "loaded" or result.get("Id") != rule.resource:
        return False
    verb = rule.action.split("-", 1)[-1]
    return ((verb == "stop" or result.get("CanStart") == "yes" and result.get("RefuseManualStart") == "no")
            and (verb not in ("stop", "restart") or result.get("CanStop") == "yes" and result.get("RefuseManualStop") == "no"))


def action_catalog():
    return [Operation(rule.target, rule.code, rule.name, rule.category, None, rule.risk, rule.binding)
            for rule in rules().values()]


def action_available(operation):
    try:
        rule = rules(check=False).get(operation.code)
        return bool(rule and rule.target == operation.target and rule.binding == operation.binding and capability_exists(rule))
    except (OSError, ValueError, TypeError, KeyError):
        return False


def command(*argv, timeout=8):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                            env={"PATH": "/usr/sbin:/usr/bin:/bin", "LC_ALL": "C", "SYSTEMD_PAGER": "cat"})
    if result.returncode:
        raise RuntimeError("Local capability failed")
    return result.stdout.strip()


def bridge(request):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as local:
        local.settimeout(5)
        local.connect(SOCKET)
        local.sendall(json.dumps(request, separators=(",", ":")).encode())
        local.shutdown(socket.SHUT_WR)
        with local.makefile("rb") as response:
            frame = json.loads(response.read(64 * 1024))
    if frame["status"] != 200:
        raise RuntimeError("Owner request refused")
    return frame["body"]


def systemd_state(unit):
    properties = "Id,LoadState,ActiveState,ExecMainStartTimestampMonotonic,CanStart,CanStop,RefuseManualStart,RefuseManualStop"
    text = command("/usr/bin/systemctl", "show", "-p", properties, "--", unit)
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def docker_state(container):
    value = command("/usr/bin/docker", "--host", "unix:///run/docker.sock", "inspect", "--type", "container",
                    "--format", "{{.Id}} {{.State.Status}} {{.State.StartedAt}}", "--", container)
    seen, state, generation = value.split()
    if seen != container:
        raise RuntimeError("Container identity changed")
    return state, generation


def observed_capabilities():
    found = []
    for rule in rules(check=False).values():
        try:
            if capability_exists(rule):
                found.append(rule.binding)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
            continue
    return dict(observed=time.time(), bindings=found)


def backup_binding_matches():
    pin = Path("/etc/icc-control/restic-backup.sha256")
    unit = Path("/etc/systemd/system/icebook-backup-manual.service")
    script = Path("/usr/local/libexec/icc-restic-backup-only")
    if not all(path.is_file() and trusted(path) for path in (pin, unit, script)):
        return False
    expected = pin.read_text().strip().split()
    effective_path = command("/usr/bin/systemctl", "show", "-p", "FragmentPath", "--value", "icebook-backup-manual.service")
    dropins = command("/usr/bin/systemctl", "show", "-p", "DropInPaths", "--value", "icebook-backup-manual.service")
    return not dropins and effective_path == str(unit) and expected == [
        hashlib.sha256(path.read_bytes()).hexdigest() for path in (unit, script)]


def latest_snapshot():
    path = Path("/mnt/backup-hdd")
    if not path.is_mount():
        raise RuntimeError("Backup repository is not mounted")
    output = command("/usr/bin/restic", "--no-cache", "-r", str(path / "icebook-backups"),
                     "--password-file", "/etc/restic/icebook.pass", "snapshots", "--json", "--latest", "1", timeout=50)
    snapshots = json.loads(output)
    return max((item["time"], item["id"]) for item in snapshots) if snapshots else ("", "")


def prepare(rule):
    if rule.action.startswith("service-"):
        result = systemd_state(rule.resource)
        verb = rule.action.removeprefix("service-")
        wants_start, wants_stop = verb != "stop", verb != "start"
        if (result["LoadState"] != "loaded" or result["Id"] != rule.resource
                or wants_start and (result["CanStart"] != "yes" or result["RefuseManualStart"] == "yes")
                or wants_stop and (result["CanStop"] != "yes" or result["RefuseManualStop"] == "yes")):
            raise RuntimeError("Unit action is unavailable")
        return result
    if rule.action.startswith("docker-"):
        return docker_state(rule.resource)
    if rule.action == "restic-run":
        if systemd_state("icebook-backup.service")["ActiveState"] != "inactive":
            raise RuntimeError("The scheduled backup job is active")
        return latest_snapshot()
    return BOOT_ID.read_text().strip()


def perform(rule, before):
    if rule.action.startswith("service-"):
        verb = rule.action.removeprefix("service-")
        command("/usr/bin/systemctl", verb, "--", rule.resource, timeout=30)
        state = systemd_state(rule.resource)
        desired = "inactive" if verb == "stop" else "active"
        changed = state["ExecMainStartTimestampMonotonic"] != before["ExecMainStartTimestampMonotonic"]
        if state["ActiveState"] != desired or (verb == "restart" and not changed):
            raise RuntimeError("Service result was not verified")
        return "succeeded", dict(status="Состояние службы проверено", observed=time.time())
    if rule.action.startswith("docker-"):
        verb = rule.action.removeprefix("docker-")
        command("/usr/bin/docker", "--host", "unix:///run/docker.sock", verb, "--", rule.resource, timeout=30)
        state, generation = docker_state(rule.resource)
        if state != ("exited" if verb == "stop" else "running") or (verb == "restart" and generation == before[1]):
            raise RuntimeError("Container result was not verified")
        return "succeeded", dict(status="Состояние контейнера проверено", observed=time.time())
    if rule.action == "restic-run":
        command("/usr/bin/systemctl", "start", "--", rule.resource, timeout=1800)
        after = latest_snapshot()
        if not after[0] or after[0] <= before[0] or after[1] == before[1]:
            raise RuntimeError("Restic snapshot was not verified")
        from datetime import datetime
        return "succeeded", dict(status="Новый снимок подтверждён", snapshot=datetime.fromisoformat(after[0]).timestamp())
    command("/usr/bin/systemctl", "reboot", "--no-block")
    return "issued", dict(status="Команда принята. Ожидается новый цикл загрузки", previousBoot=before)


def main():
    parser = argparse.ArgumentParser(description="Approve one pending ICC request locally as the owner")
    parser.add_argument("--actor", required=True)
    parser.add_argument("--request", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--action", required=True)
    parser.add_argument("--until", type=int, required=True, help="Approved absolute UTC expiry, epoch seconds")
    parser.add_argument("--confirm-critical", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0 or not REQUEST_ID.fullmatch(args.request) or not registered(args.actor):
        parser.error("A registered actor and local administrator are required")
    rule = rules().get(args.action)
    if not rule or rule.target != args.target or args.confirm_critical != (rule.risk == "critical"):
        parser.error("Exact operation, target and risk confirmation required")
    if not time.time() < args.until <= time.time() + APPROVAL_WINDOW:
        parser.error("Approval window must end within 15 minutes")
    before = prepare(rule)
    bridge(dict(owner="claim", actor=args.actor, id=args.request, target=args.target, code=args.action,
                binding=rule.binding, deadline=args.until, critical=args.confirm_critical))
    try:
        if rules().get(args.action) != rule or not registered(args.actor) or time.time() >= args.until:
            raise RuntimeError("Capability or approval was revoked")
        if rule.action == "restic-run" and not backup_binding_matches():
            raise RuntimeError("Backup policy changed")
        state, result = perform(rule, before)
    except Exception:
        bridge(dict(owner="finish", id=args.request, state="failed", result=None, error="owner-execution-failed"))
        raise SystemExit("Operation failed or its outcome is unverified. Check the target before any new request.")
    bridge(dict(owner="finish", id=args.request, state=state, result=result, error=None))
    print(state)


if __name__ == "__main__":
    main()
