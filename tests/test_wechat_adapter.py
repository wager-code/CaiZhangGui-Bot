import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.sixcount_activity import WeChatActivity, activity_page
from tools.wechat_adapter import (Room, account_process_lookup, load_config, open_account_source, poll_room, run_adapter,
                                  run_connection, transfer_pending, verify_source)
from tools.windows_worker import connector_activity_page
from tools.worker_client import MAX_PACKET_BYTES, WorkerRequestError
from tools.worker_runtime import LOCAL_SIZE_REJECTION, WorkerStore, read_queue_counts


class FixtureDb:
    def __init__(self, rooms):
        self.rooms = rooms
        self.account = "fixture-account"
        self.names = {"fixture-member": "合成成员"}
        self.messages = {room.wechat_id: [] for room in rooms}

    def get_self_info(self):
        return {"username": self.account}

    def search_contact(self, query):
        return [{"username": room.wechat_id, "nick_name": room.name} for room in self.rooms
                if query in room.name or query in room.wechat_id]

    def get_messages(self, key, *, limit):
        return self.messages[key][-limit:][::-1]

    def get_new_messages(self, key, *, since_seq, limit):
        return [row for row in self.messages[key] if row["sort_seq"] > since_seq][:limit]

    def nickname_map(self):
        return self.names


class AdapterTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = WorkerStore(Path(directory.name) / "worker.sqlite3")
        self.rooms = [Room(1, "first@chatroom", "合成群一"), Room(2, "second@chatroom", "合成群二")]
        self.first, self.second = self.rooms
        self.allowed = {room.chat_id: room.wechat_id for room in self.rooms}
        self.store.configure_groups(self.allowed)
        self.journal = WeChatActivity(self.store.path)
        self.db = FixtureDb(self.rooms)
        self.client = Mock(host="fixture.example", port=443)

    def row(self, seq, text="回执测试", **fields):
        return {"sender_username": "fixture-member", "type": "文本", "content": text,
                "create_time": 1001, "sort_seq": seq, "local_id": seq, "shard": "first"} | fields

    def poll(self, room):
        poll_room(self.db, self.store, self.journal, room, self.db.account, clock=lambda: 1000)

    def test_keeps_source_scope_and_skips_existing_history_and_own_messages(self):
        first = self.db.messages[self.first.wechat_id]
        second = self.db.messages[self.second.wechat_id]
        first.append(self.row(40, "启用前消息"))
        self.poll(self.first)
        self.poll(self.second)
        first.extend([self.row(41, "fixture-member:\n测试文本"), self.row(42, sender_username=self.db.account),
                      self.row(43, type="图片", content="本机附件定位")])
        second.append(self.row(7, "另一群", shard="second"))
        self.poll(self.first)
        self.poll(self.second)
        self.poll(self.first)
        with self.store.session(self.client) as session:
            self.assertEqual(session.flush_inbound(bindings=self.allowed), 3)
        events = [call.args[0] for call in self.client.submit.call_args_list]
        self.assertEqual([(e["chat_id"], e["kind"], e["content"]) for e in events],
                         [(1, "text", "fixture-member:\n测试文本"), (1, "image", ""), (2, "text", "另一群")])
        logs, _ = activity_page(self.store.path)
        self.assertEqual([(log["chat_name"], log["preview"]) for log in logs],
                         [("合成群二", "另一群"), ("合成群一", "【图片】"), ("合成群一", "测试文本")])

    def test_checkpoint_only_after_entire_page_is_durable(self):
        self.poll(self.first)
        rows = self.db.messages[self.first.wechat_id]
        rows.extend([self.row(1), self.row(2, local_id=0)])
        with self.assertRaises(ValueError):
            self.poll(self.first)
        self.assertEqual(self.store.cursor(1, self.first.wechat_id), (0, 1000))
        self.assertEqual(self.store.counts()["pending"], 1)
        self.db.names["fixture-member"] = "合成成员改名"
        rows[-1]["local_id"] = 2
        self.poll(self.first)
        self.assertEqual(self.store.counts()["pending"], 2)
        self.assertEqual(self.store.cursor(1, self.first.wechat_id), (2, 1000))
        logs, _ = activity_page(self.store.path)
        self.assertEqual(len(logs), 2)

    def test_oversize_card_records_a_rejection_and_later_message_is_uploaded(self):
        self.poll(self.first)
        card = "<msg>" + "x" * MAX_PACKET_BYTES + "</msg>"
        first = self.db.messages[self.first.wechat_id]
        first.extend([self.row(1, card, type="文件/链接/卡片"), self.row(2, "正常跟进消息")])
        with patch.object(self.store, "advance_cursor"):
            self.poll(self.first)
        self.db.names["fixture-member"] = "合成成员改名"
        self.poll(self.first)
        self.assertEqual(self.store.cursor(1, self.first.wechat_id), (2, 1000))
        self.assertEqual(self.store.counts(), {"pending": 1, "rejected": 1, "delivery": None})
        with self.store.connect() as db:
            rejected_size = db.execute("SELECT length(packet) FROM inbound WHERE rejected_status IS NOT NULL").fetchone()[0]
        self.assertLess(rejected_size, 1024)
        with self.store.session(self.client) as session:
            self.assertEqual(session.flush_inbound(bindings=self.allowed), 1)
        self.assertEqual(self.client.submit.call_args.args[0]["content"], "正常跟进消息")
        self.client.submit.assert_called_once()
        events, _, state = connector_activity_page(self.store.path)
        self.assertEqual([(row["kind"], row["upload_state"]) for row in events], [("text", "accepted"), ("app", "rejected")])
        self.assertEqual(events[1]["upload_code"], LOCAL_SIZE_REJECTION)
        self.assertEqual(state["pending"], 0)

    def test_account_and_exact_id_must_both_match_even_when_names_are_duplicated(self):
        verify_source(self.db, self.db.account, self.rooms)
        with self.assertRaisesRegex(ValueError, "账号"):
            verify_source(self.db, "different-account", self.rooms)
        self.db.rooms = [Room(1, self.first.wechat_id, self.second.name), self.second]
        verify_source(self.db, self.db.account, self.rooms)
        with self.assertRaisesRegex(ValueError, "找不到会话"):
            verify_source(self.db, self.db.account, [Room(1, "first", self.first.name)])

    def test_group_name_can_be_omitted_from_configuration(self):
        path = self.store.path.with_name("配置.json")
        path.write_text(json.dumps({"account": self.db.account, "server": "https://fixture.example",
                                    "chats": [{"chat_id": 1, "wechat_id": self.first.wechat_id}]}), encoding="utf-8")
        _, _, rooms = load_config(path)
        self.assertEqual(rooms, [Room(1, self.first.wechat_id, "会话 #1")])
        verify_source(self.db, self.db.account, rooms)

    def test_two_accounts_use_only_the_locally_configured_folder_and_process(self):
        root = self.store.path.parent
        (root / "fixture-account_AB12" / "db_storage").mkdir(parents=True)
        (root / "other-account_CD34" / "db_storage").mkdir(parents=True)
        reader = Mock(return_value=self.db)
        self.assertIs(open_account_source(reader, lambda: root, self.db.account), self.db)
        reader.assert_called_once_with(db_dir=str(root), account="fixture-account_AB12")
        with self.assertRaisesRegex(ValueError, "返回了其他账号"):
            open_account_source(reader, lambda: root, "other-account")

        primary = SimpleNamespace(account=SimpleNamespace(wxid=self.db.account), bridge_supported=True, process_created=2, pid=120)
        other = SimpleNamespace(account=SimpleNamespace(wxid="other-account"), bridge_supported=True, process_created=1, pid=99)
        client = Mock()
        client.discover.return_value = [other, primary]
        sdk = SimpleNamespace(Client=Mock(return_value=client), FrameworkError=RuntimeError)
        locate = account_process_lookup(sdk, self.db.account, root)
        self.assertEqual(locate(), (2, 120))
        client.discover.return_value = [other]
        self.assertIsNone(locate())

    def test_queue_is_pinned_only_after_first_verified_profile(self):
        self.assertFalse(self.store.bind_adapter_profile("not-verified", "fixture.example", 443))
        self.assertIsNone(read_queue_counts(self.store.path)["queue_account"])
        self.assertTrue(self.store.bind_adapter_profile(self.db.account, "fixture.example", 443, verified=True))
        self.assertEqual(read_queue_counts(self.store.path)["queue_account"], self.db.account)
        with self.assertRaisesRegex(ValueError, "另一微信账号或服务器"):
            self.store.bind_adapter_profile("other", "fixture.example", 443, verified=True)
        with self.assertRaisesRegex(ValueError, "另一微信账号或服务器"):
            self.store.bind_adapter_profile(self.db.account, "other.example", 443, verified=True)
        self.assertEqual(read_queue_counts(self.store.path)["queue_account"], self.db.account)

    def test_bound_group_names_are_available_before_the_first_message(self):
        self.store.configure_groups(self.allowed, names={room.chat_id: room.name for room in self.rooms})
        names = read_queue_counts(self.store.path)["binding_groups"]
        self.assertEqual([group["chat_name"] for group in names], ["合成群一", "合成群二"])
        self.store.configure_groups({1: "rebound@chatroom", 2: self.second.wechat_id})
        self.assertEqual(read_queue_counts(self.store.path)["binding_groups"],
                         [{"chat_id": 2, "chat_name": "合成群二"}])

    def test_reply_dispatch_reuses_existing_sender_and_honors_group_switch(self):
        self.store.apply_controls({"groups": [{"chat_id": self.first.chat_id, "wechat_id": self.first.wechat_id,
                                              "listening": True, "replies": False}]})
        self.client.claim_reply.return_value = {"parts": [{"text": "合成回执"}]}
        sender = Mock()
        sender.send.return_value = True
        with self.store.session(self.client) as session:
            run_connection(self.store, session, self.journal, self.db, self.db.account, self.rooms,
                           self.allowed, sender, Mock(side_effect=[True, True, False]), Mock())
        job = sender.send.call_args.args[1]
        self.assertEqual((job["chat_id"], job["wechat_id"], sender.send.call_args.kwargs["text"]),
                         (2, self.second.wechat_id, "合成回执"))
        self.assertEqual(read_queue_counts(self.store.path)["adapter_state"], "verified")
        entries, _ = activity_page(self.store.path, direction="sent")
        self.assertEqual([(entry["chat_name"], entry["state"]) for entry in entries], [("合成群二", "sent")])

    def test_missing_id_is_isolated_and_resumes_at_its_existing_cursor(self):
        self.poll(self.first)
        self.poll(self.second)
        self.db.rooms = [self.second, Room(3, f"other-{self.first.wechat_id}", self.first.name)]
        self.db.messages[self.first.wechat_id].append(self.row(1, "第一群留在微信的消息"))
        self.db.messages[self.second.wechat_id].append(self.row(2, "第二群消息"))
        self.client.claim_reply.side_effect = [{"parts": [{"text": "第二群回执"}]},
                                               {"parts": [{"text": "第一群回执"}]}, None]
        sender, stop = Mock(), Event()
        sender.send.return_value = True
        rounds = []

        def next_round(_seconds):
            rounds.append(read_queue_counts(self.store.path))
            if len(rounds) == 1:
                self.assertEqual(rounds[0]["adapter_state"], "binding_mismatch")
                self.assertEqual(rounds[0]["binding_review"], [self.first.chat_id])
                self.assertEqual(self.store.cursor(self.first.chat_id, self.first.wechat_id), (0, 1000))
                self.assertEqual(self.store.cursor(self.second.chat_id, self.second.wechat_id), (2, 1000))
                self.db.rooms = [Room(1, self.first.wechat_id, self.second.name), self.second]
            else:
                stop.set()

        with patch("tools.wechat_adapter.account_sender_lock"), patch("tools.wechat_adapter.BackgroundChat", return_value=sender):
            run_adapter(self.store, self.client, self.db.account, self.rooms, lambda: self.db,
                        sdk=object(), process_lookup=lambda: (1, 2), wait=next_round, stopping=stop.is_set)
        self.assertEqual(rounds[1]["adapter_state"], "verified")
        self.assertEqual(rounds[1]["binding_review"], [])
        self.assertEqual(self.store.cursor(self.first.chat_id, self.first.wechat_id), (1, 1000))
        self.assertEqual([call.args[0]["wechat_id"] for call in self.client.submit.call_args_list],
                         [self.second.wechat_id, self.first.wechat_id])
        self.assertEqual([(call.args[1]["wechat_id"], call.kwargs["text"]) for call in sender.send.call_args_list],
                         [(self.second.wechat_id, "第二群回执"), (self.first.wechat_id, "第一群回执")])

    def test_missing_group_id_during_claim_never_dispatches_that_reply(self):
        sender, stop = Mock(), Event()
        sender.send.return_value = True

        def claim(chat_id, *_):
            if chat_id == self.first.chat_id:
                self.db.rooms = [Room(3, "other@chatroom", self.first.name), self.second]
            return {"parts": [{"text": "合成回执"}]}

        self.client.claim_reply.side_effect = claim
        with self.store.session(self.client) as session:
            run_connection(self.store, session, self.journal, self.db, self.db.account, self.rooms,
                           self.allowed, sender, lambda: True, lambda _seconds: stop.set(), stopping=stop.is_set)
        self.assertEqual([call.args[1]["wechat_id"] for call in sender.send.call_args_list], [self.second.wechat_id])
        self.assertEqual([call.args[1] for call in self.client.report_reply.call_args_list], ["queued", "sent"])

    def test_existing_bound_queue_flushes_when_wechat_is_closed(self):
        self.store.bind_adapter_profile(self.db.account, "fixture.example", 443, verified=True)
        self.poll(self.first)
        self.db.messages[self.first.wechat_id].append(self.row(1))
        self.poll(self.first)
        opener = Mock()
        with patch("tools.wechat_adapter.account_sender_lock"), self.assertRaises(KeyboardInterrupt):
            run_adapter(self.store, self.client, self.db.account, self.rooms, opener,
                        process_lookup=lambda: None, wait=Mock(side_effect=KeyboardInterrupt))
        opener.assert_not_called()
        self.client.submit.assert_called_once()
        self.assertEqual(self.store.counts()["pending"], 0)
        self.assertEqual(read_queue_counts(self.store.path)["adapter_state"], "stopped")

    def test_rechecks_server_bindings_before_draining_an_offline_queue(self):
        for room in self.rooms:
            self.poll(room)
        stop = Event()
        seconds = [0]
        states = []
        self.client.ping.side_effect = [OSError("network down"), WorkerRequestError(403), None]
        self.client.claim_reply.return_value = None
        sender = Mock()

        def next_round(_seconds):
            state = read_queue_counts(self.store.path)
            states.append((state.get("adapter_network"), state["pending"], state["rejected"]))
            seconds[0] += 5
            if len(states) == 1:
                self.db.messages[self.first.wechat_id].append(self.row(1))
            if len(states) == 2:
                self.db.messages[self.second.wechat_id].append(self.row(2))
            if len(states) == 3:
                self.db.messages[self.first.wechat_id].append(self.row(3))
            if len(states) == 4:
                stop.set()

        with self.store.session(self.client) as session, patch("tools.wechat_adapter.time.monotonic", lambda: seconds[0]):
            run_connection(self.store, session, self.journal, self.db, self.db.account, self.rooms,
                           self.allowed, sender, lambda: True, next_round, stopping=stop.is_set)
        self.assertEqual(states, [("offline", 0, 0), ("authorization_denied", 1, 0),
                                  ("authorization_denied", 1, 0), ("authorization_denied", 1, 0)])
        self.assertEqual([call.kwargs["bindings"] for call in self.client.ping.call_args_list], [self.allowed] * 2)
        self.client.submit.assert_not_called()
        sender.send.assert_not_called()

    def test_permission_revoked_between_verification_and_upload_keeps_pending_row(self):
        self.poll(self.first)
        self.db.messages[self.first.wechat_id].append(self.row(1))
        self.poll(self.first)
        self.client.submit.side_effect = WorkerRequestError(403)
        with self.store.session(self.client) as session:
            self.assertFalse(transfer_pending(session, self.store, self.allowed))
        state = read_queue_counts(self.store.path)
        self.assertEqual((state["adapter_network"], state["pending"], state["rejected"]),
                         ("authorization_denied", 1, 0))

    def test_server_reply_disabled_for_one_group_preserves_other_group_replies(self):
        sender, stop = Mock(), Event()
        sender.send.return_value = True
        self.client.claim_reply.side_effect = [WorkerRequestError(403), {"parts": [{"text": "合成回执"}]}]
        with self.store.session(self.client) as session:
            run_connection(self.store, session, self.journal, self.db, self.db.account, self.rooms,
                           self.allowed, sender, lambda: True, lambda _seconds: stop.set(), stopping=stop.is_set)
        self.assertEqual(read_queue_counts(self.store.path)["adapter_network"], "online")
        self.assertEqual([call.args[1]["wechat_id"] for call in sender.send.call_args_list], [self.second.wechat_id])

    def test_adapter_uploads_while_report_is_unavailable_and_keeps_reply_pending(self):
        self.client.claim_reply.return_value = {"parts": [{"text": "原回执"}]}
        self.client.report_reply.side_effect = [WorkerRequestError(503), WorkerRequestError(503), None]
        with self.store.session(self.client) as session:
            with self.assertRaises(WorkerRequestError):
                session.send_next(self.first.chat_id, self.first.wechat_id, lambda *_: True)
            self.poll(self.second)
            self.db.messages[self.second.wechat_id].append(self.row(1, "新消息"))
            self.poll(self.second)
            self.assertFalse(transfer_pending(session, self.store, self.allowed))
            self.client.submit.assert_called_once()
            self.assertEqual(self.store.counts()["pending"], 0)
            self.assertEqual(self.store.counts()["delivery"]["state"], "reporting")
            self.assertTrue(transfer_pending(session, self.store, self.allowed))
            self.assertIsNone(self.store.counts()["delivery"])

    def test_server_account_mismatch_keeps_pending_upload_for_retry(self):
        self.poll(self.first)
        self.db.messages[self.first.wechat_id].append(self.row(1))
        self.poll(self.first)
        self.client.submit.side_effect = [WorkerRequestError(412), None]
        with self.store.session(self.client) as session:
            self.assertFalse(transfer_pending(session, self.store, self.allowed))
            state = read_queue_counts(self.store.path)
            self.assertEqual((state["pending"], state["rejected"], state["adapter_state"]),
                             (1, 0, "server_account_mismatch"))
            self.assertTrue(transfer_pending(session, self.store, self.allowed))
        self.assertEqual(self.store.counts()["pending"], 0)
        self.assertEqual(self.client.submit.call_args_list[0], self.client.submit.call_args_list[1])

    def test_stopping_during_claim_prevents_a_new_send(self):
        stop = Event()
        sender = Mock()
        sender.send.return_value = True

        def claim(*_):
            stop.set()
            return {"parts": [{"text": "合成回执"}]}

        self.client.claim_reply.side_effect = claim
        with self.store.session(self.client) as session:
            run_connection(self.store, session, self.journal, self.db, self.db.account, self.rooms, self.allowed,
                           sender, lambda: True, Mock(), stopping=stop.is_set)
        sender.send.assert_not_called()
        self.client.report_reply.assert_called_once()
        self.assertEqual(self.client.report_reply.call_args.args[-1], "queued")


if __name__ == "__main__":
    unittest.main()
