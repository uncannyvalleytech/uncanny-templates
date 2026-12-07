# Open Templates — Governance & Personal Finance Toolkit

A collection of free, open-source Google Sheets templates designed for immediate 1-click use and community iteration. Every template works out of the box in Google Sheets (recommended for full formula compatibility) and also includes an `.xlsx` download fallback.

---

## Available Templates

| Template | Best For | Google Sheets (Recommended) | Excel Fallback |
|---|---|---|---|
| **AI Vendor Evaluation Scorecard** | Vetting AI tools across Security & Trust, Model Transparency, Data Privacy, Regulatory Compliance, and Operational Lifecycle (10-pt scale + 17 mandatory gates) | [Preview](https://docs.google.com/spreadsheets/d/1hnPz8wFDGX6PiJT4xJH_tX60IeusMix_54k58PLBxl4/template/preview) · [Make a Copy](https://docs.google.com/spreadsheets/d/1hnPz8wFDGX6PiJT4xJH_tX60IeusMix_54k58PLBxl4/copy) | [Download .xlsx](downloads/AI-Vendor-Evaluation-Scorecard.xlsx) |
| **Vendor Security Evaluation Scorecard** | General SaaS & third-party security assessments across 7 domains (100-pt scale + 5 mandatory deal-breaker gates + evidence links) | [Preview](https://docs.google.com/spreadsheets/d/1Q6WTuXuz7nYKE0tTJAHKQL4afv4Ubo2Cei8SLN-U1Wc/template/preview) · [Make a Copy](https://docs.google.com/spreadsheets/d/1Q6WTuXuz7nYKE0tTJAHKQL4afv4Ubo2Cei8SLN-U1Wc/copy) | [Download .xlsx](downloads/Vendor-Security-Evaluation-Scorecard.xlsx) |
| **Debt Payoff Planner** | Personal debt payoff modeling comparing Avalanche, Snowball, and Shrinking Minimums over up to 50 years / 10 debts, with linked monthly budget and payoff chart | [Preview](https://docs.google.com/spreadsheets/d/17S8npoYSrb-mMplHsvMybnVo-RdnUC6q9SCv9VSPCGU/template/preview) · [Make a Copy](https://docs.google.com/spreadsheets/d/17S8npoYSrb-mMplHsvMybnVo-RdnUC6q9SCv9VSPCGU/copy) | [Download .xlsx](downloads/Debt-Payoff-Planner.xlsx) |
| **Bank Statement Insights** *(Companion AI Skill for Debt Payoff Planner)* | Local CSV/PDF bank & credit card analyzer that categorizes spending and outputs monthly numbers mapped directly to the Debt Payoff Planner `Budget` (`B5:B26`) & `Plan` tabs | *Plain-Text Agent Skill (Claude, Antigravity, Codex)* | [Browse Source](skills/bank-statement-insights/) |

---

## How to Use

1. Click **Preview** to inspect a template, or **Make a Copy** to save your own private, editable copy directly to your Google Drive.
2. Replace any pre-filled sample data or answer dropdowns directly in your copy—all summary tabs, scores, and charts update automatically.
3. Prefer Microsoft Excel? Download the `.xlsx` file from the `downloads/` folder. *(Note: Modern spreadsheet functions like `LET`, `SWITCH`, and `FILTER` require Google Sheets or Microsoft 365 / Excel 2021+.)*

---

## Template Highlights

### 1. AI Vendor Evaluation Scorecard
- **Two-tab layout**: `Category Summary` executive dashboard + `AI Vendor Scorecard` main rubric.
- **Evidence-first review**: Every `Yes` answer requires a supporting documentation link in Column I.
- **Pre-Screening Fast Pass**: Optional certification fast pass (SOC 2 Type II + ISO/IEC 42001 + GDPR) that still enforces any explicitly failed mandatory gate.

### 2. Vendor Security Evaluation Scorecard
- **Two-tab layout**: `Category Summary` executive dashboard + `Vendor Security Scorecard` with a top Vendor Profile block.
- **100-point weighted model**: 7 domains, 5 crimson-highlighted mandatory gates, 37 scored `Yes / No` criteria (with `N/A` support on AI items so non-AI vendors aren't penalized).

### 3. Debt Payoff Planner
- **Five-tab model**: `Budget`, `Plan` (with payoff comparison chart), `Avalanche`, `Snowball`, and `Minimums only`.
- **Dynamic start date**: Automatically defaults to the 1st of next month whenever copied.
- **Sample data included**: Pre-loaded with clearly labeled sample figures so you can see the Avalanche vs. Snowball comparison immediately before entering your own numbers.
- **Companion AI skill included**: Use [Bank Statement Insights](skills/bank-statement-insights/) to analyze your bank/credit card statements locally and generate ready-to-paste monthly numbers for the `Budget` tab (`B5:B26`) without double-counting loan or card payments.

### 4. Companion Agent Skill: Bank Statement Insights
- **Built to pair with the Debt Payoff Planner**: Plain-text Python 3.9+ stdlib scripts and an offline HTML dashboard template stored directly in [`skills/bank-statement-insights/`](skills/bank-statement-insights/)—no opaque binaries or pre-packaged `.zip` downloads.
- **Direct `Budget` & `Plan` mapping**: Section 9 of `report.md` (and `metrics.json`) normalizes mid-month billing cycles and maps monthly income (`B5`–`B8`) and living costs (`B11`–`B24`) cell-for-cell to `Debt-Payoff-Planner.xlsx`, excluding `Debt & Loans` from living costs so they aren't double-counted on the `Plan` tab.
- **Audit before you run (zero network calls)**: Every script and asset is readable in full right here in GitHub, masks account/card numbers and SSNs automatically, and makes zero network requests. You can verify before running on real statements (or test on redacted/sample CSVs first):
  ```bash
  grep -rnE 'import (urllib|requests|http|socket)|fetch\(|XMLHttpRequest|https?://' skills/bank-statement-insights/scripts skills/bank-statement-insights/assets
  ```
- **How to install**:
  - **Claude Code / Antigravity / Codex**: Copy `skills/bank-statement-insights/` into `~/.claude/skills/`, `~/.gemini/config/skills/`, or `~/.codex/skills/`.
  - **Claude Desktop / Claude.ai**: Zip `skills/bank-statement-insights/` locally after reviewing the code and upload it under **Settings → Capabilities → Skills**.

---

## Contributing & Feedback

Have an idea for a new evaluation criterion, spotted an edge case in a formula, or want to share a remix? See [CONTRIBUTING.md](CONTRIBUTING.md) or open an Issue.

---

## License & Disclaimer

Released under **CC0 1.0 Universal (Public Domain Dedication)** — see [LICENSE](LICENSE). You are free to copy, customize, and share these templates for personal or commercial use without restriction.

> **Disclaimer**: All templates are provided for general informational and educational purposes only and do not constitute legal, security, financial, or tax advice. Adapt criteria and calculations to your organization's policies and applicable regulations.
