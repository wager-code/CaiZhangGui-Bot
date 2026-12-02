import importlib.util
import sqlite3
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


class CppLocalSourceTests(unittest.TestCase):
    def test_discovery_lists_all_group_ids_without_reading_messages_or_members(self):
        source = Path(__file__).resolve().parents[1] / "desktop" / "SixCount.CppPreview" / "local_wechat.py"
        spec = importlib.util.spec_from_file_location("cpp_local_catalog", source)
        module = importlib.util.module_from_spec(spec)
        accounts = {"fixture-a": 612, "fixture-b": 52}
        targets = tuple(SimpleNamespace(account=SimpleNamespace(wxid=account, wechat_name=account),
                                        pid=index, process_created=index, error=None)
                        for index, account in enumerate(accounts, start=1))
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: targets),
                              ErrorCode=SimpleNamespace(ACCESS_DENIED="denied"))

        with TemporaryDirectory() as work:
            root = Path(work)
            for account, count in accounts.items():
                directory = root / account / "db_storage"
                directory.mkdir(parents=True)
                with closing(sqlite3.connect(directory / "catalog.sqlite3")) as db, db:
                    db.executescript("CREATE TABLE chat_room (username TEXT); CREATE TABLE contact (username TEXT, nick_name TEXT);")
                    rooms = [(f"room-{index:03}@chatroom", "同名群" if index < 2 else f"群 {index:03}")
                             for index in range(count)]
                    db.executemany("INSERT INTO chat_room VALUES (?)", [(room,) for room, _ in rooms] + [("not-a-room",)])
                    db.executemany("INSERT INTO contact VALUES (?, ?)", rooms + [("old@chatroom", "旧联系人")])
                    if account == "fixture-a":
                        db.execute("UPDATE contact SET nick_name = '' WHERE username = 'room-611@chatroom'")

            class MetadataReader:
                def __init__(self, *, account, **options):
                    self.account = account

                def get_self_info(self):
                    return {"username": self.account}

                def _contact_conn(self):
                    return sqlite3.connect(root / self.account / "db_storage" / "catalog.sqlite3")

                def latest_message_sequence(self, *args, **kwargs):
                    raise AssertionError("群列表读取了聊天消息")

            adapter = SimpleNamespace(WeChatDB=MetadataReader, auto_detect_db_dir=lambda: str(root))
            with patch.dict(sys.modules, {"wechatbot_api": sdk, "wechatauto.db": adapter}):
                spec.loader.exec_module(module)
            watcher = module.Source(root)
            by_account = {item["id"]: item for item in watcher.discover()["accounts"]}
            for account, count in accounts.items():
                self.assertTrue(by_account[account]["ready"])
                self.assertEqual(len(by_account[account]["groups"]), count)
            first = {group["id"]: group["name"] for group in by_account["fixture-a"]["groups"]}
            self.assertEqual(first["room-000@chatroom"], first["room-001@chatroom"])
            self.assertEqual(first["room-611@chatroom"], "room-611@chatroom")
            second = {group["id"]: group["name"] for group in by_account["fixture-b"]["groups"]}
            self.assertEqual(second["room-000@chatroom"], "同名群")
            self.assertNotIn("room-611@chatroom", second)
            self.assertEqual(watcher.poll({"account": "fixture-a", "watch": []}), {"rooms": []})

    def test_refresh_preserves_the_live_cursor_of_an_unchanged_account_and_group(self):
        source = Path(__file__).resolve().parents[1] / "desktop" / "SixCount.CppPreview" / "local_wechat.py"
        spec = importlib.util.spec_from_file_location("cpp_local_source", source)
        module = importlib.util.module_from_spec(spec)
        account, room = "fixture-account", "fixture-room@chatroom"
        target = SimpleNamespace(account=SimpleNamespace(wxid=account, wechat_name="合成账号"),
                                 pid=10, process_created=21, error=None)
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: (target,)),
                              ErrorCode=SimpleNamespace(ACCESS_DENIED="denied"))

        class MessageAdapter:
            def _msg_row_to_dict(self, row, maps=None):
                return {key: value for key, value in row.items() if key != "server_id"}

        with TemporaryDirectory() as work:
            root = Path(work)
            (root / account / "db_storage").mkdir(parents=True)
            package = SimpleNamespace(WeChatDB=MessageAdapter, auto_detect_db_dir=lambda: str(root))
            with patch.dict(sys.modules, {"wechatbot_api": sdk, "wechatauto.db": package}):
                spec.loader.exec_module(module)

            rows = [{"sort_seq": 1}]
            read_record = module.ProvisionedReader()._msg_row_to_dict
            reader = SimpleNamespace(
                get_self_info=lambda: {"username": account},
                group_catalog=lambda: {room: "测试群"},
                latest_message_sequence=lambda key: rows[-1]["sort_seq"],
                get_new_messages=lambda key, since_seq, limit, *, after=None, window=None:
                [read_record(row) for row in rows if row["sort_seq"] > since_seq][:limit],
            )
            with patch.object(module, "ProvisionedReader", return_value=reader):
                watcher = module.Source(root)
                watcher.discover()
                request = {"account": account, "watch": [{"id": room, "token": 17}]}
                self.assertEqual(watcher.poll(request)["rooms"][0]["messages"], [])
                rows.append({"sort_seq": 2, "shard": "message_0.db", "local_id": 2,
                             "create_time": int(time.time()), "sender_username": "fixture-member",
                             "type": "文本", "content": "刷新期间送达的验收消息", "server_id": 9223372036854775709})
                rows.append(dict(rows[-1], sort_seq=3, server_id=-9223372036854775709))
                rows.append(dict(rows[-1], sort_seq=4, server_id=0))
                refreshed = watcher.discover()["accounts"][0]
                self.assertTrue(refreshed["continuing"])
                received = watcher.poll(request)["rooms"][0]["messages"]
                self.assertEqual([message["body"] for message in received], ["刷新期间送达的验收消息"] * 3)
                self.assertEqual([message.get("source_message_id", "") for message in received],
                                 ["9223372036854775709", "-9223372036854775709", ""])
                self.assertEqual(watcher.poll(request)["rooms"][0]["messages"], [])

    def test_temporary_account_detection_failure_keeps_each_authorized_room_cursor(self):
        source = Path(__file__).resolve().parents[1] / "desktop" / "SixCount.CppPreview" / "local_wechat.py"
        spec = importlib.util.spec_from_file_location("cpp_local_source_recovery", source)
        module = importlib.util.module_from_spec(spec)
        identity = "fixture-account-a"
        other = "fixture-account-b"
        first, second = "fixture-one@chatroom", "fixture-two@chatroom"
        timestamp = 1_900_000_000
        active = [SimpleNamespace(account=SimpleNamespace(wxid=identity), pid=10, process_created=21)]
        sdk = SimpleNamespace(Client=lambda: SimpleNamespace(discover=lambda: tuple(active)), ErrorCode=object())

        def message(seq, body, sender="fixture-member"):
            return {"sort_seq": seq, "shard": "message_0.db", "local_id": seq,
                    "create_time": timestamp, "sender_username": sender,
                    "type": "文本", "content": body}

        rows = {first: [message(10, "甲群旧消息")], second: [message(20, "乙群旧消息")]}
        other_rows = {first: [message(50, "第二账号群旧消息")]}

        def reader(records):
            return SimpleNamespace(latest_message_sequence=lambda room: records[room][-1]["sort_seq"],
                                   get_new_messages=lambda room, since_seq, limit, *, after=None, window=None:
                                   [row for row in records[room] if row["sort_seq"] > since_seq][:limit])

        def check(watcher, account, *rooms):
            reply = watcher.poll({"account": account, "watch": [{"id": room, "token": token} for room, token in rooms]})
            return {room["id"]: (room["ready"], [(item["body"], item["outgoing"]) for item in room["messages"]])
                    for room in reply["rooms"]}

        with TemporaryDirectory() as work, patch.dict(sys.modules, {
                    "wechatbot_api": sdk, "wechatauto.db": SimpleNamespace(WeChatDB=object, auto_detect_db_dir=lambda: None)}):
            spec.loader.exec_module(module)
            watcher = module.Source(Path(work))
            watcher.catalog = {identity: ({first: "测试群", second: "测试群2"}, (10, 21)),
                               other: ({first: "测试群"}, (11, 22))}
            watcher.readers = {identity: reader(rows), other: reader(other_rows)}
            both = ((first, 1), (second, 2))
            with patch.object(module, "time", return_value=timestamp):
                self.assertEqual(check(watcher, identity, *both), {first: (True, []), second: (True, [])})
                saved = active.pop()
                self.assertEqual(check(watcher, identity, *both), {first: (False, []), second: (False, [])})
                with patch.object(watcher.client, "discover", side_effect=OSError("temporary detection failure")):
                    self.assertEqual(check(watcher, identity, *both), {first: (False, []), second: (False, [])})
                rows[first].append(message(11, "甲群中断期间消息"))
                rows[second].append(message(21, "乙群中断期间消息", identity))
                active.append(saved)
                self.assertEqual(check(watcher, identity, *both), {
                    first: (True, [("甲群中断期间消息", False)]), second: (True, [("乙群中断期间消息", True)])})
                self.assertEqual(check(watcher, identity, *both), {first: (True, []), second: (True, [])})

                self.assertEqual(check(watcher, identity, (first, 1)), {first: (True, [])})
                rows[second].append(message(22, "乙群关闭期间消息"))
                rows[first].append(message(12, "甲群继续监听"))
                self.assertEqual(check(watcher, identity, (first, 1), (second, 3)), {
                    first: (True, [("甲群继续监听", False)]), second: (True, [])})

                active[:] = [SimpleNamespace(account=SimpleNamespace(wxid=other), pid=11, process_created=22)]
                self.assertEqual(check(watcher, other, (first, 4)), {first: (True, [])})
                other_rows[first].append(message(51, "新账号范围内的新消息", other))
                self.assertEqual(check(watcher, other, (first, 4)), {first: (True, [("新账号范围内的新消息", True)])})
