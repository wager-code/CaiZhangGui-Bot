"""Start the local SixCount dashboard and its Windows WeChat connector."""

import argparse
import logging
import signal
import subprocess
import sys
import webbrowser
from pathlib import Path
from threading import Event, Thread

FROZEN = getattr(sys, "frozen", False)
ROOT = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from sixcount_ledger import DEFAULT_DB, Ledger
from tools import ledger_backup, wechat_connector
from tools.serve import DashboardServer, run_dashboard


def app_ledger():
    return Path(sys.executable).with_name("local") / DEFAULT_DB.name if FROZEN else DEFAULT_DB


def keyboard_interrupt(_signal, _frame):
    raise KeyboardInterrupt


def connector_command(ledger, reply):
    command = [sys.executable]
    if not FROZEN:
        command += ["-B", "-X", "utf8", str(Path(__file__).resolve())]
    return [*command, "--connector", "--db", str(ledger.path.resolve()), *(["--reply"] if reply else [])]


def stop_child(child):
    if child is None or child.poll() is not None:
        return
    try:
        child.send_signal(signal.CTRL_BREAK_EVENT)
        child.wait(timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        child.terminate()
        child.wait(timeout=5)


def watch_connector(ledger, reply, stop):
    bindings = None
    child = None
    try:
        while not stop.is_set():
            current = [(c["id"], c["name"], c["wechat_id"]) for c in ledger.live_chats()]
            if current != bindings:
                stop_child(child)
                child = None
                bindings = current
            if current and (child is None or child.poll() not in (None, 2)):
                child = subprocess.Popen(connector_command(ledger, reply),
                                         creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
            stop.wait(3)
    except Exception:
        logging.exception("微信连接器未能启动或停止")
    finally:
        stop_child(child)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "--connector":
        signal.signal(signal.SIGBREAK, keyboard_interrupt)
        wechat_connector.main(argv[1:])
        return
    if argv and argv[0] in ("backup", "restore"):
        ledger_backup.main(argv)
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=app_ledger())
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--resolve", help="查询要绑定的微信会话标识")
    parser.add_argument("--read-only", action="store_true", help="本次只收录微信消息")
    parser.add_argument("--dashboard-only", action="store_true", help="本次仅启动网页后台")
    parser.add_argument("--no-auto-draw", action="store_true", help="本次仅手动同步开奖")
    parser.add_argument("--no-browser", action="store_true", help="本次不打开浏览器")
    args = parser.parse_args(argv)
    if args.resolve:
        wechat_connector.main(["--db", str(args.db), "--resolve", args.resolve])
        return

    ledger = Ledger(args.db)
    try:
        server = DashboardServer(args.port, ledger, not args.no_auto_draw)
    except OSError as exc:
        parser.error(f"无法启动后台，请检查端口 {args.port} 是否已被使用：{exc}")

    stop = Event()
    connector = None
    if sys.platform == "win32" and not args.dashboard_only:
        connector = Thread(target=watch_connector, args=(ledger, not args.read_only, stop),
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
