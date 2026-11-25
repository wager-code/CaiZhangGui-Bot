"""Connect selected local WeChat conversations to the SixCount ledger on Windows."""

import argparse
import hashlib
import logging
import re
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from threading import Event, Thread
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_import import FORWARD_TYPE, IMPORT_LABELS, attachment_item, forward_items
from sixcount_ledger import DEFAULT_DB, REGIONS, Ledger
from sixcount_rates import RATE_COMMAND, WECHAT_TEXT_LIMIT, is_rate_sheet
from sixcount_report import bet_report_image, report_detail, report_images, report_money, text_bet_report
from tools.listener_status import ListenerPublisher
from tools.wechat_background import BackgroundChat, load_sdk
from tools.wechat_desktop import ForegroundChat
from tools.wechat_tray import ListenerHealth, WindowsTray, wechat_process

COMMANDS = {"报表", "图片报表", "总结", "图片总结", "帮助", "菜单", "状态", "汇总", "总数", "查开奖"}
LOOKUP_COMMAND = re.compile(r"查单(?:[ \t]*[#＃]?([0-9]{1,18}))?")
WECHAT_PAGE_SIZE = 200
MESSAGE_TYPES = {"文本": "text", "图片": "image", "语音": "voice", "文件/链接/卡片": "app"}


def report_lines(data, command):
    if command == "报表":
        return text_bet_report(data)
    period, orders = data["period"], data["orders"]
    title = f"{REGIONS[period['region']]} {period['issue']} · {command}"
    if command in ("汇总", "总数"):
        lines = [f"本会话入账 {data['total']} · 共 {len(orders)} 笔"]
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
    lines = [f"统计金额 {data['total']} · 共 {len(orders)} 笔"]
    if not data["settlement"]:
        lines.append("该期尚未录入开奖。")
        return title, lines
    draw = data["draw"]
    numbers = " ".join(f"{n:02d}" for n in draw["numbers"][:6])
    detail = report_detail(data)
    total = detail["totals"]
    lines.extend((f"净额 {report_money(total['net'])} · 赔付 {report_money(total['payout'])} · 返水 {report_money(total['rebate'])}",
                  "", f"开奖 {draw['draw_date']}", f"{numbers} · 特码 {draw['numbers'][6]:02d}"))
    if detail["payouts"]:
        lines.extend(("", "中奖赔付"))
        lines.extend(f"{name} {amount}" for name, amount in detail["payouts"])
    hits = [(number, text) for number, _, text in detail["rows"] if text]
    if hits:
        lines.extend(("", "中奖明细"))
        lines.extend(f"第 {number} 笔 · {text}" for number, text in hits)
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


def order_reply(ledger, job):
    order = ledger.lookup_order(job["chat_id"], int(job["content"])) if job["content"] else None
    if order is None or order["status"] == "ignored":
        return "查单", ["本会话找不到对应记录。发「查单」看最近一条，或发「查单 #单号」。"]
    state = {"posted": "已入账", "review": "待核对", "void": "已撤单"}[order["status"]]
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
    return f"查单 #{order['id']} · {state}", lines


def resolve_conversation(db, name):
    """Return the unique identifier behind an exact displayed name or remark."""
    matches = {row["username"] for row in db.search_contact(name)
               if row.get("username") and name in (row.get("nick_name"), row.get("remark"))}
    if len(matches) != 1:
        raise RuleError("找不到唯一的同名会话，请使用唯一的群名或好友备注")
    return matches.pop()


def message_text(msg, is_group):
    """Remove WeChat's group-sender envelope when it matches the source identity."""
    text = msg.content.strip()
    if is_group and msg.sender_wxid:
        header, separator, body = text.partition("\n")
        if separator and header.rstrip() == f"{msg.sender_wxid}:":
            return body.strip()
    return text


def import_message(ledger, room_id, expected, event, msg, timestamp, sender, is_group):
    if msg.type in ("image", "voice"):
        items = [attachment_item(msg.type)]
    elif msg.type == "app" and isinstance(msg.content, str):
        text = message_text(msg, is_group)
        if not FORWARD_TYPE.search(text):
            return
        try:
            items = forward_items(text)
        except RuleError as error:
            items = [{"kind": "forward", "body": "【微信合并转发待核对】", "reason": str(error)}]
        if not items:
            return
    else:
        return
    ledger.stage_imports(room_id, event, getattr(msg, "sender", None) or sender, items,
                         sender_key=sender, source_time=timestamp, expected_wechat_id=expected)


def callback(ledger, binding, start_time, *, reply_account=None, health=None):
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
        if message_type in ("image", "voice", "app"):
            import_message(ledger, room_id, expected, event, msg, received, sender, is_group)
            return
        if message_type != "text" or not isinstance(getattr(msg, "content", None), str):
            return
        text = message_text(msg, is_group)
        if text == RATE_COMMAND or is_rate_sheet(text):
            if reply_account and binding["kind"] == "group":
                ledger.queue_wechat_rate(room_id, expected, sender, event, reply_account, text)
            return
        if text in COMMANDS:
            if reply_account:
                ledger.queue_wechat_query(room_id, expected, sender, event, reply_account, text)
            return
        if text.startswith("查单"):
            match = LOOKUP_COMMAND.fullmatch(text)
            if reply_account and match:
                ledger.queue_wechat_query(room_id, expected, sender, event, reply_account,
                                          int(match[1]) if match[1] else None, lookup=True)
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

    return receive


