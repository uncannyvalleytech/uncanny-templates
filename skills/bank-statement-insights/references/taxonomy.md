# Spending Category Taxonomy & Accounting Rules

Use this taxonomy when classifying unknown merchants or creating entries in `merchant_rules.json`. Every rule requires three fields: `category`, `subcategory`, and `cost_type`.

## Cost Types

| `cost_type` | Meaning | Included in Total Spend? | Included in Total Income? |
| :--- | :--- | :--- | :--- |
| `income` | Money earned or received (payroll, freelance, interest, dividends) | No | Yes |
| `fixed` | Essential, predictable recurring obligations (housing, utilities, insurance, debt) | Yes | No |
| `variable` | Essential spending that fluctuates monthly (groceries, fuel, healthcare) | Yes | No |
| `discretionary` | Non-essential / lifestyle spending (dining, shopping, travel, entertainment) | Yes | No |
| `review` | Set by the scripts only: unidentified deposits and unconfirmed transfers. Not valid in rules | No | No |
| `transfer` | Internal account transfers, credit card bill payments, investment/savings moves | No | No |

---

## Categories & Subcategories

### Income (`cost_type: "income"`)
- **Income**
  - `Salary & Payroll` — Direct deposit, paycheck, ADP, Gusto, Workday, employer payroll
  - `Freelance & Business` — Client invoices, Stripe payouts, consulting income
  - `Interest & Dividends` — Bank interest, HYSA interest, stock dividends
  - `Tax Refund` — IRS, state tax refund
  - `Other Income` — Cashback redemption, gifts received, rebates

### Essential / Fixed (`cost_type: "fixed"`)
- **Housing**
  - `Rent & Mortgage` — Rent payments, mortgage servicers, HOA fees
  - `Home Maintenance` — Repairs, lawn care, pest control, security systems
- **Utilities**
  - `Electricity & Gas` — Electric, natural gas, municipal utilities
  - `Water & Trash` — Water, sewer, garbage
  - `Internet & Phone` — Fiber/cable internet, mobile carriers
- **Insurance**
  - `Health Insurance` — Health/dental/vision premiums
  - `Auto & Home Insurance` — Car, renters, homeowners, umbrella insurance
  - `Life & Other Insurance` — Term life, pet insurance
- **Debt & Loans**
  - `Student Loans` — Federal/private student loan payments
  - `Auto Loan` — Car loan / lease payments
  - `Personal Loans & Interest` — Loan repayments, credit card interest/late fees
- **Taxes & Fees**
  - `Taxes` — Estimated tax payments, property taxes
  - `Bank & Service Fees` — Monthly maintenance fees, wire fees, ATM fees

### Essential / Variable (`cost_type: "variable"`)
- **Groceries**
  - `Supermarkets` — Grocery stores, organic markets, warehouse clubs (food)
  - `Specialty & Delivery` — Instacart, butcher, bakery, farmers market
- **Transportation**
  - `Gas & EV Charging` — Gas stations, Supercharger, ChargePoint
  - `Public Transit & Tolls` — Subway, train, bus, toll passes, parking
  - `Rideshare & Taxi` — Uber, Lyft, taxis
  - `Auto Maintenance` — Oil changes, tires, mechanic, car wash, registration
- **Healthcare**
  - `Doctor & Dental` — Copays, clinic visits, dental, optometry, lab tests
  - `Pharmacy` — Prescriptions, CVS/Walgreens/Boots pharmacy
  - `Mental Health & Therapy` — Counseling, therapy
- **Education & Childcare**
  - `Childcare & Tuition` — Daycare, school fees, tutoring
  - `Courses & Books` — Professional learning, textbooks

### Discretionary (`cost_type: "discretionary"`)
- **Dining & Coffee**
  - `Restaurants` — Sit-down dining, casual dining, bars
  - `Fast Food & Takeout` — Quick-service, food delivery (DoorDash, Uber Eats, Grubhub)
  - `Coffee & Cafes` — Coffee shops, bakeries, tea shops
