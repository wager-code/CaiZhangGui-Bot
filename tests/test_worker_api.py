import base64
from email.message import Message
from io import BytesIO
import json
import secrets
import ssl
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from tools.worker_client import WorkerClient, WorkerRequestError
from tools.worker_runtime import WorkerStore, read_queue_counts
from tools.worker_server import ScopeError, WorkerHandler, WorkerServer
from tools.desktop_accounts import provision

from engine import RuleError
from sixcount_ledger import Ledger
from sixcount_rates import WECHAT_TEXT_LIMIT
from sixcount_report import report_font


class WorkerIntakeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ledger = Ledger(Path(folder.name) / "server.sqlite3")
        self.group = self.ledger.save_chat("合成群", "group", "Macau", enabled=True,
                                          wechat_id="fixture@chatroom", reply=True)
        self.other = self.ledger.save_chat("其他群", "group", "Macau", enabled=True,
                                          wechat_id="other@chatroom", reply=True)
        self.period = self.ledger.create_period("Macau", "2026327")
        self.token = secrets.token_urlsafe(32)
        self.server = WorkerServer(("127.0.0.1", 0), self.ledger, None, token=self.token,
                                   account_id="fixture-worker", chat_ids=[self.group])
        self.addCleanup(self.server.server_close)
        self.event = {"chat_id": self.group, "wechat_id": "fixture@chatroom", "kind": "text",
                      "sender": "示例成员", "sender_key": "fixture-member", "content": "45各31",
                      "create_time": int(time.time()), "sort_seq": 31, "local_id": 1, "shard": "test"}

    def claim_request(self):
        return {"id": uuid4().hex, "chat_id": self.group, "wechat_id": "fixture@chatroom"}

    def post(self, path, data, *, token=None):
        body = json.dumps(data).encode()
        request = WorkerHandler.__new__(WorkerHandler)
        request.path, request.server, request.rfile = path, self.server, BytesIO(body)
        request.headers = Message()
        request.headers["Content-Type"] = "application/json"
        request.headers["Content-Length"] = str(len(body))
        request.headers["Authorization"] = f"Bearer {self.token if token is None else token}"
        request._json = Mock()
        request.do_POST()
        return request._json.call_args.args

    def test_desktop_session_enforces_customer_groups_on_every_worker_route(self):
        self.server.chat_ids = self.server.desktop.chat_ids = frozenset([self.group, self.other])
        provision(self.ledger, "customer.a", "fixture-password-A", "fixture-worker", [self.group])
        provision(self.ledger, "customer.b", "fixture-password-B", "fixture-worker", [self.other])
        login = {"username": "customer.a", "password": "fixture-password-A", "robot": "fixture-worker"}
        self.assertEqual(self.post("/v1/desktop/login", login | {"password": "incorrect"})[0], 401)
        self.assertEqual(self.post("/v1/desktop/login", login | {"robot": "other-worker"})[0], 401)
        status, grant = self.post("/v1/desktop/login", login, token="")
        self.assertEqual(status, 200)
        token = grant["token"]
        self.assertEqual([g["chat_id"] for g in grant["groups"]], [self.group])
        self.assertEqual(self.post("/v1/desktop/profile", {}, token=token)[1]["username"], "customer.a")
        event = self.event | {"account": "fixture-worker"}
        foreign = event | {"chat_id": self.other, "wechat_id": "other@chatroom"}
        self.assertEqual(self.post("/v1/messages", event, token=token)[0], 401)
        self.assertEqual(self.post("/v1/account/messages", foreign, token=token)[0], 403)
        claim = {"chat_id": self.other, "wechat_id": "other@chatroom", "id": uuid4().hex, "account": "fixture-worker"}
        self.assertEqual(self.post("/v1/account/replies/claim", claim, token=token)[0], 403)
        self.assertEqual(self.post("/v1/account/status", {"account":"fixture-worker","chats":[
            {"chat_id": self.other, "wechat_id": "other@chatroom"}]}, token=token)[0], 403)
        self.assertEqual(self.post("/v1/account/messages", foreign)[0], 200)
        self.assertEqual(self.post("/v1/account/replies/claim", claim)[0], 200)
        result = {"account":"fixture-worker","id":claim["id"],"result":"sent"}
        self.assertEqual(self.post("/v1/account/replies/result", result, token=token)[0], 409)
        self.assertEqual(self.post("/v1/account/messages", event, token=token)[0], 200)
        self.assertEqual(self.post("/v1/desktop/logout", {}, token=token)[0], 200)
        self.assertEqual(self.post("/v1/desktop/profile", {}, token=token)[0], 401)

    def test_desktop_multigroup_rename_revoke_and_duplicate_assignment(self):
        import sqlite3
        self.server.chat_ids = self.server.desktop.chat_ids = frozenset([self.group, self.other])
        provision(self.ledger, "multi", "fixture-password", "fixture-worker", [self.group, self.other])
        with self.assertRaises(sqlite3.IntegrityError):
            provision(self.ledger, "duplicate", "fixture-password", "fixture-worker", [self.other])
        self.ledger.save_chat("改名后的群", "group", "Macau", enabled=True,
                              chat_id=self.group, wechat_id="fixture@chatroom", reply=True)
        credentials = {"username":"multi", "password":"fixture-password", "robot":"fixture-worker"}
        _, grant = self.post("/v1/desktop/login", credentials)
        self.assertEqual([(g["name"],g["wechat_id"]) for g in grant["groups"]],
                         [("改名后的群", "fixture@chatroom"), ("其他群", "other@chatroom")])
        with self.ledger.connect(write=True) as db:
            db.execute("DELETE FROM desktop_account_group WHERE username='multi'")
            db.execute("DELETE FROM desktop_account WHERE username='multi'")
        provision(self.ledger, "multi", "new-fixture-password", "fixture-worker", [self.other])
        self.assertEqual(self.post("/v1/desktop/profile", {}, token=grant["token"])[0], 401)
        self.assertEqual(self.post("/v1/desktop/login", credentials)[0], 401)

    def test_bound_status_checks_account_and_exact_enabled_group_without_posting(self):
        path = "/v1/account/status"
        binding = {"chat_id": self.group, "wechat_id": "fixture@chatroom"}
        settings = {"account": "fixture-worker", "chats": [binding]}
        self.assertEqual(self.post("/v1/status", {}), (200, {"accepted": True}))
        self.assertEqual(self.post(path, settings, token="bad")[0], 401)
        self.assertEqual(self.post(path, settings | {"account": "other"})[0], 412)
        self.assertEqual(self.post(path, settings | {"chats": [binding | {"wechat_id": "wrong@chatroom"}]})[0], 403)
        self.assertEqual(self.post(path, settings | {"chats": [self.claim_request() | binding]})[0], 400)
        self.assertEqual(self.post(path, settings), (200, {"accepted": True}))
        self.assertEqual(self.ledger.overview(self.period)["total"], "0")
        self.ledger.save_chat("合成群", "group", "Macau", enabled=False, wechat_id="fixture@chatroom", chat_id=self.group)
        self.assertEqual(self.post(path, settings)[0], 403)

    def test_bound_worker_cannot_post_claim_or_ack_as_another_robot(self):
        base = "/v1/account"
        self.assertEqual(self.post(base + "/messages", self.event | {"account": "other"})[0], 412)
        self.assertEqual(self.post(base + "/messages", self.event)[0], 412)
        self.assertEqual(self.ledger.overview(self.period)["total"], "0")
        self.assertEqual(self.post(base + "/messages", self.event | {"account": "fixture-worker"})[0], 200)
        request = self.claim_request()
        self.assertEqual(self.post(base + "/replies/claim", request | {"account": "other"})[0], 412)
        status, reply = self.post(base + "/replies/claim", request | {"account": "fixture-worker"})
        self.assertEqual((status, reply["delivery"]["id"]), (200, request["id"]))
        outcome = {"id": request["id"], "result": "sent"}
        self.assertEqual(self.post(base + "/replies/result", outcome | {"account": "other"})[0], 412)
        self.assertEqual(self.post(base + "/replies/result", outcome | {"account": "fixture-worker"})[0], 200)
        self.assertEqual(self.ledger.overview(self.period)["total"], "31")

    def test_delivery_replay_posts_once_and_queues_one_server_generated_reply(self):
        self.assertTrue(self.server.submit(self.event))
        self.assertTrue(self.server.submit(self.event))
        with self.assertRaises(RuleError):
            self.server.submit(self.event | {"content": "45各999"})
        board = self.ledger.overview(self.period)
        self.assertEqual(board["total"], "31")
        self.assertEqual(len(board["orders"]), 1)
        reply, = self.ledger.reply_workspace()["replies"]
        self.assertEqual((reply["chat_id"], reply["content"], reply["state"]),
                         (self.group, "#1收单 + 31", "queued"))

    def test_group_alias_changes_route_new_messages_without_changing_built_in_commands(self):
        groups = {self.group: "fixture@chatroom", self.other: "other@chatroom"}
        self.server.chat_ids = frozenset(groups)
        for number, (chat, wx) in enumerate(groups.items()):
            self.ledger.save_chat(f"示例群{number}", "group", "Macau", enabled=True, wechat_id=wx,
                                  reply=True, chat_id=chat, operator_id="fixture-member")
        self.ledger.save_command_alias(self.group, groups[self.group], "同查", "状态")
        self.ledger.save_command_alias(self.other, groups[self.other], "同查", "汇总")
        with self.ledger.connect(write=True) as db:
            db.execute("UPDATE chat_command_alias SET command='汇总' WHERE chat_id=?", (self.other,))
        aliases = self.ledger.chat_command_aliases(self.other)
        self.assertNotIn("汇总", aliases["commands"])
        self.assertEqual(aliases["aliases"][0]["command"], "总数")

        def post(chat, sequence, value):
            event = self.event | {"chat_id":chat, "wechat_id":groups[chat], "sort_seq":sequence,
                                  "content":f"fixture-member:\n{value}", "account":"fixture-worker"}
            self.assertEqual(self.post("/v1/account/messages", event)[0], 200)

        post(self.group, 100, "同查")
        post(self.other, 101, "同查")
        previous, = self.ledger.chat_command_aliases(self.group)["aliases"]
        self.ledger.save_command_alias(self.group, groups[self.group], "改查", "查开奖",
                                       alias_id=previous["id"], revision=previous["revision"])
        post(self.group, 100, "同查")
        post(self.group, 102, "同查")
        post(self.group, 103, "改查")
        after, = self.ledger.chat_command_aliases(self.group)["aliases"]
        self.ledger.delete_command_alias(self.group, groups[self.group], after["id"], after["revision"])
        post(self.group, 104, "改查")
        post(self.group, 105, "状态")
        self.assertEqual(sorted((r["chat_id"], r["content"]) for r in self.ledger.reply_workspace()["replies"]),
                         sorted([(self.group, "状态"), (self.other, "总数"), (self.group, "查开奖"), (self.group, "状态")]))
        self.assertEqual(self.ledger.overview(self.period)["orders"], [])

    def test_alias_reuses_query_and_rate_permissions_and_does_not_reclassify_replays(self):
        wx = "fixture@chatroom"
        self.ledger.save_chat("合成群", "group", "Macau", enabled=True, wechat_id=wx,
                              reply=True, chat_id=self.group, operator_id="reader", rate_editor_id="editor")
        self.ledger.save_command_alias(self.group, wx, "费单", "设置费率")
        self.ledger.save_command_alias(self.group, wx, "图1", "查单")

        def post(seq, sender, content):
            data = self.event | {"sort_seq":seq, "sender_key":sender, "content":content, "account":"fixture-worker"}
            self.assertEqual(self.post("/v1/account/messages", data)[0], 200)

        post(200, "reader", "费单")
        post(201, "editor", "图1")
        self.assertEqual(self.ledger.reply_workspace()["replies"], [])
        post(202, "editor", "费单")
        post(203, "reader", "图1 #42")
        lookup = next(row for row in self.ledger.chat_command_aliases(self.group)["aliases"] if row["alias"] == "图1")
        self.ledger.delete_command_alias(self.group, wx, lookup["id"], lookup["revision"])
        post(201, "editor", "图1")
        post(203, "reader", "图1 #42")
        self.assertEqual(self.ledger.overview(self.period)["pending"], [])
        self.assertEqual({r["kind"] for r in self.ledger.reply_workspace()["replies"]}, {"lookup", "rate"})
        self.assertEqual(len(self.ledger.reply_workspace()["replies"]), 2)

    def test_alias_management_rejects_reserved_order_duplicate_and_stale_edits(self):
        wx = "fixture@chatroom"
        for alias in ("状态", "查单123", "45各21", "猴各20"):
            with self.subTest(alias=alias), self.assertRaises(RuleError):
                self.ledger.save_command_alias(self.group, wx, alias, "汇总")
        self.ledger.save_command_alias(self.group, wx, "图1", "图片报表")
        alias, = self.ledger.chat_command_aliases(self.group)["aliases"]
        with self.assertRaisesRegex(RuleError, "相同别名"):
            self.ledger.save_command_alias(self.group, wx, "图1", "状态")
        with self.assertRaisesRegex(RuleError, "已被修改或删除"):
            self.ledger.delete_command_alias(self.other, "other@chatroom", alias["id"], alias["revision"])
        self.ledger.save_command_alias(self.group, wx, "图1", "总结", alias_id=alias["id"], revision=alias["revision"])
        with self.assertRaisesRegex(RuleError, "已被修改或删除"):
            self.ledger.delete_command_alias(self.group, wx, alias["id"], alias["revision"])
        self.ledger.save_chat("合成群", "group", "Macau", enabled=True, chat_id=self.group, wechat_id="rebound@chatroom")
        self.assertEqual(self.ledger.chat_command_aliases(self.group)["aliases"], [])
        with self.assertRaisesRegex(RuleError, "群绑定已变更"):
            self.ledger.save_command_alias(self.group, wx, "过期", "状态")

    def test_worker_scope_and_attachment_intake_preserve_existing_review_policy(self):
        self.assertFalse(self.server.submit(self.event | {"chat_id": self.other, "wechat_id": "other@chatroom"}))
        self.assertFalse(self.server.submit(self.event | {"wechat_id": "wrong@chatroom"}))
        self.assertTrue(self.server.submit(self.event | {"sender_key": "fixture-worker"}))
        self.assertTrue(self.server.submit(self.event | {"kind": "image", "content": ""}))
        self.assertTrue(self.server.submit(self.event | {"kind": "image", "content": ""}))
        board = self.ledger.overview(self.period)
        self.assertEqual(board["total"], "0")
        pending, = board["pending"]
        self.assertEqual(pending["import_kind"], "image")
        self.assertEqual(self.ledger.reply_workspace()["replies"], [])

    def test_repeated_claim_and_ack_preserve_receipt_and_chat_scope(self):
        self.server.submit(self.event)
        with self.ledger.connect(write=True) as db:
            db.execute("UPDATE wechat_reply SET content='收单 + 31'")
        request = self.claim_request()
        with self.assertRaises(ScopeError):
            self.server.claim_reply(request | {"chat_id": self.other, "wechat_id": "other@chatroom"})
        delivery = self.server.claim_reply(request)
        self.assertEqual(delivery["parts"], [{"text": "#1收单 + 31"}])
        self.assertEqual(delivery["source_id"], "wechat:31:1:test")
        client = WorkerClient("https://localhost", secrets.token_urlsafe(32))
        client._post = Mock(return_value={"delivery": delivery})
        decoded = client.claim_reply(self.group, self.event["wechat_id"], request["id"])
        self.assertEqual(decoded["inbound_source"], '["fixture@chatroom", 31, 1, "test"]')
        self.assertIsNone(self.server.claim_reply(self.claim_request()))
        self.server.ledger = Ledger(self.ledger.path)
        self.assertEqual(self.server.claim_reply(request), delivery)
        self.server.report_reply({"id": request["id"], "result": "sent"})
        self.server.report_reply({"id": request["id"], "result": "sent"})
        self.assertIsNone(self.server.claim_reply(request))
        reply, = self.ledger.reply_workspace(state="all")["replies"]
        self.assertEqual((reply["state"], reply["attempt"]), ("sent", 1))
        self.assertEqual(reply["content"], "#1收单 + 31")
        with self.ledger.connect() as db:
            self.assertIsNone(db.execute("SELECT payload FROM worker_reply_delivery").fetchone()[0])

    def test_unknown_is_not_redelivered_and_stale_ack_cannot_overwrite_retry(self):
        self.server.submit(self.event)
        first = self.claim_request()
        self.server.claim_reply(first)
        self.server.report_reply({"id": first["id"], "result": "unknown"})
        self.assertIsNone(self.server.claim_reply(first))
        self.assertIsNone(self.server.claim_reply(self.claim_request()))

        reply, = self.ledger.reply_workspace()["replies"]
        self.ledger.review_reply(reply["id"], "unknown", 1, "retry", "确认合成会话未收到", True)
        second = self.claim_request()
        self.assertEqual(self.server.claim_reply(second)["parts"], [{"text": "#1收单 + 31"}])
        with self.assertRaises(RuleError):
            self.server.report_reply({"id": first["id"], "result": "sent"})
        self.server.report_reply({"id": second["id"], "result": "sent"})
        reply, = self.ledger.reply_workspace(state="all")["replies"]
        self.assertEqual((reply["state"], reply["attempt"]), ("sent", 2))

    def test_removed_server_binding_leaves_old_claim_for_review_without_blocking_other_groups(self):
        combined = WorkerServer(("127.0.0.1", 0), self.ledger, None, token=secrets.token_urlsafe(32),
                                account_id="fixture-worker", chat_ids=[self.group, self.other])
        self.addCleanup(combined.server_close)
        combined.submit(self.event)
        combined.submit(self.event | {"chat_id": self.other, "wechat_id": "other@chatroom", "content": "45各47"})
        first = self.claim_request()
        self.assertEqual(combined.claim_reply(first)["parts"], [{"text": "#1收单 + 31"}])
        second = self.claim_request() | {"chat_id": self.other, "wechat_id": "other@chatroom"}
        self.assertIsNone(combined.claim_reply(second))

        reduced = WorkerServer(("127.0.0.1", 0), Ledger(self.ledger.path), None, token=secrets.token_urlsafe(32),
                               account_id="fixture-worker", chat_ids=[self.other])
        self.addCleanup(reduced.server_close)
        with self.assertRaises(ScopeError):
            reduced.claim_reply(first)
        with self.assertRaises(RuleError):
            reduced.report_reply({"id": first["id"], "result": "queued"})
        self.assertEqual(reduced.claim_reply(second)["parts"], [{"text": "#2收单 + 47"}])
        reduced.report_reply({"id": second["id"], "result": "sent"})
        replies = {row["chat_id"]: row for row in self.ledger.reply_workspace(state="all")["replies"]}
        self.assertEqual(replies[self.group]["state"], "unknown")
        self.assertEqual(replies[self.other]["state"], "sent")

    def test_late_ack_satisfies_requeued_reply_before_the_next_attempt(self):
        self.server.submit(self.event)
        request = self.claim_request()
        self.server.claim_reply(request)
        self.server.report_reply({"id": request["id"], "result": "unknown"})
        reply, = self.ledger.reply_workspace()["replies"]
        self.ledger.review_reply(reply["id"], "unknown", 1, "retry", "合成记录已核对", True)
        self.server.report_reply({"id": request["id"], "result": "sent"})
        reply, = self.ledger.reply_workspace(state="all")["replies"]
        self.assertEqual((reply["state"], reply["attempt"]), ("sent", 1))
        self.assertIsNone(self.server.claim_reply(self.claim_request()))

    def test_restored_server_does_not_stall_other_group_or_resend_unmatched_confirmation(self):
        token = secrets.token_urlsafe(32)
        groups = {self.group: "fixture@chatroom", self.other: "other@chatroom"}
        server = WorkerServer(("127.0.0.1", 0), self.ledger, None, token=token,
                              account_id="fixture-worker", chat_ids=groups)
        self.addCleanup(server.server_close)
        server.submit(self.event)
        restored = Ledger(self.ledger.path.with_name("restored.sqlite3"))
        with self.ledger.connect() as source, restored.connect() as target:
            source.backup(target)
        store = WorkerStore(self.ledger.path.with_name("worker.sqlite3"))
        store.configure_groups(groups)
        client = Mock()
        client.claim_reply.side_effect = lambda chat, address, request: server.claim_reply(
            {"id": request, "chat_id": chat, "wechat_id": address})
        client.submit.side_effect = server.submit
        sent = Mock(return_value=True)

        def report(request, result):
            try:
                server.report_reply({"id": request, "result": result})
            except RuleError as error:
                raise WorkerRequestError(409) from error

        client.report_reply.side_effect = TimeoutError("合成响应中断")
        with store.session(client) as session, self.assertRaises(TimeoutError):
            session.send_next(self.group, groups[self.group], sent)
        old_request = client.claim_reply.call_args.args[-1]
        server.ledger = restored
        client.report_reply.side_effect = report
        store.enqueue(self.event | {"sort_seq": 32, "content": "46各12"})
        store.enqueue(self.event | {"chat_id": self.other, "wechat_id": groups[self.other], "content": "46各17"})
        with WorkerStore(store.path).session(client) as session:
            self.assertEqual(session.flush_result(), "conflict")
            self.assertEqual(session.flush_inbound(bindings=groups), 2)
            self.assertIsNone(session.send_next(self.group, groups[self.group], sent))
            self.assertEqual(session.send_next(self.other, groups[self.other], sent), "sent")

        conflict, = read_queue_counts(store.path)["reply_conflicts"]
        self.assertEqual(conflict, {"request_id": old_request, "chat_id": self.group,
                                    "wechat_id": groups[self.group], "result": "sent"})
        self.assertIsNone(store.counts()["delivery"])
        self.assertEqual(store.reply_scope(), {self.other: groups[self.other]})
        self.assertEqual([call.args[2]["text"] for call in sent.call_args_list], ["#1收单 + 31", "#3收单 + 17"])
        self.assertEqual(restored.overview(self.period)["total"], "60")

        with self.assertRaisesRegex(ValueError, "已变化"):
            store.apply_controls({"resolve_reply_conflict": conflict | {"request_id": "0" * 32, "result": "sent"}})
        old_job = next(row for row in restored.reply_workspace()["replies"] if row["content"] == "#1收单 + 31")
        restored.review_reply(old_job["id"], "queued", 0, "cancel", "已核对合成群原回执", True)
        store.apply_controls({"resolve_reply_conflict": conflict})
        self.assertEqual(store.reply_scope(), groups)
        self.assertEqual(read_queue_counts(store.path)["reply_conflicts"], [])
        with store.session(client) as session:
            self.assertEqual(session.send_next(self.group, groups[self.group], sent), "sent")
        self.assertEqual([call.args[2]["text"] for call in sent.call_args_list],
                         ["#1收单 + 31", "#3收单 + 17", "#2收单 + 12"])

    def test_restore_of_inflight_reply_allows_other_group_and_accepts_late_confirmation(self):
        server = WorkerServer(("127.0.0.1", 0), self.ledger, None, token=secrets.token_urlsafe(32),
                              account_id="fixture-worker", chat_ids=[self.group, self.other])
        self.addCleanup(server.server_close)
        server.submit(self.event)
        server.submit(self.event | {"chat_id": self.other, "wechat_id": "other@chatroom", "content": "46各17"})
        request = self.claim_request()
        self.assertEqual(server.claim_reply(request)["parts"], [{"text": "#1收单 + 31"}])
        backup = self.ledger.path.with_name("backup.sqlite3")
        restored = self.ledger.path.with_name("restored.sqlite3")
        script = Path(__file__).resolve().parents[1] / "tools" / "ledger_backup.py"
        for action, source, target in (("backup", self.ledger.path, backup), ("restore", backup, restored)):
            completed = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(script), action, str(source), str(target)],
                                       cwd=backup.parent, capture_output=True, encoding="utf-8", timeout=10)
            self.assertEqual(completed.returncode, 0, completed.stderr)

        server.ledger = Ledger(restored)
        other = self.claim_request() | {"chat_id": self.other, "wechat_id": "other@chatroom"}
        delivery = server.claim_reply(other)
        self.assertIsNotNone(delivery)
        self.assertEqual(delivery["parts"], [{"text": "#2收单 + 17"}])
        server.report_reply({"id": other["id"], "result": "sent"})
        self.assertIsNone(server.claim_reply(request))
        self.assertIsNone(server.claim_reply(self.claim_request()))
        pending, = [row for row in server.ledger.reply_workspace()["replies"] if row["chat_id"] == self.group]
        self.assertEqual((pending["state"], pending["attempt"]), ("unknown", 1))
        self.assertIn("从备份恢复", pending["problem"])
        server.report_reply({"id": request["id"], "result": "sent"})
        self.assertIsNone(server.claim_reply(self.claim_request()))
        self.assertEqual(server.ledger.overview(self.period)["total"], "48")
        self.assertEqual({row["state"] for row in server.ledger.reply_workspace(state="all")["replies"]}, {"sent"})

        for original in (self.ledger, Ledger(backup)):
            states = {row["chat_id"]: row["state"] for row in original.reply_workspace()["replies"]}
            self.assertEqual(states, {self.group: "sending", self.other: "queued"})

    def test_generated_image_is_cached_for_same_claim(self):
        self.ledger.save_chat("合成群", "group", "Macau", enabled=True, wechat_id="fixture@chatroom",
                              reply=True, chat_id=self.group, operator_id="fixture-member")
        self.server.submit(self.event | {"content": "图片报表"})
        request = self.claim_request()
        delivery = self.server.claim_reply(request)
        self.assertEqual(delivery["source_id"], "wechat:31:1:test")
        image, = delivery["parts"]
        self.assertTrue(base64.b64decode(image["png"]).startswith(b"\x89PNG\r\n\x1a\n"))
        self.server.submit(self.event | {"sort_seq": 32, "content": "45各85"})
        self.assertEqual(self.server.claim_reply(request), delivery)
        self.server.report_reply({"id": request["id"], "result": "sent"})

    def test_unavailable_image_font_returns_text_and_releases_other_group_replies(self):
        self.ledger.save_chat("合成群", "group", "Macau", enabled=True, wechat_id="fixture@chatroom",
                              reply=True, chat_id=self.group, operator_id="fixture-member")
        server = WorkerServer(("127.0.0.1", 0), self.ledger, None, token=secrets.token_urlsafe(32),
                              account_id="fixture-worker", chat_ids=[self.group, self.other])
        self.addCleanup(server.server_close)
        server.submit(self.event | {"content": "图片报表"})
        server.submit(self.event | {"chat_id": self.other, "wechat_id": "other@chatroom"})
        server.submit(self.event | {"sort_seq": 32, "content": "图片总结"})
        self.ledger.store_draw(self.period, [2, 3, 4, 5, 6, 7, 1], "2026-11-25", "合成测试")

        report_font.cache_clear()
        self.addCleanup(report_font.cache_clear)
        missing = str(self.ledger.path.with_name("not-installed.ttc"))
        with patch.dict("os.environ", {"SIXCOUNT_REPORT_FONT": missing, "SIXCOUNT_REPORT_BOLD_FONT": missing}):
            for request, expected in ((self.claim_request(), "报表"),
                                      (self.claim_request() | {"chat_id": self.other, "wechat_id": "other@chatroom"}, None),
                                      (self.claim_request(), "总结")):
                delivery = server.claim_reply(request)
                self.assertEqual(delivery["chat_id"], request["chat_id"])
                if expected is None:
                    self.assertEqual(delivery["parts"], [{"text": "#1收单 + 31"}])
                else:
                    self.assertTrue(all(set(part) == {"text"} for part in delivery["parts"]))
                    self.assertTrue(all(len(part["text"].encode("utf-8")) <= WECHAT_TEXT_LIMIT
                                        for part in delivery["parts"]))
                    notice = "图片暂时无法生成，以下为文字版。"
                    self.assertIn(notice, delivery["parts"][0]["text"])
                    self.assertEqual(sum(part["text"].count(notice) for part in delivery["parts"]), 1)
                    heading = "【当前已录入新澳开奖：" if expected == "报表" else "2026327 · 总结"
                    self.assertIn(heading, delivery["parts"][0]["text"])
                    self.assertEqual(server.claim_reply(request), delivery)
                server.report_reply({"id": request["id"], "result": "sent"})
        self.assertIsNone(server.claim_reply(self.claim_request()))
        self.assertEqual(self.ledger.overview(self.period)["total"], "31")

    def test_client_requires_verified_tls_and_a_server_origin(self):
        token = secrets.token_urlsafe(32)
        for url in ("http://localhost", "https://localhost/v1", "https://localhost:0"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                WorkerClient(url, token)
        insecure = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        insecure.check_hostname = False
        insecure.verify_mode = ssl.CERT_NONE
        with self.assertRaises(ValueError):
            WorkerClient("https://localhost", token, context=insecure)


if __name__ == "__main__":
    unittest.main()
