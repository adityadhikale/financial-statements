"""
Excel workbook with live formulas.

Transactions are the source data. Every figure on the Financial Statements, Accounts and
Category Breakdown sheets is a formula (SUMIFS, COUNTIFS, cell references) that points at the
Transactions sheet, so each total can be traced back to the transaction rows in Excel.

Sheets:
  Profit & Loss         one block per view: P&L heads x months + total, the netted line for
                        payments to/from individuals, the memo of non-P&L movements and a check
                        against the bank movement. First block is the base-currency view (when
                        FX rates were given), then one block per currency, in its own currency.
  P&L Notes             the categories (and people) behind each P&L line
  Payees                one row per payee: totals, category, and a 'Your category' column the
                        user fills in to teach the tool (run.py --learn)
  Income & Expenditure, Assets & Liabilities, Notes, Opening Balances
                        Schedule III statements, only with with_balance_sheet=True
  Accounts              opening, credits, debits, unreconciled movement, closing per account
  Transactions          every transaction, with month and base-currency columns
  Review                items that need a decision
  Opening Balances      positions the statements do not show (editable)
  FX Rates              the fixed rates used for the base-currency view (editable)
"""
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from backend.categorization import household
from backend.reports import schedule3

NUM_FMT = '#,##0.00;[Red](#,##0.00);"-"'
PCT_FMT = "0.0%"
HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
SECTION_FILL = PatternFill("solid", fgColor="DDEBF7")
BANNER_FILL = PatternFill("solid", fgColor="1F4E78")
KEY_FONT = Font(italic=True, size=8, color="808080")
INPUT_FONT = Font(color="0000FF", bold=True)
TOTAL_BORDER = Border(top=Side(style="thin"), bottom=Side(style="double"))
WHITE_BOLD = Font(bold=True, color="FFFFFF")
BOLD = Font(bold=True)
INDENT = Alignment(indent=1)

# Transactions sheet columns
COL_DATE, COL_DESC, COL_DEBIT, COL_CREDIT, COL_BAL = "A", "B", "C", "D", "E"
COL_CAT, COL_STMT, COL_ATYPE, COL_CONF, COL_ACC = "F", "G", "H", "I", "J"
COL_CCY, COL_MONTH, COL_FX, COL_DEBIT_B, COL_CREDIT_B = "K", "L", "M", "N", "O"
COL_HEAD, COL_PAYEE, COL_PAYEE_KEY, COL_KIND, COL_REASON = "P", "Q", "R", "S", "T"
PNL = "Profit & Loss"
PNL_NOTES = "P&L Notes"
PAYEES = "Payees"
LISTS = "Lists"
FIRST_DATA_ROW = 5  # header is on row 4

TX = "Transactions"
ACC = "Accounts"
FX = "FX Rates"


# ---- small helpers ---------------------------------------------------------

def _rng(col: str, last: int) -> str:
    return f"'{TX}'!${col}${FIRST_DATA_ROW}:${col}${last}"


def _sumifs(sum_col: str, last: int, *criteria: Tuple[str, str]) -> str:
    parts = [_rng(sum_col, last)]
    for col, crit in criteria:
        parts += [_rng(col, last), crit]
    return "SUMIFS(" + ",".join(parts) + ")"


def _month_label(key: str) -> str:
    names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    year, month = key.split("_")
    return f"{names[int(month) - 1]} {year[2:]}"


def _header(ws, row: int, labels: List[str], col: int = 1) -> int:
    for offset, label in enumerate(labels):
        cell = ws.cell(row=row, column=col + offset, value=label)
        cell.font = WHITE_BOLD
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", wrap_text=True)
    return row + 1


def _title(ws, title: str, subtitle: str) -> int:
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = subtitle
    ws["A2"].font = Font(italic=True, color="555555")
    return 4


def _widths(ws, widths: Dict[str, float]) -> None:
    for letter, width in widths.items():
        ws.column_dimensions[letter].width = width


# ---- workbook --------------------------------------------------------------

