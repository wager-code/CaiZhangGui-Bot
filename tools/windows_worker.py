"""Windows connector entry point for an authorized message adapter over JSON lines."""

import argparse
import base64
import json
import os
import sqlite3
import ssl
import sys
from http.client import HTTPException
from pathlib import Path
from uuid import uuid4

FROZEN = getattr(sys, "frozen", False)
if not FROZEN:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.sixcount_activity import WeChatActivity, activity_page, activity_summary
from tools import worker_backup
from tools.wechat_profile import load_config
from tools.worker_client import MAX_PACKET_BYTES, WorkerClient, WorkerRequestError, worker_event_key
from tools.worker_runtime import WorkerStore, queue_event_key, read_queue_counts


CONTENT_LABELS = {"image": "【图片】", "voice": "【语音】", "app": "【文件、链接或卡片】"}


def _log_source(row):
    source = row.pop("source_id", None)
    if row["direction"] != "received" or not isinstance(source, str) or not source.startswith("["):
        return None
    try:
        wechat_id, seq, local_id, shard = json.loads(source)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(wechat_id, str) or type(seq) is not int or type(local_id) is not int or not isinstance(shard, str):
        return None
    return queue_event_key(row["chat_id"], seq, local_id, wechat_id, shard)


def connector_activity_page(state, **filters):
    events, before = activity_page(state, include_source=True, **filters)
    sources = [_log_source(row) for row in events]
    counts = read_queue_counts(state, sources=tuple(set(sources) - {None}))
    upload_states = counts.pop("upload_states")
    for row, source in zip(events, sources):
        if source in upload_states:
            row.update(upload_states[source])
    return events, before, counts


def record_inbound(store, journal, event, chat_name, *, text_preview=None, retain_oversize=False):
    chat_id, wechat_id = event["chat_id"], event["wechat_id"]
    sender, kind, content = event.get("sender"), event.get("kind"), event.get("content", "")
    if not isinstance(sender, str) or kind not in ("text", "image", "voice", "app") or not isinstance(content, str):
        raise ValueError("消息类型或内容无效")
    stored = store.enqueue(event, enforce_controls=True, retain_oversize=retain_oversize)
    source = worker_event_key(wechat_id, event["sort_seq"], event["local_id"], event.get("shard", ""))
    if kind == "text":
        summary = content if text_preview is None else text_preview
    else:
        summary = CONTENT_LABELS[kind]
    journal.received({"id": chat_id, "name": chat_name}, sender, source, kind, summary)
    return stored


def record_dispatch(store, journal, job, part, dispatch):
    if store.reply_scope().get(job["chat_id"]) != job["wechat_id"]:
        return None
    kind = "text" if "text" in part else "image"
    event = journal.begin_send(job, kind, part.get("text", "【图片】"), inbound_source=part.get("inbound_source"))
    result = False
    try:
        result = dispatch()
        return result
    finally:
        state = "deferred" if result is None else "sent" if result is True else "unknown"
        journal.finish_send(event, state)


def chat_argument(text):
    chat_id, separator, wechat_id = text.partition("=")
    if (not separator or not chat_id.isascii() or not chat_id.isdecimal() or len(chat_id) > 19
            or not 1 <= int(chat_id) < 2**63 or not 1 <= len(wechat_id.strip()) <= 120):
        raise argparse.ArgumentTypeError("会话格式为 账本编号=微信会话标识")
    return int(chat_id), wechat_id.strip()


