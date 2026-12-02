import base64
import importlib.util
import json
import sqlite3
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from email.utils import formatdate
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / "desktop" / "SixCount.CppPreview"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


OUTBOX = load("robot_outbox")
SERVER = load("robot_server")
A, B = "fixture-a", "fixture-b"
ONE, TWO = "one@chatroom", "two@chatroom"
NOW = 1_900_000_000


def packet(account, room, identifier):
    return {"wechat_account_id": account, "group_id": room, "source_message_id": identifier,
            "collected_at": NOW, "message_time": NOW, "direction": "incoming", "text": "同样的正文"}


MESSAGE_SCHEMA = """
    CREATE TABLE Name2Id(user_name TEXT);
    CREATE TABLE Msg(local_id INTEGER PRIMARY KEY, local_type INTEGER, real_sender_id INTEGER,
        create_time INTEGER, message_content TEXT, source BLOB, packed_info_data BLOB,
        compress_content BLOB, server_id INTEGER, sort_seq INTEGER);
    INSERT INTO Name2Id VALUES ('fixture-b');
"""


class MessageAdapter:
    _MSG_ORDER_ASC = "ORDER BY sort_seq ASC, local_id ASC"

    def __init__(self, shards, table="Msg"):
        self.shards = shards
        self.table = table

    def get_messages(self, room, limit):
        return self._run_msg_query(room, lambda tables: self._shard_rows(
            tables, "", (), "ORDER BY sort_seq DESC", limit))

    def _run_msg_query(self, room, query):
        return query([(db, self.table) for db in self.shards[room]])

    def _shard_label(self, db):
        return Path(db.execute("PRAGMA database_list").fetchone()[2]).name

    def _shard_rows(self, tables, clause, params, order_ext, per_shard_limit):
        rows = []
        for db, table in tables:
            try:
                rows.extend(db.execute(f'SELECT *, ? AS shard FROM "{table}" {clause} {order_ext} LIMIT ?',
                                       (self._shard_label(db), *params, per_shard_limit)).fetchall())
            except sqlite3.DatabaseError:
                continue
        return rows

    def _name2id_map(self, db):
        try:
            return dict(db.execute("SELECT rowid,user_name FROM Name2Id"))
        except sqlite3.DatabaseError:
            return {}

    def _shard_maps(self, tables):
        return {self._shard_label(db): self._name2id_map(db) for db, _ in tables}

    def _msg_row_to_dict(self, row, maps):
        return {"sort_seq": row["sort_seq"], "shard": row["shard"], "local_id": row["local_id"],
                "create_time": row["create_time"], "content": row["message_content"], "type": "文本",
                "sender_username": maps[row["shard"]].get(row["real_sender_id"], "")}


