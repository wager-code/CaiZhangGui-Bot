"""The user's current play list and inclusive payout defaults for new orders."""

import re
import unicodedata

from engine import RuleError, dec, fmt
from input_compat import AMT, AMOUNT_UNITS, ZOD, region_prefix

STANDARD_ODDS = ("46", "47")
RATE_TABLE = {
    "std": ("特码", STANDARD_ODDS[0]),
    "oeven": ("单双", "1.8"), "bsize": ("大小", "1.8"),
    "digit_sum": ("合数", "1.8"), "beast": ("家野", "1.8"),
    "szod": ("六肖中", "1.8"), "szod5": ("五肖", "2.1"), "szod4": ("四肖", "2.7"),
    "pt_std": ("平特肖", "2"), "pt_spec": ("平特本命肖", "1.8"),
    "l2": ("二连肖", "4"), "l2_spec": ("二连带本命肖", "3.5"),
    "l3": ("三连肖", "10"), "l3_spec": ("三连带本命肖", "9"),
    "l4": ("四连肖", "30"), "l4_spec": ("四连带本命肖", "25"),
    "l5": ("五连肖", "100"), "l5_spec": ("五连带本命肖", "85"),
    "wave/红波": ("红波", "2.62"), "wave/蓝波": ("蓝波", "2.65"), "wave/绿波": ("绿波", "2.65"),
    "wave/红单": ("红单", "5"), "wave/红双": ("红双", "5"),
    "wave/绿单": ("绿单", "5"), "wave/绿双": ("绿双", "5"),
    "wave/蓝单": ("蓝单", "5"), "wave/蓝双": ("蓝双", "5"),
    "i4": ("四中四", "9800"), "i3": ("三中三", "600"), "i2": ("二中二", "60"), "i23": ("三中二", "20"),
    "special_pair": ("特碰", "130"), "soft_pair": ("软碰", "100"),
    "tail0": ("零尾", "1"), "tail": ("一尾", "1.8"),
    "tlink2": ("二连尾", "3"), "tlink3": ("三连尾", "5"),
    "tlink4": ("四连尾", "15"), "tlink5": ("五连尾", "40"),
    "pnum": ("单平码", "7"),
    "nhit5": ("五不中", "2"), "nhit6": ("六不中", "2.4"),
    "nhit7": ("七不中", "2.8"), "nhit8": ("八不中", "3.5"),
    "nhit9": ("九不中", "4.2"), "nhit10": ("十不中", "5"),
    "nhit11": ("十一不中", "6"), "nhit12": ("十二不中", "7"),
}
ORDER_PLAYS = frozenset(key.split("/", 1)[0] for key in RATE_TABLE)
REGION_LABELS = {"Macau": "新澳", "OldMacau": "老澳", "HK": "香港"}
RATE_PREFIX = re.compile(r"(46|47)\s*倍\s*")
ORDER_ALIASES = {"单平码": "平码", "六肖中": "六肖", "一尾": "平尾",
                 "零尾": "平特0尾", "家野": "家禽野兽", "平特肖": "平特"}
ORDER_ALIAS = re.compile(r"(^|[、,;。\s])(" + "|".join(ORDER_ALIASES) + r")[\s:：]*")
NUMBER_WITH_UNIT = re.compile(rf"(0?[1-9]|[1-4][0-9])\s*号\s*({AMT})\s*([元圆米块斤])\s*[。.]?")
STANDARD_NUMBER = r"(?:0?[1-9]|[1-4][0-9])"
STANDARD_LINE = re.compile(rf"{STANDARD_NUMBER}(?:[ .、\t]+{STANDARD_NUMBER})*\s*各\s*{AMT}\s*{AMOUNT_UNITS}")
PACKED_EACH_NUMBER = re.compile(rf"(?:^|(?<=[\s,、;。·:倍]))包\s*([{ZOD}])\s*各数(?=\s*{AMT})")
SLASH_SINGLE = re.compile(rf"({STANDARD_NUMBER})\s*\.?\s*/\s*({AMT})\s*({AMOUNT_UNITS})")
SLASH_GROUP = re.compile(rf"({STANDARD_NUMBER}(?:\s*/\s*{STANDARD_NUMBER})+)\s*各\s*({AMT})\s*({AMOUNT_UNITS})")


