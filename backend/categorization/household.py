"""
Household / family-office categorization profile.

Cash-flow view of a household: inflows, living expenses, charity, family support, taxes,
capital outlays (assets), borrowings (liabilities) and transfers between the owner's own
accounts.

Two layers of rules:
  1. Generic rules in this file (public merchants and wording used by banks in India, the
     UAE and elsewhere).
  2. Optional rules for one job in input/user_rules.json (git-ignored): own names, family,
     payees, investment platforms. Nothing personal is stored in the repository.

user_rules.json format:
  {
    "own_names": ["jane doe"],                      # transfers naming these are own-account transfers
    "rules": [{"match": "regex", "category": "Family Support & Remittances", "direction": "debit"}],
    "review_threshold": {"AED": 5000}               # unmatched amounts at/above this go to review
  }
"""
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

PROFILE_NAME = "individual"  # "household" is the old name of this profile and still accepted


def normalize_profile(profile: Optional[str]) -> str:
    """'business' or 'individual' ('household' and anything else = individual)."""
    return "business" if str(profile or "").lower() == "business" else PROFILE_NAME

# Order in which groups appear on the P&L
GROUP_INFLOWS = "Cash Inflows"
GROUP_LIVING = "Living Expenses"
GROUP_CHARITY = "Charity & Religious"
GROUP_FAMILY = "Family Support"
GROUP_TAX = "Taxes"
GROUP_CAPITAL = "Capital Outlays"
GROUP_BORROWINGS = "Borrowings"
GROUP_TRANSFERS = "Internal Transfers"
GROUP_ORDER = [GROUP_INFLOWS, GROUP_LIVING, GROUP_CHARITY, GROUP_FAMILY, GROUP_TAX, GROUP_CAPITAL,
               GROUP_BORROWINGS, GROUP_TRANSFERS]

# category -> (group, statement_type, account_type)
CATEGORIES: Dict[str, Tuple[str, str, str]] = {
    # Inflows
    "Salary & Employment Income": (GROUP_INFLOWS, "P&L", "Income"),
    "Business & Professional Inflows": (GROUP_INFLOWS, "P&L", "Income"),
    "Investment Returns & Coupons": (GROUP_INFLOWS, "P&L", "Income"),
    "Rental & Property Inflows": (GROUP_INFLOWS, "P&L", "Income"),
    "Other Receipts, Refunds & Tax Credits": (GROUP_INFLOWS, "P&L", "Income"),
    # Living expenses
    "Housing & Accommodation": (GROUP_LIVING, "P&L", "Expense"),
    "Utilities & Telecom": (GROUP_LIVING, "P&L", "Expense"),
    "Groceries & Household Supplies": (GROUP_LIVING, "P&L", "Expense"),
    "Dining & Food Delivery": (GROUP_LIVING, "P&L", "Expense"),
    "Domestic Staff & Household Services": (GROUP_LIVING, "P&L", "Expense"),
    "Travel & Transportation": (GROUP_LIVING, "P&L", "Expense"),
    "Education & Software Subscriptions": (GROUP_LIVING, "P&L", "Expense"),
    "Subscriptions & Digital Services": (GROUP_LIVING, "P&L", "Expense"),
    "Healthcare & Wellness": (GROUP_LIVING, "P&L", "Expense"),
    "Insurance Premiums": (GROUP_LIVING, "P&L", "Expense"),
    "Shopping & Retail Purchases": (GROUP_LIVING, "P&L", "Expense"),
    "Government, Visa & Processing": (GROUP_LIVING, "P&L", "Expense"),
    "Banking & Financial Fees": (GROUP_LIVING, "P&L", "Expense"),
    "Cash Withdrawals": (GROUP_LIVING, "P&L", "Expense"),
    "Credit Card Spends (not itemised)": (GROUP_LIVING, "P&L", "Expense"),
    "Payments to Individuals": (GROUP_LIVING, "P&L", "Expense"),
    "General Household & Living Spend": (GROUP_LIVING, "P&L", "Expense"),
    # Other outflows
    "Charity & Religious Giving": (GROUP_CHARITY, "P&L", "Expense"),
    "Family Support & Remittances": (GROUP_FAMILY, "P&L", "Expense"),
    "Taxes Paid": (GROUP_TAX, "P&L", "Expense"),
    # Capital outlays are assets, not expenses. A credit (sale, maturity, redemption) reduces them.
    "Real Estate & Capital Outlays": (GROUP_CAPITAL, "Balance Sheet", "Asset"),
    "Investments Made": (GROUP_CAPITAL, "Balance Sheet", "Asset"),
    "Investment Redemptions": (GROUP_CAPITAL, "Balance Sheet", "Asset"),
    # Borrowings: a loan received increases them, an EMI reduces them
    "Loans Received": (GROUP_BORROWINGS, "Balance Sheet", "Liability"),
    "Loan Repayments (EMI)": (GROUP_BORROWINGS, "Balance Sheet", "Liability"),
    # Money moved between the owner's own accounts that could not be paired
    "Internal Transfer": (GROUP_TRANSFERS, "Balance Sheet", "Equity"),
    # Large items nothing matched: kept on the statement but listed for review
    "Uncategorized Expense": (GROUP_LIVING, "P&L", "Expense"),
    "Uncategorized Income": (GROUP_INFLOWS, "P&L", "Income"),
}

