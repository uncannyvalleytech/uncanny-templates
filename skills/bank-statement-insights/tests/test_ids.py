"""Transaction identity tests from the independent v2.5 review. Only the import path was changed.
Synthetic fixtures only. Requires no customer data or external packages.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_pipeline import run_pipeline


class TransactionIdentity(unittest.TestCase):
    def analyze(self, rows):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        p = folder / "sample.csv"
        p.write_text("Date,Merchant,Amount,Account,Transaction ID,Category\n" +
                     "".join(f"2026-11-01,Cafe,{amount},{account},{key},Restaurants\n"
                             for amount, account, key in rows))
        return run_pipeline([p], folder / "out", account_type="checking")

    def test_separate_files_with_account_scoped_ids(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            files = []
            for account, amount in (("A", -10), ("B", -80)):
                p = folder / (account + ".csv")
                p.write_text("Date,Merchant,Amount,Account,Transaction ID,Category\n"
                             f"2026-11-01,Cafe,{amount},{account},001,Restaurants\n")
                files.append(p)
            result = run_pipeline(files, folder / "out", account_type="checking")
            self.assertEqual(result["summary"]["net_spend"], 90)

    def test_account_scoped_ids(self):
        result = self.analyze([(-10,"A","001"),(-80,"B","001")])
        self.assertEqual(result["summary"]["net_spend"], 90)

    def test_conflicting_amounts_must_be_flagged(self):
        try:
            result = self.analyze([(-10,"A","001"),(-80,"A","001")])
        except ValueError:
            return
        self.assertIn(result["status"], ("needs_review","unreconciled"))
        self.assertTrue(result["review_notes"])

    def test_distinct_ids_same_purchase_details(self):
        result = self.analyze([(-10,"A","001"),(-10,"A","002")])
        self.assertEqual(result["summary"]["net_spend"], 20)

    def test_exact_duplicate(self):
        result = self.analyze([(-10,"A","001"),(-10,"A","001")])
        self.assertEqual(result["summary"]["net_spend"], 10)


if __name__ == "__main__":
    unittest.main()
