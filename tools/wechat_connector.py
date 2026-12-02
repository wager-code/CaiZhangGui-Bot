"""Connect selected local WeChat conversations to the SixCount ledger on Windows."""

import argparse
import logging
import re
import sys
import time
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_activity import WeChatActivity
from sixcount_import import FORWARD_TYPE, IMPORT_LABELS, attachment_item, read_forward
from sixcount_ledger import DEFAULT_DB, REGIONS, Ledger
from sixcount_rates import RATE_COMMAND, WECHAT_TEXT_LIMIT, is_rate_sheet
from sixcount_commands import LOOKUP, LOOKUP_COMMAND, LOOKUP_IMAGE, QUERY_COMMANDS, canonical_command
from sixcount_report import ORDER_STATES, bet_report_image, order_picture_images, report_detail, report_images, report_money, text_bet_report
from tools.listener_status import ListenerPublisher
from tools.wechat_background import BackgroundChat, load_sdk
from tools.wechat_desktop import ForegroundChat
from tools.wechat_source import (AccountInUse, MESSAGE_TYPES, WECHAT_PAGE_SIZE, account_sender_lock,
                                 clean_message_text, complete_page, exact_conversation, has_conversation)
from tools.wechat_tray import ListenerHealth, WindowsTray, wechat_process
from tools.worker_client import MAX_REPLY_BYTES

ATTACHMENT_PREVIEWS = {"image": "【图片】", "voice": "【语音】", "app": "【文件、链接或卡片】"}


def report_lines(data, command):
    command = canonical_command(command)
    if command == "报表":
        return text_bet_report(data)
    period, orders = data["period"], data["orders"]
    title = f"{REGIONS[period['region']]} {period['issue']} · {command}"
    if command == "总数":
        draw_state = "已开奖" if data["draw"] else "未开奖"
        lines = [f"【{draw_state}】", f"本会话入账 {data['total']} · 共 {len(orders)} 笔"]
        if data["settlement"]:
            total = data["settlement"]["total"]
            lines.append(f"赔付 {report_money(total['payout'])} · 返水 {report_money(total['rebate'])} · 净额 {report_money(total['net'])}")
        return title, lines
    if command == "状态":
        state = "已开奖" if data["draw"] else ("收录中" if period["open"] else "已截止")
        pending = len(data["pending"])
        return title, [f"本期 {state}", f"本会话已入账 {len(orders)} 笔 · 待核对 {pending}{'+' if pending == 100 else ''} 条"]
    if command == "查开奖":
        draw = data["draw"]
        if draw is None:
            return title, ["该期尚未录入开奖。"]
        regular = " ".join(f"{n:02d}" for n in draw["numbers"][:6])
        return title, [f"{draw['draw_date']} · {regular} · 特码 {draw['numbers'][6]:02d}", f"来源 {draw['source']}"]
    intake = f"统计金额 {data['total']} · 共 {len(orders)} 笔"
    if not data["settlement"]:
        return title, ["【未开奖】该期尚未录入开奖。", intake]
    draw = data["draw"]
    numbers = " ".join(f"{n:02d}" for n in draw["numbers"][:6])
    detail = report_detail(data)
    total = detail["totals"]
    lines = ["【已开奖 · 结算明细】", f"开奖 {draw['draw_date']}", f"{numbers} · 特码 {draw['numbers'][6]:02d}",
             "", intake,
             f"净额 {report_money(total['net'])} · 赔付 {report_money(total['payout'])} · 返水 {report_money(total['rebate'])}"]
    if detail["payouts"]:
        lines.extend(("", "中奖赔付"))
        lines.extend(f"{name} {amount}" for name, amount in detail["payouts"])
    hits = [(number, text) for number, _, text in detail["rows"] if text]
    if hits:
        lines.extend(("", "中奖明细"))
        lines.extend(f"第 {number} 笔 · {text}" for number, text in hits)
    else:
        lines.extend(("", "本期无中奖记录。"))
    return title, lines


def _text_report_parts(title, lines):
    body = "\n".join(lines)
    message = f"{title}\n{body}"
    if len(message.encode("utf-8")) <= WECHAT_TEXT_LIMIT:
        return [message]
    budget = WECHAT_TEXT_LIMIT - len(title.encode("utf-8")) - 32
    parts = []
    while body:
        part = body.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
        if len(part) < len(body) and part.rfind("\n") > 0:
            part = part.rsplit("\n", 1)[0]
        parts.append(part)
        body = body[len(part):].lstrip("\n")
    return [f"{title}（{i}/{len(parts)}）\n{part}" for i, part in enumerate(parts, 1)]