# Balance Sheet head of each asset / liability category (opening_balances.json uses these heads)
BS_HEADS: Dict[str, str] = {
    "Real Estate & Capital Outlays": "Property",
    "Investments Made": "Investments",
    "Investment Redemptions": "Investments",
    "Loans Received": "Loans",
    "Loan Repayments (EMI)": "Loans",
}

# ---- P&L heads (level 2 of the chart of accounts) ---------------------------------------
# Rules assign a category (level 3); the P&L reports heads. The order of these lists is the
# order of the lines on the P&L.
HEAD_INDIVIDUALS = "Net payments to/(from) individuals"
HEAD_UNCLASSIFIED = "Unclassified"
INDIVIDUAL_INCOME_HEADS = ["Salary & employment", "Business & professional", "Investment income",
                           "Rental income", "Other income"]
INDIVIDUAL_EXPENSE_HEADS = ["Housing", "Utilities & telecom", "Groceries & household", "Food & dining",
                            "Transport & travel", "Shopping", "Health", "Education", "Subscriptions & digital",
                            "Insurance", "Domestic help & services", "Family support", "Charity & religious",
                            "Bank & finance charges", "Taxes", "Cash withdrawals",
                            "Credit card bills (not itemised)", "Other expenses", HEAD_UNCLASSIFIED]
# Movements that are not income or expense: shown in a memo under the P&L
MEMO_OWN = "Own-account transfers"
MEMO_CAPITAL = "Capital: investments & property"
MEMO_FINANCING = "Financing: loans"
MEMO_HEADS = [MEMO_OWN, MEMO_CAPITAL, MEMO_FINANCING]

INDIVIDUAL_HEADS: Dict[str, str] = {
    "Salary & Employment Income": "Salary & employment",
    "Business & Professional Inflows": "Business & professional",
    "Investment Returns & Coupons": "Investment income",
    "Rental & Property Inflows": "Rental income",
    "Other Receipts, Refunds & Tax Credits": "Other income",
    "Uncategorized Income": "Other income",
    "Housing & Accommodation": "Housing",
    "Utilities & Telecom": "Utilities & telecom",
    "Groceries & Household Supplies": "Groceries & household",
    "Dining & Food Delivery": "Food & dining",
    "Travel & Transportation": "Transport & travel",
    "Shopping & Retail Purchases": "Shopping",
    "Healthcare & Wellness": "Health",
    "Education & Software Subscriptions": "Education",
    "Subscriptions & Digital Services": "Subscriptions & digital",
    "Insurance Premiums": "Insurance",
    "Domestic Staff & Household Services": "Domestic help & services",
    "Family Support & Remittances": "Family support",
    "Charity & Religious Giving": "Charity & religious",
    "Banking & Financial Fees": "Bank & finance charges",
    "Taxes Paid": "Taxes",
    "Cash Withdrawals": "Cash withdrawals",
    "Credit Card Spends (not itemised)": "Credit card bills (not itemised)",
    "Government, Visa & Processing": "Other expenses",
    "General Household & Living Spend": "Other expenses",
    "Uncategorized Expense": HEAD_UNCLASSIFIED,
    "Payments to Individuals": HEAD_INDIVIDUALS,
    "Internal Transfer": MEMO_OWN,
    "Inter-account transfer": MEMO_OWN,
    "Real Estate & Capital Outlays": MEMO_CAPITAL,
    "Investments Made": MEMO_CAPITAL,
    "Investment Redemptions": MEMO_CAPITAL,
    "Loans Received": MEMO_FINANCING,
    "Loan Repayments (EMI)": MEMO_FINANCING,
}

