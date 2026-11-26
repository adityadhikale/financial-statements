import logging
import csv
import io
import os
from typing import Dict, List, Optional

import pandas as pd
import pdfplumber

from backend.normalization.cleaner import ALL_HEADER_NAMES, norm_header

logger = logging.getLogger(__name__)

HEADER_SCAN_ROWS = 60
CSV_ENCODINGS = ("utf-8-sig", "cp1252", "latin-1")


def find_header_row(raw: pd.DataFrame) -> int:
    """
    Bank exports often put a title block (bank name, account, period) above the table.
    The header is the first row with at least two recognised column names; when no row has
    two, the row with the most recognised names; 0 if none.
    """
    best, best_hits = 0, 0
    for i in range(min(len(raw), HEADER_SCAN_ROWS)):
        cells = {norm_header(v) for v in raw.iloc[i].tolist() if pd.notna(v) and str(v).strip()}
        hits = len(cells & ALL_HEADER_NAMES)
        if hits >= 2:
            return i
        if hits > best_hits:
            best, best_hits = i, hits
    return best


def frame_from_raw(raw: pd.DataFrame, header_row: int) -> pd.DataFrame:
    """Use `header_row` as the column names and keep the rows below it."""
    headers, seen = [], {}
    for k, v in enumerate(raw.iloc[header_row].tolist()):
        name = str(v).strip() if pd.notna(v) and str(v).strip() else f"column_{k + 1}"
        seen[name] = seen.get(name, 0) + 1
        headers.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    df = raw.iloc[header_row + 1:].copy()
    df.columns = headers
    df = df.dropna(how="all")
    return df.reset_index(drop=True)


class StatementParser:
    def __init__(self, file_path: str, dayfirst: bool = True):
        self.file_path = file_path
        self.dayfirst = dayfirst
        self.info: Dict = {}  # details of how the file was read, shown to the user
        self.file_ext = os.path.splitext(file_path)[1].lower()

    def parse(self) -> List[Dict]:
        if self.file_ext in ('.csv', '.txt'):
            return self._parse_csv()
        elif self.file_ext in ['.xls', '.xlsx']:
            return self._parse_excel()
        elif self.file_ext == '.pdf':
            return self._parse_pdf()
        else:
            raise ValueError(f"Unsupported file format: {self.file_ext}")

    def _parse_csv(self) -> List[Dict]:
        text = None
        with open(self.file_path, "rb") as f:
            data = f.read()
        for enc in CSV_ENCODINGS:
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("Could not read the CSV file's text encoding.")
        try:
            delimiter = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
        # Read without a header and with a ragged-row tolerant reader: title lines above the
        # table have fewer columns than the table itself.
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
        width = max((len(r) for r in rows), default=0)
        raw = pd.DataFrame([r + [None] * (width - len(r)) for r in rows])
        raw = raw.replace({"": None})
        header_row = find_header_row(raw)
        self.info = {"method": "csv", "header_row": header_row + 1, "delimiter": delimiter}
        return frame_from_raw(raw, header_row).to_dict(orient='records')

    def _parse_excel(self) -> List[Dict]:
        sheets = pd.read_excel(self.file_path, header=None, sheet_name=None)
        # The sheet with the most recognised headers holds the transactions
        best_name, best_row, best_hits = None, 0, -1
        for name, raw in sheets.items():
            row = find_header_row(raw)
            cells = {norm_header(v) for v in raw.iloc[row].tolist() if pd.notna(v)} if len(raw) else set()
            hits = len(cells & ALL_HEADER_NAMES)
            if hits > best_hits:
                best_name, best_row, best_hits = name, row, hits
        raw = sheets[best_name]
        self.info = {"method": "excel", "sheet": str(best_name), "header_row": best_row + 1}
        return frame_from_raw(raw, best_row).to_dict(orient='records')

    def _parse_pdf(self) -> List[Dict]:
        """Text lines first (handles most bank layouts), then pdfplumber tables."""
        try:
            from backend.parsers.pdf_text import parse_pdf_text
            rows, info = parse_pdf_text(self.file_path, self.dayfirst)
            self.info = {"method": "text", **info}
            if rows:
                return rows
        except Exception as e:
            logger.warning(f"Text parsing failed: {e}. Trying tables.")

        rows = self._parse_pdf_tables()
        self.info = {**self.info, "method": "table"}
        if not rows:
            raise ValueError("No transactions found in this PDF. If it is a scanned image, it needs OCR first.")
        return rows

    def _parse_pdf_tables(self) -> List[Dict]:
        """All table rows from every page, with the header found once and reused across pages."""
        table_rows: List[List[Optional[str]]] = []
        with pdfplumber.open(self.file_path) as pdf:
            for page in pdf.pages:
                for table in page.extract_tables() or []:
                    table_rows.extend(table)
        if not table_rows:
            return []
        width = max(len(r) for r in table_rows)
        raw = pd.DataFrame([list(r) + [None] * (width - len(r)) for r in table_rows])
        header_row = find_header_row(raw)
        df = frame_from_raw(raw, header_row)
        # Drop the header repeated at the top of later pages
        header_values = [str(v) for v in raw.iloc[header_row].tolist()]
        df = df[~df.apply(lambda r: [str(v) for v in r.tolist()] == header_values, axis=1)]
        return df.to_dict(orient='records')
