import json
import os
import re
import pandas as pd

from user_profile import (
    get_employer_keywords,
    get_rent_amount_rules,
    get_self_transfer_keywords,
    match_card_by_last4_or_text,
)

RULES_PATH = "rules.json"
DEFAULT_RULES_PATH = "default_rules.json"


def load_rules() -> dict:
    with open(DEFAULT_RULES_PATH, "r") as f:
        defaults = json.load(f)
    if os.path.exists(RULES_PATH):
        with open(RULES_PATH, "r") as f:
            user_rules = json.load(f)
        # Merge any newly introduced top-level keys cleanly
        for k, v in defaults.items():
            if k not in user_rules:
                user_rules[k] = v
        return user_rules
    return defaults


def save_rules(rules: dict):
    with open(RULES_PATH, "w") as f:
        json.dump(rules, f, indent=2)


def _has(narr: str, compact: str, keywords) -> bool:
    for kw in keywords:
        u = kw.upper()
        if u in narr or u.replace(" ", "") in compact:
            return True
    return False


DEFAULT_FAMILY_KEYWORDS = []


def classify_other_subbucket(narration: str, note: str = "", family_keywords=None) -> str:
    """Classifies 'Other' transactions into clear, human-readable sub-buckets."""
    n = str(narration or "").upper()
    c = n.replace(" ", "")
    nt = str(note or "")
    fam_kws = [str(k).upper().replace(" ", "") for k in (family_keywords or DEFAULT_FAMILY_KEYWORDS) if str(k).strip()]
    nt_u = nt.upper()
    if "CASHBACK" in c or "CARD CASHBACK" in nt_u:
        return "Card Cashback / Refund"
    if nt.startswith("Receipt ·"):
        if "ELECTRONICS & GADGETS" in nt_u:
            return "Electronics & Gadgets"
        if "HEALTH & PERSONAL CARE" in nt_u:
            return "Medical / Health"
        if "HOME & HOUSEHOLD" in nt_u:
            return "Home & Household"
        return "Online Shopping / Books"
    if "CC Bill" in nt or "CRED-CRED.CLUB" in c or "CREDCLUB" in c or "CREDITCARD" in c:
        return "CC Bill > ₹10k (Electronics/Major)"
    if any(k in c for k in ["CBDT", "INCOMETAX", "CHALLAN", "NSDL", "GOVT", "KHAJANE", "DOTKARNA"]):
        return "Tax / Govt"
    if any(k in c for k in ["HOSPITAL", "CLINIC", "PHARM", "MEDICAL", "DIAGNOSTIC", "APOLLO", "DOCTOR", "DENTAL", "1MG", "NETMEDS", "MEDPLUS", "MULTISPEC", "SPECIALI"]):
        return "Medical / Health"
    if any(k in c for k in ["AMAZON", "FLIPKART", "CROMA", "DECATHLON", "MEESHO", "NYKAA", "RELIANCEDIGITAL", "APPLE", "BOOKHOUSE", "BOOKCENTRE", "BOOKCENTER", "BOOKS"]):
        return "Online Shopping / Books"
    if fam_kws and any(k in c for k in fam_kws):
        return "Family Transfer"
    is_merchant_qr = bool(re.search(r"Q\d{6,}@|PAYTMQR|BHARATPE|RAZORPAY|PAYU|MERCHANT|PTYBL|PAYBUS", c))
    is_personal_vpa = bool(re.search(r"@(OKHDFCBANK|OKICICI|OKSBI|OKAXIS|YBL|IBL|AXL|APL)", c)) and not is_merchant_qr
    if is_personal_vpa or any(k in n for k in [" S O ", " W O ", " D O ", "MR ", "MRS ", "MS "]):
        return "Peer / Person Transfer"
    return "Misc Merchant / Other"


def classify_spend_tier(category: str, narration: str, note: str = "", rules: dict = None) -> str:
    """Distinguishes true Core Personal Living Expenses from Family Support and Peer Transfers."""
    fam_kws = (rules or {}).get("family_keywords", DEFAULT_FAMILY_KEYWORDS)
    c = str(narration or "").upper().replace(" ", "")
    if any(str(k).upper().replace(" ", "") in c for k in fam_kws if str(k).strip()):
        return "Family Transfer"
    if str(category) == "Other":
        sub = classify_other_subbucket(narration, note, family_keywords=fam_kws)
        if sub == "Family Transfer":
            return "Family Transfer"
        if sub == "Peer / Person Transfer":
            return "Peer Transfer"
    return "Core Personal"