# (regex on lower-case description, category, direction). First match wins.
GENERIC_RULES: List[Tuple[str, str, str]] = [
    # --- own-account movements -------------------------------------------------------
    (r"\b(retn reason|returned (transfer|payment)|transfer returned)\b", "Internal Transfer", "any"),
    (r"\b(usd|aed|eur|gbp|inr) to (usd|aed|eur|gbp|inr)\b", "Internal Transfer", "any"),
    (r"\b(self transfer|own account|to self|by self|sweep (in|out)|auto ?sweep|fd sweep)\b", "Internal Transfer", "any"),
    # Wise: money moved between the currency balances of one Wise account; "from your account"
    (r"moved \| (to|from)\b|\bbalance_transaction\b|\b(from|to) your (own )?account\b", "Internal Transfer", "any"),
    (r"\b(from|to) (my |own )?(current|savings|salary|nre|nro|wallet) (account|a/?c)\b", "Internal Transfer", "any"),
    # --- categories Wise prints on its own statement: [KIND Category] -------------------
    (r"\[\w+ [^\]]*\binvestments\]", "Investments Made", "debit"),
    (r"\[\w+ [^\]]*\bcharity\]", "Charity & Religious Giving", "debit"),
    # --- bank fees (before everything else so "... charges" stays a fee) -----------------
    (r"\b(charges?|chgs?|chrg|swift|telex|account fees?|remittance service|corr charge|annual fee|"
     r"min(imum)? bal\w*|non[- ]maint\w*|sms alert|debit card fee|gst on charges|penalty|penal int\w*)\b",
     "Banking & Financial Fees", "debit"),
    (r"\bforeign transaction fee\b", "Banking & Financial Fees", "debit"),
    # --- borrowings --------------------------------------------------------------------
    (r"\b(loan disb\w*|disbursal|disbursement|loan credit|loan proceeds)\b", "Loans Received", "credit"),
    (r"\b(emi|loan emi|loan repay\w*|loan rec\w*|home loan|housing loan|car loan|auto loan|personal loan|"
     r"vehicle loan|lnpmt|loan inst\w*|ach d[- ].*(finance|loan)|nach.*(finance|loan)|bajaj fin\w*)\b",
     "Loan Repayments (EMI)", "debit"),
    # --- credit card bills (matched as a transfer when the card statement is uploaded) ---
    (r"\b(cred club|cred\b|credit card|card payment|cc payment|cc bill|card bill|card dues|"
     r"sbi ?card|amex|american express|billdesk.*card|autopay.*card|card autopay)\b",
     "Credit Card Spends (not itemised)", "debit"),
    # --- inflows ---------------------------------------------------------------------
    (r"\b(salary|sal cr|sal for|payroll|wages|stipend|bonus|pension)\b", "Salary & Employment Income", "credit"),
    (r"\b(coupons?|sukuk profit|dividend|div\b|profit paid|profit credit|interest credit|interest paid|"
     r"int\.? ?cr|int\.? ?pd|int\.? credited|sb int\w*|fd int\w*|td int\w*|int on|interest on)\b",
     "Investment Returns & Coupons", "credit"),
    # Principal coming back is not income: it reduces the investment
    (r"\b(capital redemption|redemption|redeem\w*|fd maturity|maturity proceeds|matured|td closure|"
     r"fd clos\w*|premature|sale of (shares|units)|mf red\w*|zerodha|groww|upstox|iccl|"
     r"indian clearing|nse clearing|cams|kfintech|karvy|paytm money)\b", "Investment Redemptions", "credit"),
    (r"\b(payoneer|consulting|consultancy|freelance|invoice|professional fees?|retainer|upwork|fiverr)\b",
     "Business & Professional Inflows", "credit"),
    (r"\b(airbnb|booking\.com|rent received|rental income|rent from|rent cr)\b", "Rental & Property Inflows", "credit"),
    (r"\b(itdtax|tax refund|it refund|refund|reversal|reimbursement|cashback|cash back|rev\b)\b",
     "Other Receipts, Refunds & Tax Credits", "credit"),
    (r"^ref\b", "Other Receipts, Refunds & Tax Credits", "credit"),
    # --- investments made ------------------------------------------------------------
    (r"\b(sip|mutual fund|mf\b|zerodha|groww|upstox|kite|iccl|indian clearing|nse clearing|bse ltd|cams|"
     r"kfintech|karvy|ppf|nps|fd booked|fd book\w*|fixed deposit|term deposit|td booking|new fd|"
     r"rd inst\w*|recurring deposit|sukuk|smallcase|paytm money|demat|ipo|asba|sgb|gold bond)\b",
     "Investments Made", "debit"),
    # --- taxes -----------------------------------------------------------------------
    (r"\b(income tax|advance tax|self assessment tax|tds|itns ?28\d|cbdt|oltas|tin-?nsdl|gst payment|"
     r"challan|property tax|municipal tax|house tax|egov tax)\b", "Taxes Paid", "debit"),
    # --- insurance (before healthcare so "star health" is insurance) -------------------
    (r"\b(insurance|premium|lic\b|lic of india|hdfc life|icici pru\w*|sbi life|max life|bajaj allianz|"
     r"star health|niva bupa|care health|policy ?bazaar|acko|go digit|tata aig|hdfc ergo|"
     r"new india assurance)\b", "Insurance Premiums", "debit"),
    # --- cash --------------------------------------------------------------------------
    (r"\b(atm|atw|nwd|cwdr|cash wdl|cash withdrawal|cash wd|self cheque|cash paid|eaw)\b",
     "Cash Withdrawals", "debit"),
    # --- living expenses -------------------------------------------------------------
    (r"\b(airbnb|hotel|hotels|apartments?|hostel|resort|kempinski|agoda|booking\.com|oyo|"
     r"bkg\*|rent|lease|lodging|nobroker|society maint\w*|maintenance charges|mygate)\b",
     "Housing & Accommodation", "debit"),
    (r"\b(e& digital|etisalat|du telecom|dewa|sewa|addc|aadc|turkcell|vodafone|airtel|jio|bsnl|vi\b|"
     r"electricity|electri\w*|brihanmumbai|best undertaking|water bill|broadband|internet|mb bill|utility|bescom|msedcl|mseb|tata power|"
     r"adani elec\w*|torrent power|bses|tneb|tangedco|kseb|cesc|mahanagar gas|igl|indane|hp gas|"
     r"bharat gas|gas bill|act fibernet|hathway|tata play|tata sky|dish ?tv|recharge|postpaid|prepaid)\b",
     "Utilities & Telecom", "debit"),
    (r"\b(carrefour\w*|lulu|spinneys|viva|majid al futtaim|all day ma\w*|best way|creek line|"
     r"hyperpure|grofers|blinkit|zepto|instamart|bigbasket|supermarket|grocer\w*|union coop|"
     r"waitrose|choithram|amazon grocery|amazon now|dmart|d mart|avenue supermarts|jiomart|"
     r"reliance (fresh|smart|retail)|more retail|spencer\w*|nature'?s basket|star bazaar|kirana)\b",
     "Groceries & Household Supplies", "debit"),
    (r"\b(talabat|keeta|hungerstat\w*|zomato|swiggy|noon food|deliveroo|restaurant|cafe|coffee|"
     r"bakery|la brioche|mcdonald\w*|kfc|pizza|domino\w*|burgers?|eatclub|hospitality|canteen|dhaba|mess|starbucks|tim hortons|dining|kitchen|"
     r"shawarma|darbar|acai|panda chin\w*|papparoti|sweets?|confectionery|kitopi|juice|grill|bbq|"
     r"barbeque|haldiram\w*|biryani|sandwich|catering|eatsure|chaayos)\b", "Dining & Food Delivery", "debit"),
    (r"\b(urban ?company|urbanclap|bubble|maids?|cleaning|laundry|housekeeping|domestic|driver salary|"
     r"cook|servant|nanny)\b", "Domestic Staff & Household Services", "debit"),
    (r"\b(careem|uber|ubr\*|ola|olacabs|rapido|taxi|rta|salik|nol|etihad|emirates|air arabia|flydubai|"
     r"indigo|interglobe|indian railways?|railways?|rail|bus|air india|vistara|akasa|spicejet|irctc|redbus|makemytrip|cleartrip|yatra|goibibo|"
     r"ixigo|fastag|fuel|petrol|diesel|adnoc|enoc|eppco|indian oil|iocl|hpcl|bpcl|shell|parking|metro|mmrda|mmrcl|bmtc|dtc|tfl|toll)\b",
     "Travel & Transportation", "debit"),
    (r"\b(italki|glossika|udemy|coursera|duolingo|tuition|school|college|university|academy|byju\w*|"
     r"vedantu|unacademy|skillshare|masterclass|books?|kindle|exam fee|course fee)\b",
     "Education & Software Subscriptions", "debit"),
    (r"\b(apple\.?com|apple|itunes|app store|google|play store|microsoft|netflix|spotify|hotstar|"
     r"jiohotstar|prime video|amazon prime|youtube|zee5|sonyliv|disney|hbo|subscription|software|saas|"
     r"openai|chatgpt|claude|anthropic|adobe|canva|dropbox|notion|zoom|fireflies|patreon|audible|"
     r"valve|steam|playstation|xbox|nintendo|epic games|riot games|meta verified|facebook|instagram|"
     r"whatsapp business|linkedin|upg\*paymen\w*)\b",
     "Subscriptions & Digital Services", "debit"),
    (r"\b(pharmacy|chemist|clinic|hospital|medical|dental|health|aster|medcare|optical\w*|opticians?|apollo|"
     r"1mg|pharmeasy|netmeds|medplus|practo|diagnostic\w*|path ?lab\w*|thyrocare)\b",
     "Healthcare & Wellness", "debit"),
    (r"\b(noon|amazon|amzn|myntra|firstcry|flipkart|ikea|namshi|shein|temu|mall|jackson tr\w*|"
     r"day to day|flora gifts?|ajio|nykaa|meesho|tata cliq|croma|reliance digital|decathlon|"
     r"lifestyle|westside|pantaloons|shoppers stop|tanishq|titan)\b", "Shopping & Retail Purchases", "debit"),
    (r"\b(amer|noqodi|desco|visa fee|evisa|immigration|government|ministry|tasheel|typing|passport|"
     r"vfs|rto|parivahan|stamp duty|registration fee|court fee)\b",
     "Government, Visa & Processing", "debit"),
    (r"\b(launchgood|charity|charitable|sadaqa\w*|zakat|donation|foundation|welfare|relief|masjid|mosque|"
     r"waqf|awqaf|islamic relief|temple|mandir|gurudwara|church|ngo|pm cares|give ?india|akshaya patra)\b",
     "Charity & Religious Giving", "debit"),
    # --- payees named by the kind of company they are (after the merchant rules) ---------
    # Property developers and agents: a payment is a property outlay, a receipt is usually rent
    (r"\b(real estate|realty|properties|property (management|developers?)|developers?|estates? llc)\b",
     "Real Estate & Capital Outlays", "debit"),
    (r"\b(real estate|realty|properties|property management)\b", "Rental & Property Inflows", "credit"),
    # Investment firms: money sent is invested, money received back is listed for review
    (r"\b(capital markets|securities|depositary|depository|custod\w+|asset management|wealth management|"
     r"investments?|invest\b|ventures?|vc\b|private equity|fund (ltd|limited|llc|pcc|spc)|brokerage|"
     r"capital (fzco|fze|ltd|limited|llc|partners|pcc)|capitalfzco|crowdfund\w*|p2p limited)\b",
     "Investments Made", "debit"),
    (r"\b(capital markets|securities|depositary|depository|asset management|wealth management|ventures?|"
     r"private equity|brokerage|capital (fzco|fze|ltd|limited|llc|partners|pcc)|capitalfzco|p2p limited)\b",
     "Investment Redemptions", "credit"),
]

