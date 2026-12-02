"""Customer-scoped exports from the local trial ledger."""

from collections import defaultdict

from engine import RuleError, dec, fmt, q1
from sixcount_report import INK, MUTED, NAVY, RED, RULE, WHITE, Page, draw_png, report_font, report_money


DOCUMENTS = {"totals": "对账总数图", "detail": "详细结算对账单图"}
MONEY = ("bet", "rebate", "payout", "net")
COMPACT_COLUMNS = (
    ("单号", 54), ("客户", 102), ("地区", 54), ("下注内容", 324), ("本金", 86),
    ("返水", 82), ("赔率", 68), ("赔付", 108), ("盈亏", 126),
)
DETAIL_COLUMNS = (
    ("单号", 47), ("客户", 78), ("地区", 48), ("原文 / 命中", 279),
    ("本金", 65), ("返水", 61), ("赔付", 71), ("盈亏", 85),
)


def display_objects(content):
    values = content if isinstance(content, list) else [content]
    return "、".join(f"{value:02}" if type(value) is int else str(value) for value in values)


def settlement_rows(boards, customer):
    rows, draws = [], []
    totals = dict.fromkeys(MONEY, dec(0))
    plays = defaultdict(lambda: dict.fromkeys(MONEY[:3], dec(0)))
    pending_bet, pending_count = dec(0), 0
    for board in boards:
        orders = [order for order in board["orders"] if not customer or order["client_name"] == customer]
        if not orders:
            continue
        region = board["regions"][board["period"]["region"]]
        draw, settlement = board["draw"], board["settlement"]
        result_by_order = defaultdict(list)
        if settlement:
            for line in settlement["lines"]:
                result_by_order[line["order_id"]].append(line)
            for group in settlement["groups"]:
                if not customer or customer == group["client"]:
                    for key in MONEY:
                        totals[key] += dec(group[key])
        balls = " ".join(f"{num:02}" for num in draw["numbers"][:6]) + f" + {draw['numbers'][-1]:02}" if draw else "待开奖"
        draws.append(f"{region}  {balls}")
        for order in orders:
            items = result_by_order.get(order["id"], ())
            bet = dec(order["amount"])
            odds = " / ".join(dict.fromkeys(fmt(dec(item["odds"])) for item in order["items"]))
            raw = order["body"]
            if order["corrected"]:
                raw += "\n修正：" + order["corrected"]
            names = board["play_names"]
            recognized = [f"{names.get(item['key'], names.get(item['play'], item['play']))} "
                          f"{display_objects(item['content'])} · {fmt(dec(item['amount']))}"
                          for item in order["items"]]
            rebate = q1(sum(dec(line["rebate"]) for line in items)) if settlement else None
            raw_payout = sum(dec(line["payout"]) for line in items)
            payout = q1(raw_payout) if settlement else None
            net = q1(bet - rebate - raw_payout) if settlement else None
            hits = []
            for line in items:
                name = board["play_names"].get(line["key"], board["play_names"].get(line["play"], line["play"]))
                for key, field in zip(MONEY[:3], ("amount", "rebate", "payout")):
                    plays[name][key] += dec(line[field])
                if line["hit"]:
                    hits.append(f"{name} {display_objects(line['content'])} · {report_money(line['payout'])}")
            if not settlement:
                pending_count += 1
                pending_bet += bet
            rows.append({"id": order["message_id"], "customer": order["client_name"], "region": region, "raw": raw,
                         "bet": bet, "rebate": rebate, "odds": odds, "payout": payout, "net": net, "hits": hits,
                         "recognized": recognized})
    rows.sort(key=lambda row: row["id"])
    return {"rows": rows, "draws": draws, "totals": totals, "plays": plays,
            "pending_bet": pending_bet, "pending_count": pending_count}


def wrap_lines(text, width):
    font = report_font(17)
    result = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not line:
            result.append("")
        while line:
            right = min(len(line), width + 1)
            if font.getlength(line[:right]) > width:
                left = 1
                while left < right:
                    middle = (left + right + 1) // 2
                    if font.getlength(line[:middle]) <= width:
                        left = middle
                    else:
                        right = middle - 1
                right = left
            result.append(line[:right])
            line = line[right:]
    return result


