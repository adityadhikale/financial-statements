"""
Schedule III style statements for a household / family office.

Schedule III (Companies Act, 2013) is the vertical format with note references. A household
has no share capital or revenue from operations, so the heads are adapted:

  Statement of Income & Expenditure
    I. Income (salary, business & professional)      II. Other income
    III. Total income                                 IV. Expenses (living, charity, family)
    V. Surplus before tax   VI. Taxes paid            VII. Surplus / (deficit) for the period

  Statement of Assets & Liabilities
    I. Owner's funds and liabilities: owner's funds, non-current liabilities, current liabilities
    II. Assets: non-current assets (property, investments), current assets (cash and bank, other)

Every amount is a formula: notes sum the Transactions sheet with SUMIFS, the face statements
point at the note totals, and opening positions come from the Opening Balances sheet.
"""
from typing import Any, Dict, List, Optional, Tuple

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from backend.accounting.logic import bs_head
from backend.categorization import household

# Names shared with excel.py (imported there, so no circular import here)
TX = "Transactions"
ACC = "Accounts"
FX = "FX Rates"
OPEN = "Opening Balances"
IE = "Income & Expenditure"
AL = "Assets & Liabilities"
NOTES = "Notes"
COL_DEBIT, COL_CREDIT, COL_CAT, COL_ATYPE, COL_CCY = "C", "D", "F", "H", "K"
FIRST_DATA_ROW = 5

INCOME_MAIN = ["Salary & Employment Income", "Business & Professional Inflows"]
NON_CURRENT_LIABILITIES = {"Loans"}
NON_CURRENT_ASSETS = ["Property", "Investments"]
CASH_HEADS = {"Cash in Hand"}

NUM_FMT = '#,##0.00;[Red](#,##0.00);"-"'
BOLD = Font(bold=True)
TITLE = Font(bold=True, size=12)
ITALIC = Font(italic=True, color="555555")


def _rng(col: str, last: int, sheet: str = TX, first: int = FIRST_DATA_ROW) -> str:
    return f"'{sheet}'!${col}${first}:${col}${last}"


class _View:
    """One reporting view: a single currency in its own money, or everything in the base currency."""

    def __init__(self, label: str, ccy: Optional[str], data: Dict[str, Any], txns: List[Dict[str, Any]],
                 tx_last: int, open_last: int, acc_row_of: Dict[str, int]):
        self.label, self.ccy, self.data, self.txns = label, ccy, data, txns
        self.tx_last, self.open_last, self.acc_row_of = tx_last, open_last, acc_row_of
        native = ccy is not None
        self.dr = COL_DEBIT if native else "N"
        self.cr = COL_CREDIT if native else "O"
        self.acc_open, self.acc_unrec, self.acc_close = ("C", "F", "G") if native else ("I", "J", "K")
        self.open_amount = "D" if native else "F"

    def _crit(self) -> str:
        return f",{_rng(COL_CCY, self.tx_last)},\"{self.ccy}\"" if self.ccy else ""

    def flow(self, category: str, acc_type: str, plus: str, minus: str) -> str:
        """SUMIFS of `plus` less SUMIFS of `minus` for one category and account type."""
        base = f",{_rng(COL_CAT, self.tx_last)},\"{category}\",{_rng(COL_ATYPE, self.tx_last)},\"{acc_type}\""
        base += self._crit()
        return (f"SUMIFS({_rng(plus, self.tx_last)}{base})"
                f"-SUMIFS({_rng(minus, self.tx_last)}{base})")

    def opening(self, side: str, head: str) -> str:
        crit = f",{_rng('B', self.open_last, OPEN)},\"{side}\",{_rng('C', self.open_last, OPEN)},\"{head}\""
        if self.ccy:
            crit += f",{_rng('A', self.open_last, OPEN)},\"{self.ccy}\""
        return f"SUMIFS({_rng(self.open_amount, self.open_last, OPEN)}{crit})"

    def accounts_sum(self, col: str) -> str:
        names = [a["name"] for a in self.data["accounts"]]
        refs = [f"'{ACC}'!{col}{self.acc_row_of[n]}" for n in names if n in self.acc_row_of]
        return "+".join(refs) or "0"

    def categories(self, acc_type: str) -> List[str]:
        found = {str(t.get("category") or "") for t in self.txns
                 if str(t.get("account_type") or "").upper() == acc_type.upper()
                 and (self.ccy is None or t.get("currency") == self.ccy)}
        known = list(household.CATEGORIES)
        return sorted(found, key=lambda c: (known.index(c) if c in known else len(known), c))


