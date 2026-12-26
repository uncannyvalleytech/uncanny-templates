#!/usr/bin/env python3
"""Multi-tier PDF bank statement extractor -> normalized CSV.

Fallback chain:
  1. pdfplumber (preferred: layout-preserving text + tables)
  2. pypdf
  3. pymupdf (fitz)
  4. pdftotext CLI (-layout)
  5. Returns {"status": "needs_agent_fallback"} so the agent can use native PDF/vision reading.

Status: ok (balances match), unverified (could not be checked), unreconciled (does not match),
needs_year, password_protected, needs_agent_fallback, error.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from integrity import BALANCE_ROW_RE, SUMMARY_ROW_RE, reconcile  # noqa: E402
from parse_statements import mask_sensitive_numbers, parse_amount  # noqa: E402

_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
_FULL_DATE = rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}/\d{{1,2}}/(?:\d{{4}}|\d{{2}})|{_MONTH}\s+\d{{1,2}},?\s+\d{{4}})"
_ANY_DATE = rf"(?:{_FULL_DATE}|\d{{1,2}}/\d{{1,2}}|{_MONTH}\s+\d{{1,2}})"
AMT_TOKEN = (
    r"(?:[+\-−]\s(?=[£$€]))?[+\-−]?(?:[£$€]\s?)?[+\-−]?\(?[£$€]?(?:\d{1,3}(?:,\d{3})+|\d+)?\.\d{2}\)?-?(?:\s?(?:CR|DR)\b)?"
)
DATE_LINE_RE = re.compile(
    rf"^\s*({_ANY_DATE})\s+(?:{_ANY_DATE}\s+)?(\S.*?)\s+({AMT_TOKEN})(?:\s+({AMT_TOKEN}))?\s*$", re.I
)
CANDIDATE_RE = re.compile(rf"^\s*{_ANY_DATE}\s.*\d\.\d{{2}}(?!\d)", re.I)
PERIOD_RE = re.compile(rf"({_ANY_DATE})\s*(?:-|–|—|to|through|thru)\s*({_FULL_DATE})", re.I)
CLOSE_DATE_RE = re.compile(
    rf"(?:statement|closing|ending|period ending)\s*(?:closing\s*)?(?:date|balance)?\s*(?:on|as of|:)?\s*({_FULL_DATE})", re.I
)
_BAL_TAIL = rf"(?:[^\n$£€\d]{{0,35}}|\s+(?:on|as\s+of)\s+[A-Za-z0-9,/\-\s]{{1,25}})?[:\s]+({AMT_TOKEN})"
OPENING_RE = re.compile(r"(?:opening|beginning|previous)\s+balance" + _BAL_TAIL, re.IGNORECASE)
CLOSING_RE = re.compile(r"(?:closing|ending|new)\s+balance" + _BAL_TAIL, re.IGNORECASE)
CARD_STATEMENT_RE = re.compile(
    r"minimum payment|credit limit|credit line|payment due date|cash advance|previous balance[\s\S]*new balance", re.I
)
SECTION_IN_RE = re.compile(
    r"^(?:(?:electronic |other |direct |atm )*(?:deposits?|credits?|additions?)\b(?!.*(?:withdrawals|debits))"
    r"|payments?(?:,| and| &)?\s*(?:other )?credits\b|payments received\b|interest (?:paid|earned)\b)", re.I
)
SECTION_OUT_RE = re.compile(
    r"^(?:(?:electronic |other |atm |atm & debit card |atm and debit card |debit card )*"
    r"(?:withdrawals?|debits?|subtractions?|purchases?|payments)\b(?!.*(?:deposits|credits))"
    r"|checks(?: paid)?\b|(?:service )?fees\b|fees charged\b|interest charged\b)", re.I
)
SECTION_MIXED_RE = re.compile(r"^(?:transaction(?:s| history| detail)?|account activity|daily .*balance)\b", re.I)


def _with_pdfplumber(path: Path) -> str:
    import pdfplumber  # type: ignore

    with pdfplumber.open(str(path)) as pdf:
        return "\n".join(p.extract_text(layout=True) or p.extract_text() or "" for p in pdf.pages)


def _with_pypdf(path: Path) -> str:
    import pypdf  # type: ignore

    return "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(str(path)).pages)


def _with_pymupdf(path: Path) -> str:
    import fitz  # type: ignore

    return "\n".join(p.get_text("text") for p in fitz.open(str(path)))


def _with_pdftotext(path: Path) -> str:
    if not shutil.which("pdftotext"):
        raise ImportError("pdftotext")
    proc = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "pdftotext failed")
    return proc.stdout


def _extract_text(pdf_path: Path) -> Tuple[Optional[str], Optional[str], str]:
    """Try each PDF backend in order. Returns (text, backend_name, failure_reason)."""
    reason = ""
    for name, backend in (("pdfplumber", _with_pdfplumber), ("pypdf", _with_pypdf),
                          ("pymupdf", _with_pymupdf), ("pdftotext", _with_pdftotext)):
        try:
            text = backend(pdf_path)
        except ImportError:
            continue
        except Exception as exc:  # each library raises its own types for damaged or locked files
            detail = f"{type(exc).__name__} {exc}".lower()
            if "password" in detail or "encrypt" in detail or "decrypt" in detail:
                return None, None, "password_protected"
            reason = f"{name} could not read the file ({type(exc).__name__})"
            continue
        if text.strip():
            return text, name, ""
    return None, None, reason


def _parse_full_date(raw: str) -> Optional[date]:
    t = re.sub(r"\s+", " ", raw.strip()).replace(",", "").replace(".", "")
    t = re.sub(r"^([A-Za-z]{3})[A-Za-z]*", lambda m: m.group(1).title(), t)
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%b %d %Y"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def _statement_end(text: str) -> Optional[date]:
    """Closing date from the statement period. A bare year in the fine print is never used."""
    for m in PERIOD_RE.finditer(text):
        end, start = _parse_full_date(m.group(2)), _parse_full_date(m.group(1))
        if end and (start is None or 0 <= (end - start).days <= 100):
            return end
    m = CLOSE_DATE_RE.search(text)
    return _parse_full_date(m.group(1)) if m else None


def _resolve_date(raw: str, anchor: Optional[date]) -> Optional[date]:
    """Parse a transaction date; one without a year becomes the last such day up to the anchor."""
    full = _parse_full_date(raw)
    if full:
        return full
    if anchor is None:
        return None
    for year in (anchor.year, anchor.year - 1):
        dt = _parse_full_date(f"{raw}/{year}" if "/" in raw else f"{raw} {year}")
        if dt and dt <= anchor + timedelta(days=7):
            return dt
    return None


def _balances(text: str, pattern: "re.Pattern[str]") -> List[float]:
    return sorted({v for v in (parse_amount(m.group(1)) for m in pattern.finditer(text)) if v is not None})


def parse_transactions_from_text(
    text: str,
    account_name: str,
    default_year: Optional[int] = None,
    account_type: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Return (transactions, reconciliation). Amounts always use negative = money spent."""
    text = text.replace("−", "-")
    raw_rows: List[Dict[str, Any]] = []
    # Rows often omit the symbol that the balances carry.
    marks = set(re.findall("[£€$]", text))
    page_currency = {"£": "GBP", "€": "EUR"}.get(next(iter(marks)), "") if len(marks) == 1 else ""
    unparsed = 0
    section: Optional[int] = None
    for line in text.splitlines():
        heading = re.sub(r"\s+", " ", line).strip(" *:-")
        m = DATE_LINE_RE.match(line)
        if not m:
            if CANDIDATE_RE.match(line) and not PERIOD_RE.search(line) and "balance" not in line.lower():
                unparsed += 1
            elif 0 < len(heading) < 80:
                if SECTION_MIXED_RE.match(heading) or re.match(r"deposits.*withdrawals", heading, re.I):
                    section = None
                elif re.match(r"payments?(?: \(?continued\)?)?$", heading, re.I):
                    section = 2  # money in on a card statement, money out on a bank statement
                elif SECTION_IN_RE.match(heading):
                    section = 1
                elif SECTION_OUT_RE.match(heading):
                    section = -1
            continue
        raw_dt, raw_desc, raw_amt, raw_bal = m.groups()
        desc = mask_sensitive_numbers(re.sub(r"\s+", " ", raw_desc).strip())
        if BALANCE_ROW_RE.match(desc) or SUMMARY_ROW_RE.match(desc):
            continue
        amt = parse_amount(re.sub(r"^([+\-])\s+", r"\1", raw_amt))
        if amt is None:
            unparsed += 1
            continue
        raw_rows.append({
            "currency": {"£": "GBP", "€": "EUR"}.get("".join(re.findall("[£€]", raw_amt))[:1], page_currency),
            "raw_date": raw_dt, "description": desc, "amount": amt, "section": section,
            "signed": bool(re.search(r"[+\-(]|CR|DR", raw_amt, re.I)),
            "balance": parse_amount(raw_bal) if raw_bal else None,
        })

    # --- dates
    anchor = _statement_end(text)
    if anchor is None and default_year:
        months = {int(r["raw_date"].split("/")[0]) for r in raw_rows if re.match(r"\d{1,2}/\d{1,2}$", r["raw_date"])}
        months |= {datetime.strptime(r["raw_date"][:3].title(), "%b").month for r in raw_rows if r["raw_date"][0].isalpha()}
        crosses_year = bool(months & {1, 2, 3}) and bool(months & {10, 11, 12})
        anchor = date(default_year, 6, 30) if crosses_year else date(default_year, 12, 31)
    needs_year = False
    for r in raw_rows:
        r["date"] = _resolve_date(r["raw_date"], anchor)
        if r["date"] is None:
            if anchor is None:
                needs_year = True
            else:
                unparsed += 1
    rows = [r for r in raw_rows if r["date"]]

    # --- balances and signs
    # A dated "New Balance" line is a shoe store purchase or a summary line, so set it aside first.
    summary_text = "\n".join(
        line for line in text.splitlines()
        if not ((m := DATE_LINE_RE.match(line)) and re.match(r"new balance\b", m.group(2), re.I)))
    openings, closings = _balances(summary_text, OPENING_RE), _balances(summary_text, CLOSING_RE)
    unclear_store = 0
    for r in [r for r in rows if r["description"].lower() == "new balance" and not r["signed"] and r["balance"] is None]:
        others = [abs(x["amount"]) if x["signed"] and x["amount"] > 0 else x["amount"] for x in rows if x is not r]
        proves = len(openings) == 1 and not closings and any(
            abs(openings[0] + k * sum(others) - r["amount"]) <= 0.005 for k in (1, -1))
        if r["amount"] in closings or proves:
            rows.remove(r)
            closings = sorted({*closings, r["amount"]})
        else:
            unclear_store += 1
            r["section"] = r["section"] or -1
    opening = openings[0] if len(openings) == 1 else None
    closing = closings[0] if len(closings) == 1 else None
    is_card = account_type == "credit_card" or (account_type is None and bool(CARD_STATEMENT_RE.search(text)))

    unknown_signs = 0
    prev = opening
    for r in rows:
        amt, sign = r["amount"], None
        if r["balance"] is not None and prev is not None and not r["signed"]:
            if abs(prev - abs(amt) - r["balance"]) <= 0.02:
                sign = -1
            elif abs(prev + abs(amt) - r["balance"]) <= 0.02:
                sign = 1
            if sign and is_card:
                sign = -sign  # a rising card balance is spending
        if sign is None and r["signed"]:
            sign = (1 if amt > 0 else -1) * (-1 if is_card else 1)
        if sign is None and r["section"]:
            sign = (1 if is_card else -1) if r["section"] == 2 else r["section"]
        if sign is None and is_card:
            sign = -1
        if sign is None:
            unknown_signs += 1
            sign = 1
            prev = None
        r["final"] = round(sign * abs(amt), 2)
        if r["balance"] is not None:
            prev = r["balance"]
        elif prev is not None:
            prev = round(prev + (-r["final"] if is_card else r["final"]), 2)

    def gap(total: float) -> Optional[float]:
        if opening is None or closing is None:
            return None
        return round(closing - (opening + (-total if is_card else total)), 2)

    net = round(sum(r["final"] for r in rows), 2)
    # Some card issuers already print purchases as negatives; trust whichever way balances.
    if is_card and gap(net) not in (None, 0.0) and all(r["signed"] or r["balance"] is None for r in rows):
        alt = round(sum(r["amount"] for r in rows), 2)
        if any(r["signed"] for r in rows) and abs(gap(alt) or 0) <= 0.02:
            for r in rows:
                r["final"] = r["amount"]
            net = alt

    # A missed heading can leave purchases under "payments"; on a card, unsigned means spending.
    if is_card and abs(gap(net) or 0) > 0.02:
        guess = [round(-r["amount"], 2) if r["signed"] else -abs(r["amount"]) for r in rows]
        if abs(gap(round(sum(guess), 2)) or 0) <= 0.02:
            for r, value in zip(rows, guess):
                r["final"] = value
            net = round(sum(guess), 2)

    diff = gap(net)
    problems: List[str] = []
    if needs_year:
        problems.append("Some dates have no year and no statement period was found. Re-run with --year.")
    if unparsed:
        problems.append(f"{unparsed} dated line(s) with an amount could not be read.")
    if unknown_signs:
        problems.append(f"{unknown_signs} row(s) have no clear direction (money in or out).")
    if unclear_store:
        problems.append(f"{unclear_store} \"New Balance\" line(s) were read as purchases. Confirm they are not a balance.")
    if len(openings) > 1 or len(closings) > 1:
        problems.append("Several different balances were found; the PDF may cover more than one account.")
    if diff is not None and abs(diff) > 0.02:
        problems.append(f"Rows miss the closing balance by {diff:,.2f}.")
    # One continuous check: opening balance, every running balance, closing balance.
    labels = {"": {k: [(None, v)] for k, v in (("opening", opening), ("closing", closing)) if v is not None}}
    check = reconcile([{"date": r["date"].isoformat(), "amount": r["final"], "account": "", "_balance": r["balance"]}
                       for r in rows], labels, is_card)
    if check["status"] == "mismatch" and not (diff and abs(diff) > 0.02):
        problems.append(f"Printed balances contradict each other by {check['difference']:,.2f}.")
    balanced = {"matched": True, "mismatch": False}.get(check["status"])
    reconciliation: Dict[str, Any] = {
        "statement_end": anchor.isoformat() if anchor else None,
        "account_type": "credit_card" if is_card else "bank",
        "opening_balance": opening,
        "closing_balance": closing,
        "net_extracted": net,
        "discrepancy": diff,
        "balanced": balanced,
        "rows_verified": check["rows_verified"],
        "problems": problems,
        "needs_year": needs_year,
    }
    txns = [{"date": r["date"].isoformat(), "description": r["description"],
             "amount": r["final"], "account": account_name, "currency": r["currency"]} for r in rows]
    return txns, reconciliation


