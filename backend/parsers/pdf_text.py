"""
Text-line parser for bank statement PDFs.

Each transaction starts with a date and ends with its amount columns. Money in or out is
decided, best first, by:

1. Column positions. pdfplumber gives each word's x position. When the statement has a
   header line (Debit / Credit / Balance, or Amount / Balance), every amount is placed in
   the column it sits under.
2. The amount columns read from the right: the running balance (if the statement has one),
   then one or two amount columns. Direction then comes from separate columns, a CR/DR
   marker, a sign, or the narration wording.

Whatever the method, a row whose debit/credit does not fit the running balance but fits it
the other way round is swapped: the balance chain is the most reliable signal there is.

Layouts this generic reader cannot follow (balance printed first, no balance and no sign)
have their own readers in bank_formats.py, which are tried first.
"""
import re
import statistics
from collections import Counter
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pdfplumber

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
MONTHS["sept"] = 9

# Patterns are tried at the start of a line. Group order is given by the tag.
DATE_PATTERNS = [
    (re.compile(r"^(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})(?![\d])"), "ymd"),
    (re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})(?![\d/.:-])"), "dmy"),
    (re.compile(r"^(\d{1,2})[\s/-]?([A-Za-z]{3,9})\.?[\s/,-]*(\d{4}|\d{2})(?![\d])"), "d_mon_y"),
    (re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})(?![\d])"), "mon_d_y"),
]

# One amount token: 1,234.50 / 1,23,456.78 (Indian) / 1'234.50 or 1’234.50 (Swiss) / 1234.5 /
# 25 / (12.00) / 5,000CR / -. Leading currency symbols are removed first (see _clean_token).
_NUM = (r"(?:\d{1,3}(?:,\d{2})*(?:,\d{3})+|\d{1,3}(?:['’]\d{3})+|\d{1,9})(?:\.\d{1,3})?|\.\d{1,3}")
AMOUNT_RE = re.compile(
    rf"^(?:[-+]?(?:{_NUM})(?:CR|DR)?|\((?:{_NUM})\)(?:CR|DR)?|-)$",
    re.IGNORECASE,
)
HAS_DECIMALS = re.compile(r"\.\d{1,3}(?:CR|DR|\))?$", re.IGNORECASE)
CURRENCY_PREFIX = re.compile(r"^(?:₹|rs\.?|inr|aed|usd|aud|a\$|us\$|\$|€|£)", re.IGNORECASE)
OPENING_LABELS = re.compile(r"(opening balance|brought forward|balance b/?f)", re.IGNORECASE)
MAX_AMOUNT_COLUMNS = 3  # debit, credit, balance
MAX_CONTINUATION_LINES = 4

# Narration wording that tells the direction when nothing else does
CREDIT_WORDS = re.compile(r"^(by\b|cr\b)|\b(credit(ed)?|deposit|salary|refund|reversal|interest (cr|credit)|"
                          r"neft cr|imps cr|upi cr|received|cash dep|transfer from|from)\b", re.IGNORECASE)
DEBIT_WORDS = re.compile(r"^(to\b|dr\b)|\b(debit(ed)?|withdrawal|atm|purchase|pos\b|neft dr|imps dr|upi dr|"
                         r"emi|charges?|fees?|paid|transfer to|payment)\b", re.IGNORECASE)

# Header words for the column-position method
HEADER_WORDS = {
    "debit": re.compile(r"^(debit|debits|withdrawals?|withdrawl|dr\.?|payments?|out)$", re.IGNORECASE),
    "credit": re.compile(r"^(credit|credits|deposits?|cr\.?|received|receipts?|in)$", re.IGNORECASE),
    "amount": re.compile(r"^(amount|amt\.?)$", re.IGNORECASE),
    "balance": re.compile(r"^(balance|bal\.?)$", re.IGNORECASE),
}
HEADER_SUFFIX = re.compile(r"^(amount|amt\.?|\(-\)|\(\+\)|\(\w{3}\))$", re.IGNORECASE)

# Lines that end a narration: page furniture, repeated headers, legal text
FOOTER = re.compile(r"\b(page|statement|generated|creation date|contract|information|please|total|closing|"
                    r"opening|balance|iban|currency|dear|branch|p\.?o\.? ?box|regulated|customer service|"
                    r"disclaimer|liability|issued)\b|^date\b|^\(?\w{3}\)?$", re.IGNORECASE)

