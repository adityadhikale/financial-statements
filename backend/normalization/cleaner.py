import re
from typing import List, Dict, Any, Optional

import numpy as np
import pandas as pd

# Standard field -> header names we recognise, compared after norm_header() (lowercase,
# punctuation removed). Exact names first, in order; then KEYWORDS as whole words.
COLUMN_NAMES = {
    'date': ['date', 'txn date', 'tran date', 'trans date', 'transaction date', 'posting date', 'post date',
             'book date', 'booking date', 'credit date', 'value date', 'value dt', 'txn dt'],
    'description': ['narration', 'description', 'particulars', 'transaction details', 'transaction remarks',
                    'bank label', 'remarks', 'details', 'transaction description', 'narrative', 'memo'],
    'debit': ['debit', 'dr', 'withdrawal', 'withdrawals', 'withdrawal amt', 'withdrawal amount', 'debit amount',
              'debit amt', 'money out', 'paid out', 'payments'],
    'credit': ['credit', 'cr', 'deposit', 'deposits', 'deposit amt', 'deposit amount', 'credit amount',
               'credit amt', 'money in', 'paid in', 'receipts', 'coupon usd'],
    'balance': ['balance', 'bal', 'closing balance', 'running balance', 'available balance', 'balance amt',
                'balance amount'],
    'amount': ['amount', 'txn amount', 'transaction amount', 'amt'],
    'indicator': ['dr cr', 'cr dr', 'type', 'txn type', 'debit credit', 'transaction type'],
}
KEYWORDS = {
    'date': ['date'],
    'description': ['narration', 'description', 'particulars', 'remarks', 'details'],
    'debit': ['debit', 'withdrawal', 'withdrawals'],
    'credit': ['credit', 'deposit', 'deposits'],
    'balance': ['balance'],
    'amount': ['amount'],
}
REQUIRED_FIELDS = ['date', 'description']  # plus one of: debit/credit, or amount
BALANCE_LINE = re.compile(r"^\s*(opening balance|closing balance|balance b/?f|balance c/?f|brought forward|"
                          r"carried forward|b/f|c/f)\b", re.IGNORECASE)


def norm_header(h: Any) -> str:
    """'Withdrawal Amt. (INR)' -> 'withdrawal amt inr'"""
    text = re.sub(r"[^a-z0-9]+", " ", str(h).lower())
    text = re.sub(r"\b(inr|aed|usd|eur|gbp|sar|rs)\b", " ", text)
    return re.sub(r"\s+", " ", text).strip()


ALL_HEADER_NAMES = {norm_header(n) for names in COLUMN_NAMES.values() for n in names}


def detect_mapping(headers: List[str]) -> Dict[str, str]:
    """Map standard field -> original header, using the recognised names."""
    normed = {}
    for h in headers:
        normed.setdefault(norm_header(h), h)
    mapping: Dict[str, str] = {}
    used = set()
    for std, names in COLUMN_NAMES.items():
        for name in names:
            key = norm_header(name)
            if key in normed and normed[key] not in used:
                mapping[std] = normed[key]
                used.add(normed[key])
                break
    # Headers such as 'Withdrawal Amount in Rupees' or 'Transaction Posted Date'
    for std, words in KEYWORDS.items():
        if std in mapping:
            continue
        for key, original in normed.items():
            if original in used:
                continue
            if any(re.search(rf"\b{w}\b", key) for w in words):
                mapping[std] = original
                used.add(original)
                break
    return mapping


def missing_fields(mapping: Dict[str, str]) -> List[str]:
    missing = [f for f in REQUIRED_FIELDS if f not in mapping]
    if 'debit' not in mapping and 'credit' not in mapping and 'amount' not in mapping:
        missing.append('debit or credit (or amount)')
    return missing


