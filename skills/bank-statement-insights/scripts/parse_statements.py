#!/usr/bin/env python3
"""Multi-bank CSV parser, normalizer, deduplicator, and transfer matcher.

Zero external dependencies (Python 3.9+ standard library only).
Canonical sign convention:
  - Negative amount = outflow / spending / debit
  - Positive amount = inflow / income / credit / refund
"""

from __future__ import annotations

import csv
from decimal import Decimal
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from integrity import (
    BALANCE_ROW_RE, NOT_SETTLED_RE, SETTLED_RE, SUMMARY_ROW_RE, agreed_currency, balance_label,
    balances_conflict, currency_marks, is_own_output, link_consecutive, reconcile,
)

DATE_HEADERS = (
    "transaction date", "trans. date", "trans date", "posting date",
    "post date", "date", "completed date", "value date", "booked date",
)
DESC_HEADERS = (
    "description", "merchant", "merchant name", "payee", "name",
    "memo", "details", "narrative", "transaction description", "particulars",
)
AMOUNT_HEADERS = (
    "amount", "transaction amount", "amount (usd)", "value", "net amount",
)
DEBIT_HEADERS = (
    "debit", "withdrawal", "withdrawals", "money out", "paid out",
    "charge", "charges", "debit amount", "outflow",
)
CREDIT_HEADERS = (
    "credit", "deposit", "deposits", "money in", "paid in",
    "credit amount", "inflow", "payments",
)
# Budgeting apps keep the bank's own wording next to a cleaned-up merchant name.
ORIGINAL_HEADERS = ("original statement", "original description", "statement description", "raw description")
ID_HEADERS = ("id", "transaction id", "transaction_id", "fitid")
# Kept as they are in the output, never used in the math.
PASS_THROUGH = ("tags", "owner", "reviewed", "notes")
TYPE_HEADERS = ("type", "transaction type", "dr/cr", "debit/credit")
ACCOUNT_HEADERS = (
    "account", "account name", "card", "account number",
    "credit card", "debit card", "card member", "card number",
)

DATE_FORMATS_MDY = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%Y/%m/%d",
    "%b %d, %Y",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%m-%d-%Y",
)

DATE_FORMATS_DMY = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d/%m/%y",
    "%Y/%m/%d",
    "%b %d, %Y",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d-%m-%Y",
)

CC_PAYMENT_HINTS = (
    "PAYMENT THANK YOU",
    "AUTOMATIC PAYMENT",
    "AUTOPAY PAYMENT",
    "ONLINE PAYMENT",
    "PAYMENT - THANK YOU",
    "MOBILE PAYMENT - THANK YOU",
    "PAYMENT RECEIVED",
    "ELECTRONIC PAYMENT",
    "WEB PYMT",
    "AUTOPAY PYMT",
    "BILL PAYMENT",
    "EPAYMENT",
    "CARDMEMBER SERV",
)

BANK_INCOME_HINTS = (
    "DIRECT DEPOSIT",
    "PAYROLL",
    "SALARY",
    "GUSTO",
    "ADP ",
    "WORKDAY",
    "IRS TREAS",
    "INTEREST EARNED",
    "INTEREST PAYMENT",
    "DIVIDEND",
    "ACH CREDIT",
)

CARD_LABEL_HINTS = (
    "amex", "american express", "card", "visa", "mastercard",
    "discover", "sapphire", "credit",
)

TRANSFER_HINT = re.compile(
    r"\b(?:CASH INFLOW|CASH OUTFLOW|BETTERMENT SEC|PAYMENT TO \w+ CARD|TRANSFER|XFER|CREDIT CRD|CREDITCARD|CARD PAYMENT|E-?PAYMENT|ONLINE PMT|MOBILE P(?:Y)?MT|"
    r"PAYMENT[\s\-]+THANK YOU|AUTOPAY)\b", re.I
)

# Wording card issuers use for a payment received on the card itself.
STRONG_CARD_PAYMENT = re.compile(
    r"PAYMENT[\s\-]*(?:RECEIVED[\s\-]*)?THANK\s*YOU|"
    r"\bCAPITAL ONE (?:MOBILE|ONLINE|AUTOPAY) (?:PYMT|PMT|PAYMENT)\b|\bDIRECTPAY\b", re.I
)
BANK_ACCOUNT_RE = re.compile(
    r"\b(?:checking|chequing|savings?|banking|cash reserve|cash account|money market|brokerage)\b", re.I)
CARD_ACCOUNT_RE = re.compile(
    r"\b(?:credit card|visa|mastercard|amex|american express|discover|sapphire|freedom|slate|savor(?:one)?|"
    r"quicksilver(?:one)?|venture(?:one)?|platinum card|gold card|double cash|custom cash|apple card)\b", re.I)
TRANSFER_CATEGORIES = {"transfer", "transfers", "credit card payment", "credit card payments", "internal transfer"}
CARD_HEADER_HINTS = ("card no", "card member", "purchased by", "cardholder")

DEBIT_TYPES = {"debit", "dr", "withdrawal", "sale", "purchase", "fee", "charge", "installment"}
CREDIT_TYPES = {"credit", "cr", "deposit", "refund", "return"}
# Types that only appear on one kind of account.
BANK_ONLY_TYPES = {"withdrawal", "deposit", "check", "atm", "ach", "direct deposit"}
BLANK_AMOUNTS = ("", "-", "--", "n/a", "null", "none", "pending")
BALANCE_HEADERS = ("running bal.", "running balance", "balance", "ledger balance")
CURRENCY_HEADERS = ("currency", "currency code", "account currency", "billing currency", "ccy")

DAY_FIRST_CURRENCIES = {
    "GBP", "EUR", "AUD", "NZD", "CHF", "SEK", "NOK", "DKK", "INR", "SGD",
}

CURRENCY_TOKEN_RE = re.compile(
    r"(?:US\$|CA\$|AU\$|C\$|A\$|\b(?:USD|GBP|EUR|CAD|AUD|JPY|CHF|NZD|SEK|NOK|DKK|INR|MXN|SGD|HKD)\b|[$£€¥₹])",
    re.IGNORECASE,
)


def _mask_run(m: "re.Match[str]") -> str:
    digits = m.group(0)
    # Leave YYYYMMDD dates readable (common in export filenames).
    if re.fullmatch(r"20\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])", digits):
        return digits
    return "••••" + digits[-4:]