# A table header that names the currency of the rows below it, e.g. "Balance (AED)"
SECTION_CCY = re.compile(r"\((AED|USD|GBP|EUR|INR|AUD|JOD|SAR|QAR|CHF|KWD|BHD|OMR|CAD|SGD)\)")


def _year(text: str) -> int:
    y = int(text)
    if len(text) == 2:
        y += 2000 if y < 70 else 1900
    return y


def _clean_token(tok: str) -> str:
    return CURRENCY_PREFIX.sub("", tok.strip())


def parse_amount(token: str) -> Optional[float]:
    """'-1,234.50' -> -1234.5, '(12.00)' -> -12, '5,000CR' -> 5000, "1’234.5" -> 1234.5, '-' -> 0."""
    text = _clean_token(token).upper()
    if text == "-":
        return 0.0
    negative = text.startswith("-") or (text.startswith("(") and ")" in text) or text.endswith("DR")
    digits = re.sub(r"[^0-9.]", "", text)
    if not digits or digits == ".":
        return None
    try:
        value = float(digits)
    except ValueError:
        return None
    return -value if negative else value


def is_amount(token: str) -> bool:
    return bool(AMOUNT_RE.match(_clean_token(token)))


def is_strong_amount(token: str) -> bool:
    """An amount that cannot be a reference number: decimals, a sign, brackets, CR/DR or grouping."""
    t = _clean_token(token)
    if not AMOUNT_RE.match(t):
        return False
    return t == "-" or bool(HAS_DECIMALS.search(t)) or bool(re.search(r"^[-+(]|[,'’]|CR$|DR$", t, re.I))


def parse_date(text: str, dayfirst: bool) -> Optional[Tuple[str, str]]:
    """Return (ISO date, remaining text) if the text starts with a date."""
    for pattern, order in DATE_PATTERNS:
        m = pattern.match(text)
        if not m:
            continue
        try:
            if order == "ymd":
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            elif order == "dmy":
                a, b, y = int(m.group(1)), int(m.group(2)), _year(m.group(3))
                d, mo = (a, b) if dayfirst else (b, a)
            elif order == "d_mon_y":
                mo = MONTHS.get(m.group(2).lower()[:4]) or MONTHS.get(m.group(2).lower()[:3])
                if not mo:
                    continue
                d, y = int(m.group(1)), _year(m.group(3))
            else:  # mon_d_y
                mo = MONTHS.get(m.group(1).lower()[:4]) or MONTHS.get(m.group(1).lower()[:3])
                if not mo:
                    continue
                d, y = int(m.group(2)), int(m.group(3))
            iso = date(y, mo, d).isoformat()
        except ValueError:
            return None
        return iso, text[m.end():]
    return None


def _merge_markers(tokens: List[str], xs: Optional[List[Optional[float]]] = None):
    """Join a separate 'Cr' / 'Dr' token to the amount before it: '5,000.00 Cr' -> '5,000.00CR'."""
    out, out_x = [], []
    for k, tok in enumerate(tokens):
        if tok.upper().strip(".()") in ("CR", "DR") and out and is_amount(out[-1]) and out[-1] != "-":
            out[-1] = out[-1] + tok.upper().strip(".()")
            continue
        out.append(tok)
        out_x.append(xs[k] if xs else None)
    return (out, out_x) if xs is not None else out


def find_opening_balance(lines: List[str]) -> Optional[float]:
    """Opening balance printed on the statement: same line, or the first amount on the next lines."""
    for i, line in enumerate(lines):
        label = OPENING_LABELS.search(line)
        if not label:
            continue
        candidates = [line[label.end():]] + lines[i + 1:i + 4]
        for candidate in candidates:
            for tok in _merge_markers(candidate.split()):
                if is_strong_amount(tok) and tok != "-":
                    value = parse_amount(tok)
                    if value is not None:
                        return value
    return None


# ---- column positions -------------------------------------------------------

def find_header_columns(tokens: Sequence[str], xs: Sequence[Optional[float]]) -> Optional[Dict[str, float]]:
    """x centre of the debit / credit / amount / balance headers if this line is a table header."""
    if not xs or xs[0] is None or len(tokens) > 16:
        return None
    if any(is_strong_amount(t) for t in tokens):
        return None  # a summary line with figures, not a header
    cols: Dict[str, float] = {}
    for k, (tok, x) in enumerate(zip(tokens, xs)):
        word = tok.strip(":")
        for name, rx in HEADER_WORDS.items():
            if name not in cols and rx.match(word):
                # 'Debit amount': the column is centred under both words
                if name != "amount" and k + 1 < len(tokens) and HEADER_SUFFIX.match(tokens[k + 1]):
                    x = (x + xs[k + 1]) / 2
                cols[name] = x
                break
    if ("debit" in cols and "credit" in cols) or ("amount" in cols and "balance" in cols):
        cols.pop("amount", None) if "debit" in cols and "credit" in cols else None
        return cols
    return None


