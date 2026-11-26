import json
import os
from datetime import datetime

import requests
import pandas as pd
import streamlit as st

st.set_page_config(page_title="AI CA - Accountant", layout="wide")

API_URL = "http://localhost:8000"
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INPUT_DIR = os.path.join(PROJECT_ROOT, "input")
OUTPUT_DIR = os.path.join(PROJECT_ROOT, "output")
STATEMENT_EXTENSIONS = (".pdf", ".csv", ".xlsx", ".xls")
MAP_FIELDS = [
    ("date", "Date column"),
    ("description", "Description / narration column"),
    ("debit", "Debit (money out) column"),
    ("credit", "Credit (money in) column"),
    ("amount", "Single signed amount column (if no debit/credit)"),
    ("balance", "Balance column (optional)"),
]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SOURCE_TYPES = {
    "Auto-detect": None,
    "Bank statement": "statement",
    "Receipts log (no bank balance)": "income_log",
    "Exclude (forecast or not a statement)": "exclude",
}
# Fixed rates to the base currency. Pegs are official; others are the user's to confirm.
DEFAULT_RATES = {"AED": 1.0, "USD": 3.6725, "SAR": 0.9793, "INR": 0.044}

st.title("🤖 AI Chartered Accountant")
st.markdown("### Bank statements to P&L and Balance Sheet: per currency, plus one combined view")

# ---- Sidebar ---------------------------------------------------------------
st.sidebar.header("Configuration")
profile_label = st.sidebar.selectbox(
    "Statement style",
    ["Individual / family", "Business (MSME)"],
)
profile = "business" if profile_label.startswith("Business") else "individual"
method_label = st.sidebar.selectbox(
    "Categorization method",
    ["Rules (offline, no AI)", "Gemini (redacted descriptions only)"],
)
method = "gemini" if method_label.startswith("Gemini") else "rules"
if method == "gemini":
    st.sidebar.caption("Only redacted descriptions and debit/credit are sent. "
                       "Names, numbers, amounts, dates and balances are not.")
dayfirst = st.sidebar.checkbox("Dates are DD/MM/YYYY (day first)", value=True)

# ---- Session state ---------------------------------------------------------
if "accounts" not in st.session_state:
    st.session_state.accounts = []      # one entry per uploaded statement
if "consolidated" not in st.session_state:
    st.session_state.consolidated = None


def clean_records(df: pd.DataFrame) -> list:
    return df.astype(object).where(pd.notna(df), None).to_dict(orient="records")


def apply_normalize(entry: dict, data: dict) -> None:
    entry["transactions"] = data.get("transactions", [])
    entry["mapping"] = data.get("mapping", {})
    entry["missing"] = data.get("missing", [])
    entry["warnings"] = data.get("warnings", [])


def effective_currency(entry: dict) -> str:
    return (entry.get("currency_override") or entry.get("detected_currency") or "UNKNOWN").upper()


# Base-currency view: one fixed rate per currency, set by the user
st.sidebar.subheader("Combined view in one currency")
show_base = st.sidebar.checkbox("Also show everything converted to one currency", value=True)
base_ccy = st.sidebar.text_input("Base currency (ISO code)", value="AED").strip().upper() or "AED"
fx_rates = {}
if show_base:
    st.sidebar.caption("Fixed rates you control: how many units of the base currency equal 1 unit of each "
                       "currency. Nothing is looked up online. Per-currency reports are never converted.")
    in_use = sorted({effective_currency(a) for a in st.session_state.accounts} - {base_ccy, "UNKNOWN"})
    for ccy in in_use:
        default = DEFAULT_RATES.get(ccy, 0.0)
        fx_rates[ccy] = st.sidebar.number_input(f"1 {ccy} = ? {base_ccy}", min_value=0.0, value=float(default),
                                                format="%.4f", key=f"fx_{ccy}_{base_ccy}")


def account_payload() -> list:
    return [{"name": a["name"], "currency": effective_currency(a), "transactions": a["transactions"],
             "account_key": a.get("account_key"), "source_type": a.get("source_type")}
            for a in st.session_state.accounts if a["transactions"]]


