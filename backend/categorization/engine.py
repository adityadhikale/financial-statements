import logging
import re
from typing import List, Dict, Any, Optional

import requests

from backend.categorization import household
from backend.categorization.gemini_client import GeminiError, classify_items
from backend.categorization.redact import redact

logger = logging.getLogger(__name__)

UNCATEGORIZED = {
    "category": "Uncategorized",
    "statement_type": "Unknown",
    "account_type": "Unknown",
    "confidence": 0.0,
}

# Keyword rules, checked in order (first match wins).
# direction: "debit" = money out, "credit" = money in, "any" = either.
# (regex, category, statement_type, account_type, direction)
RULES = [
    (r"\b(opening balance|balance b/?f|brought forward|b/f)\b", "Opening Balance", "Balance Sheet", "Equity", "any"),
    (r"\b(coupons?|capital redemption|sukuk)\b", "Sukuk Coupon Income", "P&L", "Income", "credit"),
    (r"\b(tax refund|itdtax|it refund)\b", "Tax Refund", "P&L", "Income", "credit"),
    (r"\b(italki|udemy|coursera|tuition)\b", "Training & Education", "P&L", "Expense", "debit"),
    (r"\b(airbnb|booking\.com|hotels?|apartments?)\b", "Travel & Accommodation", "P&L", "Expense", "debit"),
    (r"\b(salary|payroll|sal\s*cr)\b", "Salary", "P&L", "Expense", "debit"),
    (r"\b(rent|lease)\b", "Office Rent", "P&L", "Expense", "debit"),
    (r"\b(electric|electricity|water bill|gas bill|broadband|internet|airtel|jio|bsnl|vi postpaid)\b", "Utilities", "P&L", "Expense", "debit"),
    (r"\b(fuel|petrol|diesel|hpcl|bpcl|iocl|indian oil)\b", "Fuel & Travel", "P&L", "Expense", "debit"),
    (r"\b(uber|ola|rapido|irctc|makemytrip|indigo|air india|travel)\b", "Fuel & Travel", "P&L", "Expense", "debit"),
    (r"\b(swiggy|zomato|restaurant|cafe|food)\b", "Meals & Entertainment", "P&L", "Expense", "debit"),
    (r"\b(amazon|flipkart|stationery|office supplies)\b", "Office Supplies", "P&L", "Expense", "debit"),
    (r"\b(insurance|premium)\b", "Insurance", "P&L", "Expense", "debit"),
    (r"\b(gst|tds|income tax|tax|challan)\b", "Taxes", "P&L", "Expense", "debit"),
    (r"\b(charges?|fee|fees|sms alert|amc|annual maintenance|penalty|neft chg|imps chg)\b", "Bank Charges", "P&L", "Expense", "debit"),
    (r"\b(interest paid|int\.? paid|loan emi|emi|loan)\b", "Interest & Loan Repayment", "Balance Sheet", "Liability", "debit"),
    (r"\b(interest|int\.? cr|int\.? credited)\b", "Interest Income", "P&L", "Income", "credit"),
    (r"\b(sale|sales|invoice|inv\d*|client|customer|receipt|razorpay|payu|settlement|pos)\b", "Sales", "P&L", "Income", "credit"),
    (r"\b(aws|azure|google cloud|hosting|domain|software|saas|subscription|license|licence)\b", "Software & Subscriptions", "P&L", "Expense", "debit"),
    (r"\b(capex|fixed asset|furniture|laptop|computer|machinery|equipment|renovation|construction)\b", "Fixed Assets", "Balance Sheet", "Asset", "debit"),
    (r"\b(owner|director|drawings?|proprietor|opening capital|capital (introduced|contribution|injection))\b", "Owner's Capital", "Balance Sheet", "Equity", "any"),
    (r"\b(loan received|loan disbursed|term loan|bank loan)\b", "Bank Loan", "Balance Sheet", "Liability", "credit"),
    (r"\b(fd|fixed deposit|rd|mutual fund|sip)\b", "Investments", "Balance Sheet", "Asset", "debit"),
    (r"\b(purchase order|po no|raw material|supplier|wholesale|stock purchase|traders?|trading co|"
     r"distributors?|enterprises)\b", "Purchases", "P&L", "Expense", "debit"),
    (r"\b(professional fees?|consultancy|consulting|audit fee|legal|advocate|chartered accountant|ca fees?|"
     r"retainer)\b", "Professional Fees", "P&L", "Expense", "debit"),
    (r"\b(google ads|facebook ads|meta ads|advert\w*|marketing|promotion|printing|branding|seo)\b",
     "Marketing", "P&L", "Expense", "debit"),
    (r"\b(repair\w*|maintenance service|servicing|amc)\b", "Repairs & Maintenance", "P&L", "Expense", "debit"),
    (r"\b(upi|neft|imps|rtgs|transfer|trf|ach)\b", "Vendor Payment", "P&L", "Expense", "debit"),
]


