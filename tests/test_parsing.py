"""Statement reading: dates, amounts, CSV/Excel layouts and PDF text lines (synthetic data only)."""
import pandas as pd
import pytest

from backend.normalization.cleaner import TransactionNormalizer, detect_mapping
from backend.parsers.pdf_text import is_amount, parse_amount, parse_date, parse_statement_lines
from backend.parsers.statement_parser import StatementParser


@pytest.mark.parametrize("text,expected", [
    ("01/02/2025 x", "2025-02-01"),
    ("01-02-25 x", "2025-02-01"),
    ("01.02.2025 x", "2025-02-01"),
    ("2025-02-01 x", "2025-02-01"),
    ("01 Feb 2025 x", "2025-02-01"),
    ("01-Feb-25 x", "2025-02-01"),
    ("01Feb2025 x", "2025-02-01"),
    ("Feb 1, 2025 x", "2025-02-01"),
    ("1 Sept 2025 x", "2025-09-01"),
])
def test_date_formats(text, expected):
    assert parse_date(text, dayfirst=True)[0] == expected


def test_not_a_date():
    assert parse_date("12 Transfer 2025", True) is None


@pytest.mark.parametrize("token,value", [
    ("1,23,456.78", 123456.78), ("1,234,567.00", 1234567.0), ("₹1,234.00", 1234.0),
    ("5,000.00CR", 5000.0), ("(12.00)", -12.0), ("-450.50", -450.5), ("2,000.00DR", -2000.0),
])
def test_amounts(token, value):
    assert is_amount(token)
    assert parse_amount(token) == value


def test_text_lines_indian_amounts_with_balance():
    lines = """Opening Balance 1,00,000.00
Date Narration Withdrawal Deposit Balance
01/04/24 SALARY APR 1,50,000.00 2,50,000.00
03/04/24 ATM WDL 10,000.00 2,40,000.00
05/04/24 UPI-ZOMATO ref 4021 450.50 2,39,549.50""".splitlines()
    rows, info = parse_statement_lines(lines, True)
    assert [(r["debit"], r["credit"]) for r in rows] == [(0, 150000), (10000, 0), (450.5, 0)]
    assert rows[-1]["balance"] == 239549.5
    assert info["opening_balance"] == 100000
    assert info["chain_breaks"] == 0


def test_text_lines_separate_cr_dr_markers_without_opening():
    lines = """Date Description Amount Balance
01 Apr 2024 BY TRANSFER NEFT 5,000.00 Cr 15,000.00 Cr
02 Apr 2024 TO ATM 1,000.00 Dr 14,000.00 Cr""".splitlines()
    rows, info = parse_statement_lines(lines, True)
    assert rows[0]["credit"] == 5000 and rows[1]["debit"] == 1000
    assert info["opening_balance"] == 10000


def test_text_lines_newest_first_is_reordered():
    lines = """Opening Balance 500.00
03/04/2024 COFFEE 50.00 650.00
02/04/2024 REFUND 200.00 700.00""".splitlines()
    rows, info = parse_statement_lines(lines, True)
    assert info["reversed"]
    assert [r["date"] for r in rows] == ["2024-04-02", "2024-04-03"]
    assert rows[0]["credit"] == 200 and rows[1]["debit"] == 50


def test_column_positions_place_amounts():
    # x centres: Date 10, Narration 60, Debit 300, Credit 400, Balance 500
    lines = ["Date Narration Debit Credit Balance",
             "01/04/2024 Salary 50,000.00 60,000.00",
             "02/04/2024 Rent 20,000.00 40,000.00"]
    positions = [[10, 60, 300, 400, 500], [10, 60, 405, 500], [10, 60, 298, 500]]
    rows, info = parse_statement_lines(lines, True, positions)
    assert info["column_positions"]
    assert (rows[0]["debit"], rows[0]["credit"]) == (0, 50000)
    assert (rows[1]["debit"], rows[1]["credit"]) == (20000, 0)
    assert info["opening_balance"] == 10000


def test_anchor_balance_fills_rows_after_the_anchor():
    lines = """01/04/2024 Shop -100.00
05/04/2024 Salary 1,000.00
Balance on 05/04/2024 2,000.00
06/04/2024 Grocer -50.00""".splitlines()
    rows, info = parse_statement_lines(lines, True)
    assert [r["balance"] for r in rows] == [1000.0, 2000.0, 1950.0]
    assert info["opening_balance"] == 1100.0


def test_header_aliases():
    m = detect_mapping(["Tran Date", "Particulars", "Chq./Ref.No.", "Withdrawal Amt. (INR)",
                        "Deposit Amt. (INR)", "Closing Balance"])
    assert m == {"date": "Tran Date", "description": "Particulars", "debit": "Withdrawal Amt. (INR)",
                 "credit": "Deposit Amt. (INR)", "balance": "Closing Balance"}


CSV = """HDFC BANK Ltd.,,,,,,
Statement of account,,,,,,
Account No :,50100000000001,,,,,
,,,,,,
Date,Narration,Chq./Ref.No.,Value Dt,Withdrawal Amt.,Deposit Amt.,Closing Balance
05/04/24,UPI-SWIGGY-ref,4123,05/04/24,"1,250.00",,"2,48,750.00"
01/04/24,SALARY CREDIT ACME,,01/04/24,,"1,50,000.00","2,50,000.00"
,Opening balance,,,,,"1,00,000.00"
"""


def test_csv_with_title_block_newest_first(tmp_path):
    path = tmp_path / "statement.csv"
    path.write_text(CSV, encoding="utf-8")
    parser = StatementParser(str(path))
    raw = parser.parse()
    assert parser.info["header_row"] == 5
    rows = TransactionNormalizer().normalize(raw)
    assert [r["description"] for r in rows] == ["SALARY CREDIT ACME", "UPI-SWIGGY-ref"]
    assert rows[0]["credit"] == 150000 and rows[1]["debit"] == 1250
    assert rows[-1]["balance"] == 248750


def test_excel_header_on_row_8_and_signed_amount(tmp_path):
    path = tmp_path / "statement.xlsx"
    title = [[text] + [None] * 4 for text in ["Bank of Example", "Account statement", None, "Name: X",
                                               None, None, None]]
    table = [["Transaction Date", "Description", "Amount", "Dr/Cr", "Balance"],
             ["01-Apr-2024", "Salary", 5000, "CR", 15000],
             ["02-Apr-2024", "Groceries", 1200, "DR", 13800]]
    pd.DataFrame(title + table).to_excel(path, header=False, index=False)
    parser = StatementParser(str(path))
    raw = parser.parse()
    assert parser.info["header_row"] == 8
    rows = TransactionNormalizer().normalize(raw)
    assert [(r["debit"], r["credit"]) for r in rows] == [(0, 5000), (1200, 0)]


def test_total_row_without_date_is_skipped_and_continuation_joined():
    raw = [
        {"Date": "01/04/2024", "Narration": "NEFT FROM", "Debit": None, "Credit": "100.00", "Balance": "1100.00"},
        {"Date": None, "Narration": "JOHN SMITH", "Debit": None, "Credit": None, "Balance": None},
        {"Date": None, "Narration": "TOTAL", "Debit": "0", "Credit": "100.00", "Balance": None},
    ]
    rows = TransactionNormalizer().normalize(raw)
    assert len(rows) == 1
    assert rows[0]["description"] == "NEFT FROM JOHN SMITH"