REFUND_WORDS = re.compile(r"\b(refund|reversal|rev|cashback|cash back|returned|chargeback)\b")

# Payment rails: a debit on one of these that nothing above matched went to a person
PERSON_RAILS = re.compile(r"\b(upi|imps|neft|rtgs|mmt|p2a|p2p|ift|fund transfer|trf|transfer)\b")

# Unmatched amounts at or above this go to review instead of the general bucket
DEFAULT_REVIEW_THRESHOLD = {"AED": 5000.0, "USD": 1400.0, "EUR": 1300.0, "GBP": 1100.0,
                            "SAR": 5000.0, "INR": 100000.0}
FALLBACK_THRESHOLD = 5000.0

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
USER_RULES_PATH = os.environ.get("AI_CA_USER_RULES")  # set: always this file (used by the tests)
CLIENT_RULES_PATH = os.path.join(_ROOT, "input", "user_rules.json")

_EMPTY_USER = {"own_names": [], "own_tokens": [], "rules": [], "review_threshold": {}}
_user_cache: Dict[str, Any] = {"key": None, "data": dict(_EMPTY_USER)}


def rules_path() -> str:
    """
    The tool is generic: only the rules below (GENERIC_RULES) apply by default. Rules for one
    client's payees are optional and belong with that job's statements: input/user_rules.json.
    No file elsewhere is picked up, so one client's rules never leak into another's reports.
    """
    return USER_RULES_PATH or CLIENT_RULES_PATH


