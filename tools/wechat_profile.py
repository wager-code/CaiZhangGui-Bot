"""Read the local robot identity and exact WeChat conversation bindings."""

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Room:
    chat_id: int
    wechat_id: str
    name: str


def load_config(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("chats"), list):
        raise ValueError("请配置服务器、微信账号和群绑定")
    account, server = data.get("account"), data.get("server")
    if not isinstance(account, str) or not 1 <= len(account.strip()) <= 120 or not isinstance(server, str):
        raise ValueError("微信账号或服务器配置无效")
    rooms = []
    for item in data["chats"]:
        if not isinstance(item, dict):
            raise ValueError("会话绑定格式无效")
        chat_id, wechat_id, name = item.get("chat_id"), item.get("wechat_id"), item.get("name", "")
        if (type(chat_id) is not int or not 1 <= chat_id < 2**63
                or not isinstance(wechat_id, str) or not 1 <= len(wechat_id.strip()) <= 120
                or not isinstance(name, str) or len(name.strip()) > 100):
            raise ValueError("会话绑定字段无效")
        rooms.append(Room(chat_id, wechat_id.strip(), name.strip() or f"会话 #{chat_id}"))
    if (not rooms or len({room.chat_id for room in rooms}) != len(rooms)
            or len({room.wechat_id for room in rooms}) != len(rooms)):
        raise ValueError("请配置互不重复的授权会话")
    return account.strip(), server.strip(), rooms