def _order_reply_lines(order, command=LOOKUP):
    if order is None or order["status"] == "ignored":
        return command, [f"本会话找不到对应记录。发「{command}」看最近一条，或发「{command} #单号」。"]
    state = ORDER_STATES[order["status"]]
    lines = [f"{scope['region']} {scope['issue']} 期 · 金额 {scope['amount']}" for scope in order["scopes"]]
    if order["reason"]:
        lines.append(f"原因 {order['reason']}")
    if order["receipt"]:
        lines.append(order["receipt"])
    if order["import_kind"]:
        lines.append(f"来源 {IMPORT_LABELS[order['import_kind']]}")
    for caption, body in (("原文", order["body"]), ("修正后", order["corrected"])):
        if body:
            lines.append(f"{caption} {body[:240]}{'…（完整内容见工作台）' if len(body) > 240 else ''}")
    return f"{command} #{order['id']} · {state}", lines


def order_reply(ledger, job):
    order = ledger.lookup_order(job["chat_id"], int(job["content"])) if job["content"] else None
    return _order_reply_lines(order)


def order_picture_reply(order):
    if order is None or order["status"] == "ignored":
        title, lines = _order_reply_lines(order, LOOKUP_IMAGE)
        yield {"text": "\n".join((title, *lines))}, True
        return
    with TemporaryDirectory(prefix="sixcount-order-picture-") as directory:
        remaining = (MAX_REPLY_BYTES - 32768) * 3 // 4
        paths = []
        try:
            for path in order_picture_images(directory, order):
                remaining -= path.stat().st_size
                if remaining < 0:
                    break
                paths.append(path)
        except (OSError, ImportError):
            notice = "图片暂时无法生成，以下为文字查单。"
        else:
            if remaining >= 0:
                for index, path in enumerate(paths, 1):
                    yield {"image": path}, index == len(paths)
                return
            notice = "订单的图片明细超过可发送大小，请在工作台查看完整识别项。"
    title, lines = _order_reply_lines(order, LOOKUP_IMAGE)
    parts = _text_report_parts(title, [notice, *lines])
    for index, part in enumerate(parts, 1):
        yield {"text": part}, index == len(parts)


def resolve_conversation(db, name):
    """Return the unique identifier behind an exact displayed name or remark."""
    try:
        return exact_conversation(db, name)
    except ValueError as error:
        raise RuleError(str(error)) from error


def message_text(msg, is_group):
    """Remove WeChat's group-sender envelope when it matches the source identity."""
    return clean_message_text(msg.content, msg.sender_wxid if is_group else None, is_group)


def forward_placeholder(reason):
    return [{"kind": "forward", "body": "【微信合并转发待核对】", "reason": str(reason)}]


def import_message(ledger, room_id, expected, event, msg, timestamp, sender, is_group):
    legacy_items = None
    if msg.type in ("image", "voice"):
        items = [attachment_item(msg.type)]
    elif msg.type == "app" and isinstance(msg.content, str):
        text = message_text(msg, is_group)
        if not FORWARD_TYPE.search(text):
            return
        try:
            items, legacy_error = read_forward(text)
        except RuleError as error:
            items = forward_placeholder(error)
        else:
            if legacy_error is not None:
                legacy_items = forward_placeholder(legacy_error)
        if not items:
            return
    else:
        return
    ledger.stage_imports(room_id, event, getattr(msg, "sender", None) or sender, items,
                         sender_key=sender, source_time=timestamp, expected_wechat_id=expected, legacy_items=legacy_items)


