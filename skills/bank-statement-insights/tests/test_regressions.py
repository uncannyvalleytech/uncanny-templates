"""Regression tests for the problems found in reviews of v2. All data is invented."""
import csv
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from categorize import is_card_payment, load_rules, normalize_merchant  # noqa: E402
from extract_pdf import parse_transactions_from_text  # noqa: E402
from parse_statements import mask_sensitive_numbers, parse_csv_file  # noqa: E402
from run_pipeline import DEFAULT_RULES_PATH, run_pipeline  # noqa: E402

H = "Date,Description,Amount\n"
BANK = H + "01/03/2026,TRADER JOES,-84.52\n01/10/2026,RENT,-2000.00\n01/15/2026,ACME PAYROLL,5000.00\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def run_files(self, bank=None, cards=None, rules=None, **kw):
        def write(files):
            paths = []
            for name, text in (files or {}).items():
                (self.dir / name).write_text(text, encoding="utf-8")
                paths.append(self.dir / name)
            return paths

        rules_path = None
        if rules is not None:
            rules_path = self.dir / "rules.json"
            rules_path.write_text(json.dumps(rules))
        self.result = run_pipeline(write(bank), self.dir / "out", rules_path=rules_path,
                                   credit_card_paths=write(cards), **kw)
        self.metrics = json.loads((self.dir / "out/metrics.json").read_text())
        with open(self.dir / "out/categorized_transactions.csv", encoding="utf-8") as f:
            self.rows = {r["description"]: r for r in csv.DictReader(f)}
        return self.metrics["summary"]

    def notes(self):
        return " ".join(self.result["review_notes"])


class CardPayments(Base):
    def test_payment_is_never_income(self):
        for wording in ("MOBILE PAYMENT - THANK YOU", "Payment Thank You-Mobile", "INTERNET PAYMENT - THANK YOU",
                        "AUTOMATIC PAYMENT - THANK YOU", "CAPITAL ONE MOBILE PYMT", "DIRECTPAY FULL BALANCE"):
            with self.subTest(wording):
                s = self.run_files(cards={"card.csv": H + f"01/03/2026,TRADER JOES,900\n01/04/2026,ALDI,20\n01/05/2026,{wording},-1500\n"})
                self.assertEqual((s["total_income"], s["net_spend"]), (0, 920))

    def test_capital_one_without_flag(self):
        s = self.run_files({"c1.csv": "Transaction Date,Posted Date,Card No.,Description,Category,Debit,Credit\n"
                            "2026-01-03,2026-01-04,1234,TRADER JOES,Groceries,900,\n2026-01-05,2026-01-06,1234,CAPITAL ONE MOBILE PYMT,Payment,,1500\n"})
        self.assertEqual((s["total_income"], s["net_spend"]), (0, 900))

    def test_issuer_loans_are_not_card_payments(self):
        def pay(d):
            return is_card_payment({"description": d, "amount": -300.0, "account_kind": "bank"})
        for d in ("CHASE CREDIT CRD AUTOPAY", "AMEX EPAYMENT ACH PMT", "CITI AUTOPAY PAYMENT", "BK OF AMER VISA ONLINE PMT"):
            self.assertTrue(pay(d), d)
        for d in ("CAPITAL ONE AUTO LOAN PYMT", "CHASE HOME LENDING PAYMENT", "WELLS FARGO MORTGAGE PMT", "COMED AUTOPAY PAYMENT", "CAPITAL ONE CAFE"):
            self.assertFalse(pay(d), d)

    def test_missing_card_withholds_savings_rate(self):
        s = self.run_files({"chk.csv": H + "01/15/2026,ACME PAYROLL,5000\n01/20/2026,CHASE CREDIT CRD AUTOPAY,-3500\n",
                            "sav.csv": H + "01/20/2026,INTEREST PAYMENT,5\n"})
        self.assertIsNone(s["savings_rate_pct"])
        self.assertEqual(s["savings_rate_status"], "withheld")
        self.assertIn("3,500.00", self.notes())

    def test_card_present_gives_savings_rate(self):
        s = self.run_files({"chk.csv": H + "01/15/2026,ACME PAYROLL,5000\n01/20/2026,CHASE CREDIT CRD AUTOPAY,-1000\n"},
                           {"card.csv": H + "01/03/2026,TRADER JOES,1000\n01/21/2026,Payment Thank You-Mobile,-1000\n"})
        self.assertEqual((s["total_income"], s["net_spend"], s["savings_rate_pct"]), (5000, 1000, 80.0))


class Inputs(Base):
    def test_overlapping_exports(self):
        s = self.run_files({"Jan.csv": BANK, "Jan_Feb.csv": BANK + "02/01/2026,ALDI,-20.00\n"})
        self.assertEqual((s["total_income"], s["net_spend"]), (5000, 2104.52))
        self.assertIn("treated as one account", self.notes())

    def test_different_accounts_stay_separate(self):
        s = self.run_files({"mine.csv": BANK, "joint.csv": H + "01/03/2026,TRADER JOES,-84.52\n01/09/2026,ALDI,-10\n01/12/2026,KROGER,-10\n"})
        self.assertEqual(s["net_spend"], 2189.04)
        self.assertIn("share 1 identical", self.notes())

    def test_missing_and_pdf_paths_stop_the_run(self):
        good = self.dir / "good.csv"
        good.write_text(BANK)
        (self.dir / "feb.pdf").write_bytes(b"%PDF")
        for bad in ("typo.csv", "feb.pdf"):
            with self.assertRaisesRegex(ValueError, "nothing was analyzed"):
                run_pipeline([good, self.dir / bad], self.dir / "out")

    def test_pdf_in_folder_is_reported(self):
        (self.dir / "in").mkdir()
        (self.dir / "in/a.csv").write_text(BANK)
        (self.dir / "in/feb.pdf").write_bytes(b"%PDF")
        r = run_pipeline([self.dir / "in"], self.dir / "out")
        self.assertIn("feb.pdf", " ".join(r["review_notes"]))

    def test_card_also_in_folder_read_once(self):
        (self.dir / "in").mkdir()
        (self.dir / "in/chk.csv").write_text(BANK)
        card = self.dir / "in/x99.csv"
        card.write_text(H + "01/05/2026,CORNER STORE,40\n")
        r = run_pipeline([self.dir / "in"], self.dir / "out", credit_card_paths=[card])
        self.assertEqual((r["summary"]["total_income"], r["summary"]["net_spend"]), (5000, 2124.52))

    def test_unreadable_file_does_not_stop_others(self):
        s = self.run_files({"bad.csv": "hello\nworld\n", "good.csv": BANK})
        self.assertEqual(s["total_income"], 5000)
        self.assertIn("bad.csv was not included", self.notes())

    def test_headerless_wells_fargo(self):
        s = self.run_files({"wf.csv": '"01/03/2026","-84.52","*","","TRADER JOES"\n"01/04/2026","-10.00","*","","ALDI"\n'})
        self.assertEqual(s["net_spend"], 94.52)

    def test_unreconciled_pdf_blocked(self):
        f = self.dir / "p.csv"
        f.write_text(BANK)
        import hashlib
        (self.dir / "p.csv.check.json").write_text(json.dumps(
            {"status": "unreconciled", "sha256": hashlib.sha256(f.read_bytes()).hexdigest()}))
        with self.assertRaisesRegex(ValueError, "does not match"):
            run_pipeline([f], self.dir / "out")
        run_pipeline([f], self.dir / "out", accept_unreconciled=True)

    def test_cli_error_exit_code(self):
        p = subprocess.run([sys.executable, str(SCRIPTS / "run_pipeline.py"), "--input", str(self.dir / "no.csv"),
                            "--out-dir", str(self.dir / "out")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stdout)["status"], "error")