def mask_sensitive_numbers(text: str) -> str:
    """Mask SSNs, card numbers and 8+ digit runs (even glued to letters), keeping the last 4."""
    if not text:
        return ""
    masked = re.sub(r"(?<!\d)\d{3}-\d{2}-(\d{4})(?!\d)", r"•••-••-\1", text)
    masked = re.sub(r"(?<!\d)\d{4}[-\s]\d{6}[-\s]\d(\d{4})(?!\d)", r"••••\1", masked)
    masked = re.sub(r"(?<!\d)(?:\d{4}[-\s]){2,3}(\d{4})(?!\d)", r"••••\1", masked)
    return re.sub(r"(?<!\d)\d{8,}(?!\d)", _mask_run, masked)


def _infer_day_first(raw_dates: Sequence[str], currency: str = "USD") -> bool:
    day_first_votes = 0
    month_first_votes = 0
    for raw in raw_dates:
        s = re.sub(r"[T ]\d{2}:\d{2}(:\d{2})?.*$", "", (raw or "").strip()).strip()
        m = re.match(r"^\s*(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})\s*$", s)
        if not m:
            continue
        first, second = int(m.group(1)), int(m.group(2))
        if first > 12 >= second:
            day_first_votes += 1
        elif second > 12 >= first:
            month_first_votes += 1
    if day_first_votes > month_first_votes:
        return True
    if month_first_votes > day_first_votes:
        return False
    return currency.upper() in DAY_FIRST_CURRENCIES


def parse_date(raw: str, day_first: bool = False) -> Optional[date]:
    s = (raw or "").strip()
    if not s:
        return None
    # Strip trailing time component if ISO-like
    s = re.sub(r"[T ]\d{2}:\d{2}(:\d{2})?.*$", "", s).strip()
    formats = DATE_FORMATS_DMY if day_first else DATE_FORMATS_MDY
    for fmt in formats:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(raw: str) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip()
    if s.lower() in BLANK_AMOUNTS:
        return None

    s = s.replace("−", "-")
    suffix = re.search(r"(DR|CR)$", s, re.I)
    marker = suffix.group().upper() if suffix else ""
    if suffix:
        s = s[:suffix.start()].strip()

    def strip_currency(value):
        token = CURRENCY_TOKEN_RE.pattern
        return re.sub("^" + token + "|" + token + "$", "", value, flags=re.I).strip()

    s = strip_currency(s)
    negative = s.startswith("-") or s.endswith("-") or (s.startswith("(") and s.endswith(")"))
    if (negative and marker == "CR") or (s.startswith("+") and marker == "DR"):
        return None
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1]
    elif s.startswith(("-", "+")):
        s = s[1:]
    elif s.endswith("-"):
        s = s[:-1]
    s = strip_currency(s.strip())
    if re.fullmatch(r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?", s):
        s = re.sub(r"\s", "", s)
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?", s):
        s = s.replace(",", "")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{1,2}", s):
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d+,\d{2}", s):
        s = s.replace(",", ".")
    if not re.fullmatch(r"(?:\d{1,13}(?:\.\d{1,2})?|\.\d{1,2})", s):
        return None
    value = Decimal(s)
    return float(-value if negative or marker == "DR" else value)


def _read_text_with_fallback(path: Path) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def _detect_delimiter(sample_lines: Sequence[str]) -> str:
    sample = "\n".join(sample_lines[:20])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in (",", ";", "\t")}
        return max(counts, key=counts.get)


def _match_col(
    headers_lower: List[str],
    candidates: Sequence[str],
    exclude_indices: Optional[set] = None,
    skip_substrings: Sequence[str] = (),
) -> Optional[int]:
    excluded = exclude_indices or set()
    for cand in candidates:
        for idx, h in enumerate(headers_lower):
            if idx in excluded:
                continue
            if h == cand:
                return idx
    for cand in candidates:
        for idx, h in enumerate(headers_lower):
            if idx in excluded:
                continue
            if skip_substrings and any(bad in h for bad in skip_substrings):
                continue
            if cand in h:
                return idx
    return None


def _headerless_wells_fargo(rows: List[List[str]]) -> bool:
    """Wells Fargo exports have no header: date, amount, "*", check number, description."""
    sample = rows[:5]
    return bool(sample) and all(
        len(r) == 5 and parse_date(r[0]) and parse_amount(r[1]) is not None
        and r[2].strip() in ("*", "") and re.search(r"[A-Za-z]", r[4])
        for r in sample
    )


def _find_header_row(rows: List[List[str]]) -> Tuple[int, List[str]]:
    """Find the first row that looks like a bank CSV header (skips preamble lines)."""
    for idx, row in enumerate(rows[:25]):
        cleaned = [c.strip().lower() for c in row]
        has_date = _match_col(cleaned, DATE_HEADERS) is not None
        has_desc = _match_col(cleaned, DESC_HEADERS) is not None
        has_amt = (
            _match_col(cleaned, AMOUNT_HEADERS) is not None
            or _match_col(cleaned, DEBIT_HEADERS) is not None
            or _match_col(cleaned, CREDIT_HEADERS) is not None
        )
        if has_date and (has_desc or has_amt):
            return idx, [c.strip() for c in row]
    raise ValueError("Could not detect a valid transaction header row (expected Date, Description, Amount/Debit/Credit).")


def _infer_account_name(path: Path) -> str:
    stem = mask_sensitive_numbers(path.stem)
    stem = re.sub(r"[_\-]+", " ", stem).strip()
    return stem.title() if stem else "Account"


