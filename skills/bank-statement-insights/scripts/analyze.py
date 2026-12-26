#!/usr/bin/env python3
"""Deterministic financial metrics engine for categorized bank transactions.

Zero external dependencies (Python 3.9+ standard library only).
"""

from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from integrity import (
    card_payment_coverage, check_control_totals, complete_months, coverage_notes, loan_notes, verification_summary,
)

SPEND_COST_TYPES = ("fixed", "variable", "discretionary")
RECURRING_HINT_CATEGORIES = {
    "Subscriptions & Software",
    "Utilities",
    "Insurance",
    "Housing",
    "Debt & Loans",
}
RECURRING_HINT_SUBCATEGORIES = {"Gym & Fitness"}
EVERYDAY_VARIABLE_CATEGORIES = {"Dining & Coffee", "Groceries", "Transportation", "Shopping"}


def _compute_effective_months(start_dt: date, end_dt: date, sorted_months: List[str]) -> float:
    days = (end_dt - start_dt).days + 1
    cal_months = max(len(sorted_months), 1)
    if cal_months == 1 or days <= 35:
        return 1.0
    cycle_months = days / 30.4375
    nearest = max(1, round(cycle_months))
    if abs(cycle_months - nearest) <= 0.20:
        return float(nearest)
    if cal_months - cycle_months > 0.45:
        return round(max(cycle_months, 1.0), 2)
    return float(cal_months)


