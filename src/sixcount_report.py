"""The image summary shared by the desktop connector and browser export."""

from collections import defaultdict
from functools import lru_cache
from os import environ
from pathlib import Path

from engine import RuleError, dec, fmt

INK = "#202b3a"
NAVY = "#183858"
RED = "#a0272b"
MUTED = "#5b6778"
RULE = "#d7e0ec"
WHITE = "#ffffff"
WIDTH = 1080
TABLE_X = 52
COLUMN_WIDTH = 325
ROW_HEIGHT = 35
ROWS_PER_COLUMN = 18
PAGE_SIZE = ROWS_PER_COLUMN * 3

HIT_NAMES = {"std": "中特", "tx_std": "特肖", "pt_std": "平特", "pnum": "平码"}
REBATE_NAMES = {"std": "特码返水", "tx_std": "特肖返水", "pt_std": "平特返水", "pnum": "平码返水"}
SUMMARY_ORDER = {name: i for i, name in enumerate([*HIT_NAMES.values(), *REBATE_NAMES.values()])}


def _group_totals():
    return defaultdict(lambda: dec(0))


def _display(value):
    rendered = f"{dec(value):,f}"
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


def report_detail(data):
    """Project settled amounts. Use the ledger totals for all payable amounts."""
    if not data["draw"] or not data["settlement"]:
        raise RuleError("录入开奖后才能生成图片总结")
    names = {rate["id"]: rate["name"] for rate in data["rates"]}
    hit_orders = defaultdict(_group_totals)
    wagers = defaultdict(_group_totals)
    payout_amounts = _group_totals()
    rebates = _group_totals()
    raw_payout = dec(0)
    for line in data["settlement"]["lines"]:
        play = line["play"]
        name = HIT_NAMES.get(play, names.get(play, names.get(line["key"], play)))
        rebate_name = REBATE_NAMES.get(play, name + "返水")
        rebates[rebate_name] += dec(line["rebate"])
        if line["hit"]:
            bet, payout = dec(line["amount"]), dec(line["payout"])
            hit_orders[line["order_id"]][name] += bet
            wagers[name][fmt(line["odds"])] += bet
            payout_amounts[name] += payout
            raw_payout += payout

    rows = []
    for i, order in enumerate(reversed(data["orders"]), 1):
        hits = hit_orders[order["id"]]
        text = " / ".join(f"{name} {_display(bet)}" for name, bet in hits.items())
        if len(hits) > 2:
            text = f"命中 {len(hits)} 类 · {_display(sum(hits.values()))}"
        rows.append((i, _display(order["amount"]), text))

    payouts = []
    for name in sorted(wagers, key=lambda name: SUMMARY_ORDER.get(name, len(SUMMARY_ORDER))):
        amounts = wagers[name]
        if len(amounts) == 1:
            odds, stake = next(iter(amounts.items()))
            detail = f"{_display(stake)} × {_display(odds)} = {_display(payout_amounts[name])}"
        else:
            detail = f"{len(amounts)} 档赔率 · {_display(payout_amounts[name])}"
        payouts.append((name, detail))

    totals = data["settlement"]["total"]
    payout_adjustment = dec(totals["payout"]) - raw_payout
    if payout_adjustment:
        payouts.append(("账本取整差额", _display(payout_adjustment)))
    rebate_lines = [(name, _display(rebates[name])) for name in sorted(rebates, key=lambda name: SUMMARY_ORDER.get(name, len(SUMMARY_ORDER)))
                    if rebates[name]]
    rebate_adjustment = dec(totals["rebate"]) - sum(rebates.values())
    if rebate_adjustment:
        rebate_lines.append(("账本取整差额", _display(rebate_adjustment)))
    return {"rows": rows, "payouts": payouts, "rebates": rebate_lines, "totals": totals}


