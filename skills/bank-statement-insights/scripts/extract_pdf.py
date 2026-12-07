#!/usr/bin/env python3
"""Multi-tier PDF bank statement extractor -> normalized CSV.

Fallback chain:
  1. pdfplumber (preferred: layout-preserving text + tables)
  2. pypdf
  3. pymupdf (fitz)
  4. pdftotext CLI (-layout)
  5. Returns {"status": "needs_agent_fallback"} so the agent can use native PDF/vision reading.

Also parses Opening/Closing balance lines when present and computes a reconciliation check.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from parse_statements import mask_sensitive_numbers, parse_amount  # noqa: E402

AMT_TOKEN = r"[+\-]?[£$€]?\(?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}\)?-?"
DATE_LINE_RE = re.compile(
    rf"^\s*(\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?|[A-Za-z]{{3}}\s+\d{{1,2}}(?:,?\s+\d{{4}})?)\s+(.+?)\s+({AMT_TOKEN})(?:\s+({AMT_TOKEN}))?\s*$"
)
YEAR_RE = re.compile(r"\b(20\d{2})\b")
OPENING_RE = re.compile(
    rf"(?:opening|beginning|previous)\s+balance(?:[^\n$£€\d]{{0,35}}|\s+(?:on|as\s+of)\s+[A-Za-z0-9,/\-\s]{{1,25}})?[:\s]+({AMT_TOKEN})",
    re.IGNORECASE,
)
CLOSING_RE = re.compile(
    rf"(?:closing|ending|new)\s+balance(?:[^\n$£€\d]{{0,35}}|\s+(?:on|as\s+of)\s+[A-Za-z0-9,/\-\s]{{1,25}})?[:\s]+({AMT_TOKEN})",
    re.IGNORECASE,
)


def _extract_text(pdf_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Try available PDF backends in order. Returns (text, backend_name)."""
    # Tier 1: pdfplumber
    try:
        import pdfplumber  # type: ignore

        pages = []
        with pdfplumber.open(str(pdf_path)) as pdf:
            for page in pdf.pages:
                pages.append(page.extract_text(layout=True) or page.extract_text() or "")
        return "\n".join(pages), "pdfplumber"
    except ImportError:
        pass

    # Tier 2: pypdf
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(str(pdf_path))
        pages = [p.extract_text() or "" for p in reader.pages]
        return "\n".join(pages), "pypdf"
    except ImportError:
        pass

    # Tier 3: pymupdf (fitz)
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(pdf_path))
        pages = [p.get_text("text") for p in doc]
        return "\n".join(pages), "pymupdf"
    except ImportError:
        pass

    # Tier 4: pdftotext CLI
    if shutil.which("pdftotext"):
        proc = subprocess.run(
            ["pdftotext", "-layout", str(pdf_path), "-"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout, "pdftotext"

    return None, None


def _parse_pdf_date(raw: str, default_year: int) -> Tuple[Optional[date], bool]:
    s = re.sub(r"\s+", " ", raw.strip())
    # Normalize uppercase month abbreviations (e.g., "JAN 03" -> "Jan 03")
    s_norm = re.sub(r"^([A-Za-z]{3})\b", lambda m: m.group(1).title(), s)
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%b %d, %Y", "%b %d %Y"):
        try:
            return datetime.strptime(s_norm, fmt).date(), True
        except ValueError:
            continue
    for cand, fmt in ((f"{s_norm}/{default_year}", "%m/%d/%Y"), (f"{s_norm} {default_year}", "%b %d %Y")):
        try:
            return datetime.strptime(cand, fmt).date(), False
        except ValueError:
            continue
    return None, False


def parse_transactions_from_text(
    text: str,
    account_name: str,
    default_year: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    years_found = sorted({int(y) for y in YEAR_RE.findall(text)})
    base_year = default_year or (years_found[0] if years_found else datetime.now().year)

    opening_bal = None
    closing_bal = None
    m_open = OPENING_RE.search(text)
    if m_open:
        opening_bal = parse_amount(m_open.group(1))
    m_close = CLOSING_RE.search(text)
    if m_close:
        closing_bal = parse_amount(m_close.group(1))

    active_year = base_year
    prev_month: Optional[int] = None
    prev_bal: Optional[float] = opening_bal
    txns: List[Dict[str, Any]] = []

    for line in text.splitlines():
        m = DATE_LINE_RE.match(line)
        if not m:
            continue
        raw_dt, raw_desc, raw_amt, raw_bal = m.group(1), m.group(2), m.group(3), m.group(4)
        desc = mask_sensitive_numbers(re.sub(r"\s+", " ", raw_desc).strip())
        # Skip balance summary lines accidentally matching date pattern
        if desc.lower() in ("opening balance", "beginning balance", "closing balance", "ending balance"):
            continue

        dt, has_explicit_year = _parse_pdf_date(raw_dt, active_year)
        if dt is None:
            continue
        if not has_explicit_year:
            if prev_month is not None and prev_month == 12 and dt.month == 1:
                active_year += 1
                dt, _ = _parse_pdf_date(raw_dt, active_year)
                if dt is None:
                    continue
            elif prev_month is None and len(years_found) >= 2 and dt.month >= 10:
                active_year = years_found[0]
                dt, _ = _parse_pdf_date(raw_dt, active_year)
                if dt is None:
                    continue
        prev_month = dt.month

        amt = parse_amount(raw_amt)
        if amt is None:
            continue

        # Infer debit/credit sign from running balance when raw amount is unsigned
        has_explicit_sign = ("-" in raw_amt) or ("(" in raw_amt) or ("+" in raw_amt)
        if raw_bal is not None:
            curr_bal = parse_amount(raw_bal)
            if curr_bal is not None:
                if not has_explicit_sign and prev_bal is not None:
                    if abs((prev_bal - abs(amt)) - curr_bal) <= 0.02:
                        amt = -abs(amt)
                    elif abs((prev_bal + abs(amt)) - curr_bal) <= 0.02:
                        amt = abs(amt)
                prev_bal = curr_bal
        elif prev_bal is not None:
            prev_bal = round(prev_bal + amt, 2)

        txns.append({
            "date": dt.isoformat(),
            "description": desc,
            "amount": round(amt, 2),
            "account": account_name,
        })

    reconciliation: Dict[str, Any] = {
        "opening_balance": opening_bal,
        "closing_balance": closing_bal,
        "net_extracted": round(sum(t["amount"] for t in txns), 2),
        "balanced": None,
        "discrepancy": None,
    }
    if opening_bal is not None and closing_bal is not None:
        expected_close = round(opening_bal + reconciliation["net_extracted"], 2)
        diff = round(closing_bal - expected_close, 2)
        reconciliation["expected_closing_balance"] = expected_close
        reconciliation["discrepancy"] = diff
        reconciliation["balanced"] = abs(diff) <= 0.02
    elif txns and all(t["amount"] > 0 for t in txns):
        reconciliation["warning"] = (
            "All extracted amounts are positive and no opening/closing balance was matched; "
            "verify debit/credit signs."
        )

    return txns, reconciliation


def extract_pdf_to_csv(
    pdf_path: Path,
    output_csv: Path,
    account_name: Optional[str] = None,
    year: Optional[int] = None,
) -> Dict[str, Any]:
    if not pdf_path.exists():
        return {"status": "error", "error": f"File not found: {pdf_path}"}

    text, backend = _extract_text(pdf_path)
    if text is None or not text.strip():
        return {
            "status": "needs_agent_fallback",
            "reason": (
                "No PDF extraction library (pdfplumber/pypdf/pymupdf/pdftotext) is available, "
                "or the PDF has no selectable text layer (scanned image). "
                "Run with `uv run --with pdfplumber` or use native agent PDF/vision extraction."
            ),
            "input": str(pdf_path),
        }

    acct = account_name or mask_sensitive_numbers(pdf_path.stem.replace("_", " ").replace("-", " ").title())
    txns, recon = parse_transactions_from_text(text, acct, default_year=year)
    if not txns:
        return {
            "status": "needs_agent_fallback",
            "backend": backend,
            "reason": "Extracted PDF text, but no standard date/amount transaction rows matched. Use native agent PDF extraction.",
            "input": str(pdf_path),
            "reconciliation": recon,
        }

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    with output_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["date", "description", "amount", "account"])
        writer.writeheader()
        writer.writerows(txns)

    return {
        "status": "ok",
        "backend": backend,
        "input": str(pdf_path),
        "output_csv": str(output_csv),
        "rows_extracted": len(txns),
        "reconciliation": recon,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract transactions from a PDF bank statement to CSV.")
    parser.add_argument("--input", required=True, help="Path to PDF statement")
    parser.add_argument("--output", required=True, help="Path to output CSV")
    parser.add_argument("--account", default=None, help="Optional account name override")
    parser.add_argument("--year", type=int, default=None, help="Optional default year for MM/DD dates")
    args = parser.parse_args()

    result = extract_pdf_to_csv(Path(args.input), Path(args.output), args.account, args.year)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] in ("ok", "needs_agent_fallback") else 1


if __name__ == "__main__":
    raise SystemExit(main())