# ---- notes -------------------------------------------------------------------

class _Notes:
    """Writes notes one under another; remembers the cell that holds each note's total."""

    def __init__(self, ws, row: int):
        self.ws, self.row, self.number = ws, row, 0
        self.totals: Dict[str, Tuple[int, str]] = {}  # key -> (note number, total cell)

    def add(self, key: str, title: str, lines: List[Tuple[str, str]]) -> None:
        """lines: (label, formula without '='). An empty note still gets a zero line."""
        ws = self.ws
        self.number += 1
        ws.cell(row=self.row, column=1, value=f"Note {self.number}").font = BOLD
        ws.cell(row=self.row, column=2, value=title).font = BOLD
        self.row += 1
        first = self.row
        for label, formula in lines or [("(none)", "0")]:
            ws.cell(row=self.row, column=2, value=label).alignment = Alignment(indent=1)
            ws.cell(row=self.row, column=3, value=f"={formula}").number_format = NUM_FMT
            self.row += 1
        ws.cell(row=self.row, column=2, value="Total").font = BOLD
        c = ws.cell(row=self.row, column=3, value=f"=SUM(C{first}:C{self.row - 1})")
        c.number_format, c.font = NUM_FMT, BOLD
        self.totals[key] = (self.number, f"'{NOTES}'!$C${self.row}")
        self.row += 2


