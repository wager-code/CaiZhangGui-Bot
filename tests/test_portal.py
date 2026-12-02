from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from http import HTTPStatus
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_customers import CustomerAccounts, CustomerSessionChanged
from sixcount_ledger import Ledger
from sixcount_portal import AccessAccounts, account_scenario, account_workspace
from tools.portal import ACCOUNT_HEADER, COOKIE, PortalHandler, PortalServer
from tools.ledger_backup import copy_ledger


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

    def test_public_port_keeps_proxy_requests_on_the_configured_origin(self):
        host = "accounts.example.test"
        with PortalServer(("127.0.0.1", 0), host, self.ledger, None, public_port=443) as server:
            self.assertEqual(server.origin, f"https://{host}")
            request = SimpleNamespace(server=server, headers={"Host": host, "Origin": server.origin}, _json=Mock())
            self.assertTrue(PortalHandler._accept(request, writing=True))

            request.headers["Origin"] = f"https://{host}:{server.server_port}"
            self.assertFalse(PortalHandler._accept(request, writing=True))
            request.headers = {"Host": f"{host}:{server.server_port}"}
            self.assertFalse(PortalHandler._accept(request))

        with PortalServer(("127.0.0.1", 0), host, self.ledger, None) as direct:
            self.assertEqual(direct.origin, f"https://{host}:{direct.server_port}")
        for port in (0, 65536):
            with self.subTest(port=port), self.assertRaises(RuleError):
                PortalServer(("127.0.0.1", 0), host, self.ledger, None, public_port=port)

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

    def test_login_replaces_its_current_session_when_capacity_is_full(self):
        owner = self.access.create("同浏览器重登", "owner")
        customer = self.grant("customer", self.room, "member-a")
        with PortalServer(("127.0.0.1", 0), "accounts.example.test", self.ledger, None) as server:
            def login(code, cookie=None):
                body = json.dumps({"code": code}).encode()
                request = PortalHandler.__new__(PortalHandler)
                request.server = server
                request.path = "/api/login"
                request.headers = Message()
                request.headers["Host"] = server.authority
                request.headers["Origin"] = server.origin
                request.headers["Content-Length"] = str(len(body))
                request.headers["Content-Type"] = "application/json"
                if cookie is not None:
                    request.headers["Cookie"] = f"{COOKIE}={cookie}"
                request.rfile = BytesIO(body)
                request._json = Mock()
                request.do_POST()
                return request._json.call_args

            with patch("tools.portal.MAX_SESSIONS", 2):
                previous = login(owner["code"]).kwargs["session"]
                unrelated = server.issue_session(customer)
                self.assertEqual(login(owner["code"]).args[0], HTTPStatus.BAD_REQUEST)
                self.assertEqual(login("incorrect", previous).args[0], HTTPStatus.UNAUTHORIZED)
                self.assertEqual(server.grant(previous).id, owner["id"])

                rotated = login(owner["code"], previous)
                self.assertEqual(rotated.args[0], HTTPStatus.OK)
                self.assertIsNone(server.grant(previous))
                self.assertEqual(server.grant(rotated.kwargs["session"]).id, owner["id"])
                self.assertEqual(server.grant(unrelated), customer)
                self.assertEqual(len(server.sessions), 2)
                self.assertEqual(login(owner["code"], previous).args[0], HTTPStatus.BAD_REQUEST)

    def test_stale_tab_cannot_append_rows_or_sign_out_the_current_account(self):
        first = self.grant("customer", self.room, "member-a")
        current = self.grant("customer", self.room, "member-b")
        self.assertEqual(first.name, current.name)
        with PortalServer(("127.0.0.1", 0), "accounts.example.test", self.ledger, None) as server:
            token = server.issue_session(current)

            def call(path, account, *, post=False):
                request = PortalHandler.__new__(PortalHandler)
                request.server = server
                request.path = path
                request.headers = Message()
                request.headers["Host"] = server.authority
                request.headers["Origin"] = server.origin
                request.headers["Cookie"] = f"{COOKIE}={token}"
                request.headers[ACCOUNT_HEADER] = str(account.id)
                request.headers["Content-Length"] = "2"
                request.headers["Content-Type"] = "application/json"
                request.rfile = BytesIO(b"{}")
                request._json = Mock()
                if post:
                    request.do_POST()
                else:
                    request.do_GET()
                return request._json.call_args

            workspace = f"/api/workspace?period={self.period}"
            self.assertEqual(call(workspace + "&before=1000", first).args[0], HTTPStatus.CONFLICT)
            self.assertEqual(call("/api/logout", first, post=True).args[0], HTTPStatus.CONFLICT)
            self.assertEqual(server.grant(token), current)
            response = call(workspace, current).args
            self.assertEqual(response[0], HTTPStatus.OK)
            self.assertEqual(response[1]["profile"]["id"], str(current.id))
            self.assertEqual(response[1]["workspace"]["total"], "200")
            self.assertEqual(call("/api/logout", current, post=True).args[0], HTTPStatus.OK)
            self.assertIsNone(server.grant(token))
            self.assertEqual(call(workspace, current).args[0], HTTPStatus.UNAUTHORIZED)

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

    def test_password_customer_scope_applies_to_totals_orders_search_and_group_filter(self):
        first = self.ledger.save_chat("客户一群", "group", "Macau", enabled=True, wechat_id="one@chatroom")
        second = self.ledger.save_chat("客户二群", "group", "Macau", enabled=True, wechat_id="two@chatroom")
        private = self.ledger.save_chat("其他客户群", "group", "Macau", enabled=True, wechat_id="private@chatroom")
        self.post(first, "first", "01各10", "a")
        self.post(second, "second", "02各20", "b")
        hidden_order = self.post(private, "private", "03各999", "a")
        accounts = CustomerAccounts(self.ledger)
        password = "fixture-password"
        accounts.create("客户甲", "Customer.A", password, ["one@chatroom", "two@chatroom"])
        accounts.create("客户乙", "customer.b", password, ["private@chatroom"])
        with self.assertRaisesRegex(RuleError, "已存在"):
            accounts.create("重复账号", "customer.a", password, ["one@chatroom"])
        with self.assertRaisesRegex(RuleError, "其他客户"):
            accounts.create("重叠授权", "overlap", password, ["one@chatroom"])
        self.assertIsNone(accounts.authenticate("overlap", password))
        self.assertIsNone(accounts.authenticate("customer.a", "incorrect-value"))
        self.assertNotIn("verifier", json.dumps(accounts.workspace()))
        grant = accounts.authenticate("customer.a", password)
        overview = account_workspace(self.ledger, grant)
        self.assertEqual({group["id"] for group in overview["groups"]}, {first, second})
        self.assertEqual(overview["workspace"]["total"], "30")
        self.assertEqual(overview["workspace"]["count"], 2)
        self.assertEqual(account_workspace(self.ledger, grant, chat=second)["workspace"]["total"], "20")
        self.assertEqual(account_workspace(self.ledger, grant, query=f"#{hidden_order}")["workspace"]["orders"], [])
        with self.assertRaisesRegex(RuleError, "找不到该群"):
            account_workspace(self.ledger, grant, chat=private)
        with self.assertRaisesRegex(RuleError, "找不到该期号"):
            account_workspace(self.ledger, grant, self.other_period)
        self.assertEqual(account_workspace(self.ledger, accounts.authenticate("customer.b", password))
                         ["workspace"]["total"], "999")
        self.ledger.save_chat("二群改了名字", "group", "Macau", enabled=True, wechat_id="two@chatroom", chat_id=second)
        self.assertEqual(account_workspace(self.ledger, grant, chat=second)["workspace"]["orders"][0]["chat"],
                         "二群改了名字")

    def test_password_sessions_expire_on_group_change_reset_and_stop(self):
        moved = self.ledger.save_chat("待换绑群", "group", "Macau", enabled=True, wechat_id="move@chatroom")
        self.ledger.save_chat("第二组", "group", "Macau", enabled=True, wechat_id="keep@chatroom")
        self.post(moved, "before", "01各777", "same-member")
        with PortalServer(("127.0.0.1", 0), "accounts.example.test", self.ledger, None) as server:
            original = server.customers.create("原归属", "original", "old-owner-password", ["move@chatroom"])
            new = server.customers.create("新归属", "second", "new-owner-password", ["keep@chatroom"])
            before = server.password_login("original", "old-owner-password")
            old_token = server.issue_session(before)
            new_token = server.issue_session(server.password_login("second", "new-owner-password"))

            server.customers.update(original["id"], 1, groups=[])
            self.assertIsNone(server.grant(old_token))
            with self.assertRaises(CustomerSessionChanged):
                account_workspace(self.ledger, before)
            server.customers.update(new["id"], 1, groups=["move@chatroom", "keep@chatroom"])
            self.assertIsNone(server.grant(new_token))
            self.post(moved, "after", "01各12", "same-member")
            after = server.password_login("second", "new-owner-password")
            self.assertEqual(account_workspace(self.ledger, after, chat=moved)["workspace"]["total"], "12")
            with self.assertRaisesRegex(RuleError, "已变更"):
                server.customers.update(new["id"], 1, groups=["keep@chatroom"])
            token = server.issue_session(after)
            server.customers.update(new["id"], 2, password="reset-password")
            self.assertIsNone(server.grant(token))
            self.assertIsNone(server.password_login("second", "new-owner-password"))
            token = server.issue_session(server.password_login("second", "reset-password"))
            server.customers.update(new["id"], 3, enabled=False)
            self.assertIsNone(server.grant(token))
            self.assertIsNone(server.password_login("second", "reset-password"))
            server.customers.update(new["id"], 4, enabled=True)
            self.assertIsNotNone(server.password_login("second", "reset-password"))

    def test_existing_ledger_upgrade_and_concurrent_group_registration(self):
        group = self.ledger.save_chat("唯一绑定群", "group", "Macau", enabled=True, wechat_id="shared@chatroom")
        self.post(group, "initial", "01各15", "member")
        legacy = self.access.create("原版客户", "customer", self.room, "member-a")
        with self.ledger.connect(write=True) as db:
            db.execute("DROP TABLE portal_customer_group")
            db.execute("DROP TABLE portal_customer")
        ledger = Ledger(self.ledger.path)
        accounts = CustomerAccounts(ledger)
        begin = Barrier(2, timeout=5)

        def register(username):
            begin.wait()
            try:
                accounts.create(username, username, "test-only-password", ["shared@chatroom"])
            except RuleError as error:
                return str(error)
            return "saved"

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(register, ["agent.a", "agent.b"]))
        self.assertCountEqual(attempts, ["saved", "有群已归属其他客户，请先解除原客户的绑定"])
        self.assertEqual(len(accounts.workspace()["customers"]), 1)
        winner = ["agent.a", "agent.b"][attempts.index("saved")]
        restored = Ledger(copy_ledger(ledger.path, ledger.path.with_name("restored.sqlite3"), restore=True))
        grant = CustomerAccounts(restored).authenticate(winner, "test-only-password")
        self.assertEqual(account_workspace(restored, grant)["workspace"]["total"], "15")
        previous_grant = AccessAccounts(restored).authenticate(legacy["code"])
        self.assertEqual(account_workspace(restored, previous_grant)["workspace"]["total"], "100")