def opening_balances():
    """input/opening_balances.json, if the user has created one."""
    path = os.path.join(INPUT_DIR, "opening_balances.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return {k: v for k, v in data.items() if not str(k).startswith("_")}
    except (OSError, ValueError) as e:
        st.sidebar.error(f"input/opening_balances.json could not be read: {e}")
        return None


def holder_names() -> list:
    """Account holder names read from the uploaded statements (own-account transfers)."""
    names = []
    for a in st.session_state.accounts:
        for n in (a.get("parser_info") or {}).get("holders") or []:
            if n.lower() not in (x.lower() for x in names):
                names.append(n)
    return names


def request_body() -> dict:
    body = {"accounts": account_payload(), "profile": profile, "base": base_ccy,
            "opening_balances": opening_balances()}
    if show_base:
        body["fx_rates"] = {c: r for c, r in fx_rates.items() if r and r > 0}
    return body


def add_statement(name: str, content: bytes, mime: str, errors: list) -> None:
    """Send one statement to the backend and add it as an account card."""
    try:
        files = {"file": (name, content, mime)}
        response = requests.post(f"{API_URL}/upload", files=files, params={"dayfirst": dayfirst})
        if response.status_code != 200:
            errors.append(f"{name}: {response.text}")
            return
        data = response.json()
        sections = data.get("sections") or []
        # One file can hold several currency accounts (e.g. Wio AED, USD, GBP): one card each
        parts = [s for s in sections if s.get("transactions")] if len(sections) > 1 else [None]
        for section in parts or [None]:
            entry = {
                "file": name if section is None else f"{name} [{section['currency']}]",
                "name": (section or {}).get("name") or data.get("suggested_name") or name.rsplit(".", 1)[0],
                "detected_currency": (section or {}).get("currency") or data.get("currency"),
                "currency_override": "",
                "source_type": None,
                "headers": data.get("headers", []),
                "raw_rows": [] if section else data.get("raw_rows", []),
                "parser_info": data.get("parser_info", {}),
            }
            key = (entry["parser_info"] or {}).get("account_number")
            entry["account_key"] = f"{key}:{entry['detected_currency']}" if key and section else key
            apply_normalize(entry, section or data)
            st.session_state.accounts.append(entry)
    except Exception as e:
        errors.append(f"{name}: connection error: {e}")


# ---- Upload ----------------------------------------------------------------
uploads = st.file_uploader("Upload bank statements (PDF, Excel, CSV). You can select several.",
                           type=["pdf", "xlsx", "xls", "csv"], accept_multiple_files=True)

for message in st.session_state.pop("upload_errors", []):
    st.error(message)

in_folder = sorted(n for n in (os.listdir(INPUT_DIR) if os.path.isdir(INPUT_DIR) else [])
                   if n.lower().endswith(STATEMENT_EXTENSIONS) and not n.startswith(("~$", ".")))
col_a, col_b = st.columns(2)
process_uploads = bool(uploads) and col_a.button("Process statements")
process_folder = col_b.button(f"Load statements from the input folder ({len(in_folder)} file(s))",
                              disabled=not in_folder)

if process_uploads or process_folder:
    known = {a["file"] for a in st.session_state.accounts}
    errors = []
    if process_uploads:
        for uploaded in uploads:
            if uploaded.name not in known:
                with st.spinner(f"Reading {uploaded.name}..."):
                    add_statement(uploaded.name, uploaded.getvalue(), uploaded.type, errors)
    if process_folder:
        for name in in_folder:
            if name not in known:
                with st.spinner(f"Reading {name}..."):
                    with open(os.path.join(INPUT_DIR, name), "rb") as f:
                        add_statement(name, f.read(), "application/octet-stream", errors)
    st.session_state.consolidated = None
    st.session_state["upload_errors"] = errors
    st.rerun()  # shows the exchange-rate inputs for the currencies just uploaded

# ---- Accounts --------------------------------------------------------------
if st.session_state.accounts:
    st.subheader("Accounts")
    st.caption("Files for the same account number (for example two statement periods) are merged into one "
               "account. Every file is used unless you set its source type to Exclude.")
    for i, entry in enumerate(st.session_state.accounts):
        cur = effective_currency(entry)
        with st.expander(f"{entry['name']}  ·  {cur}  ·  {len(entry['transactions'])} transactions",
                         expanded=bool(entry["missing"])):
            c1, c2, c3, c4 = st.columns([2, 1, 2, 1])
            entry["name"] = c1.text_input("Account name", value=entry["name"], key=f"name_{i}")
            entry["currency_override"] = c2.text_input(
                "Currency (ISO code)", value=entry["currency_override"], key=f"cur_{i}",
                help=f"Detected: {entry['detected_currency'] or 'not found'}. Any code, e.g. INR, AED, USD.",
            ).strip().upper()
            labels = list(SOURCE_TYPES)
            current = next((k for k, v in SOURCE_TYPES.items() if v == entry.get("source_type")), labels[0])
            choice = c3.selectbox("Source type", labels, index=labels.index(current), key=f"src_{i}")
            entry["source_type"] = SOURCE_TYPES[choice]
            if c4.button("Remove", key=f"rm_{i}"):
                st.session_state.accounts.pop(i)
                st.session_state.consolidated = None
                st.rerun()

            info = entry.get("parser_info") or {}
            if info:
                parts = [f"read by {info.get('method', '?')}"]
                if info.get("opening_balance") is not None:
                    parts.append(f"opening balance {info['opening_balance']:,.2f}")
                if info.get("reversed"):
                    parts.append("listed newest first (reordered to date order)")
                if info.get("balance_rebuilt"):
                    parts.append("running balance rebuilt from the printed balance")
                st.caption("; ".join(parts))

            for w in entry["warnings"]:
                st.warning(f"{entry['file']}: {w}")

            if entry["missing"]:
                options = ["(auto-detect)"] + [str(h) for h in entry["headers"]]
                picks = {}
                cols = st.columns(3)
                for k, (key, label) in enumerate(MAP_FIELDS):
                    current_col = entry["mapping"].get(key)
                    index = options.index(current_col) if current_col in options else 0
                    picks[key] = cols[k % 3].selectbox(label, options, index=index, key=f"map_{i}_{key}")
                if st.button("Apply column mapping", key=f"apply_{i}"):
                    column_map = {k: v for k, v in picks.items() if v != "(auto-detect)"}
                    response = requests.post(f"{API_URL}/normalize", json={"rows": entry["raw_rows"],
                                                                           "column_map": column_map},
                                             params={"dayfirst": dayfirst})
                    if response.status_code == 200:
                        apply_normalize(entry, response.json())
                        st.rerun()
                    else:
                        st.error(response.text)

            if entry["transactions"]:
                edited = st.data_editor(pd.DataFrame(entry["transactions"]), key=f"ed_{i}", num_rows="fixed")
                entry["transactions"] = clean_records(edited)

    if st.button("Categorize all accounts"):
        with st.spinner(f"Categorizing ({method})..."):
            for entry in st.session_state.accounts:
                if not entry["transactions"]:
                    continue
                response = requests.post(f"{API_URL}/categorize",
                                         json={"transactions": entry["transactions"],
                                               "currency": effective_currency(entry),
                                               "own_names": holder_names()},
                                         params={"method": method, "profile": profile})
                if response.status_code == 200:
                    rows = response.json()["transactions"]
                    for r in rows:
                        r["auto_category"] = r.get("category")  # to see later what the user changed
                    entry["transactions"] = rows
                else:
                    st.error(f"{entry['file']}: {response.text}")
        st.session_state.consolidated = None
        st.rerun()

    if st.button("Remember these categories",
                 help="Every payee whose category you changed in the tables above is remembered: for this job "
                      "(input/payee_categories.csv) and, for merchants, for every job."):
        changed = {}
        for entry in st.session_state.accounts:
            for r in entry["transactions"]:
                if r.get("auto_category") and r.get("category") != r.get("auto_category") \
                        and r.get("counterparty_key"):
                    changed[r["counterparty_key"]] = {"counterparty_key": r["counterparty_key"],
                                                      "counterparty": r.get("counterparty") or "",
                                                      "kind": r.get("counterparty_kind") or "",
                                                      "category": r["category"]}
        if not changed:
            st.info("No category was changed in the tables above.")
        else:
            response = requests.post(f"{API_URL}/learn", json={"payees": list(changed.values())})
            if response.status_code == 200:
                d = response.json()
                st.success(f"Remembered {d['job']} payee(s) for this job; {d['shared']} merchant(s) for every job.")
            else:
                st.error(response.text)

    if st.button("Generate combined reports", type="primary"):
        response = requests.post(f"{API_URL}/consolidate", json=request_body())
        if response.status_code == 200:
            st.session_state.consolidated = response.json()
            st.session_state.saved_path = None  # a new result is saved to output/ once
        else:
            st.error(response.text)


def render_pnl(cur: str, pnl: dict, accounts: list, note: str = "") -> None:
    """The P&L by month in `cur`: income, expenses, individuals, result, memo and the bank check."""
    h = pnl.get("heads") or {}
    if not h:
        st.warning("This result has no P&L by head. Generate the reports again.")
        return
    if note:
        st.write(note)
    months = h["months"]
    rows = []

    def add(label: str, values: dict, bold: bool = False) -> None:
        row = {"Particulars": f"**{label}**" if bold else label}
        row.update({m: values.get(m, 0.0) for m in months})
        row["Total"] = sum(values.get(m, 0.0) for m in months)
        rows.append(row)

    def section(title: str, names: list) -> dict:
        present = [n for n in names if n in h["lines"]]
        total = {m: sum(h["lines"][n].get(m, 0.0) for n in present) for m in months}
        if present:
            add(title, {}, bold=True)
            for n in present:
                add("   " + n, h["lines"][n])
            add("Total " + title.lower(), total, bold=True)
        return total

    layout, kinds = h["layout"], h["kinds"]
    income = section("Income", layout["income"] + [n for n in h["lines"] if kinds.get(n) == "income"
                                                    and n not in layout["income"]])
    cost = section("Cost of sales", layout["cost"])
    expense = section("Expenses", layout["expense"] + [n for n in h["lines"] if kinds.get(n) == "expense"
                                                       and n not in layout["cost"] + layout["expense"]])
    indiv = {m: sum(h["lines"].get(n, {}).get(m, 0.0) for n in layout["individuals"]) for m in months}
    if any(indiv.values()):
        add(layout["individuals"][0], indiv)
    add("Surplus / (deficit)" if layout["individuals"] else "Net profit / (loss)",
        {m: income[m] - cost[m] - expense[m] - indiv[m] for m in months}, bold=True)
    memo = [n for n in layout["memo"] if n in h["lines"]]
    if memo:
        add("Memo: not in the P&L (net in +, out -)", {}, bold=True)
        for n in memo:
            add("   " + n, h["lines"][n])
    st.subheader(f"Profit & Loss ({cur})")
    table = pd.DataFrame(rows).set_index("Particulars")
    st.dataframe(table.style.format("{:,.2f}"), use_container_width=True)
    diff = sum(h["check"].values())
    st.caption(f"{h['classified_share']:.0%} of spending classified automatically. Check against the bank "
               f"statements: {'OK' if abs(diff) < 0.01 else f'difference {diff:,.2f}'}.")
    if h.get("persons"):
        with st.expander("Payments to / (from) individuals, per person"):
            st.dataframe(pd.DataFrame([{"Person": p["name"], "Sent": p["sent"], "Received": p["received"],
                                        "Net": p["net"]} for p in h["persons"].values()]))
    if accounts:
        st.write("Accounts")
        acc = pd.DataFrame(accounts)
        keep = [c for c in ("name", "opening", "credits", "debits", "unreconciled", "closing") if c in acc]
        st.dataframe(acc[keep])


# ---- Combined reports ------------------------------------------------------
result = st.session_state.consolidated
if result:
    st.header("Combined reports")
    for item in result.get("excluded", []):
        st.info(f"Left out: **{item['name']}** ({item['rows']} rows). {item['reason']}")
    fx = result.get("fx") or {}
    if fx.get("missing"):
        st.warning(f"No rate for {', '.join(fx['missing'])}: left out of the {fx['base']} combined view.")

    currencies = list(result["currencies"].keys())
    base_view = result.get("base")
    tab_names = ([f"{fx['base']} combined"] if base_view else []) + currencies
    tabs = st.tabs(tab_names)
    offset = 0
    if base_view:
        with tabs[0]:
            rates = ", ".join(f"1 {c} = {r:g} {fx['base']}" for c, r in fx["rates"].items() if c != fx["base"])
            st.caption(f"All currencies converted at fixed rates ({rates or 'single currency'}). "
                       f"The per-currency tabs are in each account's own currency.")
            render_pnl(fx["base"], base_view["pnl"], base_view["accounts"])
        offset = 1
    for tab, cur in zip(tabs[offset:], currencies):
        data = result["currencies"][cur]
        with tab:
            render_pnl(cur, data["pnl"], data["accounts"],
                        note=f"Transfers between your accounts matched and excluded: **{data['transfers_matched']}**")
            if data["review"]:
                st.subheader("Items to review")
                st.dataframe(pd.DataFrame(data["review"]))

    export = requests.post(f"{API_URL}/export/excel", json=request_body())
    if export.status_code == 200:
        if not st.session_state.get("saved_path"):
            os.makedirs(OUTPUT_DIR, exist_ok=True)
            path = os.path.join(OUTPUT_DIR, f"Financial_Statements_{datetime.now():%Y-%m-%d_%H%M%S}.xlsx")
            with open(path, "wb") as f:
                f.write(export.content)
            st.session_state.saved_path = path
        st.success(f"Saved to {os.path.relpath(st.session_state.saved_path, PROJECT_ROOT)}")
        st.download_button("Download Excel (Schedule III statements, notes, monthly cash flow)",
                           data=export.content, file_name="financial_statements.xlsx", mime=XLSX)
    else:
        st.error(export.text)
