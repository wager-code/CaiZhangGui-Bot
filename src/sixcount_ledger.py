"""Local SQLite ledger shared by the dashboard and desktop connector."""

import hashlib
import json
import re
import sqlite3
import sys
from contextlib import contextmanager
from decimal import localcontext
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from engine import (
    ReviewRequired, RuleError, dec, fmt, load_catalog, new_ledger_config, refund_round, settle,
    validate_config, validate_draw, wave, with_added_play_defaults, zodiac,
)
from sixcount_rates import RATE_COMMAND, apply_rates, rate_sheet, read_rate_sheet
from sixcount_commands import (ALIAS_COMMAND, ALIAS_TARGETS, LOOKUP_COMMANDS, LOOKUP_IMAGE,
                               alias_definition, alias_token, canonical_command)
from sixcount_import import IMPORT_LABELS, MAX_FORWARD_ITEMS
from sixcount_scenario import simulate
from sixcount_shared_knowledge import approved_order
from sixcount_transfer import allocate_transfers, payment_amount, recipient_statement, transfer_request
from sixcount_policy import (
    RATE_TABLE, STANDARD_ODDS, apply_default_payouts, prepare_order_text, rate_rows, validate_order_plays,
    validate_rate_keys,
)
from tools.recognize import recognize

ROOT = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
REGIONS = {"Macau": "新澳", "OldMacau": "老澳", "HK": "香港"}
LOCAL_DRAW_TIME = timezone(timedelta(hours=8))
DEFAULT_DB = ROOT / "local" / "sixcount.sqlite3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS chat (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
    region TEXT NOT NULL, enabled INTEGER NOT NULL, wechat_id TEXT UNIQUE,
    reply INTEGER NOT NULL, operator_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_command_alias (
    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL REFERENCES chat(id) ON DELETE CASCADE,
    alias TEXT NOT NULL, command TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
    UNIQUE(chat_id, alias)
);
CREATE TABLE IF NOT EXISTS portal_account (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('owner','operator','customer','recipient')),
    code_hash TEXT NOT NULL UNIQUE,
    chat_id INTEGER REFERENCES chat(id),
    subject TEXT,
    created_at TEXT NOT NULL,
    revoked_at TEXT,
    CHECK((role='owner' AND chat_id IS NULL AND subject IS NULL)
       OR (role='operator' AND chat_id IS NOT NULL AND subject IS NULL)
       OR (role='customer' AND chat_id IS NOT NULL AND subject IS NOT NULL)
       OR (role='recipient' AND chat_id IS NULL AND subject IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS portal_customer (
    id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    salt BLOB NOT NULL, verifier BLOB NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS portal_customer_group (
    chat_id INTEGER NOT NULL REFERENCES chat(id), wechat_id TEXT NOT NULL,
    customer_id INTEGER NOT NULL REFERENCES portal_customer(id), active INTEGER NOT NULL,
    after_message INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, wechat_id)
);
CREATE INDEX IF NOT EXISTS portal_groups_by_customer
    ON portal_customer_group(customer_id, active);
CREATE TABLE IF NOT EXISTS desktop_account (
    username TEXT PRIMARY KEY, robot TEXT NOT NULL, salt BLOB NOT NULL, verifier BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS desktop_account_group (
    username TEXT NOT NULL REFERENCES desktop_account(username), chat_id INTEGER NOT NULL REFERENCES chat(id),
    wechat_id TEXT NOT NULL UNIQUE, PRIMARY KEY(username, chat_id)
);
CREATE TABLE IF NOT EXISTS period (
    id INTEGER PRIMARY KEY, region TEXT NOT NULL, issue TEXT NOT NULL,
    draw_date TEXT, open INTEGER NOT NULL, UNIQUE (region, issue)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_period ON period (region) WHERE open = 1;
CREATE TABLE IF NOT EXISTS period_opening (
    period_id INTEGER PRIMARY KEY REFERENCES period(id), opened_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS period_cutoff (
    period_id INTEGER PRIMARY KEY REFERENCES period(id), cutoff_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS message (
    id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL REFERENCES chat(id),
    source_id TEXT NOT NULL, sender TEXT NOT NULL, sender_key TEXT NOT NULL, body TEXT NOT NULL,
    corrected TEXT, received_at TEXT NOT NULL, status TEXT NOT NULL,
    reason TEXT, receipt TEXT, default_region TEXT NOT NULL, period_context TEXT NOT NULL, UNIQUE (chat_id, source_id)
);
CREATE TABLE IF NOT EXISTS message_shared_knowledge (
    message_id INTEGER PRIMARY KEY REFERENCES message(id),
    revision INTEGER NOT NULL, normalized TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS message_import (
    message_id INTEGER PRIMARY KEY REFERENCES message(id),
    kind TEXT NOT NULL, source_label TEXT NOT NULL, source_stamp TEXT NOT NULL,
    item_path TEXT NOT NULL, source_title TEXT NOT NULL,
    filename TEXT, sha256 TEXT, reader TEXT, transcript TEXT
);
CREATE TABLE IF NOT EXISTS message_import_batch (
    chat_id INTEGER NOT NULL REFERENCES chat(id), source_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
    PRIMARY KEY (chat_id, source_id)
);
CREATE TABLE IF NOT EXISTS message_import_action (
    id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL REFERENCES message_import(message_id),
    action TEXT NOT NULL CHECK(action IN ('ignore','restore')), reason TEXT NOT NULL, changed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS import_actions_by_message ON message_import_action(message_id, id);
CREATE TABLE IF NOT EXISTS entry (
    id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL REFERENCES message(id),
    period_id INTEGER NOT NULL REFERENCES period(id), amount TEXT NOT NULL,
    items TEXT NOT NULL, config TEXT NOT NULL, UNIQUE (message_id, period_id)
);
CREATE TABLE IF NOT EXISTS order_change (
    message_id INTEGER NOT NULL REFERENCES message(id), revision INTEGER NOT NULL,
    action TEXT NOT NULL, reason TEXT NOT NULL, changed_at TEXT NOT NULL,
    before_order TEXT NOT NULL, after_order TEXT,
    PRIMARY KEY (message_id, revision)
);
CREATE TABLE IF NOT EXISTS outgoing_transfer (
    id INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, request TEXT NOT NULL,
    entry_id INTEGER NOT NULL REFERENCES entry(id), revision INTEGER NOT NULL,
    recipient TEXT NOT NULL, created_at TEXT NOT NULL, voided_at TEXT, void_reason TEXT
);
CREATE INDEX IF NOT EXISTS transfer_by_entry ON outgoing_transfer(entry_id, id);
CREATE TABLE IF NOT EXISTS outgoing_transfer_line (
    transfer_id INTEGER NOT NULL REFERENCES outgoing_transfer(id), position INTEGER NOT NULL,
    amount TEXT NOT NULL, item TEXT NOT NULL, basis TEXT NOT NULL,
    PRIMARY KEY (transfer_id, position)
);
CREATE TABLE IF NOT EXISTS recipient_cash (
    id INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
    period_id INTEGER NOT NULL REFERENCES period(id), recipient TEXT NOT NULL,
    direction TEXT NOT NULL CHECK(direction IN ('paid', 'received')),
    amount TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL,
    voided_at TEXT, void_reason TEXT
);
CREATE INDEX IF NOT EXISTS recipient_cash_by_period ON recipient_cash(period_id, recipient, id);
CREATE TABLE IF NOT EXISTS draw (
    period_id INTEGER PRIMARY KEY REFERENCES period(id), numbers TEXT NOT NULL,
    draw_date TEXT NOT NULL, source TEXT NOT NULL, recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS draw_check (
    period_id INTEGER PRIMARY KEY REFERENCES period(id), checked_at TEXT NOT NULL, problem TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS draw_collection (
    period_id INTEGER PRIMARY KEY REFERENCES period(id), attempt TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('checking','failed','ready')),
    checked_at TEXT NOT NULL, source TEXT NOT NULL, problem TEXT,
    draw_date TEXT, numbers TEXT
);
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK (id = 1), config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chat_rate (
    chat_id INTEGER PRIMARY KEY REFERENCES chat(id), editor_id TEXT NOT NULL,
    rates TEXT, updated_at TEXT, updated_by TEXT
);
CREATE TABLE IF NOT EXISTS command_receipt (
    chat_id INTEGER NOT NULL REFERENCES chat(id), source_id TEXT NOT NULL, PRIMARY KEY (chat_id, source_id)
);
CREATE TABLE IF NOT EXISTS wechat_reply (
    id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL REFERENCES chat(id), source_id TEXT NOT NULL,
    account_id TEXT NOT NULL, wechat_id TEXT NOT NULL, chat_name TEXT NOT NULL,
    operator_id TEXT, message_id INTEGER REFERENCES message(id), period_id INTEGER REFERENCES period(id),
    kind TEXT NOT NULL, content TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
    UNIQUE (chat_id, source_id)
);
CREATE INDEX IF NOT EXISTS pending_wechat_reply ON wechat_reply (account_id, state, chat_name, id);
CREATE INDEX IF NOT EXISTS wechat_reply_by_chat ON wechat_reply (chat_id, state, id);
CREATE INDEX IF NOT EXISTS message_by_chat ON message (chat_id, id DESC);
CREATE TABLE IF NOT EXISTS wechat_reply_progress (
    reply_id INTEGER PRIMARY KEY REFERENCES wechat_reply(id),
    attempt INTEGER NOT NULL, changed_at TEXT, problem TEXT
);
CREATE TABLE IF NOT EXISTS worker_reply_delivery (
    request_id TEXT PRIMARY KEY, reply_id INTEGER NOT NULL REFERENCES wechat_reply(id),
    attempt INTEGER NOT NULL, payload TEXT, prepared INTEGER NOT NULL DEFAULT 0, result TEXT,
    UNIQUE (reply_id, attempt)
);
CREATE TRIGGER IF NOT EXISTS worker_reply_clear_payload AFTER UPDATE OF state ON wechat_reply
WHEN NEW.state<>'sending' AND NEW.state<>OLD.state
BEGIN
    UPDATE worker_reply_delivery SET payload=NULL WHERE reply_id=NEW.id AND payload IS NOT NULL;
END;
CREATE TABLE IF NOT EXISTS wechat_reply_action (
    id INTEGER PRIMARY KEY, reply_id INTEGER NOT NULL REFERENCES wechat_reply(id),
    action TEXT NOT NULL, previous TEXT NOT NULL, current TEXT NOT NULL,
    reason TEXT NOT NULL, changed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS wechat_reply_action_by_reply ON wechat_reply_action (reply_id, id DESC);
CREATE TRIGGER IF NOT EXISTS wechat_reply_progress_on_insert AFTER INSERT ON wechat_reply
BEGIN
    INSERT INTO wechat_reply_progress VALUES (NEW.id, 0, strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL);
END;
CREATE TRIGGER IF NOT EXISTS wechat_reply_progress_on_state AFTER UPDATE OF state ON wechat_reply
WHEN NEW.state<>OLD.state
BEGIN
    INSERT INTO wechat_reply_progress VALUES
        (NEW.id, NEW.state='sending', strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL)
    ON CONFLICT(reply_id) DO UPDATE SET attempt=attempt+(NEW.state='sending'),
        changed_at=excluded.changed_at, problem=NULL;
END;
CREATE TABLE IF NOT EXISTS wechat_cursor (
    account_id TEXT NOT NULL, chat_id INTEGER NOT NULL REFERENCES chat(id),
    wechat_id TEXT NOT NULL, sort_seq INTEGER NOT NULL, started_at INTEGER NOT NULL,
    PRIMARY KEY (account_id, chat_id)
);
"""

REPLY_RECEIPTS = {"queued": "回执待发送", "sending": "回执待核对",
                  "sent": "回执已确认", "unknown": "回执待核对", "cancelled": "回执已取消"}
ORDER_REPLY_PREFIX = "收单 + "
MISSING_AMOUNT_CLARIFICATION = "这条暂未收单。请补充每个号码的金额后重发。"
ORDER_CLARIFICATION = "这条暂未收单。请核对号码和金额后重发。"
IMAGE_CLARIFICATION = "这张图片暂未收单。请重发清晰图片或发文字。"
REPLY_SCOPE = """c.enabled=1 AND c.reply=1 AND c.name=r.chat_name AND c.wechat_id=r.wechat_id
    AND (r.operator_id IS NULL OR r.operator_id=CASE WHEN r.kind='rate' THEN g.editor_id ELSE c.operator_id END)"""
REPLY_STATES = frozenset(REPLY_RECEIPTS)
REVIEW_REPLY_ACTIONS = {"confirm": "sent", "retry": "queued", "cancel": "cancelled"}
IMPORT_REVISION = "COALESCE((SELECT MAX(a.id) FROM message_import_action a WHERE a.message_id=m.id), 0)"
ORDER_LOOKUP_COLUMNS = f"""m.id, m.chat_id, c.name, m.sender, m.body, m.corrected, m.received_at, m.status, m.reason,
    m.receipt, i.kind AS import_kind, i.source_label, i.source_stamp, i.source_title, i.item_path, i.filename,
    i.sha256, i.reader, i.transcript, {IMPORT_REVISION} AS import_revision"""
WORKSPACE_PAGE_SIZE = 50


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _import_fingerprint(sender_key, items, attachment):
    return hashlib.sha256(dumps([sender_key, items, (attachment or {}).get("sha256")]).encode("utf-8")).hexdigest()


def label(value, field, limit=120, optional=False):
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise RuleError(f"{field}格式无效（最多 {limit} 字）")
    value = value.strip()
    if not value and not optional:
        raise RuleError(f"请填写{field}")
    return value


def region_key(value):
    if not isinstance(value, str) or value not in REGIONS:
        raise RuleError("请选择有效地区")
    return value


def issue_key(value):
    value = label(value, "期号", 48)
    if not re.fullmatch(r"[\w./-]+", value):
        raise RuleError("期号只能包含字母、数字、点、下划线、斜杠或连字符")
    return value


def hong_kong_issue(issue):
    match = re.fullmatch(r"(20[0-9]{2}|[0-9]{2})/?([0-9]{3})", issue)
    if match and int(match[2]) != 0:
        return f"20{match[1][-2:]}", int(match[2])
    return None


def date_key(value):
    value = label(value, "开奖日期", 10)
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise RuleError("开奖日期须使用 YYYY-MM-DD 格式") from exc


def cutoff_timestamp(value, checked_at):
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", value):
        raise RuleError("请输入北京时间的截止日期和时间")
    try:
        cutoff_at = int(datetime.fromisoformat(value).replace(tzinfo=LOCAL_DRAW_TIME).timestamp())
    except (ValueError, OSError, OverflowError) as exc:
        raise RuleError("请输入有效的截止日期和时间") from exc
    if cutoff_at <= checked_at:
        raise RuleError("截止时间须晚于当前时间")
    return cutoff_at


def _close_due_periods(db, checked_at):
    db.execute("""UPDATE period SET open=0 WHERE open=1 AND id IN
        (SELECT period_id FROM period_cutoff WHERE cutoff_at<=?)""", (checked_at,))


def _checked_order(body):
    if not isinstance(body, str) or not body.strip() or len(body) > 20000:
        raise RuleError("消息正文须为 1 至 20000 字")
    return body


def _period_context(db, source_time):
    return {row["region"]: row["id"] for row in db.execute("""SELECT p.region, p.id FROM period p
        LEFT JOIN period_opening s ON s.period_id=p.id
        WHERE p.open=1 AND (? IS NULL OR COALESCE(s.opened_at, 0) <= ?)""", (source_time, source_time))}


class Ledger:
    def __init__(self, path=DEFAULT_DB, *, simulated_order_retry=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.catalog = load_catalog(ROOT)
        # Local fixtures can supply (normalized text, missing amount) without network I/O.
        self.simulated_order_retry = simulated_order_retry
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    def _config(self, db, chat_id=None):
        row = db.execute("SELECT config FROM settings WHERE id = 1").fetchone()
        config = (with_added_play_defaults(json.loads(row["config"])) if row
                  else apply_default_payouts(new_ledger_config(self.catalog)))
        if row:
            config["parameter_source"] = "账本已保存的默认费率"
        if chat_id is not None:
            override = db.execute("SELECT rates FROM chat_rate WHERE chat_id=?", (chat_id,)).fetchone()
            if override and override["rates"] is not None:
                apply_rates(config, json.loads(override["rates"]))
                config["parameter_source"] = "本群费率"
        standard = config["params"]["std"]
        odds = fmt(standard["odds"])
        standard["odds"] = odds if odds in STANDARD_ODDS else STANDARD_ODDS[0]
        return config

    def update_rates(self, rates, cycle=None):
        validate_rate_keys(rates)
        with self.connect(write=True) as db:
            config = self._config(db)
            apply_rates(config, rates)
            if cycle is not None:
                if not isinstance(cycle, str):
                    raise RuleError("生肖顺序格式无效")
                config.update(zodiac_cycle=list(cycle.strip()), map_name="自定义生肖表")
            config["parameter_source"] = "SixCount 自定义配置"
            config = validate_config(config, self.catalog)
            db.execute("INSERT OR REPLACE INTO settings VALUES (1, ?)", (dumps(config),))

    def save_chat(self, name, kind, region, enabled=False, wechat_id="", reply=False, operator_id="", chat_id=None,
                  *, rate_editor_id=None):
        if kind not in ("group", "friend"):
            raise RuleError("请选择群聊或好友")
        if type(enabled) is not bool or type(reply) is not bool:
            raise RuleError("会话开关格式无效")
        name = label(name, "会话名称", 100)
        wechat_id = label(wechat_id, "微信会话标识", optional=True)
        if wechat_id and wechat_id.endswith("@chatroom") != (kind == "group"):
            raise RuleError("微信会话标识与会话类型不一致")
        operator_id = label(operator_id, "查询人微信标识", optional=True)
        if rate_editor_id is not None:
            rate_editor_id = label(rate_editor_id, "费率代理微信标识", optional=True)
            if kind != "group" and rate_editor_id:
                raise RuleError("费率代理只能配置在群聊")
        with self.connect(write=True) as db:
            values = (name, kind, region_key(region), enabled, wechat_id or None, reply, operator_id)
            try:
                if chat_id is None:
                    chat_id = db.execute("INSERT INTO chat VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)", values).lastrowid
                else:
                    previous = db.execute("SELECT * FROM chat WHERE id = ?", (chat_id,)).fetchone()
                    if previous is None:
                        raise RuleError("会话不存在")
                    rebound = previous["kind"] != kind or (previous["wechat_id"] and previous["wechat_id"] != wechat_id)
                    occupied = db.execute("SELECT 1 FROM message WHERE chat_id = ? LIMIT 1", (chat_id,)).fetchone()
                    if occupied and rebound:
                        raise RuleError("已有流水的会话不能改绑其他微信会话，请新建一项")
                    db.execute("""UPDATE chat SET name=?, kind=?, region=?, enabled=?, wechat_id=?, reply=?, operator_id=?
                        WHERE id=?""", (*values, chat_id))
                    if (previous["enabled"], previous["wechat_id"]) != (enabled, wechat_id or None):
                        db.execute("DELETE FROM wechat_cursor WHERE chat_id=?", (chat_id,))
                    if rebound:
                        db.execute("DELETE FROM chat_rate WHERE chat_id=?", (chat_id,))
                        db.execute("DELETE FROM chat_command_alias WHERE chat_id=?", (chat_id,))
                        db.execute("UPDATE portal_account SET revoked_at=? WHERE chat_id=? AND revoked_at IS NULL",
                                   (now(), chat_id))
                        db.execute("""UPDATE portal_customer SET revision=revision+1 WHERE id IN (
                            SELECT customer_id FROM portal_customer_group WHERE chat_id=? AND active=1)""", (chat_id,))
                        db.execute("UPDATE portal_customer_group SET active=0 WHERE chat_id=?", (chat_id,))
            except sqlite3.IntegrityError as exc:
                raise RuleError("该会话名称或微信标识已存在") from exc
            if rate_editor_id is not None and kind == "group":
                db.execute("""INSERT INTO chat_rate (chat_id,editor_id) VALUES (?,?)
                    ON CONFLICT(chat_id) DO UPDATE SET editor_id=excluded.editor_id""", (chat_id, rate_editor_id))
            return chat_id

    def live_chats(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM chat WHERE enabled=1 AND wechat_id IS NOT NULL ORDER BY id")]

    def chat_binding(self, chat_id, expected_id):
        with self.connect() as db:
            row = db.execute("""SELECT c.*, COALESCE(g.editor_id, '') AS rate_editor_id
                FROM chat c LEFT JOIN chat_rate g ON g.chat_id=c.id
                WHERE c.id=? AND c.enabled=1 AND c.wechat_id=?""", (chat_id, expected_id)).fetchone()
            return dict(row) if row else None

    def wechat_cursor(self, account_id, chat_id, wechat_id):
        with self.connect() as db:
            row = db.execute("""SELECT sort_seq, started_at FROM wechat_cursor
                WHERE account_id=? AND chat_id=? AND wechat_id=?""", (account_id, chat_id, wechat_id)).fetchone()
            return tuple(row) if row else None

    def start_wechat_cursor(self, account_id, chat_id, wechat_id, sort_seq, started_at):
        with self.connect(write=True) as db:
            db.execute("""INSERT OR IGNORE INTO wechat_cursor
                SELECT ?, id, wechat_id, ?, ? FROM chat WHERE id=? AND enabled=1 AND wechat_id=?""",
                (account_id, sort_seq, started_at, chat_id, wechat_id))
            row = db.execute("""SELECT sort_seq, started_at FROM wechat_cursor
                WHERE account_id=? AND chat_id=? AND wechat_id=?""", (account_id, chat_id, wechat_id)).fetchone()
            return tuple(row) if row else None

    def advance_wechat_cursor(self, account_id, chat_id, wechat_id, previous, sort_seq):
        with self.connect(write=True) as db:
            return bool(db.execute("""UPDATE wechat_cursor SET sort_seq=?
                WHERE account_id=? AND chat_id=? AND wechat_id=? AND sort_seq=? AND started_at=?""",
                (sort_seq, account_id, chat_id, wechat_id, *previous)).rowcount)

    def chat_command_aliases(self, chat_id):
        with self.connect() as db:
            chat = self._alias_group(db, chat_id)
            rows = db.execute("""SELECT id, alias, command, revision FROM chat_command_alias
                WHERE chat_id=? ORDER BY id""", (chat_id,))
            aliases = [dict(row) | {"command": canonical_command(row["command"])} for row in rows]
        return {"name": chat["name"], "wechat_id": chat["wechat_id"], "aliases": aliases, "commands": ALIAS_TARGETS}

    @staticmethod
    def _alias_group(db, chat_id):
        chat = db.execute("SELECT name, region, wechat_id FROM chat WHERE id=? AND kind='group'", (chat_id,)).fetchone()
        if chat is None:
            raise RuleError("群聊不存在")
        return chat

    def save_command_alias(self, chat_id, expected_id, alias, command, *, alias_id=None, revision=None):
        alias, command = alias_definition(alias, command)
        with self.connect(write=True) as db:
            chat = self._alias_group(db, chat_id)
            if chat["wechat_id"] != expected_id:
                raise RuleError("群绑定已变更，请重新打开")
            if re.search(r"\d|[各每][一二两三四五六七八九十百千万]", alias):
                try:
                    parsed = recognize(prepare_order_text(alias), self._config(db, chat_id), chat["region"])
                    for scope in parsed["scopes"]:
                        validate_order_plays(scope["items"])
                except RuleError:
                    pass
                else:
                    raise RuleError("该别名会与正常入账格式冲突")
            try:
                if alias_id is None:
                    db.execute("INSERT INTO chat_command_alias(chat_id,alias,command) VALUES (?,?,?)",
                               (chat_id, alias, command))
                elif not db.execute("""UPDATE chat_command_alias SET alias=?,command=?,revision=revision+1
                    WHERE id=? AND chat_id=? AND revision=?""", (alias, command, alias_id, chat_id, revision)).rowcount:
                    raise RuleError("该别名已被修改或删除，请重新打开")
            except sqlite3.IntegrityError as error:
                raise RuleError("本群已有相同别名") from error

    def delete_command_alias(self, chat_id, expected_id, alias_id, revision):
        with self.connect(write=True) as db:
            if self._alias_group(db, chat_id)["wechat_id"] != expected_id:
                raise RuleError("群绑定已变更，请重新打开")
            if not db.execute("DELETE FROM chat_command_alias WHERE id=? AND chat_id=? AND revision=?",
                              (alias_id, chat_id, revision)).rowcount:
                raise RuleError("该别名已被修改或删除，请重新打开")

    @staticmethod
    def _alias_target(db, chat_id, expected_id, alias):
        row = db.execute("""SELECT a.command FROM chat_command_alias a JOIN chat c ON c.id=a.chat_id
            WHERE a.chat_id=? AND c.wechat_id=? AND c.kind='group' AND c.enabled=1 AND a.alias=?""",
                         (chat_id, expected_id, alias)).fetchone()
        return canonical_command(row[0]) if row else None

    def route_wechat_alias(self, chat_id, expected_id, sender_key, source_id, account_id, text):
        match = ALIAS_COMMAND.fullmatch(text) if len(text) <= 48 else None
        if not match or not alias_token(match[1]):
            return False
        key = chat_id, source_id
        with self.connect() as db:
            if db.execute("SELECT 1 FROM command_receipt WHERE chat_id=? AND source_id=?", key).fetchone():
                return True
            target = self._alias_target(db, chat_id, expected_id, match[1])
        if target is None or (match[2] is not None and target not in LOOKUP_COMMANDS):
            return False
        with self.connect(write=True) as db:
            target = self._alias_target(db, chat_id, expected_id, match[1])
            if target is None or (match[2] is not None and target not in LOOKUP_COMMANDS):
                return False
            if db.execute("SELECT 1 FROM message WHERE chat_id=? AND source_id=?", key).fetchone():
                return True
            if account_id:
                if target == RATE_COMMAND:
                    self._queue_wechat_rate(db, chat_id, expected_id, sender_key, source_id, account_id, target)
                else:
                    lookup = target in LOOKUP_COMMANDS
                    command = (int(match[2]) if match[2] is not None else None) if lookup else target
                    self._queue_wechat_query(db, chat_id, expected_id, sender_key, source_id, account_id, command,
                                             lookup=lookup, image=target == LOOKUP_IMAGE)
            # A recognized command stays a command even after it is deleted or permission changes.
            db.execute("INSERT OR IGNORE INTO command_receipt VALUES (?, ?)", key)
        return True

    def queue_wechat_query(self, chat_id, expected_id, sender_key, source_id, account_id, command, *, lookup=False, image=False):
        with self.connect(write=True) as db:
            self._queue_wechat_query(db, chat_id, expected_id, sender_key, source_id, account_id, command,
                                     lookup=lookup, image=image)

    @staticmethod
    def _queue_wechat_query(db, chat_id, expected_id, sender_key, source_id, account_id, command, *, lookup=False, image=False):
        chat = db.execute("""SELECT * FROM chat WHERE id=? AND enabled=1 AND reply=1
            AND wechat_id=? AND operator_id=?""", (chat_id, expected_id, sender_key)).fetchone()
        if not chat or not db.execute("INSERT OR IGNORE INTO command_receipt VALUES (?, ?)", (chat_id, source_id)).rowcount:
            return
        period_id = None
        kind = "report"
        if lookup:
            message = db.execute("""SELECT id FROM message WHERE chat_id=? AND status<>'ignored' AND (? IS NULL OR id=?)
                ORDER BY id DESC LIMIT 1""", (chat_id, command, command)).fetchone()
            command = str(message["id"]) if message else ""
            kind = "lookup_image" if image else "lookup"
        else:
            period = db.execute("SELECT id FROM period WHERE region=? ORDER BY open DESC, id DESC LIMIT 1",
                                (chat["region"],)).fetchone()
            period_id = period["id"] if period else None
        db.execute("""INSERT INTO wechat_reply
            (chat_id, source_id, account_id, wechat_id, chat_name, operator_id, period_id, kind, content)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (chat_id, source_id, account_id, expected_id, chat["name"], sender_key, period_id, kind, command))

    def queue_wechat_rate(self, chat_id, expected_id, sender_key, source_id, account_id, text):
        with self.connect(write=True) as db:
            self._queue_wechat_rate(db, chat_id, expected_id, sender_key, source_id, account_id, text)

    def _queue_wechat_rate(self, db, chat_id, expected_id, sender_key, source_id, account_id, text):
        chat = db.execute("""SELECT c.name FROM chat c JOIN chat_rate g ON c.id=g.chat_id
            WHERE c.id=? AND c.enabled=1 AND c.reply=1 AND c.kind='group'
              AND c.wechat_id=? AND g.editor_id<>'' AND g.editor_id=?""", (chat_id, expected_id, sender_key)).fetchone()
        if not chat or not db.execute("INSERT OR IGNORE INTO command_receipt VALUES (?, ?)", (chat_id, source_id)).rowcount:
            return
        config = self._config(db, chat_id)
        if text == RATE_COMMAND:
            reply = rate_sheet(config, expected_id)
        else:
            try:
                rates = read_rate_sheet(text, config, expected_id)
                validate_rate_keys(rates)
                apply_rates(config, rates)
                validate_config(config, self.catalog)
            except RuleError as exc:
                reply = f"费率未保存 · {exc}"
            else:
                db.execute("UPDATE chat_rate SET rates=?, updated_at=?, updated_by=? WHERE chat_id=?",
                           (dumps(rates), now(), sender_key, chat_id))
                reply = "已保存费率"
        db.execute("""INSERT INTO wechat_reply
            (chat_id, source_id, account_id, wechat_id, chat_name, operator_id, kind, content)
            VALUES (?, ?, ?, ?, ?, ?, 'rate', ?)""",
            (chat_id, source_id, account_id, expected_id, chat["name"], sender_key, reply))

    def chat_rates(self, chat_id):
        with self.connect() as db:
            chat = db.execute("""SELECT c.name, g.rates IS NOT NULL AS has_override, g.updated_at
                FROM chat c LEFT JOIN chat_rate g ON g.chat_id=c.id
                WHERE c.id=? AND c.kind='group'""", (chat_id,)).fetchone()
            if chat is None:
                raise RuleError("群聊不存在")
            config = self._config(db, chat_id)
        return {
            "name": chat["name"],
            "source": "本群费率" if chat["has_override"] else "全局默认费率",
            "updated_at": chat["updated_at"],
            "rates": [{"id": key, "name": name, "odds": pair["odds"], "rebate": pair["rebate"]}
                      for key, name, pair in rate_rows(config)],
        }

    def has_wechat_replies(self, account_id):
        with self.connect() as db:
            return db.execute(f"""SELECT 1 FROM wechat_reply r JOIN chat c ON c.id=r.chat_id
                LEFT JOIN chat_rate g ON g.chat_id=c.id
                WHERE r.account_id=? AND r.state='queued' AND {REPLY_SCOPE} LIMIT 1""",
                (account_id,)).fetchone() is not None

    def wechat_reply_counts(self, account_id):
        with self.connect() as db:
            counts = dict(db.execute(f"""SELECT r.state, COUNT(*) FROM wechat_reply r JOIN chat c ON c.id=r.chat_id
                LEFT JOIN chat_rate g ON g.chat_id=c.id
                WHERE r.account_id=? AND r.state IN ('queued', 'sending', 'unknown')
                AND {REPLY_SCOPE} GROUP BY r.state""", (account_id,)))
        return counts.get("queued", 0), counts.get("unknown", 0) + counts.get("sending", 0)

    def claim_wechat_reply(self, account_id, chat_name=None, wechat_id=None, *, chat_id=None,
                           delivery_id=None, worker_chat_ids=None):
        if (chat_name is None) != (wechat_id is None):
            raise ValueError("reply chat name and identifier must be specified together")
        if delivery_id is not None and (chat_id is None or wechat_id is None):
            raise ValueError("remote delivery requires an exact chat binding")
        with self.connect(write=True) as db:
            if delivery_id is not None:
                previous = _worker_delivery(db, delivery_id)
                if previous is not None:
                    if (previous["account_id"], previous["chat_id"], previous["wechat_id"]) != (account_id, chat_id, wechat_id):
                        raise RuleError("领取标识已用于其他会话")
                    return _claimed_reply(previous) if _active_worker_delivery(previous) else None
                if worker_chat_ids is not None:
                    _retire_revoked_worker_replies(db, account_id, worker_chat_ids)
            row = db.execute(f"""SELECT r.*, COALESCE(progress.attempt, 0) AS attempt
                FROM wechat_reply r JOIN chat c ON c.id=r.chat_id
                LEFT JOIN chat_rate g ON g.chat_id=c.id
                LEFT JOIN wechat_reply_progress progress ON progress.reply_id=r.id
                WHERE r.account_id=? AND r.state='queued'
                AND (? IS NULL OR (r.chat_name=? AND r.wechat_id=?))
                AND (? IS NULL OR r.chat_id=?)
                AND {REPLY_SCOPE}
                AND NOT EXISTS (SELECT 1 FROM wechat_reply active WHERE active.account_id=r.account_id AND active.state='sending')
                ORDER BY r.id LIMIT 1""", (account_id, wechat_id, chat_name, wechat_id, chat_id, chat_id)).fetchone()
            if row is None:
                return None
            job = _claimed_reply(row)
            db.execute("UPDATE wechat_reply SET state='sending', content=? WHERE id=?", (job["content"], row["id"]))
            job["attempt"] += 1
            if row["message_id"] is not None:
                db.execute("UPDATE message SET receipt=? WHERE id=?", (REPLY_RECEIPTS["sending"], row["message_id"]))
            if delivery_id is not None:
                db.execute("INSERT INTO worker_reply_delivery(request_id, reply_id, attempt) VALUES (?, ?, ?)",
                           (delivery_id, row["id"], job["attempt"]))
            return job

    def save_worker_reply(self, delivery_id, payload):
        with self.connect(write=True) as db:
            delivery = _worker_delivery(db, delivery_id)
            if not _active_worker_delivery(delivery):
                return None
            if delivery["payload"] is not None:
                return delivery["payload"]
            db.execute("UPDATE worker_reply_delivery SET payload=?, prepared=1 WHERE request_id=?",
                       (payload, delivery_id))
            return payload

    def finish_worker_reply(self, account_id, chat_ids, delivery_id, state):
        if state not in ("queued", "sent", "unknown"):
            raise ValueError("invalid worker reply state")
        with self.connect(write=True) as db:
            delivery = _worker_delivery(db, delivery_id)
            if (delivery is None or delivery["account_id"] != account_id or delivery["chat_id"] not in chat_ids):
                return False
            if delivery["result"] == state:
                return True
            if (delivery["attempt"] != delivery["delivery_attempt"] or (state == "sent" and not delivery["prepared"])
                    or (delivery["result"] is not None and (delivery["result"], state) != ("unknown", "sent"))):
                return False
            previous = delivery["state"]
            if state == "sent" and previous == "queued" and delivery["result"] == "unknown":
                previous = "unknown"
            if previous == "sending" or (previous == "unknown" and state == "sent"):
                problem = "未能确认完整送达，请在原会话核对" if state == "unknown" else None
                if not _finish_reply(db, delivery, state, previous, problem):
                    return False
            elif (previous, state) != ("unknown", "unknown"):
                return False
            db.execute("UPDATE worker_reply_delivery SET result=? WHERE request_id=?", (state, delivery_id))
            return True

    def finish_wechat_reply(self, job, state, *, previous="sending", problem=None):
        if (state not in ("queued", "sent", "unknown")
                or (previous != "sending" and (previous, state) != ("unknown", "sent"))):
            raise ValueError("invalid reply state")
        with self.connect(write=True) as db:
            _finish_reply(db, job, state, previous, problem)

    def recover_wechat_replies(self, account_id):
        """A restarted sender cannot tell whether an interrupted send reached WeChat."""
        with self.connect(write=True) as db:
            recover_sending_wechat_replies(db, account_id, reason="上次发送因程序中断，结果待核对")

    def review_reply(self, reply_id, state, attempt, action, reason, checked):
        if (state not in ("unknown", "queued") or type(attempt) is not int or attempt < 0
                or not isinstance(action, str) or action not in REVIEW_REPLY_ACTIONS
                or (state == "queued" and action != "cancel")):
            raise RuleError("回执状态或操作无效，请刷新后核对")
        reason = label(reason, "操作原因", 240)
        if action == "retry" and checked is not True:
            raise RuleError("请先核实原会话没有收到这条回执的任何部分")
        target = REVIEW_REPLY_ACTIONS[action]
        with self.connect(write=True) as db:
            job = db.execute(f"""SELECT r.*, COALESCE(p.attempt, 0) AS attempt, ({REPLY_SCOPE}) AS eligible,
                m.status AS order_status FROM wechat_reply r JOIN chat c ON c.id=r.chat_id
                LEFT JOIN chat_rate g ON g.chat_id=c.id LEFT JOIN message m ON m.id=r.message_id
                LEFT JOIN wechat_reply_progress p ON p.reply_id=r.id WHERE r.id=?""", (reply_id,)).fetchone()
            if not job or job["state"] != state or job["attempt"] != attempt:
                raise RuleError("回执已变更，请刷新后核对")
            content = job["content"]
            if action == "retry":
                if not job["eligible"] or (job["message_id"] is not None and job["order_status"] != "posted"):
                    raise RuleError("会话、权限或订单状态已经变更，无法重发该回执")
                if job["message_id"] is not None:
                    amounts = db.execute("SELECT amount FROM entry WHERE message_id=?", (job["message_id"],))
                    content = _order_reply(job["message_id"], fmt(sum(dec(row["amount"]) for row in amounts)))
            db.execute("UPDATE wechat_reply SET state=?, content=? WHERE id=?", (target, content, reply_id))
            _order_receipt_state(db, job["message_id"], target)
            db.execute("""INSERT INTO wechat_reply_action(reply_id, action, previous, current, reason, changed_at)
                VALUES (?, ?, ?, ?, ?, ?)""", (reply_id, action, state, target, reason, now()))
        return {"id": reply_id, "state": target}

    def reply_workspace(self, *, chat_id=None, state="pending", before=None):
        if state not in REPLY_STATES | {"pending", "all"}:
            raise RuleError("回执筛选值无效")
        with self.connect() as db:
            chats = [dict(row) for row in db.execute("""SELECT c.id, c.name, c.wechat_id, c.enabled, c.reply,
                (SELECT m.received_at FROM message m WHERE m.chat_id=c.id AND m.source_id LIKE 'wechat:%'
                 AND m.status='posted' ORDER BY m.id DESC LIMIT 1) AS last_recorded
                FROM chat c ORDER BY c.enabled DESC, c.name, c.id""")]
            totals = db.execute("""SELECT chat_id, state, COUNT(*) AS count FROM wechat_reply
                WHERE state IN ('queued','sending','unknown') GROUP BY chat_id,state""").fetchall()
            rows = db.execute(f"""SELECT r.id, r.chat_id, r.chat_name, r.kind, r.content, r.state, r.message_id,
                COALESCE(p.attempt, 0) AS attempt, COALESCE(p.changed_at, m.received_at) AS changed_at,
                p.problem, ({REPLY_SCOPE}) AS eligible
                FROM wechat_reply r JOIN chat c ON c.id=r.chat_id LEFT JOIN chat_rate g ON g.chat_id=c.id
                LEFT JOIN message m ON m.id=r.message_id LEFT JOIN wechat_reply_progress p ON p.reply_id=r.id
                WHERE (? IS NULL OR r.chat_id=?) AND (? IS NULL OR r.id<?)
                AND (?='all' OR r.state=? OR (?='pending' AND r.state IN ('queued','sending','unknown')))
                ORDER BY r.id DESC LIMIT ?""",
                (chat_id, chat_id, before, before, state, state, state, WORKSPACE_PAGE_SIZE + 1)).fetchall()
            jobs, next_before = _workspace_page(rows)
            if jobs:
                ids = [job["id"] for job in jobs]
                audit = db.execute(f"""SELECT reply_id, action, previous, current, reason, changed_at
                    FROM wechat_reply_action WHERE reply_id IN ({','.join('?' for _ in ids)})
                    ORDER BY id DESC""", ids)
                by_reply = {job["id"]: job for job in jobs}
                for row in audit:
                    by_reply[row["reply_id"]].setdefault("actions", []).append(dict(row))
        counts = {chat["id"]: {} for chat in chats}
        for row in totals:
            counts[row["chat_id"]][row["state"]] = row["count"]
        for chat in chats:
            chat["counts"] = counts[chat["id"]]
        return {"chats": chats, "replies": jobs, "next_before": next_before}

    def lookup_order(self, chat_id, message_id, *, include_items=False):
        with self.connect() as db:
            row = db.execute(f"""SELECT {ORDER_LOOKUP_COLUMNS} FROM message m JOIN chat c ON c.id=m.chat_id
                LEFT JOIN message_import i ON i.message_id=m.id
                WHERE m.chat_id=? AND m.id=?""", (chat_id, message_id)).fetchone()
            if row is None:
                return None
            record = dict(row)
            _order_scopes(db, [record], include_items=include_items)
            return record

    def search_orders(self, *, chat_id=None, text="", status="all", before=None):
        text = label(text, "查单内容", 200, optional=True)
        if status not in ("all", "posted", "review", "void", "ignored"):
            raise RuleError("查单状态无效")
        number = re.fullmatch(r"[#＃]?([0-9]{1,18})", text)
        order_id = int(number[1]) if number else None
        content_query = None if number and text.startswith(("#", "＃")) else text
        with self.connect() as db:
            rows = db.execute(f"""SELECT {ORDER_LOOKUP_COLUMNS} FROM message m JOIN chat c ON c.id=m.chat_id
                LEFT JOIN message_import i ON i.message_id=m.id
                WHERE (? IS NULL OR m.chat_id=?) AND (?='all' OR m.status=?)
                AND (? IS NULL OR m.id<?)
                AND (?='' OR m.id=? OR instr(m.body, ?)>0 OR instr(m.corrected, ?)>0 OR instr(m.sender, ?)>0
                     OR instr(i.transcript, ?)>0 OR instr(i.filename, ?)>0 OR instr(i.source_label, ?)>0)
                ORDER BY m.id DESC LIMIT ?""",
                (chat_id, chat_id, status, status, before, before, text, order_id,
                 content_query, content_query, content_query, content_query, content_query, content_query,
                 WORKSPACE_PAGE_SIZE + 1)).fetchall()
            orders, next_before = _workspace_page(rows)
            _order_scopes(db, orders)
            by_id = {order["id"]: order for order in orders if order["import_revision"]}
            if by_id:
                actions = db.execute(f"""SELECT message_id, action, reason, changed_at FROM message_import_action
                    WHERE message_id IN ({','.join('?' for _ in by_id)}) ORDER BY id DESC""", tuple(by_id))
                for action in actions:
                    by_id[action["message_id"]].setdefault("import_actions", []).append(dict(action))
            chats = [dict(row) for row in db.execute("SELECT id,name FROM chat ORDER BY name,id")]
        return {"orders": orders, "chats": chats, "next_before": next_before}

    def create_period(self, region, issue, draw_date="", cutoff=""):
        region, issue = region_key(region), issue_key(issue)
        with self.connect(write=True) as db:
            checked_at = int(datetime.now(timezone.utc).timestamp())
            cutoff_at = cutoff_timestamp(cutoff, checked_at)
            _close_due_periods(db, checked_at)
            hk_issue = hong_kong_issue(issue) if region == "HK" else None
            if hk_issue is not None:
                year, number = hk_issue
                aliases = [f"{year_part}{separator}{number:03d}" for year_part in (year, year[2:])
                           for separator in ("", "/")]
                if db.execute("SELECT 1 FROM period WHERE region='HK' AND issue IN (?, ?, ?, ?)", aliases).fetchone():
                    raise RuleError("该香港期号已存在，可以在地区与期号中选择")
            try:
                period = db.execute("INSERT INTO period VALUES (NULL, ?, ?, ?, 1)", (
                    region, issue, date_key(draw_date) if draw_date else None,
                )).lastrowid
                db.execute("INSERT INTO period_opening VALUES (?, ?)", (period, checked_at))
                if cutoff_at is not None:
                    db.execute("INSERT INTO period_cutoff VALUES (?, ?)", (period, cutoff_at))
                return period
            except sqlite3.IntegrityError as exc:
                raise RuleError("期号已存在，或该地区已有收录中的期号") from exc

    def set_period_cutoff(self, period_id, cutoff):
        with self.connect(write=True) as db:
            checked_at = int(datetime.now(timezone.utc).timestamp())
            cutoff_at = cutoff_timestamp(cutoff, checked_at)
            _close_due_periods(db, checked_at)
            if not db.execute("SELECT 1 FROM period WHERE id=? AND open=1", (period_id,)).fetchone():
                raise RuleError("期号不存在或已截止")
            if cutoff_at is None:
                db.execute("DELETE FROM period_cutoff WHERE period_id=?", (period_id,))
            else:
                db.execute("INSERT OR REPLACE INTO period_cutoff VALUES (?, ?)", (period_id, cutoff_at))

    def close_period(self, period_id):
        with self.connect(write=True) as db:
            if not db.execute("UPDATE period SET open=0 WHERE id=?", (period_id,)).rowcount:
                raise RuleError("期号不存在")

    def ingest(self, chat_id, source_id, sender, body, *, expected_wechat_id=None, sender_key=None, source_time=None,
               review_id=None, reply_account=None, prepare_input=prepare_order_text, image_order=False,
               image_unavailable=False):
        sender = label(sender, "发送者")
        source_id = label(source_id, "消息标识", 240)
        sender_key = label(sender_key or sender, "发送者标识")
        transcript = body if image_order else None
        if image_order and isinstance(body, str) and not body.strip():
            body = "【微信群图片】取图超时" if image_unavailable else "【微信群图片】未识别到文字"
        _checked_order(body)
        with self.connect(write=True) as db:
            _close_due_periods(db, int(datetime.now(timezone.utc).timestamp()))
            chat = db.execute("SELECT * FROM chat WHERE id=?", (chat_id,)).fetchone()
            if chat is None or not chat["enabled"] or (expected_wechat_id is not None and chat["wechat_id"] != expected_wechat_id):
                raise RuleError("该会话不在启用名单中")
            if expected_wechat_id is not None and db.execute("SELECT 1 FROM command_receipt WHERE chat_id=? AND source_id=?",
                                                              (chat_id, source_id)).fetchone():
                return {"status": "command", "duplicate": True}
            previous = db.execute("SELECT * FROM message WHERE chat_id=? AND source_id=?", (chat_id, source_id)).fetchone()
            if review_id is not None:
                if not previous or previous["id"] != review_id or previous["status"] != "review" or expected_wechat_id is not None:
                    raise RuleError("这条记录已经处理或不存在")
                message_id = previous["id"]
                period_context = json.loads(previous["period_context"])
                default_region = previous["default_region"]
                db.execute("UPDATE message SET corrected=? WHERE id=?", (body, message_id))
            elif previous:
                if (previous["body"], previous["sender_key"]) != (body, sender_key):
                    raise RuleError("消息标识冲突，请人工核对")
                return {"id": previous["id"], "status": previous["status"], "duplicate": True}
            else:
                period_context = _period_context(db, source_time)
                default_region = chat["region"]
                message_id = db.execute("""INSERT INTO message
                    (chat_id, source_id, sender, sender_key, body, received_at, status, default_region, period_context)
                    VALUES (?, ?, ?, ?, ?, ?, 'review', ?, ?)""",
                    (chat_id, source_id, sender, sender_key, body, now(), default_region, dumps(period_context))).lastrowid
                if image_order:
                    db.execute("""INSERT INTO message_import
                        (message_id, kind, source_label, source_stamp, item_path, source_title, reader, transcript)
                        VALUES (?, 'image', '微信群图片', '', '', '', ?, ?)""",
                        (message_id, None if image_unavailable else "Windows 中文 OCR", transcript))

            config = self._config(db, chat_id)
            knowledge = None
            normalized = None
            clarification = IMAGE_CLARIFICATION if image_order else None
            input_text = transcript if image_order else body
            can_reply = reply_account and expected_wechat_id and chat["reply"]
            try:
                if image_order and image_unavailable:
                    raise RuleError("限时未取得可读取的图片")
                try:
                    if image_order and not input_text.strip():
                        raise RuleError("图片未识别到文字")
                    parsed = recognize(prepare_input(input_text), config, default_region)
                except RuleError as error:
                    if isinstance(error, ReviewRequired) and not image_order:
                        raise
                    knowledge = None if review_id is not None or image_order else approved_order(body, config, default_region)
                    if knowledge is not None:
                        parsed, revision, normalized = knowledge
                    elif (self.simulated_order_retry is not None and review_id is None
                          and expected_wechat_id and chat["kind"] == "group"):
                        normalized, missing_amount = self.simulated_order_retry(input_text)
                        if not image_order:
                            clarification = (MISSING_AMOUNT_CLARIFICATION if normalized is None and missing_amount
                                             else ORDER_CLARIFICATION)
                        if normalized is None or (image_order and (not input_text.strip() or isinstance(error, ReviewRequired))):
                            raise
                        parsed = recognize(prepare_input(_checked_order(normalized)), config, default_region)
                    else:
                        raise
                scopes = []
                for scope in parsed["scopes"]:
                    validate_order_plays(scope["items"])
                    period = db.execute("SELECT id FROM period WHERE id=? AND open=1", (period_context.get(scope["region"]),)).fetchone()
                    if not period:
                        clarification = None
                        raise RuleError(f"{REGIONS[scope['region']]}在消息收到时没有收录期，或原期已截止")
                    scopes.append((message_id, period["id"], scope["total"], dumps(scope["items"]), dumps(config)))
            except RuleError as exc:
                db.execute("UPDATE message SET reason=? WHERE id=?", (str(exc), message_id))
                if can_reply and clarification:
                    _queue_order_text(db, chat, source_id, reply_account, None, clarification)
                return {"id": message_id, "status": "review", "reason": str(exc)}

            db.executemany("INSERT INTO entry VALUES (NULL, ?, ?, ?, ?, ?)", scopes)
            if knowledge is not None:
                db.execute("INSERT INTO message_shared_knowledge VALUES (?, ?, ?)", (message_id, revision, normalized))
            elif normalized is not None:
                db.execute("UPDATE message SET corrected=? WHERE id=?", (normalized, message_id))
            db.execute("UPDATE message SET status='posted', reason=NULL WHERE id=?", (message_id,))
            if can_reply:
                response = _order_reply(message_id, parsed["total"])
                if self.simulated_order_retry is not None:
                    response = response.replace(" + ", " +", 1)
                _queue_order_text(db, chat, source_id, reply_account, message_id, response)
                db.execute("UPDATE message SET receipt=? WHERE id=?", (REPLY_RECEIPTS["queued"], message_id))
            return {"id": message_id, "status": "posted", "amount": parsed["total"]}

    def stage_imports(self, chat_id, source_id, sender, items, *, sender_key=None, source_time=None,
                      expected_wechat_id=None, attachment=None, legacy_items=None):
        source_id = label(source_id, "导入来源", 200)
        sender = label(sender, "发送者")
        sender_key = label(sender_key or sender, "发送者标识")
        if not 1 <= len(items) <= MAX_FORWARD_ITEMS or (attachment and len(items) != 1):
            raise RuleError("导入的记录条数无效")
        fingerprint = _import_fingerprint(sender_key, items, attachment)
        ids, pending = [], 0
        with self.connect(write=True) as db:
            _close_due_periods(db, int(datetime.now(timezone.utc).timestamp()))
            chat = db.execute("SELECT * FROM chat WHERE id=? AND enabled=1", (chat_id,)).fetchone()
            if chat is None or (expected_wechat_id is not None and chat["wechat_id"] != expected_wechat_id):
                raise RuleError("该会话不在启用名单中")
            batch = db.execute("SELECT fingerprint FROM message_import_batch WHERE chat_id=? AND source_id=?",
                               (chat_id, source_id)).fetchone()
            if batch is not None and batch["fingerprint"] != fingerprint:
                if legacy_items is None or batch["fingerprint"] != _import_fingerprint(sender_key, legacy_items, attachment):
                    raise RuleError("导入来源标识冲突，请核对原始消息")
                items = legacy_items
            if batch is None:
                db.execute("INSERT INTO message_import_batch VALUES (?, ?, ?)", (chat_id, source_id, fingerprint))
            context = dumps(_period_context(db, source_time))
            for item in items:
                kind = item["kind"]
                if kind not in IMPORT_LABELS:
                    raise RuleError("该导入类型暂不支持")
                path = label(item.get("path", ""), "转发项目编号", 32, optional=True)
                event = f"{source_id}:{path}" if path else source_id
                body = _checked_order(item["body"])
                matched = db.execute("""SELECT m.id, m.body, m.sender_key, i.kind, i.sha256 FROM message m
                    LEFT JOIN message_import i ON i.message_id=m.id WHERE m.chat_id=? AND m.source_id=?""",
                    (chat_id, event)).fetchone()
                if matched:
                    if ((matched["body"], matched["sender_key"], matched["kind"]) != (body, sender_key, kind)
                            or (attachment and matched["sha256"] != attachment["sha256"])):
                        raise RuleError("导入来源标识冲突，请核对原始消息")
                    ids.append(matched["id"])
                    continue
                reading = attachment or {}
                message_id = db.execute("""INSERT INTO message
                    (chat_id, source_id, sender, sender_key, body, received_at, status, reason, default_region, period_context)
                    VALUES (?, ?, ?, ?, ?, ?, 'review', ?, ?, ?)""",
                    (chat_id, event, sender, sender_key, body, now(),
                     reading.get("reason") or item["reason"], chat["region"], context)).lastrowid
                db.execute("""INSERT INTO message_import VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (message_id, kind, item.get("label", ""), item.get("stamp", ""), path,
                            item.get("title", ""), reading.get("filename"), reading.get("sha256"),
                            reading.get("reader"), reading.get("transcript")))
                ids.append(message_id)
                pending += 1
        return {"ids": ids, "pending": pending, "duplicates": len(ids) - pending}

    def attach_import(self, message_id, kind, attachment):
        with self.connect(write=True) as db:
            current = db.execute("""SELECT i.kind, i.sha256, i.reader, m.status, c.enabled FROM message_import i
                JOIN message m ON m.id=i.message_id JOIN chat c ON c.id=m.chat_id WHERE m.id=?""",
                (message_id,)).fetchone()
            if not current or current["status"] != "review" or not current["enabled"] or current["kind"] != kind:
                raise RuleError("这个附件待核对项不存在或类型不匹配")
            if current["sha256"]:
                if current["sha256"] != attachment["sha256"]:
                    raise RuleError("该条已附加来源文件，请核对现有文本")
                if current["reader"] or not attachment["reader"]:
                    return {"id": message_id, "duplicate": True}
            db.execute("""UPDATE message_import SET filename=COALESCE(filename, ?), sha256=?, reader=?, transcript=?
                WHERE message_id=?""",
                       (attachment["filename"], attachment["sha256"], attachment["reader"],
                        attachment["transcript"], message_id))
            db.execute("UPDATE message SET reason=? WHERE id=?", (attachment["reason"], message_id))
        return {"id": message_id, "duplicate": False}

    def review(self, message_id, body):
        with self.connect() as db:
            row = db.execute("SELECT * FROM message WHERE id=? AND status='review'", (message_id,)).fetchone()
            if row is None:
                raise RuleError("待核对消息不存在")
        return self.ingest(row["chat_id"], row["source_id"], row["sender"], body, review_id=message_id)

    def change_import_review(self, message_id, revision, action, reason):
        if type(revision) is not int or revision < 0 or action not in ("ignore", "restore"):
            raise RuleError("归档操作或版本无效")
        reason = label(reason, "操作原因", 240)
        before, after = ("review", "ignored") if action == "ignore" else ("ignored", "review")
        with self.connect(write=True) as db:
            updated = db.execute(f"""UPDATE message AS m SET status=? WHERE m.id=? AND m.status=?
                AND EXISTS (SELECT 1 FROM message_import WHERE message_id=m.id) AND {IMPORT_REVISION}=?""",
                                 (after, message_id, before, revision))
            if not updated.rowcount:
                raise RuleError("这条导入记录已变更或不存在，请刷新后核对")
            change = db.execute("""INSERT INTO message_import_action (message_id, action, reason, changed_at)
                VALUES (?, ?, ?, ?)""", (message_id, action, reason, now()))
            return {"id": message_id, "state": after, "revision": change.lastrowid}

    def change_order(self, message_id, revision, action, reason, body=None, *, prepare_input=prepare_order_text):
        if type(revision) is not int or revision < 0:
            raise RuleError("改单版本无效")
        if action not in ("amend", "void"):
            raise RuleError("请选择改单或撤单")
        reason = label(reason, "操作原因", 240)
        if action == "amend":
            _checked_order(body)
        with self.connect(write=True) as db:
            message = db.execute("""SELECT m.*, r.id AS reply_id, r.state AS reply_state,
                COALESCE((SELECT MAX(revision) FROM order_change WHERE message_id=m.id), 0) AS revision
                FROM message m LEFT JOIN wechat_reply r ON r.message_id=m.id
                WHERE m.id=?""", (message_id,)).fetchone()
            if not message or message["status"] != "posted" or message["revision"] != revision:
                raise RuleError("订单已变更或不存在，请刷新后核对")
            if message["reply_state"] == "sending":
                raise RuleError("微信回执正在发送，请稍后再处理")
            if db.execute("""SELECT 1 FROM outgoing_transfer t JOIN entry e ON e.id=t.entry_id
                             WHERE e.message_id=? AND t.voided_at IS NULL LIMIT 1""", (message_id,)).fetchone():
                raise RuleError("订单有生效的飞单，请先撤销对应飞单再操作原单")
            entries = db.execute("""SELECT e.*, p.region, d.period_id AS drawn FROM entry e
                JOIN period p ON p.id=e.period_id LEFT JOIN draw d ON d.period_id=p.id
                WHERE e.message_id=? ORDER BY e.id""", (message_id,)).fetchall()
            if not entries or any(entry["drawn"] is not None for entry in entries):
                raise RuleError("订单关联期号已开奖或缺少明细")

            before = _order_version(message["corrected"] or message["body"], entries)
            after = None
            if action == "amend":
                after = self._amend_entries(db, message, entries, body, prepare_input)
            else:
                db.execute("UPDATE message SET status='void' WHERE id=?", (message_id,))
            if message["reply_state"] == "queued":
                if after is None:
                    db.execute("UPDATE wechat_reply SET state='cancelled' WHERE id=?", (message["reply_id"],))
                    db.execute("UPDATE message SET receipt=? WHERE id=?", (REPLY_RECEIPTS["cancelled"], message_id))
                else:
                    db.execute("UPDATE wechat_reply SET content=? WHERE id=?",
                               (_order_reply(message_id, after["total"]), message["reply_id"]))
            db.execute("INSERT INTO order_change VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (message_id, revision + 1, action, reason, now(), dumps(before), dumps(after) if after else None))
            return {"id": message_id, "revision": revision + 1, "action": action}

    def _amend_entries(self, db, message, entries, body, prepare_input):
        config = json.loads(entries[0]["config"])
        parsed = recognize(prepare_input(body), config, message["default_region"])
        scopes = {scope["region"]: scope for scope in parsed["scopes"]}
        if scopes.keys() != {entry["region"] for entry in entries}:
            raise RuleError("改单须保留原单的地区和期号")
        for entry in entries:
            scope = scopes[entry["region"]]
            validate_order_plays(scope["items"])
            db.execute("UPDATE entry SET items=?, amount=? WHERE id=?",
                       (dumps(scope["items"]), scope["total"], entry["id"]))
        db.execute("UPDATE message SET corrected=? WHERE id=?", (body, message["id"]))
        updated = db.execute("""SELECT e.*, p.region FROM entry e JOIN period p ON p.id=e.period_id
            WHERE e.message_id=? ORDER BY e.id""", (message["id"],)).fetchall()
        return _order_version(body, updated)

    def register_transfer(self, entry_id, revision, recipient, lines, request_id):
        if type(revision) is not int or revision < 0:
            raise RuleError("原单版本无效")
        recipient = label(recipient, "接手人", 100)
        requested = transfer_request(lines)
        request = dumps({"entry": entry_id, "revision": revision, "recipient": recipient, "lines": requested})
        with self.connect(write=True) as db:
            previous = db.execute("SELECT id, request FROM outgoing_transfer WHERE request_id=?", (request_id,)).fetchone()
            if previous:
                if previous["request"] != request:
                    raise RuleError("飞单登记标识重复，请刷新后重试")
                return {"id": previous["id"], "duplicate": True}
            entry = _transfer_entry(db, entry_id)
            if entry["status"] != "posted" or entry["revision"] != revision:
                raise RuleError("原单已变更，请刷新后核对")
            if entry["drawn"]:
                raise RuleError("该期已开奖，飞单记录已锁定")
            items = json.loads(entry["items"])
            lines = allocate_transfers(items, requested, _transferred_amounts(db, entry_id))
            transfer_id = db.execute("""INSERT INTO outgoing_transfer
                (request_id, request, entry_id, revision, recipient, created_at) VALUES (?, ?, ?, ?, ?, ?)""",
                (request_id, request, entry_id, revision, recipient, now())).lastrowid
            basis = json.loads(entry["config"])
            db.executemany("INSERT INTO outgoing_transfer_line VALUES (?, ?, ?, ?, ?)",
                           ((transfer_id, position, item["amount"], dumps(item),
                             dumps(item.get("basis_snapshot", basis))) for position, item in lines))
        return {"id": transfer_id, "duplicate": False}

    def void_transfer(self, transfer_id, reason):
        reason = label(reason, "撤销原因", 240)
        with self.connect(write=True) as db:
            transfer = db.execute("SELECT * FROM outgoing_transfer WHERE id=?", (transfer_id,)).fetchone()
            if transfer is None:
                raise RuleError("飞单不存在")
            if transfer["voided_at"]:
                if transfer["void_reason"] == reason:
                    return {"id": transfer_id, "duplicate": True}
                raise RuleError("此飞单已撤销")
            if _transfer_entry(db, transfer["entry_id"])["drawn"]:
                raise RuleError("该期已开奖，飞单记录已锁定")
            db.execute("UPDATE outgoing_transfer SET voided_at=?, void_reason=? WHERE id=?",
                       (now(), reason, transfer_id))
        return {"id": transfer_id, "duplicate": False}

    def transfer_history(self, entry_id):
        with self.connect() as db:
            entry = _transfer_entry(db, entry_id)
            moved = _transferred_amounts(db, entry_id)
            items = json.loads(entry["items"])
            transfers = [dict(row) | {"lines": []} for row in db.execute("""
                SELECT id, recipient, created_at, voided_at, void_reason FROM outgoing_transfer
                WHERE entry_id=? ORDER BY id DESC""", (entry_id,))]
            by_id = {record["id"]: record for record in transfers}
            for row in db.execute("""SELECT l.transfer_id, l.position, l.item FROM outgoing_transfer_line l
                                     JOIN outgoing_transfer t ON t.id=l.transfer_id
                                     WHERE t.entry_id=? ORDER BY l.position""", (entry_id,)):
                by_id[row["transfer_id"]]["lines"].append({"position": row["position"], **json.loads(row["item"])})
        names = ({row["id"]: row["name"] for row in self.catalog}
                 | {key: name for key, (name, _) in RATE_TABLE.items()})
        return {
            "message_id": entry["message_id"], "region": REGIONS[entry["region"]], "issue": entry["issue"],
            "revision": entry["revision"], "editable": entry["status"] == "posted" and not entry["drawn"],
            "items": [
                {"position": position, "name": names.get(item["key"], item["key"]), "content": item["content"],
                 "amount": item["amount"], "odds": item["odds"], "rebate": item["rebate"],
                 "available": _transfer_balance((item["amount"],), (moved.get(position, 0),))}
                for position, item in enumerate(items, 1)
            ],
            "transfers": transfers, "allocated": _transfer_balance(moved.values()),
            "retained": _transfer_balance((item["amount"] for item in items), moved.values()),
        }

    def recipient_workspace(self, period_id, recipient=None):
        if recipient is not None:
            recipient = label(recipient, "接手人", 100)
        with self.connect() as db:
            period = db.execute("""SELECT p.id, p.region, p.issue, d.numbers FROM period p
                LEFT JOIN draw d ON d.period_id=p.id WHERE p.id=?""", (period_id,)).fetchone()
            if period is None:
                raise RuleError("期号不存在")
            recipients = [row["recipient"] for row in db.execute("""SELECT t.recipient FROM outgoing_transfer t
                JOIN entry e ON e.id=t.entry_id WHERE e.period_id=?
                UNION SELECT recipient FROM recipient_cash WHERE period_id=? ORDER BY recipient""",
                (period_id, period_id))]
            selected = recipient if recipient is not None else next(iter(recipients), None)
            if selected is not None and selected not in recipients:
                raise RuleError("本期找不到该接手人")
            transfers = _period_transfers(db, period_id, recipient=selected, include_voided=True) if selected else []
            payments = [dict(row) for row in db.execute("""SELECT id, direction, amount, note, created_at,
                voided_at, void_reason FROM recipient_cash WHERE period_id=? AND recipient=? ORDER BY id DESC""",
                (period_id, selected))]
        numbers = json.loads(period["numbers"]) if period["numbers"] is not None else None
        names = self._transfer_play_names()
        return {
            "period": {"id": period["id"], "region": REGIONS[period["region"]], "issue": period["issue"]},
            "numbers": numbers, "recipients": recipients, "selected": selected,
            "statement": recipient_statement(transfers, payments, numbers, names) if selected else None,
        }

    def record_recipient_cash(self, period_id, recipient, direction, amount, note, request_id):
        if direction not in ("received", "paid"):
            raise RuleError("请选择收款或付款")
        recipient = label(recipient, "接手人", 100)
        amount = payment_amount(amount)
        note = label(note, "往来说明", 240)
        fields = (period_id, recipient, direction, amount, note)
        with self.connect(write=True) as db:
            previous = db.execute("""SELECT id, period_id, recipient, direction, amount, note
                FROM recipient_cash WHERE request_id=?""", (request_id,)).fetchone()
            if previous is not None:
                if tuple(previous)[1:] != fields:
                    raise RuleError("往来登记标识重复，请刷新后重试")
                return {"id": previous["id"], "duplicate": True}
            if not db.execute("""SELECT 1 FROM outgoing_transfer t JOIN entry e ON e.id=t.entry_id
                WHERE e.period_id=? AND t.recipient=? LIMIT 1""", (period_id, recipient)).fetchone():
                raise RuleError("本期找不到该接手人")
            payment_id = db.execute("""INSERT INTO recipient_cash
                (period_id, recipient, direction, amount, note, request_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""", (*fields, request_id, now())).lastrowid
        return {"id": payment_id, "duplicate": False}

    def void_recipient_cash(self, payment_id, reason):
        reason = label(reason, "撤销原因", 240)
        with self.connect(write=True) as db:
            payment = db.execute("SELECT voided_at, void_reason FROM recipient_cash WHERE id=?",
                                 (payment_id,)).fetchone()
            if payment is None:
                raise RuleError("往来记录不存在")
            if payment["voided_at"] is not None:
                if payment["void_reason"] == reason:
                    return {"id": payment_id, "duplicate": True}
                raise RuleError("此笔往来已撤销")
            db.execute("UPDATE recipient_cash SET voided_at=?, void_reason=? WHERE id=?",
                       (now(), reason, payment_id))
        return {"id": payment_id, "duplicate": False}

    def store_draw(self, period_id, numbers, draw_date, source, *, expected_issue=None, expected_region=None):
        validate_draw(numbers)
        draw_date = date_key(draw_date)
        source = label(source, "开奖来源", 400)
        with self.connect(write=True) as db:
            self._store_draw(db, period_id, numbers, draw_date, source, expected_issue, expected_region)

    @staticmethod
    def _draw_period(db, period_id, draw_date=None, expected_issue=None, expected_region=None):
        period = db.execute("""SELECT p.*, d.period_id AS saved
            FROM period p LEFT JOIN draw d ON d.period_id=p.id WHERE p.id=?""", (period_id,)).fetchone()
        if period is None:
            raise RuleError("期号不存在")
        if ((expected_issue is not None and expected_issue != period["issue"])
                or (expected_region is not None and expected_region != period["region"])
                or (draw_date is not None and period["draw_date"] and period["draw_date"] != draw_date)):
            raise RuleError("开奖号地区、期号或日期与当前账期不一致")
        return period

    def _store_draw(self, db, period_id, numbers, draw_date, source, expected_issue=None, expected_region=None):
        self._draw_period(db, period_id, draw_date, expected_issue, expected_region)
        old = db.execute("SELECT numbers, draw_date FROM draw WHERE period_id=?", (period_id,)).fetchone()
        if old:
            if json.loads(old["numbers"]) == numbers and old["draw_date"] == draw_date:
                return
            raise RuleError("该期已录入不同的结果，请核对来源")
        db.execute("INSERT INTO draw VALUES (?, ?, ?, ?, ?)", (period_id, dumps(numbers), draw_date, source, now()))
        db.execute("UPDATE period SET open=0, draw_date=? WHERE id=?", (draw_date, period_id))
        db.execute("DELETE FROM draw_check WHERE period_id=?", (period_id,))

    def draw_period(self, period_id):
        with self.connect() as db:
            return dict(self._draw_period(db, period_id))

    def preview_manual_draw(self, period_id, numbers, draw_date):
        numbers, draw_date = validate_draw(numbers), date_key(draw_date)
        with self.connect() as db:
            period = self._draw_period(db, period_id, draw_date)
            if period["saved"] is not None:
                raise RuleError("该期已保存开奖结果")
            return {"period_id": period_id, "region": period["region"], "issue": period["issue"],
                    "numbers": numbers, "draw_date": draw_date, "source": "人工录入"}

    def begin_draw_collection(self, period_id, source, *, automatic=False):
        with self.connect(write=True) as db:
            period = self._draw_period(db, period_id)
            if period["saved"] is not None:
                if automatic:
                    return None
                raise RuleError("该期已保存开奖结果")
            if automatic:
                previous = db.execute("SELECT status, checked_at FROM draw_collection WHERE period_id=?",
                                      (period_id,)).fetchone()
                recent = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat(timespec="seconds")
                if previous and (previous["status"] == "ready" or
                                 (previous["status"] == "checking" and previous["checked_at"] >= recent)):
                    return None
            attempt = uuid4().hex
            db.execute("""INSERT OR REPLACE INTO draw_collection(period_id, attempt, status, checked_at, source)
                VALUES (?, ?, 'checking', ?, ?)""", (period_id, attempt, now(), source))
            return attempt

    def finish_draw_collection(self, period_id, attempt, *, result=None, problem=None):
        with self.connect(write=True) as db:
            period = self._draw_period(db, period_id)
            current = db.execute("SELECT source FROM draw_collection WHERE period_id=? AND attempt=? AND status='checking'",
                                 (period_id, attempt)).fetchone()
            if current is None or period["saved"] is not None:
                return None
            checked = now()
            if result is None:
                db.execute("""UPDATE draw_collection SET status='failed', checked_at=?, problem=?
                    WHERE period_id=?""", (checked, problem, period_id))
                db.execute("INSERT OR REPLACE INTO draw_check VALUES (?, ?, ?)", (period_id, checked, problem))
                return {"status": "failed", "source": current["source"], "problem": problem, "checked_at": checked}

            numbers, draw_date, source = result
            numbers, draw_date = validate_draw(numbers), date_key(draw_date)
            self._draw_period(db, period_id, draw_date)
            source = label(source, "开奖来源", 400)
            db.execute("""UPDATE draw_collection SET status='ready', checked_at=?, numbers=?, draw_date=?, source=?
                WHERE period_id=?""", (checked, dumps(numbers), draw_date, source, period_id))
            db.execute("DELETE FROM draw_check WHERE period_id=?", (period_id,))
            return {"status": "ready", "attempt": attempt, "period_id": period_id, "region": period["region"],
                    "issue": period["issue"], "numbers": numbers, "draw_date": draw_date,
                    "source": source, "checked_at": checked}

    def confirm_collected_draw(self, period_id, attempt):
        if not isinstance(attempt, str) or len(attempt) != 32:
            raise RuleError("请先取得待核对的采集结果")
        with self.connect(write=True) as db:
            row = db.execute("""SELECT numbers, draw_date, source FROM draw_collection
                WHERE period_id=? AND attempt=? AND status='ready'""", (period_id, attempt)).fetchone()
            if row is None:
                raise RuleError("采集结果已更新，请重新打开并核对号码")
            self._store_draw(db, period_id, json.loads(row["numbers"]), row["draw_date"], row["source"])

    def draw_periods(self, region=None, issue="", before=None):
        region = region_key(region) if region else None
        issue = label(issue, "期号筛选", 48, optional=True)
        hk_issue = hong_kong_issue(issue)
        aliases = (None, None)
        if hk_issue:
            year, serial = hk_issue
            aliases = (f"{year}{serial:03d}", f"{year[2:]}{serial:03d}")
        with self.connect() as db:
            rows = [dict(row) for row in db.execute("""
                SELECT p.id, p.region, p.issue, p.draw_date AS planned_date, d.recorded_at,
                    COALESCE(d.draw_date, c.draw_date) AS draw_date,
                    COALESCE(d.numbers, c.numbers) AS numbers,
                    COALESCE(d.source, c.source) AS source,
                    COALESCE(c.checked_at, f.checked_at) AS checked_at,
                    CASE WHEN d.period_id IS NOT NULL THEN 'saved' WHEN c.status IS NOT NULL THEN c.status
                        WHEN f.problem IS NOT NULL THEN 'failed' ELSE 'waiting' END AS status,
                    CASE WHEN d.period_id IS NULL AND c.status='ready' THEN c.attempt END AS attempt,
                    CASE WHEN d.period_id IS NULL THEN COALESCE(c.problem, f.problem) END AS problem
                FROM period p LEFT JOIN draw d ON d.period_id=p.id
                LEFT JOIN draw_collection c ON c.period_id=p.id LEFT JOIN draw_check f ON f.period_id=p.id
                WHERE (? IS NULL OR p.region=?)
                    AND (instr(lower(p.issue), lower(?))>0 OR (p.region='HK' AND REPLACE(p.issue, '/', '') IN (?, ?)))
                    AND (? IS NULL OR p.id<?)
                ORDER BY p.id DESC LIMIT 51
            """, (region, region, issue, *aliases, before, before))]
        for row in rows:
            if row["numbers"] is not None:
                row["numbers"] = json.loads(row["numbers"])
        return rows[:50], rows[49]["id"] if len(rows) > 50 else None

    def current_draw_target(self, region, today):
        with self.connect() as db:
            row = db.execute("""SELECT p.id, p.issue, p.draw_date, d.period_id AS has_draw
                FROM period p LEFT JOIN draw d ON p.id=d.period_id
                WHERE p.region=? ORDER BY p.open DESC, p.id DESC LIMIT 1""", (region,)).fetchone()
            if row is None or row["has_draw"] is not None or (row["draw_date"] and row["draw_date"] > today):
                return None
            return dict(row)

    def scenario_risk(self, period_id, chat_id, numbers):
        validate_draw(numbers)
        with self.connect() as db:
            current = db.execute("SELECT id, region, issue FROM period WHERE id=?", (period_id,)).fetchone()
            if current is None:
                raise RuleError("期号不存在")
            chat = db.execute("SELECT name FROM chat WHERE id=?", (chat_id,)).fetchone() if chat_id else None
            if chat_id is not None and chat is None:
                raise RuleError("会话不存在")
            rows = db.execute("""SELECT e.id, e.items, e.config, m.chat_id, m.sender_key, m.sender
                FROM entry e JOIN message m ON m.id=e.message_id
                WHERE e.period_id=? AND m.status='posted' AND (? IS NULL OR m.chat_id=?)
                ORDER BY e.id DESC""", (period_id, chat_id, chat_id)).fetchall()
            transfers = _period_transfers(db, period_id, chat_id=chat_id)
        if not rows:
            raise RuleError("这个账期和会话范围暂无入账订单")
        orders = [{"id": row["id"], "items": json.loads(row["items"]), "snapshot": json.loads(row["config"]),
                   "client_id": (row["chat_id"], row["sender_key"]), "client_name": row["sender"]} for row in rows]
        return simulate(orders, numbers, self._transfer_play_names(), transfers) | {
            "period": dict(current) | {"region": REGIONS[current["region"]]},
            "chat": chat["name"] if chat else None,
            "orders": len(orders),
        }

    def _transfer_play_names(self):
        return ({row["id"]: row["name"] for row in self.catalog}
                | {key: name for key, (name, _) in RATE_TABLE.items()})

    def number_boards(self, period_id, customer=""):
        """Read both number boards from the same ledger snapshot."""
        customer = label(customer, "客户名称", 64, optional=True)
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM period WHERE id=?", (period_id,)).fetchone():
                raise RuleError("期号不存在")
            rows = db.execute("""SELECT m.sender, m.sender_key, m.chat_id, m.status, e.items
                FROM entry e JOIN message m ON m.id=e.message_id
                WHERE e.period_id=? AND m.status IN ('posted', 'void') ORDER BY m.id""", (period_id,)).fetchall()
            config = self._config(db)

        customers = sorted({row["sender"] for row in rows})
        selected = customer if customer in customers else (customers[0] if customers else "")
        active = [{"customer": row["sender"], "client_id": (row["chat_id"], row["sender_key"]),
                   "items": json.loads(row["items"])} for row in rows if row["status"] == "posted"]
        return {"customers": customers, "selected": selected,
                "labels": [{"zodiac": zodiac(n, config), "wave": wave(n, config)} for n in range(1, 50)],
                "customer": _number_risk(order for order in active if order["customer"] == selected),
                "global": _number_risk(active)}

    def overview(self, period_id=None, chat_id=None):
        with self.connect() as db:
            periods = [dict(row) for row in db.execute("""SELECT p.id, p.region, p.issue, p.draw_date, s.cutoff_at,
                p.open=1 AND (s.cutoff_at IS NULL OR s.cutoff_at>?) AS open FROM period p
                LEFT JOIN period_cutoff s ON s.period_id=p.id ORDER BY open DESC, p.id DESC""",
                (int(datetime.now(timezone.utc).timestamp()),))]
            current = next((p for p in periods if p["id"] == period_id), None) if period_id is not None else next(iter(periods), None)
            if current is None and period_id is not None:
                raise RuleError("期号不存在")
            chats = [dict(row) for row in db.execute("""SELECT c.*, COALESCE(g.editor_id, '') AS rate_editor_id
                FROM chat c LEFT JOIN chat_rate g ON g.chat_id=c.id ORDER BY c.id""")]
            if chat_id is not None and not any(chat["id"] == chat_id for chat in chats):
                raise RuleError("会话不存在")
            all_orders = db.execute("""SELECT e.*, m.sender, m.sender_key, m.chat_id, m.body, m.corrected,
                    m.received_at, m.receipt, c.name, r.state AS reply_state,
                    COALESCE((SELECT MAX(v.revision) FROM order_change v WHERE v.message_id=m.id), 0) AS revision,
                    NOT EXISTS (SELECT 1 FROM entry linked JOIN draw d ON d.period_id=linked.period_id
                        WHERE linked.message_id=m.id) AS editable
                FROM entry e JOIN message m ON e.message_id=m.id JOIN chat c ON m.chat_id=c.id
                LEFT JOIN wechat_reply r ON m.chat_id=r.chat_id AND m.source_id=r.source_id
                WHERE e.period_id=? AND m.status='posted' AND (? IS NULL OR m.chat_id=?) ORDER BY e.id DESC""",
                (current["id"] if current else None, chat_id, chat_id)).fetchall()
            changes = db.execute("""SELECT v.*, c.name FROM order_change v JOIN message m ON m.id=v.message_id
                JOIN chat c ON c.id=m.chat_id WHERE (? IS NULL OR m.chat_id=?) AND EXISTS (
                    SELECT 1 FROM entry e WHERE e.message_id=v.message_id AND e.period_id=?)
                ORDER BY v.rowid DESC LIMIT 100""", (chat_id, chat_id, current["id"] if current else None)).fetchall()
            pending = [dict(row) for row in db.execute(f"""SELECT m.*, c.name, i.kind AS import_kind,
                i.source_label, i.source_stamp, i.source_title, i.item_path, i.filename, i.sha256, i.reader, i.transcript,
                {IMPORT_REVISION} AS import_revision
                FROM message m JOIN chat c ON m.chat_id=c.id LEFT JOIN message_import i ON i.message_id=m.id
                WHERE m.status='review' AND (? IS NULL OR m.chat_id=?) ORDER BY m.id DESC LIMIT 100""", (chat_id, chat_id))]
            selected_draw = db.execute("SELECT * FROM draw WHERE period_id=?", (current["id"],)).fetchone() if current else None
            draw_check = db.execute("SELECT checked_at, problem FROM draw_check WHERE period_id=?",
                                    (current["id"],)).fetchone() if current and not selected_draw else None
            draw_collection = db.execute("""SELECT status, checked_at, source, attempt, draw_date, numbers
                FROM draw_collection WHERE period_id=?""",
                                         (current["id"],)).fetchone() if current and not selected_draw else None
            config = self._config(db)

        orders = [_as_order(row) for row in all_orders]
        number_waves = [wave(number, config) for number in range(1, 50)]
        zodiac_cycles = {tuple(order["snapshot"]["zodiac_cycle"]) for order in orders}
        zodiac_config = {"zodiac_cycle": next(iter(zodiac_cycles))} if len(zodiac_cycles) == 1 else config
        number_zodiacs = [zodiac(number, zodiac_config) for number in range(1, 50)]
        draw = dict(selected_draw) if selected_draw else None
        if draw:
            draw["numbers"] = json.loads(draw["numbers"])
            draw["waves"] = [number_waves[number - 1] for number in draw["numbers"]]
            animal = {zodiac(draw["numbers"][-1], order["snapshot"]) for order in orders}
            draw["special_zodiac"] = next(iter(animal)) if len(animal) == 1 else None
        results = settle(orders, draw["numbers"]) if draw else None
        collection = dict(draw_collection) if draw_collection else None
        if collection and collection["numbers"]:
            collection["numbers"] = json.loads(collection["numbers"])
        return {
            "regions": REGIONS, "periods": periods, "period": current, "chats": chats,
            "pending": pending, "draw": draw, "draw_check": dict(draw_check) if draw_check else None,
            "draw_collection": collection,
            "settlement": results, "risk": _number_risk(orders),
            "number_waves": number_waves, "number_zodiacs": number_zodiacs,
            "mixed_zodiac_cycles": len(zodiac_cycles) > 1,
            "rebate_total": results["total"]["rebate"] if results else _rebate_total(orders),
            "total": fmt(sum(dec(row["amount"]) for row in all_orders)),
            "orders": [{k: o[k] for k in ("id", "message_id", "body", "corrected", "client_name", "name",
                                        "amount", "items", "received_at", "receipt", "revision", "editable")} for o in orders],
            "order_changes": [_change_summary(row) for row in changes],
            "rates": [{"id": key, "name": name, "odds": pair["odds"], "rebate": pair["rebate"]}
                      for key, name, pair in rate_rows(config)],
            "play_names": {row["id"]: row["name"] for row in self.catalog}
                          | {key: name for key, name, _ in rate_rows(config)},
            "zodiac_cycle": "".join(config["zodiac_cycle"]), "parameter_source": config["parameter_source"],
        }


def _order_receipt_state(db, message_id, state):
    if message_id is not None:
        db.execute("UPDATE message SET receipt=? WHERE id=?", (REPLY_RECEIPTS[state], message_id))


def recover_sending_wechat_replies(db, account_id=None, *, reason, has_progress=True):
    jobs = db.execute("""UPDATE wechat_reply SET state='unknown' WHERE state='sending'
        AND (? IS NULL OR account_id=?) RETURNING id, message_id""", (account_id, account_id)).fetchall()
    for _, message_id in jobs:
        _order_receipt_state(db, message_id, "unknown")
    if has_progress:
        db.executemany("UPDATE wechat_reply_progress SET problem=? WHERE reply_id=?",
                       ((reason, reply_id) for reply_id, _ in jobs))


def _order_reply(message_id, amount):
    return f"#{message_id}{ORDER_REPLY_PREFIX}{amount}"


def _queue_order_text(db, chat, source_id, account, message_id, content):
    db.execute("""INSERT INTO wechat_reply
        (chat_id, source_id, account_id, wechat_id, chat_name, message_id, kind, content)
        VALUES (?, ?, ?, ?, ?, ?, 'text', ?)""",
        (chat["id"], source_id, account, chat["wechat_id"], chat["name"], message_id, content))


def _claimed_reply(row):
    job = dict(row)
    if job["message_id"] is not None and job["kind"] == "text":
        content = job["content"]
        amount = (content.removeprefix(f"已入账 #{job['message_id']} · ")
                  .removeprefix("已录入：").removeprefix(ORDER_REPLY_PREFIX))
        if amount != content:
            job["content"] = _order_reply(job["message_id"], amount)
    return job


def _worker_delivery(db, delivery_id):
    return db.execute(f"""SELECT r.*, d.attempt AS delivery_attempt, d.payload, d.prepared, d.result,
        COALESCE(p.attempt, 0) AS attempt, ({REPLY_SCOPE}) AS eligible
        FROM worker_reply_delivery d JOIN wechat_reply r ON r.id=d.reply_id
        JOIN chat c ON c.id=r.chat_id LEFT JOIN chat_rate g ON g.chat_id=c.id
        LEFT JOIN wechat_reply_progress p ON p.reply_id=r.id WHERE d.request_id=?""", (delivery_id,)).fetchone()


def _active_worker_delivery(delivery):
    return (delivery is not None and delivery["state"] == "sending" and delivery["result"] is None
            and delivery["eligible"] and delivery["attempt"] == delivery["delivery_attempt"])


def _retire_revoked_worker_replies(db, account_id, chat_ids):
    jobs = db.execute(f"""SELECT r.*, p.attempt, ({REPLY_SCOPE}) AS eligible
        FROM wechat_reply r JOIN chat c ON c.id=r.chat_id
        LEFT JOIN chat_rate g ON g.chat_id=c.id
        JOIN wechat_reply_progress p ON p.reply_id=r.id
        JOIN worker_reply_delivery d ON d.reply_id=r.id AND d.attempt=p.attempt
        WHERE r.account_id=? AND r.state='sending' AND d.result IS NULL""", (account_id,)).fetchall()
    for job in jobs:
        if job["chat_id"] not in chat_ids or not job["eligible"]:
            _finish_reply(db, job, "unknown", "sending", "原会话已停用或授权已变更，请核对发送结果")


def _finish_reply(db, job, state, previous, problem):
    # A late confirmation may satisfy a requeued job before its next attempt.
    changed = db.execute("""UPDATE wechat_reply SET state=? WHERE id=?
        AND (state=? OR (?='unknown' AND state='queued')) AND
        COALESCE((SELECT attempt FROM wechat_reply_progress WHERE reply_id=wechat_reply.id), 0)=?""",
        (state, job["id"], previous, previous, job["attempt"])).rowcount
    if changed:
        _order_receipt_state(db, job["message_id"], state)
        if problem:
            db.execute("UPDATE wechat_reply_progress SET problem=? WHERE reply_id=?", (problem, job["id"]))
    return bool(changed)


def _transfer_entry(db, entry_id):
    row = db.execute("""SELECT e.message_id, e.items, e.config, m.status, p.region, p.issue,
        d.period_id IS NOT NULL AS drawn,
        COALESCE((SELECT MAX(revision) FROM order_change WHERE message_id=m.id), 0) AS revision
        FROM entry e JOIN message m ON m.id=e.message_id JOIN period p ON p.id=e.period_id
        LEFT JOIN draw d ON d.period_id=p.id WHERE e.id=?""", (entry_id,)).fetchone()
    if row is None:
        raise RuleError("原单明细不存在")
    return row


def _period_transfers(db, period_id, *, chat_id=None, recipient=None, include_voided=False):
    records = {}
    for row in db.execute("""SELECT t.id, t.entry_id, t.recipient, t.created_at, t.voided_at, t.void_reason,
            m.id AS message_id, c.name AS chat, l.position, l.item, l.basis
        FROM outgoing_transfer t JOIN outgoing_transfer_line l ON l.transfer_id=t.id
        JOIN entry e ON e.id=t.entry_id JOIN message m ON m.id=e.message_id JOIN chat c ON c.id=m.chat_id
        WHERE e.period_id=? AND (? IS NULL OR m.chat_id=?) AND (? IS NULL OR t.recipient=?)
            AND (? OR (t.voided_at IS NULL AND m.status='posted'))
        ORDER BY t.id DESC, l.position""", (period_id, chat_id, chat_id, recipient, recipient, include_voided)):
        transfer_id = row["id"]
        if transfer_id not in records:
            records[transfer_id] = {field: row[field] for field in (
                "id", "entry_id", "recipient", "message_id", "chat", "created_at", "voided_at", "void_reason")}
            records[transfer_id]["lines"] = []
        item = json.loads(row["item"])
        item["basis_snapshot"] = json.loads(row["basis"])
        item["position"] = row["position"]
        records[transfer_id]["lines"].append(item)
    return list(records.values())


def _transferred_amounts(db, entry_id):
    moved = {}
    with localcontext() as context:
        context.prec = 80
        for row in db.execute("""SELECT l.position, l.amount FROM outgoing_transfer_line l
            JOIN outgoing_transfer t ON t.id=l.transfer_id WHERE t.entry_id=? AND t.voided_at IS NULL""", (entry_id,)):
            position = row["position"]
            moved[position] = moved.get(position, 0) + dec(row["amount"])
    return moved


def _transfer_balance(credits, debits=()):
    with localcontext() as context:
        context.prec = 80
        return fmt(sum(dec(value) for value in credits) - sum(dec(value) for value in debits))


def _workspace_page(rows):
    page = [dict(row) for row in rows[:WORKSPACE_PAGE_SIZE]]
    return page, page[-1]["id"] if len(rows) > WORKSPACE_PAGE_SIZE else None


def _order_scopes(db, orders, *, include_items=False):
    if not orders:
        return
    by_id = {order["id"]: order for order in orders}
    for order in orders:
        order["scopes"] = []
    item_column = ", e.items" if include_items else ""
    rows = db.execute(f"""SELECT e.message_id, p.region, p.issue, e.amount{item_column} FROM entry e
        JOIN period p ON p.id=e.period_id WHERE e.message_id IN ({','.join('?' for _ in by_id)}) ORDER BY e.id""",
        tuple(by_id))
    for row in rows:
        scope = {"region": REGIONS[row["region"]], "issue": row["issue"], "amount": row["amount"]}
        if include_items:
            scope["items"] = json.loads(row["items"])
        by_id[row["message_id"]]["scopes"].append(scope)


def _order_version(text, entries):
    return {
        "text": text,
        "total": fmt(sum(dec(entry["amount"]) for entry in entries)),
        "entries": [
            {"period_id": entry["period_id"], "region": entry["region"], "amount": entry["amount"],
             "items": json.loads(entry["items"]), "config": json.loads(entry["config"])}
            for entry in entries
        ],
    }


def _change_summary(row):
    result = dict(row)
    for field in ("before_order", "after_order"):
        value = result[field]
        if value:
            record = json.loads(value)
            result[field] = {"text": record["text"], "total": record["total"]}
    return result


def _as_order(row):
    order = dict(row)
    order["receipt"] = REPLY_RECEIPTS.get(order.pop("reply_state"), order["receipt"])
    order["items"] = json.loads(order["items"])
    order["snapshot"] = json.loads(order.pop("config"))
    order["client_id"] = (order["chat_id"], order["sender_key"])
    order["client_name"] = order["sender"]
    return order


def _number_risk(orders):
    amounts = [dec(0) for _ in range(50)]
    payout = amounts.copy()
    rebates = {}
    for order in orders:
        client = order["client_id"]
        for item in order["items"]:
            if item["play"] != "std":
                continue
            n = item["content"][0]
            amount = dec(item["amount"])
            amounts[n] += amount
            payout[n] += amount * dec(item["odds"])
            rebates[client] = rebates.get(client, dec(0)) + amount * dec(item["rebate"]) / 100
    total = sum(amounts)
    net = total - sum(refund_round(amount) for amount in rebates.values())
    rows = [{"number": n, "amount": fmt(amounts[n]), "payout": fmt(payout[n]), "net": fmt(net - payout[n])}
            for n in range(1, 50)]
    return {"scope": "仅特码池，逐号按已入账赔率和返水试算", "total": fmt(total), "numbers": rows,
            "worst": min(rows, key=lambda row: dec(row["net"])) if total else None}


def _rebate_total(orders):
    by_client = {}
    for order in orders:
        client = order["client_id"]
        rebate = sum(dec(item["amount"]) * dec(item["rebate"]) / 100 for item in order["items"])
        by_client[client] = by_client.get(client, 0) + rebate
    return fmt(sum(refund_round(rebate) for rebate in by_client.values()))
