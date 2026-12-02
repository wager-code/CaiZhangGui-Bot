"""Supervise the dashboard, portal and connector from a stable installation."""

import argparse
import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

BASELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASELINE))

from tools.ledger_backup import LEDGER_TABLES, copy_ledger, verify_database
from tools.online_release import ReleaseStore, describe, release_signature, unpack, version_key


class Supervisor:
    def __init__(self, root, baseline, config):
        self.root, self.baseline = root.resolve(), baseline.resolve(strict=True)
        self.ledger = Path(config["db"]).resolve()
        if not self.ledger.is_file():
            raise ValueError("请先建立服务器账本")
        if self.ledger.is_relative_to(root.resolve() / "versions"):
            raise ValueError("服务器账本必须独立于程序版本目录")
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = ReleaseStore(self.root)
        self.children = []
        self.gate = self.root / "maintenance"
        self.baseline_version = config.get("baseline_version", "1.0.0")
        version_key(self.baseline_version)
        tls = ["--cert", str(Path(config["cert"]).resolve()), "--key", str(Path(config["key"]).resolve())]
        self.services = {
            "dashboard": ("serve.py", ["--port", str(config.get("dashboard_port", 8765))]),
            "portal": ("portal.py", ["serve", "--port", str(config.get("portal_port", 8766)), "--host", config["host"],
                                      "--public-port", str(config.get("public_port", 443)), *tls]),
            "worker": ("worker_server.py", ["--port", str(config.get("worker_port", 8770)), "--account", config["account"],
                                              *tls, *(v for chat in config["chats"] for v in ("--chat", str(chat)))]),
        }

    def program(self, info):
        return self.root / "versions" / info["sha256"] if info.get("sha256") else self.baseline

    def prepare(self, info):
        release = self.store.artifact(info["sha256"])
        raw = (release / "release.json").read_bytes()
        release_signature(self.store.public_key(), raw, (release / "release.sig").read_bytes())
        if describe(raw) != info:
            raise ValueError("服务器版本已变更")
        payload = release / "package.zip"
        with payload.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != info["sha256"]:
                raise ValueError("服务器包内容校验失败")
        destination = self.program(info)
        destination.parent.mkdir(exist_ok=True)
        if not destination.exists():
            with TemporaryDirectory(prefix="server-", dir=self.root) as temp:
                directory = Path(temp) / "program"
                directory.mkdir()
                unpack(payload, directory, "server")
                directory.rename(destination)

    def start(self, info):
        path = self.program(info)
        (self.root / "logs").mkdir(exist_ok=True)
        with TemporaryDirectory(prefix="ready-", dir=self.root) as temp:
            ready = Path(temp)
            env = os.environ | {"SIXCOUNT_RELEASE_ROOT": str(self.root), "SIXCOUNT_RELEASE_READY": str(ready)}
            for name, (entry, args) in self.services.items():
                with (self.root / "logs" / f"{name}.log").open("ab") as log:
                    child = subprocess.Popen([sys.executable, "-B", "-X", "utf8", str(path / "tools" / entry),
                                              *args, "--db", str(self.ledger)], cwd=path, env=env,
                                             stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
                self.children.append(child)
            deadline = time.monotonic() + 20
            while not all((ready / name).is_file() for name in self.services):
                if time.monotonic() >= deadline or any(child.poll() is not None for child in self.children):
                    raise RuntimeError("服务未通过启动检查，请查看升级服务日志")
                time.sleep(0.1)
            time.sleep(0.4)
            if any(child.poll() is not None for child in self.children):
                raise RuntimeError("服务启动后退出，请查看升级服务日志")

    def stop(self):
        for child in self.children:
            if child.poll() is None:
                if os.name == "nt":
                    child.terminate()
                else:
                    child.send_signal(signal.SIGINT)
        for child in self.children:
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        self.children.clear()

    def snapshot(self, token):
        return self.root / "backups" / f"{token}.sqlite3"

    def rollback(self, state):
        self.gate.touch()
        self.stop()
        if "backup" in state:
            with closing(sqlite3.connect(self.snapshot(state["backup"]).as_uri() + "?mode=ro", uri=True)) as previous, \
                 closing(sqlite3.connect(self.ledger)) as current:
                verify_database(previous, LEDGER_TABLES, "升级备份缺少账本表")
                previous.backup(current)
                verify_database(current, LEDGER_TABLES, "回滚后缺少账本表")
        self.start(state["server_active"])
        with self.store.edit() as status:
            status.update(phase="rolled_back", detail="升级失败，已恢复原程序和账本")
            status.pop("backup", None)
        self.gate.unlink(missing_ok=True)

    def upgrade(self, old):
        selected = old["server_staged"]
        try:
            self.prepare(selected)
        except Exception as error:
            print(f"服务器包准备失败: {error}", file=sys.stderr, flush=True)
            with self.store.edit() as state:
                state.update(phase="failed", detail="服务器包校验或解压失败，现有服务继续运行")
            return
        self.gate.touch()
        journal = uuid4().hex
        try:
            self.stop()
            copy_ledger(self.ledger, self.snapshot(journal))
        except Exception as error:
            print(f"服务器备份失败: {error}", file=sys.stderr, flush=True)
            self.rollback(old)
            return
        with self.store.edit() as state:
            state.update(phase="updating", detail="已备份账本，正在检查新版服务", backup=journal)
        try:
            self.start(selected)
            with closing(sqlite3.connect(self.ledger.as_uri() + "?mode=ro", uri=True)) as db:
                verify_database(db, LEDGER_TABLES, "升级后缺少账本表")
        except Exception as error:
            print(f"新版服务检查失败: {error}", file=sys.stderr, flush=True)
            with self.store.edit() as state:
                state.update(phase="rollback", detail="正在恢复旧版")
            self.rollback(self.store.state())
            return
        with self.store.edit() as state:
            state.update(server_active=selected, phase="ready", detail="服务器升级完成")
            state.pop("backup", None)
        self.gate.unlink(missing_ok=True)

    def run(self):
        # The lease covers switching, recovery and all managed child processes.
        with closing(sqlite3.connect(self.root / "supervisor.sqlite3", timeout=0)) as lease:
            lease.execute("BEGIN IMMEDIATE")
            try:
                with self.store.edit() as state:
                    state.setdefault("server_active", {"version": self.baseline_version})
                state = self.store.state()
                if state["phase"] in ("updating", "rollback"):
                    self.rollback(state)
                else:
                    self.gate.touch()
                    self.start(state["server_active"])
                    self.gate.unlink(missing_ok=True)
                while True:
                    state = self.store.state()
                    if state["phase"] == "requested":
                        self.upgrade(state)
                    if any(child.poll() is not None for child in self.children):
                        raise RuntimeError("受管服务退出，请查看升级服务日志")
                    time.sleep(0.4)
            finally:
                self.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--baseline", default=BASELINE, type=Path)
    args = parser.parse_args()

    def shutdown(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, shutdown)
    try:
        Supervisor(args.root, args.baseline, json.loads(args.config.read_text(encoding="utf-8-sig"))).run()
    except KeyboardInterrupt:
        return
    except (OSError, RuntimeError, ValueError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