class Signs(Base):
    def amounts(self, text, kind=None):
        (self.dir / "f.csv").write_text(text)
        return [r["amount"] for r in parse_csv_file(self.dir / "f.csv", account_type=kind)[0]]

    def test_typed_files(self):
        head = "Date,Description,Type,Amount\n"
        chase = head + "01/03/2026,A,Sale,-50\n01/05/2026,B,Adjustment,-30\n01/06/2026,C,Return,10\n"
        apple = head + "01/03/2026,A,Purchase,50\n01/31/2026,I,Interest,25\n01/20/2026,P,Payment,-50\n"
        unsigned = head + "01/03/2026,A,Debit,50\n01/04/2026,B,Credit,70\n"
        for kind in (None, "credit_card"):
            self.assertEqual(self.amounts(chase, kind), [-50, -30, 10])
        self.assertEqual(self.amounts(apple, "credit_card"), [-50, -25, 50])
        real_apple = ("Transaction Date,Description,Type,Amount (USD),Purchased By\n01/03/2026,A,Purchase,50,P\n"
                      "01/31/2026,I,Interest,25,P\n01/20/2026,P,Payment,-50,P\n")
        self.assertEqual(self.amounts(real_apple), [-50, -25, 50])
        self.assertEqual(self.amounts(unsigned), [-50, 70])

    def test_negative_never_becomes_a_bank_deposit(self):
        head = "Date,Description,Type,Amount\n01/03/2026,STORE,Debit,50\n"
        for kind in ("Payment", "Transfer", "", "Credit", "Deposit", "ACH"):
            with self.subTest(kind):
                text = head + f"01/04/2026,WATER BILL,{kind},-85\n"
                self.assertEqual(self.amounts(text, "checking"), [-50, -85])
                self.assertEqual(self.amounts(text, "credit_card"), [-50, 85])
        for kind in ("Payment", "Transfer", ""):
            text = head + f"01/04/2026,WATER BILL,{kind},-85\n"
            with self.assertRaisesRegex(ValueError, "signs are mixed"):
                self.amounts(text)
            self.assertEqual(self.amounts(text + "01/05/2026,X,Deposit,900\n"), [-50, -85, 900])

    def test_negative_credit_is_a_reversal_at_a_bank(self):
        text = "Date,Description,Type,Amount\n01/04/2026,WATER,Payment,-85\n01/05/2026,DEPOSIT REVERSED,Credit,-100\n"
        for kind in (None, "checking"):
            self.assertEqual(self.amounts(text, kind), [-85, -100])

    def test_card_payments_and_credits_are_money_in(self):
        head = "Date,Description,Type,Amount\n"
        all_negative = head + "01/03/2026,A,Sale,-50\n01/04/2026,B,Payment,-85\n"
        mixed = head + "01/03/2026,A,Sale,50\n01/04/2026,B,Payment,-85\n01/05/2026,C,Refund,20\n"
        self.assertEqual(self.amounts(all_negative, "credit_card"), [-50, 85])
        self.assertEqual(self.amounts(mixed, "credit_card"), [-50, 85, 20])

    def test_debit_and_credit_on_one_row(self):
        (self.dir / "f.csv").write_text("Date,Description,Debit,Credit\n01/03/2026,A,50,20\n01/04/2026,B,10,0.00\n"
                                        "01/05/2026,C,-,30\n01/06/2026,D,15,oops\n")
        rows, meta = parse_csv_file(self.dir / "f.csv")
        self.assertEqual([r["amount"] for r in rows], [-10, 30])
        self.assertEqual([r["record"] for r in meta["rejected"]], [2, 5])

    def test_debit_column_reversal(self):
        self.assertEqual(self.amounts("Date,Description,Debit,Credit\n01/03/2026,A,50,\n01/04/2026,B,60,\n01/05/2026,A,-50,\n"), [-50, -60, 50])

    def test_impossible_date_is_not_silently_swapped(self):
        (self.dir / "f.csv").write_text(H + "01/14/2026,A,-1\n01/15/2026,B,-1\n13/02/2026,C,-1\n")
        rows, meta = parse_csv_file(self.dir / "f.csv")
        self.assertEqual((len(rows), meta["rows_skipped"]), (2, 1))


class Categories(Base):
    def test_payments_to_people_are_spending(self):
        s = self.run_files({"c.csv": H + "01/20/2026,ZELLE TRANSFER TO JOHN SMITH,-1500\n01/21/2026,WIRE TRANSFER TO CONTRACTOR,-3000\n01/22/2026,ZELLE FROM FRIEND,60\n"})
        self.assertEqual((s["total_income"], s["net_spend"]), (None, 4500))
        self.assertEqual(self.metrics["needs_review"]["money_in"], 60)

    def test_transfers(self):
        self.run_files({"c.csv": H + "01/02/2026,ONLINE TRANSFER TO SAV ...1234,-100\n01/03/2026,ONLINE TRANSFER TO J SMITH,-200\n"})
        self.assertEqual(self.rows["ONLINE TRANSFER TO SAV ...1234"]["cost_type"], "transfer")
        self.assertEqual(self.rows["ONLINE TRANSFER TO J SMITH"]["cost_type"], "review")

    def test_card_refund_nets_against_merchant(self):
        s = self.run_files(cards={"card.csv": H + "01/02/2026,ODD SHOP,100\n01/03/2026,ALDI,20\n01/09/2026,ODD SHOP,-40\n"})
        self.assertEqual((s["total_income"], s["net_spend"]), (0, 80))

    def test_whole_words(self):
        want = {"SIXTH STREET DELI": "Uncategorized", "GERALDINES": "Uncategorized", "GUSTO PIZZERIA": "Uncategorized",
                "ALDI 12345": "Groceries", "MCDONALD'S F123": "Dining & Coffee", "AMERICAN AIRLINES": "Travel",
                "NETFLIX.COM": "Subscriptions & Software", "SPECTRUM SALON": "Uncategorized", "SPECTRUM 855-707-7328": "Utilities",
                "JEWEL-OSCO 3443": "Groceries", "COMED PAYMENT": "Utilities", "VENTRA MOBILE": "Transportation"}
        self.run_files({"c.csv": H + "".join(f"01/{i + 2:02d}/2026,{d},-20\n" for i, d in enumerate(want))})
        self.assertEqual({d: self.rows[d]["category"] for d in want}, want)

    def test_user_rule_wins(self):
        rule = {"pattern": "ZELLE FROM TENANT", "match_type": "word", "category": "Income", "subcategory": "Other Income", "cost_type": "income"}
        s = self.run_files({"c.csv": H + "01/02/2026,ZELLE FROM TENANT,900\n"}, rules=[rule])
        self.assertEqual(s["total_income"], 900)

    def test_bad_rule_is_explained(self):
        for bad in ({"match_type": "regex", "pattern": "("}, {"match_type": "regexp", "pattern": "A"}):
            path = self.dir / "r.json"
            path.write_text(json.dumps([dict(bad, category="X", cost_type="fixed")]))
            with self.assertRaises(ValueError):
                load_rules(DEFAULT_RULES_PATH, path)

    def test_reference_numbers_do_not_split_merchants(self):
        names = {normalize_merchant(mask_sensitive_numbers(f"COMCAST {n}")) for n in ("12345678", "12348888", "99995678")}
        self.assertEqual(names, {"Comcast"})


