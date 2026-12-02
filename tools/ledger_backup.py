"""Make or restore a verified SQLite ledger snapshot to a new file."""

import argparse
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

LEDGER_TABLES = {"chat", "period", "message", "entry", "draw", "settings"}


def verify_database(db, required_tables, tables_error):
    names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not required_tables <= names:
        raise ValueError(tables_error)
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("备份未通过 SQLite 完整性检查")
    return names


def copy_database(source, destination, required_tables, tables_error, *, prepare=None):
    source, destination = Path(source).resolve(strict=True), Path(destination).absolute()
    if destination.exists():
        raise FileExistsError("目标文件已存在，请指定一个新文件")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="sixcount-backup-", dir=destination.parent) as directory:
        snapshot = Path(directory) / "snapshot.sqlite3"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original, \
             closing(sqlite3.connect(snapshot)) as copy:
            original.backup(copy)
            tables = verify_database(copy, required_tables, tables_error)
            if prepare is not None:
                with copy:
                    prepare(copy, tables)
                verify_database(copy, required_tables, tables_error)
        # On Windows rename is atomic on this volume and fails if the target exists.
        if os.name == "nt":
            os.rename(snapshot, destination)
        else:
            os.link(snapshot, destination)
    return destination


def _prepare_restored_ledger(db, tables):
    if "wechat_reply" not in tables:
        return
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(path) for path in (root / "src", root) if str(path) not in sys.path]
    from sixcount_ledger import recover_sending_wechat_replies

    recover_sending_wechat_replies(db, reason="从备份恢复时发送结果不明，请在原会话核对",
                                  has_progress="wechat_reply_progress" in tables)


def copy_ledger(source, destination, *, restore=False):
    return copy_database(source, destination, LEDGER_TABLES, "文件缺少 SixCount 账本表",
                         prepare=_prepare_restored_ledger if restore else None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "restore"))
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        destination = copy_ledger(args.source, args.destination, restore=args.action == "restore")
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))
    print(f"已校验{'备份' if args.action == 'backup' else '恢复'}账本 {destination}")


if __name__ == "__main__":
    main()
