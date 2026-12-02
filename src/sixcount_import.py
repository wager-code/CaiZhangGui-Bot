"""Read forward-card text and preserve a bounded outline of its attachments."""

import re
from xml.etree import ElementTree

from engine import RuleError


MAX_FORWARD_BYTES = 256 * 1024
MAX_FORWARD_ITEMS = 200
MAX_FORWARD_DEPTH = 8
IMPORT_LABELS = {"forward": "合并转发", "image": "图片", "voice": "语音"}
DECLARATIONS = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
FORWARD_TYPE = re.compile(r"<type>\s*19\s*</type>")


class _MissingForwardContent(RuleError):
    pass


def attachment_item(kind, forwarded=False):
    if kind not in ("image", "voice"):
        raise RuleError("该附件类型暂不支持")
    origin = "转发" if forwarded else "微信"
    return {"kind": kind, "body": f"【{origin}{IMPORT_LABELS[kind]}待核对】", "reason": "附件待补传并核对"}


def _xml(content):
    if len(content.encode("utf-8")) > MAX_FORWARD_BYTES or DECLARATIONS.search(content):
        raise RuleError("转发记录过大或 XML 含不支持的声明")
    try:
        return ElementTree.fromstring(content)
    except (ElementTree.ParseError, ValueError) as error:
        raise RuleError("转发记录 XML 无效") from error


def _container(node, depth=0):
    if node.tag == "recordinfo":
        return node
    if depth >= 4:
        raise RuleError("转发记录包装层过多")
    children = list(node)
    if len(children) == 1 and children[0].tag in ("recordinfo", "recorditem", "recordxml"):
        return _container(children[0], depth + 1)
    payload = (node.text or "").strip()
    if not children and payload.startswith("<"):
        return _container(_xml(payload), depth + 1)
    if not children and node.tag in ("recorditem", "recordxml", "datadesc"):
        raise _MissingForwardContent("转发卡片未携带可展开的聊天记录")
    raise RuleError("转发卡片未携带可展开的聊天记录")


def forward_items(content):
    """Return None for other app cards; return ordered review drafts for type 19."""
    return read_forward(content)[0]


def read_forward(content):
    """Return review drafts and the first missing-content error used by older versions."""
    if not isinstance(content, str):
        return None, None
    content = content.strip()
    if not content.startswith("<"):
        return None, None
    root = _xml(content)
    if root.tag == "recordinfo":
        record, title = root, ""
    else:
        app = root if root.tag == "appmsg" else root.find("appmsg") if root.tag == "msg" else None
        if app is None or (app.findtext("type") or "").strip() != "19":
            return None, None
        containers = [child for child in app if child.tag in ("recorditem", "recordxml", "recordinfo")]
        if len(containers) != 1:
            raise RuleError("转发卡片缺少唯一的聊天记录")
        record, title = _container(containers[0]), (app.findtext("title") or "").strip()[:120]

    items = []
    seen = 0
    legacy_error = None

    def read(node, parent):
        nonlocal seen, legacy_error
        if len(parent) >= MAX_FORWARD_DEPTH:
            raise RuleError("转发记录嵌套过深")
        lists = node.findall("datalist")
        if len(lists) != 1:
            raise RuleError("转发消息的记录列表不完整")
        children = lists[0].findall("dataitem")
        count = lists[0].get("count")
        if len(children) != len(lists[0]) or (count is not None and (
                not count.isascii() or not count.isdecimal() or len(count) > 9 or int(count) != len(children))):
            raise RuleError("转发消息的记录条数无法核对")
        for index, child in enumerate(children, 1):
            seen += 1
            if seen > MAX_FORWARD_ITEMS:
                raise RuleError("单个转发卡片最多导入 200 项，请分批导入")
            path = (*parent, index)
            tag = child.get("datatype")
            if tag == "17":
                inner = next((child.find(name) for name in ("recordinfo", "recorditem", "recordxml", "datadesc")
                              if child.find(name) is not None), None)
                try:
                    if inner is None:
                        raise _MissingForwardContent("嵌套转发未携带可展开内容")
                    nested = _container(inner)
                except _MissingForwardContent as error:
                    legacy_error = legacy_error or str(error)
                else:
                    read(nested, path)
                    continue
            kind = {"1": "forward", "2": "image", "3": "voice"}.get(tag, "forward")
            body = (child.findtext("datadesc") or "") if tag == "1" else ""
            reason = "转发原文待核对" if kind == "forward" else "转发附件待补传并核对"
            if tag == "17":
                body = "【嵌套转发待核对】"
                reason = "嵌套转发未携带原文，请在微信中打开原卡片核对"
            elif not body.strip():
                body = f"【转发{IMPORT_LABELS[kind]}待核对】" if kind != "forward" else "【转发项目待人工核对】"
            if len(body) > 20000:
                raise RuleError("一项转发原文超过 20000 字，请分批导入")
            items.append({
                "kind": kind, "body": body, "label": (child.findtext("sourcename") or "").strip()[:120],
                "stamp": (child.findtext("sourcetime") or "").strip()[:64],
                "path": ".".join(map(str, path)), "title": title,
                "reason": reason,
            })

    read(record, ())
    if not items:
        raise RuleError("转发记录里没有可导入项目")
    return items, legacy_error