def extract_pdf_to_csv(
    pdf_path: Path,
    output_csv: Path,
    account_name: Optional[str] = None,
    year: Optional[int] = None,
    account_type: Optional[str] = None,
) -> Dict[str, Any]:
    if not pdf_path.exists():
        return {"status": "error", "error": f"File not found: {pdf_path}"}

    if output_csv.exists():
        sidecar = output_csv.with_name(output_csv.name + ".check.json")
        ours = sidecar.exists() and json.loads(sidecar.read_text(encoding="utf-8")).get("sha256") == hashlib.sha256(
            output_csv.read_bytes()).hexdigest()
        if not ours:
            return {"status": "error", "error": "The output file exists and was not made by this tool, or was edited "
                    "since. Choose a different --output."}

    text, backend, failure = _extract_text(pdf_path)
    if failure == "password_protected":
        return {
            "status": "password_protected",
            "reason": "This PDF is locked. Ask the user for an unlocked copy. Never ask for the password.",
            "input": mask_sensitive_numbers(pdf_path.name),
        }
    if text is None:
        return {
            "status": "needs_agent_fallback",
            "reason": (
                "No PDF extraction library (pdfplumber/pypdf/pymupdf/pdftotext) is available, "
                "or the PDF has no selectable text layer (scanned image). "
                + (failure + ". " if failure else "")
                + "Run with `uv run --with pdfplumber` or use native agent PDF/vision extraction."
            ),
            "input": mask_sensitive_numbers(pdf_path.name),
        }

    acct = account_name or mask_sensitive_numbers(pdf_path.stem.replace("_", " ").replace("-", " ").title())
    txns, recon = parse_transactions_from_text(text, acct, default_year=year, account_type=account_type)
    if recon["needs_year"]:
        return {"status": "needs_year", "backend": backend, "input": mask_sensitive_numbers(pdf_path.name),
                "reason": "Transaction dates have no year. Re-run with --year set to the statement's closing year."}
    if not txns:
        return {
            "status": "needs_agent_fallback",
            "backend": backend,
            "reason": "Extracted PDF text, but no standard date/amount transaction rows matched. Use native agent PDF extraction.",
            "input": mask_sensitive_numbers(pdf_path.name),
            "reconciliation": recon,
        }

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    with output_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["date", "description", "amount", "account", "currency"])
        writer.writeheader()
        writer.writerows(txns)

    if recon["balanced"] is False:
        status = "unreconciled"
    elif recon["balanced"] is None or recon["problems"]:
        status = "unverified"
    else:
        status = "ok"
    # The pipeline reads this and refuses an extraction that does not balance.
    output_csv.with_name(output_csv.name + ".check.json").write_text(json.dumps({
        "status": status, "problems": recon["problems"], "account_type": recon["account_type"],
        "opening": recon["opening_balance"], "closing": recon["closing_balance"], "difference": recon["discrepancy"],
        "sha256": hashlib.sha256(output_csv.read_bytes()).hexdigest(),
    }) + "\n", encoding="utf-8")

    return {
        "status": status,
        "backend": backend,
        "input": mask_sensitive_numbers(pdf_path.name),
        "output_csv": str(output_csv),
        "rows_extracted": len(txns),
        "reconciliation": recon,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract transactions from a PDF bank statement to CSV.")
    parser.add_argument("--input", required=True, help="Path to PDF statement")
    parser.add_argument("--output", required=True, help="Path to output CSV")
    parser.add_argument("--account", default=None, help="Optional account name override")
    parser.add_argument("--year", type=int, default=None, help="Closing year, when the PDF shows no statement period")
    parser.add_argument("--account-type", choices=["checking", "credit_card"], default=None)
    args = parser.parse_args()

    result = extract_pdf_to_csv(Path(args.input), Path(args.output), args.account, args.year, args.account_type)
    print(json.dumps(result, indent=2))
    return 1 if result["status"] == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
