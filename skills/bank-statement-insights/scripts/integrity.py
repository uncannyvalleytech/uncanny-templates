#!/usr/bin/env python3
"""Checks that stop wrong totals from being reported as fine.

Balance rows, currencies, running-balance reconciliation, coverage gaps, control totals and
protection of files this tool did not create. Money is compared in whole cents.
Python standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from itertools import groupby
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

VERSION = "2.8.1"

_MONTHS = r"jan\w*|feb\w*|mar\w*|apr\w*|may|jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*"
_TAIL = rf"(?:[\s:.,/\-•$£€\d]|\b(?:as of|on|at|for|acct|account|statement|period|{_MONTHS})\b)*$"
# Anchored to the whole text: "New Balance" alone is left out because it is also a shoe store.
BALANCE_ROW_RE = re.compile(
    r"^\s*(?:(?P<open>beginning|opening|starting|previous|prior)|(?P<close>ending|closing|final)"
    r"|current|available|ledger|statement|daily|running|new(?=\s+balance\s+(?:as of|on)\b))"
    r"\s+(?:(?:ledger|available|daily|account|statement|book)\s+)?balance\b" + _TAIL
    + r"|^\s*(?P<fwd>balance\s+(?:brought\s+|carried\s+)?forward)\b" + _TAIL, re.I
)
SUMMARY_ROW_RE = re.compile(
    r"^\s*total\s+(?:deposits?|withdrawals?|debits?|credits?|purchases|payments|fees)\b(?:\s+and\s+\w+)*" + _TAIL, re.I
)
NOT_SETTLED_RE = re.compile(
    r"^\W*(?:pending|not posted|unposted|uncleared|authori[sz](?:ed|ation)|processing|in progress|on hold|hold|"
    r"declined|cancell?ed|failed|reverted|void(?:ed)?|expired)\b", re.I
)
SETTLED_RE = re.compile(
    r"^\W*(?:|posted|cleared|completed?|settled|booked|processed|reconciled|approved|success(?:ful)?|paid|final)\W*$", re.I
)

DOLLARS = {"USD", "CAD", "AUD", "NZD", "SGD", "HKD", "MXN"}
SYMBOLS = {"$": DOLLARS, "US$": {"USD"}, "C$": {"CAD"}, "CA$": {"CAD"}, "A$": {"AUD"}, "AU$": {"AUD"},
           "£": {"GBP"}, "€": {"EUR"}, "¥": {"JPY", "CNY"}, "₹": {"INR"}}


def cents(value: float) -> int:
    return round(value * 100)


def currency_marks(texts: Iterable[str], token_re: "re.Pattern[str]") -> List[Set[str]]:
    """What each marked text could mean, one set per mark. "$" could be any dollar."""
    marks = []
    for text in texts:
        for m in token_re.finditer(text or ""):
            token = m.group(0).upper()
            marks.append(set(SYMBOLS.get(token, {token})))
    return marks


def agreed_currency(marks: Sequence[Set[str]]) -> Tuple[Set[str], bool]:
    """Combine every mark on a row. Returns (possible currencies, contradictory)."""
    if not marks:
        return set(), False
    common = set.intersection(*marks)
    return (common, False) if common else (set.union(*marks), True)


def balance_label(match: "re.Match[str]") -> Optional[str]:
    if match.group("open") or match.group("fwd"):
        return "opening"
    return "closing" if match.group("close") else None


Row = Dict[str, Any]


def _walk(rows: Sequence[Row], sign: int, opening: Optional[int], closing: Optional[int]) -> Dict[str, Any]:
    """Follow one continuous balance from opening, through every row, to closing.

    A row is proven only if it sits between two stated balances that agree with it.
    """
    prev = opening
    segment: List[Row] = []
    gaps: List[int] = []
    proven: List[Row] = []
    lead: List[Row] = []
    start = opening

    def settle(balance: int) -> None:
        nonlocal prev, segment, start, lead
        moved = sum(sign * cents(t["amount"]) for t in segment)
        if prev is None:  # first stated balance: nothing before it to compare with
            start, lead = balance - moved, segment
        elif prev + moved != balance:
            gaps.append(balance - prev - moved)
        else:
            proven.extend(segment)
        prev, segment = balance, []

    for t in rows:
        segment.append(t)
        if t.get("_balance") is not None:
            settle(cents(t["_balance"]))
    if closing is not None:
        settle(closing)
    return {"gaps": gaps, "proven": proven, "lead": lead, "sign": sign,
            "start": start, "end": prev if not segment else None}


def _day_order(rows: Sequence[Row], sign: int, opening: Optional[int]) -> List[Row]:
    """Banks often shuffle rows within a day. Reorder inside each day to follow the balance."""
    ordered: List[Row] = []
    prev = opening
    for _, group in groupby(sorted(rows, key=lambda t: t["date"]), key=lambda t: t["date"]):
        left = list(group)
        if prev is None and all(t.get("_balance") is not None for t in left):
            after = {cents(t["_balance"]) for t in left}
            first = next((t for t in left if cents(t["_balance"]) - sign * cents(t["amount"]) not in after), left[0])
            prev = cents(first["_balance"]) - sign * cents(first["amount"])
        while left:
            pick = next((t for t in left if prev is not None and t.get("_balance") is not None
                         and prev + sign * cents(t["amount"]) == cents(t["_balance"])), left[0])
            left.remove(pick) if left[0] is pick else left.pop(next(i for i, t in enumerate(left) if t is pick))
            ordered.append(pick)
            if pick.get("_balance") is not None:
                prev = cents(pick["_balance"])
            elif prev is not None:
                prev += sign * cents(pick["amount"])
    return ordered


def _pick_label(entries: List[Tuple[Optional[str], float]], latest: bool) -> Tuple[Optional[int], bool]:
    """Choose the printed opening or closing balance. Returns (cents, contradictory)."""
    values = {cents(v) for _, v in entries}
    if len(values) <= 1:
        return (values.pop() if values else None), False
    dated = [(d, cents(v)) for d, v in entries if d]
    if not dated:
        return None, True
    edge = (max if latest else min)(d for d, _ in dated)
    at_edge = {v for d, v in dated if d == edge}
    undated = {cents(v) for d, v in entries if not d}
    if len(at_edge) > 1 or (undated and undated != at_edge):
        return None, True
    return at_edge.pop(), False


def reconcile(
    txns: List[Row], labels: Dict[str, Dict[str, List[Tuple[Optional[str], float]]]], card_accounts: Any
) -> Dict[str, Any]:
    """Check each account in one file against the balances printed in it.

    Marks every transaction "verified" True or False. `labels` holds printed opening and
    closing balances per account; the "" key is for a file that names no account.
    `card_accounts` is True, False, or the set of accounts that are credit cards.
    """
    by_account: Dict[str, List[Row]] = defaultdict(list)
    for t in txns:
        t["verified"] = False
        by_account[t["account"]].append(t)

    details: List[str] = []
    ledgers: List[Dict[str, Any]] = []
    difference = 0
    for account, rows in by_account.items():
        is_card = card_accounts if isinstance(card_accounts, bool) else account in card_accounts
        signs = (1, -1) if is_card else (1,)  # a card balance may be stated as money owed
        found: Dict[str, List[Tuple[Optional[str], float]]] = {"opening": [], "closing": []}
        for name, printed in labels.items():
            if name == account or (len(by_account) == 1 and name == ""):
                for kind in found:
                    found[kind] += printed.get(kind, [])
        opening, bad_open = _pick_label(found["opening"], latest=False)
        closing, bad_close = _pick_label(found["closing"], latest=True)

        has_running = any(t.get("_balance") is not None for t in rows)
        options = [_walk(seq, s, opening, closing) for s in signs for seq in (rows, rows[::-1])]
        if has_running and min(len(o["gaps"]) for o in options):
            options += [_walk(_day_order(rows, s, opening), s, opening, closing) for s in signs]
        best = min(options, key=lambda o: (len(o["gaps"]), sum(map(abs, o["gaps"])), -len(o["proven"])))

        broken = bool(best["gaps"]) or bad_open or bad_close
        if broken:
            # Offsetting gaps must not cancel out, so report at least the largest one.
            difference = max(difference, abs(sum(best["gaps"])), *(abs(g) for g in best["gaps"]), 0)
            if bad_open or bad_close:
                details.append("the file prints two different opening or closing balances")
            elif not is_card and any(
                not o["gaps"] and o["proven"] for o in (_walk(q, -1, opening, closing) for q in (rows, rows[::-1]))
            ):
                details.append("money in and out look reversed")
            else:
                details.append("rows do not explain the balances")
        for t in best["proven"]:
            t["verified"] = True
        ledgers.append({**best, "rows": rows, "broken": broken})

    proven = sum(1 for t in txns if t["verified"])
    if details:
        status = "mismatch"
    elif txns and proven == len(txns):
        status = "matched"
    else:
        status = "partial" if proven else "not_checked"
    return {"status": status, "difference": difference / 100 if details else None,
            "detail": "; ".join(dict.fromkeys(details)), "rows": len(txns), "rows_verified": proven,
            "_ledgers": ledgers}


def _account(ledger: Dict[str, Any]) -> str:
    return ledger["rows"][0]["account"]


def _span(ledger: Dict[str, Any]) -> Tuple[str, str]:
    days = [t["date"] for t in ledger["rows"]]
    return min(days), max(days)


def balances_conflict(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """True if two exports covering the same days state different balances throughout."""
    if a["sign"] != b["sign"] or a["broken"] or b["broken"] or a["start"] is None or b["start"] is None:
        return False
    (a_lo, a_hi), (b_lo, b_hi) = _span(a), _span(b)
    lo, hi = max(a_lo, b_lo), min(a_hi, b_hi)
    if lo > hi:
        return False

    def before(ledger: Dict[str, Any], day: str) -> int:
        return ledger["start"] + ledger["sign"] * sum(cents(t["amount"]) for t in ledger["rows"] if t["date"] < day)

    days = {t["date"] for x in (a, b) for t in x["rows"] if lo < t["date"] <= hi}
    if a_lo == b_lo:
        days.add(lo)
    if not days and a_hi == b_hi:
        days.add("9999-12-31")
    return bool(days) and all(before(a, d) != before(b, d) for d in days)


def link_consecutive(metas: Sequence[Dict[str, Any]]) -> List[str]:
    """Carry each account's closing balance into its next statement.

    Agreement proves the rows before that statement's first balance. A jump means that
    transactions are missing between the two files.
    """
    notes: List[str] = []
    ledgers = [(m, x) for m in metas for x in m["reconciliation"].get("_ledgers", []) if not x["broken"]]
    for meta, later in ledgers:
        if later["start"] is None:
            continue
        lo, _ = _span(later)
        earlier = [(m, x) for m, x in ledgers if x is not later and x["end"] is not None
                   and x["sign"] == later["sign"] and _account(x) == _account(later) and _span(x)[1] < lo]
        if not earlier:
            continue
        prev_meta, prev = max(earlier, key=lambda e: _span(e[1])[1])
        if prev["end"] == later["start"]:
            for t in later["lead"]:
                t["verified"] = True
        else:
            notes.append(
                f"{_account(later)}: the balance changes by {abs(later['start'] - prev['end']) / 100:,.2f} between "
                f"{prev_meta['file']} and {meta['file']}. Transactions or a statement may be missing."
            )
    return notes


def match_one_to_one(outs: Sequence[Row], ins: Sequence[Row], days: int, allowed: Any = None) -> Dict[int, int]:
    """Pair money out with money in: same amount, different accounts, at most `days` apart.

    Finds the largest possible number of pairs, so the result does not depend on row order.
    Returns {index in outs: index in ins}.
    """
    when = [date.fromisoformat(t["date"]) for t in outs], [date.fromisoformat(t["date"]) for t in ins]
    by_amount: Dict[int, List[int]] = defaultdict(list)
    for j, t in enumerate(ins):
        by_amount[cents(t["amount"])].append(j)
    options = []
    for i, o in enumerate(outs):
        near = [(abs((when[0][i] - when[1][j]).days), ins[j]["date"], ins[j]["account"], j)
                for j in by_amount.get(-cents(o["amount"]), [])
                if ins[j]["account"] != o["account"] and abs((when[0][i] - when[1][j]).days) <= days
                and (allowed is None or allowed(o, ins[j]))]
        options.append([j for *_, j in sorted(near)])
    taken: Dict[int, int] = {}

    def assign(i: int, seen: Set[int]) -> bool:
        for j in options[i]:
            if j not in seen:
                seen.add(j)
                if j not in taken or assign(taken[j], seen):
                    taken[j] = i
                    return True
        return False

    for i in sorted(range(len(outs)), key=lambda i: (outs[i]["date"], outs[i]["account"])):
        assign(i, set())
    return {i: j for j, i in taken.items()}


ISSUERS = {
    "American Express": r"\bAMEX\b|AMERICAN EXPRESS", "Chase": r"CHASE|SAPPHIRE|FREEDOM",
    "Capital One": r"CAPITAL ONE|\bSAVOR|QUICKSILVER|\bVENTURE", "Discover": r"\bDISCOVER\b", "Citi": r"\bCITI",
    "Bank of America": r"BANK OF AMERICA|BK OF AMER", "Wells Fargo": r"WELLS FARGO", "Barclays": r"BARCLAY",
    "Apple Card": r"APPLE ?CARD", "Synchrony": r"SYNCHRONY",
}


def _issuers(t: Row, with_account: bool) -> Set[str]:
    text = " ".join([t.get("description", ""), t.get("merchant_hint") or "", t["account"] if with_account else ""]).upper()
    return {name for name, pattern in ISSUERS.items() if re.search(pattern, text)}


def _last4(account: str) -> str:
    m = re.search(r"(\d{4})\W*$", account)
    return m.group(1) if m else ""


def card_payment_coverage(transactions: Sequence[Row]) -> Dict[str, Any]:
    """Match each card payment to the card that received it, and explain the ones left over.

    missing_card: nothing in the files belongs to that issuer or card, so its purchases are
    probably missing. timing: the card is here and the payment sits at the edge of the data.
    unexplained: neither can be shown.
    """
    pays = [t for t in transactions if t["cost_type"] == "transfer" and t["subcategory"] == "Credit Card Payment"]
    outs = [t for t in pays if t["amount"] < 0]
    ins = [t for t in pays if t["amount"] > 0 and t.get("account_kind") == "credit_card"]
    cards = {t["account"] for t in transactions if t.get("account_kind") == "credit_card"}
    here = {_last4(a) for a in cards} - {""}
    issuers_here: Set[str] = set()
    receipts = {id(t) for t in ins}
    for t in transactions:
        if t["account"] in cards:
            issuers_here |= _issuers(t, True) if id(t) in receipts else _issuers({"account": t["account"]}, True)

    def named_card(t: Row) -> str:
        m = re.search(r"\b(?:ENDING IN|CARD)\D{0,12}(\d{4})\b", t.get("description", "").upper())
        return m.group(1) if m else ""

    def allowed(o: Row, i: Row) -> bool:
        card = named_card(o)
        if card and here:
            return _last4(i["account"]) == card
        a, b = _issuers(o, False), _issuers(i, True)
        return not a or not b or bool(a & b)

    matched = match_one_to_one(outs, ins, 7, allowed)
    result: Dict[str, Any] = {"unmatched_payments": 0, "unmatched_total": 0.0}
    groups: Dict[str, Dict[str, Any]] = {k: {"count": 0, "total": 0} for k in ("missing_card", "timing", "unexplained")}
    names: Set[str] = set()
    days = [t["date"] for t in transactions]
    for i, o in enumerate(outs):
        if i in matched:
            continue
        who, card = _issuers(o, False), named_card(o)
        near_edge = bool(days) and (
            (date.fromisoformat(max(days)) - date.fromisoformat(o["date"])).days < 7
            or (date.fromisoformat(o["date"]) - date.fromisoformat(min(days))).days < 7)
        present = card in here if card else bool(who & issuers_here)
        if (card or who) and not present:
            kind = "missing_card"
            names |= who or {f"card ending in {card}"}
        else:
            kind = "timing" if present and near_edge and o.get("account_kind") != "credit_card" else "unexplained"
        groups[kind]["count"] += 1
        groups[kind]["total"] += -cents(o["amount"])
    for g in groups.values():
        g["total"] /= 100
    result["unmatched_payments"] = sum(g["count"] for g in groups.values())
    result["unmatched_total"] = round(sum(g["total"] for g in groups.values()), 2)
    return {**result, **groups, "missing_issuers": sorted(names)}


def loan_notes(transactions: List[Row]) -> List[str]:
    """Report loan payments received that did not come from any account in the files."""
    received = {(t["account"], t["date"], cents(t["amount"])) for t in transactions
                if t.get("account_kind") == "loan" and t["amount"] > 0}  # some exports list each one twice
    arrived = [{"account": a, "date": d, "amount": c / 100} for a, d, c in sorted(received)]
    paid = [t for t in transactions if t.get("account_kind") != "loan" and t["amount"] < 0]
    found = set(match_one_to_one(paid, arrived, 7).values())
    missing: Dict[str, int] = defaultdict(int)
    for n, t in enumerate(arrived):
        if n not in found:
            missing[t["account"]] += cents(t["amount"])
    return [f"{a}: {c / 100:,.2f} of loan payments came from an account that is not in these files. They are not in Spending."
            for a, c in missing.items()]


def complete_months(transactions: List[Row]) -> Set[str]:
    """Months the data covers from start to finish. Only these can be compared fairly."""
    if not transactions:
        return set()
    days = [date.fromisoformat(t["date"]) for t in transactions]
    first, last = min(days), max(days)
    months = {d.strftime("%Y-%m") for d in days}
    if first.day > 3:
        months.discard(first.strftime("%Y-%m"))
    if (last + timedelta(days=3)).month == last.month:
        months.discard(last.strftime("%Y-%m"))
    return months


def verification_summary(transactions: List[Row], files: Sequence[Dict[str, Any]], conflicts: int) -> Dict[str, Any]:
    """Measured evidence for the totals: which transactions a printed balance proves."""
    states = Counter(f["reconciliation"]["status"] for f in files if f.get("reconciliation"))
    unproven = [t for t in transactions if not t.get("verified")]
    accounts = {t["account"] for t in transactions}
    total = len(transactions)
    done = total - len(unproven)
    return {
        "transactions": total,
        "verified": done,
        "unverified": len(unproven),
        # Rounded down, so 100% always means every transaction.
        "coverage_pct": (done * 1000 // total) / 10 if total else 0.0,
        "unverified_value": sum(abs(cents(t["amount"])) for t in unproven) / 100,
        "accounts": len(accounts),
        "accounts_verified": len(accounts - {t["account"] for t in unproven}),
        "unexplained_difference": sum(
            cents(f["reconciliation"]["difference"] or 0) for f in files if f.get("reconciliation")) / 100,
        "files_mismatched": states["mismatch"],
        "conflicting_statements": conflicts,
    }


def coverage_notes(transactions: List[Dict[str, Any]]) -> List[str]:
    """Point out months an account skips and accounts that cover different periods."""
    notes: List[str] = []
    dates: Dict[str, List[date]] = defaultdict(list)
    for t in transactions:
        if t.get("account_kind") != "loan":  # a loan has one payment a month, often shifted by a weekend
            dates[t["account"]].append(date.fromisoformat(t["date"]))
    busy = {a: sorted(d) for a, d in dates.items() if len(d) >= 5}
    for account, days in sorted(busy.items()):
        have = {d.year * 12 + d.month - 1 for d in days}
        missing = [m for m in range(min(have), max(have)) if m not in have]
        if missing and len(days) / len(have) >= 3:
            names = ", ".join(f"{m // 12}-{m % 12 + 1:02d}" for m in missing)
            notes.append(f"{account}: no transactions in {names}. A statement may be missing.")
    if len(busy) > 1:
        first, last = min(d[0] for d in busy.values()), max(d[-1] for d in busy.values())
        for account, days in sorted(busy.items()):
            if (days[0] - first).days > 31 or (last - days[-1]).days > 31:
                notes.append(
                    f"{account} covers {days[0]} to {days[-1]}, but the full period is {first} to {last}. "
                    "Averages and trends mix different coverage."
                )
    return notes


def check_control_totals(transactions: List[Dict[str, Any]], metrics: Dict[str, Any]) -> None:
    """Re-add every transaction in whole cents and compare it with the reported totals."""
    by_type: Counter = Counter()
    for t in transactions:
        by_type[t["cost_type"]] += cents(t["amount"])
    spend = -(by_type["fixed"] + by_type["variable"] + by_type["discretionary"])
    s = metrics["summary"]
    expected = {
        "income": (by_type["income"], cents(s["total_income"])),
        "spending": (spend, cents(s["net_spend"])),
        "cashflow": (by_type["income"] - spend, cents(s["net_cashflow"])),
        "category": (spend, sum(cents(c["net_spend"]) for c in metrics["categories"])),
        "monthly spending": (spend, sum(cents(m["net_spend"]) for m in metrics["monthly_trends"])),
        "monthly income": (by_type["income"], sum(cents(m["income"]) for m in metrics["monthly_trends"])),
        "needs review": (by_type["review"],
                         cents(metrics["needs_review"]["money_in"]) - cents(metrics["needs_review"]["money_out"])),
    }
    wrong = [name for name, (a, b) in expected.items() if a != b]
    if wrong:
        raise ValueError(f"Internal check failed: {', '.join(wrong)} total(s) do not match the transactions.")


# --- file protection

def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def is_own_output(path: Path) -> bool:
    """True only if this tool wrote the file, judged by its contents and not its name."""
    try:
        head = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if path.name == "categorized_transactions.csv":
        return head.startswith("date,account,merchant,description,amount,tx_type,category")
    if path.name == "report.md":
        return head.startswith("# Bank Statement Insights Report")
    if path.name == "dashboard.html":
        return "Bank Statement Insights" in head[:20000]
    try:
        data = json.loads(head)
    except ValueError:
        return False
    if path.name == "metrics.json":
        return isinstance(data, dict) and "cost_type_breakdown" in data
    if path.name == "run_manifest.json":
        return isinstance(data, dict) and data.get("tool") == "bank-statement-insights"
    keys = {"uncategorized_summary.json": "sample_descriptions", "import_exceptions.json": "reason"}
    return isinstance(data, list) and all(isinstance(x, dict) and keys.get(path.name) in x for x in data)
