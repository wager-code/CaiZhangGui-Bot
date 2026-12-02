"""Read-only views and scoped access codes for the shared SixCount ledger."""

import hashlib
import json
import re
import secrets
from dataclasses import dataclass

from engine import RuleError, dec, fmt, settle
from sixcount_customers import BOUND_GROUPS, CustomerGrant, CustomerSessionChanged, active_customer
from sixcount_ledger import REGIONS, _number_risk, label, now


ROLES = {"owner": "经营者", "operator": "代理", "customer": "客户", "recipient": "接手人"}
RISK_ROLES = frozenset({"owner", "operator"})
PAGE_SIZE = 50
CODE = re.compile(r"[A-Za-z0-9_-]{43}\Z")


@dataclass(frozen=True)
class Grant:
    id: int
    name: str
    role: str
    chat_id: int | None
    subject: str | None

    def profile(self):
        return {"id": str(self.id), "name": self.name, "role": self.role, "role_name": ROLES[self.role]}


class AccessAccounts:
    def __init__(self, ledger):
        self.ledger = ledger

    @staticmethod
    def valid_code(code):
        return isinstance(code, str) and CODE.fullmatch(code) is not None

    @staticmethod
    def _hash(code):
        return hashlib.sha256(code.encode("ascii")).hexdigest()

    def create(self, name, role, chat_id=None, subject=None):
        name = label(name, "账号名称", 100)
        if not isinstance(role, str) or role not in ROLES:
            raise RuleError("请选择有效角色")
        if chat_id is not None and (type(chat_id) is not int or chat_id < 1):
            raise RuleError("会话编号无效")
        has_chat = role in ("operator", "customer")
        has_subject = role in ("customer", "recipient")
        if has_chat != (chat_id is not None) or has_subject != (subject is not None):
            raise RuleError("当前角色的授权范围无效")
        if has_subject:
            subject = label(subject, "授权对象", 120)
        code = secrets.token_urlsafe(32)
        with self.ledger.connect(write=True) as db:
            if has_chat and not db.execute("SELECT 1 FROM chat WHERE id=?", (chat_id,)).fetchone():
                raise RuleError("授权会话不存在")
            if role == "customer" and not db.execute("""SELECT 1 FROM message
                WHERE chat_id=? AND sender_key=? LIMIT 1""", (chat_id, subject)).fetchone():
                raise RuleError("该会话中没有对应的发送人")
            if role == "recipient" and not db.execute("""SELECT 1 FROM outgoing_transfer
                WHERE recipient=? LIMIT 1""", (subject,)).fetchone():
                raise RuleError("账本中没有该接手人")
            account = db.execute("""INSERT INTO portal_account(name, role, code_hash, chat_id, subject, created_at)
                VALUES (?, ?, ?, ?, ?, ?)""", (name, role, self._hash(code), chat_id, subject, now())).lastrowid
        return {"id": account, "code": code}

    def revoke(self, account):
        with self.ledger.connect(write=True) as db:
            result = db.execute("""UPDATE portal_account SET revoked_at=COALESCE(revoked_at, ?) WHERE id=?""",
                                (now(), account))
            if not result.rowcount:
                raise RuleError("账号不存在")

    def list(self):
        with self.ledger.connect() as db:
            return [dict(row) for row in db.execute("""SELECT a.id, a.name, a.role, a.chat_id, c.name AS chat,
                a.subject, a.created_at, a.revoked_at FROM portal_account a LEFT JOIN chat c ON c.id=a.chat_id
                ORDER BY a.id DESC""")]

    def subjects(self, role, chat_id=None):
        with self.ledger.connect() as db:
            if role == "recipient":
                return [{"id": row[0], "name": row[0]} for row in db.execute(
                    "SELECT DISTINCT recipient FROM outgoing_transfer ORDER BY recipient")]
            if role == "customer" and chat_id is not None:
                return [dict(row) for row in db.execute("""SELECT m.sender_key AS id, m.sender AS name FROM message m
                    JOIN (SELECT MAX(id) AS latest FROM message WHERE chat_id=? GROUP BY sender_key) s ON s.latest=m.id
                    ORDER BY m.sender, m.sender_key""", (chat_id,))]
        return []

    def authenticate(self, code):
        return self._grant("code_hash", self._hash(code)) if self.valid_code(code) else None

    def active(self, account):
        return self._grant("id", account)

    def _grant(self, field, value):
        with self.ledger.connect() as db:
            row = db.execute(f"""SELECT id, name, role, chat_id, subject FROM portal_account
                WHERE revoked_at IS NULL AND {field}=?""", (value,)).fetchone()
        return Grant(*row) if row is not None else None