def load_user_rules() -> Dict[str, Any]:
    """Personal rules (see rules_path), reloaded when the file changes."""
    path = rules_path()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return dict(_EMPTY_USER)
    if _user_cache["key"] != (path, mtime):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        rules = []
        for r in data.get("rules", []):
            try:
                rules.append((re.compile(r["match"]), r["category"], r.get("direction", "any")))
            except (re.error, KeyError):
                continue
        own = [n.lower() for n in data.get("own_names", [])]
        _user_cache.update(key=(path, mtime), data={
            "own_names": own,
            "own_tokens": [name_tokens(n) for n in own if n.strip()],
            "rules": rules,
            "review_threshold": {k.upper(): float(v) for k, v in data.get("review_threshold", {}).items()},
        })
    return _user_cache["data"]


_generic_compiled = [(re.compile(p), c, d) for p, c, d in GENERIC_RULES]


def _words(text: str) -> List[str]:
    """Lower-case words with apostrophes and dots removed: "MOH'D A.K." -> ['mohd', 'ak']."""
    return re.findall(r"[a-z]+", re.sub(r"['’.]", "", (text or "").lower()))


def name_tokens(name: str) -> List[str]:
    """The words of a person's name that identify them (4+ letters)."""
    return [w for w in _words(name) if len(w) >= 4]


def names_owner(desc_words: List[str], tokens: List[str]) -> bool:
    """
    True when a narration names this person: at least two of the name's words appear
    (or all of them for a one-word name). Banks cut names short ("Alsale") and glue words,
    so a word matches on its first six letters or as a prefix of 5+ letters.
    """
    if not tokens:
        return False

    def hit(tok: str) -> bool:
        stem = tok[:6]
        return any(w.startswith(stem) or (len(w) >= 5 and tok.startswith(w)) for w in desc_words)

    found = sum(1 for t in tokens if hit(t))
    return found >= min(2, len(tokens))


# ---- counterparty: who is on the other side of a transaction --------------------------

RAILS = [
    ("ATM", re.compile(r"\b(atm|atw|nwd|cwdr|cash wdl|cash withdrawal|cash wd|eaw)\b")),
    ("UPI", re.compile(r"\bupi\b")),
    ("IMPS", re.compile(r"\b(imps|mmt)\b")),
    ("NEFT", re.compile(r"\bneft\b")),
    ("RTGS", re.compile(r"\brtgs\b")),
    ("ACH", re.compile(r"\b(ach|nach|ecs|standing instruction|si debit|autopay|direct debit)\b")),
    ("CARD", re.compile(r"\b(pos|pur|purchase|purcha|card|visa|mastercard|ecom|vps|vpos|card_transaction)\b")),
    ("CHEQUE", re.compile(r"\b(chq|cheque|clearing|clg)\b")),
    ("TRANSFER", re.compile(r"\b(transfer|trf|tfr|ift|b/o|paym\.?ord|remittance|sent|cliq|fast transfer)\b")),
]
# Words that are part of the payment plumbing, not of a name
PLUMBING = {"upi", "dr", "cr", "imps", "neft", "rtgs", "p2a", "p2m", "p2p", "mob", "mb", "ib", "inb", "net", "ach",
            "nach", "pos", "ref", "txn", "payment", "transfer", "trf", "tfr", "value", "date", "out", "in", "sent",
            "from", "to", "by", "the", "mmt", "ift", "visa", "electron", "purcha", "purchase", "pur", "card", "cliq",
            "moved", "received", "paid", "inward", "outward", "debit", "credit", "a/c", "ac", "no", "fast", "ecs", "dt", "pay"}
