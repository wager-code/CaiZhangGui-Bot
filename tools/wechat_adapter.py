"""Run the authorized local WeChat source and reply driver for the thin connector."""

import argparse
import logging
import os
import sqlite3
import ssl
import sys
import time
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.sixcount_activity import WeChatActivity
from tools.wechat_background import BackgroundChat, WATCHDOG_ARGS, load_sdk
from tools.wechat_profile import Room, load_config
from tools.wechat_source import MESSAGE_TYPES, account_sender_lock, clean_message_text, complete_page, has_conversation
from tools.wechat_tray import wechat_process
from tools.windows_worker import record_dispatch, record_inbound
from tools.worker_client import WorkerClient, WorkerRequestError, authorization_denied
from tools.worker_runtime import WorkerStore


def verify_account(db, account):
    if db.get_self_info().get("username") != account:
        raise ValueError("当前微信账号与连接器配置不符")


def verify_room(db, room):
    if not has_conversation(db, room.wechat_id):
        raise ValueError(f"当前微信账号找不到会话 #{room.chat_id} 的配置 ID")


def verify_source(db, account, rooms):
    verify_account(db, account)
    for room in rooms:
        verify_room(db, room)


def checked_rooms(db, rooms):
    verified, review = [], {}
    for room in rooms:
        try:
            verify_room(db, room)
        except ValueError:
            review[room.chat_id] = room.wechat_id
        else:
            verified.append(room)
    return verified, review


def open_account_source(reader, locate_directory, account):
    directory = locate_directory()
    if not directory:
        raise ValueError("未找到微信数据目录")
    root = Path(directory)
    prefix = account + "_"
    folders = [entry.name for entry in root.iterdir()
               if (entry.name == account or (entry.name.startswith(prefix) and len(entry.name) == len(prefix) + 4))
               and (entry / "db_storage").is_dir()]
    if len(folders) != 1:
        raise ValueError("未能唯一定位所配置账号的本机数据目录")
    db = reader(db_dir=str(root), account=folders[0])
    if db.get_self_info().get("username") != account:
        raise ValueError("微信读取组件返回了其他账号")
    return db


def account_process_lookup(sdk, account, data_root):
    client = sdk.Client(data_root=data_root)

    def locate():
        try:
            matches = [target for target in client.discover()
                       if target.account and target.account.wxid == account and target.bridge_supported]
        except (sdk.FrameworkError, OSError):
            return None
        return (matches[0].process_created, matches[0].pid) if len(matches) == 1 else None

    return locate


def poll_room(db, store, journal, room, account, *, clock=time.time):
    """Checkpoint complete pages only after events are saved in the existing queue."""
    chat_id, wechat_id = room.chat_id, room.wechat_id
    cursor = store.cursor(chat_id, wechat_id)
    if cursor is None:
        started = int(clock())
        recent = db.get_messages(wechat_id, limit=1)
        store.start_cursor(chat_id, wechat_id, recent[0]["sort_seq"] if recent else 0, started)
        return
    rows = complete_page(db, wechat_id, cursor[0])
    names = None
    for row in rows:
        sender = row.get("sender_username")
        kind = MESSAGE_TYPES.get(row.get("type"))
        timestamp = row.get("create_time")
        if not sender or sender == account or kind is None or type(timestamp) is not int or timestamp < cursor[1]:
            continue
        if names is None:
            names = db.nickname_map() or {}
        content = row.get("content")
        summary = None
        if kind in ("image", "voice"):
            content = ""
        elif not isinstance(content, str):
            continue
        elif kind == "text":
            summary = clean_message_text(content, sender, wechat_id.endswith("@chatroom"))
            if not summary:
                continue
        event = {"chat_id": chat_id, "wechat_id": wechat_id, "sender_key": sender,
                 "sender": (names.get(sender) or sender)[:120], "kind": kind, "content": content,
                 "create_time": timestamp, "sort_seq": row["sort_seq"], "local_id": row["local_id"],
                 "shard": row.get("shard") or ""}
        record_inbound(store, journal, event, room.name, text_preview=summary, retain_oversize=True)
    if rows:
        store.advance_cursor(chat_id, wechat_id, cursor, rows[-1]["sort_seq"])


