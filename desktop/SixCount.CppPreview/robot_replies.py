"""Claim, send and reconcile robot replies in the device's durable queue."""

import json
import re
from time import time
from uuid import uuid4


def read_reply(job, account, room, now):
    def identifier(value):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,159}", value):
            raise ValueError("invalid reply identifier")
        return value

    if job["wechat_account_id"] != account or job["group_id"] != room:
        raise ValueError("reply target mismatch")
    expires = job["lease_expires_at"]
    if type(expires) is not int or expires <= now:
        raise ValueError("invalid reply lease")
    if not isinstance(job["parts"], list) or not job["parts"]:
        raise ValueError("missing reply parts")
    parts, seen = [], set()
    for part in job["parts"]:
        part_id = identifier(part["part_id"])
        if part_id in seen:
            raise ValueError("duplicate reply part")
        seen.add(part_id)
        kind = part["type"]
        item = {"part_id": part_id, "type": kind}
        if kind == "text" and isinstance(part.get("text"), str) and part["text"].strip():
            item["text"] = part["text"]
        elif kind == "image" and part.get("content_type") == "image/png":
            item["asset_id"] = identifier(part["asset_id"])
        else:
            raise ValueError("invalid reply content")
        parts.append(item)
    source = job["source_message_id"]
    if not isinstance(source, str) or not re.fullmatch(r"-?[1-9]\d{0,19}", source, flags=re.ASCII):
        raise ValueError("invalid source message identifier")
    return identifier(job["reply_id"]), identifier(job["claim_id"]), source, expires, parts


