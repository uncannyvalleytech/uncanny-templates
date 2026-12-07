#!/usr/bin/env python3
"""Deterministic financial metrics engine for categorized bank transactions.

Zero external dependencies (Python 3.9+ standard library only).
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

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


def _detect_recurring(spend_txns: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], set]:
    by_merchant: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for tx in spend_txns:
        if tx["amount"] < 0:
            by_merchant[tx["merchant"]].append(tx)

    recurring_list: List[Dict[str, Any]] = []
    recurring_merchants = set()

    for merchant, rows in by_merchant.items():
        rows_sorted = sorted(rows, key=lambda r: r["date"])
        dates = [date.fromisoformat(r["date"]) for r in rows_sorted]
        unique_dates = sorted(set(dates))
        if len(unique_dates) < 2:
            continue

        gaps = [(unique_dates[i] - unique_dates[i - 1]).days for i in range(1, len(unique_dates))]
        if max(gaps) < 5:
            continue

        amounts = [abs(r["amount"]) for r in rows_sorted]
        avg_amt = statistics.mean(amounts)
        min_amt, max_amt = min(amounts), max(amounts)
        ratio = max_amt / min_amt if min_amt > 0 else 999.0
        cv = (statistics.pstdev(amounts) / avg_amt) if (len(amounts) > 1 and avg_amt > 0) else 0.0

        cadence_info = _detect_cadence(gaps)
        cat = rows_sorted[-1]["category"]
        sub = rows_sorted[-1]["subcategory"]
        is_hint_cat = (cat in RECURRING_HINT_CATEGORIES) or (sub in RECURRING_HINT_SUBCATEGORIES)

        is_recurring = False
        if cadence_info is not None and (ratio <= 1.35 or cv <= 0.25 or is_hint_cat):
            is_recurring = True
        elif is_hint_cat and len(unique_dates) >= 2 and min(gaps) >= 14:
            med_gap = statistics.median(gaps)
            if 18 <= med_gap <= 45:
                cadence_info = ("monthly", 1.0)
            else:
                cadence_info = ("irregular", round(30.4375 / med_gap, 4))
            is_recurring = True

        if (
            is_recurring
            and cadence_info is not None
            and not is_hint_cat
            and cat in EVERYDAY_VARIABLE_CATEGORIES
            and cadence_info[0] in ("weekly", "bi-weekly")
            and max_amt != min_amt
        ):
            is_recurring = False

        if not is_recurring or cadence_info is None:
            continue

        cadence_name, mult = cadence_info
        first_amt = amounts[0]
        last_amt = amounts[-1]
        price_inc_pct = None
        if first_amt > 0 and (last_amt - first_amt) >= 1.0 and ((last_amt - first_amt) / first_amt) > 0.05:
            price_inc_pct = round(((last_amt - first_amt) / first_amt) * 100.0, 1)

        monthly_est = round(last_amt * mult, 2)
        annual_est = round(monthly_est * 12.0, 2)
        recurring_merchants.add(merchant)
        recurring_list.append({
            "merchant": merchant,
            "category": cat,
            "subcategory": sub,
            "cadence": cadence_name,
            "count": len(rows_sorted),
            "avg_amount": round(avg_amt, 2),
            "first_amount": round(first_amt, 2),
            "last_amount": round(last_amt, 2),
            "monthly_estimate": monthly_est,
            "annual_estimate": annual_est,
            "last_date": rows_sorted[-1]["date"],
            "price_increase_pct": price_inc_pct,
        })

    recurring_list.sort(key=lambda r: r["annual_estimate"], reverse=True)
    return recurring_list, recurring_merchants


def _detect_anomalies(
    spend_txns: List[Dict[str, Any]],
    avg_monthly_spend: float,
    monthly_cat_spend: Dict[str, Dict[str, float]],
    sorted_months: List[str],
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
        priors = sorted_months[:-1]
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

    income_txns = [t for t in transactions if t["cost_type"] == "income"]
    spend_txns = [t for t in transactions if t["cost_type"] in SPEND_COST_TYPES]
    transfer_txns = [t for t in transactions if t["cost_type"] == "transfer"]

    total_income = round(sum(t["amount"] for t in income_txns), 2)
    gross_spend = round(sum(abs(t["amount"]) for t in spend_txns if t["amount"] < 0), 2)
    refunds_total = round(sum(t["amount"] for t in spend_txns if t["amount"] > 0), 2)
    net_spend = round(gross_spend - refunds_total, 2)
    net_cashflow = round(total_income - net_spend, 2)
    savings_rate = round((net_cashflow / total_income) * 100.0, 1) if total_income > 0 else None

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
        sr_m = round((net_m / inc_m) * 100.0, 1) if inc_m > 0 else None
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
    latest_mo = sorted_months[-1] if len(sorted_months) >= 2 else None
    prev_mo = sorted_months[-2] if len(sorted_months) >= 2 else None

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
    recurring_charges, recurring_merchants = _detect_recurring(spend_txns)
    recurring_monthly_total = round(sum(r["monthly_estimate"] for r in recurring_charges), 2)
    recurring_annual_total = round(sum(r["annual_estimate"] for r in recurring_charges), 2)

    tx_anomalies, cat_spikes, anomaly_reasons = _detect_anomalies(
        spend_txns, avg_monthly_spend, monthly_cat_spend, sorted_months
    )

    # Stamp flags onto transactions
    flagged_txns: List[Dict[str, Any]] = []
    for t in transactions:
        copy = dict(t)
        copy["is_recurring"] = (t["merchant"] in recurring_merchants) and (t["cost_type"] in SPEND_COST_TYPES) and (t["amount"] < 0)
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
        ms["category"] = t["category"]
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

    debt_planner = _build_debt_planner_mapping(transactions, eff_months)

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
            "avg_daily_spend": avg_daily_spend,
            "avg_monthly_spend": avg_monthly_spend,
            "avg_monthly_income": avg_monthly_income,
        },
        "cost_type_breakdown": cost_split,
        "categories": categories,
        "monthly_trends": monthly_trends,
        "recurring_summary": {
            "count": len(recurring_charges),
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
            "total_rows_raw": parse_info.get("total_rows_raw", len(transactions)),
            "total_rows_kept": len(transactions),
            "duplicates_removed": parse_info.get("duplicates_removed", 0),
            "transfers_excluded": len(transfer_txns),
            "paired_transfer_sets": parse_info.get("paired_transfer_sets", 0),
            "uncategorized_count": len(uncat_txns),
            "uncategorized_spend": uncat_spend,
            "uncategorized_spend_pct": uncat_pct,
        },
        "debt_payoff_planner": debt_planner,
    }
    return metrics, flagged_txns
