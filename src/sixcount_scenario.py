"""Read-only risk projections using the ledger's settlement rules."""

from decimal import localcontext

from engine import dec, fmt, is_win, q1, settle, validate_draw
from sixcount_transfer import price_transfer_item


SPECIAL_ONLY = frozenset({"std", "tx_std", "wave", "beast", "bsize", "oeven"})
REGULAR_ONLY = frozenset({"pnum", "i2", "i3"})
NUMBER_COMBINATIONS = REGULAR_ONLY | {"i4", "i23", "special_pair", "soft_pair"}
SEARCH_LINE_BUDGET = 1_500_000


def _payout(pricing, winning):
    return sum(q1(sum(prize for key, prize in order if key in winning)) for order in pricing)


def _rule_key(item, config):
    return (item["play"], tuple(item["content"]), tuple(config["zodiac_cycle"]),
            tuple(config["red"]), tuple(config["blue"]), tuple(config["green"]))


def _only_special(play):
    return play in SPECIAL_ONLY or play.startswith("szod")


def _can_win_with_special(item, special, hit):
    play, content = item["play"], item["content"]
    if _only_special(play):
        return hit
    if play in REGULAR_ONLY or play.startswith("nhit"):
        return special not in content
    if play == "special_pair":
        return special in content
    return True


def _trial_draws(base, suggestions):
    special = base[-1]
    seen = {frozenset(base[:6])}
    for item in suggestions:
        if _can_win_with_special(item, special, False):
            required = [value for value in item["content"] if value != special]
            regular = list(dict.fromkeys(required + base[:6]))[:6]
            key = frozenset(regular)
            if key not in seen:
                seen.add(key)
                yield regular + [special]
    for replacement in range(1, 50):
        if replacement not in base:
            for index in range(6):
                draw = base.copy()
                draw[index] = replacement
                if frozenset(draw[:6]) not in seen:
                    yield draw


