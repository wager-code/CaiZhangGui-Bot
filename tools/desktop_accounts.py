"""Provision customer logins on the SixCount server and authorize desktop sessions."""

import argparse
import getpass
import hashlib
import hmac
import re
import secrets
import sqlite3
import sys
from collections import deque
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from sixcount_ledger import Ledger


def verifier(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64*1024*1024)


def provision(ledger, username, password, robot, chat_ids):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", username) or not 10 <= len(password) <= 128:
        raise ValueError("账号限 1–64 位字母、数字、点、下划线或短横线，密码需要 10–128 个字符")
    if not robot.strip() or not chat_ids or len(chat_ids) != len(set(chat_ids)):
        raise ValueError("请指定机器人账号及互不重复的群编号")
    salt = secrets.token_bytes(16)
    digest = verifier(password, salt)
    with ledger.connect(write=True) as db:
        db.execute("INSERT INTO desktop_account VALUES (?,?,?,?)", (username, robot, salt, digest))
        for chat_id in chat_ids:
            chat = db.execute("SELECT wechat_id FROM chat WHERE id=? AND kind='group' AND enabled=1", (chat_id,)).fetchone()
            if not chat or not chat[0]:
                raise ValueError("授权群须已启用且绑定了微信群 ID")
            db.execute("INSERT INTO desktop_account_group VALUES (?,?,?)", (username, chat_id, chat[0]))


class DesktopSessions:
    def __init__(self, ledger, robot, chat_ids):
        self.ledger, self.robot, self.chat_ids = ledger, robot, chat_ids
        self.lock = Lock()
        self.slots = BoundedSemaphore(2)
        self.attempts = deque()
        self.sessions = {}
        self.dummy_salt = secrets.token_bytes(16)

    def profile(self, username, salt):
        with self.ledger.connect() as db:
            rooms = [dict(row) for row in db.execute("""
                SELECT c.id AS chat_id, c.wechat_id, c.name FROM desktop_account a
                JOIN desktop_account_group g USING(username)
                JOIN chat c ON c.id=g.chat_id AND c.wechat_id=g.wechat_id
                WHERE a.username=? AND a.robot=? AND a.salt=? AND c.enabled=1 AND c.kind='group' ORDER BY c.id
            """, (username, self.robot, salt)) if row["chat_id"] in self.chat_ids]
        return {"username": username, "robot": self.robot, "groups": rooms} if rooms else None

    def login(self, username, password, robot):
        if (not isinstance(username, str) or not isinstance(password, str) or len(username)>64
                or not 1 <= len(password) <= 128 or robot != self.robot):
            return None
        now = monotonic()
        with self.lock:
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 60 or not self.slots.acquire(blocking=False):
                raise BlockingIOError
            self.attempts.append(now)
        try:
            with self.ledger.connect() as db:
                row = db.execute("SELECT salt,verifier FROM desktop_account WHERE username=? AND robot=?",
                                 (username, robot)).fetchone()
            candidate = verifier(password, row[0] if row else self.dummy_salt)
            if not row or not hmac.compare_digest(candidate, row[1]):
                return None
            profile = self.profile(username, row[0])
            if not profile:
                return None
            token = secrets.token_urlsafe(32)
            with self.lock:
                self.sessions = {k:v for k,v in self.sessions.items() if v[1] > now}
                if len(self.sessions) >= 1024:
                    raise BlockingIOError
                self.sessions[self.key(token)] = (username, now + 8*3600, row[0])
            return profile | {"token": token}
        finally:
            self.slots.release()

    @staticmethod
    def key(token):
        return hashlib.sha256(token.encode()).digest()

    def resolve(self, token):
        key = self.key(token)
        with self.lock:
            entry = self.sessions.get(key)
        if entry is None or entry[1] <= monotonic():
            return None
        profile = self.profile(entry[0], entry[2])
        with self.lock:
            if key not in self.sessions:
                return None
            if profile is None:
                self.sessions.pop(key, None)
            else:
                self.sessions[key] = (entry[0], monotonic() + 8 * 3600, entry[2])
        return profile

    def logout(self, token):
        with self.lock:
            self.sessions.pop(self.key(token), None)


def main():
    parser = argparse.ArgumentParser(description="管理 Windows 客户端账号")
    parser.add_argument("--db", type=Path, required=True)
    cmd = parser.add_subparsers(dest="command", required=True)
    create = cmd.add_parser("create")
    create.add_argument("--username", required=True)
    create.add_argument("--robot", required=True)
    create.add_argument("--chat", type=int, action="append", required=True)
    revoke = cmd.add_parser("revoke")
    revoke.add_argument("--username", required=True)
    args = parser.parse_args()
    try:
        if not args.db.is_file():
            raise ValueError("请选择已有的服务器账本")
        ledger = Ledger(args.db)
        if args.command == "create":
            password = getpass.getpass("新密码: ")
            if password != getpass.getpass("再次输入: "):
                raise ValueError("两次输入的密码不一致")
            provision(ledger, args.username, password, args.robot, args.chat)
        else:
            with ledger.connect(write=True) as db:
                db.execute("DELETE FROM desktop_account_group WHERE username=?", (args.username,))
                if not db.execute("DELETE FROM desktop_account WHERE username=?", (args.username,)).rowcount:
                    raise ValueError("账号不存在")
    except sqlite3.IntegrityError:
        parser.exit(2, "客户账号或微信群 ID 已被绑定。\n")
    except (ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
