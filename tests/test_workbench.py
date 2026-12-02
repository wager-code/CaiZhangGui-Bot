from collections import Counter
from decimal import Decimal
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

from engine import BLUE, RED, RuleError, settle
from sixcount_draws import fetch_draw, matching_result, parse_macau_html
from sixcount_ledger import Ledger
from sixcount_policy import RATE_TABLE
from sixcount_rates import read_rate_sheet, rate_sheet
from sixcount_report import BALL_COLORS, bet_report_page, report_detail, report_font, report_pages, text_bet_report
from tools.demo_data import DRAW_DATE, ISSUE, NUMBERS, seed
from tools.ledger_backup import copy_ledger
from tools.wechat_background import BackgroundChat, WECHAT_CORE_HASH
from tools.wechat_connector import _text_report_parts, callback, dispatch_one, message_text, resolve_conversation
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
        self.assertEqual(board["settlement"]["total"], {"bet": "749", "payout": "1550", "rebate": "30", "net": "-831"})
        self.assertEqual(board["risk"]["worst"], {"number": 7, "amount": "76", "payout": "3572", "net": "-2896"})
        self.assertEqual([line["amount"] for line in reversed(board["settlement"]["lines"]) if line["hit"]], ["10", "20", "20"])
        self.assertFalse(board["period"]["open"])

    def test_full_play_scenario_matches_settlement_and_keeps_draw_unchanged(self):
        account = self.ledger.save_chat("甲群", "group", "Macau", enabled=True)
        other = self.ledger.save_chat("乙群", "group", "Macau", enabled=True)
        period = self.ledger.create_period("Macau", ISSUE)
        self.ledger.update_rates({"std": {"odds": "47", "rebate": "4"}})
        for room, key, raw in (
            (account, "std", "45各10"),
            (account, "regular", "单平码 21各20"),
            (account, "group", "四连肖 牛猪鼠猴 各25"),
            (other, "other", "07各180"),
        ):
            self.assertEqual(self.ledger.ingest(room, key, "测试成员", raw)["status"], "posted")
        self.ledger.update_rates({"std": {"odds": "46", "rebate": "7"}})
        before = self.ledger.overview(period, account)
        result = self.ledger.scenario_risk(period, account, NUMBERS)
        self.assertEqual((result["chat"], result["orders"]), ("甲群", 3))
        self.assertEqual({row["name"] for row in result["plays"]}, {"特码", "单平码", "四连肖"})
        self.assertEqual(next(row["payout"] for row in result["plays"] if row["name"] == "特码"), "470")
        self.assertEqual(self.ledger.overview(period, account), before)
        self.assertIsNone(before["draw"])

        with self.ledger.connect() as db:
            snapshots = {row["id"]: json.loads(row["config"]) for row in db.execute("SELECT id, config FROM entry")}
        orders = [dict(order, snapshot=snapshots[order["id"]], client_id=(account, "测试成员"))
                  for order in before["orders"]]
        fixed = result["fixed_regular"]
        self.assertEqual({row["special"] for row in fixed["results"]}, set(range(1, 50)) - set(NUMBERS[:6]))
        for row in fixed["results"]:
            expected = settle(orders, NUMBERS[:6] + [row["special"]])["total"]
            self.assertEqual((row["payout"], row["net"]), (expected["payout"], expected["net"]))
        self.assertEqual(result["total"], settle(orders, NUMBERS)["total"])
        global_risk = result["global"]
        self.assertLessEqual(Decimal(global_risk["lower_bound"]), Decimal(global_risk["worst_found"]))
        self.assertLessEqual(Decimal(global_risk["worst_found"]), Decimal(fixed["worst"]["net"]))
        self.assertEqual(global_risk["worst_found"], settle(orders, global_risk["numbers"])["total"]["net"])
        self.assertGreaterEqual(global_risk["evaluated"], 49)
        self.assertEqual(self.ledger.scenario_risk(period, None, NUMBERS)["orders"], 4)
        with self.assertRaises(RuleError):
            self.ledger.scenario_risk(period, account, [1, 2, 3, 4, 5, 6, 6])

    def test_full_play_global_search_can_change_the_fixed_regulars(self):
        room = self.ledger.save_chat("特码群", "group", "Macau", enabled=True)
        other = self.ledger.save_chat("平码群", "group", "Macau", enabled=True)
        period = self.ledger.create_period("Macau", ISSUE)
        self.assertEqual(self.ledger.ingest(room, "std", "测试成员", "01各100")["status"], "posted")
        self.assertEqual(self.ledger.ingest(other, "regular", "测试成员", "单平码 15各20")["status"], "posted")
        numbers = [1, 2, 3, 4, 5, 6, 7]

        special = self.ledger.scenario_risk(period, room, numbers)
        self.assertEqual(special["fixed_regular"]["worst"]["payout"], "0")
        self.assertEqual(special["global"]["numbers"][-1], 1)
        self.assertTrue(special["global"]["proven"])
        regular = self.ledger.scenario_risk(period, other, numbers)
        self.assertEqual(regular["fixed_regular"]["worst"]["payout"], "0")
        self.assertIn(15, regular["global"]["numbers"][:6])
        self.assertGreater(regular["global"]["evaluated"], 49)
        self.assertTrue(regular["global"]["proven"])

    def test_full_play_search_considers_combinations_after_the_first_special_is_exhausted(self):
        room = self.ledger.save_chat("组合群", "group", "Macau", enabled=True)
        period = self.ledger.create_period("Macau", ISSUE)
        for key, raw in (("all", "01到49各10"), ("triple", "三中三 01 07 11各3")):
            self.assertEqual(self.ledger.ingest(room, key, "测试成员", raw)["status"], "posted")
        result = self.ledger.scenario_risk(period, room, [1, 2, 3, 4, 5, 6, 7])
        self.assertTrue(result["global"]["proven"])
        self.assertTrue({1, 7, 11}.issubset(result["global"]["numbers"][:6]))
        self.assertLess(Decimal(result["global"]["worst_found"]), Decimal(result["fixed_regular"]["worst"]["net"]))

    def test_transfer_registration_is_immediate_idempotent_and_reversible(self):
        room = self.ledger.save_chat("甲群", "group", "Macau", enabled=True)
        period = self.ledger.create_period("Macau", ISSUE)
        self.ledger.update_rates({"std": {"odds": "47", "rebate": "4"}})
        received = self.ledger.ingest(room, "demo", "测试成员", "01各100\n02各50")
        entry = self.ledger.overview(period, room)["orders"][0]
        first = [{"position": 1, "percent": "30"},
                 {"position": 2, "amount": "10.5", "odds": "45.5", "rebate": "8.5"}]
        result = self.ledger.register_transfer(entry["id"], 0, "代理甲", first, "first")
        reopened = Ledger(self.ledger.path)
        self.assertEqual(reopened.register_transfer(entry["id"], 0, "代理甲", first, "first"),
                         {"id": result["id"], "duplicate": True})
        history = reopened.transfer_history(entry["id"])
        self.assertEqual((history["allocated"], history["retained"]), ("40.5", "109.5"))
        self.assertEqual([item["available"] for item in history["items"]], ["70", "39.5"])
        lines = history["transfers"][0]["lines"]
        self.assertEqual([(line["amount"], line["odds"], line["rebate"]) for line in lines],
                         [("30", "47", "4"), ("10.5", "45.5", "8.5")])
        self.assertEqual(reopened.overview(period, room)["orders"][0], entry)
        for token, amount in (("second", "70.01"), ("first", "1")):
            with self.assertRaises(RuleError):
                reopened.register_transfer(entry["id"], 0, "代理乙", [{"position": 1, "amount": amount}], token)
        second = reopened.register_transfer(entry["id"], 0, "代理乙", [{"position": 1, "amount": "70"}], "second")
        with self.assertRaisesRegex(RuleError, "生效的飞单"):
            reopened.change_order(received["id"], 0, "amend", "改金额", "01各50")
        reopened.void_transfer(result["id"], "撤销演示")
        self.assertTrue(reopened.void_transfer(result["id"], "撤销演示")["duplicate"])
        self.assertEqual(reopened.transfer_history(entry["id"])["retained"], "80")
        reopened.void_transfer(second["id"], "撤销演示")
        reopened.change_order(received["id"], 0, "amend", "改金额", "01各50")
        history = reopened.transfer_history(entry["id"])
        self.assertEqual((history["retained"], history["revision"]), ("50", 1))
        self.assertEqual([item["void_reason"] for item in history["transfers"]], ["撤销演示", "撤销演示"])
        with self.assertRaisesRegex(RuleError, "原单已变更"):
            reopened.register_transfer(entry["id"], 0, "代理甲", [{"position": 1, "amount": "1"}], "stale")

    def test_retained_risk_uses_outgoing_prices_and_tracks_its_own_worst_draw(self):
        room = self.ledger.save_chat("甲群", "group", "Macau", enabled=True)
        other = self.ledger.save_chat("乙群", "group", "Macau", enabled=True)
        period = self.ledger.create_period("Macau", ISSUE)
        self.assertEqual(self.ledger.ingest(room, "a", "成员甲", "01各100\n02各50")["status"], "posted")
        self.assertEqual(self.ledger.ingest(other, "b", "成员乙", "01各600")["status"], "posted")
        entry = self.ledger.overview(period, room)["orders"][0]
        sent = self.ledger.register_transfer(entry["id"], 0, "接手甲",
            [{"position": 1, "amount": "80", "odds": "47", "rebate": "3"}], "risk")
        self.ledger.update_rates({"std": {"odds": "47", "rebate": "9"}})
        numbers = [3, 4, 5, 6, 7, 8, 1]
        risk = self.ledger.scenario_risk(period, room, numbers)
        self.assertEqual(risk["fixed_regular"]["worst"]["special"], 1)
        retained = risk["retained"]
        self.assertEqual((retained["principal"], retained["transferred"], retained["rebate_recovery"],
                          retained["payout_recovery"], retained["payout"], retained["net"]),
                         ("70", "80", "2.4", "3760", "840", "-773.6"))
        self.assertEqual(retained["fixed_regular"]["worst"]["special"], 2)
        self.assertEqual(retained["global"]["numbers"][-1], 2)
        self.assertEqual(retained["global"]["lower_bound"], "-2233.6")
        self.assertTrue(retained["global"]["proven"])
        self.assertIsNone(self.ledger.scenario_risk(period, other, numbers)["retained"])
        self.ledger.void_transfer(sent["id"], "撤销样例")
        self.assertIsNone(self.ledger.scenario_risk(period, room, numbers)["retained"])

    def test_recipient_statement_keeps_draw_amounts_and_cash_entries_separate(self):
        room = self.ledger.save_chat("对账群", "group", "Macau", enabled=True)
        period = self.ledger.create_period("Macau", ISSUE)
        other_period = self.ledger.create_period("HK", "26/321")
        self.assertEqual(self.ledger.ingest(room, "a", "成员甲", "01各100\n02各50")["status"], "posted")
        entry = self.ledger.overview(period, room)["orders"][0]
        sent = self.ledger.register_transfer(entry["id"], 0, "接手甲",
            [{"position": 1, "amount": "80", "odds": "47", "rebate": "3"}], "statement")
        excluded = self.ledger.register_transfer(entry["id"], 0, "接手甲",
            [{"position": 2, "amount": "20"}], "voided")
        self.ledger.void_transfer(excluded["id"], "分配取消")
        self.ledger.register_transfer(entry["id"], 0, "接手乙",
            [{"position": 2, "amount": "15"}], "other-person")
        self.assertIsNone(self.ledger.recipient_workspace(other_period)["statement"])
        payment = self.ledger.record_recipient_cash(period, "接手甲", "paid", "10", "已实际预付", "payment")
        receipt = self.ledger.record_recipient_cash(period, "接手甲", "received", "150", "已实际收到", "receipt")
        reopened = Ledger(self.ledger.path)
        self.assertTrue(reopened.record_recipient_cash(period, "接手甲", "paid", "10.0",
                                                       "已实际预付", "payment")["duplicate"])
        with self.assertRaises(RuleError):
            reopened.record_recipient_cash(period, "接手甲", "paid", "11", "已实际预付", "payment")
        pending = reopened.recipient_workspace(period, "接手甲")["statement"]
        self.assertEqual((pending["principal"], pending["estimated_rebate"], pending["cash_net"]), ("80", "2.4", "140"))
        self.assertIsNone(pending["payout"])
        self.assertIsNone(pending["outstanding"])
        self.assertEqual([record["id"] for record in pending["transfers"]], [excluded["id"], sent["id"]])
        self.assertEqual(pending["transfers"][0]["void_reason"], "分配取消")
        self.assertEqual(reopened.recipient_workspace(period, "接手乙")["statement"]["principal"], "15")
        reopened.store_draw(period, [3, 4, 5, 6, 7, 8, 1], DRAW_DATE, "合成测试")
        complete = reopened.recipient_workspace(period, "接手甲")["statement"]
        self.assertEqual((complete["payout"], complete["due"], complete["paid"],
                          complete["received"], complete["outstanding"]),
                         ("3760", "3682.4", "10", "150", "3542.4"))
        reopened.void_recipient_cash(receipt["id"], "误登记收款")
        self.assertTrue(reopened.void_recipient_cash(receipt["id"], "误登记收款")["duplicate"])
        corrected = reopened.recipient_workspace(period, "接手甲")["statement"]
        self.assertEqual((corrected["outstanding"], corrected["received"]), ("3692.4", "0"))
        self.assertEqual(corrected["payments"][0]["void_reason"], "误登记收款")
        self.assertEqual(corrected["payments"][1]["id"], payment["id"])
        snapshot = copy_ledger(self.ledger.path, self.ledger.path.with_name("backup.sqlite3"))
        restored = Ledger(copy_ledger(snapshot, snapshot.with_name("restored.sqlite3")))
        self.assertEqual(restored.recipient_workspace(period, "接手甲"), reopened.recipient_workspace(period, "接手甲"))

    def test_image_summary_includes_every_entry_and_ledger_totals(self):
        seed(self.ledger)
        board = self.ledger.overview()
        detail = report_detail(board)
        self.assertEqual(detail["rows"], [(1, "200", ""), (2, "40", "中特 10"), (3, "320", "中特 20"),
                                          (4, "144", ""), (5, "20", "平码 20"), (6, "25", "")])
        self.assertIn(("中特", "30 × 47 = 1,410.00"), detail["payouts"])
        self.assertIn(("特码返水", "28.16"), detail["rebates"])
        self.assertIn(("账本取整差额", "0.04"), detail["rebates"])
        page, = report_pages(board)
        labels = [op[3] for op in page["ops"] if op[0] == "text"]
        self.assertEqual(board["draw"]["waves"], list("绿绿红蓝红蓝红"))
        self.assertTrue(all(f"{number:02d}" in labels for number in NUMBERS))
        self.assertIn("749.00 − 30.00 − 1,550.00 = -831.00", labels)
        self.assertNotIn("演示成员", labels)

    def test_image_summary_paginates_without_resetting_order_numbers(self):
        room = self.ledger.save_chat("演示会话", "group", "Macau", enabled=True)
        other = self.ledger.save_chat("分页演示会话", "group", "Macau", enabled=True)
        period = self.ledger.create_period("Macau", ISSUE, DRAW_DATE)
        for i in range(100):
            self.ledger.ingest(room, f"example:{i}", "演示成员", "17各12")
        self.ledger.ingest(other, "overflow", "演示成员", "17各12")
        self.ledger.store_draw(period, NUMBERS, DRAW_DATE, "样例")

        def check_page(page, start, stop, total, columns, last):
            text_ops = [op for op in page["ops"] if op[0] == "text"]
            labels = [op[3] for op in text_ops]
            page_range = f"{start}–{stop}" if start != stop else str(start)
            self.assertIn(f"第 {page_range} 笔 · 共 {total} 笔", labels)
            sequence_x = {op[1] for op in text_ops if op[3] == "序号"}
            self.assertEqual(len(sequence_x), columns)
            header_y = next(op[2] for op in text_ops if op[3] == "序号")
            self.assertEqual([int(op[3]) for op in text_ops if op[1] in sequence_x and op[2] > header_y
                              and op[3].isdigit()], list(range(start, stop + 1)))
            self.assertTrue({"本期统计", "返水", "赔付", "结算净额"} <= {op[3] for op in text_ops if op[2] < header_y})
            self.assertEqual("中奖赔付" in labels, last)
            return labels

        pages = list(report_pages(self.ledger.overview(period, room)))
        self.assertEqual(len(pages), 1, "100 笔须放在一张双列结算图")
        check_page(pages[0], 1, 100, 100, columns=2, last=True)

        pages = list(report_pages(self.ledger.overview(period)))
        self.assertEqual(len(pages), 2)
        self.assertIn("第 1 / 2 页", check_page(pages[0], 1, 100, 101, columns=2, last=False))
        self.assertIn("第 2 / 2 页", check_page(pages[1], 101, 101, 101, columns=1, last=True))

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
        self.assertEqual(desktop.send.call_args.kwargs["text"], "#1收单 + 12")
        self.assertEqual(self.ledger.overview()["orders"][0]["receipt"], "回执已确认")
        msg.content, msg.sort_seq, msg.sender_wxid = "other:\n报表", 71, "other"
        handler(msg, actual)
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_count, 1)
        msg.content, msg.sender_wxid = "operator:\n报表", "operator"
        handler(msg, actual)
        handler(msg, actual)
        dispatch_one(self.ledger, "account", desktop)
        report_calls = desktop.send.call_args_list[1:]
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_count, 1 + len(report_calls))
        report_text = "\n".join(call.kwargs["text"] for call in report_calls)
        self.assertIn("=====总计：12=====", report_text)
        self.assertEqual([line for line in report_text.splitlines() if line[:2].isdigit()], ["17各12   -540"])
        self.ledger.save_chat("群甲", "group", "Macau", wechat_id="1@chatroom", chat_id=room)
        msg.sort_seq = 72
        handler(msg, actual)
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_count, 1 + len(report_calls))

    def test_uncertain_and_interrupted_replies_are_never_resent(self):
        room = self.ledger.save_chat("群甲", "group", "Macau", enabled=True, wechat_id="1@chatroom", reply=True)
        self.ledger.create_period("Macau", ISSUE)
        for source in ("one", "two"):
            self.ledger.ingest(room, source, "演示成员", "17各12", expected_wechat_id="1@chatroom", reply_account="account")
        with self.ledger.connect(write=True) as db:
            db.execute("UPDATE wechat_reply SET content='已入账 #' || message_id || ' · 12' WHERE source_id='one'")
            db.execute("UPDATE wechat_reply SET content='已录入：12' WHERE source_id='two'")
            db.execute("UPDATE message SET receipt='待发送 · 请打开对应微信会话'")
        self.assertTrue(all(order["receipt"] == "回执待发送" for order in self.ledger.overview()["orders"]))
        desktop = Mock()
        desktop.current.return_value = ("群甲", "1@chatroom")
        desktop.send.side_effect = [None, False]
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_count, 1)
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_args_list[0].args[1]["id"], desktop.send.call_args_list[1].args[1]["id"])
        self.assertEqual(desktop.send.call_args.kwargs["text"], "#1收单 + 12")
        first = desktop.send.call_args.args[1]["id"]
        second = self.ledger.claim_wechat_reply("account", "群甲", "1@chatroom")
        self.assertNotEqual(first, second["id"])
        self.assertEqual(second["content"], "#2收单 + 12")
        restarted = Ledger(self.ledger.path)
        restarted.recover_wechat_replies("account")
        dispatch_one(restarted, "account", desktop)
        self.assertFalse(restarted.has_wechat_replies("account"))
        self.assertTrue(all(order["receipt"] == "回执待核对" for order in restarted.overview()["orders"]))
        self.assertEqual(desktop.send.call_count, 2)

    def test_background_dispatch_skips_disabled_rooms_and_requires_a_confirmed_send(self):
        disabled = self.ledger.save_chat("停用群", "group", "Macau", enabled=True,
                                         wechat_id="1@chatroom", reply=True)
        allowed = self.ledger.save_chat("接收群", "group", "Macau", enabled=True,
                                        wechat_id="2@chatroom", reply=True)
        self.ledger.create_period("Macau", ISSUE)
        for room, address, event, account in ((disabled, "1@chatroom", "disabled", "account"),
                                               (allowed, "2@chatroom", "other", "other-account"),
                                               (allowed, "2@chatroom", "allowed", "account"),
                                               (allowed, "2@chatroom", "uncertain", "account")):
            self.ledger.ingest(room, event, "演示成员", "17各12", expected_wechat_id=address, reply_account=account)
        self.ledger.save_chat("停用群", "group", "Macau", wechat_id="1@chatroom", chat_id=disabled)

        sdk, db = Mock(), Mock()
        process = (100, 200)
        sender = BackgroundChat(sdk, db, "account", process, self.ledger.path.parent,
                                process_lookup=Mock(return_value=process))
        session = sender.client.session.return_value
        session.status.return_value = SimpleNamespace(state="connected")
        build = SimpleNamespace(recognized=True, version="4.2.0.53", sha256="unexpected")
        sender.client.discover.return_value = [SimpleNamespace(pid=200, account=SimpleNamespace(wxid="account"),
                                                               build=build, bridge_supported=True)]
        dispatch_one(self.ledger, "account", sender, background=True)
        sender.client.session.assert_not_called()
        self.assertEqual(self.ledger.wechat_reply_counts("account"), (2, 0))

        build.sha256 = WECHAT_CORE_HASH
        sender.retry_at = 0
        db.get_messages.side_effect = OSError("synthetic client not ready")
        dispatch_one(self.ledger, "account", sender, background=True)
        session.send_text.assert_not_called()
        self.assertEqual(self.ledger.wechat_reply_counts("account"), (2, 0))
        saved = {"local_id": 1, "shard": "first", "sender_username": "account",
                 "type": "文本", "content": "account:\r\n#3收单 + 12"}
        db.get_messages.side_effect = [[], [saved], [saved]]
        db.get_message_row.return_value = {"server_id": 10}
        session.send_text.side_effect = [SimpleNamespace(state=sdk.SendState.COMPLETED, native_message_id="10"),
                                         SimpleNamespace(state="unknown")]
        for _ in range(3):
            dispatch_one(self.ledger, "account", sender, background=True)
        session.connect.assert_called_once_with(timeout=15, allow_unverified=False, receive=False)
        db.get_message_row.assert_called_once_with("2@chatroom", 1, local_type=1, shard="first")
        self.assertEqual([call.args for call in session.send_text.call_args_list],
                         [("2@chatroom", "#3收单 + 12"), ("2@chatroom", "#4收单 + 12")])
        self.assertEqual(self.ledger.wechat_reply_counts("account"), (0, 1))
        self.assertTrue(self.ledger.has_wechat_replies("other-account"))
        session.status.return_value = SimpleNamespace(state="failed")
        self.assertEqual(sender.status, "后台发待恢复")
        sender.close()
        session.close.assert_called_once_with(timeout=15)

    def test_late_confirmation_updates_the_existing_reply_without_resubmitting(self):
        address = "1@chatroom"
        room = self.ledger.save_chat("群甲", "group", "Macau", enabled=True, wechat_id=address, reply=True)
        self.ledger.create_period("Macau", ISSUE)
        self.ledger.ingest(room, "first", "示例成员", "17各12", expected_wechat_id=address, reply_account="account")
        job = self.ledger.claim_wechat_reply("account")
        self.ledger.finish_wechat_reply(job, "unknown")
        sdk, db = Mock(), Mock()
        sender = BackgroundChat(sdk, db, "account", (100, 200), self.ledger.path.parent)
        sender.pending_text[address, job["content"]] = (job, set(), None, time.monotonic() + 60)
        db.get_messages.return_value = [{"local_id": 2, "shard": "first", "sender_username": "account",
                                         "type": "文本", "content": job["content"]}]
        db.get_message_row.side_effect = [{"server_id": 0}, {"server_id": 10}]
        sender.reconcile_text(self.ledger)
        self.assertEqual(self.ledger.wechat_reply_counts("account"), (0, 1))
        sender.reconcile_text(self.ledger)
        self.assertEqual(self.ledger.wechat_reply_counts("account"), (0, 0))
        self.assertEqual(self.ledger.overview()["orders"][0]["receipt"], "回执已确认")
        sender.client.session.assert_not_called()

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

    def test_reply_review_preserves_audit_and_ignores_confirmation_from_an_old_attempt(self):
        address = "retry@chatroom"
        room = self.ledger.save_chat("回执示例", "group", "Macau", enabled=True, wechat_id=address, reply=True)
        period = self.ledger.create_period("Macau", ISSUE)
        result = self.ledger.ingest(room, "wechat:1:1", "示例", "45各12", expected_wechat_id=address,
                                    reply_account="account")
        first = self.ledger.claim_wechat_reply("account")
        self.assertEqual(first["content"], f"#{result['id']}收单 + 12")
        self.ledger.finish_wechat_reply(first, "unknown", problem="模拟不确定")
        pending = self.ledger.reply_workspace()
        self.assertEqual(pending["chats"][0]["counts"], {"unknown": 1})
        self.assertEqual(pending["replies"][0]["problem"], "模拟不确定")
        with self.assertRaisesRegex(RuleError, "先核实"):
            self.ledger.review_reply(first["id"], "unknown", first["attempt"], "retry", "未见回执", False)
        self.ledger.change_order(result["id"], 0, "amend", "核对原单", "45各15")
        self.ledger.review_reply(first["id"], "unknown", first["attempt"], "retry", "原群确认未收到", True)
        second = self.ledger.claim_wechat_reply("account")
        self.assertEqual(second["attempt"], first["attempt"] + 1)
        self.assertEqual(second["content"], f"#{result['id']}收单 + 15")
        self.ledger.finish_wechat_reply(second, "unknown")
        self.ledger.finish_wechat_reply(first, "sent", previous="unknown")
        self.assertEqual(self.ledger.reply_workspace()["replies"][0]["state"], "unknown")
        with self.assertRaisesRegex(RuleError, "已变更"):
            self.ledger.review_reply(first["id"], "unknown", first["attempt"], "confirm", "过时核对", True)
        self.ledger.review_reply(second["id"], "unknown", second["attempt"], "confirm", "已在原群看到", False)
        confirmed, = self.ledger.reply_workspace(state="sent")["replies"]
        self.assertEqual([record["action"] for record in confirmed["actions"]], ["confirm", "retry"])
        self.assertEqual(self.ledger.overview(period)["total"], "15")
        self.assertFalse(self.ledger.has_wechat_replies("account"))
        self.ledger.ingest(room, "wechat:2:2", "示例", "45各21", expected_wechat_id=address, reply_account="account")
        delayed = self.ledger.claim_wechat_reply("account")
        self.ledger.finish_wechat_reply(delayed, "unknown")
        self.ledger.review_reply(delayed["id"], "unknown", delayed["attempt"], "retry", "原群暂未看到", True)
        self.ledger.finish_wechat_reply(delayed, "sent", previous="unknown")
        self.assertFalse(self.ledger.has_wechat_replies("account"))

    def test_reply_retry_rechecks_scope_and_cannot_resend_cancelled_order(self):
        address = "void@chatroom"
        room = self.ledger.save_chat("撤单示例", "group", "Macau", enabled=True, wechat_id=address, reply=True)
        self.ledger.create_period("Macau", ISSUE)
        order = self.ledger.ingest(room, "wechat:1:1", "示例", "45各12", expected_wechat_id=address,
                                   reply_account="account")
        active = self.ledger.claim_wechat_reply("account")
        with self.assertRaises(RuleError):
            self.ledger.review_reply(active["id"], "sending", active["attempt"], "cancel", "仍在发送", False)
        self.ledger.finish_wechat_reply(active, "unknown")
        self.ledger.change_order(order["id"], 0, "void", "撤销误记")
        with self.assertRaisesRegex(RuleError, "状态已经变更"):
            self.ledger.review_reply(active["id"], "unknown", active["attempt"], "retry", "已确认未发", True)
        self.ledger.review_reply(active["id"], "unknown", active["attempt"], "cancel", "订单已撤", False)
        cancelled, = self.ledger.reply_workspace(state="cancelled")["replies"]
        self.assertEqual(cancelled["actions"][0]["reason"], "订单已撤")
        self.assertFalse(self.ledger.has_wechat_replies("account"))

    def test_search_and_group_lookup_keep_order_details_inside_the_originating_group(self):
        name, address = "查单示例甲", "lookup-a@chatroom"
        room = self.ledger.save_chat(name, "group", "Macau", enabled=True, wechat_id=address, reply=True,
                                     operator_id="reader")
        other = self.ledger.save_chat("查单示例乙", "group", "Macau", enabled=True, wechat_id="lookup-b@chatroom",
                                      reply=True, operator_id="other")
        self.ledger.create_period("Macau", ISSUE)
        first = self.ledger.ingest(room, "one", "示例甲", "45各12")["id"]
        second = self.ledger.ingest(other, "two", "示例乙", "49各31")["id"]
        self.ledger.change_order(first, 0, "amend", "示例修正", "45各17")
        self.assertEqual(self.ledger.search_orders(chat_id=room, text=f"#{second}")["orders"], [])
        searched, = self.ledger.search_orders(text="45各17", status="posted")["orders"]
        self.assertEqual(searched["body"], "45各12")
        self.assertEqual(searched["scopes"][0]["amount"], "17")

        received = int(time.time())
        receive = callback(self.ledger, self.ledger.chat_binding(room, address), received, reply_account="account")
        chat = SimpleNamespace(who=name, _wxid=address)

        def query(text, sender, seq):
            receive(SimpleNamespace(attr="friend", type="text", sender_wxid=sender, create_time=received,
                                    sort_seq=seq, local_id=seq, content=text), chat)

        query("查单", "普通成员", 1)
        self.assertFalse(self.ledger.has_wechat_replies("account"))
        query(f"查单 #{second}", "reader", 2)
        query("查单", "reader", 3)
        query("查单", "reader", 3)
        desktop = Mock()
        desktop.current.return_value = (name, address)
        desktop.send.return_value = True
        for _ in range(3):
            dispatch_one(self.ledger, "account", desktop)
        missing, found = [call.kwargs["text"] for call in desktop.send.call_args_list]
        self.assertIn("本会话找不到", missing)
        self.assertNotIn("49各31", missing)
        self.assertIn(f"查单 #{first} · 已入账", found)
        self.assertIn("原文 45各12", found)
        self.assertIn("修正后 45各17", found)
        query("查单", "reader", 4)
        self.ledger.save_chat(name, "group", "Macau", enabled=True, wechat_id=address, reply=True,
                              operator_id="新查询人", chat_id=room)
        dispatch_one(self.ledger, "account", desktop)
        self.assertEqual(desktop.send.call_count, 2)

    def test_report_font_uses_configured_server_files_and_falls_back_to_regular(self):
        report_font.cache_clear()
        self.addCleanup(report_font.cache_clear)
        regular = self.ledger.path.parent / "报表 字体.ttf"
        bold = self.ledger.path.parent / "粗体 字体.ttf"
        regular.write_bytes(b"regular fixture")
        bold.write_bytes(b"bold fixture")
        with patch("sixcount_report.environ", {"SIXCOUNT_REPORT_FONT": str(regular),
                                               "SIXCOUNT_REPORT_BOLD_FONT": str(bold)}), patch(
            "PIL.ImageFont.truetype", side_effect=lambda font, size: (font.read(), size)
        ):
            self.assertEqual(report_font(25), (b"regular fixture", 25))
            self.assertEqual(report_font(25, bold=True), (b"bold fixture", 25))
        with patch("sixcount_report.environ", {"SIXCOUNT_REPORT_FONT": str(regular)}), patch(
            "PIL.ImageFont.truetype", side_effect=lambda font, size: (font.read(), size)
        ):
            self.assertEqual(report_font(26, bold=True), (b"regular fixture", 26))
        with patch("sixcount_report.environ", {"SIXCOUNT_REPORT_FONT": str(regular.with_name("missing.ttf"))}):
            with self.assertRaisesRegex(OSError, "无法读取配置的中文报表字体"):
                report_font(27)

    def test_bet_report_shows_all_numbers_and_totals_in_one_high_resolution_image(self):
        room = self.ledger.save_chat("演示群", "group", "Macau", enabled=True)
        period = self.ledger.create_period("Macau", ISSUE, DRAW_DATE)
        for number in range(1, 50):
            self.ledger.ingest(room, str(number), "演示成员", f"{number:02d}各12000000")
        self.ledger.ingest(room, "group", "演示成员", "三连肖 牛猪鼠各25")
        preview = self.ledger.overview(period, room)
        self.assertEqual(preview["rebate_total"], "23520001")
        provisional = bet_report_page(preview)
        self.assertEqual(provisional["width"], 1620)
        labels = [operation[3] for operation in provisional["ops"] if operation[0] == "text"]
        self.assertIn("待开奖", labels)
        first_number = next(op for op in provisional["ops"] if op[0] == "text" and op[3] == "01")
        number_column = [op for op in provisional["ops"] if op[0] == "text" and op[1] == first_number[1]
                         and len(op[3]) == 2 and op[3].isascii() and op[3].isdecimal()]
        self.assertEqual([op[3] for op in number_column], [f"{n:02d}" for n in range(1, 50)])
        balls = [op for op in provisional["ops"] if op[0] == "box" and op[7] in BALL_COLORS.values()]
        self.assertEqual(len(balls), 49)
        for number, (ball, text) in enumerate(zip(balls, number_column), 1):
            _, left, top, width, height, _, radius, color = ball
            expected = "红" if number in RED else "蓝" if number in BLUE else "绿"
            self.assertEqual(color, BALL_COLORS[expected])
            self.assertEqual(text[5], color)
            animal, = [op for op in provisional["ops"] if op[0] == "text" and op[2] == text[2]
                       and op[3] == preview["zodiac_cycle"][(number - 1) % 12]]
            self.assertEqual(animal[5], color)
            self.assertTrue(left < text[1] < left + width and top < text[2] < top + height)
            self.assertLessEqual(abs(width - 2 * radius), 1)
        self.assertIn("三连肖 · 牛、猪、鼠", labels)
        self.assertIn("588,000,025", labels)
        self.assertIn("23,520,001", labels)
        self.assertNotIn("588,000,025.00", labels)
        self.ledger.store_draw(period, NUMBERS, DRAW_DATE, "测试来源")
        data = self.ledger.overview(period, room)
        title, lines = text_bet_report(data)
        self.assertEqual(title, "【当前已录入新澳开奖：21.49.07.41.46.36.45（特45/狗）】")
        self.assertEqual(data["rebate_total"], data["settlement"]["total"]["rebate"])
        self.assertTrue(any("来源：测试来源" in line for line in lines))
        parts = _text_report_parts(title, lines)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part.encode("utf-8")) <= 1023 for part in parts))
        self.assertEqual(lines[:4], ["来源：测试来源", "注意：总结将按以上号码结算", "", "当前统计："])
        self.assertIn("【新澳特】小计：588000000", lines)
        self.assertIn("牛猪鼠=25", lines)
        self.assertIn("【新澳三连肖】小计：25", lines)
        self.assertEqual(lines[-4:], ["【新澳】合计：588000025", "", "=====总计：588000025=====", "【回水：23520001】"])
        risk_lines = [line for line in lines if line[:2].isdigit()]
        self.assertEqual(risk_lines, [f"{number:02d}各12000000   +12480000" for number in range(1, 50)])
        drawn = bet_report_page(data)
        colors = {operation[5] for operation in drawn["ops"] if operation[0] == "box"}
        self.assertTrue({"#b4353b", "#2b65a5", "#24734f"} <= colors)

    def test_picture_bet_report_ranks_by_net_and_rounds_only_displayed_amounts(self):
        self.ledger.update_rates({}, cycle="鼠牛虎兔龙蛇马羊猴鸡狗猪")
        room = self.ledger.save_chat("演示群", "group", "Macau", enabled=True)
        period = self.ledger.create_period("Macau", ISSUE, DRAW_DATE)
        for source, body in (("one", "47倍06各100"), ("two", "46倍07各101")):
            self.assertEqual(self.ledger.ingest(room, source, "演示成员", body)["status"], "posted")
        self.ledger.update_rates({}, cycle="猪狗鸡猴羊马蛇龙兔虎牛鼠")
        board = self.ledger.overview(period, room)

        def picture_rows():
            ops = [op for op in bet_report_page(board)["ops"] if op[0] == "text"]
            number_x = next(op[1] for op in ops if op[3] == "06" and op[3].isascii())
            return [[(op[3], op[5]) for op in ops if op[2] == mark[2]]
                    for mark in ops if mark[1] == number_x and len(mark[3]) == 2 and mark[3].isdigit()]

        rows = picture_rows()
        self.assertEqual(len(rows), 49)
        self.assertEqual([row[0][0] for row in rows[:3]], ["06", "07", "01"])
        self.assertEqual(rows[0][1][0], "蛇")
        self.assertEqual(rows[1][1][0], "马")
        self.assertEqual(rows[0][-1], ("亏  -4,507", "#a0272b"))
        self.assertEqual(rows[-1][-1], ("盈  +193", "#22654a"))
        board["risk"]["numbers"][5].update(amount="100.49", payout="4700.5", net="-4507.41")
        board["risk"]["numbers"][6]["net"] = "-4507.49"
        rows = picture_rows()
        self.assertEqual([row[0][0] for row in rows[:2]], ["07", "06"])
        self.assertEqual([label for label, _ in rows[1][2:]], ["100", "4,701", "亏  -4,507"])

    def test_picture_bet_report_command_sends_one_image_before_draw(self):
        room = self.ledger.save_chat("演示群", "group", "Macau", enabled=True, wechat_id="1@chatroom",
                                     reply=True, operator_id="operator")
        period = self.ledger.create_period("Macau", ISSUE, DRAW_DATE)
        self.ledger.ingest(room, "sample", "演示成员", "45各12")
        receiver_time = int(time.time())
        receive = callback(self.ledger, self.ledger.live_chats()[0], receiver_time, reply_account="account")
        chat = SimpleNamespace(who="演示群", _wxid="1@chatroom")
        msg = SimpleNamespace(attr="friend", type="text", sender_wxid="operator", create_time=receiver_time,
                              sort_seq=1, local_id=2, content="operator:\n图片报表")
        receive(msg, chat)
        receive(msg, chat)
        desktop = Mock()
        desktop.current.return_value = ("演示群", "1@chatroom")
        desktop.send.return_value = True
        with patch("tools.wechat_connector.bet_report_image", return_value=Path("one.png")) as render:
            dispatch_one(self.ledger, "account", desktop)
            dispatch_one(self.ledger, "account", desktop)
            render.assert_called_once()
            board = render.call_args.args[1]
            self.assertEqual(board["period"]["id"], period)
            self.assertIsNone(board["draw"])
            self.assertEqual(board["total"], "12")
            title, lines = text_bet_report(board)
            self.assertEqual(title, "【新澳待开奖】")
            risk_lines = [line for line in lines if line[:2].isdigit()]
            self.assertEqual(risk_lines, ["45各12   -540"])
        desktop.send.assert_called_once()
        self.assertEqual(desktop.send.call_args.kwargs, {"image": Path("one.png")})

    def test_group_sender_prefix_must_match_metadata(self):
        incoming = SimpleNamespace(content="somebody:\n报表", sender_wxid="operator")
        self.assertEqual(message_text(incoming, True), incoming.content)
        incoming.sender_wxid = "somebody"
        self.assertEqual(message_text(incoming, True), "报表")
        self.assertEqual(message_text(incoming, False), incoming.content)

    def test_group_agent_can_return_edited_template_and_only_change_future_orders(self):
        a = "rates-a@chatroom"
        b = "rates-b@chatroom"
        group_a = self.ledger.save_chat("甲群", "group", "Macau", enabled=True, wechat_id=a, reply=True,
                                        operator_id="reader", rate_editor_id="agent")
        group_b = self.ledger.save_chat("乙群", "group", "Macau", enabled=True, wechat_id=b, reply=True,
                                        rate_editor_id="agent")
        period = self.ledger.create_period("Macau", ISSUE)
        now = int(time.time())
        targets = {addr: (SimpleNamespace(who=name, _wxid=addr), callback(
            self.ledger, self.ledger.chat_binding(room, addr), now, reply_account="self"))
            for addr, room, name in ((a, group_a, "甲群"), (b, group_b, "乙群"))}
        sender = Mock()
        sender.send.return_value = True

        def receive(addr, actor, seq, text):
            chat, receive_message = targets[addr]
            receive_message(SimpleNamespace(attr="friend", type="text", sender=actor, sender_wxid=actor,
                                            content=f"{actor}:\r\n{text}", create_time=now,
                                            local_id=seq, sort_seq=seq), chat)

        def reply_for(address):
            dispatch_one(self.ledger, "self", sender, background=True)
            call = sender.send.call_args
            self.assertEqual(call.args[1]["wechat_id"], address)
            return call.kwargs["text"]

        self.ledger.ingest(group_a, "before", "样例", "17各12")
        receive(a, "reader", 1, "设置费率")
        self.assertFalse(self.ledger.has_wechat_replies("self"))
        receive(a, "agent", 2, "设置费率")
        template = reply_for(a)
        self.assertLessEqual(len(template.encode("utf-8")), 1023)
        edited = template.replace("\n特码=46\n", "\n特码=47/5%\n")
        self.assertNotEqual(template, edited)
        self.assertIn("\n红波=", template)
        receive(a, "reader", 3, edited)
        self.assertFalse(self.ledger.has_wechat_replies("self"))

        receive(b, "agent", 4, edited)
        self.assertIn("请发送「设置费率」", reply_for(b))
        receive(a, "agent", 5, "\n".join(edited.splitlines()[:-1]))
        self.assertIn("缺少玩法", reply_for(a))
        receive(a, "agent", 6, edited.replace("特码=47/", "特码=48/", 1))
        self.assertIn("只能是 46 或 47", reply_for(a))
        receive(a, "agent", 7, edited.replace("\n", "\r\n"))
        receive(a, "agent", 7, edited.replace("\n", "\r\n"))
        self.assertEqual(reply_for(a), "已保存费率")
        self.assertFalse(self.ledger.has_wechat_replies("self"))
        receive(a, "agent", 8, edited)
        self.assertIn("已更新", reply_for(a))

        self.ledger.ingest(group_a, "after", "样例", "17各12")
        self.ledger.ingest(group_b, "other", "样例", "17各12")
        a_items = [order["items"][0] for order in self.ledger.overview(period, group_a)["orders"]]
        b_items = [order["items"][0] for order in self.ledger.overview(period, group_b)["orders"]]
        self.assertEqual([(item["odds"], item["rebate"]) for item in a_items], [("47", "5"), ("46", "4")])
        self.assertEqual([(item["odds"], item["rebate"]) for item in b_items], [("46", "4")])
        rates_a = self.ledger.chat_rates(group_a)
        rates_b = self.ledger.chat_rates(group_b)
        self.assertEqual((rates_a["name"], rates_a["source"]), ("甲群", "本群费率"))
        self.assertEqual((rates_b["name"], rates_b["source"]), ("乙群", "全局默认费率"))
        self.assertIsNotNone(rates_a["updated_at"])
        self.assertIsNone(rates_b["updated_at"])
        for rates, odds, rebate in ((rates_a, "47", "5"), (rates_b, "46", "4")):
            standard = next(rate for rate in rates["rates"] if rate["id"] == "std")
            self.assertEqual((standard["odds"], Decimal(standard["rebate"])), (odds, Decimal(rebate)))

        receive(a, "agent", 9, "设置费率")
        confirmed = reply_for(a)
        self.assertIn("\n特码=47/0.05\n", confirmed)
        receive(a, "agent", 10, confirmed.replace("统一水位=*", "统一水位=0.03"))
        self.assertEqual(reply_for(a), "已保存费率")
        receive(a, "agent", 11, "设置费率")
        self.ledger.save_chat("甲群", "group", "Macau", enabled=True, wechat_id=a, reply=True,
                              rate_editor_id="replacement", chat_id=group_a)
        self.assertFalse(self.ledger.has_wechat_replies("self"))
        receive(a, "replacement", 12, "设置费率")
        latest = reply_for(a)
        self.assertIn("默认水位=0.03", latest)
        self.assertIn("\n特码=47\n", latest)

    def test_group_template_preserves_unusually_long_rates_in_one_message(self):
        price = "46.12345678901234567890123456789"
        rebate = "4.12345678901234567890123456789"
        rates = {key: {"odds": price if key != "std" else "46", "rebate": rebate} for key in RATE_TABLE}
        self.ledger.update_rates(rates)
        with self.ledger.connect() as db:
            config = self.ledger._config(db)
        template = rate_sheet(config, "rates@chatroom")
        self.assertLessEqual(len(template.encode("utf-8")), 1023)
        self.assertIn("=*/*", template)
        self.assertNotIn("\n特肖=", template)
        self.assertNotIn("\n三不中=", template)
        self.assertEqual(read_rate_sheet(template, config, "rates@chatroom"), rates)

    def test_current_play_list_and_two_inclusive_standard_rates(self):
        room = self.ledger.save_chat("演示群", "group", "Macau", enabled=True)
        macau = self.ledger.create_period("Macau", ISSUE)
        hk = self.ledger.create_period("HK", "26/109")
        for i, raw in enumerate(("46倍新澳:17各100", "新澳特码 47倍 17各100", "46倍\n香港特码 17各100",
                                  "香港特码 47倍 17各100")):
            self.assertEqual(self.ledger.ingest(room, str(i), "示例", raw)["status"], "posted")
        for raw in ("特肖狗各20", "三不中 01 02 03各20", "17各10\n特肖狗各20"):
            result = self.ledger.ingest(room, raw, "示例", raw)
            self.assertIn("赔率表外", result["reason"])
        with self.assertRaisesRegex(RuleError, "只能是 46 或 47"):
            self.ledger.update_rates({"std": {"odds": "48", "rebate": "4"}})
        for period in (macau, hk):
            self.ledger.store_draw(period, [1, 2, 3, 4, 5, 6, 17], DRAW_DATE, "样例")
            data = self.ledger.overview(period)
            self.assertEqual(data["total"], "200")
            self.assertEqual({line["payout"] for line in data["settlement"]["lines"]}, {"4600", "4700"})
            self.assertEqual({row["id"]: row["odds"] for row in data["rates"]},
                             {key: odds for key, (_, odds) in RATE_TABLE.items()})

    def test_workbench_knowledge_cases(self):
        path = ROOT / "knowledge" / "recognition" / "工作台合成案例.json"
        knowledge = json.loads(path.read_text(encoding="utf-8"))
        macau = self.ledger.create_period("Macau", ISSUE)
        hk = self.ledger.create_period("HK", "26/109")
        for case in knowledge["cases"]:
            with self.subTest(case=case["id"]):
                room = self.ledger.save_chat(case["id"], "group", knowledge["default_region"], enabled=True)
                result = self.ledger.ingest(room, case["id"], "示例", case["text"])
                self.assertEqual(result["status"], case["status"], result)
                actual = Counter(
                    (region, item["play"], tuple(item["content"]), item["amount"], item["odds"])
                    for region, period in (("Macau", macau), ("HK", hk))
                    for order in self.ledger.overview(period, room)["orders"]
                    for item in order["items"]
                )
                expected = Counter(
                    (region, play, tuple(content), amount, odds)
                    for region, play, content, amount, odds in case["items"]
                )
                self.assertEqual(actual, expected)

    def test_shared_cases_match_workbench_policy_and_queue_only_posted_receipts(self):
        path = ROOT / "knowledge" / "recognition" / "共享分类案例.json"
        knowledge = json.loads(path.read_text(encoding="utf-8"))
        cases = knowledge["cases"]
        review = {
            "C29": "当前赔率表外", "C31": "仅允许整数金额", "C40": "当前赔率表外",
            "C41": "当前赔率表外", "C42": "当前赔率表外", "C50": "当前赔率表外",
        }
        self.assertEqual({case["id"] for case in cases}, {f"C{number:02d}" for number in range(1, 60)})
        periods = {region: self.ledger.create_period(region, issue) for region, issue in
                   (("Macau", ISSUE), ("OldMacau", ISSUE), ("HK", "26/109"))}
        for case in cases:
            expected = Counter((region or "Macau", play, tuple(content), amount, case.get("odds_override"))
                               for region, play, content, amount in case["items"])
            for form in ("original", "normalized"):
                with self.subTest(case=case["id"], form=form):
                    name = f"{case['id']}-{form}"
                    address = f"{name}@chatroom"
                    room = self.ledger.save_chat(name, "group", "Macau", enabled=True, wechat_id=address, reply=True)
                    result = self.ledger.ingest(room, name, "合成发送者", case[form],
                                               expected_wechat_id=address, reply_account="receiver")
                    self.assertEqual(self.ledger.lookup_order(room, result["id"])["body"], case[form])
                    if case["id"] in review:
                        self.assertEqual(result["status"], "review", result)
                        self.assertIn(review[case["id"]], result["reason"])
                        self.assertFalse(any(self.ledger.overview(period, room)["orders"] for period in periods.values()))
                        self.assertEqual(self.ledger.reply_workspace(chat_id=room)["replies"], [])
                        continue
                    self.assertEqual(result["status"], "posted", result)
                    actual = Counter(
                        (region, item["play"], tuple(item["content"]), item["amount"], item.get("odds_override"))
                        for region, period in periods.items()
                        for order in self.ledger.overview(period, room)["orders"] for item in order["items"]
                    )
                    self.assertEqual(actual, expected)
                    self.assertEqual(Decimal(result["amount"]), sum(Decimal(item[3]) for item in case["items"]))
                    reply, = self.ledger.reply_workspace(chat_id=room)["replies"]
                    self.assertEqual(reply["content"], f"#{result['id']}收单 + {result['amount']}")

        self.assertEqual(len(knowledge["review_cases"]), 7)
        address = "review-only@chatroom"
        room = self.ledger.save_chat("复核样例", "group", "Macau", enabled=True, wechat_id=address, reply=True)
        for index, case in enumerate(knowledge["review_cases"], 1):
            with self.subTest(review_case=index):
                result = self.ledger.ingest(room, f"review-{index}", "合成发送者", case["original"],
                                            expected_wechat_id=address, reply_account="receiver")
                self.assertEqual(result["status"], "review", result)
        self.assertFalse(any(self.ledger.overview(period, room)["orders"] for period in periods.values()))
        self.assertEqual(self.ledger.reply_workspace(chat_id=room)["replies"], [])

    def test_new_shared_formats_keep_plain_pack_totals_and_review_ambiguity(self):
        room = self.ledger.save_chat("演示群", "group", "Macau", enabled=True)
        self.ledger.create_period("Macau", ISSUE)
        self.ledger.create_period("OldMacau", ISSUE)
        self.ledger.create_period("HK", "26/109")
        legacy = self.ledger.ingest(room, "plain", "合成发送者", "包猴40")
        self.assertEqual(legacy["amount"], "40")
        explicit = self.ledger.ingest(room, "per-number", "合成发送者", "香港：47倍 包猴各数37")
        self.assertEqual(explicit["amount"], "148")
        for index, message in enumerate(("噢", "07/17, 18/24/43各13, 口径待核实", "46倍\n老澳特03各5\n香港18各7")):
            with self.subTest(message=message):
                result = self.ledger.ingest(room, f"review-{index}", "合成发送者", message)
                self.assertEqual(result["status"], "review")
        self.assertEqual(self.ledger.lookup_order(room, legacy["id"])["body"], "包猴40")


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
