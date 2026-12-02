"""Classify incoming text before it leaves an authorized WeChat group."""

import re
import unicodedata


COMMAND = re.compile(
    r"(?:帮助|菜单|状态|总数|汇总|报表|图片报表|总结|图片总结|查开奖|赔率|费率|"
    r"查单(?:图片)?(?:[ \t]*#?-?[1-9][0-9]{0,19})?)"
)
MANAGEMENT = re.compile(
    r"(?:开启本群|关闭本群|清空天数|(?:设置|增加|减少)天数[ \t]*[0-9]{1,4}|"
    r"设置费率(?:[ \t\n].*)?|飞单(?:[ \t]+#.*)?)", re.S
)
AMOUNT = r"(?:[0-9]+(?:\.[0-9]+)?|[一二两三四五六七八九十百千万]+)"
PLAYS = r"特码|特肖|平特|平码|连码|连肖|散码|六肖|尾数|半波|生肖|正码|不中|二中二|三中三|三中二|特串"
TARGET = r"(?<![0-9A-Za-z])[0-9]{1,2}(?![0-9A-Za-z])|[鼠牛虎兔龙蛇马羊猴鸡狗猪]|[红蓝绿](?:波|单|双)|[大小单双]"
ORDER_SHAPE = re.compile(
    rf"(?:(?:{PLAYS})[ \t]*[0-9鼠牛虎兔龙蛇马羊猴鸡狗猪][^\n]{{0,42}}{AMOUNT}[ \t]*(?:元|块|米|注)(?=$|[、,;。\n])|"
    rf"(?:{TARGET})[^\n]{{0,40}}(?:各(?:号|数)?|每(?:号|数)?|[买下压])\s*{AMOUNT}|"
    rf"(?:{TARGET})[ \t、.,\-]+{AMOUNT}[ \t]*(?:元|块|米|蚊|圆|角|注|[kKwW千万])(?=$|[^A-Za-z0-9]))"
)
COMPACT = re.compile(
    rf"(?m)^[ \t]*(?:(?:新澳门|老澳门|香港|新澳|老澳|港|澳|{PLAYS}|特)[: \t]*)?"
    rf"(?:{TARGET})(?:[.、, \t-]+(?:{TARGET}))*[ \t]*(?:[=:*×/]|[ \t]+)[ \t]*{AMOUNT}"
    rf"[ \t]*(?:元|块|米|蚊|圆|角|注|[kKwW千万])?[ \t]*$"
)
EMBEDDED = re.compile(r"(?im)^\s*(?:<\?xml|<appmsg\b|<msg\b|<refermsg\b|\[引用消息\]|\[系统消息\])")


def capture_kind(body):
    text = unicodedata.normalize("NFKC", body).strip()
    if not text or len(text) > 20000 or "\0" in text or EMBEDDED.search(text):
        return None
    if COMMAND.fullmatch(text):
        return "command"
    if MANAGEMENT.fullmatch(text):
        return None
    return "business" if ORDER_SHAPE.search(text) or COMPACT.search(text) else None
