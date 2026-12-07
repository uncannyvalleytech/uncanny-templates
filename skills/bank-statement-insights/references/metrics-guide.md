# Financial Metrics Reference

All metrics in `metrics.json`, `report.md`, and `dashboard.html` are computed deterministically by `scripts/analyze.py` using these exact definitions.

## 1. Core Cashflow Metrics

- **Total Income**: Sum of all transactions with `cost_type == "income"` (netting negative payroll reversals/adjustments).
- **Gross Spending**: Sum of `abs(amount)` for all transactions with `cost_type in ("fixed", "variable", "discretionary")` and `amount < 0`.
- **Refunds & Credits**: Sum of `amount` for all transactions with `cost_type in ("fixed", "variable", "discretionary")` and `amount > 0`.
- **Net Spending**: `Gross Spending - Refunds & Credits`.
- **Net Cashflow**: `Total Income - Net Spending`.
- **Savings Rate**:
  - When `Total Income > 0`: `(Total Income - Net Spending) / Total Income * 100`.
  - When `Total Income == 0` (e.g., credit-card-only statement): reported as `null` (`N/A — no income recorded`).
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
- Compare the latest month against the previous month (`delta_amount`, `delta_pct`) and against the trailing multi-month average (`vs_avg_pct`).
- Flag category spikes where latest month spend exceeds trailing average by `>= 30%` AND `>= $50` (in the active currency).

## 4. Recurring Charges & Subscription Audit

A merchant is flagged as **recurring** when:
1. It appears at least **2 times** across distinct dates (at least 5 days apart) in spending transactions, AND
2. Either:
   - It belongs to `Subscriptions & Software`, `Utilities`, `Insurance`, `Housing`, `Debt & Loans`, or `Gym & Fitness`, OR
   - Its inter-charge intervals match a regular cadence:
     - **Weekly**: median gap 5–9 days
     - **Bi-weekly**: median gap 12–16 days
     - **Monthly**: median gap 24–37 days
     - **Bi-monthly**: median gap 54–68 days
     - **Quarterly**: median gap 80–100 days
     - **Semi-annual**: median gap 168–198 days
     - **Annual**: median gap 350–380 days
   - AND amounts are reasonably consistent (coefficient of variation ≤ 0.25, or max/min ratio ≤ 1.35).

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
- **Weekday vs. Weekend Spend**: Total and average daily spend on Mon–Fri vs. Sat–Sun.
- **Small-Purchase Rollup**: Count and total spend of discretionary transactions under `15` currency units (coffee, snacks, convenience runs).
- **Data Quality**: Total raw rows, duplicates removed, internal transfers excluded, uncategorized count & % of net spend.

## 7. Debt Payoff Planner Mapping (`debt_payoff_planner`)

`metrics.json` and Section 9 of `report.md` map monthly-normalized income and living costs directly to `Debt-Payoff-Planner.xlsx`:
- **Income (`B5`–`B7`, summed in `B8`)**: `Salary & Payroll` → `B5`, `Freelance & Business` → `B6`, all other `income` subcategories → `B7`.
- **Living Costs (`B11`–`B22`, summed in `B24`)**: Every non-debt spending transaction routes exclusively into one `Budget` row (`B11` Rent/Mortgage through `B22` Yearly costs / Gifts & Donations). `Debt & Loans` is excluded from `B24` per `Budget!A10` and listed separately under `detected_debt_payments` for the `Plan` tab.
- **Left for Debt (`B26`)**: `B8 - B24`.
