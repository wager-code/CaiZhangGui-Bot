"""Read shared knowledge and draws with a separate, in-memory desktop session."""

import http.client
import json
import os
import re
import ssl
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from portable_update import PortableUpdate
from portable_settings import worker_data_root


MAX_RESPONSE = 2 * 1024 * 1024
REGIONS = {"Macau": "新澳门", "OldMacau": "老澳门", "HK": "香港"}


def draw_line(row):
    numbers = row["numbers"]
    if len(numbers) != 7 or len(set(numbers)) != 7 or any(type(n) is not int or not 1 <= n <= 49 for n in numbers):
        raise ValueError("invalid draw numbers")
    label = REGIONS[row["region"]]
    regular = " ".join(f"{n:02d}" for n in numbers[:6])
    day = row["date"].split("T", 1)[0]
    return f"{label}  {day}  第 {row['period']} 期\n{regular}  特码 {numbers[-1]:02d}"


class DesktopCloud:
    def __init__(self, url, robot, data_root=None):
        endpoint = urlsplit(url)
        if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
                or endpoint.password is not None or endpoint.query or endpoint.fragment):
            raise ValueError("invalid desktop configuration")
        self.host, self.port = endpoint.hostname, endpoint.port
        self.base_path = endpoint.path.rstrip("/")
        self.prefix = self.base_path + "/v1/desktop/"
        self.robot = robot
        self.token = ""
        self.username = None
        self.bound_robot = None
        self.context = ssl.create_default_context()
        self.update = PortableUpdate(self, data_root)

    def request(self, path, body=None):
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=8)
        try:
            connection.request("GET" if body is None else "POST", self.prefix + path, payload, headers)
            with connection.getresponse() as reply:
                if reply.status == 403 and path == "login" and body and "robot" in body:
                    return "scope_denied", None
                if reply.status in (401, 403):
                    return "denied", None
                if reply.status == 429:
                    return "limited", None
                if reply.status >= 500:
                    return "offline", None
                if reply.status != 200 or reply.headers.get_content_type() != "application/json":
                    return "invalid", None
                raw = reply.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise ValueError("oversized desktop response")
                return "ok", json.loads(raw)
        except (OSError, http.client.HTTPException):
            return "offline", None
        finally:
            connection.close()

    def execute(self, command):
        operation = command["op"]
        if operation == "login":
            if self.token:
                return {"status": "invalid"}
            username = command["username"]
            bind = command.get("bind_robot", bool(self.robot))
            if type(bind) is not bool or (bind and not self.robot):
                return {"status": "configuration"}
            robot = self.robot if bind else None
            payload = {"username": username, "password": command["password"]}
            if robot is not None:
                payload["robot"] = robot
            status, result = self.request("login", payload)
            scope_denied = status == "scope_denied"
            if scope_denied and command.get("allow_unbound") is True:
                robot = None
                payload.pop("robot")
                status, result = self.request("login", payload)
            if status == "ok":
                if (not self.matches_profile(result, username, robot)
                        or not re.fullmatch(r"[A-Za-z0-9_-]{43}", result["token"])):
                    raise ValueError("invalid desktop session")
                self.token = result["token"]
                self.username, self.bound_robot = result["username"], robot
                return {"status": "ok", "robot_bound": robot is not None} | ({"capture_scope_denied": True} if scope_denied else {})
            return {"status": "denied" if status == "scope_denied" else status}
        if not self.token:
            return {"status": "denied"}
        if operation == "logout":
            try:
                status, _ = self.request("logout", {})
                return {"status": status}
            finally:
                self.token = ""
                self.username, self.bound_robot = None, None
                self.update.reset()
        if operation == "profile":
            status, result = self.request("profile", {})
            if status == "ok" and not self.matches_profile(result, self.username, self.bound_robot):
                return {"status": "denied"}
            return {"status": status}
        if operation == "update_check":
            return self.update.check()
        if operation == "update_install":
            return self.update.install()
        if operation == "installer_check":
            return self.update.installer_check()
        if operation == "installer_download":
            return self.update.installer_download(command["directory"], command["manifest_id"], command["cancel_event"])
        if self.bound_robot is None:
            return {"status": "denied"}
        if operation == "knowledge":
            original = command["text"].strip()
            if not original:
                return {"status": "input"}
            status, result = self.request("knowledge/lookup", {"text": original})
        elif operation == "latest":
            status, result = self.request("draws/latest-all")
        elif operation == "history":
            year = command["year"]
            if not re.fullmatch(r"[0-9]{4}", year) or not 2000 <= int(year) <= 2100:
                return {"status": "input"}
            status, result = self.request("draws?year=" + year)
        else:
            return {"status": "invalid"}
        if status != "ok":
            return {"status": status}
        if result["success"] is not True:
            return {"status": "invalid"}
        data = result["data"]
        if operation == "knowledge":
            revision, normalized = data["revision"], data["normalized"]
            if type(revision) is not int or revision < 0 or (normalized is not None and not isinstance(normalized, str)):
                raise ValueError("invalid shared knowledge")
            content = f"知识版本 {revision}\n\n" + (normalized or "当前版本没有匹配的知识条目。")
            # Report only a validated read on this same desktop session. An older backend,
            # network failure, or a newer revision never invalidates the lookup result.
            try:
                self.request("knowledge/ack", {"revision": revision})
            except (OSError, AttributeError, KeyError, TypeError, ValueError):
                pass
        elif operation == "latest":
            latest = data["records"]
            content = "\n\n".join(draw_line(latest[region]) if latest.get(region) else label + "  暂无开奖"
                                    for region, label in REGIONS.items())
        else:
            records = data["records"]
            content = f"{year} 年  共 {len(records)} 条开奖记录\n\n" + "\n\n".join(map(draw_line, records))
        return {"status": "ok", "content": content}

    @staticmethod
    def matches_profile(result, username, robot):
        return (isinstance(result, dict) and isinstance(result.get("username"), str)
                and result["username"].casefold() == username.casefold() and "robot" in result
                and result["robot"] == robot and isinstance(result.get("groups"), list)
                and bool(result["groups"]) == (robot is not None))


def main():
    try:
        data_root = worker_data_root()
        client = DesktopCloud(os.environ.get("SIXCOUNT_DESKTOP_SERVER_URL", ""),
                              os.environ.get("SIXCOUNT_DESKTOP_ROBOT", ""), data_root)
    except (OSError, KeyError, TypeError, ValueError):
        client = None
    for line in sys.stdin:
        try:
            result = client.execute(json.loads(line)) if client else {"status": "configuration"}
        except (AttributeError, KeyError, TypeError, ValueError):
            result = {"status": "invalid"}
        print(json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
