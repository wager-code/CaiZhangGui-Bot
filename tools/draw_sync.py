"""Run the local dashboard's optional draw checks."""

import logging
from datetime import datetime, timedelta, timezone

from engine import RuleError
from sixcount_draws import fetch_draw, fetch_macau_draw, source_status

DRAW_TIME = timezone(timedelta(hours=8))
CHECK_INTERVAL = 120


def sync_current_draw(ledger, region="Macau"):
    target = ledger.current_draw_target(region, datetime.now(DRAW_TIME).date().isoformat())
    if target is None:
        return
    try:
        issue = target["issue"]
        numbers, draw_date, source = fetch_macau_draw(issue) if region == "Macau" else fetch_draw(region, issue)
        ledger.store_draw(target["id"], numbers, draw_date, source,
                          expected_region=region, expected_issue=issue)
    except RuleError as exc:
        ledger.record_draw_problem(target["id"], str(exc))


def watch_draw(ledger, stop):
    while not stop.is_set():
        sources = source_status()
        for region in ("Macau", "HK"):
            if stop.is_set():
                return
            if sources[region]["configured"]:
                try:
                    sync_current_draw(ledger, region)
                except Exception:
                    logging.exception("无法自动核对 %s 开奖", region)
        stop.wait(CHECK_INTERVAL)
