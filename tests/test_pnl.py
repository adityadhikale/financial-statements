"""The P&L engine: payees, sorting layers, netting per person, the bank check, learning (synthetic data)."""
import csv

import pytest

from backend.accounting.logic import AccountingEngine
from backend.categorization import household
from backend.categorization.engine import CategorizationEngine, apply_category_types
from backend.consolidation import consolidate
from backend.parsers.pdf_text import find_holder_names, parse_statement_lines

HOLDER = ["Jane Marie Doe"]


@pytest.mark.parametrize("narration,name,kind", [
    ("UPI-Corner Kitchen-q123456789@ybl-YESB0YBLUPI-123456789012-UPI", "Corner Kitchen", "merchant"),
    ("UPI-JOHN PETER SMITH-johnsmith@okaxis-UTIB0000123-123456789012", "JOHN PETER SMITH", "person"),
    ("UPI/1312345678/STREAMFLIX", "STREAMFLIX", "merchant"),
    ("UPI/DR/412345678901/ANITA RAO/SBIN/anita@oksbi/Payment", "ANITA RAO", "person"),
    ("NEFT CR-HDFC0000001-ACME TECHNOLOGIES PVT LTD-SALARY OCT", "ACME TECHNOLOGIES PVT LTD", "merchant"),
    ("PAYM.ORD FAVOUR ALPHA CAPITAL MARKETS", "ALPHA CAPITAL MARKETS", "merchant"),
    ("Sent | Bob Lee [TRANSFER]", "Bob Lee", "person"),
    ("POS 4321XXXX1234 GROCERMART", "GROCERMART", "merchant"),
])
def test_counterparty(narration, name, kind):
    cp = household.parse_counterparty(narration)
    assert cp["name"] == name
    assert household.counterparty_kind(cp, narration) == kind


def test_counterparty_key_groups_cut_names():
    assert household.counterparty_key("Mr Vedant Nilesh Tay") == household.counterparty_key("Vedant Nilesh Tayade1")


@pytest.mark.parametrize("narration,debit,credit,category", [
    ("UPI-JANE MARIE DOE-jane@okhdfcbank-HDFC0001-123", 5000, 0, "Internal Transfer"),        # 1 own
    ("NEFT CR-HDFC0000001-ACME TECHNOLOGIES PVT LTD-SALARY OCT", 0, 50000, "Salary & Employment Income"),
    ("UPI-JOHN PETER SMITH-john@okaxis-UTIB0000123-1234-rent share", 4000, 0, "Payments to Individuals"),
    ("UPI-JOHN PETER SMITH-john@okaxis-UTIB0000123-1234", 0, 1500, "Payments to Individuals"),
    ("UPI-Corner Kitchen-q123456789@ybl-YESB0YBLUPI-1234", 250, 0, "Dining & Food Delivery"),
    ("MAB_CHARGE_JUL-2026", 98, 0, "Banking & Financial Fees"),
    ("ATM WDL CONNAUGHT PLACE 1234", 2000, 0, "Cash Withdrawals"),
])
def test_sorting_layers(narration, debit, credit, category):
    result = household.classify(narration, debit, credit, "INR", HOLDER)
    assert result["category"] == category
    assert result["reason"]


def _rows():
    rows = [
        ("2026-01-02", "NEFT CR-HDFC0000001-ACME TECHNOLOGIES PVT LTD-SALARY JAN", 0, 50000),
        ("2026-01-05", "UPI-Corner Kitchen-q123456789@ybl-YESB0YBLUPI-1234", 1200, 0),
        ("2026-01-06", "UPI-JOHN PETER SMITH-john@okaxis-UTIB0000123-1234", 3000, 0),
        ("2026-01-20", "UPI-JOHN PETER SMITH-john@okaxis-UTIB0000123-5678", 0, 1000),
        ("2026-01-25", "UPI-JANE MARIE DOE-jane@okhdfcbank-HDFC0001-999", 10000, 0),
        ("2026-02-02", "NEFT CR-HDFC0000001-ACME TECHNOLOGIES PVT LTD-SALARY FEB", 0, 50000),
        ("2026-02-03", "AMAZON REFUND ORDER 55", 0, 200),
        ("2026-02-04", "POS 4321XXXX1234 AMAZON RETAIL", 900, 0),
    ]
    bal, out = 20000.0, []
    for d, desc, dr, cr in rows:
        bal += cr - dr
        out.append({"date": d, "description": desc, "debit": dr, "credit": cr, "balance": bal})
    return out


def _categorized(profile="individual"):
    txns = CategorizationEngine("rules", profile, own_names=HOLDER).categorize_transactions(
        [{**t, "currency": "INR"} for t in _rows()])
    return consolidate([{"name": "Savings", "currency": "INR", "transactions": txns}], profile=profile)


def test_pnl_by_head_and_month():
    h = _categorized()["currencies"]["INR"]["pnl"]["heads"]
    assert h["months"] == ["2026-01", "2026-02"]
    assert h["lines"]["Salary & employment"] == {"2026-01": 50000, "2026-02": 50000}
    assert h["lines"]["Shopping"]["2026-02"] == 700          # refund nets the purchase
    assert h["lines"][household.HEAD_INDIVIDUALS]["2026-01"] == 2000  # 3000 sent - 1000 received
    person = next(iter(h["persons"].values()))
    assert (person["sent"], person["received"], person["net"]) == (3000, 1000, 2000)
    assert h["lines"][household.MEMO_OWN]["2026-01"] == -10000     # own transfer: memo, not expense
    assert h["totals"]["result"] == 100000 - 1200 - 700 - 2000
    assert all(v == 0 for v in h["check"].values())                  # result + memo = bank movement


