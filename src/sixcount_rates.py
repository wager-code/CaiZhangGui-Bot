"""Copyable group rate sheets and the shared rate overlay."""

import hashlib
import re
import unicodedata
from collections import Counter
from decimal import Decimal

from engine import RuleError, dec, fmt
from sixcount_policy import rate_rows

RATE_COMMAND = "设置费率"
RATE_HEADER = "本群费率"
RATE_HELP = "复制整条改完发回。赔率/水位，缺水位用默认。特码46或47，0.04=4%，*保留。"
NORMALIZED_HELP = unicodedata.normalize("NFKC", RATE_HELP)
DEFAULT = "默认水位="
UNIFORM = "统一水位="
KEEP = "*"
WECHAT_TEXT_LIMIT = 1023
NUMBER = r"[0-9]+(?:\.[0-9]+)?"
ROW = re.compile(rf"([^=]+?)\s*=\s*({NUMBER}|\*)(?:\s*/\s*({NUMBER}%?|\*))?")
SHORT_NAMES = {
    "pt_spec": "平特本肖",
    "l2_spec": "二连带本", "l3_spec": "三连带本", "l4_spec": "四连带本", "l5_spec": "五连带本",
}


def apply_rates(config, rates):
    if not isinstance(rates, dict):
        raise RuleError("赔率设置格式无效")
    for key, pair in rates.items():
        if not isinstance(key, str) or not isinstance(pair, dict) or set(pair) != {"odds", "rebate"}:
            raise RuleError("玩法参数无效")
        if key.startswith("wave/"):
            config["params"]["wave"].setdefault("by_selection", {})[key.split("/", 1)[1]] = pair
        elif key in config["params"]:
            config["params"][key].update(pair)
        else:
            raise RuleError("玩法参数无效")


def is_rate_sheet(text):
    first = unicodedata.normalize("NFKC", text.lstrip().partition("\n")[0].strip())
    return first == NORMALIZED_HELP or first == RATE_HEADER or first.startswith(RATE_HEADER + " ")


def _rows(config):
    return [(key, SHORT_NAMES.get(key, name), pair) for key, name, pair in rate_rows(config)]


def _header(wechat_id, rows):
    body = "\n".join(f"{key}={fmt(pair['odds'])}/{fmt(pair['rebate'])}" for key, _, pair in rows)
    digest = hashlib.sha256((wechat_id + "\n" + body).encode("utf-8")).hexdigest()[:16]
    return RATE_HEADER + " " + digest


def rate_sheet(config, wechat_id):
    rows = _rows(config)
    water = [_shift_water(pair["rebate"], -2) for _, _, pair in rows]
    common = Counter(water).most_common(1)[0][0]
    if len(common) > 32:
        common = KEEP
    header = [_header(wechat_id, rows), RATE_HELP, DEFAULT + common, UNIFORM + KEEP]
    body = [f"{name}={fmt(pair['odds'])}" + ("" if value == common else f"/{value}")
            for (_, name, pair), value in zip(rows, water)]
    sheet = "\n".join((*header, *body))
    # With unusually long configured decimals, keep every editable play in the same message.
    # A star preserves that row's existing value when the sheet is returned.
    excess = len(sheet.encode("utf-8")) - WECHAT_TEXT_LIMIT
    if excess > 0:
        spare = [f"{name}=*/*" for _, name, _ in rows]
        for index in sorted(range(len(rows)), key=lambda i: len(spare[i]) - len(body[i])):
            savings = len(body[index]) - len(spare[index])
            if savings <= 0 or excess <= 0:
                break
            body[index] = spare[index]
            excess -= savings
        sheet = "\n".join((*header, *body))
    return sheet


def _shift_water(value, places):
    sign, digits, exponent = dec(value).as_tuple()
    return fmt(Decimal((sign, digits, exponent + places)))


def _rebate(value):
    if not re.fullmatch(NUMBER + r"%?", value):
        raise RuleError("水位请填写小数或百分比，例如 0.04 或 4%")
    amount = fmt(value[:-1]) if value.endswith("%") else _shift_water(value, 2)
    if not 0 <= dec(amount) <= 100:
        raise RuleError("水位须在 0 至 1 之间，或填写 0% 至 100%")
    return amount


def read_rate_sheet(text, config, wechat_id):
    if len(text) > 12000:
        raise RuleError("费率单过长，请重新获取模板")
    lines = [line.strip() for line in unicodedata.normalize("NFKC", text).splitlines() if line.strip()]
    rows = _rows(config)
    if not lines or lines.pop(0) != _header(wechat_id, rows):
        raise RuleError("费率单不属于本群或已更新，请发送「设置费率」取得新模板")
    if lines and lines[0] == NORMALIZED_HELP:
        lines.pop(0)
    if len(lines) < 2 or not lines[0].startswith(DEFAULT) or not lines[1].startswith(UNIFORM):
        raise RuleError("请保留模板的默认水位、统一水位和各玩法行")
    common = lines.pop(0).removeprefix(DEFAULT).strip()
    shared = lines.pop(0).removeprefix(UNIFORM).strip()
    default = None if common == KEEP else _rebate(common)
    uniform = None if shared == KEEP else _rebate(shared)
    names = {unicodedata.normalize("NFKC", name): (key, pair) for key, name, pair in rows}
    rates = {}
    for line in lines:
        match = ROW.fullmatch(line)
        if not match or match[1] not in names:
            raise RuleError("玩法行不完整、重复或格式错误，请只修改赔率和水位的数字")
        key, pair = names[match[1]]
        if key in rates:
            raise RuleError("费率单里有重复的玩法")
        odds = fmt(pair["odds"]) if match[2] == KEEP else fmt(match[2])
        current = fmt(pair["rebate"])
        if match[3] == KEEP or (match[3] is None and default is None):
            individual = current
        elif match[3] is None:
            individual = default
        else:
            individual = _rebate(match[3])
        rates[key] = {"odds": odds, "rebate": individual if uniform is None else uniform}
    if len(rates) != len(rows):
        raise RuleError("费率单缺少玩法，请复制完整模板")
    return rates
