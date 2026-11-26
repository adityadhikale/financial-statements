# AI CA - Accountant for MSMEs

## Overview
AI CA is an intelligent accounting assistant designed for MSMEs (Micro, Small, and Medium Enterprises). It automates the process of converting bank statements into financial reports like Profit & Loss (P&L) statements and Balance Sheets.

## Features
- **Any Currency**: Detects the currency from the statement (INR, AED/Dhs, USD, SAR, QAR, EUR, GBP, and more) or accepts any ISO code you enter. Reports are never converted: they stay in the statement's own currency.
- **Bank Statement Parsing**: Supports PDF, Excel, and CSV formats.
- **Transaction Normalization**: Cleans and standardizes transaction data. Handles currency symbols, `(1,234)` negatives, Dr/Cr columns, signed amount columns, and DD/MM or MM/DD dates.
- **Data Checks**: Warns when the running balance does not match the transactions, or when dates are out of order.
- **Excel Export**: Downloads one workbook. The "Financial Statements" sheet shows the P&L and Balance Sheet side by side, one block per currency, followed by the Transactions, Accounts, and Review sheets.
- **Transaction Categorization**: Two methods, chosen in the UI sidebar:
  - **Rules (default)**: keyword rules, fully offline, no model needed.
  - **Gemini (optional)**: Google's Gemini API, used only for transaction categories. Before sending, every description is redacted: only generic business words are kept (see `backend/categorization/redact.py`). Names, reference numbers, amounts, dates, balances and account details are never sent. Replies are checked, and anything invalid falls back to the rules.
- **Financial Reporting**: Generates P&L and Balance Sheets based on categorized data.
- **Privacy First**: Everything runs locally by default. Only if you choose the optional Gemini method are redacted, generic transaction words sent out.

## Prerequisites
- Python 3.10+
- Optional, for the Gemini method only: a Gemini API key.

### Gemini configuration (optional)
Set these on your own machine. Do not put the key in the code or commit it.
- `GEMINI_API_KEY` (required for the Gemini option)
- `AI_CA_GEMINI_MODEL` (optional; default `gemini-3.8-flash`)

In PowerShell: `setx GEMINI_API_KEY "your-key"`, then open a new terminal.

## Setup

1.  **Clone the repository** (if not already done).
2.  **Create a virtual environment** (recommended):
    ```bash
    python -m venv .venv
    # Windows
    .\venv\Scripts\activate
    # Linux/Mac
    source .venv/bin/activate
    ```
3.  **Install Dependencies**:
    ```bash
    pip install -r requirements.txt
    ```

## Quick start: input and output folders

1. Put the bank statements (PDF, CSV, XLSX, XLS; any bank, any number of accounts and currencies) in `input/`.
2. Run:
   ```bash
   python run.py --profile individual
   ```
   or `--profile business` for a company.
3. Open the workbook in `output/` (`Financial_Statements_<date>_<time>.xlsx`).
4. Teach it: on the **Payees** sheet, fill in "Your category" for payees it got wrong. Save the workbook and run:
   ```bash
   python run.py --learn output/Financial_Statements_<date>_<time>.xlsx
   ```
   Then run `python run.py` again.

Other options:
- `--currency AED`: the currency to use when a statement does not show its own (default INR).
- `--no-dayfirst`: dates are MM/DD.
- `--method gemini`: categorise with Gemini instead of the offline rules.
- `--with-balance-sheet`: also build the Schedule III Balance Sheet sheets.
- A combined view in one currency needs `input/fx_rates.json`, for example `{"base": "INR", "rates": {"USD": 83.2}}`.

### How it works
1. **Read.** Each file is read into date, narration, debit, credit and balance. A statement with no transactions is reported as such.
2. **Enrich.** The payee is read from the narration (UPI, IMPS, NEFT, RTGS, card, ATM, transfer wording) and marked as a merchant, a person or the account holder. The holder's name is read from the statements themselves.
3. **Sort.** Each transaction gets a category from these layers, first match wins:
   1. own-account transfer
   2. job rules (`input/user_rules.json`)
   3. learned payees (`input/payee_categories.csv`, then the shared `data/learned_merchants.csv`)
   4. structural wording (salary, interest, fees, loans, cards, refunds, cash)
   5. merchant rules on the payee name
   6. a person
   7. merchant rules on the whole narration
   8. fallback

   The Transactions sheet shows why each row got its category ("Why").
4. **Calculate.** Categories roll up into P&L heads, by month (cash basis).
   - **Individual:** salary, business, investment income, rent, other income; housing, utilities, groceries, food, transport, shopping, health, education, subscriptions, insurance, domestic help, family support, charity, bank charges, taxes, cash, other.
   - **Business:** revenue, other income, purchases, gross profit, employee costs, rent, utilities, professional fees, marketing, software, travel, repairs, office, bank charges, finance costs, taxes.
