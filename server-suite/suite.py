"""Publish a single reviewed knowledge version and check both installed servers."""

import argparse
from contextlib import closing
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = Path("/etc/6syun/config.json")
REGISTRY_LIMIT = 1000
PRODUCTS = {"sixcount": "六叔统计机器人", "finance": "财掌柜"}


def load(path, missing=None):
    try:
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("文件超过 8 MiB")
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        if missing is None:
            raise
        return missing


def write(path, content, public=False):
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as stream:
        candidate = Path(stream.name)
        try:
            json.dump(content, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            candidate.unlink(missing_ok=True)
            raise
    try:
        candidate.chmod(0o644 if public else 0o600)
        candidate.replace(path)
    finally:
        candidate.unlink(missing_ok=True)


def dataset(path):
    document = load(path)
    if not isinstance(document, dict) or set(document) != {"entries"}:
        raise ValueError("共享文件须包含 entries 列表")
    entries = document["entries"]
    if not isinstance(entries, list) or len(entries) > REGISTRY_LIMIT:
        raise ValueError(f"共享版本最多 {REGISTRY_LIMIT} 条")
    clean = {}
    for number, entry in enumerate(entries, 1):
        if (not isinstance(entry, dict) or set(entry) != {"original", "normalized", "source"}
                or entry["source"] not in ("synthetic", "deidentified")):
            raise ValueError(f"第 {number} 条须标注为合成或已脱敏案例")
        for key in ("original", "normalized"):
            value = entry[key]
            if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 4000 or len(value) > 4000
                    or any(ord(c) in range(0xD800, 0xE000) or c == "\x00" for c in value)):
                raise ValueError(f"第 {number} 条文本无效")
        original = entry["original"].strip()
        if original in clean:
            raise ValueError(f"第 {number} 条原文重复")
        clean[original] = {**entry, "original": original, "normalized": entry["normalized"].strip()}
    return list(clean.values())


def invoke(config, product, entries, revision, apply=False):
    spec = config[product]
    command = [spec.get("python", sys.executable), "-B", "-X", "utf8", str(HERE / "product.py"), product,
               spec["program"], spec["state"]]
    if spec.get("user"):
        command = ["/usr/sbin/runuser", "-u", spec["user"], "--", *command]
    try:
        result = subprocess.run(command, input=json.dumps({"entries": entries, "revision": revision, "apply": apply}),
                                encoding="utf-8", capture_output=True, check=True, timeout=180)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise ValueError(f"{PRODUCTS[product]}知识库检查失败，请核对运行账号、程序版本和数据路径") from error


def preview(config, entries, revision):
    prepared = {name: invoke(config, name, entries, revision) for name in PRODUCTS}
    errors = {name: result["errors"] for name, result in prepared.items() if result["errors"]}
    return prepared["sixcount"]["entries"], errors


def publish(config, state, entries, revision, rolled_back=None):
    sixcount, errors = preview(config, entries, revision)
    if errors:
        return {"published": False, "errors": errors}
    active, pending = state / "active.json", state / "pending.json"
    history = state / "history"
    history.mkdir(mode=0o700, exist_ok=True)
    candidate = {"revision": revision, "entries": entries, "rolled_back_to": rolled_back}
    write(pending, candidate)
    finance = invoke(config, "finance", entries, revision, apply=True)
    if finance["errors"]:
        return {"published": False, "pending": revision, "errors": {"finance": finance["errors"]}}
    if finance.get("revision") != revision:
        raise ValueError("财掌柜未确认共享版本，请用 resume 恢复同一次发布")
    write(history / f"{revision}.json", candidate)
    write(active, {"revision": revision, "sixcount": sixcount, "rolled_back_to": rolled_back}, public=True)
    pending.unlink()
    return {"published": True, "revision": revision, "entries": len(entries), "rolled_back_to": rolled_back}


