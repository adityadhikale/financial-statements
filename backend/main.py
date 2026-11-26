import os
import re
import shutil
import tempfile
from typing import List, Dict, Any, Optional


import uvicorn
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from backend import pipeline
from backend.categorization import household
from backend.normalization.cleaner import TransactionNormalizer
from backend.categorization.engine import CategorizationEngine
from backend.accounting.logic import AccountingEngine
from backend.reports.excel import build_workbook
from backend.consolidation import consolidate

app = FastAPI(title="AI CA - MSME Accountant")


class ProcessingRequest(BaseModel):
    transactions: List[Dict[str, Any]]
    currency: Optional[str] = None  # the account's currency, used for the review thresholds
    own_names: List[str] = []  # account holder names: transfers naming them are own-account transfers


def safe_filename(name: Optional[str]) -> str:
    """Keep only the base name and safe characters, so a file name cannot escape the temp folder."""
    base = os.path.basename(name or "statement")
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip(". ")
    return cleaned or "statement"


@app.post("/upload")
async def upload_file(file: UploadFile = File(...), dayfirst: bool = True):
    filename = safe_filename(file.filename)
    # The statement is read from a temporary folder outside the project and deleted right
    # after, so confidential statements never stay on disk (or inside a git working tree).
    with tempfile.TemporaryDirectory(prefix="aica_") as tmp:
        file_location = os.path.join(tmp, filename)
        with open(file_location, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        return _read_statement(file_location, filename, dayfirst)


def _read_statement(file_location: str, filename: str, dayfirst: bool) -> Dict[str, Any]:
    try:
        return pipeline.read_statement(file_location, filename, dayfirst)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class NormalizeRequest(BaseModel):
    rows: List[Dict[str, Any]]
    column_map: Dict[str, str] = {}  # {standard field: original header}


@app.post("/normalize")
async def normalize_rows(request: NormalizeRequest, dayfirst: bool = True):
    """Re-run normalization with the columns the user picked by hand."""
    try:
        normalizer = TransactionNormalizer(dayfirst=dayfirst)
        normalized_data = normalizer.normalize(request.rows, column_map=request.column_map)
        return {
            "transactions": normalized_data,
            "count": len(normalized_data),
            "mapping": normalizer.mapping,
            "missing": normalizer.missing,
            "warnings": normalizer.warnings,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/categorize")
async def categorize_transactions(request: ProcessingRequest, method: str = "rules",
                                  profile: str = "individual"):
    # method: "rules" (default, offline keyword rules) or "gemini" (redacted text only, see redact.py)
    # profile: "individual" (people, families; "household" accepted) or "business"
    if method not in ("rules", "gemini"):
        raise HTTPException(status_code=400, detail="method must be 'rules' or 'gemini'")
    if profile not in ("individual", "household", "business"):
        raise HTTPException(status_code=400, detail="profile must be 'individual' or 'business'")
    engine = CategorizationEngine(method=method, profile=profile, own_names=request.own_names)
    rows = request.transactions
    if request.currency:
        rows = [{**t, "currency": request.currency.upper()} for t in rows]
    categorized = engine.categorize_transactions(rows)
    return {"transactions": categorized}


class LearnRequest(BaseModel):
    payees: List[Dict[str, str]]  # {counterparty_key, counterparty, kind, category}


@app.post("/learn")
async def learn_payees(request: LearnRequest):
    """Remember the categories the user chose for these payees (see household.save_learned)."""
    job, shared = household.save_learned(request.payees)
    return {"job": job, "shared": shared}


@app.post("/report/pnl")
async def get_pnl(request: ProcessingRequest):
    return AccountingEngine().generate_pnl(request.transactions)


@app.post("/report/balance-sheet")
async def get_balance_sheet(request: ProcessingRequest):
    return AccountingEngine().generate_balance_sheet(request.transactions)


class AccountInput(BaseModel):
    name: str
    currency: Optional[str] = None
    transactions: List[Dict[str, Any]]
    account_key: Optional[str] = None  # account number from the statement; files with the same key merge
    # "statement", "income_log" (receipts list without a bank balance) or "exclude" (forecast / plan).
    # Left empty, it is worked out from the file name, whether it has balances, and its dates.
    source_type: Optional[str] = None


class AccountsRequest(BaseModel):
    accounts: List[AccountInput]
    profile: str = "individual"
    # Fixed rates, user supplied: units of `base` per 1 unit of the currency. Empty = per-currency only.
    fx_rates: Optional[Dict[str, float]] = None
    base: str = "AED"
    # Positions the statements do not show (see input/opening_balances.example.json)
    opening_balances: Optional[Dict[str, Any]] = None
    with_balance_sheet: bool = False  # the P&L is always built; Schedule III sheets on request


def _consolidate(request: AccountsRequest) -> Dict[str, Any]:
    if request.profile not in ("individual", "household", "business"):
        raise HTTPException(status_code=400, detail="profile must be 'individual' or 'business'")
    return consolidate([a.model_dump() for a in request.accounts], profile=request.profile,
                       fx_rates=request.fx_rates, base=request.base,
                       opening_balances=request.opening_balances)


@app.post("/consolidate")
async def consolidate_accounts(request: AccountsRequest):
    """Combine all accounts into one P&L and Balance Sheet per currency (plus a base-currency view)."""
    return _consolidate(request)


@app.post("/export/excel")
async def export_excel(request: AccountsRequest):
    consolidated = _consolidate(request)
    content = build_workbook(consolidated, with_balance_sheet=request.with_balance_sheet)
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="financial_statements.xlsx"'},
    )


if __name__ == "__main__":
    # Localhost only: the API has no login, so it should not be reachable from the network
    uvicorn.run(app, host="127.0.0.1", port=8000)
