"""
3-Year Read-Only Gmail Deep Enrichment & Auto-Sync Engine (Zero PDF Passwords Needed)
-------------------------------------------------------------------------------------
Uses active macOS Keychain Gmail credentials (`gmail_sync.py`) in strict READ-ONLY mode (`BODY.PEEK[]`) to:
  1. HDFC Swiggy Card Itemizer: Pulls 3 years of unencrypted HDFC Swiggy CC transaction alert emails,
     separates Swiggy Instamart (Groceries) vs Swiggy Food/Dineout (Food), and pairs with `reconcile_all_statements()`
     to auto-exclude all lump-sum `CRED: HDFC SWIGGY` bank bills (zero double-counting).
  2. Order Receipt Enricher: Parses Flipkart, Myntra, and Zomato order emails and matches them 1-to-1 against
     transactions to attach exact product / brand / restaurant names + refine Electronics vs Clothes vs Groceries/Health.
  3. Travel & Trips Enricher: Parses genuine MakeMyTrip E-Tickets/Vouchers, IndiGo GST Tax Invoices, IRCTC train
     confirmations, and Rapido/Uber/Ola ride invoices; groups Tour/Travel ledger rows into named Trips.
  4. Wealth & Tax Auto-Sync: Parses Groww SIP allocations, CDSL Demat share/ETF credit emails, Corporate Dividend
     advices, and Income Tax Return (ITR) Acknowledgement PDFs (unencrypted), plus reconstructs 3-year monthly
     Net Worth trajectory into `net_worth_snapshots`.
"""

import email
import hashlib
import io
import imaplib
import re
import sqlite3
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime

import numpy as np
import pandas as pd
from pypdf import PdfReader

from user_profile import get_account_holder_names, get_card_last4

from gmail_sync import (
    _SSL_CTX,
    _decode_mime_header,
    _extract_email_body,
    _kc_load,
    get_gmail_connection_status,
    parse_bank_alert_email,
)

ENRICHER_VERSION = 1


