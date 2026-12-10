import re
import io
import csv
import pandas as pd
from pypdf import PdfReader

from user_profile import (
    get_account_holder_names,
    get_statement_header_skip_tokens,
    match_card_by_last4_or_text,
)

try:
    import pdfplumber
except ImportError:
    pdfplumber = None


def _collapse_spaced_text(s: str) -> str:
    """Collapse character-spaced PDF text (common in HDFC statements) while preserving structure."""
    s = s.replace("\n", " ").strip()
    toks = s.split(" ")
    if len(toks) >= 4:
        single_ratio = sum(1 for t in toks if len(t) == 1) / len(toks)
        if single_ratio > 0.65:
            out, buf = [], []
            for t in toks:
                if t == "":
                    if buf:
                        out.append("".join(buf))
                        buf = []
                else:
                    buf.append(t)
            if buf:
                out.append("".join(buf))
            return " ".join(out)
    return re.sub(r"\s+", " ", s)


class PDFPasswordRequired(Exception):
    """Raised when an uploaded PDF is encrypted and needs a password."""


def _open_pdf_reader(file_bytes: bytes, password: str = "") -> PdfReader:
    reader = PdfReader(io.BytesIO(file_bytes))
    if reader.is_encrypted:
        ok = False
        if password:
            try:
                res = reader.decrypt(password)
                ok = bool(res)
            except Exception:
                ok = False
        else:
            try:
                res = reader.decrypt("")
                ok = bool(res)
            except Exception:
                ok = False
        if not ok:
            raise PDFPasswordRequired("This PDF is password-protected. Enter the statement password to unlock it.")
    return reader


def detect_and_parse_pdf_full(file_bytes: bytes, filename: str, password: str = ""):
    """Auto-detects HDFC Bank, HDFC/Axis/AU/Scapia Credit Cards, CRED Statement, Groww/CAS Portfolio PDF, or Generic PDF.
    Returns (stmt_type, primary_df, bill_payments_df)."""
    reader = _open_pdf_reader(file_bytes, password=password)
    p0_raw = (reader.pages[0].extract_text() or "") + " " + (reader.pages[0].extract_text(extraction_mode="layout") or "")
    p1_raw = ""
    if len(reader.pages) > 1:
        p1_raw = (reader.pages[1].extract_text() or "")[:1500]
    compact = re.sub(r"\s+", "", p0_raw + " " + p1_raw).upper()
    fn_u = filename.upper()

    # 1. HDFC Savings/Current Account Statement
    if "HDFC" in compact and ("STATEMENTOFACCOUNT" in compact or "WITHDRAWALAMT" in compact):
        return "HDFC Bank", parse_hdfc_pypdf(reader), pd.DataFrame()

    # 2. CRED Transaction Statement (classic FY format OR new LOB: CCBP format)
    if (
        ("TRANSACTIONSTATEMENTFOR" in compact and ("TRANSACTIONID" in compact or "NOTRANSACTIONSFOUND" in compact or "CRED" in fn_u))
        or ("LOB:CCBP" in compact)
        or ("DATEOFTXN(IST)" in compact and "LAST4DIGITS" in compact)
        or ("CCBP_STATEMENT" in fn_u)
    ):
        return "CRED Statement", parse_cred_pypdf(reader), pd.DataFrame()

    # 3. Scapia Credit Card
    if "SCAPIA" in compact:
        txns_df, bill_pays_df = parse_scapia_pypdf_with_payments(reader)
        return "Scapia Card", txns_df, bill_pays_df

    # 4. HDFC Credit Card (incl. Swiggy HDFC Bank Credit Card)
    if ("HDFC" in compact or "SWIGGYHDFC" in compact) and any(
        k in compact for k in ["CREDITCARD", "SWIGGYHDFC", "DOMESTICTRANSACTIONS", "PAYMENTDUEDATE", "TOTALDUES", "CARDSTATEMENT"]
    ):
        card_label = "HDFC Swiggy Card" if ("SWIGGY" in compact or "SWIGGY" in fn_u) else "HDFC Credit Card"
        txns_df, bill_pays_df = parse_indian_cc_pypdf_with_payments(reader, card_label)
        return card_label, txns_df, bill_pays_df

    # 5. Axis Bank Credit Card (incl. Flipkart Axis Bank Credit Card)
    if ("AXISBANK" in compact or "FLIPKARTAXIS" in compact) and any(
        k in compact for k in ["CREDITCARD", "PAYMENTDUEDATE", "TOTALPAYMENTDUE", "CARDNO", "STATEMENTPERIOD", "FLIPKARTAXIS"]
    ):
        card_label = "Axis Flipkart Card" if ("FLIPKART" in compact or "FLIPKART" in fn_u) else "Axis Credit Card"
        txns_df, bill_pays_df = parse_indian_cc_pypdf_with_payments(reader, card_label)
        return card_label, txns_df, bill_pays_df

    # 6. AU Small Finance Bank Credit Card
    if ("AUSMALLFINANCE" in compact or "AUBANK" in compact) and any(
        k in compact for k in ["CREDITCARD", "CARDSTATEMENT", "PAYMENTDUEDATE", "TOTALAMOUNTDUE"]
    ):
        txns_df, bill_pays_df = parse_indian_cc_pypdf_with_payments(reader, "AU Bank Card")
        return "AU Bank Card", txns_df, bill_pays_df

    # 7. Groww Holdings / NSDL / CDSL Consolidated Account Statement (CAS) PDF
    if any(k in compact for k in ["CONSOLIDATEDACCOUNTSTATEMENT", "CDSL", "NSDL", "HOLDINGSSTATEMENT", "DEMATHOLDING", "MUTUALFUNDHOLDING"]) or (
        ("GROWW" in compact or "GROWW" in fn_u) and any(k in compact for k in ["ISIN", "HOLDING", "PORTFOLIO", "CURRENTVALUE", "INVESTEDVALUE", "CLOSINGVALUE"])
    ):
        holdings_df = parse_holdings_pdf(reader, filename)
        if not holdings_df.empty:
            return "Portfolio Holdings", holdings_df, pd.DataFrame()

    # 8. Generic PDF fallback
    return "Generic PDF", parse_generic_pdf(file_bytes, reader), pd.DataFrame()


