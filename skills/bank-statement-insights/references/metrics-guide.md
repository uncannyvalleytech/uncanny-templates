# Financial Metrics Reference

All metrics in `metrics.json`, `report.md`, and `dashboard.html` are computed deterministically by `scripts/analyze.py` using these exact definitions.

## 1. Core Cashflow Metrics

- **Total Income**: Sum of all transactions with `cost_type == "income"` (netting negative payroll reversals/adjustments).
- **Gross Spending**: Sum of `abs(amount)` for all transactions with `cost_type in ("fixed", "variable", "discretionary")` and `amount < 0`.
- **Refunds & Credits**: Sum of `amount` for all transactions with `cost_type in ("fixed", "variable", "discretionary")` and `amount > 0`.
- **Net Spending**: `Gross Spending - Refunds & Credits`.
- **Net Cashflow**: `Total Income - Net Spending`.
- **Withheld headlines** (`summary.withheld`): cashflow and savings rate when card payments without a card statement exceed 5% of income; also income or spending when more than a quarter of the money in or out is unidentified. They are `null` in `summary` and `monthly_trends`, the calculated values move to `provisional_do_not_report`, and the report and dashboard show "Not reliable yet".
- **Needs Review**: unidentified deposits and unconfirmed transfers. They are in neither Income nor Spending until classified. Totals are in `needs_review`.
- **Savings Rate** (see `savings_rate_status`):
  - `withheld`: card payments without a matching card statement exceed 5% of income, so purchases are missing. The rate is `null`.
  - `provisional`: Needs Review money exceeds 5% of income.
  - When `Total Income > 0`: `(Total Income - Net Spending) / Total Income * 100`.
  - When `Total Income == 0` (e.g., credit-card-only statement): reported as `null` with status `unavailable`.
- **Average Daily Spend**: `Net Spending / active_days`, where `active_days = (max_date - min_date).days + 1`.
- **Average Monthly Spend / Income**: `Net Spending / effective_months` and `Total Income / effective_months`, where `effective_months` normalizes partial mid-month billing cycles (e.g., a 31-day `Jan 15 – Feb 14` cycle counts as `1` statement month instead of `2` calendar months).

## 2. Budget Structure (50 / 30 / 20 Benchmark)

Spending is grouped by `cost_type`:
- **Needs (Fixed + Variable)**: Target ≤ 50% of Income (or shown as % of Total Spend when income is absent).
- **Wants (Discretionary)**: Target ≤ 30% of Income.
- **Savings / Debt Acceleration**: Target ≥ 20% of Income.

## 3. Month-over-Month (MoM) Trends

When ≥ 2 calendar months exist:
- For each category and overall cashflow, compute monthly totals (`YYYY-MM`).
- Compare the latest month against the previous month (`mom_delta`, `mom_delta_pct`). The latest month may be partial.
- Flag category spikes where latest month spend exceeds trailing average by `>= 30%` AND `>= $50` (in the active currency).

## 4. Recurring Charges & Subscription Audit

A charge is **recurring** when **every** gap between its dates fits one cadence, and:

- **Bill-type categories** (`Subscriptions & Software`, `Utilities`, `Insurance`, `Housing`, `Debt & Loans`, `Gym & Fitness`): at least 2 charges, 24 or more days apart, or 3 at a shorter cadence.
- **Everything else**: at least 3 charges with consistent amounts (coefficient of variation <= 0.25 or max/min <= 1.35). Dining, groceries, transportation and shopping need near-identical amounts (coefficient <= 0.02).

Bills that run side by side are counted separately, whether they differ by account or by amount. A new price that keeps the same rhythm continues its bill. If a merchant does not qualify as a whole, each repeated amount is tested alone. This separates several subscriptions billed under one name, such as Apple. Interest charges are never recurring bills. Utility estimates use the average bill, other estimates use the latest charge.

Cadences by gap: weekly 5-9 days, bi-weekly 12-16, monthly 24-37, bi-monthly 54-68, quarterly 80-100, semi-annual 168-198, annual 350-380.

A charge is **active** if its last date plus 1.5 billing periods reaches the end of that account's data. Inactive ones are listed as "possibly ended" and left out of the totals. An annual charge outside the bill-type categories needs 3 years of data to appear.

**Derived Subscription Metrics**:
- **Estimated Monthly Equivalent**: normalized by cadence (`weekly * 52/12`, `biweekly * 26/12`, `monthly * 1`, `quarterly / 3`, `annual / 12`).
- **Estimated Annual Cost**: `monthly_equivalent * 12`.
- **Price Creep Flag**: Triggered when the most recent charge is `> 5%` higher than the earliest charge for the same recurring merchant (minimum `$1.00` increase).

## 5. Anomaly & Outlier Detection

Two layers of anomaly detection:
1. **Transaction-Level Outliers**:
   - Within each category (when ≥ 4 transactions exist), compute median and IQR (`Q3 - Q1`) as well as mean and standard deviation.
   - Flag a charge as an anomaly if `abs(amount) >= 50` AND (`abs(amount) > median * 2.5` AND `abs(amount) > Q3 + 1.5 * IQR`, or Z-score > 2.2).
   - Also flag any single discretionary transaction that exceeds **15% of total monthly spend** (minimum `$150`).