def rate_rows(config):
    for key, (name, _) in RATE_TABLE.items():
        play, _, selection = key.partition("/")
        pair = config["params"][play]
        if selection:
            pair = pair.get("by_selection", {}).get(selection, pair)
        yield key, name, pair


def apply_default_payouts(config):
    for key, (_, odds) in RATE_TABLE.items():
        play, _, selection = key.partition("/")
        pair = config["params"][play]
        if selection:
            pair = pair.setdefault("by_selection", {}).setdefault(selection, {"rebate": pair["rebate"]})
        pair["odds"] = odds
    config["parameter_source"] = "用户确认的赔率表"
    return config


def validate_rate_keys(rates):
    if not isinstance(rates, dict) or rates.keys() - RATE_TABLE.keys():
        raise RuleError("只能修改当前赔率表中的玩法")
    if "std" in rates:
        pair = rates["std"]
        if not isinstance(pair, dict) or fmt(pair.get("odds")) not in STANDARD_ODDS:
            raise RuleError("特码默认赔率只能是 46 或 47")


def validate_order_plays(items):
    if any(item["play"] not in ORDER_PLAYS for item in items):
        raise RuleError("包含当前赔率表外的玩法，请核对原单")
    if any(item["play"] == "std" and dec(item["odds"]) not in (46, 47) for item in items):
        raise RuleError("特码赔率只能是 46 或 47")


def _confirmed_slash_clauses(text):
    if "/" not in text or "," not in text:
        return text
    clauses = [clause.strip() for clause in text.split(",")]
    groups = [SLASH_GROUP.fullmatch(clause) for clause in clauses]
    singles = [SLASH_SINGLE.fullmatch(clause) for clause in clauses]
    if not (any(groups) and any(singles) and all(group or single for group, single in zip(groups, singles))):
        return text
    result = []
    for group, single in zip(groups, singles):
        match = group or single
        numbers = " ".join(match[1].split("/")) if group else match[1]
        result.append(f"{numbers}各{match[2]}{match[3]}")
    return ", ".join(result)


def _prepare_odds_header(lines):
    if len(lines) < 2:
        return lines
    header = unicodedata.normalize("NFKC", lines[0].strip())
    note = RATE_PREFIX.fullmatch(header)
    if note is None:
        return lines
    if len(lines) == 2:
        return [header + " " + lines[1].lstrip()]
    region, first = region_prefix(unicodedata.normalize("NFKC", lines[1].strip()))
    orders = [first, *(unicodedata.normalize("NFKC", line.strip()) for line in lines[2:])]
    if region and all(STANDARD_LINE.fullmatch(order) for order in orders):
        return [REGION_LABELS[region], *(f"{note[1]}倍 {order}" for order in orders)]
    return lines


def prepare_order_text(raw):
    """Preserve message boundaries and move explicit regional price notes into parser order."""
    lines = raw.splitlines()
    if len(lines) > 1 and lines[0].strip() == "噢":
        lines = lines[1:]
    lines = _prepare_odds_header(lines)
    result = []
    for line in lines:
        text = line.strip()
        normalized = unicodedata.normalize("NFKC", text)
        packed = PACKED_EACH_NUMBER.sub(r"\1各数", normalized)
        clauses = _confirmed_slash_clauses(packed)
        if clauses != normalized:
            text = normalized = clauses
        note = RATE_PREFIX.match(normalized)
        if note:
            region, body = region_prefix(normalized[note.end():])
            if region and body:
                body = body.removeprefix("特码·").removeprefix("特·").lstrip()
                text = f"{REGION_LABELS[region]} {note[1]}倍 {body}"
        if single := NUMBER_WITH_UNIT.fullmatch(normalized):
            text = f"{single[1]}={single[2]}{single[3]}"
        text = ORDER_ALIAS.sub(lambda match: match[1] + ORDER_ALIASES[match[2]] + " ", text)
        result.append(text)
    return "\n".join(result)
