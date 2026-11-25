"""Reports shared by the desktop connector and browser export."""

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from os import environ
from pathlib import Path

from engine import RuleError, dec, fmt

INK = "#202b3a"
NAVY = "#183858"
RED = "#a0272b"
BALL_COLORS = {"红": "#b4353b", "蓝": "#2b65a5", "绿": "#24734f"}
MUTED = "#5b6778"
RULE = "#d7e0ec"
WHITE = "#ffffff"
WIDTH = 1080
TABLE_X = 52
CONTENT_WIDTH = WIDTH - TABLE_X * 2
TABLE_Y = 276
HEADER_HEIGHT = 48
ROW_HEIGHT = 44
ROWS_PER_COLUMN = 25
PAGE_SIZE = ROWS_PER_COLUMN * 4

HIT_NAMES = {"std": "中特", "tx_std": "特肖", "pt_std": "平特", "pnum": "平码"}
REBATE_NAMES = {"std": "特码返水", "tx_std": "特肖返水", "pt_std": "平特返水", "pnum": "平码返水"}
SUMMARY_ORDER = {name: i for i, name in enumerate([*HIT_NAMES.values(), *REBATE_NAMES.values()])}


def _group_totals():
    return defaultdict(lambda: dec(0))


def _display(value):
    rendered = f"{dec(value):,f}"
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