def _maybe_flip_credit_card_signs(
    txns: List[Dict[str, Any]],
    account_type: Optional[str],
    account_label: str = "",
) -> bool:
    """Detect credit card CSVs where purchases are positive and payments are negative.

    Returns True if signs were inverted.
    """
    if not txns:
        return False
    if account_type == "checking":
        return False

    payment_signs = []
    has_bank_income = False
    for t in txns:
        desc_u = t["description"].upper()
        if any(h in desc_u for h in CC_PAYMENT_HINTS) or STRONG_CARD_PAYMENT.search(desc_u):
            payment_signs.append(t["amount"])
        if any(h in desc_u for h in BANK_INCOME_HINTS):
            has_bank_income = True

    pos_count = sum(1 for t in txns if t["amount"] > 0)
    neg_count = sum(1 for t in txns if t["amount"] < 0)

    should_flip = False
    if account_type == "credit_card":
        if payment_signs and all(a < 0 for a in payment_signs):
            should_flip = True
        elif not payment_signs and pos_count > neg_count:
            should_flip = True
    else:
        # Auto-detect: if CC payment lines are negative and most rows are positive, flip!
        if payment_signs and all(a < 0 for a in payment_signs) and pos_count > neg_count:
            should_flip = True
        elif not payment_signs and pos_count > neg_count and pos_count >= 2 and not has_bank_income:
            label_l = account_label.lower()
            if any(h in label_l for h in CARD_LABEL_HINTS) or (pos_count >= 3 and pos_count >= len(txns) * 0.7):
                should_flip = True

    if should_flip:
        for t in txns:
            t["amount"] = round(-t["amount"], 2)
    return should_flip


