import json
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_draws import fetch_draw, matching_result, parse_macau_html
from sixcount_ledger import Ledger
from tools.demo_data import DRAW_DATE, ISSUE, NUMBERS, seed
from tools.wechat_connector import callback, message_text, resolve_conversation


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
        sent = []
        actual = SimpleNamespace(who="群甲", _wxid="1@chatroom", SendMsg=lambda text: sent.append(text) or True)
        wrong = SimpleNamespace(who="群甲", _wxid="2@chatroom", SendMsg=actual.SendMsg)
        msg = SimpleNamespace(attr="friend", type="text", sender="甲", sender_wxid="operator",
                              create_time=int(time.time()), sort_seq=70, local_id=1, content="operator:\r\n17各12")
        handler = callback(self.ledger, self.ledger.live_chats()[0], msg.create_time, lambda *_: True)
        handler(msg, wrong)
        handler(msg, actual)
        handler(msg, actual)
        self.assertEqual(self.ledger.overview()["total"], "12")
        self.assertEqual(len(sent), 1)
        msg.content, msg.sort_seq, msg.sender_wxid = "other:\n报表", 71, "other"
        handler(msg, actual)
        self.assertEqual(len(sent), 1)
        msg.content, msg.sender_wxid = "operator:\n报表", "operator"
        handler(msg, actual)
        handler(msg, actual)
        self.assertEqual(len(sent), 2)
        self.assertIn("统计金额 12", sent[-1])
        self.ledger.save_chat("群甲", "group", "Macau", wechat_id="1@chatroom", chat_id=room)
        msg.sort_seq = 72
        handler(msg, actual)
        self.assertEqual(len(sent), 2)

    def test_connector_rejects_ambiguous_display_names(self):
        exact = {"username": "1@chatroom", "nick_name": "群甲"}
        near = {"username": "2@chatroom", "nick_name": "群甲2"}
        same = {"username": "3@chatroom", "nick_name": "群甲"}
        self.assertEqual(resolve_conversation(SimpleNamespace(search_contact=lambda _: [near, exact]), "群甲"), "1@chatroom")
        with self.assertRaises(RuleError):
            resolve_conversation(SimpleNamespace(search_contact=lambda _: [same, exact]), "群甲")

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