def detect_and_parse_pdf(file_bytes: bytes, filename: str, password: str = ""):
    """Backward-compatible wrapper returning (stmt_type, txns_df)."""
    stmt_type, txns_df, _ = detect_and_parse_pdf_full(file_bytes, filename, password=password)
    return stmt_type, txns_df


def extract_hdfc_closing_balance(file_bytes: bytes) -> tuple[str, float] | None:
    """Extracts the latest (date_str, closing_balance) from an HDFC Bank PDF statement (fast reverse-page scan)."""
    try:
        reader = _open_pdf_reader(file_bytes)
        p0_raw = (reader.pages[0].extract_text() or "") + " " + (reader.pages[0].extract_text(extraction_mode="layout") or "")
        compact = re.sub(r"\s+", "", p0_raw).upper()
        if "HDFC" not in compact or ("STATEMENTOFACCOUNT" not in compact and "WITHDRAWALAMT" not in compact):
            return None
        for page in reversed(reader.pages):
            raw_items = []
            def vis(text, cm, tm, fontDict, fontSize):
                if text is None or text == "":
                    return
                x = round(cm[0] * tm[4] + cm[2] * tm[5] + cm[4], 1)
                y = round(cm[1] * tm[4] + cm[3] * tm[5] + cm[5], 1)
                raw_items.append((y, x, text))
            page.extract_text(visitor_text=vis)
            lines_by_y = []
            for y, x, t in raw_items:
                if t == "\n":
                    continue
                placed = False
                for grp in lines_by_y:
                    if abs(grp[0] - y) <= 2.0:
                        grp[1].append((x, t))
                        placed = True
                        break
                if not placed:
                    lines_by_y.append([y, [(x, t)]])
            lines_by_y.sort(key=lambda g: -g[0])
            last_dt, last_bal = None, None
            for _, parts in lines_by_y:
                col_date = _collapse_spaced_text("".join(t for x, t in parts if x < 60))
                col_right = _collapse_spaced_text("".join(t for x, t in parts if x >= 395))
                m_dt = re.match(r"^(\d{2}/\d{2}/\d{2})$", col_date)
                if m_dt:
                    nums = re.findall(r"\d[\d,]*\.\d{2}", col_right)
                    if len(nums) >= 2:
                        dt_parsed = pd.to_datetime(m_dt.group(1), format="%d/%m/%y", errors="coerce")
                        if not pd.isna(dt_parsed):
                            last_dt = dt_parsed.strftime("%Y-%m-%d")
                            last_bal = float(nums[-1].replace(",", ""))
            if last_dt and last_bal is not None:
                return last_dt, last_bal
    except Exception:
        return None
    return None