def _percentile(sorted_vals: List[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def _detect_cadence(gaps: List[int]) -> Optional[Tuple[str, float]]:
    """Return (cadence_name, monthly_multiplier) if median gap matches a billing cadence."""
    if not gaps:
        return None
    med = statistics.median(gaps)
    if 5 <= med <= 9:
        return ("weekly", 52.0 / 12.0)
    if 12 <= med <= 16:
        return ("bi-weekly", 26.0 / 12.0)
    if 24 <= med <= 37:
        return ("monthly", 1.0)
    if 54 <= med <= 68:
        return ("bi-monthly", 0.5)
    if 80 <= med <= 100:
        return ("quarterly", 1.0 / 3.0)
    if 168 <= med <= 198:
        return ("semi-annual", 1.0 / 6.0)
    if 350 <= med <= 380:
        return ("annual", 1.0 / 12.0)
    return None


def _disagreements(transactions: List[Dict[str, Any]], flag: str) -> Dict[str, Any]:
    rows = sorted((t for t in transactions if t.get(flag)), key=lambda t: -abs(t["amount"]))
    fields = ("date", "merchant", "amount", "source_category", "category", "subcategory", "why")
    return {"count": len(rows), "total": round(sum(abs(t["amount"]) for t in rows), 2),
            "examples": [{k: t[k] for k in fields} for t in rows[:10]]}


def _set_aside_withheld(metrics: Dict[str, Any]) -> None:
    """Move numbers that must not be reported out of the summary, so no reader picks them up."""
    s = metrics["summary"]
    linked = {
        "net_cashflow": ["net_cashflow"],
        "savings_rate": ["savings_rate_pct"],
        "total_income": ["total_income", "avg_monthly_income"],
        "net_spend": ["net_spend", "gross_spend", "avg_daily_spend", "avg_monthly_spend"],
    }
    monthly = {"net_cashflow": ["net_cashflow"], "savings_rate": ["savings_rate_pct"], "total_income": ["income"],
               "net_spend": ["net_spend"]}
    aside: Dict[str, Any] = {}
    for name in s["withheld"]:
        for key in linked[name]:
            if s[key] is not None:
                aside[key] = s[key]
            s[key] = None
        for month in metrics["monthly_trends"]:
            for key in monthly[name]:
                month[key] = None
    if aside:
        metrics["provisional_do_not_report"] = {"reason": s["savings_rate_note"], **aside}


CADENCE_DAYS = {
    "weekly": 7, "bi-weekly": 14, "monthly": 31, "bi-monthly": 61,
    "quarterly": 92, "semi-annual": 183, "annual": 366,
}


def _card_coverage(transactions: List[Dict[str, Any]]) -> Dict[str, Any]:
    return card_payment_coverage(transactions)


def _regular(dates: List[date]) -> Optional[Tuple[str, float]]:
    """The cadence of a set of dates, only if every gap fits it."""
    gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
    cadence = _detect_cadence(gaps) if gaps else None
    if cadence is None:
        return None
    return cadence if all(_detect_cadence([g]) == cadence for g in gaps) else None


def _is_bill(row: Dict[str, Any]) -> bool:
    return row["category"] in RECURRING_HINT_CATEGORIES or row["subcategory"] in RECURRING_HINT_SUBCATEGORIES


def _recurring_series(rows: List[Dict[str, Any]]) -> List[Tuple[List[Dict[str, Any]], Tuple[str, float]]]:
    """Split one merchant's charges into the separate bills they contain.

    First the merchant as a whole, then each repeated amount. One name can hide several
    subscriptions, or a subscription beside ordinary purchases.
    """
    def evidence(group: List[Dict[str, Any]], same_amount: bool) -> Optional[Tuple[str, float]]:
        dates = sorted({date.fromisoformat(r["date"]) for r in group})
        bill = _is_bill(group[-1])
        gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
        if len(dates) < (2 if bill else 3) or (len(dates) == 2 and gaps[0] < 24):
            return None
        amounts = [abs(r["amount"]) for r in group]
        cv = statistics.pstdev(amounts) / statistics.mean(amounts)
        if not same_amount and not bill:
            if group[-1]["category"] in EVERYDAY_VARIABLE_CATEGORIES:
                if cv > 0.02:
                    return None
            elif cv > 0.25 and max(amounts) / min(amounts) > 1.35:
                return None
        cadence = _regular(dates)
        if cadence is None and bill and not same_amount and min(gaps) >= 45:
            med = statistics.median(gaps)
            cadence = ("irregular", round(30.4375 / med, 4))
        return cadence

    def span(group: List[Dict[str, Any]]) -> Tuple[str, str]:
        return min(r["date"] for r in group), max(r["date"] for r in group)

    def overlap(a: List[Dict[str, Any]], b: List[Dict[str, Any]]) -> bool:
        return span(a)[0] <= span(b)[1] and span(b)[0] <= span(a)[1]

    if not rows:
        return []
    rows = sorted(rows, key=lambda r: (r["date"], r["account"], -r["amount"]))

    # Bills on two accounts at the same time are two bills. One that moved accounts is not.
    by_account: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_account[r["account"]].append(r)
    if len(by_account) > 1:
        parts = [_recurring_series(group) for _, group in sorted(by_account.items())]
        parts = [p for p in parts if p]
        if len(parts) > 1 and any(overlap(x[0], y[0]) for n, a in enumerate(parts) for b in parts[n + 1:] for x in a for y in b):
            return [item for part in parts for item in part]

    by_amount: Dict[float, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_amount[r["amount"]].append(r)
    found = [(group, evidence(group, same_amount=True)) for _, group in sorted(by_amount.items())]
    fixed = [(group, cadence) for group, cadence in found if cadence]
    if any(overlap(a[0], b[0]) for n, a in enumerate(fixed) for b in fixed[n + 1:]):
        # Several subscriptions side by side. A leftover charge that keeps one's rhythm is its new price.
        used = {id(r) for group, _ in fixed for r in group}
        for r in (r for r in rows if id(r) not in used):
            fits = [g for g, c in fixed if g[-1]["date"] < r["date"] and 1 / 1.35 <= r["amount"] / g[-1]["amount"] <= 1.35
                    and _regular(sorted({date.fromisoformat(x["date"]) for x in g + [r]})) == c]
            if fits:
                min(fits, key=lambda g: abs(g[-1]["amount"] - r["amount"])).append(r)
        return fixed

    whole = evidence(rows, same_amount=False)
    return [(rows, whole)] if whole else fixed


RENEWAL_MONTHS = {"monthly": 1.0, "quarterly": 1.0 / 3.0, "annual": 1.0 / 12.0}


def _possible_annual(spend_txns: List[Dict[str, Any]], recurring_ids: set) -> Dict[str, Any]:
    """Larger one-off software and insurance charges. They may renew yearly, which only the user can say."""
    rows = [t for t in spend_txns if t["amount"] <= -50 and t["tx_id"] not in recurring_ids and not t.get("renews")
            and t["category"] in ("Subscriptions & Software", "Insurance")]
    rows.sort(key=lambda t: t["amount"])
    return {"count": len(rows), "total": round(sum(-t["amount"] for t in rows), 2),
            "charges": [{k: t[k] for k in ("date", "merchant", "amount", "category", "subcategory")} for t in rows]}


def _detect_recurring(
    spend_txns: List[Dict[str, Any]], account_end: Dict[str, date]
) -> Tuple[List[Dict[str, Any]], set]:
    """Return (recurring charges, ids of the transactions that belong to them)."""
    by_merchant: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for tx in spend_txns:
        # Interest is a cost of the balance, not a bill, and issuers charge it on every card.
        if tx["amount"] < 0 and tx.get("renews") != "one-time" and "INTEREST CHARGE" not in tx["description"].upper():
            by_merchant[tx["merchant"]].append(tx)

    recurring_list: List[Dict[str, Any]] = []
    recurring_ids = set()
    for merchant, all_rows in by_merchant.items():
        # A renewal the user confirmed needs no pattern. Each amount is its own subscription.
        told: Dict[Tuple[str, float], List[Dict[str, Any]]] = defaultdict(list)
        for r in sorted(all_rows, key=lambda r: r["date"]):
            if r.get("renews"):
                told[(r["renews"], r["amount"])].append(r)
        series = [(rows, (how, RENEWAL_MONTHS[how])) for (how, _), rows in told.items()]
        series += _recurring_series([r for r in all_rows if not r.get("renews")])
        labels = Counter(f"{abs(rows[-1]['amount']):,.2f}" for rows, _ in series)
        for rows, (cadence_name, mult) in series:
            per_day: Dict[str, float] = defaultdict(float)
            for r in rows:
                per_day[r["date"]] += abs(r["amount"])
            amounts = [round(v, 2) for _, v in sorted(per_day.items())]
            avg_amt, first_amt, last_amt = statistics.mean(amounts), amounts[0], amounts[-1]
            cat, sub = rows[-1]["category"], rows[-1]["subcategory"]
            # Usage bills move every month, so the average predicts a year better than the last one.
            varies = cat == "Utilities" and statistics.pstdev(amounts) / avg_amt > 0.05
            change_pct = None
            if last_amt - first_amt >= 1.0 and (last_amt - first_amt) / first_amt > 0.05:
                change_pct = round(((last_amt - first_amt) / first_amt) * 100.0, 1)
            monthly_est = round((avg_amt if varies else last_amt) * mult, 2)
            dates = sorted({date.fromisoformat(r["date"]) for r in rows})
            expected = CADENCE_DAYS.get(cadence_name) or statistics.median((b - a).days for a, b in zip(dates, dates[1:]))
            grace = timedelta(days=round(expected * 1.5))
            name = merchant
            if len(series) > 1:
                amount_label = f"{abs(rows[-1]['amount']):,.2f}"
                name = f"{merchant} ({amount_label}{', ' + rows[-1]['account'] if labels[amount_label] > 1 else ''})"
            recurring_ids.update(r["tx_id"] for r in rows)
            recurring_list.append({
                "merchant": name,
                "category": cat,
                "subcategory": sub,
                "cadence": cadence_name,
                "active": dates[-1] + grace >= account_end[rows[-1]["account"]],
                "count": len(rows),
                "varies": varies,
                "avg_amount": round(avg_amt, 2),
                "first_amount": round(first_amt, 2),
                "last_amount": round(last_amt, 2),
                "monthly_estimate": monthly_est,
                "annual_estimate": round((avg_amt if varies else last_amt) * mult * 12.0, 2),
                "last_date": rows[-1]["date"],
                # A higher usage bill does not show a higher rate, so it is kept apart.
                "price_increase_pct": None if varies else change_pct,
                "latest_bill_change_pct": change_pct if varies else None,
                "confirmed": bool(rows[-1].get("renews")),
            })
    recurring_list.sort(key=lambda r: (r["active"], r["annual_estimate"]), reverse=True)
    return recurring_list, recurring_ids


def _detect_anomalies(
    spend_txns: List[Dict[str, Any]],
    avg_monthly_spend: float,
    monthly_cat_spend: Dict[str, Dict[str, float]],
    sorted_months: List[str],
    complete: set,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
    by_cat: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for tx in spend_txns:
        if tx["amount"] < 0:
            by_cat[tx["category"]].append(tx)

    tx_anomalies: List[Dict[str, Any]] = []
    anomaly_reasons: Dict[str, str] = {}

    for cat, rows in by_cat.items():
        if cat in ("Housing", "Debt & Loans", "Taxes & Fees"):
            continue
        vals = sorted(abs(r["amount"]) for r in rows)
        if len(vals) >= 4:
            med = statistics.median(vals)
            q1 = _percentile(vals, 0.25)
            q3 = _percentile(vals, 0.75)
            iqr = q3 - q1
            mean_v = statistics.mean(vals)
            std_v = statistics.pstdev(vals)
            for r in rows:
                amt = abs(r["amount"])
                if amt < 50.0:
                    continue
                z = (amt - mean_v) / std_v if std_v > 0 else 0.0
                if (amt > med * 2.5 and amt > q3 + 1.5 * iqr) or z > 2.2:
                    reason = f"{amt / max(med, 1):.1f}x {cat} median"
                    anomaly_reasons[r["tx_id"]] = reason
                    tx_anomalies.append({
                        "tx_id": r["tx_id"],
                        "date": r["date"],
                        "merchant": r["merchant"],
                        "category": cat,
                        "amount": r["amount"],
                        "reason": reason,
                    })

    # Large single discretionary charge (>15% of avg monthly spend and >= 150)
    large_threshold = max(150.0, avg_monthly_spend * 0.15)
    for r in spend_txns:
        if r["amount"] < 0 and r["cost_type"] == "discretionary" and abs(r["amount"]) >= large_threshold:
            if r["tx_id"] not in anomaly_reasons:
                reason = f"Large discretionary (>{int(large_threshold)})"
                anomaly_reasons[r["tx_id"]] = reason
                tx_anomalies.append({
                    "tx_id": r["tx_id"],
                    "date": r["date"],
                    "merchant": r["merchant"],
                    "category": r["category"],
                    "amount": r["amount"],
                    "reason": reason,
                })

    tx_anomalies.sort(key=lambda a: abs(a["amount"]), reverse=True)

    # Category month-over-month spikes (latest month vs prior months avg)
    category_spikes: List[Dict[str, Any]] = []
    if len(sorted_months) >= 2:
        latest = sorted_months[-1]
        priors = [m for m in sorted_months[:-1] if m in complete]
        for cat, m_map in monthly_cat_spend.items():
            latest_val = m_map.get(latest, 0.0)
            prior_vals = [m_map.get(pm, 0.0) for pm in priors]
            prior_avg = statistics.mean(prior_vals) if prior_vals else 0.0
            if prior_avg >= 25.0 and (latest_val - prior_avg) >= 50.0:
                pct_above = ((latest_val - prior_avg) / prior_avg) * 100.0
                if pct_above >= 30.0:
                    category_spikes.append({
                        "category": cat,
                        "month": latest,
                        "amount": round(latest_val, 2),
                        "prior_avg": round(prior_avg, 2),
                        "delta": round(latest_val - prior_avg, 2),
                        "pct_above_avg": round(pct_above, 1),
                    })
        category_spikes.sort(key=lambda s: s["delta"], reverse=True)

    return tx_anomalies, category_spikes, anomaly_reasons


def _build_debt_planner_mapping(
    transactions: List[Dict[str, Any]],
    eff_months: float,
) -> Dict[str, Any]:
    """Map categorized transactions to Debt-Payoff-Planner.xlsx Budget & Plan cells."""
    income_buckets = {"B5": 0.0, "B6": 0.0, "B7": 0.0}
    living_buckets = {
        "B11": 0.0, "B12": 0.0, "B13": 0.0, "B14": 0.0,
        "B15": 0.0, "B16": 0.0, "B17": 0.0, "B18": 0.0,
        "B19": 0.0, "B20": 0.0, "B21": 0.0, "B22": 0.0,
    }
    debt_loans_total = 0.0
    debt_payments_agg: Dict[Tuple[str, str], Dict[str, Any]] = {}
    cc_payment_outflows = 0
    cc_payment_inflows = 0
    payroll_dates_by_month: Dict[str, List[date]] = defaultdict(list)

    for t in transactions:
        amt = t["amount"]
        cat = t["category"]
        sub = t["subcategory"]
        ct = t["cost_type"]

        if ct == "income":
            if sub == "Salary & Payroll":
                income_buckets["B5"] += amt
                if amt > 0:
                    payroll_dates_by_month[t["date"][:7]].append(date.fromisoformat(t["date"]))
            elif sub == "Freelance & Business":
                income_buckets["B6"] += amt
            else:
                income_buckets["B7"] += amt
        elif ct in SPEND_COST_TYPES:
            spend = -amt
            if cat == "Debt & Loans":
                debt_loans_total += spend
                if amt < 0:
                    key = (t["merchant"], sub)
                    entry = debt_payments_agg.setdefault(
                        key, {"merchant": t["merchant"], "subcategory": sub, "total_paid": 0.0, "count": 0}
                    )
                    entry["total_paid"] += abs(amt)
                    entry["count"] += 1
            elif cat == "Housing" and sub == "Rent & Mortgage":
                living_buckets["B11"] += spend
            elif cat == "Utilities" and sub == "Internet & Phone":
                living_buckets["B13"] += spend
            elif cat == "Utilities":
                living_buckets["B12"] += spend
            elif cat == "Groceries":
                living_buckets["B14"] += spend
            elif cat == "Transportation" and sub != "Auto Maintenance":
                living_buckets["B15"] += spend
            elif cat == "Insurance" and sub != "Health Insurance":
                living_buckets["B16"] += spend
            elif (cat == "Insurance" and sub == "Health Insurance") or cat == "Healthcare":
                living_buckets["B17"] += spend
            elif cat == "Education & Childcare" and sub == "Childcare & Tuition":
                living_buckets["B18"] += spend
            elif cat == "Subscriptions & Software" or (cat == "Personal Care & Fitness" and sub == "Gym & Fitness"):
                living_buckets["B19"] += spend
            elif cat in ("Dining & Coffee", "Entertainment", "Travel"):
                living_buckets["B20"] += spend
            elif cat == "Gifts & Donations":
                living_buckets["B22"] += spend
            else:
                living_buckets["B21"] += spend
        elif ct == "transfer" and sub == "Credit Card Payment":
            if amt < 0:
                cc_payment_outflows += 1
                key = (t["merchant"], sub)
                entry = debt_payments_agg.setdefault(
                    key, {"merchant": t["merchant"], "subcategory": sub, "total_paid": 0.0, "count": 0}
                )
                entry["total_paid"] += abs(amt)
                entry["count"] += 1
            elif amt > 0:
                cc_payment_inflows += 1

    b5 = round(income_buckets["B5"] / eff_months, 2)
    b6 = round(income_buckets["B6"] / eff_months, 2)
    b7 = round(income_buckets["B7"] / eff_months, 2)
    b8 = round(b5 + b6 + b7, 2)

    income_rows = [
        {"cell": "B5", "label": "Paycheck(s)", "monthly_amount": b5},
        {"cell": "B6", "label": "Side income", "monthly_amount": b6},
        {"cell": "B7", "label": "Other income", "monthly_amount": b7},
    ]

    living_specs = [
        ("B11", "Rent or mortgage"),
        ("B12", "Utilities"),
        ("B13", "Phone and internet"),
        ("B14", "Groceries"),
        ("B15", "Gas, parking or transit"),
        ("B16", "Auto & other insurance"),
        ("B17", "Health insurance and medical"),
        ("B18", "Childcare"),
        ("B19", "Subscriptions and memberships"),
        ("B20", "Eating out and fun"),
        ("B21", "Other (personal, household, pets)"),
        ("B22", "Yearly costs ÷ 12"),
    ]
    living_cost_rows = [
        {"cell": cell, "label": label, "monthly_amount": round(living_buckets[cell] / eff_months, 2)}
        for cell, label in living_specs
    ]
    b24 = round(sum(r["monthly_amount"] for r in living_cost_rows), 2)
    b26 = round(b8 - b24, 2)
    debt_loans_monthly = round(debt_loans_total / eff_months, 2)

    detected_debt_payments = sorted(
        [
            {
                "merchant": v["merchant"],
                "subcategory": v["subcategory"],
                "total_paid": round(v["total_paid"], 2),
                "monthly_avg": round(v["total_paid"] / eff_months, 2),
                "count": v["count"],
            }
            for v in debt_payments_agg.values()
        ],
        key=lambda x: x["total_paid"],
        reverse=True,
    )

    warnings: List[str] = []
    accounts = {t["account"] for t in transactions}
    if cc_payment_outflows > 0 and cc_payment_inflows == 0 and len(accounts) == 1:
        warnings.append(
            "Detected credit card payment outflows on a single checking statement without matching credit card "
            "statements; include your credit card CSV/PDFs so card purchases are counted in Budget living costs."
        )
    for mo, dts in sorted(payroll_dates_by_month.items()):
        if len(dts) >= 3:
            dts_sorted = sorted(dts)
            gaps = [(dts_sorted[i] - dts_sorted[i - 1]).days for i in range(1, len(dts_sorted))]
            if all(12 <= g <= 16 for g in gaps):
                warnings.append(
                    f"Month {mo} has {len(dts)} bi-weekly paychecks; Budget!C5 recommends using "
                    "one paycheck × 26 ÷ 12 for a steady monthly baseline."
                )

    return {
        "months_divisor": eff_months,
        "income_rows": income_rows,
        "total_monthly_income_B8": b8,
        "living_cost_rows": living_cost_rows,
        "total_living_costs_B24": b24,
        "left_for_debt_B26": b26,
        "debt_and_loans_monthly_total": debt_loans_monthly,
        "detected_debt_payments": detected_debt_payments,
        "warnings": warnings,
    }


def analyze_transactions(
    transactions: List[Dict[str, Any]],
    parse_info: Dict[str, Any],
    currency: str = "USD",
    debt_planner: bool = False,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Compute full metrics dict and stamp `is_recurring` / `is_anomaly` onto transactions."""
    if not transactions:
        raise ValueError("No transactions available to analyze.")

    dates = [date.fromisoformat(t["date"]) for t in transactions]
    start_dt, end_dt = min(dates), max(dates)
    days = (end_dt - start_dt).days + 1
    sorted_months = sorted({t["date"][:7] for t in transactions})
    eff_months = _compute_effective_months(start_dt, end_dt, sorted_months)
    months_count: Any = int(eff_months) if float(eff_months).is_integer() else eff_months

    account_end: Dict[str, date] = {}
    for t in transactions:
        d = date.fromisoformat(t["date"])
        account_end[t["account"]] = max(d, account_end.get(t["account"], d))

    income_txns = [t for t in transactions if t["cost_type"] == "income"]
    spend_txns = [t for t in transactions if t["cost_type"] in SPEND_COST_TYPES]
    transfer_txns = [t for t in transactions if t["cost_type"] == "transfer"]
    review_txns = [t for t in transactions if t["cost_type"] == "review"]
    review_in = round(sum(t["amount"] for t in review_txns if t["amount"] > 0), 2)
    review_out = round(sum(-t["amount"] for t in review_txns if t["amount"] < 0), 2)

    total_income = round(sum(t["amount"] for t in income_txns), 2)
    gross_spend = round(sum(abs(t["amount"]) for t in spend_txns if t["amount"] < 0), 2)
    refunds_total = round(sum(t["amount"] for t in spend_txns if t["amount"] > 0), 2)
    net_spend = round(gross_spend - refunds_total, 2)
    net_cashflow = round(total_income - net_spend, 2)
    savings_rate = round((net_cashflow / total_income) * 100.0, 1) if total_income > 0 else None

    # A savings rate that leaves out a card's purchases is worse than none.
    coverage = _card_coverage(transactions)
    notes: List[str] = list(parse_info.get("warnings", [])) + coverage_notes(transactions) + loan_notes(transactions)
    proof = verification_summary(
        transactions, parse_info.get("files_processed", []), parse_info.get("conflicting_statements", 0))
    contradicted = bool(proof["files_mismatched"] or proof["conflicting_statements"])
    savings_status, savings_note = "ok", ""
    if total_income <= 0:
        savings_status, savings_note = "unavailable", "No income in these statements."
    elif coverage["missing_card"]["total"] + coverage["unexplained"]["total"] > 0.05 * total_income:
        savings_status, savings_rate = "withheld", None
        savings_note = (
            "Withheld: a card's purchases are probably missing." if coverage["missing_card"]["count"]
            else "Withheld: some card payments could not be matched.")
    elif contradicted:
        savings_status, savings_note = "provisional", "Provisional: balances do not match."
    elif review_in + review_out > 0.05 * total_income:
        savings_status, savings_note = "provisional", "Provisional: some money movements need review."
    if coverage["missing_card"]["count"]:
        g = coverage["missing_card"]
        notes.append(
            f"{g['count']} card payment(s) totaling {g['total']:,.2f} went to {' and '.join(coverage['missing_issuers'])}, "
            "which is not in these files. Purchases on that card are probably missing from Spending."
        )
    if coverage["unexplained"]["count"]:
        g = coverage["unexplained"]
        notes.append(
            f"{g['count']} card payment(s) totaling {g['total']:,.2f} could not be matched to a card. The card may be missing, "
            "or the payment may have been returned or posted late."
        )
    if coverage["timing"]["count"]:
        g = coverage["timing"]
        notes.append(
            f"{g['count']} card payment(s) totaling {g['total']:,.2f} fall at the start or end of the data, "
            "so the card's side may be in another period."
        )
    if review_txns:
        notes.append(
            f"{len(review_txns)} transaction(s) are in Needs Review ({review_in:,.2f} in, {review_out:,.2f} out). "
            "They are in neither Income nor Spending."
        )
    # Headline numbers that would mislead are named here, and the report leaves them out.
    withheld: List[str] = []
    if savings_status == "withheld":
        withheld += ["net_cashflow", "savings_rate"]
    if review_in > 0.25 * (total_income + review_in):
        withheld += ["total_income", "net_cashflow", "savings_rate"]
        savings_rate = None
        savings_status, savings_note = "withheld", "Withheld: too much money in is unidentified."
    if review_out > 0.25 * (net_spend + review_out):
        withheld += ["net_spend", "net_cashflow", "savings_rate"]
        savings_rate = None
        savings_status, savings_note = "withheld", "Withheld: too much money out is unidentified."
    withheld = sorted(set(withheld))

    people = [t for t in spend_txns if t["subcategory"] == "Peer-to-Peer or Wire" and t["amount"] < 0]
    if people:
        notes.append(
            f"{len(people)} payment(s) to people by Zelle, Venmo or wire, {sum(-t['amount'] for t in people):,.2f} in total, "
            "are counted as uncategorized spending. Confirm what they were for."
        )
    skipped = sum(f.get("rows_skipped", 0) for f in parse_info.get("files_processed", []))
    if skipped:
        notes.append(f"{skipped} row(s) could not be read. See import_exceptions.json.")

    avg_daily_spend = round(net_spend / max(days, 1), 2)
    avg_monthly_spend = round(net_spend / eff_months, 2)
    avg_monthly_income = round(total_income / eff_months, 2)

    # Cost type split (net spend per cost_type)
    cost_split = {"fixed": 0.0, "variable": 0.0, "discretionary": 0.0}
    for t in spend_txns:
        ct = t["cost_type"]
        cost_split[ct] = round(cost_split[ct] - t["amount"], 2)

    # Monthly trends & monthly per-category spend
    monthly_inc: Dict[str, float] = defaultdict(float)
    monthly_spend: Dict[str, float] = defaultdict(float)
    monthly_count: Dict[str, int] = defaultdict(int)
    monthly_cat_spend: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))

    for t in transactions:
        mo = t["date"][:7]
        monthly_count[mo] += 1
        if t["cost_type"] == "income":
            monthly_inc[mo] += t["amount"]
        elif t["cost_type"] in SPEND_COST_TYPES:
            monthly_spend[mo] += -t["amount"]
            monthly_cat_spend[t["category"]][mo] += -t["amount"]

    monthly_trends: List[Dict[str, Any]] = []
    for mo in sorted_months:
        inc_m = round(monthly_inc[mo], 2)
        sp_m = round(monthly_spend[mo], 2)
        net_m = round(inc_m - sp_m, 2)
        sr_m = round((net_m / inc_m) * 100.0, 1) if inc_m > 0 and savings_status != "withheld" else None
        monthly_trends.append({
            "month": mo,
            "income": inc_m,
            "net_spend": sp_m,
            "net_cashflow": net_m,
            "savings_rate_pct": sr_m,
            "tx_count": monthly_count[mo],
        })

    # Category & subcategory rollups
    cat_agg: Dict[str, Dict[str, Any]] = {}
    for t in spend_txns:
        cat = t["category"]
        if cat not in cat_agg:
            cat_agg[cat] = {
                "category": cat,
                "cost_type": t["cost_type"],
                "gross_spend": 0.0,
                "refunds": 0.0,
                "net_spend": 0.0,
                "count": 0,
                "sub_map": defaultdict(lambda: {"net_spend": 0.0, "count": 0}),
            }
        entry = cat_agg[cat]
        if t["amount"] < 0:
            entry["gross_spend"] += abs(t["amount"])
            entry["count"] += 1
        else:
            entry["refunds"] += t["amount"]
        entry["net_spend"] += -t["amount"]
        sub = entry["sub_map"][t["subcategory"]]
        sub["net_spend"] += -t["amount"]
        if t["amount"] < 0:
            sub["count"] += 1

    categories: List[Dict[str, Any]] = []
    # A partial month always looks like a drop, so only full months are compared.
    complete = complete_months(transactions)
    full = [m for m in sorted_months if m in complete]
    prev_mo, latest_mo = full[-2:] if len(full) >= 2 else (None, None)

    for cat, d in cat_agg.items():
        ns = round(d["net_spend"], 2)
        share = round((ns / net_spend) * 100.0, 1) if net_spend > 0 else 0.0
        avg_ticket = round(d["gross_spend"] / d["count"], 2) if d["count"] > 0 else 0.0
        mom_delta = None
        mom_pct = None
        if latest_mo and prev_mo:
            cur_v = monthly_cat_spend[cat].get(latest_mo, 0.0)
            prv_v = monthly_cat_spend[cat].get(prev_mo, 0.0)
            mom_delta = round(cur_v - prv_v, 2)
            mom_pct = round(((cur_v - prv_v) / prv_v) * 100.0, 1) if prv_v > 0 else None

        subs = [
            {
                "subcategory": sk,
                "net_spend": round(sv["net_spend"], 2),
                "monthly_avg": round(sv["net_spend"] / eff_months, 2),
                "count": sv["count"],
            }
            for sk, sv in sorted(d["sub_map"].items(), key=lambda kv: kv[1]["net_spend"], reverse=True)
        ]
        categories.append({
            "category": cat,
            "cost_type": d["cost_type"],
            "gross_spend": round(d["gross_spend"], 2),
            "refunds": round(d["refunds"], 2),
            "net_spend": ns,
            "monthly_avg": round(ns / eff_months, 2),
            "count": d["count"],
            "avg_ticket": avg_ticket,
            "share_pct": share,
            "mom_delta": mom_delta,
            "mom_delta_pct": mom_pct,
            "subcategories": subs,
        })
    categories.sort(key=lambda c: c["net_spend"], reverse=True)

    # Recurring & anomalies
    recurring_charges, recurring_ids = _detect_recurring(spend_txns, account_end)
    active_charges = [r for r in recurring_charges if r["active"]]
    recurring_monthly_total = round(sum(r["monthly_estimate"] for r in active_charges), 2)
    recurring_annual_total = round(sum(r["annual_estimate"] for r in active_charges), 2)

    tx_anomalies, cat_spikes, anomaly_reasons = _detect_anomalies(
        spend_txns, avg_monthly_spend, monthly_cat_spend, sorted_months, complete
    )

    # Stamp flags onto transactions
    flagged_txns: List[Dict[str, Any]] = []
    for t in transactions:
        copy = dict(t)
        copy["is_recurring"] = t["tx_id"] in recurring_ids
        copy["is_anomaly"] = t["tx_id"] in anomaly_reasons
        copy["anomaly_reason"] = anomaly_reasons.get(t["tx_id"], "")
        flagged_txns.append(copy)

    # Top merchants & habits
    merch_spend: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"merchant": "", "category": "", "net_spend": 0.0, "count": 0})
    weekday_spend = 0.0
    weekend_spend = 0.0
    small_count = 0
    small_total = 0.0

    for t in spend_txns:
        ms = merch_spend[t["merchant"]]
        ms["merchant"] = t["merchant"]
        by_cat = ms.setdefault("by_category", defaultdict(float))
        by_cat[t["category"]] += abs(t["amount"])
        ms["category"] = max(by_cat, key=by_cat.get)
        ms["net_spend"] += -t["amount"]
        if t["amount"] < 0:
            ms["count"] += 1
            wd = date.fromisoformat(t["date"]).weekday()
            if wd >= 5:
                weekend_spend += abs(t["amount"])
            else:
                weekday_spend += abs(t["amount"])
            if t["cost_type"] == "discretionary" and abs(t["amount"]) < 15.0:
                small_count += 1
                small_total += abs(t["amount"])

    top_by_spend = sorted(
        [{"merchant": v["merchant"], "category": v["category"], "net_spend": round(v["net_spend"], 2), "count": v["count"]}
         for v in merch_spend.values() if v["net_spend"] > 0],
        key=lambda x: x["net_spend"],
        reverse=True,
    )[:15]
    top_by_freq = sorted(
        [{"merchant": v["merchant"], "category": v["category"], "net_spend": round(v["net_spend"], 2), "count": v["count"]}
         for v in merch_spend.values() if v["count"] > 0],
        key=lambda x: (x["count"], x["net_spend"]),
        reverse=True,
    )[:10]
    top5_share = round((sum(x["net_spend"] for x in top_by_spend[:5]) / net_spend) * 100.0, 1) if net_spend > 0 else 0.0

    # Data quality
    uncat_txns = [t for t in spend_txns if t["category"] == "Uncategorized"]
    uncat_spend = round(sum(-t["amount"] for t in uncat_txns), 2)
    uncat_pct = round((max(uncat_spend, 0.0) / net_spend) * 100.0, 1) if net_spend > 0 else 0.0

    metrics = {
        "currency": currency,
        "period": {
            "start_date": start_dt.isoformat(),
            "end_date": end_dt.isoformat(),
            "days": days,
            "months_count": months_count,
            "calendar_months": len(sorted_months),
            "months": sorted_months,
        },
        "summary": {
            "total_income": total_income,
            "gross_spend": gross_spend,
            "refunds_total": refunds_total,
            "net_spend": net_spend,
            "net_cashflow": net_cashflow,
            "savings_rate_pct": savings_rate,
            "withheld": withheld,
            "savings_rate_status": savings_status,
            "savings_rate_note": savings_note,
            "avg_daily_spend": avg_daily_spend,
            "avg_monthly_spend": avg_monthly_spend,
            "avg_monthly_income": avg_monthly_income,
        },
        "cost_type_breakdown": cost_split,
        "categories": categories,
        "monthly_trends": monthly_trends,
        "recurring_summary": {
            "count": len(active_charges),
            "possibly_ended_count": len(recurring_charges) - len(active_charges),
            "monthly_total": recurring_monthly_total,
            "annual_total": recurring_annual_total,
        },
        "recurring_charges": recurring_charges,
        "anomalies": {
            "transactions": tx_anomalies,
            "category_spikes": cat_spikes,
        },
        "top_merchants_by_spend": top_by_spend,
        "top_merchants_by_frequency": top_by_freq,
        "merchant_concentration_top5_pct": top5_share,
        "habits": {
            "weekday_spend": round(weekday_spend, 2),
            "weekend_spend": round(weekend_spend, 2),
            "small_purchases_count": small_count,
            "small_purchases_total": round(small_total, 2),
        },
        "data_quality": {
            "accounts": sorted({t["account"] for t in transactions}),
            "rows_skipped": sum(f.get("rows_skipped", 0) for f in parse_info.get("files_processed", [])),
            "total_rows_raw": parse_info.get("total_rows_raw", len(transactions)),
            "total_rows_kept": len(transactions),
            "duplicates_removed": parse_info.get("duplicates_removed", 0),
            "transfers_excluded": len(transfer_txns),
            "paired_transfer_sets": parse_info.get("paired_transfer_sets", 0),
            "uncategorized_count": len(uncat_txns),
            "uncategorized_spend": uncat_spend,
            "uncategorized_spend_pct": uncat_pct,
        },
        "reconciliation": proof,
        "review_notes": notes,
        "possible_annual": _possible_annual(spend_txns, recurring_ids),
        "month_comparison": {"from": prev_mo, "to": latest_mo},
        "flow_differs_from_export": _disagreements(transactions, "flow_differs_from_export"),
        "category_differs_from_export": _disagreements(transactions, "category_differs_from_export"),
        "needs_review": {"count": len(review_txns), "money_in": review_in, "money_out": review_out},
        "card_coverage": coverage,
    }
    check_control_totals(transactions, metrics)
    _set_aside_withheld(metrics)
    for month in metrics["monthly_trends"]:
        month["partial"] = month["month"] not in complete
    if debt_planner:
        planner = _build_debt_planner_mapping(transactions, eff_months)
        if "net_cashflow" in withheld:
            planner["left_for_debt_B26"] = None
            planner["warnings"].append(
                "Left for debt is withheld because some income or spending is missing. Do not enter these costs as final."
            )
        metrics["debt_payoff_planner"] = planner
    return metrics, flagged_txns
