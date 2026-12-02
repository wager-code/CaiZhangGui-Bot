"""Local capture and optional reply transport for the C++ preview over JSON stdio."""

import contextlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from queue import Empty
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time

from wechatbot_api import Client, ErrorCode
from wechatauto.db import WeChatDB, auto_detect_db_dir

WECHAT_TEXT_LIMIT = 1023


class ProvisionedReader(WeChatDB):
    """Use this account's existing protected reader profile and fail closed if absent."""

    def _load_or_extract_keys(self, master_key=None):
        profile = self._stable_key_file()
        if not profile or not Path(profile).is_file():
            raise RuntimeError("本机缺少此账号的只读资料")
        self._keys.update(self._load_key_cache(profile))

    def _auto_diagnose_key_failure(self, rel):
        raise RuntimeError("本机只读资料无法打开所需数据")

    def group_catalog(self):
        conn = self._contact_conn()
        if conn is None:
            raise RuntimeError("本机缺少可读取的群资料")
        with contextlib.closing(conn):
            return dict(conn.execute("""
                SELECT room.username, COALESCE(MAX(NULLIF(TRIM(contact.nick_name), '')), room.username) AS name
                  FROM chat_room AS room
                  LEFT JOIN contact ON contact.username = room.username
                 WHERE room.username GLOB '*@chatroom'
                 GROUP BY room.username
                 ORDER BY name COLLATE NOCASE, room.username
            """))

    def _msg_row_to_dict(self, row, maps=None):
        message = super()._msg_row_to_dict(row, maps)
        identifier = row["server_id"] if "server_id" in row.keys() else None
        if type(identifier) is int and identifier != 0:
            message["source_message_id"] = str(identifier)
        return message

    def latest_message_sequence(self, user):
        def latest(tables):
            sequence = 0
            for conn, table in tables:
                table = table.replace('"', '""')
                (value,) = conn.execute(f'SELECT MAX(sort_seq) FROM "{table}"').fetchone()
                sequence = max(sequence, value or 0)
            return sequence

        return self._run_msg_query(user, latest) or 0

    def _shard_rows(self, tables, sql_ext, params=(), order_ext="", per_shard_limit=None, *, window=None):
        # A partial result could move the room's cursor past the failed shard.
        limit = -1 if per_shard_limit is None else max(0, int(per_shard_limit))
        fields = ("real_sender_id", "message_content", "source", "packed_info_data", "compress_content", "server_id")
        field_params = ()
        if window is not None:
            not_before, not_after = window
            # Preserve each row's sort position without loading its payload outside the capture window.
            permitted = "typeof(create_time) = 'integer' AND create_time >= ? AND (? IS NULL OR create_time < ?)"
            fields = [f"CASE WHEN {permitted} THEN {field} END AS {field}" for field in fields]
            field_params = (not_before, not_after, not_after) * len(fields)
        projection = ", ".join(fields)
        rows = []
        for conn, table in tables:
            shard = self._shard_label(conn)
            if not shard:
                raise RuntimeError("无法确定微信消息分片")
            table = table.replace('"', '""')
            rows.extend(conn.execute(f"""
                SELECT local_id, local_type, create_time, sort_seq, {projection}, ? AS shard
                  FROM "{table}" {sql_ext} {order_ext} LIMIT ?
            """, (*field_params, shard, *params, limit)).fetchall())
        return rows

    def _name2id_map(self, conn):
        return {row_id: username or "" for row_id, username in conn.execute("SELECT rowid,user_name FROM Name2Id")}

    def get_new_messages(self, user, since_seq=0, limit=200, *, after=None, window=None):
        def read_page(tables):
            rows = []
            for conn, table in tables:
                shard = self._shard_label(conn)
                clause, params = "WHERE sort_seq > ?", (since_seq,)
                if after is not None:
                    previous_shard, previous_id = after
                    if shard == previous_shard:
                        clause, params = "WHERE (sort_seq, local_id) > (?, ?)", (since_seq, previous_id)
                    elif shard > previous_shard:
                        clause = "WHERE sort_seq >= ?"
                rows.extend(self._shard_rows([(conn, table)], clause, params,
                                             order_ext=self._MSG_ORDER_ASC, per_shard_limit=limit, window=window))
            rows.sort(key=lambda row: (row["sort_seq"], row["shard"], row["local_id"]))
            return rows[:limit], self._shard_maps(tables)

        result = self._run_msg_query(user, read_page)
        if not result:
            return []
        rows, maps = result
        return [self._msg_row_to_dict(row, maps) for row in rows]


