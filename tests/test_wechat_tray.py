import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools.wechat_connector import callback
from tools.wechat_tray import POLL_TIMEOUT, ListenerHealth


class ListenerHealthTests(unittest.TestCase):
    def test_each_bound_conversation_needs_a_fresh_read(self):
        with patch("tools.wechat_tray.time.monotonic") as clock:
            clock.return_value = 0
            health = ListenerHealth(["first", "second"])
            self.assertEqual(health.status(True)[0], "amber")
            health.ready()
            self.assertEqual(health.poll("first", lambda: []), [])
            health.poll("other", lambda: [])
            self.assertEqual(health.status(True)[0], "amber")
            health.poll("second", lambda: [])
            self.assertEqual(health.status(True)[0], "green")
            self.assertIn("电脑微信未运行", health.status(False)[1])
            clock.return_value = POLL_TIMEOUT
            health.poll("first", lambda: [])
            self.assertIn("监听读库超时", health.status(True)[1])
            health.poll("second", lambda: [])
            self.assertEqual(health.status(True)[0], "green")

    def test_read_error_is_visible_until_a_successful_read(self):
        health = ListenerHealth(["first"])
        health.ready()
        health.poll("first", lambda: [])
        broken = Mock(side_effect=OSError("synthetic I/O error"))
        with self.assertRaises(OSError):
            health.poll("first", broken)
        color, tooltip = health.status(True)
        self.assertEqual(color, "red")
        self.assertIn("读库出错", tooltip)
        self.assertNotIn("synthetic", tooltip)
        health.poll("first", lambda: [])
        self.assertEqual(health.status(True)[0], "green")

    def test_message_time_comes_from_new_inbound_messages_in_the_binding(self):
        now = int(time.time())
        health = ListenerHealth(["first"])
        ledger = Mock()
        receive = callback(ledger, {"id": 1, "wechat_id": "first", "name": "示例群", "kind": "group"},
                           now - 10, health=health)
        chat = SimpleNamespace(_wxid="first", who="示例群")
        message = SimpleNamespace(attr="friend", type="image", create_time=now - 20, sort_seq=2, local_id=1)
        receive(message, chat)
        message.create_time = now
        receive(message, SimpleNamespace(_wxid="other", who=chat.who))
        self.assertIn("收消息 尚无", health.status(True)[1])
        receive(message, chat)
        tooltip = health.status(True)[1]
        receive(SimpleNamespace(**{**vars(message), "create_time": now - 5}), chat)
        self.assertEqual(health.status(True)[1], tooltip)
        self.assertNotIn("收消息 尚无", tooltip)
        ledger.ingest.assert_not_called()