class TransactionNormalizer:
    def __init__(self, dayfirst: bool = True):
        # True for DD/MM/YYYY statements (India, UAE, UK, most of the world)
        self.dayfirst = dayfirst
        self.warnings: List[str] = []
        self.headers: List[str] = []
        self.mapping: Dict[str, str] = {}
        self.missing: List[str] = []

    def normalize(self, transactions: List[Dict[str, Any]],
                  column_map: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
        """
        column_map (optional) sets or overrides columns: {standard field: original header}.
        Returns [] and sets self.missing if required columns are still not found.
        """
        self.headers = [str(h) for h in transactions[0].keys()] if transactions else []
        self.mapping = detect_mapping(self.headers)
        if column_map:
            self.mapping.update({k: v for k, v in column_map.items() if v})
        self.missing = missing_fields(self.mapping)
        self.warnings = []
        if self.missing:
            self.warnings.append("Could not find these columns: " + ", ".join(self.missing)
                                 + ". Pick the matching columns below.")
            return []

        normalized_data = []
        seen = set()
        skipped = 0

        for txn in transactions:
            clean_txn = self._map_fields(txn)
            self._split_signed_amount(clean_txn)

            clean_txn['description'] = self._clean_description(clean_txn.get('description', ''))
            clean_txn['date'] = self._normalize_date(clean_txn.get('date'))
            debit = self._normalize_amount(clean_txn.get('debit'))
            credit = self._normalize_amount(clean_txn.get('credit'))
            balance = self._normalize_amount(clean_txn.get('balance'), keep_sign=True)

            # An unreadable amount usually means a repeated header or footer row
            if debit is None or credit is None or balance is None:
                skipped += 1
                continue

            # A row without a date is not a transaction. With text only, it is usually the
            # second line of the previous narration; with amounts, a total or summary line.
            if clean_txn['date'] is None:
                if not (debit or credit or balance) and clean_txn['description'] and normalized_data:
                    prev = normalized_data[-1]
                    prev['description'] = (prev['description'] + ' ' + clean_txn['description']).strip()
                else:
                    skipped += 1
                continue
            if not (debit or credit) or BALANCE_LINE.search(clean_txn['description']):
                # Opening/closing balance lines and blank rows are not movements. The opening
                # balance is worked out from the first real row (balance - credit + debit).
                skipped += 1
                continue

            clean_txn['debit'], clean_txn['credit'], clean_txn['balance'] = debit, credit, balance

            # Remove only true duplicates: same date, text, amounts AND running balance.
            # Two genuine identical payments on one day have different balances.
            key = (clean_txn['date'], clean_txn['description'], debit, credit, balance)
            if key in seen:
                skipped += 1
                continue
            seen.add(key)

            normalized_data.append(clean_txn)

        if skipped:
            self.warnings.append(f"{skipped} unreadable, blank, balance-only or duplicate rows were skipped.")
        # Some banks export newest first. Opening and closing balances need date order.
        if len(normalized_data) > 1 and normalized_data[0]['date'] > normalized_data[-1]['date']:
            normalized_data.reverse()
            self.warnings.append("Rows were listed newest first and have been put in date order.")
        self._check_order_and_balances(normalized_data)
        return normalized_data

    def _check_order_and_balances(self, rows: List[Dict[str, Any]]) -> None:
        """
        Rows are kept in the statement's own order: the running balance only works in that
        sequence. Sorting by date would break it when dates are written in mixed formats.
        """
        out_of_order = sum(
            1 for prev, cur in zip(rows, rows[1:])
            if prev['date'] and cur['date'] and cur['date'] < prev['date']
        )
        if out_of_order:
            self.warnings.append(f"{out_of_order} rows are dated earlier than the row before them. "
                                 "Check the date format setting.")

        breaks = 0
        if rows and any(r['balance'] for r in rows):
            for prev, cur in zip(rows, rows[1:]):
                expected = prev['balance'] - cur['debit'] + cur['credit']
                if abs(expected - cur['balance']) > 0.01:
                    breaks += 1
            if breaks:
                self.warnings.append(f"Running balance does not match the transactions at {breaks} "
                                     "points. Some rows may be missing or misread.")

    def _map_fields(self, row: Dict) -> Dict:
        """Copy the mapped columns of a row into the standard field names."""
        new_row = {}
        for standard_field, original_header in self.mapping.items():
            if original_header in row:
                new_row[standard_field] = row[original_header]
        return new_row

    def _split_signed_amount(self, clean: Dict) -> None:
        """
        Some banks give one signed 'amount' column (or amount + Dr/Cr indicator)
        instead of separate debit and credit columns. Split it into debit and credit.
        """
        if 'amount' not in clean or 'debit' in clean or 'credit' in clean:
            return
        value = self._normalize_amount(clean['amount'], keep_sign=True)
        if value is None:
            return
        indicator = str(clean.get('indicator', '') or '').lower().strip()
        if re.match(r'^(dr|d|debit|withdrawal|out)\b', indicator):
            clean['debit'], clean['credit'] = abs(value), 0.0
        elif re.match(r'^(cr|c|credit|deposit|in)\b', indicator):
            clean['debit'], clean['credit'] = 0.0, abs(value)
        elif value < 0:
            clean['debit'], clean['credit'] = abs(value), 0.0
        else:
            clean['debit'], clean['credit'] = 0.0, value

    def _clean_description(self, desc: str) -> str:
        if not isinstance(desc, str):
            return ""
        # Prefixes such as "UPI-" or "NEFT-" are kept: they tell the categorizer how money moved.
        desc = re.sub(r'\s+', ' ', desc).strip()
        return desc

    def _normalize_date(self, date_val) -> Optional[str]:
        if date_val is None:
            return None
        try:
            if pd.isna(date_val):
                return None
        except (TypeError, ValueError):
            pass
        text = str(date_val).strip()
        if not text:
            return None
        try:
            # ISO dates (2024-03-01) are always year-first, whatever the day-first setting
            if re.match(r'^\d{4}-\d{1,2}-\d{1,2}', text):
                return pd.to_datetime(text, dayfirst=False).strftime('%Y-%m-%d')
            return pd.to_datetime(text, dayfirst=self.dayfirst).strftime('%Y-%m-%d')
        except (ValueError, TypeError, OverflowError):
            return None

    def _normalize_amount(self, amount, keep_sign: bool = False) -> Optional[float]:
        """
        Returns a float. Returns 0.0 for an empty cell and None for text that is not a number.
        Handles currency codes and symbols (AED, Dhs, USD, $, INR, Rs, ₹, €, £),
        thousands separators, (1,234) negatives, and Dr/Cr suffixes.
        """
        if amount is None:
            return 0.0
        if isinstance(amount, (int, float, np.integer, np.floating)):
            if pd.isna(amount):
                return 0.0
            value = float(amount)
            return value if keep_sign else abs(value)

        text = str(amount).replace(' ', ' ').strip()
        if text == '' or text.lower() in ('nan', 'none', '-', '--'):
            return 0.0

        upper = text.upper()
        negative = (text.startswith('(') and text.endswith(')')) or text.startswith('-')
        if keep_sign and upper.endswith('DR'):
            negative = True  # overdrawn balance

        digits = re.sub(r'[^0-9.]', '', text)
        if digits in ('', '.'):
            return None
        try:
            value = float(digits)
        except ValueError:
            return None
        if negative:
            value = -value
        return value if keep_sign else abs(value)
