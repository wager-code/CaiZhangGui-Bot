"""Exercise a fresh suite installation with an isolated synthetic account and group."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import ssl
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen


def request(origin, path, body=None, token=None, tls=None):
    headers = {"Content-Type": "application/json", "Origin": origin}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urlopen(Request(origin + path, data=json.dumps(body).encode() if body is not None else None,
                         headers=headers), timeout=5, context=tls) as response:
        return json.load(response)


def verify(fixture):
    if fixture != "fixture-suite@chatroom":
        raise ValueError("仅限独立安装验收使用")
    config = json.loads(Path("/etc/6syun/config.json").read_text())
    state = Path(config["registry"])
    active = state / "active.json"
    assert not active.exists()
    finance = "http://127.0.0.1:50890"
    sixcount = "http://127.0.0.1:8765"
    worker = "https://127.0.0.1:8770"
    tls = ssl.create_default_context(cafile="/etc/sixcount/backend/ca.pem")
    assert all(request("http://127.0.0.1:50892", "/health")["services"].values())

    user = "suite-fixture"
    password = "SixSuite-qa-Only-Register!"
    subprocess.run(["runuser", "-u", "caizhanggui", "--", "/usr/bin/python3", "-I", "-B",
                    "/opt/caizhanggui/server/run_server.py", "--data-dir", "/var/lib/caizhanggui",
                    "--create-user", user, "--password-env", "SUITE_FIXTURE_PASSWORD"],
                   env=os.environ | {"SUITE_FIXTURE_PASSWORD": password}, check=True, capture_output=True)
    finance_token = request(finance, "/v1/auth/login", {"username": user, "password": password})["data"]["access_token"]
    local = json.loads(Path("/etc/sixcount/desktop-credentials.json").read_text())
    grant = request(worker, "/v1/desktop/login", {"username": local["username"], "password": local["password"],
                                                 "robot": "wxid_suite_test"}, tls=tls)
    group = next(group["chat_id"] for group in grant["groups"] if group["wechat_id"] == fixture)
    request(sixcount, "/api/periods", {"region": "Macau", "issue": "2026998"})
    text = "新澳 08、28 每个按 17 元"
    normalized = "新澳 08 28各17元"
    case = {"original": text, "normalized": normalized, "source": "synthetic"}
    event = {"chat_id": group, "wechat_id": fixture, "kind": "text", "sender": "测试成员",
             "sender_key": "suite-member", "content": text, "create_time": int(time.time()),
             "shard": "suite", "account": "wxid_suite_test"}

    def submit(seq):
        return request(worker, "/v1/account/messages", event | {"sort_seq": seq, "local_id": seq}, grant["token"], tls)

    def lookup():
        return request(finance, "/v1/knowledge/lookup", {"text": text}, finance_token)["data"]

    def release(*args, code=0):
        completed = subprocess.run([sys.executable, "-B", "/opt/6syun/suite.py", *map(str, args)],
                                   text=True, capture_output=True, timeout=90)
        assert completed.returncode == code, (completed.returncode, completed.stdout, completed.stderr)
        return json.loads(completed.stdout) if completed.stdout else completed.stderr

    def ledger():
        with closing(sqlite3.connect("file:/srv/sixcount-data/sixcount.sqlite3?mode=ro", uri=True)) as db:
            return db.execute("""SELECT m.status,m.body,e.amount,k.revision,
                (SELECT count(*) FROM wechat_reply r WHERE r.message_id=m.id)
                FROM message m LEFT JOIN entry e ON e.message_id=m.id
                LEFT JOIN message_shared_knowledge k ON k.message_id=m.id ORDER BY m.id""").fetchall()

    with TemporaryDirectory() as folder:
        proposal = Path(folder) / "cases.json"
        proposal.write_text(json.dumps({"entries": [case]}, ensure_ascii=False))
        assert lookup()["normalized"] is None
        assert submit(101)["accepted"]
        assert ledger() == [("review", text, None, None, 0)]
        print("PASS without a published mapping the original reaches review without a receipt")

        rejected = Path(folder) / "rejected.json"
        rejected.write_text(json.dumps({"entries": [case | {"normalized": "香港 08 28各17元"}]}, ensure_ascii=False))
        result = release("publish", rejected, "--expect", 0, code=1)
        assert set(result["errors"]) == {"sixcount", "finance"}
        assert not active.exists() and lookup()["normalized"] is None
        assert release("preview", proposal) == {"revision": 0, "entries": 1, "errors": {}}
        assert release("publish", proposal, "--expect", 0)["revision"] == 1
        assert release("publish", proposal, "--expect", 0, code=2)
        target = lookup()
        assert target["normalized"] == normalized
        snapshot = request(finance, f"/v1/knowledge/snapshot?revision={target['revision']}", token=finance_token)["data"]
        assert {"key": sha256(text.encode()).hexdigest(), "normalized": normalized} in snapshot["entries"]
        assert submit(102)["accepted"] and submit(102)["accepted"]
        assert ledger() == [("review", text, None, None, 0), ("posted", text, "34", 1, 1)]
        print("PASS single publication reaches both products, duplicate delivery posts and queues one receipt")

        assert release("rollback", 0, "--expect", 1)["revision"] == 2
        assert lookup()["normalized"] is None
        assert submit(103)["accepted"]
        assert ledger()[-2:] == [("posted", text, "34", 1, 1), ("review", text, None, None, 0)]
        assert request(finance, "/v1/me", token=finance_token)["data"]["user"]["username"] == user
        assert request("http://127.0.0.1:50892", "/health")["revision"] == 2
        print("PASS rollback retracts the mapping and preserves the posted order and finance account")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True)
    verify(parser.parse_args().fixture)
