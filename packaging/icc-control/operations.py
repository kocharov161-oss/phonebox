"""Local ICC operation catalog and durable journal. Caller identity is supplied by the trusted host."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
import json
import re
import sqlite3
import time
from pathlib import Path


ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
REQUEST_ID = re.compile(r"[a-f0-9]{32}\Z")
APPROVAL_WINDOW = 900


class OperationUnavailable(Exception):
    """A target or observation is unavailable."""


class OperationConflict(Exception):
    """A request ID was reused for a different operation or a target is busy."""


class OperationForbidden(Exception):
    """The operator, capability or approval is no longer valid."""


@dataclass(frozen=True)
class Operation:
    target: str
    code: str
    name: str
    category: str
    perform: Callable[[], dict] | None
    risk: str = "read"
    binding: str | None = None
    approved_actor: str | None = None
    deadline: int | None = None
    confirmation: bool = False
    resource: str | None = None


class OperationJournal:
    def __init__(self, path: Path, operations: list[Operation], is_authorized=lambda _: True, action_available=lambda _: True,
                 delegated_operation=lambda: None):
        self.path = path
        self.is_authorized = is_authorized
        self.action_available = action_available
        self.delegated_operation = delegated_operation
        self.operations = {(op.target, op.code): op for op in operations}
        if len(self.operations) != len(operations) or any(
            not ID.fullmatch(op.target) or not ID.fullmatch(op.code) for op in operations
        ):
            raise ValueError("Invalid operations catalog")
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS operation (
                    id TEXT PRIMARY KEY, actor TEXT NOT NULL, target TEXT NOT NULL,
                    code TEXT NOT NULL, name TEXT NOT NULL, state TEXT NOT NULL,
                    created REAL NOT NULL, started REAL, finished REAL,
                    result TEXT, error TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS busy_target ON operation(target)
                    WHERE state IN ('queued', 'running');
                CREATE INDEX IF NOT EXISTS operation_actor_time ON operation(actor, created DESC);
                CREATE TABLE IF NOT EXISTS operation_approval (
                    id TEXT PRIMARY KEY, binding TEXT NOT NULL, approved REAL, deadline REAL
                );
                CREATE TABLE IF NOT EXISTS operation_confirmation (
                    id TEXT PRIMARY KEY REFERENCES operation(id), confirmed REAL NOT NULL
                );
                """)
            db.execute("""
                UPDATE operation SET state = 'interrupted', finished = ?, error = 'worker-restarted'
                 WHERE state IN ('queued', 'running')
                """, (time.time(),))
            self._reconcile_boot(db)
        self.workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="icc-operation")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def close(self):
        self.workers.shutdown(wait=True)

    def catalog(self, actor=None):
        operations = [op for op in self.operations.values() if op.risk == "read" or self.action_available(op)]
        delegated = self.delegated_operation()
        if delegated is not None and delegated.approved_actor == actor:
            with self._connect() as db:
                if not self._consumed(db, delegated.binding):
                    operations.append(delegated)
        return [dict(target=op.target, code=op.code, name=op.name, category=op.category, risk=op.risk,
                     **({"confirmation": True, "resource": op.resource, "deadline": op.deadline} if op.confirmation else {}))
                for op in operations]

    def _lookup(self, target, code):
        op = self.operations.get((target, code))
        if op is not None:
            return op
        delegated = self.delegated_operation()
        return delegated if delegated and (delegated.target, delegated.code) == (target, code) else None

    def _allowed_action(self, op, actor, now):
        if op.approved_actor is None:
            return self.action_available(op)
        return op.approved_actor == actor and now < op.deadline and self.delegated_operation() == op

    @staticmethod
    def _consumed(db, binding):
        return db.execute("SELECT 1 FROM operation_approval WHERE binding=? AND approved IS NOT NULL LIMIT 1",
                          (binding,)).fetchone() is not None

    def request(self, actor: str, request_id: str, target: str, code: str, supports_confirmation=True):
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id) or any(
            not isinstance(value, str) or not ID.fullmatch(value) for value in (actor, target, code)
        ):
            raise ValueError("Invalid operation identity")
        if not self.is_authorized(actor):
            raise OperationForbidden
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_proposals(db)
            found = db.execute("SELECT * FROM operation WHERE id = ?", (request_id,)).fetchone()
            if found is not None:
                if (found["actor"], found["target"], found["code"]) != (actor, target, code):
                    raise OperationConflict("Request ID already in use")
                return self._public(found)
            op = self._lookup(target, code)
            if op is None or op.confirmation and not supports_confirmation:
                raise OperationUnavailable("Unknown operation")
            if op.risk != "read":
                now = time.time()
                if not self._allowed_action(op, actor, now) or op.deadline is not None and self._consumed(db, op.binding):
                    raise OperationForbidden
                if db.execute("SELECT COUNT(*) FROM operation WHERE state IN ('awaiting-approval','awaiting-confirmation')").fetchone()[0] >= 12:
                    raise OperationConflict("Approval queue is full")
                pending = "awaiting-confirmation" if op.confirmation else "awaiting-approval"
                db.execute("""INSERT INTO operation (id, actor, target, code, name, state, created)
                             VALUES (?, ?, ?, ?, ?, ?, ?)""",
                           (request_id, actor, target, code, op.name, pending, now))
                db.execute("INSERT INTO operation_approval (id,binding,deadline) VALUES (?,?,?)", (request_id, op.binding, op.deadline))
                return self._public(db.execute("SELECT * FROM operation WHERE id=?", (request_id,)).fetchone())
            if db.execute("SELECT COUNT(*) FROM operation WHERE state IN ('queued', 'running')").fetchone()[0] >= 8:
                raise OperationConflict("Operation queue is full")
            try:
                db.execute("""
                    INSERT INTO operation (id, actor, target, code, name, state, created)
                    VALUES (?, ?, ?, ?, ?, 'queued', ?)
                    """, (request_id, actor, target, code, op.name, time.time()))
            except sqlite3.IntegrityError as error:
                raise OperationConflict("Target is busy") from error
        try:
            self.workers.submit(self._perform, actor, request_id, op)
        except RuntimeError:
            self._finish(request_id, "interrupted", None, "worker-unavailable")
        return self.get(actor, request_id)

    def confirm(self, actor, request_id, target, code):
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id) or any(
            not isinstance(value, str) or not ID.fullmatch(value) for value in (actor, target, code)
        ):
            raise ValueError("Invalid confirmation identity")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.is_authorized(actor):
                raise OperationForbidden
            entry = db.execute("""SELECT operation.*,operation_approval.binding,operation_confirmation.confirmed
                                  FROM operation JOIN operation_approval USING(id)
                                  LEFT JOIN operation_confirmation USING(id) WHERE id=?""", (request_id,)).fetchone()
            if entry is None or (entry["actor"], entry["target"], entry["code"]) != (actor, target, code):
                raise OperationForbidden
            if entry["confirmed"] is not None:
                return self._public(entry)
            op = self._lookup(target, code)
            now = time.time()
            if (op is None or not op.confirmation or entry["state"] != "awaiting-confirmation"
                    or entry["binding"] != op.binding or not self._allowed_action(op, actor, now)
                    or self._consumed(db, op.binding)):
                raise OperationForbidden
            db.execute("INSERT INTO operation_confirmation VALUES (?,?)", (request_id, now))
            db.execute("UPDATE operation SET state='awaiting-approval' WHERE id=?", (request_id,))
            return self._public(db.execute("SELECT * FROM operation WHERE id=?", (request_id,)).fetchone())

    def _perform(self, actor: str, request_id: str, op: Operation):
        with self._connect() as db:
            db.execute("UPDATE operation SET state = 'running', started = ? WHERE id = ?",
                       (time.time(), request_id))
        try:
            if not self.is_authorized(actor):
                self._finish(request_id, "failed", None, "authorization-expired")
                return
            result = json.dumps(op.perform(), ensure_ascii=False, allow_nan=False)
            if len(result.encode()) > 12_288:
                self._finish(request_id, "failed", None, "result-too-large")
            else:
                self._finish(request_id, "succeeded", result, None)
        except OperationUnavailable:
            self._finish(request_id, "failed", None, "observation-unavailable")
        except Exception:
            self._finish(request_id, "failed", None, "operation-failed")

    def _finish(self, request_id: str, state: str, result: str | None, error: str | None):
        with self._connect() as db:
            db.execute("UPDATE operation SET state = ?, finished = ?, result = ?, error = ? WHERE id = ?",
                       (state, time.time(), result, error, request_id))

    def get(self, actor: str, request_id: str):
        with self._connect() as db:
            row = db.execute("SELECT * FROM operation WHERE actor = ? AND id = ?", (actor, request_id)).fetchone()
        return self._public(row) if row is not None else None

    def recent(self, actor: str):
        with self._connect() as db:
            self._expire_proposals(db)
            rows = db.execute("SELECT * FROM operation WHERE actor = ? ORDER BY created DESC LIMIT 30", (actor,)).fetchall()
        return [self._public(row) for row in rows]

    @staticmethod
    def _expire_proposals(db):
        now = time.time()
        db.execute("""UPDATE operation SET state='expired', finished=?, error='authorization-expired'
                      WHERE state IN ('awaiting-approval','awaiting-confirmation') AND (created <= ? OR id IN
                         (SELECT id FROM operation_approval WHERE deadline <= ?))""", (now, now - APPROVAL_WINDOW, now))
        db.execute("""UPDATE operation SET state='interrupted',error='reboot-unverified'
                      WHERE state='issued' AND finished <= ?""", (now - APPROVAL_WINDOW,))

    def owner_claim(self, actor, request_id, target, code, binding, deadline, critical):
        now = time.time()
        op = self._lookup(target, code)
        if (not op or op.risk == "read" or op.binding != binding or critical is not (op.risk == "critical")
                or type(deadline) is not int or not now < deadline <= now + APPROVAL_WINDOW
                or not self.is_authorized(actor) or not self._allowed_action(op, actor, now)
                or op.deadline is not None and deadline != op.deadline):
            raise OperationForbidden
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            if not now < deadline or not self.is_authorized(actor) or not self._allowed_action(op, actor, now):
                raise OperationForbidden
            entry = db.execute("""SELECT operation.*,operation_approval.binding,operation_confirmation.confirmed
                                  FROM operation JOIN operation_approval USING(id)
                                  LEFT JOIN operation_confirmation USING(id) WHERE id=?""", (request_id,)).fetchone()
            if (entry is None or (entry["actor"], entry["target"], entry["code"], entry["binding"])
                    != (actor, target, code, binding) or not now < deadline <= entry["created"] + APPROVAL_WINDOW):
                raise OperationForbidden
            if entry["state"] != "awaiting-approval" or op.deadline is not None and self._consumed(db, op.binding):
                raise OperationConflict("Approval has already been handled")
            if op.confirmation and not entry["created"] <= (entry["confirmed"] or 0) <= now:
                raise OperationForbidden
            if db.execute("SELECT 1 FROM operation WHERE target=? AND state='issued' LIMIT 1", (target,)).fetchone():
                raise OperationConflict("Reboot is not yet verified")
            try:
                db.execute("UPDATE operation SET state='running', started=? WHERE id=?", (now, request_id))
            except sqlite3.IntegrityError as error:
                raise OperationConflict("Target is busy") from error
            db.execute("UPDATE operation_approval SET approved=?, deadline=? WHERE id=?", (now, deadline, request_id))

    def owner_finish(self, request_id, state, result, error):
        if state not in ("succeeded", "failed", "issued", "interrupted") or (result is not None and not isinstance(result, dict)):
            raise ValueError("Invalid operation result")
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False) if result is not None else None
        if encoded is not None and len(encoded.encode()) > 12_288:
            raise ValueError("Invalid operation result")
        with self._connect() as db:
            found = db.execute("""UPDATE operation SET state=?,finished=?,result=?,error=?
                                  WHERE id=? AND state IN ('running','issued')
                                  AND id IN (SELECT id FROM operation_approval WHERE approved IS NOT NULL)""",
                               (state, time.time(), encoded, error, request_id)).rowcount
            if found != 1:
                raise OperationConflict("No approved operation is running")

    @staticmethod
    def _public(row):
        result = json.loads(row["result"]) if row["result"] is not None else None
        if isinstance(result, dict):
            result.pop("previousBoot", None)
        return dict(id=row["id"], target=row["target"], code=row["code"], name=row["name"], state=row["state"],
                    created=row["created"], duration=max(0, row["finished"] - row["started"])
                    if row["finished"] is not None and row["started"] is not None else None,
                    result=result, error=row["error"])

    @staticmethod
    def _reconcile_boot(db):
        path = Path("/proc/sys/kernel/random/boot_id")
        if not path.is_file():
            return
        boot = path.read_text().strip()
        rows = db.execute("SELECT id,result,finished FROM operation WHERE state='issued'").fetchall()
        for row in rows:
            now = time.time()
            previous = json.loads(row["result"] or "{}").get("previousBoot")
            if previous and previous != boot and 0 < now - row["finished"] < APPROVAL_WINDOW:
                db.execute("UPDATE operation SET state='succeeded',result=? WHERE id=?",
                           (json.dumps(dict(status="Подтверждён новый цикл загрузки", observed=now)), row["id"]))
            elif now - row["finished"] >= APPROVAL_WINDOW:
                db.execute("UPDATE operation SET state='interrupted',error='reboot-unverified' WHERE id=?", (row["id"],))