- **Shopping**
  - `General Retail` — Amazon, Target, Walmart, department stores
  - `Clothing & Apparel` — Shoes, apparel, accessories
  - `Electronics & Gear` — Tech, hardware, accessories
  - `Home & Furniture` — IKEA, Home Depot, decor, kitchenware
- **Subscriptions & Software**
  - `Streaming & Media` — Netflix, Spotify, YouTube, Apple TV+, Disney+, Audible
  - `Software & AI` — Apple iCloud, Google One, OpenAI, Anthropic, Adobe, SaaS tools
  - `News & Memberships` — Newspapers, Substack, Patreon, Amazon Prime, Costco membership
- **Entertainment**
  - `Movies & Events` — Cinema, concerts, sports tickets, museums
  - `Gaming & Hobbies` — Steam, PlayStation, Nintendo, craft/hobby stores
- **Travel**
  - `Flights` — Airlines, flight booking
  - `Hotels & Lodging` — Hotels, Airbnb, Vrbo
  - `Vacation & Car Rental` — Rental cars, tours, travel agencies
- **Personal Care & Fitness**
  - `Gym & Fitness` — Gym memberships, yoga, running clubs
  - `Salon & Grooming` — Haircuts, barbers, spa, skincare
- **Gifts & Donations**
  - `Charity & Giving` — Nonprofits, donations, GoFundMe
  - `Gifts & Flowers` — Florists, gift shops
- **Pets**
  - `Pet Food & Vet` — Vet visits, Chewy, Petco, PetSmart
- **Cash & ATM**
  - `ATM Withdrawal` — Cash withdrawals (untracked spend)
- **Uncategorized**
  - `Uncategorized` — Transactions awaiting classification

### Non-Spend (`cost_type: "transfer"`)
- **Transfers**
  - `Internal Transfer` — Transfers between own checking/savings accounts
  - `Credit Card Payment` — Autopay or manual payments to a credit card
  - `Investments & Savings` — Brokerage transfers (Vanguard, Fidelity, Schwab, 401k/IRA transfers)
  - `Peer-to-Peer Transfer` — Venmo/Zelle/Cash App/PayPal transfers (review with user if actually spending, e.g., splitting dinner or paying rent!)

---

## Accounting Edge Cases

1. **Refunds**: a positive amount from a known merchant nets against that merchant's category. On a card, an unknown credit from a merchant with purchases in the same account is also a refund.
2. **Credit card payments**: both sides are `Transfers / Credit Card Payment` and excluded. If a payment has no matching card statement, the report says so, because that card's purchases are missing.
3. **Zelle, Venmo, Cash App and wires**: never assumed to be your own transfer. Money out counts as spending under `Uncategorized / Peer-to-Peer or Wire`. Money in goes to `Needs Review`.
4. **Transfers**: excluded only when both sides are present, or the wording names your own savings, checking or brokerage account. Anything else goes to `Needs Review / Unconfirmed Transfer`.
5. **Unknown deposits**: never assumed to be income. They go to `Needs Review / Unidentified Deposit`.

## Rule Matching

`match_type` options:

- `contains`: anywhere in the description. Keep patterns long enough to be unique.
- `word`: whole words only. Best for short names such as `ALDI`. Default rules always work this way.
- `exact` and `regex`: full match, or a case-insensitive regular expression.

User rules always win over defaults, card payment detection and transfer detection.

## Categories From the Export

When an export has a Category column, recognized names are mapped to this taxonomy (`SOURCE_CATEGORIES` in `categorize.py`). Order of precedence: user rule, card payment, matched transfer, specific export category, default merchant rule, broad export category such as "Shopping".

An export category is evidence, not proof. "Transfer" on a Zelle payment, or "Interest" on a savings deposit, does not decide the result: matched account movements and the bank's own wording do.
