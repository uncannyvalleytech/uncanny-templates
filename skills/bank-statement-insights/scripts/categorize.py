#!/usr/bin/env python3
"""Merchant normalizer, rule-based categorizer, and persistent rules manager.

Zero external dependencies (Python 3.9+ standard library only).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

VALID_COST_TYPES = {"income", "fixed", "variable", "discretionary", "transfer"}

PREFIX_NOISE_RE = re.compile(
    r"^(?:POS\s+DEBIT|POS\s+PURCHASE|DEBIT\s+CARD\s+PURCHASE|CHECKCARD|PURCHASE\s+AUTHORIZED\s+ON|"
    r"RECURRING\s+CARD\s+PURCHASE|ACH\s+DEBIT|ACH\s+CREDIT|ONLINE\s+PMT|SQ\s*\*|TST\*\s*|PAYPAL\s*\*|"
    r"SP\s+|DD\s*\*|UEP\*)\s*",
    re.IGNORECASE,
)
TRAILING_DOMAIN_RE = re.compile(r"\s+HELP\.UBER\.COM\b", re.IGNORECASE)
TRAILING_LOC_RE = re.compile(
    r"(?:\s+#\d+|\s+\d{3,}|(?:\s+(?:US|MKTP))*\s*\*(?=[A-Z0-9]*\d)[A-Z0-9]{3,}|\s+[A-Z]{2}\s*\d{5}(?:-\d{4})?)\s*$",
    re.IGNORECASE,
)
TRAILING_STATE_RE = re.compile(
    r"(?<!&)(?<!ROASTERY)(?<!BREWING)(?<!COFFEE)(?<!BAKING)(?<!SUPPLY)(?<!TRADING)"
    r"(?<!DRIVE)(?<!DINE)(?<!CHECK)(?<!OPT)(?<!LOG)"
    r"\s+(?:CA|NY|TX|FL|IL|WA|MA|CO|GA|NC|VA|PA|OH|NJ|AZ|OR|MN|MI|MD|TN|MO|WI|IN|UT|NV|CT|SC|AL|KY|LA|OK|IA|KS|AR|MS|NE|NM|ID|HI|NH|ME|RI|MT|DE|SD|ND|AK|VT|WY|DC)\s*$",
    re.IGNORECASE,
)
LEADING_DATE_RE = re.compile(r"^\d{2}/\d{2}\s+")


def _validate_cost_type(cost_type: Any, pattern: str = "") -> str:
    ct = str(cost_type or "").strip().lower()
    if ct not in VALID_COST_TYPES:
        raise ValueError(
            f"Invalid cost_type {cost_type!r} for rule {pattern!r}. "
            f"Expected one of: {', '.join(sorted(VALID_COST_TYPES))}."
        )
    return ct


def normalize_merchant(description: str) -> str:
    """Turn a raw bank descriptor into a clean, readable merchant key."""
    s = (description or "").strip()
    for _ in range(3):
        s_new = PREFIX_NOISE_RE.sub("", s).strip()
        s_new = LEADING_DATE_RE.sub("", s_new).strip()
        if s_new == s:
            break
        s = s_new
    s = TRAILING_DOMAIN_RE.sub("", s).strip()
    for _ in range(3):
        s_new = TRAILING_LOC_RE.sub("", s).strip()
        s_new = TRAILING_STATE_RE.sub("", s_new).strip()
        if s_new == s:
            break
        s = s_new
    s = re.sub(r"\s{2,}", " ", s).strip(" -*#/")
    if not s:
        s = (description or "Unknown").strip()
    # Keep short acronyms uppercase, otherwise title-case cleanly
    if len(s) <= 4:
        return s.upper()
    return s.title() if s.isupper() else s


def load_rules(default_rules_path: Path, user_rules_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Load default rules and merge user overrides (user rules get +1000 priority)."""
    rules: List[Dict[str, Any]] = []
    if default_rules_path.exists():
        data = json.loads(default_rules_path.read_text(encoding="utf-8"))
        for r in data.get("rules", []):
            entry = dict(r)
            entry["cost_type"] = _validate_cost_type(entry.get("cost_type"), str(entry.get("pattern", "")))
            entry["source"] = "default"
            entry["priority"] = int(entry.get("priority", 50))
            rules.append(entry)

    if user_rules_path and user_rules_path.exists():
        data = json.loads(user_rules_path.read_text(encoding="utf-8"))
        user_list = data.get("rules", data) if isinstance(data, dict) else data
        for r in user_list:
            entry = dict(r)
            entry["cost_type"] = _validate_cost_type(entry.get("cost_type"), str(entry.get("pattern", "")))
            entry["source"] = "user"
            entry["priority"] = int(entry.get("priority", 50)) + 1000
            rules.append(entry)

    rules.sort(key=lambda r: (-r["priority"], -len(str(r.get("pattern", "")))))
    return rules