def _build_notes(notes: _Notes, v: _View) -> None:
    income_cats = v.categories("Income")
    expense_cats = v.categories("Expense")

    def group(cat: str) -> str:
        return household.CATEGORIES.get(cat, ("",))[0]

    main = [c for c in income_cats if c in INCOME_MAIN]
    other = [c for c in income_cats if c not in INCOME_MAIN]
    living = [c for c in expense_cats if group(c) not in (household.GROUP_CHARITY, household.GROUP_FAMILY,
                                                           household.GROUP_TAX)]
    charity = [c for c in expense_cats if group(c) == household.GROUP_CHARITY]
    family = [c for c in expense_cats if group(c) == household.GROUP_FAMILY]
    taxes = [c for c in expense_cats if group(c) == household.GROUP_TAX]

    notes.add("income", "Income (salary, business & professional receipts)",
              [(c, v.flow(c, "Income", v.cr, v.dr)) for c in main])
    notes.add("other_income", "Other income (interest, dividends, coupons, rent, refunds, other receipts)",
              [(c, v.flow(c, "Income", v.cr, v.dr)) for c in other])
    notes.add("living", "Household & living expenses (net of refunds)",
              [(c, v.flow(c, "Expense", v.dr, v.cr)) for c in living])
    notes.add("charity", "Charity & religious giving", [(c, v.flow(c, "Expense", v.dr, v.cr)) for c in charity])
    notes.add("family", "Family support & remittances", [(c, v.flow(c, "Expense", v.dr, v.cr)) for c in family])
    notes.add("tax", "Taxes paid (income tax, advance tax, TDS, property tax)",
              [(c, v.flow(c, "Expense", v.dr, v.cr)) for c in taxes])

    # Balance Sheet heads: opening position plus the period's movements in each category
    opening = v.data.get("opening") or {"assets": {}, "liabilities": {}}
    asset_heads: Dict[str, List[str]] = {}
    for c in v.categories("Asset"):
        asset_heads.setdefault(bs_head(c), []).append(c)
    for h in opening.get("assets", {}):
        asset_heads.setdefault(h, [])
    liab_heads: Dict[str, List[str]] = {}
    for c in v.categories("Liability"):
        liab_heads.setdefault(bs_head(c), []).append(c)
    for h in opening.get("liabilities", {}):
        liab_heads.setdefault(h, [])

    def head_lines(side: str, head: str, cats: List[str], acc_type: str, plus: str, minus: str):
        lines = [(f"Opening {head.lower()} (input/opening_balances.json)", v.opening(side, head))]
        lines += [(f"{c} during the period", v.flow(c, acc_type, plus, minus)) for c in cats]
        return lines

    # Owner's funds at the start: bank + opening assets - opening liabilities
    notes.add("opening_nw", "Opening net worth (owner's funds at the start of the period)", [
        ("Bank balances at the start (Accounts sheet)", v.accounts_sum(v.acc_open)),
        ("Add: opening assets", f"SUMIFS({_rng(v.open_amount, v.open_last, OPEN)},{_rng('B', v.open_last, OPEN)},"
                                f"\"Asset\"" + (f",{_rng('A', v.open_last, OPEN)},\"{v.ccy}\"" if v.ccy else "") + ")"),
        ("Less: opening liabilities", f"-SUMIFS({_rng(v.open_amount, v.open_last, OPEN)},"
                                      f"{_rng('B', v.open_last, OPEN)},\"Liability\""
                                      + (f",{_rng('A', v.open_last, OPEN)},\"{v.ccy}\"" if v.ccy else "") + ")"),
    ])
    notes.add("equity_moves", "Other movements in owner's funds", [
        *[(f"{c} (own-account transfers not paired)" if c == "Internal Transfer" else c,
           v.flow(c, "Equity", v.cr, v.dr)) for c in v.categories("Equity")],
        ("Unreconciled bank movements (Accounts sheet)", v.accounts_sum(v.acc_unrec)),
    ])

    # Liabilities
    nc_liab = [h for h in liab_heads if h in NON_CURRENT_LIABILITIES]
    cur_liab = [h for h in liab_heads if h not in NON_CURRENT_LIABILITIES]
    notes.add("nc_liab", "Long-term borrowings (home, vehicle and other loans)",
              [line for h in nc_liab for line in head_lines("Liability", h, liab_heads[h], "Liability", v.cr, v.dr)])
    notes.add("cur_liab", "Current liabilities (credit card dues, other payables)",
              [line for h in cur_liab for line in head_lines("Liability", h, liab_heads[h], "Liability", v.cr, v.dr)])

    # Assets
    for h in NON_CURRENT_ASSETS:
        title = {"Property": "Property, real estate & capital outlays",
                 "Investments": "Investments (mutual funds, shares, deposits, bonds) at cost"}[h]
        notes.add(f"asset_{h}", title,
                  head_lines("Asset", h, asset_heads.get(h, []), "Asset", v.dr, v.cr))
    bank_lines = []
    for acc in v.data["accounts"]:
        if acc["name"] in v.acc_row_of:
            label = (f"Bank balance - {acc['name']}" if acc.get("has_balance")
                     else f"Net cash movements - {acc['name']} (no balance in source)")
            bank_lines.append((label, f"'{ACC}'!{v.acc_close}{v.acc_row_of[acc['name']]}"))
    for h in CASH_HEADS:
        bank_lines.append((h, v.opening("Asset", h)))
    notes.add("cash", "Cash and bank balances (closing)", bank_lines)
    other_assets = [h for h in asset_heads if h not in NON_CURRENT_ASSETS and h not in CASH_HEADS]
    notes.add("other_assets", "Other current assets",
              [line for h in other_assets for line in head_lines("Asset", h, asset_heads[h], "Asset", v.dr, v.cr)])


# ---- face statements -------------------------------------------------------

class _Face:
    def __init__(self, ws, row: int):
        self.ws, self.row = ws, row

    def header(self, title: str, label: str) -> None:
        ws = self.ws
        ws.cell(row=self.row, column=1, value=title).font = TITLE
        self.row += 1
        for col, text in enumerate(["Particulars", "Note No.", f"Amount ({label})"], start=1):
            c = ws.cell(row=self.row, column=col, value=text)
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1F4E78")
            c.alignment = Alignment(horizontal="center")
        self.row += 1

    def heading(self, text: str) -> None:
        self.ws.cell(row=self.row, column=1, value=text).font = BOLD
        self.row += 1

    def line(self, text: str, formula: str, note: Optional[int] = None, bold: bool = False,
             indent: int = 1) -> str:
        ws = self.ws
        c = ws.cell(row=self.row, column=1, value=text)
        c.alignment = Alignment(indent=indent)
        if bold:
            c.font = BOLD
        if note:
            ws.cell(row=self.row, column=2, value=note).alignment = Alignment(horizontal="center")
        cell = ws.cell(row=self.row, column=3, value=f"={formula}")
        cell.number_format = NUM_FMT
        if bold:
            cell.font = BOLD
            cell.border = Border(top=Side(style="thin"), bottom=Side(style="double"))
        ref = f"C{self.row}"
        self.row += 1
        return ref


