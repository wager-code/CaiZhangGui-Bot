"""Run the SixCount dashboard on this computer."""

import argparse
import hmac
import json
import logging
import secrets
import socket
import sys
from zipfile import BadZipFile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_activity import activity_page
from sixcount_customers import CustomerAccounts
from sixcount_draws import source_status
from sixcount_import import MAX_FORWARD_BYTES, attachment_item, forward_items
from sixcount_ledger import DEFAULT_DB, Ledger, dumps
from sixcount_portal import AccessAccounts
from sixcount_report import bet_report_page, report_pages
from tools.draw_sync import collect_draw, watch_draw
from tools.listener_status import read_listener_status
from tools.media_import import MAX_ATTACHMENT_REQUEST, recognize_attachment
from tools.online_release import KINDS, ReleaseStore, maintenance, ready, release_root

FILES = {
    "/": ("dashboard.html", "text/html"),
    "/dashboard.css": ("dashboard.css", "text/css"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
    "/releases.js": ("releases.js", "text/javascript"),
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
    data["listener_problem"] = snapshot.get("problem") if snapshot else None
    data["outbound"] = snapshot.get("outbound") if snapshot else None
    data["reply_enabled"] = snapshot.get("reply_enabled") if snapshot else None
    return data


class DashboardServer(ThreadingHTTPServer):
    def __init__(self, port, ledger, auto_draw=False):
        self.ledger = ledger
        self.auto_draw = auto_draw
        self.portal_accounts = AccessAccounts(ledger)
        self.customer_accounts = CustomerAccounts(ledger)
        self.draw_preview_key = secrets.token_bytes(32)
        root = release_root()
        self.releases = ReleaseStore(root) if root is not None else None
        super().__init__(("127.0.0.1", port), DashboardHandler)

    def manual_draw_signature(self, period_id, numbers, draw_date):
        payload = dumps([period_id, numbers, draw_date]).encode("utf-8")
        return hmac.digest(self.draw_preview_key, payload, "sha256").hex()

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
        if target.path == "/api/releases":
            releases = self.server.releases
            self.send_json(HTTPStatus.OK, {"enabled": releases is not None, **(releases.report() if releases else {})})
        elif target.path in FILES:
            name, mime = FILES[target.path]
            self.send_bytes(HTTPStatus.OK, (ROOT / "web" / name).read_bytes(), mime)
        elif maintenance():
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "服务器正在升级，请稍后刷新"})
        elif target.path == "/api/customers":
            self.send_json(HTTPStatus.OK, self.server.customer_accounts.workspace())
        elif target.path == "/api/chat-command-aliases":
            try:
                chat_id = identifier(parse_qs(target.query).get("chat", [None])[0])
                self.send_json(HTTPStatus.OK, self.server.ledger.chat_command_aliases(chat_id))
            except RuleError as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        elif target.path == "/api/draws":
            query = parse_qs(target.query)
            try:
                rows, next_before = self.server.ledger.draw_periods(
                    query.get("region", [None])[0], query.get("issue", [""])[0],
                    identifier(query.get("before", [None])[0], optional=True))
                self.send_json(HTTPStatus.OK, {"rows": rows, "next_before": next_before, "sources": source_status()})
            except RuleError as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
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
        elif target.path in ("/api/orders", "/api/connections", "/api/message-log"):
            query = parse_qs(target.query)
            try:
                chat = identifier(query.get("chat", [None])[0], optional=True)
                before = identifier(query.get("before", [None])[0], optional=True)
                if target.path == "/api/orders":
                    data = self.server.ledger.search_orders(chat_id=chat, before=before,
                        text=query.get("q", [""])[0], status=query.get("status", ["all"])[0])
                elif target.path == "/api/connections":
                    data = connection_workspace(self.server.ledger, chat_id=chat, before=before,
                                                state=query.get("state", ["pending"])[0])
                else:
                    ledger = self.server.ledger
                    try:
                        events, next_before = activity_page(ledger.path, chat_id=chat, before=before,
                                                            direction=query.get("direction", ["all"])[0])
                    except ValueError as error:
                        raise RuleError(str(error)) from error
                    with ledger.connect() as db:
                        chats = [dict(row) for row in db.execute("SELECT id, name FROM chat ORDER BY name, id")]
                    data = {"chats": chats, "events": events, "next_before": next_before}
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
        if maintenance():
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "服务器正在升级，请稍后再试"})
            return
        try:
            if self.path.startswith("/api/releases/"):
                self.release_action()
                return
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
        except (RuleError, ValueError, RecursionError, BadZipFile) as exc:
            message = str(exc) if isinstance(exc, RuleError) else "请求格式无效"
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": message})
        except Exception:
            logging.exception("后台请求处理失败")
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "后台处理失败，请查看程序日志"})

    def release_action(self):
        store = self.server.releases
        parts = self.path.removeprefix("/api/releases/").split("/")
        if store is None or len(parts) != 2 or parts[0] not in KINDS or parts[1] not in ("stage", "apply"):
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "发布操作不可用"})
            return
        if self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
            self.send_json(HTTPStatus.FORBIDDEN, {"error": "请从本机工作台发布"})
            return
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or self.headers.get("Transfer-Encoding") or not lengths[0].isascii() or not lengths[0].isdecimal():
            raise RuleError("发布请求长度无效")
        kind, action = parts
        length = int(lengths[0])
        try:
            if action == "stage" and self.headers.get_content_type() == "application/octet-stream":
                self.connection.settimeout(30)
                store.stage(kind, self.rfile, length)
            elif action == "apply" and self.headers.get_content_type() == "application/json" and 0 < length <= 256:
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict) or set(body) != {"sha256"}:
                    raise ValueError("请指定候选版本")
                store.apply(kind, body["sha256"])
            else:
                raise ValueError("发布请求格式无效")
        except (ValueError, BadZipFile) as error:
            raise RuleError(str(error)) from error
        self.send_json(HTTPStatus.OK, store.report())

    def mutate(self, route, body):
        ledger = self.server.ledger
        if route in ("/api/chat-command-aliases", "/api/chat-command-aliases/delete"):
            chat_id = identifier(body.get("chat_id"))
            if "wechat_id" not in body or (body["wechat_id"] is not None and not isinstance(body["wechat_id"], str)):
                raise RuleError("请重新打开群指令设置")
            expected_id = body["wechat_id"]
            if route.endswith("/delete"):
                ledger.delete_command_alias(chat_id, expected_id, identifier(body.get("id")), identifier(body.get("revision")))
            else:
                alias_id = identifier(body.get("id"), optional=True)
                revision = identifier(body.get("revision")) if alias_id is not None else None
                ledger.save_command_alias(chat_id, expected_id, body.get("alias"), body.get("command"),
                                          alias_id=alias_id, revision=revision)
            return ledger.chat_command_aliases(chat_id)
        if route == "/api/scenario-risk":
            return ledger.scenario_risk(identifier(body.get("period_id")),
                                        identifier(body.get("chat"), optional=True), body.get("numbers"))
        if route == "/api/portal-accounts":
            return self.server.portal_accounts.create(
                body.get("name"), body.get("role"), identifier(body.get("chat"), optional=True), body.get("subject"))
        if route == "/api/portal-accounts/revoke":
            self.server.portal_accounts.revoke(identifier(body.get("id")))
            return {}
        if route == "/api/customers":
            return self.server.customer_accounts.create(
                body.get("name"), body.get("username"), body.get("password"), body.get("groups"))
        if route == "/api/customers/update":
            changes = {key: body[key] for key in ("name", "groups", "enabled", "password") if key in body}
            if not changes or None in changes.values():
                raise RuleError("请填写要修改的内容")
            return self.server.customer_accounts.update(identifier(body.get("id")),
                                                        identifier(body.get("revision")), **changes)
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
            period_id = identifier(body.get("period_id"))
            if "attempt" in body:
                ledger.confirm_collected_draw(period_id, body["attempt"])
            else:
                signature = body.get("review")
                numbers, draw_date = body.get("numbers"), body.get("date")
                if (not isinstance(signature, str) or len(signature) != 64 or not signature.isascii()
                        or not hmac.compare_digest(signature, self.server.manual_draw_signature(period_id, numbers, draw_date))):
                    raise RuleError("请先预览并核对本次录入的号码")
                ledger.store_draw(period_id, numbers, draw_date, "人工录入")
            return {}
        if route == "/api/draws/preview":
            period_id = identifier(body.get("period_id"))
            preview = ledger.preview_manual_draw(period_id, body.get("numbers"), body.get("date"))
            return preview | {"review": self.server.manual_draw_signature(period_id, preview["numbers"], preview["draw_date"])}
        if route == "/api/draws/sync":
            period_id = identifier(body.get("period_id"))
            candidate = collect_draw(ledger, period_id)
            if candidate is None:
                raise RuleError("该期采集状态已变更，请刷新后查看")
            return candidate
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
        ready("dashboard")
        stop = Event()
        if server.auto_draw:
            Thread(target=watch_draw, args=(server.ledger, stop), name="sixcount-draw", daemon=True).start()
        print(f"六叔统计机器人 http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


if __name__ == "__main__":
    main()
