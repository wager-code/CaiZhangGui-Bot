"""Show the Windows connector's local receive status in the notification area."""

import logging
import time
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread

POLL_TIMEOUT = 15
COLORS = {"green": "#18bd75", "amber": "#f4b942", "red": "#f05562"}


class ListenerHealth:
    def __init__(self, conversation_ids):
        self._reads = dict.fromkeys(conversation_ids)
        self._polled_at = dict.fromkeys(self._reads)
        self._read_at = dict.fromkeys(self._reads)
        self._messages = dict.fromkeys(self._reads)
        self._errors = set()
        self._last_read = self._last_message = None
        self._started = time.monotonic()
        self._ready = False
        self._connection_error = None
        self._replies = None
        self._outbound = None
        self._lock = Lock()

    def ready(self):
        with self._lock:
            self._ready = True
            self._connection_error = None

    def reconnect(self, problem=None):
        with self._lock:
            self._ready = False
            self._connection_error = problem
            self._started = time.monotonic()
            self._errors.clear()
            for key in self._reads:
                self._reads[key] = None

    def replies(self, queued, uncertain):
        with self._lock:
            self._replies = (queued, uncertain)

    def outbound(self, label):
        with self._lock:
            self._outbound = label

    def poll(self, conversation_id, read):
        try:
            messages = read()
        except Exception:
            with self._lock:
                if conversation_id in self._reads:
                    self._polled_at[conversation_id] = time.time()
                    self._errors.add(conversation_id)
            raise
        with self._lock:
            if conversation_id in self._reads:
                self._reads[conversation_id] = time.monotonic()
                self._last_read = time.time()
                self._polled_at[conversation_id] = self._read_at[conversation_id] = self._last_read
                self._errors.discard(conversation_id)
        return messages

    def message(self, timestamp, conversation_id=None):
        with self._lock:
            self._last_message = max(self._last_message or timestamp, timestamp)
            if conversation_id in self._messages:
                self._messages[conversation_id] = max(self._messages[conversation_id] or timestamp, timestamp)

    def snapshot(self, client_running):
        with self._lock:
            now = time.monotonic()
            sessions = {}
            for key, read in self._reads.items():
                if not client_running:
                    state = "client_offline"
                elif self._connection_error:
                    state = "reconnecting"
                elif key in self._errors:
                    state = "read_error"
                elif self._ready and read is not None and now - read < POLL_TIMEOUT:
                    state = "online"
                elif now - self._started < POLL_TIMEOUT:
                    state = "checking"
                else:
                    state = "timeout"
                sessions[key] = {"state": state, "polled_at": self._polled_at[key],
                                 "read_at": self._read_at[key], "message_at": self._messages[key]}
            return {"wechat_running": client_running, "outbound": self._outbound, "sessions": sessions,
                    "problem": self._connection_error if client_running else None}

    def status(self, client_running):
        with self._lock:
            now = time.monotonic()
            fresh = all(read is not None and now - read < POLL_TIMEOUT for read in self._reads.values())
            if not client_running:
                color, label = "red", "电脑微信未运行"
            elif self._connection_error:
                color, label = "red", self._connection_error
            elif self._errors:
                color, label = "red", "读库出错"
            elif self._ready and fresh:
                color, label = "green", "本机监听正常"
            elif now - self._started < POLL_TIMEOUT:
                color, label = "amber", "正在检查监听"
            else:
                color, label = "red", "监听读库超时"
            tooltip = (f"六叔统计机器人 · {label}\n"
                       f"读库 {display_time(self._last_read)}\n"
                       f"收消息 {display_time(self._last_message)}")
            if self._replies is not None:
                queued, uncertain = self._replies
                tooltip += f"\n待发 {queued} · 核对 {uncertain}"
            if self._outbound:
                tooltip += f"\n{self._outbound}"
            return color, tooltip


@lru_cache(maxsize=1)
def windows_user():
    import psutil

    return psutil.Process().username().casefold()


def wechat_process():
    import psutil

    user = windows_user()
    processes = []
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").casefold() != "weixin.exe":
            continue
        try:
            if process.username().casefold() == user:
                processes.append((process.create_time(), process.pid))
        except psutil.Error:
            continue
    return min(processes, default=None)


def display_time(timestamp):
    return time.strftime("%m-%d %H:%M:%S", time.localtime(timestamp)) if timestamp is not None else "尚无"


def create_icon(path, color):
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((1, 1, 62, 62), radius=14, fill="#1a2535")
    draw.arc((13, 12, 39, 44), start=116, end=290, fill="white", width=6)
    draw.ellipse((13, 27, 39, 52), outline="white", width=6)
    draw.ellipse((34, 34, 63, 63), fill="#1a2535")
    draw.ellipse((39, 39, 61, 61), fill=color)
    image.save(path, sizes=[(16, 16), (32, 32)])


class WindowsTray:
    def __init__(self, health):
        self._health = health
        self._stop = Event()
        self._thread = Thread(target=self._run, name="sixcount-tray", daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        self._thread.join()

    def _run(self):
        try:
            with TemporaryDirectory(prefix="sixcount-tray-") as directory:
                self._show(Path(directory))
        except Exception:
            logging.exception("无法显示六叔统计机器人的 Windows 托盘状态")

    def _show(self, directory):
        import pywintypes
        import win32api
        import win32con
        import win32gui

        explorer_started = win32gui.RegisterWindowMessage("TaskbarCreated")
        current = None

        def window_proc(window, message, wparam, lparam):
            nonlocal current
            if message == explorer_started:
                current = None
                return 0
            return win32gui.DefWindowProc(window, message, wparam, lparam)

        instance = win32api.GetModuleHandle(None)
        wc = win32gui.WNDCLASS()
        wc.hInstance = instance
        wc.lpszClassName = "SixCountListenerTray"
        wc.lpfnWndProc = window_proc
        atom = win32gui.RegisterClass(wc)
        window = None
        icons = {}
        try:
            for state, color in COLORS.items():
                path = directory / f"{state}.ico"
                create_icon(path, color)
                icons[state] = win32gui.LoadImage(
                    instance, str(path), win32con.IMAGE_ICON,
                    win32api.GetSystemMetrics(win32con.SM_CXSMICON),
                    win32api.GetSystemMetrics(win32con.SM_CYSMICON), win32con.LR_LOADFROMFILE,
                )
            # Explorer broadcasts TaskbarCreated to top-level windows.
            window = win32gui.CreateWindow(atom, "六叔统计机器人", 0, 0, 0, 0, 0, 0, 0, instance, None)
            identity = (window, 1)
            warned = False
            while not self._stop.is_set():
                win32gui.PumpWaitingMessages()
                status = self._health.status(wechat_process() is not None)
                if status != current:
                    color, tooltip = status
                    command = win32gui.NIM_ADD if current is None else win32gui.NIM_MODIFY
                    try:
                        win32gui.Shell_NotifyIcon(
                            command, (*identity, win32gui.NIF_ICON | win32gui.NIF_TIP, 0, icons[color], tooltip),
                        )
                        current = status
                        warned = False
                    except pywintypes.error:
                        current = None
                        if not warned:
                            logging.warning("Windows 托盘暂时不可用，将自动重试")
                            warned = True
                self._stop.wait(2)
        finally:
            if window:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, identity)
                except pywintypes.error:
                    pass
                win32gui.DestroyWindow(window)
            for icon in icons.values():
                win32gui.DestroyIcon(icon)
            win32gui.UnregisterClass(atom, instance)
