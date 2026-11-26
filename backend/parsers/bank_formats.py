"""
Readers for statement layouts the generic line reader (pdf_text.py) cannot follow.

  balance_first  The running balance is printed first, then the amount, each with a trailing
                 +/- sign, then a MM/DD date; the year sits on a line of its own
                 (e.g. Arab Bank Jordan):  "1,385.208+ 20.000- 01/04 CliQ Transfer 01/04"
  wise           Wise "Transaction history": no balance column and no sign; the amount is
                 under the 'Amount' header and the direction comes from the transaction kind.

Each reader looks for its own pattern and returns None when the file is not its layout.
"""
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

Rows = List[Dict[str, Any]]

# ---- balance first, signed amounts, MM/DD dates ---------------------------------

SIGN = r"[+\-–−]"
NUM3 = r"\d{1,3}(?:,\d{3})*\.\d{2,3}"
BALANCE_FIRST = re.compile(
    rf"^(?P<bal>{NUM3})\s?(?P<bs>{SIGN})\s+(?:(?P<amt>{NUM3})\s?(?P<as>{SIGN})\s+)?"
    rf"(?P<md>\d{{2}}/\d{{2}})\b\s*(?P<desc>.*?)(?:\s+(?P<vd>\d{{2}}/\d{{2}}))?$"
)
YEAR_LINE = re.compile(r"^(19|20)\d{2}$")
BF_FOOTER = re.compile(r"if there is any difference|statement of account|page no|for assistance|assistant|"
                       r"deposit insurance|^\d{3,}/\d+|^NEG$|-EA-|international bank account", re.IGNORECASE)


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def _signed(text: str, sign: str) -> float:
    return -_num(text) if sign in "-–−" else _num(text)


def parse_balance_first(lines: List[str]) -> Optional[Tuple[Rows, Dict[str, Any]]]:
    matches = sum(1 for l in lines if BALANCE_FIRST.match(l.strip()))
    if matches < 3:
        return None
    # Year: the first year line, or the statement date
    year = None
    for l in lines:
        if YEAR_LINE.match(l.strip()):
            year = int(l.strip())
            break
    if year is None:
        m = re.search(r"(20\d{2})", " ".join(lines[:10]))
        year = int(m.group(1)) if m else date.today().year

    rows: Rows = []
    opening = None
    last_month = None
    continuing = False
    for raw in lines:
        line = raw.strip()
        if YEAR_LINE.match(line):
            year = int(line)
            last_month = None
            continuing = False
            continue
        m = BALANCE_FIRST.match(line)
        if not m:
            if BF_FOOTER.search(line) or not line:
                continuing = False
            elif continuing and rows and len(rows[-1]["description"]) < 300:
                rows[-1]["description"] += " " + line
            continue
        month, day = int(m.group("md")[:2]), int(m.group("md")[3:])
        if last_month is not None and month < last_month:
            year += 1  # December -> January without a year line
        last_month = month
        balance = _signed(m.group("bal"), m.group("bs"))
        desc = m.group("desc").strip()
        if m.group("amt") is None:
            if re.search(r"b/?f|brought forward|opening", desc, re.IGNORECASE) and opening is None:
                opening = balance
            continuing = False
            continue
        amount = _signed(m.group("amt"), m.group("as"))
        try:
            iso = date(year, month, day).isoformat()
        except ValueError:
            continue
        rows.append({"date": iso, "description": desc, "debit": round(-amount, 3) if amount < 0 else 0.0,
                     "credit": round(amount, 3) if amount > 0 else 0.0, "balance": round(balance, 3)})
        continuing = True

    # Check the direction against the running balance
    prev, breaks = opening, 0
    for r in rows:
        if prev is not None and abs(prev - r["debit"] + r["credit"] - r["balance"]) > 0.001:
            if abs(prev + r["debit"] - r["credit"] - r["balance"]) <= 0.001:
                r["debit"], r["credit"] = r["credit"], r["debit"]
            else:
                breaks += 1
        prev = r["balance"]
    if rows and opening is None:
        opening = rows[0]["balance"] - rows[0]["credit"] + rows[0]["debit"]
    return rows, {"method_detail": "balance_first", "rows_found": len(rows), "opening_balance": opening,
                  "balance_column": True, "chain_breaks": breaks}


# ---- Wise transaction history -----------------------------------------------------

WISE_DATE = re.compile(r"^(\d{1,2} [A-Za-z]+ \d{4}) \| Transaction: (\S+)")
WISE_HEADER = re.compile(r"^[A-Za-z]+ \d{4} Fee Amount$")
WISE_CCY = re.compile(r"^Currency:\s*([A-Z]{3})\b")
WISE_CREDIT = re.compile(r"money added|\breceived\b|moved \| from|^from\b|\brefund|cashback|interest|"
                         r"\bdeposit|top ?up|added to", re.IGNORECASE)
