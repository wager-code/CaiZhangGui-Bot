import base64
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from tools.media_import import MAX_AUDIO_SECONDS, SILK_HEADER, decode_attachment
from tools.serve import DashboardHandler
from tools.wechat_connector import callback, dispatch_one, order_reply

from engine import RuleError
from sixcount_import import attachment_item, forward_items
from sixcount_ledger import Ledger


FORWARD = """<msg><appmsg><type>19</type><title>演示合并转发</title><recorditem><![CDATA[
<recordinfo><datalist count="2">
  <dataitem datatype="1"><sourcename>原发送者</sourcename><sourcetime>14:20</sourcetime>
  <datadesc>45各30
07各20</datadesc></dataitem>
  <dataitem datatype="17"><recordinfo><datalist count="1">
  <dataitem datatype="2"><sourcename>图片发送者</sourcename></dataitem>
  </datalist></recordinfo></dataitem>
</datalist></recordinfo>]]></recorditem></appmsg></msg>"""


class MediaImportTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = Ledger(Path(directory.name) / "isolated.sqlite3")
        self.room = self.ledger.save_chat("演示群", "group", "Macau", enabled=True,
                                          wechat_id="first@chatroom", reply=True, operator_id="operator")
        self.other = self.ledger.save_chat("另一个群", "group", "Macau", enabled=True,
                                           wechat_id="second@chatroom", reply=True, operator_id="operator")
        self.ledger.create_period("Macau", "DEMO")
        self.binding = self.ledger.chat_binding(self.room, "first@chatroom")
        self.receive = callback(self.ledger, self.binding, 0, reply_account="owner")
        self.wechat = SimpleNamespace(who="演示群", _wxid="first@chatroom")

    def message(self, seq, kind, body, who="member"):
        return SimpleNamespace(attr="friend", type=kind, content=body, sender="转发人",
                               sender_wxid=who, create_time=int(time.time()), sort_seq=seq, local_id=1, shard="")

    def test_forward_expands_and_replays_once_with_traceable_original(self):
        msg = self.message(1, "app", "member:\n" + FORWARD)
        self.receive(msg, self.wechat)
        self.receive(msg, self.wechat)
        overview = self.ledger.overview(chat_id=self.room)
        self.assertEqual(overview["total"], "0")
        self.assertEqual(self.ledger.overview(chat_id=self.other)["pending"], [])
        image, text = overview["pending"]
        self.assertEqual((image["item_path"], image["import_kind"]), ("2.1", "image"))
        self.assertEqual((text["item_path"], text["source_label"], text["source_stamp"]), ("1", "原发送者", "14:20"))
        self.assertEqual((text["sender_key"], text["body"]), ("member", "45各30\n07各20"))
        self.assertEqual(self.ledger.review(text["id"], text["body"])["status"], "posted")
        self.assertEqual(self.ledger.overview(chat_id=self.room)["total"], "50")
        self.assertEqual(self.ledger.wechat_reply_counts("owner"), (0, 0))
        found, = self.ledger.search_orders(text="原发送者", status="posted")["orders"]
        self.assertEqual(found["id"], text["id"])
        self.assertEqual(found["source_title"], "演示合并转发")

    def test_invalid_or_changed_forward_cannot_partially_replace_a_batch(self):
        self.assertIsNone(forward_items('<msg><appmsg><type>5</type></appmsg></msg>'))
        for value in (FORWARD.replace('count="2"', 'count="3"'), "<!DOCTYPE recordinfo><recordinfo/>"):
            with self.assertRaises(RuleError):
                forward_items(value)
        items = forward_items(FORWARD)
        self.ledger.stage_imports(self.room, "test-batch", "转发人", items)
        with self.assertRaises(RuleError):
            self.ledger.stage_imports(self.room, "test-batch", "转发人", items[:1])
        self.assertEqual(len(self.ledger.overview()["pending"]), 2)

    def test_media_metadata_and_transcript_are_separate_until_review(self):
        self.receive(self.message(2, "image", ""), self.wechat)
        self.receive(self.message(3, "voice", ""), self.wechat)
        voice, image = self.ledger.overview()["pending"]
        self.assertEqual([voice["import_kind"], image["import_kind"]], ["voice", "image"])
        reading = {"filename":"example.png", "sha256":"a" * 64, "reader":"测试 OCR",
                   "transcript":"45各25", "reason":"识别文本待人工核对"}
        self.assertFalse(self.ledger.attach_import(image["id"], "image", reading)["duplicate"])
        self.assertTrue(self.ledger.attach_import(image["id"], "image", reading)["duplicate"])
        with self.assertRaises(RuleError):
            self.ledger.attach_import(image["id"], "image", reading | {"sha256": "b" * 64})
        with self.assertRaises(RuleError):
            self.ledger.attach_import(voice["id"], "image", reading)
        refreshed = self.ledger.lookup_order(self.room, image["id"])
        self.assertEqual(refreshed["body"], "【微信图片待核对】")
        self.assertEqual(refreshed["transcript"], "45各25")
        self.assertEqual(self.ledger.overview()["total"], "0")
        self.ledger.review(image["id"], "45各24")
        confirmed = self.ledger.lookup_order(self.room, image["id"])
        self.assertEqual([confirmed["corrected"], confirmed["transcript"]], ["45各24", "45各25"])

    def test_manual_attachment_is_bounded_and_retriable(self):
        encoded = base64.b64encode(b"sample").decode()
        self.assertEqual(decode_attachment("image", "demo.png", encoded), (".png", "PNG", b"sample"))
        for name, content in (("../demo.png", encoded), ("demo.png", "%%"), ("demo.exe", encoded)):
            with self.assertRaises(RuleError):
                decode_attachment("image", name, content)
        handler = SimpleNamespace(server=SimpleNamespace(ledger=self.ledger))
        payload = {"chat_id":self.room, "sender":"测试者", "kind":"image",
                   "filename":"demo.png", "attachment":encoded, "submission_id":str(uuid4())}
        reading = {"filename":"demo.png", "sha256":"a" * 64, "reader":"测试 OCR",
                   "transcript":"45各12", "reason":"等待核对"}
        with patch("tools.serve.recognize_attachment", return_value=reading):
            first = DashboardHandler.mutate(handler, "/api/imports", payload)
            repeat = DashboardHandler.mutate(handler, "/api/imports", payload)
        self.assertEqual((first["pending"], repeat["duplicates"], first["ids"]), (1, 1, repeat["ids"]))

    def test_non_order_import_retains_original_and_can_return_to_review(self):
        msg = self.message(3, "app", FORWARD)
        self.receive(msg, self.wechat)
        image, text = self.ledger.overview(chat_id=self.room)["pending"]
        disposition = self.ledger.change_import_review(text["id"], 0, "ignore", "群内测试转发")
        self.receive(msg, self.wechat)
        self.assertEqual([row["id"] for row in self.ledger.overview()["pending"]], [image["id"]])
        archived, = self.ledger.search_orders(chat_id=self.room, status="ignored")["orders"]
        self.assertEqual((archived["body"], archived["source_label"]), ("45各30\n07各20", "原发送者"))
        self.assertEqual(archived["import_actions"][0]["reason"], "群内测试转发")
        self.assertEqual(self.ledger.search_orders(chat_id=self.other, status="ignored")["orders"], [])
        self.assertIn("找不到对应记录", order_reply(self.ledger, {"chat_id": self.room, "content": str(text["id"])})[1][0])
        with self.assertRaises(RuleError):
            self.ledger.review(text["id"], text["body"])
        with self.assertRaises(RuleError):
            self.ledger.change_import_review(text["id"], 0, "restore", "已核实")
        restored = self.ledger.change_import_review(text["id"], disposition["revision"], "restore", "重新核对原文")
        self.assertEqual(restored["state"], "review")
        self.assertEqual(self.ledger.review(text["id"], text["body"])["amount"], "50")
        imported, = self.ledger.search_orders(text=f"#{text['id']}")["orders"]
        self.assertEqual([row["action"] for row in imported["import_actions"]], ["restore", "ignore"])
        self.assertEqual(self.ledger.wechat_reply_counts("owner"), (0, 0))
        with self.assertRaises(RuleError):
            self.ledger.change_import_review(text["id"], restored["revision"], "ignore", "已入账不得归档")

    def test_silk_and_amr_are_identified_by_content_with_bounded_frames(self):
        packets = b"\x01\x00a"
        wechat = b"\x02" + SILK_HEADER + packets
        standard = SILK_HEADER + packets + b"\xff\xff"
        for name, source, expected in (
            ("example.silk", wechat, "silk"),
            ("example.aud", standard, "silk"),
            ("example.amr", wechat, "silk"),
            ("example.amr", b"#!AMR\n" + packets, "amr"),
        ):
            self.assertEqual(decode_attachment("voice", name, base64.b64encode(source).decode())[1:], (expected, source))
        for invalid in (b"false", SILK_HEADER, wechat[:-1], wechat + b"\x01",
                        SILK_HEADER + packets * (MAX_AUDIO_SECONDS * 50 + 1)):
            with self.assertRaises(RuleError):
                decode_attachment("voice", "example.silk", base64.b64encode(invalid).decode())

    def test_new_wechat_commands_are_deduplicated_and_conversation_scoped(self):
        self.receive(self.message(1, "text", "汇总"), self.wechat)
        self.assertEqual(self.ledger.wechat_reply_counts("owner"), (0, 0))
        self.ledger.ingest(self.room, "manual-test", "测试者", "45各12")
        self.ledger.ingest(self.other, "manual-test", "测试者", "45各33")
        for seq, command in enumerate(("汇总", "帮助", "状态", "查开奖"), 2):
            msg = self.message(seq, "text", command, who="operator")
            self.receive(msg, self.wechat)
            self.receive(msg, self.wechat)
        fake = Mock()
        fake.send.return_value = True
        for _ in range(4):
            dispatch_one(self.ledger, "owner", fake, background=True)
        sent = [call.kwargs["text"] for call in fake.send.call_args_list]
        self.assertIn("本会话入账 12", sent[0])
        self.assertNotIn("33", sent[0])
        self.assertIn("报表 或 图片报表", sent[1])
        self.assertIn("本期 收录中", sent[2])
        self.assertIn("尚未录入开奖", sent[3])
        self.assertEqual(self.ledger.wechat_reply_counts("owner"), (0, 0))


if __name__ == "__main__":
    unittest.main()