def parse_hdfc_pypdf(reader: PdfReader) -> pd.DataFrame:
    """Coordinate-based pure-pypdf parser for HDFC Bank statements (100% exact row & balance match)."""
    txns = []
    skip_cont = [
        "NARRATION", "STATEMENTOFACCOUNT", "STATEMENTFROM",
        "JOINTHOLDERS", "NOMINATION", "HDFCBANKLIMITED", "PAGENO", "HOUSENO",
    ] + get_statement_header_skip_tokens()

    for page in reader.pages:
        raw_items = []

        def vis(text, cm, tm, fontDict, fontSize):
            if text is None or text == "":
                return
            x = round(cm[0] * tm[4] + cm[2] * tm[5] + cm[4], 1)
            y = round(cm[1] * tm[4] + cm[3] * tm[5] + cm[5], 1)
            raw_items.append((y, x, text))

        page.extract_text(visitor_text=vis)

        # Group tokens into visual lines by y-coordinate (within 2 pts)
        lines_by_y = []
        for y, x, t in raw_items:
            if t == "\n":
                continue
            placed = False
            for grp in lines_by_y:
                if abs(grp[0] - y) <= 2.0:
                    grp[1].append((x, t))
                    placed = True
                    break
            if not placed:
                lines_by_y.append([y, [(x, t)]])

        lines_by_y.sort(key=lambda g: -g[0])

        current = None
        for y, parts in lines_by_y:
            full_line = _collapse_spaced_text("".join(t for _, t in parts))
            full_compact = full_line.replace(" ", "").upper()

            if "STATEMENTSUMMARY" in full_compact:
                if current:
                    txns.append(current)
                    current = None
                break

            if "HDFCBANKLIMITED" in full_compact or "*CLOSINGBALANCE" in full_compact:
                if current:
                    txns.append(current)
                    current = None
                continue

            col_date  = _collapse_spaced_text("".join(t for x, t in parts if x < 60))
            col_narr  = _collapse_spaced_text("".join(t for x, t in parts if 60 <= x < 255))
            col_wd    = _collapse_spaced_text("".join(t for x, t in parts if 395 <= x < 485))
            col_dp    = _collapse_spaced_text("".join(t for x, t in parts if 485 <= x < 555))
            col_right = _collapse_spaced_text("".join(t for x, t in parts if x >= 395))

            m_dt = re.match(r"^(\d{2}/\d{2}/\d{2})$", col_date)
            if m_dt:
                nums = re.findall(r"\d[\d,]*\.\d{2}", col_right)
                if len(nums) >= 2:
                    if current:
                        txns.append(current)
                    bal = float(nums[-1].replace(",", ""))
                    amt = float(nums[-2].replace(",", ""))
                    wd_nums = re.findall(r"\d[\d,]*\.\d{2}", col_wd)
                    dp_nums = re.findall(r"\d[\d,]*\.\d{2}", col_dp)
                    if wd_nums and not dp_nums:
                        wd, dp = amt, 0.0
                    elif dp_nums and not wd_nums:
                        wd, dp = 0.0, amt
                    else:
                        wd, dp = amt, 0.0
                    current = {
                        "date": pd.to_datetime(m_dt.group(1), format="%d/%m/%y"),
                        "source": "HDFC Bank",
                        "narration": col_narr,
                        "amount": amt,
                        "withdrawal": wd,
                        "deposit": dp,
                        "balance": bal,
                    }
                    continue

            # Narration continuation lines
            if current is not None and col_narr and not col_date:
                nc = col_narr.replace(" ", "").upper()
                if not any(k in nc for k in skip_cont):
                    current["narration"] += " " + col_narr

        if current:
            txns.append(current)

    df = pd.DataFrame(txns)
    if df.empty:
        return df

    # Refine withdrawal vs deposit using exact running balance progression
    for i in range(1, len(df)):
        prev_bal = df.loc[i - 1, "balance"]
        amt = df.loc[i, "amount"]
        bal = df.loc[i, "balance"]
        if abs((prev_bal - amt) - bal) < 0.05:
            df.loc[i, "withdrawal"], df.loc[i, "deposit"] = amt, 0.0
        elif abs((prev_bal + amt) - bal) < 0.05:
            df.loc[i, "withdrawal"], df.loc[i, "deposit"] = 0.0, amt

    return df[["date", "source", "narration", "withdrawal", "deposit"]]


