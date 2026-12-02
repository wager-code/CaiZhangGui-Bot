import base64
import sys
import time
import unittest
import wave
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from tools.media_import import MAX_AUDIO_SECONDS, SILK_HEADER, _decode_silk, decode_attachment, recognize_attachment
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

PARTIAL_FORWARD = """<msg><appmsg><type>19</type><title>演示合并转发</title><recorditem><![CDATA[
<recordinfo><datalist count="3">
  <dataitem datatype="1"><sourcename>前一位</sourcename><datadesc>45各30</datadesc></dataitem>
  <dataitem datatype="17"><sourcename>转发者</sourcename><sourcetime>14:21</sourcetime>{nested}</dataitem>
  <dataitem datatype="1"><sourcename>后一位</sourcename><datadesc>07各20</datadesc></dataitem>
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
        for value in (FORWARD.replace('count="2"', 'count="3"'), "<!DOCTYPE recordinfo><recordinfo/>",
                      PARTIAL_FORWARD.format(nested='<recordinfo><datalist count="1"/></recordinfo>')):
            with self.assertRaises(RuleError):
                forward_items(value)
        items = forward_items(FORWARD)
        self.ledger.stage_imports(self.room, "test-batch", "转发人", items)
        with self.assertRaises(RuleError):
            self.ledger.stage_imports(self.room, "test-batch", "转发人", items[:1])
        self.assertEqual(len(self.ledger.overview()["pending"]), 2)

    def test_incomplete_nested_forward_preserves_siblings_and_replays_once(self):
        content = PARTIAL_FORWARD.format(nested="<datadesc>仅提供了摘要</datadesc>")
        receive = callback(self.ledger, self.binding, 0, reply_account="owner", raise_errors=True)
        message = self.message(1, "app", "member:\n" + content)
        receive(message, self.wechat)
        receive(message, self.wechat)
        overview = self.ledger.overview(chat_id=self.room)
        self.assertEqual(overview["total"], "0")
        first, missing, last = sorted(overview["pending"], key=lambda row: row["item_path"])
        self.assertEqual([(row["item_path"], row["body"]) for row in (first, last)], [("1", "45各30"), ("3", "07各20")])
        self.assertEqual((missing["item_path"], missing["source_label"], missing["source_stamp"]), ("2", "转发者", "14:21"))
        self.assertIn("未携带原文", missing["reason"])
        with self.assertRaises(RuleError):
            receive(self.message(1, "app", "member:\n" + content.replace("07各20", "07各21")), self.wechat)
        self.assertEqual(self.ledger.wechat_reply_counts("owner"), (0, 0))
        handler = SimpleNamespace(server=SimpleNamespace(ledger=self.ledger))
        manual = DashboardHandler.mutate(handler, "/api/imports", {"chat_id": self.other, "kind": "forward",
            "sender": "手工录入人", "submission_id": str(uuid4()), "content": PARTIAL_FORWARD.format(nested="")})
        self.assertEqual(manual["pending"], 3)

    def test_legacy_incomplete_forward_placeholder_is_preserved_on_replay(self):
        content = PARTIAL_FORWARD.format(nested="")
        history = self.ledger.stage_imports(self.room, "wechat:1:1", "转发人", [{"kind": "forward",
            "body": "【微信合并转发待核对】", "reason": "嵌套转发未携带可展开内容"}],
            sender_key="member", expected_wechat_id="first@chatroom")
        receive = callback(self.ledger, self.binding, 0, reply_account="owner", raise_errors=True)
        receive(self.message(1, "app", "member:\n" + content), self.wechat)
        pending, = self.ledger.overview(chat_id=self.room)["pending"]
        self.assertEqual((pending["id"], pending["item_path"], pending["body"]),
                         (history["ids"][0], "", "【微信合并转发待核对】"))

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

    def test_failed_attachment_reader_can_retry_same_file_without_losing_origin(self):
        self.receive(self.message(2, "image", ""), self.wechat)
        image, = self.ledger.overview()["pending"]
        missing = {"filename": "原附件.png", "sha256": "a" * 64, "reader": None,
                   "transcript": "", "reason": "识别组件尚未安装"}
        self.assertFalse(self.ledger.attach_import(image["id"], "image", missing)["duplicate"])
        self.assertTrue(self.ledger.attach_import(image["id"], "image", missing)["duplicate"])
        recovered = missing | {"filename": "下载后重命名.png", "reader": "Tesseract 中文 OCR",
                               "transcript": "45各21", "reason": "识别文本待人工核对"}
        with self.assertRaises(RuleError):
            self.ledger.attach_import(image["id"], "image", recovered | {"sha256": "b" * 64})
        self.assertFalse(self.ledger.attach_import(image["id"], "image", recovered)["duplicate"])
        self.assertTrue(self.ledger.attach_import(image["id"], "image", recovered | {"transcript": "45各99"})["duplicate"])
        row = self.ledger.lookup_order(self.room, image["id"])
        self.assertEqual((row["filename"], row["status"], row["transcript"]), ("原附件.png", "review", "45各21"))
        self.assertEqual(self.ledger.overview()["total"], "0")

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

    def test_linux_image_import_sends_normalized_png_to_local_ocr(self):
        from PIL import Image

        image = BytesIO()
        with Image.new("RGB", (12, 6), "white") as fixture:
            fixture.save(image, "BMP")
        encoded = base64.b64encode(image.getvalue()).decode("ascii")
        with (patch("tools.media_import.sys.platform", "linux"),
              patch.dict("os.environ", {"SIXCOUNT_TESSERACT": "fixture-tesseract"}),
              patch("tools.media_import.subprocess.run", return_value=SimpleNamespace(stdout="45各21\n".encode())) as run):
            result = recognize_attachment("image", "演示.bmp", encoded)
            self.assertEqual((result["reader"], result["transcript"]), ("Tesseract 中文 OCR", "45各21"))
            self.assertEqual(run.call_args.args[0], ["fixture-tesseract", "stdin", "stdout", "-l", "chi_sim"])
            with Image.open(BytesIO(run.call_args.kwargs["input"])) as prepared:
                self.assertEqual((prepared.format, prepared.mode, prepared.size), ("PNG", "L", (12, 6)))
            run.side_effect = FileNotFoundError
            missing = recognize_attachment("image", "演示.bmp", encoded)
            self.assertEqual((missing["reader"], missing["transcript"]), (None, ""))
            self.assertIn("请对照原附件录入", missing["reason"])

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

    def test_silk_uses_installed_native_decoder_and_reports_launch_failure(self):
        root = self.ledger.path.parent
        codec = root / "local" / "silk-codec" / "silk"
        codec.parent.mkdir(parents=True)
        codec.touch()
        source = root / "测试语音.silk"

        def decode(command, **_options):
            self.assertEqual(command[:4], [str(codec), "decode", str(source), "-o"])
            with wave.open(command[4], "wb") as output:
                output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                output.writeframes(b"\x00\x01" * 320)

        with (patch("tools.media_import.sys.platform", "linux"),
              patch("tools.media_import.__file__", str(root / "tools" / "media_import.py")),
              patch.dict("os.environ", {"SIXCOUNT_SILK_CODEC": ""}),
              patch("tools.media_import.subprocess.run", side_effect=decode) as run):
            self.assertEqual(_decode_silk(source), root / "silk-decoded.wav")
            run.side_effect = PermissionError
            with self.assertRaisesRegex(RuntimeError, "解码组件无法启动"):
                _decode_silk(source)
            with patch.dict("os.environ", {"SIXCOUNT_SILK_CODEC": str(root / 'missing')}):
                with self.assertRaisesRegex(RuntimeError, "未安装 SILK"):
                    _decode_silk(source)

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
        self.receive(self.message(1, "text", "总数"), self.wechat)
        self.assertEqual(self.ledger.wechat_reply_counts("owner"), (0, 0))
        self.ledger.ingest(self.room, "manual-test", "测试者", "45各12")
        self.ledger.ingest(self.other, "manual-test", "测试者", "45各33")
        for seq, command in enumerate(("总数", "帮助", "状态", "查开奖"), 2):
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