def send_part(db, store, journal, sender, connection, account, room, part):
    try:
        verify_room(db, room)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        logging.warning("发送前无法确认微信会话 #%s 的绑定（%s）", room.chat_id, type(error).__name__)
        return None
    job = {"chat_id": room.chat_id, "wechat_id": room.wechat_id, "chat_name": room.name,
           "account_id": account, "last_text_part": False}

    def dispatch():
        if "text" in part:
            return sender.send(connection, job, text=part["text"])
        try:
            directory = TemporaryDirectory(prefix="sixcount-reply-", dir=store.path.parent)
        except OSError:
            return None
        with directory as path:
            image = Path(path) / "reply.png"
            try:
                image.write_bytes(part["png"])
            except OSError:
                return None
            return sender.send(connection, job, image=image)

    return record_dispatch(store, journal, job, part, dispatch)


def reply_scope(store, review):
    return {chat_id: address for chat_id, address in store.reply_scope().items() if chat_id not in review}


class TransferLink:
    def __init__(self, store):
        self.store = store
        self.state = "checking"
        self.check_at = time.monotonic()
        store.note_network(self.state)

    def set_state(self, state):
        if state != self.state:
            self.store.note_network(state)
            self.state = state

    def failed(self, error):
        self.check_at = time.monotonic() + 4
        self.set_state("authorization_denied" if authorization_denied(error) else "offline")
        logging.warning("服务器同步暂不可用（%s）", error.status if isinstance(error, WorkerRequestError) else type(error).__name__)

    def verify(self, client, allowed):
        if self.state == "authorization_denied":
            return False
        if time.monotonic() < self.check_at:
            return self.state == "online"
        client.ping(bindings=allowed)
        self.check_at = time.monotonic() + 15
        self.set_state("online")
        return True


def transfer_pending(session, store, allowed, stopping=None, *, review=(), link=None):
    if stopping is not None and stopping():
        return False
    if link is None:
        link = TransferLink(store)
    try:
        if not link.verify(session.client, allowed) or (stopping is not None and stopping()):
            return False
        session.flush_pending(inbound_bindings=allowed, reply_bindings=reply_scope(store, review),
                              limit=15, stopping=stopping, hold_unauthorized=True)
    except (OSError, RuntimeError, HTTPException) as error:
        if isinstance(error, WorkerRequestError) and error.status == 412 and not review:
            store.note_adapter("server_account_mismatch")
        link.failed(error)
        return False
    return True


def run_adapter(store, client, account, rooms, open_db, *, sdk=None, process_lookup=wechat_process, wait=time.sleep,
                stopping=lambda: False):
    allowed = {room.chat_id: room.wechat_id for room in rooms}
    with account_sender_lock(account), store.session(client, account=account) as session:
        profile_bound = store.bind_adapter_profile(account, client.host, client.port)
        store.configure_groups(allowed, names={room.chat_id: room.name for room in rooms})
        journal = WeChatActivity(store.path)
        link = TransferLink(store)
        try:
            while not stopping():
                process = process_lookup()
                if process is None:
                    store.note_adapter("wechat_closed")
                    if profile_bound:
                        transfer_pending(session, store, allowed, stopping, link=link)
                    wait(3)
                    continue
                try:
                    db = open_db()
                    verify_account(db, account)
                    verified, review = checked_rooms(db, rooms)
                except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
                    store.note_adapter("source_unavailable")
                    if profile_bound:
                        transfer_pending(session, store, allowed, stopping, link=link)
                    logging.warning("微信来源暂不可验证（%s）", type(error).__name__)
                    wait(5)
                    continue
                if not verified:
                    store.note_adapter("binding_mismatch", review=review.items())
                    if profile_bound:
                        transfer_pending(session, store, allowed, stopping, review=review, link=link)
                    wait(5)
                    continue
                if not profile_bound:
                    profile_bound = store.bind_adapter_profile(account, client.host, client.port, verified=True)
                sender = (BackgroundChat(sdk, db, account, process, store.path.parent / "wechat-sender",
                                         process_lookup=process_lookup) if sdk is not None else None)
                try:
                    run_connection(store, session, journal, db, account, rooms, allowed, sender,
                                   lambda: process_lookup() == process, wait, stopping=stopping, link=link)
                finally:
                    if sender is not None:
                        sender.close()
        finally:
            store.note_adapter("stopped")