class Recurring(Base):
    def test_ended_and_coincidental(self):
        self.run_files({"c.csv": H + "01/05/2025,HULU,-20\n02/05/2025,HULU,-20\n10/01/2025,SUSHI BAR,-60\n10/31/2025,SUSHI BAR,-70\n"
                        "10/09/2025,NETFLIX,-15\n11/09/2025,NETFLIX,-15\n12/09/2025,NETFLIX,-15\n12/20/2025,RENT,-1000\n"})
        got = {r["merchant"]: r["active"] for r in self.metrics["recurring_charges"]}
        self.assertEqual(got, {"HULU": False, "Netflix": True})
        self.assertEqual(self.metrics["recurring_summary"]["annual_total"], 180)


    def test_interest_on_two_cards_is_not_a_subscription(self):
        self.run_files({"app.csv": BudgetingAppExport.HEAD
                        + "2026-11-12,Capital One,Financial Fees,Savor (...1),INTEREST CHARGE:PURCHASES,,-10,,,,false,1\n"
                        + "2026-11-19,Capital One,Financial Fees,Quicksilver (...2),INTEREST CHARGE:PURCHASES,,-1,,,,false,2\n"
                        + "2026-11-03,Apple,Entertainment,Savor (...1),APPLE.COM/BILL,,-3,,,,false,3\n"
                        + "2026-11-10,Apple,Entertainment,Savor (...1),APPLE.COM/BILL,,-3,,,,false,4\n"})
        self.assertEqual(self.metrics["recurring_charges"], [])


class Pdf(unittest.TestCase):
    def test_year_ignores_fine_print(self):
        t, _ = parse_transactions_from_text("Terms revised 2019. Statement 01/01/2026 - 01/31/2026\n01/03 TRADER JOES -50.00\n", "A")
        self.assertEqual(t[0]["date"], "2026-01-03")

    def test_sections_across_new_year(self):
        t, r = parse_transactions_from_text(
            "Statement 12/10/2025 - 01/09/2026\nBeginning Balance $100.00\nEnding Balance $1,150.00\nDeposits\n12/15 PAYROLL 1000.00\n"
            "01/02 PAYROLL 1000.00\nWithdrawals\n12/20 RENT 900.00\n01/05 ALDI 50.00\n", "A")
        self.assertEqual([(x["date"], x["amount"]) for x in t],
                         [("2025-12-15", 1000), ("2026-01-02", 1000), ("2025-12-20", -900), ("2026-01-05", -50)])
        self.assertTrue(r["balanced"])

    def test_card_signs(self):
        t, r = parse_transactions_from_text(
            "Previous Balance $100.00\nNew Balance $50.00\nOpening/Closing Date 12/10/25 - 01/09/26\nPayments\n01/02 PAYMENT 100.00\nPurchases\n12/15 12/16 ALDI 50.00\n", "A")
        self.assertEqual([(x["date"], x["description"], x["amount"]) for x in t], [("2026-01-02", "PAYMENT", 100), ("2025-12-15", "ALDI", -50)])
        self.assertTrue(r["balanced"])

    def test_card_purchase_headings(self):
        for heading in ("PURCHASE", "NEW ACTIVITY"):
            t, r = parse_transactions_from_text(
                "Previous Balance $170.00\nNew Balance $95.50\nMinimum Payment Due $25.00\nPAYMENTS AND OTHER CREDITS\n"
                f"12/21/2025 Payment Thank You -170.00\n{heading}\n12/22/2025 JEWEL 80.00\n01/03/2026 NETFLIX 15.50\n", "A")
            self.assertEqual([x["amount"] for x in t], [170, -80, -15.5])
            self.assertTrue(r["balanced"])

    def test_running_balance(self):
        t, r = parse_transactions_from_text("Beginning Balance $100.00\nEnding Balance $130.00\n01/02/2026 SHOP 20.00 80.00\n01/03/2026 PAY 50.00 130.00\n", "A")
        self.assertEqual([x["amount"] for x in t], [-20, 50])
        self.assertTrue(r["balanced"])

    def test_problems_are_reported(self):
        _, r = parse_transactions_from_text("01/03 ALDI 50.00\n", "A")
        self.assertTrue(r["needs_year"])
        _, r = parse_transactions_from_text("01/03/2026 ALDI 50.00\n01/04/2026 X 1.00 2.00 3.00 4\n", "A")
        self.assertEqual(len(r["problems"]), 2)