IFSC = re.compile(r"^[a-z]{4}0[a-z0-9]{6}$")
SEPARATED = re.compile(r"^\s*(upi|neft|imps|rtgs|mmt|ach|nach)\s?(dr|cr|in|out)?\s?[/\-:]", re.I)
PHRASES = [
    re.compile(r"^(?:sent|moved|received|paid|refunded)?\s*\|\s*([^\[|]+)", re.I),          # Wise
    re.compile(r"\bb/o\s+(?:\d+\s+)?([a-z][a-z .'&-]{2,})", re.I),                          # by order of
    re.compile(r"\b(?:favou?r(?: of)?|transfer to|transfer from|trf (?:out |in )?to|trf from)\s+"
               r"([a-z][a-z .'&-]{2,})", re.I),
    re.compile(r"^(?:p\d+\s+)?(?:to|from)\s+([a-z][a-z .'&-]{2,})", re.I),                   # 'To ACME LLC'
]
# A payment handle or merchant code that belongs to a business (payment gateways, shop QR codes)
MERCHANT_HANDLE = re.compile(r"\.rzp@|razorpay|payu|paytm-\d|paytm\.s|@pty|ptybl|q\d{5,}@ybl|@okbiz|bharatpe|"
                             r"cashfree|billdesk|ccavenue|juspay|pinelabs|easebuzz|merupi|ptmupi|yblupi|axlupi|"
                             r"@icici\b|gpay\.bp|\.payu|@paytm\b", re.I)
# Word beginnings found in business names, not in people's names
COMPANY = ("pvt", "private", "ltd", "limited", "llp", "llc", "inc", "corp", "company", "india", "servic", "store",
           "mart", "kitchen", "cafe", "restaur", "hotel", "food", "pharma", "medic", "hospital", "clinic", "suppl",
           "trader", "trading", "enterpri", "industr", "agenc", "solution", "technolog", "tech", "digital",
           "online", "system", "railway", "metro", "electr", "power", "energy", "telecom", "bank", "insur",
           "financ", "capital", "fund", "foundation", "trust", "school", "college", "univers", "academy", "sweet",
           "bakery", "super", "market", "bazaar", "centre", "center", "shop", "motor", "travel", "tour",
           "transport", "logistic", "global", "internation", "holding", "group", "gmbh", "plc", "pty", "fzco",
           "fze", "dmcc", "est", "wll", "spc", "pcc", "ticket", "tick", "pay", "recharge", "network", "media",
           "labs", "studio", "salon", "gym", "fitness", "petrol", "fuel", "gas", "water", "propert", "realty",
           "estate", "developer", "construct", "build", "invest", "securit", "venture", "partners", "associat",
           "consult", "verified", "corporation", "airline", "airways", "cabs", "taxi", "dining", "district",
           "club", "society", "mandal", "masjid", "temple", "church", "welfare", "charit", "relief", "zakat")
HONORIFICS = {"mr", "mrs", "ms", "miss", "dr", "shri", "smt", "sri", "m/s", "ms/", "mx"}
ACCOUNT_WORDS = {"current", "savings", "saving", "salary", "account", "acct", "ac", "a", "c", "self", "own", "my",
                 "nre", "nro", "wallet", "fd", "deposit", "sweep", "linked"}


def parse_counterparty(narration: str) -> Dict[str, str]:
    """
    {'rail', 'name', 'handle'} from a bank narration, for any bank's wording, e.g.
    'UPI-Karan kitchen-q123@ybl-YESB0YBLUPI-1234' -> UPI, 'Karan kitchen', 'q123@ybl'
    'UPI/1234567890/SWIGGY' -> UPI, 'SWIGGY';  'PAYM.ORD FAVOUR ACME CAPITAL' -> TRANSFER, 'ACME CAPITAL'
    """
    text = re.sub(r"\s+", " ", narration or "").strip()
    low = text.lower()
    rail = next((name for name, rx in RAILS if rx.search(low)), "OTHER")
    handle = next((t for t in re.split(r"[\s/|]", text) if "@" in t), "")
    name = ""
    if SEPARATED.match(text) or (low.count("/") >= 2 and re.match(r"^\s*[a-z]{3,5}/", low)):
        for tok in re.split(r"\s*[/\-–|]\s*", text):
            t = tok.strip()
            tl = t.lower()
            words = re.findall(r"[a-z]+", tl)
            if not t or "@" in t or IFSC.match(tl) or not words:
                continue
            if all(w in PLUMBING for w in words):
                continue
            if sum(ch.isdigit() for ch in t) >= 4 or len(re.sub(r"[^a-z]", "", tl)) < 3:
                continue
            name = t
            break
    if not name:
        for rx in PHRASES:
            m = rx.search(text)
            if m:
                name = m.group(1)
                break
    if not name:
        kept = [w for w in text.split() if not re.search(r"\d", w) and w.lower().strip(".:,") not in PLUMBING
                and len(re.sub(r"[^A-Za-z]", "", w)) >= 2]
        name = " ".join(kept[:5])
    name = re.sub(r"\d+$", "", re.sub(r"\s+", " ", name)).strip(" .,-|")
    name = re.sub(r"\s*\[.*$", "", name)  # Wise '[TRANSFER ...]' tag
    return {"rail": rail, "name": name[:60], "handle": handle}