def parse_scapia_pypdf_with_payments(reader: PdfReader) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Pure-pypdf parser for Scapia Credit Card statements.
    Returns (txns_df, bill_payments_df) so card bill payments can be matched 1-to-1 against bank debits."""
    txns = []
    bill_payments = []
    row_re = re.compile(
        r"(\d{2}-\d{2}-\d{4}|\d{2}\s+[A-Za-z]{3}\s+\d{4})\s*[·\-•]?\s*\d{2}:\d{2}\s+(.*?)\s+([+-]?\s*₹?\s*[\d,]+\.\d{2})(?:\s+-?[\d,]+)?\s*$"
    )
    for page in reader.pages[1:]:
        text = page.extract_text(extraction_mode="layout") or ""
        if "ALLABOUTYOURSCAPIA" in re.sub(r"\s+", "", text).upper():
            break
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            m = row_re.search(line)
            if m:
                dt_str = m.group(1).strip()
                desc = re.sub(r"\s+", " ", m.group(2)).strip()
                amt_str = re.sub(r"\s+", "", m.group(3))
                is_credit = amt_str.startswith("+")
                amt = float(re.sub(r"[^0-9.]", "", amt_str))
                for nxt_i in range(idx + 1, min(idx + 3, len(lines))):
                    nxt = lines[nxt_i].strip()
                    if not nxt:
                        continue
                    if re.search(r"\d{2}-\d{2}-\d{4}|\d{2}\s+[A-Za-z]{3}\s+\d{4}", nxt):
                        break
                    nxt_clean = re.sub(r"\s+", " ", nxt)
                    scapia_skip = ["ZERO FOREX", "PAYMENT", "FEES AND", "BILLING", "XXXX", "YOUR TRANS"] + get_account_holder_names()
                    if not any(x in nxt_clean.upper() for x in scapia_skip):
                        desc += " " + nxt_clean
                    break

                dt = pd.to_datetime(dt_str, dayfirst=True, errors="coerce")
                if pd.isna(dt):
                    continue

                desc_u = desc.upper()
                desc_c = desc_u.replace(" ", "")
                # Capture card bill payments separately for exact bank-side deduplication
                if "BILLPAYMENT" in desc_c or (is_credit and "PAYMENT" in desc_u and "REFUND" not in desc_u):
                    bill_payments.append({
                        "card_source": "Scapia Card",
                        "date": dt,
                        "amount": amt,
                    })
                    continue

                if is_credit:
                    if "REFUND" not in desc_u:
                        desc = f"{desc} Refund"
                    txns.append({
                        "date": dt,
                        "source": "Scapia Card",
                        "narration": desc,
                        "withdrawal": 0.0,
                        "deposit": amt,
                    })
                else:
                    txns.append({
                        "date": dt,
                        "source": "Scapia Card",
                        "narration": desc,
                        "withdrawal": amt,
                        "deposit": 0.0,
                    })
    return pd.DataFrame(txns), pd.DataFrame(bill_payments)


def parse_scapia_pypdf(reader: PdfReader) -> pd.DataFrame:
    txns_df, _ = parse_scapia_pypdf_with_payments(reader)
    return txns_df


def _normalize_cred_ccbp_card(bank_name: str, last4: str) -> str:
    """Maps CRED CCBP (Bank Name + Last 4 Digits) into rich card labels compatible with classify_cred_payee."""
    b = re.sub(r"\s+", " ", str(bank_name or "")).strip().upper()
    l4 = str(last4 or "").strip()
    matched = match_card_by_last4_or_text(last4=l4, text=b)
    if matched:
        cname = matched["name"].upper()
        cl4 = l4 or matched.get("last4", "")
        return f"{cname} {cl4}".strip() if cl4 and cl4 not in cname else cname
    if "HDFC" in b and "SWIGGY" in b:
        return f"HDFC SWIGGY {l4}".strip()
    if "AXIS" in b and "FLIPKART" in b:
        return f"AXIS FLIPKART {l4}".strip()
    if "FEDERAL" in b or "SCAPIA" in b:
        return f"SCAPIA FEDERAL {l4}".strip()
    if "AU " in b or b.startswith("AU"):
        return f"AU BANK {l4}".strip()
    return f"{b} {l4}".strip()


def parse_cred_pypdf(reader: PdfReader) -> pd.DataFrame:
    """Pure-pypdf parser for CRED Transaction Statements (supports both Classic and new LOB: CCBP formats)."""
    txns = []
    classic_re = re.compile(r"^\s*(\d{2}\s+[A-Za-z]{3}\s+\d{4})\s+(.*?)\s+₹?\s*([\d,]+\.\d{2})\s*$", re.I)
    # New CRED CCBP format:
    # 2026-11-25 11:58:32   3,549.00   EXAMPLE12345   HDFC Bank   1234   --   COMPLETED
    ccbp_re = re.compile(
        r"^\s*(\d{4}-\d{2}-\d{2})\s+\d{2}:\d{2}:\d{2}\s+([\d,]+\.\d{2})\s+\S+\s+(.*?)\s+(\d{4})\s+\S+\s+(COMPLETED|SUCCESS|FAILED|PENDING)\s*$",
        re.I,
    )

    for page in reader.pages:
        lines = (page.extract_text(extraction_mode="layout") or "").splitlines()
        for idx, line in enumerate(lines):
            # Try new CCBP format first
            mc = ccbp_re.match(line)
            if mc:
                status = mc.group(5).upper()
                if status in ("FAILED", "PENDING"):
                    continue
                dt = pd.to_datetime(mc.group(1), format="%Y-%m-%d", errors="coerce")
                if pd.isna(dt):
                    continue
                amt = float(mc.group(2).replace(",", ""))
                payee = _normalize_cred_ccbp_card(mc.group(3), mc.group(4))
                txns.append({
                    "date": dt,
                    "source": "CRED Statement",
                    "narration": payee,
                    "withdrawal": amt,
                    "deposit": 0.0,
                })
                continue

            # Classic CRED format
            m = classic_re.match(line)
            if not m:
                continue
            dt_str = m.group(1).strip()
            payee = re.sub(r"\s+", " ", m.group(2)).strip()
            amt = float(m.group(3).replace(",", ""))
            nxt_block = " ".join(lines[idx + 1 : idx + 4]).lower()
            if "failed" in nxt_block:
                continue
            dt = pd.to_datetime(dt_str, dayfirst=True, errors="coerce")
            if pd.isna(dt):
                continue
            txns.append({
                "date": dt,
                "source": "CRED Statement",
                "narration": payee,
                "withdrawal": amt,
                "deposit": 0.0,
            })
    return pd.DataFrame(txns)


def parse_generic_pdf(file_bytes: bytes, reader: PdfReader) -> pd.DataFrame:
    """Extracts line-by-line transactions from any general bank/credit card PDF statement."""
    rows = []
    date_pat = re.compile(r"(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{1,2}\s+[A-Za-z]{3}\s+\d{2,4})")
    amt_pat = re.compile(r"[-+]?₹?\s*[\d,]+\.\d{2}")

    for page in reader.pages:
        text = page.extract_text(extraction_mode="layout") or page.extract_text() or ""
        for line in text.splitlines():
            clean = _collapse_spaced_text(line)
            dm = date_pat.search(clean)
            amts = amt_pat.findall(clean)
            if dm and amts:
                dt = pd.to_datetime(dm.group(1), dayfirst=True, errors="coerce")
                if pd.isna(dt):
                    continue
                vals = [abs(float(re.sub(r"[^0-9.]", "", a))) for a in amts if re.sub(r"[^0-9.]", "", a)]
                if not vals:
                    continue
                # If multiple amounts (e.g. amount + balance), take the second-to-last; otherwise first
                val = vals[-2] if len(vals) >= 2 else vals[0]
                is_cr = bool(re.search(r"\bCR\b|CREDIT|REFUND|SALARY|INTEREST|DIVIDEND", clean.upper()))
                rows.append({
                    "date": dt,
                    "source": "General PDF",
                    "narration": clean[:160],
                    "withdrawal": 0.0 if is_cr else val,
                    "deposit": val if is_cr else 0.0,
                })
    return pd.DataFrame(rows)


def parse_indian_cc_pypdf_with_payments(reader: PdfReader, card_source: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Unified layout-aware parser for Indian Credit Card PDFs (Axis Flipkart, HDFC Swiggy, AU Bank, etc.).
    Supports both:
      - Axis Flipkart Monthly Statement: `08 Nov '26   FLIPKART PAYMENTS,GURGAON   ₹ 412.00   Debit/Credit`
      - Standard Indian CC format:       `08/11/2026   MERCHANT DETAILS   1,234.00 Cr/Dr`
    Separates bill payments into bill_payments_df for 1-to-1 bank deduplication."""
    txns = []
    bill_payments = []

    # Matches leading date DD/MM/YYYY, DD-MM-YYYY, DD Mon YYYY, or DD Mon 'YY (e.g. "08 Nov '26"),
    # description, amount (optional ₹/Rs./INR), and trailing Debit/Credit/Dr/Cr flag.
    row_re = re.compile(
        r"^\s*(\d{2}[/-]\d{2}[/-]\d{2,4}|\d{2}\s+[A-Za-z]{3}\s+'?\d{2,4})"
        r"(?:\s+\d{2}:\d{2}(?::\d{2})?)?\s+"
        r"(.*?)\s+"
        r"(?:(?:₹|Rs\.?|INR)\s*)?([+-]?\s*[\d,]+\.\d{2})\s*(Credit|Debit|Cr|CR|Dr|DR|C|D)?\s*$",
        re.I,
    )
    skip_phrases = [
        "OPENING BALANCE", "CLOSING BALANCE", "TOTAL DUES", "MINIMUM AMOUNT DUE",
        "MINIMUM PAYMENT DUE", "CREDIT LIMIT", "AVAILABLE LIMIT", "CASH LIMIT",
        "STATEMENT DATE", "PAYMENT DUE DATE", "PREVIOUS BALANCE", "TOTAL PAYMENT DUE",
        "REWARD POINTS SUMMARY", "ACCOUNT SUMMARY", "PAST DUES", "TOTAL AMOUNT DUE",
        "CURRENT DUES", "BILLED AMOUNT", "SELECTED STATEMENT MONTH", "END OF TRANSACTION SUMMARY",
    ]
    pay_keywords = [
        "PAYMENT RECEIVED", "BILL PAYMENT", "BBPS", "NEFT", "IMPS", "AUTOPAY", "AUTO PAY",
        "CRED", "NETBANKING", "BPPY", "UPI PAYMENT", "PAYMENT -", "PAYMENT THANK", "THANK YOU",
        "ONLINE PAYMENT", "IB BILLPAY", "MOBIKWIK", "CHEQ", "CHEQUE",
    ]

    for page in reader.pages:
        text = page.extract_text(extraction_mode="layout") or page.extract_text() or ""
        lines = text.splitlines()
        for idx, raw_line in enumerate(lines):
            line = _collapse_spaced_text(raw_line)
            if not line or len(line) < 12:
                continue
            u_line = line.upper()
            if any(sp in u_line for sp in skip_phrases):
                continue

            m = row_re.match(line)
            if not m:
                continue
            dt_str = m.group(1).strip().replace("'", "")
            desc = re.sub(r"\s+", " ", m.group(2)).strip()
            # Append wrapped continuation line (e.g., "Cashback credit Oct26-" + "FLIPKART:1123~MYNTRA:523")
            if desc.endswith("-"):
                for nxt_i in range(idx + 1, min(idx + 3, len(lines))):
                    nxt_c = _collapse_spaced_text(lines[nxt_i])
                    if not nxt_c:
                        continue
                    if row_re.match(nxt_c) or any(sp in nxt_c.upper() for sp in skip_phrases) or nxt_c.startswith("Page "):
                        break
                    desc = (desc + " " + nxt_c).strip()
                    break

            # Remove stray trailing reward points / currency codes like "INR" or "+ 24"
            desc = re.sub(r"\s+(?:INR|USD|EUR|GBP|THB|SGD)\s*[\d,]*\.?\d*\s*$", "", desc, flags=re.I).strip()
            desc = re.sub(r"\s+[+-]?\d{1,5}\s*$", "", desc).strip()
            amt_str = re.sub(r"\s+", "", m.group(3))
            cr_flag = (m.group(4) or "").upper()

            dt = pd.to_datetime(dt_str, format="%d %b %y", errors="coerce")
            if pd.isna(dt):
                dt = pd.to_datetime(dt_str, dayfirst=True, errors="coerce")
            if pd.isna(dt) or not desc:
                continue
            try:
                amt = float(re.sub(r"[^0-9.]", "", amt_str))
            except ValueError:
                continue
            if amt <= 0:
                continue

            is_credit = (
                cr_flag in ("CREDIT", "CR", "C")
                or amt_str.startswith("+")
                or bool(re.search(r"\b(CR|CREDIT)\b$", u_line))
            )
            desc_u = desc.upper()

            if is_credit and any(pk in desc_u for pk in pay_keywords) and not any(rk in desc_u for rk in ["REFUND", "REVERSAL", "CASHBACK", "REWARD"]):
                bill_payments.append({
                    "card_source": card_source,
                    "date": dt,
                    "amount": amt,
                })
                continue

            if is_credit:
                if "REFUND" not in desc_u and "CASHBACK" not in desc_u:
                    desc = f"{desc} Refund"
                txns.append({
                    "date": dt,
                    "source": card_source,
                    "narration": desc,
                    "withdrawal": 0.0,
                    "deposit": amt,
                })
            else:
                txns.append({
                    "date": dt,
                    "source": card_source,
                    "narration": desc,
                    "withdrawal": amt,
                    "deposit": 0.0,
                })

    return pd.DataFrame(txns), pd.DataFrame(bill_payments)


