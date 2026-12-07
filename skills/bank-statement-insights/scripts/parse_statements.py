#!/usr/bin/env python3
"""Multi-bank CSV parser, normalizer, deduplicator, and transfer matcher.

Zero external dependencies (Python 3.9+ standard library only).
Canonical sign convention:
  - Negative amount = outflow / spending / debit
  - Positive amount = inflow / income / credit / refund
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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
TYPE_HEADERS = ("type", "transaction type", "dr/cr", "debit/credit")
ACCOUNT_HEADERS = (
    "account", "account name", "card", "account number",
    "credit card", "debit card", "card member", "card number",
)

DATE_FORMATS_MDY = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%d/%m/%Y",
    "%d/%m/%y",
    "%Y/%m/%d",
    "%b %d, %Y",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%m-%d-%Y",
    "%d-%m-%Y",
)

DATE_FORMATS_DMY = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d/%m/%y",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%Y/%m/%d",
    "%b %d, %Y",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d-%m-%Y",
    "%m-%d-%Y",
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

TRANSFER_DESC_HINTS = (
    "TRANSFER", "XFER", "PAYMENT", "AUTOPAY", "PMT", "PYMT",
    "EPAYMENT", "THANK YOU", "ACH", "ZELLE", "VENMO", "PAYPAL",
    "CASH APP", "CREDIT CRD", "APPLECARD", "CHECKING", "SAVINGS",
    "BROKERAGE", "ONLINE PMT",
)

DAY_FIRST_CURRENCIES = {
    "GBP", "EUR", "AUD", "NZD", "CHF", "SEK", "NOK", "DKK", "INR", "SGD",
}

CURRENCY_TOKEN_RE = re.compile(
    r"(?:US\$|CA\$|AU\$|C\$|A\$|\b(?:USD|GBP|EUR|CAD|AUD|JPY|CHF|NZD|SEK|NOK|DKK|INR|MXN|SGD|HKD)\b|[$£€¥₹])",
    re.IGNORECASE,
)


def mask_sensitive_numbers(text: str) -> str:
    """Mask SSNs, delimited card numbers, and 8+ digit sequences keeping last 4 digits."""
    if not text:
        return ""
    masked = re.sub(r"\b\d{3}-\d{2}-(\d{4})\b", r"•••-••-\1", text)
    masked = re.sub(r"\b(?:\d{4}[-\s]){2,3}(\d{4})\b", r"••••\1", masked)
    return re.sub(r"\b(\d{4,})(\d{4})\b", lambda m: f"••••{m.group(2)}", masked)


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
    if not s or s.lower() in ("-", "--", "n/a", "null", "none", "pending"):
        return None

    # Strip recognized currency prefixes/codes first so "$-45.20" and "USD -100.50" work
    s = CURRENCY_TOKEN_RE.sub("", s).strip()

    negative = False
    dr_match = re.search(r"\b(CR|DR)\b", s, re.IGNORECASE)
    if dr_match:
        if dr_match.group(1).upper() == "DR":
            negative = True
        s = (s[:dr_match.start()] + s[dr_match.end():]).strip()

    if re.search(r"[A-Za-z]", s):
        return None

    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1].strip()
    if s.endswith("-"):
        negative = True
        s = s[:-1].strip()
    if s.startswith("-"):
        negative = True
        s = s[1:].strip()
    elif s.startswith("+"):
        s = s[1:].strip()

    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1].strip()

    # Remove spaces and any remaining non-numeric symbols
    s = re.sub(r"[^\d.,]", "", s)
    if not s:
        return None
    # Handle European decimal comma (e.g. 1.234,56 -> 1234.56)
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) == 2:
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    try:
        val = float(s)
    except ValueError:
        return None
    return -abs(val) if negative else val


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
        if any(h in desc_u for h in CC_PAYMENT_HINTS):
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
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Parse a single bank or credit card CSV into normalized transaction dicts."""
    text = _read_text_with_fallback(path)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], {"file": str(path), "rows_parsed": 0, "signs_flipped": False}

    delimiter = _detect_delimiter(lines)
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    rows = list(reader)
    header_idx, headers = _find_header_row(rows)
    headers_lower = [h.lower().strip() for h in headers]

    date_col = _match_col(headers_lower, DATE_HEADERS)
    desc_col = _match_col(headers_lower, DESC_HEADERS)
    type_col = _match_col(headers_lower, TYPE_HEADERS)
    acct_col = _match_col(headers_lower, ACCOUNT_HEADERS)
    excluded_cols = {c for c in (date_col, desc_col, type_col, acct_col) if c is not None}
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
    skipped = 0
    type_col_governed = False
    split_cols_used = (debit_col is not None) or (credit_col is not None)

    for row in rows[header_idx + 1:]:
        if not row or all(not c.strip() for c in row):
            continue

        def get_cell(idx: Optional[int]) -> str:
            if idx is None or idx >= len(row):
                return ""
            return row[idx].strip()

        dt = parse_date(get_cell(date_col), day_first=day_first)
        if dt is None:
            skipped += 1
            continue

        raw_desc = get_cell(desc_col) or "Unknown Transaction"
        clean_desc = mask_sensitive_numbers(re.sub(r"\s+", " ", raw_desc).strip())

        amount: Optional[float] = None
        if split_cols_used:
            deb = parse_amount(get_cell(debit_col)) if debit_col is not None else None
            cred = parse_amount(get_cell(credit_col)) if credit_col is not None else None
            if deb is not None and deb != 0:
                amount = -abs(deb)
            elif cred is not None and cred != 0:
                amount = abs(cred)
            elif deb == 0 and cred == 0:
                amount = 0.0
        if amount is None and amt_col is not None:
            amount = parse_amount(get_cell(amt_col))
            if amount is not None and type_col is not None:
                tx_type = get_cell(type_col).lower()
                if tx_type in ("debit", "dr", "withdrawal", "sale", "purchase", "fee", "charge"):
                    if amount > 0:
                        amount = -amount
                    type_col_governed = True
                elif tx_type in ("credit", "cr", "deposit", "refund", "payment", "return", "adjustment"):
                    if amount < 0:
                        amount = abs(amount)
                    type_col_governed = True

        if amount is None:
            skipped += 1
            continue

        acct = mask_sensitive_numbers(get_cell(acct_col)) if acct_col is not None else ""
        acct = acct or default_account

        parsed.append({
            "date": dt.isoformat(),
            "description": clean_desc,
            "amount": round(amount, 2),
            "account": acct,
            "source_file": path.name,
        })

    if type_col_governed or split_cols_used:
        flipped = False
    else:
        acct_label = f"{path.stem} {' '.join({t['account'] for t in parsed})}"
        flipped = _maybe_flip_credit_card_signs(parsed, account_type, account_label=acct_label)
    meta = {
        "file": str(path),
        "account": default_account,
        "rows_parsed": len(parsed),
        "rows_skipped": skipped,
        "signs_flipped": flipped,
    }
    return parsed, meta


