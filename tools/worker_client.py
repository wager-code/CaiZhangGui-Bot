"""Submit connector events over HTTPS from a client with no business modules."""

import base64
import http.client
import json
import re
import ssl
from urllib.parse import urlsplit


MESSAGE_PATH = "/v1/messages"
CLAIM_PATH = "/v1/replies/claim"
RESULT_PATH = "/v1/replies/result"
STATUS_PATH = "/v1/status"
WORKER_PATHS = (MESSAGE_PATH, CLAIM_PATH, RESULT_PATH, STATUS_PATH)
ACCOUNT_PATHS = {path: path.replace("/v1/", "/v1/account/", 1) for path in WORKER_PATHS}
MAX_PACKET_BYTES = 1024 * 1024
MAX_REPLY_BYTES = 16 * 1024 * 1024
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43,128}\Z")
REQUEST_PATTERN = re.compile(r"[0-9a-f]{32}\Z")
REPLY_RESULTS = frozenset({"queued", "sent", "unknown"})


def valid_token(token):
    return isinstance(token, str) and TOKEN_PATTERN.fullmatch(token) is not None


def valid_request_id(value):
    return isinstance(value, str) and REQUEST_PATTERN.fullmatch(value) is not None


def worker_event_key(wechat_id, sort_seq, local_id, shard):
    return json.dumps([wechat_id, sort_seq, local_id, shard.strip()], ensure_ascii=False)


def _reply_event_key(wechat_id, source):
    if not isinstance(source, str) or len(source) > 240:
        return None
    match = re.fullmatch(r"wechat:([0-9]{1,19}):([0-9]{1,19})(?::(.*))?", source, flags=re.DOTALL)
    if match is None:
        return None
    seq, local_id = map(int, match.groups()[:2])
    if not 1 <= seq < 2**63 or not 1 <= local_id < 2**63:
        return None
    return worker_event_key(wechat_id, seq, local_id, match[3] or "")


class WorkerRequestError(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"服务器未受理请求（HTTP {status}）")


def authorization_denied(error):
    return isinstance(error, WorkerRequestError) and error.status in (401, 403, 412)


class WorkerClient:
    def __init__(self, origin, token, *, context=None, account=None):
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
                or url.path not in ("", "/") or url.query or url.fragment):
            raise ValueError("请配置 HTTPS 服务器地址")
        if not valid_token(token):
            raise ValueError("连接器访问令牌无效")
        if account is not None and (not isinstance(account, str) or not 1 <= len(account.strip()) <= 120):
            raise ValueError("请配置有效的机器人微信账号")
        port = url.port
        if port == 0:
            raise ValueError("HTTPS 服务器端口无效")
        self.host, self.port = url.hostname, port if port is not None else 443
        self._token = token
        self._account = account.strip() if account is not None else None
        self._context = context if context is not None else ssl.create_default_context()
        if self._context.verify_mode != ssl.CERT_REQUIRED or not self._context.check_hostname:
            raise ValueError("连接器必须校验 HTTPS 服务器证书和主机名")

    def submit(self, event):
        self._expect_accepted(self._post(MESSAGE_PATH, event))

    def ping(self, *, bindings=None):
        request = {} if bindings is None else {"chats": [
            {"chat_id": chat_id, "wechat_id": wechat_id} for chat_id, wechat_id in bindings.items()
        ]}
        self._expect_accepted(self._post(STATUS_PATH, request))

    def claim_reply(self, chat_id, wechat_id, request_id):
        if not valid_request_id(request_id):
            raise ValueError("回执领取标识无效")
        response = self._post(CLAIM_PATH, {"chat_id": chat_id, "wechat_id": wechat_id, "id": request_id},
                              limit=MAX_REPLY_BYTES)
        if not isinstance(response, dict) or "delivery" not in response:
            raise RuntimeError("服务器响应无效")
        delivery = response["delivery"]
        if delivery is None:
            return None
        if (not isinstance(delivery, dict) or (delivery.get("id"), delivery.get("chat_id"), delivery.get("wechat_id"))
                != (request_id, chat_id, wechat_id) or not isinstance(delivery.get("parts"), list)
                or not delivery["parts"]):
            raise RuntimeError("服务器回执或会话无效")
        parts = []
        for part in delivery["parts"]:
            if not isinstance(part, dict) or len(part) != 1:
                raise RuntimeError("服务器回执内容无效")
            if isinstance(part.get("text"), str):
                parts.append(part)
            elif isinstance(part.get("png"), str):
                try:
                    image = base64.b64decode(part["png"], validate=True)
                except ValueError as error:
                    raise RuntimeError("服务器回执图片无效") from error
                if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise RuntimeError("服务器回执图片无效")
                parts.append({"png": image})
            else:
                raise RuntimeError("服务器回执内容无效")
        result = {"id": request_id, "chat_id": chat_id, "wechat_id": wechat_id, "parts": parts}
        inbound = _reply_event_key(wechat_id, delivery.get("source_id"))
        if inbound is not None:
            result["inbound_source"] = inbound
        return result

    def report_reply(self, request_id, result):
        if not valid_request_id(request_id) or not isinstance(result, str) or result not in REPLY_RESULTS:
            raise ValueError("回执结果无效")
        self._expect_accepted(self._post(RESULT_PATH, {"id": request_id, "result": result}))

    @staticmethod
    def _expect_accepted(data):
        if not isinstance(data, dict) or len(data) != 1 or data.get("accepted") is not True:
            raise RuntimeError("服务器响应无效")

    def _post(self, path, data, *, limit=4096):
        if self._account is not None:
            path = ACCOUNT_PATHS[path]
            data = data | {"account": self._account}
        packet = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if not 1 <= len(packet) <= MAX_PACKET_BYTES:
            raise ValueError("提交的消息超过大小限制")
        connection = http.client.HTTPSConnection(self.host, self.port, context=self._context, timeout=10)
        try:
            connection.request("POST", path, body=packet, headers={
                "Authorization": f"Bearer {self._token}", "Content-Type": "application/json",
            })
            with connection.getresponse() as response:
                if response.status != 200:
                    raise WorkerRequestError(response.status)
                packet = response.read(limit + 1)
                if len(packet) > limit:
                    raise RuntimeError("服务器响应无效")
                try:
                    return json.loads(packet)
                except (ValueError, RecursionError) as error:
                    raise RuntimeError("服务器响应无效") from error
        finally:
            connection.close()