def callback(ledger, binding, start_time, *, reply_account=None, health=None, activity=None, raise_errors=False):
    room_id, expected = binding["id"], binding["wechat_id"]
    name = binding["name"]

    def respond(msg, chat):
        if (getattr(chat, "_wxid", None) != expected or getattr(chat, "who", None) != name
                or getattr(msg, "attr", None) != "friend"):
            return
        received = getattr(msg, "create_time", None)
        seq = getattr(msg, "sort_seq", None)
        local_id = getattr(msg, "local_id", None)
        if type(received) not in (float, int) or not start_time <= received <= time.time() + 60 or not seq or not local_id:
            return
        if health is not None:
            health.message(received, expected)
        sender = getattr(msg, "sender_wxid", None) or (expected if binding["kind"] == "friend" else None)
        if not sender:
            return
        shard = getattr(msg, "shard", "")
        event = f"wechat:{seq}:{local_id}" + (f":{shard}" if shard else "")
        message_type = getattr(msg, "type", None)
        is_group = binding["kind"] == "group"
        if message_type == "text" and isinstance(getattr(msg, "content", None), str):
            summary = message_text(msg, is_group)
        elif isinstance(message_type, str):
            summary = ATTACHMENT_PREVIEWS.get(message_type)
        else:
            summary = None
        if activity is not None and summary is not None and ledger.chat_binding(room_id, expected):
            display_name = getattr(msg, "sender", None) or sender
            activity.received(binding, str(display_name), event, message_type, summary)
        if message_type in ("image", "voice", "app"):
            import_message(ledger, room_id, expected, event, msg, received, sender, is_group)
            return
        if message_type != "text" or not isinstance(getattr(msg, "content", None), str):
            return
        text = summary
        if text == RATE_COMMAND or is_rate_sheet(text):
            if reply_account and binding["kind"] == "group":
                ledger.queue_wechat_rate(room_id, expected, sender, event, reply_account, text)
            return
        if text in QUERY_COMMANDS:
            if reply_account:
                ledger.queue_wechat_query(room_id, expected, sender, event, reply_account, text)
            return
        if text.startswith(LOOKUP):
            match = LOOKUP_COMMAND.fullmatch(text)
            if reply_account and match:
                ledger.queue_wechat_query(room_id, expected, sender, event, reply_account,
                                          int(match[2]) if match[2] else None, lookup=True,
                                          image=match[1] == LOOKUP_IMAGE)
            return
        if is_group and ledger.route_wechat_alias(room_id, expected, sender, event, reply_account, text):
            return
        if not re.search(r"\d|[各每][一二两三四五六七八九十百千万]", text):
            return
        ledger.ingest(room_id, event, getattr(msg, "sender", None) or sender, text,
                      expected_wechat_id=expected, sender_key=sender, source_time=received, reply_account=reply_account)

    def receive(msg, chat):
        try:
            respond(msg, chat)
        except RuleError as exc:
            logging.warning("会话 %s 的消息未提交：%s", room_id, exc)

    return respond if raise_errors else receive


def poll_conversation(db, ledger, room, account_id, *, reply=False, health=None, activity=None):
    current = ledger.chat_binding(room["id"], room["wechat_id"])
    if not current:
        return
    room = current
    scope = (account_id, room["id"], room["wechat_id"])
    cursor = ledger.wechat_cursor(*scope)
    if cursor is None:
        start = int(time.time())
        recent = db.get_messages(room["wechat_id"], limit=1)
        cursor = ledger.start_wechat_cursor(*scope, recent[0]["sort_seq"] if recent else 0, start)
        if cursor is None:
            return

    rows = complete_page(db, room["wechat_id"], cursor[0], page_size=WECHAT_PAGE_SIZE)
    if not rows:
        return

    receive = callback(ledger, room, cursor[1], reply_account=account_id if reply else None, health=health,
                       activity=activity)
    chat = SimpleNamespace(who=room["name"], _wxid=room["wechat_id"])
    display_names = None
    for row in rows:
        sender = row.get("sender_username")
        if not sender or sender == account_id or row["type"] == "系统消息":
            continue
        message_type = MESSAGE_TYPES.get(row["type"])
        if not message_type:
            continue
        if display_names is None:
            display_names = db.nickname_map()
        msg = SimpleNamespace(
            attr="friend", type=message_type,
            sender=(display_names or {}).get(sender) or sender, sender_wxid=sender,
            content=row["content"], create_time=row["create_time"],
            sort_seq=row["sort_seq"], local_id=row["local_id"], shard=row.get("shard", ""),
        )
        receive(msg, chat)
    ledger.advance_wechat_cursor(*scope, cursor, rows[-1]["sort_seq"])


def receive_loop(db, ledger, bindings, account_id, reply, health, stop, reopen, activity=None):
    failures = set()
    failed_rounds = 0
    while not stop.is_set():
        for room in bindings:
            if stop.is_set():
                return
            key = room["wechat_id"]
            try:
                health.poll(key, lambda: poll_conversation(db, ledger, room, account_id, reply=reply, health=health,
                                                           activity=activity))
                failures.discard(key)
            except Exception:
                if key not in failures:
                    logging.exception("微信会话 %s 收录失败，将从上次进度重试", room["id"])
                    failures.add(key)
        failed_rounds = failed_rounds + 1 if len(failures) == len(bindings) else 0
        if failed_rounds == 3:
            reopen.set()
            return
        stop.wait(1)