def _income_statement(face: _Face, notes: _Notes, v: _View) -> str:
    """Returns the sheet-qualified cell with the surplus for the period."""
    t = notes.totals
    face.header("Statement of Income & Expenditure", v.label)
    i1 = face.line("I. Income (salary, business & professional receipts)", t["income"][1], t["income"][0], indent=0)
    i2 = face.line("II. Other income", t["other_income"][1], t["other_income"][0], indent=0)
    i3 = face.line("III. Total Income (I + II)", f"{i1}+{i2}", bold=True, indent=0)
    face.heading("IV. Expenses")
    e1 = face.line("Household & living expenses", t["living"][1], t["living"][0])
    e2 = face.line("Charity & religious giving", t["charity"][1], t["charity"][0])
    e3 = face.line("Family support & remittances", t["family"][1], t["family"][0])
    e4 = face.line("Total Expenses (IV)", f"{e1}+{e2}+{e3}", bold=True, indent=0)
    s5 = face.line("V. Surplus / (deficit) before tax (III - IV)", f"{i3}-{e4}", bold=True, indent=0)
    t6 = face.line("VI. Taxes paid", t["tax"][1], t["tax"][0], indent=0)
    s7 = face.line("VII. Surplus / (deficit) for the period (V - VI)", f"{s5}-{t6}", bold=True, indent=0)
    face.row += 2
    return f"'{IE}'!{s7}"


def _assets_statement(face: _Face, notes: _Notes, v: _View, surplus_ref: str) -> None:
    t = notes.totals
    face.header("Statement of Assets & Liabilities", v.label)
    face.heading("I. OWNER'S FUNDS AND LIABILITIES")
    face.heading("  1. Owner's funds")
    o1 = face.line("(a) Opening net worth", t["opening_nw"][1], t["opening_nw"][0], indent=2)
    o2 = face.line("(b) Surplus / (deficit) for the period", surplus_ref, indent=2)
    o3 = face.line("(c) Other movements (unpaired own transfers, unreconciled bank movements)",
                   t["equity_moves"][1], t["equity_moves"][0], indent=2)
    of = face.line("Total owner's funds", f"{o1}+{o2}+{o3}", bold=True, indent=1)
    face.heading("  2. Non-current liabilities")
    l1 = face.line("(a) Long-term borrowings", t["nc_liab"][1], t["nc_liab"][0], indent=2)
    face.heading("  3. Current liabilities")
    l2 = face.line("(a) Credit card dues and other payables", t["cur_liab"][1], t["cur_liab"][0], indent=2)
    total_le = face.line("TOTAL", f"{of}+{l1}+{l2}", bold=True, indent=0)
    face.row += 1
    face.heading("II. ASSETS")
    face.heading("  1. Non-current assets")
    a1 = face.line("(a) Property, real estate & capital outlays", t["asset_Property"][1], t["asset_Property"][0],
                   indent=2)
    a2 = face.line("(b) Investments", t["asset_Investments"][1], t["asset_Investments"][0], indent=2)
    face.heading("  2. Current assets")
    a3 = face.line("(a) Cash and bank balances", t["cash"][1], t["cash"][0], indent=2)
    a4 = face.line("(b) Other current assets", t["other_assets"][1], t["other_assets"][0], indent=2)
    total_a = face.line("TOTAL", f"{a1}+{a2}+{a3}+{a4}", bold=True, indent=0)
    face.row += 1
    diff = face.line("Difference (Assets - Owner's funds and liabilities)", f"{total_a}-{total_le}")
    c = face.ws.cell(row=face.row, column=1, value="Check")
    c.font = BOLD
    face.ws.cell(row=face.row, column=3,
                 value=f'=IF(ABS({diff})<1,"Balanced","Does not balance")').font = BOLD
    face.row += 3


# ---- sheets ------------------------------------------------------------------

