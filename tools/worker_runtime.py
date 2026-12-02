"""Persist connector work locally without importing the server's business modules."""

import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from http.client import HTTPException
from pathlib import Path
from threading import RLock
from uuid import uuid4

from tools.worker_client import MAX_PACKET_BYTES, WorkerRequestError, authorization_denied, valid_request_id


LOCAL_SCOPE_REJECTION = -1
LOCAL_SIZE_REJECTION = -2
SCHEMA = """
CREATE TABLE IF NOT EXISTS inbound (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL UNIQUE, packet TEXT NOT NULL,
    rejected_status INTEGER
);
CREATE TABLE IF NOT EXISTS inbound_accepted (
    source TEXT PRIMARY KEY NOT NULL, fingerprint BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS delivery (
    slot INTEGER PRIMARY KEY CHECK(slot=1), request_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL, wechat_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('claiming','sending','reporting')), result TEXT
);
CREATE TABLE IF NOT EXISTS reply_sync_conflict (
    request_id TEXT PRIMARY KEY NOT NULL, chat_id INTEGER NOT NULL, wechat_id TEXT NOT NULL,
    result TEXT NOT NULL CHECK(result IN ('sent','unknown')), recorded_at INTEGER NOT NULL, resolved_at INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS open_reply_sync_conflict
    ON reply_sync_conflict(chat_id, wechat_id) WHERE resolved_at IS NULL;
CREATE TABLE IF NOT EXISTS connector_control (
    slot INTEGER PRIMARY KEY CHECK(slot=1), paused INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS connector_group (
    chat_id INTEGER NOT NULL, wechat_id TEXT NOT NULL, configured INTEGER NOT NULL DEFAULT 1,
    listening INTEGER NOT NULL DEFAULT 1, replies INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY(chat_id, wechat_id)
);
CREATE TABLE IF NOT EXISTS connector_group_name (
    chat_id INTEGER NOT NULL, wechat_id TEXT NOT NULL, chat_name TEXT NOT NULL,
    PRIMARY KEY(chat_id, wechat_id)
);
CREATE TABLE IF NOT EXISTS adapter_profile (
    slot INTEGER PRIMARY KEY CHECK(slot=1), account_id TEXT NOT NULL, host TEXT NOT NULL, port INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS adapter_cursor (
    chat_id INTEGER NOT NULL, wechat_id TEXT NOT NULL, sort_seq INTEGER NOT NULL, started_at INTEGER NOT NULL,
    PRIMARY KEY(chat_id, wechat_id)
);
CREATE TABLE IF NOT EXISTS adapter_status (
    slot INTEGER PRIMARY KEY CHECK(slot=1), state TEXT NOT NULL, checked_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS adapter_network (
    slot INTEGER PRIMARY KEY CHECK(slot=1), state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS adapter_binding_review (
    chat_id INTEGER NOT NULL, wechat_id TEXT NOT NULL, PRIMARY KEY(chat_id, wechat_id)
);
"""


def queue_event_key(chat_id, sort_seq, local_id, wechat_id, shard):
    return json.dumps([chat_id, sort_seq, local_id, wechat_id, shard], ensure_ascii=False)


def _fingerprint(event):
    # Display names may change between two reads of the same source message.
    content = {key: value for key, value in event.items() if key != "sender"}
    packet = json.dumps(content, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)
    return hashlib.sha256(packet.encode("utf-8")).digest()


@contextmanager
def exclusive_queue(path):
    """Hold the same OS-backed lock for the adapter and for a stopped-queue snapshot."""
    lock_path = path.with_name(f"{path.name}.lock.sqlite3")
    with closing(sqlite3.connect(lock_path, timeout=0)) as owner:
        try:
            owner.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                raise RuntimeError("已有连接器正在使用此本机队列") from error
            raise
        yield