def build_workbook(consolidated: Dict[str, Any], with_balance_sheet: bool = False) -> bytes:
    profile = consolidated.get("profile") or household.PROFILE_NAME
    wb = Workbook()
    wb.remove(wb.active)
    fs = wb.create_sheet(PNL)
    notes_ws = wb.create_sheet(PNL_NOTES)
    payees_ws = wb.create_sheet(PAYEES)
    if with_balance_sheet:
        wb.create_sheet(schedule3.IE)
        wb.create_sheet(schedule3.AL)
        wb.create_sheet(schedule3.NOTES)
    acc_ws = wb.create_sheet(ACC)
    tx_ws = wb.create_sheet(TX)
    open_ws = wb.create_sheet(schedule3.OPEN) if with_balance_sheet else None
    review_ws = wb.create_sheet("Review")
    fx_ws = wb.create_sheet(FX)
    lists_ws = wb.create_sheet(LISTS)

    currencies = consolidated["currencies"]
    fx = consolidated.get("fx") or {}
    base = (fx.get("base") or "").upper()
    base_view = consolidated.get("base")
    has_base = bool(base_view)

    # -- Transactions: every currency, accounts kept together, then FX rate table
    all_rows: List[Dict[str, Any]] = []
    acc_rows: Dict[str, Tuple[int, int]] = {}   # account -> (first row, last row) on Transactions
    for currency, data in currencies.items():
        for t in data["transactions"]:
            all_rows.append(t)
            r = FIRST_DATA_ROW + len(all_rows) - 1
            first, _ = acc_rows.get(t["account"], (r, r))
            acc_rows[t["account"]] = (first, r)
    tx_last = max(FIRST_DATA_ROW, FIRST_DATA_ROW + len(all_rows) - 1)
    fx_rows = _write_fx(fx_ws, list(currencies), fx)
    _write_transactions(tx_ws, all_rows, has_base, base, fx_rows)

    # Month keys look like 2025_10: a key like 2025-10 can be read as a date by SUMIFS criteria
    months = sorted({str(t.get("date"))[:7].replace("-", "_") for t in all_rows if t.get("date")})

    # -- Accounts
    acc_row_of = _write_accounts(acc_ws, consolidated["accounts"], acc_rows, tx_last, has_base, base, fx_rows)

    # -- Schedule III statements (only on request: the P&L is the focus)
    if with_balance_sheet:
        open_last = schedule3.write_opening_sheet(open_ws, consolidated, has_base, fx_rows)
        schedule3.write_schedule3(wb, consolidated, tx_last, open_last, acc_row_of)

    # -- Profit & Loss by month
    row = _title(fs, "Profit & Loss",
                 f"{'Business' if household.normalize_profile(profile) == 'business' else 'Individual'} P&L, cash "
                 f"basis, by month. Every figure is a formula on the Transactions sheet.")
    views = []
    if has_base:
        views.append({"name": f"{base}-equivalent, all currencies at fixed rates", "ccy": None, "label": base,
                      "dr": COL_DEBIT_B, "cr": COL_CREDIT_B, "data": base_view})
    for currency, data in currencies.items():
        views.append({"name": f"{currency} (own currency, not converted)", "ccy": currency, "label": currency,
                      "dr": COL_DEBIT, "cr": COL_CREDIT, "data": data})
    note_row = _title(notes_ws, "P&L Notes", "What is behind each line of the Profit & Loss.")
    for view in views:
        for col in range(1, 4 + len(months) + 1):
            fs.cell(row=row, column=col).fill = BANNER_FILL
        fs.cell(row=row, column=1, value=view["name"]).font = Font(bold=True, size=12, color="FFFFFF")
        row += 2
        row, _ = _pnl_block(fs, row, view, months, tx_last)
        row += 2
        note_row = _pnl_notes(notes_ws, note_row, view, tx_last)
    _widths(fs, {"A": 54, **{get_column_letter(2 + i): 13 for i in range(len(months) + 2)}})
    fs.freeze_panes = "B4"
    _widths(notes_ws, {"A": 46, "B": 18, "C": 18, "D": 18})

    # -- Payees (learning sheet), Review
    categories = _category_list(profile)
    for i, cat in enumerate(categories, start=1):
        lists_ws.cell(row=i, column=1, value=cat)
    lists_ws.sheet_state = "hidden"
    _write_payees(payees_ws, currencies, tx_last, len(categories))
    _write_review(review_ws, currencies, consolidated.get("excluded", []))

    # Excel does not store formula results in this file: ask it to calculate every formula on open
    wb.calculation.fullCalcOnLoad = True
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _category_list(profile: str) -> List[str]:
    """Categories a user can pick on the Payees sheet."""
    from backend.categorization.engine import BUSINESS_TYPES
    if household.normalize_profile(profile) == "business":
        cats = [c for c in BUSINESS_TYPES if c != "Opening Balance"] + ["Internal Transfer", "Payments to Individuals"]
    else:
        cats = list(household.CATEGORIES)
    return sorted(dict.fromkeys(cats))


