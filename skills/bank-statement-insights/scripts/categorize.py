#!/usr/bin/env python3
"""Merchant normalizer, rule-based categorizer, and persistent rules manager.

Zero external dependencies (Python 3.9+ standard library only).
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from parse_statements import STRONG_CARD_PAYMENT, TRANSFER_CATEGORIES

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
REFERENCE_RE = re.compile(
    r"\s*(?:\b(?:PPD ID|WEB ID|CONF(?:IRMATION)?|REF(?:ERENCE)?|TRN|TRACE)\b\s*(?:NO\.?|#|:)*\s*(?=\S*[\d•])\S+"
    r"|(?:\b[A-Z]{1,3})?••••\d{4}|\s\d{3}-\d{3}-\d{4})\s*$",
    re.IGNORECASE,
)

# Payments to a person or business. These are never assumed to be your own transfer.
P2P_RE = re.compile(r"\b(?:ZELLE|VENMO|CASH ?APP|APPLE CASH|WIRE)\b", re.I)
TRANSFER_WORD_RE = re.compile(r"\b(?:TRANSFER|XFER|TFR)\b", re.I)
OWN_ACCOUNT_RE = re.compile(
    r"\b(?:INTERNAL|ACCT|ACCOUNT)\s+(?:TRANSFER|XFER)\b|"
    r"\b(?:TRANSFER|XFER|TFR)\b.*\b(?:SAV(?:INGS?)?|WAY2SAVE|CHK|CHECKING|MMA|MONEY MARKET|BROKERAGE)\b",
    re.I,
)
CARD_ISSUER_PAYMENT_RE = re.compile(
    r"\b(?:CHASE|AMEX|AMERICAN EXPRESS|DISCOVER|CITI|CITI ?CARD|CAPITAL ONE|BARCLAY(?:S|CARD)?(?: US)?|"
    r"BK OF AMER(?:ICA)?|BANK OF AMERICA|WELLS FARGO|APPLE ?CARD|SYNCHRONY|CREDIT ONE|CARDMEMBER SERV\w*)\b"
    r".*(?:PAYMENT|\bPY?MT\b|CRCARDPMT|\bE-?PAY|AUTOPAY|CREDIT ?CRD|CREDIT ?CARD|\bACH\b)|"
    r"\bPAYMENT TO \w+(?: \w+)? CARD\b|\bCARDMEMBER SERV|\bCREDIT ?(?:CRD|CARD) (?:AUTOPAY|PAYMENT|PY?MT)\b",
    re.I,
)
NOT_CARD_PAYMENT_RE = re.compile(
    r"\b(?:AUTO(?!PAY|MATIC)|LOAN|MORTGAGE|MTG|HOME LENDING|INTEREST|FEE|CAFE|TRAVEL|DIVIDEND|PAYROLL)\b", re.I
)
CARD_SIDE_PAYMENT_RE = re.compile(r"\b(?:PAYMENT|PY?MT|AUTOPAY|DIRECTPAY|E-?PAYMENT)\b", re.I)
# Category names used by banks and budgeting apps, mapped to this skill's taxonomy.
_V, _F, _D = "variable", "fixed", "discretionary"
SOURCE_CATEGORIES: Dict[str, Tuple[str, str, str]] = {
    "paychecks": ("Income", "Salary & Payroll", "income"), "paycheck": ("Income", "Salary & Payroll", "income"),
    "groceries": ("Groceries", "Supermarkets", _V),
    "restaurants & bars": ("Dining & Coffee", "Restaurants", _D), "restaurants": ("Dining & Coffee", "Restaurants", _D),
    "food & drink": ("Dining & Coffee", "Restaurants", _D), "dining": ("Dining & Coffee", "Restaurants", _D),
    "coffee shops": ("Dining & Coffee", "Coffee & Cafes", _D),
    "gas": ("Transportation", "Gas & EV Charging", _V), "gas/automotive": ("Transportation", "Gas & EV Charging", _V),
    "public transit": ("Transportation", "Public Transit & Tolls", _V),
    "parking & tolls": ("Transportation", "Public Transit & Tolls", _V),
    "taxi & ride shares": ("Transportation", "Rideshare & Taxi", _V),
    "auto maintenance": ("Transportation", "Auto Maintenance", _V), "auto payment": ("Debt & Loans", "Auto Loan", _F),
    "gas & electric": ("Utilities", "Electricity & Gas", _F), "water": ("Utilities", "Water & Trash", _F),
    "garbage": ("Utilities", "Water & Trash", _F), "internet": ("Utilities", "Internet & Phone", _F),
    "internet & cable": ("Utilities", "Internet & Phone", _F), "phone": ("Utilities", "Internet & Phone", _F),
    "phone/cable": ("Utilities", "Internet & Phone", _F),
    "rent": ("Housing", "Rent & Mortgage", _F), "mortgage": ("Housing", "Rent & Mortgage", _F),
    "home improvement": ("Housing", "Home Maintenance", _F),
    "insurance": ("Insurance", "Life & Other Insurance", _F),
    "student loans": ("Debt & Loans", "Student Loans", _F), "loan repayment": ("Debt & Loans", "Personal Loans & Interest", _F),
    "medical": ("Healthcare", "Doctor & Dental", _V), "dentist": ("Healthcare", "Doctor & Dental", _V),
    "health care": ("Healthcare", "Doctor & Dental", _V), "health & wellness": ("Healthcare", "Doctor & Dental", _V),
    "child care": ("Education & Childcare", "Childcare & Tuition", _V),
    "education": ("Education & Childcare", "Courses & Books", _V),
    "clothing": ("Shopping", "Clothing & Apparel", _D), "electronics": ("Shopping", "Electronics & Gear", _D),
    "furniture & housewares": ("Shopping", "Home & Furniture", _D), "shopping": ("Shopping", "General Retail", _D),
    "merchandise": ("Shopping", "General Retail", _D),
    "office supplies & expenses": ("Shopping", "General Retail", _D),
    "entertainment & recreation": ("Entertainment", "Movies & Events", _D), "entertainment": ("Entertainment", "Movies & Events", _D),
    "travel & vacation": ("Travel", "Vacation & Car Rental", _D), "travel": ("Travel", "Vacation & Car Rental", _D),
    "fitness": ("Personal Care & Fitness", "Gym & Fitness", _D), "personal": ("Personal Care & Fitness", "Salon & Grooming", _D),
    "pets": ("Pets", "Pet Food & Vet", _D), "gifts": ("Gifts & Donations", "Gifts & Flowers", _D),
    "charity": ("Gifts & Donations", "Charity & Giving", _D), "gifts & donations": ("Gifts & Donations", "Charity & Giving", _D),
    "taxes": ("Taxes & Fees", "Taxes", _F), "financial fees": ("Taxes & Fees", "Bank & Service Fees", _F),
    "fees & adjustments": ("Taxes & Fees", "Bank & Service Fees", _F),
    "financial & legal services": ("Taxes & Fees", "Bank & Service Fees", _F),
    "cash & atm": ("Cash & ATM", "ATM Withdrawal", _D),
}
# Too broad to beat a rule that recognizes the merchant.
BROAD_CATEGORIES = {
    "shopping", "merchandise", "entertainment & recreation", "entertainment", "electronics", "financial fees",
    "insurance", "internet", "education", "advertising & promotion", "office supplies & expenses", "food & drink", "restaurants & bars",
}
REVERSAL_RE = re.compile(r"\b(?:REVERSAL|REVERSED|CORRECTION|RECLAIM|ADJUST\w*)\b", re.I)
LEADING_DATE_RE = re.compile(r"^\d{2}/\d{2}\s+")


def _validate_cost_type(cost_type: Any, pattern: str = "") -> str:
    ct = str(cost_type or "").strip().lower()
    if ct not in VALID_COST_TYPES:
        raise ValueError(
            f"Invalid cost_type {cost_type!r} for rule {pattern!r}. "
            f"Expected one of: {', '.join(sorted(VALID_COST_TYPES))}."
        )
    return ct


def _validate_match(rule: Dict[str, Any]) -> None:
    mtype = str(rule.get("match_type", "contains")).lower()
    if mtype not in ("contains", "word", "exact", "regex"):
        raise ValueError(f"Invalid match_type {mtype!r} for rule {rule.get('pattern')!r}.")
    if not str(rule.get("pattern", "")).strip():
        raise ValueError("A rule has an empty pattern.")
    if mtype == "regex":
        try:
            re.compile(str(rule["pattern"]))
        except re.error as exc:
            raise ValueError(f"Invalid regex in rule {rule['pattern']!r}: {exc}") from exc


def is_card_payment(tx: Dict[str, Any]) -> bool:
    """True for either side of a credit card bill payment."""
    desc = tx["description"]
    if tx.get("source_category", "").strip().lower().startswith("credit card payment"):
        return True
    if tx.get("account_kind") == "credit_card":
        if tx["amount"] <= 0:
            return False
        if tx.get("bank_type") == "payment" or STRONG_CARD_PAYMENT.search(desc):
            return True
        return bool(CARD_SIDE_PAYMENT_RE.search(desc)) and not (
            NOT_CARD_PAYMENT_RE.search(desc) or re.search(r"REFUND|RETURN|REWARD", desc, re.I)
        )
    return tx["amount"] < 0 and bool(CARD_ISSUER_PAYMENT_RE.search(desc)) and not NOT_CARD_PAYMENT_RE.search(desc)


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
        s_new = REFERENCE_RE.sub("", s).strip()
        s_new = TRAILING_LOC_RE.sub("", s_new).strip()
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


RULE_CONDITIONS = ("amount_min", "amount_max", "account", "direction", "day_from", "day_to")
RULE_EXTRAS = RULE_CONDITIONS + ("renews", "note")
RENEWALS = ("monthly", "quarterly", "annual", "one-time")


def _validate_conditions(rule: Dict[str, Any]) -> None:
    name = repr(rule.get("pattern"))
    known = {"pattern", "match_type", "category", "subcategory", "cost_type", "priority", "source", *RULE_EXTRAS}
    unknown = [k for k in rule if k not in known]
    if unknown:
        raise ValueError(f"Rule {name} has unknown field(s): {', '.join(unknown)}.")
    for k in ("amount_min", "amount_max", "day_from", "day_to"):
        if k in rule and (isinstance(rule[k], bool) or not isinstance(rule[k], (int, float)) or rule[k] < 0):
            raise ValueError(f"Rule {name}: {k} must be a positive number.")
    if rule.get("direction", "in") not in ("in", "out"):
        raise ValueError(f"Rule {name}: direction must be \"in\" or \"out\".")
    if rule.get("renews", "monthly") not in RENEWALS:
        raise ValueError(f"Rule {name}: renews must be one of {', '.join(RENEWALS)}.")


def _applies(rule: Dict[str, Any], tx: Dict[str, Any], texts: Sequence[str]) -> bool:
    """A user rule applies when its text matches and every condition it states holds."""
    amount, day = abs(tx["amount"]), int(tx["date"][8:10])
    if not (rule.get("amount_min", 0) - 0.005 <= amount <= rule.get("amount_max", float("inf")) + 0.005):
        return False
    if "direction" in rule and (rule["direction"] == "in") != (tx["amount"] > 0):
        return False
    if "account" in rule and str(rule["account"]).upper() not in tx["account"].upper():
        return False
    first, last = rule.get("day_from", 1), rule.get("day_to", 31)
    if not (first <= day <= last if first <= last else day >= first or day <= last):  # 28 to 3 wraps the month
        return False
    return _matches_any(rule, texts)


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
            _validate_match(entry)
            _validate_conditions(entry)
            entry["source"] = "user"
            entry["priority"] = int(entry.get("priority", 50)) + 1000
            rules.append(entry)

    rules.sort(key=lambda r: (-r["priority"], -sum(k in r for k in RULE_CONDITIONS), -len(str(r.get("pattern", "")))))
    return rules


def _rule_key(r: Dict[str, Any]) -> Tuple[Any, ...]:
    return (str(r.get("pattern", "")).strip().upper(), str(r.get("match_type", "contains")).lower(),
            *(str(r.get(k)) for k in RULE_CONDITIONS))


def save_user_rules(user_rules_path: Path, new_rules: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge new merchant rules into the persistent user rules file."""
    existing: List[Dict[str, Any]] = []
    if user_rules_path.exists():
        data = json.loads(user_rules_path.read_text(encoding="utf-8"))
        existing = data.get("rules", data) if isinstance(data, dict) else list(data)

    by_key: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    for r in existing:
        key = _rule_key(r)
        by_key[key] = dict(r)

    added = 0
    updated = 0
    for r in new_rules:
        _validate_match(r)
        _validate_conditions(r)
        pattern = str(r["pattern"]).strip()
        match_type = str(r.get("match_type", "contains")).lower()
        cost_type = _validate_cost_type(r.get("cost_type"), pattern)
        key = _rule_key(r)
        clean_rule = {
            "pattern": pattern,
            "match_type": match_type,
            "category": r["category"],
            "subcategory": r.get("subcategory", r["category"]),
            "cost_type": cost_type,
            "priority": int(r.get("priority", 100)),
            **{k: r[k] for k in RULE_EXTRAS if k in r},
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


def _matches_any(rule: Dict[str, Any], texts: Sequence[str]) -> bool:
    return any(_matches(rule, t) for t in texts if t)


def _matches(rule: Dict[str, Any], text_upper: str) -> bool:
    pat = str(rule.get("pattern", ""))
    if not pat:
        return False
    mtype = str(rule.get("match_type", "contains")).lower()
    if mtype == "regex":
        return re.search(pat, text_upper, re.IGNORECASE) is not None
    if mtype == "exact":
        return text_upper == pat.upper()
    if mtype == "word" or rule.get("source") == "default":
        return _word_regex(pat.upper()).search(text_upper) is not None
    return pat.upper() in text_upper


@lru_cache(maxsize=None)
def _word_regex(pat: str) -> "re.Pattern[str]":
    """Match whole words, so ALDI does not hit GERALDINES. A plural S is allowed, and a
    multi-word pattern may end mid-word (AMERICAN AIR matches AMERICAN AIRLINES)."""
    left = r"(?<![A-Z0-9])" if pat[0].isalnum() else ""
    right = "" if (" " in pat.strip() or not pat[-1].isalnum()) else r"(?:'?S)?(?![A-Z])"
    return re.compile(left + re.escape(pat) + right)


def _flow(tx: Dict[str, Any]) -> Optional[str]:
    """What the export's own category says this is: income, transfer or spend."""
    source = tx.get("source_category", "").strip().lower()
    if source in TRANSFER_CATEGORIES:
        return "transfer"
    if source in ("interest", "dividends & capital gains", "other income", "business income"):
        return "income" if tx["amount"] > 0 else None
    mapped = SOURCE_CATEGORIES.get(source)
    return None if not mapped else "income" if mapped[2] == "income" else "spend"


def _classify(tx: Dict[str, Any], rules: Sequence[Dict[str, Any]]) -> Tuple[str, str, str, str, str]:
    """Return (category, subcategory, cost_type, rule_source, why)."""
    desc = tx["description"]
    texts = (desc.upper(), tx.get("merchant_hint", "").upper())
    source = tx.get("source_category", "").strip().lower()
    mapped = SOURCE_CATEGORIES.get(source)
    money_in = tx["amount"] > 0

    for r in rules:
        if r["source"] == "user" and _applies(r, tx, texts):
            if "renews" in r:
                tx["renews"] = r["renews"]
            return r["category"], r.get("subcategory", r["category"]), r["cost_type"], "user_rule", str(r["pattern"])

    if tx.get("account_kind") == "loan":
        # The payment already counts as a loan expense where the money left.
        return "Transfers", "Loan Account Activity", "transfer", "loan_account", "the loan's own side of a payment"
    if is_card_payment(tx):
        return "Transfers", "Credit Card Payment", "transfer", "card_payment", "wording of a card payment"
    if tx.get("paired_transfer"):
        return "Transfers", "Internal Transfer", "transfer", "paired_transfer", "same amount left one account and reached another"
    p2p = P2P_RE.search(desc) is not None
    if not p2p and OWN_ACCOUNT_RE.search(desc):
        return "Transfers", "Internal Transfer", "transfer", "own_account", "names your own account"

    def from_source() -> Optional[Tuple[str, str, str, str, str]]:
        # Only money in can be income, and a paycheck label is the export's own evidence.
        if not mapped or (mapped[2] == "income" and not money_in):
            return None
        if money_in and mapped[2] != "income" and tx.get("account_kind") != "credit_card":
            return None  # money into a bank account is not assumed to be a refund
        return (*mapped, "source_category", f'category "{tx["source_category"].strip()}" in your export')

    if source not in BROAD_CATEGORIES and not (p2p and not mapped):
        found = from_source()
        if found:
            return found
    for r in rules:
        if r["source"] == "user" or not _matches_any(r, texts):
            continue
        if r.get("weak") and mapped:
            continue  # only says which card reader was used, so the export's category is better
        # Money going out is not income, unless it reverses an earlier deposit.
        if r["cost_type"] == "income" and not money_in and not REVERSAL_RE.search(desc):
            continue
        return r["category"], r.get("subcategory", r["category"]), r["cost_type"], "default_rule", str(r["pattern"])

    found = from_source()
    if found:
        return found
    if not p2p and TRANSFER_WORD_RE.search(desc):
        return "Needs Review", "Unconfirmed Transfer", "review", "unmatched", "transfer with no matching account"
    if money_in:
        return "Needs Review", "Unidentified Deposit", "review", "unmatched", "money in from an unknown source"
    return "Uncategorized", "Peer-to-Peer or Wire" if p2p else "Uncategorized", "discretionary", "unmatched", "no rule matched"


def categorize_transactions(
    transactions: List[Dict[str, Any]],
    rules: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Apply categorization rules and return (categorized_txns, items_needing_a_decision)."""
    enriched: List[Dict[str, Any]] = []
    for tx in transactions:
        item = dict(tx)
        item["merchant"] = item.get("merchant_hint") or normalize_merchant(item["description"])
        item["category"], item["subcategory"], item["cost_type"], item["rule_source"], item["why"] = _classify(item, rules)
        enriched.append(item)

    # Apps sometimes rename a merchant. The same wording in one account means the same merchant.
    names: Dict[Tuple[str, str], str] = {}
    keys = [(t["account"], re.sub(r"[^A-Z]", "", t["description"].upper())) for t in enriched]
    for key, item in sorted(zip(keys, enriched), key=lambda k: k[1]["date"]):
        if item.get("merchant_hint") and len(key[1]) >= 8:
            names[key] = item["merchant"]
    for key, item in zip(keys, enriched):
        if item["cost_type"] not in ("transfer", "review", "income"):
            item["merchant"] = names.get(key, item["merchant"])

    # On a card, an unknown credit from a merchant you also bought from is a refund.
    bought = {(t["account"], t["merchant"].casefold()): t for t in enriched
              if t.get("account_kind") == "credit_card" and t["amount"] < 0}
    groups: Dict[Tuple[str, str, bool], Dict[str, Any]] = {}
    for item in enriched:
        if item["subcategory"] == "Unidentified Deposit" and item.get("account_kind") == "credit_card":
            purchase = bought.get((item["account"], item["merchant"].casefold()))
            # A reward from the card's bank is not a refund of the interest or fees it charged.
            if purchase and (purchase["category"] not in ("Debt & Loans", "Taxes & Fees")
                             or REVERSAL_RE.search(item["description"])):
                for k in ("category", "subcategory", "cost_type"):
                    item[k] = purchase[k]
                item["rule_source"], item["why"] = "matched_refund", "credit from a merchant with purchases"
        ct, amt = item["cost_type"], item["amount"]
        if ct in ("transfer", "review"):
            item["tx_type"] = ct
        elif ct == "income":
            item["tx_type"] = "income" if amt >= 0 else "income_reversal"
        else:
            item["tx_type"] = "refund" if amt > 0 else "spend"

        said = _flow(item)
        got = ct if ct in ("income", "transfer", "review") else "spend"
        item["flow_differs_from_export"] = bool(said and said != got and item.get("account_kind") != "loan")
        mapped = SOURCE_CATEGORIES.get(item.get("source_category", "").strip().lower())
        item["category_differs_from_export"] = bool(
            mapped and said == got == "spend" and item["category"] not in (mapped[0], "Uncategorized"))

        if item["category"] in ("Uncategorized", "Needs Review"):
            grp = groups.setdefault((item["merchant"], item["subcategory"], amt > 0), {
                "merchant": item["merchant"], "reason": item["subcategory"],
                "direction": "in" if amt > 0 else "out", "counted_as_spend": ct != "review",
                "count": 0, "total_amount": 0.0, "sample_descriptions": [],
            })
            grp["count"] += 1
            grp["total_amount"] = round(grp["total_amount"] + amt, 2)
            samples = grp["sample_descriptions"]
            if item["description"] not in samples and len(samples) < 3:
                samples.append(item["description"])
    return enriched, sorted(groups.values(), key=lambda g: abs(g["total_amount"]), reverse=True)