def _place(columns: List[str], col_x: List[float], header: Dict[str, float]) -> Dict[str, str]:
    """Assign each amount token to a header column."""
    names = sorted(header, key=header.get)
    if len(columns) == len(names):
        return dict(zip(names, columns))  # one token per column, left to right
    placed: Dict[str, str] = {}
    pairs = list(zip(columns, col_x))
    if "balance" in header and len(pairs) >= 2:
        placed["balance"] = pairs[-1][0]  # the rightmost amount is the running balance
        pairs = pairs[:-1]
    others = {k: v for k, v in header.items() if k not in placed}
    for tok, x in pairs:
        free = {k: v for k, v in others.items() if k not in placed} or others
        placed.setdefault(min(free, key=lambda k: abs(free[k] - x)), tok)
    return placed


# ---- rows ---------------------------------------------------------------------

def _amount_columns(tokens: List[str], limit: int) -> int:
    """
    How many trailing tokens are amounts (up to `limit`). The last one must be a strong amount,
    unless the line has the statement's full set of amount columns (e.g. '100 100' on a
    statement whose amounts and balances are whole numbers).
    """
    n = 0
    for tok in reversed(tokens):
        if n >= limit or not is_amount(tok):
            break
        n += 1
    if not n or (not is_strong_amount(tokens[-1]) and not (limit >= 2 and n == limit)):
        return 0
    return n


SERIAL = re.compile(r"^\d{1,5}[.)]?\s+(?=\d)")  # '12. 17-NOV-26 ...': a row number before the date


def _tokens_after_dates(line: str, dayfirst: bool, xs: Optional[List[float]]):
    parsed = parse_date(line, dayfirst)
    if parsed is None:
        serial = SERIAL.match(line)
        if not serial:
            return None
        parsed = parse_date(line[serial.end():], dayfirst)
        if parsed is None:
            return None
    iso, rest = parsed
    second = parse_date(rest.strip(), dayfirst)  # a value date may follow the first date
    if second is not None:
        rest = second[1]
    tokens = rest.split()
    tx = xs[len(xs) - len(tokens):] if xs else None
    if tx is not None:
        tokens, tx = _merge_markers(tokens, tx)
    else:
        tokens = _merge_markers(tokens)
    return iso, tokens, tx


def _raw_rows(lines: List[str], dayfirst: bool,
              positions: Optional[List[List[float]]] = None) -> List[Dict[str, Any]]:
    # How many amount columns a transaction line has (balance, debit, credit), from the lines
    # whose trailing amounts are unambiguous. Reference numbers in narrations are then not
    # mistaken for money, while whole amounts such as '25' are still read.
    strong_counts = []
    header_width = 0
    for n, raw in enumerate(lines):
        xs = positions[n] if positions and len(positions[n]) == len(raw.split()) else None
        if xs and not parse_date(raw.strip(), dayfirst):
            found = find_header_columns(raw.split(), xs)
            if found:
                header_width = max(header_width, min(len(found), MAX_AMOUNT_COLUMNS))
        got = _tokens_after_dates(raw.strip(), dayfirst, xs)
        if got:
            c = 0
            for tok in reversed(got[1]):
                if c >= MAX_AMOUNT_COLUMNS or not is_strong_amount(tok):
                    break
                c += 1
            if c:
                strong_counts.append(c)
    if not strong_counts:
        return []
    # The widest layout seen on at least a fifth of the lines (rows with a whole-number amount
    # such as '25' look one column narrower), or the table header's column count.
    counts = Counter(strong_counts)
    width = max(k for k in counts if counts[k] >= len(strong_counts) / 5)
    width = max(width, header_width)

    rows: List[Dict[str, Any]] = []
    header: Optional[Dict[str, float]] = None
    continuing = False
    for n, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line:
            continue
        tokens_all = line.split()
        xs_all = positions[n] if positions and len(positions[n]) == len(tokens_all) else None

        got = _tokens_after_dates(line, dayfirst, xs_all)
        if got is None:
            found = find_header_columns(tokens_all, xs_all or [])
            if found:
                header = found
                continuing = False
                continue
            if FOOTER.search(line) or is_amount(line):
                continuing = False
                continue
            if rows and continuing and len(line) <= 90 and rows[-1]["extra"] < MAX_CONTINUATION_LINES:
                rows[-1]["description"] = (rows[-1]["description"] + " " + line).strip()
                rows[-1]["extra"] += 1
            continue

        iso, tokens, xs = got
        k = _amount_columns(tokens, width)
        if not k:
            continuing = False
            continue  # a dated line without an amount (a page header or footer)
        columns = tokens[len(tokens) - k:]
        col_x = xs[len(xs) - k:] if xs else [None] * k
        placed = _place(columns, col_x, header) if header and all(x is not None for x in col_x) else None
        rows.append({
            "date": iso,
            "description": " ".join(t for t in tokens[:len(tokens) - k] if t != "-"),
            "columns": columns,
            "placed": placed,
            "extra": 0,
        })
        continuing = True
    return rows


