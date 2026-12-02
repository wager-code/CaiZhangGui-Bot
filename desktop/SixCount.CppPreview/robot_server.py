"""Robot product client for the proposed server contract."""

import hashlib
import http.client
import json
import os
import ssl
import sys
from datetime import timezone
from email.utils import parsedate_to_datetime
from math import ceil
from pathlib import Path
from sqlite3 import Error as SQLiteError
from time import time
from urllib.parse import quote, urlsplit


MAX_RESPONSE = 1024 * 1024
MAX_REPLY_IMAGE = 16 * 1024 * 1024
MAX_LEASE_SECONDS = 60
MAX_TIMESTAMP = 7258118400


def retry_after_time(value):
    if not value:
        return 0
    value = value.strip()
    now = time()
    try:
        if value.isascii() and value.isdecimal():
            retry_at = ceil(now) + int(value)
        else:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            retry_at = int(date.timestamp())
    except (ValueError, OverflowError, OSError):
        return 0
    return retry_at if now < retry_at <= MAX_TIMESTAMP else 0


def read_snapshot(body, account, now):
    if body["wechat_account_id"] != account:
        raise ValueError("authorization account mismatch")
    lease = body["lease_expires_at"]
    if type(lease) is not int or not now < lease <= now + MAX_LEASE_SECONDS:
        raise ValueError("invalid authorization lease")
    groups = body["groups"]
    if not isinstance(groups, list):
        raise ValueError("invalid authorization list")
    seen = set()
    normalized = []
    for group in groups:
        room, revision = group["group_id"], group["revision"]
        enabled, revoked = group["enabled"], group["revoked"]
        begins, expires = group.get("begins_at"), group.get("expires_at")
        if (not isinstance(room, str) or not room.endswith("@chatroom") or len(room) > 180 or room in seen
                or not isinstance(revision, str) or not 0 < len(revision) <= 160
                or type(enabled) is not bool or type(revoked) is not bool):
            raise ValueError("invalid authorization group")
        if not ((begins is None and expires is None) or
                (type(begins) is int and type(expires) is int and 0 < begins <= expires <= MAX_TIMESTAMP)):
            raise ValueError("invalid authorization period")
        entry = {"group_id": room, "revision": revision, "enabled": enabled,
                 "revoked": revoked, "begins_at": begins or 0, "expires_at": expires or 0}
        if "monitoring_epoch" in group:
            epoch = group["monitoring_epoch"]
            if not isinstance(epoch, str) or len(epoch) > 160 or not epoch.strip():
                raise ValueError("invalid monitoring epoch")
            entry["monitoring_epoch"] = epoch
        seen.add(room)
        normalized.append(entry)
    return {"wechat_account_id": account, "lease_expires_at": lease, "groups": normalized}