def reply_parts(ledger, job):
    """Yield send arguments, keeping any rendered images live while consumed."""
    if job["kind"] in ("text", "rate"):
        yield {"text": job["content"]}, True
        return
    if job["kind"] == "lookup_image":
        order = ledger.lookup_order(job["chat_id"], int(job["content"]), include_items=True) if job["content"] else None
        yield from order_picture_reply(order)
        return
    if job["kind"] == "lookup":
        title, lines = order_reply(ledger, job)
    elif job["content"] in ("帮助", "菜单"):
        title = "本会话查账指令"
        lines = [
            "总数 · 入账金额和笔数",
            "查单 或 查单 #单号 · 本会话订单",
            "查单图片 或 查单图片 #单号 · 原文、识别明细和金额",
            "报表 或 图片报表 · 特码逐号风险",
            "总结 或 图片总结 · 本期结算",
            "查开奖 · 已保存的开奖号码",
            "状态 · 本期收录状态",
        ]
    elif job["period_id"] is None:
        yield {"text": "当前地区尚未创建期号。"}, True
        return
    else:
        data = ledger.overview(job["period_id"], job["chat_id"])
        command = job["content"]
        picture_failed = False
        if command == "图片报表" or (command == "图片总结" and data["draw"]):
            with ExitStack() as stack:
                try:
                    directory = stack.enter_context(TemporaryDirectory(prefix="sixcount-report-"))
                    images = ((bet_report_image(directory, data),) if command == "图片报表"
                              else tuple(report_images(directory, data)))
                except (OSError, ImportError) as error:
                    logging.warning("会话 #%s 的图片生成失败，改发文字版（%s）", job["chat_id"], type(error).__name__)
                    command = "报表" if command == "图片报表" else "总结"
                    picture_failed = True
                else:
                    for path in images:
                        yield {"image": path}, True
                    return
        title, lines = report_lines(data, command)
        if command != "报表":
            if len(lines) > 25:
                lines = [*lines[:25], "更多命中明细请打开统计工作台。"]
            if not picture_failed:
                yield {"text": "\n".join([title, *lines])}, True
                return
        if picture_failed:
            lines = ["图片暂时无法生成，以下为文字版。", *lines]
    parts = _text_report_parts(title, lines)
    for index, part in enumerate(parts):
        yield {"text": part}, index == len(parts) - 1


def dispatch_one(ledger, account_id, sender, *, background=False, activity=None):
    if not ledger.has_wechat_replies(account_id):
        return
    try:
        opened = sender.current()
    except RuleError:
        return
    if opened is None:
        return
    if background:
        job = ledger.claim_wechat_reply(account_id)
    else:
        job = ledger.claim_wechat_reply(account_id, *opened[-2:])
    if job is None:
        return

    def send(*, last_part=True, **payload):
        current = ledger.chat_binding(job["chat_id"], job["wechat_id"])
        if not current or current["name"] != job["chat_name"] or not current["reply"]:
            return None
        allowed = current["rate_editor_id"] if job["kind"] == "rate" else current["operator_id"]
        if job["operator_id"] is not None and allowed != job["operator_id"]:
            return None
        delivery = job if last_part else job | {"last_text_part": False}
        if activity is None:
            return sender.send(opened, delivery, **payload)
        kind = "image" if "image" in payload else "text"
        event_id = activity.begin_send(job, kind, payload.get("text", f"【图片】{job['content']}"),
                                       inbound_source=job.get("source_id"))
        outcome = False
        try:
            outcome = sender.send(opened, delivery, **payload)
            return outcome
        finally:
            state = "deferred" if outcome is None else "sent" if outcome else "unknown"
            activity.finish_send(event_id, state)

    result = False
    try:
        outcome = False
        with closing(reply_parts(ledger, job)) as parts:
            for index, (payload, last_part) in enumerate(parts):
                sent = send(last_part=last_part, **payload)
                outcome = False if index and sent is None else sent
                if not outcome:
                    break
        result = outcome
    finally:
        status = "queued" if result is None else "sent" if result else "unknown"
        problem = "未能确认完整送达，请在原会话核对" if status == "unknown" else None
        ledger.finish_wechat_reply(job, status, problem=problem)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--reply", action="store_true", help="为允许回复的会话发送回执")
    parser.add_argument("--background-replies", action="store_true", help="通过本机 SDK 在后台发送回执，须配合 --reply")
    parser.add_argument("--resolve", metavar="会话名称", help="查找指定会话并显示其微信标识，不发送")
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        parser.error("微信桌面连接器需要 Windows")
    if args.background_replies and not args.reply:
        parser.error("--background-replies 需要 --reply")
    try:
        from wechatauto.db import WeChatDB
        sdk = load_sdk() if args.background_replies else None
    except (ImportError, OSError) as exc:
        parser.error(f"连接器依赖不可用：{exc}")

    if args.resolve:
        try:
            print(resolve_conversation(WeChatDB(), args.resolve))
        except RuleError as exc:
            parser.error(str(exc))
        except (OSError, RuntimeError) as exc:
            parser.error(f"无法查询微信会话：{exc}")
        return

    ledger = Ledger(args.db)
    bindings = ledger.live_chats()
    if not bindings:
        parser.error("请先在后台启用会话并填写微信会话标识")

    health = ListenerHealth(room["wechat_id"] for room in bindings)

    try:
        scope = f"ledger:{str(ledger.path.resolve()).casefold()}"
        with (account_sender_lock(scope, problem="已有连接器正在使用此账本"),
              ListenerPublisher(ledger.path, health, lambda: wechat_process() is not None, args.reply),
              WindowsTray(health)):
            run_connector(WeChatDB, ledger, bindings, args.reply, health, sdk=sdk,
                          activity=WeChatActivity(ledger.path))
    except (RuleError, ImportError, AccountInUse) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass


