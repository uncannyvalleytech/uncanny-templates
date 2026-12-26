"""Acceptance tests from the independent v2.2 review. Only the import path was changed.
Uses only temporary synthetic data and the Python standard library.
No real statement is read.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_pipeline import run_pipeline
from extract_pdf import parse_transactions_from_text


class Acceptance(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.out = self.root / "out"

    def statement(self, rows, extra="", name="checking.csv"):
        p = self.root / name
        lines = ["Date,Description,Amount" + extra]
        lines.extend(f"2026-01-{i:02d},{row}" for i, row in enumerate(rows, 1))
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return p

    def analyze(self, *paths):
        return run_pipeline(list(paths), self.out, account_type="checking")

    def test_negative_balances(self):
        r = self.analyze(self.statement(["Opening balance,-1000", "Cafe,-10", "Closing balance,-1010"]))
        self.assertEqual((r["status"], r["summary"]["net_spend"]), ("ok", 10))

    def test_gap(self):
        r = self.analyze(self.statement(["Store,-50,950", "Cafe,-10,700"], ",Balance"))
        self.assertEqual(r["status"], "unreconciled")
        self.assertIn("240.00", str(r["review_notes"]))

    def test_currency(self):
        with self.assertRaises(ValueError):
            self.analyze(self.statement(["Store,-100,USD", "Cafe,-100,EUR"], ",Currency"))

    def test_source(self):
        p = self.statement(["Cafe,-10"], name="categorized_transactions.csv")
        before = p.read_bytes()
        with self.assertRaises(ValueError):
            run_pipeline([p], self.root)
        self.assertEqual(p.read_bytes(), before)

    def test_incomplete_coverage(self):
        for rows, extra in [
            (["Cafe,-10,990", "Cafe,-10,980", "Cafe,-999,"], ",Balance"),
            (["Cafe,-10,990,A", "Cafe,-10,980,A", "Cafe,-500,,B"], ",Balance,Account"),
            (["Cafe,-999,990", "Cafe,-10,980"], ",Balance"),
        ]:
            with self.subTest(rows=rows):
                self.assertNotEqual(self.analyze(self.statement(rows, extra))["status"], "ok")

    def test_inconsistent_running_and_summary_balances(self):
        rows = ["Opening balance,1000,", "Cafe,-10,490", "Cafe,-10,480", "Closing balance,980,"]
        self.assertEqual(self.analyze(self.statement(rows, ",Balance"))["status"], "unreconciled")

    def test_conflicting_exports(self):
        files = [self.statement([f"Opening balance,{n},A", "Cafe,-10,A",
                                 f"Closing balance,{n-10},A"], ",Account", f"{n}.csv")
                 for n in (1000, 2000)]
        self.assertIn(self.analyze(*files)["status"], ("needs_review", "unreconciled"))

    def test_currency_conflict(self):
        try:
            result = self.analyze(self.statement(["Store,-100,USD", "Cafe,-€100,USD"], ",Currency"))
        except ValueError:
            return
        self.assertIn(result["status"], ("needs_review", "unreconciled"))
        self.assertNotEqual(result["summary"]["net_spend"], 200)

    def test_pending(self):
        for header in ("Status", "Transaction Status", "Type"):
            with self.subTest(header=header):
                rows = ["Cafe,-10,Pending", "Cafe,-10,Posted"]
                self.assertEqual(self.analyze(self.statement(rows, "," + header))["summary"]["net_spend"], 10)

    def test_pdf_merchant(self):
        text = ("Opening Balance $1000.00\n01/02/2026 NEW BALANCE CHICAGO -120.00\n"
                "01/03/2026 New Balance -50.00\nClosing Balance $830.00\n")
        tx, _ = parse_transactions_from_text(text, "A")
        self.assertEqual(sum(t["amount"] for t in tx), -170)

    def test_preserve_edited_report(self):
        p = self.statement(["Cafe,-10"])
        self.analyze(p)
        report = self.out / "report.md"
        report.write_text(report.read_text() + "\nPersonal annotation\n")
        for _ in range(2):
            try:
                self.analyze(p)
            except ValueError:
                break
        self.assertTrue(any("Personal annotation" in f.read_text() for f in self.out.rglob("*.md")))


if __name__ == "__main__":
    unittest.main()