def deduplicate_transactions(
    file_batches: Sequence[List[Dict[str, Any]]],
) -> Tuple[List[Dict[str, Any]], int]:
    """Deduplicate transactions across overlapping statement exports while preserving
    legitimate identical same-day charges within a single file.
    """
    seen_keys = set()
    kept: List[Dict[str, Any]] = []
    removed = 0

    for batch in file_batches:
        per_file_occurrence: Dict[str, int] = defaultdict(int)
        for tx in batch:
            base = f"{tx['date']}|{tx['description'].upper()}|{tx['amount']:.2f}|{tx['account'].upper()}"
            occ = per_file_occurrence[base]
            per_file_occurrence[base] += 1
            fp = hashlib.sha256(f"{base}|{occ}".encode("utf-8")).hexdigest()[:16]
            if fp in seen_keys:
                removed += 1
                continue
            seen_keys.add(fp)
            tx_copy = dict(tx)
            tx_copy["tx_id"] = fp
            kept.append(tx_copy)

    kept.sort(key=lambda x: (x["date"], x["account"], x["description"], x["amount"]))
    return kept, removed


def link_internal_transfers(transactions: List[Dict[str, Any]], max_day_gap: int = 3) -> int:
    """Detect paired opposite-sign equal-amount transactions across different accounts
    within `max_day_gap` days and tag them with `paired_transfer = True`.
    """
    by_abs_amount: Dict[float, List[int]] = defaultdict(list)
    for idx, tx in enumerate(transactions):
        amt = abs(tx["amount"])
        if amt >= 1.0:
            by_abs_amount[round(amt, 2)].append(idx)

    matched_indices = set()
    pairs = 0
    for amt, indices in by_abs_amount.items():
        if len(indices) < 2:
            continue
        for i in range(len(indices)):
            idx_a = indices[i]
            if idx_a in matched_indices:
                continue
            a = transactions[idx_a]
            da = date.fromisoformat(a["date"])
            for j in range(i + 1, len(indices)):
                idx_b = indices[j]
                if idx_b in matched_indices:
                    continue
                b = transactions[idx_b]
                if a["account"] == b["account"]:
                    continue
                if round(a["amount"] + b["amount"], 2) != 0.0:
                    continue
                db = date.fromisoformat(b["date"])
                if abs((da - db).days) <= max_day_gap:
                    desc_a_u = a["description"].upper()
                    desc_b_u = b["description"].upper()
                    if not (
                        any(h in desc_a_u for h in TRANSFER_DESC_HINTS)
                        or any(h in desc_b_u for h in TRANSFER_DESC_HINTS)
                    ):
                        continue
                    a["paired_transfer"] = True
                    b["paired_transfer"] = True
                    matched_indices.add(idx_a)
                    matched_indices.add(idx_b)
                    pairs += 1
                    break
    return pairs


def _expand_csv_paths(paths: Sequence[Path]) -> List[Path]:
    out: List[Path] = []
    for p in paths:
        if p.is_dir():
            out.extend(sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() == ".csv"))
        elif p.is_file() and p.suffix.lower() == ".csv":
            out.append(p)
    return out


def load_csv_inputs(
    input_paths: Sequence[Path],
    account_type: Optional[str] = None,
    credit_card_paths: Sequence[Path] = (),
    currency: str = "USD",
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Load one or more CSV files (or directories containing CSV files)."""
    tagged_files: List[Tuple[Path, Optional[str]]] = [
        (f, account_type) for f in _expand_csv_paths(input_paths)
    ]
    for f in _expand_csv_paths(credit_card_paths):
        tagged_files.append((f, "credit_card"))

    batches: List[List[Dict[str, Any]]] = []
    file_metas: List[Dict[str, Any]] = []
    total_raw = 0
    for f, f_type in tagged_files:
        txns, meta = parse_csv_file(f, account_type=f_type, currency=currency)
        batches.append(txns)
        file_metas.append(meta)
        total_raw += len(txns)

    deduped, removed = deduplicate_transactions(batches)
    transfer_pairs = link_internal_transfers(deduped)
    info = {
        "files_processed": file_metas,
        "total_rows_raw": total_raw,
        "total_rows_kept": len(deduped),
        "duplicates_removed": removed,
        "paired_transfer_sets": transfer_pairs,
    }
    return deduped, info