5. **Report.** The workbook opens with:
   - **Profit & Loss:** heads × months + total, one block per currency.
   - **P&L Notes:** the categories and people behind each line.
   - **Payees:** the learning sheet.

   Then come Accounts, Transactions, Review and FX Rates. Every amount is a live formula.

How the numbers are treated:
- **Refunds** reduce the expense they refund. They are not income.
- **Payments to and from people** (friends, splitting bills) are netted per person on one line, "Net payments to/(from) individuals", with the per-person detail in the notes.
- **Not income or expense:** own-account transfers, investments and property, and loans received or repaid. They are listed in a memo under the P&L.
- **Check:** each month's result + memo must equal the money in less money out on the statements. The check is shown on the P&L.
- **Unmatched items:** a transaction no rule matched goes to "Other expenses" when small. When it is large for that account (5% of the period's spending), it goes to "Unclassified" and the Review list.
- **Manual changes:** if you change a category in the UI editor, the row moves to the right head. "Remember these categories" saves the change for next time.

Run the tests with `python -m pytest -q`. They use synthetic data only.

## Running the Application

The application consists of a FastAPI backend and a Streamlit frontend. The UI can also load every statement in `input/` with one button. It reads `input/opening_balances.json` and saves each generated workbook to `output/`.

### 1. Start the Backend
Open a terminal and run:
```bash
uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```
The backend API will be available at `http://localhost:8000`. It binds to localhost only, because it has no login.

### 2. Start the Frontend
Open a new terminal and run:
```bash
streamlit run frontend/app.py
```
The frontend UI will open in your browser (typically at `http://localhost:8501`).

## Usage
1.  Upload one or more bank statements (PDF, CSV, or Excel) via the Streamlit UI. Each file becomes an account card where you can set the account name and currency.
2.  Check the sidebar: day-first dates (on by default) and the currency. The currency is auto-detected; type a code to override it.
3.  Click "Process Statement" to parse and normalize transactions. If a required column (date, description, amount) is not recognized, pick it from the "Column mapping" section and click "Apply column mapping". Read any warnings.
4.  Click "Categorize" to assign categories to transactions.
5.  Edit categories manually if needed in the data editor.
6.  Click "Generate combined reports". You get one P&L and Balance Sheet per currency, in each account's own currency (never converted). If "Also show everything converted to one currency" is on, there is also a combined view in the base currency, using the fixed rates you enter in the sidebar. Nothing is looked up online.
7.  Check "Items to review": transfers matched between your accounts, own-account transfers that could not be paired, large items no rule matched, accounts whose statement does not reconcile, and the files that were left out.
8.  Click "Download Excel" for one workbook. Its first sheet, "Financial Statements", has the P&L by month and the Balance Sheet on one sheet: the base-currency view first, then one block per currency. The other sheets are Category Breakdown, Accounts (opening, credits, debits, unreconciled movement, closing), Transactions, Review, and FX Rates. Every figure is a live formula on the Transactions sheet.

**Statement style.** "Household / family office" reports a cash-flow P&L: inflows, living expenses, charity, family support, net surplus, then capital outlays (property, investments), which are assets on the Balance Sheet, not expenses. "Business (MSME)" keeps the original business categories.

**Job-specific rules (optional).** The tool works for any client with its built-in rules, and it reads the account holder's name from each statement, so transfers between the holder's own accounts are recognised automatically. To add rules for one job's payees, put them in `input/user_rules.json` next to that job's statements (git-ignored, never shared between jobs): `own_names` (transfers naming you are your own-account transfers), `rules` (regex, category, direction), and `review_threshold` per currency. Bank narrations put reference numbers and times between words, so use `.*` between words in a pattern. Unmatched small amounts go to "General Household & Living Spend"; unmatched large amounts are kept as "Uncategorized" and listed for review.

**Excluding a file.** Every uploaded file is used. To leave one out (for example a forecast), set its source type to "Exclude" in the UI.

**Unreconciled movement.** If a statement's closing balance differs from opening + credits - debits (for example Wio "Spaces" movements that are not listed), the difference is shown as "Unreconciled bank movements" in equity and on the Review list, so the Balance Sheet still balances and the gap is visible.

**Privacy.** Uploaded statements are read from a temporary folder and deleted immediately. `data/uploads/`, `input/`, `output/`, `*.pdf` and `*.xlsx` are git-ignored.

**Transfer matching:** Transfers between your own accounts are matched when the amount is the same, the direction is opposite, the accounts differ, and the dates are within 3 days. Matched transfers are excluded from the P&L and Balance Sheet. Only accounts in the same currency are matched. Transfers that name you but cannot be paired are booked as "Internal Transfer" in equity and shown in the P&L memo.
