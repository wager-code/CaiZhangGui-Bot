import base64
import importlib.util
import re
import secrets
import sys
import time
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sixcount_commands import QUERY_COMMANDS
from sixcount_ledger import Ledger
from sixcount_report import draw_png, order_picture_pages
from tools.worker_server import WorkerServer


class ClientKeywordParityTests(unittest.TestCase):
    def test_order_picture_queries_render_saved_items_and_keep_group_permission(self):
        with TemporaryDirectory() as work:
            ledger = Ledger(Path(work) / "lookup-picture.sqlite3")
            room = ledger.save_chat("合成查询群", "group", "Macau", True, "lookup-picture@chatroom", True, "reader")
            alien = ledger.save_chat("其他合成群", "group", "Macau", True, "other-picture@chatroom", True, "reader")
            ledger.create_period("Macau", "2026327")
            ledger.create_period("HK", "2026/124")
            first = ledger.ingest(room, "first", "合成甲", "新澳 07 18各8\n单平码 03各6")["id"]
            latest = ledger.ingest(room, "latest", "合成乙", "新澳 45各31\n二中二 01 02各7\n香港 39各5")["id"]
            foreign = ledger.ingest(alien, "foreign", "合成丙", "09各88")["id"]
            ledger.save_command_alias(room, "lookup-picture@chatroom", "看订单图", "查单图片")
            with WorkerServer(("127.0.0.1", 0), ledger, None, token=secrets.token_urlsafe(32),
                              account_id="fixture-worker", chat_ids=[room, alien]) as worker:
                sequence = 0

                def ask(text, sender="reader", replay=False):
                    nonlocal sequence
                    sequence += 1
                    event = {"chat_id": room, "wechat_id": "lookup-picture@chatroom", "kind": "text",
                             "sender": "测试发令账号", "sender_key": sender, "content": text,
                             "create_time": int(time.time()), "sort_seq": sequence, "local_id": sequence, "shard": "fixture"}
                    self.assertTrue(worker.submit(event))
                    if replay:
                        self.assertTrue(worker.submit(event))
                    return claim()

                def claim():
                    request = {"id": uuid4().hex, "chat_id": room, "wechat_id": "lookup-picture@chatroom"}
                    result = worker.claim_reply(request)
                    if result:
                        self.assertEqual((result["chat_id"], result["wechat_id"]), (room, "lookup-picture@chatroom"))
                        worker.report_reply({"id": request["id"], "result": "sent"})
                        return result["parts"]
                    return None

                for text, order_id, original, detail in (
                        ("查单图片", latest, "新澳 45各31", (("特码  45", "31"), ("二中二  01、02", "7"), ("特码  39", "5"))),
                        (f"查单图片 #{first}", first, "新澳 07 18各8", (("特码  07", "8"), ("特码  18", "8"), ("单平码  03", "6"))),
                        (f"看订单图 ＃{first}", first, "新澳 07 18各8", (("特码  18", "8"),))):
                    with self.subTest(text=text), patch("sixcount_report.draw_png", wraps=draw_png) as render:
                        result = ask(text, replay=True)
                        self.assertIsNotNone(result, "authorized image command must produce a reply")
                        part, = result
                        with Image.open(BytesIO(base64.b64decode(part["png"]))) as png:
                            png.load()
                            self.assertEqual(png.format, "PNG")
                        text_ops = [op for op in render.call_args.args[0]["ops"] if op[0] == "text"]
                        labels = [op[3] for op in text_ops]
                        for label in ("下注原文", "识别明细", "金额", f"查单图片  #{order_id}", original):
                            self.assertIn(label, labels)
                        for item, amount in detail:
                            _, _, y, *_ = next(op for op in text_ops if op[3] == item)
                            self.assertIn(amount, [op[3] for op in text_ops if op[2] == y and op[1] > 900])
                        self.assertIsNone(claim())
                with patch("sixcount_report.draw_png", wraps=draw_png) as render:
                    result = ask(f"查单图片 #{foreign}")
                    self.assertIsNotNone(result, "an authorized lookup should return an empty-result message")
                    part, = result
                    self.assertIn("本会话找不到", part["text"])
                    render.assert_not_called()
                self.assertIsNone(ask("查单图片", sender="guest"))
                self.assertIsNone(ask("查单图片 #错误"))
                self.assertIn("45各31", ask("查单")[0]["text"])
                with patch("tools.wechat_connector.order_picture_images", side_effect=OSError):
                    self.assertIn("以下为文字查单", ask("查单图片")[0]["text"])
                self.assertEqual(len(ledger.search_orders(chat_id=room)["orders"]), 2)

    def test_order_picture_keeps_every_item_and_amount_across_pages(self):
        with TemporaryDirectory() as work:
            ledger = Ledger(Path(work) / "long-order-picture.sqlite3")
            room = ledger.save_chat("合成长订单群", "group", "Macau", enabled=True)
            ledger.create_period("Macau", "2026327")
            original = "01到20各2\n21到35各3\n36到49各5"
            result = ledger.ingest(room, "all-numbers", "合成客户", original)
            self.assertEqual(result["amount"], "155")
            order = ledger.lookup_order(room, result["id"], include_items=True)
            pages = list(order_picture_pages(order))
            self.assertEqual(len(pages), 3)
            for index, (page, (start, stop)) in enumerate(zip(pages, ((1, 17), (18, 40), (41, 49))), 1):
                text_ops = [op for op in page["ops"] if op[0] == "text"]
                labels = [op[3] for op in text_ops]
                self.assertIn(f"{index} / 3", labels)
                self.assertIn(f"本页第 {start}–{stop} 项 · {stop - start + 1} 项", labels)
                self.assertIn("识别明细", labels)
                self.assertIn("金额", labels)
                self.assertIn("合计 155", labels)
                items = [op for op in text_ops if op[3].startswith("特码  ")]
                self.assertEqual([op[3] for op in items], [f"特码  {number:02d}" for number in range(start, stop + 1)])
                for op, number in zip(items, range(start, stop + 1)):
                    amount, = [other[3] for other in text_ops if other[2] == op[2] and other[1] > 900]
                    self.assertEqual(amount, "2" if number <= 20 else "3" if number <= 35 else "5")
                if index == 1:
                    self.assertTrue(set(original.splitlines()) <= set(labels))

    def test_registered_keywords_and_order_from_the_existing_message_entry_point(self):
        with TemporaryDirectory() as work:
            ledger = Ledger(Path(work) / "keywords.sqlite3")
            room = ledger.save_chat("合成关键词群", "group", "Macau", True, "keyword-check@chatroom",
                                    True, "operator", rate_editor_id="operator")
            other = ledger.save_chat("另一个合成群", "group", "Macau", True, "other-check@chatroom")
            period = ledger.create_period("Macau", "2026327")
            with WorkerServer(("127.0.0.1", 0), ledger, None, token=secrets.token_urlsafe(32),
                              account_id="fixture-worker", chat_ids=[room]) as worker:
                seq = 0

                def submit(body, sender="operator"):
                    nonlocal seq
                    seq += 1
                    event = {"chat_id": room, "wechat_id": "keyword-check@chatroom", "kind": "text",
                             "sender": "合成验收人", "sender_key": sender, "content": body, "create_time": int(time.time()),
                             "sort_seq": seq, "local_id": seq, "shard": "fixture"}
                    self.assertTrue(worker.submit(event))
                    return event

                def claim():
                    request = {"id": uuid4().hex, "chat_id": room, "wechat_id": "keyword-check@chatroom"}
                    delivery = worker.claim_reply(request)
                    if delivery is None:
                        return None
                    self.assertEqual(delivery["chat_id"], room)
                    worker.report_reply({"id": request["id"], "result": "sent"})
                    return delivery["parts"]

                original = submit("45各31")
                self.assertTrue(worker.submit(original))
                self.assertEqual(claim(), [{"text": "#1收单 + 31"}])
                self.assertIsNone(claim())
                order, = ledger.overview(period)["orders"]
                self.assertEqual((order["amount"], order["items"][0]["content"]), ("31", [45]))
                submit("汇总")
                self.assertIsNone(claim())
                ledger.save_command_alias(room, "keyword-check@chatroom", "汇总", "总数")
                submit("汇总", "unauthorized")
                self.assertIsNone(claim())
                submit("汇总")
                alias, = claim()
                self.assertIn("新澳 2026327 · 总数", alias["text"])
                for command in ("总数", "总结"):
                    submit(command)
                    pending, = claim()
                    self.assertIn("\n【未开奖】", pending["text"])
                    self.assertIn("共 1 笔", pending["text"])
                    self.assertNotIn("赔付", pending["text"])
                ledger.store_draw(period, [1, 2, 3, 4, 5, 6, 45], "2026-11-28", "合成验收")
                order_number = f"查单 #{order['message_id']}"
                expected = {"帮助": "总数", "菜单": "总数", "状态": "已开奖", "总数": "31", "报表": "45各31",
                            "总结": "赔付", "查开奖": "特码 45", "查单": "45各31", order_number: "45各31", "设置费率": "特码"}
                for command in (*QUERY_COMMANDS, "查单", order_number, "设置费率"):
                    with self.subTest(command=command):
                        submit(command)
                        parts = claim()
                        self.assertTrue(parts)
                        if command in ("图片报表", "图片总结"):
                            for part in parts:
                                with Image.open(BytesIO(base64.b64decode(part["png"]))) as image:
                                    image.load()
                                    self.assertEqual(image.format, "PNG")
                                    self.assertGreater(min(image.size), 500)
                        else:
                            reply = "\n".join(part["text"] for part in parts)
                            self.assertIn(expected[command], reply)
                            if command == "总数":
                                self.assertIn("\n【已开奖】\n本会话入账 31", reply)
                                self.assertIn("赔付 1,426.00", reply)
                            if command == "总结":
                                self.assertIn("\n【已开奖 · 结算明细】\n开奖 2026-11-28", reply)
                                self.assertIn("中奖明细\n第 1 笔", reply)
                            if command in ("帮助", "菜单"):
                                self.assertNotIn("汇总", reply)

                submit("报表", "unauthorized")
                self.assertIsNone(claim())
                self.assertEqual(ledger.overview(period)["total"], "31")
                self.assertEqual(ledger.overview(period, other)["total"], "0")

    def test_native_workbench_previews_before_commit_and_renders_two_png_types(self):
        source = ROOT / "desktop" / "SixCount.CppPreview" / "local_workbench.py"
        spec = importlib.util.spec_from_file_location("cpp_local_workbench", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with TemporaryDirectory() as work:
            lab = module.Workbench(Path(work))
            raw = "新澳 45各31\n香港 39/5圆\n老澳 猴各数5"
            draft = lab.preview(raw, "Macau")
            self.assertIn("识别金额", draft["text"])
            self.assertIn("香港 · 5", draft["text"])
            self.assertIn("特码  45  金额 31", draft["text"])
            self.assertIn("本会话入账 0 · 共 0 笔", lab.report("Macau", "汇总")["text"])
            committed = lab.commit(draft["draft"])
            self.assertEqual(lab.commit(draft["draft"]), committed)
            self.assertIn("31 · 共 1 笔", lab.report("Macau", "汇总")["text"])
            self.assertEqual(lab.report("Macau", "汇总"), lab.report("Macau", "总数"))
            self.assertIn("5 · 共 1 笔", lab.report("HK", "汇总")["text"])
            rejected = lab.preview("没有金额的下单 45号", "Macau")
            self.assertNotIn("draft", rejected)
            self.assertEqual(lab.ledger.overview(lab.periods["Macau"])["total"], "31")
            ambiguous = lab.preview("1、07各8\n2、18各6", "Macau")
            self.assertIn("请核对文字开头的序号", ambiguous["text"])
            explicit = lab.preview("07各8\n18各6", "Macau")
            self.assertIn("识别金额  14", explicit["text"])
            self.assertNotIn("请核对文字开头的序号", explicit["text"])
            for body, amount in (("07 18各各40", "80"), ("香港 07 18各号:40", "80"),
                                 ("新澳 01 02 03\n04 05 06\n各数15", "90")):
                with self.subTest(body=body):
                    self.assertIn(f"识别金额  {amount}", lab.preview(body, "Macau")["text"])
            for body in ("01 02\n\n03 04\n各数15", "新澳 01 02\n香港 03 04\n各数15", "各号15"):
                self.assertNotIn("draft", lab.preview(body, "Macau"))
            original = "07 18各各40"
            prepared = lab.preview(original, "OldMacau")
            lab.commit(prepared["draft"])
            book = lab.ledger.overview(lab.periods["OldMacau"])
            self.assertEqual((book["total"], book["orders"][0]["body"]), ("100", original))
            self.assertIn("45各31   -1396", lab.report("Macau", "报表")["text"])
            reports = lab.report("Macau", "图片报表")["images"]
            self.assertEqual(len(reports), 1)
            for path in reports:
                with Image.open(path) as image:
                    image.load()
                    self.assertEqual(image.format, "PNG")
            self.assertIn("特码 45", lab.set_draw("Macau", "01 02 03 04 05 06 45")["text"])
            summary = lab.report("Macau", "图片总结")["images"]
            self.assertTrue(summary)
            with Image.open(summary[0]) as image:
                image.load()
                self.assertEqual(image.format, "PNG")

    def test_settlement_exports_filter_customer_and_show_original_recognition_and_pending(self):
        source = ROOT / "desktop" / "SixCount.CppPreview" / "local_workbench.py"
        spec = importlib.util.spec_from_file_location("cpp_settlement_workbench", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        day = "2026-11-28"
        with TemporaryDirectory() as work:
            lab = module.Workbench(Path(work))
            for customer, region, raw in (("演示甲", "Macau", "45各31"),
                                          ("演示乙", "Macau", "07 18各8"),
                                          ("演示乙", "HK", "09各5")):
                lab.commit(lab.preview(raw, region, day, customer)["draft"])
            self.assertEqual(lab.settlement_customers(day)["customers"], ["演示乙", "演示甲"])
            self.assertEqual(lab.settlement_customers("2026-11-27")["customers"], [])
            with self.assertRaisesRegex(module.RuleError, "尚无已开奖订单"):
                lab.settlement_document(day, "演示甲", "detail")
            lab.set_draw("Macau", "01 02 03 04 05 06 45", day)
            for customer, kind, expected_rows in (("演示甲", "totals", 1), ("演示乙", "detail", 2), ("", "totals", 3)):
                with self.subTest(customer=customer, kind=kind):
                    result = lab.settlement_document(day, customer, kind)
                    self.assertIn(f"· {expected_rows} 笔", result["text"])
                    path, = result["images"]
                    self.assertIn(result["image_name"], Path(path).name)
                    with Image.open(path) as picture:
                        picture.load()
                        self.assertEqual((picture.format, picture.width), ("PNG", 1620))

            ledger, periods, _ = lab.ledger_for(day)
            data = module.settlement_rows([ledger.overview(period) for period in periods.values()], "演示乙")
            self.assertEqual([row["raw"] for row in data["rows"]], ["07 18各8", "09各5"])
            self.assertEqual(data["rows"][0]["recognized"], ["特码 07 · 8", "特码 18 · 8"])
            self.assertEqual(str(data["totals"]["bet"]), "16")
            self.assertEqual((data["pending_count"], str(data["pending_bet"])), (1, "5"))
            self.assertIsNone(data["rows"][1]["net"])
            with self.assertRaisesRegex(module.RuleError, "没有已入账订单"):
                lab.settlement_document(day, "查无此人", "totals")

    def test_native_history_preserves_original_and_separates_customers_and_dates(self):
        source = ROOT / "desktop" / "SixCount.CppPreview" / "local_workbench.py"
        spec = importlib.util.spec_from_file_location("cpp_local_workbench_history", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with TemporaryDirectory() as work:
            lab = module.Workbench(Path(work))
            day, other_day = "2026-11-27", "2026-11-26"
            original = "新澳 07各10\n香港 18各6"
            for current, customer, raw in ((day, "合成甲", original), (day, "合成乙", "07各20"), (other_day, "合成甲", "07各99")):
                draft = lab.preview(raw, "Macau", current, customer)
                lab.commit(draft["draft"])
            narrow = lab.history(day, "合成甲", "HK", "18各6")["orders"]
            self.assertEqual([(order["id"], order["amount"]) for order in narrow], [(1, "16")])
            self.assertEqual(lab.history(other_day, "合成甲")["orders"][0]["amount"], "99")
            edit = {"id": 1, "revision": 0}
            self.assertNotIn("draft", lab.preview("07各40", "Macau", day, "合成甲", edit))
            draft = lab.preview("新澳 07各各40\n香港 18各6", "Macau", day, "合成甲", edit)
            self.assertIn("46", lab.commit(draft["draft"])["text"])
            revised = lab.order(day, 1)
            self.assertEqual(revised["revision"], 1)
            self.assertEqual(revised["original"], original)
            self.assertIn(original, revised["text"])
            self.assertIn("操作前金额 16", revised["text"])
            with self.assertRaisesRegex(ValueError, "已变更"):
                lab.void(day, 1, 0)
            lab.void(day, 1, 1)
            canceled = lab.order(day, 1)
            self.assertFalse(canceled["editable"])
            self.assertIn("已撤销", canceled["text"])
            self.assertIn("本会话入账 20", lab.report("Macau", "汇总", day)["text"])

    def test_native_history_exports_all_matching_originals_after_edits_and_voids(self):
        source = ROOT / "desktop" / "SixCount.CppPreview" / "local_workbench.py"
        spec = importlib.util.spec_from_file_location("cpp_local_workbench_export", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with TemporaryDirectory() as work:
            lab = module.Workbench(Path(work))
            day, other_day = "2026-11-27", "2026-11-26"
            original = "新澳 07各10\n香港 18各6"
            ledger, _, chats = lab.ledger_for(day)
            for index in range(53):
                result = ledger.ingest(chats["Macau"], f"original-{index}", "合成甲", original,
                                       prepare_input=module.prepare_local_order)
                self.assertEqual(result["status"], "posted")
            for remote_day, customer, raw in ((day, "合成乙", original), (day, "合成甲", "新澳 08各6"),
                                               (day, "合成甲", "香港 19各6"), (other_day, "合成甲", original)):
                draft = lab.preview(raw, "Macau", remote_day, customer)
                lab.commit(draft["draft"])
            edit = lab.preview("新澳 07各40\n香港 18各6", "Macau", day, "合成甲", {"id": 1, "revision": 0})
            lab.commit(edit["draft"])
            lab.void(day, 2, 0)

            first_page = lab.history(day, "合成甲", "HK", "18各6")
            self.assertEqual((len(first_page["orders"]), first_page["next"]), (50, 4))
            export = lab.export_history_originals(day, "合成甲", "HK", "18各6")
            self.assertEqual((export["count"], export["name"]), (53, f"{day}-订单原文.txt"))
            text = Path(export["path"]).read_bytes().decode("utf-8-sig")
            self.assertEqual(text.count(original), 53)
            self.assertEqual(re.findall(r"^#(\d+) ·", text, re.MULTILINE), [str(i) for i in range(53, 0, -1)])
            self.assertIn("#2 · 合成甲 · 已撤销", text)
            for excluded in ("07各40", "合成乙", "08各6", "19各6", other_day):
                self.assertNotIn(excluded, text)
            self.assertEqual(lab.export_history_originals(day, "无匹配", "", ""), {"count": 0})

    def test_native_number_boards_follow_customer_region_day_and_revisions(self):
        source = ROOT / "desktop" / "SixCount.CppPreview" / "local_workbench.py"
        spec = importlib.util.spec_from_file_location("cpp_local_workbench_boards", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with TemporaryDirectory() as work:
            lab = module.Workbench(Path(work))
            day, other_day = "2026-11-28", "2026-11-27"
            samples = ((day, "合成甲", "新澳 02各10\n香港 02各50"),
                       (day, "合成乙", "02各20\n17各10\n二中二 03 04各5"),
                       (other_day, "合成甲", "02各99"))
            for current, customer, raw in samples:
                draft = lab.preview(raw, "Macau", current, customer)
                lab.commit(draft["draft"])

            board = lab.number_boards(day, "Macau", "合成甲")
            single, overall = board["customer"], board["global"]
            self.assertEqual(set(board["customers"]), {"合成甲", "合成乙"})
            self.assertEqual((board["selected"], board["region"]), ("合成甲", "新澳"))
            self.assertEqual((single["total"], overall["total"]), ("10", "40"))
            self.assertEqual(len(board["labels"]), 49)
            self.assertIn(board["labels"][1]["wave"], "红蓝绿")
            self.assertEqual([row["number"] for row in overall["numbers"]], list(range(1, 50)))
            self.assertEqual(overall["numbers"][1], {"number": 2, "amount": "30", "payout": "1380", "net": "-1341"})
            self.assertEqual(single["numbers"][1]["net"], "-450")
            self.assertEqual(overall["risk_ascending"][:4], [2, 17, 1, 3])
            self.assertEqual(overall["risk_descending"][:3], [1, 3, 4])
            self.assertEqual((overall["profit"], overall["loss"]), (47, 2))
            self.assertEqual(lab.number_boards(day, "HK")["global"]["total"], "50")
            self.assertEqual(lab.number_boards(other_day, "Macau")["global"]["total"], "99")
            empty = lab.number_boards(other_day, "HK")
            self.assertEqual((empty["selected"], empty["global"]["loss"], empty["global"]["profit"]), ("", 0, 0))

            edit = {"id": 1, "revision": 0}
            draft = lab.preview("新澳 02各15\n香港 02各50", "Macau", day, "合成甲", edit)
            lab.commit(draft["draft"])
            self.assertEqual(lab.number_boards(day, "Macau")["global"]["numbers"][1]["amount"], "35")
            lab.void(day, 1, 1)
            canceled = lab.number_boards(day, "Macau", "合成甲")
            self.assertEqual(canceled["selected"], "合成甲")
            self.assertEqual(canceled["customer"]["total"], "0")
            self.assertEqual(canceled["global"]["numbers"][1]["amount"], "20")

    def test_native_combinations_use_ordered_objects_scoped_dates_and_legacy_payout(self):
        source = ROOT / "desktop" / "SixCount.CppPreview" / "local_workbench.py"
        spec = importlib.util.spec_from_file_location("cpp_local_workbench_combinations", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with TemporaryDirectory() as work:
            lab = module.Workbench(Path(work))
            day, other_day = "2026-11-28", "2026-11-27"
            original = "新澳 二中二 01 02各8\n二中二 02 01各2\n复式二中二 01 02 03每组4\n45各10\n香港 二中二 01 02各70"
            pending = lab.preview(original, "Macau", day, "合成甲")
            self.assertIn("识别金额  102", pending["text"])
            self.assertEqual(lab.combinations(day, "Macau")["count"], 0)
            lab.commit(pending["draft"])
            for raw in ("二中二 01 02各6\n二中二 03 49各4", "二中二 04 05各100"):
                draft = lab.preview(raw, "Macau", day, "合成乙")
                lab.commit(draft["draft"])
            lab.void(day, 3, 0)

            waiting = lab.combinations(day, "Macau")
            self.assertFalse(waiting["settled"])
            self.assertEqual(waiting["numbers"], [])
            self.assertEqual(waiting["bet"], "32")
            self.assertEqual(waiting["plays"], [{"id": "i2", "name": "二中二"}])
            self.assertEqual([(row["objects"], row["bet"]) for row in waiting["rows"]],
                             [("01、02", "18"), ("01、03", "4"), ("02、01", "2"), ("02、03", "4"), ("03、49", "4")])
            self.assertEqual(lab.combinations(day, "HK")["bet"], "70")
            self.assertEqual(lab.combinations(day, "Macau", "合成甲", "i2")["bet"], "22")

            lab.set_draw("Macau", "01 02 03 04 05 06 49", day)
            drawn = lab.combinations(day, "Macau", play="i2")
            self.assertTrue(drawn["settled"])
            self.assertEqual(drawn["numbers"], [1, 2, 3, 4, 5, 6, 49])
            self.assertEqual((drawn["bet"], drawn["payout"], drawn["net"]), ("32", "1680", "-1648"))
            self.assertEqual(drawn["rows"][0]["payout"], "1080")
            self.assertEqual(drawn["rows"][-1], {"play": "二中二", "objects": "03、49", "bet": "4", "payout": "0", "hit": False})
            self.assertEqual(lab.combinations(day, "Macau", "合成乙")["payout"], "360")
            self.assertFalse(lab.combinations(day, "HK")["settled"])

            batch = "复式二中二 " + " ".join(f"{number:02d}" for number in range(1, 16)) + "每组1"
            draft = lab.preview(batch, "Macau", other_day, "合成甲")
            lab.commit(draft["draft"])
            first = lab.combinations(other_day, "Macau")
            second = lab.combinations(other_day, "Macau", offset=first["next"])
            self.assertEqual((first["count"], first["first"], first["last"], first["previous"], first["next"]), (105, 1, 100, -1, 100))
            self.assertEqual((second["count"], second["first"], second["last"], second["previous"], second["next"]), (105, 101, 105, 0, -1))
            self.assertFalse({row["objects"] for row in first["rows"]} & {row["objects"] for row in second["rows"]})
            self.assertEqual((first["bet"], second["bet"]), ("105", "105"))
            with self.assertRaisesRegex(ValueError, "页码无效"):
                lab.combinations(other_day, "Macau", offset=1)

            draft = lab.preview("三中三 01 02 03各2", "Macau", other_day, "合成乙")
            lab.commit(draft["draft"])
            lab.set_draw("Macau", "01 02 03 04 05 06 45", other_day)
            filtered = lab.combinations(other_day, "Macau", play="i3")
            self.assertEqual({play["id"] for play in filtered["plays"]}, {"i2", "i3"})
            self.assertEqual((filtered["count"], filtered["bet"], filtered["payout"]), (1, "2", "1200"))
            self.assertEqual(lab.combinations(other_day, "Macau", "合成甲", "i3")["play"], "")

    def test_native_full_compound_preview_is_paged_without_posting_or_truncation(self):
        source = ROOT / "desktop" / "SixCount.CppPreview" / "local_workbench.py"
        spec = importlib.util.spec_from_file_location("cpp_local_workbench_compound_preview", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with TemporaryDirectory() as work:
            lab = module.Workbench(Path(work))
            day = "2026-11-28"
            draft = lab.preview("复式二中二 01到49每组1\n复式三中三 01到49每组1", "Macau", day)
            self.assertEqual((draft["page"], draft["pages"]), (0, 196))
            self.assertIn("识别金额  19600 · 共 19600 项", draft["text"])
            total = 0
            for page in range(draft["pages"]):
                view = lab.preview_page(draft["draft"], page)
                self.assertEqual(view["page"], page)
                page_rows = [line for line in view["text"].splitlines() if line.startswith("新澳 · ")]
                self.assertEqual(len(page_rows), 100)
                total += len(page_rows)
            self.assertEqual(total, 19600)
            self.assertIn("三中三  47、48、49  金额 1", view["text"])
            self.assertEqual(lab.combinations(day, "Macau")["count"], 0)
            with self.assertRaisesRegex(ValueError, "预览页码无效"):
                lab.preview_page(draft["draft"], 196)
            lab.commit(draft["draft"])
            self.assertEqual(lab.combinations(day, "Macau")["count"], 19600)
            with self.assertRaisesRegex(ValueError, "识别结果已经失效"):
                lab.preview_page(draft["draft"], 0)

            start = lab.order(day, 1)
            self.assertEqual((start["page"], start["pages"], start["revision"]), (0, 197, 0))
            self.assertEqual(start["original"], "复式二中二 01到49每组1\n复式三中三 01到49每组1")
            self.assertIn("二中二  1、2  金额 1  倍数 60", start["text"])
            middle = lab.order(day, 1, 101, revision=0)
            end = lab.order(day, 1, 196, revision=0)
            self.assertEqual((middle["page"], end["page"], end["amount"]), (101, 196, "19600"))
            self.assertNotEqual(start["text"], middle["text"])
            self.assertEqual(len(middle["text"].splitlines()), 100)
            self.assertIn("三中三  47、48、49  金额 1  倍数 600", end["text"])
            self.assertNotIn("三中三  47、48、49", start["text"])
            with self.assertRaisesRegex(ValueError, "明细页码无效"):
                lab.order(day, 1, 197, revision=0)
            lab.void(day, 1, 0)
            with self.assertRaisesRegex(ValueError, "订单已变更"):
                lab.order(day, 1, 196, revision=0)
            canceled = lab.order(day, 1)
            self.assertEqual((canceled["revision"], canceled["editable"]), (1, False))
            self.assertIn("第 1 次撤销", canceled["text"])
            self.assertIn("操作前金额 19600", canceled["text"])

    def test_native_transfer_registers_per_item_with_retries_and_restores_balance(self):
        source = ROOT / "desktop" / "SixCount.CppPreview" / "local_workbench.py"
        spec = importlib.util.spec_from_file_location("cpp_local_workbench_transfer", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with TemporaryDirectory() as work:
            lab = module.Workbench(Path(work))
            day = "2026-11-28"
            draft = lab.preview("新澳 01各100\n新澳 02各80\n香港 03各30", "Macau", day, "合成客户")
            lab.commit(draft["draft"])
            original = lab.transfer_view(day, 1, "Macau")
            self.assertEqual((original["allocated"], original["retained"]), ("0", "180"))
            self.assertEqual(original["regions"], [{"id": "Macau", "name": "新澳"}, {"id": "HK", "name": "香港"}])
            self.assertFalse(original["can_void"])
            self.assertIn("暂无飞单登记", lab.transfer_view(day, 1, "Macau", "transfers")["text"])

            fields = (day, 1, "Macau", 0, "合成接手甲", "1 30\n2 25% 47 6", "request-a")
            first = lab.register_trial_transfer(*fields)
            self.assertEqual((first["id"], first["duplicate"]), (1, False))
            self.assertTrue(lab.register_trial_transfer(*fields)["duplicate"])
            with self.assertRaisesRegex(ValueError, "登记标识重复"):
                lab.register_trial_transfer(*fields[:-2], "1 20", fields[-1])
            with self.assertRaisesRegex(ValueError, "超过剩余"):
                lab.register_trial_transfer(day, 1, "Macau", 0, "合成接手乙", "1 71", "request-over")
            history = lab.transfer_view(day, 1, "Macau", "transfers")
            self.assertEqual((history["allocated"], history["retained"]), ("50", "130"))
            self.assertIn("#1  合成接手甲", history["text"])
            self.assertIn("明细 1 · 30 · 倍数 46 · 返水 4%", history["text"])
            self.assertIn("明细 2 · 20 · 倍数 47 · 返水 6%", history["text"])
            self.assertEqual(lab.transfer_view(day, 1, "HK")["retained"], "30")
            self.assertFalse(lab.order(day, 1)["editable"])
            self.assertIn("此原单有生效飞单", lab.order(day, 1)["text"])

            second = lab.register_trial_transfer(day, 1, "Macau", 0, "合成接手乙", "1 70", "request-b")
            self.assertEqual(second["id"], 2)
            with self.assertRaisesRegex(ValueError, "不属于当前"):
                lab.void_trial_transfer(day, 1, "HK", "#1", "合成撤销")
            lab.void_trial_transfer(day, 1, "Macau", "#1", "合成撤销")
            self.assertTrue(lab.void_trial_transfer(day, 1, "Macau", 1, "合成撤销")["duplicate"])
            restored = lab.transfer_view(day, 1, "Macau")
            self.assertEqual((restored["allocated"], restored["retained"]), ("70", "110"))
            self.assertIn("可飞 30 / 原金额 100", restored["text"])
            self.assertIn("已撤销 · 合成撤销", lab.transfer_view(day, 1, "Macau", "transfers")["text"])
            self.assertEqual(lab.order(day, 1)["amount"], "210")
            lab.set_draw("Macau", "01 02 03 04 05 06 49", day)
            locked = lab.transfer_view(day, 1, "Macau")
            self.assertEqual((locked["can_register"], locked["can_void"]), (False, False))
            with self.assertRaisesRegex(ValueError, "已开奖"):
                lab.void_trial_transfer(day, 1, "Macau", 2, "合成撤销")

            other_day = "2026-11-27"
            draft = lab.preview("复式二中二 01到09每组1", "Macau", other_day)
            lab.commit(draft["draft"])
            items = lab.transfer_view(other_day, 1, "Macau", "items", 1)
            self.assertEqual(items["pages"], 2)
            self.assertIn("36. 二中二", items["text"])
            allocations = "\n".join(f"{position} 1" for position in range(1, 37))
            lab.register_trial_transfer(other_day, 1, "Macau", 0, "合成接手", allocations, "request-combinations")
            history = lab.transfer_view(other_day, 1, "Macau", "transfers", 1)
            self.assertEqual((history["pages"], history["retained"], history["can_register"]), (2, "0", False))
            self.assertIn("明细 36 · 1", history["text"])
            lab.void_trial_transfer(other_day, 1, "Macau", 1, "合成撤销")
            self.assertTrue(lab.order(other_day, 1)["editable"])

    def test_native_recipient_reconciles_draw_and_cash_without_crossing_scope(self):
        source = ROOT / "desktop" / "SixCount.CppPreview" / "local_workbench.py"
        spec = importlib.util.spec_from_file_location("cpp_local_workbench_recipient", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with TemporaryDirectory() as work:
            lab = module.Workbench(Path(work))
            day = "2026-11-28"
            self.assertEqual(lab.recipient_board(day, "Macau")["recipient"], "")
            draft = lab.preview("新澳 01各100\n新澳 02各50\n香港 03各30", "Macau", day)
            lab.commit(draft["draft"])
            lab.register_trial_transfer(day, 1, "Macau", 0, "合成接手甲", "1 80 47 3", "transfer-a")
            lab.register_trial_transfer(day, 1, "Macau", 0, "合成接手乙", "2 15", "transfer-b")
            lab.register_trial_transfer(day, 1, "HK", 0, "合成接手甲", "1 5", "transfer-hk")
            lab.record_trial_cash(day, "Macau", "合成接手甲", "paid", "10", "合成预付", "cash-paid")
            received = (day, "Macau", "合成接手甲", "received", "150", "合成收款", "cash-received")
            receipt = lab.record_trial_cash(*received)
            self.assertTrue(lab.record_trial_cash(*received)["duplicate"])
            with self.assertRaisesRegex(ValueError, "登记标识重复"):
                lab.record_trial_cash(*received[:-3], "151", *received[-2:])

            pending = lab.recipient_board(day, "Macau", "合成接手甲")
            self.assertEqual(set(pending["recipients"]), {"合成接手甲", "合成接手乙"})
            self.assertEqual(pending["totals"], {"principal": "80", "estimated_rebate": "2.4", "payout": None,
                             "due": None, "received": "150", "paid": "10", "cash_net": "140", "outstanding": None})
            self.assertEqual(pending["outstanding"], "尚待开奖")
            self.assertEqual([row["kind"] for row in pending["rows"]], ["收款", "付款"])
            with self.assertRaisesRegex(ValueError, "不属于当前"):
                lab.void_trial_cash(day, "HK", "合成接手甲", receipt["id"], "合成撤销")
            with self.assertRaisesRegex(ValueError, "不属于当前"):
                lab.void_trial_cash(day, "Macau", "合成接手乙", receipt["id"], "合成撤销")
            with self.assertRaisesRegex(ValueError, "不属于当前"):
                lab.void_trial_cash("2026-11-27", "Macau", "合成接手甲", receipt["id"], "合成撤销")

            lab.set_draw("Macau", "03 04 05 06 07 08 01", day)
            drawn = lab.recipient_board(day, "Macau", "合成接手甲", "transfers")
            self.assertEqual((drawn["totals"]["payout"], drawn["settlement"], drawn["outstanding"]),
                             ("3760", "结算应收 3682.4", "尚应收 3542.4"))
            self.assertIn("47 倍 · 返水 3% · 派彩 3760", drawn["rows"][1]["details"])
            owing = lab.recipient_board(day, "Macau", "合成接手乙")
            self.assertEqual((owing["settlement"], owing["outstanding"]), ("结算应付 14.4", "尚应付 14.4"))
            self.assertIsNone(lab.recipient_board(day, "HK", "合成接手甲")["totals"]["payout"])

            lab.void_trial_cash(day, "Macau", "合成接手甲", receipt["id"], "合成撤销")
            corrected = lab.recipient_board(day, "Macau", "合成接手甲")
            self.assertEqual((corrected["totals"]["received"], corrected["outstanding"]), ("0", "尚应收 3692.4"))
            self.assertTrue(corrected["rows"][0]["voided"])
            self.assertIn("合成撤销", corrected["rows"][0]["details"])
            self.assertTrue(lab.void_trial_cash(day, "Macau", "合成接手甲", receipt["id"], "合成撤销")["duplicate"])
