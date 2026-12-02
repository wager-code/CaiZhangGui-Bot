import json
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from src.sixcount_activity import WeChatActivity, activity_page, journal_path
from tools.worker_backup import transfer_state
from tools.worker_client import WorkerRequestError, worker_event_key
from tools.worker_runtime import LOCAL_SCOPE_REJECTION, WorkerStore, queue_event_key, read_queue_counts
from tools.windows_worker import AdapterBridge, connector_activity_page, inspect_state


class WorkerRuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "worker.sqlite3"
        self.store = WorkerStore(self.path)
        self.client = Mock()
        self.event = {"chat_id": 1, "wechat_id": "fixture@chatroom", "sort_seq": 11, "local_id": 2,
                      "shard": "", "kind": "text", "content": "45各31"}

    def test_inbound_survives_restart_after_lost_acknowledgement(self):
        self.assertTrue(self.store.enqueue(self.event))
        self.assertFalse(self.store.enqueue(self.event))
        with self.assertRaises(ValueError):
            self.store.enqueue(self.event | {"content": "45各66"})
        self.client.submit.side_effect = [TimeoutError("合成断线"), None]
        with self.store.session(self.client) as session, self.assertRaises(TimeoutError):
            session.flush_inbound()
        restarted = WorkerStore(self.path)
        self.assertEqual(restarted.counts()["pending"], 1)
        with restarted.session(self.client) as session:
            self.assertEqual(session.flush_inbound(), 1)
        self.assertEqual(restarted.counts()["pending"], 0)
        self.assertEqual([call.args[0] for call in self.client.submit.call_args_list], [self.event, self.event])

    def test_rejected_message_is_retained_without_blocking_later_messages(self):
        self.store.enqueue(self.event)
        self.store.enqueue(self.event | {"sort_seq": 12})
        self.client.submit.side_effect = [WorkerRequestError(403), None]
        with self.store.session(self.client) as session:
            self.assertEqual(session.flush_inbound(), 1)
        self.assertEqual(self.store.counts(), {"pending": 0, "rejected": 1, "delivery": None})

    def test_upload_log_uses_durable_ack_and_keeps_the_same_source_on_replay(self):
        original = self.event | {"sender": "合成成员"}
        other = original | {"chat_id": 2, "wechat_id": "other@chatroom"}
        bindings = {1: original["wechat_id"], 2: other["wechat_id"]}
        self.client.submit.side_effect = [TimeoutError("合成断线"), None, WorkerRequestError(409)]
        with self.store.session(self.client) as session:
            bridge = AdapterBridge(self.store, session, bindings, StringIO(), StringIO())
            for event in (original, other):
                bridge.execute({"op": "message", "event": event})
            before, _, _ = connector_activity_page(self.path)
            self.assertEqual([row["upload_state"] for row in before], ["pending", "pending"])
            with self.assertRaises(TimeoutError):
                bridge.execute({"op": "flush"})
            uncertain, _, _ = connector_activity_page(self.path)
            self.assertEqual([row["upload_state"] for row in uncertain], ["pending", "pending"])

        restarted = WorkerStore(self.path)
        with restarted.session(self.client) as session:
            bridge = AdapterBridge(restarted, session, bindings, StringIO(), StringIO())
            self.assertEqual(bridge.execute({"op": "flush"})["submitted"], 1)
            self.assertFalse(bridge.execute({"op": "message", "event": original | {"sender": "合成成员改名"}})["stored"])
            with self.assertRaisesRegex(ValueError, "已上传消息的来源标识冲突"):
                bridge.execute({"op": "message", "event": original | {"content": "45各999"}})
            bridge.journal.received({"id": 1, "name": "早期合成群"}, "合成成员", "wechat:9:1", "text", "旧来信")
            history, _, counts = connector_activity_page(self.path)
            self.assertNotIn("upload_state", history[0])
            self.assertEqual((history[1]["upload_state"], history[1]["upload_code"]), ("rejected", 409))
            self.assertEqual(history[2]["upload_state"], "accepted")
            self.assertTrue(all("source_id" not in row for row in history))
            self.assertEqual((counts["pending"], counts["rejected"]), (0, 1))

    def test_cooperative_stop_preserves_remaining_uploads(self):
        self.store.enqueue(self.event)
        following = self.event | {"sort_seq": 12}
        self.store.enqueue(following)
        with self.store.session(self.client) as session:
            self.assertEqual(session.flush_inbound(stopping=Mock(side_effect=[False, True])), 1)
            self.assertEqual(self.store.counts()["pending"], 1)
            self.assertEqual(session.flush_inbound(), 1)
        self.assertEqual([call.args[0] for call in self.client.submit.call_args_list], [self.event, following])

    def test_repeated_claim_and_result_do_not_repeat_sending(self):
        send = Mock(return_value=True)
        self.client.claim_reply.side_effect = [TimeoutError("领取响应断开"), {"parts": [{"text": "收单 + 31"}]}]
        self.client.report_reply.side_effect = [TimeoutError("送达结果响应断开"), None]
        with self.store.session(self.client) as session, self.assertRaises(TimeoutError):
            session.send_next(1, "fixture@chatroom", send)
        with WorkerStore(self.path).session(self.client) as session:
            self.assertIsNone(session.send_next(2, "other@chatroom", send))
            with self.assertRaises(TimeoutError):
                session.send_next(1, "fixture@chatroom", send)
        self.assertEqual(self.store.counts()["delivery"]["result"], "sent")
        with WorkerStore(self.path).session(self.client) as session:
            self.assertEqual(session.flush_result(), "sent")
        send.assert_called_once_with(1, "fixture@chatroom", {"text": "收单 + 31"})
        self.assertEqual(self.client.claim_reply.call_args_list[0], self.client.claim_reply.call_args_list[1])
        self.assertEqual(self.client.report_reply.call_args_list[0], self.client.report_reply.call_args_list[1])
        self.assertIsNone(self.store.counts()["delivery"])

    def test_after_a_partial_send_a_later_unsent_part_is_uncertain(self):
        self.client.claim_reply.return_value = {"parts": [{"text": "内容一"}, {"text": "内容二"}]}
        with self.store.session(self.client) as session:
            result = session.send_next(1, "fixture@chatroom", Mock(side_effect=[True, None]))
        self.assertEqual(result, "unknown")
        self.assertEqual(self.client.report_reply.call_args.args[-1], "unknown")

    def test_concurrent_send_calls_are_serialized(self):
        self.client.claim_reply.side_effect = [{"parts": [{"text": "合成回执"}]}, None]
        send = Mock(return_value=True)
        with self.store.session(self.client) as session, ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(session.send_next, 1, "fixture@chatroom", send) for _ in range(2)]
            self.assertEqual({item.result(timeout=5) for item in calls}, {"sent", None})
        send.assert_called_once()

    def test_process_exit_mid_send_requires_review_instead_of_resending(self):
        script = """
import os
import sys
from types import SimpleNamespace
from tools.worker_runtime import WorkerStore
client = SimpleNamespace(claim_reply=lambda *_: {"parts": [{"text": "test"}]})
with WorkerStore(sys.argv[1]).session(client) as session:
    session.send_next(1, "fixture@chatroom", lambda *_: os._exit(42))
"""
        process = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script, self.path], timeout=15,
                                 cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(process.returncode, 42)
        self.assertEqual(self.store.counts()["delivery"]["state"], "sending")
        send = Mock()
        with self.store.session(self.client) as session:
            self.assertEqual(session.send_next(1, "fixture@chatroom", send), "unknown")
        send.assert_not_called()
        self.client.claim_reply.assert_not_called()
        self.assertEqual(self.client.report_reply.call_args.args[-1], "unknown")

    def test_single_sender_session_does_not_prevent_local_capture(self):
        with self.store.session(self.client) as session:
            with self.assertRaises(RuntimeError), WorkerStore(self.path).session(self.client):
                self.fail("第二个发送会话取得了同一个队列")
            self.assertTrue(WorkerStore(self.path).enqueue(self.event))
        with self.assertRaises(RuntimeError):
            session.flush_inbound()

    def test_connector_transfer_preserves_cursor_logs_and_retry_state(self):
        source = self.path.with_name("旧机 队列.sqlite3")
        store = WorkerStore(source)
        destination = self.path.parent / "新机 恢复目录"
        archive = self.path.parent / "换机备份"
        room = self.event["wechat_id"]
        pending = self.event | {"sort_seq": 12, "local_id": 3, "sender": "合成成员"}
        accepted = self.event | {"sender": "合成成员"}
        self.client.host, self.client.port = "localhost", 8770
        store.bind_adapter_profile("fixture-worker", "localhost", 8770, verified=True)
        with store.session(self.client, account="fixture-worker") as session:
            bridge = AdapterBridge(store, session, {1: room}, StringIO(), StringIO())
            bridge.execute({"op": "message", "event": accepted})
            self.assertEqual(session.flush_inbound(), 1)
            bridge.execute({"op": "message", "event": pending})
            self.assertEqual(store.start_cursor(1, room, 12, 100), (12, 100))
            bridge.journal.begin_send({"chat_id": 1, "chat_name": "合成群"}, "text", "收单 + 31",
                                      inbound_source=worker_event_key(room, 11, 2, ""))
            with store.connect() as db:
                db.execute("INSERT INTO delivery VALUES (1, ?, 1, ?, 'sending', NULL)", ("a" * 32, room))
            with patch("tools.worker_runtime.time.time", return_value=100):
                store.note_adapter("verified")

        transfer_state(source, archive)
        transfer_state(archive, destination, restore=True)
        restored = WorkerStore(destination / "worker.sqlite3")
        self.assertEqual(restored.cursor(1, room), (12, 100))
        with patch("tools.worker_runtime.time.time", return_value=10000):
            self.assertEqual(read_queue_counts(source)["adapter_state"], "stale")
            self.assertEqual(read_queue_counts(restored.path)["adapter_state"], "stopped")
        events, _, state = connector_activity_page(restored.path)
        self.assertEqual((state["pending"], len(events)), (1, 3))
        self.assertEqual(state["queue_account"], "fixture-worker")
        self.assertEqual(events[0]["related_event_id"], events[2]["id"])
        self.assertEqual(events[2]["upload_state"], "accepted")
        self.assertFalse(restored.enqueue(accepted))
        send = Mock()
        with restored.session(self.client, account="fixture-worker") as session:
            WeChatActivity(restored.path)
            self.assertEqual(session.send_next(1, room, send), "unknown")
            self.assertEqual(session.flush_inbound(), 1)
            self.assertEqual(session.flush_inbound(), 0)
        send.assert_not_called()
        self.client.report_reply.assert_called_once_with("a" * 32, "unknown")
        self.assertEqual([call.args[0] for call in self.client.submit.call_args_list], [accepted, pending])
        self.assertEqual(connector_activity_page(restored.path)[0][0]["state"], "unknown")
        self.assertEqual(store.counts()["pending"], 1)
        self.assertEqual(store.counts()["delivery"]["state"], "sending")

    def test_connector_transfer_refuses_live_queue_corrupt_backup_and_existing_destination(self):
        archive = self.path.parent / "备份"
        destination = self.path.parent / "恢复目录"
        with self.store.session(self.client):
            with self.assertRaisesRegex(RuntimeError, "已有连接器正在使用"):
                transfer_state(self.path, archive)
        self.assertFalse(archive.exists())

        transfer_state(self.path, archive)
        self.assertTrue(journal_path(archive / "worker.sqlite3").is_file())
        destination.mkdir()
        sentinel = destination / "保留.txt"
        sentinel.write_text("现有内容", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            transfer_state(archive, destination, restore=True)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "现有内容")

        with journal_path(archive / "worker.sqlite3").open("ab") as log:
            log.write(b"corruption")
        unused_destination = destination.with_name("另一个恢复目录")
        with self.assertRaisesRegex(ValueError, "文件校验失败"):
            transfer_state(archive, unused_destination, restore=True)
        self.assertFalse(unused_destination.exists())

    def test_windows_bridge_records_inbound_only_for_configured_binding(self):
        with self.store.session(self.client) as session:
            bridge = AdapterBridge(self.store, session, {1: "fixture@chatroom"}, StringIO(), StringIO())
            event = self.event | {"sender": "合成来信者"}
            with self.assertRaises(ValueError):
                bridge.execute({"op": "message", "event": event | {"wechat_id": "other@chatroom"}})
            self.assertTrue(bridge.execute({"op": "message", "event": event})["stored"])
            self.assertFalse(bridge.execute({"op": "message", "event": event})["stored"])
            entry, = bridge.execute({"op": "logs", "direction": "received"})["events"]
            self.assertEqual((entry["participant"], entry["preview"]), ("合成来信者", "45各31"))
            self.assertEqual(bridge.execute({"op": "status"})["pending"], 1)

    def test_wrong_adapter_ack_is_preserved_as_uncertain(self):
        self.client.claim_reply.return_value = {"parts": [{"text": "合成回执"}]}
        requests = [{"op": "reply", "chat_id": 1, "wechat_id": "fixture@chatroom"},
                    {"op": "outcome", "id": "wrong", "result": "confirmed"}]
        source = StringIO("".join(json.dumps(row) + "\n" for row in requests))
        output = StringIO()
        with self.store.session(self.client) as session:
            bridge = AdapterBridge(self.store, session, {1: "fixture@chatroom"}, source, output)
            bridge.run()
        request, = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(request["op"], "send")
        self.assertEqual(self.store.counts()["delivery"]["result"], "unknown")
        self.client.report_reply.assert_not_called()
        with self.store.session(self.client) as session:
            self.assertEqual(session.flush_result(), "unknown")
        self.assertEqual(self.client.report_reply.call_args.args[-1], "unknown")

    def test_reply_log_links_the_exact_source_across_equal_sequences_and_groups(self):
        event = self.event | {"sender": "合成成员", "shard": "part:a"}
        aliases = {1: "fixture@chatroom", 2: "other@chatroom"}
        precise = worker_event_key(aliases[1], event["sort_seq"], event["local_id"], event["shard"])
        self.client.claim_reply.return_value = {"parts": [{"text": "合成回执"}], "inbound_source": precise}
        with self.store.session(self.client) as session:
            bridge = AdapterBridge(self.store, session, aliases, StringIO(), StringIO())
            bridge.exchange_part = Mock(return_value=True)
            bridge.execute({"op": "message", "event": event})
            bridge.execute({"op": "message", "event": event | {"shard": "part:b"}})
            bridge.execute({"op": "message", "event": event | {"chat_id": 2, "wechat_id": aliases[2]}})
            returned = bridge.execute({"op": "reply", "chat_id": 1, "wechat_id": aliases[1]})
            self.assertEqual(returned["outcome"], "sent")
        sent, _ = activity_page(self.path, direction="sent")
        incoming, _ = activity_page(self.path, direction="received")
        first_source = incoming[-1]
        self.assertEqual(sent[0]["related_event_id"], first_source["id"])
        self.assertEqual(first_source["related_event_id"], sent[0]["id"])
        self.assertTrue(all(item["related_event_id"] is None for item in incoming[:-1]))
        anchored, _ = activity_page(self.path, chat_id=1, at=first_source["id"])
        self.assertEqual([item["id"] for item in anchored], [first_source["id"]])

    def test_existing_log_without_links_still_opens(self):
        with closing(sqlite3.connect(journal_path(self.path))) as db:
            db.executescript("""CREATE TABLE event (
                id INTEGER PRIMARY KEY, observed_at TEXT, chat_id INTEGER, chat_name TEXT,
                direction TEXT, participant TEXT, kind TEXT, preview TEXT, state TEXT, source_id TEXT);
                INSERT INTO event VALUES (1, '2026-11-26T00:00:00Z', 1, '合成群', 'sent', '',
                                          'text', '旧回执', 'sent', NULL);
            """)
        entries, _ = activity_page(self.path)
        self.assertEqual(entries[0]["preview"], "旧回执")
        self.assertIsNone(entries[0]["related_event_id"])

    def test_bridge_keeps_offline_messages_for_a_removed_binding_out_of_upload(self):
        self.store.enqueue(self.event)
        with self.store.session(self.client) as session:
            bridge = AdapterBridge(self.store, session, {2: "other@chatroom"}, StringIO(), StringIO())
            self.assertEqual(bridge.execute({"op": "flush"}), {"submitted": 0, "outcome": None})
        self.assertEqual(self.store.counts()["rejected"], 1)
        self.client.submit.assert_not_called()
        source = queue_event_key(1, self.event["sort_seq"], self.event["local_id"], self.event["wechat_id"], "")
        outcome = read_queue_counts(self.path, sources=[source])["upload_states"][source]
        self.assertEqual(outcome, {"upload_state": "rejected", "upload_code": LOCAL_SCOPE_REJECTION})

    def test_removed_binding_releases_interrupted_claim_before_sending_in_another_group(self):
        self.client.claim_reply.side_effect = [TimeoutError("领取响应断开"), {"parts": [{"text": "合成回执"}]}]
        send = Mock(return_value=True)
        with self.store.session(self.client) as session, self.assertRaises(TimeoutError):
            session.send_next(1, "fixture@chatroom", send)
        old_request = self.client.claim_reply.call_args.args[-1]
        self.client.report_reply.side_effect = [TimeoutError("释放响应断开"), WorkerRequestError(409), None]
        with WorkerStore(self.path).session(self.client) as session:
            bridge = AdapterBridge(self.store, session, {2: "other@chatroom"}, StringIO(), StringIO())
            with self.assertRaises(TimeoutError):
                bridge.execute({"op": "flush"})
            self.assertEqual(self.store.counts()["delivery"]["result"], "queued")
        with WorkerStore(self.path).session(self.client) as session:
            bridge = AdapterBridge(self.store, session, {2: "other@chatroom"}, StringIO(), StringIO())
            bridge.send_part = send
            target = {"op": "reply", "chat_id": 2, "wechat_id": "other@chatroom"}
            self.assertEqual(bridge.execute(target), {"outcome": "queued"})
            self.assertEqual(bridge.execute(target), {"outcome": "sent"})
        self.assertEqual(self.client.report_reply.call_args_list[0].args, (old_request, "queued"))
        self.assertEqual(self.client.report_reply.call_args_list[1].args, (old_request, "queued"))
        self.assertEqual(self.client.claim_reply.call_args.args[:2], (2, "other@chatroom"))
        send.assert_called_once_with(2, "other@chatroom", {"text": "合成回执"})
        self.assertIsNone(self.store.counts()["delivery"])

    def test_server_revoking_a_claim_keeps_other_groups_available(self):
        self.client.claim_reply.side_effect = [WorkerRequestError(403), {"parts": [{"text": "合成回执"}]}]
        send = Mock(return_value=True)
        with self.store.session(self.client) as session:
            with self.assertRaises(WorkerRequestError) as rejected:
                session.send_next(1, "fixture@chatroom", send)
            self.assertEqual(rejected.exception.status, 403)
            self.assertEqual(session.send_next(2, "other@chatroom", send), "sent")
        send.assert_called_once_with(2, "other@chatroom", {"text": "合成回执"})

    def test_bridge_uploads_new_messages_while_reply_confirmation_retries(self):
        bindings = {1: self.event["wechat_id"], 2: "other@chatroom"}
        self.client.claim_reply.side_effect = [{"parts": [{"text": "原回执"}]}, {"parts": [{"text": "新群回执"}]}]
        self.client.report_reply.side_effect = [WorkerRequestError(503), WorkerRequestError(503), None, None]
        send = Mock(return_value=True)
        with self.store.session(self.client) as session:
            bridge = AdapterBridge(self.store, session, bindings, StringIO(), StringIO())
            bridge.send_part = send
            with self.assertRaises(WorkerRequestError):
                bridge.execute({"op": "reply", "chat_id": 1, "wechat_id": bindings[1]})
        request = self.client.claim_reply.call_args.args[-1]
        first = self.event | {"sender": "合成成员甲"}
        second = first | {"chat_id": 2, "wechat_id": bindings[2], "sender": "合成成员乙"}
        with WorkerStore(self.path).session(self.client) as session:
            bridge = AdapterBridge(self.store, session, bindings, StringIO(), StringIO())
            bridge.send_part = send
            for event in (first, second):
                bridge.execute({"op": "message", "event": event})
            with self.assertRaises(WorkerRequestError) as failure:
                bridge.execute({"op": "flush"})
            self.assertEqual(failure.exception.status, 503)
            self.assertEqual(self.store.counts()["pending"], 0)
            self.assertEqual(self.store.counts()["delivery"]["result"], "sent")
            self.assertEqual(bridge.execute({"op": "flush"}), {"submitted": 0, "outcome": "sent"})
            self.assertEqual(bridge.execute({"op": "reply", "chat_id": 2, "wechat_id": bindings[2]}), {"outcome": "sent"})
        self.assertEqual([call.args[0]["chat_id"] for call in self.client.submit.call_args_list], [1, 2])
        self.assertEqual([call.args for call in self.client.report_reply.call_args_list[:3]], [(request, "sent")] * 3)
        self.assertEqual([(call.args[0], call.args[2]["text"]) for call in send.call_args_list], [(1, "原回执"), (2, "新群回执")])

    def test_uncertain_result_still_retries_a_temporary_server_error_and_records_a_conflict(self):
        room = "fixture@chatroom"
        self.store.configure_groups({1: room})
        self.client.claim_reply.return_value = {"parts": [{"text": "合成回执"}]}
        self.client.report_reply.side_effect = [WorkerRequestError(503), WorkerRequestError(409)]
        send = Mock(return_value=False)
        with self.store.session(self.client) as session:
            with self.assertRaises(WorkerRequestError) as failure:
                session.send_next(1, room, send)
            self.assertEqual(failure.exception.status, 503)
            self.assertEqual(self.store.counts()["delivery"]["result"], "unknown")
            self.assertEqual(read_queue_counts(self.path)["reply_conflicts"], [])
        with WorkerStore(self.path).session(self.client) as session:
            self.assertEqual(session.flush_result(), "conflict")
        conflict, = read_queue_counts(self.path)["reply_conflicts"]
        self.assertEqual(conflict["result"], "unknown")
        self.assertEqual(self.store.reply_scope(), {})
        send.assert_called_once()

    def test_desktop_inspects_live_queue_and_filters_without_recovering_the_sender_log(self):
        log = WeChatActivity(self.path)
        log.received({"id": 1, "name": "合成群一"}, "合成成员", "fixture", "text", "观察样本 A01")
        log.begin_send({"chat_id": 2, "chat_name": "合成群二"}, "text", "合成回执 B01")
        self.store.enqueue(self.event)
        with self.store.session(self.client):
            output = StringIO()
            with redirect_stdout(output):
                inspect_state(["--state", str(self.path), "--chat-id", "2", "--review", "--query", "b01"], self.path.parent)
        result = json.loads(output.getvalue())
        self.assertTrue(result["queue_available"])
        self.assertEqual(result["pending"], 1)
        self.assertEqual([group["chat_name"] for group in result["groups"]], ["合成群一", "合成群二"])
        self.assertEqual(result["review"], 1)
        row, = result["events"]
        self.assertEqual((row["direction"], row["state"], row["preview"]), ("sent", "sending", "合成回执 B01"))

        missing = self.path.with_name("missing.sqlite3")
        with redirect_stdout(StringIO()):
            inspect_state(["--state", str(missing)], missing.parent)
        self.assertFalse(missing.exists())
        self.assertFalse(journal_path(missing).exists())

    def test_local_controls_prevent_new_reads_and_replies_but_flush_previous_messages(self):
        event = self.event | {"sender": "合成成员"}
        target = {"op": "reply", "chat_id": 1, "wechat_id": "fixture@chatroom"}
        with self.store.session(self.client) as session:
            bridge = AdapterBridge(self.store, session, {1: "fixture@chatroom"}, StringIO(), StringIO())
            bridge.execute({"op": "message", "event": event})
            self.store.apply_controls({"paused": True})
            self.assertTrue(bridge.execute({"op": "status"})["paused"])
            with self.assertRaisesRegex(ValueError, "监听已暂停"):
                bridge.execute({"op": "message", "event": event | {"sort_seq": 12}})
            self.assertEqual(bridge.execute(target)["outcome"], "paused")
            self.client.claim_reply.assert_not_called()
            self.assertEqual(bridge.execute({"op": "flush"})["submitted"], 1)
            self.client.submit.assert_called_once_with(event)
            self.store.apply_controls({"paused": False})
            self.assertTrue(bridge.execute({"op": "message", "event": event | {"sort_seq": 12}})["stored"])

    def test_group_settings_apply_atomically_to_exact_bindings_only(self):
        changes = {"chat_id": 1, "wechat_id": "fixture@chatroom", "listening": False, "replies": True}
        self.store.configure_groups({1: "fixture@chatroom", 2: "other@chatroom"})
        with self.assertRaisesRegex(ValueError, "绑定已变化"):
            self.store.apply_controls({"groups": [changes, changes | {"chat_id": 2}]})
        self.assertEqual(self.store.reply_scope(), {1: "fixture@chatroom", 2: "other@chatroom"})
        self.store.apply_controls({"groups": [changes]})
        persisted = WorkerStore(self.path)
        fixture = persisted.adapter_status()["bindings"][0]
        self.assertEqual((fixture["listening"], fixture["replies"]), (False, False))
        self.assertEqual(persisted.reply_scope(), {2: "other@chatroom"})
        persisted.configure_groups({1: "rebound@chatroom", 2: "other@chatroom"})
        self.assertEqual(persisted.reply_scope(), {1: "rebound@chatroom", 2: "other@chatroom"})

    def test_replies_disabled_after_claim_are_released_before_dispatch(self):
        output = StringIO()

        def claim(*_args):
            self.store.apply_controls({"groups": [
                {"chat_id": 1, "wechat_id": "fixture@chatroom", "listening": True, "replies": False}
            ]})
            return {"parts": [{"text": "合成回执"}]}

        self.client.claim_reply.side_effect = claim
        with self.store.session(self.client) as session:
            bridge = AdapterBridge(self.store, session, {1: "fixture@chatroom"}, StringIO(), output)
            self.assertEqual(bridge.execute({"op": "reply", "chat_id": 1, "wechat_id": "fixture@chatroom"})["outcome"], "queued")
            self.assertEqual(output.getvalue(), "")
            self.assertEqual(self.client.report_reply.call_args.args[-1], "queued")
            event = self.event | {"sender": "合成成员"}
            self.assertTrue(bridge.execute({"op": "message", "event": event})["stored"])


if __name__ == "__main__":
    unittest.main()