def categorize_row(narration: str, withdrawal: float, deposit: float, source: str, rules: dict, scapia_amts: set = None):
    narr = str(narration or "").upper()
    compact = narr.replace(" ", "")
    wd = float(withdrawal or 0.0)
    dp = float(deposit or 0.0)
    scapia_amts = scapia_amts or set()

    # Credits / Deposits
    employer_kws = ["REIMBURSEMENT"] + get_employer_keywords()
    self_kws = get_self_transfer_keywords()
    if dp > 0:
        if _has(narr, compact, ["SALARY"]):
            return "Income", "Salary", "Monthly Salary"
        if _has(narr, compact, employer_kws):
            return "Income", "Reimbursement", "Employer Reimbursement"
        if _has(narr, compact, ["INTEREST PAID", "QUARTERLY INTEREST", "INT.PD"]):
            return "Income", "Interest", "Bank / FD Interest"
        if _has(narr, compact, ["ACH C-", "FINAL DIV", "INT DIV", "FINDIV", "INTDIV"]):
            return "Income", "Dividend", "Stock Dividend"
        if narr.startswith("INW ") or compact.startswith("INW"):
            return "Income", "Inward Remittance", "Foreign / RSU Remittance"
        if _has(narr, compact, ["NEXTBILLION", "GROWW", "REV-UPI"] + self_kws):
            return "Transfer/Excluded", "Self/Reversal", "Self Transfer / Broker Payout"
        if _has(narr, compact, ["REFUND", "REVERS", "UPIRET", "EXPRESS", "CASHBACK"]):
            if _has(narr, compact, ["CASHBACK"]):
                return "Refund", "Other", "Card Cashback Credit"
            if _has(narr, compact, ["MYNTRA"]):
                return "Refund", "clothes", "Clothing Refund"
            if _has(narr, compact, ["INDIGO", "IRCTC", "TRAIN", "BUS"]):
                return "Refund", "Travel/Petrol", "Travel Refund"
            if _has(narr, compact, ["BLINKIT", "INSTAMART", "ZEPTO"]):
                return "Refund", "Groceries", "Groceries Refund"
            if _has(narr, compact, ["SWIGGY", "ZOMATO", "HUNGERBOX"]):
                return "Refund", "Food", "Food Refund"
            return "Refund", "Other", "Merchant Refund"
        return "Transfer/Excluded", "Peer Credit", "Peer Settlement / Credit"

    # Debits / Withdrawals
    if _has(narr, compact, ["FD THROUGH NET", "FIXED DEPOSIT"]):
        return "Transfer/Excluded", "FD", "Fixed Deposit (Internal Savings)"
    if _has(narr, compact, ["UPI-LITE"] + self_kws):
        return "Transfer/Excluded", "Self Transfer", "Self Transfer"

    # CRED / Credit Card bill payments
    if _has(narr, compact, ["CRED.TELECOM"]):
        return "Expense", "Services", "Telecom Bill via CRED"
    if _has(narr, compact, ["CRED-CRED.CLUB", "CRED CLUB", "CREDIT CARD"]):
        if any(abs(wd - sa) <= 2.0 for sa in scapia_amts):
            return "Transfer/Excluded", "Scapia Bill Payment", "Deduplicated — Itemized via Scapia"
        thresh = float(rules.get("axis_cc_threshold", 10000))
        if wd > thresh:
            return "Expense", rules.get("axis_cc_above_category", "Other"), f"CC Bill > ₹{int(thresh):,} (Electronics/Major)"
        return "Expense", rules.get("axis_cc_below_category", "clothes"), f"CC Bill ≤ ₹{int(thresh):,} (Clothes & Stuff)"

    # Optional local rent amount / landlord heuristics from user_profile.json
    for rrule in get_rent_amount_rules():
        kw = str(rrule.get("keyword", "") or "").strip()
        exact_amt = rrule.get("exact_amount")
        min_amt = rrule.get("min_amount")
        if kw and not _has(narr, compact, [kw]):
            continue
        if exact_amt is not None and abs(wd - float(exact_amt)) < 1.0:
            return "Expense", "rent", "Monthly Rent"
        if min_amt is not None and kw and wd >= float(min_amt):
            return "Expense", "rent", "Monthly Rent"

    # Scapia in-app travel bookings show merchant "Scapia" in live emails and "Travel on scapia" in PDFs
    if "SCAPIA" in str(source or "").upper() and narr.strip() == "SCAPIA":
        return "Expense", "Tour", "Matched rule: Travel on Scapia"

    # Keyword rules in dynamic priority order (supports custom user categories)
    # Strip UPI settlement bank handles (e.g. @RXAIRTEL, @MAIRTEL, @OKHDFCBANK) so gateway bank names
    # like Airtel Payments Bank don't hijack merchants such as Swiggy, Zomato, Dominos, or Flipkart.
    compact_kw = re.sub(r"@[A-Z0-9]+", "", compact)
    narr_kw = re.sub(r"@[A-Z0-9\s]{2,18}(?=-|\b)", "", narr)
    kw_map = rules.get("keyword_rules", {})
    priority = get_category_priority(rules)
    for cat in priority:
        for kw in kw_map.get(cat, []):
            if _has(narr_kw, compact_kw, [kw]):
                flow = "Investment" if cat == "Stocks" else "Expense"
                return flow, cat, f"Matched rule: {kw}"

    return "Expense", "Other", f"Other: {classify_other_subbucket(narration, family_keywords=rules.get('family_keywords'))}"