def test_business_profile_heads():
    h = _categorized("business")["currencies"]["INR"]["pnl"]["heads"]
    assert "Revenue from operations" in h["layout"]["income"]
    assert h["layout"]["individuals"] == []
    assert all(v == 0 for v in h["check"].values())


def test_manual_category_change_moves_the_head():
    t = {"date": "2026-01-01", "description": "x", "debit": 100, "credit": 0, "category": "Groceries & Household Supplies"}
    assert apply_category_types(t)["pnl_head"] == "Groceries & household"
    t["category"] = "Health"  # unknown to the chart: kept as an expense line
    assert apply_category_types(t)["pnl_head"] == "Other expenses"


def test_learning_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(household, "JOB_PAYEES_PATH", str(tmp_path / "payee_categories.csv"))
    monkeypatch.setattr(household, "SHARED_MERCHANTS_PATH", str(tmp_path / "learned_merchants.csv"))
    narration = "UPI-Mystery Traders-q99999999@ybl-YESB0YBLUPI-1234"
    assert household.classify(narration, 500, 0, "INR")["category"] == "General Household & Living Spend"
    key = household.counterparty_key("Mystery Traders")
    job, shared = household.save_learned([
        {"counterparty_key": key, "counterparty": "Mystery Traders", "kind": "merchant",
         "category": "Groceries & Household Supplies"},
        {"counterparty_key": "john peter smi", "counterparty": "John Peter Smith", "kind": "person",
         "category": "Family Support & Remittances"},
    ])
    assert (job, shared) == (2, 1)  # the person stays in the job file only
    result = household.classify(narration, 500, 0, "INR")
    assert result["category"] == "Groceries & Household Supplies" and result["reason"] == "learned payee"
    with open(tmp_path / "learned_merchants.csv", encoding="utf-8") as f:
        assert [r["counterparty"] for r in csv.DictReader(f)] == ["Mystery Traders"]


def test_serial_numbered_rows_are_read():
    lines = ["Sr Date Description Amount Type",
             "1. 17-NOV-26 UPI/1312345678/STREAMFLIX 199.00 Dr",
             "2. 12-NOV-26 UPI/1312345679/JANE MARIE DOE 12,000.00 Cr"]
    rows, _ = parse_statement_lines(lines, True)
    assert [(r["date"], r["debit"], r["credit"]) for r in rows] == [("2026-11-12", 0, 12000), ("2026-11-17", 199, 0)]


def test_holder_name_ignores_table_headers():
    lines = ["Page 1 of 3", "Jane Marie Doe", "Customer ID : 1234", "DR Amount Balance", "Dr. Not A Header"]
    assert find_holder_names(lines) == ["Jane Marie Doe", "Not A Header"]


def test_no_forecast_guess():
    # A statement without a balance column, dated after another account's last date, is still used
    a = {"name": "A", "currency": "INR",
         "transactions": [{"date": "2026-01-01", "description": "x", "debit": 10, "credit": 0, "balance": 90}]}
    b = {"name": "B", "currency": "INR",
         "transactions": [{"date": "2026-06-01", "description": "STREAMFLIX", "debit": 5, "credit": 0, "balance": 0}]}
    res = consolidate([a, b])
    assert not res["excluded"]
    assert len(res["accounts"]) == 2


def test_payment_to_a_person_is_not_taken_as_an_own_transfer():
    """
    A friend sends 15,000, the owner sends 15,000 back, and the same day the owner moves 15,000
    from account A to account B. The friend's line must net to 0, and the own transfer must
    pair A's own-transfer row with B's credit, not the payment to the friend.
    """
    a = [("2026-10-29", "UPI-FRIEDA ANNE KHAN-frieda@okaxis-UTIB0000123-111", 0, 15000),
         ("2026-10-31", "UPI-FRIEDA ANNE KHAN-frieda@okaxis-UTIB0000123-222", 15000, 0),
         ("2026-10-31", "UPI-JANE MARIE DOE-jane@okhdfcbank-HDFC0001-333", 15000, 0)]
    b = [("2026-10-31", "UPI/1312345678/JANE MARIE DOE", 0, 15000)]

    def rows(spec, opening):
        bal, out = opening, []
        for d, desc, dr, cr in spec:
            bal += cr - dr
            out.append({"date": d, "description": desc, "debit": dr, "credit": cr, "balance": bal, "currency": "INR"})
        return CategorizationEngine("rules", own_names=HOLDER).categorize_transactions(out)

    res = consolidate([{"name": "A", "currency": "INR", "transactions": rows(a, 20000)},
                       {"name": "B", "currency": "INR", "transactions": rows(b, 0)}])
    data = res["currencies"]["INR"]
    friend = data["pnl"]["heads"]["persons"][household.counterparty_key("FRIEDA ANNE KHAN")]
    assert (friend["sent"], friend["received"], friend["net"]) == (15000, 15000, 0)
    paired = [t for t in data["transactions"] if t["category"] == "Inter-account transfer"]
    assert sorted(t["account"] for t in paired) == ["A", "B"]
    assert all("JANE" in t["description"] for t in paired)
    assert all(v == 0 for v in data["pnl"]["heads"]["check"].values())