def run_connection(store, session, journal, db, account, rooms, allowed, sender, still_current, wait, *,
                   stopping=lambda: False, link=None):
    if link is None:
        link = TransferLink(store)
    failed_rounds = 0
    while not stopping() and still_current():
        try:
            verified, review = checked_rooms(db, rooms)
        except (OSError, RuntimeError, sqlite3.Error) as error:
            store.note_adapter("source_unavailable")
            transfer_pending(session, store, allowed, stopping, link=link)
            logging.warning("微信会话暂不可验证（%s）", type(error).__name__)
            wait(5)
            return
        state = store.adapter_status()
        listening = {item["chat_id"] for item in state["bindings"]
                     if item["listening"] and item["chat_id"] not in review}
        if state["paused"] or link.state == "authorization_denied":
            listening.clear()
        failures = 0
        for room in verified:
            if stopping():
                return
            if room.chat_id not in listening:
                continue
            try:
                poll_room(db, store, journal, room, account)
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                failures += 1
                logging.warning("微信会话 #%s 暂未完成读取（%s）", room.chat_id, type(error).__name__)
        failed_rounds = failed_rounds + 1 if listening and failures == len(listening) else 0
        status = "binding_mismatch" if review else "read_failed" if failures else "verified"
        store.note_adapter(status, review=review.items())
        if (transfer_pending(session, store, allowed, stopping, review=review, link=link)
                and sender is not None and still_current()):
            for room in verified:
                if stopping():
                    break
                scope = reply_scope(store, review)
                if scope.get(room.chat_id) != room.wechat_id:
                    continue
                try:
                    opened = sender.current()
                    if opened is None:
                        break
                    session.send_next(room.chat_id, room.wechat_id,
                                      lambda _chat, _wxid, part: None if stopping() else
                                      send_part(db, store, journal, sender, opened, account, room, part),
                                      bindings=scope)
                except (OSError, RuntimeError, HTTPException) as error:
                    if isinstance(error, WorkerRequestError) and error.status == 403:
                        # The server can disable replies while leaving group intake authorized.
                        try:
                            link.check_at = time.monotonic()
                            link.verify(session.client, allowed)
                        except (OSError, RuntimeError, HTTPException) as verification_error:
                            link.failed(verification_error)
                            break
                        continue
                    if isinstance(error, WorkerRequestError) and error.status == 412 and not review:
                        store.note_adapter("server_account_mismatch")
                    link.failed(error)
                    break
        wait(2)
        if failed_rounds == 3:
            return


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if getattr(sys, "frozen", False) and argv[:len(WATCHDOG_ARGS)] == WATCHDOG_ARGS:
        from wechatbot_api._watchdog import main as watchdog

        sys.argv[1:] = argv[len(WATCHDOG_ARGS):]
        watchdog()
        return

    parser = argparse.ArgumentParser(description="使用本机已安装的微信组件连接 SixCount HTTPS 服务")
    parser.add_argument("--config", type=Path, required=True, help="授权微信账号、服务器地址及精确会话绑定 JSON")
    parser.add_argument("--state", type=Path, help="与桌面窗口共用的本机队列")
    parser.add_argument("--ca", type=Path, help="额外信任的服务器 HTTPS 证书")
    parser.add_argument("--check", action="store_true", help="只校验微信账号和会话绑定")
    parser.add_argument("--listen-only", action="store_true", help="只读取并上传消息")
    parser.add_argument("--desktop", action="store_true", help="由桌面窗口管理，输入关闭时停止")
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        parser.error("微信适配器需要 Windows")
    if not args.check and args.state is None:
        parser.error("运行适配器时请指定 --state")
    try:
        account, server, rooms = load_config(args.config)
        from wechatauto.db import WeChatDB, auto_detect_db_dir

        def open_configured_account():
            return open_account_source(WeChatDB, auto_detect_db_dir, account)

        if args.check:
            if wechat_process() is None:
                raise ValueError("未检测到当前用户的电脑微信")
            verify_source(open_configured_account(), account, rooms)
            print(f"微信账号及 {len(rooms)} 个会话的绑定通过。", flush=True)
            return
        sdk = None if args.listen_only else load_sdk()
        tls = ssl.create_default_context(cafile=str(args.ca) if args.ca else None)
        client = WorkerClient(server, os.getenv("SIXCOUNT_WORKER_TOKEN"), context=tls, account=account)
        shutdown = Event()
        if args.desktop:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")

            def watch_desktop():
                try:
                    os.read(sys.stdin.fileno(), 1)
                except OSError:
                    pass
                finally:
                    shutdown.set()

            Thread(target=watch_desktop, name="sixcount-desktop-lifetime", daemon=True).start()
        lookup = (account_process_lookup(sdk, account, args.state.resolve().parent / "wechat-discovery")
                  if sdk is not None else wechat_process)
        run_adapter(WorkerStore(args.state), client, account, rooms, open_configured_account, sdk=sdk,
                    process_lookup=lookup, wait=shutdown.wait, stopping=shutdown.is_set)
    except KeyboardInterrupt:
        return
    except (ImportError, OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
