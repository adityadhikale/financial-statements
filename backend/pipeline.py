"""
The whole statement-to-report pipeline in one place, used by the API (backend/main.py),
the batch command (run.py) and, through the API, the Streamlit UI.

    read_statement()   one file -> normalized transactions (+ how it was read, warnings)
    build_report()     accounts -> consolidated figures + Excel workbook bytes
    save_report()      workbook bytes -> output/Financial_Statements_<date>_<time>.xlsx
"""
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from backend.categorization.engine import CategorizationEngine
from backend.consolidation import clean_account_name, consolidate
from backend.currency import detect_currency
from backend.normalization.cleaner import TransactionNormalizer
from backend.parsers.statement_parser import StatementParser
from backend.reports.excel import build_workbook

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INPUT_DIR = os.path.join(PROJECT_ROOT, "input")
OUTPUT_DIR = os.path.join(PROJECT_ROOT, "output")
STATEMENT_EXTENSIONS = (".pdf", ".csv", ".xlsx", ".xls")
OPENING_FILE = "opening_balances.json"
FX_FILE = "fx_rates.json"


def to_plain_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Make rows JSON-safe: NaN and other missing values become None, numpy types become Python types."""
    out = []
    for row in rows:
        clean = {}
        for key, value in row.items():
            if hasattr(value, "item"):  # numpy scalar
                value = value.item()
            try:
                if value is not None and pd.isna(value):
                    value = None
            except (TypeError, ValueError):
                pass
            if isinstance(value, (pd.Timestamp, datetime)):
                value = value.isoformat()
            clean[str(key)] = value
        out.append(clean)
    return out


def read_statement(file_location: str, filename: Optional[str] = None, dayfirst: bool = True) -> Dict[str, Any]:
    """
    Parse and normalize one statement file.

    A file can hold several accounts in different currencies (e.g. one Wio PDF with AED, USD
    and GBP). `sections` then has one entry per currency; `transactions` is all of them.
    """
    filename = filename or os.path.basename(file_location)
    parser = StatementParser(file_location, dayfirst=dayfirst)
    raw_data = to_plain_rows(parser.parse())
    info = parser.info or {}
    try:
        detected = info.get("currency") or detect_currency(file_location)
    except Exception:
        detected = None

    groups: Dict[Optional[str], List[Dict[str, Any]]] = {}
    for row in raw_data:
        ccy = row.get("currency") if isinstance(row.get("currency"), str) and len(row["currency"]) == 3 else None
        groups.setdefault(ccy, []).append({k: v for k, v in row.items() if k != "currency"}
                                          if ccy else row)
    sections = []
    normalizer = TransactionNormalizer(dayfirst=dayfirst)
    for ccy, rows in groups.items():
        norm = TransactionNormalizer(dayfirst=dayfirst)
        normalized = norm.normalize(rows)
        normalizer = norm if not sections else normalizer
        name = clean_account_name(filename)
        sections.append({
            "currency": ccy or detected,
            "name": f"{name} {ccy}" if ccy and len(groups) > 1 else name,
            "transactions": normalized,
            "warnings": norm.warnings,
            "missing": norm.missing,
        })
    sections = [s for s in sections if s["transactions"] or s["missing"]] or sections
    all_rows = [t for s in sections for t in s["transactions"]]
    # A PDF whose text has no dated transaction lines, where only a summary table was found
    # (e.g. a month with no activity), has no transactions; it is not a column problem.
    no_transactions = not all_rows and info.get("method") == "table" and not info.get("rows_found")
    return {
        "filename": filename,
        "suggested_name": clean_account_name(filename),
        "currency": sections[0]["currency"] if len(sections) == 1 else detected,
        "headers": normalizer.headers,
        "mapping": normalizer.mapping,
        "missing": [] if no_transactions else normalizer.missing,
        "no_transactions": no_transactions,
        "parser_info": to_plain_rows([info])[0],  # how the file was read
        "raw_rows": raw_data,  # kept by the UI so columns can be mapped without re-uploading
        "transactions": all_rows,
        "sections": sections,
        "count": len(all_rows),
        "warnings": [w for s in sections for w in s["warnings"]],
    }


def categorize(transactions: List[Dict[str, Any]], currency: str, method: str = "rules",
               profile: str = "individual", own_names: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    rows = [{**t, "currency": currency} for t in transactions]
    return CategorizationEngine(method=method, profile=profile,
                                own_names=own_names).categorize_transactions(rows)


def build_report(accounts: List[Dict[str, Any]], profile: str = "individual",
                 fx_rates: Optional[Dict[str, float]] = None, base: str = "INR",
                 opening_balances: Optional[Dict[str, Any]] = None,
                 with_balance_sheet: bool = False) -> Tuple[Dict[str, Any], bytes]:
    consolidated = consolidate(accounts, profile=profile, fx_rates=fx_rates, base=base,
                               opening_balances=opening_balances)
    return consolidated, build_workbook(consolidated, with_balance_sheet=with_balance_sheet)


def learn_from_workbook(path: str) -> Tuple[int, int]:
    """
    Read the 'Your category' column of a workbook's Payees sheet and remember those choices
    (see household.save_learned). Returns (rows saved for this job, merchants shared).
    """
    from openpyxl import load_workbook
    from backend.categorization import household

    ws = load_workbook(path, data_only=True)["Payees"]
    header_row = next(r for r in ws.iter_rows(min_row=1, max_row=10) if any(c.value == "Your category" for c in r))
    cols = {c.value: c.column - 1 for c in header_row}
    rows = []
    for r in ws.iter_rows(min_row=header_row[0].row + 1, values_only=True):
        category = r[cols["Your category"]]
        if category and r[cols["Payee Key"]]:
            rows.append({"counterparty_key": r[cols["Payee Key"]], "counterparty": r[cols["Payee"]] or "",
                         "kind": r[cols["Kind"]] or "", "category": str(category).strip()})
    return household.save_learned(rows)


def save_report(content: bytes, output_dir: str = OUTPUT_DIR, stamp: Optional[datetime] = None) -> str:
    os.makedirs(output_dir, exist_ok=True)
    stamp = stamp or datetime.now()
    path = os.path.join(output_dir, f"Financial_Statements_{stamp:%Y-%m-%d_%H%M%S}.xlsx")
    with open(path, "wb") as f:
        f.write(content)
    return path


def load_json(path: str) -> Optional[Dict[str, Any]]:
    """A JSON settings file from the input folder, or None when it is not there."""
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return {k: v for k, v in data.items() if not str(k).startswith("_")} if isinstance(data, dict) else None


def statement_files(input_dir: str = INPUT_DIR) -> List[str]:
    if not os.path.isdir(input_dir):
        return []
    return sorted(os.path.join(input_dir, n) for n in os.listdir(input_dir)
                  if n.lower().endswith(STATEMENT_EXTENSIONS) and not n.startswith(("~$", ".")))
