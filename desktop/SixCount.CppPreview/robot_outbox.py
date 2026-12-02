"""Durable, local message queue for the robot product."""

import base64
import hashlib
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from time import time
from uuid import uuid4


SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY, account TEXT NOT NULL, room TEXT NOT NULL,
    identity TEXT NOT NULL, packet TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending', 'accepted', 'rejected')),
    receipt TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
    next_attempt INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
    claim TEXT, isolated INTEGER NOT NULL DEFAULT 0, UNIQUE(account,room,identity)
);
CREATE INDEX IF NOT EXISTS robot_message_dispatch ON messages(state,next_attempt,id);
CREATE INDEX IF NOT EXISTS robot_message_account ON messages(account,id);
CREATE TABLE IF NOT EXISTS message_images (
    message_id INTEGER PRIMARY KEY REFERENCES messages(id), original BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS image_wait (
    account TEXT NOT NULL, room TEXT NOT NULL, identity TEXT NOT NULL, scope TEXT NOT NULL,
    packet TEXT NOT NULL, local_id INTEGER NOT NULL, shard TEXT NOT NULL,
    deadline INTEGER NOT NULL, retry_at INTEGER NOT NULL, native_started INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account,room,identity)
);
CREATE TABLE IF NOT EXISTS upload_cooldowns (account TEXT PRIMARY KEY, retry_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS cursors (
    account TEXT NOT NULL, room TEXT NOT NULL, scope TEXT NOT NULL,
    seq INTEGER NOT NULL, started_at INTEGER NOT NULL, lease_until INTEGER NOT NULL DEFAULT 0,
    shard TEXT, local_id INTEGER,
    PRIMARY KEY(account,room)
);
CREATE TABLE IF NOT EXISTS versions (account TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS capture_stops (
    account TEXT NOT NULL, room TEXT NOT NULL, stopped_at INTEGER NOT NULL, PRIMARY KEY(account,room)
);
CREATE TABLE IF NOT EXISTS capture_grants (
    account TEXT NOT NULL, room TEXT NOT NULL, revision TEXT NOT NULL,
    not_before INTEGER NOT NULL, not_after INTEGER NOT NULL,
    monitoring_epoch TEXT NOT NULL DEFAULT '', PRIMARY KEY(account,room)
);
CREATE TABLE IF NOT EXISTS reply_claims (
    account TEXT NOT NULL, room TEXT NOT NULL, request_id TEXT NOT NULL, PRIMARY KEY(account,room)
);
CREATE TABLE IF NOT EXISTS reply_jobs (
    id TEXT PRIMARY KEY, account TEXT NOT NULL, room TEXT NOT NULL, source TEXT NOT NULL,
    claim TEXT NOT NULL, expires_at INTEGER NOT NULL, parts TEXT NOT NULL,
    reported INTEGER NOT NULL DEFAULT 0, next_attempt INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL, UNIQUE(room,source)
);
CREATE INDEX IF NOT EXISTS robot_reply_account ON reply_jobs(account,reported,next_attempt);
"""

STOP_OPERATIONS = ("disable", "clear")
IMAGE_WAIT_SECONDS = 28
MAX_ORIGINAL_IMAGE_BYTES = 5 * 1024 * 1024
AUDIT_PAGE_SIZE = 30
AUTHORIZATION_CHANGES = """CREATE TABLE IF NOT EXISTS authorization_changes (
    account TEXT NOT NULL, room TEXT NOT NULL, operation_id TEXT NOT NULL, request TEXT NOT NULL,
    stopping INTEGER NOT NULL, PRIMARY KEY(account,room)
)"""


class RobotOutbox:
    def __init__(self, path, *, require_server_grant=False):
        self.path = Path(path)
        self.require_server_grant = require_server_grant
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(cursors)")}
            for name, definition in (("lease_until", "INTEGER NOT NULL DEFAULT 0"), ("shard", "TEXT"),
                                     ("local_id", "INTEGER")):
                if name not in columns:
                    db.execute(f"ALTER TABLE cursors ADD COLUMN {name} {definition}")
            grants = {row["name"] for row in db.execute("PRAGMA table_info(capture_grants)")}
            if "monitoring_epoch" not in grants:
                db.execute("ALTER TABLE capture_grants ADD COLUMN monitoring_epoch TEXT NOT NULL DEFAULT ''")
            authorization_columns = {row["name"] for row in db.execute("PRAGMA table_info(authorization_changes)")}
            if "room" not in authorization_columns:
                if authorization_columns:
                    db.execute("ALTER TABLE authorization_changes RENAME TO legacy_authorization_changes")
                db.execute(AUTHORIZATION_CHANGES)
                if authorization_columns:
                    db.execute("""INSERT INTO authorization_changes (account,room,operation_id,request,stopping)
                        SELECT account,json_extract(request,'$.group_id'),operation_id,request,
                               json_extract(request,'$.operation') IN (?,?) FROM legacy_authorization_changes""",
                               STOP_OPERATIONS)
                    db.execute("DROP TABLE legacy_authorization_changes")

    @classmethod
    def for_server(cls, server, *, data_root=None):
        location = (data_root or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SixCountRobot") / "outbox"
        return cls(location / (server.scope_key + ".sqlite3"), require_server_grant=True)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=4)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def capture_lock(self, account):
        return self._account_lock(account, "capture-locks")

    def authorization_lock(self, account):
        return self._account_lock(account, "authorization-locks")

    @contextmanager
    def _account_lock(self, account, lock_directory):
        if not isinstance(account, str) or not account:
            raise ValueError("invalid robot account")
        # Keep account ownership and network requests outside the queue database's write lock.
        directory = self.path.parent / lock_directory
        directory.mkdir(exist_ok=True)
        key = hashlib.sha256(json.dumps([self.path.name, account]).encode()).hexdigest()
        with closing(sqlite3.connect(directory / (key + ".sqlite3"), timeout=0)) as lock:
            try:
                lock.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                yield False
            else:
                yield True

    def stage_authorization(self, request):
        account, room = request["wechat_account_id"], request["group_id"]
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT request FROM authorization_changes WHERE account=? AND room=?",
                                  (account, room)).fetchone()
            if previous:
                return json.loads(previous["request"]) == request
            db.execute("INSERT INTO authorization_changes (account,room,operation_id,request,stopping) VALUES (?,?,?,?,?)",
                       (account, room, request["operation_id"], json.dumps(request), request["operation"] in STOP_OPERATIONS))
            return True

    def pending_authorizations(self):
        with self.connect() as db:
            return [json.loads(row["request"]) for row in db.execute("SELECT request FROM authorization_changes ORDER BY account,room")]

    @staticmethod
    def _replace_capture_grants(db, account, snapshot):
        db.execute("DELETE FROM capture_grants WHERE account=?", (account,))
        grants = {}
        if snapshot:
            lease_end = snapshot["lease_expires_at"]
            for room in snapshot["groups"]:
                begins, expires = room["begins_at"], min(room["expires_at"], lease_end)
                if room["enabled"] and not room["revoked"] and 0 < begins < expires:
                    grants[room["group_id"]] = (room["revision"], begins, expires, room.get("monitoring_epoch", ""))
            db.executemany("""INSERT INTO capture_grants (account,room,revision,not_before,not_after,monitoring_epoch)
                VALUES (?,?,?,?,?,?)""", ((account, room, *grant) for room, grant in grants.items()))

        now = int(time())
        cursors = db.execute("SELECT room,scope,lease_until FROM cursors WHERE account=?", (account,)).fetchall()
        for cursor in cursors:
            grant = grants.get(cursor["room"])
            if grant is not None and now < cursor["lease_until"]:
                revision, begins, expires, epoch = grant
                try:
                    scope = json.loads(cursor["scope"])
                except ValueError:
                    scope = None
                expected = ["epoch", epoch] if epoch else [revision]
                if begins <= now < expires and isinstance(scope, list) and scope[1:] == expected:
                    # Read failures must not prevent the cursor from following an uninterrupted lease.
                    db.execute("UPDATE cursors SET lease_until=? WHERE account=? AND room=?",
                               (expires, account, cursor["room"]))
                    continue
            db.execute("DELETE FROM cursors WHERE account=? AND room=?", (account, cursor["room"]))

    def record_authorization(self, account, snapshot):
        with self.connect() as db:
            self._replace_capture_grants(db, account, snapshot)

    def finish_authorization(self, request, snapshot=None):
        account, room = request["wechat_account_id"], request["group_id"]
        with self.connect() as db:
            removed = db.execute("DELETE FROM authorization_changes WHERE account=? AND room=? AND operation_id=?",
                                 (account, room, request["operation_id"])).rowcount
            if removed and snapshot is not None:
                self._replace_capture_grants(db, account, snapshot)
            if removed and request["operation"] in STOP_OPERATIONS:
                db.execute("""INSERT INTO capture_stops VALUES (?,?,?)
                    ON CONFLICT(account,room) DO UPDATE SET stopped_at=MAX(capture_stops.stopped_at,excluded.stopped_at)""",
                           (account, room, int(time())))
                db.execute("DELETE FROM cursors WHERE account=? AND room=?", (account, room))

    def stopped_rooms(self, account):
        with self.connect() as db:
            return {row["room"] for row in db.execute("SELECT room FROM authorization_changes WHERE account=? AND stopping=1",
                                                       (account,))}

    def _capture_deadline(self, db, account, room, watch):
        if db.execute("SELECT 1 FROM authorization_changes WHERE account=? AND room=? AND stopping=1",
                      (account, room)).fetchone():
            return None
        stop = db.execute("SELECT stopped_at FROM capture_stops WHERE account=? AND room=?", (account, room)).fetchone()
        if stop is not None and (watch is None or watch["verified_at"] <= stop["stopped_at"]):
            return None
        if not self.require_server_grant:
            return 0
        if watch is None or not watch["not_before"] <= int(time()) < watch["not_after"]:
            return None
        grant = db.execute("""SELECT not_after FROM capture_grants
            WHERE account=? AND room=? AND revision=? AND monitoring_epoch=? AND not_before<=? AND not_after>=?""",
            (account, room, watch["scope"], watch.get("monitoring_epoch", ""),
             watch["not_before"], watch["not_after"])).fetchone()
        return grant["not_after"] if grant else None

    def capture_allowed(self, account, room, watch):
        with self.connect() as db:
            db.execute("BEGIN")
            return self._capture_deadline(db, account, room, watch) is not None

    def retain_watches(self, account, watches):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT room,scope FROM cursors WHERE account=?", (account,)).fetchall()
            db.executemany("DELETE FROM cursors WHERE account=? AND room=?", (
                (account, row["room"]) for row in existing if watches.get(row["room"]) != row["scope"]
            ))

    def cursor(self, account, room, scope):
        with self.connect() as db:
            row = db.execute("""SELECT seq,started_at,lease_until,shard,local_id FROM cursors
                                WHERE account=? AND room=? AND scope=?""", (account, room, scope)).fetchone()
            return tuple(row) if row else None

    def save_poll(self, account, room, scope, cursor, messages, *, lease_until=0, after=(None, None), watch=None,
                  images=()):
        """Commit the batch and its position together, including during offline collection."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            deadline = self._capture_deadline(db, account, room, watch)
            if deadline is None:
                return False
            changed = False
            for packet, source_position in messages:
                original = packet.get("image_bytes")
                if "image_bytes" in packet:
                    packet = {key: value for key, value in packet.items() if key != "image_bytes"}
                identifier = packet["source_message_id"]
                state, reason = ("pending", "") if identifier else ("rejected", "missing_id")
                if not identifier:
                    identifier = "local-" + hashlib.sha256(json.dumps(source_position).encode()).hexdigest()
                changed |= self._insert_message(db, account, room, identifier, packet, state, reason, original)
            for packet, local_id, shard in images:
                identity = packet["source_message_id"]
                collected = packet["collected_at"]
                inserted = db.execute("""INSERT INTO image_wait
                    (account,room,identity,scope,packet,local_id,shard,deadline,retry_at)
                    SELECT ?,?,?,?,?,?,?,?,?
                    WHERE NOT EXISTS (SELECT 1 FROM messages WHERE account=? AND room=? AND identity=?)
                    ON CONFLICT(account,room,identity) DO NOTHING""",
                    (account, room, identity, scope, json.dumps(packet, ensure_ascii=False), local_id, shard,
                     collected + IMAGE_WAIT_SECONDS, collected, account, room, identity))
                changed |= bool(inserted.rowcount)
            if changed:
                self._bump(db, account)
            db.execute("""INSERT INTO cursors(account,room,scope,seq,started_at,lease_until,shard,local_id)
                VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(account,room) DO UPDATE SET scope=excluded.scope,seq=excluded.seq,
                    started_at=excluded.started_at,lease_until=excluded.lease_until,
                    shard=excluded.shard,local_id=excluded.local_id""", (account, room, scope, *cursor, deadline or lease_until, *after))

        return True

    def due_images(self, account, room, scope, now, watch):
        with self.connect() as db:
            if self._capture_deadline(db, account, room, watch) is None:
                return []
            return db.execute("""SELECT * FROM image_wait WHERE account=? AND room=? AND scope=? AND retry_at<=?
                                ORDER BY retry_at,deadline,identity LIMIT 2""", (account, room, scope, now)).fetchall()

    def update_image(self, entry, watch, *, transcript=None, original=None, unavailable=False, start_native=False):
        account, room, identity, scope = (entry[key] for key in ("account", "room", "identity", "scope"))
        keys = account, room, identity, scope
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if self._capture_deadline(db, account, room, watch) is None:
                return False
            if start_native:
                return bool(db.execute("""UPDATE image_wait SET native_started=1
                    WHERE account=? AND room=? AND identity=? AND scope=? AND native_started=0""", keys).rowcount)
            if transcript is None and original is None and not unavailable:
                db.execute("""UPDATE image_wait SET retry_at=MIN(deadline,?)
                    WHERE account=? AND room=? AND identity=? AND scope=?""", (int(time()) + 2, *keys))
                return True
            if not db.execute("DELETE FROM image_wait WHERE account=? AND room=? AND identity=? AND scope=?", keys).rowcount:
                return False
            packet = json.loads(entry["packet"])
            packet["text"] = transcript or ""
            state, reason = "pending", ""
            if unavailable:
                packet["image_result"] = "unavailable"
                if packet.get("original_image"):
                    state, reason = "rejected", "image_unavailable"
            self._insert_message(db, account, room, identity, packet, state, reason, original)
            self._bump(db, account)
            return True

    @staticmethod
    def _insert_message(db, account, room, identity, packet, state, reason, original):
        if original is not None:
            if (packet.get("kind") != "image" or packet["text"] or state != "pending"
                    or not isinstance(original, bytes) or not 0 < len(original) <= MAX_ORIGINAL_IMAGE_BYTES
                    or not original.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"))):
                raise ValueError("invalid original image payload")
            packet = packet | {"original_image": True}
        inserted = db.execute("""INSERT INTO messages(account,room,identity,packet,state,reason)
            VALUES (?,?,?,?,?,?) ON CONFLICT(account,room,identity) DO NOTHING""",
            (account, room, identity, json.dumps(packet, ensure_ascii=False), state, reason))
        if inserted.rowcount and original is not None:
            db.execute("INSERT INTO message_images VALUES (?,?)", (inserted.lastrowid, original))
        return bool(inserted.rowcount)

    def claim(self, now, limit=24):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            first = db.execute("""SELECT messages.id,messages.account,isolated,
                EXISTS(SELECT 1 FROM message_images WHERE message_id=messages.id) AS original FROM messages
                LEFT JOIN upload_cooldowns ON upload_cooldowns.account=messages.account
                WHERE state='pending' AND next_attempt<=? AND COALESCE(retry_at,0)<=?
                ORDER BY next_attempt,id LIMIT 1""", (now, now)).fetchone()
            if first is None:
                return None, []
            if first["original"]:
                rows = db.execute("""SELECT m.id,m.packet,m.attempts,i.original FROM messages m
                    JOIN message_images i ON m.id=i.message_id WHERE m.id=?""", (first["id"],)).fetchall()
            else:
                rows = db.execute("""SELECT id,packet,attempts,NULL AS original FROM messages
                    WHERE state='pending' AND next_attempt<=? AND account=? AND isolated=?
                    AND NOT EXISTS (SELECT 1 FROM message_images WHERE message_id=messages.id)
                    ORDER BY next_attempt,id LIMIT ?""",
                    (now, first["account"], first["isolated"], 1 if first["isolated"] else limit)).fetchall()
            claim = uuid4().hex
            db.executemany("UPDATE messages SET claim=?,next_attempt=?,attempts=attempts+1 WHERE id=?",
                           ((claim, now + 25, row["id"]) for row in rows))
            packets = []
            for row in rows:
                packet = json.loads(row["packet"])
                packet.pop("original_image", None)
                if row["original"] is not None:
                    packet["image"] = base64.b64encode(row["original"]).decode("ascii")
                packets.append((row["id"], packet, row["attempts"] + 1))
            return claim, packets

    def finish(self, claim, rows, outcomes, now, *, isolate=False, retry_at=0):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = set()
            retry_account = None
            for identifier, packet, attempt in rows:
                state, receipt, reason = outcomes.get((packet["group_id"], packet["source_message_id"]), ("pending", "", ""))
                updated = db.execute("""UPDATE messages SET state=?,receipt=?,reason=?,claim=NULL,next_attempt=?,isolated=MAX(isolated,?)
                                       WHERE id=? AND state='pending' AND claim=?""",
                                     (state, receipt, reason, now + min(60, 2 ** min(attempt, 6)), isolate, identifier, claim))
                if updated.rowcount:
                    account = packet["wechat_account_id"]
                    if state == "accepted" and receipt:
                        db.execute("DELETE FROM message_images WHERE message_id=?", (identifier,))
                    if state != "pending":
                        changed.add(account)
                    elif retry_at > now:
                        retry_account = account
            if retry_account is not None:
                db.execute("""INSERT INTO upload_cooldowns (account,retry_at) VALUES (?,?)
                    ON CONFLICT(account) DO UPDATE SET retry_at=MAX(retry_at,excluded.retry_at)""",
                           (retry_account, retry_at))
            for account in changed:
                self._bump(db, account)

    def snapshot(self, account):
        with self.connect() as db:
            db.execute("BEGIN")
            version = db.execute("SELECT value FROM versions WHERE account=?", (account,)).fetchone()
            cooldown = db.execute("SELECT retry_at FROM upload_cooldowns WHERE account=?", (account,)).fetchone()
            counts = dict(db.execute("SELECT state,COUNT(*) FROM messages WHERE account=? GROUP BY state", (account,)))
            rows = db.execute("""SELECT packet,state,receipt,reason FROM messages WHERE account=?
                               ORDER BY id DESC LIMIT 120""", (account,))
            messages = [self._visible_message(row) for row in rows]
            waiting = db.execute("""SELECT packet FROM image_wait WHERE account=? ORDER BY deadline DESC LIMIT 120""",
                                 (account,))
            messages.extend(json.loads(row["packet"]) | {"state": "waiting_image", "text": "【群图片】等待取图"}
                            for row in waiting)
            replies = db.execute("""SELECT room,parts FROM reply_jobs WHERE account=?
                                    ORDER BY updated_at DESC LIMIT 120""", (account,))
            for reply in replies:
                for part in json.loads(reply["parts"]):
                    if part["status"] not in ("sent", "unknown", "failed"):
                        continue
                    messages.append({"wechat_account_id": account, "group_id": reply["room"],
                                     "direction": "outgoing", "state": part["status"],
                                     "message_time": part["at"], "reason": part.get("error_code", ""),
                                     "text": part["payload"].get("text", "图片回复（PNG）")[:8192]})
            messages.sort(key=lambda row: row["message_time"], reverse=True)
            return {"wechat_account_id": account, "version": str(version[0] if version else 0),
                    "pending": counts.get("pending", 0), "rejected": counts.get("rejected", 0),
                    "retry_at": cooldown[0] if cooldown else 0,
                    "messages": messages[:120]}

    def audit(self, page):
        """List upload metadata only, across all accounts in this credential's queue."""
        with self.connect() as db:
            db.execute("BEGIN")
            counts = dict(db.execute("SELECT state,COUNT(*) FROM messages GROUP BY state"))
            counts["waiting_image"], = db.execute("SELECT COUNT(*) FROM image_wait").fetchone()
            subject = db.execute("SELECT account FROM messages UNION SELECT account FROM image_wait ORDER BY account LIMIT 1").fetchone()
            total = sum(counts.values())
            page = min(page, max(0, (total - 1) // AUDIT_PAGE_SIZE))
            rows = db.execute("""SELECT room,identity,state,receipt,reason,message_time FROM (
                SELECT account,room,identity,state,receipt,reason,json_extract(packet,'$.message_time') AS message_time,
                       CASE state WHEN 'pending' THEN 1 WHEN 'rejected' THEN 2 ELSE 3 END AS priority FROM messages
                UNION ALL
                SELECT account,room,identity,'waiting_image','','',json_extract(packet,'$.message_time'),0 FROM image_wait
            ) ORDER BY priority,message_time DESC,account,room,identity LIMIT ? OFFSET ?""",
                              (AUDIT_PAGE_SIZE, page * AUDIT_PAGE_SIZE))
            return {"counts": counts, "entries": [dict(row) for row in rows], "page": page,
                    "pages": max(1, (total + AUDIT_PAGE_SIZE - 1) // AUDIT_PAGE_SIZE)}, subject[0] if subject else None

    def sent_reply(self, account, room, native_id):
        with self.connect() as db:
            return db.execute("""SELECT 1 FROM reply_jobs, json_each(reply_jobs.parts)
                WHERE account=? AND room=? AND json_extract(value,'$.wechat_sent_message_id')=? LIMIT 1""",
                (account, room, native_id)).fetchone() is not None

    @staticmethod
    def _visible_message(row):
        packet = json.loads(row["packet"])
        text = packet["text"]
        if packet.get("kind") == "image":
            if packet.get("image_result") == "unavailable":
                detail = "取图超时"
            elif packet.get("original_image"):
                detail = {"accepted": "原图已上传", "rejected": "原图上传待处理"}.get(row["state"], "原图待上传")
            else:
                detail = "未识别到文字"
            text = "【群图片】" + (text or detail)
        return packet | {"state": row["state"], "receipt": row["receipt"], "reason": row["reason"],
                         "text": text[:8192]}

    @staticmethod
    def _bump(db, account):
        db.execute("""INSERT INTO versions(account,value) VALUES(?,1)
                   ON CONFLICT(account) DO UPDATE SET value=value+1""", (account,))
