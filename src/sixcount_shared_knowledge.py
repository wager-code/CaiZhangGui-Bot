"""Read approved exact examples from the optional server-side knowledge release."""

import json
import logging
import os
from functools import lru_cache
from pathlib import Path

from engine import RuleError
from sixcount_policy import prepare_order_text, validate_order_plays
from tools.recognize import recognize


def details(parsed):
    rows = [[scope["region"], item["play"], list(item["content"]), item["amount"], item.get("odds_override")]
            for scope in parsed["scopes"] for item in scope["items"]]
    return sorted(rows, key=json.dumps)


@lru_cache(maxsize=2)
def read_release(path, identity):
    with path.open(encoding="utf-8") as stream:
        release = json.load(stream)
    return release["revision"], {entry["original"]: entry for entry in release["sixcount"]}


def approved_order(original, config, region):
    source = os.getenv("SIXCOUNT_SHARED_KNOWLEDGE_FILE")
    if not source:
        return None
    path = Path(source)
    try:
        stat = path.stat()
        if stat.st_size > 8 * 1024 * 1024:
            raise ValueError("知识库发布文件过大")
        revision, entries = read_release(path, (stat.st_mtime_ns, stat.st_size, stat.st_ino))
        entry = entries.get(original.strip())
        if entry is None:
            return None
        parsed = recognize(prepare_order_text(entry["normalized"]), config, region)
        for scope in parsed["scopes"]:
            validate_order_plays(scope["items"])
        if details(parsed) == entry["details"]:
            return parsed, revision, entry["normalized"]
    except FileNotFoundError:
        return None
    except RuleError:
        return None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        logging.warning("无法读取共享知识库发布版本")
    return None
