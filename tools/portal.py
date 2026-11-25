"""Serve access-controlled mobile views over HTTPS on a configured interface."""

import argparse
import hashlib
import ipaddress
import json
import re
import secrets
import ssl
import sys
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit

ROOT = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_ledger import DEFAULT_DB, Ledger, dumps
from sixcount_portal import AccessAccounts, RISK_ROLES, ROLES, account_scenario, account_workspace
from tools.serve import identifier


COOKIE = "__Host-SixCount"
SESSION_AGE = 12 * 60 * 60
MAX_SESSIONS = 500
PORTAL_FILES = {"/": ("portal.html", "text/html"), "/portal.css": ("portal.css", "text/css"),
                "/portal.js": ("portal.js", "text/javascript"), "/portal.svg": ("portal.svg", "image/svg+xml")}
HOST = re.compile(r"(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z")


class PortalServer(ThreadingHTTPServer):
    def __init__(self, address, host, ledger, tls):
        if not isinstance(host, str) or not HOST.fullmatch(host):
            raise RuleError("访问主机名无效")
        self.ledger = ledger
        self.accounts = AccessAccounts(ledger)
        self.tls = tls
        self.sessions = {}
        self.session_lock = Lock()
        self.capacity = BoundedSemaphore(24)
        super().__init__(address, PortalHandler)
        self.authority = host.lower() + (f":{self.server_port}" if self.server_port != 443 else "")
        self.origin = "https://" + self.authority

    def get_request(self):
        connection, address = super().get_request()
        try:
            connection.settimeout(10)
            return self.tls.wrap_socket(connection, server_side=True, do_handshake_on_connect=False), address
        except OSError:
            connection.close()
            raise

    def process_request(self, request, address):
        if not self.capacity.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.capacity.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.capacity.release()

    def issue_session(self, grant):
        token = secrets.token_urlsafe(32)
        now = monotonic()
        with self.session_lock:
            self.sessions = {key: value for key, value in self.sessions.items() if value[1] > now}
            if len(self.sessions) >= MAX_SESSIONS:
                raise RuleError("当前会话已满，请稍后再试")
            self.sessions[self._token_hash(token)] = (grant.id, now + SESSION_AGE)
        return token

    def grant(self, token):
        if not AccessAccounts.valid_code(token):
            return None
        key = self._token_hash(token)
        with self.session_lock:
            session = self.sessions.get(key)
            if session is None:
                return None
            if session[1] <= monotonic():
                self.sessions.pop(key, None)
                return None
        grant = self.accounts.active(session[0])
        if grant is None:
            self.forget(token)
        return grant

    def forget(self, token):
        if AccessAccounts.valid_code(token):
            with self.session_lock:
                self.sessions.pop(self._token_hash(token), None)

    @staticmethod
    def _token_hash(token):
        return hashlib.sha256(token.encode("ascii")).digest()


class PortalHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def handle(self):
        try:
            super().handle()
        except (ssl.SSLError, ConnectionError):
            # Clients can reject a certificate or close a speculative connection before HTTP.
            pass

    def _send(self, status, body, mime, *, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, body, *, session=None, forget=False):
        cookie = None
        if session is not None or forget:
            age = SESSION_AGE if session is not None else 0
            cookie = f"{COOKIE}={session or ''}; Max-Age={age}; Path=/; Secure; HttpOnly; SameSite=Strict"
        self._send(status, dumps(body).encode("utf-8"), "application/json", cookie=cookie)

    def _accept(self, *, writing=False):
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin")
        if host != self.server.authority or (writing and origin != self.server.origin):
            self._json(HTTPStatus.FORBIDDEN, {"error": "请使用配置的 HTTPS 访问地址"})
            return False
        return True

    def _cookie(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        field = cookies.get(COOKIE)
        return field.value if field is not None else None

    def _signed_in(self):
        grant = self.server.grant(self._cookie())
        if grant is None:
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "请重新登录"}, forget=True)
        return grant

    def do_GET(self):
        if not self._accept():
            return
        target = urlsplit(self.path)
        if target.path in PORTAL_FILES:
            name, mime = PORTAL_FILES[target.path]
            self._send(HTTPStatus.OK, (ROOT / "web" / name).read_bytes(), mime)
        elif target.path == "/api/profile":
            grant = self.server.grant(self._cookie())
            self._json(HTTPStatus.OK, {"profile": grant.profile() if grant else None}, forget=grant is None)
        elif target.path == "/api/workspace":
            grant = self._signed_in()
            if grant is None:
                return
            query = parse_qs(target.query)
            try:
                data = account_workspace(
                    self.server.ledger, grant,
                    identifier(query.get("period", [None])[0], optional=True),
                    query.get("q", [""])[0], identifier(query.get("before", [None])[0], optional=True))
            except RuleError as error:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            self._json(HTTPStatus.OK, data)
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "页面不存在"})

    def do_POST(self):
        if not self._accept(writing=True):
            return
        path = urlsplit(self.path).path
        if path not in ("/api/login", "/api/logout", "/api/scenario"):
            self._json(HTTPStatus.NOT_FOUND, {"error": "操作不存在"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 1 <= length <= 4096:
                raise RuleError("请求格式无效")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise RuleError("请求格式无效")
            if path == "/api/login":
                grant = self.server.accounts.authenticate(body.get("code"))
                if grant is None:
                    self._json(HTTPStatus.UNAUTHORIZED, {"error": "访问码错误或已撤销"})
                    return
                session = self.server.issue_session(grant)
                self.server.forget(self._cookie())
                self._json(HTTPStatus.OK, {"profile": grant.profile()}, session=session)
            elif path == "/api/logout":
                self.server.forget(self._cookie())
                self._json(HTTPStatus.OK, {}, forget=True)
            else:
                grant = self._signed_in()
                if grant is not None and grant.role not in RISK_ROLES:
                    self._json(HTTPStatus.FORBIDDEN, {"error": "当前账号没有风险试算权限"})
                elif grant is not None:
                    result = account_scenario(self.server.ledger, grant, identifier(body.get("period_id")),
                                              body.get("numbers"))
                    self._json(HTTPStatus.OK, result)
        except (ValueError, RecursionError) as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error) if isinstance(error, RuleError) else "请求格式无效"})


def main(argv=None, *, default_db=DEFAULT_DB):
    parser = argparse.ArgumentParser(description=__doc__, prog="SixCount portal")
    actions = parser.add_subparsers(dest="action", required=True)
    serve = actions.add_parser("serve")
    serve.add_argument("--bind", default="127.0.0.1")
    serve.add_argument("--host", required=True)
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--cert", type=Path, required=True)
    serve.add_argument("--key", type=Path, required=True)
    create = actions.add_parser("create")
    create.add_argument("--name", required=True)
    create.add_argument("--role", choices=tuple(ROLES), required=True)
    create.add_argument("--chat", type=int)
    create.add_argument("--subject")
    accounts = actions.add_parser("list")
    revoke = actions.add_parser("revoke")
    revoke.add_argument("id", type=int)
    for action in (serve, create, accounts, revoke):
        action.add_argument("--db", type=Path, default=default_db)
    args = parser.parse_args(argv)
    try:
        if not args.db.is_file():
            raise RuleError("请指定已经建立的 SixCount 账本")
        ledger = Ledger(args.db)
        if args.action == "serve":
            address = ipaddress.IPv4Address(args.bind)
            if address.is_unspecified or address.is_multicast or not 0 <= args.port <= 65535:
                raise RuleError("请指定本机 IPv4 地址及有效端口")
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_cert_chain(args.cert, args.key)
            with PortalServer((str(address), args.port), args.host, ledger, tls) as server:
                print(f"手机查账 {server.origin}", flush=True)
                server.serve_forever()
        else:
            access = AccessAccounts(ledger)
            if args.action == "create":
                print(dumps(access.create(args.name, args.role, args.chat, args.subject)))
            elif args.action == "list":
                print(dumps(access.list()))
            else:
                access.revoke(identifier(args.id))
                print("账号已撤销")
    except KeyboardInterrupt:
        return
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
