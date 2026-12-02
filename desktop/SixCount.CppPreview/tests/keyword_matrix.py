"""Run robot keyword or recognition acceptance against a local TLS fixture."""

import argparse
import base64
from collections import Counter
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
from shutil import copyfile
import ssl
import sys
from threading import Thread
from time import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import reply_demo_server as demo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from robot_outbox import RobotOutbox
import robot_replies
from robot_server import RobotServer
from sixcount_commands import ALIAS_TARGETS, LOOKUP_COMMANDS, LOOKUP_IMAGE, QUERY_COMMANDS
from sixcount_report import report_pages


MAIN, ISOLATED = demo.ROOMS
EDITOR = "fixture-editor"
ORDERS = (
    ("45各10", 10, [("std", [45], "10")]),
    ("07 18各8", 16, [("std", [7], "8"), ("std", [18], "8")]),
    ("单平码 03各6", 6, [("pnum", [3], "6")]),
    ("二中二 01 02各7", 7, [("i2", [1, 2], "7")]),
    ("平特 鼠各5", 5, [("pt_std", ["鼠"], "5")]),
)
# Twenty cycles, each 44 in stake and 10×46 + 6×7 + 7×60 in payouts.
# For each of four customers, 220 in stake produces an 8.8 rebate rounded to 9.
EXPECTED = {"bet": "880", "rebate": "36", "payout": "18440", "net": "-17596"}


class MatrixFixture(demo.Fixture):
    def __init__(self, root, *, simulated_order_retry=None, image_orders=False):
        self.root = root
        self.ledger = demo.Ledger(root / "matrix.sqlite3", simulated_order_retry=simulated_order_retry)
        self.period = self.ledger.create_period("Macau", "2026327")
        self.rooms = {
            room: self.ledger.save_chat(f"合成群 {index}", "group", "Macau", True, room, True, demo.OPERATOR,
                                        rate_editor_id=EDITOR)
            for index, room in enumerate(demo.ROOMS, 1)
        }
        self.worker = demo.WorkerServer(("127.0.0.1", 0), self.ledger, None, token=secrets.token_urlsafe(32),
                                        account_id=demo.ACCOUNT, chat_ids=list(self.rooms.values()))
        self.started = int(time()) - 120
        self.captures, self.jobs, self.claims, self.acks = {}, {}, {}, {}
        self.failed_asset = self.lost_ack = False
        self.image_orders = image_orders

    def upload(self, account, packets):
        results = []
        for packet in packets:
            room, source = packet["group_id"], packet["source_message_id"]
            result = {"group_id": room, "source_message_id": source}
            if account != demo.ACCOUNT or packet["wechat_account_id"] != account or room not in self.rooms:
                results.append(result | {"status": "rejected", "reason": "permission"})
                continue
            if packet.get("kind", "text") not in (("text", "image") if self.image_orders else ("text",)):
                results.append(result | {"status": "rejected", "reason": "message_kind"})
                continue
            key = room, source
            duplicate = key in self.captures
            if not duplicate:
                self.receive(room, source, packet)
                self.captures[key] = packet
            results.append(result | {"status": "duplicate" if duplicate else "accepted", "receipt": f"matrix-{source}"})
        return {"wechat_account_id": account, "results": results}

    def receive(self, room, source, packet):
        chat = self.rooms[room]
        if packet["direction"] != "incoming":
            return
        source_id = int(source)
        event_id = f"wechat:{source_id}:{source_id}:matrix"
        reply_id = f"matrix-{source}"
        job = {"id": reply_id, "source": source, "room": room, "command": packet["text"],
               "parts": None, "assets": {}, "claim": None}
        if packet.get("kind") == "image":
            self.ledger.ingest(chat, event_id, packet["sender_wechat_id"], packet["text"],
                               expected_wechat_id=room, sender_key=packet["sender_wechat_id"],
                               source_time=packet["message_time"], reply_account=demo.ACCOUNT, image_order=True,
                               image_unavailable=packet.get("image_result") == "unavailable")
            with self.ledger.connect() as db:
                queued = db.execute("SELECT 1 FROM wechat_reply WHERE chat_id=? AND source_id=? AND state='queued'",
                                    (chat, event_id)).fetchone()
            if queued:
                self.jobs[reply_id] = job
            return
        assert self.worker.submit({
            "chat_id": chat, "wechat_id": room, "kind": "text", "sender": packet["sender_wechat_id"],
            "sender_key": packet["sender_wechat_id"], "content": packet["text"],
            "create_time": packet["message_time"], "sort_seq": source_id, "local_id": source_id, "shard": "matrix",
        })
        if self.prepare_worker_reply(job):
            self.worker.report_reply({"id": job.pop("worker_claim"), "result": "sent"})
            self.jobs[reply_id] = job

    def prepare_worker_reply(self, job):
        room, source = job["room"], job["source"]
        request = {"id": uuid4().hex, "chat_id": self.rooms[room], "wechat_id": room}
        delivery = self.worker.claim_reply(request)
        if delivery is None:
            return False
        assert delivery["source_id"] == f"wechat:{source}:{source}:matrix"
        parts = []
        for index, item in enumerate(delivery["parts"], 1):
            part_id = f"p{index}"
            if "png" in item:
                job["assets"][part_id] = base64.b64decode(item["png"], validate=True)
                parts.append({"part_id": part_id, "type": "image", "asset_id": part_id, "content_type": "image/png"})
            else:
                parts.append({"part_id": part_id, "type": "text", "text": item["text"]})
        job["parts"] = parts
        job["worker_claim"] = request["id"]
        return True

    def make_parts(self, job):
        assert self.prepare_worker_reply(job)

    def result(self, body):
        job = self.jobs[body["reply_id"]]
        repeated = (body["reply_id"], body["claim_id"]) in self.acks
        status = super().result(body)
        if "worker_claim" in job and not repeated:
            receipt, = body["results"]
            state = {"sent": "sent", "retry": "queued"}.get(receipt["status"], "unknown")
            self.worker.report_reply({"id": job.pop("worker_claim"), "result": state})
            if state == "queued":
                job["parts"] = None
        return status


