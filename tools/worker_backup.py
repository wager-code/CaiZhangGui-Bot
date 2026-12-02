"""Transfer a stopped Windows connector's SQLite queue and message journal."""

import argparse
import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from src.sixcount_activity import SCHEMA as JOURNAL_SCHEMA, journal_path
from tools.ledger_backup import copy_database, verify_database
from tools.worker_runtime import exclusive_queue


QUEUE_NAME = "worker.sqlite3"
LOG_NAME = f"{QUEUE_NAME}.wechat-log.sqlite3"
MANIFEST_NAME = "manifest.json"
DATABASES = {
    QUEUE_NAME: ({"inbound", "delivery"}, "文件缺少 SixCount 客户端队列表"),
    LOG_NAME: ({"event"}, "文件缺少 SixCount 消息日志表"),
}


def _digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _backup(source, staging):
    log = journal_path(source)
    with exclusive_queue(source):
        copy_database(source, staging / QUEUE_NAME, *DATABASES[QUEUE_NAME])
        if log.exists():
            copy_database(log, staging / LOG_NAME, *DATABASES[LOG_NAME])
        else:
            with closing(sqlite3.connect(staging / LOG_NAME)) as db:
                db.executescript(JOURNAL_SCHEMA)
    manifest = {"version": 1, "files": {name: _digest(staging / name) for name in DATABASES}}
    (staging / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def _restore(source, staging):
    manifest = json.loads((source / MANIFEST_NAME).read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("version") != 1
            or not isinstance(manifest.get("files"), dict) or manifest["files"].keys() != DATABASES.keys()):
        raise ValueError("无法识别 SixCount 客户端备份清单")
    for name, tables in DATABASES.items():
        path = staging / name
        shutil.copyfile(source / name, path)
        if _digest(path) != manifest["files"][name]:
            raise ValueError(f"客户端备份文件校验失败：{name}")
        with closing(sqlite3.connect(path)) as db, db:
            names = verify_database(db, *tables)
            if name == QUEUE_NAME and "adapter_status" in names:
                db.execute("UPDATE adapter_status SET state='stopped'")


def transfer_state(source, destination, *, restore=False):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("目标目录已存在，请指定一个新目录")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="sixcount-transfer-", dir=destination.parent) as directory:
        staging = Path(directory) / "client"
        staging.mkdir()
        if restore:
            _restore(source, staging)
        else:
            _backup(source, staging)
        # A single rename publishes both files. Windows refuses to replace an existing directory.
        staging.rename(destination)
    return destination


def main(action, argv):
    restore = action == "restore"
    parser = argparse.ArgumentParser(description="恢复 Windows 客户端队列" if restore else "备份 Windows 客户端队列")
    parser.add_argument("source", type=Path, help="备份目录" if restore else "已停止的本机队列文件")
    parser.add_argument("destination", type=Path, help="一个还未创建的目标目录")
    args = parser.parse_args(argv)
    try:
        result = transfer_state(args.source, args.destination, restore=restore)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
        parser.exit(2, f"{error}\n")
    print(f"已校验{'恢复' if restore else '备份'}客户端数据 {result}")