BUSINESS_TYPES = {category: (stmt, acc) for _, category, stmt, acc, _ in RULES}
BUSINESS_TYPES.update({"Uncategorized Expense": ("P&L", "Expense"), "Uncategorized Income": ("P&L", "Income")})
TRANSFER_TYPES = {"Inter-account transfer": ("Transfer", "Transfer")}

# ---- business P&L heads (level 2 of the business chart of accounts) ----------------------
BUSINESS_INCOME_HEADS = ["Revenue from operations", "Other income"]
BUSINESS_COST_HEADS = ["Purchases / cost of goods sold"]
BUSINESS_EXPENSE_HEADS = ["Employee costs", "Rent", "Utilities", "Professional fees", "Marketing", "Software & IT",
                          "Travel", "Repairs & maintenance", "Office & admin", "Bank charges", "Finance costs",
                          "Taxes & duties", household.HEAD_UNCLASSIFIED]
BUSINESS_HEADS: Dict[str, str] = {
    "Sales": "Revenue from operations",
    "Interest Income": "Other income", "Sukuk Coupon Income": "Other income", "Tax Refund": "Other income",
    "Uncategorized Income": "Other income",
    "Purchases": "Purchases / cost of goods sold", "Vendor Payment": "Purchases / cost of goods sold",
    "Salary": "Employee costs", "Training & Education": "Employee costs",
    "Office Rent": "Rent", "Utilities": "Utilities", "Professional Fees": "Professional fees",
    "Marketing": "Marketing", "Software & Subscriptions": "Software & IT",
    "Fuel & Travel": "Travel", "Travel & Accommodation": "Travel", "Meals & Entertainment": "Travel",
    "Repairs & Maintenance": "Repairs & maintenance",
    "Office Supplies": "Office & admin", "Insurance": "Office & admin",
    "Bank Charges": "Bank charges", "Taxes": "Taxes & duties",
    "Uncategorized Expense": household.HEAD_UNCLASSIFIED,
    "Payments to Individuals": household.HEAD_UNCLASSIFIED,  # wages or suppliers: needs a decision
    "Internal Transfer": household.MEMO_OWN, "Inter-account transfer": household.MEMO_OWN,
    "Owner's Capital": household.MEMO_CAPITAL, "Fixed Assets": household.MEMO_CAPITAL,
    "Investments": household.MEMO_CAPITAL,
    "Bank Loan": household.MEMO_FINANCING, "Interest & Loan Repayment": household.MEMO_FINANCING,
}
# Individual-profile categories (from job rules or learned payees) used in a business run
_BUSINESS_FALLBACK = {
    "Income": "Other income", "Expense": household.HEAD_UNCLASSIFIED, "Asset": household.MEMO_CAPITAL,
    "Liability": household.MEMO_FINANCING, "Equity": household.MEMO_OWN, "Transfer": household.MEMO_OWN,
}