def knowledge(config, args):
    state = Path(config["registry"])
    state.mkdir(exist_ok=True)
    with closing(sqlite3.connect(state / "operations.sqlite3", timeout=200)) as lock, lock:
        lock.execute("BEGIN IMMEDIATE")
        active = load(state / "active.json", {"revision": 0})["revision"]
        pending_path = state / "pending.json"
        pending = load(pending_path, {})
        if pending and pending["revision"] == active:
            pending_path.unlink()
            pending = {}
        if args.action == "resume":
            if not pending:
                return {"published": False, "revision": active, "info": "当前没有待恢复的发布"}
            return publish(config, state, pending["entries"], pending["revision"], pending["rolled_back_to"])
        if args.action == "preview":
            entries = dataset(args.file)
            _, errors = preview(config, entries, active + 1)
            return {"revision": active, "entries": len(entries), "errors": errors}
        if pending:
            raise ValueError("有未完成的发布，请用 resume 继续")
        if args.expect != active:
            raise ValueError(f"共享知识库当前版本为 {active}，请重新核对")
        if args.action == "publish":
            return publish(config, state, dataset(args.file), active + 1)
        if not 0 <= args.revision < active:
            raise ValueError("请选择更早的知识库版本")
        old = load(state / "history" / f"{args.revision}.json")["entries"] if args.revision else []
        return publish(config, state, old, active + 1, args.revision)


def status(config):
    opener = build_opener(ProxyHandler({}))
    services = {}
    for name, path, port in (
        ("sixcount", "/", config["sixcount"]["admin_port"]),
        ("finance", "/", config["finance"]["admin_port"]),
        ("finance_api", "/health", config["finance"]["api_port"]),
    ):
        try:
            with opener.open(f"http://127.0.0.1:{int(port)}{path}", timeout=2) as response:
                if name == "finance_api":
                    payload = json.load(response)
                    services[name] = payload.get("success") is True and payload.get("data", {}).get("name") == "财掌柜服务器"
                else:
                    services[name] = response.status == 200
        except (OSError, URLError, ValueError):
            services[name] = False
    active = load(Path(config["registry"]) / "active.json", {"revision": 0, "sixcount": []})
    return {"services": services, "revision": active["revision"], "entries": len(active["sixcount"])}


def serve(config, port):
    class Dashboard(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/", "/health"):
                self.send_error(404)
                return
            result = status(config)
            if self.path == "/health":
                body = json.dumps(result).encode()
                media_type = "application/json"
            else:
                links = []
                for name, label in PRODUCTS.items():
                    ready = result["services"][name] and (name != "finance" or result["services"]["finance_api"])
                    port = int(config[name]["admin_port"])
                    links.append(f'<tr><td>{escape(label)}</td><td>{"在线" if ready else "待检查"}</td>'
                                 f'<td><a href="http://127.0.0.1:{port}/">打开管理后台</a></td></tr>')
                body = ("<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
                        "<title>6syun 服务管理</title><style>"
                        "body{font:16px system-ui,sans-serif;background:#eff2f5;color:#162534;margin:0}"
                        "main{margin:48px auto;padding:0 24px;max-width:740px}h1{font-size:30px}"
                        "table{background:white;width:100%;border-collapse:collapse;text-align:left}"
                        "th,td{border-bottom:1px solid #c9d2df;padding:12px}a{color:#0347b8}"
                        "</style><main><h1>6syun 服务管理</h1>"
                        "<table><thead><tr><th>应用</th><th>状态</th><th>入口</th></tr></thead>"
                        f"<tbody>{''.join(links)}</tbody></table>"
                        f"<p>共享知识库版本 {result['revision']} · {result['entries']} 条</p></main></html>").encode()
                media_type = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", port), Dashboard) as server:
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status")
    commands.add_parser("resume")
    commands.add_parser("serve").add_argument("--port", type=int, default=50892)
    commands.add_parser("preview").add_argument("file", type=Path)
    release = commands.add_parser("publish")
    release.add_argument("file", type=Path)
    release.add_argument("--expect", type=int, required=True)
    rollback = commands.add_parser("rollback")
    rollback.add_argument("revision", type=int)
    rollback.add_argument("--expect", type=int, required=True)
    args = parser.parse_args()
    try:
        config = load(args.config)
        if args.action == "serve":
            serve(config, args.port)
            return 0
        result = status(config) if args.action == "status" else knowledge(config, args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(bool(result.get("errors")) or not all(result.get("services", {}).values()))
    except (KeyError, ValueError, OSError, sqlite3.Error) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
