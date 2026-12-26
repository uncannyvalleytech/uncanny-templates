"""Synthetic acceptance tests for multi-account CSV support.
From the independent v2.3 review. Only the import path was changed.
No customer data, external packages or network access required.
"""
import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_pipeline import run_pipeline


class CombinedExport(unittest.TestCase):
    def run_export(self, *items):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        source = folder / "combined.csv"
        fields = "Date,Merchant,Category,Account,Original Statement,Notes,Amount,Tags,Owner,Reviewed,Reviewed At,Reviewed By,Pending,Id".split(",")
        with source.open("w", newline="", encoding="utf8") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for i, (merchant, category, account, memo, amount, pending) in enumerate(items):
                writer.writerow({"Date": "2026-01-05", "Merchant": merchant, "Category": category,
                                 "Account": account, "Original Statement": memo, "Amount": amount,
                                 "Pending": pending, "Id": f"example-{i}"})
        result = run_pipeline([source], folder / "out")
        with (folder / "out" / "categorized_transactions.csv").open() as f:
            rows = list(csv.DictReader(f))
        return result, rows

    def test_payroll_with_supporting_memo(self):
        result, _ = self.run_export(("Example Co", "Paychecks", "Checking", "PAYROLL DIRECT DEPOSIT", 1000, False))
        self.assertEqual(result["summary"]["total_income"], 1000)

    def test_card_payment_pair_is_not_spending(self):
        result, _ = self.run_export(
            ("Example Bank", "Credit Card Payment", "Checking", "CARD PAYMENT", -120, False),
            ("Example Bank", "Credit Card Payment", "Card", "PAYMENT THANK YOU", 120, False),
            ("Example Shop", "Shopping", "Card", "Example Shop", -25, False))
        self.assertEqual(result["summary"]["net_spend"], 25)

    def test_transfer_with_supporting_memo(self):
        result, _ = self.run_export(("Example Bank", "Transfer", "Checking", "TRANSFER TO SAVINGS", -500, False))
        self.assertEqual(result["summary"]["net_spend"], 0)

    def test_pending_and_distinct_ids(self):
        item = ("Example Shop", "Shopping", "Checking", "EXAMPLE SHOP", -15, False)
        result, rows = self.run_export(item, item, item[:-1] + (True,))
        self.assertEqual(len(rows), 2)
        self.assertEqual(result["summary"]["net_spend"], 30)

    def test_no_balance_no_verification(self):
        result, _ = self.run_export(("Example Shop", "Shopping", "Checking", "EXAMPLE SHOP", -15, False))
        self.assertEqual(result["reconciliation"]["verified"], 0)
        self.assertNotEqual(result["status"], "ok")


if __name__ == "__main__":
    unittest.main()