class Run:
    def __init__(self, root, fixture, client):
        self.root, self.fixture, self.client = root, fixture, client
        self.outbox = RobotOutbox(root / "device.sqlite3", require_server_grant=fixture.image_orders)
        self.dispatcher = robot_replies.ReplyDispatcher(client, self.outbox)
        self.sends = {}
        self.source = 0
        self.clock = int(time())
        self.outcomes = []

    def capture(self, body, *, room=MAIN, sender=demo.OPERATOR, direction="incoming"):
        self.source += 1
        stamp = int(time())
        packet = {"wechat_account_id": demo.ACCOUNT, "group_id": room, "source_message_id": str(self.source),
                  "sender_wechat_id": sender, "direction": direction, "message_time": stamp,
                  "collected_at": stamp, "text": body}
        self.outbox.save_poll(demo.ACCOUNT, room, "matrix", (self.source, stamp), [(packet, ("matrix", self.source))])
        return packet

    def flush(self):
        while self.outbox.snapshot(demo.ACCOUNT)["pending"]:
            result = self.client.drain(self.outbox, demo.ACCOUNT)
            assert result["status"] == "ok", result["status"]
        assert not self.outbox.snapshot(demo.ACCOUNT)["rejected"]

    def send(self, room, part, image, deadline):
        if part["type"] == "text" and not 1 <= len(part["text"].encode("utf-8")) <= 1023:
            return {"status": "failed", "error_code": "invalid_wechat_text"}
        native = str(40000 + len(self.sends) + 1)
        self.sends[native] = (room, part, image)
        return {"status": "sent", "wechat_sent_message_id": native}

    def drain_replies(self):
        for _ in range(2400):
            self.clock += 1
            outstanding = [job for job in self.fixture.jobs.values() if job.get("remaining") != []]
            if not outstanding:
                with self.outbox.connect() as db:
                    if not db.execute("SELECT 1 FROM reply_jobs WHERE reported=0 LIMIT 1").fetchone():
                        return
            # Keep the fixture's synthetic grants and the device clock in step.
            self.dispatcher.tick(demo.ACCOUNT, {room: self.clock + 45 for room in demo.ROOMS}, self.send)
        raise AssertionError("device reply queue did not drain")

    def delivery(self, packet):
        reply_id = "matrix-" + packet["source_message_id"]
        job = self.fixture.jobs[reply_id]
        final = {part["part_id"]: part for (reply, _), info in self.fixture.acks.items() if reply == reply_id
                 for part in info["results"]}
        result = []
        for part in job["parts"]:
            receipt = final[part["part_id"]]
            assert receipt["status"] == "sent", (packet["text"], receipt)
            sent = self.sends[receipt["wechat_sent_message_id"]]
            assert sent[0] == packet["group_id"]
            result.append(sent[1:])
        return result

    def command(self, keyword, expected=None, *, sender=demo.OPERATOR, room=MAIN, image_name=None, denied=False):
        packet = self.capture(keyword, room=room, sender=sender)
        self.flush()
        case = {"keyword": "费率模板回贴" if "\n" in keyword else keyword, "room": "测试群" if room == MAIN else "测试群2"}
        if denied:
            assert "matrix-" + packet["source_message_id"] not in self.fixture.jobs
            self.outcomes.append(case | {"state": "blocked"})
            return ""
        self.drain_replies()
        result = self.delivery(packet)
        body = "\n".join(part["text"] for part, _ in result if part["type"] == "text")
        images = [image for _, image in result if image is not None]
        if expected:
            for phrase in expected:
                assert phrase in body, (keyword, phrase, body[:250])
        if image_name:
            assert len(images) == 1, (keyword, len(images))
        for index, png in enumerate(images, 1):
            with Image.open(BytesIO(png)) as image:
                image.load()
                assert image.format == "PNG"
            if image_name:
                (self.root / f"{image_name}-{index}.png").write_bytes(png)
        self.outcomes.append(case | {"state": "confirmed", "parts": len(result), "images": len(images)})
        return body

    def test(self):
        grant = self.client.request({"op": "query", "wechat_account_id": demo.ACCOUNT})
        assert grant["status"] == "ok" and len(grant["snapshot"]["groups"]) == 2
        cases = []
        for index in range(100):
            raw, stake, items = ORDERS[index % len(ORDERS)]
            packet = self.capture(raw, sender=f"synthetic-customer-{index // 25 + 1}")
            cases.append((packet, stake, items))
        self.flush()
        # Replay the same original source directly over HTTPS, through the server deduper.
        replay = self.client.submit([cases[0][0]])
        assert replay["outcomes"][(MAIN, "1")] == ("accepted", "matrix-1", "")
        assert len(self.fixture.captures) == 100
        self.drain_replies()
        for number, (packet, stake, _) in enumerate(cases, 1):
            assert self.delivery(packet) == [({"part_id": "p1", "type": "text", "text": f"#{number}收单 + {stake}"}, None)]
        assert len(self.sends) == 100
        board = self.fixture.ledger.overview(self.fixture.period, self.fixture.rooms[MAIN])
        assert board["total"] == EXPECTED["bet"] and len(board["orders"]) == 100
        for order, (packet, stake, items) in zip(reversed(board["orders"]), cases):
            assert order["body"] == packet["text"] and order["amount"] == str(stake)
            assert [(item["play"], item["content"], item["amount"]) for item in order["items"]] == items
        print("100 orders and 100 receipts reconciled.", flush=True)
        first, last = board["orders"][-1]["message_id"], board["orders"][0]["message_id"]
        self.command("状态", ("收录中", "100 笔"))
        self.command("查开奖", ("尚未录入开奖",))
        self.command("图片总结", ("尚未录入开奖",))
        self.command("图片报表", image_name="开奖前-图片报表")

        self.fixture.ledger.store_draw(self.fixture.period, [1, 2, 3, 4, 5, 6, 45], "2026-11-28", "模拟开奖")
        board = self.fixture.ledger.overview(self.fixture.period, self.fixture.rooms[MAIN])
        assert board["settlement"]["total"] == EXPECTED, board["settlement"]["total"]
        page, = report_pages(board)
        labels = [item[3] for item in page["ops"] if item[0] == "text"]
        assert labels.count("序号") == 2 and "第 1–100 笔 · 共 100 笔" in labels
        expected = {
            "帮助": ("图片总结", "查单"), "菜单": ("图片报表", "查单"), "状态": ("已开奖", "100 笔"),
            "总数": ("880", "100 笔", "18,440.00", "36.00"),
            "报表": ("当前统计", "模拟开奖", "45各200   -8700"), "总结": ("100 笔", "18,440.00", "-17,596.00"),
            "查开奖": ("特码 45", "模拟开奖"), "查单": (f"#{last}", ORDERS[-1][0]), "设置费率": ("本群费率", "特码=46"),
        }
        for keyword in (*QUERY_COMMANDS, *LOOKUP_COMMANDS, "设置费率"):
            is_image = keyword in ("图片报表", "图片总结", LOOKUP_IMAGE)
            body = self.command(keyword, expected.get(keyword), sender=EDITOR if keyword == "设置费率" else demo.OPERATOR,
                                image_name=f"100笔-{keyword}" if is_image else None)
            if keyword == "报表":
                lines = [line for line in body.splitlines() if re.match(r"^[0-9]{2}各", line)]
                assert lines == ["45各200   -8700", "07各160   -6860", "18各160   -6860"]
                assert body.index("当前统计：") < body.index("【新澳特】小计：520") < body.index("=====总计：880=====")
        self.command(f"查单 #{first}", (f"#{first}", "45各10"))
        self.command(f"查单图片 #{first}", image_name="查单图片-指定单号")
        self.command(f"查单 #{first}", ("本会话找不到",), room=ISOLATED)
        self.command("总数", ("入账 0 · 共 0 笔",), room=ISOLATED)
        self.command("图片总结", denied=True, sender="unauthorized")
        self.command("设置费率", denied=True)

        for index, keyword in enumerate(ALIAS_TARGETS, 1):
            alias = f"演示指令{index}"
            self.fixture.ledger.save_command_alias(self.fixture.rooms[MAIN], MAIN, alias, keyword)
            alias_body = f"{alias} #{first}" if keyword in LOOKUP_COMMANDS else alias
            is_image = keyword in ("图片报表", "图片总结", LOOKUP_IMAGE)
            self.command(alias_body, ("45各10",) if keyword == "查单" else expected.get(keyword),
                         sender=EDITOR if keyword == "设置费率" else demo.OPERATOR,
                         image_name=f"别名-{keyword}" if is_image else None)
        self.command("演示指令1", room=ISOLATED, denied=True)

        template = self.command("设置费率", expected["设置费率"], sender=EDITOR)
        change = template.replace("特码=46", "特码=47", 1)
        self.command(change, ("费率单不属于本群",), sender=EDITOR, room=ISOLATED)
        self.command(change, denied=True)
        self.command(change, ("已保存费率",), sender=EDITOR)
        self.command("设置费率", ("特码=47",), sender=EDITOR)
        self.command(change, ("费率单不属于本群或已更新",), sender=EDITOR)
        post = self.fixture.ledger.overview(self.fixture.period, self.fixture.rooms[MAIN])
        assert post["settlement"]["total"] == EXPECTED and len(post["orders"]) == 100

        final = {(reply, part["part_id"]): part for (reply, _), outcome in self.fixture.acks.items()
                 for part in outcome["results"]}
        sent_ids = Counter(part["wechat_sent_message_id"] for part in final.values())
        assert len(sent_ids) == len(self.sends) and set(sent_ids.values()) == {1}
        assert self.fixture.failed_asset and self.fixture.lost_ack
        assert self.outbox.snapshot(demo.ACCOUNT)["pending"] == 0
        return {"orders": 100, "totals": EXPECTED, "draw": [1, 2, 3, 4, 5, 6, 45],
                "built_in_covered": len(QUERY_COMMANDS) + len(LOOKUP_COMMANDS) * 2 + 1,
                "alias_targets_covered": len(ALIAS_TARGETS),
                "order_receipts": 100, "sent_parts": len(self.sends), "keyword_cases": self.outcomes}


