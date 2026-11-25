"""Make or restore a verified SQLite ledger snapshot to a new file."""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

LEDGER_TABLES = {"chat", "period", "message", "entry", "draw", "settings"}


def copy_ledger(source, destination):
    source, destination = Path(source).resolve(strict=True), Path(destination).absolute()
    if destination.exists():
        raise FileExistsError("目标文件已存在，请指定一个新文件")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="sixcount-backup-", dir=destination.parent) as directory:
        snapshot = Path(directory) / "snapshot.sqlite3"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original, \
             closing(sqlite3.connect(snapshot)) as copy:
            original.backup(copy)
            names = {row[0] for row in copy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not LEDGER_TABLES <= names:
                raise ValueError("文件缺少 SixCount 账本表")
            if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or copy.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("备份未通过 SQLite 完整性检查")
        # On Windows rename is atomic on this volume and fails if the target exists.
        if os.name == "nt":
            os.rename(snapshot, destination)
        else:
            os.link(snapshot, destination)
    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("backup", "restore"))
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        destination = copy_ledger(args.source, args.destination)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))
    print(f"已校验{'备份' if args.action == 'backup' else '恢复'}账本 {destination}")


if __name__ == "__main__":
    main()
