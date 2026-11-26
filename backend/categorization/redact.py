"""
Allow-list redaction for the external categorizer.

Only words from ALLOWED_WORDS survive. Every other word (names, reference numbers,
card or account fragments, anything unknown) becomes [X]. Amounts, dates, balances and
account details are never part of the text that is sent.
"""
import re
from typing import List

ALLOWED_WORDS = {
    # income and receipts
    "salary", "payroll", "sales", "sale", "invoice", "client", "customer", "receipt", "refund",
    "interest", "coupon", "coupons", "sukuk", "redemption", "capital", "dividend", "commission",
    "advance", "deposit", "credit", "debit", "reversal", "tax",
    # expenses
    "rent", "lease", "electricity", "internet", "water", "gas", "broadband", "mobile", "phone",
    "utility", "utilities", "fuel", "petrol", "diesel", "travel", "uber", "flight", "hotel",
    "airbnb", "restaurant", "food", "insurance", "gst", "fee", "fees", "charge", "charges",
    "emi", "loan", "subscription", "software", "aws", "cloud", "hosting", "amc", "maintenance",
    "stationery", "supplies", "office", "renovation", "equipment", "laptop", "computer",
    "furniture", "education", "course", "training", "medical", "advertising", "marketing",
    "vendor", "purchase", "pos", "atm", "card",
    # payment channels and bank words
    "transfer", "trf", "neft", "imps", "rtgs", "upi", "swift", "telex", "bank", "payment",
    "withdrawal", "cash", "fd", "sip", "mutual", "fund", "investment", "opening", "balance",
    "closing", "statement", "view", "account", "to", "from", "for", "and", "of", "the",
    # common currency words (not amounts)
    "usd", "aed", "inr", "sar", "qar", "eur", "gbp",
}

PLACEHOLDER = "[X]"


def redact(description: str) -> str:
    """Return the description with every non-allow-listed word replaced by [X]."""
    if not description:
        return ""
    out: List[str] = []
    for token in str(description).split():
        core = re.sub(r"[^A-Za-z]", "", token).lower()
        # keep only pure words: no digits or symbols inside the token
        is_plain_word = bool(core) and re.fullmatch(r"[A-Za-z]+", token.strip(".,;:()-/")) is not None
        if is_plain_word and core in ALLOWED_WORDS:
            word = core
        else:
            word = PLACEHOLDER
        if word == PLACEHOLDER and out and out[-1] == PLACEHOLDER:
            continue  # collapse runs of unknown words
        out.append(word)
    return " ".join(out)