def pnl_heads(profile: str) -> Dict[str, List[str]]:
    """The lines of the P&L, in order, for a profile."""
    if household.normalize_profile(profile) == "business":
        return {"income": BUSINESS_INCOME_HEADS, "cost": BUSINESS_COST_HEADS, "expense": BUSINESS_EXPENSE_HEADS,
                "individuals": [], "memo": household.MEMO_HEADS}
    return {"income": household.INDIVIDUAL_INCOME_HEADS, "cost": [],
            "expense": household.INDIVIDUAL_EXPENSE_HEADS, "individuals": [household.HEAD_INDIVIDUALS],
            "memo": household.MEMO_HEADS}


def pnl_head(category: str, account_type: str, profile: str) -> str:
    """The P&L head (or memo head) a category is reported under."""
    business = household.normalize_profile(profile) == "business"
    own = BUSINESS_HEADS if business else household.INDIVIDUAL_HEADS
    if category in own:
        return own[category]
    other = household.INDIVIDUAL_HEADS if business else BUSINESS_HEADS
    head = other.get(category)
    heads = pnl_heads(profile)
    if head and head in heads["income"] + heads["cost"] + heads["expense"] + heads["individuals"] + heads["memo"]:
        return head
    acc = str(account_type or "").title()
    if business:
        return _BUSINESS_FALLBACK.get(acc, household.HEAD_UNCLASSIFIED)
    return {"Income": "Other income", "Asset": household.MEMO_CAPITAL, "Liability": household.MEMO_FINANCING,
            "Equity": household.MEMO_OWN, "Transfer": household.MEMO_OWN}.get(acc, "Other expenses")


def apply_category_types(txn: Dict[str, Any], profile: str = household.PROFILE_NAME) -> Dict[str, Any]:
    """
    The category decides where a row is reported. Set statement_type and account_type from
    it, so a category changed by hand in the editor moves the row to the right statement.
    A category this profile does not know keeps its types; with no usable types, the row is
    a P&L item by direction (money out = expense, money in = income), so it is never lost.
    """
    profile = household.normalize_profile(profile)
    category = str(txn.get("category") or "")
    known = TRANSFER_TYPES.get(category)
    if known is None:
        known = household.types_for(category) if profile == household.PROFILE_NAME else None
    if known is None:
        known = BUSINESS_TYPES.get(category) or household.types_for(category)
    if known:
        txn["statement_type"], txn["account_type"] = known
    else:
        acc = str(txn.get("account_type") or "").upper()
        if acc not in ("INCOME", "EXPENSE", "ASSET", "LIABILITY", "EQUITY", "TRANSFER"):
            is_debit = _to_float(txn.get("debit")) > 0
            txn["statement_type"] = "P&L"
            txn["account_type"] = "Expense" if is_debit else "Income"
            if not category:
                txn["category"] = "Uncategorized Expense" if is_debit else "Uncategorized Income"
    txn["pnl_head"] = pnl_head(str(txn.get("category") or ""), str(txn.get("account_type") or ""), profile)
    return txn