def _clean_num(val) -> float:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return 0.0
    s = re.sub(r"[^0-9.\-]", "", str(val).replace(",", ""))
    try:
        return float(s) if s not in ("", "-", ".", "-.") else 0.0
    except ValueError:
        return 0.0


def _infer_asset_class(name: str, raw_cat: str = "", filename: str = "") -> str:
    txt = f"{name} {raw_cat} {filename}".upper()
    if any(k in txt for k in ["GOLD", "SGB", "GOLDBEES", "SILVER"]):
        return "Gold / Commodities"
    if any(k in txt for k in ["LIQUID", "DEBT", "GILT", "BOND", "MONEY MARKET", "CORPORATE BOND", "OVERNIGHT", "TREASURY", "ARBITRAGE"]):
        return "Debt / Liquid MF"
    if any(k in txt for k in ["MUTUAL", "FUND", "DIRECT PLAN", "GROWTH", "ELSS", "NIFTY 50 INDEX", "FLEXI CAP", "SMALL CAP", "MID CAP", "LARGE CAP", "HYBRID", "BLUECHIP", "AMC", "FOLIO"]):
        return "Mutual Funds"
    if any(k in txt for k in ["ETF", "BEES", "INDEX"]):
        return "ETFs"
    return "Indian Equities"


def parse_holdings_pdf(reader: PdfReader, filename: str) -> pd.DataFrame:
    """Extracts equity / mutual fund holdings from Groww Holdings PDF or NSDL/CDSL CAS PDF."""
    rows = []
    isin_re = re.compile(r"\b(IN[EF][A-Z0-9]{9})\b")
    num_re = re.compile(r"-?[\d,]+\.\d{2,4}")
    broker = "Groww" if "GROWW" in filename.upper() else "CAS / Demat"
    as_of = pd.Timestamp.today().strftime("%Y-%m-%d")

    for page in reader.pages:
        text = page.extract_text(extraction_mode="layout") or page.extract_text() or ""
        if "GROWW" in text.upper():
            broker = "Groww"
        m_dt = re.search(r"AS\s+ON\s+(\d{1,2}[-/\s][A-Za-z0-9]{2,3}[-/\s]\d{2,4})", text, re.I)
        if m_dt:
            dt_p = pd.to_datetime(m_dt.group(1), dayfirst=True, errors="coerce")
            if not pd.isna(dt_p):
                as_of = dt_p.strftime("%Y-%m-%d")

        for line in text.splitlines():
            clean = _collapse_spaced_text(line)
            m_isin = isin_re.search(clean)
            nums = [float(n.replace(",", "")) for n in num_re.findall(clean)]
            if not m_isin or len(nums) < 2:
                continue
            isin = m_isin.group(1)
            # Name is typically before or right after ISIN
            before = clean[:m_isin.start()].strip(" -|")
            after = clean[m_isin.end():]
            # Strip trailing numeric tail from after
            after_name = re.split(r"\s+-?[\d,]+\.\d{2}", after)[0].strip(" -|")
            name = before if len(before) >= len(after_name) and len(before) >= 3 else after_name
            name = re.sub(r"^\d+\s+", "", name).strip()
            if not name or len(name) < 2:
                name = isin

            # Heuristic mapping of trailing numbers: typically [qty, avg_price, invested, ltp, current_val, pnl] or [qty, nav, current_val]
            qty = nums[0] if nums[0] > 0 else 0.0
            if len(nums) >= 5:
                avg_cost = nums[1]
                invested = nums[2]
                current_val = nums[4]
            elif len(nums) == 4:
                avg_cost = nums[1]
                invested = nums[2]
                current_val = nums[3]
            elif len(nums) == 3:
                avg_cost = nums[1]
                current_val = nums[2]
                invested = round(qty * avg_cost, 2) if abs(qty * avg_cost - current_val) > 1 else current_val
            else:
                avg_cost = 0.0
                current_val = nums[-1]
                invested = nums[-2] if len(nums) >= 2 and nums[-2] > 0 else current_val

            if current_val <= 0 and invested <= 0:
                continue
            if invested <= 0:
                invested = current_val
            pnl = round(current_val - invested, 2)
            pnl_pct = round((pnl / invested * 100.0), 2) if invested > 0 else 0.0
            rows.append({
                "asset_name": name[:120],
                "isin": isin,
                "asset_class": _infer_asset_class(name, "MUTUAL" if isin.startswith("INF") else "", filename),
                "sub_category": "Mutual Fund" if isin.startswith("INF") else "Direct Equity",
                "folio_no": "",
                "broker": broker,
                "quantity": round(qty, 4),
                "avg_cost": round(avg_cost, 2),
                "ltp": round(current_val / qty, 4) if qty > 0 else 0.0,
                "invested_value": round(invested, 2),
                "current_value": round(current_val, 2),
                "unrealized_pnl": pnl,
                "pnl_pct": pnl_pct,
                "day_change_pct": 0.0,
                "xirr": "",
                "ticker": "",
                "as_of_date": as_of,
                "price_updated_at": "",
            })
    return pd.DataFrame(rows)