def _periods(db, grant):
    selection = "SELECT p.id, p.region, p.issue, p.open, d.numbers FROM period p LEFT JOIN draw d ON d.period_id=p.id"
    if grant.role == "recipient":
        sql = selection + """ WHERE EXISTS (
            SELECT 1 FROM entry s JOIN outgoing_transfer t ON t.entry_id=s.id
            WHERE s.period_id=p.id AND t.recipient=?)"""
        params = (grant.subject,)
    elif grant.chat_id is not None:
        sql = selection + """ WHERE EXISTS (
            SELECT 1 FROM entry s JOIN message m ON m.id=s.message_id
            WHERE s.period_id=p.id AND m.chat_id=? AND (? IS NULL OR m.sender_key=?))"""
        params = (grant.chat_id, grant.subject, grant.subject)
    else:
        sql, params = selection, ()
    return db.execute(sql + " ORDER BY p.open DESC, p.id DESC", params).fetchall()


def _scope(rows, period_id):
    if period_id is None:
        return next(iter(rows), None)
    selected = next((row for row in rows if row["id"] == period_id), None)
    if selected is None:
        raise RuleError("当前账号找不到该期号")
    return selected


def _period_label(row):
    return {"id": row["id"], "region": REGIONS[row["region"]], "issue": row["issue"]}


def _recipient_view(ledger, grant, period):
    data = ledger.recipient_workspace(period["id"], grant.subject)
    statement = data["statement"]
    summary = {field: statement[field] for field in (
        "principal", "estimated_rebate", "payout", "due", "paid", "received", "outstanding")}
    summary["transfers"] = [{field: transfer[field] for field in ("id", "created_at", "voided_at", "lines")}
                            for transfer in statement["transfers"]]
    summary["payments"] = [{field: payment[field] for field in (
        "id", "direction", "amount", "created_at", "voided_at")} for payment in statement["payments"]]
    return {"numbers": data["numbers"], "statement": summary}


def _order_view(entries, numbers, include_risk, query, before):
    orders, visible = [], []
    total = dec(0)
    exact = re.fullmatch(r"#([0-9]{1,18})", query)
    for row in entries:
        if row["status"] == "posted":
            total += dec(row["amount"])
            orders.append({"id": row["id"], "items": json.loads(row["items"]), "snapshot": json.loads(row["config"]),
                           "client_id": (row["chat_id"], row["sender_key"]), "client_name": row["sender"]})
        if before is not None and row["id"] >= before:
            continue
        if exact and row["message_id"] != int(exact[1]):
            continue
        if query and not exact and not any(query.casefold() in (row[key] or "").casefold()
                                          for key in ("body", "corrected", "sender")):
            continue
        if len(visible) <= PAGE_SIZE:
            visible.append({key: row[key] for key in (
                "id", "message_id", "chat", "sender", "body", "corrected", "status", "amount", "received_at")})
    results = settle(orders, numbers) if numbers is not None else None
    return {
        "numbers": numbers, "total": fmt(total), "count": len(orders),
        "settlement": results["total"] if results is not None else None,
        "risk": _number_risk(orders) if include_risk else None, "orders": visible[:PAGE_SIZE],
        "next_before": visible[PAGE_SIZE - 1]["id"] if len(visible) > PAGE_SIZE else None,
    }


