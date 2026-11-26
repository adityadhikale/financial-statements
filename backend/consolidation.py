"""
Combine several bank accounts into one set of reports per currency.

Each currency is reported in its own currency. An optional base-currency view converts every
currency at fixed rates the user supplies (nothing is looked up or guessed).
Transfers between your own accounts in the same currency are matched (same amount,
opposite direction, different account, within a few days) and left out of the P&L and
Balance Sheet, so they are not counted as both income and expense.
"""
import re
from collections import defaultdict
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from backend.accounting.logic import AccountingEngine, account_balances, normalize_opening
from backend.categorization import household
from backend.categorization.engine import CategorizationEngine, apply_category_types

TRANSFER_WINDOW_DAYS = 3
TRANSFER_WORDS = re.compile(r"\b(trf|transfer|neft|imps|rtgs|upi|self)\b", re.IGNORECASE)
TRANSFER_CATEGORY = "Inter-account transfer"
SOURCE_TYPES = ("statement", "income_log", "exclude")


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _date(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def clean_account_name(raw: Optional[str]) -> str:
    """'ADCB_Islamic_Banking_AED_Account_Ending_0001_23Oct2025_to_21Apr2026.pdf' -> 'ADCB Islamic Banking AED (0001)'."""
    n = re.sub(r"\.(pdf|xlsx?|csv)$", "", str(raw or "Account"), flags=re.IGNORECASE).replace("_", " ")
    n = re.sub(r"\d{1,2}\s?[A-Za-z]{3}\s?\d{4}\s+to\s+\d{1,2}\s?[A-Za-z]{3}\s?\d{4}", "", n)
    n = re.sub(r"\d{1,2}[ ./-]\d{1,2}[ ./-]\d{4}\s*(?:-|\u2013|\u2014|to)\s*\d{1,2}[ ./-]\d{1,2}[ ./-]\d{4}", "", n)
    n = re.sub(r"\bAccount Ending (\d+)", r"(\1)", n, flags=re.IGNORECASE)
    n = re.sub(r"\s+", " ", n).strip(" -_\u2013\u2014")
    n = re.sub(r"\s+account$", "", n, flags=re.IGNORECASE).strip(" -_\u2013\u2014")
    return n or "Account"


def _has_balance(rows: List[Dict[str, Any]]) -> bool:
    return any(_num(t.get("balance")) != 0 for t in rows)


def infer_source_type(acc: Dict[str, Any], as_of: Optional[date]) -> str:
    """
    'statement' (with a running balance) or 'income_log' (no balance column). Every uploaded
    file is used: a file is left out only when the user sets source_type 'exclude'. (Guessing
    "forecast" from dates dropped real statements that simply have no balance column.)
    """
    chosen = acc.get("source_type")
    if chosen in SOURCE_TYPES:
        return chosen
    return "statement" if _has_balance(acc.get("transactions", [])) else "income_log"


def prepare_sources(accounts: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Split uploads into the sources that are reported and the ones left out (with the reason)."""
    stmt_dates = [d for a in accounts if _has_balance(a.get("transactions", []))
                  for d in (_date(t.get("date")) for t in a.get("transactions", [])) if d]
    as_of = max(stmt_dates) if stmt_dates else None
    kept, excluded = [], []
    for acc in accounts:
        kind = infer_source_type(acc, as_of)
        if kind == "exclude":
            excluded.append({"name": acc.get("name"), "rows": len(acc.get("transactions", [])),
                             "reason": "Left out: its source type was set to 'exclude'."})
        else:
            kept.append({**acc, "source_type": kind})
    return kept, excluded


def _unique_names(accounts: List[Dict[str, Any]]) -> List[str]:
    names, seen = [], defaultdict(int)
    for acc in accounts:
        base = str(acc.get("name") or "Account").strip() or "Account"
        seen[base] += 1
        names.append(base if seen[base] == 1 else f"{base} ({seen[base]})")
    return names


MATCHABLE_CATEGORIES = {
    "Internal Transfer", "Credit Card Spends (not itemised)", "Payments to Individuals",
    "General Household & Living Spend", "Other Receipts, Refunds & Tax Credits",
    "Uncategorized Expense", "Uncategorized Income", "Vendor Payment", "Uncategorized", "",
}


def _transfer_candidate(t: Dict[str, Any]) -> bool:
    """
    A row that may be one leg of a transfer between the owner's accounts. Rows a merchant or
    income rule recognised (salary, groceries, rent...) are not, even with an equal amount, and
    neither is a payment that names another person or a business: money sent to a friend on
    the day the owner moved the same amount between accounts is still a payment to the friend.
    """
    category = str(t.get("category") or "")
    if category == "Internal Transfer":
        return True
    if t.get("counterparty_kind") in ("person", "merchant"):
        return False
    return category in MATCHABLE_CATEGORIES or bool(TRANSFER_WORDS.search(str(t.get("description") or "")))


def _is_own(t: Dict[str, Any]) -> bool:
    return t.get("category") == "Internal Transfer" or t.get("counterparty_kind") == "own"


def match_transfers(txns: List[Dict[str, Any]]) -> List[tuple]:
    """
    Pair each outgoing row with an incoming row of the same amount in another account, within
    TRANSFER_WINDOW_DAYS. Rows already known to be own-account transfers pair first and prefer
    each other, so an unrelated payment of the same amount is never taken as the other leg.
    """
    incoming = defaultdict(list)  # amount -> indexes of credit rows
    for j, t in enumerate(txns):
        amt = round(_num(t.get("credit")), 2)
        if amt > 0 and _transfer_candidate(t):
            incoming[amt].append(j)

    outgoing = [i for i, t in enumerate(txns) if _num(t.get("debit")) > 0 and _transfer_candidate(t)]
    outgoing.sort(key=lambda i: not _is_own(txns[i]))  # own-transfer rows first
    used, pairs = set(), []
    for i in outgoing:
        t = txns[i]
        d0 = _date(t.get("date"))
        if i in used or d0 is None:
            continue
        best = None
        for j in incoming.get(round(_num(t.get("debit")), 2), []):
            if j in used or txns[j]["account"] == t["account"]:
                continue
            d1 = _date(txns[j].get("date"))
            if d1 is None:
                continue
            gap = abs((d1 - d0).days)
            # Both legs known as own transfers beats a closer date
            score = (0 if _is_own(t) and _is_own(txns[j]) else 1, gap)
            if gap <= TRANSFER_WINDOW_DAYS and (best is None or score < best[0]):
                best = (score, j)
        if best:
            used.update({i, best[1]})
            pairs.append((i, best[1]))
    return pairs


def _review_items(txns: List[Dict[str, Any]], pairs: List[tuple]) -> List[Dict[str, Any]]:
    items = []
    # Accounts with no balance column cannot be checked against a bank statement
    by_account: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for t in txns:
        by_account[t["account"]].append(t)
    for name, rows in by_account.items():
        if not any(_num(t.get("balance")) != 0 for t in rows):
            items.append({
                "reason": "No balance column in this source. Its closing balance is the sum of its "
                          "transactions and is not checked against a bank statement.",
                "account": name, "date": None, "description": "(whole account)", "amount": 0.0,
            })
    for name, bal in account_balances(txns).items():
        if bal["has_balance"] and abs(bal["unreconciled"]) >= 1:
            items.append({
                "reason": "The statement does not reconcile: closing balance differs from opening + credits "
                          "- debits. Some movement is not listed (for example a savings Space). It is shown "
                          "as 'Unreconciled bank movements' on the Balance Sheet.",
                "account": name, "date": None, "description": "(whole account)",
                "amount": bal["unreconciled"],
            })
    for t in txns:
        if t.get("category") == "Internal Transfer":
            items.append({
                "reason": "Transfer to or from the owner's own name that could not be paired with a matching "
                          "row in another uploaded account. Check that the other account is included.",
                "account": t["account"], "date": t.get("date"), "description": t.get("description"),
                "amount": _num(t.get("credit")) or _num(t.get("debit")),
            })
    for t in txns:
        category = t.get("category")
        reason = None
        if category == "Investment Redemptions":
            reason = ("Booked as investments coming back (reduces Investments, not income). Any gain inside "
                      "this amount is not shown as income: split it out if needed.")
        elif category == "Credit Card Spends (not itemised)":
            reason = ("Credit card bill paid from the bank and booked as living expenses, because the card "
                      "statement is not uploaded. Upload the card statement to see the real spending.")
        elif category == "Payments to Individuals" and _num(t.get("debit")) >= household.review_threshold(
                t.get("currency")):
            reason = "Large payment to a person. Set a category (family support, staff, rent, a purchase...)."
        if reason:
            items.append({
                "reason": reason, "account": t["account"], "date": t.get("date"),
                "description": t.get("description"), "amount": _num(t.get("credit")) or _num(t.get("debit")),
            })
    for i, j in pairs:
        a, b = txns[i], txns[j]
        items.append({
            "reason": "Matched transfer between your accounts. Confirm it is correct.",
            "account": f"{a['account']} -> {b['account']}",
            "date": a.get("date"), "description": a.get("description"),
            "amount": _num(a.get("debit")),
        })
    matched = {i for pair in pairs for i in pair}
    for k, t in enumerate(txns):
        if k in matched:
            continue
        category = str(t.get("category") or "")
        amount = _num(t.get("debit")) or _num(t.get("credit"))
        if category.startswith("Uncategorized") or category in ("", "Unknown"):
            reason = "Not categorized. Set a category in the editor."
        elif (category == "Vendor Payment" and TRANSFER_WORDS.search(str(t.get("description") or ""))
              and _num(t.get("debit")) > 0):
            reason = ("Looks like a transfer. If it went to your own account in another currency, "
                      "it cannot be matched and is counted as an expense.")
        else:
            continue
        items.append({
            "reason": reason, "account": t["account"], "date": t.get("date"),
            "description": t.get("description"), "amount": amount,
        })
    return items


def _merge_same_accounts(accounts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    A bank account can come in several statement files (consecutive periods). Files with the
    same account_key are one account: their rows are joined in date order and identical rows
    that appear in two files (an overlap) are counted once. Without a key, the name is used.
    """
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for acc in accounts:
        key = str(acc.get("account_key") or f"name:{acc.get('name')}")
        groups.setdefault(key, []).append(acc)

    merged = []
    for parts in groups.values():
        def first_date(a):
            dates = [t.get("date") for t in a.get("transactions", []) if t.get("date")]
            return min(dates) if dates else "9999"
        parts = sorted(parts, key=first_date)

        rows, seen = [], set()
        for part in parts:
            for t in part.get("transactions", []):
                key = (t.get("date"), t.get("description"), round(_num(t.get("debit")), 2),
                       round(_num(t.get("credit")), 2), round(_num(t.get("balance")), 2))
                if key in seen:
                    continue
                seen.add(key)
                rows.append(dict(t))
        merged.append({
            "name": clean_account_name(parts[0].get("name")),
            "source_type": parts[0].get("source_type"),
            "currency": str(parts[0].get("currency") or "UNKNOWN").upper(),
            "transactions": rows,
        })
    return merged


def _convert(txns: List[Dict[str, Any]], rate: float, base: str) -> List[Dict[str, Any]]:
    out = []
    for t in txns:
        c = dict(t)
        for key in ("debit", "credit", "balance"):
            c[key] = _num(t.get(key)) * rate
        c["currency"] = base
        out.append(c)
    return out


def _view(engine: AccountingEngine, txns: List[Dict[str, Any]],
          opening: Optional[Dict[str, Any]] = None, profile: str = "individual") -> Dict[str, Any]:
    balances = account_balances(txns)
    return {
        "pnl": engine.generate_pnl(txns, profile),
        "balance_sheet": engine.generate_balance_sheet(txns, opening),
        "accounts": [{"name": n, **b} for n, b in balances.items()],
        "opening": normalize_opening(opening),
    }


REVIEW_SHARE = 0.05  # an unmatched item worth 5% of the period's spending is listed for review


def _flag_large_unmatched(txns: List[Dict[str, Any]], currency: str, profile: str) -> None:
    """
    Rows no rule matched go to 'Other expenses' / 'Other income' when small. When one is large
    for this person or business (5% of the period's spending in this currency, or the
    currency's fixed threshold if lower) it becomes 'Unclassified' and is listed for review.
    """
    spending = sum(_num(t.get("debit")) for t in txns if str(t.get("account_type")) == "Expense")
    limit = min(household.review_threshold(currency), REVIEW_SHARE * spending) if spending else None
    if not limit:
        return
    for t in txns:
        if not str(t.get("reason") or "").startswith("no rule matched"):
            continue
        out, into = _num(t.get("debit")), _num(t.get("credit"))
        if out >= limit and t.get("category") != "Uncategorized Expense":
            t.update(category="Uncategorized Expense", needs_review=True,
                     reason="no rule matched (large for this account)")
        elif into >= limit and t.get("category") != "Uncategorized Income":
            t.update(category="Uncategorized Income", needs_review=True,
                     reason="no rule matched (large for this account)")
        else:
            continue
        apply_category_types(t, profile)


def opening_by_currency(opening_balances: Optional[Dict[str, Any]], currencies: List[str]) -> Dict[str, Any]:
    """
    Accepts {"currency": "INR", "assets": {...}, "liabilities": {...}} (one currency) or
    {"INR": {"assets": ...}, "AED": {...}}. With a single statement currency, a block without
    a currency applies to it.
    """
    if not opening_balances:
        return {}
    if "assets" in opening_balances or "liabilities" in opening_balances:
        ccy = str(opening_balances.get("currency") or "").upper()
        if not ccy and len(currencies) == 1:
            ccy = currencies[0]
        return {ccy: opening_balances} if ccy else {}
    return {str(k).upper(): v for k, v in opening_balances.items() if isinstance(v, dict)}


def _review_opening(currency: str, bs: Dict[str, Any]) -> List[Dict[str, Any]]:
    items = []
    for head, value in bs.get("negative_heads", {}).items():
        items.append({
            "reason": f"'{head}' is negative on the Balance Sheet: more was repaid, sold or redeemed than was "
                      f"held. Add its opening amount to input/opening_balances.json.",
            "account": f"({currency})", "date": None, "description": head, "amount": value,
        })
    return items


def consolidate(accounts: List[Dict[str, Any]], profile: str = "individual",
                fx_rates: Optional[Dict[str, float]] = None, base: str = "AED",
                opening_balances: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    accounts: [{"name": str, "currency": str, "transactions": [...], "account_key": str?,
                "source_type": "statement" | "income_log" | "exclude"?}, ...]
    fx_rates: {"USD": 3.6725, "INR": 0.044}: units of `base` per 1 unit of the currency (fixed,
              user-supplied). Without it only the per-currency reports are built.
    opening_balances: positions the statements do not show (see opening_by_currency).
    Returns reports for each currency, an optional base-currency view, and a summary per account.
    """
    accounts, excluded = prepare_sources(accounts)
    accounts = _merge_same_accounts(accounts)
    names = _unique_names(accounts)
    by_currency: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    account_summary = []

    for acc, name in zip(accounts, names):
        currency = str(acc.get("currency") or "UNKNOWN").upper()
        rows = []
        for t in acc.get("transactions", []):
            row = dict(t)
            row["account"] = name
            row["currency"] = currency
            rows.append(row)
        # Rows that were never categorized would be left out of the P&L and Balance Sheet.
        # Categorize them here with the rules so reports are never built from unclassified rows.
        uncategorized = [r for r in rows if not r.get("category")]
        if uncategorized:
            CategorizationEngine("rules", profile).categorize_transactions(uncategorized)
        # The category decides the statement (also after a manual change in the editor)
        rows = [apply_category_types(r, profile) for r in rows]
        by_currency[currency].extend(rows)

    engine = AccountingEngine()
    currencies = {}
    opening = opening_by_currency(opening_balances, list(by_currency))
    for currency, txns in by_currency.items():
        _flag_large_unmatched(txns, currency, profile)
        pairs = match_transfers(txns)
        for i, j in pairs:
            for k in (i, j):
                txns[k]["category"] = TRANSFER_CATEGORY
                txns[k]["statement_type"] = "Transfer"
                txns[k]["account_type"] = "Transfer"
                txns[k]["confidence"] = 0.9
                txns[k]["pnl_head"] = household.MEMO_OWN
                txns[k]["reason"] = "matched with the opposite amount in another uploaded account"

        view = _view(engine, txns, opening.get(currency), profile)
        currencies[currency] = {
            "transactions": txns,
            "pnl": view["pnl"],
            "balance_sheet": view["balance_sheet"],
            "opening": view["opening"],
            "transfers_matched": len(pairs),
            "review": _review_opening(currency, view["balance_sheet"]) + _review_items(txns, pairs),
            "accounts": [{k: v for k, v in a.items()} for a in view["accounts"]],
        }

    for name in names:
        for currency, data in currencies.items():
            for acc in data["accounts"]:
                if acc["name"] == name:
                    account_summary.append({"name": name, "currency": currency, **acc})

    result: Dict[str, Any] = {"currencies": currencies, "accounts": account_summary, "excluded": excluded,
                              "profile": profile}

    if fx_rates:
        base = base.upper()
        rates = {k.upper(): float(v) for k, v in fx_rates.items() if v}
        rates[base] = 1.0
        used = {c: rates[c] for c in currencies if c in rates}
        missing = [c for c in currencies if c not in rates]
        converted: List[Dict[str, Any]] = []
        base_opening: Dict[str, Dict[str, float]] = {"assets": {}, "liabilities": {}}
        for currency, data in currencies.items():
            if currency in rates:
                converted.extend(_convert(data["transactions"], rates[currency], base))
                for side in base_opening:
                    for head, amount in data["opening"][side].items():
                        base_opening[side][head] = base_opening[side].get(head, 0.0) + amount * rates[currency]
        result["fx"] = {"base": base, "rates": used, "missing": missing}
        result["base"] = {"currency": base, **_view(engine, converted, base_opening, profile)} if converted else None
    return result