def _extract_as_of_date_from_rows(raw_df: pd.DataFrame, filename: str = "") -> str:
    """Scans top metadata rows (and filename fallback) of Groww/broker sheets for the true statement date."""
    patterns = [
        re.compile(r"(?:AS\s+ON|AS\s+OF|STATEMENT\s+DATE|REPORT\s+DATE)\s*:?\s*(\d{4}-\d{2}-\d{2}|\d{1,2}[-/\s][A-Za-z0-9]{2,3}[-/\s]\d{2,4})", re.I),
        re.compile(r"\bTO\s+(\d{4}-\d{2}-\d{2}|\d{1,2}[-/\s][A-Za-z0-9]{2,3}[-/\s]\d{2,4})", re.I),
    ]
    for r_idx in range(min(15, len(raw_df))):
        txt = " ".join(str(v) for v in raw_df.iloc[r_idx].tolist() if pd.notna(v))
        for pat in patterns:
            m = pat.search(txt)
            if m:
                raw_dt = m.group(1).strip()
                dt = pd.to_datetime(raw_dt, format="%Y-%m-%d", errors="coerce")
                if pd.isna(dt):
                    dt = pd.to_datetime(raw_dt, dayfirst=True, errors="coerce")
                if not pd.isna(dt):
                    return dt.strftime("%Y-%m-%d")

    # Fallback: extract latest date embedded in broker filenames (e.g. Mutual_Funds_..._02-12-2026_02-12-2026.xlsx)
    if filename:
        fn_dates = []
        for raw_dt in re.findall(r"(\d{4}-\d{2}-\d{2}|\d{2}-\d{2}-\d{4})", str(filename)):
            dt = pd.to_datetime(raw_dt, format="%Y-%m-%d", errors="coerce")
            if pd.isna(dt):
                dt = pd.to_datetime(raw_dt, format="%d-%m-%Y", errors="coerce")
            if not pd.isna(dt) and 2015 <= dt.year <= 2035:
                fn_dates.append(dt)
        if fn_dates:
            return max(fn_dates).strftime("%Y-%m-%d")

    return pd.Timestamp.today().strftime("%Y-%m-%d")