def write_opening_sheet(ws, consolidated: Dict[str, Any], has_base: bool, fx_rows: Tuple[int, int]) -> int:
    """Opening positions per currency (blue cells can be edited). Returns the last data row."""
    ws["A1"] = "Opening Balances"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = ("Positions the bank statements do not show, as at the start of the period "
                "(from input/opening_balances.json). Blue cells can be edited.")
    ws["A2"].font = ITALIC
    headers = ["Currency", "Side", "Head", "Amount", "FX Rate", "Amount (base)"]
    for col, text in enumerate(headers, start=1):
        c = ws.cell(row=4, column=col, value=text)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E78")
    fx_a = f"'{FX}'!$A${fx_rows[0]}:$A${fx_rows[1]}"
    fx_b = f"'{FX}'!$B${fx_rows[0]}:$B${fx_rows[1]}"
    row = FIRST_DATA_ROW
    for ccy, data in consolidated["currencies"].items():
        for side, key in (("Asset", "assets"), ("Liability", "liabilities")):
            for head, amount in (data.get("opening") or {}).get(key, {}).items():
                ws.cell(row=row, column=1, value=ccy)
                ws.cell(row=row, column=2, value=side)
                ws.cell(row=row, column=3, value=head)
                c = ws.cell(row=row, column=4, value=amount)
                c.number_format, c.font = NUM_FMT, Font(color="0000FF", bold=True)
                if has_base:
                    ws.cell(row=row, column=5, value=f"=IFERROR(INDEX({fx_b},MATCH(A{row},{fx_a},0)),0)")
                    ws.cell(row=row, column=6, value=f"=D{row}*E{row}").number_format = NUM_FMT
                row += 1
    for letter, width in {"A": 10, "B": 12, "C": 30, "D": 18, "E": 10, "F": 18}.items():
        ws.column_dimensions[letter].width = width
    return max(FIRST_DATA_ROW, row - 1)


def write_schedule3(wb, consolidated: Dict[str, Any], tx_last: int, open_last: int,
                    acc_row_of: Dict[str, int]) -> None:
    """Fill the Income & Expenditure, Assets & Liabilities and Notes sheets (already created)."""
    ie, al, nt = wb[IE], wb[AL], wb[NOTES]
    for ws, title in ((ie, "Statement of Income & Expenditure"), (al, "Statement of Assets & Liabilities"),
                      (nt, "Notes to the statements")):
        ws["A1"] = title
        ws["A1"].font = Font(bold=True, size=14)
        ws["A2"] = ("Schedule III style, adapted for a household. Every amount is a formula on the "
                    "Transactions, Accounts and Opening Balances sheets.")
        ws["A2"].font = ITALIC

    currencies = consolidated["currencies"]
    all_txns = [t for data in currencies.values() for t in data["transactions"]]
    views: List[_View] = []
    fx = consolidated.get("fx") or {}
    if consolidated.get("base"):
        rated = set((fx.get("rates") or {}).keys())
        views.append(_View(f"{fx['base']}, all currencies at fixed rates", None, consolidated["base"],
                           [t for t in all_txns if t.get("currency") in rated], tx_last, open_last, acc_row_of))
    for ccy, data in currencies.items():
        views.append(_View(ccy, ccy, data, data["transactions"], tx_last, open_last, acc_row_of))

    ie_face, al_face = _Face(ie, 4), _Face(al, 4)
    notes = _Notes(nt, 4)
    for v in views:
        for face in (ie_face, al_face):
            face.ws.cell(row=face.row, column=1, value=v.label).font = Font(bold=True, size=12, color="1F4E78")
            face.row += 1
        nt.cell(row=notes.row, column=1, value=v.label).font = Font(bold=True, size=12, color="1F4E78")
        notes.row += 2
        notes.number = 0
        notes.totals = {}
        _build_notes(notes, v)
        surplus = _income_statement(ie_face, notes, v)
        _assets_statement(al_face, notes, v, surplus)
        notes.row += 1

    for ws in (ie, al):
        ws.column_dimensions["A"].width = 72
        ws.column_dimensions["B"].width = 10
        ws.column_dimensions["C"].width = 22
    nt.column_dimensions["A"].width = 10
    nt.column_dimensions["B"].width = 72
    nt.column_dimensions["C"].width = 22