class Source:
    def __init__(self, work, outbox=None, replies=None, capture=None, *, image_ocr=None, image_native=None,
                 original_image_reader=None, use_text_ai=False, capture_filter=None, image_kind=None):
        self.client = Client()
        self.work = work
        self.readers = {}
        self.catalog = {}
        self.cursors = {}
        self.outbox = outbox
        self.capture = capture
        self.capture_account = None
        self.replies = replies
        self.image_ocr = image_ocr
        self.original_image_reader = original_image_reader
        self.image_kind = image_kind
        self.use_text_ai = use_text_ai
        self.capture_filter = capture_filter
        self.image_native = image_native
        self.image_subscription = None
        self.reply_session = None
        self.reply_session_key = None

    def discover(self):
        targets = self.client.discover()
        directory = auto_detect_db_dir()
        folders = tuple(Path(directory).iterdir()) if directory else ()
        accounts, readers, catalog = [], {}, {}
        for target in targets:
            if not target.account or target.account.wxid in catalog:
                continue
            identity = target.account.wxid
            name = target.account.wechat_name or ""
            groups = {}
            process = (target.pid, target.process_created)
            continuing = self.catalog.get(identity, ({}, None))[1] == process
            matching = [folder for folder in folders if
                        (folder.name == identity or (folder.name.startswith(identity + "_") and
                         len(folder.name) == len(identity) + 5)) and (folder / "db_storage").is_dir()]
            ready = False
            try:
                if len(matching) == 1:
                    folder = matching[0]
                    db = (self.readers.get(identity) if continuing else None) or ProvisionedReader(
                        db_dir=str(folder.parent), account=folder.name, workdir=str(self.work / folder.name))
                    info = db.get_self_info()
                    if info.get("username") == identity:
                        name = name or info.get("nick_name") or ""
                        groups = db.group_catalog()
                        ready = True
                        readers[identity] = db
            except (RuntimeError, OSError, ValueError, sqlite3.Error):
                groups.clear()
            catalog[identity] = groups, process
            accounts.append({"id": identity, "name": name or "微信名称暂不可读", "ready": ready, "continuing": continuing,
                             "groups": [{"id": group_id, "name": name} for group_id, name in groups.items()]})
        self.cursors = {key: cursor for key, cursor in self.cursors.items()
                        if key[0] in catalog and key[1] in catalog[key[0]][0]
                        and self.catalog.get(key[0], ({}, None))[1] == catalog[key[0]][1]}
        self.readers, self.catalog = readers, catalog
        return {"accounts": accounts, "access_denied": any(target.error == ErrorCode.ACCESS_DENIED for target in targets)}

    def _select_capture_account(self, account):
        if account == self.capture_account:
            return True
        if self.capture_account is not None:
            self.outbox.retain_watches(self.capture_account, {})
            self.cursors.clear()
            self.close_reply_session()
            if self.capture is not None:
                self.capture.close()
            self.capture_account = None
        if account is not None and self.capture is not None:
            if not self.capture.enter_context(self.outbox.capture_lock(account)):
                self.capture.close()
                return False
        self.capture_account = account
        return True

    def poll(self, request):
        identity = request["account"]
        groups, process = self.catalog.get(identity, ({}, None))
        scopes = {}
        if self.outbox and not self._select_capture_account(identity if request["watch"] else None):
            return {"rooms": [{"id": watch["id"], "token": watch["token"], "ready": False, "messages": []}
                              for watch in request["watch"]]}
        if not request["watch"]:
            self.cursors.clear()
            self._dispatch_replies(identity, process, {})
            return {"rooms": []}
        if self.outbox:
            now = int(time())
            stopped = self.outbox.stopped_rooms(identity)
            for watch in request["watch"]:
                if (watch["id"] in stopped or watch["id"] not in groups or not isinstance(watch.get("scope"), str) or not watch["scope"]
                        or type(watch.get("not_before")) is not int or type(watch.get("not_after")) is not int
                        or type(watch.get("verified_at")) is not int or not 0 < watch["verified_at"] <= now
                        or not 0 < watch["not_before"] < watch["not_after"]):
                    continue
                scope = [process, watch["scope"]]
                if "monitoring_epoch" in watch:
                    epoch = watch["monitoring_epoch"]
                    if not isinstance(epoch, str) or len(epoch) > 160 or not epoch.strip():
                        continue
                    scope = [process, "epoch", epoch]
                scopes[watch["id"]] = json.dumps(scope)
            previous_watches = {(account, room): token for account, room, token in self.cursors}
            unchanged = {watch["id"]: scopes[watch["id"]] for watch in request["watch"] if watch["id"] in scopes
                         and previous_watches.get((identity, watch["id"]), watch["token"]) == watch["token"]}
            self.outbox.retain_watches(identity, unchanged)
        try:
            targets = self.client.discover()
        except (OSError, RuntimeError, ValueError):
            targets = ()
        active = any(target.account and target.account.wxid == identity and
                     (target.pid, target.process_created) == process for target in targets)
        if self.image_native and active and scopes and any(
                target.account and target.account.wxid == identity and target.bridge_supported
                and target.build and target.build.recognized
                and (target.pid, target.process_created) == process for target in targets):
            try:
                self._connected_session(identity, process)
            except Exception:
                self.close_reply_session()
        current = {}
        rooms = []
        for watch in request["watch"]:
            room, token = watch["id"], watch["token"]
            entry = {"id": room, "token": token, "ready": False, "messages": []}
            rooms.append(entry)
            if room not in groups or (self.outbox and room not in scopes):
                continue
            key = (identity, room, token)
            previous = self.cursors.get(key)
            if not active:
                if previous is not None:
                    current[key] = previous
                continue
            db = self.readers[identity]
            try:
                saved = self.outbox.cursor(identity, room, scopes[room]) if self.outbox else None
                if self.outbox:
                    if not self.outbox.capture_allowed(identity, room, watch):
                        continue
                    previous = saved
                    if previous and previous[2] <= watch["verified_at"]:
                        previous = None
                    if not watch["not_before"] <= int(time()) < watch["not_after"]:
                        raise RuntimeError("群授权已到期")
                captured, images = [], []
                if previous is None:
                    since = int(time())
                    cursor = db.latest_message_sequence(room)
                    shard, local_id = None, None
                else:
                    cursor, since, _, shard, local_id = previous
                    after = (shard, local_id) if shard is not None else None
                    window = (max(since, watch["not_before"]), watch["not_after"]) if self.outbox else (since, None)
                    rows = db.get_new_messages(room, since_seq=cursor, limit=200, after=after, window=window)
                    collected = int(time())
                    if self.outbox and collected >= watch["not_after"]:
                        raise RuntimeError("群授权已到期")
                    for row in rows:
                        sender = row.get("sender_username")
                        body = row.get("content")
                        stamp = row.get("create_time")
                        if self.outbox and type(stamp) is int and collected < stamp < watch["not_after"]:
                            # Keep the unread suffix so the next poll can upload with the actual collection time.
                            break
                        cursor, shard, local_id = (row[key] for key in ("sort_seq", "shard", "local_id"))
                        if not isinstance(sender, str) or not sender or type(stamp) is not int or stamp < since:
                            continue
                        if self.outbox and not watch["not_before"] <= stamp < watch["not_after"]:
                            continue
                        if self.outbox and self.capture_filter and sender == identity:
                            continue
                        original = row.get("source_message_id", "")
                        is_image = row.get("type") == "图片"
                        if is_image:
                            if (not self.outbox or (self.image_ocr is None and self.original_image_reader is None)
                                    or not isinstance(original, str) or not re.fullmatch(r"-?[1-9][0-9]{0,19}", original)
                                    or sender == identity):
                                continue
                            if not self.outbox.capture_allowed(identity, room, watch):
                                raise RuntimeError("群授权已失效")
                            body = ""
                        elif row.get("type") == "文本" and isinstance(body, str):
                            prefix, separator, text = body.partition("\n")
                            if separator and prefix.rstrip() == f"{sender}:":
                                body = text
                            category = self.capture_filter(body) if self.outbox and self.capture_filter else "business"
                            if category is None:
                                continue
                        else:
                            continue
                        if is_image or body.strip():
                            if self.outbox:
                                if sender == identity and original and self.outbox.sent_reply(identity, room, original):
                                    continue
                                packet = {"wechat_account_id": identity, "group_id": room,
                                    "sender_wechat_id": sender,
                                    "source_message_id": original, "collected_at": collected, "message_time": stamp,
                                    "direction": "outgoing" if sender == identity else "incoming", "text": body}
                                if is_image:
                                    packet["kind"] = "image"
                                    if self.original_image_reader is not None:
                                        packet["original_image"] = True
                                        if self.image_kind is not None:
                                            packet["image_kind"] = self.image_kind
                                    images.append((packet, row["local_id"], row["shard"]))
                                else:
                                    if self.use_text_ai and sender != identity and category == "business":
                                        packet["use_text_ai"] = True
                                    captured.append((packet, [row.get("shard", ""), row.get("local_id"), row["sort_seq"]]))
                            else:
                                entry["messages"].append({"time": stamp, "outgoing": sender == identity,
                                                          "body": body.strip()[:8192], "source_message_id": original})
                lease_until = watch["not_after"] if self.outbox else 0
                position = (cursor, since, lease_until, shard, local_id)
                if self.outbox:
                    if int(time()) >= lease_until:
                        raise RuntimeError("群授权已到期")
                    if captured or images or position != saved:
                        allowed = self.outbox.save_poll(identity, room, scopes[room], (cursor, since), captured,
                            lease_until=lease_until, after=(shard, local_id), watch=watch, images=images)
                    else:
                        allowed = self.outbox.capture_allowed(identity, room, watch)
                    if not allowed:
                        continue
                current[key] = position
                entry["ready"] = True
            except (RuntimeError, OSError, ValueError, sqlite3.Error):
                entry["messages"].clear()
                if previous is not None:
                    current[key] = previous
        self.cursors = current
        ready = {room["id"] for room in rooms if room["ready"]}
        watches = {watch["id"]: watch for watch in request["watch"]
                   if watch["id"] in ready and watch["id"] in scopes}
        if self.image_ocr or self.original_image_reader:
            self._process_images(identity, watches, scopes)
        self._dispatch_replies(identity, process, watches)
        return {"rooms": rooms}

    def _process_images(self, account, watches, scopes):
        native = self.image_native if self.image_subscription is not None else None
        if native:
            native.collect(self.image_subscription, account, watches)
        for room, watch in watches.items():
            reader = self.readers[account]
            for entry in self.outbox.due_images(account, room, scopes[room], int(time()), watch):
                if not self.outbox.capture_allowed(account, room, watch):
                    break
                key = room, entry["identity"]
                packet = json.loads(entry["packet"])
                send_original = bool(packet.get("original_image"))
                read_cache = self.original_image_reader if send_original else self.image_ocr
                if read_cache is None:
                    continue
                value = native.consume(key, original=send_original) if native else None
                if value is None and int(time()) < entry["deadline"]:
                    row = {"local_id": entry["local_id"], "shard": entry["shard"], "source_message_id": key[1]}
                    value = read_cache(reader, room, row, self.work)
                if value is None and native and not entry["native_started"] and int(time()) < entry["deadline"]:
                    native.request(self.reply_session, key, packet["sender_wechat_id"],
                                   lambda: self.outbox.update_image(entry, watch, start_native=True),
                                   original=send_original)
                    native.collect(self.image_subscription, account, watches)
                    value = native.consume(key, original=send_original)
                result = {"original" if send_original else "transcript": value}
                self.outbox.update_image(entry, watch, **result,
                                         unavailable=value is None and int(time()) >= entry["deadline"])

    def _dispatch_replies(self, account, process, watches):
        if not self.replies:
            return
        deadlines = {room: watch["not_after"] for room, watch in watches.items()}
        try:
            self.replies.tick(account, deadlines, lambda room, part, image, deadline:
                              self._send_reply(account, process, room, part, image, deadline, watch=watches[room]))
        except (OSError, sqlite3.Error, KeyError, TypeError, ValueError):
            # An invalid claim or a reply queue error must not interrupt message capture.
            return

    def close_reply_session(self):
        session, self.reply_session = self.reply_session, None
        self.reply_session_key = None
        subscription, self.image_subscription = self.image_subscription, None
        if subscription is not None:
            subscription.close()
            while True:
                try:
                    event = subscription.get(timeout=0)
                except (StopIteration, Empty):
                    break
                if event.media is not None:
                    event.media.release()
        if self.image_native:
            self.image_native.clear()
        if session is not None:
            try:
                session.close(timeout=1)
            except Exception:
                pass

    def _connected_session(self, account, process):
        key = account, process
        if self.reply_session_key == key and self.reply_session.status().state == "connected":
            return
        self.close_reply_session()
        self.reply_session = self.client.session(pid=process[0], account_id=account)
        if self.image_native:
            self.image_subscription = self.reply_session.subscribe(capacity=256)
        self.reply_session.connect(timeout=3, allow_unverified=False, receive=self.image_native is not None)
        self.reply_session_key = key

    def _send_reply(self, account, process, room, part, image, deadline, *, watch=None):
        if part["type"] == "text":
            text = part["text"]
            if "\0" in text or len(text.encode("utf-8")) > WECHAT_TEXT_LIMIT:
                return {"status": "failed", "error_code": "invalid_wechat_text"}

        def group_is_allowed():
            return not self.outbox or self.outbox.capture_allowed(account, room, watch)

        def target_is_current():
            if room not in self.catalog.get(account, ({}, None))[0] or not room.endswith("@chatroom"):
                return False
            return group_is_allowed() and any(target.account and target.account.wxid == account and
                       (target.pid, target.process_created) == process and target.bridge_supported and
                       target.build and target.build.recognized for target in self.client.discover())

        try:
            if int(time()) >= deadline or not target_is_current():
                return {"status": "retry", "error_code": "wechat_target_unavailable"}
            self._connected_session(account, process)
            if int(time()) >= deadline or not target_is_current():
                return {"status": "retry", "error_code": "wechat_target_changed"}
            reader = self.readers[account]
            before = reader.latest_message_sequence(room)
        except Exception:
            self.close_reply_session()
            return {"status": "retry", "error_code": "wechat_session_unavailable"}

        started = int(time())
        if started >= deadline:
            return {"status": "retry", "error_code": "lease_expired"}
        if not group_is_allowed():
            return {"status": "retry", "error_code": "group_monitoring_stopped"}
        if image is not None:
            with TemporaryDirectory(prefix="sixcount-reply-") as temporary:
                path = Path(temporary) / "report.png"
                path.write_bytes(image)
                if int(time()) >= deadline:
                    return {"status": "retry", "error_code": "lease_expired"}
                if not group_is_allowed():
                    return {"status": "retry", "error_code": "group_monitoring_stopped"}
                result = self.reply_session.send_image(room, path, timeout=5)
        else:
            result = self.reply_session.send_text(room, part["text"], timeout=5)
        if result.state == "completed":
            expires = monotonic() + min(4, max(0, deadline - time()))
            while monotonic() < expires and target_is_current():
                rows = reader.get_new_messages(room, since_seq=before, window=(started, deadline))
                message_id = self._confirmed_reply_id(rows, account, part, result.native_message_id)
                if message_id:
                    return {"status": "sent", "wechat_sent_message_id": message_id}
                sleep(0.2)
        return {"status": "unknown", "error_code": "wechat_send_unconfirmed"}

    @staticmethod
    def _confirmed_reply_id(rows, account, part, sdk_id):
        image = part["type"] == "image"
        expected_type = "图片" if image else "文本"
        matches = set()
        for row in rows:
            identifier = row.get("source_message_id")
            if (not identifier or row.get("sender_username") != account or row.get("type") != expected_type or
                    (sdk_id not in (None, "", "0", 0) and identifier != str(sdk_id))):
                continue
            if not image:
                body = row.get("content")
                if not isinstance(body, str):
                    continue
                body = body.replace("\r\n", "\n").removeprefix(f"{account}:\n")
                if body != part["text"].replace("\r\n", "\n"):
                    continue
            matches.add(identifier)
        return next(iter(matches)) if len(matches) == 1 else None


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from robot_outbox import RobotOutbox
    from robot_replies import ReplyDispatcher
    from robot_server import RobotServer
    from portable_settings import worker_data_root
    from robot_capture_rules import capture_kind

    with TemporaryDirectory(prefix="sixcount-local-wechat-") as work, contextlib.ExitStack() as cleanup:
        outbox = None
        replies = None
        original_image_reader = None
        image_native = None
        data_root = None
        storage_error = False
        try:
            data_root = worker_data_root()
            server = RobotServer.configured()
            if server:
                outbox = RobotOutbox.for_server(server, data_root=data_root)
                if os.environ.get("SIXCOUNT_ROBOT_ENABLE_REPLIES") == "1":
                    replies = ReplyDispatcher(server, outbox)
                if os.environ.get("SIXCOUNT_ROBOT_ENABLE_IMAGE_ORDERS") == "1":
                    from robot_image_orders import NativeOrderImages, read_original_order_image
                    original_image_reader = read_original_order_image
                    image_native = NativeOrderImages()
        except (OSError, sqlite3.Error, KeyError, TypeError, ValueError):
            storage_error = True
            outbox = None
        source = Source(Path(work), outbox, replies, cleanup.enter_context(contextlib.ExitStack()),
                        original_image_reader=original_image_reader, image_native=image_native,
                        use_text_ai=os.environ.get("SIXCOUNT_ROBOT_ENABLE_TEXT_AI") == "1",
                        capture_filter=capture_kind if data_root is not None else None,
                        image_kind=os.environ.get("SIXCOUNT_ROBOT_IMAGE_KIND") if data_root is not None else None)
        cleanup.callback(source.close_reply_session)
        for line in sys.stdin:
            try:
                request = json.loads(line)
                with contextlib.redirect_stdout(sys.stderr):
                    if request["op"] == "discover":
                        response = source.discover()
                    elif storage_error:
                        response = {"error": "本机待传队列无法写入。"}
                    else:
                        response = source.poll(request)
            except Exception:
                response = {"error": "本机微信数据读取失败，请刷新检测。"}
            print(json.dumps(response, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
