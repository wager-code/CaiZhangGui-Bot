"""Share connector health with the dashboard using a local, expiring snapshot."""

import json
import logging
import os
import time
from pathlib import Path
from threading import Event, Thread


HEARTBEAT_INTERVAL = 2
HEARTBEAT_TIMEOUT = 8


def status_file(ledger_path):
    path = Path(ledger_path).resolve()
    return path.with_name(f"{path.name}.listener.json")


def read_listener_status(ledger_path):
    try:
        snapshot = json.loads(status_file(ledger_path).read_text(encoding="utf-8"))
        age = time.time() - snapshot["updated_at"]
        if snapshot.get("active") and isinstance(snapshot.get("sessions"), dict) and -2 <= age < HEARTBEAT_TIMEOUT:
            return snapshot
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


class ListenerPublisher:
    def __init__(self, ledger_path, health, client_running, reply):
        self.path = status_file(ledger_path)
        self.temp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        self.health = health
        self.client_running = client_running
        self.reply = reply
        self.stop = Event()
        self.thread = Thread(target=self._run, name="sixcount-health-publisher", daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()
        self._publish({"active": False})

    def _run(self):
        while not self.stop.is_set():
            self._publish(self.health.snapshot(self.client_running()) | {"active": True, "reply_enabled": self.reply})
            self.stop.wait(HEARTBEAT_INTERVAL)

    def _publish(self, snapshot):
        try:
            self.temp.write_text(json.dumps(snapshot | {"updated_at": time.time()}, ensure_ascii=False), encoding="utf-8")
            self.temp.replace(self.path)
        except OSError:
            logging.debug("暂时无法写入微信连接状态", exc_info=True)
