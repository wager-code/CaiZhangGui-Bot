import sqlite3
import errno
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tools.wechat_connector import poll_conversation

from engine import RuleError
from sixcount_draws import parse_hkjc_draw
from sixcount_ledger import Ledger
from sixcount_report import report_detail, report_pages
from tools.demo_data import DRAW_DATE, EXAMPLES, ISSUE, NUMBERS
from tools.draw_sync import sync_current_draw
from tools.ledger_backup import copy_ledger
from tools import start_sixcount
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
            sync_current_draw(self.ledger)
            sync_current_draw(self.ledger)
        fetch.assert_called_once_with(ISSUE)
        board = self.ledger.overview()
        self.assertIsNone(board["draw_check"])
        self.assertEqual(board["settlement"]["total"]["net"], "-831")
        self.assertEqual(len(board["risk"]["numbers"]), 49)
        self.assertEqual(len(list(report_pages(board))), 1)
        self.assertEqual(report_detail(board)["totals"]["net"], "-831")
        backup = copy_ledger(self.ledger.path, self.home / "backup.sqlite3")
        restored = copy_ledger(backup, self.home / "restore.sqlite3")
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
            sync_current_draw(self.ledger, "HK")
        fetch.assert_called_once_with("HK", "26/123")
        self.assertEqual(self.ledger.overview(hong_kong)["draw"]["numbers"], NUMBERS)
        with self.assertRaisesRegex(RuleError, "香港期号已存在"):
            self.ledger.create_period("HK", "2026/123", DRAW_DATE)
        self.assertEqual(self.ledger.overview(self.period)["period"]["open"], 1)
        self.assertIsNone(self.ledger.overview(self.period)["draw"])