2. **Category-Level Monthly Spikes**:
   - When ≥ 2 months exist, flag any category whose latest month is `>= 30%` and `>= 50` currency units above its prior-months average.

## 6. Behavioral & Concentration Metrics

- **Top Merchants by Spend** (top 15) and **Top Merchants by Frequency** (top 10).
- **Merchant Concentration**: Share of total spend represented by the top 5 merchants.
- **Weekday vs. Weekend Spend**: Total spend on Mon–Fri vs. Sat–Sun.
- **Small-Purchase Rollup**: Count and total spend of discretionary transactions under `15` currency units (coffee, snacks, convenience runs).
- **Data Quality**: Total raw rows, duplicates removed, internal transfers excluded, uncategorized count & % of net spend.

## 7. Debt Payoff Planner Mapping (`debt_payoff_planner`)

Only produced with `--debt-planner`.

`metrics.json` and Section 9 of `report.md` map monthly-normalized income and living costs directly to `Debt-Payoff-Planner.xlsx`:
- **Income (`B5`–`B7`, summed in `B8`)**: `Salary & Payroll` → `B5`, `Freelance & Business` → `B6`, all other `income` subcategories → `B7`.
- **Living Costs (`B11`–`B22`, summed in `B24`)**: Every non-debt spending transaction routes exclusively into one `Budget` row (`B11` Rent/Mortgage through `B22` Yearly costs / Gifts & Donations). `Debt & Loans` is excluded from `B24` per `Budget!A10` and listed separately under `detected_debt_payments` for the `Plan` tab.
- **Left for Debt (`B26`)**: `B8 - B24`.

## 8. Integrity Checks

- **Transaction IDs** count only within one account. The same ID with the same amount, up to 14 days apart, is one transaction. The same ID with a different amount is reported and both rows are counted. Rows with a blank ID are compared by content. Two rows of one file that the balances both prove are never merged.
- **Differences from the export**: `flow_differs_from_export` (income, transfer or spending) and `category_differs_from_export` (a different spending category). `rule_source` and `why` give the source and reason for the result.
- **Balance reconciliation**: each account in each file is followed as one continuous balance: opening, every row, every running balance, closing. A transaction is `verified` only if it sits between two stated balances that agree with it. Rows shuffled within a day are put back in order first.
- **First row**: with no opening balance, the first amount cannot be proven. The previous statement's closing balance or `--opening-balance` proves it.
- **Between files**: a balance that jumps between two statements of one account is reported as missing transactions. Two statements for the same days with different balances are never merged, and the result is `unreconciled`.
- **Coverage** (`reconciliation` in `metrics.json` and `run_manifest.json`): transactions proven and not proven, percentage (rounded down), unproven value, accounts fully proven, and unexplained difference.
- **What it does not prove**: that a category is right, or that every account was supplied.
- **Control totals**: income, spending, cashflow, categories and months are re-added in whole cents. A one-cent difference stops the run.
- **Balance and summary rows** are never transactions, whatever their sign. `NEW BALANCE` alone counts as the shoe store.
- **Pending, declined and cancelled rows** are left out, using any status column, the Type column or a description starting with "Pending". Unfamiliar status values are counted and reported.
- **Currency**: every mark on a row (column, symbol, heading) must agree.
- **Coverage**: skipped months and accounts with different date ranges are reported.
- **`why`** in `categorized_transactions.csv` gives the rule or reason behind each category.

## 9. Comparing Months and Loan Accounts

- **Partial months**: a first month starting after day 3, or a last month ending 3 or more days early, is marked partial. Month-to-month change uses the last two full months. Category spikes compare the latest month with full months only.
- **Loan accounts** (recognized by name, or by a payment naming the loan and its last 4 digits): the loan's own rows are excluded, because the payment already counts where the money left. A loan payment from an account that is not in the files is reported.
- **Renamed merchants**: rows with the same wording in one account use the most recent merchant name.

## 10. Card Payments, Prices and Yearly Charges

- **Card payment matching** (`card_coverage`): each payment is matched one-to-one with money received on a different card account, same amount, within 7 days. The issuer and any "ending in 1234" must agree. The largest possible number of pairs is found, so row order does not matter. Leftovers are:
  - `missing_card`: that issuer or card is not in the files, so its purchases are probably missing.
  - `timing`: the card is present and the payment is within 7 days of the start or end of the data. This does not withhold cashflow.
  - `unexplained`: neither can be shown. It may be a missing card, a returned payment or a late posting.
- **Price increases** (`price_increase_pct`) are only for fixed-price bills. For utility bills that vary, `latest_bill_change_pct` compares the latest bill with the first and does not imply a higher rate.
- **Possible yearly charges** (`possible_annual`): one-off software or insurance charges of 50 or more. They are never in the recurring total until the user confirms them with a rule that has `renews`.
