import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_ledger import Ledger
from sixcount_portal import AccessAccounts, account_scenario, account_workspace


class PortalPrivacyTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ledger = Ledger(Path(temp.name) / "isolated.sqlite3")
        self.room = self.ledger.save_chat("演示甲群", "group", "Macau", enabled=True)
        self.other = self.ledger.save_chat("独立乙群", "group", "HK", enabled=True)
        self.period = self.ledger.create_period("Macau", "2026328")
        self.other_period = self.ledger.create_period("HK", "26/123")
        self.first = self.post(self.room, "demo-a", "01各100", "member-a")
        self.second = self.post(self.room, "demo-b", "02各200", "member-b")
        self.post(self.other, "demo-c", "49各300", "member-a")
        self.access = AccessAccounts(self.ledger)

    def post(self, chat, source, body, key):
        saved = self.ledger.ingest(chat, source, "同名成员", body, sender_key=key)
        self.assertEqual(saved["status"], "posted")
        return saved["id"]

    def grant(self, role, chat=None, subject=None):
        registration = self.access.create("查账演示", role, chat, subject)
        return self.access.authenticate(registration["code"])

    def test_customer_uses_sender_identity_and_conversation_scope(self):
        grant = self.grant("customer", self.room, "member-a")
        data = account_workspace(self.ledger, grant)
        self.assertEqual({item["id"] for item in data["periods"]}, {self.period})
        self.assertEqual(data["profile"]["role"], "customer")
        self.assertEqual(data["workspace"]["total"], "100")
        self.assertEqual([row["message_id"] for row in data["workspace"]["orders"]], [self.first])
        self.assertIsNone(data["workspace"]["risk"])
        self.assertNotIn("sender_key", json.dumps(data))
        filtered = account_workspace(self.ledger, grant, self.period, f"#{self.second}")
        self.assertEqual(filtered["workspace"]["orders"], [])
        with self.assertRaisesRegex(RuleError, "找不到该期号"):
            account_workspace(self.ledger, grant, self.other_period)
        with self.assertRaisesRegex(RuleError, "没有风险试算权限"):
            account_scenario(self.ledger, grant, self.period, [2, 3, 4, 5, 6, 7, 1])

    def test_owner_and_operator_read_the_live_ledger_with_separate_permissions(self):
        owner = self.grant("owner")
        operator = self.grant("operator", self.room)
        self.assertEqual({item["id"] for item in account_workspace(self.ledger, owner)["periods"]},
                         {self.period, self.other_period})
        self.assertEqual(account_workspace(self.ledger, owner, self.other_period)["workspace"]["total"], "300")
        original = account_workspace(self.ledger, operator, self.period)["workspace"]
        self.assertEqual((original["total"], len(original["risk"]["numbers"])), ("300", 49))
        written = self.post(self.room, "another-device", "03各10", "member-a")
        live = account_workspace(self.ledger, operator, self.period)["workspace"]
        self.assertEqual((live["total"], live["orders"][0]["message_id"]), ("310", written))
        trial = account_scenario(self.ledger, operator, self.period, [2, 3, 4, 5, 6, 7, 1])
        self.assertEqual((trial["total"]["bet"], trial["orders"]), ("310", 3))
        with self.assertRaisesRegex(RuleError, "找不到该期号"):
            account_scenario(self.ledger, operator, self.other_period, [2, 3, 4, 5, 6, 7, 1])

    def test_recipient_sees_own_flight_and_cash_without_original_accounts(self):
        entries = {row["message_id"]: row["id"] for row in self.ledger.overview(self.period)["orders"]}
        self.ledger.register_transfer(entries[self.first], 0, "接手甲",
            [{"position": 1, "amount": "60"}], "a")
        self.ledger.register_transfer(entries[self.second], 0, "接手乙",
            [{"position": 1, "amount": "75"}], "b")
        self.ledger.record_recipient_cash(self.period, "接手甲", "received", "15", "桌面私密备注", "cash")
        grant = self.grant("recipient", subject="接手甲")
        workspace = account_workspace(self.ledger, grant, self.period)["workspace"]
        statement = workspace["statement"]
        self.assertEqual((statement["principal"], statement["received"]), ("60", "15"))
        self.assertEqual(len(statement["transfers"]), 1)
        self.assertIsNone(statement["payout"])
        hidden = ("接手乙", "同名成员", "演示甲群", "桌面私密备注", "message_id", "entry_id")
        for value in hidden:
            self.assertNotIn(value, json.dumps(workspace, ensure_ascii=False))
        self.ledger.store_draw(self.period, [2, 3, 4, 5, 6, 7, 1], "2026-11-25", "合成测试")
        self.assertEqual(account_workspace(self.ledger, grant)["workspace"]["statement"]["payout"], "2760")

    def test_account_validation_hash_and_immediate_revocation(self):
        with self.assertRaises(RuleError):
            self.access.create("越权样例", "owner", self.room)
        with self.assertRaises(RuleError):
            self.access.create("查错会话", "customer", self.other, "member-b")
        self.assertEqual(len(self.access.subjects("customer", self.room)), 2)
        account = self.access.create("撤销样例", "operator", self.room)
        code = account["code"]
        self.assertEqual(self.access.authenticate(code).id, account["id"])
        with self.ledger.connect() as db:
            stored = db.execute("SELECT code_hash FROM portal_account WHERE id=?", (account["id"],)).fetchone()[0]
        self.assertEqual(len(stored), 64)
        self.assertNotEqual(stored, code)
        self.assertNotIn(code, json.dumps(self.access.list()))
        self.access.revoke(account["id"])
        self.assertIsNone(self.access.active(account["id"]))
        self.assertIsNone(self.access.authenticate(code))

    def test_page_cursor_and_search_keep_totals_and_never_repeat_an_entry(self):
        grant = self.grant("customer", self.room, "member-a")
        for index in range(51):
            self.post(self.room, f"tail:{index}", "03各1", "member-a")
        first = account_workspace(self.ledger, grant, self.period)["workspace"]
        second = account_workspace(self.ledger, grant, self.period, before=first["next_before"])["workspace"]
        self.assertEqual((len(first["orders"]), len(second["orders"]), first["total"], second["total"]),
                         (50, 2, "151", "151"))
        self.assertFalse({row["id"] for row in first["orders"]} & {row["id"] for row in second["orders"]})
        self.assertEqual(len(account_workspace(self.ledger, grant, self.period, "01各100")["workspace"]["orders"]), 1)

    def test_rebinding_an_empty_conversation_revokes_its_previous_grant(self):
        chat = self.ledger.save_chat("空会话", "group", "Macau", wechat_id="fixture-one@chatroom")
        operator = self.grant("operator", chat)
        self.ledger.save_chat("空会话", "group", "Macau", wechat_id="fixture-two@chatroom", chat_id=chat)
        self.assertIsNone(self.access.active(operator.id))
