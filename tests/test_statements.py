"""Categories, P&L, Balance Sheet and the Excel workbook (synthetic data only)."""
from io import BytesIO

import pytest
from openpyxl import load_workbook

from backend.categorization import household
from backend.consolidation import consolidate
from backend.reports.excel import build_workbook


@pytest.mark.parametrize("desc,debit,credit,category", [
    ("SALARY CREDIT ACME", 0, 150000, "Salary & Employment Income"),
    ("ATM WDL MUMBAI", 10000, 0, "Cash Withdrawals"),
    ("ATM WDL CHARGES", 20, 0, "Banking & Financial Fees"),
    ("UPI-ZOMATO-ORDER", 450, 0, "Dining & Food Delivery"),
    ("AMAZON REFUND ORDER 123", 0, 1200, "Shopping & Retail Purchases"),
    ("HOME LOAN EMI", 25000, 0, "Loan Repayments (EMI)"),
    ("LOAN DISBURSEMENT", 0, 500000, "Loans Received"),
    ("SIP ZERODHA COIN", 20000, 0, "Investments Made"),
    ("FD MATURITY PROCEEDS", 0, 50000, "Investment Redemptions"),
    ("FD INT CREDIT", 0, 900, "Investment Returns & Coupons"),
    ("UPI-RAMESH KUMAR-OKAXIS", 3000, 0, "Payments to Individuals"),
    ("ADVANCE TAX ITNS 280", 15000, 0, "Taxes Paid"),
    ("LIC PREMIUM", 8000, 0, "Insurance Premiums"),
    ("CRED CLUB CREDIT CARD BILL", 30000, 0, "Credit Card Spends (not itemised)"),
    ("BESCOM ELECTRICITY", 2500, 0, "Utilities & Telecom"),
    ("DMART AVENUE", 4000, 0, "Groceries & Household Supplies"),
])
def test_categories(desc, debit, credit, category):
    assert household.classify(desc, debit, credit, "INR")["category"] == category


def _statement(rows, opening=100000.0):
    bal, out = opening, []
    for d, desc, dr, cr in rows:
        bal += cr - dr
        out.append({"date": d, "description": desc, "debit": dr, "credit": cr, "balance": bal})
    return out


ROWS = [
    ("2024-04-01", "SALARY CREDIT ACME", 0, 150000),
    ("2024-04-03", "ATM WDL MUMBAI", 10000, 0),
    ("2024-04-05", "UPI-ZOMATO-ORDER", 450.5, 0),
    ("2024-04-06", "AMAZON PURCHASE", 3000, 0),
    ("2024-04-07", "AMAZON REFUND", 0, 1200),
    ("2024-04-08", "HOME LOAN EMI", 25000, 0),
    ("2024-04-09", "SIP ZERODHA COIN", 20000, 0),
    ("2024-04-10", "FD MATURITY PROCEEDS", 0, 50000),
    ("2024-04-11", "ADVANCE TAX ITNS 280", 15000, 0),
]
OPENING = {"currency": "INR", "assets": {"Investments": 200000},
           "liabilities": {"Loans": 1500000}}


def test_pnl_nets_refunds_and_keeps_capital_out():
    res = consolidate([{"name": "Savings", "currency": "INR", "transactions": _statement(ROWS)}],
                      opening_balances=OPENING)
    pnl = res["currencies"]["INR"]["pnl"]
    assert pnl["summary"]["Total Revenue"] == 150000  # refund and FD maturity are not income
    assert pnl["breakdown"]["Expenses"]["Shopping & Retail Purchases"] == 1800
    assert pnl["summary"]["Taxes"] == 15000
    assert pnl["summary"]["Net Profit"] == pytest.approx(150000 - 10000 - 450.5 - 1800 - 15000)


def test_balance_sheet_balances_with_opening_positions():
    res = consolidate([{"name": "Savings", "currency": "INR", "transactions": _statement(ROWS)}],
                      opening_balances=OPENING)
    bs = res["currencies"]["INR"]["balance_sheet"]
    assert bs["check"]["Assets = Liab + Equity"]
    assert bs["breakdown"]["Assets"]["Investments"] == 200000 + 20000 - 50000
    assert bs["breakdown"]["Liabilities"]["Loans"] == 1500000 - 25000
    assert bs["breakdown"]["Assets"]["Bank Balance"] == _statement(ROWS)[-1]["balance"]
    assert not bs["negative_heads"]