class WorkerStore:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def enqueue(self, event, *, enforce_controls=False, retain_oversize=False):
        """Save before advancing the upstream cursor. Replayed IDs keep their original packet."""
        if not isinstance(event, dict):
            raise ValueError("消息格式无效")
        integers = [event.get(key) for key in ("chat_id", "sort_seq", "local_id")]
        wechat_id, shard = event.get("wechat_id"), event.get("shard", "")
        if (any(type(value) is not int or not 1 <= value < 2**63 for value in integers)
                or not isinstance(wechat_id, str) or not 1 <= len(wechat_id.strip()) <= 120
                or not isinstance(shard, str) or len(shard.strip()) > 120):
            raise ValueError("消息来源标识无效")
        event = event | {"wechat_id": wechat_id.strip(), "shard": shard.strip()}
        source = queue_event_key(*integers, event["wechat_id"], event["shard"])
        packet = json.dumps(event, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)
        rejected_status = None
        if len(packet.encode("utf-8")) > MAX_PACKET_BYTES:
            content = event.get("content")
            if not retain_oversize or not isinstance(content, str) or not content:
                raise ValueError("提交的消息超过大小限制")
            # Keep the source and a stable digest for replays, without retaining an unbounded body.
            event = event | {"content": "", "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest()}
            packet = json.dumps(event, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)
            if len(packet.encode("utf-8")) > MAX_PACKET_BYTES:
                raise ValueError("提交的消息超过大小限制")
            rejected_status = LOCAL_SIZE_REJECTION
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT packet FROM inbound WHERE source=?", (source,)).fetchone()
            if previous is not None:
                if previous["packet"] != packet:
                    saved = json.loads(previous["packet"])
                    if (not isinstance(saved.get("sender"), str) or not isinstance(event.get("sender"), str)
                            or saved | {"sender": event["sender"]} != event):
                        raise ValueError("本机待传消息的来源标识冲突")
                return False
            accepted = db.execute("SELECT fingerprint FROM inbound_accepted WHERE source=?", (source,)).fetchone()
            if accepted is not None:
                if accepted["fingerprint"] != _fingerprint(event):
                    raise ValueError("本机已上传消息的来源标识冲突")
                return False
            if enforce_controls and not _chat_enabled(db, integers[0], event["wechat_id"]):
                raise ValueError("本机会话监听已暂停")
            db.execute("INSERT INTO inbound(source, packet, rejected_status) VALUES (?, ?, ?)",
                       (source, packet, rejected_status))
            return True

    def counts(self):
        with self.connect() as db:
            return _queue_counts(db)

    def adapter_status(self):
        with self.connect() as db:
            return _queue_counts(db) | _queue_controls(db)

    def configure_groups(self, bindings, *, names=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE connector_group SET configured=0 WHERE configured=1")
            db.executemany("""INSERT INTO connector_group(chat_id, wechat_id) VALUES (?, ?)
                ON CONFLICT(chat_id, wechat_id) DO UPDATE SET configured=1""", bindings.items())
            db.execute("""DELETE FROM adapter_cursor WHERE NOT EXISTS (SELECT 1 FROM connector_group g
                WHERE g.chat_id=adapter_cursor.chat_id AND g.wechat_id=adapter_cursor.wechat_id AND g.configured=1)""")
            if names is not None:
                db.executemany("""INSERT INTO connector_group_name VALUES (?, ?, ?)
                    ON CONFLICT(chat_id, wechat_id) DO UPDATE SET chat_name=excluded.chat_name""",
                    ((chat_id, bindings[chat_id], name) for chat_id, name in names.items()))

    def bind_adapter_profile(self, account_id, host, port, *, verified=False):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT account_id, host, port FROM adapter_profile WHERE slot=1").fetchone()
            if row is not None and tuple(row) != (account_id, host, port):
                raise ValueError("本机队列属于另一微信账号或服务器，请选择另外的队列文件")
            if row is None and verified:
                db.execute("INSERT INTO adapter_profile VALUES (1, ?, ?, ?)", (account_id, host, port))
            return row is not None or verified

    def cursor(self, chat_id, wechat_id):
        with self.connect() as db:
            row = db.execute("SELECT sort_seq, started_at FROM adapter_cursor WHERE chat_id=? AND wechat_id=?",
                             (chat_id, wechat_id)).fetchone()
            return tuple(row) if row else None

    def start_cursor(self, chat_id, wechat_id, seq, started_at):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not _chat_enabled(db, chat_id, wechat_id):
                return None
            db.execute("INSERT OR IGNORE INTO adapter_cursor VALUES (?, ?, ?, ?)", (chat_id, wechat_id, seq, started_at))
            return tuple(db.execute("SELECT sort_seq, started_at FROM adapter_cursor WHERE chat_id=? AND wechat_id=?",
                                    (chat_id, wechat_id)).fetchone())

    def advance_cursor(self, chat_id, wechat_id, cursor, seq):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if _chat_enabled(db, chat_id, wechat_id):
                db.execute("""UPDATE adapter_cursor SET sort_seq=? WHERE chat_id=? AND wechat_id=?
                    AND sort_seq=? AND started_at=?""", (seq, chat_id, wechat_id, *cursor))

    def note_adapter(self, state, *, review=()):
        with self.connect() as db:
            db.execute("""INSERT INTO adapter_status VALUES (1, ?, ?)
                ON CONFLICT(slot) DO UPDATE SET state=excluded.state, checked_at=excluded.checked_at""",
                (state, int(time.time())))
            db.execute("DELETE FROM adapter_binding_review")
            db.executemany("INSERT INTO adapter_binding_review VALUES (?, ?)", review)

    def note_network(self, state):
        with self.connect() as db:
            db.execute("""INSERT INTO adapter_network VALUES (1, ?)
                ON CONFLICT(slot) DO UPDATE SET state=excluded.state""", (state,))

    def reply_scope(self):
        with self.connect() as db:
            return dict(db.execute("""SELECT chat_id, wechat_id FROM connector_group AS g
                WHERE configured=1 AND listening=1 AND replies=1
                AND NOT EXISTS (SELECT 1 FROM reply_sync_conflict AS c
                    WHERE c.chat_id=g.chat_id AND c.wechat_id=g.wechat_id AND c.resolved_at IS NULL)
                AND NOT EXISTS (SELECT 1 FROM connector_control WHERE slot=1 AND paused=1)"""))

    def apply_controls(self, request):
        if not isinstance(request, dict):
            raise ValueError("设置格式无效")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if request.keys() == {"paused"} and type(request["paused"]) is bool:
                db.execute("""INSERT INTO connector_control VALUES (1, ?)
                    ON CONFLICT(slot) DO UPDATE SET paused=excluded.paused""", (request["paused"],))
                return
            if request.keys() == {"resolve_reply_conflict"}:
                _resolve_reply_conflict(db, request["resolve_reply_conflict"])
                return
            if request.keys() != {"groups"} or not isinstance(request["groups"], list):
                raise ValueError("设置格式无效")
            checked = set()
            for group in request["groups"]:
                if (not isinstance(group, dict) or group.keys() != {"chat_id", "wechat_id", "listening", "replies"}
                        or type(group["chat_id"]) is not int or not 1 <= group["chat_id"] < 2**63
                        or not isinstance(group["wechat_id"], str)
                        or type(group["listening"]) is not bool or type(group["replies"]) is not bool):
                    raise ValueError("群设置格式无效")
                chat_id, wechat_id = group["chat_id"], group["wechat_id"]
                if chat_id in checked:
                    raise ValueError("群设置重复")
                checked.add(chat_id)
                listening = group["listening"]
                changed = db.execute("""UPDATE connector_group SET listening=?, replies=?
                    WHERE chat_id=? AND wechat_id=? AND configured=1""",
                    (listening, listening and group["replies"], chat_id, wechat_id)).rowcount
                if not changed:
                    raise ValueError("会话绑定已变化，请重新打开群设置")
                if not listening:
                    db.execute("DELETE FROM adapter_cursor WHERE chat_id=? AND wechat_id=?", (chat_id, wechat_id))

    @contextmanager
    def session(self, client, *, account=None):
        with exclusive_queue(self.path):
            if account is not None:
                self.bind_adapter_profile(account, client.host, client.port)
            with self.connect() as db:
                db.execute("UPDATE delivery SET state='reporting', result='unknown' WHERE state='sending'")
            session = _WorkerSession(self, client)
            try:
                yield session
            finally:
                session.close()


def _queue_counts(db):
    pending, rejected = db.execute("SELECT COUNT(*)-COUNT(rejected_status), COUNT(rejected_status) FROM inbound").fetchone()
    delivery = db.execute("SELECT chat_id, state, result FROM delivery").fetchone()
    return {"pending": pending, "rejected": rejected, "delivery": dict(delivery) if delivery else None}


def _paused(db):
    row = db.execute("SELECT paused FROM connector_control WHERE slot=1").fetchone()
    return bool(row and row[0])


def _chat_enabled(db, chat_id, wechat_id):
    return not _paused(db) and db.execute("""SELECT 1 FROM connector_group
        WHERE chat_id=? AND wechat_id=? AND configured=1 AND listening=1""", (chat_id, wechat_id)).fetchone() is not None


def _resolve_reply_conflict(db, conflict):
    if not isinstance(conflict, dict) or conflict.keys() != {"request_id", "chat_id", "wechat_id", "result"}:
        raise ValueError("回执核对信息无效")
    request_id, chat_id, wechat_id, result = (conflict[key] for key in ("request_id", "chat_id", "wechat_id", "result"))
    if (not valid_request_id(request_id) or type(chat_id) is not int or not 1 <= chat_id < 2**63
            or not isinstance(wechat_id, str) or not 1 <= len(wechat_id) <= 120 or result not in ("sent", "unknown")):
        raise ValueError("回执核对信息无效")
    changed = db.execute("""UPDATE reply_sync_conflict SET resolved_at=?
        WHERE request_id=? AND chat_id=? AND wechat_id=? AND result=? AND resolved_at IS NULL
        AND EXISTS (SELECT 1 FROM connector_group AS g
            WHERE g.chat_id=reply_sync_conflict.chat_id AND g.wechat_id=reply_sync_conflict.wechat_id AND g.configured=1)""",
        (int(time.time()), request_id, chat_id, wechat_id, result)).rowcount
    if not changed:
        raise ValueError("待核对回执或群绑定已变化，请刷新后再确认")


def read_queue_counts(path, *, sources=None):
    path = Path(path).resolve()
    empty = _empty_inspection()
    if sources is not None:
        empty["upload_states"] = {}
    if not path.is_file():
        return empty
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        tables = {row[0] for row in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
            AND name IN ('inbound','delivery','connector_control','connector_group','connector_group_name',
                         'adapter_status','adapter_network','adapter_binding_review','inbound_accepted',
                         'reply_sync_conflict','adapter_profile')""")}
        if not {"inbound", "delivery"} <= tables:
            return empty
        controls = _queue_controls(db) if {"connector_control", "connector_group"} <= tables else {"paused": False, "bindings": []}
        state = None
        if "adapter_status" in tables:
            row = db.execute("SELECT state, checked_at FROM adapter_status WHERE slot=1").fetchone()
            if row is not None:
                state = row["state"]
                if state != "stopped" and row["checked_at"] + 60 < time.time():
                    state = "stale"
        names = []
        network = None
        if "adapter_network" in tables and state not in ("stopped", "stale"):
            row = db.execute("SELECT state FROM adapter_network WHERE slot=1").fetchone()
            network = row["state"] if row is not None else None
        if {"connector_group", "connector_group_name"} <= tables:
            names = [dict(item) for item in db.execute("""SELECT g.chat_id, n.chat_name
                FROM connector_group g JOIN connector_group_name n USING (chat_id, wechat_id)
                WHERE g.configured=1 ORDER BY g.chat_id""")]
        conflicts = []
        if {"reply_sync_conflict", "connector_group"} <= tables:
            conflicts = [dict(row) for row in db.execute("""SELECT c.request_id, c.chat_id, c.wechat_id, c.result
                FROM reply_sync_conflict AS c JOIN connector_group AS g USING (chat_id, wechat_id)
                WHERE c.resolved_at IS NULL AND g.configured=1 ORDER BY c.chat_id""")]
        review = []
        if state == "binding_mismatch" and {"adapter_binding_review", "connector_group"} <= tables:
            review = [row[0] for row in db.execute("""SELECT b.chat_id
                FROM adapter_binding_review AS b JOIN connector_group AS g USING (chat_id, wechat_id)
                WHERE g.configured=1 ORDER BY b.chat_id""")]
        account = db.execute("SELECT account_id,host,port FROM adapter_profile WHERE slot=1").fetchone() if "adapter_profile" in tables else None
        history = [dict(row) for row in db.execute("SELECT chat_id,wechat_id FROM connector_group ORDER BY chat_id,wechat_id")] if "connector_group" in tables else []
        unused = account is None and all(not db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
            for table in ("inbound", "inbound_accepted", "delivery", "reply_sync_conflict") if table in tables)
        result = _queue_counts(db) | {"queue_available": True, "adapter_state": state, "adapter_network": network, "binding_groups": names,
                                      "reply_conflicts": conflicts, "binding_review": review,
                                      "queue_account": account[0] if account else None,
                                      "queue_host": account[1] if account else None, "queue_port": account[2] if account else None,
                                      "historical_bindings": history, "unverified_empty": unused} | controls
        if sources is not None:
            result["upload_states"] = _upload_states(db, tables, sources)
        return result


def _upload_states(db, tables, sources):
    if not sources:
        return {}
    placeholders = ", ".join("?" for _ in sources)
    states = {}
    if "inbound_accepted" in tables:
        states.update({row[0]: {"upload_state": "accepted"} for row in db.execute(
            f"SELECT source FROM inbound_accepted WHERE source IN ({placeholders})", sources)})
    for row in db.execute(f"SELECT source, rejected_status FROM inbound WHERE source IN ({placeholders})", sources):
        code = row["rejected_status"]
        states[row["source"]] = {"upload_state": "pending"} if code is None else {
            "upload_state": "rejected", "upload_code": code
        }
    return states


def _queue_controls(db):
    return {"paused": _paused(db), "bindings": [
        {"chat_id": row["chat_id"], "wechat_id": row["wechat_id"],
         "listening": bool(row["listening"]), "replies": bool(row["replies"])}
        for row in db.execute("""SELECT chat_id, wechat_id, listening, replies
            FROM connector_group WHERE configured=1 ORDER BY chat_id""")
    ]}


def _empty_inspection():
    return {"queue_available": False, "pending": 0, "rejected": 0, "delivery": None, "paused": False,
            "bindings": [], "adapter_state": None, "binding_groups": [], "reply_conflicts": [], "binding_review": [],
            "queue_account": None}


class _WorkerSession:
    def __init__(self, store, client):
        self.store = store
        self.client = client
        self.lock = RLock()
        self.active = True

    def close(self):
        with self.lock:
            self.active = False

    def _ensure_active(self):
        if not self.active:
            raise RuntimeError("连接器会话已关闭")

    def flush_pending(self, *, inbound_bindings, reply_bindings, limit=50, stopping=None, hold_unauthorized=False):
        """Upload messages even when reporting the previous send needs another attempt."""
        with self.lock:
            report_error = None
            outcome = None
            try:
                outcome = self.flush_result(bindings=reply_bindings)
            except (OSError, RuntimeError, HTTPException) as error:
                if hold_unauthorized and authorization_denied(error):
                    raise
                report_error = error
            try:
                submitted = self.flush_inbound(limit=limit, bindings=inbound_bindings, stopping=stopping,
                                               hold_unauthorized=hold_unauthorized)
            except (OSError, RuntimeError, HTTPException) as error:
                if report_error is not None and not (hold_unauthorized and authorization_denied(error)):
                    raise report_error from error
                raise
            if report_error is not None:
                raise report_error
            return submitted, outcome

    def flush_inbound(self, *, limit=50, bindings=None, stopping=None, hold_unauthorized=False):
        """Retry lost acknowledgements and retain permanently rejected rows for review."""
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("待传消息批量无效")
        with self.lock:
            self._ensure_active()
            with self.store.connect() as db:
                pending = db.execute("SELECT id, source, packet FROM inbound WHERE rejected_status IS NULL ORDER BY id LIMIT ?",
                                     (limit,)).fetchall()
            submitted = 0
            for row in pending:
                if stopping is not None and stopping():
                    break
                event = json.loads(row["packet"])
                rejected = None
                if bindings is not None and bindings.get(event["chat_id"]) != event["wechat_id"]:
                    rejected = LOCAL_SCOPE_REJECTION
                else:
                    try:
                        self.client.submit(event)
                    except WorkerRequestError as error:
                        if error.status not in (400, 403, 409) or (hold_unauthorized and authorization_denied(error)):
                            raise
                        rejected = error.status
                with self.store.connect() as db:
                    if rejected is not None:
                        db.execute("UPDATE inbound SET rejected_status=? WHERE id=?", (rejected, row["id"]))
                    else:
                        db.execute("""INSERT INTO inbound_accepted(source, fingerprint) VALUES (?, ?)
                            ON CONFLICT(source) DO UPDATE SET fingerprint=excluded.fingerprint""",
                            (row["source"], _fingerprint(event)))
                        db.execute("DELETE FROM inbound WHERE id=?", (row["id"],))
                        submitted += 1
            return submitted

    def flush_result(self, *, bindings=None):
        with self.lock:
            self._ensure_active()
            with self.store.connect() as db:
                delivery = db.execute("SELECT * FROM delivery").fetchone()
            if delivery is None:
                return None
            request_id = delivery["request_id"]
            if delivery["state"] == "reporting":
                result = delivery["result"]
            elif (delivery["state"] == "claiming" and bindings is not None
                  and bindings.get(delivery["chat_id"]) != delivery["wechat_id"]):
                result = "queued"
                self._save_result(request_id, result)
            else:
                return None
            conflicted = False
            try:
                self.client.report_reply(request_id, result)
            except WorkerRequestError as error:
                if error.status != 409:
                    raise
                # A restored ledger may have re-queued a reply already delivered by this device.
                conflicted = result != "queued"
            with self.store.connect() as db:
                if conflicted:
                    db.execute("""INSERT INTO reply_sync_conflict(request_id, chat_id, wechat_id, result, recorded_at)
                        VALUES (?, ?, ?, ?, ?)""", (request_id, delivery["chat_id"], delivery["wechat_id"],
                                                    result, int(time.time())))
                db.execute("DELETE FROM delivery WHERE request_id=?", (request_id,))
            return "conflict" if conflicted else result

    def _save_result(self, request_id, result):
        with self.store.connect() as db:
            db.execute("UPDATE delivery SET state='reporting', result=? WHERE request_id=?", (result, request_id))

    def send_next(self, chat_id, wechat_id, send_part, *, bindings=None):
        """The adapter checks the exact live chat and returns True only for confirmed delivery."""
        with self.lock:
            self._ensure_active()
            if (type(chat_id) is not int or not 1 <= chat_id < 2**63
                    or not isinstance(wechat_id, str) or not 1 <= len(wechat_id) <= 120):
                raise ValueError("回执目标会话无效")
            return self._send_next(chat_id, wechat_id, send_part, bindings)

    def _send_next(self, chat_id, wechat_id, send_part, bindings):
        pending_result = self.flush_result(bindings=bindings)
        if pending_result is not None:
            return pending_result
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("""SELECT 1 FROM reply_sync_conflict
                WHERE chat_id=? AND wechat_id=? AND resolved_at IS NULL""", (chat_id, wechat_id)).fetchone():
                return None
            delivery = db.execute("SELECT * FROM delivery").fetchone()
            if delivery is None:
                request_id = uuid4().hex
                db.execute("INSERT INTO delivery VALUES (1, ?, ?, ?, 'claiming', NULL)", (request_id, chat_id, wechat_id))
            elif (delivery["chat_id"], delivery["wechat_id"], delivery["state"]) != (chat_id, wechat_id, "claiming"):
                return None
            else:
                request_id = delivery["request_id"]

        try:
            payload = self.client.claim_reply(chat_id, wechat_id, request_id)
        except WorkerRequestError as error:
            if error.status == 403:
                self._save_result(request_id, "queued")
                self.flush_result()
            raise
        if payload is None:
            with self.store.connect() as db:
                db.execute("DELETE FROM delivery WHERE request_id=? AND state='claiming'", (request_id,))
            return None
        with self.store.connect() as db:
            changed = db.execute("UPDATE delivery SET state='sending' WHERE request_id=? AND state='claiming'",
                                 (request_id,)).rowcount
        if not changed:
            return None
        result = "unknown"
        inbound = payload.get("inbound_source")
        try:
            for index, part in enumerate(payload["parts"]):
                if inbound is not None:
                    part = part | {"inbound_source": inbound}
                confirmed = send_part(chat_id, wechat_id, part)
                if confirmed is not True:
                    if confirmed is None and index == 0:
                        result = "queued"
                    break
            else:
                result = "sent"
        finally:
            self._save_result(request_id, result)
        return self.flush_result()
