"""From the independent v2.7 review. Only the import path was changed.
Synthetic inputs only.
"""
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from analyze import _card_coverage, _detect_recurring


def payment(day, account, amount):
    return dict(date=f"2026-01-{day:02}", account=account, amount=amount,
                account_kind="credit_card" if account.startswith("Card") else "bank",
                cost_type="transfer", subcategory="Credit Card Payment")


def bill(month, account, amount, category="Subscriptions & Software"):
    return dict(date=f"2026-{month:02}-01", account=account, amount=-amount,
                category=category, subcategory="Service", cost_type="fixed",
                merchant="Example Service", description="Example Service",
                tx_id=f"{month}-{account}")


class Coverage(unittest.TestCase):
    def test_one_to_one(self):
        rows = [payment(2, "Bank", -100), payment(3, "Card A", 100)]
        self.assertEqual(_card_coverage(rows)["unmatched_payments"], 0)

    def test_same_account_reversal_is_not_another_card(self):
        rows = [payment(2, "Card A", -100), payment(3, "Card A", 100)]
        self.assertEqual(_card_coverage(rows)["unmatched_payments"], 1)

    def test_payment_matching_independent_of_input_order(self):
        rows = [payment(8, "Bank", -100), payment(15, "Bank", -100),
                payment(9, "Card A", 100), payment(1, "Card A", 100)]
        self.assertEqual(_card_coverage(rows), _card_coverage(rows[::-1]))

    def test_concurrent_monthly_bills(self):
        rows = [bill(m, a, n) for m in (1, 2, 3) for a, n in [("A", 10), ("B", 25)]]
        charges, _ = _detect_recurring(rows, dict.fromkeys(["A", "B"], date(2026, 3, 5)))
        self.assertEqual(sum(x["monthly_estimate"] for x in charges), 35)

    def test_single_monthly_bill(self):
        rows = [bill(m, "A", 10) for m in (1, 2, 3)]
        charges, _ = _detect_recurring(rows, {"A": date(2026, 3, 5)})
        self.assertEqual(sum(x["monthly_estimate"] for x in charges), 10)

    def test_variable_utility_bill_does_not_prove_a_rate_hike(self):
        rows = [bill(m, "A", n, "Utilities") for m, n in enumerate([100, 90, 135], 1)]
        charges, _ = _detect_recurring(rows, {"A": date(2026, 3, 5)})
        self.assertTrue(charges[0]["varies"])
        self.assertIsNone(charges[0]["price_increase_pct"])


if __name__ == "__main__":
    unittest.main()
