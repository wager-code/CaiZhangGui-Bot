"""Reports shared by the desktop connector and browser export."""

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from os import environ
from pathlib import Path

from engine import RuleError, dec, fmt
from sixcount_policy import RATE_TABLE

INK = "#202b3a"
NAVY = "#183858"
RED = "#a0272b"
PROFIT = "#22654a"
BALL_COLORS = {"红": "#b4353b", "蓝": "#2b65a5", "绿": "#24734f"}
BALL_TINTS = {"红": "#fae7e8", "蓝": "#e8f0fb", "绿": "#e7f4ec"}
MUTED = "#5b6778"
RULE = "#d7e0ec"
WHITE = "#ffffff"
WIDTH = 1080
TABLE_X = 52
CONTENT_WIDTH = WIDTH - TABLE_X * 2
TABLE_Y = 312
HEADER_HEIGHT = 48
ROW_HEIGHT = 44
SINGLE_COLUMN_LIMIT = 25
PAGE_SIZE = 100

HIT_NAMES = {"std": "中特", "tx_std": "特肖", "pt_std": "平特", "pnum": "平码"}
REBATE_NAMES = {"std": "特码返水", "tx_std": "特肖返水", "pt_std": "平特返水", "pnum": "平码返水"}
SUMMARY_ORDER = {name: i for i, name in enumerate([*HIT_NAMES.values(), *REBATE_NAMES.values()])}
ORDER_STATES = {"posted": "已入账", "review": "待核对", "void": "已撤单"}
ORDER_DETAIL_HEADER = ("section", "识别明细", "金额")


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