class AdapterBridge:
    def __init__(self, store, session, chats, source, output):
        self.store, self.session, self.chats = store, session, chats
        self.source, self.output = source, output
        self.journal = WeChatActivity(store.path)
        self.store.configure_groups(chats)

    def read(self):
        line = self.source.readline(MAX_PACKET_BYTES + 1)
        if not line:
            raise EOFError
        if len(line.encode("utf-8")) > MAX_PACKET_BYTES or not line.endswith("\n"):
            raise EOFError("适配器请求过大或不完整")
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError("适配器请求无效")
        return value

    def write(self, data):
        print(json.dumps(data, ensure_ascii=False, separators=(",", ":")), file=self.output, flush=True)

    def binding(self, request):
        chat_id, wechat_id = request.get("chat_id"), request.get("wechat_id")
        if type(chat_id) is not int or chat_id not in self.chats or self.chats[chat_id] != wechat_id:
            raise ValueError("当前连接器未授权此会话")
        return chat_id, wechat_id

    def send_part(self, chat_id, wechat_id, part):
        job = {"chat_id": chat_id, "wechat_id": wechat_id, "chat_name": f"会话 #{chat_id}"}
        return record_dispatch(self.store, self.journal, job, part, lambda: self.exchange_part(chat_id, wechat_id, part))

    def exchange_part(self, chat_id, wechat_id, part):
        request_id = uuid4().hex
        outbound = {"text": part["text"]} if "text" in part else {"png": base64.b64encode(part["png"]).decode("ascii")}
        self.write({"op": "send", "id": request_id, "chat_id": chat_id, "wechat_id": wechat_id, "part": outbound})
        response = self.read()
        if response.get("op") != "outcome" or response.get("id") != request_id:
            raise EOFError("适配器发送响应未与当前请求匹配")
        outcome = response.get("result")
        if outcome == "confirmed":
            return True
        if outcome == "not_sent":
            return None
        if outcome == "uncertain":
            return False
        raise EOFError("适配器发送结果无效")

    def execute(self, request):
        action = request.get("op")
        if action == "message":
            event = request.get("event")
            if not isinstance(event, dict):
                raise ValueError("消息格式无效")
            chat_id, _ = self.binding(event)
            return {"stored": record_inbound(self.store, self.journal, event, f"会话 #{chat_id}")}
        if action == "flush":
            submitted, outcome = self.session.flush_pending(inbound_bindings=self.chats, reply_bindings=self.store.reply_scope())
            return {"submitted": submitted, "outcome": outcome}
        if action == "reply":
            chat_id, wechat_id = self.binding(request)
            scope = self.store.reply_scope()
            if scope.get(chat_id) != wechat_id:
                self.session.flush_result(bindings=scope)
                return {"outcome": "paused"}
            return {"outcome": self.session.send_next(chat_id, wechat_id, self.send_part, bindings=scope)}
        if action == "status":
            return self.store.adapter_status()
        if action == "logs":
            chat_id, before = request.get("chat_id"), request.get("before")
            if any(value is not None and (type(value) is not int or not 1 <= value < 2**63)
                   for value in (chat_id, before)):
                raise ValueError("日志会话或分页编号无效")
            events, next_before, _ = connector_activity_page(self.store.path, chat_id=chat_id,
                                                               direction=request.get("direction", "all"), before=before)
            return {"events": events, "next_before": next_before}
        raise ValueError("适配器请求类型无效")

    def run(self):
        while True:
            try:
                request = self.read()
                if request.get("op") == "quit":
                    self.write({"ok": True})
                    return
                self.write({"ok": True, "data": self.execute(request)})
            except EOFError:
                return
            except WorkerRequestError as error:
                self.write({"ok": False, "status": error.status, "error": str(error)})
            except (ValueError, RuntimeError, OSError, HTTPException) as error:
                self.write({"ok": False, "error": str(error)})


def main(argv=None):
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    home = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parents[1]
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["inspect"]:
        return inspect_state(argv[1:], home)
    if argv[:1] == ["probe"]:
        return probe_server(argv[1:])
    if argv[:1] == ["control"]:
        return change_controls(argv[1:], home)
    if argv and argv[0] in ("backup", "restore"):
        return worker_backup.main(argv[0], argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True, help="连接器 HTTPS 源地址")
    parser.add_argument("--chat", required=True, action="append", type=chat_argument, help="账本编号=微信会话标识")
    parser.add_argument("--state", type=Path, default=home / "local" / "worker.sqlite3", help="本机队列路径")
    parser.add_argument("--ca", type=Path, help="设备自定义信任证书，用于 HTTPS 校验")
    args = parser.parse_args(argv)
    chats = dict(args.chat)
    if len(chats) != len(args.chat):
        parser.error("会话编号不能重复")
    try:
        tls = ssl.create_default_context(cafile=str(args.ca) if args.ca else None)
        client = WorkerClient(args.server, os.getenv("SIXCOUNT_WORKER_TOKEN"), context=tls)
        store = WorkerStore(args.state)
        with store.session(client) as session:
            AdapterBridge(store, session, chats, sys.stdin, sys.stdout).run()
    except (ValueError, RuntimeError, OSError) as error:
        parser.exit(2, f"{error}\n")