def run_connector(open_db, ledger, bindings, reply, health, *, sdk=None, activity=None):
    account_id = None
    warning = None
    with ExitStack() as account_lock:
        while True:
            process = wechat_process()
            if process is None:
                time.sleep(2)
                continue
            try:
                db = open_db()
                current = db.get_self_info().get("username")
                if not current or (account_id and current != account_id):
                    raise RuleError("请登录连接器原先绑定的微信账号")
                for room in bindings:
                    if ledger.chat_binding(room["id"], room["wechat_id"]) and not has_conversation(db, room["wechat_id"]):
                        raise RuleError(f"会话 {room['id']} 的微信标识与配置不一致")
            except (RuleError, OSError, RuntimeError) as exc:
                detail = str(exc)
                problem = "微信连接待恢复"
                if isinstance(exc, RuntimeError) and detail.startswith("未检测到 Weixin.exe"):
                    problem = "电脑微信已运行，连接组件无法识别微信进程。"
                health.reconnect(problem)
                if detail != warning:
                    logging.warning("暂不能监听微信：%s", exc)
                    warning = detail
                time.sleep(5)
                continue
            if account_id is None:
                account_lock.enter_context(account_sender_lock(current))
                account_id = current
            warning = None
            sender = None
            if reply:
                if sdk is None:
                    sender = ForegroundChat(db, account_id, resolve_conversation)
                else:
                    sender = BackgroundChat(sdk, db, account_id, process, ledger.path.resolve().parent / "wechat-sender")
                    health.outbound(sender.status)
                ledger.recover_wechat_replies(account_id)
            health.ready()
            print(f"六叔统计机器人已绑定 {len(bindings)} 个会话。请在 Windows 托盘查看状态。Ctrl+C 停止。", flush=True)
            stop, reopen = Event(), Event()
            receiver = Thread(target=receive_loop, args=(db, ledger, bindings, account_id, reply, health, stop, reopen, activity),
                              name="sixcount-wechat-receiver")
            receiver.start()
            try:
                while not reopen.is_set() and wechat_process() == process:
                    if sender is not None:
                        try:
                            if sdk is not None:
                                sender.reconcile_text(ledger)
                            health.replies(*ledger.wechat_reply_counts(account_id))
                            dispatch_one(ledger, account_id, sender, background=sdk is not None, activity=activity)
                        except Exception:
                            logging.exception("微信待发消息无法确认")
                        if sdk is not None:
                            health.outbound(sender.status)
                    reopen.wait(1)
            finally:
                stop.set()
                try:
                    if sdk is not None:
                        sender.close()
                        health.outbound(sender.status)
                finally:
                    receiver.join()
                    health.reconnect("微信连接待恢复" if reopen.is_set() else None)
            if reopen.is_set():
                time.sleep(5)


if __name__ == "__main__":
    main()
