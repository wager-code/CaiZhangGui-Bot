import sqlite3
import errno
import time
import unittest
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools.wechat_connector import dispatch_one, poll_conversation

from engine import RuleError
from sixcount_activity import PAGE_SIZE, WeChatActivity, activity_page
from sixcount_draws import parse_hkjc_draw
from sixcount_ledger import Ledger
from sixcount_report import report_detail, report_pages
from tools.demo_data import DRAW_DATE, EXAMPLES, ISSUE, NUMBERS
from tools.draw_sync import sync_current_draw
from tools.ledger_backup import copy_ledger
from tools.listener_status import ListenerPublisher, read_listener_status, status_file
from tools.serve import connection_workspace
from tools import start_sixcount, wechat_connector
from tools.wechat_tray import ListenerHealth


class LocalWeChat:
    def __init__(self):
        self.rows = {}
        self.offline = False

    def append(self, binding, seq, content, *, local_id=1, shard="first", sender="member"):
        self.rows.setdefault(binding, []).append({
            "sort_seq": seq, "local_id": local_id, "shard": shard, "create_time": int(time.time()),
            "sender_username": sender, "type": "文本", "content": content,
        })

    def get_messages(self, binding, limit):
        return self.rows.get(binding, [])[-limit:][::-1]

    def get_new_messages(self, binding, since_seq, limit):
        if self.offline:
            raise OSError("simulated unavailable client")
        return [row for row in self.rows.get(binding, []) if row["sort_seq"] > since_seq][:limit]

    def nickname_map(self):
        return {"member": "示例成员"}


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.ledger = Ledger(self.home / "isolated.sqlite3")
        self.client = LocalWeChat()
        self.group = self.ledger.save_chat("示例群", "group", "Macau", enabled=True,
                                           wechat_id="fixture@chatroom", reply=True)
        self.room, = self.ledger.live_chats()
        self.binding = self.room["wechat_id"]
        self.period = self.ledger.create_period("Macau", ISSUE, DRAW_DATE)

    def poll(self):
        poll_conversation(self.client, self.ledger, self.room, "self", reply=True)

    def test_reconnect_catches_up_without_replaying_history_or_self(self):
        self.client.append(self.binding, 1, "17各900")
        self.poll()
        self.client.append(self.binding, 2, "17各12")
        self.poll()
        self.client.offline = True
        self.client.append(self.binding, 3, "17各12")
        self.client.append(self.binding, 4, "17各100", sender="self")
        self.client.append("other@chatroom", 1, "17各300")
        with self.assertRaises(OSError):
            self.poll()
        self.client.offline = False
        self.ledger = Ledger(self.ledger.path)
        self.poll()
        self.poll()
        self.assertEqual(self.ledger.overview()["total"], "24")
        self.assertEqual(self.ledger.wechat_reply_counts("self"), (2, 0))

    def test_partial_batch_retries_without_dropping_or_duplicating_messages(self):
        self.poll()
        for seq in range(1, 4):
            self.client.append(self.binding, seq, "17各12")
        ingest = self.ledger.ingest

        def fail_second(chat_id, event, *args, **kwargs):
            if event == "wechat:2:1:first":
                raise sqlite3.OperationalError("simulated failure")
            return ingest(chat_id, event, *args, **kwargs)

        with patch.object(self.ledger, "ingest", side_effect=fail_second):
            with self.assertRaises(sqlite3.OperationalError):
                self.poll()
        self.assertEqual(self.ledger.wechat_cursor("self", self.group, self.binding)[0], 0)
        self.poll()
        self.assertEqual(self.ledger.overview()["total"], "36")
        self.assertEqual(self.ledger.wechat_reply_counts("self"), (3, 0))

    def test_equal_sequences_across_shards_are_preserved_at_page_boundary(self):
        self.poll()
        self.client.append(self.binding, 1, "17各12")
        self.client.append(self.binding, 2, "17各12")
        self.client.append(self.binding, 2, "17各12", shard="second")
        self.client.append(self.binding, 3, "17各12")
        with patch("tools.wechat_connector.WECHAT_PAGE_SIZE", 2):
            self.poll()
            self.assertEqual(self.ledger.overview()["total"], "12")
            self.poll()
            self.poll()
        self.assertEqual(self.ledger.overview()["total"], "48")

    def test_disabled_interval_is_not_backfilled_on_reenable(self):
        self.poll()
        self.ledger.save_chat("示例群", "group", "Macau", wechat_id=self.binding, chat_id=self.group)
        self.client.append(self.binding, 1, "17各900")
        self.poll()
        self.ledger.save_chat("示例群", "group", "Macau", enabled=True, wechat_id=self.binding, chat_id=self.group)
        self.poll()
        self.client.append(self.binding, 2, "17各12")
        self.poll()
        self.assertEqual(self.ledger.overview()["total"], "12")
        self.assertEqual(self.ledger.wechat_reply_counts("self"), (0, 0))

    def test_only_enabled_friend_and_group_are_polled(self):
        friend = self.ledger.save_chat("示例好友", "friend", "Macau", enabled=True, reply=True, wechat_id="friend")
        read_only = self.ledger.save_chat("只收录好友", "friend", "Macau", enabled=True, wechat_id="read-only")
        omitted = self.ledger.save_chat("未启用会话", "friend", "Macau", wechat_id="omitted")
        for room in self.ledger.live_chats():
            poll_conversation(self.client, self.ledger, room, "self", reply=True)
        for binding in (self.binding, "friend", "read-only", "omitted"):
            self.client.append(binding, 1, "17各12")
        for room in self.ledger.live_chats():
            poll_conversation(self.client, self.ledger, room, "self", reply=True)
        self.assertEqual(self.ledger.overview(self.period, self.group)["total"], "12")
        self.assertEqual(self.ledger.overview(self.period, friend)["total"], "12")
        self.assertEqual(self.ledger.overview(self.period, read_only)["total"], "12")
        self.assertEqual(self.ledger.overview(self.period, omitted)["total"], "0")
        self.assertEqual(self.ledger.wechat_reply_counts("self"), (2, 0))

    def test_health_waits_for_fresh_poll_and_reports_replies_after_restart(self):
        state = ListenerHealth([self.binding])
        state.ready()
        state.poll(self.binding, lambda: [])
        self.assertEqual(state.status(True)[0], "green")
        state.reconnect("微信连接待恢复")
        self.assertEqual(state.status(True)[0], "red")
        state.ready()
        self.assertEqual(state.status(True)[0], "amber")
        state.poll(self.binding, lambda: [])
        state.replies(2, 1)
        self.assertIn("待发 2 · 核对 1", state.status(True)[1])

    def test_packaged_app_starts_background_replies_from_its_existing_ledger(self):
        exe = self.home / "SixCount.exe"
        stock_ledger = Ledger(exe.with_name("local") / "sixcount.sqlite3")
        stock_ledger.create_period("Macau", ISSUE)
        with patch.object(start_sixcount, "FROZEN", True), patch.object(start_sixcount.sys, "platform", "win32"), \
                patch.object(start_sixcount.sys, "executable", str(exe)), \
                patch.object(start_sixcount, "find_spec", return_value=object()), \
                patch.object(start_sixcount, "load_sdk") as sdk, patch.object(start_sixcount, "run_dashboard"), \
                patch.object(start_sixcount, "DashboardServer") as server, patch.object(start_sixcount, "Thread") as thread:
            start_sixcount.main(["--no-browser"])
            ledger, reply, _, background = thread.call_args.kwargs["args"]
            self.assertEqual(ledger.path, stock_ledger.path)
            self.assertEqual(ledger.overview()["period"]["issue"], ISSUE)
            self.assertTrue(reply and background)
            sdk.assert_called_once()

            server.reset_mock()
            server.side_effect = [OSError(errno.EADDRINUSE, "test port occupied"), object()]
            start_sixcount.main(["--no-browser", "--foreground-replies"])
            self.assertFalse(thread.call_args.kwargs["args"][-1])
            self.assertEqual([call.args[0] for call in server.call_args_list], [8765, 0])
            sdk.assert_called_once()

    def test_resolve_only_queries_wechat_and_reports_connection_errors(self):
        lookup_db = self.home / "lookup.sqlite3"
        open_wechat = Mock()
        open_wechat.return_value.search_contact.return_value = [
            {"nick_name": "示例群", "username": self.binding},
        ]
        module = {"wechatauto.db": SimpleNamespace(WeChatDB=open_wechat)}
        args = ["--db", str(lookup_db), "--resolve", "示例群"]
        output, errors = StringIO(), StringIO()
        with patch.dict(wechat_connector.sys.modules, module), patch.object(wechat_connector.sys, "platform", "win32"), \
                patch("sys.stdout", output), patch("sys.stderr", errors):
            wechat_connector.main(args)
            self.assertEqual(output.getvalue().strip(), self.binding)
            self.assertFalse(lookup_db.exists())

            open_wechat.side_effect = RuntimeError("微信进程不可用")
            with self.assertRaises(SystemExit) as exit_result:
                wechat_connector.main(args)
            self.assertEqual(exit_result.exception.code, 2)
            self.assertIn("微信进程不可用", errors.getvalue())
            self.assertFalse(lookup_db.exists())

    def test_new_macau_period_draw_report_and_verified_restore(self):
        self.ledger.update_rates({"std": {"odds": "47", "rebate": "4"}})
        self.poll()
        for seq, text in enumerate(EXAMPLES, 1):
            self.client.append(self.binding, seq, text)
        self.poll()
        self.ledger.close_period(self.period)
        with patch("tools.draw_sync.fetch_macau_draw", side_effect=RuleError("双源不一致，请人工核对")):
            sync_current_draw(self.ledger)
        self.assertIsNone(self.ledger.overview()["draw"])
        self.assertIn("人工核对", self.ledger.overview()["draw_check"]["problem"])
        with patch("tools.draw_sync.fetch_macau_draw", return_value=(NUMBERS, DRAW_DATE, "示例双源")) as fetch:
            preview = sync_current_draw(self.ledger)
            sync_current_draw(self.ledger)
        fetch.assert_called_once_with(ISSUE)
        self.assertIsNone(self.ledger.overview()["settlement"])
        self.ledger.confirm_collected_draw(self.period, preview["attempt"])
        board = self.ledger.overview()
        self.assertIsNone(board["draw_check"])
        self.assertEqual(board["settlement"]["total"]["net"], "-831")
        self.assertEqual(len(board["risk"]["numbers"]), 49)
        self.assertEqual(len(list(report_pages(board))), 1)
        self.assertEqual(report_detail(board)["totals"]["net"], "-831")
        backup = copy_ledger(self.ledger.path, self.home / "backup.sqlite3")
        destination = self.home / "换机目录" / "local" / "restore.sqlite3"
        self.assertFalse(destination.parent.exists())
        restored = copy_ledger(backup, destination)
        restored_ledger = Ledger(restored)
        self.assertEqual(restored_ledger.overview(), board)
        self.assertEqual(restored_ledger.wechat_reply_counts("self"), (6, 0))
        self.assertEqual(restored_ledger.wechat_cursor("self", self.group, self.binding)[0], len(EXAMPLES))
        with self.assertRaises(FileExistsError):
            copy_ledger(backup, restored)

    def test_hong_kong_draw_is_exact_and_does_not_close_macau(self):
        hong_kong = self.ledger.create_period("HK", "26/123", DRAW_DATE)
        row = {"year": "2026", "no": 123, "status": "Result", "drawDate": DRAW_DATE + "+08:00",
               "drawResult": {"drawnNo": NUMBERS[:6], "xDrawnNo": NUMBERS[6]}}
        payload = {"data": {"lotteryDraws": [row, {**row, "no": 124, "status": "Selling"}]}}
        self.assertEqual(parse_hkjc_draw(payload, "2026/123"), (NUMBERS, DRAW_DATE))
        self.assertEqual(parse_hkjc_draw(payload, "26/123"), (NUMBERS, DRAW_DATE))
        with self.assertRaises(RuleError):
            parse_hkjc_draw(payload, "26/124")
        with self.assertRaises(RuleError):
            parse_hkjc_draw(payload, "25/123")
        with patch("tools.draw_sync.fetch_draw", return_value=(NUMBERS, DRAW_DATE, "示例香港源")) as fetch:
            preview = sync_current_draw(self.ledger, "HK")
        fetch.assert_called_once_with("HK", "26/123")
        self.assertIsNone(self.ledger.overview(hong_kong)["draw"])
        self.ledger.confirm_collected_draw(hong_kong, preview["attempt"])
        self.assertEqual(self.ledger.overview(hong_kong)["draw"]["numbers"], NUMBERS)
        with self.assertRaisesRegex(RuleError, "香港期号已存在"):
            self.ledger.create_period("HK", "2026/123", DRAW_DATE)
        self.assertEqual(self.ledger.overview(self.period)["period"]["open"], 1)
        self.assertIsNone(self.ledger.overview(self.period)["draw"])

    def test_two_groups_isolate_rates_receipts_and_image_reports_after_restart(self):
        self.ledger.save_chat("示例群", "group", "Macau", enabled=True, wechat_id=self.binding, reply=True,
                              operator_id="reader-a", rate_editor_id="agent-a", chat_id=self.group)
        second = "fixture-b@chatroom"
        other = "disabled@chatroom"
        group_b = self.ledger.save_chat("示例乙群", "group", "Macau", enabled=True, wechat_id=second, reply=True,
                                       operator_id="reader-b", rate_editor_id="agent-b")
        group_off = self.ledger.save_chat("停用群", "group", "Macau", wechat_id=other, reply=True)
        sender = Mock()
        sender.send.return_value = True

        def poll_groups():
            for room in self.ledger.live_chats():
                poll_conversation(self.client, self.ledger, room, "self", reply=True)

        def send_pending():
            while self.ledger.has_wechat_replies("self"):
                dispatch_one(self.ledger, "self", sender, background=True)
            return [(call.args[1]["wechat_id"], call.kwargs) for call in sender.send.call_args_list]

        poll_groups()
        self.client.append(self.binding, 1, "45各10")
        self.client.append(self.binding, 2, "设置费率", sender="agent-a")
        self.client.append(second, 1, "45各40")
        self.client.append(other, 1, "45各300")
        poll_groups()
        sent = send_pending()
        self.assertEqual(sent[0], (self.binding, {"text": "#1收单 + 10"}))
        sheet = sent[1][1]["text"]
        self.assertIn("\n特码=46\n", sheet)
        self.assertEqual(sent[2], (second, {"text": "#2收单 + 40"}))
        self.client.append(self.binding, 3, sheet.replace("\n特码=46\n", "\n特码=47\n"), sender="agent-a")
        self.client.append(self.binding, 4, "45各20")
        self.ledger = Ledger(self.ledger.path)
        poll_groups()
        poll_groups()
        self.assertEqual(send_pending()[3:], [(self.binding, {"text": "已保存费率"}), (self.binding, {"text": "#3收单 + 20"})])
        self.assertEqual(self.ledger.overview(self.period, group_off)["total"], "0")
        self.ledger.close_period(self.period)
        self.client.append(second, 2, "45各90")
        poll_groups()
        self.assertEqual(len(send_pending()), 5)
        with patch("tools.draw_sync.fetch_macau_draw", return_value=(NUMBERS, DRAW_DATE, "示例双源")):
            preview = sync_current_draw(self.ledger)
        self.ledger.confirm_collected_draw(self.period, preview["attempt"])
        self.client.append(self.binding, 5, "图片总结", sender="reader-a")
        self.client.append(second, 3, "图片总结", sender="reader-b")
        self.client.append(second, 4, "图片总结", sender="reader-a")
        poll_groups()
        poll_groups()

        def render(_directory, board):
            totals = board["settlement"]["total"]
            self.assertEqual(len(list(report_pages(board))), 1)
            return [Path(f"{totals['bet']}-{totals['payout']}.png")]

        with patch("tools.wechat_connector.report_images", side_effect=render):
            images = send_pending()[5:]
        self.assertEqual(images, [(self.binding, {"image": Path("30-1400.png")}),
                                  (second, {"image": Path("40-1840.png")})])
        self.assertEqual(self.ledger.overview(self.period, group_b)["pending"][0]["body"], "45各90")

    def test_dashboard_shows_independent_group_health_and_marks_stale_listener_offline(self):
        second = "status-b@chatroom"
        second_id = self.ledger.save_chat("示例故障群", "group", "Macau", enabled=True, wechat_id=second)
        disabled_id = self.ledger.save_chat("示例停用群", "group", "Macau", wechat_id="status-c@chatroom")
        unbound_id = self.ledger.save_chat("示例手工录入", "friend", "Macau", enabled=True)
        health = ListenerHealth([self.binding, second])
        health.ready()
        health.poll(self.binding, lambda: [])
        health.message(int(time.time()), self.binding)
        with self.assertRaises(OSError):
            health.poll(second, Mock(side_effect=OSError("test read error")))
        publisher = ListenerPublisher(self.ledger.path, health, lambda: True, True)
        publisher._publish(health.snapshot(True) | {"active": True, "reply_enabled": True})
        view = connection_workspace(self.ledger, chat_id=None, state="pending", before=None)
        by_id = {chat["id"]: chat for chat in view["chats"]}
        self.assertTrue(view["listener_active"])
        self.assertEqual(by_id[self.group]["connection"]["state"], "online")
        self.assertIsNotNone(by_id[self.group]["connection"]["message_at"])
        self.assertEqual(by_id[second_id]["connection"]["state"], "read_error")
        self.assertIsNone(by_id[second_id]["connection"]["read_at"])
        self.assertIsNotNone(by_id[second_id]["connection"]["polled_at"])
        self.assertEqual(by_id[disabled_id]["connection"]["state"], "disabled")
        self.assertEqual(by_id[unbound_id]["connection"]["state"], "unbound")
        self.assertTrue(all("wechat_id" not in item for item in by_id.values()))
        self.assertNotEqual(status_file(self.ledger.path), status_file(self.ledger.path.with_suffix(".db")))
        sample = read_listener_status(self.ledger.path)
        with patch("tools.listener_status.time.time", return_value=sample["updated_at"] + 10):
            expired = connection_workspace(self.ledger, chat_id=None, state="pending", before=None)
        self.assertFalse(expired["listener_active"])
        self.assertEqual(next(chat for chat in expired["chats"] if chat["id"] == self.group)["connection"]["state"], "stopped")

    def test_dashboard_explains_when_connector_cannot_see_running_wechat(self):
        health = ListenerHealth([self.binding])
        opener = Mock(side_effect=RuntimeError("未检测到 Weixin.exe，定位信息仅写入日志"))
        with patch.object(wechat_connector, "wechat_process", return_value=(1, 2)), \
                patch.object(wechat_connector.time, "sleep", side_effect=KeyboardInterrupt), \
                self.assertLogs(level="WARNING"), self.assertRaises(KeyboardInterrupt):
            wechat_connector.run_connector(opener, self.ledger, [self.room], False, health)

        publisher = ListenerPublisher(self.ledger.path, health, lambda: True, False)
        publisher._publish(health.snapshot(True) | {"active": True, "reply_enabled": False})
        view = connection_workspace(self.ledger, chat_id=None, state="pending", before=None)
        self.assertEqual(view["listener_problem"], "电脑微信已运行，连接组件无法识别微信进程。")
        self.assertEqual(view["chats"][0]["connection"]["state"], "reconnecting")

        health.ready()
        publisher._publish(health.snapshot(True) | {"active": True, "reply_enabled": False})
        view = connection_workspace(self.ledger, chat_id=None, state="pending", before=None)
        self.assertIsNone(view["listener_problem"])

    def test_connector_journals_received_messages_and_actual_send_outcomes(self):
        activity = WeChatActivity(self.ledger.path)
        poll_conversation(self.client, self.ledger, self.room, "self", reply=True, activity=activity)
        self.client.append(self.binding, 1, "合成普通聊天")
        self.client.append(self.binding, 2, "45各31")
        self.client.append(self.binding, 3, "45各47")
        self.client.append(self.binding, 4, "合成自己的消息", sender="self")
        for _ in range(2):
            poll_conversation(self.client, self.ledger, self.room, "self", reply=True, activity=activity)
        self.ledger.ingest(self.group, "manual:fixture", "手动录入", "45各9")
        sender = Mock()
        sender.send.side_effect = [True, False]
        dispatch_one(self.ledger, "self", sender, background=True, activity=activity)
        dispatch_one(self.ledger, "self", sender, background=True, activity=activity)

        received, _ = activity_page(self.ledger.path, direction="received")
        self.assertEqual([row["preview"] for row in received], ["45各47", "45各31", "合成普通聊天"])
        self.assertEqual(received[0]["participant"], "示例成员")
        sent, _ = activity_page(self.ledger.path, chat_id=self.group, direction="sent")
        self.assertEqual([(row["preview"], row["state"]) for row in sent],
                         [("#2收单 + 47", "unknown"), ("#1收单 + 31", "sent")])
        self.assertEqual(activity_page(self.ledger.path, chat_id=self.group + 1), ([], None))
        with self.ledger.connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='event'").fetchone())

    def test_local_message_log_paginates_and_recovers_interrupted_sends(self):
        activity = WeChatActivity(self.ledger.path)
        for index in range(PAGE_SIZE + 2):
            activity.received(self.room, "合成成员", f"source:{index}", "text", "样" * 300)
        activity.begin_send({"chat_id": self.group, "chat_name": self.room["name"]}, "image", "【图片】报表")
        WeChatActivity(self.ledger.path)
        newest, before = activity_page(self.ledger.path)
        older, next_before = activity_page(self.ledger.path, before=before)
        self.assertEqual((len(newest), len(older), next_before), (PAGE_SIZE, 3, None))
        self.assertEqual((newest[0]["kind"], newest[0]["state"]), ("image", "unknown"))
        self.assertEqual(len(older[0]["preview"]), 240)
        self.assertLess(older[0]["id"], before)

    def test_cutoff_blocks_new_intake_at_boundary_and_keeps_other_region_open(self):
        self.ledger.create_period("HK", "26/123", cutoff="2099-12-31T19:15")
        self.ledger.set_period_cutoff(self.period, "2099-12-31T19:00")
        boundary = int(datetime(2099, 12, 31, 11, tzinfo=timezone.utc).timestamp())
        self.assertEqual(self.ledger.overview(self.period)["period"]["cutoff_at"], boundary)
        with patch("sixcount_ledger.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.fromtimestamp(boundary - 1, timezone.utc)
            self.assertEqual(self.ledger.ingest(self.group, "before", "示例", "45各20")["status"], "posted")
            clock.now.return_value = datetime.fromtimestamp(boundary, timezone.utc)
            self.assertFalse(self.ledger.overview(self.period)["period"]["open"])
            self.assertEqual(self.ledger.ingest(self.group, "cutoff", "示例", "45各30")["status"], "review")
            self.assertEqual(self.ledger.ingest(self.group, "other", "示例", "香港45各30")["status"], "posted")
            with self.assertRaisesRegex(RuleError, "已截止"):
                self.ledger.set_period_cutoff(self.period, "2099-12-31T20:00")
            self.ledger.create_period("Macau", "2099999")
        self.assertEqual(self.ledger.overview(self.period)["total"], "20")

    def test_order_amendment_and_void_preserve_history_and_queued_receipt(self):
        options = {"expected_wechat_id": self.binding, "reply_account": "self"}
        one = self.ledger.ingest(self.group, "one", "示例", "45各20", **options)["id"]
        two = self.ledger.ingest(self.group, "two", "示例", "45各10", **options)["id"]
        self.ledger.update_rates({"std": {"odds": "47", "rebate": "7"}})
        self.ledger.close_period(self.period)
        self.ledger.change_order(one, 0, "amend", "修正金额", "45各25")
        self.ledger.change_order(two, 0, "void", "取消重复订单")
        with self.assertRaisesRegex(RuleError, "已变更"):
            self.ledger.change_order(one, 0, "amend", "过时的表单", "45各30")
        with self.assertRaisesRegex(RuleError, "保留原单"):
            self.ledger.change_order(one, 1, "amend", "误选了地区", "香港45各30")
        self.assertEqual(self.ledger.ingest(self.group, "two", "示例", "45各10", **options)["status"], "void")
        board = self.ledger.overview(self.period)
        order, = board["orders"]
        self.assertEqual((order["body"], order["corrected"], order["items"][0]["odds"]), ("45各20", "45各25", "46"))
        self.assertEqual(board["total"], "25")
        self.assertEqual([row["action"] for row in board["order_changes"]], ["void", "amend"])
        self.assertEqual(board["order_changes"][1]["before_order"], {"text": "45各20", "total": "20"})
        job = self.ledger.claim_wechat_reply("self")
        self.assertEqual(job["content"], f"#{one}收单 + 25")
        self.ledger.finish_wechat_reply(job, "sent")
        self.assertFalse(self.ledger.has_wechat_replies("self"))
        self.ledger.store_draw(self.period, NUMBERS, DRAW_DATE, "示例")
        drawn = self.ledger.overview(self.period)
        self.assertEqual(drawn["settlement"]["total"]["payout"], "1150")
        self.assertFalse(drawn["orders"][0]["editable"])
        with self.assertRaisesRegex(RuleError, "已开奖"):
            self.ledger.change_order(one, 1, "void", "开奖后提交")
