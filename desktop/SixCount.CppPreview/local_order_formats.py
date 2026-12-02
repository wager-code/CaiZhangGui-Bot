"""Apply confirmed 0.5.72 order formats to the local preview's parsing input."""

import re
import unicodedata

from engine import ReviewRequired
from input_compat import AMT, AMOUNT_UNITS, region_prefix
from sixcount_policy import REGION_LABELS, prepare_order_text


SPACE = r"[ \t]*"
NUMBERS = r"[0-9]{1,2}(?:[.、 \t]+[0-9]{1,2})*[.、 \t]*"
PLAIN_NUMBERS = re.compile(rf"{SPACE}{NUMBERS}")
AMOUNT_LINE = re.compile(rf"{SPACE}各(?:数|号){SPACE}{AMT}{SPACE}{AMOUNT_UNITS}{SPACE}")
NUMBER_BLOCK = re.compile(rf"^(?P<numbers>{SPACE}{NUMBERS}(?:\n{SPACE}{NUMBERS})+)"
                          rf"\n(?P<amount>{AMOUNT_LINE.pattern})$", re.M)
AMOUNT_MARKER_TYPO = re.compile(
    rf"(^|[,、;。])(?P<prefix>{SPACE}(?:(?:特码|散码){SPACE})?)"
    rf"(?P<numbers>[0-9]{{1,2}}(?:[.、 \t-]+[0-9]{{1,2}})*[.、 \t]*)"
    rf"(?:各{SPACE}(?P<repeat>各(?:数|号)?)|(?P<colon>各(?:数|号)?){SPACE}:)"
    rf"{SPACE}(?P<amount>{AMT}{SPACE}{AMOUNT_UNITS}){SPACE}(?=$|[,、;。])", re.M)


def _repair_marker(line):
    return AMOUNT_MARKER_TYPO.sub(
        lambda match: (match[1] + match["prefix"] + match["numbers"] + (match["repeat"] or match["colon"]) + match["amount"]),
        line)


def prepare_local_order(raw):
    text = unicodedata.normalize("NFKC", raw)
    lines = text.splitlines()
    changed = any(AMOUNT_LINE.fullmatch(line) for line in lines)
    if changed:
        numbered = []
        for line, following in zip(lines, [*lines[1:], ""]):
            region, body = region_prefix(line.strip())
            if PLAIN_NUMBERS.fullmatch(body):
                if not following.strip() or region_prefix(following.strip())[0]:
                    raise ReviewRequired({"code": "unattached_each_amount", "message": "空行或地区切换前的号码需要单独注明金额。"})
                if region:
                    numbered.append(REGION_LABELS[region])
                numbered.append(body)
            else:
                numbered.append(line)
        text = NUMBER_BLOCK.sub(lambda match: " ".join(match["numbers"].splitlines()) + " " + match["amount"].strip(),
                                "\n".join(numbered))
        if any(AMOUNT_LINE.fullmatch(line) for line in text.splitlines()):
            raise ReviewRequired({"code": "unattached_each_amount", "message": "这行只有每号金额。请把金额接在同一笔的号码后面。"})
    repaired = []
    for line in text.splitlines():
        region, body = region_prefix(line.strip())
        amended = _repair_marker(body)
        if amended != body:
            changed = True
            line = f"{REGION_LABELS[region]} {amended}" if region else amended
        repaired.append(line)
    return prepare_order_text("\n".join(repaired) if changed else raw)