# ---- FX, Transactions, Accounts -------------------------------------------

def _write_fx(ws, currency_list: List[str], fx: Dict[str, Any]) -> Tuple[int, int]:
    base = (fx.get("base") or "").upper()
    _title(ws, "FX Rates", f"Fixed rates: {base or 'base'} per 1 unit of each currency. Blue cells can be edited." if base
           else "No base currency chosen: statements are reported per currency only.")
    _header(ws, 4, ["Currency", f"Rate to {base or 'base'}"])
    rates = fx.get("rates") or {}
    row = FIRST_DATA_ROW
    for ccy in currency_list:
        ws.cell(row=row, column=1, value=ccy)
        cell = ws.cell(row=row, column=2, value=rates.get(ccy))
        cell.font = INPUT_FONT
        cell.number_format = "0.0000"
        row += 1
    _widths(ws, {"A": 14, "B": 18})
    return FIRST_DATA_ROW, max(FIRST_DATA_ROW, row - 1)


def _write_transactions(ws, rows: List[Dict[str, Any]], has_base: bool, base: str, fx_rows: Tuple[int, int]) -> None:
    _title(ws, "Transactions", "Source data for every statement. Debit and credit are in each account's own currency.")
    headers = ["Date", "Description", "Debit", "Credit", "Balance", "Category", "Statement Type",
               "Account Type", "Confidence", "Account", "Currency", "Month",
               "FX Rate" if has_base else "", f"Debit ({base})" if has_base else "",
               f"Credit ({base})" if has_base else "", "P&L Head", "Payee", "Payee Key", "Payee Kind", "Why"]
    _header(ws, 4, headers)
    fx_a = f"'{FX}'!$A${fx_rows[0]}:$A${fx_rows[1]}"
    fx_b = f"'{FX}'!$B${fx_rows[0]}:$B${fx_rows[1]}"
    for i, txn in enumerate(rows):
        r = FIRST_DATA_ROW + i
        values = [txn.get("date"), txn.get("description"), txn.get("debit"), txn.get("credit"),
                  txn.get("balance"), txn.get("category"), txn.get("statement_type"),
                  txn.get("account_type"), txn.get("confidence"), txn.get("account"),
                  txn.get("currency"), f'=LEFT({COL_DATE}{r},4)&"_"&MID({COL_DATE}{r},6,2)']
        if has_base:
            values += [f"=INDEX({fx_b},MATCH({COL_CCY}{r},{fx_a},0))",
                       f"={COL_DEBIT}{r}*{COL_FX}{r}", f"={COL_CREDIT}{r}*{COL_FX}{r}"]
        else:
            values += [None, None, None]
        values += [txn.get("pnl_head"), txn.get("counterparty"), txn.get("counterparty_key"),
                   txn.get("counterparty_kind"), txn.get("reason")]
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=r, column=col, value=value)
            if col in (3, 4, 5, 14, 15):
                cell.number_format = NUM_FMT
    ws.freeze_panes = ws.cell(row=FIRST_DATA_ROW, column=1)
    _widths(ws, {"A": 12, "B": 44, "C": 16, "D": 16, "E": 18, "F": 34, "G": 16, "H": 14, "I": 12,
                 "J": 30, "K": 10, "L": 10, "M": 10, "N": 16, "O": 16, "P": 30, "Q": 30, "R": 22, "S": 10,
                 "T": 50})