def _cents(value):
    return dec(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def report_money(value):
    cents = _cents(value)
    return f"{cents if cents else abs(cents):,.2f}"


def report_detail(data):
    """Project settled amounts. Use the ledger totals for all payable amounts."""
    if not data["draw"] or not data["settlement"]:
        raise RuleError("录入开奖后才能生成图片总结")
    names = data.get("play_names", {rate["id"]: rate["name"] for rate in data["rates"]})
    hit_orders = defaultdict(_group_totals)
    wagers = defaultdict(_group_totals)
    payout_amounts = _group_totals()
    rebates = _group_totals()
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
            detail = f"{_display(stake)} × {_display(odds)} = {report_money(payout_amounts[name])}"
        else:
            detail = f"{len(amounts)} 档赔率 · {report_money(payout_amounts[name])}"
        payouts.append((name, detail))

    totals = data["settlement"]["total"]
    payout_adjustment = _cents(totals["payout"]) - sum(_cents(amount) for amount in payout_amounts.values())
    if payout_adjustment:
        payouts.append(("账本取整差额", report_money(payout_adjustment)))
    rebates = {name: _cents(value) for name, value in rebates.items()}
    rebate_lines = [(name, report_money(rebates[name]))
                    for name in sorted(rebates, key=lambda name: SUMMARY_ORDER.get(name, len(SUMMARY_ORDER)))
                    if rebates[name]]
    rebate_adjustment = _cents(totals["rebate"]) - sum(rebates.values())
    if rebate_adjustment:
        rebate_lines.append(("账本取整差额", report_money(rebate_adjustment)))
    return {"rows": rows, "payouts": payouts, "rebates": rebate_lines, "totals": totals}


class Page:
    def __init__(self, height, scale=1):
        self.height = height
        self.scale = scale
        self.ops = []

    def box(self, x, y, w, h, fill, *, radius=0, border=None):
        self.ops.append(("box", *self._pixels(x, y, w, h), fill, round(radius * self.scale), border))

    def line(self, x1, y1, x2, y2, color=RULE):
        self.ops.append(("line", *self._pixels(x1, y1, x2, y2), color))

    def text(self, x, y, text, size, color=INK, *, bold=False, align="left", limit=900):
        self.ops.append(("text", *self._pixels(x, y), text, round(size * self.scale),
                         color, bold, align, round(limit * self.scale)))

    def _pixels(self, *values):
        return (round(value * self.scale) for value in values)

    def render(self):
        width, height = self._pixels(WIDTH, self.height)
        return {"width": width, "height": height, "ops": self.ops}


def _paper(page):
    page.box(0, 0, WIDTH, page.height, "#f0f3f8")
    page.box(24, 24, 1032, page.height - 48, WHITE, radius=16, border="#dce4ef")


def _number_ball(page, number, wave, center, y, *, diameter=38, extra=False):
    color = BALL_COLORS.get(wave, NAVY)
    radius = diameter // 2
    if extra:
        page.box(center - radius - 4, y - radius - 4, diameter + 8, diameter + 8,
                 None, radius=radius + 4, border=color)
    page.box(center - radius, y - radius, diameter, diameter, color, radius=radius)
    page.text(center, y, f"{number:02d}", 22, WHITE, bold=True, align="center", limit=diameter - 4)


def _draw_balls(page, draw, y):
    page.text(289, y, "开奖号", 23, MUTED, bold=True)
    page.text(690, y, "特码", 21, NAVY, bold=True)
    waves = draw.get("waves", [None] * 7)
    for index, number in enumerate(draw["numbers"]):
        center = 405 + index * 47 if index < 6 else 774
        _number_ball(page, number, waves[index], center, y, extra=index == 6)


def _heading(page, data, index, total):
    period, draw = data["period"], data["draw"]
    _paper(page)
    if total > 1:
        page.text(WIDTH - TABLE_X, 55, f"第 {index} / {total} 页", 19, MUTED, align="right")
    page.text(WIDTH // 2, 71, "结算总计", 45, NAVY, bold=True, align="center")
    page.text(WIDTH // 2, 123, f"{draw['draw_date']}   ·   {data['regions'][period['region']]} {period['issue']} 期", 22, MUTED, align="center")
    _draw_balls(page, draw, 164)
    totals = data["settlement"]["total"]
    page.box(TABLE_X, 192, CONTENT_WIDTH, 64, "#eaf0f8", radius=9)
    page.text(TABLE_X + 24, 224, "本期统计", 24, MUTED)
    page.text(TABLE_X + 144, 223, report_money(totals["bet"]), 42, NAVY, bold=True, limit=306)
    page.text(WIDTH // 2 + 28, 224, "结算净额", 24, MUTED)
    page.text(WIDTH - TABLE_X - 24, 223, report_money(totals["net"]), 42,
              RED if dec(totals["net"]) < 0 else NAVY, bold=True, align="right", limit=328)


def _entries(page, rows, columns, row_count):
    x, y, full = TABLE_X, TABLE_Y, CONTENT_WIDTH
    header, body = HEADER_HEIGHT, row_count * ROW_HEIGHT
    column_width = full // columns
    sequence_center = column_width * 13 // 100
    amount_right = column_width * 48 // 100
    hit_x = column_width * 54 // 100
    page.box(x, y, full, header + body, WHITE, radius=8)
    page.box(x, y, full, header, NAVY, radius=8)
    page.box(x, y + 24, full, header - 24, NAVY)
    for r in range(row_count):
        top = y + header + r * ROW_HEIGHT
        if r % 2:
            page.box(x + 1, top, full - 2, ROW_HEIGHT, "#f3f6fb")
        page.line(x, top, x + full, top)

    for i in range(columns):
        left = x + i * column_width
        if i:
            page.line(left, y + 5, left, y + header, "#516e8f")
            page.line(left, y + header, left, y + header + body)
        page.text(left + sequence_center, y + header // 2, "序号", 24, WHITE, bold=True, align="center")
        page.text(left + amount_right, y + header // 2, "金额", 24, WHITE, bold=True, align="right")
        page.text(left + hit_x + 12, y + header // 2, "中奖", 24, WHITE, bold=True)

    for index, (number, amount, hits) in enumerate(rows):
        col, row = divmod(index, row_count)
        left = x + col * column_width
        middle = y + header + row * ROW_HEIGHT + ROW_HEIGHT // 2
        page.text(left + sequence_center, middle, str(number), 24, MUTED, align="center", limit=72)
        page.text(left + amount_right, middle, amount, 30, INK, bold=True,
                  align="right", limit=column_width * 30 // 100)
        if hits:
            page.text(left + hit_x + 12, middle, hits, 27, RED, bold=True, limit=column_width - hit_x - 24)
    if not rows:
        page.text(WIDTH // 2, y + header + ROW_HEIGHT // 2, "本期暂无入账", 24, MUTED, align="center")
    page.box(x, y, full, header + body, None, radius=8, border=RULE)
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
    page.text(x + 16, y + panel_height - 22, f"合计  {report_money(total)}", 25, RED if rebate else NAVY, bold=True)
    return y + panel_height


def _summary(page, table_end, detail):
    totals = detail["totals"]
    start = table_end + 28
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
        page.text(x, y + 57, report_money(value), 31, RED if dec(value) < 0 else NAVY, bold=True, align="center", limit=224)
    equation = f"{report_money(totals['bet'])} − {report_money(totals['rebate'])} − {report_money(totals['payout'])} = {report_money(totals['net'])}"
    page.text(WIDTH // 2, y + 115, equation, 28, RED if dec(totals["net"]) < 0 else NAVY, bold=True, align="center")


def report_pages(data):
    detail = report_detail(data)
    rows = detail["rows"]
    pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    panels = max(len(detail["payouts"]), len(detail["rebates"]), 1)
    for i in range(pages):
        last = i == pages - 1
        chunk = rows[i * PAGE_SIZE:(i + 1) * PAGE_SIZE]
        columns = max(1, (len(chunk) + ROWS_PER_COLUMN - 1) // ROWS_PER_COLUMN)
        row_count = max(1, (len(chunk) + columns - 1) // columns)
        table_end = TABLE_Y + HEADER_HEIGHT + row_count * ROW_HEIGHT
        height = table_end + (325 + panels * 30 if last else 52)
        page = Page(height)
        _heading(page, data, i + 1, pages)
        end = _entries(page, chunk, columns, row_count)
        if last:
            _summary(page, end, detail)
        yield page.render()


def _bet_report(data):
    if not data["period"]:
        raise RuleError("请先选择统计期号")
    period = data["period"]
    names = data["play_names"]
    plays = defaultdict(_group_totals)
    for order in data["orders"]:
        for item in order["items"]:
            play = item["play"]
            if play != "std":
                play = item["key"] if item["key"] in names else play
                plays[play][tuple(item["content"])] += dec(item["amount"])
    subtotals = []
    for play, selections in sorted(plays.items(), key=lambda row: names.get(row[0], row[0])):
        label = names.get(play, play)
        if len(selections) == 1:
            selection, = selections
            values = "、".join(f"{value:02d}" if isinstance(value, int) else value for value in selection)
            label = f"{label} · {values}"
        subtotals.append((label, fmt(sum(selections.values()))))
    return data["regions"][period["region"]], period["issue"], data["risk"]["numbers"], subtotals


def _net_result(value):
    amount = dec(value)
    if amount == 0:
        return "持平 0.00"
    if not _cents(amount):
        return "亏  <0.01" if amount < 0 else "赚  <0.01"
    return f"亏  {report_money(amount)}" if amount < 0 else f"赚  +{report_money(amount)}"


def _draw_description(draw):
    return f"{draw['draw_date']} · 来源：{' '.join(draw['source'].split())}"


def text_bet_report(data):
    region, issue, numbers, subtotals = _bet_report(data)
    draw = data["draw"]
    if draw:
        drawn = ".".join(f"{number:02d}" for number in draw["numbers"])
        animal = f"/{draw['special_zodiac']}" if draw.get("special_zodiac") else ""
        lines = [f"已录入{region}开奖：{drawn}（特{draw['numbers'][-1]:02d}{animal}）",
                 _draw_description(draw), "总结按以上号码结算"]
    else:
        lines = [f"{region}待开奖"]
    lines.extend(("", "特码风险 01–49 · 金额 / 赔付 / 净额"))
    lines.extend(f"{row['number']:02d}各{row['amount']}   赔{report_money(row['payout'])}   {_net_result(row['net'])}"
                 for row in numbers)
    lines.append(f"【{region}特码】小计 {data['risk']['total']}")
    if subtotals:
        lines.append("")
        lines.extend(f"【{label}】小计 {value}" for label, value in subtotals)
    lines.extend(("", f"【{region}】合计 {data['total']}", f"统计金额 {data['total']} · 共 {len(data['orders'])} 笔",
                  f"返水 {report_money(data['rebate_total'])}"))
    return f"{region} {issue} · 报表", lines


def bet_report_page(data):
    region, issue, numbers, subtotals = _bet_report(data)
    draw = data["draw"]
    rows = [(row["number"], row["amount"], row["payout"], row["net"]) for row in numbers]
    rows.append(("特码小计", data["risk"]["total"], None, None))
    rows.extend((label, value, None, None) for label, value in subtotals)
    top = 270 if draw else 202
    height = top + HEADER_HEIGHT + len(rows) * ROW_HEIGHT + 150
    page = Page(height, scale=1.5)
    _paper(page)
    page.text(WIDTH // 2, 70, "特码风险报表", 44, NAVY, bold=True, align="center")
    page.text(WIDTH // 2, 118, f"{region} {issue} 期 · 共 {len(data['orders'])} 笔", 24, MUTED, align="center")
    if draw:
        _draw_balls(page, draw, 167)
        page.text(WIDTH // 2, 216, _draw_description(draw), 22, MUTED, align="center")
    else:
        page.text(WIDTH // 2, 151, "待开奖", 22, MUTED, align="center")

    x = TABLE_X
    end = x + CONTENT_WIDTH
    page.text(x + 4, top - 18, "01–49 逐号试算 · 净额 = 特码金额 − 特码返水 − 该号赔付", 23, MUTED)
    page.box(x, top, CONTENT_WIDTH, HEADER_HEIGHT, NAVY, radius=8)
    page.box(x, top + HEADER_HEIGHT // 2, CONTENT_WIDTH, HEADER_HEIGHT // 2, NAVY)
    page.text(x + 24, top + 24, "号码 / 玩法", 25, WHITE, bold=True)
    page.text(x + 425, top + 24, "下注金额", 25, WHITE, bold=True, align="right")
    page.text(x + 665, top + 24, "预计赔付", 25, WHITE, bold=True, align="right")
    page.text(end - 24, top + 24, "开出后净额", 25, WHITE, bold=True, align="right")
    y = top + HEADER_HEIGHT
    for index, (label, amount, payout, net) in enumerate(rows):
        subtotal = payout is None
        fill = "#eaf0f8" if subtotal else "#f4f7fb" if index % 2 else WHITE
        page.box(x, y, CONTENT_WIDTH, ROW_HEIGHT, fill)
        page.line(x, y, end, y)
        middle = y + ROW_HEIGHT // 2
        if subtotal:
            page.text(x + 24, middle, label, 27, NAVY, bold=True, limit=210)
        else:
            _number_ball(page, label, data["number_waves"][label - 1], x + 44, middle, diameter=34)
        page.text(x + 425, middle, _display(amount), 28, INK, bold=True, align="right", limit=176)
        if not subtotal:
            page.text(x + 665, middle, report_money(payout), 28, INK, align="right", limit=206)
            net_color = RED if net.startswith("-") else "#22654a" if net != "0" else MUTED
            page.text(end - 24, middle, _net_result(net), 28, net_color, bold=True, align="right", limit=255)
        y += ROW_HEIGHT
    page.box(x, top, CONTENT_WIDTH, y - top, None, radius=8, border=RULE)
    page.box(x, y + 24, CONTENT_WIDTH, 70, "#eaf0f8", radius=8)
    page.text(x + 24, y + 59, f"{region}合计", 24, MUTED)
    page.text(x + 192, y + 59, report_money(data["total"]), 34, NAVY, bold=True, limit=295)
    page.text(x + 620, y + 59, "返水", 24, MUTED)
    page.text(end - 24, y + 59, report_money(data["rebate_total"]), 34, NAVY, bold=True, align="right", limit=240)
    return page.render()


def bet_report_image(directory, data):
    path = Path(directory) / "sixcount-bet-report.png"
    draw_png(bet_report_page(data)).save(path)
    return path


@lru_cache(maxsize=64)
def report_font(size, bold=False):
    from PIL import ImageFont

    folder = Path(environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    names = ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "simsun.ttc", "msjh.ttc") if bold else (
        "msyh.ttc", "simsun.ttc", "simhei.ttf", "msjh.ttc")
    for name in names:
        try:
            return ImageFont.truetype(str(folder / name), size)
        except OSError:
            continue
    raise OSError("图片总结需要在 Windows 安装可用的中文字体")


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