def _try_parse_portfolio_table(raw_df: pd.DataFrame, filename: str) -> pd.DataFrame | None:
    """Detects and normalizes Groww Stocks/MF Holdings, Zerodha Console, or standard portfolio CSV/Excel sheets."""
    if raw_df is None or raw_df.empty:
        return None

    as_of_detected = _extract_as_of_date_from_rows(raw_df, filename=filename)
    top_text = " ".join(
        str(v) for r_i in range(min(15, len(raw_df))) for v in raw_df.iloc[r_i].tolist() if pd.notna(v)
    ).upper()

    # Scan top rows in case Groww/Zerodha puts client metadata above the real table header
    candidate_dfs = [raw_df]
    for r_idx in range(min(25, len(raw_df))):
        row_vals = [str(v).strip() for v in raw_df.iloc[r_idx].tolist()]
        joined = " | ".join(row_vals).upper()
        if any(k in joined for k in ["STOCK NAME", "SCHEME NAME", "FUND NAME", "INSTRUMENT", "SYMBOL", "COMPANY NAME", "SECURITY NAME"]):
            sub = raw_df.iloc[r_idx + 1:].copy()
            sub.columns = [str(v).strip() if str(v).strip() not in ("", "nan", "None") else f"col_{i}" for i, v in enumerate(row_vals)]
            sub = sub.dropna(how="all")
            candidate_dfs.insert(0, sub)
            break

    for df in candidate_dfs:
        cols_norm = {c: re.sub(r"[^a-z0-9]+", " ", str(c).lower()).strip() for c in df.columns}
        def find_col(patterns):
            for pat in patterns:
                for orig, norm in cols_norm.items():
                    if pat == norm or pat in norm:
                        return orig
            return None

        c_name = find_col(["stock name", "scheme name", "fund name", "company name", "instrument", "security name", "symbol", "scrip name"])
        c_qty = find_col(["quantity", "qty", "units", "total quantity", "holding quantity", "closing balance"])
        c_avg = find_col(["average buy price", "avg buy price", "avg cost", "average price", "buy price", "avg nav"])
        c_inv = find_col(["buy value", "invested value", "invested amount", "total investment", "cost value", "invested"])
        c_cur = find_col(["closing value", "current value", "market value", "present value", "cur val"])
        c_ltp = find_col(["closing price", "ltp", "current nav", "nav", "market price", "last price"])
        c_pnl = find_col(["unrealised p l", "unrealized p l", "p l", "returns", "gain loss", "profit loss", "net p l"])
        c_isin = find_col(["isin", "isin code"])
        c_cat = find_col(["category", "asset class", "type", "sector"])
        c_subcat = find_col(["sub category", "subcategory"])
        c_folio = find_col(["folio no", "folio number", "folio"])
        c_source = find_col(["source", "broker"])
        c_xirr = find_col(["xirr"])

        if not c_name or not (c_cur or c_inv or (c_qty and (c_ltp or c_avg))):
            continue

        is_mf_sheet = (
            cols_norm.get(c_name, "") in ("scheme name", "fund name")
            or c_folio is not None
            or "MUTUAL" in filename.upper()
            or "SCHEME NAME" in " ".join(cols_norm.values()).upper()
        )
        is_groww = (
            "groww" in filename.lower()
            or "GROWW" in top_text
            or (c_source is not None and df[c_source].astype(str).str.upper().str.contains("GROWW", na=False).any())
            or "UNIQUE CLIENT CODE" in top_text
            or "HOLDINGS STATEMENT FOR STOCKS" in top_text
        )
        if is_groww:
            broker = "Groww · Mutual Funds" if is_mf_sheet else "Groww · Stocks"
        elif "zerodha" in filename.lower() or "kite" in filename.lower():
            broker = "Zerodha · Mutual Funds" if is_mf_sheet else "Zerodha · Stocks"
        else:
            broker = "Mutual Funds Export" if is_mf_sheet else "Broker Export"

        out_rows = []
        for _, r in df.iterrows():
            name = str(r.get(c_name, "")).strip()
            if not name or name.lower() in ("nan", "none", "total", "grand total", "subtotal"):
                continue
            qty = _clean_num(r.get(c_qty)) if c_qty else 0.0
            avg_cost = _clean_num(r.get(c_avg)) if c_avg else 0.0
            ltp = _clean_num(r.get(c_ltp)) if c_ltp else 0.0
            inv = _clean_num(r.get(c_inv)) if c_inv else (round(qty * avg_cost, 2) if qty and avg_cost else 0.0)
            cur = _clean_num(r.get(c_cur)) if c_cur else (round(qty * ltp, 2) if qty and ltp else 0.0)
            if cur <= 0 and inv <= 0:
                continue
            if inv <= 0:
                inv = cur
            if cur <= 0:
                cur = inv
            if avg_cost <= 0 and qty > 0:
                avg_cost = round(inv / qty, 4 if is_mf_sheet else 2)
            if ltp <= 0 and qty > 0:
                ltp = round(cur / qty, 4 if is_mf_sheet else 2)
            pnl = _clean_num(r.get(c_pnl)) if c_pnl else round(cur - inv, 2)
            if abs(pnl) < 0.01 and abs(cur - inv) > 0.01:
                pnl = round(cur - inv, 2)
            pnl_pct = round((pnl / inv * 100.0), 2) if inv > 0 else 0.0
            isin = str(r.get(c_isin, "")).strip() if c_isin else ""
            if isin.lower() == "nan":
                isin = ""
            raw_cat = str(r.get(c_cat, "")).strip() if c_cat else ""
            if raw_cat.lower() == "nan":
                raw_cat = ""
            sub_cat = str(r.get(c_subcat, "")).strip() if c_subcat else ""
            if sub_cat.lower() == "nan":
                sub_cat = ""
            folio_no = str(r.get(c_folio, "")).strip() if c_folio else ""
            if folio_no.lower() == "nan":
                folio_no = ""
            if folio_no.endswith(".0"):
                folio_no = folio_no[:-2]
            xirr_val = str(r.get(c_xirr, "")).strip() if c_xirr else ""
            if xirr_val.lower() in ("nan", "none"):
                xirr_val = ""

            if is_mf_sheet:
                asset_cls = _infer_asset_class(name, f"{raw_cat} {sub_cat} MUTUAL FUND", filename)
                if not sub_cat:
                    sub_cat = raw_cat or "Mutual Fund"
            else:
                asset_cls = _infer_asset_class(name, raw_cat, filename)
                if not sub_cat:
                    sub_cat = "Gold ETF" if "GOLD" in name.upper() else ("ETF" if asset_cls == "ETFs" else "Direct Equity")

            out_rows.append({
                "asset_name": name[:120],
                "isin": isin,
                "asset_class": asset_cls,
                "sub_category": sub_cat[:60],
                "folio_no": folio_no[:40],
                "broker": broker,
                "quantity": round(qty, 4),
                "avg_cost": round(avg_cost, 4 if is_mf_sheet else 2),
                "ltp": round(ltp, 4 if is_mf_sheet else 2),
                "invested_value": round(inv, 2),
                "current_value": round(cur, 2),
                "unrealized_pnl": round(pnl, 2),
                "pnl_pct": pnl_pct,
                "day_change_pct": 0.0,
                "xirr": xirr_val[:20],
                "ticker": "",
                "as_of_date": as_of_detected,
                "price_updated_at": "",
            })
        if out_rows:
            return pd.DataFrame(out_rows)
    return None