def _write_accounts(ws, accounts: List[Dict[str, Any]], acc_rows: Dict[str, Tuple[int, int]], tx_last: int,
                    has_base: bool, base: str, fx_rows: Tuple[int, int]) -> Dict[str, int]:
    _title(ws, "Accounts", "Each account in its own currency. 'Unreconciled movement' is money the bank moved "
                           "without listing it (for example a savings Space); it is zero when the statement reconciles.")
    labels = ["Account", "Currency", "Opening Balance", "Total Credits (In)", "Total Debits (Out)",
              "Unreconciled movement", "Closing Balance"]
    if has_base:
        labels += [f"FX to {base}", f"Opening ({base})", f"Unreconciled ({base})", f"Closing ({base})"]
    row = _header(ws, 4, labels)
    fx_a = f"'{FX}'!$A${fx_rows[0]}:$A${fx_rows[1]}"
    fx_b = f"'{FX}'!$B${fx_rows[0]}:$B${fx_rows[1]}"
    acc_row_of: Dict[str, int] = {}
    for acc in accounts:
        r = row
        first, last = acc_rows[acc["name"]]
        ws.cell(row=r, column=1, value=acc["name"])
        ws.cell(row=r, column=2, value=acc["currency"])
        by_acc = f"{_rng(COL_ACC, tx_last)},$A{r}"
        if acc.get("has_balance"):
            opening = f"='{TX}'!{COL_BAL}{first}-'{TX}'!{COL_CREDIT}{first}+'{TX}'!{COL_DEBIT}{first}"
            closing = f"='{TX}'!{COL_BAL}{last}"
        else:
            # No balance column: opening is 0 and closing is the net of the account's rows
            opening = 0
            closing = f"=D{r}-E{r}"
        ws.cell(row=r, column=3, value=opening)
        ws.cell(row=r, column=4, value=f"=SUMIFS({_rng(COL_CREDIT, tx_last)},{by_acc})")
        ws.cell(row=r, column=5, value=f"=SUMIFS({_rng(COL_DEBIT, tx_last)},{by_acc})")
        ws.cell(row=r, column=6, value=f"=G{r}-(C{r}+D{r}-E{r})")
        ws.cell(row=r, column=7, value=closing)
        if has_base:
            ws.cell(row=r, column=8, value=f"=INDEX({fx_b},MATCH(B{r},{fx_a},0))")
            ws.cell(row=r, column=9, value=f"=C{r}*H{r}")
            ws.cell(row=r, column=10, value=f"=F{r}*H{r}")
            ws.cell(row=r, column=11, value=f"=G{r}*H{r}")
        for col in range(3, 12):
            ws.cell(row=r, column=col).number_format = "0.0000" if col == 8 else NUM_FMT
        acc_row_of[acc["name"]] = r
        row += 1
    _widths(ws, {"A": 38, "B": 10, "C": 18, "D": 18, "E": 18, "F": 20, "G": 18, "H": 10, "I": 18, "J": 18, "K": 18})
    return acc_row_of


# ---- Financial Statements blocks -------------------------------------------

def _line(ws, row: int, label: str, formulas: List[str], total: Optional[str], avg: Optional[str],
          bold: bool = False, border: bool = False) -> None:
    cell = ws.cell(row=row, column=1, value=label)
    cell.alignment = Alignment(indent=0 if bold else 1)
    if bold:
        cell.font = BOLD
    for i, f in enumerate(formulas):
        c = ws.cell(row=row, column=2 + i, value=f)
        c.number_format = NUM_FMT
        if bold:
            c.font = BOLD
        if border:
            c.border = TOTAL_BORDER
    n = len(formulas)
    for j, f in enumerate((total, avg)):
        if f is not None:
            c = ws.cell(row=row, column=2 + n + j, value=f)
            c.number_format = NUM_FMT
            c.font = BOLD
            if border:
                c.border = TOTAL_BORDER


def _section(ws, row: int, label: str, width: int) -> int:
    for col in range(1, width + 1):
        ws.cell(row=row, column=col).fill = SECTION_FILL
    ws.cell(row=row, column=1, value=label).font = BOLD
    return row + 1


