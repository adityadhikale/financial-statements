import logging
import re
from typing import Optional

import pandas as pd
import pdfplumber

logger = logging.getLogger(__name__)

# (ISO code, regex). The count of matches decides the winner.
CURRENCY_PATTERNS = [
    ("INR", r"\bINR\b|₹|\bRs\.?(?=\s|\d)|\bRupees?\b"),
    ("AED", r"\bAED\b|\bDhs?\.?(?=\s|\d)|\bDirhams?\b"),
    ("USD", r"\bUSD\b|\bUS\$|US Dollars?"),
    ("AUD", r"\bAUD\b|\bA\$|Australian Dollars?"),
    ("JOD", r"\bJOD\b|\bJD\b|Jordanian Dinars?"),
    ("SAR", r"\bSAR\b|\bSR\b|Saudi Riyals?"),
    ("QAR", r"\bQAR\b|Qatari Riyals?"),
    ("KWD", r"\bKWD\b|Kuwaiti Dinars?"),
    ("BHD", r"\bBHD\b|Bahraini Dinars?"),
    ("OMR", r"\bOMR\b|Omani Rials?"),
    ("CHF", r"\bCHF\b|Swiss Francs?"),
    ("EUR", r"\bEUR\b|€|\bEuros?\b"),
    ("GBP", r"\bGBP\b|£|Pounds? Sterling"),
]
NAMES = {"jordanian dinar": "JOD", "us dollar": "USD", "u.s. dollar": "USD", "uae dirham": "AED",
         "dirham": "AED", "australian dollar": "AUD", "indian rupee": "INR", "rupee": "INR",
         "saudi riyal": "SAR", "qatari riyal": "QAR", "kuwaiti dinar": "KWD", "swiss franc": "CHF",
         "euro": "EUR", "pound sterling": "GBP", "british pound": "GBP"}
KNOWN = {code for code, _ in CURRENCY_PATTERNS}
CURRENCY_LABEL = re.compile(r"\bcurrency\s*[:\-]?\s*([A-Za-z][A-Za-z .]{2,30})", re.IGNORECASE)

HEADER_LABEL = re.compile(r"account|currency|balance|statement|opening|closing", re.IGNORECASE)


AUSTRALIAN = re.compile(r"\bAustralia\b|\bBSB\b|\bNSW\b|\bCommonwealth Bank\b|\bNetBank\b")


def _count_codes(text: str, australian: bool = False) -> dict:
    counts = {}
    for code, pattern in CURRENCY_PATTERNS:
        hits = len(re.findall(pattern, text, flags=re.IGNORECASE))
        if hits:
            counts[code] = hits
    # A bare "$" is US dollars unless the statement is Australian
    dollars = len(re.findall(r"(?<![A-Z])\$", text))
    if dollars:
        code = "AUD" if australian else "USD"
        counts[code] = counts.get(code, 0) + dollars
    return counts


def _labelled(text: str) -> Optional[str]:
    """'Currency: USD' or 'Currency: Jordanian Dinar' in the statement header."""
    for m in CURRENCY_LABEL.finditer(text[:6000]):
        value = m.group(1).strip()
        code = value[:3].upper()
        if code in KNOWN and (len(value) == 3 or not value[3].isalpha()):
            return code
        low = value.lower()
        for name, iso in NAMES.items():
            if low.startswith(name):
                return iso
    return None


def detect_currency_from_text(text: str) -> Optional[str]:
    """
    A 'Currency:' label wins. Otherwise the statement's own header lines ("Account Number:
    ... AED", "Opening Balance: ... AED"); transaction text can mention other currencies, so
    the whole text is only the fallback.
    """
    labelled = _labelled(text)
    if labelled:
        return labelled
    lines = text.splitlines()
    header = "\n".join(l for l in lines[:40] if HEADER_LABEL.search(l))
    australian = bool(AUSTRALIAN.search(text))
    counts = _count_codes(header, australian) or _count_codes(text, australian)
    if not counts:
        return None
    return max(counts, key=counts.get)


def extract_text(file_path: str) -> str:
    """Raw text of the file, used only for currency detection."""
    ext = file_path.lower().rsplit(".", 1)[-1]
    try:
        if ext == "csv":
            with open(file_path, encoding="utf-8", errors="ignore") as f:
                return f.read()
        if ext in ("xls", "xlsx"):
            return pd.read_excel(file_path, header=None).to_string()
        if ext == "pdf":
            with pdfplumber.open(file_path) as pdf:
                return "\n".join((p.extract_text() or "") for p in pdf.pages[:2])
    except Exception as e:
        logger.warning(f"Currency detection could not read text: {e}")
    return ""


def detect_currency(file_path: str) -> Optional[str]:
    return detect_currency_from_text(extract_text(file_path))
