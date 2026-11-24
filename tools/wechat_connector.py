"""Connect selected local WeChat conversations to the SixCount ledger on Windows."""

import argparse
import logging
import os
import re
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError, dec, fmt
from sixcount_ledger import DEFAULT_DB, REGIONS, Ledger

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


def report_images(directory, title, lines):
    from PIL import Image, ImageDraw, ImageFont

    font_path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "msyh.ttc"
    head = ImageFont.truetype(str(font_path), 32)
    body = ImageFont.truetype(str(font_path), 22)
    paths = []
    pages = (len(lines) + 23) // 24
    for idx in range(pages):
        rows = lines[idx * 24:(idx + 1) * 24]
        height = 128 + 36 * len(rows)
        image = Image.new("RGB", (920, height), "#fffefa")
        pen = ImageDraw.Draw(image)
        pen.rectangle((0, 0, 920, 83), fill="#203a2b")
        pen.text((25, 22), title, font=head, fill="white")
        for i, line in enumerate(rows):
            pen.text((25, 99 + 36 * i), line, font=body, fill="#242a24")
        pen.text((25, height - 25), f"{idx + 1}/{pages} 页", font=body, fill="#294a37")
        path = Path(directory) / f"sixcount-{idx + 1}.png"
        image.save(path)
        paths.append(path)
    return paths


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


def callback(ledger, binding, start_time, send_image=None, *, verify_target=None, send_lock=None):
    room_id, expected = binding["id"], binding["wechat_id"]
    name = binding["name"]
    send_lock = send_lock or Lock()

    def allowed():
        current = ledger.chat_binding(room_id, expected)
        return bool(current and current["reply"] and current["name"] == name
                    and (verify_target is None or verify_target(name) == expected))

    def respond(msg, chat):
        if (getattr(chat, "_wxid", None) != expected or getattr(chat, "who", None) != name
                or getattr(msg, "attr", None) != "friend" or getattr(msg, "type", None) != "text"):
            return
        sender = getattr(msg, "sender_wxid", None) or (expected if binding["kind"] == "friend" else None)
        text = message_text(msg, is_group=binding["kind"] == "group")
        received = getattr(msg, "create_time", None)
        seq = getattr(msg, "sort_seq", None)
        local_id = getattr(msg, "local_id", None)
        if not sender or type(received) not in (float, int) or not start_time <= received <= time.time() + 60 or not seq or not local_id:
            return
        event = f"wechat:{seq}:{local_id}"
        if text in COMMANDS:
            handle_query(chat, sender, event, text)
            return
        if not re.search(r"\d|[各每][一二两三四五六七八九十百千万]", text):
            return
        result = ledger.ingest(room_id, event, getattr(msg, "sender", None) or sender, text,
                               expected_wechat_id=expected, sender_key=sender, source_time=received)
        if send_image is None or result.get("duplicate") or result["status"] != "posted":
            return
        with send_lock:
            if not allowed():
                return
            ledger.record_receipt(result["id"], "回执结果待核对")
            if chat.SendMsg(f"已入账 #{result['id']} · {result['amount']}"):
                ledger.record_receipt(result["id"], "客户端已提交回执")

    def handle_query(chat, sender, event, command):
        if send_image is None or not ledger.claim_query(room_id, expected, sender, event):
            return
        current = ledger.chat_binding(room_id, expected)
        if current is None:
            return
        period = ledger.current_period(current["region"])
        with send_lock:
            if not allowed():
                return
            if period is None:
                chat.SendMsg("当前地区尚未创建期号。")
                return
            data = ledger.overview(period, room_id)
            title, lines = report_lines(data, command)
            if command != "图片总结" or not data["draw"]:
                output = [title, *lines[:25]]
                if len(lines) > 25:
                    output.append("更多命中明细请打开统计工作台。")
                chat.SendMsg("\n".join(output))
                return
            with TemporaryDirectory(prefix="sixcount-report-") as directory:
                for path in report_images(directory, title, lines):
                    if not allowed() or not send_image(str(path), name):
                        break

    def receive(msg, chat):
        try:
            respond(msg, chat)
        except RuleError as exc:
            logging.warning("会话 %s 的消息未提交：%s", room_id, exc)
        except Exception:
            logging.exception("会话 %s 的连接器处理失败", room_id)

    return receive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--reply", action="store_true", help="允许已启用回执的会话收到回复")
    parser.add_argument("--resolve", metavar="会话名称", help="查找指定会话并显示其微信标识，不发送")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("微信桌面连接器需要 Windows")
    try:
        from wechatauto import WeChat
        from wechatauto.db import WeChatDB
        if args.reply:
            from PIL import ImageFont
            ImageFont.truetype(str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "msyh.ttc"), 22)
    except (ImportError, OSError) as exc:
        parser.error(f"连接器依赖或中文字体不可用：{exc}")

    ledger = Ledger(args.db)
    bindings = ledger.live_chats()
    if not args.resolve and not bindings:
        parser.error("请先在后台启用会话并填写微信会话标识")
    db = WeChatDB()
    if args.resolve:
        try:
            print(resolve_conversation(db, args.resolve))
        except RuleError as exc:
            parser.error(str(exc))
        return

    wx = WeChat(db=db)
    send_lock = Lock()

    def verify_target(name):
        return resolve_conversation(db, name)

    def send_image(path, name):
        return wx._gui.send_image(path, name, verify=True)

    for room in bindings:
        expected = room["wechat_id"]
        try:
            if verify_target(room["name"]) != expected:
                raise RuleError("会话标识与配置不一致")
        except RuleError as exc:
            parser.error(f"会话 {room['id']} {exc}")
        listener = callback(ledger, room, int(time.time()), send_image if args.reply else None,
                            verify_target=verify_target, send_lock=send_lock)
        subscribed = wx.AddListenChat(nickname=room["name"], callback=listener)
        if not subscribed or getattr(subscribed, "_wxid", None) != expected:
            parser.error(f"会话 {room['id']} 未找到或微信标识不匹配，请重新核对")
    print(f"SixCount 已绑定 {len(bindings)} 个会话。Ctrl+C 停止。", flush=True)
    wx.KeepRunning()


if __name__ == "__main__":
    main()