def _pnl_block(ws, row: int, view: Dict[str, Any], months: List[str], tx_last: int) -> Tuple[int, str]:
    """
    The P&L by month for one view: income, (cost of sales and gross profit), expenses, the
    netted individuals line, the result; then a memo of non-P&L movements and a check that
    result + memo = the bank movement. Returns (next free row, cell with the period result).
    """
    heads = view["data"]["pnl"]["heads"]
    layout, kinds, lines = heads["layout"], heads["kinds"], heads["lines"]
    dr, cr = view["dr"], view["cr"]
    n = len(months)
    width = 1 + n + 2
    month_cols = [get_column_letter(2 + i) for i in range(n)]
    total_col = get_column_letter(2 + n)

    ws.cell(row=row, column=1, value=f"Profit & Loss, {view['label']}").font = Font(bold=True, size=12)
    row += 1
    key_row = row
    ws.cell(row=row, column=1, value="month key").font = KEY_FONT
    for i, m in enumerate(months):
        ws.cell(row=row, column=2 + i, value=m).font = KEY_FONT
    row += 1
    row = _header(ws, row, ["Particulars"] + [_month_label(m) for m in months] + ["Full Period", "Monthly Average"])
    ccy_crit: List[Tuple[str, str]] = [(COL_CCY, f'"{view["ccy"]}"')] if view["ccy"] else []

    def avg(r: int) -> str:
        return f"=AVERAGE({month_cols[0]}{r}:{month_cols[-1]}{r})" if month_cols else "=0"

    def head_line(r: int, head: str, money_in: bool) -> None:
        plus, minus = (cr, dr) if money_in else (dr, cr)

        def cell(col: str) -> str:
            crit = [(COL_HEAD, f"$A{r}"), *ccy_crit, (COL_MONTH, f"{col}${key_row}")]
            return "=" + _sumifs(plus, tx_last, *crit) + "-" + _sumifs(minus, tx_last, *crit)
        _line(ws, r, head, [cell(c) for c in month_cols], f"=SUM({month_cols[0]}{r}:{month_cols[-1]}{r})", avg(r))

    def calc(r: int, label: str, expr) -> None:
        _line(ws, r, label, [f"={expr(c)}" for c in month_cols], f"={expr(total_col)}", avg(r), bold=True,
              border=True)

    def section(title: str, names: List[str], money_in: bool) -> Optional[int]:
        """Lines for the heads with figures, in the chart's order, and their total row."""
        nonlocal row
        present = [h for h in names if h in lines]
        if not present:
            return None
        row = _section(ws, row, title, width)
        first = row
        for h in present:
            head_line(row, h, money_in)
            row += 1
        calc(row, "Total " + title.split(". ", 1)[-1].lower(), lambda c: f"SUM({c}{first}:{c}{row - 1})")
        total = row
        row += 2
        return total

    extra_income = [h for h in lines if kinds.get(h) == "income" and h not in layout["income"]]
    extra_expense = [h for h in lines if kinds.get(h) == "expense"
                     and h not in layout["cost"] + layout["expense"]]
    income_row = section("INCOME", layout["income"] + extra_income, True)
    cost_row = section("COST OF SALES", layout["cost"], False)
    gross_row = None
    if cost_row:
        gross_row = row
        calc(row, "GROSS PROFIT", lambda c: f"{c}{income_row}-{c}{cost_row}" if income_row else f"-{c}{cost_row}")
        row += 2
    expense_row = section("EXPENSES", layout["expense"] + extra_expense, False)
    indiv_row = None
    for h in layout["individuals"]:
        if h in lines:
            row = _section(ws, row, "PAYMENTS TO / (FROM) INDIVIDUALS, NETTED PER PERSON (see P&L Notes)", width)
            head_line(row, h, False)
            indiv_row = row
            row += 2
    result_row = row
    label = "NET PROFIT / (LOSS)" if cost_row is not None or not layout["individuals"] else \
        "SURPLUS / (DEFICIT) FOR THE PERIOD"

    def result(c: str) -> str:
        parts = ([f"{c}{gross_row}"] if gross_row else ([f"{c}{income_row}"] if income_row else ["0"]))
        if expense_row:
            parts.append(f"-{c}{expense_row}")
        if indiv_row:
            parts.append(f"-{c}{indiv_row}")
        return "".join(parts)
    calc(row, label, result)
    row += 2

    # Memo: money that moved but is not income or expense (net in +, out -)
    memo_present = [h for h in layout["memo"] if h in lines]
    memo_first = row + 1
    row = _section(ws, row, "MEMO: NOT IN THE P&L (net money in +, out -)", width)
    for h in memo_present or ["(none)"]:
        if h == "(none)":
            _line(ws, row, h, ["=0" for _ in month_cols], f"=SUM({month_cols[0]}{row}:{month_cols[-1]}{row})", avg(row))
        else:
            head_line(row, h, True)
        row += 1
    memo_total = row
    calc(row, "Total memo", lambda c: f"SUM({c}{memo_first}:{c}{row - 1})")
    row += 2

    # Check: result + memo = money in - money out on the bank statements
    row = _section(ws, row, "CHECK AGAINST THE BANK STATEMENTS", width)
    move_row = row

    def movement(col: str) -> str:
        crit = [*ccy_crit, (COL_MONTH, f"{col}${key_row}")]
        return "=" + _sumifs(cr, tx_last, *crit) + "-" + _sumifs(dr, tx_last, *crit)
    _line(ws, row, "Net bank movement (money in - money out)", [movement(c) for c in month_cols],
          f"=SUM({month_cols[0]}{row}:{month_cols[-1]}{row})", avg(row))
    row += 1
    calc(row, "Difference (should be 0)", lambda c: f"{c}{move_row}-{c}{result_row}-{c}{memo_total}")
    row += 1
    share = heads.get("classified_share", 1.0)
    ws.cell(row=row, column=1, value=f"Spending classified automatically: {share:.0%}").font = KEY_FONT
    row += 2
    return row, f"{total_col}{result_row}"


