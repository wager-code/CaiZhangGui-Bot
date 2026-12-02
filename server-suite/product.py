"""Validate or apply a shared release under one product's service identity."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
import time


def sixcount_check(root, state, entries):
    if state.is_file():
        with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT body FROM state WHERE slot=1").fetchone()
        release = json.loads(row[0]) if row else {}
        if release.get("phase") in ("maintenance", "rollback_failed") or release.get("server_staged"):
            raise ValueError("六叔有待处理的服务器程序更新")
        digest = (release.get("server_active") or {}).get("sha256")
        if digest:
            if not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("六叔服务器程序版本标识错误")
            root = state.parent / "versions" / digest
    sys.path[:0] = [str(root), str(root / "src")]
    from engine import RuleError, ReviewRequired, load_catalog, new_ledger_config, review_input
    from input_compat import split_order_regions
    from sixcount_policy import prepare_order_text, validate_order_plays
    from sixcount_shared_knowledge import details
    from tools.recognize import recognize

    config = new_ledger_config(load_catalog(root))
    accepted, errors = [], []
    for index, entry in enumerate(entries, 1):
        try:
            original, normalized = (prepare_order_text(entry[key]) for key in ("original", "normalized"))
            regions = split_order_regions(original, None).keys()
            if not regions or None in regions or regions != split_order_regions(normalized, None).keys():
                raise RuleError("请在两份文本中写明相同的地区")
            review_input(original)
            result = recognize(normalized, config)
            for scope in result["scopes"]:
                validate_order_plays(scope["items"])
            expected = details(result)
            try:
                baseline = recognize(original, config)
            except ReviewRequired:
                raise
            except RuleError:
                baseline = None
            if baseline is not None and details(baseline) != expected:
                raise RuleError("规范写法改变了已能识别的明细")
            accepted.append({**entry, "details": expected})
        except RuleError as error:
            errors.append({"entry": index, "reason": str(error)})
    return {"entries": accepted, "errors": errors}


def finance_release(root, database, version, entries, apply):
    sys.path.insert(0, str(root / "server"))
    from server_upgrade import read_state, verified_root

    release = read_state(database.parent)
    if release.get("pending") or release.get("status") == "restore_failed":
        raise ValueError("财掌柜有待处理的服务器程序更新")
    if release.get("active"):
        root = verified_root(database.parent, release["active"])
    sys.path[:0] = [str(root / "server"), str(root / "src")]
    # The launcher imports several application modules while checking the package.
    # Load the validation and storage code in a fresh process using the selected version.
    if release.get("active"):
        import subprocess
        output = subprocess.run([sys.executable, "-B", "-X", "utf8", __file__, "finance-resolved",
                                 str(root), str(database)], input=json.dumps({"revision": version,
                                 "entries": entries, "apply": apply}), encoding="utf-8",
                                capture_output=True, timeout=120, check=True)
        return json.loads(output.stdout)
    return finance_resolved(root, database, version, entries, apply)


def finance_resolved(root, database, version, entries, apply):
    sys.path[:0] = [str(root / "server"), str(root / "src")]
    from cloud_common import CloudError
    from knowledge import classify_knowledge, knowledge_config, validate_entry, write_knowledge_index

    config = knowledge_config()
    errors, ready = [], {}
    for index, entry in enumerate(entries, 1):
        original, normalized = entry["original"], entry["normalized"]
        try:
            validate_entry(original, normalized)
            ready[original] = (index, normalized, *classify_knowledge(original, normalized, config))
        except CloudError as error:
            errors.append({"entry": index, "reason": str(error)})
    if errors:
        return {"errors": errors}

    if not database.is_file():
        raise ValueError("请先初始化财掌柜服务器账本")
    with closing(sqlite3.connect(database.resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro"),
                                 uri=True, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        has_tracking = db.execute("SELECT 1 FROM sqlite_master WHERE name='syun_knowledge'").fetchone()
        owned = {row["original"]: row for row in db.execute("SELECT * FROM syun_knowledge")} if has_tracking else {}
        managed = {}
        for original, (index, normalized, _, _) in ready.items():
            row = db.execute("SELECT * FROM recognition_knowledge WHERE original=?", (original,)).fetchone()
            if row is None or is_shared(row, owned.get(original)):
                managed[original] = row
            elif not row["published"] or row["normalized"] != normalized:
                errors.append({"entry": index, "reason": "与财掌柜独立维护的条目冲突，请在原后台核对"})
        if errors or not apply:
            return {"errors": errors}

        db.execute("CREATE TABLE IF NOT EXISTS syun_knowledge (original TEXT PRIMARY KEY, entry_id INTEGER NOT NULL,"
                   " normalized TEXT NOT NULL, updated REAL NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS syun_knowledge_release (slot INTEGER PRIMARY KEY, revision INTEGER NOT NULL)")
        current = db.execute("SELECT revision FROM syun_knowledge_release WHERE slot=1").fetchone()
        if current and current[0] > version:
            raise ValueError("财掌柜已经应用更高版本的共享知识库")
        if current and current[0] == version:
            return {"errors": [], "revision": version}

        changed = 0
        for original in owned.keys() - managed.keys():
            row = db.execute("SELECT * FROM recognition_knowledge WHERE original=?", (original,)).fetchone()
            if is_shared(row, owned[original]):
                db.execute("DELETE FROM recognition_knowledge WHERE id=?", (row["id"],))
                changed += 1
            db.execute("DELETE FROM syun_knowledge WHERE original=?", (original,))
        for original, row in managed.items():
            _, normalized, summary, baseline = ready[original]
            if row is not None and row["normalized"] == normalized:
                continue
            now = time.time()
            if row is None:
                entry_id = db.execute("INSERT INTO recognition_knowledge(original, normalized, note, published, updated)"
                                      " VALUES (?, ?, '共享知识库', 1, ?)", (original, normalized, now)).lastrowid
            else:
                entry_id = row["id"]
                db.execute("UPDATE recognition_knowledge SET normalized=?, updated=? WHERE id=?",
                           (normalized, now, entry_id))
            write_knowledge_index(db, entry_id, summary, baseline)
            db.execute("INSERT OR REPLACE INTO syun_knowledge VALUES (?, ?, ?, ?)", (original, entry_id, normalized, now))
            changed += 1
        db.execute("INSERT OR REPLACE INTO syun_knowledge_release VALUES (1, ?)", (version,))
        if changed:
            db.execute("UPDATE recognition_knowledge_version SET revision=revision+1 WHERE id=1")
        db.execute("INSERT INTO server_audit(created, account_id, action, detail) VALUES (?,NULL,?,?)",
                   (time.time(), "shared_knowledge_release", json.dumps({"revision": version, "changed": changed})))
    return {"errors": [], "revision": version, "changed": changed}


def is_shared(row, owned):
    return bool(owned and row and row["id"] == owned["entry_id"] and row["normalized"] == owned["normalized"]
                and row["updated"] == owned["updated"] and row["note"] == "共享知识库" and row["published"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("product", choices=("sixcount", "finance", "finance-resolved"))
    parser.add_argument("program", type=Path)
    parser.add_argument("state", type=Path)
    args = parser.parse_args()
    request = json.load(sys.stdin)
    if args.product == "sixcount":
        result = sixcount_check(args.program, args.state, request["entries"])
    else:
        handler = finance_release if args.product == "finance" else finance_resolved
        result = handler(args.program, args.state, request["revision"], request["entries"], request["apply"])
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
