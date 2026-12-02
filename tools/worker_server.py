"""Run the server-side, authenticated message intake for Windows connectors."""

import argparse
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import ssl
import sys
import time
from contextlib import closing
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_import import MAX_FORWARD_BYTES
from sixcount_ledger import Ledger, label
from tools.https_transport import BoundedTLSServer
from tools.online_release import HASH, ReleaseStore, maintenance, ready, release_root
from tools.desktop_accounts import DesktopSessions
from tools.wechat_connector import callback, reply_parts
from tools.worker_client import (ACCOUNT_PATHS, CLAIM_PATH, MAX_PACKET_BYTES, MAX_REPLY_BYTES, MESSAGE_PATH,
                                 REPLY_RESULTS, RESULT_PATH, WORKER_PATHS, valid_request_id, valid_token)


BOUND_ROUTES = {endpoint: path for path, endpoint in ACCOUNT_PATHS.items()}


class ScopeError(ValueError):
    pass


def encode_reply(ledger, job):
    parts = []
    size = 2048
    with closing(reply_parts(ledger, job)) as rendered:
        for payload, _ in rendered:
            if "image" in payload:
                with payload["image"].open("rb") as file:
                    image = file.read((MAX_REPLY_BYTES - size) * 3 // 4 + 1)
                part = {"png": base64.b64encode(image).decode("ascii")}
            else:
                part = payload
            encoded = json.dumps(part, ensure_ascii=False, separators=(",", ":"))
            size += len(encoded.encode("utf-8")) + 1
            if size > MAX_REPLY_BYTES:
                raise RuleError("回执超过单次传输限制")
            parts.append(encoded)
    if not parts:
        raise RuleError("回执没有可发送的内容")
    return "[" + ",".join(parts) + "]"


class WorkerServer(BoundedTLSServer):
    def __init__(self, address, ledger, tls, *, token, account_id, chat_ids):
        if not valid_token(token):
            raise ValueError("请设置有效的 SIXCOUNT_WORKER_TOKEN")
        self.ledger = ledger
        self.account_id = label(account_id, "连接器微信账号")
        self.chat_ids = frozenset(chat_ids)
        if not self.chat_ids or any(type(chat) is not int or not 1 <= chat < 2**63 for chat in self.chat_ids):
            raise ValueError("请配置服务器允许的会话编号")
        self._authorized = self._authorization_digest(f"Bearer {token}")
        self.desktop = DesktopSessions(ledger, self.account_id, self.chat_ids)
        root = release_root()
        self.releases = ReleaseStore(root) if root is not None else None
        super().__init__(address, WorkerHandler, tls)

    @staticmethod
    def _authorization_digest(header):
        return hashlib.sha256(header.encode("utf-8")).digest()

    def authorized(self, header):
        return hmac.compare_digest(self._authorized, self._authorization_digest(header))

    def verify_bindings(self, request):
        if not isinstance(request, dict) or request.keys() != {"chats"} or not isinstance(request["chats"], list):
            raise ValueError("状态请求格式无效")
        requested = {}
        for entry in request["chats"]:
            if not isinstance(entry, dict) or entry.keys() != {"chat_id", "wechat_id"}:
                raise ValueError("状态请求会话格式无效")
            chat_id, wechat_id = entry["chat_id"], entry["wechat_id"]
            if (type(chat_id) is not int or not 1 <= chat_id < 2**63 or chat_id in requested
                    or not isinstance(wechat_id, str) or not 1 <= len(wechat_id) <= 120):
                raise ValueError("状态请求会话格式无效")
            requested[chat_id] = wechat_id
        if not requested:
            raise ValueError("状态请求须包含会话绑定")
        allowed = {row["id"]: row["wechat_id"] for row in self.ledger.live_chats() if row["id"] in self.chat_ids}
        if any(allowed.get(chat_id) != wechat_id for chat_id, wechat_id in requested.items()):
            raise ScopeError("会话未授权")

    def submit(self, event):
        if not isinstance(event, dict):
            raise ValueError("消息格式无效")
        chat_id, timestamp = event.get("chat_id"), event.get("create_time")
        seq, local_id = event.get("sort_seq"), event.get("local_id")
        if any(type(value) is not int or not 1 <= value < 2**63 for value in (chat_id, timestamp, seq, local_id)):
            raise ValueError("消息编号或时间无效")
        if timestamp > time.time() + 60:
            raise ValueError("消息时间晚于服务器时间")
        try:
            wechat_id = label(event.get("wechat_id"), "微信会话标识")
            sender_key = label(event.get("sender_key"), "发送者标识")
            sender = label(event.get("sender"), "发送者")
            shard = label(event.get("shard", ""), "消息分片", 120, optional=True)
        except RuleError as error:
            raise ValueError(str(error)) from error
        kind, content = event.get("kind"), event.get("content", "")
        if kind not in ("text", "image", "voice", "app") or not isinstance(content, str):
            raise ValueError("消息类型或内容无效")
        if kind == "text" and not 1 <= len(content) <= 20000:
            raise ValueError("文本消息大小无效")
        if kind == "app" and len(content.encode("utf-8")) > MAX_FORWARD_BYTES:
            raise ValueError("转发消息超过大小限制")
        if kind in ("image", "voice") and content:
            raise ValueError("附件通知只提交类型和来源标识")

        room = self.ledger.chat_binding(chat_id, wechat_id) if chat_id in self.chat_ids else None
        if room is None:
            return False
        if sender_key != self.account_id:
            message = SimpleNamespace(attr="friend", type=kind, sender=sender, sender_wxid=sender_key,
                                      content=content, create_time=timestamp, sort_seq=seq, local_id=local_id, shard=shard)
            chat = SimpleNamespace(who=room["name"], _wxid=wechat_id)
            callback(self.ledger, room, 0, reply_account=self.account_id, raise_errors=True)(message, chat)
        return True

    def claim_reply(self, request):
        if not isinstance(request, dict) or not valid_request_id(request.get("id")):
            raise ValueError("回执领取标识无效")
        chat_id, wechat_id = request.get("chat_id"), request.get("wechat_id")
        if (type(chat_id) is not int or not 1 <= chat_id < 2**63
                or not isinstance(wechat_id, str) or not 1 <= len(wechat_id) <= 120):
            raise ValueError("会话编号无效")
        room = self.ledger.chat_binding(chat_id, wechat_id) if chat_id in self.chat_ids else None
        if room is None or not room["reply"]:
            raise ScopeError("会话未授权发送")
        request_id = request["id"]
        job = self.ledger.claim_wechat_reply(self.account_id, room["name"], wechat_id, chat_id=chat_id,
                                             delivery_id=request_id, worker_chat_ids=self.chat_ids)
        if job is None:
            return None
        payload = job.get("payload")
        if payload is None:
            payload = self.ledger.save_worker_reply(request_id, encode_reply(self.ledger, job))
        if payload is None:
            return None
        delivery = {"id": request_id, "chat_id": chat_id, "wechat_id": wechat_id, "parts": json.loads(payload)}
        if job["source_id"].startswith("wechat:"):
            delivery["source_id"] = job["source_id"]
        return delivery

    def report_reply(self, request, *, scope=None):
        if not isinstance(request, dict) or not valid_request_id(request.get("id")):
            raise ValueError("回执领取标识无效")
        result = request.get("result")
        if not isinstance(result, str) or result not in REPLY_RESULTS:
            raise ValueError("回执结果无效")
        if not self.ledger.finish_worker_reply(self.account_id, self.chat_ids if scope is None else scope, request["id"], result):
            raise RuleError("回执已变更，请核对发送状态")


class WorkerHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def handle(self):
        try:
            super().handle()
        except (ssl.SSLError, ConnectionError):
            pass

    def _json(self, status, body):
        packet = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(packet)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(packet)

    def do_GET(self):
        route = "/v1/updates/windows"
        store = self.server.releases
        if store is None or (self.path != route and not self.path.startswith(route + "/")):
            self._json(HTTPStatus.NOT_FOUND, {"error": "更新服务未启用"})
            return
        if maintenance():
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "服务器正在升级"})
            return
        headers = self.headers.get_all("Authorization", [])
        token = headers[0].removeprefix("Bearer ") if len(headers) == 1 and headers[0].startswith("Bearer ") else ""
        if not valid_token(token) or not self.server.desktop.resolve(token):
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "连接器未授权"})
            return
        if self.path == route:
            self._json(HTTPStatus.OK, store.catalog())
            return
        suffix = self.path.removeprefix(route + "/")
        digest = suffix.removesuffix(".zip")
        active = store.state().get("windows_active")
        if not suffix.endswith(".zip") or not HASH.fullmatch(digest) or not active or active["sha256"] != digest:
            self._json(HTTPStatus.NOT_FOUND, {"error": "客户端版本已变更，请重新检查更新"})
            return
        path = store.artifact(digest) / "package.zip"
        with path.open("rb") as file:
            if path.stat().st_size != active["size"]:
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "发布包暂不可用"})
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(active["size"]))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            while block := file.read(1024 * 1024):
                self.wfile.write(block)

    def do_POST(self):
        if maintenance():
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "服务器正在升级，消息可稍后补传"})
            return
        bound = self.path in BOUND_ROUTES
        path = BOUND_ROUTES.get(self.path, self.path)
        login = path == "/v1/desktop/login"
        session_route = path in ("/v1/desktop/profile", "/v1/desktop/logout")
        if path not in WORKER_PATHS and not login and not session_route:
            self._json(HTTPStatus.NOT_FOUND, {"error": "接口不存在"})
            return
        headers = self.headers.get_all("Authorization", [])
        header = headers[0] if len(headers) == 1 else ""
        token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
        device = not session_route and self.server.authorized(header)
        profile = None if device or login or not (bound or session_route) else self.server.desktop.resolve(token)
        if not login and not device and not profile:
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "连接器未授权"})
            return
        try:
            sizes = self.headers.get_all("Content-Length", [])
            if (len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdecimal()
                    or self.headers.get("Transfer-Encoding") is not None
                    or self.headers.get_content_type() != "application/json"):
                raise ValueError("请求格式无效")
            length = int(sizes[0])
            if not 1 <= length <= (4096 if login or session_route else MAX_PACKET_BYTES):
                raise ValueError("请求大小无效")
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError("请求体不完整")
            event = json.loads(data)
        except (ValueError, RecursionError, TimeoutError):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "消息请求格式无效"})
            return
        if bound and (not isinstance(event, dict) or event.pop("account", None) != self.server.account_id):
            self._json(HTTPStatus.PRECONDITION_FAILED, {"error": "机器人账号与服务器授权不符"})
            return
        try:
            if login:
                if not isinstance(event, dict) or set(event) != {"username", "password", "robot"}:
                    raise ValueError
                profile = self.server.desktop.login(**event)
                if profile is None:
                    self._json(HTTPStatus.UNAUTHORIZED, {"error": "账号、密码或机器人授权不符"})
                    return
                self._json(HTTPStatus.OK, profile)
                return
            if session_route:
                if event != {}:
                    raise ValueError
                if path.endswith("/logout"):
                    self.server.desktop.logout(token)
                self._json(HTTPStatus.OK, profile if path.endswith("/profile") else {"accepted": True})
                return
            scope = {g["chat_id"]: g["wechat_id"] for g in profile["groups"]} if profile else None
            if scope is not None and path in (MESSAGE_PATH, CLAIM_PATH):
                chat_id = event.get("chat_id")
                if type(chat_id) is not int or chat_id not in scope or scope[chat_id] != event.get("wechat_id"):
                    raise ScopeError
            if path == MESSAGE_PATH:
                if not self.server.submit(event):
                    raise ScopeError("会话未授权")
                response = {"accepted": True}
            elif path == CLAIM_PATH:
                response = {"delivery": self.server.claim_reply(event)}
            elif path == RESULT_PATH:
                self.server.report_reply(event, scope=scope)
                response = {"accepted": True}
            else:
                if event != {}:
                    if not bound:
                        raise ValueError("状态请求格式无效")
                    self.server.verify_bindings(event)
                    if scope is not None and any(scope.get(g["chat_id"]) != g["wechat_id"] for g in event["chats"]):
                        raise ScopeError
                response = {"accepted": True}
        except BlockingIOError:
            self._json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "登录请求较多，请稍后重试"})
        except ScopeError:
            self._json(HTTPStatus.FORBIDDEN, {"error": "会话未授权"})
        except RuleError:
            self._json(HTTPStatus.CONFLICT, {"error": "消息或会话状态需要核对"})
        except ValueError:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "消息字段无效"})
        except Exception as error:
            logging.error("连接器提交处理失败（%s）", type(error).__name__)
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "服务器暂时无法处理消息"})
        else:
            self._json(HTTPStatus.OK, response)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--cert", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--account", required=True)
    parser.add_argument("--chat", type=int, action="append", required=True)
    args = parser.parse_args(argv)
    try:
        address = ipaddress.IPv4Address(args.bind)
        if address.is_unspecified or address.is_multicast or not 0 <= args.port <= 65535:
            raise ValueError("请指定本机 IPv4 地址及有效端口")
        if not args.db.is_file():
            raise ValueError("请指定已经建立的 SixCount 账本")
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(args.cert, args.key)
        with WorkerServer((str(address), args.port), Ledger(args.db), tls,
                          token=os.getenv("SIXCOUNT_WORKER_TOKEN"), account_id=args.account, chat_ids=args.chat) as server:
            ready("worker")
            print(f"连接器 HTTPS 接口已监听 {address}:{server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
