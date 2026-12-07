#!/usr/bin/env python3
"""Render report.md, dashboard.html (zero-CDN offline), and categorized_transactions.csv.

Zero external dependencies (Python 3.9+ standard library only).
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, List

CURRENCY_SYMBOLS = {
    "USD": "$",
    "GBP": "£",
    "EUR": "€",
    "CAD": "C$",
    "AUD": "A$",
    "JPY": "¥",
    "CHF": "CHF ",
}


def _money(val: float, currency: str, signed: bool = False) -> str:
    sym = CURRENCY_SYMBOLS.get(currency.upper(), f"{currency.upper()} ")
    sign = "-" if val < 0 else ("+" if signed and val > 0 else "")
    return f"{sign}{sym}{abs(val):,.2f}"


def _md(val: Any) -> str:
    return str(val or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _csv_safe(val: Any) -> Any:
    if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + val
    return val


def render_markdown_report(metrics: Dict[str, Any], out_path: Path) -> None:
    cur = metrics["currency"]
    p = metrics["period"]
    s = metrics["summary"]
    dq = metrics["data_quality"]
    ct = metrics["cost_type_breakdown"]
    rec_sum = metrics["recurring_summary"]
    habits = metrics["habits"]

    lines: List[str] = []
    lines.append("# Bank Statement Insights Report")
    lines.append("")
    lines.append(
        f"**Period:** {p['start_date']} to {p['end_date']} ({p['days']} days, {p['months_count']} month"
        f"{'' if p['months_count'] == 1 else 's'})  "
    )
    lines.append(f"**Accounts:** {_md(', '.join(dq['accounts']))}  ")
    lines.append(f"**Currency:** {cur}")
    lines.append("")

    # 1. Executive KPIs
    lines.append("## 1. Cashflow Summary")
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("| :--- | ---: |")
    lines.append(f"| Total Income | {_money(s['total_income'], cur)} |")
    lines.append(f"| Gross Spending | {_money(s['gross_spend'], cur)} |")
    if s["refunds_total"] > 0:
        lines.append(f"| Refunds & Credits | {_money(s['refunds_total'], cur)} |")
    lines.append(f"| **Net Spending** | **{_money(s['net_spend'], cur)}** |")
    lines.append(f"| **Net Cashflow** | **{_money(s['net_cashflow'], cur, signed=True)}** |")
    sr_str = f"{s['savings_rate_pct']:.1f}%" if s["savings_rate_pct"] is not None else "N/A (no income recorded)"
    lines.append(f"| Savings Rate | {sr_str} |")
    lines.append(f"| Average Daily Spend | {_money(s['avg_daily_spend'], cur)} |")
    lines.append(f"| Average Monthly Spend | {_money(s['avg_monthly_spend'], cur)} |")
    lines.append("")

    # 2. Needs vs Wants
    lines.append("## 2. Spending Structure (Fixed / Variable / Discretionary)")
    lines.append("")
    total_ct = max(ct["fixed"] + ct["variable"] + ct["discretionary"], 0.01)
    lines.append("| Cost Type | Net Spend | % of Spend |" + (" % of Income |" if s["total_income"] > 0 else ""))
    lines.append("| :--- | ---: | ---: |" + (" ---: |" if s["total_income"] > 0 else ""))
    for label, key in [("Fixed (Essential)", "fixed"), ("Variable (Essential)", "variable"), ("Discretionary (Wants)", "discretionary")]:
        v = ct[key]
        row = f"| {label} | {_money(v, cur)} | {(v / total_ct) * 100:.1f}% |"
        if s["total_income"] > 0:
            row += f" {(v / s['total_income']) * 100:.1f}% |"
        lines.append(row)
    lines.append("")

    # 3. Category Breakdown
    lines.append("## 3. Spending by Category")
    lines.append("")
    has_mom = len(metrics["monthly_trends"]) >= 2
    if has_mom:
        lines.append("| Category | Type | Net Spend | Share | Txns | Avg Ticket | MoM Change |")
        lines.append("| :--- | :--- | ---: | ---: | ---: | ---: | ---: |")
    else:
        lines.append("| Category | Type | Net Spend | Share | Txns | Avg Ticket |")
        lines.append("| :--- | :--- | ---: | ---: | ---: | ---: |")

    for c in metrics["categories"]:
        if c["net_spend"] == 0 and c["count"] == 0 and c["refunds"] == 0:
            continue
        base = (
            f"| {_md(c['category'])} | {_md(c['cost_type'])} | {_money(c['net_spend'], cur)} | "
            f"{c['share_pct']:.1f}% | {c['count']} | {_money(c['avg_ticket'], cur)} |"
        )
        if has_mom:
            if c["mom_delta"] is not None:
                pct_s = f" ({c['mom_delta_pct']:+.1f}%)" if c["mom_delta_pct"] is not None else ""
                base += f" {_money(c['mom_delta'], cur, signed=True)}{pct_s} |"
            else:
                base += " — |"
        lines.append(base)
    lines.append("")

    # 4. Monthly Trends
    if len(metrics["monthly_trends"]) >= 2:
        lines.append("## 4. Monthly Cashflow Trend")
        lines.append("")
        lines.append("| Month | Income | Net Spend | Net Cashflow | Savings Rate | Txns |")
        lines.append("| :--- | ---: | ---: | ---: | ---: | ---: |")
        for mo in metrics["monthly_trends"]:
            sr = f"{mo['savings_rate_pct']:.1f}%" if mo["savings_rate_pct"] is not None else "N/A"
            lines.append(
                f"| {mo['month']} | {_money(mo['income'], cur)} | {_money(mo['net_spend'], cur)} | "
                f"{_money(mo['net_cashflow'], cur, signed=True)} | {sr} | {mo['tx_count']} |"
            )
        lines.append("")

    # 5. Recurring & Subscriptions
    lines.append("## 5. Recurring Charges & Subscription Audit")
    lines.append("")
    if not metrics["recurring_charges"]:
        lines.append("No recurring charges detected yet (provide 2+ months of statements for cadence detection).")
    else:
        lines.append(
            f"Detected **{rec_sum['count']} recurring charges** totaling approximately "
            f"**{_money(rec_sum['monthly_total'], cur)}/month** (**{_money(rec_sum['annual_total'], cur)}/year**)."
        )
        lines.append("")
        lines.append("| Merchant | Category | Cadence | Avg Charge | Est. Annual | Notes |")
        lines.append("| :--- | :--- | :--- | ---: | ---: | :--- |")
        for r in metrics["recurring_charges"]:
            note = f"Price up +{r['price_increase_pct']:.1f}%" if r["price_increase_pct"] else f"Last: {r['last_date']}"
            lines.append(
                f"| {_md(r['merchant'])} | {_md(r['category'])} | {_md(r['cadence'])} | "
                f"{_money(r['avg_amount'], cur)} | {_money(r['annual_estimate'], cur)} | {_md(note)} |"
            )
    lines.append("")

    # 6. Anomalies & Spikes
    lines.append("## 6. Anomalies & Category Spikes")
    lines.append("")
    spikes = metrics["anomalies"]["category_spikes"]
    anom_txns = metrics["anomalies"]["transactions"]
    if not spikes and not anom_txns:
        lines.append("No major spending anomalies or month-over-month category spikes detected.")
    else:
        if spikes:
            lines.append("### Category Spikes")
            for sp in spikes:
                lines.append(
                    f"- **{_md(sp['category'])}** in {sp['month']}: {_money(sp['amount'], cur)} vs. "
                    f"{_money(sp['prior_avg'], cur)} prior average (+{sp['pct_above_avg']:.1f}%)."
                )
            lines.append("")
        if anom_txns:
            lines.append("### Outlier Transactions")
            lines.append("")
            lines.append("| Date | Merchant | Category | Amount | Reason |")
            lines.append("| :--- | :--- | :--- | ---: | :--- |")
            for a in anom_txns[:15]:
                lines.append(
                    f"| {a['date']} | {_md(a['merchant'])} | {_md(a['category'])} | "
                    f"{_money(a['amount'], cur, signed=True)} | {_md(a['reason'])} |"
                )
    lines.append("")

    # 7. Top Merchants & Habits
    lines.append("## 7. Top Merchants & Spending Habits")
    lines.append("")
    lines.append(
        f"- **Top 5 Merchant Concentration:** {metrics['merchant_concentration_top5_pct']:.1f}% of net spend."
    )
    lines.append(
        f"- **Weekday vs. Weekend Spend:** Weekday {_money(habits['weekday_spend'], cur)} · "
        f"Weekend {_money(habits['weekend_spend'], cur)}."
    )
    lines.append(
        f"- **Small Discretionary Purchases (< 15):** {habits['small_purchases_count']} transactions "
        f"totaling {_money(habits['small_purchases_total'], cur)}."
    )
    lines.append("")
    lines.append("| Top Merchant | Category | Net Spend | Visits |")
    lines.append("| :--- | :--- | ---: | ---: |")
    for tm in metrics["top_merchants_by_spend"][:10]:
        lines.append(f"| {_md(tm['merchant'])} | {_md(tm['category'])} | {_money(tm['net_spend'], cur)} | {tm['count']} |")
    lines.append("")

    # 8. Data Quality & Reconciliation
    lines.append("## 8. Data Quality & Reconciliation")
    lines.append("")
    lines.append(f"- Raw rows parsed: **{dq['total_rows_raw']}** · Kept after deduplication: **{dq['total_rows_kept']}** ({dq['duplicates_removed']} duplicates removed)")
    lines.append(f"- Internal transfers / CC payments excluded from spend & income: **{dq['transfers_excluded']}** ({dq['paired_transfer_sets']} cross-account matched pairs)")
    lines.append(f"- Uncategorized transactions: **{dq['uncategorized_count']}** ({dq['uncategorized_spend_pct']:.1f}% of net spend)")
    lines.append("")

    # 9. Debt Payoff Planner Mapping
    planner = metrics.get("debt_payoff_planner")
    if planner:
        lines.append("## 9. Debt Payoff Planner Mapping (Monthly)")
        lines.append("")
        lines.append(
            f"Monthly averages below normalize the statement period across **{planner['months_divisor']} month(s)** "
            "and exclude `Debt & Loans` from living costs so loans/cards are not double-counted against the `Plan` tab."
        )
        lines.append("")
        for w in planner.get("warnings", []):
            lines.append(f"> **Note:** {_md(w)}")
            lines.append("")
        lines.append("### `Budget` Tab Income & Living Costs")
        lines.append("")
        lines.append("| Cell | Line Item | Monthly Amount |")
        lines.append("| :--- | :--- | ---: |")
        for row in planner["income_rows"]:
            lines.append(f"| {row['cell']} | {_md(row['label'])} | {_money(row['monthly_amount'], cur)} |")
        lines.append(f"| **B8** | **Total monthly income** | **{_money(planner['total_monthly_income_B8'], cur)}** |")
        for row in planner["living_cost_rows"]:
            lines.append(f"| {row['cell']} | {_md(row['label'])} | {_money(row['monthly_amount'], cur)} |")
        lines.append(f"| **B24** | **Total living costs** | **{_money(planner['total_living_costs_B24'], cur)}** |")
        lines.append(f"| **B26** | **Left for debt each month** | **{_money(planner['left_for_debt_B26'], cur, signed=True)}** |")
        lines.append("")
        if planner.get("detected_debt_payments"):
            lines.append("### Detected Debt & Card Payments (`Plan` Tab Reference)")
            lines.append("")
            lines.append("| Merchant | Type | Monthly Avg | Total Paid | Payments |")
            lines.append("| :--- | :--- | ---: | ---: | ---: |")
            for dp in planner["detected_debt_payments"]:
                lines.append(
                    f"| {_md(dp['merchant'])} | {_md(dp['subcategory'])} | {_money(dp['monthly_avg'], cur)} | "
                    f"{_money(dp['total_paid'], cur)} | {dp['count']} |"
                )
            lines.append("")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")


def render_categorized_csv(transactions: List[Dict[str, Any]], out_path: Path) -> None:
    fieldnames = [
        "date",
        "account",
        "merchant",
        "description",
        "amount",
        "tx_type",
        "category",
        "subcategory",
        "cost_type",
        "is_recurring",
        "is_anomaly",
        "anomaly_reason",
        "rule_source",
        "source_file",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for tx in transactions:
            safe_row = {
                k: (_csv_safe(tx.get(k)) if k != "amount" else tx.get(k))
                for k in fieldnames
            }
            writer.writerow(safe_row)


def render_html_dashboard(
    metrics: Dict[str, Any],
    transactions: List[Dict[str, Any]],
    template_path: Path,
    out_path: Path,
) -> None:
    template = template_path.read_text(encoding="utf-8")
    payload = {
        "metrics": metrics,
        "transactions": [
            {
                "date": t["date"],
                "account": t["account"],
                "merchant": t["merchant"],
                "description": t["description"],
                "amount": t["amount"],
                "tx_type": t["tx_type"],
                "category": t["category"],
                "subcategory": t["subcategory"],
                "cost_type": t["cost_type"],
                "is_recurring": bool(t.get("is_recurring", False)),
                "is_anomaly": bool(t.get("is_anomaly", False)),
            }
            for t in transactions
        ],
    }
    # Escape </script> safely when embedding JSON inside a <script> tag
    safe_json = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")
    html = template.replace("__DASHBOARD_DATA__", safe_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