class ReplyDispatcher:
    def __init__(self, server, store):
        self.server = server
        self.store = store
        self.next_claim = {}
        self.last_room = None

    def tick(self, account, watches, send):
        now = int(time())
        with self.store.connect() as db:
            job = db.execute("SELECT * FROM reply_jobs WHERE account=? AND reported=0 ORDER BY updated_at,id LIMIT 1",
                             (account,)).fetchone()
        if job is not None:
            if job["next_attempt"] <= now:
                self._process(job, watches.get(job["room"], 0), send, now)
            return
        eligible = [room for room, expires in watches.items()
                    if expires > now and self.next_claim.get((account, room), 0) <= now]
        if eligible:
            room = eligible[0]
            if self.last_room in eligible:
                room = eligible[(eligible.index(self.last_room) + 1) % len(eligible)]
            self.last_room = room
            self.next_claim[account, room] = now + 2
            self._claim(account, room)

    def _claim(self, account, room):
        with self.store.connect() as db:
            db.execute("INSERT OR IGNORE INTO reply_claims VALUES(?,?,?)", (account, room, uuid4().hex))
            request_id, = db.execute("SELECT request_id FROM reply_claims WHERE account=? AND room=?",
                                     (account, room)).fetchone()
        response = self.server.claim_reply(account, room, request_id)
        if response["status"] == "offline":
            return
        with self.store.connect() as db:
            if response["status"] == "ok" and response["reply"] is not None:
                try:
                    self._remember(db, response["reply"], account, room, int(time()))
                except (KeyError, TypeError, ValueError):
                    # An invalid or expired answer must not trap this room on the same claim request.
                    pass
            db.execute("DELETE FROM reply_claims WHERE account=? AND room=?", (account, room))

    def _remember(self, db, job, account, room, now):
        reply_id, claim_id, source, expires, claimed_parts = read_reply(job, account, room, now)
        row = db.execute("SELECT * FROM reply_jobs WHERE id=? OR (room=? AND source=?)",
                         (reply_id, room, source)).fetchone()
        if row is None:
            origin = db.execute("SELECT packet,state FROM messages WHERE account=? AND room=? AND identity=?",
                                (account, room, source)).fetchone()
            if origin is None or origin["state"] == "rejected":
                raise ValueError("reply has no locally captured source")
            inbound = json.loads(origin["packet"])
            if inbound["direction"] != "incoming" or not inbound.get("sender_wechat_id"):
                raise ValueError("reply source has no verified sender")
            parts = [{"payload": part, "status": "pending", "claimed": True} for part in claimed_parts]
            db.execute("""INSERT INTO reply_jobs(id,account,room,source,claim,expires_at,parts,updated_at)
                          VALUES(?,?,?,?,?,?,?,?)""", (reply_id, account, room, source, claim_id, expires,
                                                       json.dumps(parts, ensure_ascii=False), now))
            return
        if (row["id"], row["account"], row["room"], row["source"]) != (reply_id, account, room, source):
            raise ValueError("reply identity changed")

        parts = json.loads(row["parts"])
        requested = {part["part_id"]: part for part in claimed_parts}
        ordered = [part for part in parts if part["payload"]["part_id"] in requested]
        if [item["payload"] for item in ordered] != claimed_parts:
            raise ValueError("reply parts changed")
        if row["claim"] != claim_id:
            for part in parts:
                part["claimed"] = part["payload"]["part_id"] in requested
                if part["claimed"] and part["status"] == "retry":
                    part["status"] = "pending"
                    part.pop("error_code", None)
        elif [item["payload"] for item in parts if item["claimed"]] != claimed_parts:
            raise ValueError("same claim returned different parts")
        db.execute("""UPDATE reply_jobs SET claim=?,expires_at=?,parts=?,reported=0,next_attempt=0,updated_at=?
                      WHERE id=?""", (claim_id, expires, json.dumps(parts, ensure_ascii=False), now, reply_id))

    def _process(self, job, watch_deadline, send, now):
        parts = json.loads(job["parts"])
        pending = [part for part in parts if part["claimed"] and part["status"] == "pending"]
        interrupted = [part for part in parts if part["status"] == "sending"]
        if interrupted:
            for part in interrupted:
                part.update(status="unknown", at=now, error_code="interrupted_send")
            self._defer(pending, now, "prior_part_unconfirmed")
            self._save(job, parts, now)
            return
        if not pending:
            self._report(job, parts, now)
            return
        deadline = min(watch_deadline, job["expires_at"])
        if now >= deadline or any(part["status"] == "unknown" for part in parts):
            self._defer(pending, now, "scope_or_prior_part_unavailable")
            self._save(job, parts, now)
            return

        part = pending[0]
        payload = part["payload"]
        image = None
        if payload["type"] == "image":
            asset = self.server.reply_asset(job["id"], payload["asset_id"])
            if asset["status"] != "ok":
                part.update(status="retry" if asset["status"] == "offline" else "failed",
                            at=int(time()), error_code="asset_unavailable")
                self._defer(pending[1:], int(time()), "prior_part_unavailable")
                self._save(job, parts, int(time()))
                return
            image = asset["content"]
        if int(time()) >= deadline:
            self._defer(pending, int(time()), "lease_expired")
            self._save(job, parts, int(time()))
            return

        # A crash after native submission cannot cause this part to be sent again.
        part.update(status="sending", at=int(time()))
        self._save(job, parts, int(time()))
        try:
            result = send(job["room"], payload, image, deadline)
        except Exception:
            result = {"status": "unknown", "error_code": "send_outcome_unknown"}
        part.update(result, at=int(time()))
        if part["status"] != "sent":
            self._defer(pending[1:], int(time()), "prior_part_unavailable")
        self._save(job, parts, int(time()))

    @staticmethod
    def _defer(parts, now, reason):
        for part in parts:
            part.update(status="retry", at=now, error_code=reason)

    def _save(self, job, parts, now):
        with self.store.connect() as db:
            db.execute("UPDATE reply_jobs SET parts=?,updated_at=? WHERE id=?",
                       (json.dumps(parts, ensure_ascii=False), now, job["id"]))
            self.store._bump(db, job["account"])

    def _report(self, job, parts, now):
        results = []
        for part in parts:
            if not part["claimed"]:
                continue
            result = {"part_id": part["payload"]["part_id"], "status": part["status"]}
            for key in ("wechat_sent_message_id", "error_code"):
                if key in part:
                    result[key] = part[key]
            if part["status"] == "sent":
                result["sent_at"] = part["at"]
            results.append(result)
        ack = self.server.report_reply({"reply_id": job["id"], "claim_id": job["claim"],
                                       "wechat_account_id": job["account"], "group_id": job["room"], "results": results})
        with self.store.connect() as db:
            db.execute("UPDATE reply_jobs SET reported=?,next_attempt=? WHERE id=?",
                       (ack["status"] == "ok", now + 3, job["id"]))
