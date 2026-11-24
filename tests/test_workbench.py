import json
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_draws import fetch_draw, matching_result, parse_macau_html
from sixcount_ledger import Ledger
from sixcount_report import PAGE_SIZE, report_detail, report_pages
from tools.demo_data import DRAW_DATE, ISSUE, NUMBERS, seed
from tools.wechat_connector import callback, dispatch_one, message_text, resolve_conversation
from tools.wechat_desktop import ForegroundChat


class LedgerTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = Ledger(Path(directory.name) / "test.sqlite3")

    def test_demo_totals_and_draw(self):
        seed(self.ledger)
        board = self.ledger.overview()
        self.assertEqual(board["total"], "749")
        self.assertEqual(board["settlement"]["total"], {"bet": "749", "payout": "1630", "rebate": "30", "net": "-911"})
        self.assertEqual(board["risk"]["worst"], {"number": 7, "amount": "76", "payout": "3572", "net": "-2896"})
        self.assertEqual([line["amount"] for line in reversed(board["settlement"]["lines"]) if line["hit"]], ["10", "20", "20"])
        self.assertFalse(board["period"]["open"])

    def test_image_summary_includes_every_entry_and_ledger_totals(self):
        seed(self.ledger)
        board = self.ledger.overview()
        detail = report_detail(board)
        self.assertEqual(detail["rows"], [(1, "200", ""), (2, "40", "中特 10"), (3, "320", "中特 20"),
                                          (4, "144", ""), (5, "20", "特肖 20"), (6, "25", "")])
        self.assertIn(("中特", "30 × 47 = 1,410"), detail["payouts"])
        self.assertIn(("账本取整差额", "0.04"), detail["rebates"])
        page, = report_pages(board)
        labels = [op[3] for op in page["ops"] if op[0] == "text"]
        self.assertIn("749 − 30 − 1,630 = -911", labels)
        self.assertNotIn("演示成员", labels)

    def test_image_summary_paginates_without_resetting_order_numbers(self):
        room = self.ledger.save_chat("演示会话", "group", "Macau", enabled=True)
        period = self.ledger.create_period("Macau", ISSUE, DRAW_DATE)
        for i in range(PAGE_SIZE + 1):
            self.ledger.ingest(room, f"example:{i}", "演示成员", "17各12")
        self.ledger.store_draw(period, NUMBERS, DRAW_DATE, "样例")
        first, last = report_pages(self.ledger.overview(period, room))
        first_labels = [op[3] for op in first["ops"] if op[0] == "text"]
        last_labels = [op[3] for op in last["ops"] if op[0] == "text"]
        self.assertIn("第 1 / 2 页", first_labels)
        self.assertIn(str(PAGE_SIZE), first_labels)
        self.assertIn("第 2 / 2 页", last_labels)
        self.assertIn(str(PAGE_SIZE + 1), last_labels)
        self.assertNotIn("中奖赔付", first_labels)
        self.assertIn("中奖赔付", last_labels)

    def test_allowlist_repeat_and_rate_snapshot(self):
        club = self.ledger.save_chat("群甲", "group", "Macau", enabled=True, wechat_id="1@chatroom")
        group = self.ledger.save_chat("群乙", "group", "Macau")
        issue = self.ledger.create_period("Macau", ISSUE, DRAW_DATE)
        for chat, binding in [(club, "2@chatroom"), (group, None)]:
            with self.assertRaisesRegex(RuleError, "启用名单"):
                self.ledger.ingest(chat, "A", "甲", "45各10", expected_wechat_id=binding)
        self.ledger.ingest(club, "A", "甲", "45各10", expected_wechat_id="1@chatroom")
        self.assertTrue(self.ledger.ingest(club, "A", "甲", "45各10")["duplicate"])
        with self.assertRaisesRegex(RuleError, "标识冲突"):
            self.ledger.ingest(club, "A", "甲", "45各11")
        self.ledger.update_rates({"std": {"odds": "47", "rebate": "4"}})
        self.ledger.ingest(club, "B", "甲", "45各10")
        self.ledger.store_draw(issue, NUMBERS, DRAW_DATE, "样例")
        board = self.ledger.overview(issue, club)
        self.assertEqual(board["total"], "20")
        self.assertEqual(board["settlement"]["total"]["payout"], "930")
        self.assertEqual(self.ledger.overview(issue, group)["total"], "0")

    def test_review_does_not_partially_post_or_move_to_another_period(self):
        room = self.ledger.save_chat("好友甲", "friend", "Macau", enabled=True)
        old = self.ledger.create_period("Macau", ISSUE)
        pending = self.ledger.ingest(room, "A", "甲", "新澳：07各10\n香港：19各20")
        self.assertEqual(pending["status"], "review")
        self.assertEqual(self.ledger.overview(old)["total"], "0")
        other = self.ledger.ingest(room, "B", "甲", "4612各100")
        self.assertEqual(self.ledger.review(other["id"], "12各100")["amount"], "100")
        self.ledger.close_period(old)
        new = self.ledger.create_period("Macau", "2026328")
        self.assertEqual(self.ledger.review(pending["id"], "07各10")["status"], "review")
        self.assertEqual(self.ledger.overview(new)["total"], "0")

    def test_draw_exact_context_and_conflict(self):
        period = self.ledger.create_period("Macau", ISSUE, DRAW_DATE)
        with self.assertRaisesRegex(RuleError, "不一致"):
            self.ledger.store_draw(period, NUMBERS, DRAW_DATE, "来源 A", expected_issue="2026328")
        self.assertTrue(self.ledger.overview(period)["period"]["open"])
        self.ledger.store_draw(period, NUMBERS, DRAW_DATE, "来源 A")
        self.ledger.store_draw(period, NUMBERS, DRAW_DATE, "来源 B")
        self.assertEqual(self.ledger.overview(period)["draw"]["source"], "来源 A")
        with self.assertRaisesRegex(RuleError, "不同的结果"):
            self.ledger.store_draw(period, NUMBERS[:-1] + [48], DRAW_DATE, "来源 B")

    def test_delayed_wechat_message_does_not_enter_new_period(self):
        chat = self.ledger.save_chat("群甲", "group", "Macau", enabled=True, wechat_id="1@chatroom")
        period = self.ledger.create_period("Macau", ISSUE)
        result = self.ledger.ingest(chat, "late", "甲", "45各20", expected_wechat_id="1@chatroom",
                                    source_time=int(time.time()) - 60)
        self.assertEqual(result["status"], "review")
        self.assertEqual(self.ledger.overview(period)["total"], "0")

    def test_connector_keeps_scope_and_sends_only_once(self):
        room = self.ledger.save_chat("群甲", "group", "Macau", enabled=True, wechat_id="1@chatroom",
                                    reply=True, operator_id="operator")
        self.ledger.create_period("Macau", ISSUE)
        desktop = Mock()
        desktop.current.return_value = None
        desktop.send.return_value = True
        actual = SimpleNamespace(who="群甲", _wxid="1@chatroom")
        wrong = SimpleNamespace(who="群甲", _wxid="2@chatroom")
        msg = SimpleNamespace(attr="friend", type="text", sender="甲", sender_wxid="operator",
                              create_time=int(time.time()), sort_seq=70, local_id=1, content="operator:\r\n17各12")
        handler = callback(self.ledger, self.ledger.live_chats()[0], msg.create_time, reply_account="account")
        handler(msg, wrong)
        handler(msg, actual)
        handler(msg, actual)
        self.assertEqual(self.ledger.overview()["total"], "12")
        self.assertIn("待发送", self.ledger.overview()["orders"][0]["receipt"])
        dispatch_one(self.ledger, "account", desktop)
        desktop.send.assert_not_called()
        desktop.current.return_value = ("群甲", "2@chatroom")
        dispatch_one(self.ledger, "account", desktop)
        desktop.send.assert_not_called()
        desktop.current.return_value = ("群甲", "1@chatroom")
        dispatch_one(self.ledger, "another-account", desktop)
        desktop.send.assert_not_called()
        dispatch_one(self.ledger, "account", desktop)
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_count, 1)
        self.assertEqual(desktop.send.call_args.kwargs["text"], "收单 + 12")
        self.assertEqual(self.ledger.overview()["orders"][0]["receipt"], "回执已确认")
        msg.content, msg.sort_seq, msg.sender_wxid = "other:\n报表", 71, "other"
        handler(msg, actual)
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_count, 1)
        msg.content, msg.sender_wxid = "operator:\n报表", "operator"
        handler(msg, actual)
        handler(msg, actual)
        dispatch_one(self.ledger, "account", desktop)
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_count, 2)
        self.assertIn("统计金额 12", desktop.send.call_args.kwargs["text"])
        self.ledger.save_chat("群甲", "group", "Macau", wechat_id="1@chatroom", chat_id=room)
        msg.sort_seq = 72
        handler(msg, actual)
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_count, 2)

    def test_uncertain_and_interrupted_replies_are_never_resent(self):
        room = self.ledger.save_chat("群甲", "group", "Macau", enabled=True, wechat_id="1@chatroom", reply=True)
        self.ledger.create_period("Macau", ISSUE)
        for source in ("one", "two"):
            self.ledger.ingest(room, source, "演示成员", "17各12", expected_wechat_id="1@chatroom", reply_account="account")
        with self.ledger.connect(write=True) as db:
            db.execute("UPDATE wechat_reply SET content='已入账 #' || message_id || ' · 12' WHERE source_id='one'")
            db.execute("UPDATE wechat_reply SET content='已录入：12' WHERE source_id='two'")
        desktop = Mock()
        desktop.current.return_value = ("群甲", "1@chatroom")
        desktop.send.side_effect = [None, False]
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_count, 1)
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_args_list[0].args[1]["id"], desktop.send.call_args_list[1].args[1]["id"])
        self.assertEqual(desktop.send.call_args.kwargs["text"], "收单 + 12")
        first = desktop.send.call_args.args[1]["id"]
        second = self.ledger.claim_wechat_reply("account", "群甲", "1@chatroom")
        self.assertNotEqual(first, second["id"])
        self.assertEqual(second["content"], "收单 + 12")
        restarted = Ledger(self.ledger.path)
        restarted.recover_wechat_replies("account")
        dispatch_one(restarted, "account", desktop)
        self.assertFalse(restarted.has_wechat_replies("account"))
        self.assertEqual(desktop.send.call_count, 2)

    def test_background_or_nonempty_draft_never_readies_the_sender(self):
        desktop = ForegroundChat.__new__(ForegroundChat)
        desktop.window = Mock()
        desktop.window.GetForegroundWindow.return_value = 123
        desktop.window.IsWindowVisible.return_value = True
        desktop.window.IsIconic.return_value = True
        desktop._account_matches = Mock(return_value=True)
        desktop.driver = Mock()
        desktop.uia = None
        self.assertIsNone(desktop.current())
        desktop.driver.assert_not_called()
        desktop.window.IsIconic.return_value = False
        desktop.window.IsWindowVisible.return_value = False
        self.assertIsNone(desktop.current())
        desktop.driver.assert_not_called()
        desktop.window.IsWindowVisible.return_value = True
        desktop.driver.return_value._read_edit_value.return_value = "正在编辑的草稿"
        self.assertIsNone(desktop.current())
        desktop.driver.return_value._chat_input.return_value.SendKeys.assert_not_called()

    def test_switching_windows_after_paste_never_presses_enter(self):
        desktop = ForegroundChat.__new__(ForegroundChat)
        desktop._foreground = Mock(return_value=123)
        desktop._account_matches = Mock(return_value=True)
        desktop.db = Mock()
        desktop.db.get_messages.return_value = []
        uia = Mock()
        uia.current_chat.return_value = "群甲"
        uia._read_edit_value.return_value = ""
        edit = Mock()

        def lose_focus(*_args, **_kwargs):
            desktop._foreground.return_value = 999

        edit.SendKeys.side_effect = lose_focus
        job = {"chat_name": "群甲", "wechat_id": "1@chatroom"}
        self.assertFalse(desktop.send((123, uia, edit, "群甲", "1@chatroom"), job, text="演示回执"))
        edit.SendKeys.assert_called_once_with("{Ctrl}v", waitTime=0.05)

    def test_connector_rejects_ambiguous_display_names(self):
        exact = {"username": "1@chatroom", "nick_name": "群甲"}
        near = {"username": "2@chatroom", "nick_name": "群甲2"}
        same = {"username": "3@chatroom", "nick_name": "群甲"}
        self.assertEqual(resolve_conversation(SimpleNamespace(search_contact=lambda _: [near, exact]), "群甲"), "1@chatroom")
        with self.assertRaises(RuleError):
            resolve_conversation(SimpleNamespace(search_contact=lambda _: [same, exact]), "群甲")

    def test_image_command_uses_settled_report_for_bound_conversation(self):
        room = self.ledger.save_chat("演示会话", "group", "Macau", enabled=True, wechat_id="1@chatroom",
                                     reply=True, operator_id="operator")
        period = self.ledger.create_period("Macau", ISSUE, DRAW_DATE)
        self.ledger.ingest(room, "sample", "演示成员", "17各12")
        self.ledger.store_draw(period, NUMBERS, DRAW_DATE, "样例")
        desktop = Mock()
        desktop.current.return_value = ("演示会话", "1@chatroom")
        desktop.send.return_value = True
        chat = SimpleNamespace(who="演示会话", _wxid="1@chatroom")
        msg = SimpleNamespace(attr="friend", type="text", sender_wxid="operator", create_time=int(time.time()),
                              sort_seq=1, local_id=2, content="operator:\n图片总结")
        receive = callback(self.ledger, self.ledger.live_chats()[0], msg.create_time, reply_account="account")
        with patch("tools.wechat_connector.report_images", return_value=[Path("example.png")]) as render:
            receive(msg, chat)
            receive(msg, chat)
            render.assert_not_called()
            dispatch_one(self.ledger, "account", desktop)
            render.assert_called_once()
            self.assertEqual(render.call_args.args[1]["settlement"]["total"]["bet"], "12")
        desktop.send.assert_called_once()
        self.assertEqual(desktop.send.call_args.kwargs["image"], Path("example.png"))

    def test_group_sender_prefix_must_match_metadata(self):
        incoming = SimpleNamespace(content="somebody:\n报表", sender_wxid="operator")
        self.assertEqual(message_text(incoming, True), incoming.content)
        incoming.sender_wxid = "somebody"
        self.assertEqual(message_text(incoming, True), "报表")
        self.assertEqual(message_text(incoming, False), incoming.content)