def _direction_hint(token: str, description: str) -> Optional[str]:
    """'credit' or 'debit' from a sign, a CR/DR marker or the narration wording, else None."""
    t = _clean_token(token).upper()
    if t.endswith("CR"):
        return "credit"
    if t.endswith("DR") or t.startswith("-") or t.startswith("("):
        return "debit"
    if t.startswith("+"):
        return "credit"
    if DEBIT_WORDS.search(description):
        return "debit"
    if CREDIT_WORDS.search(description):
        return "credit"
    return None


def _split(amount_token: str, description: str, default: str = "credit") -> Tuple[float, float]:
    size = abs(parse_amount(amount_token) or 0.0)
    hint = _direction_hint(amount_token, description) or default
    return (size, 0.0) if hint == "debit" else (0.0, size)


def parse_statement_lines(lines: List[str], dayfirst: bool = True,
                          positions: Optional[List[List[float]]] = None
                          ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Return standard rows (date, description, debit, credit, balance) in date order, plus info.
    `positions` (optional) holds the x centre of each whitespace-separated token of each line.
    """
    rows = _raw_rows(lines, dayfirst, positions)
    info: Dict[str, Any] = {"rows_found": len(rows), "reversed": False, "balance_column": False,
                            "opening_balance": None, "chain_breaks": 0, "swapped": 0,
                            "column_positions": False}
    if not rows:
        return [], info

    info["column_positions"] = sum(1 for r in rows if r["placed"]) > len(rows) / 2
    if info["column_positions"]:
        info["balance_column"] = sum(1 for r in rows if r["placed"] and "balance" in r["placed"]) > len(rows) / 2
    else:
        info["balance_column"] = sum(1 for r in rows if len(r["columns"]) >= 2) > len(rows) / 2

    # Put rows in date order. Some statements list the newest first.
    if rows[0]["date"] > rows[-1]["date"]:
        rows.reverse()
        info["reversed"] = True

    opening = find_opening_balance(lines)
    info["opening_balance"] = opening

    out: List[Dict[str, Any]] = []
    prev_balance = opening
    for r in rows:
        cols, desc = r["columns"], r["description"]
        debit = credit = balance = 0.0
        has_balance = False

        p = r["placed"] if info["column_positions"] else None
        if p:
            if "debit" in p:
                debit = abs(parse_amount(p["debit"]) or 0.0)
            if "credit" in p:
                credit = abs(parse_amount(p["credit"]) or 0.0)
            if "amount" in p:
                debit, credit = _split(p["amount"], desc)
            if "balance" in p:
                balance, has_balance = parse_amount(p["balance"]) or 0.0, True
        elif info["balance_column"] and len(cols) >= 2:
            balance, has_balance = parse_amount(cols[-1]) or 0.0, True
            slots = cols[:-1]
            if len(slots) >= 2:
                debit = abs(parse_amount(slots[-2]) or 0.0)
                credit = abs(parse_amount(slots[-1]) or 0.0)
            else:
                debit, credit = _split(slots[0], desc)
        elif info["balance_column"]:
            continue  # a stray line with a single number in a statement with balances
        else:
            debit, credit = _split(cols[-1], desc)

        # The running balance decides: swap when the other direction is the one that fits
        if has_balance and prev_balance is not None:
            if abs(prev_balance - debit + credit - balance) > 0.01:
                if abs(prev_balance + debit - credit - balance) <= 0.01:
                    debit, credit = credit, debit
                    info["swapped"] += 1
                else:
                    info["chain_breaks"] += 1
        if has_balance:
            prev_balance = balance

        out.append({"date": r["date"], "description": desc, "debit": round(debit, 2),
                    "credit": round(credit, 2), "balance": round(balance, 2)})

    if info["balance_column"] and out:
        first = out[0]
        info["opening_balance"] = round(first["balance"] - first["credit"] + first["debit"], 2)

    # No balance column: rebuild running balances from a printed balance on a date
    # (e.g. "Balance on 17/10/2026 878.46"), backwards before that anchor and forwards after it.
    if not info["balance_column"]:
        anchor = find_anchor_balance(lines, dayfirst)
        if anchor:
            info["anchor"] = {"date": anchor[0], "balance": anchor[1]}
            cut = max((k for k, row in enumerate(out) if row["date"] <= anchor[0]), default=-1)
            running = anchor[1]
            for row in reversed(out[:cut + 1]):
                row["balance"] = round(running, 2)
                running -= row["credit"] - row["debit"]
            opening_rebuilt = running
            running = anchor[1]
            for row in out[cut + 1:]:
                running += row["credit"] - row["debit"]
                row["balance"] = round(running, 2)
            info["balance_column"] = True
            info["balance_rebuilt"] = True
            info["opening_balance"] = round(opening_rebuilt, 2)
    return out, info


def find_anchor_balance(lines: List[str], dayfirst: bool) -> Optional[Tuple[str, float]]:
    pattern = re.compile(r"Balance (?:on|as on|as at|as of) (\S+(?: \S+ \d{4})?)\s+(-?[\d,]+\.\d{2})",
                         re.IGNORECASE)
    for line in lines:
        m = pattern.search(line)
        if m:
            parsed = parse_date(m.group(1), dayfirst)
            value = parse_amount(m.group(2))
            if parsed and value is not None:
                return parsed[0], value
    return None


# Account number: the value after an "Account No." label (digits with spaces, / or -), on the
# same line or the next two, else an IBAN.
ACCOUNT_LABEL = re.compile(r"\b(account|a/c)\s*(number|no\.?|#)\s*[:.]?\s*", re.IGNORECASE)
ACCOUNT_VALUE = re.compile(r"([0-9][0-9 /\-–.]{4,}[0-9])")
IBAN = re.compile(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,8}(?: ?[A-Z0-9]{1,4})?)\b")


def find_account_number(lines: List[str]) -> Optional[str]:
    for i, line in enumerate(lines[:80]):
        m = ACCOUNT_LABEL.search(line)
        if not m:
            continue
        for candidate in [line[m.end():]] + lines[i + 1:i + 3]:
            v = ACCOUNT_VALUE.match(candidate.strip())
            if v and sum(ch.isdigit() for ch in v.group(1)) >= 6:
                return re.sub(r"[^0-9]", "", v.group(1))
    for line in lines[:80]:
        m = IBAN.search(line)
        if m and sum(ch.isdigit() for ch in m.group(1)) >= 10:
            return m.group(1).replace(" ", "")
    return None


# Account holder's name, so transfers to and from the holder count as own-account transfers
_NAME = r"([A-Za-z][A-Za-z'’.\- ]{4,60}?)"
HOLDER_PATTERNS = [
    re.compile(rf"\baccount name(?:\(s\))?\s*[:\-]?\s*{_NAME}\s*(?:$|\d|account|current|savings)", re.I),
    # 'Mr ADAM SMITH', 'Dr. JANE DOE' (a bare 'DR' is also 'debit', so Dr needs the dot)
    re.compile(rf"^(?:MR|MRS|MS|MISS|M/S)\.?\s+{_NAME}\s*$", re.I),
    re.compile(rf"^DR\.\s+{_NAME}\s*$", re.I),
    re.compile(rf"^Dear\s+{_NAME},", re.I),
]
# Words that never appear in a person's name: table headers, banks, companies, addresses
NOT_A_NAME = re.compile(
    r"\b(bank|statement|account|branch|limited|ltd|llc|pty|inc|plc|corporate|company|services|group|"
    r"street|road|unit|flat|box|building|floor|amount|balance|date|description|transaction|debit|credit|"
    r"currency|period|summary|customer|number|page|type|total|opening|closing|details|savings|current)\b",
    re.I)
# A customer name printed on its own near the top: 2-5 words of letters, e.g. 'Jane Marie Doe'
TOP_NAME = re.compile(r"^[A-Za-z][A-Za-z'’.\-]*(?: [A-Za-z][A-Za-z'’.\-]*){1,4}$")


def find_holder_names(lines: List[str]) -> List[str]:
    names: List[str] = []
    top = [l.strip() for l in lines[:8] if l.strip()]
    for text in top[:6]:
        if TOP_NAME.match(text) and not NOT_A_NAME.search(text) and text.split()[0][0].isupper():
            names.append(text)
            break
    for i, line in enumerate(lines[:80]):
        text = line.strip()
        for rx in HOLDER_PATTERNS:
            m = rx.search(text)
            if m:
                names.append(m.group(1))
        if re.search(r"\baccount holder\b", text, re.I) and i + 1 < len(lines):
            m = re.match(r"^([A-Za-z][A-Za-z'’.\- ]{4,60}?)\s+(?:\S*\d|$)", lines[i + 1].strip())
            if m:
                names.append(m.group(1))
    out = []
    for n in names:
        n = re.sub(r"\s+", " ", n).strip(" .-")
        if len(n.split()) >= 2 and not NOT_A_NAME.search(n) and n.lower() not in (x.lower() for x in out):
            out.append(n)
    return out


# ---- page reading ---------------------------------------------------------------

def page_lines(page) -> Tuple[List[str], List[List[float]]]:
    """
    Lines of a page with the x centre of each word. Oversized characters (diagonal
    watermarks such as 'This is not an official statement') are dropped first.
    """
    chars = page.chars
    if chars:
        med = statistics.median(c["size"] for c in chars)
        page = page.filter(lambda o: o.get("object_type") != "char" or o["size"] <= med * 1.8)
    words = page.extract_words(keep_blank_chars=False, use_text_flow=False, x_tolerance=1.5, y_tolerance=3)
    words.sort(key=lambda w: (round(w["top"]), w["x0"]))
    grouped: List[List[dict]] = []
    for w in words:
        if grouped and abs(grouped[-1][0]["top"] - w["top"]) <= 3:
            grouped[-1].append(w)
        else:
            grouped.append([w])
    texts, xs = [], []
    for ln in grouped:
        ln.sort(key=lambda w: w["x0"])
        toks, pos = [], []
        for w in ln:
            for part in w["text"].split():
                toks.append(part)
                pos.append((w["x0"] + w["x1"]) / 2)
        texts.append(" ".join(toks))
        xs.append(pos)
    return texts, xs


_page_lines = page_lines  # older name


def split_sections(lines: List[str], positions: List[List[float]]):
    """
    One PDF can hold several accounts in different currencies (e.g. Wio: AED, USD, GBP).
    Split where a table header names a different currency: '... Balance (USD)'.
    Returns [(currency or None, lines, positions)].
    """
    sections = [[None, [], []]]
    for line, pos in zip(lines, positions):
        m = SECTION_CCY.search(line)
        if m and not any(is_strong_amount(t) for t in line.split()):
            ccy = m.group(1)
            if sections[-1][0] is None:
                sections[-1][0] = ccy
            elif sections[-1][0] != ccy:
                sections.append([ccy, [], []])
        sections[-1][1].append(line)
        sections[-1][2].append(pos)
    return [tuple(s) for s in sections]


def parse_pdf_text(file_path: str, dayfirst: bool = True) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    from backend.parsers import bank_formats

    lines: List[str] = []
    positions: List[List[float]] = []
    with pdfplumber.open(file_path) as pdf:
        for page in pdf.pages:
            t, x = page_lines(page)
            lines.extend(t)
            positions.extend(x)
    account = find_account_number(lines)
    holders = find_holder_names(lines)

    special = bank_formats.parse_special(lines, positions, dayfirst)
    if special is not None:
        rows, info = special
        info["account_number"] = info.get("account_number") or account
        info["holders"] = holders
        return rows, info

    sections = split_sections(lines, positions)
    currencies = {s[0] for s in sections if s[0]}
    if len(currencies) > 1:
        rows_all: List[Dict[str, Any]] = []
        info: Dict[str, Any] = {"sections": []}
        for ccy, s_lines, s_pos in sections:
            rows, s_info = parse_statement_lines(s_lines, dayfirst, s_pos)
            for r in rows:
                r["currency"] = ccy
            rows_all.extend(rows)
            info["sections"].append({"currency": ccy, "rows": len(rows),
                                     "opening_balance": s_info.get("opening_balance"),
                                     "chain_breaks": s_info.get("chain_breaks")})
        info["rows_found"] = len(rows_all)
        info["account_number"] = account
        info["holders"] = holders
        return rows_all, info

    rows, info = parse_statement_lines(lines, dayfirst, positions)
    info["account_number"] = account
    info["holders"] = holders
    return rows, info