def save_user_rules(user_rules_path: Path, new_rules: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge new merchant rules into the persistent user rules file."""
    existing: List[Dict[str, Any]] = []
    if user_rules_path.exists():
        data = json.loads(user_rules_path.read_text(encoding="utf-8"))
        existing = data.get("rules", data) if isinstance(data, dict) else list(data)

    by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r in existing:
        key = (str(r.get("pattern", "")).upper(), str(r.get("match_type", "contains")).lower())
        by_key[key] = dict(r)

    added = 0
    updated = 0
    for r in new_rules:
        pattern = str(r["pattern"]).strip()
        match_type = str(r.get("match_type", "contains")).lower()
        cost_type = _validate_cost_type(r.get("cost_type"), pattern)
        key = (pattern.upper(), match_type)
        clean_rule = {
            "pattern": pattern,
            "match_type": match_type,
            "category": r["category"],
            "subcategory": r.get("subcategory", r["category"]),
            "cost_type": cost_type,
            "priority": int(r.get("priority", 100)),
        }
        if key in by_key:
            updated += 1
        else:
            added += 1
        by_key[key] = clean_rule

    payload = {
        "version": 1,
        "description": "Persistent custom merchant categorization rules for bank-statement-insights.",
        "rules": list(by_key.values()),
    }
    user_rules_path.parent.mkdir(parents=True, exist_ok=True)
    user_rules_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return {"path": str(user_rules_path), "added": added, "updated": updated, "total_user_rules": len(by_key)}


def _matches(rule: Dict[str, Any], text_upper: str) -> bool:
    pat = str(rule.get("pattern", ""))
    if not pat:
        return False
    mtype = str(rule.get("match_type", "contains")).lower()
    if mtype == "regex":
        return re.search(pat, text_upper, re.IGNORECASE) is not None
    if mtype == "exact":
        return text_upper == pat.upper()
    return pat.upper() in text_upper


def categorize_transactions(
    transactions: List[Dict[str, Any]],
    rules: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Apply categorization rules and return (categorized_txns, uncategorized_summary)."""
    enriched: List[Dict[str, Any]] = []
    uncat_groups: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"merchant": "", "count": 0, "total_amount": 0.0, "sample_descriptions": []}
    )

    for tx in transactions:
        item = dict(tx)
        merchant = normalize_merchant(item["description"])
        item["merchant"] = merchant
        text_u = item["description"].upper()

        matched_rule: Optional[Dict[str, Any]] = None
        # Paired cross-account transfers are always Transfers unless overridden by a user rule
        for r in rules:
            if _matches(r, text_u):
                matched_rule = r
                break

        if matched_rule and matched_rule["source"] == "user":
            cat = matched_rule["category"]
            sub = matched_rule.get("subcategory", cat)
            ctype = matched_rule["cost_type"]
            src = "user_rule"
        elif item.get("paired_transfer") and (matched_rule is None or matched_rule["cost_type"] == "transfer"):
            cat = "Transfers"
            sub = "Internal Transfer"
            ctype = "transfer"
            src = "paired_transfer"
        elif matched_rule:
            cat = matched_rule["category"]
            sub = matched_rule.get("subcategory", cat)
            ctype = matched_rule["cost_type"]
            src = "default_rule"
        else:
            cat = "Uncategorized"
            sub = "Uncategorized"
            ctype = "income" if item["amount"] > 0 else "discretionary"
            src = "unmatched"

        # Determine semantic transaction type
        if ctype == "transfer":
            tx_type = "transfer"
        elif ctype == "income":
            tx_type = "income" if item["amount"] >= 0 else "spend"
        else:
            tx_type = "refund" if item["amount"] > 0 else "spend"

        item["category"] = cat
        item["subcategory"] = sub
        item["cost_type"] = ctype
        item["tx_type"] = tx_type
        item["rule_source"] = src
        enriched.append(item)

        if cat == "Uncategorized":
            grp = uncat_groups[merchant]
            grp["merchant"] = merchant
            grp["count"] += 1
            grp["total_amount"] = round(grp["total_amount"] + item["amount"], 2)
            if item["description"] not in grp["sample_descriptions"] and len(grp["sample_descriptions"]) < 3:
                grp["sample_descriptions"].append(item["description"])

    uncat_summary = sorted(
        uncat_groups.values(),
        key=lambda g: abs(g["total_amount"]),
        reverse=True,
    )
    return enriched, uncat_summary
