# Uncanny Toolkit

A collection of free, open-source spreadsheet templates and auditable plain-text AI skills hosted 100% on GitHub. Every `.xlsx` template works natively in Microsoft Excel (365 / 2021+) and Google Sheets (upload to Drive → **Open with Google Sheets**), and the Gym Trainer skill builds your private 5-tab Google Sheet directly from its plain-text blueprint.

---

## Available Templates & Companion Skills

| Template / Skill | Best For | Format & Source |
|---|---|---|
| **Vendor Evaluation Scorecard - AI** | Vetting AI tools across Security & Trust, Model Transparency, Data Privacy, Regulatory Compliance, and Operational Lifecycle (10-pt scale + 17 mandatory gates) | [Download .xlsx](downloads/AI-Vendor-Evaluation-Scorecard.xlsx) *(Excel & Google Sheets)* |
| **Vendor Evaluation Scorecard - Security** | General SaaS & third-party security assessments across 7 domains (100-pt scale + 5 mandatory deal-breaker gates + evidence links) | [Download .xlsx](downloads/Vendor-Security-Evaluation-Scorecard.xlsx) *(Excel & Google Sheets)* |
| **Debt Payoff Planner** | Personal debt payoff modeling comparing Avalanche, Snowball, and Shrinking Minimums over up to 50 years / 10 debts, with linked monthly budget and payoff chart | [Download .xlsx](downloads/Debt-Payoff-Planner.xlsx) *(Excel & Google Sheets)* |
| **Bank Statement Insights** *(Companion AI Skill for Debt Payoff Planner)* | Local CSV/PDF bank & credit card analyzer that categorizes spending checks totals against statement balances, and can output monthly numbers mapped directly to the Debt Payoff Planner `Budget` (`B5:B26`) & `Plan` tabs | [Browse Source](skills/bank-statement-insights/) *(Plain-Text Agent Skill)* |
| **Gym Trainer** *(5-Tab Workout Tracker + Companion AI Coach)* | 4-day Upper/Lower & Full Body Google Sheets tracker (`Next`, `Week`, `Log`, `Program`, `Volume`) + phone-friendly AI coach that auto-creates your private Sheet from a plain-text blueprint | [Browse Source](skills/gym-trainer/) *(Plain-Text Skill + Blueprint)* |

---

## How to Use

1. **Spreadsheets (`downloads/*.xlsx`)**: Download any `.xlsx` file to use in Microsoft Excel (365 / 2021+), or upload it to Google Drive and click **Open with Google Sheets** (or **File → Import**) to create your own private copy.
2. Replace any pre-filled sample data or answer dropdowns directly in your copy—all summary tabs, scores, and charts update automatically.
3. **Companion AI Skills (`skills/*`)**: Review the plain-text source right here in GitHub, copy the skill folder into `~/.claude/skills/`, `~/.gemini/config/skills/`, or `~/.codex/skills/`, and follow the quick-start steps below.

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
- **Direct `Budget` & `Plan` mapping**: Ask for the Debt Payoff Planner numbers (or run with `--debt-planner`) and Section 9 of `report.md` (and `metrics.json`) normalizes mid-month billing cycles and maps monthly income (`B5`–`B8`) and living costs (`B11`–`B24`) cell-for-cell to `Debt-Payoff-Planner.xlsx`, excluding `Debt & Loans` from living costs so they aren't double-counted on the `Plan` tab.
- **Tells you when not to trust a number**: Follows each account's running balance row by row, marks which transactions the statement proves, and withholds cashflow and savings rate when a card's purchases are probably missing.
- **Works with budgeting-app exports**: Reads one CSV holding many bank, card, and loan accounts (such as a Monarch export), pairs transfers and card payments across accounts, and catches duplicates between overlapping files.
- **Learns your corrections**: The dashboard's **Confirm or correct** section turns your answers into rules saved in `merchant_rules.json` for future months.
- **Audit before you run (zero network calls)**: Every script and asset is readable in full right here in GitHub, masks account/card numbers and SSNs automatically, and makes zero network requests. You can verify before running on real statements (or test on redacted/sample CSVs first):
  ```bash
  grep -rnE 'import (urllib|requests|http|socket)|fetch\(|XMLHttpRequest|https?://' skills/bank-statement-insights/scripts skills/bank-statement-insights/assets
  ```
- **Run the tests**: `python3 -m unittest discover -s skills/bank-statement-insights/tests` (all test data is invented).
- **How to install**:
  - **Claude Code / Antigravity / Codex**: Copy `skills/bank-statement-insights/` into `~/.claude/skills/`, `~/.gemini/config/skills/`, or `~/.codex/skills/`.
  - **Claude Desktop / Claude.ai**: Zip `skills/bank-statement-insights/` locally after reviewing the code and upload it under **Settings → Capabilities → Skills**.

### 5. Gym Trainer (5-Tab Sheet + Companion AI Skill)
- **Five-tab Google Sheets engine**: `Next` (today's auto-computed prescription), `Week` (switchable plans: 4-day Lower/Upper, Full Body 2/3-day, ULU, LUL, plus up to 3 weekly focus muscles or focus-only days), `Log` (one row per set), `Program` (exercises & setup cues), and `Volume` (weekly hard sets per muscle group vs. 6–20 / 12–20 targets).
- **The Sheet does all the math**: Double progression (`UP` / `HOLD: +1 rep`), automatic break reductions (`-10%` after 14+ days, `-20%` after 28+ days), automatic 7th-week deloads (halved `Sets today`), and `[SWAP:]` / `[EXPRESS]` / `[DELOAD]` / `pain:` handling. Defaults to `lb` (easy to adapt to `kg` in `Program` and `Next!M11`).
- **Auditable plain-text companion skill & blueprint**: [`skills/gym-trainer/SKILL.md`](skills/gym-trainer/SKILL.md) and [`skills/gym-trainer/template_blueprint.json`](skills/gym-trainer/template_blueprint.json) live directly in GitHub with phone-friendly 1–4 line replies, idempotent set logging with read-back verification, offline TSV fallback, prompt-injection defense, and an immediate red-flag medical safety stop protocol.
- **Hands-off setup (zero external Drive links)**:
  1. Copy `skills/gym-trainer/` into your skills folder (or add `SKILL.md` + `template_blueprint.json` to your Claude Project Library) and connect Google Sheets.
  2. Type `"Starting my workout"`—the skill checks your Drive for an existing 5-tab `Gym Trainer` sheet and, on first run, builds your private copy directly in your own Drive from `template_blueprint.json` (never creating duplicates on future workouts).

---

## Contributing & Feedback

Have an idea for a new evaluation criterion, spotted an edge case in a formula, or want to share a remix? See [CONTRIBUTING.md](CONTRIBUTING.md) or open an Issue.

---

## License & Disclaimer

Released under **CC0 1.0 Universal (Public Domain Dedication)** — see [LICENSE](LICENSE). You are free to copy, customize, and share these templates for personal or commercial use without restriction.

> **Disclaimer**: All templates are provided for general informational and educational purposes only and do not constitute legal, security, financial, or tax advice. Adapt criteria and calculations to your organization's policies and applicable regulations.
