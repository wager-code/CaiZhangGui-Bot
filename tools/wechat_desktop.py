"""Send only through the chat that the operator has already opened."""

import time
from pathlib import Path


class ForegroundChat:
    def __init__(self, db, account_id, resolve):
        import psutil
        import win32gui
        import win32process

        from wechatauto.guia import WeChatGUI
        from wechatauto.uia_driver import WeChatUIA

        self.db = db
        self.account_id = account_id
        self.resolve = resolve
        self.process = psutil.Process
        self.process_error = psutil.Error
        self.window = win32gui
        self.window_pid = win32process.GetWindowThreadProcessId
        self.driver = WeChatUIA
        self.copy_image = WeChatGUI.copy_files_to_clipboard
        self.account_path = Path(db.account_dir).resolve()
        self.uia = None

    def _foreground(self):
        hwnd = self.window.GetForegroundWindow()
        if hwnd and self.window.IsWindowVisible(hwnd) and not self.window.IsIconic(hwnd):
            return hwnd
        return None

    def _account_matches(self, hwnd):
        try:
            process = self.process(self.window_pid(hwnd)[1])
            if process.name().lower() != "weixin.exe":
                return False
            accounts = set()
            for item in process.open_files():
                try:
                    parts = Path(item.path).resolve().relative_to(self.account_path.parent).parts
                except ValueError:
                    continue
                if len(parts) >= 3 and parts[1].lower() == "db_storage":
                    accounts.add(parts[0])
            return accounts == {self.account_path.name}
        except (OSError, self.process_error):
            return False

    def current(self):
        hwnd = self._foreground()
        if hwnd is None or not self._account_matches(hwnd):
            return None
        if self.uia is None or self.uia.hwnd != hwnd:
            self.uia = self.driver(hwnd=hwnd, search_timeout=0.25)
        uia = self.uia
        # Read the UIA tree without the library's activation or OCR fallback paths.
        uia._win = uia._find_main()
        if uia._win is None or self._foreground() != hwnd:
            return None
        name = uia.current_chat()
        if not name:
            return None
        edit = uia._chat_input()
        if edit is None or uia._read_edit_value(edit) != "":
            return None
        return hwnd, uia, edit, name, self.resolve(self.db, name)

    def send(self, opened, job, *, text=None, image=None):
        hwnd, uia, edit, name, wechat_id = opened
        if (name, wechat_id) != (job["chat_name"], job["wechat_id"]):
            return None

        def still_open():
            return self._foreground() == hwnd and uia.current_chat() == name

        def rows():
            return self.db.get_messages(wechat_id, limit=12)

        def token(row):
            return row.get("shard"), row.get("sort_seq"), row.get("local_id")

        def draft_matches(expected):
            value = uia._read_edit_value(edit)
            return value is not None and value.replace("\r\n", "\n") == expected

        before = {token(row) for row in rows()}
        if not still_open() or uia._read_edit_value(edit) != "" or not self._account_matches(hwnd):
            return None
        if image is not None:
            if not self.copy_image([str(image)]):
                return False
            draft = "\ufffc"
        else:
            uia._clip_set(text)
            draft = text
        if not still_open() or uia._read_edit_value(edit) != "":
            return None
        edit.SetFocus()
        if not still_open():
            return None
        edit.SendKeys("{Ctrl}v", waitTime=0.05)
        for _ in range(12):
            if not still_open():
                return False
            if draft_matches(draft):
                break
            time.sleep(0.25)
        else:
            return False
        if not self._account_matches(hwnd) or not still_open() or not draft_matches(draft):
            return False

        edit.SendKeys("{Enter}", waitTime=0.05)
        for _ in range(14):
            for row in rows():
                if token(row) in before or row.get("sender_username") != self.account_id:
                    continue
                if image is not None and row.get("type") == "图片":
                    return True
                message = row.get("content")
                if text is not None and isinstance(message, str) and message.replace("\r\n", "\n") == text:
                    return True
            time.sleep(0.5)
        return False