def counterparty_key(name: str) -> str:
    """One key per payee across rows and banks: 'Mr Vedant Nilesh Tayade1' -> 'vedant nilesh tay'."""
    words = [w for w in re.findall(r"[a-z]+", (name or "").lower()) if w not in HONORIFICS]
    if not words:
        return ""
    return " ".join(words[:2] + ([words[2][:3]] if len(words) > 2 else []))


def counterparty_kind(cp: Dict[str, str], narration: str) -> str:
    """'merchant', 'person' or 'unknown'."""
    words = re.findall(r"[a-z]+", cp["name"].lower())
    if MERCHANT_HANDLE.search(narration or "") or cp["rail"] in ("ATM", "CARD", "ACH"):
        return "merchant"
    if any(w.startswith(COMPANY) for w in words):
        return "merchant"
    if words and all(w in ACCOUNT_WORDS for w in words):
        return "unknown"  # 'CURRENT ACCOUNT', 'SELF SAVINGS': an account, not a person
    if len(words) == 1:
        return "merchant"  # 'SWIGGY', 'Netflix'
    if cp["rail"] in ("UPI", "IMPS", "NEFT", "RTGS", "TRANSFER") and 2 <= len(words) <= 6:
        return "person"
    return "unknown"


# ---- learned payees: corrections the user made in an earlier run ------------------------
JOB_PAYEES_PATH = os.path.join(_ROOT, "input", "payee_categories.csv")
SHARED_MERCHANTS_PATH = os.path.join(_ROOT, "data", "learned_merchants.csv")
PAYEE_FIELDS = ["counterparty_key", "counterparty", "kind", "category"]
_learned_cache: Dict[str, Any] = {"key": None, "data": {}}


