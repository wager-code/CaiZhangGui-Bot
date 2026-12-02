"""Built-in WeChat commands and the syntax accepted for group aliases."""

import re

from engine import RuleError
from sixcount_rates import RATE_COMMAND

QUERY_COMMANDS = ("帮助", "菜单", "状态", "总数", "报表", "图片报表", "总结", "图片总结", "查开奖")
LOOKUP = "查单"
LOOKUP_IMAGE = "查单图片"
LOOKUP_COMMANDS = (LOOKUP, LOOKUP_IMAGE)
LOOKUP_COMMAND = re.compile(r"(查单图片|查单)(?:[ \t]*[#＃]?([0-9]{1,18}))?")
ALIAS_COMMAND = re.compile(r"([^\s#＃]+)(?:(?:[ \t]+[#＃]?|[#＃])([0-9]{1,18}))?")
ALIAS_TARGETS = (*QUERY_COMMANDS, *LOOKUP_COMMANDS, RATE_COMMAND)


def canonical_command(command):
    """Resolve legacy stored targets and local report requests."""
    return "总数" if command == "汇总" else command


def alias_token(value):
    return (isinstance(value, str) and 1 <= len(value) <= 24 and value[0].isalpha()
            and all(char.isalpha() or char.isdecimal() for char in value))


def alias_definition(name, target):
    if not isinstance(name, str) or not alias_token(name.strip()):
        raise RuleError("别名须以文字开头，使用 1 至 24 个文字或数字")
    name = name.strip()
    if name in ALIAS_TARGETS or name.startswith(LOOKUP):
        raise RuleError("原指令及查单格式不能用作别名")
    target = canonical_command(target)
    if target not in ALIAS_TARGETS:
        raise RuleError("请选择一个原指令")
    return name, target