class Integrity(Base):
    def test_balance_rows_are_never_transactions(self):
        s = self.run_files({"a.csv": H + "01/01/2026,Opening Balance,-1000\n01/02/2026,ALDI,-10\n01/02/2026,Balance Forward 01/02,-1010\n"
                            "01/03/2026,Total Withdrawals,-10\n01/03/2026,Closing Balance as of 01/03/2026,-1010\n"})
        self.assertEqual((s["total_income"], s["net_spend"], self.result["status"]), (0, 10, "ok"))

    def test_balance_words_in_real_transactions(self):
        s = self.run_files({"a.csv": H + "01/02/2026,NEW BALANCE CHICAGO,-120\n01/03/2026,NEW BALANCE,-50\n01/04/2026,BALANCE TRANSFER FEE,-5\n"})
        self.assertEqual(s["net_spend"], 175)
        t, _ = parse_transactions_from_text("Opening Balance $1,020.00\n01/02/2026 NEW BALANCE CHICAGO -120.00\n01/03/2026 New Balance 900.00\n", "A")
        self.assertEqual([x["amount"] for x in t], [-120])  # 900 completes the statement, so it is a balance
        t, r = parse_transactions_from_text("01/02/2026 ALDI -120.00\n01/03/2026 New Balance 50.00\n", "A")
        self.assertEqual([x["amount"] for x in t], [-120, -50])
        self.assertIn("New Balance", " ".join(r["problems"]))

    def test_currencies_are_never_added(self):
        column = {"a.csv": "Date,Description,Amount,Currency\n01/02/2026,ALDI,-100,USD\n01/03/2026,ALDI,-100,EUR\n"}
        for files in (column, {"a.csv": H + "01/02/2026,ALDI,-$100\n", "b.csv": H + "01/02/2026,TESCO,-€100\n"},
                      {"a.csv": H + "01/02/2026,ALDI,-100\n", "b.csv": "Date,Description,Amount (EUR)\n01/02/2026,TESCO,-100\n"}):
            with self.assertRaisesRegex(ValueError, "Mixed currencies"):
                self.run_files(files)
        for code in ("USD", "EUR"):
            s = self.run_files(column, currency=code, exclude_other_currencies=True)
            self.assertEqual(s["net_spend"], 100)
            self.assertIn("Left out", self.notes())
        with self.assertRaisesRegex(ValueError, "Every row is in EUR"):
            self.run_files({"a.csv": "Date,Description,Amount (EUR)\n01/02/2026,ALDI,-100\n"})
        self.assertEqual(self.run_files({"a.csv": H + "01/02/2026,ALDI,-$100\n"}, currency="CAD")["net_spend"], 100)

    def test_pdf_currency_comes_from_the_balances(self):
        t, _ = parse_transactions_from_text("Opening balance £100.00\nClosing balance £90.00\n01/02/2026 TESCO 10.00 90.00\n", "A")
        self.assertEqual((t[0]["amount"], t[0]["currency"]), (-10, "GBP"))

    def check(self, body, head="Date,Description,Amount,Balance\n", **kw):
        self.run_files({"a.csv": head + body}, **kw)
        return self.result["status"], self.result["reconciliation"]

    def test_running_balance(self):
        opening = "01/01/2026,Opening Balance,,1000\n"
        rows = ["01/02/2026,ALDI,-10,990\n", "01/03/2026,ALDI,-10,\n", "01/03/2026,ALDI,-5,975\n", "01/04/2026,ACME PAYROLL,100,1075\n"]
        for order in (rows, [rows[3], rows[2], rows[1], rows[0]]):
            self.assertEqual(self.check(opening + "".join(order))[0], "ok")
            status, proof = self.check("".join(order))  # nothing proves the first amount
            self.assertEqual((status, proof["unverified"], proof["unverified_value"]), ("ok_unverified", 1, 10))
        self.assertEqual(self.check(rows[0] + rows[3])[0], "unreconciled")
        self.assertIn("15.00", self.notes())
        self.assertEqual(self.check("01/02/2026,ALDI,-10,990\n01/03/2026,ALDI,-10,740\n")[0], "unreconciled")
        self.assertIn("240.00", self.notes())

    def test_rows_without_a_balance_are_not_proven(self):
        status, proof = self.check("01/01/2026,Opening Balance,,1000\n01/02/2026,ALDI,-10,990\n01/03/2026,ALDI,-10,980\n01/04/2026,MYSTERY,-999,\n")
        self.assertEqual((status, proof["verified"], proof["unverified_value"], proof["coverage_pct"]), ("ok_unverified", 2, 999, 66.6))
        self.assertEqual(self.rows["MYSTERY"]["verified"], "False")

    def test_each_account_needs_its_own_proof(self):
        head = "Date,Description,Amount,Balance,Account\n"
        a = "01/01/2026,Opening Balance,,1000,A\n01/02/2026,ALDI,-10,990,A\n"
        status, proof = self.check(a + "01/04/2026,KROGER,-500,,B\n", head)
        self.assertEqual((status, proof["accounts_verified"], proof["accounts"]), ("ok_unverified", 1, 2))
        self.assertEqual(self.check(a + "01/01/2026,Opening Balance,,600,B\n01/04/2026,KROGER,-500,100,B\n", head)[0], "ok")

    def test_offsetting_balance_errors_do_not_cancel(self):
        status, proof = self.check("01/01/2026,Opening Balance,,1000\n01/02/2026,ALDI,-10,490\n01/03/2026,ALDI,-10,480\n01/04/2026,Closing Balance,,980\n")
        self.assertEqual((status, proof["unexplained_difference"]), ("unreconciled", 500))

    def test_shuffled_rows_within_a_day(self):
        body = "01/01/2026,Opening Balance,,1000\n01/02/2026,C,-30,940\n01/02/2026,A,-10,990\n01/02/2026,B,-20,970\n"
        self.assertEqual(self.check(body)[0], "ok")

    def test_opening_balance_option(self):
        for opening, want in ((1000, "ok"), (1500, "unreconciled")):
            self.assertEqual(self.check("01/02/2026,ALDI,-10,990\n01/03/2026,ALDI,-10,980\n", opening_balances={"a.csv": opening})[0], want)
        with self.assertRaisesRegex(ValueError, "not loaded"):
            self.check("01/02/2026,ALDI,-10,990\n", opening_balances={"typo.csv": 1})

    def test_consecutive_statements(self):
        head = "Date,Description,Amount,Balance,Account\n"
        jan = head + "01/01/2026,Opening Balance,,1000,A\n01/02/2026,ALDI,-10,990,A\n"
        self.run_files({"jan.csv": jan, "feb.csv": head + "02/02/2026,ALDI,-10,980,A\n02/03/2026,ALDI,-10,970,A\n"})
        self.assertEqual(self.result["status"], "ok")
        self.run_files({"jan.csv": jan, "feb.csv": head + "02/02/2026,ALDI,-10,680,A\n"})
        self.assertEqual(self.result["status"], "needs_review")
        self.assertIn("300.00 between jan.csv and feb.csv", self.notes())

    def test_contradictory_statements_are_not_merged(self):
        def text(n, account):
            tail = ",Chk" if account else ""
            return ("Date,Description,Amount" + (",Account" if account else "") + f"\n01/01/2026,Opening Balance,{n}{tail}\n"
                    f"01/02/2026,ALDI,-10{tail}\n01/03/2026,Closing Balance,{n - 10}{tail}\n")
        for account in (True, False):
            s = self.run_files({"a.csv": text(1000, account), "b.csv": text(2000, account)})
            self.assertEqual((self.result["status"], s["net_spend"]), ("unreconciled", 20))
            self.assertIn("different balances", self.notes())
            s = self.run_files({"a.csv": text(1000, account), "b.csv": text(1000, account)})
            self.assertEqual(s["net_spend"], 10)

    def test_currency_marks_must_agree(self):
        conflict = {"a.csv": "Date,Description,Amount,Currency\n01/02/2026,ALDI,-100,USD\n01/03/2026,TESCO,-€100,USD\n"}
        with self.assertRaisesRegex(ValueError, "Currency marks disagree"):
            self.run_files(conflict)
        self.assertEqual(self.run_files(conflict, exclude_other_currencies=True)["net_spend"], 100)
        self.assertEqual(self.run_files({"a.csv": "Date,Description,Amount (USD),Currency\n01/02/2026,ALDI,-$100,USD\n"})["net_spend"], 100)

    def test_unsettled_rows_under_any_heading(self):
        for head, value in (("Transaction Status", "Pending"), ("Type", "pending"), ("State", "Authorization"), ("Posting Status", "Not posted"),
                            ("Pending", "TRUE"), ("Status", "Declined")):
            other = "FALSE" if value == "TRUE" else "Posted"
            with self.subTest(head):
                s = self.run_files({"a.csv": f"Date,Description,Amount,{head}\n01/02/2026,ALDI,-10,{value}\n01/03/2026,ALDI,-10,{other}\n"})
                self.assertEqual(s["net_spend"], 10)
        self.run_files({"a.csv": "Date,Description,Amount,Status\n01/02/2026,ALDI,-10,Quarantined\n"})
        self.assertIn("unfamiliar status Quarantined", self.notes())

    def test_reversed_signs_are_caught(self):
        self.assertEqual(self.check("01/02/2026,A,10,990\n01/03/2026,B,10,980\n01/04/2026,PAYROLL,-50,1030\n")[0], "unreconciled")
        self.assertIn("look reversed", self.notes())

    def test_opening_and_closing_rows(self):
        for closing, want in ((990, "ok"), (750, "unreconciled")):
            self.assertEqual(self.check(f"01/01/2026,Opening Balance,1000\n01/02/2026,ALDI,-10\n01/03/2026,Closing Balance,{closing}\n", H)[0], want)

    def test_bank_of_america_summary_block(self):
        text = ('Description,,Summary Amt.\nBeginning balance as of 01/01/2026,,"1,000.00"\nTotal debits,,"-84.52"\nEnding balance as of 01/31/2026,,"%s"\n\n'
                'Date,Description,Amount,Running Bal.\n01/01/2026,Beginning balance as of 01/01/2026,,"1,000.00"\n01/03/2026,TRADER JOES,"-84.52","915.48"\n')
        self.assertEqual(self.check(text % "915.48", "")[0], "ok")
        self.assertEqual(self.check(text % "675.48", "")[0], "unreconciled")

    def test_card_balance_is_money_owed(self):
        self.run_files(cards={"c.csv": "Date,Description,Amount,Balance\n01/02/2026,ALDI,50,150\n01/03/2026,KROGER,20,170\n01/04/2026,PAYMENT THANK YOU,-100,70\n"})
        self.assertEqual(self.result["reconciliation"]["verified"], 2)

    def test_no_balances_is_not_called_verified(self):
        self.run_files({"c.csv": BANK})
        self.assertEqual(self.result["status"], "ok_unverified")

    def test_inputs_and_foreign_files_are_never_overwritten(self):
        source = self.dir / "categorized_transactions.csv"
        source.write_text(BANK)
        for paths in ([source], [self.dir]):
            with self.assertRaisesRegex(ValueError, "overwritten"):
                run_pipeline(paths, self.dir)
            self.assertEqual(source.read_text(), BANK)
        out = self.dir / "mine"
        out.mkdir()
        (out / "report.md").write_text("MY NOTES")
        with self.assertRaisesRegex(ValueError, "not created by this tool"):
            run_pipeline([source], out)
        self.assertEqual([(p.name, p.read_text()) for p in out.iterdir()], [("report.md", "MY NOTES")])

    def test_rerun_into_statement_folder(self):
        (self.dir / "bank.csv").write_text(BANK)
        for _ in range(3):
            r = run_pipeline([self.dir], self.dir)
            self.assertEqual(r["summary"]["net_spend"], 2084.52)

    def test_pending_rows(self):
        s = self.run_files({"a.csv": "Date,Description,Amount,Status\n01/02/2026,ALDI,-10,Pending\n01/03/2026,ALDI,-10,Posted\n"})
        self.assertEqual(s["net_spend"], 10)

    def test_missing_month(self):
        self.run_files({"a.csv": H + "".join(f"{m:02d}/{d:02d}/2026,SHOP {d},-10\n" for m in (1, 2, 4) for d in range(1, 28, 3))})
        self.assertIn("2026-03", self.notes())

    def test_control_totals(self):
        from integrity import check_control_totals
        self.run_files({"c.csv": BANK})
        txns = [{"cost_type": "variable", "amount": -84.52}, {"cost_type": "fixed", "amount": -2000.0}, {"cost_type": "income", "amount": 5000.0}]
        check_control_totals(txns, self.metrics)
        self.metrics["summary"]["net_spend"] += 0.01
        with self.assertRaisesRegex(ValueError, "Internal check"):
            check_control_totals(txns, self.metrics)

    def test_manifest_and_reasons(self):
        self.run_files({"acct_123456789012.csv": BANK})
        text = (self.dir / "out/run_manifest.json").read_text()
        self.assertEqual(len(json.loads(text)["files"][0]["sha256"]), 64)
        self.assertNotIn("123456789012", text)
        self.assertEqual(self.rows["TRADER JOES"]["why"], "TRADER JOE")

    def test_unsafe_text_in_spreadsheet_and_report(self):
        self.run_files({"c.csv": 'Date,Description,Amount\n01/02/2026,"=HYPERLINK(""http://x"")",-900\n01/03/2026,![a](http://x/y),-800\n'})
        self.assertIn("'=HYPERLINK", (self.dir / "out/categorized_transactions.csv").read_text())
        self.assertNotIn("![a](", (self.dir / "out/report.md").read_text().replace("\\[", ""))