class RobotUploadTests(unittest.TestCase):
    def test_fresh_capture_queues_only_authorized_orders_images_and_query_commands(self):
        filters = load("robot_capture_rules")
        target = SimpleNamespace(account=SimpleNamespace(wxid=A), pid=7, process_created=10)
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: (target,)), ErrorCode=object())
        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store = OUTBOX.RobotOutbox(root / "filtered.sqlite3", require_server_grant=True)
            store.record_authorization(A, {"lease_expires_at": NOW + 30, "groups": [
                {"group_id": ONE, "revision": "scope", "monitoring_epoch": "epoch",
                 "enabled": True, "revoked": False, "begins_at": NOW - 2, "expires_at": NOW + 120}]})
            queried = []
            rows = []

            def page(room, since_seq, **kwargs):
                queried.append(room)
                return [row for row in rows if row["sort_seq"] > since_seq]

            worker = bridge.Source(root, store, capture=ExitStack(), original_image_reader=lambda *args: None,
                                   use_text_ai=True, capture_filter=filters.capture_kind)
            worker.catalog = {A: ({ONE: "授权群", TWO: "未授权群"}, (7, 10))}
            worker.readers = {A: SimpleNamespace(latest_message_sequence=lambda room: 0, get_new_messages=page)}
            watches = [{"id": room, "token": index, "scope": "scope", "monitoring_epoch": "epoch",
                        "verified_at": NOW, "not_before": NOW - 2, "not_after": NOW + 30}
                       for index, room in enumerate((ONE, TWO))]
            with worker.capture, patch.object(bridge, "time", return_value=NOW), patch.object(OUTBOX, "time", return_value=NOW):
                worker.poll({"account": A, "watch": watches})
                cases = (
                    ("早上好，今天 18 点开会", "文本", B),
                    ("报表", "文本", A),
                    ("07 各 37", "引用消息", B),
                    ("<msg><appmsg>07 各 37</appmsg></msg>", "文本", B),
                    ("查单图片 #12", "文本", B),
                    ("08、09各7元", "文本", B),
                    ("设置天数31", "文本", B),
                    ("", "图片", B),
                    ("", "图片", A),
                    ("今天11:30开会", "文本", B),
                    ("这一期我觉得特码06有机会", "文本", B),
                    ("平码 22 9", "文本", B),
                )
                rows.extend({"sort_seq": seq, "local_id": seq, "source_message_id": str(seq),
                             "shard": "fixture.db", "create_time": NOW, "sender_username": sender,
                             "type": kind, "content": body}
                            for seq, (body, kind, sender) in enumerate(cases, 1))
                worker.poll({"account": A, "watch": watches})
                worker.poll({"account": A, "watch": watches})
            self.assertEqual(queried, [ONE, ONE])
            with store.connect() as db:
                packets = {row[0]: json.loads(row[1]) for row in db.execute("SELECT identity,packet FROM messages")}
                self.assertEqual([row[0] for row in db.execute("SELECT identity FROM image_wait")], ["8"])
            self.assertEqual(set(packets), {"5", "6", "12"})
            self.assertNotIn("use_text_ai", packets["5"])
            self.assertTrue(packets["6"]["use_text_ai"])

    def test_waiting_image_survives_restart_and_acceptance_releases_original_once(self):
        original = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2ioAAAAASUVORK5CYII=")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "images.sqlite3"
            store = OUTBOX.RobotOutbox(path)
            image = packet(A, ONE, "41") | {"kind": "image", "text": "", "original_image": True}
            for sequence in (41, 42):
                self.assertTrue(store.save_poll(A, ONE, "scope", (sequence, NOW), [],
                                                images=[(image, 41, "shard")]))
            self.assertEqual([item["state"] for item in store.snapshot(A)["messages"]], ["waiting_image"])
            self.assertEqual(store.claim(NOW), (None, []))

            store = OUTBOX.RobotOutbox(path)
            self.assertEqual(store.cursor(A, ONE, "scope")[0], 42)
            entry, = store.due_images(A, ONE, "scope", NOW, None)
            self.assertTrue(store.update_image(entry, None, start_native=True))
            self.assertFalse(store.update_image(entry, None, start_native=True))
            self.assertTrue(store.update_image(entry, None, original=original))
            self.assertFalse(store.update_image(entry, None, original=original))
            self.assertTrue(store.save_poll(A, ONE, "scope", (43, NOW), [], images=[(image, 41, "shard")]))
            snapshot, = store.snapshot(A)["messages"]
            self.assertEqual(snapshot["text"], "【群图片】原图待上传")
            self.assertNotIn("image", snapshot)
            claim, rows = store.claim(NOW)
            row, = rows
            self.assertEqual(base64.b64decode(row[1]["image"], validate=True), original)
            self.assertEqual(row[1]["text"], "")
            store.finish(claim, rows, {}, NOW)

            store = OUTBOX.RobotOutbox(path)
            self.assertEqual(store.snapshot(A)["pending"], 1)
            claim, retry = store.claim(NOW + 3)
            replay, = retry
            self.assertEqual(replay[1], row[1])
            store.finish(claim, retry, {(ONE, "41"): ("accepted", "same-confirmation", "")}, NOW + 3)
            self.assertEqual(store.claim(NOW + 4), (None, []))
            with store.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM message_images").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM image_wait").fetchone()[0], 0)
            confirmed, = store.snapshot(A)["messages"]
            self.assertEqual((confirmed["state"], confirmed["text"]), ("accepted", "【群图片】原图已上传"))

    def test_capture_locks_and_cursor_cleanup_are_scoped_to_the_wechat_account(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "account-capture.sqlite3"
            first, second = OUTBOX.RobotOutbox(path), OUTBOX.RobotOutbox(path)
            self.assertTrue(first.save_poll(A, ONE, "scope-a", (10, NOW), []))
            self.assertTrue(second.save_poll(B, ONE, "scope-b", (19, NOW), []))
            first.retain_watches(A, {})
            self.assertIsNone(first.cursor(A, ONE, "scope-a"))
            self.assertEqual(second.cursor(B, ONE, "scope-b"), (19, NOW, 0, None, None))
            with first.capture_lock(A) as owns_a:
                with second.capture_lock(B) as owns_b:
                    with second.capture_lock(A) as same_account:
                        self.assertEqual((owns_a, owns_b, same_account), (True, True, False))
                self.assertEqual(second.cursor(B, ONE, "scope-b"), (19, NOW, 0, None, None))
            with second.capture_lock(A) as after_exit:
                self.assertTrue(after_exit)

    def test_pending_disable_blocks_a_stale_watch_after_restart(self):
        from unittest.mock import Mock

        targets = [SimpleNamespace(account=SimpleNamespace(wxid=account), pid=index, process_created=10)
                   for index, account in enumerate((A, B), 1)]
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: targets), ErrorCode=object())
        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")

        with TemporaryDirectory() as temp:
            root = Path(temp)
            store = OUTBOX.RobotOutbox(root / "queue.sqlite3")
            disable = {"wechat_account_id": A, "group_id": ONE, "operation_id": "stop-1", "operation": "disable"}
            self.assertTrue(store.stage_authorization(disable))
            resumed = bridge.Source(root, OUTBOX.RobotOutbox(store.path))
            resumed.catalog = {A: ({ONE: "同名群", TWO: "其他群"}, (1, 10)), B: ({ONE: "同名群"}, (2, 10))}
            first, second = Mock(), Mock()
            first.latest_message_sequence.return_value = second.latest_message_sequence.return_value = 10
            resumed.readers = {A: first, B: second}

            def poll(account, rooms):
                with patch.object(bridge, "time", return_value=NOW):
                    return resumed.poll({"account": account, "watch": [
                        {"id": room, "token": index, "scope": "stale-grant", "not_before": NOW - 100,
                         "verified_at": NOW, "not_after": NOW + 30}
                        for index, room in enumerate(rooms)
                    ]})["rooms"]

            self.assertEqual([entry["ready"] for entry in poll(A, [ONE, TWO])], [False, True])
            first.latest_message_sequence.assert_called_once_with(TWO)
            first.get_new_messages.assert_not_called()
            self.assertTrue(poll(B, [ONE])[0]["ready"])
            second.latest_message_sequence.assert_called_once_with(ONE)
            self.assertFalse(store.save_poll(A, ONE, "stale-grant", (11, NOW), [(packet(A, ONE, "11"), [])]))
            self.assertEqual(store.snapshot(A)["pending"], 0)

    def test_confirmed_stop_discards_in_flight_capture_and_survives_restart(self):
        from unittest.mock import Mock

        targets = [SimpleNamespace(account=SimpleNamespace(wxid=account), pid=index, process_created=10)
                   for index, account in enumerate((A, B), 1)]
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: targets), ErrorCode=object())
        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")

        for operation in ("disable", "clear"):
            with self.subTest(operation=operation), TemporaryDirectory() as temp:
                root = Path(temp)
                control = OUTBOX.RobotOutbox(root / "queue.sqlite3")
                capture = OUTBOX.RobotOutbox(control.path)
                accounts = {A: ({ONE: "目标群", TWO: "另一群"}, (1, 10)), B: ({ONE: "同 ID 群"}, (2, 10))}
                readers = {account: Mock() for account in accounts}
                for reader in readers.values():
                    reader.latest_message_sequence.return_value = 10

                def source(store):
                    worker = bridge.Source(root, store)
                    worker.catalog, worker.readers = accounts, readers
                    return worker

                def poll(worker, account, now, verified, rooms):
                    with patch.object(bridge, "time", return_value=now):
                        return [entry["ready"] for entry in worker.poll({"account": account, "watch": [
                            {"id": room, "token": index, "scope": "r1", "not_before": NOW - 10,
                             "verified_at": verified, "not_after": NOW + 30}
                            for index, room in enumerate(rooms)
                        ]})["rooms"]]

                worker = source(capture)
                self.assertEqual(poll(worker, A, NOW, NOW, [ONE, TWO]), [True, True])
                capture.save_poll(A, ONE, json.dumps([(1, 10), "r1"]), (10, NOW),
                                  [(packet(A, ONE, "10"), [])], lease_until=NOW + 30)

                def read_during_stop(room, **_):
                    if room == ONE:
                        command = {"wechat_account_id": A, "group_id": ONE, "operation_id": operation,
                                   "operation": operation}
                        with patch.object(OUTBOX, "time", return_value=NOW + 2, create=True):
                            self.assertTrue(control.stage_authorization(command))
                            control.finish_authorization(command)
                    return [{"sort_seq": 11, "shard": "message_0.db", "local_id": 11, "create_time": NOW + 1,
                             "sender_username": "fixture-member", "type": "文本", "content": "合成消息",
                             "source_message_id": "11"}]

                readers[A].get_new_messages.side_effect = read_during_stop
                self.assertEqual(poll(worker, A, NOW + 2, NOW, [ONE, TWO]), [False, True])
                self.assertEqual(capture.pending_authorizations(), [])
                self.assertEqual({(row["group_id"], row["source_message_id"]) for row in capture.snapshot(A)["messages"]},
                                 {(ONE, "10"), (TWO, "11")})

                restarted = source(OUTBOX.RobotOutbox(control.path))
                readers[A].reset_mock()
                self.assertEqual(poll(restarted, A, NOW + 3, NOW, [ONE]), [False])
                readers[A].latest_message_sequence.assert_not_called()
                readers[A].get_new_messages.assert_not_called()
                self.assertEqual(poll(restarted, B, NOW + 3, NOW, [ONE]), [True])
                self.assertEqual(poll(restarted, A, NOW + 4, NOW + 4, [ONE]), [True])
                readers[A].latest_message_sequence.assert_called_once_with(ONE)

    def test_capture_reads_payload_only_inside_the_active_time_window(self):
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: (
            SimpleNamespace(account=SimpleNamespace(wxid=A), pid=7, process_created=10),)), ErrorCode=object())
        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                      "wechatauto.db": SimpleNamespace(WeChatDB=MessageAdapter, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")

        with TemporaryDirectory() as tmp, ExitStack() as cleanup:
            root = Path(tmp)
            db = cleanup.enter_context(closing(sqlite3.connect(root / "observable-shard.db")))
            db.row_factory = sqlite3.Row
            observed = []

            def observe(seq, field, value):
                observed.append((seq, field))
                return value

            db.create_function("observe", 3, observe)
            db.executescript(MESSAGE_SCHEMA + """
                CREATE VIEW ObservedMsg AS
                SELECT local_id,local_type,real_sender_id,create_time,
                       observe(sort_seq,'body',message_content) AS message_content,source,packed_info_data,
                       observe(sort_seq,'compressed',compress_content) AS compress_content,server_id,sort_seq
                  FROM Msg;
            """)

            def append(seq, stamp):
                db.execute("INSERT INTO Msg VALUES(?,1,1,?,'合成文本',NULL,NULL,NULL,?,?)", (seq, stamp, seq, seq))

            source = bridge.Source(root, OUTBOX.RobotOutbox(root / "outbox.sqlite3"))
            source.catalog = {A: ({ONE: "合成群"}, (7, 10))}
            source.readers = {A: bridge.ProvisionedReader({ONE: [db]}, table="ObservedMsg")}

            def poll(now, watch):
                with patch.object(bridge, "time", return_value=now):
                    return source.poll({"account": A, "watch": watch})["rooms"]

            active = [{"id": ONE, "token": 1, "scope": "r1", "verified_at": NOW,
                       "not_before": NOW - 2, "not_after": NOW + 4}]
            append(10, NOW - 10)
            self.assertTrue(poll(NOW, active)[0]["ready"])
            with self.subTest(step="baseline"):
                self.assertEqual(observed, [])
            observed.clear()

            append(11, NOW - 1)
            append(12, NOW)
            append(13, NOW + 4)
            append(14, NOW + 2)
            self.assertTrue(poll(NOW + 3, active)[0]["ready"])
            with self.subTest(step="timestamp bounds"):
                self.assertCountEqual(observed, [(seq, field) for seq in (12, 14) for field in ("body", "compressed")])
            observed.clear()

            append(15, NOW + 3)
            self.assertEqual(poll(NOW + 4, []), [])
            self.assertEqual(observed, [])
            self.assertEqual({row["source_message_id"] for row in source.outbox.snapshot(A)["messages"]}, {"12", "14"})

    def test_authorization_scope_changes_reset_the_cursor_unless_monitoring_remains_continuous(self):
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: (
            SimpleNamespace(account=SimpleNamespace(wxid=A), pid=7, process_created=10),)), ErrorCode=object())
        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")

        epoch_one, epoch_two = {"monitoring_epoch": "epoch-1"}, {"monitoring_epoch": "epoch-2"}
        cases = (({}, {}, "r2", 4, False),
                 (epoch_one, epoch_two, "r1", 4, False),
                 (epoch_one, epoch_one, "r2", 4, True),
                 (epoch_one, epoch_one, "r2", 40, False))
        for initial, renewed, revision, reverified, continuous in cases:
            with self.subTest(initial=initial, renewed=renewed, revision=revision, reverified=reverified), TemporaryDirectory() as temp:
                root = Path(temp)
                records = [{"sort_seq": 10}]

                def append(seq, stamp):
                    records.append({"sort_seq": seq, "shard": "message_0.db", "local_id": seq,
                                    "source_message_id": str(seq), "create_time": stamp, "sender_username": B,
                                    "type": "文本", "content": f"合成消息 {seq}"})

                def start():
                    worker = bridge.Source(root, OUTBOX.RobotOutbox(root / "queue.sqlite3"))
                    worker.catalog = {A: ({ONE: "合成群"}, (7, 10))}
                    worker.readers = {A: SimpleNamespace(latest_message_sequence=lambda room: records[-1]["sort_seq"],
                        get_new_messages=lambda room, since_seq, limit, *, after=None, window=None:
                        [row for row in records if row["sort_seq"] > since_seq][:limit])}
                    return worker

                def poll(worker, stamp, scope, grant, verified_at):
                    with patch.object(bridge, "time", return_value=stamp):
                        return worker.poll({"account": A, "watch": [{"id": ONE, "token": 1, "scope": scope,
                            "not_before": NOW - 1, "verified_at": verified_at, "not_after": stamp + 30, **grant}]})["rooms"][0]["ready"]

                worker = start()
                self.assertTrue(poll(worker, NOW, "r1", initial, NOW))
                append(11, NOW + 1)
                self.assertTrue(poll(worker, NOW + 2, "r1", initial, NOW))
                append(12, NOW + reverified - 1)
                worker = start() if continuous else worker
                self.assertTrue(poll(worker, NOW + reverified, revision, renewed, NOW + reverified))
                append(13, NOW + reverified + 1)
                self.assertTrue(poll(worker, NOW + reverified + 2, revision, renewed, NOW + reverified))
                expected = {"11", "12", "13"} if continuous else {"11", "13"}
                self.assertEqual({row["source_message_id"] for row in worker.outbox.snapshot(A)["messages"]}, expected)

    def test_future_wechat_timestamp_defers_its_cursor_until_collection_time_catches_up(self):
        target = SimpleNamespace(account=SimpleNamespace(wxid=A), pid=7, process_created=10)
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: (target,)), ErrorCode=object())
        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")

        records = {ONE: [], TWO: []}

        def message(seq, created):
            return {"sort_seq": seq, "shard": "messages.db", "local_id": seq, "source_message_id": str(seq),
                    "create_time": created, "sender_username": B, "type": "文本", "content": "总数"}

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = OUTBOX.RobotOutbox(root / "outbox.sqlite3")
            request = {"account": A, "watch": [
                {"id": room, "token": i, "scope": "r1", "not_before": NOW - 1,
                 "verified_at": NOW, "not_after": NOW + 30} for i, room in enumerate((ONE, TWO))]}

            def start():
                source = bridge.Source(root, store)
                source.catalog = {A: ({ONE: "合成群甲", TWO: "合成群乙"}, (7, 10))}
                source.readers = {A: SimpleNamespace(latest_message_sequence=lambda room: 0,
                    get_new_messages=lambda room, since_seq, **kwargs:
                    [row for row in records[room] if row["sort_seq"] > since_seq])}
                return source

            def poll(worker, clock):
                with patch.object(bridge, "time", return_value=clock):
                    self.assertTrue(all(room["ready"] for room in worker.poll(request)["rooms"]))

            source = start()
            poll(source, NOW)
            records[ONE].extend((message(11, NOW), message(12, NOW + 10), message(13, NOW + 3)))
            records[TWO].append(message(21, NOW))
            poll(source, NOW + 3)
            self.assertCountEqual([row["source_message_id"] for row in store.snapshot(A)["messages"]], ["11", "21"])
            restarted = start()
            poll(restarted, NOW + 9)
            self.assertEqual(len(store.snapshot(A)["messages"]), 2)
            poll(restarted, NOW + 10)
            poll(restarted, NOW + 11)
            rows = store.snapshot(A)["messages"]
            self.assertCountEqual([row["source_message_id"] for row in rows], ["11", "12", "13", "21"])
            self.assertTrue(all(row["message_time"] <= row["collected_at"] for row in rows))

    def test_failed_shard_preserves_its_group_cursor_and_other_groups_continue(self):
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: (
            SimpleNamespace(account=SimpleNamespace(wxid=A), pid=7, process_created=10),)), ErrorCode=object())

        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                      "wechatauto.db": SimpleNamespace(WeChatDB=MessageAdapter, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")

        for blocked_table in ("Msg", "Name2Id"):
            with self.subTest(blocked_table=blocked_table), TemporaryDirectory() as tmp, ExitStack() as cleanup:
                root = Path(tmp)
                shards = []
                for number in range(3):
                    db = cleanup.enter_context(closing(sqlite3.connect(root / f"fixture-{number}.db")))
                    db.row_factory = sqlite3.Row
                    db.executescript(MESSAGE_SCHEMA)
                    shards.append(db)

                store = OUTBOX.RobotOutbox(root / "outbox.sqlite3")
                adapter = bridge.ProvisionedReader({ONE: shards[:2], TWO: shards[2:]})

                def start():
                    worker = bridge.Source(root, store)
                    worker.catalog = {A: ({ONE: "合成群甲", TWO: "合成群乙"}, (7, 10))}
                    worker.readers = {A: adapter}
                    return worker

                def poll(worker):
                    with patch.object(bridge, "time", return_value=NOW):
                        reply = worker.poll({"account": A, "watch": [
                            {"id": room, "token": i, "scope": "r1", "not_before": NOW - 1,
                             "verified_at": NOW, "not_after": NOW + 30} for i, room in enumerate((ONE, TWO))]})
                    return {room["id"]: room["ready"] for room in reply["rooms"]}

                original = start()
                self.assertEqual(poll(original), {ONE: True, TWO: True})
                for db, seq in zip(shards, (11, 12, 13)):
                    db.execute("INSERT INTO Msg VALUES(1,1,1,?,'合成文本',NULL,NULL,NULL,?,?)", (NOW, seq, seq))
                shards[0].set_authorizer(lambda op, table, *args:
                    sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_READ and table == blocked_table else sqlite3.SQLITE_OK)
                self.assertEqual(poll(original), {ONE: False, TWO: True})
                self.assertEqual({row["source_message_id"] for row in store.snapshot(A)["messages"]}, {"13"})
                shards[0].set_authorizer(None)
                restarted = start()
                self.assertEqual(poll(restarted), {ONE: True, TWO: True})
                self.assertEqual(poll(restarted), {ONE: True, TWO: True})
                rows = store.snapshot(A)["messages"]
                self.assertCountEqual([(row["group_id"], row["source_message_id"]) for row in rows],
                                      [(ONE, "11"), (ONE, "12"), (TWO, "13")])

    def test_source_pages_across_equal_sort_sequences_and_resumes_inside_the_sequence(self):
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: (
            SimpleNamespace(account=SimpleNamespace(wxid=A), pid=7, process_created=10),)), ErrorCode=object())
        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")

        def message(seq, shard, local_id, identifier):
            return {"sort_seq": seq, "shard": shard, "local_id": local_id, "source_message_id": str(identifier),
                    "create_time": NOW, "sender_username": B, "type": "文本", "content": "同样的正文"}

        records = [message(10, "message_0.db", 0, 1)]

        def read_page(room, since_seq, limit, *, after=None, window=None):
            rows = sorted(records, key=lambda row: (row["sort_seq"], row["shard"], row["local_id"]))
            return [row for row in rows if row["sort_seq"] > since_seq or (
                row["sort_seq"] == since_seq and after is not None and
                (row["shard"], row["local_id"]) > after)][:limit]

        with TemporaryDirectory() as temp, patch.object(bridge, "time", return_value=NOW):
            def start():
                worker = bridge.Source(Path(temp), OUTBOX.RobotOutbox(Path(temp) / "pages.sqlite3"))
                worker.catalog = {A: ({ONE: "合成群"}, (7, 10))}
                worker.readers = {A: SimpleNamespace(latest_message_sequence=lambda room: records[-1]["sort_seq"],
                                                     get_new_messages=read_page)}
                return worker

            request = {"account": A, "watch": [{"id": ONE, "token": 1, "scope": "r1", "not_before": NOW - 1,
                                               "verified_at": NOW, "not_after": NOW + 30}]}
            before_restart = start()
            self.assertTrue(before_restart.poll(request)["rooms"][0]["ready"])
            records.extend(message(11, f"message_{shard}.db", number, 1000 + 110 * shard + number)
                           for shard in (1, 0) for number in range(1, 111))
            records.append(message(12, "message_0.db", 111, 1221))
            self.assertTrue(before_restart.poll(request)["rooms"][0]["ready"])
            self.assertEqual(before_restart.outbox.snapshot(A)["pending"], 200)

            restarted = start()
            self.assertTrue(restarted.poll(request)["rooms"][0]["ready"])
            self.assertTrue(restarted.poll(request)["rooms"][0]["ready"])
            self.assertEqual(restarted.outbox.snapshot(A)["pending"], 221)
            with restarted.outbox.connect() as db:
                identities = {row["identity"] for row in db.execute("SELECT identity FROM messages")}
            self.assertEqual(identities, {str(identifier) for identifier in range(1001, 1222)})

    def test_restarted_source_skips_messages_in_an_unconfirmed_authorization_gap(self):
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: (
            SimpleNamespace(account=SimpleNamespace(wxid=A), pid=7, process_created=10),)), ErrorCode=object())
        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")

        with TemporaryDirectory() as temp:
            path = Path(temp) / "queue.sqlite3"
            records = [{"sort_seq": 10}]

            def message(seq, stamp):
                return {"sort_seq": seq, "shard": "message_0.db", "local_id": seq,
                        "source_message_id": str(seq), "create_time": stamp,
                        "sender_username": B, "type": "文本", "content": f"消息 {seq}"}

            def start():
                store = OUTBOX.RobotOutbox(path)
                worker = bridge.Source(Path(temp), store)
                worker.catalog = {A: ({ONE: "合成群"}, (7, 10))}
                worker.readers = {A: SimpleNamespace(latest_message_sequence=lambda room: records[-1]["sort_seq"],
                    get_new_messages=lambda room, since_seq, limit, *, after=None, window=None:
                    [r for r in records if r["sort_seq"] > since_seq][:limit])}
                return worker, store

            def poll(worker, stamp, verified, expiry):
                with patch.object(bridge, "time", return_value=stamp):
                    return worker.poll({"account": A, "watch": [{"id": ONE, "token": 1, "scope": "same-revision",
                        "not_before": NOW - 1, "verified_at": verified, "not_after": expiry}]})["rooms"][0]["ready"]

            original, store = start()
            self.assertTrue(poll(original, NOW, NOW, NOW + 10))
            records.append(message(11, NOW + 3))
            self.assertTrue(poll(original, NOW + 4, NOW, NOW + 10))
            self.assertEqual(store.snapshot(A)["pending"], 1)
            records.append(message(12, NOW + 15))

            restarted, persisted = start()
            self.assertTrue(poll(restarted, NOW + 21, NOW + 20, NOW + 50))
            self.assertEqual(persisted.snapshot(A)["pending"], 1)
            records.append(message(13, NOW + 22))
            self.assertTrue(poll(restarted, NOW + 23, NOW + 20, NOW + 50))
            self.assertEqual({row["source_message_id"] for row in persisted.snapshot(A)["messages"]}, {"11", "13"})

            resumed, _ = start()
            records.append(message(14, NOW + 50))
            self.assertTrue(poll(resumed, NOW + 51, NOW + 49, NOW + 70))
            self.assertEqual({row["source_message_id"] for row in persisted.snapshot(A)["messages"]}, {"11", "13", "14"})

    def test_continuous_grant_renewals_keep_cursor_while_wechat_is_unavailable(self):
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: (
            SimpleNamespace(account=SimpleNamespace(wxid=A), pid=7, process_created=10),)), ErrorCode=object())
        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                     "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")

        cases = (("continuous", "r2", "epoch-1", True, True),
                 ("late renewal", "r1", "epoch-1", False, False),
                 ("new epoch", "r2", "epoch-2", True, False),
                 ("same revision", "r1", "", True, True))
        for name, revision, epoch, renew_early, continuous in cases:
            with self.subTest(name=name), TemporaryDirectory() as temp:
                path = Path(temp) / "queue.sqlite3"
                epoch_before = "" if name == "same revision" else "epoch-1"
                records, available = [{"sort_seq": 10}], True

                def add_message(identifier, stamp):
                    records.append({"sort_seq": identifier, "shard": "fixture.db", "local_id": identifier,
                                    "source_message_id": str(identifier), "create_time": stamp,
                                    "sender_username": B, "type": "文本", "content": "合成消息"})

                def read_messages(room, since_seq, **_):
                    if not available:
                        raise RuntimeError("测试读取暂不可用")
                    return [row for row in records if row["sort_seq"] > since_seq]

                def start():
                    worker = bridge.Source(path.parent, OUTBOX.RobotOutbox(path, require_server_grant=True))
                    worker.catalog = {A: ({ONE: "合成群"}, (7, 10))}
                    worker.readers = {A: SimpleNamespace(latest_message_sequence=lambda room: records[-1]["sort_seq"],
                                                         get_new_messages=read_messages)}
                    return worker

                def renew(worker, stamp, expires, current_revision, current_epoch):
                    with patch.object(OUTBOX, "time", return_value=stamp):
                        worker.outbox.record_authorization(A, {"lease_expires_at": expires, "groups": [
                            {"group_id": ONE, "revision": current_revision, "monitoring_epoch": current_epoch,
                             "enabled": True, "revoked": False, "begins_at": NOW - 1, "expires_at": NOW + 100}
                        ]})

                def poll(worker, stamp, verified, expires, current_revision, current_epoch):
                    watch = {"id": ONE, "scope": current_revision, "token": 1, "not_before": NOW - 1,
                             "not_after": expires, "verified_at": verified}
                    if current_epoch:
                        watch["monitoring_epoch"] = current_epoch
                    with patch.object(bridge, "time", return_value=stamp), patch.object(OUTBOX, "time", return_value=stamp):
                        return worker.poll({"account": A, "watch": [watch]})["rooms"][0]["ready"]

                worker = start()
                renew(worker, NOW, NOW + 10, "r1", epoch_before)
                self.assertTrue(poll(worker, NOW, NOW, NOW + 10, "r1", epoch_before))
                add_message(11, NOW + 1)
                self.assertTrue(poll(worker, NOW + 2, NOW, NOW + 10, "r1", epoch_before))
                if renew_early:
                    renew(worker, NOW + 6, NOW + 16, revision, epoch)
                    if name == "same revision":
                        self.assertTrue(poll(worker, NOW + 7, NOW, NOW + 10, "r1", epoch_before))
                available = False
                if continuous:
                    self.assertFalse(poll(worker, NOW + 8, NOW + 6, NOW + 16, revision, epoch))
                    # A queued request can reach the worker after its own lease expires.
                    self.assertFalse(poll(worker, NOW + 11, NOW, NOW + 10, "r1", epoch_before))
                add_message(12, NOW + 11)
                renew(worker, NOW + 13, NOW + 23, revision, epoch)
                available = True
                worker = start()
                self.assertTrue(poll(worker, NOW + 14, NOW + 13, NOW + 23, revision, epoch))
                add_message(13, NOW + 15)
                self.assertTrue(poll(worker, NOW + 16, NOW + 13, NOW + 23, revision, epoch))
                expected = {"11", "12", "13"} if continuous else {"11", "13"}
                self.assertEqual({row["source_message_id"] for row in worker.outbox.snapshot(A)["messages"]}, expected)

    def test_existing_queue_migrates_without_losing_pending_messages(self):
        with TemporaryDirectory() as temp:
            for has_lease in (False, True):
                with self.subTest(has_lease=has_lease):
                    path = Path(temp) / f"old-queue-{has_lease}.sqlite3"
                    with closing(sqlite3.connect(path)) as db, db:
                        schema = OUTBOX.SCHEMA.replace("    shard TEXT, local_id INTEGER,\n", "")
                        schema = schema.replace("    monitoring_epoch TEXT NOT NULL DEFAULT '', PRIMARY KEY(account,room)",
                                                "    PRIMARY KEY(account,room)")
                        if not has_lease:
                            schema = schema.replace(", lease_until INTEGER NOT NULL DEFAULT 0", "")
                        db.executescript(schema)
                        db.execute("INSERT INTO capture_grants VALUES(?,?,?,?,?)", (A, ONE, "r1", NOW - 1, NOW + 20))
                        db.execute("INSERT INTO cursors(account,room,scope,seq,started_at) VALUES(?,?,?,?,?)",
                                   (A, ONE, "r1", 90, NOW))
                        if has_lease:
                            db.execute("UPDATE cursors SET lease_until=?", (NOW + 20,))
                        db.execute("INSERT INTO messages(account,room,identity,packet,state) VALUES(?,?,?,?,?)",
                                   (A, ONE, "90", json.dumps(packet(A, ONE, "90")), "pending"))
                    upgraded = OUTBOX.RobotOutbox(path)
                    self.assertEqual(upgraded.cursor(A, ONE, "r1"), (90, NOW, NOW + 20 if has_lease else 0, None, None))
                    self.assertEqual(upgraded.snapshot(A)["pending"], 1)
                    with upgraded.connect() as db:
                        self.assertEqual(tuple(db.execute(
                            "SELECT room,revision,monitoring_epoch FROM capture_grants WHERE account=?", (A,)
                        ).fetchone()), (ONE, "r1", ""))

    def test_waiting_for_retry_does_not_report_connection_recovered(self):
        with TemporaryDirectory() as temp:
            store = OUTBOX.RobotOutbox(Path(temp) / "queue.sqlite3")
            store.save_poll(A, ONE, "r1", (101, NOW), [(packet(A, ONE, "101"), [])])
            server = SERVER.RobotServer("https://example.invalid", "synthetic-token")
            with patch.object(server, "submit", return_value={"status": "offline"}) as submit, \
                    patch.object(SERVER, "time", return_value=NOW):
                self.assertEqual(server.drain(store, A)["status"], "offline")
                self.assertEqual(server.drain(store, A)["status"], "offline")
                self.assertEqual(submit.call_count, 1)

    def test_retry_after_survives_restart_and_keeps_other_accounts_uploading(self):
        cases = ((429, "15", 15), (503, formatdate(NOW + 15, usegmt=True), 15),
                 (429, "invalid", 2), (503, formatdate(NOW - 10, usegmt=True), 2))
        for status, header, delay in cases:
            with self.subTest(status=status, header=header), TemporaryDirectory() as temp:
                path = Path(temp) / "queue.sqlite3"
                queue = OUTBOX.RobotOutbox(path)
                original = packet(A, ONE, "101")
                fresh = packet(A, TWO, "101")
                independent = packet(B, ONE, "101")
                queue.save_poll(A, ONE, "r1", (101, NOW), [(original, [])])
                server = SERVER.RobotServer("https://example.invalid", "fixture-token")
                submissions = []

                with patch.object(SERVER.http.client, "HTTPSConnection") as factory:
                    connection = factory.return_value

                    def response():
                        payload = json.loads(connection.request.call_args.args[2])
                        submissions.append(payload["messages"])
                        if len(submissions) == 1:
                            return SimpleNamespace(status=status, getheader=lambda _: header)
                        results = [{"group_id": row["group_id"], "source_message_id": row["source_message_id"],
                                    "status": "duplicate" if row == original else "accepted", "receipt": row["group_id"]}
                                   for row in payload["messages"]]
                        return SimpleNamespace(status=200, read=lambda _: json.dumps({
                            "wechat_account_id": payload["wechat_account_id"], "results": results,
                        }).encode())

                    connection.getresponse.side_effect = response
                    with patch.object(SERVER, "time", return_value=NOW):
                        self.assertEqual(server.drain(queue, A)["queue"]["pending"], 1)
                    queue = OUTBOX.RobotOutbox(path)
                    server = SERVER.RobotServer("https://example.invalid", "fixture-token")
                    if delay > 2:
                        queue.save_poll(A, TWO, "r1", (102, NOW), [(fresh, [])])
                    queue.save_poll(B, ONE, "r1", (103, NOW), [(independent, [])])
                    with patch.object(SERVER, "time", return_value=NOW + delay - 1):
                        self.assertEqual(server.drain(queue, B)["queue"]["pending"], 0)
                        self.assertGreater(server.drain(queue, A)["queue"]["pending"], 0)
                    self.assertEqual(submissions, [[original], [independent]])
                    with patch.object(SERVER, "time", return_value=NOW + delay):
                        final = server.drain(queue, A)["queue"]
                    expected = [fresh, original] if delay > 2 else [original]
                    self.assertEqual(submissions[-1], expected)
                    self.assertEqual(final["pending"], 0)
                    self.assertEqual({row["receipt"] for row in final["messages"]},
                                     {row["group_id"] for row in expected})

    def test_background_drain_reports_only_the_selected_accounts_status(self):
        with TemporaryDirectory() as temp:
            store = OUTBOX.RobotOutbox(Path(temp) / "queue.sqlite3")
            store.save_poll(A, ONE, "r1", (101, NOW), [(packet(A, ONE, "101"), [])])
            store.save_poll(B, ONE, "r1", (101, NOW), [(packet(B, ONE, "101"), [])])
            server = SERVER.RobotServer("https://example.invalid", "synthetic-token")
            denied = {"status": "denied"}
            accepted = {"status": "ok", "outcomes": {(ONE, "101"): ("accepted", "receipt-b", "")}}
            with patch.object(server, "submit", side_effect=[denied, accepted]) as submit, \
                    patch.object(SERVER, "time", return_value=NOW):
                first_view_of_b = server.drain(store, B)
                self.assertEqual(submit.call_args.args[0][0]["wechat_account_id"], A)
                self.assertEqual((first_view_of_b["status"], first_view_of_b["queue"]["rejected"]), ("idle", 0))

                view_of_a = server.drain(store, A)
                self.assertEqual(submit.call_args.args[0][0]["wechat_account_id"], B)
                self.assertEqual((view_of_a["status"], view_of_a["queue"]["pending"]), ("denied", 1))

                second_view_of_b = server.drain(store, B)
                self.assertEqual((second_view_of_b["status"], second_view_of_b["queue"]["pending"]), ("ok", 0))
                self.assertEqual(second_view_of_b["queue"]["messages"][0]["receipt"], "receipt-b")
                self.assertEqual(submit.call_count, 2)

    def test_request_level_permission_failure_preserves_pending_records_across_restart(self):
        for http_status, expected_status in ((401, "auth_required"), (403, "denied")):
            with self.subTest(http_status=http_status), TemporaryDirectory() as temp:
                path = Path(temp) / "queue.sqlite3"
                first = OUTBOX.RobotOutbox(path)
                first.save_poll(A, ONE, "r1", (101, NOW), [(packet(A, ONE, "9007199254740993"), [])])
                first.save_poll(A, TWO, "r1", (101, NOW), [(packet(A, TWO, "9007199254740993"), [])])
                server = SERVER.RobotServer("https://example.invalid", "synthetic-token")
                with patch.object(SERVER.http.client, "HTTPSConnection") as factory:
                    connection = factory.return_value
                    reply = connection.getresponse.return_value
                    reply.status = http_status
                    with patch.object(SERVER, "time", return_value=NOW):
                        initial = server.drain(first, A)
                    self.assertEqual((initial["queue"]["pending"], initial["queue"]["rejected"]), (2, 0))
                    self.assertEqual(initial["status"], expected_status)

                    restarted = OUTBOX.RobotOutbox(path)
                    server = SERVER.RobotServer("https://example.invalid", "synthetic-token")
                    reply.status = 200
                    reply.read.return_value = json.dumps({"wechat_account_id": A, "results": [
                        {"group_id": ONE, "source_message_id": "9007199254740993", "status": "accepted", "receipt": "receipt-1"},
                        {"group_id": TWO, "source_message_id": "9007199254740993", "status": "rejected", "reason": "permission"},
                    ]}).encode()
                    with patch.object(SERVER, "time", return_value=NOW + 2):
                        retried = server.drain(restarted, A)
                        server.drain(restarted, A)
                    self.assertEqual(retried["status"], "ok")
                    self.assertEqual((retried["queue"]["pending"], retried["queue"]["rejected"]), (0, 1))
                    self.assertEqual({row["group_id"]: (row["state"], row["receipt"], row["reason"])
                                      for row in retried["queue"]["messages"]},
                                     {ONE: ("accepted", "receipt-1", ""), TWO: ("rejected", "", "permission")})
                    self.assertEqual(connection.request.call_count, 2)
                    self.assertEqual(connection.request.call_args_list[0], connection.request.call_args_list[1])

    def test_source_keeps_old_cursor_on_write_failure_then_reopens_and_disables_history_on_new_watch(self):
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: (
            SimpleNamespace(account=SimpleNamespace(wxid=A), pid=7, process_created=10),)), ErrorCode=object())
        with patch.dict(sys.modules, {"wechatbot_api": sdk,
                                      "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            bridge = load("local_wechat")

        with TemporaryDirectory() as temp, patch.object(bridge, "time", return_value=NOW):
            path = Path(temp) / "queue.sqlite3"
            records = [{"sort_seq": 10}]
            db = SimpleNamespace(latest_message_sequence=lambda room: records[-1]["sort_seq"],
                                 get_new_messages=lambda room, since_seq, limit, *, after=None, window=None:
                                 [r for r in records if r["sort_seq"] > since_seq][:limit])

            def source():
                worker = bridge.Source(Path(temp), OUTBOX.RobotOutbox(path))
                worker.catalog = {A: ({ONE: "同名群", TWO: "同名群"}, (7, 10))}
                worker.readers = {A: db}
                return worker

            def poll(worker, token, expires=NOW + 20):
                return worker.poll({"account": A, "watch": [{"id": ONE, "token": token, "scope": "r1",
                                      "not_before": NOW - 1, "verified_at": NOW, "not_after": expires}]})["rooms"][0]["ready"]

            worker = source()
            self.assertTrue(poll(worker, 1))
            records.extend([{"sort_seq": 11, "shard": "message_0.db", "local_id": 11,
                             "source_message_id": "9223372036854775750", "create_time": NOW,
                             "sender_username": B, "type": "文本", "content": "保留原文  "}])
            with patch.object(worker.outbox, "save_poll", side_effect=sqlite3.OperationalError("synthetic disk failure")):
                self.assertFalse(poll(worker, 1))
            self.assertEqual(worker.outbox.snapshot(A)["pending"], 0)
            restarted = source()
            self.assertTrue(poll(restarted, 1))
            snapshot = restarted.outbox.snapshot(A)
            self.assertEqual(snapshot["pending"], 1)
            self.assertEqual(snapshot["messages"][0]["text"], "保留原文  ")
            self.assertEqual(snapshot["messages"][0]["source_message_id"], "9223372036854775750")
            self.assertEqual(snapshot["messages"][0]["sender_wechat_id"], B)
            self.assertTrue(poll(restarted, 1))
            self.assertEqual(restarted.outbox.snapshot(A), snapshot)
            records.append(records[-1] | {"sort_seq": 12, "source_message_id": "115"})
            self.assertTrue(poll(restarted, 2))
            self.assertEqual(restarted.outbox.snapshot(A), snapshot)
            self.assertFalse(poll(restarted, 2, NOW))

    def test_partial_ack_survives_restart_and_keeps_scope(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "queue.sqlite3"
            store = OUTBOX.RobotOutbox(path)
            store.save_poll(A, ONE, "r1", (10, NOW), [(packet(A, ONE, "123"), [])])
            store.save_poll(A, TWO, "r1", (12, NOW), [(packet(A, TWO, "123"), []), (packet(A, TWO, "124"), []),
                                                        (packet(A, TWO, ""), ["shard", 3, 12])])
            store.save_poll(B, ONE, "r1", (13, NOW), [(packet(B, ONE, "123"), [])])
            server = SERVER.RobotServer("https://example.invalid", "synthetic-token")
            first = {"status": "ok", "outcomes": {(ONE, "123"): ("accepted", "receipt-1", ""),
                                                   (TWO, "123"): ("rejected", "", "permission")}}
            with patch.object(server, "submit", return_value=first) as submit, patch.object(SERVER, "time", return_value=NOW):
                result = server.drain(store, A)
                self.assertEqual({event["wechat_account_id"] for event in submit.call_args.args[0]}, {A})
            self.assertEqual((result["queue"]["pending"], result["queue"]["rejected"]), (1, 2))
            self.assertEqual(store.snapshot(B)["pending"], 1)
            restarted = OUTBOX.RobotOutbox(path)
            with patch.object(server, "submit", return_value={"status": "offline"}), patch.object(SERVER, "time", return_value=NOW):
                server.drain(restarted, A)
            self.assertEqual(restarted.snapshot(B)["pending"], 1)
            with patch.object(server, "submit", return_value={"status": "ok", "outcomes": {(TWO, "124"): ("accepted", "r2", "")}}), \
                    patch.object(SERVER, "time", return_value=NOW + 3):
                self.assertEqual(server.drain(restarted, A)["queue"]["pending"], 0)
            restarted.save_poll(A, ONE, "r1", (11, NOW), [(packet(A, ONE, "123"), [])])
            self.assertEqual(restarted.snapshot(A)["pending"], 0)

    def test_unconfirmed_claim_waits_then_reuses_identity_and_ignores_stale_result(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "queue.sqlite3"
            first = OUTBOX.RobotOutbox(path)
            first.save_poll(A, ONE, "r1", (101, NOW), [(packet(A, ONE, "101"), [])])
            lease, rows = first.claim(NOW)
            restarted = OUTBOX.RobotOutbox(path)
            self.assertEqual(restarted.claim(NOW + 10), (None, []))
            retry, sent = restarted.claim(NOW + 26)
            self.assertNotEqual(lease, retry)
            self.assertEqual(rows[0][1], sent[0][1])
            first.finish(lease, rows, {(ONE, "101"): ("rejected", "", "permission")}, NOW + 26)
            self.assertEqual(restarted.snapshot(A)["pending"], 1)
            restarted.finish(retry, sent, {(ONE, "101"): ("accepted", "unique-receipt", "")}, NOW + 27)
            self.assertEqual(restarted.snapshot(A)["messages"][0]["receipt"], "unique-receipt")

    def test_malformed_receipts_keep_good_acknowledgements_and_scope_on_retry(self):
        def acknowledgement(room, identifier, status="accepted", receipt="receipt"):
            return {"group_id": room, "source_message_id": identifier, "status": status, "receipt": receipt}

        def response(account, results):
            return SimpleNamespace(status=200, read=lambda _: json.dumps({
                "wechat_account_id": account, "results": results,
            }).encode())

        keep = acknowledgement(ONE, "101", "duplicate", "receipt-a")
        denied = acknowledgement(ONE, "104", "rejected") | {"reason": "permission"}
        malformed = [
            keep, acknowledgement(TWO, "101"), acknowledgement(TWO, "101", "rejected"),
            acknowledgement(TWO, "102", receipt=""), denied,
            acknowledgement("foreign@chatroom", "101"), acknowledgement(TWO, ["102"]), None,
        ]
        entered, release = Event(), Event()
        payloads = []
        retry = [acknowledgement(TWO, item, "duplicate", f"receipt-{item}") for item in ("101", "102", "103")]

        class Connection:
            def request(self, method, path, body, headers):
                self.payload = json.loads(body)
                payloads.append(self.payload)

            def getresponse(self):
                account = self.payload["wechat_account_id"]
                if account == B:
                    return response(B, [acknowledgement(ONE, "101", "duplicate", "receipt-b")])
                if SERVER.time() == NOW:
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("未放行账号 A 的回执")
                    return response(A, malformed)
                return response(A, retry)

            def close(self):
                pass

        with TemporaryDirectory() as temp, ThreadPoolExecutor(max_workers=1) as executor, \
                patch.object(SERVER.http.client, "HTTPSConnection", side_effect=lambda *args, **kwargs: Connection()):
            path = Path(temp) / "queue.sqlite3"
            queue, second_queue = OUTBOX.RobotOutbox(path), OUTBOX.RobotOutbox(path)
            for room, identifiers in ((ONE, ("101", "104")), (TWO, ("101", "102", "103"))):
                queue.save_poll(A, room, "r1", (1, NOW), [(packet(A, room, item), []) for item in identifiers])
            queue.save_poll(B, ONE, "r1", (1, NOW), [(packet(B, ONE, "101"), [])])
            first = SERVER.RobotServer("https://example.invalid", "fixture-token")
            second = SERVER.RobotServer("https://example.invalid", "fixture-token")
            with patch.object(SERVER, "time", return_value=NOW):
                pending = executor.submit(first.drain, queue, B)
                try:
                    self.assertTrue(entered.wait(3))
                    result_b = second.drain(second_queue, B)
                    self.assertEqual(payloads[1]["messages"], [packet(B, ONE, "101")])
                    self.assertEqual(result_b["queue"]["messages"][0]["receipt"], "receipt-b")
                finally:
                    release.set()
                pending.result(5)

            saved = queue.snapshot(A)
            self.assertEqual((saved["pending"], saved["rejected"]), (3, 1))
            rows = {(row["group_id"], row["source_message_id"]): row for row in saved["messages"]}
            self.assertEqual(rows[(ONE, "101")]["receipt"], "receipt-a")
            self.assertEqual(rows[(ONE, "104")]["reason"], "permission")
            self.assertEqual(first.upload_statuses[A], "partial_ack")

            restarted = OUTBOX.RobotOutbox(path)
            first = SERVER.RobotServer("https://example.invalid", "fixture-token")
            with patch.object(SERVER, "time", return_value=NOW + 2):
                self.assertEqual(first.drain(restarted, A)["queue"]["pending"], 0)
            self.assertEqual(len(payloads), 3)
            self.assertEqual(payloads[2]["messages"], [packet(A, TWO, item) for item in ("101", "102", "103")])
            self.assertEqual(restarted.snapshot(B)["messages"][0]["receipt"], "receipt-b")

    def test_server_checks_each_receipt_and_rejects_wrong_scope(self):
        server = SERVER.RobotServer("https://example.invalid", "synthetic-token")
        self.assertNotEqual(server.scope_key, SERVER.RobotServer("https://example.invalid", "other-token").scope_key)
        self.assertNotEqual(server.scope_key, SERVER.RobotServer("https://other.invalid", "synthetic-token").scope_key)
        response = {"wechat_account_id": A, "results": [{"group_id": ONE, "source_message_id": "101",
                                                        "status": "duplicate", "receipt": "stable-receipt"}]}
        with patch.object(SERVER.http.client, "HTTPSConnection") as connection:
            reply = connection.return_value.getresponse.return_value
            reply.status = 200
            reply.read.return_value = json.dumps(response).encode()
            result = server.submit([packet(A, ONE, "101"), packet(A, TWO, "101")])
            self.assertEqual(result["outcomes"], {(ONE, "101"): ("accepted", "stable-receipt", "")})
            reply.read.return_value = json.dumps(response | {"wechat_account_id": B}).encode()
            self.assertEqual(server.submit([packet(A, ONE, "101")]), {"status": "invalid"})
            response["results"][0]["group_id"] = "outside@chatroom"
            reply.read.return_value = json.dumps(response).encode()
            self.assertEqual(server.submit([packet(A, ONE, "101")]), {"status": "invalid"})

    def test_shared_server_credentials_keep_their_pending_messages_separate(self):
        address = "https://shared-backend.invalid"
        original = packet(A, ONE, "9007199254740993")
        grant = {"group_id": ONE, "revision": "r1", "enabled": True, "revoked": False,
                 "begins_at": NOW - 5, "expires_at": NOW + 60}
        watch = {"scope": "r1", "verified_at": NOW, "not_before": NOW - 5, "not_after": NOW + 20}
        with TemporaryDirectory() as temp, patch.dict(SERVER.os.environ, {"LOCALAPPDATA": temp}), \
                patch.object(OUTBOX, "time", return_value=NOW), patch.object(SERVER, "time", return_value=NOW):
            robot = SERVER.RobotServer(address, "synthetic-robot-product")
            queue = OUTBOX.RobotOutbox.for_server(robot)
            queue.record_authorization(A, {"wechat_account_id": A, "lease_expires_at": NOW + 20, "groups": [grant]})
            self.assertTrue(queue.save_poll(A, ONE, "r1", (1, NOW), [(original, [])], watch=watch))

            other = SERVER.RobotServer(address, "synthetic-other-product")
            other_queue = OUTBOX.RobotOutbox.for_server(other)
            with patch.object(other, "submit", return_value={"status": "denied"}) as submit:
                foreign_result = other.drain(other_queue, A)
                submit.assert_not_called()
            self.assertEqual(foreign_result["queue"]["messages"], [])
            self.assertEqual(queue.snapshot(A)["pending"], 1)

            restarted = SERVER.RobotServer(address, "synthetic-robot-product")
            reopened = OUTBOX.RobotOutbox.for_server(restarted)
            receipt = {"status": "ok", "outcomes": {(ONE, original["source_message_id"]): ("accepted", "robot-receipt", "")}}
            with patch.object(restarted, "submit", return_value=receipt) as submit:
                result = restarted.drain(reopened, A)
                submit.assert_called_once_with([original])
            self.assertEqual(result["queue"]["pending"], 0)
            self.assertEqual(result["queue"]["messages"][0]["receipt"], "robot-receipt")
            self.assertEqual(other_queue.snapshot(A)["messages"], [])

    def test_queue_audit_prioritizes_all_unfinished_records_and_scopes_them_by_credential(self):
        address = "https://shared-backend.invalid"
        with TemporaryDirectory() as temp, patch.dict(SERVER.os.environ, {"LOCALAPPDATA": temp}):
            old = SERVER.RobotServer(address, "synthetic-before-rotation")
            store = OUTBOX.RobotOutbox(OUTBOX.RobotOutbox.for_server(old).path)
            history = [packet(A, ONE, str(i)) for i in range(1, 31)]
            self.assertTrue(store.save_poll(A, ONE, "r1", (30, NOW), [(item, []) for item in history]))
            claim, batch = store.claim(NOW, limit=30)
            store.finish(claim, batch, {(ONE, item["source_message_id"]): ("accepted", "stable-receipt", "")
                                         for item in history}, NOW)
            pending = packet(B, TWO, "9007199254740993")
            waiting = packet(A, ONE, "32") | {"text": "", "kind": "image"}
            rejected = packet(A, ONE, "")
            store.save_poll(B, TWO, "r1", (31, NOW), [(pending, [])])
            store.save_poll(A, ONE, "r1", (33, NOW), [(rejected, ["s", 33, 33])], images=[(waiting, 32, "s")])

            first, _ = store.audit(0)
            self.assertEqual(first["counts"], {"accepted": 30, "pending": 1, "rejected": 1, "waiting_image": 1})
            self.assertEqual([row["state"] for row in first["entries"][:3]], ["waiting_image", "pending", "rejected"])
            self.assertEqual(first["entries"][1]["identity"], pending["source_message_id"])
            self.assertEqual(first["entries"][2]["reason"], "missing_id")
            self.assertNotIn("text", first["entries"][1])
            self.assertNotIn("account", first["entries"][1])
            last, _ = store.audit(2)
            self.assertEqual((last["page"], last["pages"]), (1, 2))
            self.assertEqual([row["receipt"] for row in last["entries"]], ["stable-receipt"] * 3)

            rotated = SERVER.RobotServer(address, "synthetic-after-rotation")
            new, subject = OUTBOX.RobotOutbox.for_server(rotated).audit(0)
            self.assertEqual((new["entries"], subject), ([], None))
            self.assertEqual(OUTBOX.RobotOutbox.for_server(old).audit(0)[0], first)


if __name__ == "__main__":
    unittest.main()
