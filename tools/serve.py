"""Run the SixCount dashboard on this computer."""

import argparse
import json
import logging
import socket
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_draws import fetch_draw, source_status
from sixcount_import import MAX_FORWARD_BYTES, attachment_item, forward_items
from sixcount_ledger import DEFAULT_DB, Ledger, dumps
from sixcount_portal import AccessAccounts
from sixcount_report import bet_report_page, report_pages
from tools.draw_sync import watch_draw
from tools.listener_status import read_listener_status
from tools.media_import import MAX_ATTACHMENT_REQUEST, recognize_attachment

FILES = {
    "/": ("dashboard.html", "text/html"),
    "/dashboard.css": ("dashboard.css", "text/css"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
}
MAX_REQUEST = 120_000
IMPORT_ROUTES = {"/api/imports", "/api/imports/attach"}


def identifier(value, optional=False):
    if optional and value in (None, ""):
        return None
    if type(value) not in (int, str) or not str(value).isascii() or not str(value).isdecimal():
        raise RuleError("编号格式无效")
    if len(str(value)) > 18 or int(value) < 1:
        raise RuleError("编号格式无效")
    return int(value)


def connection_workspace(ledger, *, chat_id, state, before):
    data = ledger.reply_workspace(chat_id=chat_id, state=state, before=before)
    snapshot = read_listener_status(ledger.path)
    sessions = snapshot.get("sessions", {}) if snapshot else {}
    for chat in data["chats"]:
        binding = chat.pop("wechat_id")
        if not chat["enabled"]:
            chat["connection"] = {"state": "disabled"}
        elif not binding:
            chat["connection"] = {"state": "unbound"}
        elif not snapshot:
            chat["connection"] = {"state": "stopped"}
        else:
            chat["connection"] = sessions.get(binding) or {"state": "checking"}
    data["listener_active"] = snapshot is not None
    data["outbound"] = snapshot.get("outbound") if snapshot else None
    data["reply_enabled"] = snapshot.get("reply_enabled") if snapshot else None
    return data


class DashboardServer(ThreadingHTTPServer):
    def __init__(self, port, ledger, auto_draw=False):
        self.ledger = ledger
        self.auto_draw = auto_draw
        self.portal_accounts = AccessAccounts(ledger)
        super().__init__(("127.0.0.1", port), DashboardHandler)

    def server_bind(self):
        if sys.platform == "win32":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send_bytes(self, status, payload, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def send_json(self, status, value):
        self.send_bytes(status, dumps(value).encode("utf-8"), "application/json")

    def guarded(self):
        port = self.server.server_port
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if host not in hosts or (origin and origin != f"http://{host}"):
            self.send_json(HTTPStatus.FORBIDDEN, {"error": "请从本机工作台访问"})
            return False
        return True

    def do_GET(self):
        if not self.guarded():
            return
        target = urlsplit(self.path)
        if target.path in FILES:
            name, mime = FILES[target.path]
            self.send_bytes(HTTPStatus.OK, (ROOT / "web" / name).read_bytes(), mime)
        elif target.path == "/api/portal-accounts":
            query = parse_qs(target.query)
            role = query.get("role", [None])[0]
            access = self.server.portal_accounts
            try:
                if role is None:
                    result = {"accounts": access.list()}
                else:
                    chat = identifier(query.get("chat", [None])[0], optional=True)
                    result = {"subjects": access.subjects(role, chat)}
                self.send_json(HTTPStatus.OK, result)
            except RuleError as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        elif target.path in ("/api/chat-rates", "/api/transfers", "/api/recipient-statement"):
            query = parse_qs(target.query)
            try:
                if target.path == "/api/chat-rates":
                    data = self.server.ledger.chat_rates(identifier(query.get("chat", [None])[0]))
                elif target.path == "/api/transfers":
                    data = self.server.ledger.transfer_history(identifier(query.get("entry_id", [None])[0]))
                else:
                    data = self.server.ledger.recipient_workspace(identifier(query.get("period", [None])[0]),
                                                                  query.get("recipient", [None])[0])
                self.send_json(HTTPStatus.OK, data)
            except RuleError as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        elif target.path in ("/api/orders", "/api/connections"):
            query = parse_qs(target.query)
            try:
                chat = identifier(query.get("chat", [None])[0], optional=True)
                before = identifier(query.get("before", [None])[0], optional=True)
                if target.path == "/api/orders":
                    data = self.server.ledger.search_orders(chat_id=chat, before=before,
                        text=query.get("q", [""])[0], status=query.get("status", ["all"])[0])
                else:
                    data = connection_workspace(self.server.ledger, chat_id=chat, before=before,
                                                state=query.get("state", ["pending"])[0])
                self.send_json(HTTPStatus.OK, data)
            except RuleError as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        elif target.path in ("/api/overview", "/api/report"):
            query = parse_qs(target.query)
            try:
                period = identifier(query.get("period", [None])[0], optional=True)
                chat = identifier(query.get("chat", [None])[0], optional=True)
                data = self.server.ledger.overview(period, chat)
                if target.path == "/api/report":
                    kind = query.get("kind", ["summary"])[0]
                    if kind not in ("summary", "bet"):
                        raise RuleError("报表类型无效")
                    pages = [bet_report_page(data)] if kind == "bet" else list(report_pages(data))
                    self.send_json(HTTPStatus.OK, {"pages": pages})
                else:
                    self.send_json(HTTPStatus.OK, data | {"sources": source_status(), "auto_draw": self.server.auto_draw})
            except RuleError as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        else:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "页面不存在"})

    def do_POST(self):
        if not self.guarded():
            return
        try:
            if self.headers.get_content_type() != "application/json":
                raise RuleError("请求须使用 JSON")
            length = int(self.headers.get("Content-Length", 0))
            limit = MAX_ATTACHMENT_REQUEST if self.path in IMPORT_ROUTES else MAX_REQUEST
            if not 1 <= length <= limit:
                raise RuleError("请求大小无效")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise RuleError("请求格式无效")
            self.send_json(HTTPStatus.OK, self.mutate(self.path, body))
        except (RuleError, ValueError, RecursionError) as exc:
            message = str(exc) if isinstance(exc, RuleError) else "请求格式无效"
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": message})
        except Exception:
            logging.exception("后台请求处理失败")
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "后台处理失败，请查看程序日志"})

    def mutate(self, route, body):
        ledger = self.server.ledger
        if route == "/api/scenario-risk":
            return ledger.scenario_risk(identifier(body.get("period_id")),
                                        identifier(body.get("chat"), optional=True), body.get("numbers"))
        if route == "/api/portal-accounts":
            return self.server.portal_accounts.create(
                body.get("name"), body.get("role"), identifier(body.get("chat"), optional=True), body.get("subject"))
        if route == "/api/portal-accounts/revoke":
            self.server.portal_accounts.revoke(identifier(body.get("id")))
            return {}
        if route in ("/api/transfers", "/api/recipient-cash"):
            token = body.get("request_id")
            if not isinstance(token, str) or len(token) != 36:
                raise RuleError("登记标识无效")
            request_id = UUID(token).hex
            if route == "/api/transfers":
                return ledger.register_transfer(identifier(body.get("entry_id")), body.get("revision"),
                                                body.get("recipient"), body.get("lines"), request_id)
            return ledger.record_recipient_cash(identifier(body.get("period_id")), body.get("recipient"),
                                                body.get("direction"), body.get("amount"), body.get("note"), request_id)
        if route == "/api/transfers/void":
            return ledger.void_transfer(identifier(body.get("id")), body.get("reason"))
        if route == "/api/recipient-cash/void":
            return ledger.void_recipient_cash(identifier(body.get("id")), body.get("reason"))
        if route == "/api/chats":
            chat_id = ledger.save_chat(body.get("name"), body.get("kind"), body.get("region"),
                                       body.get("enabled", False), body.get("wechat_id", ""),
                                       body.get("reply", False), body.get("operator_id", ""),
                                       identifier(body.get("id"), optional=True), rate_editor_id=body.get("rate_editor_id"))
            return {"id": chat_id}
        if route == "/api/periods":
            return {"id": ledger.create_period(body.get("region"), body.get("issue"), body.get("date"), body.get("cutoff"))}
        if route == "/api/periods/cutoff":
            ledger.set_period_cutoff(identifier(body.get("period_id")), body.get("cutoff"))
            return {}
        if route == "/api/periods/close":
            ledger.close_period(identifier(body.get("period_id")))
            return {}
        if route == "/api/messages":
            token = body.get("submission_id")
            if not isinstance(token, str) or len(token) != 36:
                raise RuleError("录入标识格式无效")
            return ledger.ingest(identifier(body.get("chat_id")), "manual:" + UUID(token).hex, body.get("sender"), body.get("body"))
        if route in IMPORT_ROUTES:
            kind = body.get("kind")
            if kind not in ("forward", "image", "voice"):
                raise RuleError("该导入类型暂不支持")
            if route == "/api/imports/attach":
                if kind == "forward":
                    raise RuleError("请选择对应类型的附件")
                message_id = identifier(body.get("id"))
                attachment = recognize_attachment(kind, body.get("filename"), body.get("attachment"))
                return ledger.attach_import(message_id, kind, attachment)
            token = body.get("submission_id")
            if not isinstance(token, str) or len(token) != 36:
                raise RuleError("导入标识格式无效")
            source_id = "import:" + UUID(token).hex
            chat_id = identifier(body.get("chat_id"))
            sender = body.get("sender")
            attachment = None
            if kind == "forward":
                content = body.get("content")
                if not isinstance(content, str) or len(content) > MAX_FORWARD_BYTES:
                    raise RuleError("请提供有效的合并转发 XML")
                items = forward_items(content)
                if items is None:
                    raise RuleError("该 XML 不是合并转发记录")
            else:
                items = [attachment_item(kind)]
                attachment = recognize_attachment(kind, body.get("filename"), body.get("attachment"))
            return ledger.stage_imports(chat_id, source_id, sender, items, attachment=attachment)
        if route == "/api/review":
            return ledger.review(identifier(body.get("id")), body.get("body"))
        if route == "/api/imports/review-action":
            return ledger.change_import_review(identifier(body.get("id")), body.get("revision"),
                                               body.get("action"), body.get("reason"))
        if route == "/api/orders/change":
            return ledger.change_order(identifier(body.get("id")), body.get("revision"), body.get("action"),
                                       body.get("reason"), body.get("body"))
        if route == "/api/replies/review":
            return ledger.review_reply(identifier(body.get("id")), body.get("state"), body.get("attempt"),
                                       body.get("action"), body.get("reason"), body.get("checked"))
        if route == "/api/draws":
            ledger.store_draw(identifier(body.get("period_id")), body.get("numbers"), body.get("date"), "人工录入")
            return {}
        if route == "/api/draws/sync":
            period_id = identifier(body.get("period_id"))
            with ledger.connect() as db:
                period = db.execute("SELECT region, issue FROM period WHERE id=?", (period_id,)).fetchone()
            if period is None:
                raise RuleError("期号不存在")
            numbers, date, source = fetch_draw(period["region"], period["issue"])
            ledger.store_draw(period_id, numbers, date, source, expected_issue=period["issue"], expected_region=period["region"])
            return {}
        if route == "/api/rates":
            ledger.update_rates(body.get("rates"), body.get("cycle"))
            return {}
        raise RuleError("操作不存在")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    workspace = parser.add_mutually_exclusive_group()
    workspace.add_argument("--db", type=Path)
    workspace.add_argument("--demo", action="store_true", help="仅使用独立的演示账本")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--auto-draw", action="store_true", help="每两分钟检查当前新澳和香港期号的开奖结果")
    args = parser.parse_args()
    ledger = Ledger(DEFAULT_DB.with_name("demo.sqlite3") if args.demo else args.db or DEFAULT_DB)
    if args.demo:
        from demo_data import seed
        seed(ledger)
    run_dashboard(DashboardServer(args.port, ledger, args.auto_draw and not args.demo))


def run_dashboard(server):
    with server:
        stop = Event()
        if server.auto_draw:
            Thread(target=watch_draw, args=(server.ledger, stop), name="sixcount-draw", daemon=True).start()
        print(f"SixCount http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


if __name__ == "__main__":
    main()