def _pnl_notes(ws, row: int, view: Dict[str, Any], tx_last: int) -> int:
    """Categories under each P&L head; for the individuals line, each person (sent, received, net)."""
    heads = view["data"]["pnl"]["heads"]
    dr, cr = view["dr"], view["cr"]
    ccy_crit: List[Tuple[str, str]] = [(COL_CCY, f'"{view["ccy"]}"')] if view["ccy"] else []
    txns = view["data"].get("transactions") or [t for t in []]
    ws.cell(row=row, column=1, value=view["name"]).font = Font(bold=True, size=12, color="1F4E78")
    row += 2
    order = (heads["layout"]["income"] + heads["layout"]["cost"] + heads["layout"]["expense"]
             + heads["layout"]["individuals"] + heads["layout"]["memo"])
    order += [h for h in heads["lines"] if h not in order]
    cats_by_head: Dict[str, List[str]] = {}
    source = txns or view["data"].get("_all_transactions") or []
    for t in source:
        cats_by_head.setdefault(t.get("pnl_head"), [])
        if t.get("category") not in cats_by_head[t.get("pnl_head")]:
            cats_by_head[t.get("pnl_head")].append(t.get("category"))
    for head in order:
        if head not in heads["lines"]:
            continue
        kind = heads["kinds"].get(head)
        money_in = kind in ("income", "memo")
        plus, minus = (cr, dr) if money_in else (dr, cr)
        ws.cell(row=row, column=1, value=head).font = BOLD
        row += 1
        if kind == "individuals":
            row = _header(ws, row, ["Person", "Sent", "Received", "Net (sent - received)"])
            for key, p in heads["persons"].items():
                crit = [(COL_HEAD, f'"{head}"'), (COL_PAYEE_KEY, f'"{key}"'), *ccy_crit]
                ws.cell(row=row, column=1, value=p["name"]).alignment = INDENT
                ws.cell(row=row, column=2, value="=" + _sumifs(dr, tx_last, *crit)).number_format = NUM_FMT
                ws.cell(row=row, column=3, value="=" + _sumifs(cr, tx_last, *crit)).number_format = NUM_FMT
                ws.cell(row=row, column=4, value=f"=B{row}-C{row}").number_format = NUM_FMT
                row += 1
        else:
            for cat in cats_by_head.get(head, []) or ["(all)"]:
                crit = [(COL_HEAD, f'"{head}"'), *ccy_crit]
                if cat != "(all)":
                    crit.append((COL_CAT, f'"{cat}"'))
                ws.cell(row=row, column=1, value=cat).alignment = INDENT
                c = ws.cell(row=row, column=2, value="=" + _sumifs(plus, tx_last, *crit) + "-"
                            + _sumifs(minus, tx_last, *crit))
                c.number_format = NUM_FMT
                row += 1
        row += 1
    return row + 1