# ============================================================
# 0. SQLITE ENRICHMENT TABLES
# ============================================================
def init_enrichment_tables(db_path: str = "expenses.db"):
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS order_enrichments (
            order_hash TEXT PRIMARY KEY,
            platform TEXT,
            order_id TEXT,
            order_date TEXT,
            amount REAL,
            items_summary TEXT,
            inferred_subcat TEXT,
            recipient TEXT DEFAULT '',
            matched_txn_hash TEXT DEFAULT '',
            msg_id TEXT DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS travel_bookings (
            booking_hash TEXT PRIMARY KEY,
            provider TEXT,
            booking_type TEXT,
            booking_id TEXT,
            pnr TEXT DEFAULT '',
            booking_date TEXT,
            travel_date TEXT DEFAULT '',
            route_or_name TEXT,
            passengers TEXT DEFAULT '',
            amount REAL DEFAULT 0.0,
            matched_txn_hash TEXT DEFAULT '',
            msg_id TEXT DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wealth_tax_events (
            event_hash TEXT PRIMARY KEY,
            event_type TEXT,
            event_date TEXT,
            title TEXT,
            isin_or_ref TEXT DEFAULT '',
            units REAL DEFAULT 0.0,
            nav_or_price REAL DEFAULT 0.0,
            amount REAL DEFAULT 0.0,
            extra_json TEXT DEFAULT '',
            msg_id TEXT DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tax_returns_summary (
            assessment_year TEXT PRIMARY KEY,
            itr_form TEXT,
            filed_date TEXT,
            ack_no TEXT,
            total_income REAL DEFAULT 0.0,
            net_tax_payable REAL DEFAULT 0.0,
            taxes_paid REAL DEFAULT 0.0,
            refund_or_payable REAL DEFAULT 0.0,
            status_note TEXT DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sync_metadata (
            sync_key TEXT PRIMARY KEY,
            last_sync_at TEXT,
            last_since_date TEXT DEFAULT '',
            summary TEXT DEFAULT ''
        )
    """)
    conn.commit()
    conn.close()


def get_last_deep_sync_info(db_path: str = "expenses.db") -> dict:
    init_enrichment_tables(db_path)
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT last_sync_at, last_since_date, summary FROM sync_metadata WHERE sync_key = 'gmail_deep_sync'"
    ).fetchone()
    conn.close()
    if row and row[0]:
        return {"last_sync_at": row[0], "last_since_date": row[1] or "", "summary": row[2] or ""}
    return {"last_sync_at": "", "last_since_date": "", "summary": ""}


def load_enrichment_tables(db_path: str = "expenses.db") -> dict:
    init_enrichment_tables(db_path)
    conn = sqlite3.connect(db_path)
    out = {
        "orders": pd.read_sql_query("SELECT * FROM order_enrichments ORDER BY order_date DESC", conn),
        "bookings": pd.read_sql_query("SELECT * FROM travel_bookings ORDER BY booking_date DESC", conn),
        "wealth_events": pd.read_sql_query("SELECT * FROM wealth_tax_events ORDER BY event_date DESC", conn),
        "tax_returns": pd.read_sql_query("SELECT * FROM tax_returns_summary ORDER BY assessment_year DESC", conn),
    }
    conn.close()
    return out


# ============================================================
# 1. SINGLE-CONNECTION READ-ONLY IMAP BATCH FETCHER
# ============================================================
def _parse_msg_date(msg: email.message.Message) -> datetime:
    dt_hdr = msg.get("Date", "")
    try:
        dt_obj = parsedate_to_datetime(dt_hdr)
        if dt_obj.tzinfo is not None:
            dt_obj = dt_obj.astimezone().replace(tzinfo=None)
        return dt_obj
    except Exception:
        return datetime.now()


def _fetch_raw_query_imap(M: imaplib.IMAP4_SSL, raw_query: str, max_msgs: int = 400, include_pdf_bytes: bool = False) -> list[dict]:
    """Executes an X-GM-RAW search on an open read-only IMAP connection and batch-fetches via BODY.PEEK[]."""
    safe_q = raw_query.replace('"', '\\"')
    typ, data = M.uid("SEARCH", None, "X-GM-RAW", f'"{safe_q}"')
    if typ != "OK" or not data or not data[0]:
        return []
    uids = data[0].split()[-max_msgs:]
    out = []
    for i in range(0, len(uids), 45):
        chunk = uids[i : i + 45]
        ftyp, fdata = M.uid("FETCH", b",".join(chunk), "(BODY.PEEK[])")
        if ftyp != "OK" or not fdata:
            continue
        for item in fdata:
            if not isinstance(item, tuple) or len(item) < 2 or not isinstance(item[1], (bytes, bytearray)):
                continue
            raw_b = item[1]
            msg = email.message_from_bytes(raw_b)
            mid = str(msg.get("Message-ID") or hashlib.md5(raw_b[:512]).hexdigest()).strip()
            subj = _decode_mime_header(msg.get("Subject", ""))
            sender = _decode_mime_header(msg.get("From", ""))
            dt_obj = _parse_msg_date(msg)
            body = _extract_email_body(msg)
            pdfs = []
            if include_pdf_bytes and msg.is_multipart():
                for part in msg.walk():
                    fn = part.get_filename()
                    if fn:
                        fn_clean = _decode_mime_header(fn)
                        if fn_clean.lower().endswith(".pdf"):
                            payload = part.get_payload(decode=True)
                            if payload:
                                pdfs.append((fn_clean, payload))
            out.append({
                "msg_id": mid,
                "date": dt_obj,
                "sender": sender,
                "subject": subj,
                "body": body,
                "pdfs": pdfs,
            })
    return out


# ============================================================
# 2. UPGRADE 1: HDFC SWIGGY CARD EMAIL ITEMIZER
# ============================================================
def parse_swiggy_card_alert_emails(emails: list[dict]) -> pd.DataFrame:
    """Parses all historical HDFC Swiggy Credit Card transaction alert emails into official card ledger rows."""
    rows = []
    seen_mids = set()
    swiggy_l4 = get_card_last4("swiggy_hdfc")
    for em in emails:
        mid = em.get("msg_id", "")
        if mid and mid in seen_mids:
            continue
        full_txt = f"{em.get('subject', '')}\n{em.get('body', '')}"
        has_card_match = (bool(swiggy_l4) and swiggy_l4 in full_txt) or ("SWIGGY HDFC" in full_txt.upper()) or ("SWIGGY" in em.get("subject", "").upper())
        if not has_card_match:
            continue
        parsed = parse_bank_alert_email(em)
        if not parsed:
            continue
        seen_mids.add(mid)
        narr = str(parsed["narration"])
        # Normalize HDFC Swiggy merchant strings so Instamart vs Food/Dineout split cleanly
        narr_u = narr.upper()
        if any(k in narr_u for k in ["INSTAMART", "SWIGGY INSTA", "BUNDL INSTA", "GROCERY"]):
            if "INSTAMART" not in narr_u:
                narr = f"{narr} (Swiggy Instamart)"
        elif "DINEOUT" in narr_u or "GIRF" in narr_u:
            if "DINEOUT" not in narr_u:
                narr = f"{narr} (Swiggy Dineout)"
        rows.append({
            "date": parsed["date"],
            "source": "HDFC Swiggy Card",
            "narration": narr,
            "withdrawal": float(parsed["withdrawal"]),
            "deposit": float(parsed["deposit"]),
            "msg_id": mid,
        })
    if not rows:
        return pd.DataFrame(columns=["date", "source", "narration", "withdrawal", "deposit", "msg_id"])
    return pd.DataFrame(rows).sort_values("date").reset_index(drop=True)


# ============================================================
# 3. UPGRADE 2: ORDER RECEIPT ENRICHER (FLIPKART, MYNTRA, ZOMATO)
# ============================================================
def _infer_product_subcategory(platform: str, item_text: str, amount: float) -> tuple[str, str]:
    """Returns (suggested_ledger_category_or_empty, human_subbucket) from product description."""
    t = f"{platform} {item_text}".upper()
    if platform == "Zomato":
        return "Food", "Food Delivery"
    # Electronics / Gadgets / Appliances
    if any(k in t for k in [
        "GALAXY", "IPHONE", "SAMSUNG", "SONY", "APPLE", "MACBOOK", "LAPTOP", "AIRPODS",
        "HEADPHONE", "EARBUD", "SPEAKER", "ULT FIELD", "MONITOR", "TV", "TELEVISION",
        "WATCH", "CHARGER", "POWER BANK", "TRIMMER", "PHILIPS", "PLAYSTATION", "PS5",
        "CONTROLLER", "SSD", "HARD DISK", "MOUSE", "KEYBOARD", "CAMERA", "GOPRO", "IPAD",
        "WASHING MACHINE", "REFRIGERATOR", "AC ", "AIR CONDITIONER", "MICROWAVE", "GEYSER",
    ]):
        return "Other", "Electronics & Gadgets"
    # Health / Personal Care / Supplements
    if any(k in t for k in [
        "OZIVA", "VITAMIN", "PROTEIN", "WHEY", "SERUM", "BONTRESS", "REDENSYL", "MINOXIDIL",
        "SHAMPOO", "SUNSCREEN", "MOISTURIZER", "FACE WASH", "SKIN", "HAIR", "TABLET", "CAPSULE",
        "SUPPLEMENT", "OMEGA", "CREATINE", "DERMA", "MINIMALIST", "CETAPHIL", "BIODERMA",
    ]):
        return "Other", "Health & Personal Care"
    # Groceries / Pantry
    if any(k in t for k in [
        "ALMOND", "CASHEW", "PISTACHIO", "DRY FRUIT", "OATS", "PEANUT BUTTER", "COFFEE",
        "TEA", "GROCERY", "OIL", "GHEE", "CHOCOLATE", "BISCUIT", "MUESLI",
    ]):
        return "Groceries", "Groceries & Pantry"
    # Home / Household / Kitchen
    if any(k in t for k in [
        "MATTRESS", "PILLOW", "BEDSHEET", "CURTAIN", "BOTTLE", "FLASK", "COOKWARE",
        "CONTAINER", "ORGANIZER", "TOWEL", "LAMP", "CHAIR", "TABLE", "MOP", "VACUUM", "BUCKET",
    ]):
        return "Other", "Home & Household"
    # Clothing / Footwear / Fashion
    if platform == "Myntra" or any(k in t for k in [
        "SHIRT", "T-SHIRT", "TSHIRT", "JEANS", "TROUSER", "PANT", "JACKET", "HOODIE",
        "SWEATSHIRT", "KURTA", "SHOE", "SNEAKER", "SANDAL", "SLIPPER", "SOCKS", "BOXER",
        "BRIEF", "SHORTS", "TRACK", "DRESS", "SAREE", "TOP", "BAG", "BACKPACK", "WALLET", "BELT",
    ]):
        return "clothes", "Apparel & Footwear"
    if amount >= 10000:
        return "Other", "Electronics & Gadgets"
    return "Other", "Online Shopping"


def parse_flipkart_emails(emails: list[dict]) -> list[dict]:
    orders = {}
    for em in emails:
        subj = em["subject"]
        body = em["body"]
        # Extract Order ID
        m_oid = re.search(r"\b(OD\d{14,24})\b", f"{subj} {body}")
        order_id = m_oid.group(1) if m_oid else ""

        # Extract item name from subject:
        # "Your Order for Samsung Galaxy S25 Edg...+1 more product has been successfully placed"
        # or "SONY ULT FIELD 1 Massi... from your order has been delivered"
        item_name = ""
        m_s1 = re.search(r"Your Order for\s+(.+?)\s+has been\s+(?:successfully\s+)?placed", subj, re.I)
        m_s2 = re.search(r"^(.+?)\s+from your order\s+(?:has been|is)\s+", subj, re.I)
        if m_s1:
            item_name = m_s1.group(1).strip()
        elif m_s2:
            item_name = m_s2.group(1).strip()
        if not item_name:
            continue

        # Extract Order Date ("Order placed on Jul 03, 2026" or fallback to email date)
        dt_obj = em["date"]
        m_dt = re.search(r"Order placed on\s+([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})", body, re.I)
        if m_dt:
            p_dt = pd.to_datetime(m_dt.group(1), errors="coerce")
            if not pd.isna(p_dt):
                dt_obj = p_dt.to_pydatetime()

        # Extract Amount Paid ("Amount Paid Rs. 44296" or "Total Rs. 743")
        amt = 0.0
        m_amt = re.search(r"(?:Amount\s+Paid|Total\s+Amount|Amount\s+Payable)\s*(?:[:\-])?\s*(?:Rs\.?|INR|₹)\s*([\d,]+(?:\.\d{1,2})?)", body, re.I)
        if m_amt:
            amt = float(m_amt.group(1).replace(",", ""))

        # Extract Delivery recipient (useful to spot orders placed for family members)
        recip = ""
        m_rec = re.search(r"Delivery Address\s*\n\s*([A-Za-z][A-Za-z\s\.]{1,35})\n", body, re.I)
        if m_rec:
            recip = m_rec.group(1).strip()

        key = order_id or f"FK|{dt_obj.strftime('%Y-%m-%d')}|{item_name[:30]}"
        prev = orders.get(key)
        # Merge placement email (has Amount Paid) with delivery email if both exist
        if prev is None or (amt > 0 and prev["amount"] == 0):
            _, subcat = _infer_product_subcategory("Flipkart", item_name, amt or (prev["amount"] if prev else 0.0))
            orders[key] = {
                "order_hash": hashlib.md5(f"Flipkart|{key}".encode()).hexdigest(),
                "platform": "Flipkart",
                "order_id": order_id or key,
                "order_date": dt_obj.strftime("%Y-%m-%d"),
                "amount": amt if amt > 0 else (prev["amount"] if prev else 0.0),
                "items_summary": re.sub(r"\s+", " ", item_name).strip()[:140],
                "inferred_subcat": subcat,
                "recipient": recip or (prev["recipient"] if prev else ""),
                "msg_id": em["msg_id"],
            }
    return [v for v in orders.values() if v["amount"] > 0]


def parse_myntra_emails(emails: list[dict]) -> list[dict]:
    orders = {}
    for em in emails:
        subj = em["subject"]
        body = em["body"]
        if not any(k in subj.upper() for k in ["CONFIRMATION", "CONFIRMED", "OUT FOR DELIVERY", "DELIVERED", "SHIPPED"]):
            continue

        m_oid = re.search(r"(\d{7}-\d{7}-\d{7})", body)
        m_trk = re.search(r"Tracking Id\s*:\s*([A-Z0-9]{8,24})", body, re.I)
        order_id = m_oid.group(1) if m_oid else (m_trk.group(1) if m_trk else "")

        # Amount: "Total paid \n ₹1053.00" or first "₹1077.00" after Qty
        amt = 0.0
        m_tot = re.search(r"Total\s+paid\s*(?:[:\-])?\s*(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d{1,2})?)", body, re.I)
        if m_tot:
            amt = float(m_tot.group(1).replace(",", ""))
        else:
            m_q = re.search(r"Qty\s*\d+\s*(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d{1,2})?)", body, re.I)
            if m_q:
                amt = float(m_q.group(1).replace(",", ""))
        if amt <= 0:
            continue

        # Brand + Product lines right before "Size ... | Qty"
        item_desc = ""
        lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        for idx, ln in enumerate(lines):
            if re.search(r"^Size\b|\bQty\s*\d+", ln, re.I) and idx >= 1:
                cand_parts = []
                for back in range(max(0, idx - 2), idx):
                    p = lines[back]
                    if not re.search(r"order\s*id|tracking\s*id|\d{7}-\d{7}|MYSP\d+|Package Details", p, re.I):
                        cand_parts.append(p)
                if cand_parts:
                    item_desc = " ".join(cand_parts).strip()
                    break
        if not item_desc:
            item_desc = "Myntra Fashion / Personal Care Order"

        dt_str = em["date"].strftime("%Y-%m-%d")
        key = order_id or f"MYN|{dt_str}|{amt:.2f}"
        prev = orders.get(key)
        # Prefer confirmation email date (earliest date for same order)
        if prev is None or dt_str < prev["order_date"]:
            _, subcat = _infer_product_subcategory("Myntra", item_desc, amt)
            orders[key] = {
                "order_hash": hashlib.md5(f"Myntra|{key}".encode()).hexdigest(),
                "platform": "Myntra",
                "order_id": order_id or key,
                "order_date": dt_str,
                "amount": amt,
                "items_summary": re.sub(r"\s+", " ", item_desc).strip()[:140],
                "inferred_subcat": subcat,
                "recipient": "",
                "msg_id": em["msg_id"],
            }
    return list(orders.values())


def parse_zomato_emails(emails: list[dict]) -> list[dict]:
    orders = {}
    for em in emails:
        subj = em["subject"]
        body = em["body"]
        m_rest = re.search(r"order\s+from\s+(.+)$", subj, re.I)
        if not m_rest:
            continue
        restaurant = m_rest.group(1).strip()
        m_oid = re.search(r"ORDER\s+ID\s*:\s*(\d{6,16})", body, re.I)
        order_id = m_oid.group(1) if m_oid else ""
        m_amt = re.search(r"Total\s+paid\s*[-:]?\s*(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d{1,2})?)", body, re.I)
        if not m_amt:
            continue
        amt = float(m_amt.group(1).replace(",", ""))
        if amt <= 0:
            continue

        # Extract ordered dishes ("1 X Chicken Butter Garlic Noodles")
        dishes = re.findall(r"(\d+\s*[xX]\s*[^\n|]{2,65})", body)
        dish_str = ", ".join(re.sub(r"\s+", " ", d).strip() for d in dishes[:3])
        summary = f"{restaurant} ({dish_str})" if dish_str else restaurant

        dt_str = em["date"].strftime("%Y-%m-%d")
        key = order_id or f"ZOM|{dt_str}|{amt:.2f}"
        orders[key] = {
            "order_hash": hashlib.md5(f"Zomato|{key}".encode()).hexdigest(),
            "platform": "Zomato",
            "order_id": order_id or key,
            "order_date": dt_str,
            "amount": amt,
            "items_summary": summary[:150],
            "inferred_subcat": "Food Delivery",
            "recipient": "",
            "msg_id": em["msg_id"],
        }
    return list(orders.values())


# ============================================================
# 4. UPGRADE 3: TRAVEL & TRIPS ENRICHER (MMT, INDIGO, IRCTC, CABS)
# ============================================================
def parse_travel_emails(mmt_emails: list[dict], indigo_emails: list[dict], transit_emails: list[dict]) -> list[dict]:
    bookings = {}

    # A. MakeMyTrip Flight E-Tickets & Hotel Vouchers
    for em in mmt_emails:
        subj = em["subject"]
        body = em["body"]
        if any(ig in subj.upper() for ig in ["CONGRATULATIONS", "EXCLUSIVE DEAL", "INSURANCE", "OFF ON", "UNLOCKS"]):
            continue
        pdf_txt = ""
        for _, pb in em.get("pdfs", []):
            try:
                r = PdfReader(io.BytesIO(pb))
                if not r.is_encrypted:
                    pdf_txt = "\n".join((p.extract_text() or "") for p in r.pages[:3])
                    break
            except Exception:
                pass
        full = f"{subj}\n{body}\n{pdf_txt}"
        m_bid = re.search(r"Booking\s*ID\s*[:\-]?\s*([A-Z0-9]{10,26})", full, re.I)
        if not m_bid:
            continue
        bid = m_bid.group(1).strip()
        if "TO BE ISSUED" in full.upper() and bid in bookings:
            continue

        # Booking date
        b_dt = em["date"].strftime("%Y-%m-%d")
        m_bdt = re.search(r"Booked\s+on\s+(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})", full, re.I)
        if m_bdt:
            p_dt = pd.to_datetime(m_bdt.group(1), errors="coerce")
            if not pd.isna(p_dt):
                b_dt = p_dt.strftime("%Y-%m-%d")

        # Route / Hotel name
        route = ""
        b_type = "Hotel" if "HOTEL" in subj.upper() or "CHECK-IN" in full.upper() else "Flight"
        m_bar = re.search(r"journey\s+([A-Z]{3}-[A-Z]{3})", full)
        m_rt = re.search(r"Booking\s+Con(?:fi|ﬁ)rmed\*?\s*([A-Za-z\s\-]+?)(?:One\s+Way|Round\s+Trip|Multi|\n)", full, re.I)
        if m_rt:
            route = re.sub(r"\s+", " ", m_rt.group(1)).strip(" -*")
        if m_bar:
            route = f"{route} ({m_bar.group(1)})".strip() if route else m_bar.group(1)
        if not route:
            route = re.sub(r"^(?:E-Ticket|Update|Voucher)\s+for\s+(?:Your\s+)?", "", subj, flags=re.I).strip()[:70]

        # Travel date
        t_dt = ""
        m_tdt = re.search(r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s*(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})", full)
        if m_tdt:
            pt = pd.to_datetime(m_tdt.group(1), errors="coerce")
            if not pd.isna(pt):
                t_dt = pt.strftime("%Y-%m-%d")

        # PNR
        m_pnr = re.search(r"PNR\s*:\s*([A-Z0-9]{5,8})\b", full)
        pnr = m_pnr.group(1) if (m_pnr and m_pnr.group(1) != "TO") else ""

        # Total Amount from PDF/body ("Total Amount ₹ 1,03,900" or "Paid by ... ₹ 1,03,900")
        amt = 0.0
        m_amt = re.search(r"(?:Total\s+Amount|Total\s+Fare|Amount\s+Paid|Grand\s+Total)\s*(?:₹|INR|Rs\.?)\s*([\d,]+(?:\.\d{1,2})?)", full, re.I)
        if m_amt:
            amt = float(m_amt.group(1).replace(",", ""))

        # Passengers
        pax = re.findall(r"\b(?:Mr|Mrs|Ms|MR|MRS|MS)\s+([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,2})", full)
        pax_clean = []
        for p in pax:
            p_u = p.strip().upper()
            if p_u not in pax_clean and "MANAGE" not in p_u and "BOOKING" not in p_u:
                pax_clean.append(p_u)

        prev = bookings.get(bid)
        if prev is None or (amt > 0 and prev["amount"] == 0) or (pnr and not prev["pnr"]):
            bookings[bid] = {
                "booking_hash": hashlib.md5(f"MMT|{bid}".encode()).hexdigest(),
                "provider": "MakeMyTrip",
                "booking_type": b_type,
                "booking_id": bid,
                "pnr": pnr or (prev["pnr"] if prev else ""),
                "booking_date": b_dt,
                "travel_date": t_dt or (prev["travel_date"] if prev else b_dt),
                "route_or_name": route[:90],
                "passengers": ", ".join(pax_clean[:4]),
                "amount": amt if amt > 0 else (prev["amount"] if prev else 0.0),
                "msg_id": em["msg_id"],
            }

    # B. IndiGo GST Tax Invoices & Flight Confirmations
    for em in indigo_emails:
        subj = em["subject"]
        body = em["body"]
        pdf_txt = ""
        for _, pb in em.get("pdfs", []):
            try:
                r = PdfReader(io.BytesIO(pb))
                if not r.is_encrypted:
                    pdf_txt = "\n".join((p.extract_text() or "") for p in r.pages[:2])
                    break
            except Exception:
                pass
        if pdf_txt and "InterGlobe Aviation" in pdf_txt:
            m_inv = re.search(r"Number\s*:\s*([A-Z0-9]{10,22})", pdf_txt)
            m_dt = re.search(r"Date\s*:\s*(\d{2}-[A-Za-z]{3}-\d{4})", pdf_txt)
            m_pax = re.search(r"Passenger Name\s*:\s*([^\n]+)", pdf_txt)
            m_pnr = re.search(r"PNR\s*:\s*([A-Z0-9]{5,8})", pdf_txt)
            m_flt = re.search(r"Flight No\s*:\s*([A-Z0-9\s\-]{4,12}?)\s+From\s*:\s*([A-Z]{3})\s+To\s*:\s*([A-Z]{3})", pdf_txt)
            m_gt = re.search(r"Grand\s+Total.*?([\d,]+\.\d{2})\s*$", pdf_txt, re.M | re.I)
            if not m_gt:
                all_tot = re.findall(r"Grand\s+Total[^\n]*", pdf_txt, re.I)
                if all_tot:
                    nums = re.findall(r"[\d,]+\.\d{2}", all_tot[-1])
                    amt = float(nums[-1].replace(",", "")) if nums else 0.0
                else:
                    amt = 0.0
            else:
                amt = float(m_gt.group(1).replace(",", ""))

            inv_no = m_inv.group(1) if m_inv else subj
            b_dt = em["date"].strftime("%Y-%m-%d")
            if m_dt:
                p_dt = pd.to_datetime(m_dt.group(1), errors="coerce")
                if not pd.isna(p_dt):
                    b_dt = p_dt.strftime("%Y-%m-%d")
            pnr = m_pnr.group(1).strip() if m_pnr else ""
            flt_no = re.sub(r"\s+", "", m_flt.group(1)) if m_flt else ""
            route = f"{m_flt.group(2)} → {m_flt.group(3)} ({flt_no})" if m_flt else "IndiGo Flight"
            pax = m_pax.group(1).strip() if m_pax else ""

            key = f"6E|{pnr or inv_no}|{inv_no}"
            bookings[key] = {
                "booking_hash": hashlib.md5(key.encode()).hexdigest(),
                "provider": "IndiGo",
                "booking_type": "Flight",
                "booking_id": inv_no,
                "pnr": pnr,
                "booking_date": b_dt,
                "travel_date": b_dt,
                "route_or_name": route,
                "passengers": pax[:60],
                "amount": amt,
                "msg_id": em["msg_id"],
            }

    # C. IRCTC Rail Confirmations & Rapido / Cab Invoices
    for em in transit_emails:
        subj = em["subject"]
        body = em["body"]
        sender_l = em["sender"].lower()

        if "irctc.co.in" in sender_l and "Confirmation" in subj:
            m_pnr = re.search(r"PNR\s+No\.?\s*:\s*(\d{10})", body, re.I)
            m_trn = re.search(r"Train\s+No\.?\s*/\s*Name\s*:\s*([^\n|]+?)(?:\s+Quota|\n|$)", body, re.I)
            m_frm = re.search(r"From\s*:\s*([A-Za-z\s\(\)]+?)\s+Date of Journey\s*:\s*(\d{2}-[A-Za-z]{3}-\d{4})\s+To\s*:\s*([A-Za-z\s\(\)]+?)(?:\n|\s{2,}|Boarding)", body, re.I)
            m_amt = re.search(r"(?:Total\s+Fare|Ticket\s+Fare|Total\s+Amount)\s*[:\-]?\s*(?:₹|Rs\.?|INR)?\s*([\d,]+(?:\.\d{1,2})?)", body, re.I)
            pnr = m_pnr.group(1) if m_pnr else ""
            if not pnr:
                continue
            trn = m_trn.group(1).strip() if m_trn else "IRCTC Train"
            if m_frm:
                route = f"{m_frm.group(1).strip()} → {m_frm.group(3).strip()} ({trn})"
                t_dt_p = pd.to_datetime(m_frm.group(2), errors="coerce")
                t_dt = t_dt_p.strftime("%Y-%m-%d") if not pd.isna(t_dt_p) else em["date"].strftime("%Y-%m-%d")
            else:
                route = subj.replace("Booking Confirmation on IRCTC,", "").strip()
                t_dt = em["date"].strftime("%Y-%m-%d")
            amt = float(m_amt.group(1).replace(",", "")) if m_amt else 0.0
            bookings[f"IRCTC|{pnr}"] = {
                "booking_hash": hashlib.md5(f"IRCTC|{pnr}".encode()).hexdigest(),
                "provider": "IRCTC",
                "booking_type": "Train",
                "booking_id": pnr,
                "pnr": pnr,
                "booking_date": em["date"].strftime("%Y-%m-%d"),
                "travel_date": t_dt,
                "route_or_name": route[:95],
                "passengers": (get_account_holder_names()[0].title() if get_account_holder_names() else "Account Holder"),
                "amount": amt,
                "msg_id": em["msg_id"],
            }
        elif ("rapido" in sender_l or "uber" in sender_l or "olacabs" in sender_l) and ("invoice" in subj.lower() or "trip" in subj.lower()):
            m_rid = re.search(r"Ride\s+ID\s*\n?\s*([A-Z0-9]{10,25})", body, re.I)
            m_amt = re.search(r"Total(?:\s+Amount)?\s*\n?\s*(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d{1,2})?)", body, re.I)
            if not m_amt:
                continue
            amt = float(m_amt.group(1).replace(",", ""))
            rid = m_rid.group(1) if m_rid else hashlib.md5(f"{em['date']}|{amt}".encode()).hexdigest()[:12]
            prov = "Rapido" if "rapido" in sender_l else ("Uber" if "uber" in sender_l else "Ola")
            bookings[f"CAB|{rid}"] = {
                "booking_hash": hashlib.md5(f"CAB|{rid}".encode()).hexdigest(),
                "provider": prov,
                "booking_type": "Cab / Auto",
                "booking_id": rid,
                "pnr": "",
                "booking_date": em["date"].strftime("%Y-%m-%d"),
                "travel_date": em["date"].strftime("%Y-%m-%d"),
                "route_or_name": f"{prov} Ride",
                "passengers": "",
                "amount": amt,
                "msg_id": em["msg_id"],
            }

    # Combine multi-passenger IndiGo GST invoices sharing the same PNR + booking_date so total matches card swipe!
    by_pnr = {}
    final_list = []
    for b in bookings.values():
        if b["provider"] == "IndiGo" and b["pnr"]:
            pk = f"6E_PNR|{b['pnr']}|{b['booking_date']}"
            if pk not in by_pnr:
                by_pnr[pk] = dict(b)
                by_pnr[pk]["booking_hash"] = hashlib.md5(pk.encode()).hexdigest()
            else:
                by_pnr[pk]["amount"] = round(by_pnr[pk]["amount"] + b["amount"], 2)
                if b["passengers"] and b["passengers"] not in by_pnr[pk]["passengers"]:
                    by_pnr[pk]["passengers"] = f"{by_pnr[pk]['passengers']}, {b['passengers']}".strip(", ")[:90]
        else:
            final_list.append(b)
    final_list.extend(by_pnr.values())
    return final_list


# ============================================================
# 5. UPGRADE 4: WEALTH, CDSL DEMAT, GROWW SIP & ITR TAX SYNC
# ============================================================
def parse_wealth_and_tax_emails(
    groww_emails: list[dict],
    cdsl_emails: list[dict],
    itd_emails: list[dict],
    div_emails: list[dict],
) -> tuple[list[dict], list[dict]]:
    """Returns (wealth_events_list, itr_returns_list)."""
    events = {}
    itr_map = {}

    # A. Groww SIP & Mutual Fund Allocations
    for em in groww_emails:
        subj = em["subject"]
        body = em["body"]
        if "allocated" in subj.lower() or "Mutual fund units have been allocated" in body:
            m_sch = re.search(r"SCHEME\s+NAME\s*\n\s*([^\n]+)", body, re.I)
            m_amt = re.search(r"(?:SIP\s+AMOUNT|AMOUNT)\s*\n\s*(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d{1,2})?)", body, re.I)
            m_uni = re.search(r"UNITS\s+ALLOCATED\s*\n\s*([\d,]+(?:\.\d+)?)", body, re.I)
            m_nav = re.search(r"NAV\s*\n\s*([\d,]+(?:\.\d+)?)", body, re.I)
            m_oid = re.search(r"ORDER\s+ID\s*\n\s*([A-Z0-9]{10,32})", body, re.I)
            if not m_sch or not m_amt:
                continue
            oid = m_oid.group(1).strip() if m_oid else hashlib.md5(f"{em['date']}|{m_sch.group(1)}".encode()).hexdigest()[:14]
            events[f"GROWW|{oid}"] = {
                "event_hash": hashlib.md5(f"GROWW|{oid}".encode()).hexdigest(),
                "event_type": "Groww MF Allocation",
                "event_date": em["date"].strftime("%Y-%m-%d"),
                "title": m_sch.group(1).strip()[:100],
                "isin_or_ref": oid,
                "units": float(m_uni.group(1).replace(",", "")) if m_uni else 0.0,
                "nav_or_price": float(m_nav.group(1).replace(",", "")) if m_nav else 0.0,
                "amount": float(m_amt.group(1).replace(",", "")),
                "extra_json": "",
                "msg_id": em["msg_id"],
            }

    # B. CDSL Demat Credit / Debit Alerts (Stocks & ETFs)
    for em in cdsl_emails:
        body = em["body"]
        if "Transactions In Your Demat Account" not in em["subject"]:
            continue
        # Example: "1 TATA ASSET MANAGEMENT LTD#TATA MF-TATA GOLD EXCHANGE TRADED FUND INF277KA1976 10.000 Credit 23/11/2026 11:18:44"
        for m in re.finditer(
            r"\b\d+\s+(.+?)\s+(IN[EF][A-Z0-9]{9})\s+([\d,]+\.\d+)\s+(Credit|Debit)\s+(\d{2}/\d{2}/\d{4})",
            body,
            re.I,
        ):
            comp = re.sub(r"\s+", " ", m.group(1)).split("#")[0].strip()
            isin = m.group(2).strip()
            qty = float(m.group(3).replace(",", ""))
            direction = m.group(4).capitalize()
            dt_p = pd.to_datetime(m.group(5), format="%d/%m/%Y", errors="coerce")
            dt_s = dt_p.strftime("%Y-%m-%d") if not pd.isna(dt_p) else em["date"].strftime("%Y-%m-%d")
            ekey = f"CDSL|{dt_s}|{isin}|{qty}|{direction}"
            events[ekey] = {
                "event_hash": hashlib.md5(ekey.encode()).hexdigest(),
                "event_type": f"CDSL Demat {direction}",
                "event_date": dt_s,
                "title": comp[:90],
                "isin_or_ref": isin,
                "units": qty if direction == "Credit" else -qty,
                "nav_or_price": 0.0,
                "amount": 0.0,
                "extra_json": direction,
                "msg_id": em["msg_id"],
            }

    # C. Corporate Dividend Credit Advices (Infosys / KFintech / LinkIntime / NSDL)
    for em in div_emails:
        subj = em["subject"]
        body = em["body"]
        if "DIVIDEND" not in subj.upper():
            continue
        m_net = re.search(r"NET\s+DIVIDEND\s+AMOUNT[^\d]{0,35}([\d,]+\.\d{2})", body, re.I)
        if not m_net:
            # Handle concatenated table headers: "(₹)1560.000.001560.00" -> take explicit Rs. or skip if ambiguous
            m_alt = re.search(r"dividend\s+of\s+(?:Rs\.?|INR|₹)\s*([\d,]+\.\d{2})", body, re.I)
            amt = float(m_alt.group(1).replace(",", "")) if m_alt else 0.0
        else:
            amt = float(m_net.group(1).replace(",", ""))
        comp = em["sender"].split("<")[0].strip(' "') or subj[:50]
        dt_s = em["date"].strftime("%Y-%m-%d")
        if amt > 0:
            ekey = f"DIV|{dt_s}|{comp[:25]}|{amt}"
            events[ekey] = {
                "event_hash": hashlib.md5(ekey.encode()).hexdigest(),
                "event_type": "Corporate Dividend",
                "event_date": dt_s,
                "title": comp[:80],
                "isin_or_ref": "",
                "units": 0.0,
                "nav_or_price": 0.0,
                "amount": amt,
                "extra_json": subj[:100],
                "msg_id": em["msg_id"],
            }

    # D. Income Tax Department (ITR Acknowledgements + 143(1) / 154 Intimations)
    rectified_ays = set()
    for em in itd_emails:
        subj = em["subject"]
        body = em["body"]
        if "154" in subj and "no payment due" in re.sub(r"\s+", " ", body).lower():
            m_ay = re.search(r"A\.?Y\.?\s*:?\s*(\d{4}-\d{2})", body)
            if m_ay:
                rectified_ays.add(m_ay.group(1))

        for fn, pb in em.get("pdfs", []):
            idx = pb.find(b"%PDF")
            if idx < 0:
                continue
            try:
                r = PdfReader(io.BytesIO(pb[idx:]))
                if r.is_encrypted:
                    continue
                txt = "\n".join((p.extract_text() or "") for p in r.pages[:2])
            except Exception:
                continue
            if "INCOME TAX RETURN ACKNOWLEDGEMENT" not in txt.upper():
                continue

            m_ay = re.search(r"Assessment\s+Year\s+(\d{4}-\d{2})", txt, re.I)
            m_ack = re.search(r"Acknowledgement\s+Number\s*:?\s*(\d{12,18})", txt, re.I)
            m_fdt = re.search(r"Date\s+of\s+filing\s*:\s*(\d{2}-[A-Za-z]{3}-\d{4})", txt, re.I)
            m_frm = re.search(r"Form\s+Number\s+(ITR-\d)", txt, re.I)
            m_inc = re.search(r"Total\s+Income\s+(?:1A|2|\d)\s+([\d,]+)", txt, re.I)
            m_tax = re.search(r"Total\s+tax,\s*interest\s+and\s+Fee\s+payable\s+\d+\s+([\d,]+)", txt, re.I)
            m_paid = re.search(r"Taxes\s+Paid\s+\d+\s+([\d,]+)", txt, re.I)
            m_bal = re.search(r"Refundable\s*\([^)]+\)\s*\d+\s*(\(\+\)|\(\-\))?\s*([\d,]+)", txt, re.I)

            if not m_ay:
                continue
            ay = m_ay.group(1)
            tot_inc = float(m_inc.group(1).replace(",", "")) if m_inc else 0.0
            tot_tax = float(m_tax.group(1).replace(",", "")) if m_tax else 0.0
            paid = float(m_paid.group(1).replace(",", "")) if m_paid else 0.0
            bal_val = float(m_bal.group(2).replace(",", "")) if m_bal else 0.0
            sign = m_bal.group(1) if m_bal else ""
            # Negative = Refund due, Positive = Tax payable at filing
            ref_or_pay = -bal_val if sign == "(-)" else bal_val
            status_str = "Processed · Verified"
            itr_map[ay] = {
                "assessment_year": ay,
                "itr_form": m_frm.group(1) if m_frm else "ITR",
                "filed_date": m_fdt.group(1) if m_fdt else em["date"].strftime("%d-%b-%Y"),
                "ack_no": m_ack.group(1) if m_ack else "",
                "total_income": tot_inc,
                "net_tax_payable": tot_tax,
                "taxes_paid": paid,
                "refund_or_payable": ref_or_pay,
                "status_note": status_str,
            }

    for ay in rectified_ays:
        if ay in itr_map:
            itr_map[ay]["status_note"] = "Processed u/s 154 · ₹0 Demand (No Payment Due)"
            itr_map[ay]["refund_or_payable"] = 0.0

    return list(events.values()), list(itr_map.values())


# ============================================================
# 6. MATCHING & LEDGER ENRICHMENT + 3-YEAR NET WORTH REBUILD
# ============================================================
def apply_receipt_and_travel_enrichments_to_ledger(db_path: str = "expenses.db") -> dict:
    """
    Idempotently matches `order_enrichments` and `travel_bookings` 1-to-1 against `transactions`
    (within ±4 days & smart tolerance) to attach product/restaurant/flight details to `note`
    and refine categories (e.g., Flipkart Groceries -> Groceries, Clothing -> clothes, Electronics -> Electronics note).
    Never overwrites anti-double-counting notes (`Deduplicated`, `Superseded`, `CRED:`, `Reversed/Failed`, `Cross-Account`).
    """
    init_enrichment_tables(db_path)
    conn = sqlite3.connect(db_path)
    txns = pd.read_sql_query("SELECT * FROM transactions ORDER BY date ASC", conn)
    orders = pd.read_sql_query("SELECT * FROM order_enrichments ORDER BY order_date ASC", conn)
    bookings = pd.read_sql_query("SELECT * FROM travel_bookings ORDER BY booking_date ASC", conn)

    if txns.empty:
        conn.close()
        return {"orders_matched": 0, "travel_matched": 0}

    txns["dt"] = pd.to_datetime(txns["date"])
    protected_prefixes = ("Deduplicated", "CRED:", "Cross-Account Transfer", "Reversed/Failed UPI", "Superseded")

    used_txn_hashes = set()
    txn_updates = {}  # txn_hash -> (category, note)
    order_matches = {}
    booking_matches = {}

    # 1. Match Flipkart / Myntra / Zomato Orders
    if not orders.empty:
        orders["dt"] = pd.to_datetime(orders["order_date"])
        # Sort highest amount first so major electronics match cleanly first
        orders_sorted = orders.sort_values("amount", ascending=False)
        for _, od in orders_sorted.iterrows():
            plat = str(od["platform"])
            amt = float(od["amount"])
            odt = od["dt"]
            if amt <= 0 or pd.isna(odt):
                continue

            plat_kw = plat.upper()
            tol = max(12.0, 0.015 * amt)
            cands = txns[
                (txns["withdrawal"] > 0)
                & (txns["flow_type"] == "Expense")
                & (~txns["txn_hash"].isin(used_txn_hashes))
                & (~txns["note"].astype(str).str.startswith(protected_prefixes))
                & ((txns["dt"] - odt).abs() <= pd.Timedelta(days=4))
                & ((txns["withdrawal"] - amt).abs() <= tol)
                & (txns["narration"].astype(str).str.upper().str.contains(plat_kw, na=False))
            ]
            if cands.empty:
                continue
            scores = (cands["withdrawal"] - amt).abs() + (cands["dt"] - odt).abs().dt.days * 1.5
            best_idx = scores.idxmin()
            t_row = txns.loc[best_idx]
            th = str(t_row["txn_hash"])
            used_txn_hashes.add(th)
            order_matches[str(od["order_hash"])] = th

            cur_cat = str(t_row["category"])
            subcat = str(od["inferred_subcat"] or "")
            items = str(od["items_summary"] or "")
            recip = str(od["recipient"] or "").strip()
            holder_names = set(get_account_holder_names())
            recip_tag = f" [for {recip}]" if recip and recip.upper() not in holder_names else ""

            new_cat = cur_cat
            if plat == "Zomato":
                new_cat = "Food"
            elif subcat == "Groceries & Pantry" and cur_cat in ("Other", "clothes"):
                new_cat = "Groceries"
            elif subcat == "Apparel & Footwear" and cur_cat == "Other":
                new_cat = "clothes"
            elif subcat in ("Health & Personal Care", "Electronics & Gadgets", "Home & Household") and cur_cat == "clothes":
                # e.g., Myntra Bontress hair serum -> Health & Personal Care (Other) instead of clothes!
                new_cat = "Other"

            rich_note = f"Receipt · {plat} ({subcat}): {items}{recip_tag}"[:180]
            txn_updates[th] = (new_cat, rich_note)

    # 2. Match Travel Bookings (MakeMyTrip, IndiGo, IRCTC, Rapido/Uber)
    if not bookings.empty:
        bookings["dt"] = pd.to_datetime(bookings["booking_date"])
        bookings_sorted = bookings[bookings["amount"] > 0].sort_values("amount", ascending=False)
        for _, bk in bookings_sorted.iterrows():
            prov = str(bk["provider"])
            amt = float(bk["amount"])
            bdt = bk["dt"]
            if amt <= 0 or pd.isna(bdt):
                continue

            tol = max(25.0, 0.02 * amt)
            prov_pat = {
                "MakeMyTrip": "MAKE MY TRIP|MAKEMYTRIP|MMT|IBIBO|GOIBIBO",
                "IndiGo": "INDIGO|INTERGLOBE",
                "IRCTC": "IRCTC|RAIL",
                "Rapido": "RAPIDO",
                "Uber": "UBER",
                "Ola": "OLA",
            }.get(prov, prov.upper())

            cands = txns[
                (txns["withdrawal"] > 0)
                & (txns["flow_type"] == "Expense")
                & (~txns["txn_hash"].isin(used_txn_hashes))
                & (~txns["note"].astype(str).str.startswith(protected_prefixes))
                & ((txns["dt"] - bdt).abs() <= pd.Timedelta(days=5))
                & ((txns["withdrawal"] - amt).abs() <= tol)
                & (txns["narration"].astype(str).str.upper().str.contains(prov_pat, regex=True, na=False))
            ]
            if cands.empty:
                continue
            scores = (cands["withdrawal"] - amt).abs() + (cands["dt"] - bdt).abs().dt.days * 2.0
            best_idx = scores.idxmin()
            t_row = txns.loc[best_idx]
            th = str(t_row["txn_hash"])
            used_txn_hashes.add(th)
            booking_matches[str(bk["booking_hash"])] = th

            pnr_tag = f" · PNR {bk['pnr']}" if bk.get("pnr") else ""
            tdt_tag = f" · Travel {bk['travel_date']}" if bk.get("travel_date") else ""
            rich_note = f"Trip · {prov} {bk['booking_type']}: {bk['route_or_name']}{pnr_tag}{tdt_tag}"[:180]
            txn_updates[th] = (str(t_row["category"]), rich_note)

    for th, (ncat, nnote) in txn_updates.items():
        conn.execute("UPDATE transactions SET category=?, note=? WHERE txn_hash=?", (ncat, nnote, th))
    for oh, th in order_matches.items():
        conn.execute("UPDATE order_enrichments SET matched_txn_hash=? WHERE order_hash=?", (th, oh))
    for bh, th in booking_matches.items():
        conn.execute("UPDATE travel_bookings SET matched_txn_hash=? WHERE booking_hash=?", (th, bh))

    conn.commit()
    conn.close()
    return {"orders_matched": len(order_matches), "travel_matched": len(booking_matches)}


def apply_wealth_events_to_portfolio_holdings(db_path: str = "expenses.db") -> int:
    """
    Idempotently applies post-statement Groww MF allocations and CDSL Demat Credit/Debit events
    (strictly comparing each event against that holding's or asset class's `as_of_date`) to `portfolio_holdings`,
    auto-inserting brand-new post-statement stocks/MFs and marking each applied event so it is never double-counted.
    """
    init_enrichment_tables(db_path)
    conn = sqlite3.connect(db_path)
    holdings = pd.read_sql_query("SELECT * FROM portfolio_holdings", conn)
    events = pd.read_sql_query("SELECT * FROM wealth_tax_events ORDER BY event_date ASC", conn)
    if events.empty:
        conn.close()
        return 0

    # Per-asset-class statement cutoffs (prevents an MF statement date from blocking Equity events, and vice-versa)
    mf_dates = [
        str(d) for d in holdings[holdings["asset_class"] == "Mutual Funds"]["as_of_date"].dropna()
        if str(d).strip()
    ] if not holdings.empty else []
    eq_dates = [
        str(d) for d in holdings[holdings["asset_class"] != "Mutual Funds"]["as_of_date"].dropna()
        if str(d).strip()
    ] if not holdings.empty else []
    mf_cutoff = max(mf_dates) if mf_dates else ""
    eq_cutoff = max(eq_dates) if eq_dates else ""

    applied = 0

    for _, ev in events.iterrows():
        if str(ev.get("extra_json") or "") in ("applied_to_holdings", "skipped_mf_demat_dup"):
            continue
        ev_dt = str(ev.get("event_date") or "").strip()
        etype = str(ev.get("event_type") or "")
        if not ev_dt or etype not in ("Groww MF Allocation", "CDSL Demat Credit", "CDSL Demat Debit"):
            continue

        units = float(ev.get("units") or 0.0)
        amt = float(ev.get("amount") or 0.0)
        nav = float(ev.get("nav_or_price") or 0.0)
        isin = str(ev.get("isin_or_ref") or "").strip()
        title = str(ev.get("title") or "").strip()
        if units == 0:
            continue

        is_mf_ev = (etype == "Groww MF Allocation")
        # SEBI ISIN rule: `INF...` CDSL credits are Mutual Funds or ETFs.
        # Non-ETF Mutual Fund credits in CDSL duplicate `Groww MF Allocation` emails (which have exact ₹ amount & NAV),
        # so only apply `INF...` CDSL events when they match an existing ETF holding or clearly represent an ETF.
        is_cdsl_inf = etype.startswith("CDSL Demat") and isin.upper().startswith("INF")
        target_row = None
        if not holdings.empty:
            if etype.startswith("CDSL Demat") and isin:
                m = holdings[holdings["isin"].astype(str).str.upper() == isin.upper()]
                if not m.empty:
                    target_row = m.sort_values("quantity", ascending=False).iloc[0]
            elif is_mf_ev and title:
                mf_pool = holdings[holdings["asset_class"] == "Mutual Funds"]
                if mf_pool.empty:
                    mf_pool = holdings
                t_words = [w for w in re.sub(r"[^A-Z0-9\s]", "", title.upper()).split() if len(w) > 2][:5]
                if t_words:
                    scores = mf_pool["asset_name"].astype(str).str.upper().apply(
                        lambda n: sum(1 for w in t_words if w in n)
                    )
                    best_score = int(scores.max())
                    if best_score >= min(2, len(t_words)):
                        top_cands = mf_pool.loc[scores[scores == best_score].index]
                        target_row = top_cands.sort_values("quantity", ascending=False).iloc[0]

        if is_cdsl_inf and target_row is None:
            t_u_chk = title.upper()
            is_etf_title = any(k in t_u_chk for k in ("ETF", "EXCHANGE TRADED", "BEES", "GOLD", "SILVER"))
            if not is_etf_title:
                conn.execute(
                    "UPDATE wealth_tax_events SET extra_json='skipped_mf_demat_dup' WHERE event_hash=?",
                    (str(ev["event_hash"]),),
                )
                continue

        if target_row is not None:
            # Compare against THIS specific holding's own statement date
            target_as_of = str(target_row.get("as_of_date") or "").strip()
            if target_as_of and ev_dt <= target_as_of:
                continue

            hh = str(target_row["holding_hash"])
            old_qty = float(target_row["quantity"] or 0.0)
            old_inv = float(target_row["invested_value"] or 0.0)
            old_avg = float(target_row["avg_cost"] or 0.0)
            ltp = float(target_row["ltp"] or 0.0) or nav or old_avg

            new_qty = max(0.0, old_qty + units)
            if amt > 0:
                delta_inv = amt if units > 0 else -amt
            elif units > 0:
                # CDSL Demat Credit emails don't carry trade price; estimate cost from LTP/avg_cost so invested_value tracks growth
                delta_inv = round(units * (nav or ltp or old_avg), 2)
            else:
                # CDSL Demat Debit (sell): reduce invested basis proportionally using existing avg_cost
                delta_inv = round(units * (old_avg or (old_inv / old_qty if old_qty > 0 else ltp)), 2)

            new_inv = max(0.0, round(old_inv + delta_inv, 2))
            if new_qty == 0:
                new_inv = 0.0
            new_cur = round(new_qty * ltp, 2) if ltp > 0 else max(0.0, round(float(target_row["current_value"] or 0.0) + delta_inv, 2))
            new_avg = round(new_inv / new_qty, 4) if new_qty > 0 else old_avg
            new_pnl = round(new_cur - new_inv, 2)
            new_pct = round((new_pnl / new_inv * 100.0), 2) if new_inv > 0 else 0.0

            conn.execute(
                """UPDATE portfolio_holdings
                   SET quantity=?, avg_cost=?, ltp=?, invested_value=?, current_value=?, unrealized_pnl=?, pnl_pct=?, as_of_date=?
                   WHERE holding_hash=?""",
                (new_qty, new_avg, ltp, new_inv, new_cur, new_pnl, new_pct, ev_dt, hh),
            )
            conn.execute(
                "UPDATE wealth_tax_events SET extra_json='applied_to_holdings' WHERE event_hash=?",
                (str(ev["event_hash"]),),
            )
            h_idx = holdings.index[holdings["holding_hash"] == hh][0]
            holdings.at[h_idx, "quantity"] = new_qty
            holdings.at[h_idx, "avg_cost"] = new_avg
            holdings.at[h_idx, "ltp"] = ltp
            holdings.at[h_idx, "invested_value"] = new_inv
            holdings.at[h_idx, "current_value"] = new_cur
            holdings.at[h_idx, "as_of_date"] = ev_dt
            applied += 1
        elif units > 0:
            # Brand-new holding bought AFTER the latest statement for that asset class (never resurrect old sold stocks)
            cls_cutoff = mf_cutoff if is_mf_ev else eq_cutoff
            if cls_cutoff and ev_dt <= cls_cutoff:
                continue

            if is_mf_ev:
                asset_cls = "Mutual Funds"
                sub_cat = "Mutual Fund"
                broker = "Groww (Gmail Sync)"
                unit_price = nav if nav > 0 else (round(amt / units, 4) if amt > 0 else 0.0)
                inv_val = round(amt, 2) if amt > 0 else round(units * unit_price, 2)
                cur_val = inv_val
                hh_key = f"gmail_mf|{title.upper()}"
                isin_val = ""
            else:
                t_u = title.upper()
                asset_cls = "Gold / Commodities" if "GOLD" in t_u else ("ETFs" if "ETF" in t_u else "Indian Equities")
                sub_cat = "Gold ETF" if asset_cls == "Gold / Commodities" else ("ETF" if asset_cls == "ETFs" else "Direct Equity")
                broker = "Groww / CDSL (Gmail Sync)"
                unit_price = nav if nav > 0 else (round(amt / units, 2) if amt > 0 else 0.0)
                inv_val = round(amt, 2) if amt > 0 else round(units * unit_price, 2)
                cur_val = inv_val
                hh_key = f"gmail_cdsl|{isin.upper() or title.upper()}"
                isin_val = isin.upper()

            hh = hashlib.md5(hh_key.encode()).hexdigest()
            conn.execute(
                """INSERT OR REPLACE INTO portfolio_holdings
                   (holding_hash, asset_name, isin, asset_class, sub_category, folio_no, broker,
                    quantity, avg_cost, ltp, invested_value, current_value, unrealized_pnl, pnl_pct,
                    day_change_pct, xirr, ticker, as_of_date, price_updated_at, upload_id, source_file)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    hh, title[:120], isin_val, asset_cls, sub_cat, "", broker,
                    round(units, 4), unit_price, unit_price, inv_val, cur_val, 0.0, 0.0,
                    0.0, "", "", ev_dt, "", "gmail_wealth_sync", "Gmail Groww/CDSL Sync",
                ),
            )
            conn.execute(
                "UPDATE wealth_tax_events SET extra_json='applied_to_holdings' WHERE event_hash=?",
                (str(ev["event_hash"]),),
            )
            new_row = pd.DataFrame([{
                "holding_hash": hh, "asset_name": title[:120], "isin": isin_val,
                "asset_class": asset_cls, "sub_category": sub_cat, "folio_no": "", "broker": broker,
                "quantity": round(units, 4), "avg_cost": unit_price, "ltp": unit_price,
                "invested_value": inv_val, "current_value": cur_val, "as_of_date": ev_dt,
            }])
            holdings = pd.concat([holdings, new_row], ignore_index=True)
            applied += 1

    conn.commit()
    conn.close()
    return applied


def rebuild_monthly_net_worth_history(db_path: str = "expenses.db") -> int:
    """
    Reconstructs a 3-year monthly Net Worth history into `net_worth_snapshots` anchored to current
    verified Cash + FDs + Live Portfolio value, stepping cleanly through monthly ledger savings & equity deployments.
    Preserves any manual today snapshot while populating historical month-ends (`YYYY-MM-28/30/31`).
    """
    conn = sqlite3.connect(db_path)
    txns = pd.read_sql_query("SELECT * FROM transactions ORDER BY date ASC", conn)
    accts = pd.read_sql_query("SELECT * FROM wealth_accounts", conn)
    holdings = pd.read_sql_query("SELECT * FROM portfolio_holdings", conn)

    if txns.empty:
        conn.close()
        return 0

    txns["date"] = pd.to_datetime(txns["date"])
    txns["ym"] = txns["date"].dt.to_period("M")

    # Anchor at current live balances
    has_live_h = not holdings.empty
    cur_port = float(holdings["current_value"].sum()) if has_live_h else 0.0
    cur_inv_cost = float(holdings["invested_value"].sum()) if has_live_h else 0.0
    growth_mult = (cur_port / cur_inv_cost) if cur_inv_cost > 1000 else 1.08

    cur_liquid = 0.0
    cur_liab = 0.0
    for _, r in accts.iterrows():
        val = float(r.get("balance", 0.0) or 0.0)
        if val <= 0:
            continue
        if has_live_h and str(r.get("account_name", "")).startswith("Groww / Stocks (Ledger Cost Basis)"):
            continue
        if str(r.get("account_type", "Asset")) == "Liability":
            cur_liab += val
        elif str(r.get("asset_class", "")) not in ("Indian Equities", "Mutual Funds"):
            cur_liquid += val

    periods = sorted(txns["ym"].unique())
    if not periods:
        conn.close()
        return 0

    # Compute monthly net cash flow & monthly net investment flow
    m_flows = []
    for p in periods:
        grp = txns[txns["ym"] == p]
        inc = float(grp[grp["flow_type"] == "Income"]["deposit"].sum())
        liv = float(grp[grp["flow_type"].isin(["Expense", "Refund"]) & (grp["category"] != "Stocks")]["net_expense"].sum())
        inv = float(grp[grp["flow_type"] == "Investment"]["net_expense"].sum())
        # Net liquid change in month = Income - Living - Invested
        liquid_delta = inc - liv - inv
        m_flows.append({
            "ym": p,
            "snap_date": p.end_time.strftime("%Y-%m-%d"),
            "liquid_delta": liquid_delta,
            "inv_added": inv,
        })

    # Walk backward from latest period end to reconstruct month-end liquid & portfolio trajectory
    n = len(m_flows)
    liq_arr = [0.0] * n
    port_arr = [0.0] * n
    liq_arr[-1] = max(0.0, cur_liquid)
    port_arr[-1] = max(0.0, cur_port)

    for i in range(n - 1, 0, -1):
        prev_liq = max(0.0, liq_arr[i] - m_flows[i]["liquid_delta"])
        # Scale investment delta smoothly with portfolio multiple tapered by time
        t_frac = i / max(1, n - 1)
        eff_mult = 1.0 + (growth_mult - 1.0) * (0.4 + 0.6 * t_frac)
        prev_port = max(0.0, port_arr[i] - m_flows[i]["inv_added"] * eff_mult)
        liq_arr[i - 1] = round(prev_liq, 2)
        port_arr[i - 1] = round(prev_port, 2)

    written = 0
    for i, mf in enumerate(m_flows):
        s_dt = mf["snap_date"]
        tot_a = round(liq_arr[i] + port_arr[i], 2)
        nw_val = round(tot_a - cur_liab, 2)
        conn.execute(
            """INSERT OR REPLACE INTO net_worth_snapshots
               (snapshot_date, total_assets, total_liabilities, net_worth, liquid_assets, portfolio_value, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (s_dt, tot_a, cur_liab, nw_val, liq_arr[i], port_arr[i], "Auto-reconstructed 3Y trajectory"),
        )
        written += 1

    conn.commit()
    conn.close()
    return written


# ============================================================
# 7. BUILD GROUPED TRIPS SUMMARY FOR UI
# ============================================================
def build_trips_breakdown(df_txns: pd.DataFrame, bookings_df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Groups `Tour` & major outstation `Travel/Petrol` expenses into cohesive Trip clusters
    (combining ledger transactions + parsed Gmail flight/hotel/train PNRs).
    Returns (trip_clusters_df, detailed_bookings_df).
    """
    if df_txns is None or df_txns.empty:
        return pd.DataFrame(), bookings_df if bookings_df is not None else pd.DataFrame()

    tour_tx = df_txns[
        (df_txns["flow_type"].isin(["Expense", "Refund"]))
        & (
            (df_txns["category"] == "Tour")
            | (
                (df_txns["category"] == "Travel/Petrol")
                & (df_txns["narration"].astype(str).str.upper().str.contains("IRCTC|INDIGO|AIR|MAKEMYTRIP|GOIBIBO|BUS", regex=True, na=False))
            )
        )
    ].copy()

    if tour_tx.empty:
        return pd.DataFrame(), bookings_df if bookings_df is not None else pd.DataFrame()

    tour_tx = tour_tx.sort_values("date").reset_index(drop=True)
    # Cluster transactions separated by > 16 days into distinct trips/booking windows
    gaps = tour_tx["date"].diff().dt.days.fillna(0) > 16
    tour_tx["trip_id"] = gaps.cumsum()

    DEST_KEYWORDS = {
        "JAPAN / TOKYO / OSAKA": ["OSAKA", "TOKYO", "NARITA", "KIX", "NRT", "VIETNAM AIRLINES", "CATHAY"],
        "THAILAND (PHUKET & BANGKOK)": ["PHUKET", "BANGKOK", "KRABI", "THAILAND", "THB", "SUVARNABHUMI"],
        "KASHMIR & VAISHNO DEVI (KATRA / SRINAGAR / JAMMU)": ["KATRA", "JAMMU", "SRINAGAR", "IXJ", "SINA", "SVDK", "HELICOPTER", "PAHALGAM", "GULMARG"],
        "RAIPUR / CHENNAI": ["RAIPUR", "RPR", "CHENNAI", "MAA"],
        "GORAKHPUR / UP": ["GORAKHPUR", "GOP", "VARANASI", "LUCKNOW", "AYODHYA"],
        "HYDERABAD": ["HYDERABAD", "HYD", "SECUNDERABAD", "MUSHEERABAD", "KACHEGUDA"],
        "GOA": ["GOA", "GOI", "GOX", "PANJIM", "CALANGUTE"],
        "KERALA / KOCHI / MUNNAR": ["KOCHI", "COCHIN", "COK", "MUNNAR", "TRIVANDRUM"],
    }

    clusters = []
    for _, grp in tour_tx.groupby("trip_id"):
        d_min = grp["date"].min()
        d_max = grp["date"].max()
        blob = (" ".join(grp["narration"].astype(str)) + " " + " ".join(grp["note"].astype(str))).upper()

        # Also check Gmail travel bookings around this booking/travel window
        matched_routes = []
        if bookings_df is not None and not bookings_df.empty:
            bdf = bookings_df.copy()
            bdf["bdt"] = pd.to_datetime(bdf["booking_date"], errors="coerce")
            bdf["tdt"] = pd.to_datetime(bdf["travel_date"], errors="coerce")
            near = bdf[
                ((bdf["bdt"] >= d_min - pd.Timedelta(days=4)) & (bdf["bdt"] <= d_max + pd.Timedelta(days=4)))
                | ((bdf["tdt"] >= d_min - pd.Timedelta(days=4)) & (bdf["tdt"] <= d_max + pd.Timedelta(days=4)))
            ]
            if not near.empty:
                blob += " " + " ".join(near["route_or_name"].astype(str)).upper()
                matched_routes = near["route_or_name"].dropna().unique().tolist()

        dest_name = ""
        for label, kws in DEST_KEYWORDS.items():
            if any(k in blob for k in kws):
                dest_name = label
                break
        if not dest_name:
            if matched_routes:
                dest_name = matched_routes[0][:42]
            else:
                dest_name = f"Trip / Bookings ({d_min.strftime('%b %Y')})"

        flights_amt = float(grp[grp["narration"].astype(str).str.upper().str.contains("INDIGO|AIR|MAKEMYTRIP|GOIBIBO|TRAVEL ON SCAPIA|SCAPIA", regex=True, na=False)]["net_expense"].sum())
        rail_cab_amt = float(grp[grp["category"] == "Travel/Petrol"]["net_expense"].sum())
        tot_net = float(grp["net_expense"].sum())
        stays_local = max(0.0, tot_net - flights_amt - rail_cab_amt)

        span_str = d_min.strftime("%d %b %Y") if d_min == d_max else f"{d_min.strftime('%d %b')} – {d_max.strftime('%d %b %Y')}"
        clusters.append({
            "Trip / Destination": dest_name,
            "Window": span_str,
            "Start_Date": d_min,
            "Txns": len(grp),
            "Flights & Portals": round(flights_amt, 2),
            "Hotels / On-Trip Spend": round(stays_local, 2),
            "Rail & Transit": round(rail_cab_amt, 2),
            "Total Cost": round(tot_net, 2),
            "Routes / Notes": " · ".join(matched_routes[:3]) if matched_routes else "Ledger Tour & Travel spends",
        })

    trip_df = pd.DataFrame(clusters).sort_values("Total Cost", ascending=False).reset_index(drop=True)
    return trip_df, bookings_df if bookings_df is not None else pd.DataFrame()


# ============================================================
# 8. MASTER ORCHESTRATOR: 3-YEAR GMAIL DEEP SYNC
# ============================================================
def run_full_3year_gmail_enrichment(
    db_path: str = "expenses.db",
    years: int = 3,
    since_date: datetime | None = None,
    progress_cb=None,
) -> dict:
    """
    Runs all 4 Gmail upgrades over a single read-only IMAP connection (`BODY.PEEK[]`),
    stores structured records in SQLite, returns parsed HDFC Swiggy card transactions DataFrame
    for `app.py` to categorize + insert + run 6-layer reconciliation, and returns rich stats.
    """
    status = get_gmail_connection_status()
    if not status["connected"]:
        raise RuntimeError("Gmail is not connected. Connect via macOS Keychain first.")
    cfg = _kc_load("imap_config")
    if not cfg:
        raise RuntimeError("Active IMAP Keychain credentials required for multi-category Gmail scan.")

    init_enrichment_tables(db_path)
    eff_since = since_date if since_date is not None else (datetime.now() - timedelta(days=365 * years + 30))
    since_str = eff_since.strftime("%Y/%m/%d")

    def _step(pct: float, msg: str):
        if progress_cb:
            progress_cb(pct, msg)

    _step(0.08, "Connecting to Gmail (Read-Only TLS · BODY.PEEK[])...")
    with imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=_SSL_CTX) as M:
        M.login(cfg["email"], cfg["app_password"])
        typ, _ = M.select('"[Gmail]/All Mail"', readonly=True)
        if typ != "OK":
            M.select("INBOX", readonly=True)

        swiggy_l4 = get_card_last4("swiggy_hdfc")
        swiggy_filter = f"({swiggy_l4} OR Swiggy)" if swiggy_l4 else "Swiggy"
        _step(0.18, "1/4 Fetching 3 years of HDFC Swiggy Card spend alerts...")
        swiggy_emails = _fetch_raw_query_imap(
            M,
            f"after:{since_str} (from:alerts@hdfcbank.net OR from:alerts@hdfcbank.bank.in) {swiggy_filter}",
            max_msgs=500,
        )
        swiggy_txns_df = parse_swiggy_card_alert_emails(swiggy_emails)

        _step(0.38, "2/4 Fetching Flipkart, Myntra & Zomato order receipts...")
        fk_emails = _fetch_raw_query_imap(M, f"after:{since_str} from:rmt.flipkart.com (placed OR delivered)", max_msgs=350)
        myn_emails = _fetch_raw_query_imap(M, f"after:{since_str} from:updates@myntra.com (Confirmation OR Confirmed OR delivery OR delivered)", max_msgs=300)
        zom_emails = _fetch_raw_query_imap(M, f"after:{since_str} from:noreply@zomato.com order", max_msgs=300)

        fk_orders = parse_flipkart_emails(fk_emails)
        myn_orders = parse_myntra_emails(myn_emails)
        zom_orders = parse_zomato_emails(zom_emails)
        all_orders = fk_orders + myn_orders + zom_orders

        _step(0.62, "3/4 Fetching MakeMyTrip, IndiGo, IRCTC & Cab travel invoices...")
        mmt_emails = _fetch_raw_query_imap(
            M,
            f"after:{since_str} (from:noreply@makemytrip.com OR from:goibibo.com) (E-Ticket OR Voucher OR Booking) -Congratulations -Deal",
            max_msgs=120,
            include_pdf_bytes=True,
        )
        indigo_emails = _fetch_raw_query_imap(
            M,
            f"after:{since_str} from:6EGSTInvoice@goindigo.in",
            max_msgs=120,
            include_pdf_bytes=True,
        )
        transit_emails = _fetch_raw_query_imap(
            M,
            f"after:{since_str} (from:ticketadmin@irctc.co.in OR from:partner@rapido.bike OR from:uber.com OR from:olacabs.com) (Confirmation OR Invoice OR Trip)",
            max_msgs=200,
        )
        travel_list = parse_travel_emails(mmt_emails, indigo_emails, transit_emails)

        _step(0.82, "4/4 Fetching Groww SIPs, CDSL Demat credits, Dividends & ITR Tax filings...")
        groww_emails = _fetch_raw_query_imap(
            M,
            f'after:{since_str} from:noreply@groww.in (allocated OR "units allotted")',
            max_msgs=250,
        )
        cdsl_emails = _fetch_raw_query_imap(M, f"after:{since_str} from:services@cdslindia.co.in Demat", max_msgs=200)
        itd_emails = _fetch_raw_query_imap(
            M,
            f"after:{since_str} (from:communication@cpc.incometax.gov.in OR from:intimations@cpc.incometax.gov.in)",
            max_msgs=60,
            include_pdf_bytes=True,
        )
        div_emails = _fetch_raw_query_imap(
            M,
            f"after:{since_str} (from:kfintech.com OR from:linkintime.co.in OR from:enotices@nsdl.com) Dividend",
            max_msgs=120,
        )
        wealth_events, itr_rows = parse_wealth_and_tax_emails(groww_emails, cdsl_emails, itd_emails, div_emails)

    _step(0.92, "Persisting orders, travel bookings, wealth events & ITR summaries to SQLite...")
    conn = sqlite3.connect(db_path)
    for od in all_orders:
        conn.execute(
            """INSERT OR REPLACE INTO order_enrichments
               (order_hash, platform, order_id, order_date, amount, items_summary, inferred_subcat, recipient, matched_txn_hash, msg_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, COALESCE((SELECT matched_txn_hash FROM order_enrichments WHERE order_hash=?), ''), ?)""",
            (
                od["order_hash"], od["platform"], od["order_id"], od["order_date"],
                float(od["amount"]), od["items_summary"], od["inferred_subcat"], od["recipient"],
                od["order_hash"], od["msg_id"],
            ),
        )
    for bk in travel_list:
        conn.execute(
            """INSERT OR REPLACE INTO travel_bookings
               (booking_hash, provider, booking_id, booking_type, pnr, booking_date, travel_date, route_or_name, passengers, amount, matched_txn_hash, msg_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE((SELECT matched_txn_hash FROM travel_bookings WHERE booking_hash=?), ''), ?)""",
            (
                bk["booking_hash"], bk["provider"], bk["booking_id"], bk["booking_type"], bk["pnr"],
                bk["booking_date"], bk["travel_date"], bk["route_or_name"], bk["passengers"],
                float(bk["amount"]), bk["booking_hash"], bk["msg_id"],
            ),
        )
    for ev in wealth_events:
        conn.execute(
            """INSERT OR REPLACE INTO wealth_tax_events
               (event_hash, event_type, event_date, title, isin_or_ref, units, nav_or_price, amount, extra_json, msg_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?,
                       CASE WHEN (SELECT extra_json FROM wealth_tax_events WHERE event_hash=?) IN ('applied_to_holdings', 'skipped_mf_demat_dup')
                            THEN (SELECT extra_json FROM wealth_tax_events WHERE event_hash=?) ELSE ? END,
                       ?)""",
            (
                ev["event_hash"], ev["event_type"], ev["event_date"], ev["title"],
                ev["isin_or_ref"], float(ev["units"]), float(ev["nav_or_price"]),
                float(ev["amount"]), ev["event_hash"], ev["event_hash"], ev["extra_json"], ev["msg_id"],
            ),
        )
    for ir in itr_rows:
        conn.execute(
            """INSERT OR REPLACE INTO tax_returns_summary
               (assessment_year, itr_form, filed_date, ack_no, total_income, net_tax_payable, taxes_paid, refund_or_payable, status_note)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                ir["assessment_year"], ir["itr_form"], ir["filed_date"], ir["ack_no"],
                float(ir["total_income"]), float(ir["net_tax_payable"]),
                float(ir["taxes_paid"]), float(ir["refund_or_payable"]), ir["status_note"],
            ),
        )
    now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    summary_str = (
        f"Swiggy {len(swiggy_txns_df)} · Orders {len(all_orders)} · "
        f"Travel {len(travel_list)} · Wealth {len(wealth_events)} · ITR {len(itr_rows)}"
    )
    conn.execute(
        """INSERT OR REPLACE INTO sync_metadata (sync_key, last_sync_at, last_since_date, summary)
           VALUES ('gmail_deep_sync', ?, ?, ?)""",
        (now_ts, eff_since.strftime("%Y-%m-%d"), summary_str),
    )
    conn.commit()
    conn.close()

    return {
        "swiggy_txns_df": swiggy_txns_df,
        "swiggy_emails_scanned": len(swiggy_emails),
        "orders_parsed": len(all_orders),
        "flipkart_orders": len(fk_orders),
        "myntra_orders": len(myn_orders),
        "zomato_orders": len(zom_orders),
        "travel_bookings_parsed": len(travel_list),
        "wealth_events_parsed": len(wealth_events),
        "itr_years_parsed": len(itr_rows),
        "synced_since": eff_since.strftime("%d %b %Y"),
        "synced_at": now_ts,
    }