def table_pages(rows, columns, detailed):
    pages, entries, available = [], [], 38
    for row in rows:
        content = row["raw"]
        if detailed:
            content += "\n识别：" + "；".join(row["recognized"])
            if row["hits"]:
                content += "\n中奖：" + "；".join(row["hits"])
        money = [report_money(row[key]) for key in ("rebate", "payout", "net")] if row["net"] is not None else ["—", "待开奖", "—"]
        fields = [str(row["id"]), row["customer"], row["region"], content, report_money(row["bet"]), money[0],
                  *([] if detailed else [row["odds"]]), *money[1:]]
        lines = [wrap_lines(value, width - 13) for value, (_, width) in zip(fields, columns)]
        height = max(map(len, lines))
        position = 0
        while position < height:
            if not available or (position == 0 and height <= 38 and height > available):
                pages.append(entries)
                entries, available = [], 38
            count = min(available, height - position)
            segment = [values[position:position + count] for values in lines]
            if position and not segment[0]:
                segment[0] = ["续"]
            entries.append((segment, count * 24 + 10, row["net"]))
            available = max(0, available - count - 1)
            position += count
    if entries:
        pages.append(entries)
    return pages


def settlement_images(directory, data, kind, day, customer):
    detailed = kind == "detail"
    if not data["rows"]:
        raise RuleError("所选客户在该统计日没有已入账订单。")
    if detailed and data["pending_count"] == len(data["rows"]):
        raise RuleError("所选客户在该统计日尚无已开奖订单，请先录入试算开奖。")
    columns = DETAIL_COLUMNS if detailed else COMPACT_COLUMNS
    pages = table_pages(data["rows"], columns, detailed)
    totals = data["totals"]
    for index, rows in enumerate(pages, 1):
        table_top = 142
        table_bottom = table_top + 34 + sum(height for _, height, _ in rows)
        panel_bottom = table_top + 166 + len(data["plays"]) * 48 if detailed and index == 1 else table_bottom
        footer = max(table_bottom, panel_bottom) + 25
        page = Page(footer + 68, scale=1.5)
        page.box(0, 0, 1080, page.height, "#f0f4fa")
        page.box(16, 16, 1048, page.height - 32, WHITE, radius=12, border=RULE)
        page.box(16, 16, 1048, 57, NAVY, radius=10)
        page.text(33, 44, DOCUMENTS[kind], 30, WHITE, bold=True)
        page.text(1046, 44, f"第 {index} / {len(pages)} 页", 17, WHITE, align="right")
        page.text(31, 92, f"{day}  ·  {customer or '全部客户'}  ·  {len(data['rows'])} 笔", 20, NAVY, bold=True)
        page.text(31, 121, "　│　".join(data["draws"]), 16, MUTED, limit=1018)
        width = sum(value for _, value in columns)
        page.box(30, table_top, width, 33, "#e5edf9")
        x = 30
        for title, column in columns:
            page.text(x + 7, table_top + 17, title, 17, NAVY, bold=True, limit=column - 13)
            x += column
        y = table_top + 34
        for number, (row, height, net) in enumerate(rows):
            if number % 2:
                page.box(30, y, width, height, "#f6f8fc")
            x = 30
            for column, (lines, (_, span)) in enumerate(zip(row, columns)):
                for i, line in enumerate(lines):
                    warning = (column == len(columns) - 1 and net is not None and net < 0) or line.startswith("中奖：")
                    page.text(x + 7, y + 17 + i * 24, line, 17, RED if warning else INK, limit=span - 13)
                x += span
            page.line(30, y + height, 30 + width, y + height)
            y += height
        if detailed and index == 1:
            left = 776
            page.box(left, table_top, 273, panel_bottom - table_top, "#edf3fb", radius=8)
            page.text(left + 13, table_top + 19, "分玩法小计", 19, NAVY, bold=True)
            for i, (name, amounts) in enumerate(data["plays"].items()):
                y = table_top + 49 + i * 48
                page.text(left + 13, y, name, 16, NAVY, bold=True, limit=246)
                summary = " / ".join(report_money(amounts[key]) for key in MONEY[:3])
                page.text(left + 13, y + 20, summary, 15, MUTED, limit=246)
            y = table_top + 53 + len(data["plays"]) * 48
            page.text(left + 13, y, "以上依次为本金 / 返水 / 赔付", 13, MUTED)
            page.text(left + 13, y + 23, "结算合计采用账本取整口径", 13, MUTED)
            page.text(left + 13, y + 48, f"最终结算（客户）  {report_money(-totals['net'])}", 17, NAVY, bold=True, limit=247)
            page.text(left + 13, y + 75, f"庄家盈亏  {report_money(totals['net'])}", 19, NAVY, bold=True, limit=247)
        summary = "    ".join(f"{label} {report_money(totals[key])}" for label, key in zip(("本金", "返水", "赔付", "净额"), MONEY))
        page.text(32, footer, "已结算合计    " + summary, 20, NAVY, bold=True, limit=1008)
        if data["pending_count"]:
            page.text(32, footer + 28, f"待开奖 {data['pending_count']} 笔 · 本金 {report_money(data['pending_bet'])}", 16, MUTED)
        path = directory / f"{DOCUMENTS[kind]}-{day}-{index}.png"
        draw_png(page.render()).save(path)
        yield path
