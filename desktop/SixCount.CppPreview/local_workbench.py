"""Run the existing recognition and report engines in a temporary local ledger."""

import contextlib
import json
import re
import sys
from datetime import date, datetime
from decimal import localcontext
from itertools import chain, islice
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT), str(Path(__file__).resolve().parent)]

from engine import RuleError, dec, fmt
from local_order_formats import prepare_local_order
from local_settlement import DOCUMENTS, settlement_images, settlement_rows
from sixcount_commands import canonical_command
from sixcount_ledger import Ledger, REGIONS, label
from sixcount_report import bet_report_image, report_images
from tools.wechat_connector import report_lines


LIST_PREFIX = re.compile(r"^\s*([1-9][0-9]?)\s*[、.．)）]\s*(?:0?[1-9]|[1-4][0-9])\s*(?:各|每)")
COMBINATION_PAGE_SIZE = 100
PREVIEW_PAGE_SIZE = 100
ORDER_DETAIL_PAGE_LINES = 100
ORDER_DETAIL_PAGE_CHARS = 9000
TRANSFER_PAGE_SIZE = 30
RECIPIENT_PAGE_SIZE = 30
POSITION_NUMBER_PLAYS = {"pnum", "i2", "i3", "i23", "i4", "special_pair", "soft_pair"}


def numbering_notice(raw):
    matches = [LIST_PREFIX.match(line) for line in raw.splitlines() if line.strip()]
    if len(matches) > 1 and all(match and int(match[1]) == index for index, match in enumerate(matches, 1)):
        return "请核对文字开头的序号。本次解析将它们作为选号。若只是列表序号，请删掉前缀后重新预览。\n\n"
    return ""


def order_detail_pages(blocks):
    pages, page = [], []
    size = 0
    for block in blocks:
        for line in block.split("\n"):
            for start in range(0, max(1, len(line)), ORDER_DETAIL_PAGE_CHARS):
                part = line[start:start + ORDER_DETAIL_PAGE_CHARS]
                if page and (len(page) >= ORDER_DETAIL_PAGE_LINES or size + 1 + len(part) > ORDER_DETAIL_PAGE_CHARS):
                    pages.append("\n".join(page))
                    page, size = [], 0
                size += len(part) + bool(page)
                page.append(part)
    if page:
        pages.append("\n".join(page))
    return pages