class BudgetingAppExport(Base):
    """One file holding bank and card accounts, with a cleaned merchant name and the bank's wording."""
    HEAD = "Date,Merchant,Category,Account,Original Statement,Notes,Amount,Tags,Owner,Reviewed,Pending,Id\n"

    def app(self, *rows):
        body = "".join(f"2026-11-{d:02d},{m},{c},{a},{o},,{amt},,Shared,,{p},{i}\n" for i, (d, m, c, a, o, amt, p) in enumerate(rows))
        return self.run_files({"app.csv": self.HEAD + body})

    def test_whole_month(self):
        chk, card, sav = "TOTAL CHECKING (...1111)", "CREDIT CARD (...2222)", "House - Cash Reserve (...3333)"
        s = self.app(
            (1, "Employer", "Paychecks", chk, "EMPLOYER PAYROLL PPD ID: 9111111199", 3000, "false"),
            (2, "Chase", "Credit Card Payment", chk, "Payment to Chase card ending in 2222 11/02", -500, "false"),
            (2, "Chase", "Credit Card Payment", card, "Payment Thank You-Mobile", 500, "false"),
            (3, "Betterment", "Transfer", chk, "BETTERMENT SEC TRANSFER A1 WEB ID: 1", -200, "false"),
            (4, "Betterment", "Interest", sav, "INVBANKTRAN CREDIT ACH Cash Inflow Recurring Deposit", 200, "false"),
            (4, "Betterment", "Interest", sav, "INVBANKTRAN INT Interest Payment", 5, "false"),
            (5, "Corner Shop", "Groceries", card, "SQ *CORNER", -40, "false"),
            (6, "Gadget Co", "Electronics", card, "GADGET", -60, "false"),
            (7, "Gadget Co", "Electronics", card, "GADGET", 15, "false"),
            (8, "Pat Doe", "Transfer", chk, "Zelle payment to Pat Doe X1", -700, "false"),
            (9, "Corner Shop", "Groceries", card, "SQ *CORNER", -99, "true"),
        )
        self.assertEqual((s["total_income"], s["net_spend"], s["refunds_total"]), (3005, 785, 15))
        self.assertEqual(s["savings_rate_status"], "ok")
        self.assertIn("700.00 in total", self.notes())
        self.assertEqual(self.metrics["needs_review"]["count"], 0)
        self.assertEqual(self.metrics["data_quality"]["transfers_excluded"], 4)

    def test_missing_card_is_noticed(self):
        s = self.app((1, "Employer", "Paychecks", "360 Checking (...1111)", "EMPLOYER", 3000, "false"),
                     (2, "American Express", "Credit Card Payment", "360 Checking (...1111)", "AMEX EPAYMENT", -900, "false"),
                     (3, "Shop", "Shopping", "Savor (...2222)", "SHOP", -10, "false"))
        self.assertEqual((s["net_spend"], s["savings_rate_status"]), (10, "withheld"))
        self.assertIn("900.00", self.notes())

    def test_unknown_money_in_stays_out_of_income(self):
        s = self.app((1, "Someone", "Miscellaneous", "My Checking (...1)", "DEPOSIT", 50, "false"),
                     (2, "Shop", "Shopping", "My Checking (...1)", "SHOP CREDIT", 20, "false"))
        self.assertEqual((s["total_income"], self.metrics["needs_review"]["money_in"]), (None, 70))
        self.assertEqual(self.metrics["provisional_do_not_report"]["total_income"], 0)

    def test_card_only_export_is_not_flipped(self):
        s = self.app((1, "Shop", "Groceries", "Savor (...2)", "SHOP", -50, "false"), (2, "Shop", "Groceries", "Savor (...2)", "SHOP", 5, "false"),
                     (3, "Shop", "Groceries", "Savor (...2)", "SHOP", 6, "false"))
        self.assertEqual(s["net_spend"], 39)

    def test_ids_decide_duplicates_between_files(self):
        row = "2026-11-05,Shop,Groceries,Savor (...2),{},,-15,,Pat,true,false,{}\n"
        s = self.run_files({"a.csv": self.HEAD + row.format("SHOP", "a1"), "b.csv": self.HEAD + row.format("SHOP", "b2")})
        self.assertEqual(s["net_spend"], 30)
        s = self.run_files({"a.csv": self.HEAD + row.format("SHOP", "a1"), "b.csv": self.HEAD + row.format("SHOP #221", "a1")})
        self.assertEqual(s["net_spend"], 15)
        self.assertEqual((self.rows["SHOP"]["transaction_id"], self.rows["SHOP"]["owner"]), ("a1", "Pat"))
        plain = "Date,Description,Amount,Account\n2026-11-05,SHOP,-15,Savor (...2)\n"
        for files in ({"a.csv": self.HEAD + row.format("SHOP", "a1"), "b.csv": plain}, {"a.csv": plain, "b.csv": self.HEAD + row.format("SHOP", "a1")}):
            self.assertEqual(self.run_files(files)["net_spend"], 15)

    IDS = "Date,Description,Amount,Account,Id\n"

    def test_ids_belong_to_one_account(self):
        s = self.run_files({"a.csv": self.IDS + "2026-11-01,CAFE,-10,A,001\n", "b.csv": self.IDS + "2026-11-01,CAFE,-80,B,001\n"})
        self.assertEqual((s["net_spend"], self.result["review_notes"]), (90, []))

    def test_same_id_and_amount_is_one_transaction(self):
        row = "2026-11-0{},CAFE{},-10,A,001\n"
        s = self.run_files({"a.csv": self.IDS + row.format(1, "") * 2})
        self.assertEqual(s["net_spend"], 10)
        self.assertIn("counted once", self.notes())
        s = self.run_files({"a.csv": self.IDS + row.format(1, ""), "b.csv": self.IDS + row.format(4, " POSTED")})
        self.assertEqual((s["net_spend"], self.result["review_notes"]), (10, []))

    def test_same_id_with_another_amount_is_reported(self):
        a, b = "2026-11-01,CAFE,-15,A,001\n", "2026-11-02,CAFE,-18,A,001\n"
        for files in ({"a.csv": self.IDS + a + b}, {"a.csv": self.IDS + a, "b.csv": self.IDS + b}):
            s = self.run_files(files)
            self.assertEqual((s["net_spend"], self.result["status"]), (33, "needs_review"))
            self.assertIn("one transaction ID is used for", self.notes())

    def test_a_blank_id_does_not_disable_the_others(self):
        s = self.run_files({"a.csv": self.IDS + "2026-11-01,SHOP,-15,A,x1\n",
                            "b.csv": self.IDS + "2026-11-01,SHOP #2,-15,A,x1\n2026-11-02,OTHER,-4,A,\n2026-11-02,OTHER,-4,A,\n"})
        self.assertEqual(s["net_spend"], 23)

    def test_customer_number_is_not_a_transaction_id(self):
        s = self.run_files({"a.csv": self.IDS + "".join(f"2026-11-0{d},SHOP,-10,A,CUST7\n" for d in (1, 2, 3, 3))})
        self.assertEqual(s["net_spend"], 40)
        self.assertIn("ID column repeats", self.notes())

    def test_balances_outrank_a_repeated_id(self):
        s = self.run_files({"a.csv": "Date,Description,Amount,Balance,Account,Id\n2026-11-01,Opening Balance,,100,A,\n"
                                     "2026-11-01,CAFE,-10,90,A,1\n2026-11-01,CAFE,-10,80,A,1\n"})
        self.assertEqual((s["net_spend"], self.result["status"]), (20, "ok"))

    def test_long_id_under_two_account_names(self):
        row = "2026-11-01,SHOP,-15,{},900000000000000001\n"
        self.run_files({"a.csv": self.IDS + row.format("Savor"), "b.csv": self.IDS + row.format("Dining")})
        self.assertIn("one renamed account", self.notes())

    def test_misleading_headlines_are_withheld(self):
        chk = "My Checking (...1)"
        s = self.app((1, "X", "Other", chk, "DEPOSIT", 4000, "false"), (2, "Shop", "Groceries", chk, "SHOP", -15, "false"))
        self.assertEqual(s["withheld"], ["net_cashflow", "savings_rate", "total_income"])
        report = (self.dir / "out/report.md").read_text()
        self.assertIn("| Total Income | Not reliable yet |", report)
        self.assertNotIn("-$15.00", report.split("## 2.")[0])
        s = self.app((1, "Job", "Paychecks", chk, "PAYROLL", 4000, "false"), (2, "Amex", "Credit Card Payment", chk, "AMEX EPAYMENT", -900, "false"))
        self.assertEqual(s["withheld"], ["net_cashflow", "savings_rate"])
        self.assertIsNone(s["net_cashflow"])
        self.assertIsNone(self.metrics["monthly_trends"][0]["net_cashflow"])
        self.assertNotIn("provisional_do_not_report", self.result)
        s = self.app((1, "Job", "Paychecks", chk, "PAYROLL", 4000, "false"), (2, "Shop", "Groceries", chk, "SHOP", -15, "false"))
        self.assertEqual(s["withheld"], [])

    def test_disagreements_with_the_app_are_listed(self):
        self.app((1, "Pat", "Transfer", "My Checking (...1)", "Zelle payment to Pat", -70, "false"),
                 (2, "Shop", "Groceries", "My Checking (...1)", "SHOP", -15, "false"))
        flow = self.metrics["flow_differs_from_export"]
        self.assertEqual((flow["count"], flow["total"]), (1, 70))
        self.app((1, "Apple", "Entertainment", "Savor (...2)", "APPLE.COM/US", -3000, "false"), (2, "Shop", "Groceries", "Savor (...2)", "SHOP", -15, "false"))
        cat = self.metrics["category_differs_from_export"]
        self.assertEqual((cat["count"], cat["total"], self.metrics["flow_differs_from_export"]["count"]), (1, 3000, 0))
        self.assertEqual(self.rows["APPLE.COM/US"]["category_differs_from_export"], "True")

    def test_top_merchant_shows_its_main_category(self):
        self.app((1, "Apple", "Entertainment", "Savor (...2)", "APPLE.COM/US", -3000, "false"), (2, "Apple", "Entertainment", "Savor (...2)", "APPLE.COM/BILL", -3, "false"))
        self.assertEqual(self.metrics["top_merchants_by_spend"][0]["category"], "Shopping")

    def rows90(self, *rows):
        body = "".join(f"{d},{m},{c},{a},{o},,{amt},,,,false,{i}\n" for i, (d, m, c, a, o, amt) in enumerate(rows))
        return self.run_files({"app.csv": self.HEAD + body})

    def test_loan_account_side_is_excluded(self):
        chk, car = "TOTAL CHECKING (...1111)", "CAR ACCOUNT (...4444)"
        pay = ("2026-10-01", "Bank", "Loan Repayment", chk, "Online Payment 10000000001 To Auto Loan 4444 10/01", -300)
        got = ("2026-10-01", "Bank", "Transfer", car, "Payment", 300)
        s = self.rows90(pay, got, got)  # the app lists the loan side twice
        self.assertEqual((s["net_spend"], self.metrics["needs_review"]["count"]), (300, 0))
        self.assertEqual(self.notes(), "")
        self.rows90(pay, got, ("2026-11-02", "Bank", "Transfer", car, "Payment", 300))
        self.assertIn("300.00 of loan payments came from an account that is not in these files", self.notes())

    def test_partial_months_are_not_compared(self):
        shop, card = "Savor (...2)", "Savor (...2)"
        rows = [(f"2026-{m:02d}-{d:02d}", "Shop", "Groceries", card, "SHOP", -100) for m, days in
                ((8, (28,)), (9, (1, 15, 30)), (10, (1, 15, 31)), (11, (2, 10))) for d in days]
        self.rows90(*rows)
        self.assertEqual(self.metrics["month_comparison"], {"from": "2026-09", "to": "2026-10"})
        self.assertEqual([m["partial"] for m in self.metrics["monthly_trends"]], [True, False, False, True])
        self.assertEqual(self.metrics["categories"][0]["mom_delta"], 0)
        self.assertEqual(self.metrics["anomalies"]["category_spikes"], [])

    def test_several_subscriptions_under_one_name(self):
        card = "Savor (...2)"
        rows = [(f"2026-{m:02d}-{d:02d}", "Apple", "Entertainment", card, "APPLE.COM/BILL", a) for m in (9, 10, 11) for d, a in ((6, -5.5), (10, -1.5))]
        rows += [("2026-10-21", "Apple", "Entertainment", card, "APPLE.COM/BILL", -64), ("2026-11-14", "Apple", "Entertainment", card, "APPLE.COM/US", -3000)]
        self.rows90(*rows)
        self.assertEqual({(r["merchant"], r["cadence"], r["annual_estimate"]) for r in self.metrics["recurring_charges"]},
                         {("Apple (5.50)", "monthly", 66.0), ("Apple (1.50)", "monthly", 18.0)})

    def test_renamed_merchant_and_irregular_visits(self):
        chk = "My Checking (...1)"
        gym = [(d, m, "Fitness", chk, f"POS*GYMPLACE 555-555-0100 ZZ {d[5:7]}/{d[8:]}", -33) for d, m in
               (("2026-10-08", "Gymplace"), ("2026-11-07", "Gymplace"), ("2026-12-09", "Gym Place Fitness"))]
        store = [(d, "Drugstore", "Medical", chk, "DRUGSTORE", -17) for d in ("2026-10-11", "2026-10-22", "2026-12-02")]
        self.rows90(*gym, *store)
        self.assertEqual([(r["merchant"], r["count"], r["active"]) for r in self.metrics["recurring_charges"]], [("Gym Place Fitness", 3, True)])

    def test_card_reward_is_not_a_refund_of_interest(self):
        card = "Savor (...2)"
        s = self.rows90(("2026-10-01", "Bank", "Financial Fees", card, "INTEREST CHARGE:PURCHASES", -20),
                        ("2026-10-09", "Bank", "Other Income", card, "CREDIT-CASH BACK REWARD", 25.75),
                        ("2026-10-27", "Bank", "Interest", card, "INTEREST CHARGE ADJUSTMENT", 0.5))
        self.assertEqual((s["total_income"], s["net_spend"]), (25.75, 19.5))

    def test_export_category_beats_the_card_reader(self):
        self.rows90(("2026-10-01", "Comedy Club", "Entertainment & Recreation", "Savor (...2)", "TST*COMEDY CLUB", -45))
        self.assertEqual(self.metrics["categories"][0]["category"], "Entertainment")

    def test_user_rule_beats_the_app(self):
        rule = {"pattern": "PAT DOE", "match_type": "word", "category": "Housing", "subcategory": "Rent & Mortgage", "cost_type": "fixed"}
        row = "2026-11-08,Pat Doe,Transfer,My Checking (...1),Zelle payment to Pat Doe X1,,-700,,Shared,,false,1\n"
        self.run_files({"app.csv": self.HEAD + row}, rules=[rule])
        self.assertEqual(self.metrics["cost_type_breakdown"]["fixed"], 700)