def _write_payees(ws, currencies: Dict[str, Any], tx_last: int, n_categories: int) -> None:
    """One row per payee and currency. 'Your category' teaches the tool (run.py --learn)."""
    from openpyxl.worksheet.datavalidation import DataValidation
    _title(ws, "Payees", "Fill in 'Your category' to correct a payee, save, then run: python run.py --learn "
                         "<this workbook>. People stay in this job; merchants are remembered for every job.")
    row = _header(ws, 4, ["Currency", "Payee", "Payee Key", "Kind", "Category now", "P&L Head", "Count",
                          "Money out", "Money in", "Net out", "Your category"])
    first = row
    for ccy, data in currencies.items():
        groups: Dict[str, Dict[str, Any]] = {}
        for t in data["transactions"]:
            key = t.get("counterparty_key") or ""
            if not key:
                continue
            g = groups.setdefault(key, {"name": t.get("counterparty"), "kind": t.get("counterparty_kind"),
                                        "cats": {}, "head": t.get("pnl_head"), "out": 0.0})
            g["cats"][t.get("category")] = g["cats"].get(t.get("category"), 0) + 1
            g["out"] += float(t.get("debit") or 0) + float(t.get("credit") or 0)
        for key, g in sorted(groups.items(), key=lambda kv: -kv[1]["out"]):
            crit = f"{_rng(COL_PAYEE_KEY, tx_last)},$C{row},{_rng(COL_CCY, tx_last)},$A{row}"
            values = [ccy, g["name"], key, g["kind"], max(g["cats"], key=g["cats"].get), g["head"],
                      f"=COUNTIFS({crit})", f"=SUMIFS({_rng(COL_DEBIT, tx_last)},{crit})",
                      f"=SUMIFS({_rng(COL_CREDIT, tx_last)},{crit})", f"=H{row}-I{row}", None]
            for col, value in enumerate(values, start=1):
                cell = ws.cell(row=row, column=col, value=value)
                if col in (8, 9, 10):
                    cell.number_format = NUM_FMT
                if col == 11:
                    cell.font = INPUT_FONT
            row += 1
    if row > first:
        dv = DataValidation(type="list", formula1=f"={LISTS}!$A$1:$A${n_categories}", allow_blank=True)
        ws.add_data_validation(dv)
        dv.add(f"K{first}:K{row - 1}")
    ws.freeze_panes = ws.cell(row=first, column=3)
    _widths(ws, {"A": 9, "B": 34, "C": 24, "D": 10, "E": 32, "F": 30, "G": 8, "H": 14, "I": 14, "J": 14, "K": 34})


# ---- Review ----------------------------------------------------------------

def _write_review(ws, currencies: Dict[str, Any], excluded: List[Dict[str, Any]]) -> None:
    row = _title(ws, "Items to review", "amounts in each account's own currency")
    row = _header(ws, row, ["Currency", "Account", "Date", "Description", "Amount", "Reason"])
    for item in excluded:
        values = ["-", item["name"], None, "(file not used)", None, item["reason"]]
        for col, value in enumerate(values, start=1):
            ws.cell(row=row, column=col, value=value)
        row += 1
    for currency, data in currencies.items():
        for item in data["review"]:
            values = [currency, item["account"], item["date"], item["description"],
                      item["amount"], item["reason"]]
            for col, value in enumerate(values, start=1):
                cell = ws.cell(row=row, column=col, value=value)
                if col == 5:
                    cell.number_format = NUM_FMT
            row += 1
    _widths(ws, {"A": 10, "B": 30, "C": 12, "D": 50, "E": 16, "F": 90})
