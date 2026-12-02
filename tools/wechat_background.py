"""Send queued replies via the verified local WeChat SDK."""

import logging
import sqlite3
import time

from tools.wechat_tray import wechat_process


SDK_VERSION = "0.1.0.dev19"
WECHAT_VERSION = "4.2.0.53"
WECHAT_CORE_HASH = "ac6b174d98ee1b69e95c99a7a39c3197c8c167b7c6d32f5b72c7a7659c104825"
WATCHDOG_ARGS = ["-B", "-X", "utf8", "-m", "wechatbot_api._watchdog"]


def load_sdk():
    import wechatbot_api

    if getattr(wechatbot_api, "__version__", None) != SDK_VERSION:
        raise ImportError(f"后台回执需要本机安装 wechatbot_api {SDK_VERSION}")
    return wechatbot_api


class BackgroundChat:
    def __init__(self, sdk, db, account_id, process, data_root, *, process_lookup=None):
        self.sdk = sdk
        self.db = db
        self.account_id = account_id
        self.process = process
        self.process_lookup = process_lookup or wechat_process
        self.client = sdk.Client(data_root=data_root)
        self.session = None
        self.retry_at = 0
        self._status = "后台发待命"
        self.pending_text = {}

    @property
    def status(self):
        if self._status == "后台发已连接" and self.session.status().state != "connected":
            return "后台发待恢复"
        return self._status

    def current(self):
        if self.process_lookup() != self.process or time.monotonic() < self.retry_at:
            return None
        if self.session is not None:
            if self.session.status().state == "connected":
                return self.session
            self.close()
        self.retry_at = time.monotonic() + 10
        try:
            target = next((row for row in self.client.discover() if row.pid == self.process[1]), None)
            if (target is None or target.account is None or target.account.wxid != self.account_id):
                self._status = "后台发待核对账号"
                return None
            build = target.build
            if (build is None or not build.recognized or not target.bridge_supported
                    or build.version != WECHAT_VERSION or (build.sha256 or "").lower() != WECHAT_CORE_HASH):
                self._status = "后台发版本不符"
                return None
            if self.process_lookup() != self.process:
                return None
            self.session = self.client.session(pid=target.pid, account_id=self.account_id)
            self.session.connect(timeout=15, allow_unverified=False, receive=False)
        except (self.sdk.FrameworkError, OSError) as exc:
            code = getattr(getattr(exc, "code", None), "value", type(exc).__name__)
            logging.warning("微信后台发暂不可用：%s", code)
            self.retry_at = time.monotonic() + 10
            self._status = "后台发连接失败"
            self.close()
            return None
        self.retry_at = 0
        self._status = "后台发已连接"
        return self.session

    def close(self):
        if self.session is not None:
            self.session.close(timeout=15)
            self.session = None
        if self._status == "后台发已连接":
            self._status = "后台发待恢复"

    def send(self, session, job, *, text=None, image=None):
        if (session is not self.session or job["account_id"] != self.account_id
                or self.process_lookup() != self.process or session.status().state != "connected"):
            return None
        chat = job["wechat_id"]

        try:
            before = {self.message_key(row) for row in self.db.get_messages(chat, limit=20)}
        except (OSError, sqlite3.Error) as exc:
            # Failure before submission can safely leave the job in the queue.
            logging.warning("暂时无法读取微信发送基线：%s", type(exc).__name__)
            return None
        if self.process_lookup() != self.process:
            return None
        if text is not None:
            self.pending_text.pop((chat, text), None)
        result = (session.send_image(chat, image, timeout=12) if image is not None
                  else session.send_text(chat, text, timeout=12))
        if result.state != self.sdk.SendState.COMPLETED:
            logging.warning("微信发送结果待核对：%s", getattr(result.state, "value", result.state))
            return False
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and self.process_lookup() == self.process:
            if self.confirmed(chat, text, before, result.native_message_id):
                return True
            time.sleep(0.25)
        if text is not None and job.get("last_text_part", True):
            self.pending_text[chat, text] = (job, before, result.native_message_id, time.monotonic() + 60)
        logging.warning("微信发送已执行，核对时限内未匹配到完整的本机消息记录")
        return False

    @staticmethod
    def message_key(row):
        return row.get("shard"), row.get("sort_seq"), row.get("local_id")

    def confirmed(self, chat, text, before, native_id):
        expected_type = "图片" if text is None else "文本"
        local_type = 3 if text is None else 1
        try:
            for row in self.db.get_messages(chat, limit=20):
                if (self.message_key(row) in before or row.get("sender_username") != self.account_id
                        or row.get("type") != expected_type):
                    continue
                if text is not None:
                    message = row.get("content")
                    if not isinstance(message, str):
                        continue
                    message = message.replace("\r\n", "\n").removeprefix(f"{self.account_id}:\n")
                    if message != text:
                        continue
                full = self.db.get_message_row(chat, row["local_id"], local_type=local_type, shard=row["shard"])
                server_id = full.get("server_id") if full else None
                if not server_id or str(server_id) == "0":
                    continue
                if native_id in (None, "", "0", 0) or str(native_id) == str(server_id):
                    return True
        except (OSError, sqlite3.Error):
            pass
        return False

    def reconcile_text(self, ledger):
        for (chat, text), (job, before, native_id, expires) in tuple(self.pending_text.items()):
            if time.monotonic() >= expires:
                del self.pending_text[chat, text]
            elif self.confirmed(chat, text, before, native_id):
                ledger.finish_wechat_reply(job, "sent", previous="unknown")
                del self.pending_text[chat, text]