class CardMatching(Base):
    HEAD, rows90 = BudgetingAppExport.HEAD, BudgetingAppExport.rows90
    CHK = "My Checking (...1111)"

    def pay(self, day, who, text, amount, account=None):
        return (f"2026-10-{day:02d}", who, "Credit Card Payment", account or self.CHK, text, amount)

    def cover(self, *rows):
        job = ("2026-10-01", "Job", "Paychecks", self.CHK, "PAYROLL", 5000)
        end = ("2026-10-31", "Shop", "Groceries", "CREDIT CARD (...2222)", "SHOP", -10)
        self.rows90(job, *rows, end)
        return self.metrics["card_coverage"], self.metrics["summary"]["savings_rate_status"]

    def test_issuers_must_agree(self):
        c, status = self.cover(self.pay(15, "American Express", "AMEX EPAYMENT", -1000),
                               self.pay(15, "Chase", "Payment Thank You-Mobile", 1000, "CREDIT CARD (...2222)"))
        self.assertEqual((c["missing_card"]["total"], c["missing_issuers"], status), (1000, ["American Express"], "withheld"))
        self.assertIn("American Express, which is not in these files", self.notes())

    def test_named_card_must_agree(self):
        got = [self.pay(15, "Chase", "Payment Thank You-Mobile", 500, f"CREDIT CARD (...{n})") for n in (2222, 3333)]
        paid = [self.pay(16, "Chase", f"Payment to Chase card ending in {n} 10/16", -500) for n in (3333, 2222)]
        self.assertEqual(self.cover(*got, *paid)[0]["unmatched_payments"], 0)
        self.assertEqual(self.cover(got[0], paid[0])[0]["missing_card"]["count"], 1)

    def test_payment_at_the_edge_does_not_withhold(self):
        c, status = self.cover(self.pay(10, "Chase", "Payment Thank You-Mobile", 70, "CREDIT CARD (...2222)"), self.pay(9, "Chase", "CHASE CREDIT CRD", -70),
                               self.pay(30, "Chase", "Payment to Chase card ending in 2222 10/30", -900))
        self.assertEqual((c["timing"]["total"], status), (900, "ok"))


