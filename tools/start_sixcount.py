"""Start the local SixCount dashboard and its Windows WeChat connector."""

import argparse
import errno
import logging
import signal
import subprocess
import sys
import webbrowser
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Thread

FROZEN = getattr(sys, "frozen", False)
ROOT = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from sixcount_ledger import DEFAULT_DB, Ledger
from tools import ledger_backup, portal, wechat_connector
from tools.serve import DashboardServer, run_dashboard
from tools.wechat_background import WATCHDOG_ARGS, load_sdk


def app_ledger():
    return Path(sys.executable).with_name("local") / DEFAULT_DB.name if FROZEN else DEFAULT_DB


def keyboard_interrupt(_signal, _frame):
    raise KeyboardInterrupt


def connector_command(ledger, reply, background_replies=False):
    command = [sys.executable]
    if not FROZEN:
        command += ["-B", "-X", "utf8", str(Path(__file__).resolve())]
    command += ["--connector", "--db", str(ledger.path.resolve())]
    if reply:
        command.append("--reply")
    if background_replies:
        command.append("--background-replies")
    return command


def stop_child(child, timeout=8):
    if child is None or child.poll() is not None:
        return
    try:
        child.send_signal(signal.CTRL_BREAK_EVENT)
        child.wait(timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        child.terminate()
        child.wait(timeout=5)


def watch_connector(ledger, reply, stop, background_replies=False):
    bindings = None
    child = None
    # A background sender may be finishing an operation and closing its SDK session.
    timeout = 40 if background_replies else 8
    try:
        while not stop.is_set():
            current = [(c["id"], c["name"], c["wechat_id"]) for c in ledger.live_chats()]
            if current != bindings:
                stop_child(child, timeout)
                child = None
                bindings = current
            if current and (child is None or child.poll() not in (None, 2)):
                child = subprocess.Popen(connector_command(ledger, reply, background_replies),
                                         creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
            stop.wait(3)
    except Exception:
        logging.exception("微信连接器未能启动或停止")
    finally:
        stop_child(child, timeout)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if FROZEN and argv[:len(WATCHDOG_ARGS)] == WATCHDOG_ARGS:
        # The SDK relaunches sys.executable as a Python module for its watchdog.
        from wechatbot_api._watchdog import main as watchdog

        sys.argv[1:] = argv[len(WATCHDOG_ARGS):]
        watchdog()
        return
    if argv and argv[0] == "--connector":
        signal.signal(signal.SIGBREAK, keyboard_interrupt)
        wechat_connector.main(argv[1:])
        return
    if argv and argv[0] in ("backup", "restore"):
        ledger_backup.main(argv)
        return
    if argv and argv[0] == "portal":
        portal.main(argv[1:], default_db=app_ledger())
        return
    if len(argv) == 2 and argv[0] == "--transcribe-attachment":
        from tools.media_import import transcribe_pcm

        transcribe_pcm(Path(argv[1]))
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=app_ledger())
    parser.add_argument("--port", type=int, help="指定工作台端口，默认优先使用 8765")
    parser.add_argument("--resolve", help="查询要绑定的微信会话标识")
    parser.add_argument("--read-only", action="store_true", help="本次只收录微信消息")
    replies = parser.add_mutually_exclusive_group()
    replies.add_argument("--background-replies", action="store_true", default=None,
                         help="使用本机微信 SDK 发送后台回执")
    replies.add_argument("--foreground-replies", dest="background_replies", action="store_false",
                         help="打开对应微信会话时发送回执")
    parser.add_argument("--dashboard-only", action="store_true", help="本次仅启动网页后台")
    parser.add_argument("--no-auto-draw", action="store_true", help="本次仅手动同步开奖")
    parser.add_argument("--no-browser", action="store_true", help="本次不打开浏览器")
    args = parser.parse_args(argv)
    if args.resolve:
        wechat_connector.main(["--db", str(args.db), "--resolve", args.resolve])
        return
    can_reply = sys.platform == "win32" and not args.read_only and not args.dashboard_only
    if args.background_replies is True and not can_reply:
        parser.error("后台回执需要启用 Windows 微信连接器和自动回复")
    background_replies = args.background_replies
    if background_replies is None:
        background_replies = can_reply and FROZEN and find_spec("wechatbot_api") is not None
    if background_replies:
        try:
            load_sdk()
        except ImportError as exc:
            parser.error(f"后台回执依赖不可用：{exc}")

    ledger = Ledger(args.db)
    try:
        port = 8765 if args.port is None else args.port
        try:
            server = DashboardServer(port, ledger, not args.no_auto_draw)
        except OSError as exc:
            port_busy = exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) in (10013, 10048)
            if args.port is not None or not port_busy:
                raise
            server = DashboardServer(0, ledger, not args.no_auto_draw)
    except OSError as exc:
        parser.error(f"无法启动后台，请检查端口 {port}：{exc}")

    stop = Event()
    connector = None
    if sys.platform == "win32" and not args.dashboard_only:
        connector = Thread(target=watch_connector, args=(ledger, not args.read_only, stop, background_replies),
                           name="sixcount-wechat-supervisor")
        connector.start()
    if not args.no_browser:
        Thread(target=webbrowser.open, args=(f"http://127.0.0.1:{server.server_port}",), daemon=True).start()
    try:
        run_dashboard(server)
    finally:
        stop.set()
        if connector is not None:
            connector.join()


if __name__ == "__main__":
    if FROZEN:
        for stream in (sys.stdout, sys.stderr):
            if stream is not None:
                stream.reconfigure(encoding="utf-8")
    main()
