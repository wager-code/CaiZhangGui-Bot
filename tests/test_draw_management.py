"""Draw management through the same HTTP routes used by the workbench."""

import json
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from sixcount_ledger import Ledger
from tools.serve import DashboardServer


NUMBERS = [21, 49, 7, 41, 46, 36, 45]
OTHER = [21, 49, 7, 41, 46, 36, 48]
DATE = "2026-11-26"


class DrawManagementTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ledger = Ledger(Path(folder.name) / "isolated.sqlite3")
        self.macau = self.ledger.create_period("Macau", "2026328", DATE)
        self.hk = self.ledger.create_period("HK", "26/125", DATE)
        self.server = DashboardServer(0, self.ledger)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None):
        with closing(HTTPConnection("127.0.0.1", self.server.server_port, timeout=6)) as connection:
            if body is None:
                connection.request("GET", path)
            else:
                connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            with connection.getresponse() as response:
                return response.status, json.load(response)

    def collect(self, period):
        return self.call("/api/draws/sync", {"period_id": period})

    def test_retry_requires_review_before_settlement(self):
        with patch("tools.draw_sync.fetch_draw", side_effect=RuleError("双源号码冲突")):
            status, failure = self.collect(self.macau)
        self.assertEqual((status, failure["status"], failure["problem"]), (200, "failed", "双源号码冲突"))
        status, data = self.call("/api/draws?region=Macau&issue=328")
        row, = data["rows"]
        self.assertEqual((status, row["issue"], row["status"], row["problem"]),
                         (200, "2026328", "failed", "双源号码冲突"))
        self.assertTrue(row["source"])
        self.assertIsNone(row["numbers"])

        with patch("tools.draw_sync.fetch_draw", return_value=(NUMBERS, DATE, "受控双源")) as fetch:
            status, preview = self.collect(self.macau)
        fetch.assert_called_once_with("Macau", "2026328")
        self.assertEqual((status, preview["status"], preview["numbers"]), (200, "ready", NUMBERS))
        reopened = Ledger(self.ledger.path)
        before = reopened.overview(self.macau)
        self.assertTrue(before["period"]["open"])
        self.assertIsNone(before["draw"])
        self.assertIsNone(before["settlement"])
        self.assertEqual(reopened.draw_periods("Macau")[0][0]["attempt"], preview["attempt"])
        self.assertEqual(self.call("/api/draws", {"period_id": self.hk, "attempt": preview["attempt"]})[0], 400)
        for _ in range(2):
            self.assertEqual(self.call("/api/draws", {"period_id": self.macau, "attempt": preview["attempt"]})[0], 200)
        board = reopened.overview(self.macau)
        self.assertEqual((board["draw"]["numbers"], board["draw"]["source"]), (NUMBERS, "受控双源"))
        self.assertFalse(board["period"]["open"])
        self.assertTrue(reopened.overview(self.hk)["period"]["open"])
        self.assertEqual(self.call("/api/draws?region=Macau")[1]["rows"][0]["status"], "saved")

    def test_manual_save_accepts_only_the_number_sequence_reviewed_for_that_period(self):
        manual = {"period_id": self.hk, "numbers": NUMBERS, "date": DATE}
        self.assertEqual(self.call("/api/draws", manual)[0], 400)
        self.assertEqual(self.call("/api/draws/preview", manual | {"numbers": [1] * 7})[0], 400)
        self.assertEqual(self.call("/api/draws/preview", manual | {"date": "2026-11-25"})[0], 400)
        status, preview = self.call("/api/draws/preview", manual)
        self.assertEqual((status, preview["numbers"], preview["issue"]), (200, NUMBERS, "26/125"))
        alias, = self.call("/api/draws?region=HK&issue=2026%2F125")[1]["rows"]
        self.assertEqual(alias["issue"], "26/125")
        self.assertIsNone(self.ledger.overview(self.hk)["draw"])
        payload = manual | {"review": preview["review"]}
        self.assertEqual(self.call("/api/draws", payload | {"numbers": OTHER})[0], 400)
        self.assertEqual(self.call("/api/draws", payload | {"period_id": self.macau})[0], 400)
        self.assertIsNone(self.ledger.overview(self.hk)["draw"])
        self.assertEqual(self.call("/api/draws", payload)[0], 200)
        self.assertEqual(self.ledger.overview(self.hk)["draw"]["source"], "人工录入")
        self.assertIsNone(self.ledger.overview(self.macau)["draw"])

    def test_late_attempt_cannot_replace_newer_numbers(self):
        entered, release = Event(), Event()

        def slow_feed(region, issue):
            entered.set()
            self.assertTrue(release.wait(5))
            return NUMBERS, DATE, "旧请求"

        with patch("tools.draw_sync.fetch_draw", side_effect=slow_feed), ThreadPoolExecutor(1) as pool:
            old = pool.submit(self.collect, self.macau)
            try:
                self.assertTrue(entered.wait(5))
                checking = self.call("/api/draws")[1]["rows"][-1]
                self.assertEqual(checking["status"], "checking")
                with patch("tools.draw_sync.fetch_draw", return_value=(OTHER, DATE, "新请求")):
                    status, candidate = self.collect(self.macau)
                self.assertEqual(status, 200)
            finally:
                release.set()
            self.assertEqual(old.result(timeout=6)[0], 400)
        final_row = self.call("/api/draws?region=Macau")[1]["rows"][0]
        self.assertEqual((final_row["numbers"], final_row["source"]), (OTHER, "新请求"))
        self.assertEqual(self.call("/api/draws", {"period_id": self.macau, "attempt": candidate["attempt"]})[0], 200)
        self.assertEqual(self.ledger.overview(self.macau)["draw"]["numbers"], OTHER)