def _read_csv_flexible(file_bytes: bytes) -> pd.DataFrame:
    """Reads CSV files even when broker exports (Groww / Zerodha) prepend 2-column client metadata rows above the main table."""
    try:
        return pd.read_csv(io.BytesIO(file_bytes))
    except Exception:
        text = file_bytes.decode("utf-8-sig", errors="replace")
        rows = list(csv.reader(io.StringIO(text)))
        if not rows:
            return pd.DataFrame()
        max_cols = max(len(r) for r in rows)
        padded = [r + [""] * (max_cols - len(r)) for r in rows]
        return pd.DataFrame(padded)


def parse_tabular_file(file_bytes: bytes, filename: str):
    """Loads CSV or Excel file; auto-detects Pre-built Tracker, Groww/Broker Portfolio Holdings, or Generic Table."""
    if filename.lower().endswith(".csv"):
        df = _read_csv_flexible(file_bytes)
        holdings_df = _try_parse_portfolio_table(df, filename)
        if holdings_df is not None:
            return "PORTFOLIO_HOLDINGS", holdings_df
        return "GENERIC_TABLE", df
    else:
        xl = pd.ExcelFile(io.BytesIO(file_bytes))
        if "Transaction Log" in xl.sheet_names:
            tdf = xl.parse("Transaction Log")
            return "PREBUILT_TRACKER", tdf
        # Check every sheet for Groww / Mutual Fund / Stocks Holdings
        all_holdings = []
        for sheet in xl.sheet_names:
            sdf = xl.parse(sheet)
            hdf = _try_parse_portfolio_table(sdf, f"{filename} {sheet}")
            if hdf is not None and not hdf.empty:
                all_holdings.append(hdf)
        if all_holdings:
            return "PORTFOLIO_HOLDINGS", pd.concat(all_holdings, ignore_index=True)
        df = xl.parse(xl.sheet_names[0])
        return "GENERIC_TABLE", df