class Corrections(Base):
    RENT = {"pattern": "ZELLE PAYMENT TO PAT", "match_type": "word", "category": "Housing", "subcategory": "Rent & Mortgage",
            "cost_type": "fixed", "amount_min": 1500, "amount_max": 1500, "direction": "out"}

    def test_rule_conditions(self):
        rows = H + "01/01/2026,ZELLE PAYMENT TO PAT,-1500\n01/09/2026,ZELLE PAYMENT TO PAT,-40\n"
        self.run_files({"a.csv": rows}, rules=[self.RENT])
        self.assertEqual(self.metrics["cost_type_breakdown"]["fixed"], 1500)
        self.assertIn("40.00 in total", self.notes())
        for extra, hit in (({"day_from": 28, "day_to": 3}, True), ({"day_from": 5, "day_to": 9}, False), ({"account": "nope"}, False)):
            self.run_files({"a.csv": rows}, rules=[{**self.RENT, **extra}])
            self.assertEqual(self.metrics["cost_type_breakdown"]["fixed"], 1500 if hit else 0, extra)

    def test_bad_conditions_are_refused(self):
        for bad in ({"direction": "up"}, {"amount_min": "x"}, {"renews": "weekly"}, {"amuont": 1}):
            with self.assertRaises(ValueError):
                self.run_files({"a.csv": BANK}, rules=[{**self.RENT, **bad}])

    def test_rules_beside_the_statements_are_used_and_kept(self):
        (self.dir / "a.csv").write_text(H + "01/01/2026,ZELLE PAYMENT TO PAT,-1500\n01/09/2026,ZELLE PAYMENT TO PAT,-40\n")
        new = self.dir / "new.json"
        for rule in (self.RENT, {**self.RENT, "amount_min": 40, "amount_max": 40, "category": "Groceries", "subcategory": "Supermarkets", "cost_type": "variable"}):
            new.write_text(json.dumps([rule]))
            run_pipeline([self.dir / "a.csv"], self.dir / "out", update_rules_path=new)
        r = run_pipeline([self.dir / "a.csv"], self.dir / "out")
        self.assertEqual(Path(r["rules_file"]).name, "merchant_rules.json")
        m = json.loads((self.dir / "out/metrics.json").read_text())["cost_type_breakdown"]
        self.assertEqual((m["fixed"], m["variable"]), (1500, 40))

    def test_yearly_charges_wait_for_confirmation(self):
        rows = H + "01/05/2026,OPENAI SUBSCR,-240\n01/09/2026,ALDI,-10\n"
        self.run_files({"a.csv": rows})
        self.assertEqual((self.metrics["possible_annual"]["total"], self.metrics["recurring_summary"]["annual_total"]), (240, 0))
        rule = {"pattern": "OPENAI", "category": "Subscriptions & Software", "subcategory": "Software & AI", "cost_type": "discretionary"}
        self.run_files({"a.csv": rows}, rules=[{**rule, "renews": "annual"}])
        self.assertEqual((self.metrics["possible_annual"]["count"], self.metrics["recurring_summary"]["annual_total"]), (0, 240))
        self.run_files({"a.csv": rows}, rules=[{**rule, "renews": "one-time"}])
        self.assertEqual((self.metrics["possible_annual"]["count"], self.metrics["recurring_summary"]["annual_total"]), (0, 0))

    def test_review_queue_rules_stay_narrow(self):
        from review_queue import build_review_queue
        base = {"date": "2026-01-02", "account": "A", "cost_type": "discretionary", "subcategory": "Uncategorized", "category": "Uncategorized", "rule_source": "unmatched"}
        rows = [{**base, "description": d, "merchant": m, "merchant_hint": m, "amount": -5.0} for d, m in
                (("GOOGLE *1Password Pass", "1Password"), ("GOOGLE *Google One", "Google One"), ("SQ *CAFE 12345678", "Cafe"))]
        q = {i["merchant"]: i["rule"]["pattern"] for i in build_review_queue(rows, {"charges": []})}
        self.assertEqual(q, {"1Password": "GOOGLE *1PASSWORD PASS", "Google One": "GOOGLE *GOOGLE ONE", "Cafe": "SQ *CAFE"})


