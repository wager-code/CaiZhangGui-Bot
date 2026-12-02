from http.client import HTTPConnection
from contextlib import closing
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
import json
import sqlite3
import sys
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from sixcount_ledger import Ledger
from tools.online_release import REQUIRED, ReleaseStore, make_release
from tools.release_service import Supervisor
from tools.serve import DashboardServer


@unittest.skipUnless(find_spec("cryptography"), "在线更新需要 cryptography")
class OnlineReleaseTests(unittest.TestCase):
    def setUp(self):
        from cryptography.hazmat.primitives import serialization as format
        from cryptography.hazmat.primitives.asymmetric import rsa

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / "release"
        self.root.mkdir()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.private = self.folder / "private.pem"
        self.private.write_bytes(key.private_bytes(format.Encoding.PEM, format.PrivateFormat.PKCS8, format.NoEncryption()))
        (self.root / "public.pem").write_bytes(key.public_key().public_bytes(format.Encoding.PEM, format.PublicFormat.SubjectPublicKeyInfo))
        self.store = ReleaseStore(self.root)
        self.ledger = Ledger(self.folder / "ledger.sqlite3")

    def package(self, kind, version, *, label=None):
        folder = self.folder / (label or kind)
        folder.mkdir(exist_ok=True)
        for name in REQUIRED[kind]:
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(version.encode())
        target = self.folder / f"{kind}-{version}.zip"
        digest = make_release(kind, version, folder, self.private, target)
        return target.read_bytes(), digest

    def test_dashboard_stages_and_publishes_only_a_signed_package(self):
        content, digest = self.package("windows", "1.0.1")
        altered = BytesIO()
        with zipfile.ZipFile(BytesIO(content)) as good, zipfile.ZipFile(altered, "w") as broken:
            for name in good.namelist():
                raw = good.read(name)
                broken.writestr(name, bytes([raw[0] ^ 1]) + raw[1:] if name == "release.sig" else raw)

        with patch.dict("os.environ", {"SIXCOUNT_RELEASE_ROOT": str(self.root)}), DashboardServer(0, self.ledger) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            origin = f"http://127.0.0.1:{server.server_port}"

            def request(path, payload, mime, allowed=True):
                headers = {"Content-Type": mime}
                if allowed:
                    headers["Origin"] = origin
                connection.request("POST", "/api/releases/windows/" + path, payload, headers)
                response = connection.getresponse()
                return response.status, json.loads(response.read())

            try:
                self.assertEqual(request("stage", content, "application/octet-stream", allowed=False)[0], 403)
                self.assertEqual(request("stage", altered.getvalue(), "application/octet-stream")[0], 400)
                self.assertEqual(self.store.catalog(), {"release": None})
                self.assertEqual(request("stage", content, "application/octet-stream")[0], 200)
                self.assertEqual(self.store.catalog(), {"release": None})
                self.assertEqual(request("apply", json.dumps({"sha256": "0" * 64}), "application/json")[0], 400)
                self.assertEqual(request("apply", json.dumps({"sha256": digest}), "application/json")[0], 200)
                self.assertEqual(self.store.state()["windows_active"]["version"], "1.0.1")
                self.assertIn("signature", self.store.catalog())
            finally:
                connection.close()
                server.shutdown()
                thread.join()

    def test_server_failed_start_restores_previous_database_and_release(self):
        previous = {"version": "1.0.0"}
        period = self.ledger.create_period("Macau", "2026327")
        content, digest = self.package("server", "1.0.1")
        self.store.stage("server", BytesIO(content), len(content))
        with self.store.edit() as state:
            state["server_active"] = previous
        self.store.apply("server", digest)
        supervisor = Supervisor(self.root, ROOT, {"db": str(self.ledger.path), "host": "localhost", "account": "fixture",
                                                   "key": "unused", "cert": "unused", "chats": [1]})

        def start(info):
            self.assertTrue(supervisor.gate.exists())
            if info["version"] == "1.0.1":
                with self.ledger.connect(write=True) as db:
                    db.execute("UPDATE period SET issue='partial-start' WHERE id=?", (period,))
                raise RuntimeError("controlled startup failure")

        with patch.object(supervisor, "start", side_effect=start) as restore:
            supervisor.upgrade(self.store.state())
        self.assertEqual([call.args[0]["version"] for call in restore.call_args_list], ["1.0.1", "1.0.0"])
        self.assertEqual(self.store.state()["phase"], "rolled_back")
        self.assertEqual(self.store.state()["server_active"], previous)
        self.assertFalse(supervisor.gate.exists())
        with closing(sqlite3.connect(self.ledger.path)) as db:
            self.assertEqual(db.execute("SELECT issue FROM period WHERE id=?", (period,)).fetchone()[0], "2026327")
