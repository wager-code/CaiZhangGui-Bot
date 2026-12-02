"""Loopback HTTPS fixture for the Windows robot reply preview."""

import base64
import json
import secrets
import ssl
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from time import time
from uuid import uuid4


PROJECT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "src"))

from sixcount_ledger import Ledger
from sixcount_commands import LOOKUP_COMMAND
from tools.worker_server import WorkerServer


TOKEN = "synthetic-robot-reply-demo"
ACCOUNT = "fixture-a"
OTHER = "fixture-b"
OPERATOR = "fixture-member"
ROOMS = ("group-a@chatroom", "group-b@chatroom")
COMMANDS = {"报表", "图片报表", "总结", "图片总结", "查单"}


class Fixture:
    def __init__(self, root):
        self.root = root
        self.ledger = Ledger(root / "demo-ledger.sqlite3")
        self.rooms = {room: self.ledger.save_chat(f"合成群 {index}", "group", "Macau", True, room, True, OPERATOR)
                      for index, room in enumerate(ROOMS, 1)}
        period = self.ledger.create_period("Macau", "2026327")
        for room, chat in self.rooms.items():
            self.ledger.ingest(chat, "seed-order", "合成客户", "45各31", expected_wechat_id=room, sender_key=OPERATOR)
        self.ledger.store_draw(period, [1, 2, 3, 4, 5, 6, 45], "2026-11-28", "合成验收")
        self.worker = WorkerServer(("127.0.0.1", 0), self.ledger, None, token=secrets.token_urlsafe(32),
                                   account_id=ACCOUNT, chat_ids=list(self.rooms.values()))
        self.started = int(time()) - 120
        self.captures = {}
        self.jobs = {}
        self.claims = {}
        self.acks = {}
        self.failed_asset = False
        self.lost_ack = False

    def trace(self, kind, **fields):
        with (self.root / "service.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"kind": kind, **fields}, ensure_ascii=False) + "\n")

    def grants(self, account):
        rooms = ROOMS if account == ACCOUNT else ROOMS[:1]
        return {"wechat_account_id": account, "lease_expires_at": int(time()) + 45,
                "groups": [{"group_id": room, "revision": "demo-1", "monitoring_epoch": "watch-1", "enabled": True,
                            "revoked": False, "begins_at": self.started, "expires_at": self.started + 86400}
                           for room in rooms]}

    def upload(self, account, packets):
        results = []
        for packet in packets:
            room, source = packet["group_id"], packet["source_message_id"]
            assert packet["wechat_account_id"] == account and room in ROOMS
            key = account, room, source
            duplicate = key in self.captures
            self.trace("upload", account=account, room=room, source=source, sender=packet.get("sender_wechat_id"),
                       command=packet["text"], duplicate=duplicate)
            if not duplicate:
                self.captures[key] = packet
                if (account == ACCOUNT and packet["direction"] == "incoming" and
                        packet.get("sender_wechat_id") == OPERATOR and
                        (packet["text"] in COMMANDS or LOOKUP_COMMAND.fullmatch(packet["text"]))):
                    reply_id = f"reply-{source}"
                    self.jobs[reply_id] = {"id": reply_id, "source": source, "room": room,
                        "command": packet["text"], "packet": packet, "parts": None, "assets": {}, "claim": None}
            results.append({"group_id": room, "source_message_id": source,
                            "status": "duplicate" if duplicate else "accepted", "receipt": f"received-{source}"})
        return {"wechat_account_id": account, "results": results}

    def make_parts(self, job):
        packet, room = job["packet"], job["room"]
        self.worker.submit({"chat_id": self.rooms[room], "wechat_id": room, "kind": "text",
                            "sender": "合成查询人", "sender_key": packet["sender_wechat_id"],
                            "content": packet["text"], "create_time": packet["message_time"],
                            "sort_seq": int(job["source"]), "local_id": int(job["source"]), "shard": "fixture"})
        request = {"id": uuid4().hex, "chat_id": self.rooms[room], "wechat_id": room}
        reply = self.worker.claim_reply(request)
        assert reply and reply["parts"]
        self.worker.report_reply({"id": request["id"], "result": "sent"})

        parts = []
        for index, part in enumerate(reply["parts"], 1):
            if "png" in part:
                asset = f"page-{index}"
                job["assets"][asset] = base64.b64decode(part["png"], validate=True)
                parts.append({"part_id": f"p{index}", "type": "image", "asset_id": asset, "content_type": "image/png"})
            else:
                parts.append({"part_id": f"p{index}", "type": "text", "text": part["text"]})
        if job["command"] == "图片报表":
            parts.insert(0, {"part_id": "caption", "type": "text", "text": "图片报表 · 合成验收"})
        job["parts"] = parts

    def claim(self, account, room, request_id):
        key = account, room, request_id
        if key in self.claims:
            return self.claims[key]
        found = None
        if account == ACCOUNT:
            job = next((job for job in self.jobs.values() if job["room"] == room and job["claim"] is None
                        and job.get("remaining") != []), None)
            if job:
                if job["parts"] is None:
                    self.make_parts(job)
                job["claim"] = uuid4().hex
                parts = job.get("remaining", job["parts"])
                found = {"reply_id": job["id"], "claim_id": job["claim"], "lease_expires_at": int(time()) + 90,
                         "source_message_id": job["source"], "wechat_account_id": account, "group_id": room, "parts": parts}
                self.trace("claim", command=job["command"], room=room, parts=[part["part_id"] for part in parts])
        self.claims[key] = {"reply": found}
        return self.claims[key]

    def result(self, body):
        job = self.jobs[body["reply_id"]]
        key = body["reply_id"], body["claim_id"]
        assert body["wechat_account_id"] == ACCOUNT and body["group_id"] == job["room"]
        repeated = key in self.acks
        if repeated:
            assert body == self.acks[key]
        else:
            assert body["claim_id"] == job["claim"]
            parts = {part["part_id"]: part for part in job["parts"]}
            job["remaining"] = [parts[part["part_id"]] for part in body["results"] if part["status"] == "retry"]
            job["claim"] = None
            self.acks[key] = body
        lost = job["command"] == "报表" and not self.lost_ack
        self.lost_ack |= lost
        self.trace("result", command=job["command"], room=job["room"], repeated=repeated, lost=lost, results=body["results"])
        return 503 if lost else 200


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    @property
    def fixture(self):
        return self.server.fixture

    def reply(self, status, value, mime="application/json"):
        payload = json.dumps(value, ensure_ascii=False).encode() if mime == "application/json" else value
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.reply(403, {})
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        account = request["wechat_account_id"]
        if account not in (ACCOUNT, OTHER):
            return self.reply(403, {})
        action = self.path.removeprefix("/v1/robot/")
        if action == "authorizations/query":
            return self.reply(200, self.fixture.grants(account))
        if action == "messages/submit":
            return self.reply(200, self.fixture.upload(account, request["messages"]))
        if action == "replies/claim":
            return self.reply(200, self.fixture.claim(account, request["group_id"], request["claim_request_id"]))
        if action == "replies/result":
            return self.reply(self.fixture.result(request), {})
        return self.reply(404, {})

    def do_GET(self):
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.reply(403, {})
        parts = self.path.split("/")
        if len(parts) != 7 or parts[1:4] != ["v1", "robot", "replies"] or parts[5] != "assets":
            return self.reply(404, {})
        job = self.fixture.jobs[parts[4]]
        assert job["claim"] is not None
        if not self.fixture.failed_asset:
            self.fixture.failed_asset = True
            self.fixture.trace("asset_retry", command=job["command"], room=job["room"])
            return self.reply(503, {})
        return self.reply(200, job["assets"][parts[6]], "image/png")


def main(root):
    fixture = Fixture(root)
    with fixture.worker, HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.fixture = fixture
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(root / "test-cert.pem", root / "test-key.pem")
        server.socket = context.wrap_socket(server.socket, server_side=True)
        (root / "port.txt").write_text(str(server.server_port), encoding="utf-8")
        server.serve_forever()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