def _read_payees(path: str) -> Dict[str, str]:
    import csv
    out: Dict[str, str] = {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                key, category = (row.get("counterparty_key") or "").strip(), (row.get("category") or "").strip()
                if key and category:
                    out[key] = category
    except OSError:
        pass
    return out


def load_learned() -> Dict[str, str]:
    """counterparty_key -> category. This job's corrections win over the shared merchant list."""
    paths = [p for p in (SHARED_MERCHANTS_PATH, JOB_PAYEES_PATH) if os.path.exists(p)]
    key = tuple((p, os.path.getmtime(p)) for p in paths)
    if _learned_cache["key"] != key:
        data: Dict[str, str] = {}
        for p in paths:
            data.update(_read_payees(p))
        _learned_cache.update(key=key, data=data)
    return _learned_cache["data"]


def save_learned(rows: List[Dict[str, str]]) -> Tuple[int, int]:
    """
    Remember categories the user chose: {counterparty_key, counterparty, kind, category}.
    All go to this job's input/payee_categories.csv; merchants also go to the shared
    data/learned_merchants.csv so other jobs benefit (people never leave the job's folder).
    Returns (job rows written, shared merchant rows written).
    """
    import csv

    def merge(path: str, new_rows: List[Dict[str, str]]) -> int:
        existing: Dict[str, Dict[str, str]] = {}
        try:
            with open(path, encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    if row.get("counterparty_key"):
                        existing[row["counterparty_key"]] = {k: row.get(k, "") for k in PAYEE_FIELDS}
        except OSError:
            pass
        for r in new_rows:
            existing[r["counterparty_key"]] = {k: r.get(k, "") for k in PAYEE_FIELDS}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=PAYEE_FIELDS)
            w.writeheader()
            w.writerows(existing.values())
        return len(new_rows)

    rows = [r for r in rows if r.get("counterparty_key") and r.get("category")]
    job = merge(JOB_PAYEES_PATH, rows) if rows else 0
    merchants = [r for r in rows if r.get("kind") == "merchant"]
    shared = merge(SHARED_MERCHANTS_PATH, merchants) if merchants else 0
    _learned_cache["key"] = None
    return job, shared


# ---- results ---------------------------------------------------------------------------

def result_for(category: str, confidence: float) -> Dict[str, Any]:
    group, stmt, acc = CATEGORIES.get(category, (None, "P&L", "Expense"))
    return {"category": category, "statement_type": stmt, "account_type": acc, "confidence": confidence}


def types_for(category: str, debit: float = 0.0, credit: float = 0.0) -> Optional[Tuple[str, str]]:
    """(statement_type, account_type) for a known category, None for categories outside this profile."""
    if category in CATEGORIES:
        _, stmt, acc = CATEGORIES[category]
        return stmt, acc
    return None


def review_threshold(currency: Optional[str]) -> float:
    ccy = (currency or "").upper()
    user = load_user_rules()
    return user["review_threshold"].get(ccy, DEFAULT_REVIEW_THRESHOLD.get(ccy, FALLBACK_THRESHOLD))


# Generic rules before the first merchant rule are structural signals (own transfers, fees,
# loans, cards, salary, interest, refunds, investments, taxes, insurance, cash); they are
# checked on the whole narration before deciding that the other side is a person.
_FIRST_MERCHANT_RULE = next(i for i, (_, c, _d) in enumerate(GENERIC_RULES) if c == "Housing & Accommodation")
STRUCTURAL_RULES = _generic_compiled[:_FIRST_MERCHANT_RULE]
MERCHANT_RULES = _generic_compiled[_FIRST_MERCHANT_RULE:]


def enrich(description: str, own_names: Optional[List[str]] = None) -> Dict[str, Any]:
    """Counterparty fields for a transaction, and whether it names the account holder."""
    cp = parse_counterparty(description)
    user = load_user_rules()
    owners = user["own_tokens"] + [name_tokens(n) for n in (own_names or [])]
    words = _words(description)
    own = any(names_owner(words, tokens) for tokens in owners)
    kind = "own" if own else counterparty_kind(cp, description)
    return {"rail": cp["rail"], "counterparty": cp["name"], "counterparty_key": counterparty_key(cp["name"]),
            "counterparty_kind": kind}


def classify(description: str, debit: float, credit: float, currency: Optional[str] = None,
             own_names: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    Category for one transaction (individual profile). Layers, first answer wins:
      1 own-account transfer   2 job rules (input/user_rules.json)   3 learned payees
      4 structural signals on the narration (fees, loans, salary, interest, refunds, cash...)
      5 merchant rules on the payee's name   6 a person -> individuals (netted per person)
      7 merchant rules on the whole narration   8 fallback (small -> other, large -> review)
    Always returns a category, the counterparty fields and the reason.
    """
    desc = re.sub(r"[_\s]+", " ", (description or "").lower())  # "MAB_CHARGE" -> "mab charge"
    direction = "debit" if debit > 0 else "credit"
    user = load_user_rules()
    info = enrich(description, own_names)
    name = info["counterparty"].lower()

    def done(category: str, confidence: float, reason: str, review: bool = False) -> Dict[str, Any]:
        return {**result_for(category, confidence), **info, "reason": reason, "needs_review": review}

    if info["counterparty_kind"] == "own":
        return done("Internal Transfer", 0.85, "names the account holder")
    for rx, category, rule_dir in user["rules"]:
        if rule_dir in ("any", direction) and rx.search(desc):
            return done(category, 0.9, f"job rule '{rx.pattern}'")
    learned = load_learned().get(info["counterparty_key"])
    if learned:
        return done(learned, 0.9, "learned payee")
    # A refund from a merchant reduces that expense; it is not income
    if direction == "credit" and REFUND_WORDS.search(desc):
        for rx, category, rule_dir in _generic_compiled:
            if rule_dir == "debit" and CATEGORIES.get(category, ("",))[0] == GROUP_LIVING and rx.search(desc):
                return done(category, 0.7, f"refund of '{category}'")
    for rx, category, rule_dir in STRUCTURAL_RULES:
        if rule_dir in ("any", direction) and rx.search(desc):
            return done(category, 0.8, f"narration matches '{rx.pattern[:40]}'")
    if name:
        for rx, category, rule_dir in MERCHANT_RULES:
            if rule_dir in ("any", direction) and rx.search(name):
                return done(category, 0.8, f"payee '{info['counterparty']}' matches a merchant rule")
    if info["counterparty_kind"] == "person":
        large = (debit or credit) >= review_threshold(currency)
        return done("Payments to Individuals", 0.6, "payment to/from a person", review=large)
    for rx, category, rule_dir in MERCHANT_RULES:
        if rule_dir in ("any", direction) and rx.search(desc):
            return done(category, 0.7, f"narration matches '{rx.pattern[:40]}'")

    amount = debit if debit > 0 else credit
    threshold = review_threshold(currency)
    if direction == "debit":
        if amount >= threshold:
            return done("Uncategorized Expense", 0.2, "no rule matched (large)", review=True)
        return done("General Household & Living Spend", 0.3, "no rule matched", review=False)
    if amount >= threshold:
        return done("Uncategorized Income", 0.2, "no rule matched (large)", review=True)
    return done("Other Receipts, Refunds & Tax Credits", 0.3, "no rule matched")


def group_of(category: str, account_type: str) -> str:
    """P&L group for a category. Categories outside this profile use plain Income / Expenses."""
    if category in CATEGORIES:
        return CATEGORIES[category][0]
    at = str(account_type or "").upper()
    if at == "INCOME":
        return "Income"
    if at == "EXPENSE":
        return "Expenses"
    return at.title() or "Other"
