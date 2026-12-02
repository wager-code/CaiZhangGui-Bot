"""Password accounts for customers who own one or more ledger groups."""

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

from engine import RuleError
from sixcount_ledger import label


USERNAME = re.compile(r"[a-z0-9_.-]{1,64}\Z")
BOUND_GROUPS = """
    FROM portal_customer_group g JOIN chat c ON c.id=g.chat_id AND c.wechat_id=g.wechat_id
    WHERE g.customer_id=? AND g.active=1 AND c.kind='group'
"""


class CustomerSessionChanged(RuleError):
    pass


def _username(value):
    if isinstance(value, str) and value.strip().isascii():
        value = value.strip().lower()
        if USERNAME.fullmatch(value):
            return value
    raise RuleError("登录账号须为 1–64 位英文字母、数字、点、下划线或短横线")


def _password(value):
    if not isinstance(value, str) or not 10 <= len(value) <= 128:
        raise RuleError("密码须为 10–128 个字符")
    try:
        return value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise RuleError("密码包含无效字符") from error


def _digest(password, salt):
    return hashlib.scrypt(password, salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)


def _password_fields(password):
    plaintext = _password(password)
    salt = secrets.token_bytes(16)
    return salt, _digest(plaintext, salt)


@dataclass(frozen=True)
class CustomerGrant:
    account: int
    name: str
    revision: int
    role = "customer"

    @property
    def id(self):
        return f"customer-{self.account}"

    def profile(self):
        return {"id": self.id, "name": self.name, "role": self.role, "role_name": "客户"}


def active_customer(db, account, revision):
    row = db.execute(f"""
        SELECT id, name, revision FROM portal_customer
        WHERE id=? AND enabled=1 AND revision=? AND EXISTS (SELECT 1 {BOUND_GROUPS})
    """, (account, revision, account)).fetchone()
    return CustomerGrant(*row) if row else None


class CustomerAccounts:
    def __init__(self, ledger):
        self.ledger = ledger
        self.dummy_salt = secrets.token_bytes(16)

    def authenticate(self, username, password):
        try:
            username, password = _username(username), _password(password)
        except RuleError:
            return None
        with self.ledger.connect() as db:
            row = db.execute("SELECT id, salt, verifier, revision FROM portal_customer WHERE username=?",
                             (username,)).fetchone()
        candidate = _digest(password, row["salt"] if row else self.dummy_salt)
        if row and hmac.compare_digest(candidate, row["verifier"]):
            return self.active(row["id"], row["revision"])
        return None

    def active(self, account, revision):
        with self.ledger.connect() as db:
            return active_customer(db, account, revision)

    def workspace(self):
        with self.ledger.connect() as db:
            customers = [dict(row) for row in db.execute("""
                SELECT id, name, username, enabled, revision FROM portal_customer ORDER BY name, id
            """)]
            groups = [dict(row) for row in db.execute("""
                SELECT c.wechat_id, c.name, c.enabled AS listening, g.customer_id
                FROM chat c LEFT JOIN portal_customer_group g
                ON g.chat_id=c.id AND g.wechat_id=c.wechat_id AND g.active=1
                WHERE c.kind='group' AND c.wechat_id IS NOT NULL ORDER BY c.name, c.id
            """)]
        return {"customers": customers, "groups": groups}

    @staticmethod
    def _set_groups(db, customer, ids):
        if not isinstance(ids, list) or any(not isinstance(key, str) for key in ids):
            raise RuleError("请选择有效的微信群 ID")
        ids = set(ids)
        groups = {row["wechat_id"]: row for row in db.execute("""
            SELECT c.id, c.wechat_id, g.customer_id, g.active, g.after_message
            FROM chat c LEFT JOIN portal_customer_group g
            ON g.chat_id=c.id AND g.wechat_id=c.wechat_id
            WHERE c.kind='group' AND c.wechat_id IS NOT NULL
        """)}
        if ids - groups.keys():
            raise RuleError("部分群尚未登记或群 ID 已变更，请刷新后重选")
        for key in ids:
            room = groups[key]
            if room["active"] and room["customer_id"] != customer:
                raise RuleError("有群已归属其他客户，请先解除原客户的绑定")
        current = {key for key, room in groups.items() if room["active"] and room["customer_id"] == customer}
        for key in current - ids:
            db.execute("UPDATE portal_customer_group SET active=0 WHERE chat_id=? AND wechat_id=?",
                       (groups[key]["id"], key))
        for key in ids - current:
            room = groups[key]
            cutoff = room["after_message"] or 0
            if room["customer_id"] not in (None, customer):
                cutoff = db.execute("SELECT COALESCE(MAX(id), 0) FROM message WHERE chat_id=?",
                                    (room["id"],)).fetchone()[0]
            db.execute("""
                INSERT INTO portal_customer_group(chat_id, wechat_id, customer_id, active, after_message)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(chat_id, wechat_id) DO UPDATE SET
                    customer_id=excluded.customer_id, active=1, after_message=excluded.after_message
            """, (room["id"], key, customer, cutoff))

    def create(self, name, username, password, groups):
        name, username = label(name, "客户名称", 100), _username(username)
        if not groups:
            raise RuleError("至少选择一个微信群")
        salt, verifier = _password_fields(password)
        with self.ledger.connect(write=True) as db:
            if db.execute("SELECT 1 FROM portal_customer WHERE username=?", (username,)).fetchone():
                raise RuleError("该登录账号已存在")
            customer = db.execute("""
                INSERT INTO portal_customer(username, name, salt, verifier) VALUES (?, ?, ?, ?)
            """, (username, name, salt, verifier)).lastrowid
            self._set_groups(db, customer, groups)
        return {"id": customer}

    def update(self, customer, revision, *, name=None, groups=None, enabled=None, password=None):
        if enabled is not None and type(enabled) is not bool:
            raise RuleError("账号状态无效")
        if name is not None:
            name = label(name, "客户名称", 100)
        salt, verifier = _password_fields(password) if password is not None else (None, None)
        with self.ledger.connect(write=True) as db:
            result = db.execute("""
                UPDATE portal_customer SET name=COALESCE(?, name), enabled=COALESCE(?, enabled),
                salt=COALESCE(?, salt), verifier=COALESCE(?, verifier), revision=revision+1
                WHERE id=? AND revision=?
            """, (name, enabled, salt, verifier, customer, revision))
            if not result.rowcount:
                raise RuleError("客户已变更，请刷新列表后重试")
            if groups is not None:
                self._set_groups(db, customer, groups)
        return {"id": customer}