def test_missing_opening_positions_are_flagged():
    res = consolidate([{"name": "Savings", "currency": "INR", "transactions": _statement(ROWS)}])
    data = res["currencies"]["INR"]
    assert data["balance_sheet"]["check"]["Assets = Liab + Equity"]
    assert "Loans" in data["balance_sheet"]["negative_heads"]
    assert any("opening_balances.json" in r["reason"] for r in data["review"])


def test_manual_category_change_moves_the_row():
    txns = _statement([("2024-04-01", "PAYMENT TO BUILDER", 500000, 0)], opening=1000000)
    txns[0].update({"category": "Real Estate & Capital Outlays", "statement_type": "P&L",
                    "account_type": "Expense"})  # stale types from an earlier category
    res = consolidate([{"name": "Savings", "currency": "INR", "transactions": txns}])
    data = res["currencies"]["INR"]
    assert data["pnl"]["summary"]["Total Expenses"] == 0
    assert data["balance_sheet"]["breakdown"]["Assets"]["Property"] == 500000


def test_transfer_between_own_accounts_is_matched_but_salary_is_not():
    a = _statement([("2024-04-01", "NEFT TO SELF SAVINGS", 20000, 0),
                    ("2024-04-02", "SALARY CREDIT", 0, 20000)])
    b = _statement([("2024-04-02", "NEFT FROM CURRENT ACCOUNT", 0, 20000)], opening=0)
    res = consolidate([{"name": "Current", "currency": "INR", "transactions": a},
                       {"name": "Savings", "currency": "INR", "transactions": b}])
    data = res["currencies"]["INR"]
    assert data["transfers_matched"] == 1
    assert data["pnl"]["summary"]["Total Revenue"] == 20000  # the salary stays income
    assert data["balance_sheet"]["check"]["Assets = Liab + Equity"]


def test_workbook_pnl_first_and_balance_sheet_on_request():
    res = consolidate([{"name": "Savings", "currency": "INR", "transactions": _statement(ROWS)}],
                      fx_rates={"INR": 1.0}, base="INR", opening_balances=OPENING)
    wb = load_workbook(BytesIO(build_workbook(res)))
    assert wb.sheetnames[:3] == ["Profit & Loss", "P&L Notes", "Payees"]
    assert "Assets & Liabilities" not in wb.sheetnames
    wb = load_workbook(BytesIO(build_workbook(res, with_balance_sheet=True)))
    assert "Income & Expenditure" in wb.sheetnames
    texts = [str(c.value) for row in wb["Assets & Liabilities"].iter_rows() for c in row if c.value]
    assert any("Long-term borrowings" in t for t in texts)
    assert any("Balanced" in t for t in texts)  # the check formula


@pytest.mark.parametrize("desc,debit,credit,category", [
    ("To Acme Real Estate LLC", 500000, 0, "Real Estate & Capital Outlays"),
    ("From Acme Properties LLC rent", 0, 7500, "Rental & Property Inflows"),
    ("PAYM.ORD FAVOUR ALPHA CAPITAL MARKETS JERSEY", 100000, 0, "Investments Made"),
    ("B/O BETA CAPITAL FZCO", 0, 50000, "Investment Redemptions"),
    ("Sent | Gamma Depositary Limited [TRANSFER]", 40000, 0, "Investments Made"),
    ("Sadaqa Welfare Fund [CARD_TRANSACTION]", 250, 0, "Charity & Religious Giving"),
    ("Moved | To USD [BALANCE_TRANSACTION General]", 5000, 0, "Internal Transfer"),
])
def test_company_type_rules(desc, debit, credit, category):
    assert household.classify(desc, debit, credit, "USD")["category"] == category


@pytest.mark.parametrize("desc,own", [
    ("PAYM.ORD FAVOUR JANE 09.02.2026 MARIE A DOE-SMITH", True),
    ("From DOE-SMITH JANE MARIE", True),
    ("Fast Transfer from Jane Marie Doe-Smi Credit to Account", True),  # name cut short by the bank
    ("To JANE PETERSON", False),  # same first name only: not the holder
])
def test_holder_name_from_statement(desc, own):
    result = household.classify(desc, 1000, 0, "USD", own_names=["JANE MARIE DOE-SMITH"])
    assert (result["category"] == "Internal Transfer") is own
