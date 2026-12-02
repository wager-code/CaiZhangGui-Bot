"""Journal events observed by the local WeChat connector outside the ledger."""

import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

PAGE_SIZE = 50
SCHEMA = """
CREATE TABLE IF NOT EXISTS event (
    id INTEGER PRIMARY KEY, observed_at TEXT NOT NULL, chat_id INTEGER NOT NULL,
    chat_name TEXT NOT NULL, direction TEXT NOT NULL, participant TEXT NOT NULL,
    kind TEXT NOT NULL, preview TEXT NOT NULL, state TEXT NOT NULL, source_id TEXT,
    UNIQUE (chat_id, source_id)
);
CREATE INDEX IF NOT EXISTS event_by_chat ON event (chat_id, id DESC);
CREATE TABLE IF NOT EXISTS event_link (
    sent_id INTEGER PRIMARY KEY REFERENCES event(id),
    received_id INTEGER NOT NULL REFERENCES event(id)
);
CREATE INDEX IF NOT EXISTS event_link_by_received ON event_link (received_id, sent_id DESC);
"""


def journal_path(ledger_path):
    path = Path(ledger_path).resolve()
    return path.with_name(f"{path.name}.wechat-log.sqlite3")


def preview(text):
    text = text.strip()
    return text if len(text) <= 240 else text[:239] + "…"


def observed_at():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class WeChatActivity:
    def __init__(self, ledger_path):
        self.path = journal_path(ledger_path)
        try:
            with closing(sqlite3.connect(self.path)) as db:
                db.executescript(SCHEMA)
            self.recover_interrupted()
        except sqlite3.Error:
            logging.warning("无法初始化本机微信消息日志")

    def _write(self, sql, parameters=(), *, inbound_source=None, chat_id=None):
        try:
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                event_id = db.execute(sql, parameters).lastrowid
                if inbound_source is not None:
                    db.execute("""INSERT INTO event_link(sent_id, received_id)
                        SELECT ?, id FROM event WHERE chat_id=? AND source_id=? AND direction='received'""",
                        (event_id, chat_id, inbound_source))
                return event_id
        except sqlite3.Error:
            logging.warning("无法写入本机微信消息日志")
            return None

    def received(self, chat, sender, source_id, kind, text):
        self._write("""INSERT OR IGNORE INTO event
            (observed_at, chat_id, chat_name, direction, participant, kind, preview, state, source_id)
            VALUES (?, ?, ?, 'received', ?, ?, ?, 'received', ?)""",
            (observed_at(), chat["id"], chat["name"], preview(sender), kind, preview(text), source_id))

    def begin_send(self, job, kind, text, *, inbound_source=None):
        return self._write("""INSERT INTO event
            (observed_at, chat_id, chat_name, direction, participant, kind, preview, state)
            VALUES (?, ?, ?, 'sent', '', ?, ?, 'sending')""",
            (observed_at(), job["chat_id"], job["chat_name"], kind, preview(text)),
            inbound_source=inbound_source, chat_id=job["chat_id"])

    def finish_send(self, event_id, state):
        if event_id is not None:
            self._write("UPDATE event SET state=? WHERE id=? AND state='sending'", (state, event_id))

    def recover_interrupted(self):
        self._write("UPDATE event SET state='unknown' WHERE state='sending'")


def activity_page(ledger_path, *, chat_id=None, direction="all", before=None, at=None, query="", review=False,
                  include_source=False):
    if direction not in ("all", "received", "sent"):
        raise ValueError("日志方向无效")
    path = journal_path(ledger_path)
    if not path.is_file():
        return [], None
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            links = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_link'").fetchone()
            related = """CASE direction WHEN 'sent' THEN (SELECT received_id FROM event_link WHERE sent_id=e.id)
                ELSE (SELECT sent_id FROM event_link WHERE received_id=e.id ORDER BY sent_id DESC LIMIT 1) END""" if links else "NULL"
            source = ", source_id" if include_source else ""
            rows = db.execute(f"""SELECT id, observed_at, chat_id, chat_name, direction, participant, kind, preview, state,
                {related} AS related_event_id{source}
                FROM event e WHERE (? IS NULL OR chat_id=?) AND (?='all' OR direction=?)
                AND (? IS NULL OR id<?) AND (? IS NULL OR id<=?)
                AND (?='' OR instr(lower(preview), lower(?))>0 OR instr(lower(participant), lower(?))>0)
                AND (NOT ? OR (direction='sent' AND state IN ('unknown','sending')))
                ORDER BY id DESC LIMIT ?""",
                (chat_id, chat_id, direction, direction, before, before, at, at, query, query, query,
                 review, PAGE_SIZE + 1)).fetchall()
    except sqlite3.Error as error:
        raise ValueError("暂时无法读取本机消息日志") from error
    events = [dict(row) for row in rows[:PAGE_SIZE]]
    return events, events[-1]["id"] if len(rows) > PAGE_SIZE else None


def activity_summary(ledger_path):
    path = journal_path(ledger_path)
    if not path.is_file():
        return [], 0
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            groups = [dict(row) for row in db.execute("""SELECT chat_id, chat_name FROM event
                WHERE id IN (SELECT MAX(id) FROM event GROUP BY chat_id) ORDER BY chat_id""")]
            review = db.execute("SELECT COUNT(*) FROM event WHERE direction='sent' AND state IN ('unknown','sending')").fetchone()[0]
            return groups, review
    except sqlite3.Error as error:
        raise ValueError("暂时无法读取本机消息日志") from error