def positive_id(value):
    number = int(value)
    if not 1 <= number < 2**63:
        raise argparse.ArgumentTypeError("编号无效")
    return number


def inspect_state(argv, home):
    parser = argparse.ArgumentParser(description="只读查看连接器本机队列和微信消息日志")
    parser.add_argument("--state", type=Path, default=home / "local" / "worker.sqlite3")
    parser.add_argument("--chat-id", type=positive_id)
    parser.add_argument("--before", type=positive_id)
    parser.add_argument("--at", type=positive_id)
    parser.add_argument("--direction", choices=("all", "received", "sent"), default="all")
    parser.add_argument("--query", default="")
    parser.add_argument("--review", action="store_true")
    args = parser.parse_args(argv)
    if len(args.query) > 240:
        parser.error("搜索内容过长")
    try:
        groups, review = activity_summary(args.state)
        events, before, result = connector_activity_page(args.state, chat_id=args.chat_id, direction=args.direction,
                                                          before=args.before, at=args.at, query=args.query.strip(),
                                                          review=args.review)
        names = {group["chat_id"]: group for group in (*groups, *result.pop("binding_groups"))}
        result["unverified_empty"] = result.get("unverified_empty", False) and not groups
        result |= {"events": events, "next_before": before, "groups": list(names.values()), "review": review}
    except (OSError, ValueError, sqlite3.Error):
        parser.exit(2, "暂时无法读取本机数据，请检查文件路径和权限。\n")
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


def probe_server(argv):
    parser = argparse.ArgumentParser(description="验证服务器连接与机器人授权")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--server")
    target.add_argument("--config", type=Path)
    parser.add_argument("--ca", type=Path)
    args = parser.parse_args(argv)
    try:
        account, origin, bindings = None, args.server, None
        if args.config is not None:
            account, origin, rooms = load_config(args.config)
            bindings = {room.chat_id: room.wechat_id for room in rooms}
        tls = ssl.create_default_context(cafile=str(args.ca) if args.ca else None)
        WorkerClient(origin, os.getenv("SIXCOUNT_WORKER_TOKEN"), context=tls, account=account).ping(bindings=bindings)
    except WorkerRequestError as error:
        details = {401: "服务器未接受当前设备凭证。", 403: "配置中的会话编号或微信群 ID 未获服务器授权。",
                   404: "服务器缺少机器人授权校验接口，请更新服务器包。", 412: "机器人微信账号与服务器授权不符。"}
        parser.exit(2, f"{details.get(error.status, str(error))}\n")
    except ValueError as error:
        parser.exit(2, f"{error}\n")
    except (OSError, RuntimeError):
        parser.exit(2, "无法建立已验证的 HTTPS 连接，请检查地址、证书及服务状态。\n")
    print('{"ok":true}')


def change_controls(argv, home):
    parser = argparse.ArgumentParser(description="修改连接器的本机监听设置")
    parser.add_argument("--state", type=Path, default=home / "local" / "worker.sqlite3")
    args = parser.parse_args(argv)
    try:
        if not read_queue_counts(args.state)["queue_available"]:
            raise ValueError("请先选择现有连接器队列")
        line = sys.stdin.readline(MAX_PACKET_BYTES + 1)
        if len(line.encode("utf-8")) > MAX_PACKET_BYTES:
            raise ValueError("群设置数据过大")
        request = json.loads(line)
        WorkerStore(args.state).apply_controls(request)
    except (ValueError, RecursionError) as error:
        parser.exit(2, f"{error}\n")
    except (OSError, sqlite3.Error):
        parser.exit(2, "无法保存本机设置，请检查文件路径和权限。\n")
    print('{"ok":true}')


if __name__ == "__main__":
    main()