class RobotServer:
    def __init__(self, url, token):
        endpoint = urlsplit(url)
        if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
                or endpoint.password is not None or endpoint.query or endpoint.fragment
                or not token or not token.isascii() or any(not 33 <= ord(c) <= 126 for c in token)):
            raise ValueError("invalid robot server configuration")
        self.host, self.port = endpoint.hostname, endpoint.port
        self.prefix = endpoint.path.rstrip("/")
        self.token = token
        self.context = ssl.create_default_context()
        self.upload_statuses = {}
        scope = json.dumps(["robot", self.host, self.port or 443, self.prefix, self.token])
        self.scope_key = hashlib.sha256(scope.encode()).hexdigest()

    @classmethod
    def configured(cls):
        url = os.environ.get("SIXCOUNT_ROBOT_SERVER_URL", "")
        token = os.environ.get("SIXCOUNT_ROBOT_DEVICE_TOKEN", "")
        return cls(url, token) if url or token else None

    def _post(self, endpoint, payload, consume):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        return self._request("POST", endpoint, json.dumps(payload).encode("utf-8"), headers, consume)

    def _request(self, method, endpoint, body, headers, consume):
        connection = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=4)
        try:
            connection.request(method, self.prefix + "/v1/robot/" + endpoint, body,
                               {"Authorization": "Bearer " + self.token, **headers})
            return consume(connection.getresponse())
        except (OSError, http.client.HTTPException):
            return {"status": "offline"}
        except (AttributeError, KeyError, TypeError, ValueError):
            return {"status": "invalid"}
        finally:
            connection.close()

    @staticmethod
    def _json(reply):
        data = reply.read(MAX_RESPONSE + 1)
        if len(data) > MAX_RESPONSE:
            raise ValueError("oversized robot response")
        return json.loads(data)

    def request(self, command):
        account = command["wechat_account_id"]
        operation = command["op"]
        if not isinstance(account, str) or not account or operation not in ("query", "change"):
            raise ValueError("invalid robot authorization operation")
        payload = {key: value for key, value in command.items() if key != "op"}
        def consume(reply):
            if reply.status == 401:
                return {"status": "auth_required"}
            if reply.status == 403:
                return {"status": "denied"}
            if reply.status in (408, 425, 429) or reply.status >= 500:
                return {"status": "offline"}
            if operation == "change" and reply.status in (400, 422):
                return {"status": "rejected"}
            if reply.status != 200 and not (operation == "change" and reply.status == 409):
                return {"status": "invalid"}
            snapshot = read_snapshot(self._json(reply), account, int(time()))
            return {"status": "conflict" if reply.status == 409 else "ok", "snapshot": snapshot}

        return self._post("authorizations/" + operation, payload, consume)

    @staticmethod
    def stage_authorization(store, command):
        if not all(isinstance(command[key], str) and command[key]
                   for key in ("wechat_account_id", "group_id", "operation_id", "revision", "operation")):
            raise ValueError("invalid local authorization change")
        if command["operation"] not in ("enable", "disable", "set", "add", "reduce", "clear"):
            raise ValueError("unknown local authorization change")
        return store.stage_authorization(command)

    def change_authorization(self, store, command):
        if not self.stage_authorization(store, command):
            return {"status": "busy"}
        account = command["wechat_account_id"]
        with store.authorization_lock(account) as acquired:
            if not acquired:
                return {"status": "deferred"}
            result = self.request(command)
            if result["status"] in ("ok", "conflict", "rejected"):
                store.finish_authorization(command, result.get("snapshot"))
            elif result["status"] in ("auth_required", "denied", "invalid"):
                store.record_authorization(account, None)
            return result

    def query_authorization(self, store, command):
        account = command["wechat_account_id"]
        with store.authorization_lock(account) as acquired:
            if not acquired:
                return {"status": "deferred"}
            result = self.request(command)
            if result["status"] in ("ok", "auth_required", "denied", "invalid"):
                store.record_authorization(account, result.get("snapshot"))
            return result

    def submit(self, packets):
        account = packets[0]["wechat_account_id"]
        keys = {(packet["group_id"], packet["source_message_id"]) for packet in packets}

        def consume(reply):
            if reply.status == 401:
                return {"status": "auth_required"}
            if reply.status == 403:
                return {"status": "denied"}
            if reply.status in (400, 413, 422):
                # Whole request errors cannot identify the bad row. Split the batch on retry.
                return {"status": "batch_rejected"}
            if reply.status in (429, 503):
                return {"status": "offline", "retry_at": retry_after_time(reply.getheader("Retry-After"))}
            if reply.status in (408, 425) or reply.status >= 500:
                return {"status": "offline"}
            if reply.status != 200:
                return {"status": "invalid"}
            body = self._json(reply)
            if body["wechat_account_id"] != account or not isinstance(body["results"], list):
                raise ValueError("invalid message acknowledgement scope")
            outcomes = {}
            seen = set()
            malformed = False
            for result in body["results"]:
                if not isinstance(result, dict):
                    malformed = True
                    continue
                room, source = result.get("group_id"), result.get("source_message_id")
                if not isinstance(room, str) or not isinstance(source, str) or (room, source) not in keys:
                    malformed = True
                    continue
                key = (room, source)
                if key in seen:
                    outcomes.pop(key, None)
                    malformed = True
                    continue
                seen.add(key)
                if result.get("wechat_account_id", account) != account:
                    malformed = True
                    continue
                status = result.get("status")
                receipt = result.get("receipt", "")
                if status in ("accepted", "duplicate") and isinstance(receipt, str) and 0 < len(receipt) <= 256:
                    outcomes[key] = ("accepted", receipt, "")
                elif status == "rejected":
                    reason = "permission" if result.get("reason") == "permission" else "server_rejected"
                    outcomes[key] = ("rejected", "", reason)
                elif status == "retry":
                    outcomes[key] = ("pending", "", "")
                else:
                    malformed = True
            if malformed and not outcomes:
                return {"status": "invalid"}
            return {"status": "partial_ack" if malformed else "ok", "outcomes": outcomes}

        return self._post("messages/submit", {"wechat_account_id": account, "messages": packets}, consume)

    @staticmethod
    def _reply_status(reply):
        if reply.status in (401, 403):
            return "denied"
        if reply.status in (408, 425, 429) or reply.status >= 500:
            return "offline"
        return "ok" if reply.status == 200 else "invalid"

    def claim_reply(self, account, room, request_id):
        def consume(reply):
            status = self._reply_status(reply)
            return {"status": status, "reply": self._json(reply)["reply"] if status == "ok" else None}

        return self._post("replies/claim", {"wechat_account_id": account, "group_id": room,
                                           "claim_request_id": request_id}, consume)

    def reply_asset(self, reply_id, asset_id):
        def consume(reply):
            status = self._reply_status(reply)
            if status != "ok":
                return {"status": status}
            content = reply.read(MAX_REPLY_IMAGE + 1)
            if (reply.getheader("Content-Type", "").split(";", 1)[0].lower().strip() != "image/png"
                    or len(content) > MAX_REPLY_IMAGE or not content.startswith(b"\x89PNG\r\n\x1a\n")):
                return {"status": "invalid"}
            return {"status": "ok", "content": content}

        path = f"replies/{quote(reply_id, safe='')}/assets/{quote(asset_id, safe='')}"
        return self._request("GET", path, None, {"Accept": "image/png"}, consume)

    def report_reply(self, result):
        return self._post("replies/result", result, lambda reply: {"status": self._reply_status(reply)})

    def drain(self, outbox, account):
        now = int(time())
        claim, rows = outbox.claim(now)
        if rows:
            packets = [packet for _, packet, _ in rows]
            reply = self.submit(packets)
            status, outcomes = reply["status"], reply.get("outcomes", {})
            isolate = status == "batch_rejected" and len(packets) > 1
            if status == "batch_rejected" and not isolate:
                packet = packets[0]
                outcomes[(packet["group_id"], packet["source_message_id"])] = ("rejected", "", "server_rejected")
            outbox.finish(claim, rows, outcomes, int(time()), isolate=isolate, retry_at=reply.get("retry_at", 0))
            self.upload_statuses[packets[0]["wechat_account_id"]] = status
        queue = outbox.snapshot(account)
        status = "retry_later" if queue["retry_at"] > int(time()) else self.upload_statuses.get(account, "idle")
        return {"status": status, "queue": queue}


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from robot_outbox import RobotOutbox
    from portable_settings import worker_data_root
    try:
        data_root = worker_data_root()
        server = RobotServer.configured()
    except (OSError, KeyError, TypeError, ValueError):
        server = None
    store = None
    for line in sys.stdin:
        try:
            command = json.loads(line)
            op = command["op"]
            if server and op in ("upload", "audit", "pending_changes", "query", "change", "stage_change"):
                store = store or RobotOutbox.for_server(server, data_root=data_root)
                if op == "upload":
                    result = server.drain(store, command["wechat_account_id"])
                elif op == "audit":
                    page = command["page"]
                    if type(page) is not int or page < 0:
                        raise ValueError("invalid queue audit page")
                    audit, subject = store.audit(page)
                    network = server.request({"op": "query", "wechat_account_id": subject})["status"] \
                        if subject and command.get("check_authorization") is True else "unchecked"
                    result = {"status": "ok", "audit": audit, "authorization": network}
                elif op == "pending_changes":
                    result = {"status": "ok", "changes": store.pending_authorizations()}
                elif op == "query":
                    result = server.query_authorization(store, command)
                elif op == "stage_change":
                    saved = server.stage_authorization(store, command | {"op": "change"})
                    result = {"status": "ok" if saved else "busy"}
                else:
                    result = server.change_authorization(store, command)
            else:
                result = server.request(command) if server else {"status": "configuration"}
        except (OSError, SQLiteError):
            result = {"status": "storage"}
        except (AttributeError, KeyError, TypeError, ValueError):
            result = {"status": "invalid"}
        print(json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