class DrawTests(unittest.TestCase):
    def setUp(self):
        self.html = """<table><tr><td>2026328</td><td>2026-11-24</td><td>未开奖</td></tr>
            <tr><td>2026327</td><td>2026-11-23 21:32:32</td><td>
            <span>21</span><span>狗</span><span>49</span><span>马</span>
            <span>07</span>鼠 <span>41</span>虎 <span>46</span>鸡 <span>36</span>羊 <span>45</span>狗</td></tr></table>"""

    def test_read_exact_row_with_markup(self):
        self.assertEqual(parse_macau_html(self.html, ISSUE), (NUMBERS, DRAW_DATE))
        with self.assertRaises(RuleError):
            parse_macau_html(self.html, "2026326")

    @patch.dict("os.environ", {"SIXCOUNT_MACAU_DRAW_URL": ""})
    @patch("sixcount_draws.read_source")
    def test_two_sources_must_match(self, read_source):
        read_source.side_effect = [(self.html, "example.com"), (self.html, "example.net")]
        self.assertEqual(fetch_draw("Macau", ISSUE)[:2], (NUMBERS, DRAW_DATE))
        read_source.side_effect = [(self.html, "example.com"), (self.html.replace("45", "48"), "example.net")]
        with self.assertRaisesRegex(RuleError, "不一致"):
            fetch_draw("Macau", ISSUE)

    def test_feed_never_substitutes_another_issue_or_region(self):
        data = json.loads('{"region":"Macau","issue":"2026327","date":"2026-11-23","numbers":[21,49,7,41,46,36,45]}')
        self.assertEqual(matching_result(data, "Macau", ISSUE), (NUMBERS, DRAW_DATE))
        with self.assertRaises(RuleError):
            matching_result(data, "OldMacau", ISSUE)


if __name__ == "__main__":
    unittest.main()
