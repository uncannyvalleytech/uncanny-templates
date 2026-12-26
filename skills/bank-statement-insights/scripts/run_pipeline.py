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
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
DEFAULT_RULES_PATH = SKILL_DIR / "assets" / "default_rules.json"
DASHBOARD_TEMPLATE_PATH = SKILL_DIR / "assets" / "dashboard_template.html"

sys.path.insert(0, str(SCRIPT_DIR))
from analyze import analyze_transactions  # noqa: E402
from categorize import categorize_transactions, load_rules, save_user_rules  # noqa: E402
from integrity import VERSION, is_own_output, sha256  # noqa: E402
from parse_statements import load_csv_inputs, parse_amount  # noqa: E402
from render_outputs import (  # noqa: E402
    render_categorized_csv,
    render_html_dashboard,
    render_markdown_report,
)


OUTPUT_NAMES = (
    "report.md", "dashboard.html", "categorized_transactions.csv", "metrics.json",
    "uncategorized_summary.json", "import_exceptions.json", "run_manifest.json",
)
PREVIOUS_DIR = "previous_runs"


def _last_hashes(out_dir: Path) -> Dict[str, str]:
    """Fingerprints of the outputs as the last run wrote them."""
    manifest = out_dir / "run_manifest.json"
    if not (manifest.is_file() and is_own_output(manifest)):
        return {}
    return json.loads(manifest.read_text(encoding="utf-8")).get("outputs_sha256", {})


def _protect_files(out_dir: Path, inputs: List[Path]) -> None:
    """Refuse to touch any file that is an input or that this tool did not write."""
    known = _last_hashes(out_dir)
    for name in OUTPUT_NAMES:
        target = out_dir / name
        if not target.exists():
            continue
        if any(p.is_file() and p.samefile(target) for p in inputs):
            raise ValueError(f"{name} is an input and would be overwritten. Choose a different --out-dir.")
        if not target.is_file() or not (name in known or is_own_output(target)):
            raise ValueError(
                f"{name} already exists in the output folder and was not created by this tool. "
                "Choose a different --out-dir."
            )


def _archive_previous(out_dir: Path) -> List[str]:
    """Move the last run's outputs to their own dated folder. Nothing is ever deleted.

    Returns the archived files that someone edited after they were generated.
    """
    known = _last_hashes(out_dir)
    existing = [n for n in OUTPUT_NAMES if (out_dir / n).exists()]
    if not existing:
        return []
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    folder = out_dir / PREVIOUS_DIR / stamp
    n = 2
    while folder.exists():
        folder = out_dir / PREVIOUS_DIR / f"{stamp}_{n}"
        n += 1
    folder.mkdir(parents=True)
    edited = [f"{PREVIOUS_DIR}/{folder.name}/{name}" for name in existing
              if name in known and sha256(out_dir / name) != known[name]]
    for name in existing:
        os.replace(out_dir / name, folder / name)
    return edited


