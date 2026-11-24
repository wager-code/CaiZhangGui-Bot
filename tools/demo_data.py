"""Reproducible, isolated example for the SixCount dashboard."""

ISSUE = "2026327"
DRAW_DATE = "2026-11-23"
NUMBERS = [21, 49, 7, 41, 46, 36, 45]
EXAMPLES = (
    "07、19、31、43各50",
    "40、45、46、49各10",
    "牛鼠龙狗各数20",
    "01到24各6",
    "单平码 21各20",
    "四连肖 牛猪鼠猴 各25",
)


def seed(ledger):
    if ledger.overview()["periods"]:
        return
    ledger.update_rates({"std": {"odds": "47", "rebate": "4"}})
    room = ledger.save_chat("演示群", "group", "Macau", enabled=True)
    ledger.save_chat("演示好友", "friend", "Macau")
    period = ledger.create_period("Macau", ISSUE, DRAW_DATE)
    for index, message in enumerate(EXAMPLES):
        result = ledger.ingest(room, f"demo:{index}", "演示成员", message)
        if result["status"] != "posted":
            raise RuntimeError(result["reason"])
    ledger.ingest(room, "demo:review", "演示成员", "4612各100")
    ledger.store_draw(period, NUMBERS, DRAW_DATE, "历史样例 / 2026327")
