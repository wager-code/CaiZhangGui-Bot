import importlib.util
import json
import sqlite3
import ssl
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from tempfile import TemporaryDirectory
from pathlib import Path
from threading import Event
from unittest.mock import patch

from test_cpp_robot_upload import OUTBOX

SCRIPT = Path(__file__).resolve().parents[1] / "desktop" / "SixCount.CppPreview" / "robot_server.py"
SPEC = importlib.util.spec_from_file_location("robot_server_client", SCRIPT)
CLIENT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLIENT)


class RobotServerAuthorizationTests(unittest.TestCase):
    now = 1_900_000_000

    def snapshot(self):
        return {"wechat_account_id": "fixture", "lease_expires_at": self.now + 10,
                "groups": [{"group_id": "same@chatroom", "revision": "r1", "enabled": False, "revoked": False,
                            "begins_at": self.now - 20, "expires_at": self.now + 1000}]}

    def test_scope_lease_and_duplicate_rows_are_validated(self):
        body = self.snapshot()
        self.assertEqual(CLIENT.read_snapshot(body, "fixture", self.now), body)
        with self.assertRaises(ValueError):
            CLIENT.read_snapshot(body, "wrong-account", self.now)
        with self.assertRaises(ValueError):
            CLIENT.read_snapshot(body, "fixture", self.now + 10)
        with self.assertRaises(ValueError):
            CLIENT.read_snapshot(body | {"groups": body["groups"] * 2}, "fixture", self.now)
        with self.assertRaises(ValueError):
            CLIENT.read_snapshot(body | {"lease_expires_at": self.now + 61}, "fixture", self.now)

    def test_https_retry_sends_identical_revision_and_operation_id(self):
        server = CLIENT.RobotServer("https://example.invalid:443/robot", "fixture-device-token")
        self.assertEqual(server.context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(server.context.check_hostname)
        request = {"op": "change", "wechat_account_id": "fixture", "group_id": "same@chatroom",
                   "operation_id": "fixture-operation", "revision": "r1", "operation": "add", "days": 31}
        body = json.dumps(self.snapshot()).encode()
        with patch.object(CLIENT.http.client, "HTTPSConnection") as factory, patch.object(CLIENT, "time", return_value=self.now):
            connection = factory.return_value
            reply = connection.getresponse.return_value
            reply.read.return_value = body
            reply.status = 503
            self.assertEqual(server.request(request), {"status": "offline"})
            reply.status = 200
            self.assertEqual(server.request(request)["status"], "ok")
            first, second = connection.request.call_args_list
            self.assertEqual(first, second)
            method, path, payload, headers = second.args
            self.assertEqual((method, path), ("POST", "/robot/v1/robot/authorizations/change"))
            self.assertEqual(json.loads(payload), {k: v for k, v in request.items() if k != "op"})
            self.assertEqual(headers["Authorization"], "Bearer fixture-device-token")
            reply.status = 409
            self.assertEqual(server.request(request)["status"], "conflict")

    def test_monitoring_epoch_is_preserved_and_validated(self):
        body = self.snapshot()
        group = body["groups"][0]
        group["monitoring_epoch"] = "continuous-monitoring-1"
        self.assertEqual(CLIENT.read_snapshot(body, "fixture", self.now), body)
        for invalid in (None, 1, "", " " * 4, "x" * 161):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                group["monitoring_epoch"] = invalid
                CLIENT.read_snapshot(body, "fixture", self.now)

    def test_denial_and_wrong_account_are_distinct_from_offline(self):
        with self.assertRaises(ValueError):
            CLIENT.RobotServer("http://example.invalid", "fixture-token")
        server = CLIENT.RobotServer("https://example.invalid", "fixture-token")
        request = {"op": "query", "wechat_account_id": "other-account"}
        with patch.object(CLIENT.http.client, "HTTPSConnection") as factory, patch.object(CLIENT, "time", return_value=self.now):
            reply = factory.return_value.getresponse.return_value
            reply.status = 403
            self.assertEqual(server.request(request), {"status": "denied"})
            reply.status = 200
            reply.read.return_value = json.dumps(self.snapshot()).encode()
            self.assertEqual(server.request(request), {"status": "invalid"})
            reply.status = 302
            self.assertEqual(server.request(request), {"status": "invalid"})

    def test_unconfirmed_change_is_restored_and_retried_after_worker_restart(self):
        request = {"op": "change", "wechat_account_id": "fixture", "group_id": "same@chatroom",
                   "operation_id": "disable-before-restart", "revision": "r1", "operation": "disable"}
        load = {"op": "pending_changes"}
        with TemporaryDirectory() as folder, patch.dict(CLIENT.os.environ, {
            "LOCALAPPDATA": folder, "SIXCOUNT_ROBOT_SERVER_URL": "https://example.invalid",
            "SIXCOUNT_ROBOT_DEVICE_TOKEN": "fixture-token",
        }), patch.object(CLIENT.http.client, "HTTPSConnection") as factory, patch.object(CLIENT, "time", return_value=self.now):
            connection = factory.return_value
            reply = connection.getresponse.return_value
            reply.read.return_value = json.dumps(self.snapshot()).encode()

            def worker(*commands):
                with patch.object(CLIENT.sys, "stdin", [json.dumps(command) for command in commands]), patch("builtins.print") as output:
                    CLIENT.main()
                return [json.loads(call.args[0]) for call in output.call_args_list]

            self.assertEqual(worker(request | {"op": "stage_change"}, load),
                             [{"status": "ok"}, {"status": "ok", "changes": [request]}])
            connection.request.assert_not_called()
            reply.status = 503
            self.assertEqual(worker(request), [{"status": "offline"}])
            self.assertEqual(worker(load), [{"status": "ok", "changes": [request]}])

            with patch.dict(CLIENT.os.environ, {"SIXCOUNT_ROBOT_DEVICE_TOKEN": "another-device-token"}):
                self.assertEqual(worker(load), [{"status": "ok", "changes": []}])
            reply.status = 403
            self.assertEqual(worker(request), [{"status": "denied"}])
            self.assertEqual(worker(load), [{"status": "ok", "changes": [request]}])

            reply.status = 200
            self.assertEqual(worker(request)[0]["status"], "ok")
            self.assertEqual(worker(load), [{"status": "ok", "changes": []}])
            first, denied, retried = connection.request.call_args_list
            self.assertEqual(first, denied)
            self.assertEqual(first, retried)

    def test_worker_publishes_updated_grants_for_collection_and_commit(self):
        first, second = "fixture", "fixture-b"
        room = "same@chatroom"
        watch = {"scope": "r1", "verified_at": self.now,
                 "not_before": self.now - 20, "not_after": self.now + 10}
        initial = self.snapshot()
        initial["groups"][0]["enabled"] = True
        with TemporaryDirectory() as folder, patch.dict(CLIENT.os.environ, {
            "LOCALAPPDATA": folder, "SIXCOUNT_ROBOT_SERVER_URL": "https://example.invalid",
            "SIXCOUNT_ROBOT_DEVICE_TOKEN": "fixture-token",
        }), patch.object(CLIENT.http.client, "HTTPSConnection") as factory, \
                patch.object(CLIENT, "time", return_value=self.now), patch.object(OUTBOX, "time", return_value=self.now) as clock:
            server = CLIENT.RobotServer.configured()
            store = OUTBOX.RobotOutbox.for_server(server)
            reply = factory.return_value.getresponse.return_value

            def authorize(account, status, snapshot, **change):
                command = {"op": "change" if change else "query", "wechat_account_id": account, **change}
                reply.status = status
                reply.read.return_value = json.dumps(snapshot).encode()
                with patch.object(CLIENT.sys, "stdin", [json.dumps(command)]), patch("builtins.print") as output:
                    CLIENT.main()
                return json.loads(output.call_args.args[0])["status"]

            def enqueue(identifier, current_watch):
                packet = {"wechat_account_id": first, "group_id": room, "source_message_id": identifier,
                          "message_time": self.now, "direction": "incoming", "text": "合成原文"}
                return store.save_poll(first, room, "r1", (10, self.now), [(packet, [])], watch=current_watch)

            self.assertFalse(store.capture_allowed(first, room, watch))
            self.assertEqual(authorize(first, 200, initial), "ok")
            self.assertEqual(authorize(second, 200, initial | {"wechat_account_id": second}), "ok")
            self.assertTrue(enqueue("100", watch))
            self.assertEqual(authorize(first, 503, {}), "offline")
            self.assertTrue(store.capture_allowed(first, room, watch))
            clock.return_value = self.now + 10
            self.assertFalse(store.capture_allowed(first, room, watch))
            clock.return_value = self.now

            shortened = initial | {"groups": [initial["groups"][0] | {"expires_at": self.now + 4}]}
            self.assertEqual(authorize(first, 200, shortened), "ok")
            self.assertFalse(enqueue("101", watch))
            limited_watch = watch | {"not_after": self.now + 4}
            self.assertTrue(store.capture_allowed(first, room, limited_watch))

            expired = initial | {"groups": [initial["groups"][0] | {"revision": "r2", "expires_at": self.now}]}
            self.assertEqual(authorize(first, 200, expired, group_id=room, revision="r1",
                                       operation_id="reduce-1", operation="reduce", days=1), "ok")
            self.assertFalse(enqueue("102", limited_watch))
            self.assertEqual(authorize(first, 200, initial), "ok")
            revoked = initial | {"groups": [initial["groups"][0] | {"revision": "r3", "revoked": True}]}
            self.assertEqual(authorize(first, 200, revoked), "ok")
            self.assertFalse(enqueue("103", watch))
            self.assertTrue(store.capture_allowed(second, room, watch))
            self.assertEqual(authorize(second, 403, {}), "denied")
            self.assertFalse(store.capture_allowed(second, room, watch))
            self.assertEqual([row["source_message_id"] for row in store.snapshot(first)["messages"]], ["100"])

    def test_parallel_query_cannot_publish_older_authorization_after_revocation(self):
        account, second = "fixture", "fixture-b"
        room = "same@chatroom"
        query = {"op": "query", "wechat_account_id": account}
        enabled = self.snapshot()
        enabled["groups"][0]["enabled"] = True
        revoked = enabled | {"groups": [enabled["groups"][0] | {"revision": "r2", "revoked": True}]}
        watch = {"scope": "r1", "verified_at": self.now, "not_before": self.now - 20, "not_after": self.now + 10}
        entered, release = Event(), Event()

        def old_snapshot(_command):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("测试未放行旧授权回包")
            return {"status": "ok", "snapshot": enabled}

        def current_snapshot(command):
            if command["wechat_account_id"] == second:
                return {"status": "ok", "snapshot": enabled | {"wechat_account_id": second}}
            return {"status": "ok", "snapshot": revoked}

        with TemporaryDirectory() as folder, patch.dict(CLIENT.os.environ, {"LOCALAPPDATA": folder}), \
                patch.object(OUTBOX, "time", return_value=self.now), ThreadPoolExecutor(max_workers=1) as executor:
            old = CLIENT.RobotServer("https://example.invalid", "fixture-token")
            current = CLIENT.RobotServer("https://example.invalid", "fixture-token")
            old_store, current_store = OUTBOX.RobotOutbox.for_server(old), OUTBOX.RobotOutbox.for_server(current)
            with patch.object(old, "request", side_effect=old_snapshot), \
                    patch.object(current, "request", side_effect=current_snapshot) as request:
                pending = executor.submit(old.query_authorization, old_store, query)
                try:
                    self.assertTrue(entered.wait(3))
                    overlap = current.query_authorization(current_store, query)
                    other_query = query | {"wechat_account_id": second}
                    self.assertEqual(current.query_authorization(current_store, other_query)["status"], "ok")
                finally:
                    release.set()
                self.assertEqual(pending.result(5)["status"], "ok")
                if overlap["status"] == "ok":
                    self.assertFalse(current_store.capture_allowed(account, room, watch),
                                     "较晚到达的旧查询恢复了已经撤销的采集权限")
                self.assertEqual(overlap, {"status": "deferred"})
                request.assert_called_once_with(other_query)
                self.assertEqual(current.query_authorization(current_store, query)["snapshot"], revoked)
                self.assertFalse(current_store.capture_allowed(account, room, watch))
                self.assertTrue(current_store.capture_allowed(second, room, watch))

    def test_stop_is_saved_before_a_contended_authorization_request(self):
        account, room = "fixture", "same@chatroom"
        command = {"op": "change", "wechat_account_id": account, "group_id": room,
                   "revision": "r1", "operation_id": "stop-once", "operation": "disable"}
        result = {"status": "ok", "snapshot": self.snapshot()}
        with TemporaryDirectory() as folder, patch.dict(CLIENT.os.environ, {"LOCALAPPDATA": folder}):
            server = CLIENT.RobotServer("https://example.invalid", "fixture-token")
            store = OUTBOX.RobotOutbox.for_server(server)
            with patch.object(server, "request", return_value=result) as request:
                with store.authorization_lock(account) as acquired:
                    self.assertTrue(acquired)
                    self.assertEqual(server.change_authorization(store, command), {"status": "deferred"})
                    restarted = OUTBOX.RobotOutbox.for_server(server)
                    self.assertEqual(restarted.pending_authorizations(), [command])
                    self.assertEqual(restarted.stopped_rooms(account), {room})
                    request.assert_not_called()
                self.assertEqual(server.change_authorization(restarted, command), result)
                request.assert_called_once_with(command)
                self.assertEqual(restarted.pending_authorizations(), [])

    def test_two_room_stops_survive_legacy_migration_and_confirm_independently(self):
        account, backup = "fixture", "fixture-b"
        first_room, second_room, third_room = "same@chatroom", "second@chatroom", "third@chatroom"
        first = {"op": "change", "wechat_account_id": account, "group_id": first_room,
                 "revision": "r1", "operation_id": "old-disable", "operation": "disable"}
        second = first | {"group_id": second_room, "operation_id": "new-clear", "operation": "clear"}
        with TemporaryDirectory() as folder, patch.object(OUTBOX, "time", return_value=self.now):
            path = Path(folder) / "legacy.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("""CREATE TABLE authorization_changes (
                    account TEXT PRIMARY KEY, operation_id TEXT NOT NULL, request TEXT NOT NULL)""")
                db.execute("INSERT INTO authorization_changes VALUES (?,?,?)", (account, first["operation_id"], json.dumps(first)))

            store = OUTBOX.RobotOutbox(path, require_server_grant=True)
            watch = {"scope": "r1", "verified_at": self.now, "not_before": self.now - 20, "not_after": self.now + 10}
            server = CLIENT.RobotServer("https://example.invalid", "fixture-token")
            snapshot = self.snapshot()
            grant = snapshot["groups"][0] | {"enabled": True}
            snapshot["groups"] = [grant | {"group_id": room} for room in (first_room, second_room, third_room)]
            store.record_authorization(account, snapshot)
            store.record_authorization(backup, snapshot | {"wechat_account_id": backup})
            self.assertFalse(store.capture_allowed(account, first_room, watch))
            self.assertTrue(store.capture_allowed(account, second_room, watch))
            with store.authorization_lock(account) as acquired:
                self.assertTrue(acquired)
                self.assertEqual(server.change_authorization(store, second), {"status": "deferred"})
                self.assertEqual(server.change_authorization(store, second | {"operation_id": "collision"}), {"status": "busy"})

            restarted = OUTBOX.RobotOutbox(path, require_server_grant=True)
            self.assertEqual(restarted.pending_authorizations(), [first, second])
            for room in (first_room, second_room):
                self.assertFalse(restarted.capture_allowed(account, room, watch))
                self.assertTrue(restarted.capture_allowed(backup, room, watch))
            self.assertTrue(restarted.capture_allowed(account, third_room, watch))

            for command in (second, first):
                result = {"status": "ok", "snapshot": snapshot}
                with patch.object(server, "request", return_value=result) as request:
                    self.assertEqual(server.change_authorization(restarted, command), result)
                    request.assert_called_once_with(command)
                self.assertFalse(restarted.capture_allowed(account, first_room, watch))
                self.assertFalse(restarted.capture_allowed(account, second_room, watch))
                self.assertEqual(restarted.pending_authorizations(), [first] if command == second else [])


if __name__ == "__main__":
    unittest.main()
