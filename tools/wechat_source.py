"""Shared local conversation identity, process ownership and page handling."""

import hashlib
from contextlib import contextmanager
from pathlib import Path
from tempfile import gettempdir

WECHAT_PAGE_SIZE = 200
MESSAGE_TYPES = {"文本": "text", "图片": "image", "语音": "voice", "文件/链接/卡片": "app"}


def exact_conversation(db, name):
    matches = {row["username"] for row in db.search_contact(name)
               if row.get("username") and name in (row.get("nick_name"), row.get("remark"))}
    if len(matches) != 1:
        raise ValueError("找不到唯一的同名会话，请使用唯一的群名或好友备注")
    return matches.pop()


def has_conversation(db, wechat_id):
    return any(row.get("username") == wechat_id for row in db.search_contact(wechat_id))


def complete_page(db, wechat_id, after, *, page_size=WECHAT_PAGE_SIZE):
    """Never advance a cursor past a sequence that may continue on the next page."""
    limit = page_size + 1
    while True:
        rows = db.get_new_messages(wechat_id, since_seq=after, limit=limit)
        if len(rows) < limit:
            return rows
        complete = [row for row in rows if row["sort_seq"] < rows[-1]["sort_seq"]]
        if complete:
            return complete
        if limit >= 1601:
            raise RuntimeError("同序号的微信消息过多，读取进度已保留")
        limit = min(1601, (limit - 1) * 2 + 1)


def clean_message_text(text, sender, is_group):
    text = text.strip()
    if is_group and sender:
        header, separator, body = text.partition("\n")
        if separator and header.rstrip() == f"{sender}:":
            return body.strip()
    return text


class AccountInUse(RuntimeError):
    pass


@contextmanager
def account_sender_lock(account_id, *, problem="已有 SixCount 连接器正在服务此微信账号"):
    import msvcrt

    key = hashlib.sha256(account_id.encode()).hexdigest()
    path = Path(gettempdir()) / f"sixcount-wechat-{key}.lock"
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise AccountInUse(problem) from error
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