AI_ACCEPTED = "一号二号各三十七"
AI_NEEDS_AMOUNT = "07 18 43随便一点"
AI_INVALID_SUGGESTION = "零七十八四十三各三十七"


class SimulatedDeepSeek:
    def __init__(self):
        self.attempts = Counter()

    def __call__(self, raw):
        self.attempts[raw] += 1
        if raw.replace(" ", "") == AI_ACCEPTED:
            return "01 02各37", False
        if raw == AI_INVALID_SUGGESTION:
            return "99各37", False
        return None, raw == AI_NEEDS_AMOUNT


def verify_recognition_retry(run, model):
    grant = run.client.request({"op": "query", "wechat_account_id": demo.ACCOUNT})
    assert grant["status"] == "ok" and {group["group_id"] for group in grant["snapshot"]["groups"]} == set(demo.ROOMS)
    accepted = run.capture(AI_ACCEPTED)
    pending = run.capture(AI_NEEDS_AMOUNT, room=ISOLATED)
    run.flush()
    assert model.attempts == {AI_ACCEPTED: 1, AI_NEEDS_AMOUNT: 1}
    run.drain_replies()
    expected_responses = ("#1收单 +74", "这条暂未收单。请补充每个号码的金额后重发。")
    scenarios = []
    for packet, expected in zip((accepted, pending), expected_responses):
        region_room = packet["group_id"]
        source = packet["source_message_id"]
        assert run.delivery(packet) == [({"part_id": "p1", "type": "text", "text": expected}, None)]
        order = run.fixture.ledger.lookup_order(run.fixture.rooms[region_room], int(source), include_items=True)
        assert order["body"] == packet["text"]
        if packet is accepted:
            assert (order["status"], order["corrected"]) == ("posted", "01 02各37")
            scope, = order["scopes"]
            assert scope["amount"] == "74"
            assert [(item["content"], item["amount"]) for item in scope["items"]] == [([1], "37"), ([2], "37")]
        else:
            assert (order["status"], order["scopes"], order["corrected"]) == ("review", [], None)
        receipt, = [part for (reply, _), info in run.fixture.acks.items() if reply == f"matrix-{source}"
                    for part in info["results"]]
        assert receipt["status"] == "sent"
        scenarios.append({"原群": "测试群" if region_room == MAIN else "测试群2", "原文": packet["text"],
                          "模拟DeepSeek次数": model.attempts[packet["text"]], "账单状态": order["status"],
                          "规范写法": order["corrected"], "原群回复": expected, "模拟发送确认": receipt["status"]})

    replay = run.client.submit([accepted, pending])
    assert replay["status"] == "ok" and len(replay["outcomes"]) == 2
    run.drain_replies()
    assert len(run.fixture.captures) == len(run.sends) == 2
    assert model.attempts == {AI_ACCEPTED: 1, AI_NEEDS_AMOUNT: 1}

    direct = run.capture("07各10")
    invalid = run.capture(AI_INVALID_SUGGESTION, room=ISOLATED)
    run.flush()
    run.drain_replies()
    assert model.attempts[direct["text"]] == 0 and model.attempts[invalid["text"]] == 1
    assert run.delivery(direct) == [({"part_id": "p1", "type": "text", "text": "#3收单 +10"}, None)]
    assert run.delivery(invalid) == [({"part_id": "p1", "type": "text",
                                     "text": "这条暂未收单。请核对号码和金额后重发。"}, None)]
    rejected = run.fixture.ledger.lookup_order(run.fixture.rooms[ISOLATED], int(invalid["source_message_id"]))
    assert (rejected["status"], rejected["corrected"], rejected["scopes"]) == ("review", None, [])
    board = run.fixture.ledger.overview(run.fixture.period, run.fixture.rooms[MAIN])
    assert len(board["orders"]) == 2 and board["total"] == "84"
    assert not run.fixture.ledger.overview(run.fixture.period, run.fixture.rooms[ISOLATED])["orders"]
    return {"模式": "本机 HTTPS 与模拟识别、模拟微信发送", "两笔指定样例": scenarios,
            "附加验证": ["重传两笔原消息未重复识别、入账或发送", "规则能够直接识别时没有调用模型",
                         "规则拒绝模拟模型给出的 99 号，保留待核对"]}