def observation_catalog(registry_path: Path, panel_path: Path):
    """Describe the operations supported by the existing ICC reader projection."""
    targets = json.loads(registry_path.read_text(encoding="utf-8"))["targets"]

    def observation(target, field):
        view = json.loads(panel_path.read_text(encoding="utf-8"))["dashboard"]
        item = next((n for n in view["sites" if target["kind"] == "https" else "nodes"]
                     if n["id"] == target["id"]), None)
        if item is None:
            raise OperationUnavailable
        last = item.get("last")
        fresh = last is not None and 0 <= time.time() - last <= 2 * target["interval"] + 10
        result = dict(observed=last, fresh=fresh, state=item["state"], status=item["status"])
        if not fresh:
            return result
        if field == "sites":
            result.update(http=item.get("http"), latency=item.get("latency"))
        elif field == "services":
            result["services"] = [dict(name=s["name"], up=s["up"]) for s in item.get("services", [])
                                  if s["name"] in target.get("services", [])]
        elif field == "network":
            result.update(
                interfaces=[{key: link.get(key) for key in ("name", "state", "rx", "tx", "errors", "drops")}
                            for link in item.get("links", [])[:24]],
                tunnels=[{key: link.get(key) for key in ("name", "rx", "tx")}
                         for link in item.get("tunnels", [])[:12]],
                collectionSeconds=item.get("latency"),
            )
        elif field == "backup":
            backup = item.get("backup") or {}
            result.update(snapshot=backup.get("last"), readable=backup.get("readable"))
        else:
            result.update(cpu=item.get("cpu"), memory=item.get("ram"), available=item.get("available"),
                          uptime=item.get("uptime"))
        return result

    operations = []
    metadata = {
        "diagnostic": ("node-snapshot", "Прочитать состояние узла"),
        "services": ("service-observation", "Прочитать состояние служб"),
        "network": ("network-observation", "Прочитать счётчики сети"),
        "backup": ("backup-observation", "Прочитать статус снимка"),
        "sites": ("site-observation", "Прочитать последнюю HTTPS-проверку"),
    }
    for target in targets:
        if target["lifecycle"] != "active":
            continue
        fields = ["sites"] if target["kind"] == "https" else ["diagnostic"]
        for field in ("services", "network", "backup"):
            if target["kind"] != "https" and target.get(field):
                fields.append(field)
        for field in fields:
            code, name = metadata[field]
            operations.append(Operation(target["id"], code, name, field,
                                        lambda target=target, field=field: observation(target, field)))
    return operations