def _customer_workspace(db, grant, period_id, query, before, chat):
    if not active_customer(db, grant.account, grant.revision):
        raise CustomerSessionChanged("账号权限已变更，请重新登录")
    groups = [dict(row) for row in db.execute(
        f"SELECT c.id, c.name {BOUND_GROUPS} ORDER BY c.name, c.id", (grant.account,))]
    if chat is not None and all(group["id"] != chat for group in groups):
        raise RuleError("当前账号找不到该群")
    scope = """
        FROM entry e JOIN message m ON m.id=e.message_id JOIN chat c ON c.id=m.chat_id
        JOIN portal_customer_group g ON g.chat_id=c.id AND g.wechat_id=c.wechat_id
        WHERE g.customer_id=? AND g.active=1 AND c.kind='group'
        AND m.id>g.after_message AND (? IS NULL OR c.id=?)
    """
    params = grant.account, chat, chat
    periods = db.execute(f"""
        SELECT p.id, p.region, p.issue, p.open, d.numbers FROM period p LEFT JOIN draw d ON d.period_id=p.id
        WHERE EXISTS (SELECT 1 {scope} AND e.period_id=p.id) ORDER BY p.open DESC, p.id DESC
    """, (grant.account, None, None)).fetchall()
    period = _scope(periods, period_id)
    result = {"profile": grant.profile(), "groups": groups, "group": chat,
              "periods": [_period_label(row) for row in periods],
              "period": _period_label(period) if period else None, "workspace": None}
    if period is not None:
        rows = db.execute(f"""
            SELECT e.id, m.id AS message_id, e.amount, e.items, e.config, m.chat_id, c.name AS chat,
                   m.sender_key, m.sender, m.body, m.corrected, m.status, m.received_at
            {scope} AND e.period_id=? ORDER BY e.id DESC
        """, (*params, period["id"])).fetchall()
        numbers = json.loads(period["numbers"]) if period["numbers"] is not None else None
        result["workspace"] = _order_view(rows, numbers, False, query, before)
    return result


def account_workspace(ledger, grant, period_id=None, query="", before=None, *, chat=None):
    query = label(query, "查询内容", 100, optional=True)
    with ledger.connect() as db:
        if isinstance(grant, CustomerGrant):
            return _customer_workspace(db, grant, period_id, query, before, chat)
        if chat is not None:
            raise RuleError("当前账号不支持选择群")
        allowed = _periods(db, grant)
        period = _scope(allowed, period_id)
        result = {"profile": grant.profile(), "periods": [_period_label(row) for row in allowed],
                  "period": _period_label(period) if period else None, "workspace": None}
        if period is None:
            return result
        if grant.role != "recipient":
            rows = db.execute("""SELECT e.id, m.id AS message_id, e.amount, e.items, e.config,
                m.chat_id, c.name AS chat, m.sender_key, m.sender, m.body, m.corrected, m.status, m.received_at
                FROM entry e JOIN message m ON m.id=e.message_id JOIN chat c ON c.id=m.chat_id
                WHERE e.period_id=? AND (? IS NULL OR m.chat_id=?) AND (? IS NULL OR m.sender_key=?)
                ORDER BY e.id DESC""", (period["id"], grant.chat_id, grant.chat_id, grant.subject, grant.subject)).fetchall()
    if grant.role == "recipient":
        result["workspace"] = _recipient_view(ledger, grant, period)
    else:
        numbers = json.loads(period["numbers"]) if period["numbers"] is not None else None
        result["workspace"] = _order_view(rows, numbers, grant.role in RISK_ROLES, query, before)
    return result


def account_scenario(ledger, grant, period_id, numbers):
    if grant.role not in RISK_ROLES:
        raise RuleError("当前账号没有风险试算权限")
    with ledger.connect() as db:
        _scope(_periods(db, grant), period_id)
    return ledger.scenario_risk(period_id, grant.chat_id, numbers)