def run_pipeline(
    input_paths: List[Path],
    out_dir: Path,
    rules_path: Optional[Path] = None,
    update_rules_path: Optional[Path] = None,
    currency: str = "USD",
    account_type: Optional[str] = None,
    credit_card_paths: Optional[List[Path]] = None,
    accept_unreconciled: bool = False,
    debt_planner: bool = False,
    exclude_other_currencies: bool = False,
    opening_balances: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Run the full analysis. Outputs appear together, and only if every step succeeds."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if rules_path is None:
        # Saved corrections live beside the statements, so they are used even if nobody mentions them.
        first = [*input_paths, *(credit_card_paths or [])][0]
        beside = (first if first.is_dir() else first.parent) / "merchant_rules.json"
        if beside.is_file() or update_rules_path is not None:
            rules_path = beside
    _protect_files(out_dir, [
        f for p in [*input_paths, *(credit_card_paths or []), rules_path, update_rules_path] if p
        for f in (p.iterdir() if p.is_dir() else [p])
        if not (p.is_dir() and is_own_output(f))
    ])
    edited = _archive_previous(out_dir)
    with tempfile.TemporaryDirectory(prefix=".building-", dir=out_dir) as tmp:
        staging = Path(tmp)
        try:
            result = _build(input_paths, staging, rules_path, update_rules_path, currency, account_type,
                            credit_card_paths, accept_unreconciled, debt_planner, exclude_other_currencies,
                            opening_balances)
        except Exception:
            # The list of unreadable rows is still useful when nothing else could be built.
            exceptions = staging / "import_exceptions.json"
            if exceptions.exists():
                os.replace(exceptions, out_dir / exceptions.name)
            raise
        for name in OUTPUT_NAMES:
            os.replace(staging / name, out_dir / name)
    result["edited_files_kept"] = edited
    result["rules_file"] = str(rules_path) if rules_path else None
    result["outputs"] = {k: str(out_dir / Path(v).name) for k, v in result["outputs"].items()}
    return result


def _build(
    input_paths: List[Path],
    out_dir: Path,
    rules_path: Optional[Path],
    update_rules_path: Optional[Path],
    currency: str,
    account_type: Optional[str],
    credit_card_paths: Optional[List[Path]],
    accept_unreconciled: bool,
    debt_planner: bool,
    exclude_other_currencies: bool,
    opening_balances: Optional[Dict[str, float]],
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
        accept_unreconciled=accept_unreconciled,
        exclude_other_currencies=exclude_other_currencies,
        opening_balances=opening_balances,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    exceptions = out_dir / "import_exceptions.json"
    rejected = [dict(item, input_number=n, file=meta["file"]) for n, meta in enumerate(parse_info["files_processed"], 1)
                for item in meta.get("rejected", [])]
    exceptions.write_text(json.dumps(rejected, indent=2) + "\n", encoding="utf-8")
    if not transactions:
        raise ValueError("No valid transactions found. " + " ".join(parse_info["warnings"]))

    rules = load_rules(DEFAULT_RULES_PATH, rules_path)
    categorized, uncat_summary = categorize_transactions(transactions, rules)
    metrics, flagged_txns = analyze_transactions(categorized, parse_info, currency=currency, debt_planner=debt_planner)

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

    # What went in, what was left out and which rules applied, so a result can be traced later.
    manifest_path = out_dir / "run_manifest.json"
    manifest_path.write_text(json.dumps({
        "tool": "bank-statement-insights",
        "version": VERSION,
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "currency": currency.upper(),
        "options": {"account_type": account_type, "accept_unreconciled": accept_unreconciled,
                    "exclude_other_currencies": exclude_other_currencies,
                    "opening_balances_given": len(opening_balances or {})},
        "reconciliation": metrics["reconciliation"],
        "outputs_sha256": {p.name: sha256(p) for p in (
            report_path, dashboard_path, csv_path, metrics_path, uncat_path, exceptions)},
        "rules": {"default_sha256": sha256(DEFAULT_RULES_PATH),
                  "user_sha256": sha256(rules_path) if rules_path and rules_path.exists() else None},
        "files": [{k: meta.get(k) for k in (
            "file", "sha256", "account_kind", "rows_parsed", "signs_flipped", "reconciliation", "rejected", "ignored",
        )} for meta in parse_info["files_processed"]],
        "files_failed": parse_info["files_failed"],
        "review_notes": metrics["review_notes"],
    }, indent=2) + "\n", encoding="utf-8")

    proof = metrics["reconciliation"]
    if proof["files_mismatched"] or proof["conflicting_statements"]:
        status = "unreconciled"
    elif metrics["review_notes"]:
        status = "needs_review"
    else:
        status = "ok_unverified" if proof["unverified"] else "ok"

    for output in (manifest_path, exceptions, report_path, dashboard_path, csv_path, metrics_path, uncat_path):
        try:
            os.chmod(output, 0o600)  # financial data: owner only (no effect on some systems)
        except OSError:
            pass

    return {
        "status": status,
        "reconciliation": proof,
        "review_notes": metrics["review_notes"],
        "period": metrics["period"],
        "summary": metrics["summary"],
        "data_quality": metrics["data_quality"],
        "uncategorized_merchants_count": len(uncat_summary),
        "rules_update": rules_update_info,
        "outputs": {
            "run_manifest_json": str(manifest_path),
            "import_exceptions_json": str(exceptions),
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
    parser.add_argument(
        "--accept-unreconciled", action="store_true",
        help="Use a PDF extraction that does not match its balances. Only after the user agrees.",
    )
    parser.add_argument(
        "--debt-planner", action="store_true",
        help="Add the Debt-Payoff-Planner.xlsx mapping to the report.",
    )
    parser.add_argument(
        "--exclude-other-currencies", action="store_true",
        help="Analyze only --currency and leave rows in other currencies out.",
    )
    parser.add_argument(
        "--opening-balance", action="append", default=[], metavar="FILE=AMOUNT",
        help="Balance before the first row of a file, from the statement. Can be repeated.",
    )
    args = parser.parse_args()
    if not args.input and not args.credit_card_input:
        parser.error("Provide at least one --input or --credit-card-input path.")

    try:
        openings = {}
        for item in args.opening_balance:
            name, _, raw = item.rpartition("=")
            value = parse_amount(raw)
            if not name or value is None:
                raise ValueError("--opening-balance must look like checking.csv=1234.56")
            openings[Path(name).name] = value
        result = run_pipeline(
            input_paths=[Path(p).expanduser().resolve() for p in args.input],
            out_dir=Path(args.out_dir).expanduser().resolve(),
            rules_path=Path(args.rules).expanduser().resolve() if args.rules else None,
            update_rules_path=Path(args.update_rules).expanduser().resolve() if args.update_rules else None,
            currency=args.currency,
            account_type=args.account_type,
            credit_card_paths=[Path(p).expanduser().resolve() for p in args.credit_card_input],
            accept_unreconciled=args.accept_unreconciled,
            debt_planner=args.debt_planner,
            exclude_other_currencies=args.exclude_other_currencies,
            opening_balances=openings,
        )
    except (ValueError, KeyError, OSError) as exc:
        print(json.dumps({
            "status": "error", "error": str(exc),
            "note": f"No current report. Earlier outputs, if any, are in dated folders under {PREVIOUS_DIR}/.",
        }, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