def verify_image_orders(run, model):
    import local_wechat
    import robot_image_orders

    samples = {
        1: (MAIN, "清晰订单.png", AI_ACCEPTED, 0, "#1收单 +74", "posted"),
        2: (ISOLATED, "模糊订单.png", AI_NEEDS_AMOUNT, 22, "这张图片暂未收单。请重发清晰图片或发文字。", "review"),
        3: (MAIN, "规则直识对照.png", "07各37", 0, "#3收单 +37", "posted"),
    }
    font = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts/msyh.ttc"), 76)
    for _, name, text, blur, _, _ in samples.values():
        picture = Image.new("RGB", (1080, 290), "white")
        ImageDraw.Draw(picture).text((48, 66), text, font=font, fill="black")
        if blur:
            picture = picture.filter(ImageFilter.GaussianBlur(blur))
        picture.save(run.root / name)

    rows = {room: [] for room in demo.ROOMS}
    reader = SimpleNamespace(
        latest_message_sequence=lambda room: max((row["sort_seq"] for row in rows[room]), default=0),
        get_new_messages=lambda room, *, since_seq, **_: [row for row in rows[room] if row["sort_seq"] > since_seq],
    )
    target = SimpleNamespace(account=SimpleNamespace(wxid=demo.ACCOUNT), pid=7, process_created=10)
    with patch.object(local_wechat, "Client", return_value=SimpleNamespace(discover=lambda: (target,))):
        source = local_wechat.Source(run.root, run.outbox, image_ocr=robot_image_orders.read_cached_order_image)
    source.catalog = {demo.ACCOUNT: (run.fixture.rooms, (target.pid, target.process_created))}
    source.readers = {demo.ACCOUNT: reader}
    grant = run.client.query_authorization(run.outbox, {"op": "query", "wechat_account_id": demo.ACCOUNT})
    assert grant["status"] == "ok"
    snapshot = grant["snapshot"]
    poll = {"account": demo.ACCOUNT, "watch": [
        {"id": group["group_id"], "token": index, "scope": group["revision"],
         "verified_at": int(time()), "not_before": group["begins_at"],
         "not_after": min(group["expires_at"], snapshot["lease_expires_at"]),
         "monitoring_epoch": group["monitoring_epoch"]}
        for index, group in enumerate(snapshot["groups"], 1)
    ]}
    assert all(room["ready"] for room in source.poll(poll)["rooms"])
    downloads = []

    def cached_image(db, *, save_dir, image_key_scan_timeout):
        assert db is reader and image_key_scan_timeout > 0

        def download(room, local_id, *, tier, shard):
            home, name, _, _, _, _ = samples[local_id]
            assert (room, tier, shard) == (home, "full", "fixture-message.db")
            downloads.append((room, local_id))
            return copyfile(run.root / name, Path(save_dir) / "cache.png")

        return SimpleNamespace(download_image=download)

    checked = []
    with patch.object(robot_image_orders, "MediaDownloader", side_effect=cached_image):
        for local_id, (room, name, text, blur, response, state) in samples.items():
            rows[room].append({"type": "图片", "content": None, "create_time": int(time()),
                               "sender_username": demo.OPERATOR, "source_message_id": str(local_id),
                               "sort_seq": local_id, "local_id": local_id, "shard": "fixture-message.db"})
            assert all(room["ready"] for room in source.poll(poll)["rooms"])
            run.flush()
            packet = run.fixture.captures[room, str(local_id)]
            assert packet["kind"] == "image" and packet["sender_wechat_id"] == demo.OPERATOR
            assert set(packet) == {"wechat_account_id", "group_id", "source_message_id", "sender_wechat_id",
                                   "direction", "message_time", "collected_at", "kind", "text"}
            transcript = packet["text"]
            assert transcript.replace(" ", "") == ("" if blur else text)
            chat = run.fixture.rooms[room]
            order = run.fixture.ledger.lookup_order(chat, local_id, include_items=True)
            assert (order["status"], order["transcript"], order["import_kind"]) == (state, transcript, "image")
            if local_id == 1:
                assert order["corrected"] == "01 02各37"
                scope, = order["scopes"]
                assert scope["amount"] == "74"
                assert [(item["content"], item["amount"]) for item in scope["items"]] == [([1], "37"), ([2], "37")]
            if blur:
                assert order["scopes"] == [] and order["corrected"] is None
                assert order["reason"] == "图片未识别到文字"
            before, = [reply for reply in run.fixture.ledger.reply_workspace(chat_id=chat)["replies"]
                       if reply["content"] == response]
            assert before["state"] == "queued"
            run.drain_replies()
            assert run.delivery(packet) == [({"part_id": "p1", "type": "text", "text": response}, None)]
            after, = [reply for reply in run.fixture.ledger.reply_workspace(chat_id=chat, state="sent")["replies"]
                      if reply["content"] == response]
            assert (after["state"], after["id"]) == ("sent", before["id"])
            checked.append({"图片": name, "原群": "测试群" if room == MAIN else "测试群2",
                            "OCR结果": transcript, "模拟DeepSeek次数": model.attempts[transcript],
                            "状态": state, "原群回复": response, "模拟发送确认": after["state"]})
        assert all(room["ready"] for room in source.poll(poll)["rooms"])

        rows[MAIN].append(rows[MAIN][-1] | {"source_message_id": "4", "sort_seq": 4, "local_id": 4})
        read_page = reader.get_new_messages

        def find_image_as_authorization_is_revoked(room, **options):
            found = read_page(room, **options)
            if room == MAIN and found:
                run.outbox.record_authorization(demo.ACCOUNT, snapshot | {
                    "groups": [group for group in snapshot["groups"] if group["group_id"] != MAIN]})
            return found

        reader.get_new_messages = find_image_as_authorization_is_revoked
        readiness = {room["id"]: room["ready"] for room in source.poll(poll)["rooms"]}
        assert readiness == {MAIN: False, ISOLATED: True}
        assert run.outbox.snapshot(demo.ACCOUNT)["pending"] == 0

    assert downloads == [(MAIN, 1), (ISOLATED, 2), (MAIN, 3)]
    assert [case["模拟DeepSeek次数"] for case in checked] == [1, 1, 0]
    packets = list(run.fixture.captures.values())[:2]
    replay = run.client.submit(packets)
    assert replay["status"] == "ok" and len(replay["outcomes"]) == 2
    run.drain_replies()
    assert len(run.sends) == 3 and sum(model.attempts.values()) == 2
    return {"模式": "合成微信图片消息、本机 Windows 中文 OCR、本机 HTTPS、模拟 DeepSeek 与微信发送",
            "两张指定图片": checked[:2], "规则直识对照": checked[2],
            "附加验证": ["前两张重传后未再次 OCR、调用模拟 DeepSeek、入账或发回复",
                         "读取消息索引后如果群授权失效，未读取缓存图片或上传该条消息"]}


