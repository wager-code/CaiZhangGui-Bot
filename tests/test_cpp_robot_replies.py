import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_cpp_robot_upload import OUTBOX, SERVER, load


REPLIES = load("robot_replies")
ACCOUNT, ROOM = "fixture-a", "fixture@chatroom"
NOW = 1_900_000_000
TEXT = {"part_id": "text-1", "type": "text", "text": "合成报表"}
IMAGE = {"part_id": "image-1", "type": "image", "asset_id": "page-1", "content_type": "image/png"}


class RobotReplyTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "outbox.sqlite3"
        self.outbox = OUTBOX.RobotOutbox(self.path)
        self.now = NOW
        patcher = patch.object(REPLIES, "time", side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.claims = []
        self.reports = []
        self.assets = []
        self.sends = []
        self.incoming = []
        self.asset_replies = []
        self.report_replies = []
        self.server = SimpleNamespace(claim_reply=self.claim, reply_asset=self.asset, report_reply=self.report)
        self.dispatcher = self.open_dispatcher()
        self.add_origin()

    def add_origin(self, identifier="100", **overrides):
        payload = {"wechat_account_id": ACCOUNT, "group_id": ROOM, "source_message_id": identifier,
                   "sender_wechat_id": "fixture-member", "direction": "incoming", "text": "报表",
                   "collected_at": NOW, "message_time": NOW, **overrides}
        self.outbox.save_poll(ACCOUNT, ROOM, "scope", (100, NOW), [(payload, [])])

    def open_dispatcher(self):
        return REPLIES.ReplyDispatcher(self.server, OUTBOX.RobotOutbox(self.path))

    def job(self, parts, **overrides):
        return {"reply_id": "reply-1", "claim_id": "claim-1", "source_message_id": "100",
                "wechat_account_id": ACCOUNT, "group_id": ROOM, "lease_expires_at": NOW + 60,
                "parts": parts, **overrides}

    def claim(self, account, room, request_id):
        self.claims.append((account, room, request_id))
        return self.incoming.pop(0) if self.incoming else {"status": "ok", "reply": None}

    def asset(self, reply, asset):
        self.assets.append((reply, asset))
        return self.asset_replies.pop(0) if self.asset_replies else {"status": "ok", "content": b"image"}

    def report(self, data):
        self.reports.append(data)
        return self.report_replies.pop(0) if self.report_replies else {"status": "ok"}

    def send(self, room, part, body, deadline):
        self.assertEqual(room, ROOM)
        self.assertGreater(deadline, self.now)
        self.sends.append((room, part["part_id"], body))
        return {"status": "sent", "wechat_sent_message_id": str(800 + len(self.sends))}

    def tick(self, count=1, *, watches=None, send=None):
        for _ in range(count):
            self.dispatcher.tick(ACCOUNT, {ROOM: NOW + 60} if watches is None else watches, send or self.send)
            self.now += 1

    def test_ack_loss_restart_and_replayed_claim_never_resend(self):
        job = self.job([TEXT])
        self.incoming = [{"status": "offline"}, {"status": "ok", "reply": job}]
        self.report_replies = [{"status": "offline"}]
        self.tick()
        self.dispatcher = self.open_dispatcher()
        self.tick(3)
        self.assertEqual(self.claims[0], self.claims[1])
        self.assertEqual(self.reports[0]["results"][0]["status"], "sent")
        self.dispatcher = self.open_dispatcher()
        self.tick(3, watches={})
        self.assertEqual(self.reports[0], self.reports[1])
        self.incoming = [{"status": "ok", "reply": job},
                         {"status": "ok", "reply": job | {"claim_id": "claim-replay"}}]
        self.tick(4)
        self.assertEqual(self.sends, [(ROOM, "text-1", None)])
        self.assertEqual([row["results"][0]["status"] for row in self.reports], ["sent"] * 4)
        self.assertTrue(self.outbox.sent_reply(ACCOUNT, ROOM, "801"))
        self.assertEqual(self.outbox.snapshot(ACCOUNT)["messages"][0]["text"], TEXT["text"])
        self.assertEqual(self.outbox.snapshot("wrong-account")["messages"], [])

    def test_partial_image_failure_only_retries_unsent_image(self):
        second = IMAGE | {"part_id": "image-2", "asset_id": "page-2"}
        self.incoming = [{"status": "ok", "reply": self.job([TEXT, IMAGE, second])},
                         {"status": "ok", "reply": self.job([second], claim_id="claim-2")}]
        self.asset_replies = [{"status": "ok", "content": b"first image"}, {"status": "offline"}]
        self.tick(8)
        self.assertEqual([part for _, part, _ in self.sends], ["text-1", "image-1", "image-2"])
        self.assertEqual(self.assets, [("reply-1", "page-1"), ("reply-1", "page-2"), ("reply-1", "page-2")])
        self.assertEqual([[part["status"] for part in result["results"]] for result in self.reports],
                         [["sent", "sent", "retry"], ["sent"]])

    def test_crash_after_native_send_is_unknown_and_never_replayed(self):
        self.incoming = [{"status": "ok", "reply": self.job([TEXT, IMAGE])},
                         {"status": "ok", "reply": self.job([TEXT, IMAGE], claim_id="claim-2")}]
        self.tick()

        def interrupted(*args):
            self.send(*args)
            raise SystemExit

        with self.assertRaises(SystemExit):
            self.tick(send=interrupted)
        self.dispatcher = self.open_dispatcher()
        self.tick(6)
        self.assertEqual([part for _, part, _ in self.sends], ["text-1"])
        self.assertEqual([[part["status"] for part in result["results"]] for result in self.reports],
                         [["unknown", "retry"], ["unknown", "retry"]])

    def test_wrong_room_and_origin_without_sender_cannot_send(self):
        self.add_origin("101", sender_wechat_id=None)
        for job in (self.job([TEXT], group_id="other@chatroom"), self.job([TEXT], source_message_id="101")):
            self.incoming = [{"status": "ok", "reply": job}]
            self.tick(2)
        self.assertEqual(self.sends, [])
        self.incoming = [{"status": "ok", "reply": self.job([TEXT])}]
        self.tick(3)
        self.assertEqual(len({request for _, _, request in self.claims}), 3)
        self.assertEqual(self.sends, [(ROOM, "text-1", None)])

    def test_expired_watch_never_sends_claimed_reply(self):
        self.incoming = [{"status": "ok", "reply": self.job([TEXT])}]
        self.tick()
        self.tick(2, watches={})
        self.assertEqual(self.sends, [])
        self.assertEqual(self.reports[0]["results"][0]["status"], "retry")

    def test_sdk_completion_requires_new_outgoing_group_record(self):
        completed = SimpleNamespace(state="completed", native_message_id=None)
        session = SimpleNamespace(connect=lambda **kwargs: None,
                                  status=lambda: SimpleNamespace(state="connected"),
                                  send_text=lambda *_args, **_kwargs: completed,
                                  send_image=lambda *_args, **_kwargs: completed)
        target = SimpleNamespace(account=SimpleNamespace(wxid=ACCOUNT), pid=1, process_created=5,
                                 build=SimpleNamespace(recognized=True), bridge_supported=True)
        client = SimpleNamespace(discover=lambda: [target], session=lambda **kwargs: session)
        with patch.dict(sys.modules, {"wechatbot_api": SimpleNamespace(Client=lambda: client, ErrorCode=object()),
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")
        source = bridge.Source(self.path.parent)
        source.catalog[ACCOUNT] = ({ROOM: "合成群"}, (1, 5))
        read_calls = []
        rows = []

        def read(room, **query):
            read_calls.append((room, query))
            return rows

        source.readers[ACCOUNT] = SimpleNamespace(latest_message_sequence=lambda _room: 77, get_new_messages=read)
        own = {"sender_username": ACCOUNT, "type": "文本", "content": f"{ACCOUNT}:\n{TEXT['text']}",
               "source_message_id": "801"}
        for part, image, entries, status, message_id in (
                (TEXT, None, [own | {"sender_username": "other"}, own], "sent", "801"),
                (TEXT, None, [own, own | {"source_message_id": "802"}], "unknown", None),
                (IMAGE, b"synthetic image", [own | {"type": "图片", "source_message_id": "803"}], "sent", "803"),
                (IMAGE, b"synthetic image", [own], "unknown", None)):
            with self.subTest(part=part["part_id"], expected=status), patch.object(bridge, "time", return_value=NOW), \
                    patch.object(bridge, "monotonic", side_effect=(0, 1, 5)), patch.object(bridge, "sleep"):
                rows[:] = entries
                result = source._send_reply(ACCOUNT, (1, 5), ROOM, part, image, NOW + 30)
                self.assertEqual((result["status"], result.get("wechat_sent_message_id")), (status, message_id))
        self.assertEqual(read_calls, [(ROOM, {"since_seq": 77, "window": (NOW, NOW + 30)})] * 4)

    def test_native_text_limit_is_checked_before_opening_session(self):
        def unexpected_discovery():
            self.fail("invalid reply must fail before talking to the SDK")

        client = SimpleNamespace(discover=unexpected_discovery)
        with patch.dict(sys.modules, {"wechatbot_api": SimpleNamespace(Client=lambda: client, ErrorCode=object()),
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")
        source = bridge.Source(self.path.parent)
        for text in ("测" * 342, "短\0消息"):
            self.assertEqual(source._send_reply(ACCOUNT, (1, 5), ROOM, TEXT | {"text": text}, None, NOW + 30),
                             {"status": "failed", "error_code": "invalid_wechat_text"})

    def test_confirmed_stop_prevents_reply_verification_read(self):
        def complete_outgoing(*_args, **_kwargs):
            command = {"wechat_account_id": ACCOUNT, "group_id": ROOM, "operation_id": "disable-1", "operation": "disable"}
            with patch.object(OUTBOX, "time", return_value=NOW):
                self.assertTrue(self.outbox.stage_authorization(command))
                self.outbox.finish_authorization(command)
            return SimpleNamespace(state="completed", native_message_id=None)

        session = SimpleNamespace(connect=lambda **kwargs: None, send_text=complete_outgoing)
        target = SimpleNamespace(account=SimpleNamespace(wxid=ACCOUNT), pid=1, process_created=5,
                                 build=SimpleNamespace(recognized=True), bridge_supported=True)
        client = SimpleNamespace(discover=lambda: [target], session=lambda **kwargs: session)
        with patch.dict(sys.modules, {"wechatbot_api": SimpleNamespace(Client=lambda: client, ErrorCode=object()),
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")
        source = bridge.Source(self.path.parent, self.outbox)
        source.catalog[ACCOUNT] = ({ROOM: "合成群"}, (1, 5))
        source.readers[ACCOUNT] = SimpleNamespace(latest_message_sequence=lambda _room: 77,
            get_new_messages=lambda *_args, **_kwargs: self.fail("停听确认后读取了群消息"))
        with patch.object(bridge, "time", return_value=NOW), patch.object(bridge, "monotonic", side_effect=(0, 1)):
            result = source._send_reply(ACCOUNT, (1, 5), ROOM, TEXT, None, NOW + 30, watch={"verified_at": NOW - 1})
        self.assertEqual(result, {"status": "unknown", "error_code": "wechat_send_unconfirmed"})

    def test_https_claim_image_result_paths_and_content_validation(self):
        client = SERVER.RobotServer("https://example.invalid/base", "synthetic-token")
        history = []
        reply = SimpleNamespace(status=200, read=lambda n: b'{"reply":null}', getheader=lambda *args: "image/png")
        connection = SimpleNamespace(request=lambda *args: history.append(args), getresponse=lambda: reply, close=lambda: None)
        with patch.object(SERVER.http.client, "HTTPSConnection", return_value=connection):
            self.assertEqual(client.claim_reply(ACCOUNT, ROOM, "stable-id"), {"status": "ok", "reply": None})
            self.assertEqual(client.reply_asset("reply-1", "asset-1")["status"], "invalid")
            reply.read = lambda n: b"\x89PNG\r\n\x1a\nfixture"
            self.assertEqual(client.reply_asset("reply-1", "asset-1")["status"], "ok")
            self.assertEqual(client.report_reply({"reply_id": "reply-1"}), {"status": "ok"})
        self.assertEqual([call[1] for call in history], ["/base/v1/robot/replies/claim",
            "/base/v1/robot/replies/reply-1/assets/asset-1", "/base/v1/robot/replies/reply-1/assets/asset-1",
            "/base/v1/robot/replies/result"])
        self.assertEqual(json.loads(history[0][2])["claim_request_id"], "stable-id")
        self.assertTrue(all(call[3]["Authorization"] == "Bearer synthetic-token" for call in history))