def poll_conversation(db, ledger, room, account_id, *, reply=False, health=None):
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

    # The SDK reads strictly after a sequence number. Keep any possibly
    # incomplete final sequence for the next page, including across shards.
    limit = WECHAT_PAGE_SIZE + 1
    while True:
        rows = db.get_new_messages(room["wechat_id"], since_seq=cursor[0], limit=limit)
        if len(rows) < limit:
            break
        complete = [row for row in rows if row["sort_seq"] < rows[-1]["sort_seq"]]
        if complete:
            rows = complete
            break
        if limit >= 1601:
            raise RuntimeError("同序号的微信消息过多，读取进度已保留")
        limit = min(1601, (limit - 1) * 2 + 1)
    if not rows:
        return

    receive = callback(ledger, room, cursor[1], reply_account=account_id if reply else None, health=health)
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


def receive_loop(db, ledger, bindings, account_id, reply, health, stop, reopen):
    failures = set()
    failed_rounds = 0
    while not stop.is_set():
        for room in bindings:
            if stop.is_set():
                return
            key = room["wechat_id"]
            try:
                health.poll(key, lambda: poll_conversation(db, ledger, room, account_id, reply=reply, health=health))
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


def dispatch_one(ledger, account_id, sender, *, background=False):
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
        return sender.send(opened, job if last_part else job | {"last_text_part": False}, **payload)

    def send_text(title, lines):
        parts = _text_report_parts(title, lines)
        for i, part in enumerate(parts):
            result = send(text=part, last_part=i == len(parts) - 1)
            if not result:
                return False if i else result
        return True

    result = False
    try:
        if job["kind"] in ("text", "rate"):
            result = send(text=job["content"])
        elif job["kind"] == "lookup":
            result = send_text(*order_reply(ledger, job))
        elif job["content"] in ("帮助", "菜单"):
            result = send_text("本会话查账指令", [
                "汇总 · 入账金额和笔数",
                "查单 或 查单 #单号 · 本会话订单",
                "报表 或 图片报表 · 特码逐号风险",
                "总结 或 图片总结 · 本期结算",
                "查开奖 · 已保存的开奖号码",
                "状态 · 本期收录状态",
            ])
        elif job["period_id"] is None:
            result = send(text="当前地区尚未创建期号。")
        else:
            data = ledger.overview(job["period_id"], job["chat_id"])
            command = job["content"]
            if command == "图片报表" or (command == "图片总结" and data["draw"]):
                with TemporaryDirectory(prefix="sixcount-report-") as directory:
                    images = (bet_report_image(directory, data),) if command == "图片报表" else report_images(directory, data)
                    for i, path in enumerate(images):
                        sent = send(image=path)
                        result = False if i and sent is None else sent
                        if not result:
                            break
            elif command == "报表":
                result = send_text(*report_lines(data, command))
            else:
                title, lines = report_lines(data, command)
                output = [title, *lines[:25]]
                if len(lines) > 25:
                    output.append("更多命中明细请打开统计工作台。")
                result = send(text="\n".join(output))
    finally:
        status = "queued" if result is None else "sent" if result else "unknown"
        problem = "未能确认完整送达，请在原会话核对" if status == "unknown" else None
        ledger.finish_wechat_reply(job, status, problem=problem)


@contextmanager
def account_sender_lock(account_id, *, problem="已有 SixCount 连接器正在服务此微信账号"):
    import msvcrt

    key = hashlib.sha256(account_id.encode()).hexdigest()
    path = Path(gettempdir()) / f"sixcount-wechat-{key}.lock"
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuleError(problem) from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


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

    ledger = Ledger(args.db)
    bindings = ledger.live_chats()
    if not args.resolve and not bindings:
        parser.error("请先在后台启用会话并填写微信会话标识")
    if args.resolve:
        try:
            print(resolve_conversation(WeChatDB(), args.resolve))
        except RuleError as exc:
            parser.error(str(exc))
        return

    health = ListenerHealth(room["wechat_id"] for room in bindings)

    try:
        scope = f"ledger:{str(ledger.path.resolve()).casefold()}"
        with (account_sender_lock(scope, problem="已有连接器正在使用此账本"),
              ListenerPublisher(ledger.path, health, lambda: wechat_process() is not None, args.reply),
              WindowsTray(health)):
            run_connector(WeChatDB, ledger, bindings, args.reply, health, sdk=sdk)
    except (RuleError, ImportError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass


def run_connector(open_db, ledger, bindings, reply, health, *, sdk=None):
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
                    if ledger.chat_binding(room["id"], room["wechat_id"]) and resolve_conversation(db, room["name"]) != room["wechat_id"]:
                        raise RuleError(f"会话 {room['id']} 的微信标识与配置不一致")
            except (RuleError, OSError, RuntimeError) as exc:
                health.reconnect("微信连接待恢复")
                if str(exc) != warning:
                    logging.warning("暂不能监听微信：%s", exc)
                    warning = str(exc)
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
            print(f"SixCount 已绑定 {len(bindings)} 个会话。请在 Windows 托盘查看状态。Ctrl+C 停止。", flush=True)
            stop, reopen = Event(), Event()
            receiver = Thread(target=receive_loop, args=(db, ledger, bindings, account_id, reply, health, stop, reopen),
                              name="sixcount-wechat-receiver")
            receiver.start()
            try:
                while not reopen.is_set() and wechat_process() == process:
                    if sender is not None:
                        try:
                            if sdk is not None:
                                sender.reconcile_text(ledger)
                            health.replies(*ledger.wechat_reply_counts(account_id))
                            dispatch_one(ledger, account_id, sender, background=sdk is not None)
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