def main(root, *, recognition_retry=False, image_orders=False):
    model = SimulatedDeepSeek() if recognition_retry or image_orders else None
    fixture = MatrixFixture(root, simulated_order_retry=model, image_orders=image_orders)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(root / "test-cert.pem", root / "test-key.pem")
    with fixture.worker, demo.HTTPServer(("127.0.0.1", 0), demo.Handler) as mock:
        mock.fixture = fixture
        mock.socket = tls.wrap_socket(mock.socket, server_side=True)
        client = RobotServer(f"https://127.0.0.1:{mock.server_port}", demo.TOKEN)
        client.context.load_verify_locations(cafile=str(root / "test-cert.pem"))
        port = Thread(target=mock.serve_forever, daemon=True)
        port.start()
        try:
            suite = Run(root, fixture, client)
            with patch.object(robot_replies, "time", lambda: suite.clock), patch.object(demo, "time", lambda: suite.clock):
                if image_orders:
                    summary = verify_image_orders(suite, model)
                elif recognition_retry:
                    summary = verify_recognition_retry(suite, model)
                else:
                    summary = suite.test()
            (root / "验收结果.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            output = summary if model is not None else {**summary, "keyword_cases": len(summary["keyword_cases"])}
            print(json.dumps(output, ensure_ascii=False))
        finally:
            mock.shutdown()
            port.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--recognition-retry", action="store_true")
    mode.add_argument("--image-orders", action="store_true")
    arguments = parser.parse_args()
    main(arguments.root.resolve(), recognition_retry=arguments.recognition_retry, image_orders=arguments.image_orders)