class Page:
    def __init__(self, height):
        self.height = height
        self.ops = []

    def box(self, x, y, w, h, fill, *, radius=0, border=None):
        self.ops.append(("box", x, y, w, h, fill, radius, border))

    def line(self, x1, y1, x2, y2, color=RULE):
        self.ops.append(("line", x1, y1, x2, y2, color))

    def text(self, x, y, text, size, color=INK, *, bold=False, align="left", limit=900):
        self.ops.append(("text", x, y, text, size, color, bold, align, limit))


def _heading(page, data, index, total):
    period, draw = data["period"], data["draw"]
    page.box(0, 0, WIDTH, page.height, "#f0f3f8")
    page.box(24, 24, 1032, page.height - 48, WHITE, radius=16, border="#dce4ef")
    page.text(TABLE_X, 55, "SixCount", 20, NAVY, bold=True)
    if total > 1:
        page.text(WIDTH - TABLE_X, 55, f"第 {index} / {total} 页", 19, MUTED, align="right")
    page.text(WIDTH // 2, 71, "结算总计", 45, NAVY, bold=True, align="center")
    page.text(WIDTH // 2, 123, f"{draw['draw_date']}   ·   {data['regions'][period['region']]} {period['issue']} 期", 22, MUTED, align="center")
    regular, special = draw["numbers"][:6], draw["numbers"][6]
    page.text(650, 164, "开奖号  " + "  ".join(f"{n:02d}" for n in regular), 25, NAVY, bold=True, align="right")
    page.box(675, 145, 100, 38, "#f8e9eb", radius=7)
    page.text(725, 164, f"特码 {special:02d}", 21, RED, bold=True, align="center", limit=95)


def _entries(page, rows):
    x, y, full = TABLE_X, 199, COLUMN_WIDTH * 3
    header = 44
    body = ROWS_PER_COLUMN * ROW_HEIGHT
    page.box(x, y, full, header + body, WHITE, radius=7)
    page.box(x, y, full, header, NAVY, radius=7)
    page.box(x, y + 20, full, header - 20, NAVY)
    for r in range(ROWS_PER_COLUMN):
        top = y + header + r * ROW_HEIGHT
        if r % 2:
            page.box(x + 1, top, full - 2, ROW_HEIGHT, "#f3f6fb")
        page.line(x, top, x + full, top)

    for i in range(3):
        left = x + i * COLUMN_WIDTH
        if i:
            page.line(left, y + 5, left, y + header, "#516e8f")
            page.line(left, y + header, left, y + header + body, "#9fb0c5")
        for dx, label in [(42, "序号"), (119, "金额"), (245, "命中")]:
            page.text(left + dx, y + header // 2, label, 22, WHITE, bold=True, align="center")
        for dx in (77, 172):
            page.line(left + dx, y + header, left + dx, y + header + body)

    for index, (number, amount, hits) in enumerate(rows):
        col, row = divmod(index, ROWS_PER_COLUMN)
        left = x + col * COLUMN_WIDTH
        middle = y + header + row * ROW_HEIGHT + ROW_HEIGHT // 2
        page.text(left + 42, middle, str(number), 21, MUTED, align="center", limit=65)
        page.text(left + 156, middle, amount, 24, INK, bold=True, align="right", limit=73)
        if hits:
            page.box(left + 179, middle - 13, 138, 27, "#f8e8ea", radius=5)
            page.text(left + 248, middle, hits, 21, RED, bold=True, align="center", limit=130)
    page.box(x, y, full, header + body, None, radius=7, border="#7490ae")
    return y + header + body


def _section(page, x, y, title, rows, total, *, rebate=False):
    panel_color = "#fcf2f3" if rebate else "#f4f7fc"
    panel_rule = "#e7c8ce" if rebate else "#d8e3f0"
    panel_height = 100 + max(len(rows), 1) * 30
    page.box(x, y, 474, panel_height, panel_color, radius=9, border=panel_rule)
    page.text(x + 16, y + 27, title, 24, NAVY, bold=True)
    if rebate:
        page.text(x + 458, y + 27, "分项为取整前金额", 17, MUTED, align="right")
    page.line(x + 16, y + 50, x + 458, y + 50, panel_rule)
    for i, (label, desc) in enumerate(rows or [("无记录", "—")]):
        baseline = y + 67 + i * 30
        page.text(x + 16, baseline, label, 21, MUTED if label == "账本取整差额" else INK, limit=165)
        page.text(x + 455, baseline, desc, 22, INK, align="right", limit=258)
    page.text(x + 16, y + panel_height - 22, f"合计  {_display(total)}", 25, RED if rebate else NAVY, bold=True)
    return y + panel_height


def _summary(page, table_end, detail):
    totals = detail["totals"]
    page.text(WIDTH // 2, table_end + 44, f"总数  {_display(totals['bet'])}", 36, NAVY, bold=True, align="center")
    start = table_end + 77
    left = _section(page, TABLE_X, start, "中奖赔付", detail["payouts"], totals["payout"])
    right = _section(page, WIDTH - TABLE_X - 474, start, "返水明细", detail["rebates"], totals["rebate"], rebate=True)
    y = max(left, right) + 22
    page.box(TABLE_X, y, WIDTH - TABLE_X * 2, 87, "#eaf0f8", radius=9, border="#d3deeb")
    stats = [("统计金额", totals["bet"]), ("返水", totals["rebate"]), ("中奖赔付", totals["payout"]), ("净额", totals["net"])]
    for i, (label, value) in enumerate(stats):
        x = TABLE_X + 122 + i * 244
        if i:
            page.line(x - 122, y + 14, x - 122, y + 74, "#ccd9e9")
        page.text(x, y + 23, label, 19, MUTED, align="center")
        page.text(x, y + 57, _display(value), 31, RED if dec(value) < 0 else NAVY, bold=True, align="center", limit=224)
    equation = f"{_display(totals['bet'])} − {_display(totals['rebate'])} − {_display(totals['payout'])} = {_display(totals['net'])}"
    page.text(WIDTH // 2, y + 115, equation, 28, RED if dec(totals["net"]) < 0 else NAVY, bold=True, align="center")


def report_pages(data):
    detail = report_detail(data)
    rows = detail["rows"]
    pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    table_end = 199 + 44 + ROWS_PER_COLUMN * ROW_HEIGHT
    panels = max(len(detail["payouts"]), len(detail["rebates"]), 1)
    for i in range(pages):
        last = i == pages - 1
        height = table_end + (374 + panels * 30 if last else 52)
        page = Page(height)
        _heading(page, data, i + 1, pages)
        end = _entries(page, rows[i * PAGE_SIZE:(i + 1) * PAGE_SIZE])
        if last:
            _summary(page, end, detail)
        yield {"width": WIDTH, "height": height, "ops": page.ops}


@lru_cache(maxsize=64)
def report_font(size, bold=False):
    from PIL import ImageFont

    folder = Path(environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    return ImageFont.truetype(str(folder / ("msyhbd.ttc" if bold else "msyh.ttc")), size)


def draw_png(page):
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (page["width"], page["height"]), WHITE)
    pen = ImageDraw.Draw(image)
    for kind, *args in page["ops"]:
        if kind == "box":
            x, y, w, h, fill, radius, border = args
            pen.rounded_rectangle((x, y, x + w, y + h), radius=radius, fill=fill, outline=border)
        elif kind == "line":
            x1, y1, x2, y2, color = args
            pen.line((x1, y1, x2, y2), fill=color)
        else:
            x, y, text, size, fill, bold, align, limit = args
            font = report_font(size, bold)
            measured = font.getlength(text)
            if measured > limit:
                font = report_font(max(8, int(size * limit / measured)), bold)
            anchor = {"left": "lm", "right": "rm", "center": "mm"}[align]
            pen.text((x, y), text, font=font, anchor=anchor, fill=fill)
    return image


def report_images(directory, data):
    for i, page in enumerate(report_pages(data), 1):
        path = Path(directory) / f"sixcount-{i}.png"
        draw_png(page).save(path)
        yield path