def _number_ball(page, number, wave, center, y, *, diameter=38, extra=False, outlined=False):
    color = BALL_COLORS.get(wave, NAVY)
    radius = diameter // 2
    if extra:
        page.box(center - radius - 4, y - radius - 4, diameter + 8, diameter + 8,
                 None, radius=radius + 4, border=color)
    fill = BALL_TINTS.get(wave, "#eaf0f8") if outlined else color
    page.box(center - radius, y - radius, diameter, diameter, fill, radius=radius, border=color if outlined else None)
    page.text(center, y, f"{number:02d}", 22, color if outlined else WHITE, bold=True, align="center", limit=diameter - 4)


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
    page.box(TABLE_X, 192, CONTENT_WIDTH, 80, "#eaf0f8", radius=9)
    metrics = (("本期统计", "bet"), ("返水", "rebate"), ("赔付", "payout"), ("结算净额", "net"))
    cell = CONTENT_WIDTH // len(metrics)
    for i, (label, key) in enumerate(metrics):
        left = TABLE_X + i * cell
        value = totals[key]
        if i:
            page.line(left, 204, left, 260, "#ccd9e9")
        page.text(left + cell // 2, 214, label, 22, MUTED, align="center")
        page.text(left + cell // 2, 245, report_money(value), 34, RED if dec(value) < 0 else NAVY,
                  bold=True, align="center", limit=cell - 20)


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
    equation = f"{report_money(totals['bet'])} − {report_money(totals['rebate'])} − {report_money(totals['payout'])} = {report_money(totals['net'])}"
    page.text(WIDTH // 2, max(left, right) + 28, equation, 28, RED if dec(totals["net"]) < 0 else NAVY,
              bold=True, align="center")


def report_pages(data):
    detail = report_detail(data)
    rows = detail["rows"]
    pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    panels = max(len(detail["payouts"]), len(detail["rebates"]), 1)
    for i in range(pages):
        last = i == pages - 1
        chunk = rows[i * PAGE_SIZE:(i + 1) * PAGE_SIZE]
        columns = 1 if len(chunk) <= SINGLE_COLUMN_LIMIT else 2
        row_count = max(1, (len(chunk) + columns - 1) // columns)
        table_end = TABLE_Y + HEADER_HEIGHT + row_count * ROW_HEIGHT
        height = table_end + (210 + panels * 30 if last else 52)
        page = Page(height)
        _heading(page, data, i + 1, pages)
        if len(chunk) > 1:
            page.text(TABLE_X, 292, f"第 {chunk[0][0]}–{chunk[-1][0]} 笔 · 共 {len(rows)} 笔", 23, MUTED)
        elif chunk:
            page.text(TABLE_X, 292, f"第 {chunk[0][0]} 笔 · 共 {len(rows)} 笔", 23, MUTED)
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
    groups = sorted(((names.get(play, play), selections) for play, selections in plays.items()), key=lambda row: row[0])
    return data["regions"][period["region"]], period["issue"], data["risk"]["numbers"], groups


def _whole_amount(value):
    return int(dec(value).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _net_result(value):
    amount = _whole_amount(value)
    if amount < 0:
        return f"亏  {amount:,}", RED
    if amount > 0:
        return f"盈  +{amount:,}", PROFIT
    return "持平 0", MUTED


def _draw_description(draw):
    return f"{draw['draw_date']} · 来源：{' '.join(draw['source'].split())}"


def _signed_net(amount):
    if not amount:
        return "0"
    rounded = _cents(amount)
    sign = "-" if amount < 0 else "+"
    return sign + (fmt(abs(rounded)) if rounded else "<0.01")


def text_bet_report(data):
    region, _, numbers, plays = _bet_report(data)
    draw = data["draw"]
    lines = []
    if draw:
        drawn = ".".join(f"{number:02d}" for number in draw["numbers"])
        zodiac = f"/{draw['special_zodiac']}" if draw.get("special_zodiac") else ""
        title = f"【当前已录入{region}开奖：{drawn}（特{draw['numbers'][-1]:02d}{zodiac}）】"
        source = " ".join(draw["source"].split())
        lines.extend((f"来源：{source}", "注意：总结将按以上号码结算"))
    else:
        title = f"【{region}待开奖】"

    lines.extend(("", "当前统计："))
    risks = sorted((row for row in numbers if dec(row["amount"])),
                   key=lambda row: (-dec(row["amount"]), row["number"]))
    lines.extend(f"{row['number']:02d}各{row['amount']}   {_signed_net(dec(row['net']))}" for row in risks)
    lines.extend(("", f"【{region}特】小计：{data['risk']['total']}"))

    staple_plays = {"特肖": 0, "平特肖": 1, "平特本命肖": 2}
    for label, selections in sorted(plays, key=lambda row: staple_plays.get(row[0], len(staple_plays))):
        name = {"平特肖": "平特", "单平码": "平码"}.get(label, label)
        lines.extend(("", "--------"))
        for selection, amount in sorted(selections.items(), key=lambda item: -item[1]):
            values = tuple(f"{value:02d}" if isinstance(value, int) else str(value) for value in selection)
            animal_selection = all(isinstance(value, str) and len(value) == 1 for value in selection)
            label_text = ("" if animal_selection else "、").join(values)
            prefix = "平特" if label == "平特肖" else ""
            separator = "" if animal_selection and len(selection) == 1 else "="
            lines.append(f"{prefix}{label_text}{separator}{fmt(amount)}")
        lines.extend((f"【{region}{name}】小计：{fmt(sum(selections.values()))}", "--------"))
    lines.extend(("", f"【{region}】合计：{data['total']}", "", f"=====总计：{data['total']}=====",
                  f"【回水：{data['rebate_total']}】"))
    return title, lines


def bet_report_page(data):
    region, issue, numbers, plays = _bet_report(data)
    draw = data["draw"]
    numbers = sorted(numbers, key=lambda row: (dec(row["net"]), row["number"]))
    rows = [(row["number"], row["amount"], row["payout"], row["net"]) for row in numbers]
    rows.append(("特码小计", data["risk"]["total"], None, None))
    for label, selections in plays:
        if len(selections) == 1:
            selection, = selections
            values = "、".join(f"{value:02d}" if isinstance(value, int) else value for value in selection)
            label = f"{label} · {values}"
        rows.append((label, fmt(sum(selections.values())), None, None))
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
    description = "按试算净额从低到高排列"
    if data["mixed_zodiac_cycles"]:
        description += " · 本期含多个生肖版本，生肖按当前配置显示"
    page.text(x + 4, top - 18, description, 23, MUTED)
    page.box(x, top, CONTENT_WIDTH, HEADER_HEIGHT, NAVY, radius=8)
    page.box(x, top + HEADER_HEIGHT // 2, CONTENT_WIDTH, HEADER_HEIGHT // 2, NAVY)
    page.text(x + 24, top + 24, "号码 / 生肖 / 玩法", 25, WHITE, bold=True)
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
            wave = data["number_waves"][label - 1]
            color = BALL_COLORS.get(wave, NAVY)
            _number_ball(page, label, wave, x + 44, middle, diameter=34, outlined=True)
            page.text(x + 74, middle, data["number_zodiacs"][label - 1], 27, color, bold=True)
        page.text(x + 425, middle, f"{_whole_amount(amount):,}", 28, INK, bold=True, align="right", limit=176)
        if not subtotal:
            page.text(x + 665, middle, f"{_whole_amount(payout):,}", 28, INK, align="right", limit=206)
            result, net_color = _net_result(net)
            page.text(end - 24, middle, result, 28, net_color, bold=True, align="right", limit=255)
        y += ROW_HEIGHT
    page.box(x, top, CONTENT_WIDTH, y - top, None, radius=8, border=RULE)
    page.box(x, y + 24, CONTENT_WIDTH, 70, "#eaf0f8", radius=8)
    page.text(x + 24, y + 59, f"{region}合计", 24, MUTED)
    page.text(x + 192, y + 59, f"{_whole_amount(data['total']):,}", 34, NAVY, bold=True, limit=295)
    page.text(x + 620, y + 59, "返水", 24, MUTED)
    page.text(end - 24, y + 59, f"{_whole_amount(data['rebate_total']):,}", 34, NAVY, bold=True, align="right", limit=240)
    return page.render()


def bet_report_image(directory, data):
    path = Path(directory) / "sixcount-bet-report.png"
    draw_png(bet_report_page(data)).save(path)
    return path


@lru_cache(maxsize=64)
def report_font(size, bold=False):
    from PIL import ImageFont

    font_path = environ.get("SIXCOUNT_REPORT_BOLD_FONT") if bold else None
    font_path = font_path or environ.get("SIXCOUNT_REPORT_FONT")
    if font_path:
        try:
            with Path(font_path).expanduser().open("rb") as font:
                return ImageFont.truetype(font, size)
        except OSError as error:
            raise OSError("无法读取配置的中文报表字体，请核对字体路径及读取权限") from error

    folder = Path(environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    names = ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "simsun.ttc", "msjh.ttc") if bold else (
        "msyh.ttc", "simsun.ttc", "simhei.ttf", "msjh.ttc")
    for name in names:
        try:
            return ImageFont.truetype(str(folder / name), size)
        except OSError:
            continue
    raise OSError("图片报表需要中文字体，请设置 SIXCOUNT_REPORT_FONT 或安装 Windows 中文字体")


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


def _order_text_lines(text, width, size):
    font = report_font(size)
    for paragraph in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not paragraph:
            yield ""
        while paragraph:
            lo, hi = 1, min(len(paragraph), width + 1)
            while lo < hi:
                middle = (lo + hi + 1) // 2
                if font.getlength(paragraph[:middle]) <= width:
                    lo = middle
                else:
                    hi = middle - 1
            yield paragraph[:lo]
            paragraph = paragraph[lo:]


def _order_picture_rows(order):
    yield "section", "下注原文", ""
    for line in _order_text_lines(order["body"] or "无原文", 906, 28):
        yield "text", line, ""
    if order["corrected"]:
        yield "section", "修正内容", ""
        for line in _order_text_lines(order["corrected"], 906, 28):
            yield "text", line, ""
    if order["reason"]:
        yield "section", "状态说明", ""
        for line in _order_text_lines(order["reason"], 906, 28):
            yield "text", line, ""
    yield ORDER_DETAIL_HEADER
    if not order["scopes"]:
        yield "text", "暂无已保存的识别项", ""
    for scope in order["scopes"]:
        yield "scope", f"{scope['region']} · {scope['issue']} 期", f"小计 {_display(scope['amount'])}"
        for item in scope["items"]:
            label = RATE_TABLE.get(item["key"], RATE_TABLE.get(item["play"], (item["play"], None)))[0]
            values = "、".join(f"{value:02d}" if type(value) is int else str(value) for value in item["content"])
            pieces = iter(_order_text_lines(f"{label}  {values}", 660, 28))
            yield "item", next(pieces), _display(item["amount"])
            for line in pieces:
                yield "text", line, ""


def order_picture_pages(order):
    """Render original text and persisted recognition items, one amount per item."""
    rows = list(_order_picture_rows(order))
    detail_start = rows.index(ORDER_DETAIL_HEADER)
    rows_per_page = 23
    page_count = (len(rows) + rows_per_page - 1) // rows_per_page
    scopes = order["scopes"]
    count = sum(len(scope["items"]) for scope in scopes)
    total = _display(sum(dec(scope["amount"]) for scope in scopes))
    last_item = 0
    for index, start in enumerate(range(0, len(rows), rows_per_page), 1):
        chunk = rows[start:start + rows_per_page]
        if start > detail_start:
            chunk.insert(0, ORDER_DETAIL_HEADER)
        elif start + len(chunk) <= detail_start:
            chunk.append(ORDER_DETAIL_HEADER)
        page_items = sum(kind == "item" for kind, _, _ in chunk)
        first_item = last_item + 1
        last_item += page_items
        if page_items:
            item_range = f"{first_item}–{last_item}" if page_items > 1 else str(first_item)
            caption = f"本页第 {item_range} 项 · {page_items} 项"
        else:
            caption = "本页无识别项"
        page = Page(288 + len(chunk) * 46)
        _paper(page)
        page.box(24, 24, 1032, 114, NAVY, radius=15)
        page.text(58, 81, f"查单图片  #{order['id']}", 45, WHITE, bold=True)
        page.text(1020, 82, f"{index} / {page_count}", 23, WHITE, align="right")
        page.box(52, 158, 976, 58, "#eaf0f8", radius=8)
        page.text(74, 187, ORDER_STATES[order["status"]], 28, NAVY, bold=True)
        page.text(255, 187, f"共 {count} 项", 27, MUTED, limit=255)
        page.text(1001, 187, f"合计 {total}", 32, NAVY, bold=True, align="right", limit=459)
        page.text(76, 240, caption, 24, MUTED)
        for position, (kind, text, amount) in enumerate(chunk):
            y = 263 + position * 46
            heading = kind in ("section", "scope")
            if heading or kind == "item":
                fill = "#eaf0f8" if kind == "section" else "#f4f7fb"
                page.box(52, y, 976, 45, fill, radius=4 if heading else 0)
            page.text(76, y + 23, text, 27 if heading else 28, NAVY if heading else INK,
                      bold=heading, limit=663 if amount else 912)
            if amount:
                page.text(1001, y + 23, amount, 26 if heading else 32, NAVY,
                          bold=kind != "scope", align="right", limit=243)
        yield page.render()


def order_picture_images(directory, order):
    for index, page in enumerate(order_picture_pages(order), 1):
        path = Path(directory) / f"order-{order['id']}-{index}.png"
        draw_png(page).save(path)
        yield path