AMOUNT_TOKEN = re.compile(r"^-?\d{1,3}(?:,\d{3})*(?:\.\d+)?$")


def _wise_credit(kind: str, desc: str, own: str, ccy: str) -> bool:
    """Money in? Wise prints no sign, so the transaction kind and wording decide."""
    d = desc.lower()
    if kind == "CARD_TRANSACTION":
        return bool(re.search(r"\b(refund\w*|cashback|reversal|reversed)\b", own, re.IGNORECASE))
    if kind == "BALANCE_TRANSACTION":  # conversion between this account's currencies
        return bool(re.search(rf"\bto {ccy.lower()}\b", d)) if ccy else False
    if re.match(r"^(sent|paid|moved \| to)\b", d):
        return False
    return bool(WISE_CREDIT.search(own))


def _wise_amounts(tokens: List[str], xs: List[float], ccy: str, split_x: float) -> Tuple[Optional[float], float]:
    """(amount, fee) in the account currency from one line: number tokens followed by the code."""
    amount, fee = None, 0.0
    for k in range(len(tokens) - 1):
        if tokens[k + 1] == ccy and AMOUNT_TOKEN.match(tokens[k]):
            value = float(tokens[k].replace(",", ""))
            if xs[k] >= split_x:
                if amount is None:
                    amount = value
            else:
                fee = value
    return amount, fee


def parse_wise(lines: List[str], positions: List[List[float]], dayfirst: bool) -> Optional[Tuple[Rows, Dict]]:
    if sum(1 for l in lines if WISE_DATE.match(l)) < 2:
        return None
    from backend.parsers.pdf_text import parse_date

    ccy = next((m.group(1) for l in lines for m in [WISE_CCY.match(l)] if m), None)
    split_x = 475.0  # between the Fee and Amount columns; refined from the header line
    rows: Rows = []
    pending: List[int] = []  # line indexes since the last transaction (its description)
    i = 0
    while i < len(lines):
        line, xs = lines[i], positions[i]
        if WISE_HEADER.match(line):
            toks = line.split()
            split_x = (xs[toks.index("Fee")] + xs[toks.index("Amount")]) / 2
            pending = []
            i += 1
            continue
        m = WISE_DATE.match(line)
        if not m:
            pending.append(i)
            i += 1
            continue
        block = [k for k in pending if "|" in lines[k]][-2:]  # the payee / description lines
        after = []
        if i + 1 < len(lines) and ("Category:" in lines[i + 1] or "|" not in lines[i + 1]) \
                and not WISE_DATE.match(lines[i + 1]) and not WISE_HEADER.match(lines[i + 1]):
            after = [i + 1]
        tokens = line.split()
        amount, fee = _wise_amounts(tokens, xs, ccy, split_x) if ccy else (None, 0.0)
        for k in block + after:
            if amount is None and ccy:
                a, f = _wise_amounts(lines[k].split(), positions[k], ccy, split_x)
                amount, fee = a, fee or f
        parsed = parse_date(m.group(1), dayfirst)
        if amount is not None and parsed:
            desc = " ".join(lines[k] for k in block)
            # A previous transaction's "... | Category: X |" can share a line with this payee
            desc = re.sub(r"^.*Category:[^|]*\|", "", desc)
            desc = re.sub(r"\s-?\d[\d,]*(?:\.\d+)? [A-Z]{3}\b", "", desc).strip(" |") or m.group(2)
            kind = m.group(2).split("-")[0]
            own = f"{desc} {line} " + " ".join(lines[k] for k in after)
            credit = _wise_credit(kind, desc, own, ccy or "")
            category = " ".join(lines[k] for k in after).replace("Category:", "")
            category = re.sub(r"\b\d+ / \d+\b", "", category).strip(" |")  # page numbers
            full = f"{desc} [{kind}{' ' + category if category else ''}]"
            if fee:
                full += f" fee {fee:g} {ccy}"
            rows.append({"date": parsed[0], "description": full, "debit": 0.0 if credit else amount,
                         "credit": amount if credit else 0.0, "balance": 0.0})
        pending = []
        i += 1 + len(after)
    rows.sort(key=lambda r: r["date"])
    return rows, {"method_detail": "wise", "rows_found": len(rows), "balance_column": False,
                  "currency": ccy, "opening_balance": None}


def parse_special(lines: List[str], positions: List[List[float]], dayfirst: bool):
    """The first special layout that recognises the statement, or None."""
    result = parse_balance_first(lines)
    if result is None:
        result = parse_wise(lines, positions, dayfirst)
    return result
