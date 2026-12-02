"""Serve access-controlled mobile views over HTTPS on a configured interface."""

import argparse
import hashlib
import ipaddress
import json
import re
import secrets
import ssl
import sys
from collections import deque
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic
from urllib.parse import parse_qs, urlsplit

ROOT = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_customers import CustomerAccounts, CustomerGrant, CustomerSessionChanged
from sixcount_ledger import DEFAULT_DB, Ledger, dumps
from sixcount_portal import AccessAccounts, RISK_ROLES, ROLES, account_scenario, account_workspace
from tools.https_transport import BoundedTLSServer
from tools.online_release import maintenance, ready
from tools.serve import identifier


COOKIE = "__Host-SixCount"
ACCOUNT_HEADER = "X-SixCount-Account"
SESSION_AGE = 12 * 60 * 60
MAX_SESSIONS = 500
PORTAL_FILES = {"/": ("portal.html", "text/html"), "/portal.css": ("portal.css", "text/css"),
                "/portal.js": ("portal.js", "text/javascript"), "/portal.svg": ("portal.svg", "image/svg+xml")}
HOST = re.compile(r"(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z")


class PortalServer(BoundedTLSServer):
    def __init__(self, address, host, ledger, tls, *, public_port=None):
        if not isinstance(host, str) or not HOST.fullmatch(host):
            raise RuleError("访问主机名无效")
        if public_port is not None and not 1 <= public_port <= 65535:
            raise RuleError("对外 HTTPS 端口无效")
        self.ledger = ledger
        self.accounts = AccessAccounts(ledger)
        self.customers = CustomerAccounts(ledger)
        self.sessions = {}
        self.session_lock = Lock()
        self.password_slots = BoundedSemaphore(2)
        self.password_attempts = deque()
        super().__init__(address, PortalHandler, tls)
        origin_port = self.server_port if public_port is None else public_port
        self.authority = host.lower() + (f":{origin_port}" if origin_port != 443 else "")
        self.origin = "https://" + self.authority

    def issue_session(self, grant, *, replaces=None):
        token = secrets.token_urlsafe(32)
        previous = self._token_hash(replaces) if AccessAccounts.valid_code(replaces) else None
        now = monotonic()
        with self.session_lock:
            self.sessions = {key: value for key, value in self.sessions.items() if value[1] > now}
            if len(self.sessions) >= MAX_SESSIONS and previous not in self.sessions:
                raise RuleError("当前会话已满，请稍后再试")
            self.sessions.pop(previous, None)
            self.sessions[self._token_hash(token)] = (grant, now + SESSION_AGE)
        return token

    def password_login(self, username, password):
        now = monotonic()
        with self.session_lock:
            while self.password_attempts and self.password_attempts[0] <= now - 60:
                self.password_attempts.popleft()
            if len(self.password_attempts) >= 60 or not self.password_slots.acquire(blocking=False):
                raise BlockingIOError
            self.password_attempts.append(now)
        try:
            return self.customers.authenticate(username, password)
        finally:
            self.password_slots.release()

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
        original = session[0]
        grant = (self.customers.active(original.account, original.revision) if isinstance(original, CustomerGrant)
                 else self.accounts.active(original.id))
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

    def _json(self, status, body, *, session=None):
        cookie = None if session is None else (
            f"{COOKIE}={session}; Max-Age={SESSION_AGE}; Path=/; Secure; HttpOnly; SameSite=Strict")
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
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "请重新登录"})
            return None
        expected = self.headers.get(ACCOUNT_HEADER)
        if expected is not None and expected != str(grant.id):
            self._json(HTTPStatus.CONFLICT, {"error": "查账账号已切换，请重新读取账本"})
            return None
        return grant

    def do_GET(self):
        if not self._accept():
            return
        if maintenance():
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "服务器正在升级，请稍后刷新"})
            return
        target = urlsplit(self.path)
        if target.path in PORTAL_FILES:
            name, mime = PORTAL_FILES[target.path]
            self._send(HTTPStatus.OK, (ROOT / "web" / name).read_bytes(), mime)
        elif target.path == "/api/profile":
            grant = self.server.grant(self._cookie())
            self._json(HTTPStatus.OK, {"profile": grant.profile() if grant else None})
        elif target.path == "/api/workspace":
            grant = self._signed_in()
            if grant is None:
                return
            query = parse_qs(target.query)
            try:
                data = account_workspace(
                    self.server.ledger, grant,
                    identifier(query.get("period", [None])[0], optional=True),
                    query.get("q", [""])[0], identifier(query.get("before", [None])[0], optional=True),
                    chat=identifier(query.get("group", [None])[0], optional=True))
            except CustomerSessionChanged as error:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": str(error)})
                return
            except RuleError as error:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            self._json(HTTPStatus.OK, data)
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "页面不存在"})

    def do_POST(self):
        if not self._accept(writing=True):
            return
        if maintenance():
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "服务器正在升级，请稍后再试"})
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
                if set(body) == {"username", "password"}:
                    grant = self.server.password_login(body["username"], body["password"])
                    message = "账号或密码错误，或账号当前不可用"
                elif set(body) == {"code"}:
                    grant = self.server.accounts.authenticate(body["code"])
                    message = "访问码错误或已撤销"
                else:
                    raise RuleError("请选择登录方式")
                if grant is None:
                    self._json(HTTPStatus.UNAUTHORIZED, {"error": message})
                    return
                session = self.server.issue_session(grant, replaces=self._cookie())
                self._json(HTTPStatus.OK, {"profile": grant.profile()}, session=session)
            elif path == "/api/logout":
                if self.headers.get(ACCOUNT_HEADER) is not None and self._signed_in() is None:
                    return
                self.server.forget(self._cookie())
                # Only login changes the cookie, so a late logout cannot erase a newer login.
                self._json(HTTPStatus.OK, {})
            else:
                grant = self._signed_in()
                if grant is not None and grant.role not in RISK_ROLES:
                    self._json(HTTPStatus.FORBIDDEN, {"error": "当前账号没有风险试算权限"})
                elif grant is not None:
                    result = account_scenario(self.server.ledger, grant, identifier(body.get("period_id")),
                                              body.get("numbers"))
                    self._json(HTTPStatus.OK, result)
        except BlockingIOError:
            self._json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "登录请求较多，请稍后重试"})
        except (ValueError, RecursionError) as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error) if isinstance(error, RuleError) else "请求格式无效"})


def main(argv=None, *, default_db=DEFAULT_DB):
    parser = argparse.ArgumentParser(description=__doc__, prog="六叔统计机器人 portal")
    actions = parser.add_subparsers(dest="action", required=True)
    serve = actions.add_parser("serve")
    serve.add_argument("--bind", default="127.0.0.1")
    serve.add_argument("--host", required=True)
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--public-port", type=int, help="反向代理公开的 HTTPS 端口，默认与监听端口相同")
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
            raise RuleError("请指定已经建立的六叔统计机器人账本")
        ledger = Ledger(args.db)
        if args.action == "serve":
            address = ipaddress.IPv4Address(args.bind)
            if address.is_unspecified or address.is_multicast or not 0 <= args.port <= 65535:
                raise RuleError("请指定本机 IPv4 地址及有效端口")
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_cert_chain(args.cert, args.key)
            with PortalServer((str(address), args.port), args.host, ledger, tls, public_port=args.public_port) as server:
                ready("portal")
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