def get_category_priority(rules: dict) -> list[str]:
    """Returns ordered category matching priority, automatically including any custom user categories."""
    default_order = ["Stocks", "rent", "Flights", "Tour", "clothes", "Services", "Travel/Petrol", "Groceries", "Food"]
    configured = rules.get("category_priority")
    base = list(configured) if isinstance(configured, list) and configured else list(default_order)
    seen = set(base)
    for cat in list(rules.get("categories", [])) + list(rules.get("keyword_rules", {}).keys()):
        if cat and cat != "Other" and cat not in seen:
            base.append(cat)
            seen.add(cat)
    return [c for c in base if c and c != "Other"]


def classify_cred_payee(payee: str, wd: float, rules: dict, scapia_amts: set = None):
    """Classifies a bank CRED CLUB payment once enriched with the exact payee/card from a CRED statement."""
    p = str(payee or "").upper()
    scapia_amts = scapia_amts or set()
    if "SCAPIA" in p:
        if any(abs(wd - sa) <= 2.0 for sa in scapia_amts):
            return "Transfer/Excluded", "Scapia Bill Payment", f"CRED: {payee} (Deduplicated via Scapia)"
        return "Expense", "Other", f"CRED: {payee} (Upload matching Scapia PDF to itemize)"

    # Dynamic user-configured card fallback category (works for any bank/card)
    matched_card = match_card_by_last4_or_text(text=p)
    if matched_card:
        def_cat = str(matched_card.get("default_category", "") or "").strip()
        if def_cat and def_cat != "Auto (Threshold)" and def_cat in rules.get("categories", []):
            flow = "Investment" if def_cat == "Stocks" else "Expense"
            return flow, def_cat, f"CRED: {payee} ({matched_card['name']} default)"

    if "SWIGGY" in p:
        return "Expense", "Food", f"CRED: {payee} (Swiggy Food/Groceries/Dineout)"
    if "AXIS" in p:
        thresh = float(rules.get("axis_cc_threshold", 10000))
        if wd > thresh:
            return "Expense", rules.get("axis_cc_above_category", "Other"), f"CRED: {payee} > ₹{int(thresh):,} (Electronics/Major)"
        return "Expense", rules.get("axis_cc_below_category", "clothes"), f"CRED: {payee} ≤ ₹{int(thresh):,} (Clothes & Stuff)"
    if any(k in p for k in ["AU BANK", "SBI", "HDFC", "ICICI", "KOTAK", "AMEX", "IDFC", "INDUSIND", "YES BANK", "RBL", "ONE CARD", "ONECARD"]):
        thresh = float(rules.get("axis_cc_threshold", 10000))
        if wd > thresh:
            return "Expense", rules.get("axis_cc_above_category", "Other"), f"CRED: {payee} (CC Bill > ₹{int(thresh):,})"
        return "Expense", "Other", f"CRED: {payee} (CC Bill)"
    # Fallback to standard keyword rules against the CRED payee name
    return categorize_row(payee, wd, 0.0, "HDFC Bank", rules, scapia_amts)


def apply_categorization(df: pd.DataFrame, rules: dict, scapia_amts: set = None) -> pd.DataFrame:
    out = df.copy()
    results = [
        categorize_row(r["narration"], r["withdrawal"], r["deposit"], r["source"], rules, scapia_amts)
        for _, r in out.iterrows()
    ]
    out["flow_type"] = [x[0] for x in results]
    out["category"] = [x[1] for x in results]
    out["note"] = [x[2] for x in results]
    out["net_expense"] = out.apply(
        lambda r: r["withdrawal"] if r["flow_type"] in ("Expense", "Investment") else (-r["deposit"] if r["flow_type"] == "Refund" else 0.0),
        axis=1,
    )
    return out