class Workbench:
    def __init__(self, path):
        self.root = path
        self.today = date.today().isoformat()
        self.days = {}
        self.ledger, self.periods, self.chats = self.ledger_for(self.today)
        self.draft = None
        self.saved = None

    @staticmethod
    def open_ledger(path, day):
        ledger = Ledger(path)
        periods = {region: ledger.create_period(region, day, day) for region in REGIONS}
        chats = {region: ledger.save_chat(f"本机试算 · {label}", "group", region, enabled=True)
                 for region, label in REGIONS.items()}
        return ledger, periods, chats

    def date_key(self, day):
        if day is None:
            return self.today
        day = day.strip()
        try:
            if date.fromisoformat(day).isoformat() == day:
                return day
        except ValueError:
            pass
        raise RuleError("统计日请填写有效的年-月-日，例如 " + self.today + "。")

    def ledger_for(self, day):
        if day not in self.days:
            self.days[day] = self.open_ledger(self.root / f"trial-{day}.sqlite3", day)
        return self.days[day]

    def preview(self, raw, region, day=None, customer="本机试算", edit=None):
        self.draft = None
        day, customer = self.date_key(day), label(customer, "客户名称", 64)
        if not raw.strip():
            raise RuleError("请先输入需要识别的原文。")
        if edit:
            selected = self.order(day, edit["id"])
            if not selected["editable"] or selected["revision"] != edit["revision"]:
                raise RuleError("订单已变更或不能编辑，请从操作详单重新打开。")
            if (customer, region) != (selected["customer"], selected["region"]):
                raise RuleError("改单须使用原单的客户、地区和统计日。")
        with TemporaryDirectory(dir=self.root) as folder:
            ledger, periods, chats = self.open_ledger(Path(folder) / "preview.sqlite3", day)
            number = uuid4().hex
            outcome = ledger.ingest(chats[region], number, customer, raw, prepare_input=prepare_local_order)
            if outcome["status"] != "posted":
                return {"text": f"待核对\n{outcome['reason']}"}
            groups = []
            regions = set()
            for code, period in periods.items():
                board = ledger.overview(period, chats[region])
                for order in board["orders"]:
                    regions.add(code)
                    lines = []
                    for item in order["items"]:
                        play_name = board["play_names"].get(item["play"], item["play"])
                        objects = item["content"]
                        if isinstance(objects, list):
                            objects = "、".join(map(str, objects))
                        lines.append(f"{play_name}  {objects}  金额 {item['amount']}  倍数 {item['odds']}")
                    groups.append((REGIONS[code], order["amount"], lines))
        if edit and regions != set(selected["regions"]):
            return {"text": "待核对\n改单须保留原单包含的地区。"}

        heading = numbering_notice(raw) + f"识别金额  {outcome['amount']}"
        line_count = sum(len(lines) for _, _, lines in groups)
        if line_count <= PREVIEW_PAGE_SIZE:
            sections = ["\n".join((f"{name} · {amount}", *lines)) for name, amount, lines in groups]
            pages = ["\n\n".join((heading, *sections))]
        else:
            scope = " · ".join(f"{name} {amount}" for name, amount, _ in groups)
            heading += f" · 共 {line_count} 项\n{scope}\n\n"
            details = [f"{name} · {line}" for name, _, lines in groups for line in lines]
            pages = [heading + "\n".join(details[start:start + PREVIEW_PAGE_SIZE])
                     for start in range(0, line_count, PREVIEW_PAGE_SIZE)]
        self.draft = (number, region, raw, day, customer, edit, pages)
        return self.preview_page(number, 0) | {"draft": number}

    def preview_page(self, draft, page):
        if not self.draft or self.draft[0] != draft:
            raise RuleError("识别结果已经失效，请重新预览。")
        pages = self.draft[-1]
        if type(page) is not int or not 0 <= page < len(pages):
            raise RuleError("预览页码无效。")
        return {"text": pages[page], "page": page, "pages": len(pages)}

    def commit(self, draft):
        if self.saved and self.saved[0] == draft:
            return self.saved[1]
        if not self.draft or self.draft[0] != draft:
            raise RuleError("识别结果已经失效，请重新预览。")
        number, region, raw, day, customer, edit, _ = self.draft
        ledger, _, chats = self.ledger_for(day)
        if edit:
            ledger.change_order(edit["id"], edit["revision"], "amend", "本机试算修正", raw, prepare_input=prepare_local_order)
            revised = self.order(day, edit["id"])
            reply = {"text": f"订单 #{edit['id']} 已改单\n修正后金额 {revised['amount']}"}
        else:
            outcome = ledger.ingest(chats[region], number, customer, raw, prepare_input=prepare_local_order)
            if outcome["status"] != "posted":
                raise RuleError(outcome["reason"])
            reply = {"text": f"本机试算已记入 #{outcome['id']}\n合计金额 {outcome['amount']}\n{day} · {customer}"}
        self.saved = number, reply
        self.draft = None
        return reply

    def report(self, region, command, day=None):
        ledger, periods, _ = self.ledger_for(self.date_key(day))
        board = ledger.overview(periods[region])
        command = canonical_command(command)
        if command not in ("报表", "图片报表", "总结", "图片总结", "总数", "状态", "查开奖"):
            raise RuleError("请选择一个可用的报表或查询。")
        if command in ("图片报表", "图片总结"):
            destination = self.root / uuid4().hex
            destination.mkdir()
            images = ([bet_report_image(destination, board)] if command == "图片报表"
                      else list(report_images(destination, board)))
            return {"text": f"已生成{command}，共 {len(images)} 张。",
                    "images": [str(path) for path in images]}
        title, rows = report_lines(board, command)
        return {"text": "\n".join((title, *rows))}

    def settlement_customers(self, day):
        day = self.date_key(day)
        if day not in self.days:
            return {"customers": []}
        ledger, _, _ = self.days[day]
        with ledger.connect() as db:
            customers = [name for name, in db.execute("""SELECT DISTINCT m.sender FROM message m
                JOIN entry e ON e.message_id=m.id WHERE m.status='posted' ORDER BY m.sender""")]
        return {"customers": customers}

    def settlement_document(self, day, customer, kind):
        day = self.date_key(day)
        customer = label(customer, "客户名称", 64, optional=True)
        if not isinstance(kind, str) or kind not in DOCUMENTS:
            raise RuleError("请选择可用的结算图。")
        ledger, periods, _ = self.ledger_for(day)
        data = settlement_rows([ledger.overview(period) for period in periods.values()], customer)
        destination = self.root / uuid4().hex
        destination.mkdir()
        images = [str(path) for path in settlement_images(destination, data, kind, day, customer)]
        title = DOCUMENTS[kind]
        return {"text": f"{title} · {customer or '全部客户'}\n{day} · {len(data['rows'])} 笔 · {len(images)} 张 PNG",
                "images": images, "image_name": f"{title}-{day}"}

    def number_boards(self, day, region, customer=""):
        day = self.date_key(day)
        ledger, periods, _ = self.ledger_for(day)
        board = ledger.number_boards(periods[region], customer)
        for scope in ("customer", "global"):
            view = board[scope]
            rows = view["numbers"]
            view["risk_ascending"] = [row["number"] for row in sorted(rows, key=lambda row: (dec(row["net"]), row["number"]))]
            view["risk_descending"] = [row["number"] for row in sorted(rows, key=lambda row: (-dec(row["net"]), row["number"]))]
            view["profit"] = sum(dec(row["net"]) > 0 for row in rows)
            view["loss"] = sum(dec(row["net"]) < 0 for row in rows)
        return board | {"day": day, "region": REGIONS[region]}

    def combinations(self, day, region, customer="", play="", offset=0):
        day = self.date_key(day)
        customer = label(customer, "客户名称", 64, optional=True)
        play = label(play, "玩法", 64, optional=True)
        if type(offset) is not int or offset < 0 or offset % COMBINATION_PAGE_SIZE:
            raise RuleError("页码无效，请重新查询。")

        ledger, periods, _ = self.ledger_for(day)
        board = ledger.overview(periods[region])
        entries = [(order["client_name"], item) for order in board["orders"] for item in order["items"]
                   if item["play"] not in ("std", "tx_std", "pt_std")]
        customers = sorted({name for name, _ in entries})
        customer = customer if customer in customers else ""
        scoped = [item for name, item in entries if not customer or name == customer]
        labels = board["play_names"]
        plays = sorted({item["key"] for item in scoped}, key=lambda key: (labels.get(key, key), key))
        play = play if play in plays else ""

        grouped = {}
        for item in scoped:
            if play and item["key"] != play:
                continue
            key = (item["key"], tuple(item["content"]))
            row = grouped.setdefault(key, {"kind": item["play"], "bet": dec(0), "payout": dec(0), "hit": False})
            row["bet"] += dec(item["amount"])

        settled = board["settlement"] is not None
        if settled:
            for line in board["settlement"]["complex_page"]["lines"]:
                key = (line["key"], tuple(line["content"]))
                if key in grouped and (not customer or line["client"] == customer):
                    grouped[key]["payout"] += dec(line["payout"])
                    grouped[key]["hit"] |= line["hit"]

        bet = sum(row["bet"] for row in grouped.values())
        payout = sum(row["payout"] for row in grouped.values())
        rows = []
        for (key, content), row in grouped.items():
            padded = row["kind"] in POSITION_NUMBER_PLAYS or row["kind"].startswith("nhit")
            objects = "、".join(f"{value:02d}" if padded else str(value) for value in content)
            rows.append({"play": labels.get(key, key), "objects": objects, "bet": fmt(row["bet"]),
                         "payout": fmt(row["payout"]), "hit": row["hit"]})
        rows.sort(key=lambda row: (row["play"], row["objects"]))
        count = len(rows)
        last_offset = max(0, (count - 1) // COMBINATION_PAGE_SIZE * COMBINATION_PAGE_SIZE)
        offset = min(offset, last_offset)
        end = min(offset + COMBINATION_PAGE_SIZE, count)
        return {"day": day, "region": REGIONS[region], "customer": customer, "customers": customers,
                "play": play, "plays": [{"id": key, "name": labels.get(key, key)} for key in plays],
                "settled": settled, "numbers": board["draw"]["numbers"] if settled else [],
                "bet": fmt(bet), "payout": fmt(payout), "net": fmt(bet - payout),
                "count": count, "first": offset + 1 if count else 0, "last": end,
                "previous": offset - COMBINATION_PAGE_SIZE if offset else -1,
                "next": end if end < count else -1, "rows": rows[offset:end]}

    def set_draw(self, region, raw, day=None):
        parts = re.split(r"[\s,，、]+", raw.strip())
        if len(parts) != 7 or not all(re.fullmatch(r"[0-9]{1,2}", n) for n in parts):
            raise RuleError("请输入 7 个开奖号码，前 6 个平码，最后 1 个特码。")
        day = self.date_key(day)
        ledger, periods, _ = self.ledger_for(day)
        ledger.store_draw(periods[region], [int(n) for n in parts], day, "本机试算")
        self.draft = None
        return self.report(region, "查开奖", day)

    def matching_history(self, day, customer, region, query, before=None):
        if day not in self.days:
            return
        customer = label(customer, "客户名称", 64, optional=True)
        ledger, _, _ = self.days[day]
        region_label = REGIONS[region] if region else ""
        while True:
            page = ledger.search_orders(text=query, before=before)
            for row in page["orders"]:
                if row["status"] not in ("posted", "void") or (customer and row["sender"] != customer):
                    continue
                if region_label and not any(scope["region"] == region_label for scope in row["scopes"]):
                    continue
                yield row
            before = page["next_before"]
            if before is None:
                break

    def history(self, day, customer="", region="", query="", before=None):
        day = self.date_key(day)
        if day not in self.days:
            return {"orders": []}
        results = []
        for row in islice(self.matching_history(day, customer, region, query, before), 51):
            scopes = row["scopes"]
            results.append({"id": row["id"], "customer": row["sender"], "day": day,
                            "regions": " / ".join(scope["region"] for scope in scopes),
                            "amount": fmt(sum(dec(scope["amount"]) for scope in scopes)),
                            "raw": row["corrected"] or row["body"], "status": row["status"]})
        return {"orders": results[:50], "next": results[49]["id"] if len(results) > 50 else 0}

    def export_history_originals(self, day, customer, region, query):
        day = self.date_key(day)
        rows = self.matching_history(day, customer, region, query)
        first = next(rows, None)
        if first is None:
            return {"count": 0}

        path = self.root / "history-originals.txt"
        with path.open("w", encoding="utf-8-sig", newline="") as output:
            output.write(f"本机试算订单原文 · {day}\n\n")
            for count, row in enumerate(chain((first,), rows), 1):
                status = "已撤销" if row["status"] == "void" else "已记入试算"
                output.write(f"#{row['id']} · {row['sender']} · {status}\n{row['body']}\n\n")
        return {"path": str(path), "name": f"{day}-订单原文.txt", "count": count}

    def order(self, day, order_id, page=0, revision=None):
        day = self.date_key(day)
        if type(page) is not int or page < 0:
            raise RuleError("明细页码无效。")
        if day not in self.days:
            raise RuleError("该统计日找不到这笔订单。")
        ledger, _, _ = self.days[day]
        with ledger.connect() as db:
            record = db.execute("SELECT * FROM message WHERE id=? AND status IN ('posted','void')", (order_id,)).fetchone()
            if not record:
                raise RuleError("该统计日找不到这笔订单。")
            rows = db.execute("""SELECT e.*, p.region, d.period_id AS drawn,
                EXISTS(SELECT 1 FROM outgoing_transfer t WHERE t.entry_id=e.id AND t.voided_at IS NULL) AS active_transfer
                FROM entry e
                JOIN period p ON p.id=e.period_id LEFT JOIN draw d ON d.period_id=p.id
                WHERE e.message_id=? ORDER BY e.id""", (order_id,)).fetchall()
            changes = db.execute("SELECT * FROM order_change WHERE message_id=? ORDER BY revision DESC", (order_id,)).fetchall()
        latest_revision = changes[0]["revision"] if changes else 0
        if revision is not None and revision != latest_revision:
            raise RuleError("订单已变更，请关闭明细后重新打开。")
        lines = [f"#{order_id} · {record['sender']} · {day}", "已撤销" if record["status"] == "void" else "已记入试算",
                 "", "原文", record["body"]]
        has_transfer = any(row["active_transfer"] for row in rows)
        drawn = any(row["drawn"] for row in rows)
        if drawn:
            lines.insert(2, "相关期号已开奖，原单已锁定。")
        elif has_transfer:
            lines.insert(2, "此原单有生效飞单，撤销相应飞单后可改单或撤销原单。")
        if record["corrected"]:
            lines.extend(("", "当前版本", record["corrected"]))
        for change in changes:
            before = json.loads(change["before_order"])
            action = "改单" if change["action"] == "amend" else "撤销"
            lines.extend(("", f"第 {change['revision']} 次{action} · {change['reason']}", f"操作前金额 {before['total']}", before["text"]))
        labels = ledger._transfer_play_names()
        for row in rows:
            lines.extend(("", f"{REGIONS[row['region']]} · {row['amount']}"))
            for item in json.loads(row["items"]):
                content = item["content"]
                if isinstance(content, list):
                    content = "、".join(map(str, content))
                lines.append(f"{labels.get(item['play'], item['play'])}  {content}  金额 {item['amount']}  倍数 {item['odds']}  返水 {item['rebate']}")
        pages = order_detail_pages(lines)
        if page >= len(pages):
            raise RuleError("明细页码无效。")
        editable = bool(rows) and record["status"] == "posted" and not has_transfer and not drawn
        return {"text": pages[page], "page": page, "pages": len(pages), "original": record["body"],
                "day": day, "customer": record["sender"], "id": order_id,
                "raw": record["corrected"] or record["body"], "region": record["default_region"],
                "regions": [row["region"] for row in rows], "amount": fmt(sum(dec(row["amount"]) for row in rows)),
                "revision": latest_revision, "editable": editable}

    def void(self, day, order_id, revision):
        day = self.date_key(day)
        self.order(day, order_id)
        self.days[day][0].change_order(order_id, revision, "void", "本机试算撤销")
        self.draft = None
        return {"text": f"已撤销订单 #{order_id}，原文和操作记录已保留。"}

    def transfer_scope(self, day, order_id, region):
        day = self.date_key(day)
        if day not in self.days:
            raise RuleError("该统计日找不到这笔订单。")
        ledger, _, _ = self.days[day]
        with ledger.connect() as db:
            entries = db.execute("""SELECT e.id, p.region, m.sender FROM entry e
                JOIN period p ON p.id=e.period_id JOIN message m ON m.id=e.message_id
                WHERE m.id=? AND m.status IN ('posted','void') ORDER BY e.id""", (order_id,)).fetchall()
        if not entries:
            raise RuleError("该统计日找不到这笔订单。")
        entry = next((row for row in entries if row["region"] == region), None) if region else entries[0]
        if entry is None:
            raise RuleError("该订单没有此地区的明细。")
        return ledger, entry, entries

    def transfer_view(self, day, order_id, region="", section="items", page=0):
        if section not in ("items", "transfers") or type(page) is not int or page < 0:
            raise RuleError("飞单明细页无效。")
        ledger, entry, entries = self.transfer_scope(day, order_id, region)
        record = ledger.transfer_history(entry["id"])
        lines = []
        if section == "items":
            for item in record["items"]:
                objects = "、".join(map(str, item["content"]))
                lines.append(f"{item['position']}. {item['name']} {objects}  ·  可飞 {item['available']} / 原金额 {item['amount']}"
                             f"\n    倍数 {item['odds']} · 返水 {item['rebate']}%")
        else:
            with localcontext() as context:
                context.prec = 80
                for transfer in record["transfers"]:
                    amount = fmt(sum(dec(line["amount"]) for line in transfer["lines"]))
                    state = f"已撤销 · {transfer['void_reason']}" if transfer["voided_at"] else "已登记"
                    added = datetime.fromisoformat(transfer["created_at"]).astimezone().strftime("%m-%d %H:%M")
                    lines.append(f"#{transfer['id']}  {transfer['recipient']}  ·  合计 {amount} · {state} · {added}")
                    for line in transfer["lines"]:
                        lines.append(f"    #{transfer['id']} 明细 {line['position']} · {line['amount']} · 倍数 {line['odds']} · 返水 {line['rebate']}%")
        pages = max(1, (len(lines) + TRANSFER_PAGE_SIZE - 1) // TRANSFER_PAGE_SIZE)
        page = min(page, pages - 1)
        selected = lines[page * TRANSFER_PAGE_SIZE:(page + 1) * TRANSFER_PAGE_SIZE]
        return {"day": day, "id": order_id, "customer": entry["sender"], "region": entry["region"],
                "region_name": REGIONS[entry["region"]],
                "regions": [{"id": row["region"], "name": REGIONS[row["region"]]} for row in entries],
                "revision": record["revision"], "editable": record["editable"],
                "can_register": record["editable"] and dec(record["retained"]) > 0,
                "can_void": record["editable"] and any(not row["voided_at"] for row in record["transfers"]),
                "allocated": record["allocated"], "retained": record["retained"],
                "section": section, "page": page, "pages": pages,
                "text": "\n".join(selected) or "本地区暂无飞单登记。"}

    def register_trial_transfer(self, day, order_id, region, revision, recipient, allocations, request_id):
        ledger, entry, _ = self.transfer_scope(day, order_id, region)
        request_id = label(request_id, "登记标识", 64)
        if not isinstance(allocations, str) or len(allocations) > 20000:
            raise RuleError("飞单分配请输入不超过 20000 字的明细，可分批登记。")
        lines = []
        for number, raw in enumerate(allocations.splitlines(), 1):
            fields = raw.replace("，", " ").split()
            if not fields:
                continue
            if len(fields) not in (2, 3, 4) or not re.fullmatch(r"[1-9][0-9]{0,8}", fields[0]):
                raise RuleError(f"第 {number} 行请填写明细序号和金额或比例。")
            value = fields[1]
            rule = {"percent": value[:-1]} if value.endswith(("%", "％")) else {"amount": value}
            rule["position"] = int(fields[0])
            for key, value in zip(("odds", "rebate"), fields[2:]):
                if value != "-":
                    rule[key] = value
            lines.append(rule)
        result = ledger.register_transfer(entry["id"], revision, recipient, lines, request_id)
        return result | {"text": f"飞单 #{result['id']} 已登记，账面已更新。"}

    def void_trial_transfer(self, day, order_id, region, transfer_id, reason):
        token = str(transfer_id).strip()
        if not re.fullmatch(r"#?[1-9][0-9]{0,9}", token):
            raise RuleError("请填写登记记录中的飞单编号，例如 #1。")
        transfer_id = int(token.lstrip("#"))
        ledger, entry, _ = self.transfer_scope(day, order_id, region)
        with ledger.connect() as db:
            if not db.execute("SELECT 1 FROM outgoing_transfer WHERE id=? AND entry_id=?", (transfer_id, entry["id"])).fetchone():
                raise RuleError("此飞单不属于当前订单和地区。")
        result = ledger.void_transfer(transfer_id, reason)
        return result | {"text": f"飞单 #{transfer_id} 已撤销，可飞金额已更新。"}

    def recipient_period(self, day, region):
        day = self.date_key(day)
        if region not in REGIONS:
            raise RuleError("请选择有效的对账地区。")
        ledger, periods, _ = self.ledger_for(day)
        return day, ledger, periods[region]

    def recipient_board(self, day, region, recipient="", section="cash", page=0):
        if section not in ("cash", "transfers") or type(page) is not int or page < 0:
            raise RuleError("接手对账页无效。")
        day, ledger, period = self.recipient_period(day, region)
        recipient = label(recipient, "接手人", 100, optional=True)
        board = ledger.recipient_workspace(period, recipient or None)
        statement = board["statement"]
        numbers = board["numbers"]
        rows = []
        if statement and section == "cash":
            for cash in statement["payments"]:
                note = cash["note"]
                if cash["voided_at"]:
                    note += "\n撤销原因：" + cash["void_reason"]
                stamp = datetime.fromisoformat(cash["created_at"]).astimezone().strftime("%m-%d %H:%M")
                rows.append({"id": cash["id"], "kind": "收款" if cash["direction"] == "received" else "付款",
                             "amount": cash["amount"], "details": stamp + " · " + note,
                             "voided": cash["voided_at"] is not None})
        elif statement:
            with localcontext() as context:
                context.prec = 80
                for transfer in statement["transfers"]:
                    voided = transfer["voided_at"] is not None
                    amount = fmt(sum(dec(line["amount"]) for line in transfer["lines"]))
                    details = f"原单 #{transfer['message_id']} · {len(transfer['lines'])} 项"
                    if voided:
                        details += "\n撤销原因：" + transfer["void_reason"]
                    rows.append({"id": transfer["id"], "kind": "飞单", "amount": amount, "details": details, "voided": voided})
                    for line in transfer["lines"]:
                        objects = "、".join(map(str, line["content"]))
                        details = f"{line['name']} {objects} · {line['odds']} 倍 · 返水 {line['rebate_rate']}%"
                        if line["payout"] is not None:
                            details += f" · 派彩 {line['payout']}"
                        rows.append({"id": transfer["id"], "kind": f"明细 {line['position']}", "amount": line["amount"],
                                     "details": details, "voided": voided})

        def balance_text(value, prefix):
            if value is None:
                return prefix + "待开奖"
            amount = dec(value)
            if not amount:
                return "已结平"
            return prefix + ("应收 " if amount > 0 else "应付 ") + (value if amount > 0 else value[1:])

        totals = {key: statement[key] for key in ("principal", "estimated_rebate", "payout", "due", "received",
                                                   "paid", "cash_net", "outstanding")} if statement else {}
        count = len(rows)
        pages = max(1, (count + RECIPIENT_PAGE_SIZE - 1) // RECIPIENT_PAGE_SIZE)
        page = min(page, pages - 1)
        start = RECIPIENT_PAGE_SIZE * page
        return {"day": day, "region": region, "region_name": REGIONS[region], "recipient": board["selected"] or "",
                "recipients": board["recipients"], "numbers": numbers or [], "section": section,
                "totals": totals, "settlement": balance_text(totals.get("due"), "结算"),
                "outstanding": balance_text(totals.get("outstanding"), "尚"), "rows": rows[start:start + RECIPIENT_PAGE_SIZE],
                "count": count, "page": page, "pages": pages}

    def record_trial_cash(self, day, region, recipient, direction, amount, note, request_id):
        _, ledger, period = self.recipient_period(day, region)
        request_id = label(request_id, "往来登记标识", 64)
        result = ledger.record_recipient_cash(period, recipient, direction, amount, note, request_id)
        return result | {"text": f"往来 #{result['id']} 已登记。"}

    def void_trial_cash(self, day, region, recipient, payment_id, reason):
        _, ledger, period = self.recipient_period(day, region)
        recipient = label(recipient, "接手人", 100)
        with ledger.connect() as db:
            if not db.execute("SELECT 1 FROM recipient_cash WHERE id=? AND period_id=? AND recipient=?",
                              (payment_id, period, recipient)).fetchone():
                raise RuleError("此往来记录不属于当前统计日、地区和接手人。")
        result = ledger.void_recipient_cash(payment_id, reason)
        return result | {"text": f"往来 #{payment_id} 已撤销。"}


def main():
    with TemporaryDirectory(prefix="caizhanggui-workbench-") as folder:
        workbench = Workbench(Path(folder))
        for line in sys.stdin:
            try:
                request = json.loads(line)
                with contextlib.redirect_stdout(sys.stderr):
                    op = request["op"]
                    if op == "preview":
                        response = workbench.preview(request["raw"], request["region"], request.get("day"),
                                                     request.get("customer", "本机试算"), request.get("edit"))
                    elif op == "preview_page":
                        response = workbench.preview_page(request["draft"], request["page"])
                    elif op == "commit":
                        response = workbench.commit(request["draft"])
                    elif op == "report":
                        response = workbench.report(request["region"], request["command"], request.get("day"))
                    elif op == "settlement_customers":
                        response = workbench.settlement_customers(request["day"])
                    elif op == "settlement_document":
                        response = workbench.settlement_document(request["day"], request["customer"], request["kind"])
                    elif op == "draw":
                        response = workbench.set_draw(request["region"], request["raw"], request.get("day"))
                    elif op == "history":
                        response = workbench.history(request["day"], request["customer"], request["region"], request["query"], request.get("before"))
                    elif op == "history_export":
                        response = workbench.export_history_originals(request["day"], request["customer"], request["region"], request["query"])
                    elif op == "number_boards":
                        response = workbench.number_boards(request["day"], request["region"], request.get("customer", ""))
                    elif op == "combinations":
                        response = workbench.combinations(request["day"], request["region"], request.get("customer", ""),
                                                          request.get("play", ""), request.get("offset", 0))
                    elif op == "order":
                        response = workbench.order(request["day"], request["id"], request.get("page", 0), request.get("revision"))
                    elif op == "void":
                        response = workbench.void(request["day"], request["id"], request["revision"])
                    elif op == "transfer_view":
                        response = workbench.transfer_view(request["day"], request["id"], request.get("region", ""),
                                                           request.get("section", "items"), request.get("page", 0))
                    elif op == "transfer_register":
                        response = workbench.register_trial_transfer(request["day"], request["id"], request["region"],
                                                                   request["revision"], request["recipient"],
                                                                   request["allocations"], request["request_id"])
                    elif op == "transfer_void":
                        response = workbench.void_trial_transfer(request["day"], request["id"], request["region"],
                                                               request["transfer_id"], request["reason"])
                    elif op == "recipient_board":
                        response = workbench.recipient_board(request["day"], request["region"], request.get("recipient", ""),
                                                            request.get("section", "cash"), request.get("page", 0))
                    elif op == "cash_record":
                        response = workbench.record_trial_cash(request["day"], request["region"], request["recipient"],
                                                               request["direction"], request["amount"], request["note"], request["request_id"])
                    elif op == "cash_void":
                        response = workbench.void_trial_cash(request["day"], request["region"], request["recipient"],
                                                             request["id"], request["reason"])
                    else:
                        raise RuleError("未知的本机操作。")
            except RuleError as error:
                response = {"error": str(error)}
            except (KeyError, OSError, RuntimeError, ValueError):
                response = {"error": "本机试算或图片生成失败，请检查运行环境后重试。"}
            print(json.dumps(response, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