class ConcurrentBills(unittest.TestCase):
    def total(self, *rows, category="Subscriptions & Software"):
        from datetime import date
        from analyze import _detect_recurring
        txns = [dict(date=f"2026-{m:02d}-{d:02d}", account=a, amount=-n, category=category, subcategory="S", merchant="X", description="X",
                     tx_id=f"{m}{d}{a}{n}") for m, d, a, n in rows]
        found, _ = _detect_recurring(txns, dict.fromkeys("AB", date(2026, 4, 5)))
        return round(sum(r["monthly_estimate"] for r in found if r["active"]), 2)

    def test_totals(self):
        four = range(1, 5)
        self.assertEqual(self.total(*[(m, 1, "A", n) for m in four for n in (10, 25)]), 35)
        self.assertEqual(self.total(*[(m, 1, a, 10) for m in four for a in "AB"]), 20)
        self.assertEqual(self.total(*[(m, 1, "A", n) for m, n in zip(four, (10, 10, 12, 12))]), 12)
        self.assertEqual(self.total(*[(m, 1, "A", n) for m, n in zip(four, (10, 10, 10, 12))], *[(m, 1, "A", 25) for m in four]), 37)
        self.assertEqual(self.total(*[(m, 1, a, 10) for m, a in zip(four, "AABB")]), 10)
        self.assertEqual(self.total(*[(m, 1, a, n) for a, ns in (("A", (100, 90, 110, 100)), ("B", (100, 120, 95, 105))) for m, n in zip(four, ns)],
                                    category="Utilities"), 205)


class Output(Base):
    def test_masking(self):
        self.run_files({"acct_123456789012.csv": H + "01/05/2026,ACH ACCT1234567890 SMITH,-80\n01/06/2026,AMEX 3782 822463 10005,-80\n"})
        text = json.dumps(self.result) + "".join(p.read_text(encoding="utf-8") for p in (self.dir / "out").iterdir())
        for secret in ("123456789012", "1234567890", "822463"):
            self.assertNotIn(secret, text)
        self.assertEqual(mask_sensitive_numbers("export_20260103"), "export_20260103")

    def test_dashboard(self):
        evil = "</script><script>alert(1)</script><!--"
        rows = "".join(f"01/{1 + i % 28:02d}/2026,SHOP {i},-1\n" for i in range(600))
        self.run_files({"c.csv": H + f"01/02/2026,{evil},-1\n" + rows})
        html = (self.dir / "out/dashboard.html").read_text(encoding="utf-8")
        self.assertEqual(html.count("<script>"), 1)
        self.assertNotIn("slice(0, 500)", html)
        self.assertIsNone(re.search(r"(?:src|href)=[\"']https?:", html))

    def test_failed_run_leaves_no_current_report(self):
        out = self.dir / "out"
        self.run_files({"c.csv": BANK})
        first = (out / "report.md").read_text()
        with self.assertRaises(ValueError):
            run_pipeline([self.dir / "typo.csv"], out)
        self.assertEqual([p.name for p in out.iterdir()], ["previous_runs"])
        self.assertEqual(next(out.glob("previous_runs/*/report.md")).read_text(), first)
        self.run_files({"c.csv": BANK})
        self.assertTrue((out / "report.md").exists())

    def test_edited_report_is_never_lost(self):
        out = self.dir / "out"
        self.run_files({"c.csv": BANK})
        (out / "report.md").write_text("completely rewritten by me")
        self.run_files({"c.csv": BANK})
        kept = self.result["edited_files_kept"]
        self.assertEqual(len(kept), 1)
        for _ in range(3):
            self.run_files({"c.csv": BANK})
            self.assertEqual(self.result["edited_files_kept"], [])
        self.assertEqual((out / kept[0]).read_text(), "completely rewritten by me")
        self.assertEqual(len(list(out.glob("previous_runs/*"))), 4)

    def test_failure_while_rendering_leaves_nothing_partial(self):
        with mock.patch("run_pipeline.render_html_dashboard", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.run_files({"c.csv": BANK})
        self.assertFalse((self.dir / "out/report.md").exists())
        self.assertFalse(list((self.dir / "out").glob(".building-*")))

    def test_unreadable_rows_are_listed_after_failure(self):
        with self.assertRaisesRegex(ValueError, "No valid transactions"):
            self.run_files({"c.csv": H + "bad,X,1\n"})
        self.assertEqual([p.name for p in (self.dir / "out").iterdir()], ["import_exceptions.json"])

    def test_planner_withholds_left_for_debt(self):
        self.run_files({"c.csv": H + "01/15/2026,ACME PAYROLL,5000\n01/16/2026,AMEX EPAYMENT ACH PMT,-900\n"}, debt_planner=True)
        planner = self.metrics["debt_payoff_planner"]
        self.assertIsNone(planner["left_for_debt_B26"])
        self.assertIn("withheld", " ".join(planner["warnings"]))
        self.assertIn("Not reliable yet", (self.dir / "out/report.md").read_text().split("## 9.")[1])

    def test_planner_is_opt_in(self):
        self.run_files({"c.csv": BANK})
        self.assertNotIn("debt_payoff_planner", self.metrics)
        self.run_files({"c.csv": BANK}, debt_planner=True)
        self.assertIn("Debt Payoff Planner", (self.dir / "out/report.md").read_text())


if __name__ == "__main__":
    unittest.main()
