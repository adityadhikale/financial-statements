"""
Gemini categorizer. Receives only redacted descriptions (see redact.py), never amounts,
dates, balances, account details or names. The API key is read from the environment.

Environment variables:
    GEMINI_API_KEY    required, set on your own machine (never in the code or the repo)
    AI_CA_GEMINI_MODEL  optional, default below; use any Gemini model you have access to
"""
import json
import os
from typing import Any, Dict, List, Optional

import requests

DEFAULT_MODEL = "gemini-3.8-flash"
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
ALLOWED_STATEMENT_TYPES = {"P&L", "Balance Sheet"}
ALLOWED_ACCOUNT_TYPES = {"Income", "Expense", "Asset", "Liability", "Equity"}
BATCH_SIZE = 40
TIMEOUT_SECONDS = 60

PROMPT_HEADER = (
    "You classify bank transactions for a small business's accounts. Each item is a short, "
    "partly redacted description; [X] marks removed words. Direction is Debit (money out) "
    "or Credit (money in). For each numbered item, return a JSON array of objects with keys: "
    '"id" (the item number), "category" (a short account head such as "Office Rent", "Salary", '
    '"Sales", "Bank Charges", "Vendor Payment", "Interest Income"), "statement_type" '
    '("P&L" or "Balance Sheet"), "account_type" ("Income", "Expense", "Asset", "Liability" '
    'or "Equity"). If an item is unclear, use category "Uncategorized" and account_type '
    '"Expense" for Debit or "Income" for Credit. Return only the JSON array.\n\nItems:\n'
)


class GeminiError(RuntimeError):
    pass


ENV_FILE = os.path.join(os.path.dirname(__file__), "..", "..", ".env")


def _read_env_file() -> Dict[str, str]:
    """Simple KEY=VALUE reader for the local .env file (no extra package needed)."""
    values: Dict[str, str] = {}
    try:
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return values


def _setting(name: str, default: str = "") -> str:
    """Environment variable first, then the local .env file."""
    return (os.getenv(name) or _read_env_file().get(name) or default).strip()


def _api_key() -> str:
    key = _setting("GEMINI_API_KEY")
    if not key:
        raise GeminiError("GEMINI_API_KEY is not set. Add it to the .env file in the project folder.")
    return key


def _valid(item: Dict[str, Any]) -> bool:
    return (
        isinstance(item.get("category"), str)
        and 0 < len(item["category"]) <= 60
        and item.get("statement_type") in ALLOWED_STATEMENT_TYPES
        and item.get("account_type") in ALLOWED_ACCOUNT_TYPES
    )


def classify_items(items: List[str]) -> List[Optional[Dict[str, str]]]:
    """
    items: already-redacted texts with their direction, e.g. "[X] trf [X] (Debit)".
    Returns one result per item, or None when the reply for that item was missing or invalid.
    """
    model = _setting("AI_CA_GEMINI_MODEL", DEFAULT_MODEL)
    results: List[Optional[Dict[str, str]]] = [None] * len(items)

    for start in range(0, len(items), BATCH_SIZE):
        batch = items[start:start + BATCH_SIZE]
        numbered = "\n".join(f"{i + 1}. {text}" for i, text in enumerate(batch))
        body = {
            "contents": [{"parts": [{"text": PROMPT_HEADER + numbered}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
        }
        response = requests.post(
            ENDPOINT.format(model=model),
            headers={"x-goog-api-key": _api_key(), "Content-Type": "application/json"},
            json=body,
            timeout=TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            raise GeminiError(f"Gemini returned HTTP {response.status_code}")

        text = response.json()["candidates"][0]["content"]["parts"][0]["text"]
        try:
            replies = json.loads(text)
        except json.JSONDecodeError:
            continue  # leave this batch to the keyword rules
        if not isinstance(replies, list):
            continue

        for reply in replies:
            if not isinstance(reply, dict):
                continue
            try:
                idx = int(reply.get("id")) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(batch) and _valid(reply):
                results[start + idx] = {
                    "category": reply["category"],
                    "statement_type": reply["statement_type"],
                    "account_type": reply["account_type"],
                }
    return results
