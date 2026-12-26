import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from parse_statements import parse_amount, parse_csv_file, link_internal_transfers
from run_pipeline import run_pipeline


class Regression(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "bank.csv"
        self.path.write_text("""Date,Description,Amount,Type
2026-01-01,Water,-85.00,Payment
2026-01-02,Store,−45.20,
2026-01-03,Other,12/34,
2026-01-04,Other,100.00DR,
""", encoding="utf-8")

    def test_bank(self):
        for account in ("checking", None):
            rows, meta = parse_csv_file(self.path, account_type=account)
            self.assertEqual([r["amount"] for r in rows], [-85, -45.2, -100])
            self.assertEqual(meta["rows_skipped"], 1)

    def test_card(self):
        rows, _ = parse_csv_file(self.path, account_type="credit_card")
        self.assertEqual(rows[0]["amount"], 85)

    def test_formats(self):
        for s, expected in [("−45.20", -45.2), ("$-45.20", -45.2), ("10cr", 10),
                            ("100.00DR", -100), ("(£1,234.56)", -1234.56),
                            ("1.234,56", 1234.56), ("10 DR", -10)]:
            self.assertEqual(parse_amount(s), expected, s)

    def test_invalid(self):
        for s in ["12/34", "1,2", "12$34", "1-2", "-10CR", "1.2.3"]:
            self.assertIsNone(parse_amount(s), s)

    def test_pairing(self):
        for names, expected in [(("BEACH KIOSK", "GIFT"), 0), (("ACH", "GIFT"), 0),
                                (("TRANSFER", "GIFT"), 0), (("TRANSFER", "XFER"), 1),
                                (("TRANSFER", "XFER", "XFER"), 0)]:
            rows = [dict(account=str(i), description=d, amount=50 if i else -50,
                         date="2026-01-01") for i, d in enumerate(names)]
            self.assertEqual(link_internal_transfers(rows), expected, names)

    def test_pipeline(self):
        out = self.path.parent / "out"
        result = run_pipeline([self.path], out, account_type="checking")
        self.assertEqual(result["data_quality"]["rows_skipped"], 1)
        self.assertEqual(json.loads((out / "import_exceptions.json").read_text())[0]["record"], 4)
        self.assertIn("Incomplete import", (out / "report.md").read_text())
        for path in result["outputs"].values():
            self.assertGreater(Path(path).stat().st_size, 0)
