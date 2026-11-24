"""Connect selected local WeChat conversations to the SixCount ledger on Windows."""

import argparse
import hashlib
import logging
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError, dec, fmt
from sixcount_ledger import DEFAULT_DB, REGIONS, Ledger
from sixcount_report import report_font, report_images
from tools.wechat_desktop import ForegroundChat
from tools.wechat_tray import ListenerHealth, WindowsTray

COMMANDS = {"报表", "总结", "图片总结"}


def report_lines(data, command):
    period, totals, risk = data["period"], data["settlement"], data["risk"]
    title = f"{REGIONS[period['region']]} {period['issue']} · {command}"
    lines = [f"共 {len(data['orders'])} 笔 · 统计金额 {data['total']}"]
    if command == "报表":
        lines.append(f"特码池 {risk['total']}")
        return title, lines
    if not totals:
        lines.append("该期尚未录入开奖。")
        return title, lines
    draw = data["draw"]
    numbers = " ".join(f"{n:02d}" for n in draw["numbers"][:6])
    total = totals["total"]
    lines.extend((f"{draw['draw_date']}   {numbers} + {draw['numbers'][6]:02d}",
                  f"赔付 {total['payout']} · 返水 {total['rebate']} · 净额 {total['net']}"))
    hits = {}
    for row in totals["lines"]:
        if row["hit"]:
            hits[row["order_id"]] = hits.get(row["order_id"], dec(0)) + dec(row["payout"])
    lines.extend(f"#{order['message_id']}    金额 {order['amount']}    中奖赔付 {fmt(hits[order['id']])}"
                 for order in data["orders"] if order["id"] in hits)
    return title, lines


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
            health.message(received)
        if getattr(msg, "type", None) != "text":
            return
        sender = getattr(msg, "sender_wxid", None) or (expected if binding["kind"] == "friend" else None)
        if not sender:
            return
        text = message_text(msg, is_group=binding["kind"] == "group")
        event = f"wechat:{seq}:{local_id}"
        if text in COMMANDS:
            if reply_account:
                ledger.queue_wechat_query(room_id, expected, sender, event, reply_account, text)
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
        except Exception:
            logging.exception("会话 %s 的连接器处理失败", room_id)

    return receive


def dispatch_one(ledger, account_id, desktop):
    if not ledger.has_wechat_replies(account_id):
        return
    try:
        opened = desktop.current()
    except RuleError:
        return
    if opened is None:
        return
    job = ledger.claim_wechat_reply(account_id, *opened[-2:])
    if job is None:
        return

    def send(**payload):
        current = ledger.chat_binding(job["chat_id"], job["wechat_id"])
        if not current or current["name"] != job["chat_name"] or not current["reply"]:
            return None
        if job["operator_id"] is not None and current["operator_id"] != job["operator_id"]:
            return None
        return desktop.send(opened, job, **payload)

    result = False
    try:
        if job["kind"] == "text":
            result = send(text=job["content"])
        elif job["period_id"] is None:
            result = send(text="当前地区尚未创建期号。")
        else:
            data = ledger.overview(job["period_id"], job["chat_id"])
            if job["content"] == "图片总结" and data["draw"]:
                with TemporaryDirectory(prefix="sixcount-report-") as directory:
                    for i, path in enumerate(report_images(directory, data)):
                        sent = send(image=path)
                        result = False if i and sent is None else sent
                        if not result:
                            break
            else:
                title, lines = report_lines(data, job["content"])
                output = [title, *lines[:25]]
                if len(lines) > 25:
                    output.append("更多命中明细请打开统计工作台。")
                result = send(text="\n".join(output))
    finally:
        ledger.finish_wechat_reply(job, "queued" if result is None else "sent" if result else "unknown")


@contextmanager
def account_sender_lock(account_id):
    import msvcrt

    key = hashlib.sha256(account_id.encode()).hexdigest()
    path = Path(gettempdir()) / f"sixcount-wechat-{key}.lock"
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuleError("已有 SixCount 连接器正在服务此微信账号") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--reply", action="store_true", help="保存待回执，打开对应微信会话时发送")
    parser.add_argument("--resolve", metavar="会话名称", help="查找指定会话并显示其微信标识，不发送")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("微信桌面连接器需要 Windows")
    try:
        from wechatauto import WeChat
        from wechatauto.db import WeChatDB
        if args.reply:
            report_font(22)
            report_font(22, True)
    except (ImportError, OSError) as exc:
        parser.error(f"连接器依赖或中文字体不可用：{exc}")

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

    class ObservedDB(WeChatDB):
        def get_new_messages(self, user, since_seq=0, limit=200):
            read = super().get_new_messages
            return health.poll(user, lambda: read(user, since_seq=since_seq, limit=limit))

    db = ObservedDB()
    # The library's listener uses WeChatDB only. Supplying a GUI placeholder
    # keeps the receiver independent of whether the main window exists.
    wx = WeChat(db=db, gui=object())

    def listen(account_id=None):
        started = int(time.time())
        for room in bindings:
            expected = room["wechat_id"]
            if resolve_conversation(db, room["name"]) != expected:
                raise RuleError(f"会话 {room['id']} 的微信标识与配置不一致")
            receiver = callback(ledger, room, started, reply_account=account_id, health=health)
            subscribed = wx.AddListenChat(nickname=room["name"], callback=receiver)
            if not subscribed or getattr(subscribed, "_wxid", None) != expected:
                raise RuleError(f"会话 {room['id']} 未找到或绑定不匹配")
        health.ready()
        print(f"SixCount 已绑定 {len(bindings)} 个会话。可在 Windows 右下角查看连接器状态。Ctrl+C 停止。", flush=True)

    try:
        account_id = db.get_self_info().get("username")
        if not account_id:
            raise RuleError("无法确认当前微信账号")
        with account_sender_lock(account_id), WindowsTray(health):
            try:
                if args.reply:
                    desktop = ForegroundChat(db, account_id, resolve_conversation)
                    ledger.recover_wechat_replies(account_id)
                    listen(account_id)
                    while True:
                        try:
                            dispatch_one(ledger, account_id, desktop)
                        except Exception:
                            logging.exception("微信待发消息无法确认")
                        time.sleep(1)
                else:
                    listen()
                    wx.KeepRunning()
            finally:
                wx.StopListening(True)
    except (RuleError, ImportError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