class CategorizationEngine:
    """
    Categorizes bank transactions.

    method="rules"  -> keyword rules only. No model, no install, fully offline. (default)
    method="gemini" -> Gemini API on redacted descriptions only (see redact.py); falls back
                       to the rules for anything it cannot classify.
    """

    def __init__(self, method: str = "rules", profile: str = household.PROFILE_NAME,
                 own_names: Optional[List[str]] = None):
        if method not in ("rules", "gemini"):
            raise ValueError("method must be 'rules' or 'gemini'")
        if str(profile).lower() not in ("individual", "household", "business"):
            raise ValueError("profile must be 'individual' or 'business'")
        self.method = method
        self.profile = household.normalize_profile(profile)
        self.own_names = own_names or []  # account holder names read from the statements

    def categorize_transactions(self, transactions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        gemini_results: Dict[str, Optional[Dict[str, str]]] = {}
        if self.method == "gemini":
            gemini_results = self._classify_with_gemini(transactions)

        categorized = []
        for txn in transactions:
            key = _gemini_key(txn)
            result = gemini_results.get(key) if key else None
            if result:
                txn.update({**result, "confidence": 0.8})
            else:
                txn.update(self._classify_with_rules(txn))
            categorized.append(txn)
        return categorized

    # ---- Gemini backend (redacted text only) ----------------------------
    def _classify_with_gemini(self, transactions: List[Dict[str, Any]]) -> Dict[str, Optional[Dict[str, str]]]:
        """Send each unique redacted description (with its direction) once. Returns key -> result."""
        keys = []
        for txn in transactions:
            key = _gemini_key(txn)
            if key and key not in keys:
                keys.append(key)
        if not keys:
            return {}
        try:
            results = classify_items([k for k in keys])
        except GeminiError as e:
            logger.warning(f"Gemini unavailable, using rules: {e}")
            return {}
        except requests.RequestException as e:
            logger.warning(f"Gemini request failed, using rules: {e}")
            return {}
        return dict(zip(keys, results))

    # ---- rules backend -------------------------------------------------
    def _classify_with_rules(self, txn: Dict[str, Any]) -> Dict[str, Any]:
        description = str(txn.get("description", "") or "").lower()
        is_debit = _to_float(txn.get("debit")) > 0
        direction = "debit" if is_debit else "credit"

        original = str(txn.get("description", "") or "")  # keeps the payee's capitals for display
        if self.profile == household.PROFILE_NAME:
            return household.classify(original, _to_float(txn.get("debit")),
                                      _to_float(txn.get("credit")), txn.get("currency"), self.own_names)
        return self._classify_business(txn, original, direction)

    def _classify_business(self, txn: Dict[str, Any], description: str, direction: str) -> Dict[str, Any]:
        """Same layers as the individual profile, with the business rules (RULES)."""
        info = household.enrich(description, self.own_names)
        description = re.sub(r"[_\s]+", " ", description.lower())
        name = info["counterparty"].lower()

        def done(category: str, stmt: str, acc: str, confidence: float, reason: str,
                 review: bool = False) -> Dict[str, Any]:
            return {"category": category, "statement_type": stmt, "account_type": acc,
                    "confidence": confidence, **info, "reason": reason, "needs_review": review}

        def typed(category: str, confidence: float, reason: str) -> Dict[str, Any]:
            stmt, acc = BUSINESS_TYPES.get(category) or household.types_for(category) or ("P&L", "Expense")
            return done(category, stmt, acc, confidence, reason)

        if info["counterparty_kind"] == "own":
            return typed("Internal Transfer", 0.85, "names the account holder")
        user = household.load_user_rules()
        for rx, category, rule_dir in user["rules"]:
            if rule_dir in ("any", direction) and rx.search(description):
                return typed(category, 0.9, f"job rule '{rx.pattern}'")
        learned = household.load_learned().get(info["counterparty_key"])
        if learned:
            return typed(learned, 0.9, "learned payee")
        specific = [r for r in RULES if r[1] != "Vendor Payment"]
        for text, where in ((name, "payee"), (description, "narration")):
            if not text:
                continue
            for pattern, category, stmt, acc, rule_dir in specific:
                if rule_dir in ("any", direction) and re.search(pattern, text):
                    return done(category, stmt, acc, 0.75, f"{where} matches '{pattern[:40]}'")
        if info["counterparty_kind"] == "person":
            return typed("Payments to Individuals", 0.5, "payment to/from a person (wages? supplier?)")
        if direction == "debit" and re.search(RULES[-1][0], description):
            return done("Vendor Payment", "P&L", "Expense", 0.4, "transfer to a business payee")
        if direction == "debit":
            return done("Uncategorized Expense", "P&L", "Expense", 0.2, "no rule matched", review=True)
        return done("Uncategorized Income", "P&L", "Income", 0.2, "no rule matched", review=True)



def _gemini_key(txn: Dict[str, Any]) -> Optional[str]:
    """
    The only text that leaves the machine: the redacted description and the direction.
    No amount, date, balance, account name or original description.
    """
    redacted = redact(txn.get("description", ""))
    if not redacted or redacted == "[X]":
        return None  # nothing useful left after redaction: keep it local, use the rules
    direction = "Debit" if _to_float(txn.get("debit")) > 0 else "Credit"
    return f"{redacted} ({direction})"


def _to_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0
