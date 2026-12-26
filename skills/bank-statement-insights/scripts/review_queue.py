#!/usr/bin/env python3
"""Build the list of classifications the user should confirm, each with a ready-made rule."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from categorize import SOURCE_CATEGORIES, _applies

DEFAULT_RULES = Path(__file__).resolve().parents[1] / "assets" / "default_rules.json"
MAX_ITEMS = 40


def category_options() -> List[Dict[str, str]]:
    """Every category and subcategory of the taxonomy, with its cost type."""
    found: Dict[Tuple[str, str], str] = {("Transfers", "Internal Transfer"): "transfer"}
    for r in json.loads(DEFAULT_RULES.read_text(encoding="utf-8"))["rules"]:
        found.setdefault((r["category"], r["subcategory"]), r["cost_type"])
    for cat, sub, cost in SOURCE_CATEGORIES.values():
        found.setdefault((cat, sub), cost)
    return [{"category": c, "subcategory": s, "cost_type": t} for (c, s), t in sorted(found.items())]


def _reason(t: Dict[str, Any]) -> Optional[Tuple[int, str]]:
    if t["cost_type"] == "review":
        return 0, "Money in, source unknown" if t["amount"] > 0 else "Possible transfer, not confirmed"
    if t["category"] == "Uncategorized":
        return 1, "Payment to a person" if t["subcategory"].startswith("Peer") else "No category found"
    if t.get("rule_source") == "user_rule":
        return None
    if t.get("flow_differs_from_export") and not t.get("paired_transfer"):
        return 2, "Your export treats this differently"
    if t.get("category_differs_from_export"):
        return 3, "Your export uses another category"
    return None


def _pattern(t: Dict[str, Any]) -> str:
    """The stable part of the bank's wording: everything before the first reference number."""
    text = re.split(r"\s+(?=\S*(?:\d{3}|\d/\d|•|\*{4}))", t["description"].upper(), maxsplit=1)[0].strip()
    return text if len(re.sub(r"[^A-Z]", "", text)) >= 4 else (t.get("merchant_hint") or "").upper()


def build_review_queue(transactions: Sequence[Dict[str, Any]], possible_annual: Dict[str, Any]) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
    for t in transactions:
        why = _reason(t)
        if why:
            # Deposits share generic wording and people are paid for many things, so each amount is confirmed on its own.
            amount = t["amount"] if why[0] == 0 or t["subcategory"].startswith("Peer") else None
            groups.setdefault((why, _pattern(t), t["amount"] > 0, amount), []).append(t)
    yearly = {(c["date"], c["merchant"], c["amount"]) for c in possible_annual["charges"]}
    for t in transactions:
        if (t["date"], t["merchant"], t["amount"]) in yearly:
            groups.setdefault(((4, "May renew every year"), _pattern(t), False, t["amount"]), []).append(t)

    items = []
    for ((order, reason), pattern, money_in, amount), rows in groups.items():
        rule: Dict[str, Any] = {"pattern": pattern, "match_type": "word", "direction": "in" if money_in else "out"}
        if amount is not None:
            rule["amount_min"] = rule["amount_max"] = abs(amount)
        hits = [t for t in transactions if pattern and _applies(
            {**rule, "source": "user"}, t, (t["description"].upper(), (t.get("merchant_hint") or "").upper()))]
        if not all(any(h is r for h in hits) for r in rows):
            continue  # no dependable wording to build a rule from
        if len({h["merchant"] for h in hits}) > 1:
            continue  # the wording is shared, so a rule would change other merchants too
        first = rows[0]
        items.append({
            "order": order, "reason": reason, "merchant": first["merchant"], "sample": first["description"],
            "count": len(rows), "total": round(sum(t["amount"] for t in rows), 2), "applies_to": len(hits),
            "last_date": max(t["date"] for t in rows), "export_says": first.get("source_category", ""),
            "category": first["category"], "subcategory": first["subcategory"], "cost_type": first["cost_type"],
            "yearly": order == 4, "rule": rule,
        })
    items.sort(key=lambda i: (i["order"], -abs(i["total"]), i["merchant"]))
    return items[:MAX_ITEMS]