def simulate(orders, numbers, play_names, transfers=()):
    """Price one draw and bound the worst result across all seven-ball draws."""
    validate_draw(numbers)
    selected = settle(orders, numbers)
    total = selected["total"]
    received = dec(total["bet"]) - dec(total["rebate"])
    pricing = []
    rules = {}
    suggested_prizes = {}
    for order in orders:
        priced_order = []
        for item in order["items"]:
            config = item.get("basis_snapshot", order["snapshot"])
            key = _rule_key(item, config)
            rules.setdefault(key, (item, config))
            prize = dec(item["amount"]) * dec(item["odds"])
            priced_order.append((key, prize))
            if item["play"] in NUMBER_COMBINATIONS:
                suggested_prizes[key] = suggested_prizes.get(key, 0) + prize
        pricing.append(priced_order)

    outgoing = {}
    with localcontext() as context:
        context.prec = 80
        sent = rebate_recovery = dec(0)
        for transfer in transfers:
            for item in transfer["lines"]:
                config = item["basis_snapshot"]
                key = _rule_key(item, config)
                rules.setdefault(key, (item, config))
                principal, prize, rebate = price_transfer_item(item)
                sent += principal
                rebate_recovery += rebate
                outgoing[key] = outgoing.get(key, 0) + prize
        retained_received = dec(total["bet"]) - sent - dec(total["rebate"]) + rebate_recovery

    def exposure(payout, hits):
        with localcontext() as context:
            context.prec = 80
            recovery = sum(outgoing.get(key, 0) for key in hits)
            net_payout = payout - recovery
            return recovery, net_payout, retained_received - net_payout

    def matched(draw):
        return {key for key, (item, config) in rules.items() if is_win(item, draw, config)}

    regular = numbers[:6]
    alternate = next(number for number in range(1, 50) if number not in regular)
    candidates = []
    retained_candidates = []
    caps = {}
    retained_caps = {}
    baseline = {}
    best_draw, best_payout = numbers, dec(total["payout"])
    retained_draw = numbers
    selected_recovery, retained_payout, selected_net = exposure(best_payout, matched(numbers)) if outgoing else (0, best_payout, received - best_payout)
    best_retained_payout = retained_payout
    for special in range(1, 50):
        draw = [alternate if n == special else n for n in regular] + [special]
        winning = matched(draw)
        payout = dec(total["payout"]) if special == numbers[-1] else _payout(pricing, winning)
        baseline[special] = (payout, draw)
        if payout > best_payout:
            best_draw, best_payout = draw, payout
        potential = {key for key, (item, _) in rules.items()
                     if _can_win_with_special(item, special, key in winning)}
        caps[special] = _payout(pricing, potential)
        if outgoing:
            recovery, net_payout, net = exposure(payout, winning)
            if net_payout > best_retained_payout:
                retained_draw, best_retained_payout = draw, net_payout
            # Pure special bets have the same outcome for any six regular balls.
            certain = (key for key in winning if _only_special(key[0]))
            retained_caps[special] = exposure(caps[special], certain)[1]
            if special not in regular:
                retained_candidates.append({"special": special, "recovery": fmt(recovery),
                                            "payout": fmt(net_payout), "net": fmt(net)})
        if special not in regular:
            candidates.append({"special": special, "payout": fmt(payout), "net": fmt(received - payout)})

    evaluated = 49
    max_possible_payout = max(caps.values())
    ordered_keys = sorted(suggested_prizes, key=suggested_prizes.get, reverse=True)
    suggestions = [rules[key][0] for key in ordered_keys[:24]]
    # Bound extra work by both the draw count and the total lines that would be priced.
    order_lines = sum(len(order) for order in pricing) + len(outgoing)
    remaining = min(252, SEARCH_LINE_BUDGET // max(1, order_lines))
    def can_improve(special):
        return caps[special] > best_payout or (
            bool(outgoing) and retained_caps[special] > best_retained_payout)

    def search_key(special):
        with localcontext() as context:
            context.prec = 80
            gross_gap = caps[special] - best_payout
            retained_gap = retained_caps[special] - best_retained_payout if outgoing else gross_gap
            return -max(gross_gap, retained_gap), -baseline[special][0], special

    for special in sorted(caps, key=search_key):
        if not remaining:
            break
        for draw in _trial_draws(baseline[special][1], suggestions):
            if not remaining or not can_improve(special):
                break
            winning = matched(draw)
            payout = _payout(pricing, winning)
            if payout > best_payout:
                best_draw, best_payout = draw, payout
            if outgoing:
                net_payout = exposure(payout, winning)[1]
                if net_payout > best_retained_payout:
                    retained_draw, best_retained_payout = draw, net_payout
            evaluated += 1
            remaining -= 1

    by_play = {}
    for line in selected["lines"]:
        play = by_play.setdefault(line["key"], {"amount": dec(0), "payout": dec(0), "hits": 0})
        play["amount"] += dec(line["amount"])
        play["payout"] += dec(line["payout"])
        play["hits"] += line["hit"]
    plays = [
        {"name": play_names.get(key, key), "amount": fmt(row["amount"]),
         "payout": fmt(row["payout"]), "hits": row["hits"]}
        for key, row in sorted(by_play.items(), key=lambda pair: (-pair[1]["payout"], pair[0]))
    ]
    worst = min(candidates, key=lambda row: dec(row["net"]))
    retained = None
    if outgoing:
        with localcontext() as context:
            context.prec = 80
            maximum = max(retained_caps.values())
            retained = {
                "principal": fmt(dec(total["bet"]) - sent), "transferred": fmt(sent),
                "rebate_recovery": fmt(rebate_recovery), "payout_recovery": fmt(selected_recovery),
                "payout": fmt(retained_payout), "net": fmt(selected_net),
                "fixed_regular": {"results": retained_candidates,
                                  "worst": min(retained_candidates, key=lambda row: dec(row["net"]))},
                "global": {"lower_bound": fmt(retained_received - maximum),
                           "worst_found": fmt(retained_received - best_retained_payout),
                           "numbers": retained_draw, "evaluated": evaluated,
                           "proven": maximum == best_retained_payout},
            }
    return {
        "numbers": numbers, "total": total, "plays": plays, "retained": retained,
        "fixed_regular": {"results": candidates, "worst": worst},
        "global": {"lower_bound": fmt(received - max_possible_payout), "worst_found": fmt(received - best_payout),
                   "numbers": best_draw, "evaluated": evaluated, "proven": max_possible_payout == best_payout},
    }
