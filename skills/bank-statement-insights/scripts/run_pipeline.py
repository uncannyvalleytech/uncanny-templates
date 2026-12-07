#!/usr/bin/env python3
"""Unified CLI entry point for bank-statement-insights.

Orchestrates:
  1. Optional persistent rule updates (--update-rules)
  2. Multi-bank CSV parsing, normalization, deduplication, and transfer linking
  3. Categorization (user rules override default rules)
  4. Financial metrics & anomaly/recurring analysis
  5. Output generation: report.md, dashboard.html, categorized_transactions.csv,
     metrics.json, and uncategorized_summary.json

Zero external dependencies (Python 3.9+ standard library only).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
DEFAULT_RULES_PATH = SKILL_DIR / "assets" / "default_rules.json"
DASHBOARD_TEMPLATE_PATH = SKILL_DIR / "assets" / "dashboard_template.html"

sys.path.insert(0, str(SCRIPT_DIR))
from analyze import analyze_transactions  # noqa: E402
from categorize import categorize_transactions, load_rules, save_user_rules  # noqa: E402
from parse_statements import load_csv_inputs  # noqa: E402
from render_outputs import (  # noqa: E402
    render_categorized_csv,
    render_html_dashboard,
    render_markdown_report,
)


def run_pipeline(
    input_paths: List[Path],
    out_dir: Path,
    rules_path: Optional[Path] = None,
    update_rules_path: Optional[Path] = None,
    currency: str = "USD",
    account_type: Optional[str] = None,
    credit_card_paths: Optional[List[Path]] = None,
) -> Dict[str, Any]:
    rules_update_info = None
    if update_rules_path is not None:
        if rules_path is None:
            raise ValueError("--rules must be provided when using --update-rules.")
        new_rules_raw = json.loads(update_rules_path.read_text(encoding="utf-8"))
        new_rules = new_rules_raw.get("rules", new_rules_raw) if isinstance(new_rules_raw, dict) else new_rules_raw
        rules_update_info = save_user_rules(rules_path, new_rules)

    transactions, parse_info = load_csv_inputs(
        input_paths,
        account_type=account_type,
        credit_card_paths=credit_card_paths or [],
        currency=currency,
    )
    if not transactions:
        raise ValueError("No valid transactions found in the provided CSV input(s).")

    rules = load_rules(DEFAULT_RULES_PATH, rules_path)
    categorized, uncat_summary = categorize_transactions(transactions, rules)
    metrics, flagged_txns = analyze_transactions(categorized, parse_info, currency=currency)

    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "report.md"
    dashboard_path = out_dir / "dashboard.html"
    csv_path = out_dir / "categorized_transactions.csv"
    metrics_path = out_dir / "metrics.json"
    uncat_path = out_dir / "uncategorized_summary.json"

    render_markdown_report(metrics, report_path)
    render_html_dashboard(metrics, flagged_txns, DASHBOARD_TEMPLATE_PATH, dashboard_path)
    render_categorized_csv(flagged_txns, csv_path)
    metrics_path.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    uncat_path.write_text(json.dumps(uncat_summary, indent=2) + "\n", encoding="utf-8")

    return {
        "status": "ok",
        "period": metrics["period"],
        "summary": metrics["summary"],
        "data_quality": metrics["data_quality"],
        "uncategorized_merchants_count": len(uncat_summary),
        "rules_update": rules_update_info,
        "outputs": {
            "report_md": str(report_path),
            "dashboard_html": str(dashboard_path),
            "categorized_csv": str(csv_path),
            "metrics_json": str(metrics_path),
            "uncategorized_summary_json": str(uncat_path),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze bank & credit card CSV statements.")
    parser.add_argument(
        "--input",
        action="append",
        default=[],
        help="Path to a CSV statement file or directory of CSVs (can be repeated).",
    )
    parser.add_argument(
        "--credit-card-input",
        action="append",
        default=[],
        help="Path to a credit card CSV statement (forces credit_card sign handling per file).",
    )
    parser.add_argument("--out-dir", required=True, help="Directory to write report, dashboard, and CSV outputs.")
    parser.add_argument("--rules", default=None, help="Path to persistent user merchant_rules.json.")
    parser.add_argument(
        "--update-rules",
        default=None,
        help="Path to JSON file containing new merchant rules to merge into --rules before running.",
    )
    parser.add_argument("--currency", default="USD", help="3-letter currency code (default: USD).")
    parser.add_argument(
        "--account-type",
        choices=["checking", "credit_card"],
        default=None,
        help="Optional sign-convention hint if auto-detection needs an override.",
    )
    args = parser.parse_args()
    if not args.input and not args.credit_card_input:
        parser.error("Provide at least one --input or --credit-card-input path.")

    result = run_pipeline(
        input_paths=[Path(p).expanduser().resolve() for p in args.input],
        out_dir=Path(args.out_dir).expanduser().resolve(),
        rules_path=Path(args.rules).expanduser().resolve() if args.rules else None,
        update_rules_path=Path(args.update_rules).expanduser().resolve() if args.update_rules else None,
        currency=args.currency,
        account_type=args.account_type,
        credit_card_paths=[Path(p).expanduser().resolve() for p in args.credit_card_input],
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
