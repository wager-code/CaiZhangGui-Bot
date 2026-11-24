"""Read draw feeds configured by the local operator, and require an exact period match."""

import json
import os
import re
from http.client import HTTPException
from html.parser import HTMLParser
from urllib.error import URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from engine import RuleError, validate_draw
from sixcount_ledger import REGIONS, date_key

MAX_FEED_BYTES = 256_000
SOURCE_VARS = {"Macau": "SIXCOUNT_MACAU_DRAW_URL", "OldMacau": "SIXCOUNT_OLD_MACAU_DRAW_URL", "HK": "SIXCOUNT_HK_DRAW_URL"}
MACAU_SOURCES = (
    "https://www.taotielhc.cc/lottery/xam_lhc/history",
    "https://1386668.com/tools/trend/xinao/",
)
REFERENCE = {"HK": "https://bet.hkjc.com/ch/marksix/results", "Macau": MACAU_SOURCES[0]}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def source_status():
    return {r: {"configured": r == "Macau" or bool(os.environ.get(var, "").strip()), "reference": REFERENCE.get(r),
                "description": "第三方双源核对" if r == "Macau" and not os.environ.get(var, "").strip() else "自定义 JSON 源"}
            for r, var in SOURCE_VARS.items()}


def matching_result(payload, region, issue):
    rows = payload if isinstance(payload, list) else [payload]
    matches = [row for row in rows if isinstance(row, dict) and row.get("region") == region and str(row.get("issue")) == issue]
    if not matches:
        raise RuleError(f"开奖源没有 {REGIONS[region]} {issue} 期的结果")
    results = [(validate_draw(row.get("numbers")), date_key(row.get("date"))) for row in matches]
    if any(result != results[0] for result in results):
        raise RuleError("开奖源返回同一期的不同结果，请核对")
    return results[0]


class DrawTable(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        elif tag == "td" and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data.strip())

    def handle_endtag(self, tag):
        if tag == "td" and self.row is not None and self.cell is not None:
            self.row.append(" ".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row, self.cell = None, None


def parse_macau_html(html, issue):
    table = DrawTable()
    table.feed(html)
    rows = []
    for row in table.rows:
        if len(row) < 3 or row[0] != issue:
            continue
        if not re.fullmatch(r"[\d-]{10}(?: \d{2}:\d{2}:\d{2})?", row[1]):
            continue
        if re.search(r"[^0-9\s+\-特鼠牛虎兔龙龍蛇马馬羊猴鸡雞狗猪豬]", row[2]):
            continue
        numbers = [int(n) for n in re.findall(r"[0-9]+", row[2])]
        rows.append({"region": "Macau", "issue": issue, "date": row[1][:10], "numbers": numbers})
    return matching_result(rows, "Macau", issue)


def read_source(url, content_type):
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        if parsed.scheme != "https" or not hostname or parsed.username or parsed.password or parsed.fragment:
            raise RuleError("开奖源须为无登录信息、无片段的 HTTPS 地址")
        request = Request(url, headers={"Accept": content_type, "User-Agent": "SixCount/1.0"})
        with build_opener(NoRedirect()).open(request, timeout=10) as response:
            if response.headers.get_content_type() != content_type:
                raise RuleError(f"开奖源 {hostname} 返回了非预期内容")
            body = response.read(MAX_FEED_BYTES + 1)
        if len(body) > MAX_FEED_BYTES:
            raise RuleError("开奖数据过大")
        return body.decode("utf-8-sig"), hostname
    except RuleError:
        raise
    except (OSError, URLError, HTTPException, ValueError, RecursionError) as exc:
        raise RuleError(f"开奖源 {urlsplit(url).netloc} 请求失败或返回无效内容") from exc


def fetch_draw(region, issue):
    variable = SOURCE_VARS[region]
    template = os.environ.get(variable, "").strip()
    if not template and region == "Macau":
        if not re.fullmatch(r"20\d{5}", issue):
            raise RuleError("新澳双源核对使用完整七位期号，例如 2026327")
        first, first_host = read_source(MACAU_SOURCES[0], "text/html")
        numbers, draw_date = parse_macau_html(first, issue)
        second, second_host = read_source(MACAU_SOURCES[1], "text/html")
        if parse_macau_html(second, issue) != (numbers, draw_date):
            raise RuleError("两个新澳开奖源的日期或号码不一致，请人工核对")
        return numbers, draw_date, f"第三方双源一致：{first_host} / {second_host}"
    if not template:
        raise RuleError(f"{REGIONS[region]}尚未配置开奖源（{variable}）")
    raw, hostname = read_source(template.replace("{issue}", quote(issue, safe="")), "application/json")
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise RuleError("开奖源返回无效 JSON") from exc
    numbers, draw_date = matching_result(payload, region, issue)
    return numbers, draw_date, hostname