def parse_csv_file(
    path: Path,
    account_name: Optional[str] = None,
    account_type: Optional[str] = None,
    currency: str = "USD",
    opening_balance: Optional[float] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Parse a single bank or credit card CSV into normalized transaction dicts."""
    text = _read_text_with_fallback(path)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], {
            "file": mask_sensitive_numbers(path.name), "account": _infer_account_name(path),
            "account_from_filename": True, "account_kind": "bank", "rows_parsed": 0,
            "rows_skipped": 0, "rejected": [], "signs_flipped": False, "notes": [], "ignored": [], "foreign": {},
            "reconciliation": {"status": "not_checked", "difference": None, "detail": "empty file", "rows": 0, "rows_verified": 0},
        }

    delimiter = _detect_delimiter(lines)
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    rows = list(reader)
    if _headerless_wells_fargo(rows):
        rows.insert(0, ["Date", "Amount", "Flag", "Check Number", "Description"])
    header_idx, headers = _find_header_row(rows)
    headers_lower = [h.lower().strip() for h in headers]

    date_col = _match_col(headers_lower, DATE_HEADERS)
    desc_col = _match_col(headers_lower, DESC_HEADERS)
    merchant_col = None
    original_col = next((headers_lower.index(h) for h in ORIGINAL_HEADERS if h in headers_lower), None)
    if original_col is not None and original_col != desc_col:
        merchant_col, desc_col = desc_col, original_col
    category_col = headers_lower.index("category") if "category" in headers_lower else None
    id_col = next((headers_lower.index(h) for h in ID_HEADERS if h in headers_lower), None)
    extras = {h: headers_lower.index(h) for h in PASS_THROUGH if h in headers_lower}
    type_col = _match_col(headers_lower, TYPE_HEADERS)
    acct_col = _match_col(headers_lower, ACCOUNT_HEADERS)
    excluded_cols = {c for c in (date_col, desc_col, type_col, acct_col) if c is not None}
    bal_col = _match_col(headers_lower, BALANCE_HEADERS, exclude_indices=excluded_cols,
                         skip_substrings=("available", "limit", "opening", "transfer"))
    excluded_cols |= {bal_col} if bal_col is not None else set()
    ccy_col = next((i for i, h in enumerate(headers_lower) if h in CURRENCY_HEADERS), None)
    status_cols = [i for i, h in enumerate(headers_lower) if "status" in h or h in ("state", "pending", "posted")]
    amt_col = _match_col(headers_lower, AMOUNT_HEADERS, exclude_indices=excluded_cols)
    col_skip = ("card", "limit", "available", "score", "debit/credit", "dr/cr")
    debit_col = _match_col(headers_lower, DEBIT_HEADERS, exclude_indices=excluded_cols, skip_substrings=col_skip)
    credit_col = _match_col(headers_lower, CREDIT_HEADERS, exclude_indices=excluded_cols, skip_substrings=col_skip)

    day_first = _infer_day_first(
        [r[date_col] for r in rows[header_idx + 1:] if date_col is not None and date_col < len(r)],
        currency=currency,
    )

    default_account = account_name or _infer_account_name(path)
    parsed: List[Dict[str, Any]] = []
    rejected = []
    types: List[str] = []
    split_cols_used = (debit_col is not None) or (credit_col is not None)

    id_ignored = id_col is not None and not _usable_ids(
        rows[header_idx + 1:], id_col, (acct_col, date_col, desc_col, amt_col, debit_col, credit_col))
    if id_ignored:
        id_col = None
    amount_cols = [c for c in (amt_col, debit_col, credit_col) if c is not None]
    header_marks = currency_marks([headers[c] for c in amount_cols], CURRENCY_TOKEN_RE)
    balances: Dict[str, Dict[str, List[Tuple[Optional[str], float]]]] = {}
    odd_status: set = set()
    ignored: List[Dict[str, Any]] = []
    not_settled = 0

    def read_balance(description: str, cells: Sequence[str], account: str = "", raw_date: str = "") -> bool:
        """Record a printed balance. These rows are never transactions, whatever their sign."""
        m = BALANCE_ROW_RE.match(description)
        if not m:
            return False
        label = balance_label(m)
        value = next((v for v in map(parse_amount, cells) if v is not None), None)
        if label and value is not None:
            day = parse_date(raw_date, day_first=day_first)
            balances.setdefault(account, {}).setdefault(label, []).append((day.isoformat() if day else None, value))
        return True

    for pre in rows[:header_idx]:  # summary block above the header
        if pre:
            read_balance(pre[0], pre[1:][::-1])

    # A lone opposite-signed value in a debit/credit column is a reversal, not another charge.
    def mostly_positive(col: Optional[int]) -> bool:
        vals = [parse_amount(r[col]) for r in rows[header_idx + 1:] if col is not None and col < len(r)]
        return sum(1 for v in vals if v and v > 0) >= sum(1 for v in vals if v and v < 0)

    debits_positive = mostly_positive(debit_col)
    credits_positive = mostly_positive(credit_col)

    for record, row in enumerate(rows[header_idx + 1:], header_idx + 2):
        if not row or all(not c.strip() for c in row):
            continue

        def get_cell(idx: Optional[int]) -> str:
            if idx is None or idx >= len(row):
                return ""
            return row[idx].strip()

        first_text = get_cell(desc_col) or get_cell(date_col)
        balance_cells = [get_cell(c) for c in (bal_col, amt_col, debit_col, credit_col)]
        row_account = mask_sensitive_numbers(get_cell(acct_col))
        if read_balance(first_text, balance_cells, row_account, get_cell(date_col)) or SUMMARY_ROW_RE.match(first_text):
            ignored.append({"record": record, "reason": "balance or summary row"})
            continue
        settled = None
        for c in status_cols:
            value = get_cell(c)
            if headers_lower[c] in ("pending", "posted") and value.lower() in ("true", "yes", "y", "1", "false", "no", "n", "0"):
                if (value.lower() in ("true", "yes", "y", "1")) == (headers_lower[c] == "pending"):
                    settled = "pending"
            elif NOT_SETTLED_RE.match(value):
                settled = value.lower()
            elif headers_lower[c] not in ("state", "pending", "posted") and not SETTLED_RE.match(value):
                odd_status.add(value)
        for text in (get_cell(type_col), first_text if re.match(r"\W*pending\b", first_text, re.I) else ""):
            if NOT_SETTLED_RE.match(text):
                settled = settled or "pending" if text == first_text else settled or text.lower()
        if settled:
            not_settled += 1
            ignored.append({"record": record, "reason": f"status {settled}"})
            continue

        dt = parse_date(get_cell(date_col), day_first=day_first)
        if dt is None:
            rejected.append({"record": record, "reason": "invalid date"})
            continue

        raw_desc = get_cell(desc_col) or get_cell(merchant_col) or "Unknown Transaction"
        clean_desc = mask_sensitive_numbers(re.sub(r"\s+", " ", raw_desc).strip())

        amount: Optional[float] = None
        if split_cols_used:
            deb = parse_amount(get_cell(debit_col)) if debit_col is not None else None
            cred = parse_amount(get_cell(credit_col)) if credit_col is not None else None
            unreadable = any(
                value is None and cell.lower() not in BLANK_AMOUNTS
                for value, cell in ((deb, get_cell(debit_col)), (cred, get_cell(credit_col)))
            )
            if unreadable or (deb and cred):
                # Keeping one side would silently lose the other.
                rejected.append({"record": record, "reason": (
                    "debit or credit amount could not be read" if unreadable
                    else "both a debit and a credit amount; net or separate is unclear"
                )})
                continue
            if deb is not None and deb != 0:
                amount = -deb if debits_positive else deb
            elif cred is not None and cred != 0:
                amount = cred if credits_positive else -cred
            elif deb == 0 and cred == 0:
                amount = 0.0
        if amount is None and amt_col is not None:
            amount = parse_amount(get_cell(amt_col))

        if amount is None:
            rejected.append({"record": record, "reason": "invalid or missing amount"})
            continue

        acct = mask_sensitive_numbers(get_cell(acct_col)) if acct_col is not None else ""
        acct = acct or default_account

        parsed.append({
            "date": dt.isoformat(),
            "description": clean_desc,
            "amount": round(amount, 2),
            "account": acct,
            "source_file": mask_sensitive_numbers(path.name),
            "bank_type": get_cell(type_col).lower(),
            "merchant_hint": mask_sensitive_numbers(get_cell(merchant_col)),
            "source_category": get_cell(category_col),
            "transaction_id": get_cell(id_col),
            **{h: mask_sensitive_numbers(get_cell(c)) for h, c in extras.items()},
            "_balance": parse_amount(get_cell(bal_col)),
            "_currency": agreed_currency(
                header_marks
                + ([{get_cell(ccy_col).upper()}] if re.fullmatch(r"[A-Za-z]{3}", get_cell(ccy_col))
                   else currency_marks([get_cell(ccy_col)], CURRENCY_TOKEN_RE))
                + currency_marks([get_cell(c) for c in (*amount_cols, bal_col)], CURRENCY_TOKEN_RE)
            ),
        })

    notes: List[str] = []
    label = mask_sensitive_numbers(path.name)
    acct_label = f"{path.stem} {' '.join({t['account'] for t in parsed})}"
    guessed = False
    # A file that also holds bank accounts comes from a budgeting app, where money out is
    # already negative for every account. Each account is then judged separately.
    accounts = {t["account"] for t in parsed}
    combined = account_type is None and (
        original_col is not None
        or (len(accounts) > 1 and any(BANK_ACCOUNT_RE.search(a) for a in accounts)))
    if split_cols_used or combined:
        flipped = False
    else:
        flipped = _apply_type_signs(
            parsed, account_type, notes, label,
            card_header=any(hint in h for h in headers_lower for hint in CARD_HEADER_HINTS),
        )
        if flipped is None:
            flipped = _maybe_flip_credit_card_signs(parsed, account_type, account_label=acct_label)
            guessed = flipped and account_type != "credit_card"
    if guessed:
        notes.append(f"{label}: signs were flipped because it looks like a card export. Confirm with --credit-card-input.")

    is_card = account_type == "credit_card" or (account_type != "checking" and (
        flipped
        or any(hint in h for h in headers_lower for hint in CARD_HEADER_HINTS)
        or any(t["amount"] > 0 and STRONG_CARD_PAYMENT.search(t["description"]) for t in parsed)
    ))
    card_accounts = _card_accounts(parsed) if combined else (accounts if is_card else set())
    loan_accounts = _loan_accounts(parsed) - set(card_accounts) if combined else set()
    for t in parsed:
        t["account_kind"] = ("credit_card" if t["account"] in card_accounts
                             else "loan" if t["account"] in loan_accounts else "bank")
    if combined:
        is_card = False
    if not_settled:
        notes.append(f"{label}: {not_settled} pending or cancelled row(s) left out.")
    if id_ignored:
        notes.append(f"{label}: the ID column repeats across different transactions, so it was not used to find duplicates.")
    if odd_status:
        notes.append(f"{label}: unfamiliar status {', '.join(sorted(odd_status)[:5])}. Those rows were counted. Check them.")
    if account_name is None and acct_col is None:
        balances = {"": {k: v for d in balances.values() for k, v in d.items()}}
    if opening_balance is not None:
        if len({t["account"] for t in parsed}) > 1:
            raise ValueError("--opening-balance works only for a file with one account")
        balances.setdefault("", {}).setdefault("opening", []).append((None, opening_balance))
    check = reconcile(parsed, balances, card_accounts)
    foreign: Counter = Counter()
    for t in parsed:
        marks, contradictory = t.pop("_currency")
        if contradictory:
            t["_foreign"] = "contradictory " + "/".join(sorted(marks & {"USD", "EUR", "GBP", "CAD"} or marks))
        else:
            t["_foreign"] = "/".join(sorted(marks)) if marks and currency.upper() not in marks else ""
        if t["_foreign"]:
            foreign[t["_foreign"]] += 1
    meta = {
        "reconciliation": check,
        "ignored": ignored,
        "foreign": dict(foreign),
        "file": label,
        "account": default_account,
        "account_from_filename": acct_col is None and account_name is None,
        "account_kind": "combined" if combined else "credit_card" if is_card else "bank",
        "rows_parsed": len(parsed),
        "rows_skipped": len(rejected),
        "rejected": rejected,
        "signs_flipped": flipped,
        "notes": notes,
    }
    return parsed, meta


LOAN_RE = re.compile(r"\b(?:loan|mortgage|heloc|lease)\b", re.I)


def _loan_accounts(txns: List[Dict[str, Any]]) -> set:
    """Find loans by name, or because another account pays "Auto Loan 1234" and this one ends in 1234."""
    loans = set()
    paid_to = [t for t in txns if t["amount"] < 0 and LOAN_RE.search(t["description"])]
    for account in {t["account"] for t in txns}:
        if BANK_ACCOUNT_RE.search(account):
            continue
        last4 = re.search(r"(\d{4})\W*$", account)
        if LOAN_RE.search(account) or (last4 and any(
            t["account"] != account and re.search(LOAN_RE.pattern + r"\D*" + last4.group(1) + r"\b", t["description"], re.I)
            for t in paid_to
        )):
            loans.add(account)
    return loans


def _card_accounts(txns: List[Dict[str, Any]]) -> set:
    """Pick out the credit cards in a file that mixes accounts, by name and then by behavior."""
    cards = set()
    for account in {t["account"] for t in txns}:
        if CARD_ACCOUNT_RE.search(account):
            cards.add(account)
        elif not BANK_ACCOUNT_RE.search(account) and any(
            (t["amount"] > 0 and (STRONG_CARD_PAYMENT.search(t["description"])
                                  or t["source_category"].strip().lower().startswith("credit card payment")))
            or (t["amount"] < 0 and re.search(r"\bINTEREST CHARGE", t["description"], re.I))
            for t in txns if t["account"] == account
        ):
            cards.add(account)
    return cards


def _apply_type_signs(
    txns: List[Dict[str, Any]],
    account_type: Optional[str],
    notes: List[str],
    label: str,
    card_header: bool = False,
) -> Optional[bool]:
    """Use a Type column to settle the sign convention for the whole file.

    Returns True/False for flipped/not flipped, or None when the column decides nothing.
    A negative amount becomes money in only on a credit card. If the file mixes signs and
    could be either kind of account, it is refused instead of guessed.
    """
    kinds = {t["bank_type"] for t in txns}
    debits = [t for t in txns if t["bank_type"] in DEBIT_TYPES and t["amount"]]
    credits = [t for t in txns if t["bank_type"] in CREDIT_TYPES | {"payment"} and t["amount"]]
    strict_credits = [t for t in credits if t["bank_type"] != "payment"]
    if not debits and not (credits if account_type == "credit_card" else strict_credits):
        return None

    def mostly(rows: List[Dict[str, Any]], positive: bool) -> bool:
        return sum(1 for t in rows if (t["amount"] > 0) == positive) * 2 > len(rows)

    any_negative = any(t["amount"] < 0 for t in txns)
    if any_negative and debits and not mostly(debits, True):
        if account_type == "credit_card" and credits and mostly(credits, False):
            for t in credits:  # every row is negative, so only the type gives direction
                t["amount"] = abs(t["amount"])
        return False  # already spending-negative; reversals keep their own sign

    typed = DEBIT_TYPES | CREDIT_TYPES | {"payment"}
    others = [t for t in txns if t["amount"] and t["bank_type"] not in typed]
    # Does the file look inverted, with spending positive and money in negative?
    inverted = any_negative and (
        mostly(debits, True) if debits else mostly(credits, False) and mostly(others, True)
    )
    if inverted:
        bank_evidence = bool(kinds & BANK_ONLY_TYPES) or any(
            h in t["description"].upper() for t in txns for h in BANK_INCOME_HINTS)
        card_evidence = card_header or any(
            t["amount"] < 0 and STRONG_CARD_PAYMENT.search(t["description"]) for t in txns)
        is_card = account_type == "credit_card" or (
            account_type is None and card_evidence and not bank_evidence)
        if is_card:
            for t in txns:
                flipped = round(-t["amount"], 2)
                t["amount"] = abs(flipped) if t["bank_type"] in CREDIT_TYPES else flipped
            return True
        if account_type is None and not bank_evidence:
            raise ValueError(
                "signs are mixed and it could be a bank or a card export. Re-run with "
                "--credit-card-input for a card, or --account-type checking for a bank account"
            )

    # Not inverted. The type gives unsigned amounts a direction; a negative stays negative,
    # except a payment or credit on a card, which is always money in.
    unknown = 0
    for t in txns:
        if t["bank_type"] in DEBIT_TYPES:
            t["amount"] = -abs(t["amount"])
        elif account_type == "credit_card" and t["bank_type"] in CREDIT_TYPES | {"payment"}:
            t["amount"] = abs(t["amount"])
        elif t["bank_type"] == "interest" and account_type == "credit_card":
            t["amount"] = -abs(t["amount"])
        elif t["amount"] > 0 and debits and t["bank_type"] not in CREDIT_TYPES:
            unknown += 1
    if unknown:
        notes.append(
            f"{label}: {unknown} positive row(s) have a type that does not say money in or out. "
            "They were read as money in. Check them."
        )
    return False


MAX_POSTING_DAYS = 14  # a charge can post this long after it first appears


def deduplicate_transactions(
    file_batches: Sequence[List[Dict[str, Any]]],
    warnings: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Remove repeated transactions while keeping genuine identical charges.

    A transaction ID counts only within its own account. The same ID with the same amount is
    one transaction. The same ID with a different amount is reported, never settled silently.
    Rows without an ID are compared by content, and two alike in one file are both kept.
    """
    by_id: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    by_text: Dict[str, Dict[str, Any]] = {}  # rows recognized only by their content
    id_text: Dict[str, Dict[str, Any]] = {}  # content of the rows that have an ID
    conflicts: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    kept: List[Dict[str, Any]] = []
    removed = repeated = 0

    for file_no, batch in enumerate(file_batches):
        per_file_occurrence: Dict[str, int] = defaultdict(int)
        for tx in batch:
            account = tx["account"].upper()
            base = f"{tx['date']}|{tx['description'].upper()}|{tx['amount']:.2f}|{account}"
            text = f"{base}|{per_file_occurrence[base]}"
            per_file_occurrence[base] += 1
            tx_id = tx.get("transaction_id")
            twin = None
            if tx_id:
                # Rows of one file that its balances prove are separate, whatever their IDs say.
                same_id = [o for o in by_id[(account, tx_id)] if not (
                    o["_file"] == file_no and o.get("verified") and tx.get("verified"))]
                for other in same_id:
                    days = abs((date.fromisoformat(other["date"]) - date.fromisoformat(tx["date"])).days)
                    if other["amount"] == tx["amount"] and days <= MAX_POSTING_DAYS:
                        twin = other
                        repeated += other["_file"] == file_no
                        break
                if twin is None and same_id:
                    conflicts.append((same_id[0], tx))
                elif twin is None:
                    twin = by_text.get(text)
            else:
                twin = by_text.get(text) or id_text.get(text)
            if twin is not None:
                twin["verified"] = twin.get("verified", False) or tx.get("verified", False)
                removed += 1
                continue
            tx_copy = dict(tx, _file=file_no)
            unique = f"{account}|id|{tx_id}|{len(by_id[(account, tx_id)])}" if tx_id else text
            tx_copy["tx_id"] = hashlib.sha256(unique.encode("utf-8")).hexdigest()[:16]
            if tx_id:
                by_id[(account, tx_id)].append(tx_copy)
                id_text[text] = tx_copy
            else:
                by_text[text] = tx_copy
            kept.append(tx_copy)

    if warnings is not None:
        for old, new in conflicts[:5]:
            warnings.append(
                f"{new['account']}: one transaction ID is used for {old['amount']:,.2f} on {old['date']} "
                f"({old['description'][:40]}) and {new['amount']:,.2f} on {new['date']}. Both are counted. "
                "If one is an updated version of the other, such as an added tip, spending is too high."
            )
        if len(conflicts) > 5:
            warnings.append(f"{len(conflicts) - 5} more transaction ID conflict(s) were found. All of those rows are counted.")
        if repeated:
            warnings.append(f"{repeated} row(s) repeated a transaction ID and amount within one file and were counted once.")
        _warn_same_id_elsewhere(kept, warnings)
    for tx in kept:
        del tx["_file"]
    kept.sort(key=lambda x: (x["date"], x["account"], x["description"], x["amount"]))
    return kept, removed


def _warn_same_id_elsewhere(kept: Sequence[Dict[str, Any]], warnings: List[str]) -> None:
    """A long ID repeated under two account names usually means the account was renamed."""
    seen: Dict[Tuple[str, str, float], Dict[str, Any]] = {}
    pairs: Counter = Counter()
    for tx in kept:
        if len(tx.get("transaction_id") or "") < 8:
            continue  # short IDs repeat between accounts by coincidence
        first = seen.setdefault((tx["transaction_id"], tx["date"], tx["amount"]), tx)
        if first["account"] != tx["account"] and first["_file"] != tx["_file"]:
            pairs[(first["account"], tx["account"])] += 1
    for (a, b), n in pairs.items():
        warnings.append(f"{a} and {b} share {n} transaction(s) with the same ID. They may be one renamed account, counted twice.")


def _usable_ids(rows: Sequence[Sequence[str]], id_col: int, content_cols: Sequence[Optional[int]]) -> bool:
    """False if the column cannot be a transaction ID, such as a customer number on every row."""
    ids, contents = set(), set()
    for r in rows:
        value = r[id_col].strip() if id_col < len(r) else ""
        if value:
            ids.add((value, *(r[c].strip() for c in content_cols[:1] if c is not None and c < len(r))))
            contents.add(tuple(r[c].strip() for c in content_cols if c is not None and c < len(r)))
    return bool(ids) and len(ids) * 2 >= len(contents)


def link_internal_transfers(transactions: List[Dict[str, Any]], max_day_gap: int = 3) -> int:
    """Detect paired opposite-sign equal-amount transactions across different accounts
    within `max_day_gap` days and tag them with `paired_transfer = True`.
    """
    by_abs_amount: Dict[float, List[int]] = defaultdict(list)
    for idx, tx in enumerate(transactions):
        amt = abs(tx["amount"])
        if amt >= 1.0:
            by_abs_amount[round(amt, 2)].append(idx)

    candidates = defaultdict(list)
    for indices in by_abs_amount.values():
        eligible = [i for i in indices if TRANSFER_HINT.search(transactions[i]["description"])
                    or transactions[i].get("source_category", "").strip().lower() in TRANSFER_CATEGORIES]
        for offset, i in enumerate(eligible):
            a = transactions[i]
            for j in eligible[offset + 1:]:
                b = transactions[j]
                if a["account"].casefold() == b["account"].casefold() or a["amount"] != -b["amount"]:
                    continue
                if abs((date.fromisoformat(a["date"]) - date.fromisoformat(b["date"])).days) <= max_day_gap:
                    candidates[i].append(j)
                    candidates[j].append(i)
    pairs = 0
    for i, matches in candidates.items():
        if len(matches) == 1 and i < matches[0] and len(candidates[matches[0]]) == 1:
            transactions[i]["paired_transfer"] = transactions[matches[0]]["paired_transfer"] = True
            pairs += 1
    return pairs


def _expand_csv_paths(paths: Sequence[Path], warnings: List[str]) -> List[Path]:
    """Expand files and folders. Anything named but unusable raises instead of vanishing."""
    out: List[Path] = []
    problems: List[str] = []
    for p in paths:
        name = mask_sensitive_numbers(p.name)
        if p.is_dir():
            files = sorted(f for f in p.iterdir() if f.is_file())
            csvs = [f for f in files if f.suffix.lower() == ".csv" and not (
                f.name == "categorized_transactions.csv" and is_own_output(f))]
            other = [f for f in files if f.suffix.lower() in (".pdf", ".xlsx", ".xls", ".ofx", ".qfx")]
            if other:
                warnings.append(
                    f"Not included from folder {name}: "
                    + ", ".join(mask_sensitive_numbers(f.name) for f in other)
                    + ". Convert each to CSV, or confirm it is already covered."
                )
            if not csvs:
                problems.append(f"{name}: folder has no CSV files")
            out.extend(csvs)
        elif not p.exists():
            problems.append(f"{name}: not found")
        elif p.suffix.lower() == ".pdf":
            problems.append(f"{name}: is a PDF; run extract_pdf.py first")
        elif p.suffix.lower() != ".csv":
            problems.append(f"{name}: unsupported file type")
        else:
            out.append(p)
    if problems:
        raise ValueError("Input problem, nothing was analyzed. " + "; ".join(problems))
    return out


def _read_pdf_check(path: Path, accept: bool, warnings: List[str]) -> Optional[Dict[str, Any]]:
    """Read what extract_pdf.py learned about this file. Blocks a failed extraction unless accepted."""
    sidecar = path.with_name(path.name + ".check.json")
    if not sidecar.exists():
        return None
    info = json.loads(sidecar.read_text(encoding="utf-8"))
    name = mask_sensitive_numbers(path.name)
    if info.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest():
        warnings.append(f"{name}: edited after PDF extraction. Confirm it matches the statement balances.")
        return {"status": "edited"}
    if info.get("status") == "unreconciled":
        if not accept:
            raise ValueError(
                f"{name}: PDF extraction does not match the statement balances. "
                "Correct the CSV, or pass --accept-unreconciled after telling the user."
            )
        warnings.append(f"{name}: used even though it does not match the statement balances.")
    elif info.get("status") == "unverified":
        warnings.append(f"{name}: the PDF rows could not be fully checked. " + " ".join(info.get("problems", [])))
    return info


def _apply_pdf_check(txns: List[Dict[str, Any]], meta: Dict[str, Any], info: Dict[str, Any]) -> None:
    """Re-check the extracted rows against the balances printed in the PDF."""
    labels = {"": {k: [(None, info[k])] for k in ("opening", "closing") if info.get(k) is not None}}
    check = reconcile(txns, labels, meta["account_kind"] == "credit_card" or info.get("account_type") == "credit_card")
    if info["status"] == "unreconciled":
        check["status"] = "mismatch"
        check["difference"] = check["difference"] or abs(info.get("difference") or 0)
        check["detail"] = check["detail"] or "PDF rows do not explain the balances"
    if info["status"] != "ok":  # some lines were unreadable or unclear, so nothing counts as proven
        for t in txns:
            t["verified"] = False
        check["rows_verified"] = 0
        check["_ledgers"] = []
        if check["status"] in ("matched", "partial"):
            check["status"] = "not_checked"
    meta["reconciliation"] = check


def _merge_overlapping_exports(
    batches: List[List[Dict[str, Any]]], metas: List[Dict[str, Any]], warnings: List[str]
) -> int:
    """Give two exports of one account the same account name so duplicates are caught.

    Files without an account column are named after the file. If their rows agree across the
    dates they share, they are the same account. If their balances contradict each other they
    are kept apart instead. Returns the number of such conflicts.
    """
    conflicts = 0

    def conflicting(i: int, j: int) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
        return [(x, y) for x in metas[i]["reconciliation"].get("_ledgers", [])
                for y in metas[j]["reconciliation"].get("_ledgers", []) if balances_conflict(x, y)]

    def keep_apart(i: int, j: int, x: Dict[str, Any], y: Dict[str, Any]) -> None:
        name = y["rows"][0]["account"]
        for t in x["rows"] + y["rows"]:
            t["verified"] = False
        if x["rows"][0]["account"] == name:
            for t in y["rows"]:
                t["account"] = f"{name} ({metas[j]['file']})"
        warnings.append(
            f"{metas[i]['file']} and {metas[j]['file']} cover the same days for {name} but state different "
            "balances. Nothing was merged. One may be wrong, or they are two accounts."
        )

    def key(t: Dict[str, Any]) -> Tuple[str, str, float]:
        return (t["date"], t["description"].upper(), t["amount"])

    for i in range(len(batches)):
        for j in range(i + 1, len(batches)):
            a, b = batches[i], batches[j]
            if not a or not b or metas[i]["account_kind"] != metas[j]["account_kind"]:
                continue
            accts_a, accts_b = {t["account"] for t in a}, {t["account"] for t in b}
            if accts_a & accts_b:
                for x, y in conflicting(i, j):
                    if x["rows"][0]["account"] == y["rows"][0]["account"]:
                        keep_apart(i, j, x, y)
                        conflicts += 1
                continue
            lo = max(min(t["date"] for t in a), min(t["date"] for t in b))
            hi = min(max(t["date"] for t in a), max(t["date"] for t in b))
            wa = Counter(key(t) for t in a if lo <= t["date"] <= hi)
            wb = Counter(key(t) for t in b if lo <= t["date"] <= hi)
            if not wa or not wb:
                continue
            shared = sum((wa & wb).values())
            smaller = min(sum(wa.values()), sum(wb.values()))
            names = f"{metas[i]['file']} and {metas[j]['file']}"
            derived = metas[i]["account_from_filename"] or metas[j]["account_from_filename"]
            identical = Counter(map(key, a)) == Counter(map(key, b))
            # Long IDs recognize the same account even when the bank reworded its rows.
            ia, ib = ({(t["transaction_id"], t["amount"]) for t in x if lo <= t["date"] <= hi
                       and len(t.get("transaction_id") or "") >= 8} for x in (a, b))
            if ia and ib and len(ia & ib) >= 0.8 * min(len(ia), len(ib)):
                identical, shared = True, len(ia & ib)
            if derived and len(accts_a) == len(accts_b) == 1 and (
                identical or (shared >= 3 and shared >= 0.8 * smaller)
            ):
                clash = conflicting(i, j)
                if clash:
                    keep_apart(i, j, *clash[0])
                    conflicts += 1
                    continue
                src, dst = (j, i) if metas[j]["account_from_filename"] else (i, j)
                account = batches[dst][0]["account"]
                for t in batches[src]:
                    t["account"] = account
                warnings.append(f"{names} overlap and were treated as one account ({shared} shared rows).")
            elif shared:
                warnings.append(f"{names} share {shared} identical row(s). Confirm they are different accounts.")
            else:
                da = Counter((k[0], k[2]) for k in wa.elements())
                db = Counter((k[0], k[2]) for k in wb.elements())
                same = sum((da & db).values())
                if same >= 5 and same >= 0.8 * smaller:
                    warnings.append(
                        f"{names} have {same} rows with matching dates and amounts but different wording. "
                        "They may be the same statement twice."
                    )
    return conflicts


def _separate_currencies(
    batches: List[List[Dict[str, Any]]], metas: List[Dict[str, Any]], currency: str, exclude: bool, warnings: List[str]
) -> None:
    """Never add two currencies together: stop, or leave the others out when asked."""
    found: Counter = Counter()
    for meta in metas:
        found.update(meta["foreign"])
    if found:
        listing = ", ".join(f"{n} {code}" for code, n in sorted(found.items()))
        total = sum(len(b) for b in batches)
        clash = any(code.startswith("contradictory") for code in found)
        if clash and not exclude:
            raise ValueError(
                f"Currency marks disagree: {listing} row(s), for example a € amount labeled USD. Nothing was analyzed. "
                "Correct the export, or leave those rows out with --exclude-other-currencies"
            )
        if sum(found.values()) == total and len(found) == 1 and not clash:
            raise ValueError(f"Every row is in {next(iter(found))}, not {currency}. Re-run with --currency.")
        if not exclude:
            raise ValueError(
                f"Mixed currencies: {listing} row(s) alongside {currency}. Nothing was converted or analyzed. "
                "Run each currency separately with --currency XXX --exclude-other-currencies"
            )
        warnings.append(f"Left out {listing} row(s). This report covers {currency} only.")
    for batch, meta in zip(batches, metas):
        if meta["foreign"]:  # the balances describe rows that are no longer here
            meta["reconciliation"] = {"status": "not_checked", "difference": None, "detail": "currencies left out",
                                      "rows": 0, "rows_verified": 0}
            for t in batch:
                t["verified"] = False
        batch[:] = [t for t in batch if not t["_foreign"]]
        for t in batch:
            del t["_foreign"]


def load_csv_inputs(
    input_paths: Sequence[Path],
    account_type: Optional[str] = None,
    credit_card_paths: Sequence[Path] = (),
    currency: str = "USD",
    accept_unreconciled: bool = False,
    exclude_other_currencies: bool = False,
    opening_balances: Optional[Dict[str, float]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Load one or more CSV files (or directories containing CSV files)."""
    warnings: List[str] = []
    # Keyed by path so a card file also found through --input is read once, as a card.
    tagged: Dict[Path, Optional[str]] = {}
    for f in _expand_csv_paths(input_paths, warnings):
        tagged.setdefault(f.resolve(), account_type)
    for f in _expand_csv_paths(credit_card_paths, warnings):
        tagged[f.resolve()] = "credit_card"

    openings = dict(opening_balances or {})
    batches: List[List[Dict[str, Any]]] = []
    file_metas: List[Dict[str, Any]] = []
    failed: List[Dict[str, str]] = []
    for f, f_type in tagged.items():
        pdf_info = _read_pdf_check(f, accept_unreconciled, warnings)
        try:
            txns, meta = parse_csv_file(
                f, account_type=f_type, currency=currency, opening_balance=openings.pop(f.name, None))
        except (ValueError, csv.Error) as exc:
            failed.append({"file": mask_sensitive_numbers(f.name), "reason": str(exc)})
            continue
        if not txns:
            failed.append({"file": mask_sensitive_numbers(f.name), "reason": "no transactions could be read"})
        if pdf_info and pdf_info["status"] != "edited":
            _apply_pdf_check(txns, meta, pdf_info)
        meta["sha256"] = hashlib.sha256(f.read_bytes()).hexdigest()
        batches.append(txns)
        file_metas.append(meta)
        warnings.extend(meta.get("notes", []))
    _separate_currencies(batches, file_metas, currency.upper(), exclude_other_currencies, warnings)
    if openings:
        raise ValueError("--opening-balance names a file that was not loaded: "
                         + ", ".join(mask_sensitive_numbers(n) for n in openings))
    for meta in file_metas:
        check = meta["reconciliation"]
        if check["status"] == "mismatch":
            off = f"balances are off by {check['difference']:,.2f}" if check["difference"] else "balances do not match"
            extra = f" {meta['rows_skipped']} unreadable row(s) may explain it." if meta["rows_skipped"] else ""
            warnings.append(f"{meta['file']}: {off} ({check['detail']}).{extra}")
    for item in failed:
        warnings.append(f"{item['file']} was not included: {item['reason']}")

    total_raw = sum(len(b) for b in batches)
    conflicts = _merge_overlapping_exports(batches, file_metas, warnings)
    warnings.extend(link_consecutive(file_metas))
    for meta, batch in zip(file_metas, batches):
        check = meta["reconciliation"]
        check.pop("_ledgers", None)
        check["rows_verified"] = sum(1 for t in batch if t["verified"])
        if check["status"] != "mismatch" and batch:
            check["status"] = ("matched" if check["rows_verified"] == len(batch)
                               else "partial" if check["rows_verified"] else "not_checked")
        for t in batch:
            t.pop("_balance", None)
    deduped, removed = deduplicate_transactions(batches, warnings)
    transfer_pairs = link_internal_transfers(deduped)
    info = {
        "files_processed": file_metas,
        "files_failed": failed,
        "warnings": warnings,
        "conflicting_statements": conflicts,
        "total_rows_raw": total_raw,
        "total_rows_kept": len(deduped),
        "duplicates_removed": removed,
        "paired_transfer_sets": transfer_pairs,
    }
    return deduped, info
