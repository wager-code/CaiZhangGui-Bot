"""Local SQLite ledger shared by the dashboard and desktop connector."""

import json
import re
import sqlite3
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from engine import (
    RuleError, dec, fmt, load_catalog, new_ledger_config, refund_round, settle,
    validate_config, validate_draw, wave, with_added_play_defaults, zodiac,
)
from sixcount_rates import RATE_COMMAND, apply_rates, rate_sheet, read_rate_sheet
from sixcount_policy import (
    STANDARD_ODDS, apply_default_payouts, prepare_order_text, rate_rows, validate_order_plays,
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
CREATE TABLE IF NOT EXISTS draw (
    period_id INTEGER PRIMARY KEY REFERENCES period(id), numbers TEXT NOT NULL,
    draw_date TEXT NOT NULL, source TEXT NOT NULL, recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS draw_check (
    period_id INTEGER PRIMARY KEY REFERENCES period(id), checked_at TEXT NOT NULL, problem TEXT NOT NULL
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
REPLY_SCOPE = """c.enabled=1 AND c.reply=1 AND c.name=r.chat_name AND c.wechat_id=r.wechat_id
    AND (r.operator_id IS NULL OR r.operator_id=CASE WHEN r.kind='rate' THEN g.editor_id ELSE c.operator_id END)"""
REPLY_STATES = frozenset(REPLY_RECEIPTS)
REVIEW_REPLY_ACTIONS = {"confirm": "sent", "retry": "queued", "cancel": "cancelled"}
ORDER_LOOKUP_COLUMNS = """m.id, m.chat_id, c.name, m.sender, m.body, m.corrected, m.received_at, m.status, m.reason,
    m.receipt"""
WORKSPACE_PAGE_SIZE = 50


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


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


class Ledger:
    def __init__(self, path=DEFAULT_DB):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.catalog = load_catalog(ROOT)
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

    def queue_wechat_query(self, chat_id, expected_id, sender_key, source_id, account_id, command, *, lookup=False):
        with self.connect(write=True) as db:
            chat = db.execute("""SELECT * FROM chat WHERE id=? AND enabled=1 AND reply=1
                AND wechat_id=? AND operator_id=?""", (chat_id, expected_id, sender_key)).fetchone()
            if not chat or not db.execute("INSERT OR IGNORE INTO command_receipt VALUES (?, ?)", (chat_id, source_id)).rowcount:
                return
            period_id = None
            kind = "report"
            if lookup:
                message = db.execute("""SELECT id FROM message WHERE chat_id=? AND (? IS NULL OR id=?)
                    ORDER BY id DESC LIMIT 1""", (chat_id, command, command)).fetchone()
                command = str(message["id"]) if message else ""
                kind = "lookup"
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

    def claim_wechat_reply(self, account_id, chat_name=None, wechat_id=None):
        if (chat_name is None) != (wechat_id is None):
            raise ValueError("reply chat name and identifier must be specified together")
        with self.connect(write=True) as db:
            row = db.execute(f"""SELECT r.*, COALESCE(progress.attempt, 0) AS attempt
                FROM wechat_reply r JOIN chat c ON c.id=r.chat_id
                LEFT JOIN chat_rate g ON g.chat_id=c.id
                LEFT JOIN wechat_reply_progress progress ON progress.reply_id=r.id
                WHERE r.account_id=? AND r.state='queued'
                AND (? IS NULL OR (r.chat_name=? AND r.wechat_id=?))
                AND {REPLY_SCOPE}
                AND NOT EXISTS (SELECT 1 FROM wechat_reply active WHERE active.account_id=r.account_id AND active.state='sending')
                ORDER BY r.id LIMIT 1""", (account_id, wechat_id, chat_name, wechat_id)).fetchone()
            if row is None:
                return None
            job = dict(row)
            db.execute("UPDATE wechat_reply SET state='sending' WHERE id=?", (row["id"],))
            job["attempt"] += 1
            if row["message_id"] is not None:
                db.execute("UPDATE message SET receipt=? WHERE id=?", (REPLY_RECEIPTS["sending"], row["message_id"]))
                if job["kind"] == "text":
                    content = job["content"]
                    amount = content.removeprefix(f"已入账 #{row['message_id']} · ").removeprefix("已录入：")
                    if amount != content:
                        job["content"] = ORDER_REPLY_PREFIX + amount
            return job

    def finish_wechat_reply(self, job, state, *, previous="sending", problem=None):
        if (state not in ("queued", "sent", "unknown")
                or (previous != "sending" and (previous, state) != ("unknown", "sent"))):
            raise ValueError("invalid reply state")
        with self.connect(write=True) as db:
            # A late confirmation can still satisfy a manually requeued job before its next attempt.
            changed = db.execute("""UPDATE wechat_reply SET state=? WHERE id=?
                AND (state=? OR (?='unknown' AND state='queued')) AND
                COALESCE((SELECT attempt FROM wechat_reply_progress WHERE reply_id=wechat_reply.id), 0)=?""",
                (state, job["id"], previous, previous, job["attempt"])).rowcount
            if changed:
                _order_receipt_state(db, job["message_id"], state)
                if problem:
                    db.execute("UPDATE wechat_reply_progress SET problem=? WHERE reply_id=?", (problem, job["id"]))

    def recover_wechat_replies(self, account_id):
        """A restarted sender cannot tell whether an interrupted send reached WeChat."""
        with self.connect(write=True) as db:
            jobs = db.execute("""UPDATE wechat_reply SET state='unknown' WHERE state='sending' AND account_id=?
                RETURNING id, message_id""", (account_id,)).fetchall()
            for job in jobs:
                _order_receipt_state(db, job["message_id"], "unknown")
                db.execute("UPDATE wechat_reply_progress SET problem=? WHERE reply_id=?",
                           ("上次发送因程序中断，结果待核对", job["id"]))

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
                    content = ORDER_REPLY_PREFIX + fmt(sum(dec(row["amount"]) for row in amounts))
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

    def lookup_order(self, chat_id, message_id):
        with self.connect() as db:
            row = db.execute(f"""SELECT {ORDER_LOOKUP_COLUMNS} FROM message m JOIN chat c ON c.id=m.chat_id
                WHERE m.chat_id=? AND m.id=?""", (chat_id, message_id)).fetchone()
            if row is None:
                return None
            record = dict(row)
            _order_scopes(db, [record])
            return record

    def search_orders(self, *, chat_id=None, text="", status="all", before=None):
        text = label(text, "查单内容", 200, optional=True)
        if status not in ("all", "posted", "review", "void"):
            raise RuleError("查单状态无效")
        number = re.fullmatch(r"[#＃]?([0-9]{1,18})", text)
        order_id = int(number[1]) if number else None
        content_query = None if number and text.startswith(("#", "＃")) else text
        with self.connect() as db:
            rows = db.execute(f"""SELECT {ORDER_LOOKUP_COLUMNS} FROM message m JOIN chat c ON c.id=m.chat_id
                WHERE (? IS NULL OR m.chat_id=?) AND (?='all' OR m.status=?)
                AND (? IS NULL OR m.id<?)
                AND (?='' OR m.id=? OR instr(m.body, ?)>0 OR instr(m.corrected, ?)>0 OR instr(m.sender, ?)>0)
                ORDER BY m.id DESC LIMIT ?""",
                (chat_id, chat_id, status, status, before, before, text, order_id,
                 content_query, content_query, content_query,
                 WORKSPACE_PAGE_SIZE + 1)).fetchall()
            orders, next_before = _workspace_page(rows)
            _order_scopes(db, orders)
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
               review_id=None, reply_account=None):
        sender = label(sender, "发送者")
        source_id = label(source_id, "消息标识", 240)
        sender_key = label(sender_key or sender, "发送者标识")
        _checked_order(body)
        with self.connect(write=True) as db:
            _close_due_periods(db, int(datetime.now(timezone.utc).timestamp()))
            chat = db.execute("SELECT * FROM chat WHERE id=?", (chat_id,)).fetchone()
            if chat is None or not chat["enabled"] or (expected_wechat_id is not None and chat["wechat_id"] != expected_wechat_id):
                raise RuleError("该会话不在启用名单中")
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
                period_context = {r["region"]: r["id"] for r in db.execute("""SELECT p.region, p.id FROM period p
                    LEFT JOIN period_opening s ON s.period_id=p.id
                    WHERE p.open=1 AND (? IS NULL OR COALESCE(s.opened_at, 0) <= ?)""", (source_time, source_time))}
                default_region = chat["region"]
                message_id = db.execute("""INSERT INTO message
                    (chat_id, source_id, sender, sender_key, body, received_at, status, default_region, period_context)
                    VALUES (?, ?, ?, ?, ?, ?, 'review', ?, ?)""",
                    (chat_id, source_id, sender, sender_key, body, now(), default_region, dumps(period_context))).lastrowid

            config = self._config(db, chat_id)
            try:
                parsed = recognize(prepare_order_text(body), config, default_region)
                scopes = []
                for scope in parsed["scopes"]:
                    validate_order_plays(scope["items"])
                    period = db.execute("SELECT id FROM period WHERE id=? AND open=1", (period_context.get(scope["region"]),)).fetchone()
                    if not period:
                        raise RuleError(f"{REGIONS[scope['region']]}在消息收到时没有收录期，或原期已截止")
                    scopes.append((message_id, period["id"], scope["total"], dumps(scope["items"]), dumps(config)))
            except RuleError as exc:
                db.execute("UPDATE message SET reason=? WHERE id=?", (str(exc), message_id))
                return {"id": message_id, "status": "review", "reason": str(exc)}

            db.executemany("INSERT INTO entry VALUES (NULL, ?, ?, ?, ?, ?)", scopes)
            db.execute("UPDATE message SET status='posted', reason=NULL WHERE id=?", (message_id,))
            if reply_account and expected_wechat_id and chat["reply"]:
                response = ORDER_REPLY_PREFIX + parsed["total"]
                db.execute("""INSERT INTO wechat_reply
                    (chat_id, source_id, account_id, wechat_id, chat_name, message_id, kind, content)
                    VALUES (?, ?, ?, ?, ?, ?, 'text', ?)""",
                    (chat_id, source_id, reply_account, expected_wechat_id, chat["name"], message_id, response))
                db.execute("UPDATE message SET receipt=? WHERE id=?", (REPLY_RECEIPTS["queued"], message_id))
            return {"id": message_id, "status": "posted", "amount": parsed["total"]}

    def review(self, message_id, body):
        with self.connect() as db:
            row = db.execute("SELECT * FROM message WHERE id=? AND status='review'", (message_id,)).fetchone()
            if row is None:
                raise RuleError("待核对消息不存在")
        return self.ingest(row["chat_id"], row["source_id"], row["sender"], body, review_id=message_id)

    def change_order(self, message_id, revision, action, reason, body=None):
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
            entries = db.execute("""SELECT e.*, p.region, d.period_id AS drawn FROM entry e
                JOIN period p ON p.id=e.period_id LEFT JOIN draw d ON d.period_id=p.id
                WHERE e.message_id=? ORDER BY e.id""", (message_id,)).fetchall()
            if not entries or any(entry["drawn"] is not None for entry in entries):
                raise RuleError("订单关联期号已开奖或缺少明细")

            before = _order_version(message["corrected"] or message["body"], entries)
            after = None
            if action == "amend":
                after = self._amend_entries(db, message, entries, body)
            else:
                db.execute("UPDATE message SET status='void' WHERE id=?", (message_id,))
            if message["reply_state"] == "queued":
                if after is None:
                    db.execute("UPDATE wechat_reply SET state='cancelled' WHERE id=?", (message["reply_id"],))
                    db.execute("UPDATE message SET receipt=? WHERE id=?", (REPLY_RECEIPTS["cancelled"], message_id))
                else:
                    db.execute("UPDATE wechat_reply SET content=? WHERE id=?",
                               (ORDER_REPLY_PREFIX + after["total"], message["reply_id"]))
            db.execute("INSERT INTO order_change VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (message_id, revision + 1, action, reason, now(), dumps(before), dumps(after) if after else None))
            return {"id": message_id, "revision": revision + 1, "action": action}

    def _amend_entries(self, db, message, entries, body):
        config = json.loads(entries[0]["config"])
        parsed = recognize(prepare_order_text(body), config, message["default_region"])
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

    def store_draw(self, period_id, numbers, draw_date, source, *, expected_issue=None, expected_region=None):
        validate_draw(numbers)
        draw_date = date_key(draw_date)
        source = label(source, "开奖来源", 400)
        with self.connect(write=True) as db:
            period = db.execute("SELECT * FROM period WHERE id=?", (period_id,)).fetchone()
            if period is None:
                raise RuleError("期号不存在")
            if ((expected_issue is not None and expected_issue != period["issue"])
                    or (expected_region is not None and expected_region != period["region"])
                    or (period["draw_date"] and period["draw_date"] != draw_date)):
                raise RuleError("开奖号地区、期号或日期与当前账期不一致")
            old = db.execute("SELECT * FROM draw WHERE period_id=?", (period_id,)).fetchone()
            if old:
                if json.loads(old["numbers"]) == numbers and old["draw_date"] == draw_date:
                    return
                raise RuleError("该期已录入不同的结果，请核对来源")
            db.execute("INSERT INTO draw VALUES (?, ?, ?, ?, ?)", (period_id, dumps(numbers), draw_date, source, now()))
            db.execute("UPDATE period SET open=0, draw_date=? WHERE id=?", (draw_date, period_id))
            db.execute("DELETE FROM draw_check WHERE period_id=?", (period_id,))

    def current_draw_target(self, region, today):
        with self.connect() as db:
            row = db.execute("""SELECT p.id, p.issue, p.draw_date, d.period_id AS has_draw
                FROM period p LEFT JOIN draw d ON p.id=d.period_id
                WHERE p.region=? ORDER BY p.open DESC, p.id DESC LIMIT 1""", (region,)).fetchone()
            if row is None or row["has_draw"] is not None or (row["draw_date"] and row["draw_date"] > today):
                return None
            return dict(row)

    def record_draw_problem(self, period_id, problem):
        with self.connect(write=True) as db:
            db.execute("""INSERT OR REPLACE INTO draw_check
                SELECT id, ?, ? FROM period WHERE id=? AND NOT EXISTS (SELECT 1 FROM draw WHERE period_id=?)""",
                (now(), problem, period_id, period_id))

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
            pending = [dict(row) for row in db.execute("""SELECT m.*, c.name FROM message m JOIN chat c ON m.chat_id=c.id
                WHERE m.status='review' AND (? IS NULL OR m.chat_id=?) ORDER BY m.id DESC LIMIT 100""", (chat_id, chat_id))]
            selected_draw = db.execute("SELECT * FROM draw WHERE period_id=?", (current["id"],)).fetchone() if current else None
            draw_check = db.execute("SELECT checked_at, problem FROM draw_check WHERE period_id=?",
                                    (current["id"],)).fetchone() if current and not selected_draw else None
            config = self._config(db)

        orders = [_as_order(row) for row in all_orders]
        number_waves = [wave(number, config) for number in range(1, 50)]
        draw = dict(selected_draw) if selected_draw else None
        if draw:
            draw["numbers"] = json.loads(draw["numbers"])
            draw["waves"] = [number_waves[number - 1] for number in draw["numbers"]]
            animal = {zodiac(draw["numbers"][-1], order["snapshot"]) for order in orders}
            draw["special_zodiac"] = next(iter(animal)) if len(animal) == 1 else None
        results = settle(orders, draw["numbers"]) if draw else None
        return {
            "regions": REGIONS, "periods": periods, "period": current, "chats": chats,
            "pending": pending, "draw": draw, "draw_check": dict(draw_check) if draw_check else None,
            "settlement": results, "risk": _number_risk(orders),
            "number_waves": number_waves,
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


def _workspace_page(rows):
    page = [dict(row) for row in rows[:WORKSPACE_PAGE_SIZE]]
    return page, page[-1]["id"] if len(rows) > WORKSPACE_PAGE_SIZE else None


def _order_scopes(db, orders):
    if not orders:
        return
    by_id = {order["id"]: order for order in orders}
    for order in orders:
        order["scopes"] = []
    rows = db.execute(f"""SELECT e.message_id, p.region, p.issue, e.amount FROM entry e
        JOIN period p ON p.id=e.period_id WHERE e.message_id IN ({','.join('?' for _ in by_id)}) ORDER BY e.id""",
        tuple(by_id))
    for row in rows:
        by_id[row["message_id"]]["scopes"].append({"region": REGIONS[row["region"]], "issue": row["issue"],
                                                  "amount": row["amount"]})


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
