"""Validate transfer splits and preserve the source order's effective terms."""

import re
from decimal import localcontext

from engine import RuleError, dec, fmt, is_win


def _decimal(value, field):
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,18})?", text):
        raise RuleError(f"{field}须为有效的小数")
    return fmt(text)


def transfer_request(lines):
    if not isinstance(lines, list) or not lines:
        raise RuleError("请选择要分配的原单明细")
    requests = {}
    for line in lines:
        if not isinstance(line, dict) or type(line.get("position")) is not int:
            raise RuleError("明细序号无效")
        position = line["position"]
        if position < 1 or position in requests:
            raise RuleError("明细序号无效或重复")
        supplied = {field: line[field] for field in ("amount", "percent", "odds", "rebate")
                    if line.get(field) not in (None, "")}
        if ("amount" in supplied) == ("percent" in supplied):
            raise RuleError("每项请选择填写金额或比例")
        names = {"amount": "飞出金额", "percent": "比例", "odds": "含本金赔率", "rebate": "返水百分比"}
        values = {field: _decimal(value, names[field]) for field, value in supplied.items()}
        if "amount" in values and dec(values["amount"]) <= 0:
            raise RuleError("飞出金额须大于零")
        if "percent" in values and not 0 < dec(values["percent"]) <= 100:
            raise RuleError("比例须大于 0 且不超过 100%")
        if "odds" in values and not 0 < dec(values["odds"]) <= 100000:
            raise RuleError("含本金赔率须大于 0 且不超过 100000")
        if "rebate" in values and not 0 <= dec(values["rebate"]) <= 100:
            raise RuleError("返水百分比须在 0–100 之间")
        requests[position] = values
    return {position: requests[position] for position in sorted(requests)}


def allocate_transfers(items, requests, already_allocated):
    results = []
    with localcontext() as context:
        context.prec = 80
        for position, values in requests.items():
            if position > len(items):
                raise RuleError("原单明细已变更，请刷新后核对")
            original = items[position - 1]
            principal = dec(original["amount"])
            amount = (dec(values["amount"]) if "amount" in values
                      else principal * dec(values["percent"]) / 100)
            if amount <= 0 or amount > principal - already_allocated.get(position, 0):
                raise RuleError(f"第 {position} 项飞出金额超过剩余可分配金额")
            item = original | {"amount": fmt(amount), "odds": values.get("odds", original["odds"]),
                               "rebate": values.get("rebate", original["rebate"])}
            results.append((position, item))
    return results


def payment_amount(value):
    amount = _decimal(value, "往来金额")
    if dec(amount) <= 0:
        raise RuleError("往来金额须大于零")
    return amount


def price_transfer_item(item):
    """Return principal, potential inclusive payout and rebate without rounding."""
    amount = dec(item["amount"])
    return amount, amount * dec(item["odds"]), amount * dec(item["rebate"]) / 100


def recipient_statement(transfers, payments, numbers, play_names):
    """Reconcile registered terms and independently recorded cash."""
    with localcontext() as context:
        context.prec = 80
        totals = {key: dec(0) for key in ("principal", "payout", "rebate", "received", "paid")}
        records = []
        for transfer in transfers:
            record = {key: value for key, value in transfer.items() if key != "lines"}
            record["lines"] = []
            active = transfer["voided_at"] is None
            for item in transfer["lines"]:
                principal, potential, rebate = price_transfer_item(item)
                hit = is_win(item, numbers, item["basis_snapshot"]) if active and numbers is not None else None
                if active:
                    totals["principal"] += principal
                    totals["rebate"] += rebate
                    if hit:
                        totals["payout"] += potential
                record["lines"].append({
                    "position": item["position"], "name": play_names.get(item["key"], item["key"]),
                    "content": item["content"], "amount": item["amount"], "odds": item["odds"],
                    "rebate_rate": item["rebate"], "estimated_rebate": fmt(rebate) if active else None,
                    "payout": None if hit is None else fmt(potential if hit else 0),
                })
            records.append(record)
        for payment in payments:
            if payment["voided_at"] is None:
                totals[payment["direction"]] += dec(payment["amount"])
        cash_net = totals["received"] - totals["paid"]
        due = (totals["payout"] + totals["rebate"] - totals["principal"]) if numbers is not None else None
        return {
            "principal": fmt(totals["principal"]), "estimated_rebate": fmt(totals["rebate"]),
            "payout": fmt(totals["payout"]) if numbers is not None else None,
            "due": fmt(due) if due is not None else None,
            "received": fmt(totals["received"]), "paid": fmt(totals["paid"]), "cash_net": fmt(cash_net),
            "outstanding": fmt(due - cash_net) if due is not None else None,
            "transfers": records, "payments": payments,
        }
