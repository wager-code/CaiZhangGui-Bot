"""Run the local dashboard's optional draw checks."""

import logging
from datetime import datetime, timedelta, timezone

from engine import RuleError
from sixcount_draws import MACAU_SOURCE_LABEL, fetch_draw, fetch_macau_draw, source_status

DRAW_TIME = timezone(timedelta(hours=8))
CHECK_INTERVAL = 120


def collect_draw(ledger, period_id, *, automatic=False):
    period = ledger.draw_period(period_id)
    region, issue = period["region"], period["issue"]
    source = source_status()[region]
    if not source["configured"]:
        raise RuleError("该地区尚未配置开奖源，可手工录入")
    dual = automatic and region == "Macau"
    attempt = ledger.begin_draw_collection(
        period_id, MACAU_SOURCE_LABEL if dual else source["description"], automatic=automatic)
    if attempt is None:
        return None
    try:
        result = fetch_macau_draw(issue) if dual else fetch_draw(region, issue)
        return ledger.finish_draw_collection(period_id, attempt, result=result)
    except RuleError as exc:
        return ledger.finish_draw_collection(period_id, attempt, problem=str(exc))
    except Exception:
        logging.exception("开奖采集处理失败")
        return ledger.finish_draw_collection(period_id, attempt, problem="开奖采集处理异常，请稍后重试")


def sync_current_draw(ledger, region="Macau"):
    target = ledger.current_draw_target(region, datetime.now(DRAW_TIME).date().isoformat())
    if target is not None:
        return collect_draw(ledger, target["id"], automatic=True)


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
