import os
import glob
import importlib
import sqlite3
import hashlib
import threading
import uuid
from datetime import datetime, timedelta
import pandas as pd
import numpy as np
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

import parsers as _parsers_mod
import categorizer as _cat_mod
import analytics as _analytics_mod
import ui_theme as _ui_mod
import market_prices as _mp_mod
import kpi_drilldowns as _kd_mod
import gmail_sync as _gs_mod
import gmail_enricher as _ge_mod

# Auto-reload local helper modules if Streamlit hot-reloaded app.py while older versions were cached
if getattr(_ui_mod, "THEME_VERSION", 0) < 3 or not hasattr(_ui_mod, "render_groww_holdings_table"):
    importlib.reload(_ui_mod)
if not hasattr(_parsers_mod, "PDFPasswordRequired"):
    importlib.reload(_parsers_mod)
if not hasattr(_cat_mod, "classify_spend_tier"):
    importlib.reload(_cat_mod)
if not hasattr(_analytics_mod, "extract_clean_payee"):
    importlib.reload(_analytics_mod)
if not hasattr(_mp_mod, "refresh_holdings_live_prices"):
    importlib.reload(_mp_mod)
if getattr(_kd_mod, "DRILL_VERSION", 0) < 2 or not hasattr(_kd_mod, "render_chart_txn_drawer"):
    importlib.reload(_kd_mod)
    importlib.reload(_cat_mod)
    importlib.reload(_ui_mod)
if not hasattr(_gs_mod, "fetch_and_parse_live_gmail_txns"):
    importlib.reload(_gs_mod)
if not hasattr(_ge_mod, "run_full_3year_gmail_enrichment") or not hasattr(_ge_mod, "get_last_deep_sync_info"):
    importlib.reload(_ge_mod)

from parsers import detect_and_parse_pdf_full, parse_tabular_file, PDFPasswordRequired
from market_prices import refresh_holdings_live_prices, _is_mutual_fund_row
from user_profile import (
    get_card_last4,
    get_itemized_gmail_cards,
    load_user_profile,
    match_card_by_last4_or_text,
    save_user_profile,
)
from gmail_sync import (
    get_gmail_connection_status,
    test_and_save_imap_credentials,
    run_google_oauth_desktop_flow,
    disconnect_gmail_keychain,
    fetch_and_parse_live_gmail_txns,
)
from gmail_enricher import (
    apply_receipt_and_travel_enrichments_to_ledger,
    apply_wealth_events_to_portfolio_holdings,
    build_trips_breakdown,
    get_last_deep_sync_info,
    load_enrichment_tables,
    rebuild_monthly_net_worth_history,
    run_full_3year_gmail_enrichment,
)
from categorizer import (
    load_rules,
    save_rules,
    apply_categorization,
    categorize_row,
    classify_other_subbucket,
    classify_cred_payee,
    get_category_priority,
)
from excel_exporter import export_to_excel_bytes
from analytics import (
    FY_MONTH_NAMES,
    extract_clean_payee,
    tag_spend_tiers,
    build_fy_scorecard,
    build_fy_category_matrix,
    build_fy_monthly_overlay,
    compute_budget_status,
    compute_budget_history,
    infer_ledger_wealth_signals,
    compute_net_worth_summary,
)
from ui_theme import (
    CHART_PALETTE,
    CATEGORY_COLORS,
    hex_to_rgba,
    fmt_inr,
    inject_premium_theme,
    render_sidebar_brand,
    render_masthead,
    render_kpi_card,
    render_clickable_kpi_card,
    render_section_header,
    render_budget_bar,
    render_metric_strip,
    render_callout,
    render_groww_holdings_table,
    style_plotly,
)
from kpi_drilldowns import (
    extract_plotly_points,
    make_bars_selectable,
    render_chart_txn_drawer,
    render_overview_drilldown,
    render_budget_drilldown,
    render_fy_drilldown,
    render_nw_drilldown,
)

DB_PATH = "expenses.db"

st.set_page_config(
    page_title="Wealth Ledger — Personal Finance Intelligence",
    page_icon="◈",
    layout="wide",
    initial_sidebar_state="expanded",
)
inject_premium_theme()

# ---------- SESSION STATE ----------
st.session_state.setdefault("uploader_key", 0)
st.session_state.setdefault("nw_uploader_key", 0)
st.session_state.setdefault("mgr_editor_key", 0)
st.session_state.setdefault("txn_editor_key", 0)
st.session_state.setdefault("acct_editor_key", 0)
st.session_state.setdefault("parse_cache", {})
st.session_state.setdefault("upload_feedback", None)
st.session_state.setdefault("explorer_feedback", None)
st.session_state.setdefault("rules_feedback", None)
st.session_state.setdefault("budget_feedback", None)
st.session_state.setdefault("nw_feedback", None)
st.session_state.setdefault("ov_drill", None)
st.session_state.setdefault("bgt_drill", None)
st.session_state.setdefault("fy_drill", None)
st.session_state.setdefault("nw_drill", None)


# ---------- DATABASE LAYER ----------
def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            txn_hash TEXT PRIMARY KEY,
            date TEXT,
            source TEXT,
            narration TEXT,
            withdrawal REAL,
            deposit REAL,
            flow_type TEXT,
            category TEXT,
            net_expense REAL,
            note TEXT,
            upload_id TEXT DEFAULT '',
            source_file TEXT DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS uploads (
            upload_id TEXT PRIMARY KEY,
            filename TEXT,
            file_hash TEXT,
            stmt_type TEXT,
            uploaded_at TEXT,
            extracted_rows INTEGER,
            inserted_rows INTEGER,
            skipped_rows INTEGER,
            date_min TEXT,
            date_max TEXT,
            total_debits REAL,
            total_credits REAL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cred_details (
            cred_hash TEXT PRIMARY KEY,
            date TEXT,
            payee TEXT,
            amount REAL,
            upload_id TEXT DEFAULT '',
            source_file TEXT DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS card_bill_payments (
            pay_hash TEXT PRIMARY KEY,
            card_source TEXT,
            date TEXT,
            amount REAL,
            upload_id TEXT DEFAULT '',
            source_file TEXT DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS portfolio_holdings (
            holding_hash TEXT PRIMARY KEY,
            asset_name TEXT,
            isin TEXT,
            asset_class TEXT,
            sub_category TEXT DEFAULT '',
            folio_no TEXT DEFAULT '',
            broker TEXT,
            quantity REAL,
            avg_cost REAL,
            ltp REAL DEFAULT 0.0,
            invested_value REAL,
            current_value REAL,
            unrealized_pnl REAL,
            pnl_pct REAL,
            day_change_pct REAL DEFAULT 0.0,
            xirr TEXT DEFAULT '',
            ticker TEXT DEFAULT '',
            as_of_date TEXT,
            price_updated_at TEXT DEFAULT '',
            upload_id TEXT DEFAULT '',
            source_file TEXT DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wealth_accounts (
            account_id TEXT PRIMARY KEY,
            account_name TEXT,
            account_type TEXT,
            asset_class TEXT,
            balance REAL,
            updated_at TEXT,
            notes TEXT DEFAULT ''
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS net_worth_snapshots (
            snapshot_date TEXT PRIMARY KEY,
            total_assets REAL,
            total_liabilities REAL,
            net_worth REAL,
            liquid_assets REAL,
            portfolio_value REAL,
            notes TEXT DEFAULT ''
        )
    """)
    # Migrate older databases seamlessly
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()}
    if "upload_id" not in existing_cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN upload_id TEXT DEFAULT ''")
    if "source_file" not in existing_cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN source_file TEXT DEFAULT ''")
    ph_cols = {row[1] for row in conn.execute("PRAGMA table_info(portfolio_holdings)").fetchall()}
    for col_name, col_def in [
        ("sub_category", "TEXT DEFAULT ''"),
        ("folio_no", "TEXT DEFAULT ''"),
        ("ltp", "REAL DEFAULT 0.0"),
        ("day_change_pct", "REAL DEFAULT 0.0"),
        ("xirr", "TEXT DEFAULT ''"),
        ("ticker", "TEXT DEFAULT ''"),
        ("price_updated_at", "TEXT DEFAULT ''"),
    ]:
        if col_name not in ph_cols:
            conn.execute(f"ALTER TABLE portfolio_holdings ADD COLUMN {col_name} {col_def}")
    conn.commit()
    conn.close()


def make_hash(row, occ: int = 0) -> str:
    key = f"{pd.to_datetime(row['date']).strftime('%Y-%m-%d')}|{row['source']}|{str(row['narration'])[:80]}|{round(float(row['withdrawal']),2)}|{round(float(row['deposit']),2)}"
    if occ > 0:
        key += f"|#{occ}"
    return hashlib.md5(key.encode()).hexdigest()


def make_cred_hash(row, occ: int = 0) -> str:
    key = f"CRED|{pd.to_datetime(row['date']).strftime('%Y-%m-%d')}|{str(row['narration'])[:80]}|{round(float(row['withdrawal']),2)}"
    if occ > 0:
        key += f"|#{occ}"
    return hashlib.md5(key.encode()).hexdigest()


def make_billpay_hash(row, occ: int = 0) -> str:
    key = f"BILLPAY|{row['card_source']}|{pd.to_datetime(row['date']).strftime('%Y-%m-%d')}|{round(float(row['amount']),2)}"
    if occ > 0:
        key += f"|#{occ}"
    return hashlib.md5(key.encode()).hexdigest()


def compute_df_hashes(df: pd.DataFrame, hash_fn=make_hash) -> list[str]:
    """Assigns occurrence-indexed hashes so genuine identical same-day transactions within a statement are never dropped."""
    if df is None or df.empty:
        return []
    seen_counts = {}
    out = []
    for _, r in df.iterrows():
        base_h = hash_fn(r, 0)
        occ = seen_counts.get(base_h, 0)
        seen_counts[base_h] = occ + 1
        out.append(base_h if occ == 0 else hash_fn(r, occ))
    return out


def get_existing_hashes() -> set:
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT txn_hash FROM transactions").fetchall()
    conn.close()
    return {r[0] for r in rows}


def get_existing_billpay_hashes() -> set:
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT pay_hash FROM card_bill_payments").fetchall()
    conn.close()
    return {r[0] for r in rows}


def get_existing_cred_hashes() -> set:
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT cred_hash FROM cred_details").fetchall()
    conn.close()
    return {r[0] for r in rows}


def load_all_txns() -> pd.DataFrame:
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query("SELECT * FROM transactions ORDER BY date ASC", conn)
    conn.close()
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
        df["upload_id"] = df["upload_id"].fillna("")
        df["source_file"] = df["source_file"].fillna("")
    return df


def load_uploads_summary() -> pd.DataFrame:
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query(
        """
        SELECT
            u.upload_id,
            u.filename,
            u.stmt_type,
            u.uploaded_at,
            CASE
                WHEN u.stmt_type = 'CRED Statement' THEN (SELECT COUNT(*) FROM cred_details c WHERE c.upload_id = u.upload_id)
                WHEN u.stmt_type = 'Portfolio Holdings' THEN (SELECT COUNT(*) FROM portfolio_holdings p WHERE p.upload_id = u.upload_id)
                ELSE COUNT(t.txn_hash)
            END AS live_rows,
            COALESCE(MIN(t.date), u.date_min) AS date_min,
            COALESCE(MAX(t.date), u.date_max) AS date_max,
            CASE
                WHEN u.stmt_type IN ('CRED Statement', 'Portfolio Holdings') THEN u.total_debits
                ELSE COALESCE(SUM(t.withdrawal), 0.0)
            END AS total_debits,
            CASE
                WHEN u.stmt_type = 'Portfolio Holdings' THEN u.total_credits
                ELSE COALESCE(SUM(t.deposit), 0.0)
            END AS total_credits
        FROM uploads u
        LEFT JOIN transactions t ON t.upload_id = u.upload_id
        GROUP BY u.upload_id
        ORDER BY u.uploaded_at DESC
        """,
        conn,
    )
    legacy = conn.execute(
        """
        SELECT
            COUNT(*) AS cnt,
            MIN(date) AS date_min,
            MAX(date) AS date_max,
            COALESCE(SUM(withdrawal), 0.0) AS total_debits,
            COALESCE(SUM(deposit), 0.0) AS total_credits
        FROM transactions
        WHERE upload_id IS NULL OR upload_id = ''
        """
    ).fetchone()
    conn.close()

    if legacy and legacy[0] > 0:
        legacy_row = pd.DataFrame([{
            "upload_id": "__LEGACY__",
            "filename": "Earlier / Unattributed Imports",
            "stmt_type": "Legacy",
            "uploaded_at": "—",
            "live_rows": int(legacy[0]),
            "date_min": legacy[1] or "—",
            "date_max": legacy[2] or "—",
            "total_debits": float(legacy[3] or 0.0),
            "total_credits": float(legacy[4] or 0.0),
        }])
        df = pd.concat([df, legacy_row], ignore_index=True)
    return df


def record_upload_and_upsert(
    df: pd.DataFrame,
    filename: str,
    file_hash: str,
    stmt_type: str,
    bill_payments_df: pd.DataFrame = None,
) -> tuple[int, int]:
    has_txns = df is not None and not df.empty
    has_bp = bill_payments_df is not None and not bill_payments_df.empty
    if not has_txns and not has_bp:
        return 0, 0
    upload_id = f"{file_hash[:10]}_{uuid.uuid4().hex[:6]}"
    conn = sqlite3.connect(DB_PATH)
    inserted = 0
    inserted_dates = []
    inserted_debits = 0.0
    inserted_credits = 0.0

    if has_txns:
        row_hashes = compute_df_hashes(df, make_hash)
        for h, (_, r) in zip(row_hashes, df.iterrows()):
            dt_str = pd.to_datetime(r["date"]).strftime("%Y-%m-%d")
            wd = float(r["withdrawal"])
            dp = float(r["deposit"])
            cur = conn.execute(
                """INSERT OR IGNORE INTO transactions
                   (txn_hash, date, source, narration, withdrawal, deposit, flow_type, category, net_expense, note, upload_id, source_file)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    h,
                    dt_str,
                    str(r["source"]),
                    str(r["narration"]),
                    wd,
                    dp,
                    str(r["flow_type"]),
                    str(r["category"]),
                    float(r["net_expense"]),
                    str(r["note"]),
                    upload_id,
                    filename,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
                inserted_dates.append(dt_str)
                inserted_debits += wd
                inserted_credits += dp

    bp_inserted = 0
    if has_bp:
        bp_hashes = compute_df_hashes(bill_payments_df, make_billpay_hash)
        for bh, (_, bp) in zip(bp_hashes, bill_payments_df.iterrows()):
            bdt = pd.to_datetime(bp["date"]).strftime("%Y-%m-%d")
            bamt = float(bp["amount"])
            cur_bp = conn.execute(
                """INSERT OR IGNORE INTO card_bill_payments (pay_hash, card_source, date, amount, upload_id, source_file)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (bh, str(bp["card_source"]), bdt, bamt, upload_id, filename),
            )
            if cur_bp.rowcount > 0:
                bp_inserted += 1
                if not inserted_dates:
                    inserted_dates.append(bdt)

    skipped = (len(df) if has_txns else 0) - inserted
    if inserted > 0 or bp_inserted > 0:
        conn.execute(
            """INSERT INTO uploads
               (upload_id, filename, file_hash, stmt_type, uploaded_at, extracted_rows, inserted_rows, skipped_rows, date_min, date_max, total_debits, total_credits)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                upload_id,
                filename,
                file_hash,
                stmt_type,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                int(len(df) if has_txns else 0),
                int(inserted),
                int(skipped),
                min(inserted_dates) if inserted_dates else "",
                max(inserted_dates) if inserted_dates else "",
                float(inserted_debits),
                float(inserted_credits),
            ),
        )
    conn.commit()
    conn.close()
    return inserted, skipped


def record_cred_upload(df: pd.DataFrame, filename: str, file_hash: str) -> tuple[int, int]:
    """Stores CRED transaction lookup entries (without duplicating HDFC transactions)."""
    if df.empty:
        return 0, 0
    upload_id = f"cred_{file_hash[:10]}_{uuid.uuid4().hex[:6]}"
    conn = sqlite3.connect(DB_PATH)
    inserted = 0
    inserted_dates = []
    inserted_amt = 0.0
    cred_hashes = compute_df_hashes(df, make_cred_hash)
    for h, (_, r) in zip(cred_hashes, df.iterrows()):
        dt_str = pd.to_datetime(r["date"]).strftime("%Y-%m-%d")
        amt = float(r["withdrawal"])
        cur = conn.execute(
            """INSERT OR IGNORE INTO cred_details (cred_hash, date, payee, amount, upload_id, source_file)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (h, dt_str, str(r["narration"]), amt, upload_id, filename),
        )
        if cur.rowcount > 0:
            inserted += 1
            inserted_dates.append(dt_str)
            inserted_amt += amt
    skipped = len(df) - inserted
    if inserted > 0:
        conn.execute(
            """INSERT INTO uploads
               (upload_id, filename, file_hash, stmt_type, uploaded_at, extracted_rows, inserted_rows, skipped_rows, date_min, date_max, total_debits, total_credits)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                upload_id,
                filename,
                file_hash,
                "CRED Statement",
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                int(len(df)),
                int(inserted),
                int(skipped),
                min(inserted_dates),
                max(inserted_dates),
                float(inserted_amt),
                0.0,
            ),
        )
    conn.commit()
    conn.close()
    return inserted, skipped


def delete_uploads(upload_ids: list[str]) -> tuple[int, int]:
    if not upload_ids:
        return 0, 0
    conn = sqlite3.connect(DB_PATH)
    deleted_txns = 0
    deleted_files = 0
    for uid in upload_ids:
        if uid == "__LEGACY__":
            cur = conn.execute("DELETE FROM transactions WHERE upload_id IS NULL OR upload_id = ''")
            deleted_txns += cur.rowcount
            deleted_files += 1
        else:
            cur1 = conn.execute("DELETE FROM transactions WHERE upload_id = ?", (uid,))
            cur2 = conn.execute("DELETE FROM cred_details WHERE upload_id = ?", (uid,))
            cur3 = conn.execute("DELETE FROM portfolio_holdings WHERE upload_id = ?", (uid,))
            conn.execute("DELETE FROM card_bill_payments WHERE upload_id = ?", (uid,))
            deleted_txns += cur1.rowcount + cur2.rowcount + cur3.rowcount
            conn.execute("DELETE FROM uploads WHERE upload_id = ?", (uid,))
            deleted_files += 1
    conn.commit()
    conn.close()
    return deleted_txns, deleted_files


def delete_txns_by_hash(hashes: list[str]) -> int:
    if not hashes:
        return 0
    conn = sqlite3.connect(DB_PATH)
    placeholders = ",".join(["?"] * len(hashes))
    cur = conn.execute(f"DELETE FROM transactions WHERE txn_hash IN ({placeholders})", hashes)
    deleted = cur.rowcount
    # Prune non-CRED/non-Holdings uploads that no longer have any remaining transactions or bill payments
    conn.execute(
        """DELETE FROM uploads
           WHERE stmt_type NOT IN ('CRED Statement', 'Portfolio Holdings')
             AND upload_id NOT IN (SELECT DISTINCT upload_id FROM transactions WHERE upload_id IS NOT NULL AND upload_id != '')
             AND upload_id NOT IN (SELECT DISTINCT upload_id FROM card_bill_payments WHERE upload_id IS NOT NULL AND upload_id != '')"""
    )
    conn.commit()
    conn.close()
    return deleted


def clear_database():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DELETE FROM transactions")
    conn.execute("DELETE FROM cred_details")
    conn.execute("DELETE FROM card_bill_payments")
    conn.execute("DELETE FROM portfolio_holdings")
    conn.execute("DELETE FROM uploads")
    conn.commit()
    conn.close()


# ---------- PORTFOLIO HOLDINGS & WEALTH ACCOUNTS DB LAYER ----------
def load_portfolio_holdings() -> pd.DataFrame:
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query("SELECT * FROM portfolio_holdings ORDER BY current_value DESC", conn)
    conn.close()
    return df


def update_holdings_live_prices_in_db(df: pd.DataFrame):
    """Persists refreshed live NSE/AMFI prices, valuations, and cached tickers back to SQLite."""
    if df is None or df.empty:
        return
    conn = sqlite3.connect(DB_PATH)
    for _, r in df.iterrows():
        conn.execute(
            """UPDATE portfolio_holdings
               SET ltp=?, current_value=?, unrealized_pnl=?, pnl_pct=?, day_change_pct=?, ticker=?, isin=?, price_updated_at=?
               WHERE holding_hash=?""",
            (
                float(r.get("ltp", 0.0) or 0.0),
                float(r.get("current_value", 0.0) or 0.0),
                float(r.get("unrealized_pnl", 0.0) or 0.0),
                float(r.get("pnl_pct", 0.0) or 0.0),
                float(r.get("day_change_pct", 0.0) or 0.0),
                str(r.get("ticker", "") or ""),
                str(r.get("isin", "") or ""),
                str(r.get("price_updated_at", "") or ""),
                str(r["holding_hash"]),
            ),
        )
    conn.commit()
    conn.close()


def record_holdings_upload(
    holdings_df: pd.DataFrame,
    filename: str,
    file_hash: str,
    replace_same_broker: bool = True,
) -> tuple[int, int]:
    """Stores parsed Groww/CAS portfolio holdings snapshot in SQLite."""
    if holdings_df is None or holdings_df.empty:
        return 0, 0
    upload_id = f"port_{file_hash[:10]}_{uuid.uuid4().hex[:6]}"
    conn = sqlite3.connect(DB_PATH)
    brokers = sorted(holdings_df["broker"].dropna().astype(str).unique().tolist())
    if replace_same_broker and brokers:
        placeholders = ",".join(["?"] * len(brokers))
        old_uids = [
            r[0]
            for r in conn.execute(
                f"SELECT DISTINCT upload_id FROM portfolio_holdings WHERE broker IN ({placeholders})",
                brokers,
            ).fetchall()
            if r[0]
        ]
        conn.execute(f"DELETE FROM portfolio_holdings WHERE broker IN ({placeholders})", brokers)
        for ouid in old_uids:
            rem = conn.execute("SELECT COUNT(*) FROM portfolio_holdings WHERE upload_id = ?", (ouid,)).fetchone()[0]
            if rem == 0:
                conn.execute("DELETE FROM uploads WHERE upload_id = ? AND stmt_type = 'Portfolio Holdings'", (ouid,))

    inserted = 0
    tot_inv = 0.0
    tot_cur = 0.0
    as_of_dates = []
    for idx_h, (_, r) in enumerate(holdings_df.iterrows()):
        folio = str(r.get("folio_no", "") or "")
        key = f"{r['broker']}|{r.get('isin', '')}|{folio}|{r['asset_name']}|{idx_h}"
        hh = hashlib.md5(key.encode()).hexdigest()
        qty = float(r.get("quantity", 0.0) or 0.0)
        inv = float(r.get("invested_value", 0.0) or 0.0)
        cur = float(r.get("current_value", 0.0) or 0.0)
        ltp = float(r.get("ltp", 0.0) or 0.0)
        if ltp <= 0 and qty > 0:
            ltp = round(cur / qty, 4)
        pnl = float(r.get("unrealized_pnl", cur - inv) or 0.0)
        pnl_pct = float(r.get("pnl_pct", (pnl / inv * 100.0) if inv > 0 else 0.0) or 0.0)
        as_of = str(r.get("as_of_date", datetime.now().strftime("%Y-%m-%d")))
        conn.execute(
            """INSERT OR REPLACE INTO portfolio_holdings
               (holding_hash, asset_name, isin, asset_class, sub_category, folio_no, broker,
                quantity, avg_cost, ltp, invested_value, current_value, unrealized_pnl, pnl_pct,
                day_change_pct, xirr, ticker, as_of_date, price_updated_at, upload_id, source_file)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                hh,
                str(r["asset_name"]),
                str(r.get("isin", "") or ""),
                str(r.get("asset_class", "Indian Equities")),
                str(r.get("sub_category", "") or ""),
                folio,
                str(r.get("broker", "Groww")),
                qty,
                float(r.get("avg_cost", 0.0) or 0.0),
                ltp,
                inv,
                cur,
                pnl,
                pnl_pct,
                float(r.get("day_change_pct", 0.0) or 0.0),
                str(r.get("xirr", "") or ""),
                str(r.get("ticker", "") or ""),
                as_of,
                str(r.get("price_updated_at", "") or ""),
                upload_id,
                filename,
            ),
        )
        inserted += 1
        tot_inv += inv
        tot_cur += cur
        as_of_dates.append(as_of)

    if inserted > 0:
        conn.execute(
            """INSERT INTO uploads
               (upload_id, filename, file_hash, stmt_type, uploaded_at, extracted_rows, inserted_rows, skipped_rows, date_min, date_max, total_debits, total_credits)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                upload_id,
                filename,
                file_hash,
                "Portfolio Holdings",
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                int(len(holdings_df)),
                int(inserted),
                0,
                min(as_of_dates),
                max(as_of_dates),
                float(tot_inv),
                float(tot_cur),
            ),
        )
        # Supersede any Gmail-synthesized rows now covered by this newer official statement,
        # and re-enable post-statement wealth events so newer Groww SIP / CDSL buys apply automatically.
        uploaded_classes = set(holdings_df["asset_class"].dropna().astype(str).tolist()) if "asset_class" in holdings_df.columns else set()
        min_as_of = min(as_of_dates)
        max_as_of = max(as_of_dates)
        if "Mutual Funds" in uploaded_classes:
            conn.execute(
                "DELETE FROM portfolio_holdings WHERE upload_id = 'gmail_wealth_sync' AND asset_class = 'Mutual Funds' AND as_of_date <= ?",
                (max_as_of,),
            )
            try:
                conn.execute(
                    "UPDATE wealth_tax_events SET extra_json = '' WHERE event_type = 'Groww MF Allocation' AND extra_json = 'applied_to_holdings' AND event_date > ?",
                    (min_as_of,),
                )
            except sqlite3.OperationalError:
                pass
        if any(c != "Mutual Funds" for c in uploaded_classes):
            conn.execute(
                "DELETE FROM portfolio_holdings WHERE upload_id = 'gmail_wealth_sync' AND asset_class != 'Mutual Funds' AND as_of_date <= ?",
                (max_as_of,),
            )
            try:
                conn.execute(
                    "UPDATE wealth_tax_events SET extra_json = '' WHERE event_type LIKE 'CDSL Demat%' AND extra_json = 'applied_to_holdings' AND event_date > ?",
                    (min_as_of,),
                )
            except sqlite3.OperationalError:
                pass
    conn.commit()
    conn.close()
    if inserted > 0:
        try:
            apply_wealth_events_to_portfolio_holdings(DB_PATH)
        except Exception:
            pass
    return inserted, 0


def load_wealth_accounts() -> pd.DataFrame:
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query("SELECT * FROM wealth_accounts ORDER BY account_type ASC, balance DESC", conn)
    conn.close()
    return df


def save_wealth_accounts(df: pd.DataFrame):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DELETE FROM wealth_accounts")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    for _, r in df.iterrows():
        name = str(r.get("account_name", "")).strip()
        if not name:
            continue
        aid = str(r.get("account_id", "")).strip() or hashlib.md5(name.lower().encode()).hexdigest()[:12]
        conn.execute(
            """INSERT OR REPLACE INTO wealth_accounts
               (account_id, account_name, account_type, asset_class, balance, updated_at, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                aid,
                name,
                str(r.get("account_type", "Asset")),
                str(r.get("asset_class", "Cash & Bank")),
                float(r.get("balance", 0.0) or 0.0),
                now_str,
                str(r.get("notes", "") or ""),
            ),
        )
    conn.commit()
    conn.close()


def sync_wealth_accounts_from_ledger(signals: dict, only_if_empty: bool = False):
    """Seeds or updates auto-detected HDFC Cash Balance, Fixed Deposits, and Ledger Invested Capital."""
    existing = load_wealth_accounts()
    if only_if_empty and not existing.empty:
        return
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    auto_rows = [
        {
            "account_id": "auto_hdfc_bank",
            "account_name": "HDFC Savings Bank",
            "account_type": "Asset",
            "asset_class": "Cash & Bank",
            "balance": float(signals.get("hdfc_balance", 0.0)),
            "updated_at": now_str,
            "notes": f"Auto-synced closing balance ({signals.get('hdfc_balance_date', 'latest stmt')})" if signals.get("hdfc_balance_date") else "Update with current bank balance",
        },
        {
            "account_id": "auto_hdfc_fd",
            "account_name": "HDFC Fixed Deposits",
            "account_type": "Asset",
            "asset_class": "Fixed Deposits",
            "balance": float(signals.get("fd_total", 0.0)),
            "updated_at": now_str,
            "notes": "Auto-detected from HDFC FD transfers",
        },
        {
            "account_id": "auto_groww_cost",
            "account_name": "Groww / Stocks (Ledger Cost Basis)",
            "account_type": "Asset",
            "asset_class": "Indian Equities",
            "balance": float(signals.get("stocks_net_invested", 0.0)),
            "updated_at": now_str,
            "notes": "Auto-replaced once Groww/CAS Holdings file is uploaded",
        },
    ]
    if existing.empty:
        # Also provide helpful starter placeholders at ₹0 so user can fill SBI/EPF/RSUs easily
        auto_rows.extend([
            {"account_id": "manual_sbi", "account_name": "SBI Savings Account", "account_type": "Asset", "asset_class": "Cash & Bank", "balance": 0.0, "updated_at": now_str, "notes": "Enter current SBI balance"},
            {"account_id": "manual_epf", "account_name": "EPF / PPF Retirement", "account_type": "Asset", "asset_class": "EPF / Retirement", "balance": 0.0, "updated_at": now_str, "notes": "Enter EPFO passbook balance"},
            {"account_id": "manual_rsu", "account_name": "Employer RSUs / Vested Equity", "account_type": "Asset", "asset_class": "RSUs / Global Equity", "balance": 0.0, "updated_at": now_str, "notes": "Vested RSU value in INR"},
            {"account_id": "manual_cc_due", "account_name": "Unbilled Credit Card Dues", "account_type": "Liability", "asset_class": "Credit Card Dues", "balance": 0.0, "updated_at": now_str, "notes": "Current unpaid CC balance"},
        ])
        save_wealth_accounts(pd.DataFrame(auto_rows))
    else:
        merged = existing.copy()
        for ar in auto_rows:
            mask = merged["account_id"] == ar["account_id"]
            if mask.any():
                merged.loc[mask, "balance"] = ar["balance"]
                merged.loc[mask, "updated_at"] = ar["updated_at"]
                merged.loc[mask, "notes"] = ar["notes"]
            else:
                merged = pd.concat([merged, pd.DataFrame([ar])], ignore_index=True)
        save_wealth_accounts(merged)


def load_nw_snapshots() -> pd.DataFrame:
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query("SELECT * FROM net_worth_snapshots ORDER BY snapshot_date ASC", conn)
    conn.close()
    return df


def save_nw_snapshot(nw: dict, notes: str = ""):
    conn = sqlite3.connect(DB_PATH)
    snap_dt = datetime.now().strftime("%Y-%m-%d")
    conn.execute(
        """INSERT OR REPLACE INTO net_worth_snapshots
           (snapshot_date, total_assets, total_liabilities, net_worth, liquid_assets, portfolio_value, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            snap_dt,
            float(nw["total_assets"]),
            float(nw["total_liabilities"]),
            float(nw["net_worth"]),
            float(nw["liquid_assets"]),
            float(nw["portfolio_current"]),
            notes,
        ),
    )
    conn.commit()
    conn.close()


def update_categorization_in_place(df: pd.DataFrame):
    if df.empty:
        return
    conn = sqlite3.connect(DB_PATH)
    for _, r in df.iterrows():
        conn.execute(
            "UPDATE transactions SET flow_type=?, category=?, net_expense=?, note=? WHERE txn_hash=?",
            (str(r["flow_type"]), str(r["category"]), float(r["net_expense"]), str(r["note"]), str(r["txn_hash"])),
        )
    conn.commit()
    conn.close()


def normalize_prebuilt_tracker(tab_df: pd.DataFrame) -> pd.DataFrame:
    ren = {
        "Date": "date",
        "Source": "source",
        "Narration / Merchant": "narration",
        "Narration": "narration",
        "Withdrawal (₹)": "withdrawal",
        "Withdrawal": "withdrawal",
        "Deposit (₹)": "deposit",
        "Deposit": "deposit",
        "Flow Type": "flow_type",
        "Category": "category",
        "Net Expense (₹)": "net_expense",
        "Net Expense": "net_expense",
        "Notes": "note",
        "Note": "note",
    }
    tdf = tab_df.rename(columns=ren).copy()
    tdf["date"] = pd.to_datetime(tdf["date"], errors="coerce")
    tdf = tdf.dropna(subset=["date"])
    for col in ["withdrawal", "deposit", "net_expense"]:
        if col not in tdf.columns:
            tdf[col] = 0.0
        tdf[col] = pd.to_numeric(tdf[col], errors="coerce").fillna(0.0)
    for col, default in [("source", "Tracker Excel"), ("narration", ""), ("flow_type", "Expense"), ("category", "Other"), ("note", "")]:
        if col not in tdf.columns:
            tdf[col] = default
        tdf[col] = tdf[col].fillna(default).astype(str)
    return tdf


def get_parsed_file(filename: str, raw_bytes: bytes, password: str = "") -> dict:
    """Caches file parsing in session_state by (filename, md5, password) to avoid reparsing on every rerun."""
    file_hash = hashlib.md5(raw_bytes).hexdigest()
    pw_hash = hashlib.md5(password.encode()).hexdigest()[:8] if password else ""
    cache_key = f"{filename}::{file_hash}::{pw_hash}"
    if cache_key in st.session_state["parse_cache"]:
        return st.session_state["parse_cache"][cache_key]

    entry = {
        "filename": filename,
        "file_hash": file_hash,
        "kind": None,
        "stmt_type": None,
        "df": pd.DataFrame(),
        "bill_payments_df": pd.DataFrame(),
        "error": None,
    }
    try:
        if filename.lower().endswith(".pdf"):
            stmt_type, parsed_df, bill_pays_df = detect_and_parse_pdf_full(raw_bytes, filename, password=password)
            entry["kind"] = "PORTFOLIO_HOLDINGS" if stmt_type == "Portfolio Holdings" else "PDF"
            entry["stmt_type"] = stmt_type
            entry["df"] = parsed_df
            entry["bill_payments_df"] = bill_pays_df
        else:
            kind, tab_df = parse_tabular_file(raw_bytes, filename)
            entry["kind"] = kind
            if kind == "PREBUILT_TRACKER":
                entry["stmt_type"] = "Pre-built Excel"
                entry["df"] = normalize_prebuilt_tracker(tab_df)
            elif kind == "PORTFOLIO_HOLDINGS":
                entry["stmt_type"] = "Portfolio Holdings"
                entry["df"] = tab_df
            else:
                entry["stmt_type"] = "CSV / Excel (Needs Mapping)"
                entry["df"] = tab_df
    except PDFPasswordRequired as exc:
        entry["kind"] = "PASSWORD_REQUIRED"
        entry["stmt_type"] = "Encrypted PDF"
        entry["error"] = str(exc)
    except Exception as exc:
        entry["kind"] = "ERROR"
        entry["stmt_type"] = "Parse Error"
        entry["error"] = str(exc)

    st.session_state["parse_cache"][cache_key] = entry
    return entry


def count_new_vs_existing(parsed_df: pd.DataFrame, existing_hashes: set, hash_fn=make_hash) -> tuple[int, int]:
    if parsed_df is None or parsed_df.empty:
        return 0, 0
    hashes = compute_df_hashes(parsed_df, hash_fn)
    new_cnt = sum(1 for h in hashes if h not in existing_hashes)
    dup_cnt = len(hashes) - new_cnt
    return new_cnt, dup_cnt


def is_card_source(source_name: str) -> bool:
    s = str(source_name or "").upper()
    return any(k in s for k in ["SCAPIA", "CARD", "CREDIT", "CC"])


def is_bank_cc_payment_narration(narration: str) -> bool:
    c = str(narration or "").upper().replace(" ", "")
    return any(
        k in c
        for k in [
            "CRED-CRED.CLUB", "CREDCLUB", "CREDITCARD", "BILLDK", "SCAPIA",
            "AUTOPAYCC", "CCPAYMENT", "CARDPAYMENT", "HDFCBANKCC", "AXISBANKCC",
            "FLIPKARTAXIS", "SWIGGYCARD", "AUBANKCC", "BBPS-CC", "CHEQ",
        ]
    )


def import_batch_entries(ready_entries: list, df_ref: pd.DataFrame, rules_dict: dict) -> tuple[str, str]:
    """Imports a batch of ready parsed entries in optimal order (Cards -> CRED -> Portfolio -> Excel -> HDFC) and runs full 5-layer reconciliation."""
    priority_order = {
        "Scapia Card": 0,
        "Axis Flipkart Card": 0,
        "Axis Credit Card": 0,
        "HDFC Swiggy Card": 0,
        "HDFC Credit Card": 0,
        "AU Bank Card": 0,
        "CRED Statement": 1,
        "Portfolio Holdings": 2,
        "Pre-built Excel": 3,
        "HDFC Bank": 4,
    }
    ordered_entries = sorted(
        ready_entries,
        key=lambda e: priority_order.get(e["stmt_type"], 5),
    )
    progress = st.progress(0.0, text="Starting import...")
    total_added = 0
    total_skipped = 0
    cred_added = 0
    holdings_added = 0
    imported_names = []
    extra_scapia_dfs = [e["df"] for e in ordered_entries if e["stmt_type"] == "Scapia Card" and not e["df"].empty]
    scapia_amts = compute_scapia_bill_totals(df_ref, extra_scapia_dfs)

    for step_i, e in enumerate(ordered_entries, start=1):
        progress.progress(step_i / len(ordered_entries), text=f"Importing {e['filename']} ({step_i}/{len(ordered_entries)})...")
        bp_df = e.get("bill_payments_df", pd.DataFrame())
        if e["kind"] == "PORTFOLIO_HOLDINGS":
            added, skipped = record_holdings_upload(e["df"], e["filename"], e["file_hash"])
            holdings_added += added
        elif e["kind"] == "PDF":
            if e["stmt_type"] == "CRED Statement":
                added, skipped = record_cred_upload(e["df"], e["filename"], e["file_hash"])
                cred_added += added
            else:
                cat_df = apply_categorization(e["df"], rules_dict, scapia_amts) if not e["df"].empty else pd.DataFrame()
                added, skipped = record_upload_and_upsert(cat_df, e["filename"], e["file_hash"], e["stmt_type"], bill_payments_df=bp_df)
                total_added += added
        else:
            added, skipped = record_upload_and_upsert(e["df"], e["filename"], e["file_hash"], e["stmt_type"], bill_payments_df=bp_df)
            total_added += added
        total_skipped += skipped
        bp_cnt = len(bp_df) if bp_df is not None else 0
        if added > 0 or bp_cnt > 0:
            if e["stmt_type"] == "CRED Statement":
                tag = f"{added:,} CRED lookups"
            elif e["stmt_type"] == "Portfolio Holdings":
                tag = f"{added:,} holdings"
            elif added > 0:
                tag = f"{added:,} txns"
            else:
                tag = f"{bp_cnt} bill-pay ref"
            imported_names.append(f"`{e['filename']}` ({tag})")

    rec = reconcile_all_statements(rules_dict)
    progress.empty()

    if total_added > 0 or cred_added > 0 or holdings_added > 0 or imported_names:
        parts = [f"Processed **{len(ordered_entries)}** file(s):"]
        if total_added > 0:
            parts.append(f"imported **{total_added:,}** new transactions")
        if cred_added > 0:
            parts.append(f"loaded **{cred_added:,}** CRED card lookup entries")
        if holdings_added > 0:
            parts.append(f"synced **{holdings_added:,}** portfolio holdings")
        if total_skipped > 0:
            parts.append(f"({total_skipped:,} duplicate(s) skipped)")
        extras = []
        if rec["card_dedup"] > 0:
            extras.append(f"auto-excluded **{rec['card_dedup']}** card bill payment(s) from bank to prevent double-counting")
        if rec["cred_enriched"] > 0:
            extras.append(f"enriched **{rec['cred_enriched']}** CRED CLUB bill(s) with exact card details")
        if rec["xacct_dedup"] > 0:
            extras.append(f"excluded **{rec['xacct_dedup']}** cross-account self-transfer(s)")
        extra_str = (" · " + " · ".join(extras)) if extras else ""
        return "success", " ".join(parts) + extra_str + f". Files: {', '.join(imported_names)}."
    return "info", f"All {total_skipped:,} rows across {len(ordered_entries)} file(s) were already in the database."


def compute_scapia_bill_totals(df_ref: pd.DataFrame, extra_scapia_dfs: list = None) -> set:
    """Computes Scapia monthly net statement totals (by upload_id AND by 25th-to-24th billing cycle) for CRED deduplication."""
    totals = set()
    parts = []
    if df_ref is not None and not df_ref.empty:
        sc = df_ref[df_ref["source"] == "Scapia Card"].copy()
        if not sc.empty:
            if "upload_id" in sc.columns:
                for uid, grp in sc[sc["upload_id"].astype(str) != ""].groupby("upload_id"):
                    net_tot = round(float(grp["withdrawal"].sum() - grp["deposit"].sum()), 2)
                    if net_tot > 0:
                        totals.add(net_tot)
            parts.append(sc[["date", "withdrawal", "deposit"]])
    if extra_scapia_dfs:
        for edf in extra_scapia_dfs:
            if edf is not None and not edf.empty:
                net_tot = round(float(edf["withdrawal"].sum() - edf["deposit"].sum()), 2)
                if net_tot > 0:
                    totals.add(net_tot)
                parts.append(edf[["date", "withdrawal", "deposit"]])
    if parts:
        all_sc = pd.concat(parts, ignore_index=True)
        all_sc["date"] = pd.to_datetime(all_sc["date"])
        shifted = all_sc["date"] + pd.Timedelta(days=7)
        for _, grp in all_sc.groupby(shifted.dt.to_period("M")):
            net_tot = round(float(grp["withdrawal"].sum() - grp["deposit"].sum()), 2)
            if net_tot > 0:
                totals.add(net_tot)
    totals.discard(0.0)
    return totals


def reconcile_all_statements(rules_dict: dict) -> dict:
    """
    4-Layer Anti-Double-Counting Reconciliation Engine (fully idempotent):
      0. Restores prior auto-reconciled rows so removing a card/CRED statement cleanly restores bank expenses.
      1. Exact Card Bill Payments: matches bank CC/CRED debits 1-to-1 against `card_bill_payments`
         (±3 days, tolerance max(₹15, 1%)) — catches exact bills, partial payments, and CRED cashbacks.
      2. Latest Card Cycle Net Spend: catches the most recent card statement whose bill payment
         won't appear until next month's card statement ([cycle_end - 2d, cycle_end + 30d], max(₹20, 1%)).
      3. CRED Statement Enrichment: matches remaining bank CRED CLUB debits 1-to-1 against `cred_details`
         (±2 days, ±₹15) without adding any duplicate rows.
      4. Cross-Account Bank Self-Transfers: if 2+ bank accounts are loaded, marks matching Debit/Credit
         legs of identical amount within ±2 days as Transfer/Excluded.
    """
    conn = sqlite3.connect(DB_PATH)
    fresh = pd.read_sql_query("SELECT * FROM transactions ORDER BY date ASC", conn)
    if fresh.empty:
        conn.close()
        return {"card_dedup": 0, "cred_enriched": 0, "xacct_dedup": 0}

    fresh["date"] = pd.to_datetime(fresh["date"])
    bill_pays = pd.read_sql_query("SELECT * FROM card_bill_payments ORDER BY date ASC", conn)
    if not bill_pays.empty:
        bill_pays["date"] = pd.to_datetime(bill_pays["date"])
    cred_df = pd.read_sql_query("SELECT * FROM cred_details ORDER BY date ASC", conn)
    if not cred_df.empty:
        cred_df["date"] = pd.to_datetime(cred_df["date"])

    # --- Step 0: Reset previously auto-reconciled rows back to base rule (never touch user's manual notes) ---
    auto_prefixes = ("Deduplicated", "CRED:", "Cross-Account Transfer", "Reversed/Failed UPI", "Superseded")
    updates = {}  # txn_hash -> (flow_type, category, net_expense, note)

    for idx, r in fresh.iterrows():
        nt = str(r["note"] or "")
        if nt.startswith(auto_prefixes):
            flow, cat, base_note = categorize_row(r["narration"], r["withdrawal"], r["deposit"], r["source"], rules_dict, set())
            ne = float(r["withdrawal"]) if flow in ("Expense", "Investment") else (-float(r["deposit"]) if flow == "Refund" else 0.0)
            fresh.at[idx, "flow_type"] = flow
            fresh.at[idx, "category"] = cat
            fresh.at[idx, "net_expense"] = ne
            fresh.at[idx, "note"] = base_note
            updates[r["txn_hash"]] = (flow, cat, ne, base_note)

    # Identify bank-side CC/CRED debit candidates
    bank_mask = (~fresh["source"].apply(is_card_source)) & (fresh["withdrawal"] > 0) & (fresh["narration"].apply(is_bank_cc_payment_narration))
    bank_cc_df = fresh[bank_mask].copy()
    matched_bank_hashes = set()
    card_dedup_count = 0

    # --- Layer 1: Exact Card Bill Payments (1-to-1 date + amount match, allows CRED cashback) ---
    if not bill_pays.empty and not bank_cc_df.empty:
        for _, bp in bill_pays.iterrows():
            bp_dt = bp["date"]
            bp_amt = float(bp["amount"])
            card_src = str(bp["card_source"])
            tol = max(15.0, 0.01 * bp_amt)
            cands = bank_cc_df[
                (~bank_cc_df["txn_hash"].isin(matched_bank_hashes))
                & ((bank_cc_df["date"] - bp_dt).abs() <= pd.Timedelta(days=3))
                & ((bank_cc_df["withdrawal"] - bp_amt).abs() <= tol)
            ]
            if cands.empty:
                continue
            # Prefer exact/closest amount, then closest date
            scores = (cands["withdrawal"] - bp_amt).abs() + (cands["date"] - bp_dt).abs().dt.days * 0.5
            best_idx = scores.idxmin()
            h = fresh.loc[best_idx, "txn_hash"]
            matched_bank_hashes.add(h)
            note = f"Deduplicated — matched {card_src} bill payment ₹{bp_amt:,.2f} on {bp_dt.strftime('%d %b %Y')}"
            cat = f"{card_src} Bill Payment"
            fresh.at[best_idx, "flow_type"] = "Transfer/Excluded"
            fresh.at[best_idx, "category"] = cat
            fresh.at[best_idx, "net_expense"] = 0.0
            fresh.at[best_idx, "note"] = note
            updates[h] = ("Transfer/Excluded", cat, 0.0, note)
            card_dedup_count += 1

    # --- Layer 2: Unpaid/Latest Card Statement Cycles (Net spend matching) ---
    card_txns = fresh[fresh["source"].apply(is_card_source) & (~fresh["source"].astype(str).str.endswith("(Live Email)"))].copy()
    if not card_txns.empty and not bank_cc_df.empty:
        for card_src, src_grp in card_txns.groupby("source"):
            # Group by upload_id (if present) else by 25th-to-24th cycle
            cycles = []
            if "upload_id" in src_grp.columns and (src_grp["upload_id"].astype(str) != "").any():
                for uid, grp in src_grp[src_grp["upload_id"].astype(str) != ""].groupby("upload_id"):
                    net_spend = round(float(grp["withdrawal"].sum() - grp["deposit"].sum()), 2)
                    if net_spend > 0:
                        cycles.append((grp["date"].max(), net_spend))
            else:
                shifted = src_grp["date"] + pd.Timedelta(days=7)
                for _, grp in src_grp.groupby(shifted.dt.to_period("M")):
                    net_spend = round(float(grp["withdrawal"].sum() - grp["deposit"].sum()), 2)
                    if net_spend > 0:
                        cycles.append((grp["date"].max(), net_spend))

            for cyc_end, net_spend in cycles:
                tol = max(20.0, 0.01 * net_spend)
                # Skip if already covered by a bill_payment record near this cycle
                if not bill_pays.empty:
                    already_bp = bill_pays[
                        (bill_pays["card_source"] == card_src)
                        & (bill_pays["date"] >= cyc_end - pd.Timedelta(days=2))
                        & (bill_pays["date"] <= cyc_end + pd.Timedelta(days=35))
                        & ((bill_pays["amount"] - net_spend).abs() <= tol)
                    ]
                    if not already_bp.empty:
                        continue
                cands = bank_cc_df[
                    (~bank_cc_df["txn_hash"].isin(matched_bank_hashes))
                    & (bank_cc_df["date"] >= cyc_end - pd.Timedelta(days=2))
                    & (bank_cc_df["date"] <= cyc_end + pd.Timedelta(days=32))
                    & ((bank_cc_df["withdrawal"] - net_spend).abs() <= tol)
                ]
                if cands.empty:
                    continue
                best_idx = (cands["withdrawal"] - net_spend).abs().idxmin()
                h = fresh.loc[best_idx, "txn_hash"]
                matched_bank_hashes.add(h)
                note = f"Deduplicated — matched {card_src} cycle net spend ₹{net_spend:,.2f}"
                cat = f"{card_src} Bill Payment"
                fresh.at[best_idx, "flow_type"] = "Transfer/Excluded"
                fresh.at[best_idx, "category"] = cat
                fresh.at[best_idx, "net_expense"] = 0.0
                fresh.at[best_idx, "note"] = note
                updates[h] = ("Transfer/Excluded", cat, 0.0, note)
                card_dedup_count += 1

    # --- Layer 3: CRED Statement Enrichment (only on remaining non-deduplicated bank CRED payments) ---
    cred_enriched_count = 0
    itemized_card_sources = {}
    if (fresh["source"] == "HDFC Swiggy Card").any():
        itemized_card_sources["HDFC Swiggy Card"] = fresh[fresh["source"] == "HDFC Swiggy Card"]["date"]
    for _icard in get_itemized_gmail_cards():
        _cname = _icard["name"]
        for _src_cand in (_cname, f"{_cname} (Live Email)"):
            if (fresh["source"] == _src_cand).any():
                itemized_card_sources[_cname] = fresh[fresh["source"] == _src_cand]["date"]
                break
    if not cred_df.empty and not bank_cc_df.empty:
        scapia_totals = compute_scapia_bill_totals(fresh)
        used_cred_idx = set()
        for idx, r in bank_cc_df.iterrows():
            h = r["txn_hash"]
            if h in matched_bank_hashes:
                continue
            wd = float(r["withdrawal"])
            dt = r["date"]
            cands = cred_df[
                ((cred_df["date"] - dt).abs() <= pd.Timedelta(days=2))
                & ((cred_df["amount"] - wd).abs() <= 15.0)
                & (~cred_df.index.isin(used_cred_idx))
            ]
            if cands.empty:
                continue
            best_idx = (cands["amount"] - wd).abs().idxmin()
            used_cred_idx.add(best_idx)
            payee = str(cred_df.loc[best_idx, "payee"])
            # Deduplicate lump-sum CRED bill if the matched card is already itemized via Gmail alerts in the preceding 45 days
            matched_itemized_name = None
            _mc = match_card_by_last4_or_text(text=payee)
            if _mc and _mc["name"] in itemized_card_sources:
                matched_itemized_name = _mc["name"]
            elif "SWIGGY" in payee.upper() and "HDFC Swiggy Card" in itemized_card_sources:
                matched_itemized_name = "HDFC Swiggy Card"
            if matched_itemized_name:
                card_dates = itemized_card_sources[matched_itemized_name]
                win = card_dates[(card_dates >= dt - pd.Timedelta(days=45)) & (card_dates <= dt)]
                if not win.empty:
                    matched_bank_hashes.add(h)
                    note = f"Deduplicated — itemized via {matched_itemized_name} alerts ({len(win)} swipes)"
                    cat = f"{matched_itemized_name} Bill Payment"
                    fresh.at[idx, "flow_type"] = "Transfer/Excluded"
                    fresh.at[idx, "category"] = cat
                    fresh.at[idx, "net_expense"] = 0.0
                    fresh.at[idx, "note"] = note
                    updates[h] = ("Transfer/Excluded", cat, 0.0, note)
                    card_dedup_count += 1
                    continue
            flow, cat, note = classify_cred_payee(payee, wd, rules_dict, scapia_totals)
            ne = wd if flow in ("Expense", "Investment") else 0.0
            fresh.at[idx, "flow_type"] = flow
            fresh.at[idx, "category"] = cat
            fresh.at[idx, "net_expense"] = ne
            fresh.at[idx, "note"] = note
            updates[h] = (flow, cat, ne, note)
            cred_enriched_count += 1

    # --- Layer 4: Cross-Account Bank Self-Transfers (2+ bank accounts, excluding live email alerts) ---
    xacct_count = 0
    bank_only = fresh[(~fresh["source"].apply(is_card_source)) & (~fresh["source"].astype(str).str.endswith("(Live Email)"))]
    bank_sources = bank_only["source"].unique().tolist()
    if len(bank_sources) >= 2:
        debits = bank_only[(bank_only["withdrawal"] > 0) & (bank_only["flow_type"] != "Transfer/Excluded")]
        credits = bank_only[(bank_only["deposit"] > 0) & (bank_only["flow_type"] != "Income")]
        used_cr = set()
        for d_idx, dr in debits.iterrows():
            d_amt = round(float(dr["withdrawal"]), 2)
            cands = credits[
                (credits["source"] != dr["source"])
                & ((credits["date"] - dr["date"]).abs() <= pd.Timedelta(days=2))
                & ((credits["deposit"] - d_amt).abs() < 0.05)
                & (~credits.index.isin(used_cr))
            ]
            if cands.empty:
                continue
            c_idx = (cands["date"] - dr["date"]).abs().idxmin()
            used_cr.add(c_idx)
            cr = credits.loc[c_idx]
            d_note = f"Cross-Account Transfer → {cr['source']}"
            c_note = f"Cross-Account Transfer ← {dr['source']}"
            updates[dr["txn_hash"]] = ("Transfer/Excluded", "Self Transfer", 0.0, d_note)
            updates[cr["txn_hash"]] = ("Transfer/Excluded", "Self Transfer", 0.0, c_note)
            xacct_count += 1

    # --- Layer 5: Failed / Reversed UPI Auto-Pairing (REV-UPI credits cancel out their failed debit) ---
    rev_count = 0
    rev_credits = fresh[
        (fresh["deposit"] > 0)
        & (fresh["narration"].astype(str).str.upper().str.replace(" ", "", regex=False).str.contains("REV-UPI|UPI-REV", regex=True, na=False))
    ]
    used_rev_dr = set()
    for _, rc in rev_credits.iterrows():
        r_amt = round(float(rc["deposit"]), 2)
        r_dt = rc["date"]
        cands = fresh[
            (fresh["source"] == rc["source"])
            & (fresh["withdrawal"] > 0)
            & ((fresh["withdrawal"] - r_amt).abs() < 0.05)
            & (fresh["date"] >= r_dt - pd.Timedelta(days=5))
            & (fresh["date"] <= r_dt)
            & (~fresh["txn_hash"].isin(used_rev_dr))
            & (~fresh["txn_hash"].isin(matched_bank_hashes))
        ]
        if cands.empty:
            continue
        best_idx = (r_dt - cands["date"]).abs().idxmin()
        dr_h = fresh.loc[best_idx, "txn_hash"]
        used_rev_dr.add(dr_h)
        dr_note = f"Reversed/Failed UPI — refunded by REV-UPI ₹{r_amt:,.2f} on {r_dt.strftime('%d %b %Y')}"
        cr_note = f"Reversed/Failed UPI — cancels failed debit ₹{r_amt:,.2f}"
        updates[dr_h] = ("Transfer/Excluded", "Self/Reversal", 0.0, dr_note)
        updates[rc["txn_hash"]] = ("Transfer/Excluded", "Self/Reversal", 0.0, cr_note)
        rev_count += 1

    # --- Layer 6: Live Email Alert → Official Statement Superseding (Zero Double-Counting) ---
    live_superseded_count = 0
    live_mask = fresh["source"].astype(str).str.endswith("(Live Email)")
    live_rows = fresh[live_mask]
    official_rows = fresh[~live_mask]
    if not live_rows.empty and not official_rows.empty:
        used_official_idx = set()
        for l_idx, lr in live_rows.iterrows():
            l_wd = float(lr["withdrawal"])
            l_dp = float(lr["deposit"])
            l_dt = lr["date"]
            base_src = str(lr["source"]).replace(" (Live Email)", "").strip().upper()
            l_is_card = is_card_source(base_src)

            if l_wd > 0:
                amt_match = (official_rows["withdrawal"] - l_wd).abs() <= 1.0
            elif l_dp > 0:
                amt_match = (official_rows["deposit"] - l_dp).abs() <= 1.0
            else:
                continue

            cands = official_rows[
                amt_match
                & ((official_rows["date"] - l_dt).abs() <= pd.Timedelta(days=2))
                & (official_rows["source"].apply(is_card_source) == l_is_card)
                & (~official_rows.index.isin(used_official_idx))
            ]
            if cands.empty:
                continue
            # Prefer matching bank/card family if multiple candidates exist
            fam_tok = base_src.split()[0] if base_src else ""
            fam_cands = cands[cands["source"].astype(str).str.upper().str.contains(fam_tok, na=False)] if fam_tok else cands
            pool = fam_cands if not fam_cands.empty else cands
            best_o = (pool["date"] - l_dt).abs().idxmin()
            used_official_idx.add(best_o)
            o_row = official_rows.loc[best_o]
            sup_note = f"Superseded — confirmed in {o_row['source']} statement ({o_row['date'].strftime('%d %b %Y')})"
            updates[lr["txn_hash"]] = ("Transfer/Excluded", "Live Alert Superseded", 0.0, sup_note)
            live_superseded_count += 1

    # Persist all reconciliation updates in one transaction
    for h, (flow, cat, ne, note) in updates.items():
        conn.execute(
            "UPDATE transactions SET flow_type=?, category=?, net_expense=?, note=? WHERE txn_hash=?",
            (flow, cat, float(ne), note, h),
        )
    conn.commit()
    conn.close()
    return {
        "card_dedup": card_dedup_count,
        "cred_enriched": cred_enriched_count,
        "xacct_dedup": xacct_count,
        "rev_dedup": rev_count,
        "live_superseded": live_superseded_count,
    }


def sync_live_gmail_into_db(since_date: datetime, rules_dict: dict, max_emails: int = 250) -> tuple[str, str]:
    """Pulls recent bank/card alert emails from Gmail (read-only), categorizes, upserts, and reconciles."""
    live_df, stats = fetch_and_parse_live_gmail_txns(since_date, max_emails=max_emails)
    if live_df.empty:
        return (
            "info",
            f"Scanned **{stats['scanned_emails']}** bank/card emails since `{stats['since']}` ({stats['email']}) — no new transaction alerts found.",
        )

    cat_df = apply_categorization(live_df[["date", "source", "narration", "withdrawal", "deposit"]], rules_dict, set())
    conn = sqlite3.connect(DB_PATH)
    upload_id = "gmail_live_sync"
    inserted = 0
    row_hashes = compute_df_hashes(cat_df, make_hash)
    for h, (_, r) in zip(row_hashes, cat_df.iterrows()):
        dt_str = pd.to_datetime(r["date"]).strftime("%Y-%m-%d")
        cur = conn.execute(
            """INSERT OR IGNORE INTO transactions
               (txn_hash, date, source, narration, withdrawal, deposit, flow_type, category, net_expense, note, upload_id, source_file)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                h, dt_str, str(r["source"]), str(r["narration"]),
                float(r["withdrawal"]), float(r["deposit"]),
                str(r["flow_type"]), str(r["category"]), float(r["net_expense"]),
                str(r["note"]), upload_id, "Gmail Live Sync",
            ),
        )
        if cur.rowcount > 0:
            inserted += 1

    # Maintain one clean rolling upload summary record so user can inspect or delete all live alerts in 1 click
    agg = conn.execute(
        "SELECT COUNT(*), MIN(date), MAX(date), COALESCE(SUM(withdrawal),0), COALESCE(SUM(deposit),0) FROM transactions WHERE upload_id = ?",
        (upload_id,),
    ).fetchone()
    if agg and agg[0] > 0:
        conn.execute(
            """INSERT OR REPLACE INTO uploads
               (upload_id, filename, file_hash, stmt_type, uploaded_at, extracted_rows, inserted_rows, skipped_rows, date_min, date_max, total_debits, total_credits)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                upload_id, "Gmail Live Sync (Alerts)", "gmail_live", "Gmail Live Sync",
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                int(agg[0]), int(agg[0]), 0, agg[1] or "", agg[2] or "", float(agg[3]), float(agg[4]),
            ),
        )
    conn.commit()
    conn.close()

    rec = reconcile_all_statements(rules_dict)
    sup_note = f" · auto-superseded **{rec['live_superseded']}** alert(s) already confirmed in official PDFs" if rec.get("live_superseded") else ""
    skipped = len(cat_df) - inserted
    if inserted > 0:
        return (
            "success",
            f"Scanned **{stats['scanned_emails']}** bank emails since `{stats['since']}` → imported **{inserted}** new live transaction(s) ({skipped} already synced){sup_note}.",
        )
    return (
        "info",
        f"Scanned **{stats['scanned_emails']}** bank emails since `{stats['since']}` — all **{len(cat_df)}** parsed alerts were already synced{sup_note}.",
    )


def sync_deep_gmail_enrichment_into_db(since_date: datetime, rules_dict: dict, progress_cb=None) -> tuple[str, str]:
    """Runs all 4 Gmail deep enrichers from `since_date`, upserts Swiggy card swipes, reconciles, and rebuilds NW history."""
    res = run_full_3year_gmail_enrichment(DB_PATH, since_date=since_date, progress_cb=progress_cb)
    swiggy_df = res["swiggy_txns_df"]
    swiggy_inserted = 0
    swiggy_l4 = get_card_last4("swiggy_hdfc")
    swiggy_uid = f"gmail_swiggy_{swiggy_l4}" if swiggy_l4 else "gmail_swiggy_card"
    swiggy_src_lbl = f"Gmail Swiggy {swiggy_l4} Alerts" if swiggy_l4 else "Gmail Swiggy Card Alerts"
    swiggy_up_lbl = f"HDFC Swiggy Card {swiggy_l4} (Gmail Alerts)" if swiggy_l4 else "HDFC Swiggy Card (Gmail Alerts)"
    if swiggy_df is not None and not swiggy_df.empty:
        cat_sw = apply_categorization(swiggy_df[["date", "source", "narration", "withdrawal", "deposit"]], rules_dict, set())
        conn = sqlite3.connect(DB_PATH)
        uid = swiggy_uid
        row_hashes = compute_df_hashes(cat_sw, make_hash)
        for h, (_, r) in zip(row_hashes, cat_sw.iterrows()):
            dt_str = pd.to_datetime(r["date"]).strftime("%Y-%m-%d")
            cur = conn.execute(
                """INSERT OR IGNORE INTO transactions
                   (txn_hash, date, source, narration, withdrawal, deposit, flow_type, category, net_expense, note, upload_id, source_file)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    h, dt_str, str(r["source"]), str(r["narration"]),
                    float(r["withdrawal"]), float(r["deposit"]),
                    str(r["flow_type"]), str(r["category"]), float(r["net_expense"]),
                    str(r["note"]), uid, swiggy_src_lbl,
                ),
            )
            if cur.rowcount > 0:
                swiggy_inserted += 1
        agg = conn.execute(
            "SELECT COUNT(*), MIN(date), MAX(date), COALESCE(SUM(withdrawal),0), COALESCE(SUM(deposit),0) FROM transactions WHERE upload_id = ?",
            (uid,),
        ).fetchone()
        if agg and agg[0] > 0:
            conn.execute(
                """INSERT OR REPLACE INTO uploads
                   (upload_id, filename, file_hash, stmt_type, uploaded_at, extracted_rows, inserted_rows, skipped_rows, date_min, date_max, total_debits, total_credits)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    uid, swiggy_up_lbl, swiggy_uid, "HDFC Swiggy Card",
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    int(agg[0]), int(agg[0]), 0, agg[1] or "", agg[2] or "", float(agg[3]), float(agg[4]),
                ),
            )
        conn.commit()
        conn.close()

    rec = reconcile_all_statements(rules_dict)
    match_res = apply_receipt_and_travel_enrichments_to_ledger(DB_PATH)
    port_applied = apply_wealth_events_to_portfolio_holdings(DB_PATH)
    nw_months = rebuild_monthly_net_worth_history(DB_PATH)
    msg = (
        f"Deep Gmail Sync complete (since `{res['synced_since']}`): "
        f"**{swiggy_inserted}** new HDFC Swiggy card swipes · "
        f"**{res['orders_parsed']}** order receipts ({match_res['orders_matched']} matched) · "
        f"**{res['travel_bookings_parsed']}** travel bookings ({match_res['travel_matched']} matched) · "
        f"**{res['wealth_events_parsed']}** Groww/CDSL/Dividend events ({port_applied} portfolio updates) · "
        f"**{res['itr_years_parsed']}** ITR filings · "
        f"**{rec['card_dedup']}** card bill(s) deduplicated · **{nw_months}** NW history months."
    )
    return "success", msg


def _set_deep_sync_progress(pct: float, text: str, state: str = "running", summary: str = ""):
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """INSERT OR REPLACE INTO sync_metadata (sync_key, last_sync_at, last_since_date, summary)
           VALUES ('gmail_deep_sync_state', ?, ?, ?)""",
        (state, f"{pct:.3f}", summary or text),
    )
    conn.commit()
    conn.close()


def _get_deep_sync_progress() -> dict:
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute(
        "SELECT last_sync_at, last_since_date, summary FROM sync_metadata WHERE sync_key = 'gmail_deep_sync_state'"
    ).fetchone()
    conn.close()
    if not row:
        return {"state": "idle", "pct": 0.0, "text": ""}
    try:
        pct = float(row[1] or 0.0)
    except ValueError:
        pct = 0.0
    return {"state": row[0] or "idle", "pct": pct, "text": row[2] or ""}


def start_deep_gmail_sync_background(since_date: datetime, rules_dict: dict):
    """Launches Deep Gmail Sync in a daemon thread so switching tabs never aborts it."""
    cur = _get_deep_sync_progress()
    if cur["state"] == "running":
        return
    _set_deep_sync_progress(0.02, "Starting Deep Gmail Sync in background...", state="running")

    def _worker():
        try:
            lvl, msg = sync_deep_gmail_enrichment_into_db(
                since_date,
                rules_dict,
                progress_cb=lambda p, t: _set_deep_sync_progress(p, t, state="running"),
            )
            _set_deep_sync_progress(1.0, msg, state=f"done:{lvl}", summary=msg)
        except Exception as exc:
            _set_deep_sync_progress(0.0, f"Deep Gmail sync error: {exc}", state="done:error")

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


init_db()
rules = load_rules()
df_all = load_all_txns()
uploads_df = load_uploads_summary()
holdings_df = load_portfolio_holdings()
accounts_df = load_wealth_accounts()
nw_snapshots_df = load_nw_snapshots()
enrich_data = load_enrichment_tables(DB_PATH)
deep_sync_info = get_last_deep_sync_info(DB_PATH)

# Auto-seed starter wealth accounts once from ledger/statements if completely empty
if accounts_df.empty and not df_all.empty:
    _init_signals = infer_ledger_wealth_signals(df_all, rules)
    sync_wealth_accounts_from_ledger(_init_signals, only_if_empty=True)
    accounts_df = load_wealth_accounts()

# ---------- SIDEBAR ----------
render_sidebar_brand(len(uploads_df), len(df_all))

if not df_all.empty:
    st.sidebar.markdown(
        '<div style="font-size:10.5px;font-weight:700;letter-spacing:0.12em;text-transform:uppercase;color:#64748B;margin-bottom:8px;">Filters</div>',
        unsafe_allow_html=True,
    )
    min_dt, max_dt = df_all["date"].min().date(), df_all["date"].max().date()
    date_range = st.sidebar.date_input("Date Range", value=(min_dt, max_dt), min_value=min_dt, max_value=max_dt)
    sources = sorted(df_all["source"].unique().tolist())
    sel_sources = st.sidebar.multiselect("Accounts / Sources", sources, default=sources)
    all_cats = sorted(df_all["category"].unique().tolist())
    sel_cats = st.sidebar.multiselect("Categories", all_cats, default=all_cats)

    if isinstance(date_range, tuple) and len(date_range) == 2:
        d_start, d_end = pd.Timestamp(date_range[0]), pd.Timestamp(date_range[1])
    else:
        d_start, d_end = pd.Timestamp(min_dt), pd.Timestamp(max_dt)

    df = df_all[
        (df_all["date"] >= d_start)
        & (df_all["date"] <= d_end)
        & (df_all["source"].isin(sel_sources))
        & (df_all["category"].isin(sel_cats))
    ].copy()
    date_span_str = f"{df['date'].min().strftime('%b %Y')} – {df['date'].max().strftime('%b %Y')}" if not df.empty else ""
else:
    df = df_all.copy()
    date_span_str = ""

@st.cache_data(show_spinner=False)
def _cached_excel_export(n_rows: int, sum_wd: float, sum_dp: float, max_dt: str, _df: pd.DataFrame) -> bytes:
    return export_to_excel_bytes(_df)


st.sidebar.markdown("---")
_gmail_status = get_gmail_connection_status()
if _gmail_status["connected"]:
    st.sidebar.markdown(
        f'<div style="font-size:10.5px;font-weight:700;letter-spacing:0.10em;text-transform:uppercase;color:#34D399;margin-bottom:6px;">● Live Gmail Connected</div>',
        unsafe_allow_html=True,
    )
    if st.sidebar.button("Sync Latest Gmail Spends", type="primary", width="stretch", key="sb_gmail_quick_sync"):
        try:
            # Default: sync since 3 days before latest official statement (or last 14 days)
            off_df = df_all[~df_all["source"].astype(str).str.endswith("(Live Email)")] if not df_all.empty else df_all
            since_dt = (off_df["date"].max().to_pydatetime() - timedelta(days=2)) if not off_df.empty else (datetime.now() - timedelta(days=14))
            lvl, msg = sync_live_gmail_into_db(since_dt, rules)
            st.session_state["upload_feedback"] = (lvl, msg)
        except Exception as exc:
            st.session_state["upload_feedback"] = ("error", f"Gmail sync failed: {exc}")
        st.rerun()

if not df_all.empty:
    excel_bytes = _cached_excel_export(
        len(df_all),
        round(float(df_all["withdrawal"].sum()), 2),
        round(float(df_all["deposit"].sum()), 2),
        str(df_all["date"].max()),
        df_all,
    )
    st.sidebar.download_button(
        label="Export 11-Column Excel (.xlsx)",
        data=excel_bytes,
        file_name="Expenses_Updated.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        width="stretch",
    )

# ---------- EXECUTIVE MASTHEAD ----------
render_masthead(len(uploads_df), len(df_all), date_span_str, is_balanced=(not df_all.empty))

# ---------- MAIN TABS ----------
tab_ov, tab_bgt, tab_fy, tab_nw, tab_hab, tab_peer, tab_up, tab_exp, tab_rules = st.tabs([
    "Overview",
    "Budgets",
    "FY Compare",
    "Net Worth",
    "Habits",
    "Peer & Reimbursements",
    "Statements",
    "Ledger",
    "Rules",
])

# ==========================================
# TAB 1: OVERVIEW & CASH FLOW
# ==========================================
with tab_ov:
    if df.empty:
        st.info("Welcome! Go to the **Statements** tab and drop in your bank, credit card, or Groww statements to populate your dashboard.")
    else:
        # ---- Period Selector & View Controls ----
        all_periods = sorted(df["date"].dt.to_period("M").unique(), reverse=True)
        month_labels = ["All Months (Full Range)"] + [
            f"{p.to_timestamp().strftime('%b %Y')} ({str(p)})" for p in all_periods
        ]
        period_lookup = {
            f"{p.to_timestamp().strftime('%b %Y')} ({str(p)})": str(p) for p in all_periods
        }

        ctrl1, ctrl2, ctrl3 = st.columns([1.8, 1.6, 1.6])
        with ctrl1:
            sel_period_label = st.selectbox(
                "Analyze Period",
                month_labels,
                index=0,
                key="overview_month_selector",
                help="Switch between full date range or deep-dive into a single month.",
            )
        with ctrl2:
            st.markdown("<div style='height: 28px'></div>", unsafe_allow_html=True)
            sep_transfers = st.checkbox(
                "Separate Family & Peer Transfers",
                value=True,
                key="overview_sep_transfers",
                help="Separates Family Support (configured in Rules) and Peer UPI transfers from your Core Personal Living Burn Rate.",
            )
        with ctrl3:
            st.markdown("<div style='height: 28px'></div>", unsafe_allow_html=True)
            expand_other = st.checkbox(
                "Break down 'Other' in charts",
                value=True,
                key="overview_expand_other",
                help="Splits 'Other' into CC Bills/Electronics, Taxes, Online Shopping, Medical, Peer/Family Transfers & Misc.",
            )

        is_single_month = sel_period_label != "All Months (Full Range)"
        df_tagged = tag_spend_tiers(df, rules)
        if is_single_month:
            sel_ym = period_lookup[sel_period_label]
            ov_df = df_tagged[df_tagged["date"].dt.to_period("M").astype(str) == sel_ym].copy()
        else:
            sel_ym = None
            ov_df = df_tagged.copy()

        # Baseline monthly averages across the full filtered range
        full_n_months = max(1, df_tagged["date"].dt.to_period("M").nunique())
        full_all_liv = df_tagged[df_tagged["flow_type"].isin(["Expense", "Refund"]) & (df_tagged["category"] != "Stocks")]
        avg_core_mo = full_all_liv[full_all_liv["spend_tier"] == "Core Personal"]["net_expense"].sum() / full_n_months
        avg_all_liv_mo = full_all_liv["net_expense"].sum() / full_n_months
        avg_inv_mo = df_tagged[df_tagged["flow_type"] == "Investment"]["net_expense"].sum() / full_n_months

        all_living_df = ov_df[ov_df["flow_type"].isin(["Expense", "Refund"]) & (ov_df["category"] != "Stocks")].copy()
        fam_tr_val = float(all_living_df[all_living_df["spend_tier"] == "Family Transfer"]["net_expense"].sum())
        peer_tr_val = float(all_living_df[all_living_df["spend_tier"] == "Peer Transfer"]["net_expense"].sum())
        tot_transfers = fam_tr_val + peer_tr_val

        if sep_transfers:
            living_df = all_living_df[all_living_df["spend_tier"] == "Core Personal"].copy()
            avg_liv_mo = avg_core_mo
        else:
            living_df = all_living_df.copy()
            avg_liv_mo = avg_all_liv_mo

        inv_df = ov_df[ov_df["flow_type"] == "Investment"]
        inc_df = ov_df[ov_df["flow_type"] == "Income"]

        # Build display_category
        fam_kws = rules.get("family_keywords")
        if not living_df.empty:
            living_df["other_sub"] = living_df.apply(
                lambda r: classify_other_subbucket(r["narration"], r["note"], family_keywords=fam_kws) if r["category"] == "Other" else "",
                axis=1,
            )
            if expand_other:
                living_df["display_category"] = living_df.apply(
                    lambda r: f"Other · {r['other_sub']}" if r["category"] == "Other" else r["category"],
                    axis=1,
                )
            else:
                living_df["display_category"] = living_df["category"]
        else:
            living_df["other_sub"] = []
            living_df["display_category"] = []

        tot_inc = float(inc_df["deposit"].sum())
        tot_liv = float(living_df["net_expense"].sum())
        tot_all_liv = float(all_living_df["net_expense"].sum())
        tot_inv = float(inv_df["net_expense"].sum())
        net_sav_core = tot_inc - tot_liv
        net_sav_all = tot_inc - tot_all_liv
        cash_surplus = net_sav_all - tot_inv
        sav_rate_core = (net_sav_core / tot_inc * 100.0) if tot_inc > 0 else 0.0
        sav_rate_all = (net_sav_all / tot_inc * 100.0) if tot_inc > 0 else 0.0
        n_months = 1 if is_single_month else full_n_months

        liv_label = "Core Personal Spend" if sep_transfers else "Living Expenses"
        sav_label = "Core Net Savings" if sep_transfers else "Net Savings"
        rate_label = "Core Savings Rate" if sep_transfers else "Savings Rate"

        k1, k2, k3, k4, k5 = st.columns(5)
        with k1:
            render_clickable_kpi_card(
                "ov_drill", "income",
                "Total Income",
                fmt_inr(tot_inc),
                f"{fmt_inr(tot_inc / n_months)} / mo" if not is_single_month else f"{len(inc_df)} credit(s)",
                badge_tone="good",
                accent="emerald",
                tooltip="Click to inspect income streams & credit transactions",
            )
        with k2:
            if is_single_month:
                diff_liv = tot_liv - avg_liv_mo
                render_clickable_kpi_card(
                    "ov_drill", "living",
                    liv_label,
                    fmt_inr(tot_liv),
                    f"{fmt_inr(diff_liv, signed=True)} vs avg",
                    badge_tone="bad" if diff_liv > 0 else "good",
                    accent="rose",
                    tooltip="Click to inspect top categories, largest expenses & separated transfers",
                )
            else:
                render_clickable_kpi_card(
                    "ov_drill", "living",
                    liv_label,
                    fmt_inr(tot_liv),
                    f"{fmt_inr(tot_liv / n_months)} / mo",
                    badge_tone="neutral",
                    accent="rose",
                    tooltip="Click to inspect top categories, largest expenses & separated transfers",
                )
        with k3:
            if is_single_month:
                diff_inv = tot_inv - avg_inv_mo
                render_clickable_kpi_card(
                    "ov_drill", "invested",
                    "Invested (Stocks / MF)",
                    fmt_inr(tot_inv),
                    f"{fmt_inr(diff_inv, signed=True)} vs avg",
                    badge_tone="accent",
                    accent="indigo",
                    tooltip="Click to inspect investment orders & deployment cadence",
                )
            else:
                render_clickable_kpi_card(
                    "ov_drill", "invested",
                    "Invested (Stocks / MF)",
                    fmt_inr(tot_inv),
                    f"{fmt_inr(tot_inv / n_months)} / mo",
                    badge_tone="accent",
                    accent="indigo",
                    tooltip="Click to inspect investment orders & deployment cadence",
                )
        with k4:
            render_clickable_kpi_card(
                "ov_drill", "savings",
                sav_label,
                fmt_inr(net_sav_core),
                f"Cash Surplus: {fmt_inr(cash_surplus, signed=True)}",
                badge_tone="good" if cash_surplus >= 0 else "neutral",
                accent="sky",
                tooltip="Click to view the exact Income → Savings → Cash Surplus waterfall",
            )
        with k5:
            render_clickable_kpi_card(
                "ov_drill", "savings_rate",
                rate_label,
                f"{sav_rate_core:.1f}%",
                f"All-In: {sav_rate_all:.1f}%" if sep_transfers and tot_transfers > 0 else ("Healthy (>40%)" if sav_rate_core >= 40 else ("Moderate" if sav_rate_core >= 20 else "Tight")),
                badge_tone="good" if sav_rate_core >= 40 else ("accent" if sav_rate_core >= 20 else "bad"),
                accent="amber",
                tooltip="Click to inspect month-by-month Savings Rate trend vs 40% target",
            )

        render_overview_drilldown(
            "ov_drill",
            ov_df=ov_df,
            df_tagged=df_tagged,
            living_df=living_df,
            all_living_df=all_living_df,
            inc_df=inc_df,
            inv_df=inv_df,
            sep_transfers=sep_transfers,
            is_single_month=is_single_month,
            period_label=sel_period_label.split(" (")[0] if is_single_month else "Full Range",
            n_months=n_months,
        )

        if sep_transfers and tot_transfers > 0:
            render_metric_strip([
                ("Family Support Transfers", fmt_inr(fam_tr_val), f"{fmt_inr(fam_tr_val / n_months)} / mo" if not is_single_month else "Tracked outside Core Burn"),
                ("Peer / Person Transfers", fmt_inr(peer_tr_val), f"{fmt_inr(peer_tr_val / n_months)} / mo" if not is_single_month else "UPI person-to-person"),
                ("All-In Outflow (Core + Transfers)", fmt_inr(tot_all_liv), f"{fmt_inr(tot_all_liv / n_months)} / mo" if not is_single_month else "Full living outflow"),
                ("All-In Net Savings", fmt_inr(net_sav_all), f"{sav_rate_all:.1f}% of income"),
            ])

        st.markdown("<div style='height: 18px;'></div>", unsafe_allow_html=True)
        c_left, c_right = st.columns([1.32, 1], gap="medium")

        ov_stack_pts = []
        with c_left:
            if is_single_month:
                m_short = sel_period_label.split(" (")[0]
                render_section_header(f"Daily Spending — {m_short}", "Click any bar segment to inspect its underlying transactions")
                if living_df.empty:
                    st.info("No living expenses recorded in this month.")
                else:
                    d_cat = living_df.copy()
                    d_cat["Day"] = d_cat["date"].dt.strftime("%d %b")
                    d_cat["date_iso"] = d_cat["date"].dt.strftime("%Y-%m-%d")
                    d_cat["date_sort"] = d_cat["date"].dt.date
                    piv_d = d_cat.groupby(["date_sort", "date_iso", "Day", "display_category"], as_index=False)["net_expense"].sum()
                    piv_d = piv_d.sort_values("date_sort")
                    fig_stack = px.bar(
                        piv_d, x="Day", y="net_expense", color="display_category",
                        custom_data=["date_iso", "display_category"],
                        labels={"net_expense": "Amount (₹)", "display_category": "Category"},
                        color_discrete_map=CATEGORY_COLORS,
                        color_discrete_sequence=CHART_PALETTE,
                    )
                    fig_stack.update_traces(marker_line_width=0)
                    style_plotly(fig_stack, height=430, show_legend=True, legend_bottom=True)
                    make_bars_selectable(fig_stack)
                    ev_stack = st.plotly_chart(fig_stack, width="stretch", on_select="rerun", selection_mode="points", key="ov_daily_stack_chart")
                    ov_stack_pts = extract_plotly_points(ev_stack)
            else:
                render_section_header("Monthly Spending by Category", "Click any bar segment to inspect its underlying transactions")
                if living_df.empty:
                    st.info("No living expenses in the selected filter range.")
                else:
                    m_cat = living_df.copy()
                    m_cat["Month"] = m_cat["date"].dt.to_period("M").astype(str)
                    piv_m = m_cat.groupby(["Month", "display_category"], as_index=False)["net_expense"].sum()
                    fig_stack = px.bar(
                        piv_m, x="Month", y="net_expense", color="display_category",
                        custom_data=["Month", "display_category"],
                        labels={"net_expense": "Amount (₹)", "display_category": "Category"},
                        color_discrete_map=CATEGORY_COLORS,
                        color_discrete_sequence=CHART_PALETTE,
                    )
                    fig_stack.update_traces(marker_line_width=0)
                    style_plotly(fig_stack, height=430, show_legend=True, legend_bottom=True)
                    make_bars_selectable(fig_stack)
                    ev_stack = st.plotly_chart(fig_stack, width="stretch", on_select="rerun", selection_mode="points", key="ov_monthly_stack_chart")
                    ov_stack_pts = extract_plotly_points(ev_stack)

        with c_right:
            render_section_header("Cash-Flow Allocation", "Where every rupee flowed across spending, investments, and surplus")
            cat_sums = living_df.groupby("display_category")["net_expense"].sum()
            cat_sums = cat_sums[cat_sums > 0].sort_values(ascending=False)
            root_label = "Total Income" if tot_inc >= (tot_all_liv + tot_inv) else "Total Outflow"
            labels = [root_label] + list(cat_sums.index)
            node_colors = [CATEGORY_COLORS.get(root_label, "#10B981")]
            sources_s, targets_s, values_s, link_colors = [], [], [], []
            for idx_c, (cname, val) in enumerate(cat_sums.items(), start=1):
                col_hex = CATEGORY_COLORS.get(cname, CHART_PALETTE[(idx_c - 1) % len(CHART_PALETTE)])
                node_colors.append(col_hex)
                sources_s.append(0)
                targets_s.append(idx_c)
                values_s.append(round(val, 2))
                link_colors.append(hex_to_rgba(col_hex, 0.28))
            if sep_transfers and tot_transfers > 0:
                labels.append("Family & Peer Transfers")
                col_hex = "#C084FC"
                node_colors.append(col_hex)
                sources_s.append(0)
                targets_s.append(len(labels) - 1)
                values_s.append(round(tot_transfers, 2))
                link_colors.append(hex_to_rgba(col_hex, 0.30))
            if tot_inv > 0:
                labels.append("Investments (Stocks/MF)")
                col_hex = "#6366F1"
                node_colors.append(col_hex)
                sources_s.append(0)
                targets_s.append(len(labels) - 1)
                values_s.append(round(tot_inv, 2))
                link_colors.append(hex_to_rgba(col_hex, 0.30))
            unallocated_cash = max(0.0, tot_inc - tot_all_liv - tot_inv)
            if unallocated_cash > 0:
                labels.append("Cash Surplus")
                col_hex = "#10B981"
                node_colors.append(col_hex)
                sources_s.append(0)
                targets_s.append(len(labels) - 1)
                values_s.append(round(unallocated_cash, 2))
                link_colors.append(hex_to_rgba(col_hex, 0.28))

            if values_s:
                fig_sankey = go.Figure(data=[go.Sankey(
                    arrangement="snap",
                    node=dict(
                        pad=16,
                        thickness=16,
                        line=dict(color="rgba(15, 23, 42, 0.6)", width=0.8),
                        label=labels,
                        color=node_colors,
                    ),
                    link=dict(
                        source=sources_s,
                        target=targets_s,
                        value=values_s,
                        color=link_colors,
                        hovertemplate="%{source.label} → %{target.label}<br>₹%{value:,.0f}<extra></extra>",
                    ),
                )])
                fig_sankey.update_layout(
                    height=430,
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font=dict(family="Inter, sans-serif", size=11.5, color="#E2E8F0"),
                    margin=dict(l=12, r=12, t=16, b=16),
                    hoverlabel=dict(bgcolor="#1E293B", bordercolor="#334155", font=dict(color="#F8FAFC")),
                )
                st.plotly_chart(fig_sankey, width="stretch")
                inspect_options = ["— Select a flow to inspect transactions —"] + [lbl for lbl in labels]
                clicked_label = st.selectbox(
                    "Inspect Cash-Flow Bucket",
                    inspect_options,
                    key="ov_sankey_inspect",
                )
                if clicked_label and clicked_label != inspect_options[0]:
                    if clicked_label == "Family & Peer Transfers":
                        sk_slice = living_df[living_df["spend_tier"].isin(["Family Transfer", "Peer Transfer"])]
                        render_chart_txn_drawer("ov_sankey", f"Cash-Flow · {clicked_label}", sk_slice, amount_col="net_expense")
                    elif clicked_label == "Investments (Stocks/MF)":
                        sk_slice = view_df[view_df["flow_type"] == "Investment"]
                        render_chart_txn_drawer("ov_sankey", f"Cash-Flow · {clicked_label}", sk_slice, amount_col="withdrawal")
                    elif clicked_label == "Total Income":
                        sk_slice = view_df[view_df["flow_type"] == "Income"]
                        render_chart_txn_drawer("ov_sankey", f"Cash-Flow · {clicked_label}", sk_slice, amount_col="deposit")
                    elif clicked_label == "Cash Surplus":
                        st.info(f"**Cash Surplus:** {fmt_inr(unallocated_cash)} (Total Income {fmt_inr(tot_inc)} − Living & Transfers {fmt_inr(tot_all_liv)} − Investments {fmt_inr(tot_inv)})")
                    else:
                        sk_slice = living_df[living_df["display_category"] == clicked_label]
                        render_chart_txn_drawer("ov_sankey", f"Cash-Flow · {clicked_label}", sk_slice, amount_col="net_expense")
            else:
                st.info("No positive cash-flow items to plot for this period.")

        # ---- Click-to-Inspect Transactions from Stacked Spending Bar ----
        if ov_stack_pts and not living_df.empty:
            pt = ov_stack_pts[0]
            cd = pt.get("customdata") or []
            clicked_x = str(cd[0]) if len(cd) >= 1 else str(pt.get("x", ""))
            clicked_cat = str(cd[1]) if len(cd) >= 2 else str(pt.get("legendgroup", ""))

            scope_choice = st.radio(
                "Clicked Bar Scope",
                ["Clicked Category Segment Only", f"All Categories on {pt.get('x', clicked_x)}"],
                horizontal=True,
                key="ov_stack_click_scope",
            )
            if is_single_month:
                bar_sub = living_df[living_df["date"].dt.strftime("%Y-%m-%d") == clicked_x].copy()
                if bar_sub.empty:
                    bar_sub = living_df[living_df["date"].dt.strftime("%d %b") == str(pt.get("x", ""))].copy()
                period_tag = str(pt.get("x", clicked_x))
            else:
                bar_sub = living_df[living_df["date"].dt.to_period("M").astype(str) == clicked_x].copy()
                period_tag = clicked_x

            if scope_choice.startswith("Clicked Category") and clicked_cat:
                bar_sub = bar_sub[bar_sub["display_category"] == clicked_cat]
                drawer_title = f"{period_tag} · {clicked_cat}"
            else:
                drawer_title = f"{period_tag} · All Living Categories"

            render_chart_txn_drawer("ov_stack", drawer_title, bar_sub, amount_col="net_expense")

        if is_single_month:
            st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
            sm_l, sm_r = st.columns([1, 1.3], gap="medium")
            with sm_l:
                render_section_header(f"Category Share — {sel_period_label.split(' (')[0]}", "Share of total living expenses")
                if not living_df.empty:
                    cat_tbl = living_df.groupby("display_category", as_index=False).agg(
                        Txns=("net_expense", "count"),
                        Total=("net_expense", "sum"),
                    ).sort_values("Total", ascending=False)
                    cat_tbl["Share (%)"] = (cat_tbl["Total"] / max(1.0, tot_liv) * 100).round(1)
                    cat_tbl["Amount"] = cat_tbl["Total"].apply(lambda v: fmt_inr(v, 2))
                    st.dataframe(
                        cat_tbl[["display_category", "Txns", "Amount", "Share (%)"]].rename(columns={"display_category": "Category"}),
                        width="stretch",
                        hide_index=True,
                        height=350,
                    )
            with sm_r:
                render_section_header(f"Largest Expenses — {sel_period_label.split(' (')[0]}", "Top 15 individual outflows")
                top_m = living_df[living_df["withdrawal"] > 0].sort_values("withdrawal", ascending=False).head(15)
                if not top_m.empty:
                    top_m_disp = top_m[["date", "display_category", "narration", "withdrawal", "note"]].copy()
                    top_m_disp["date"] = top_m_disp["date"].dt.strftime("%d %b %Y")
                    top_m_disp["withdrawal"] = top_m_disp["withdrawal"].apply(lambda v: fmt_inr(v, 2))
                    st.dataframe(
                        top_m_disp.rename(columns={
                            "date": "Date",
                            "display_category": "Category",
                            "narration": "Narration",
                            "withdrawal": "Amount",
                            "note": "Note",
                        }),
                        width="stretch",
                        hide_index=True,
                        height=350,
                    )
        else:
            st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
            render_section_header("Cash-Flow Trajectory", "Monthly income vs. personal spend vs. investments over time")
            m_all = df_tagged.copy()
            m_all["Month"] = m_all["date"].dt.to_period("M").astype(str)
            m_inc = m_all[m_all["flow_type"] == "Income"].groupby("Month")["deposit"].sum()
            if sep_transfers:
                m_liv = m_all[m_all["spend_tier"] == "Core Personal"].groupby("Month")["net_expense"].sum()
                liv_series_name = "Core Personal Spend"
            else:
                m_liv = m_all[m_all["flow_type"].isin(["Expense", "Refund"]) & (m_all["category"] != "Stocks")].groupby("Month")["net_expense"].sum()
                liv_series_name = "Living Expenses"
            m_inv = m_all[m_all["flow_type"] == "Investment"].groupby("Month")["net_expense"].sum()
            trend_df = pd.DataFrame({"Income": m_inc, liv_series_name: m_liv, "Investments": m_inv}).fillna(0).reset_index()

            fig_line = go.Figure()
            series_cfg = [
                ("Income", "#10B981", "rgba(16, 185, 129, 0.12)"),
                (liv_series_name, "#F43F5E", "rgba(244, 63, 94, 0.10)"),
                ("Investments", "#6366F1", "rgba(99, 102, 241, 0.10)"),
            ]
            for s_name, s_col, s_fill in series_cfg:
                fig_line.add_trace(go.Scatter(
                    x=trend_df["Month"],
                    y=trend_df[s_name],
                    name=s_name,
                    mode="lines+markers",
                    line=dict(color=s_col, width=2.5, shape="spline", smoothing=0.6),
                    marker=dict(size=6, color=s_col, line=dict(color="#0B0F17", width=1.5)),
                    fill="tozeroy",
                    fillcolor=s_fill,
                    hovertemplate=f"<b>{s_name}</b><br>%{{x}}<br>₹%{{y:,.0f}}<extra></extra>",
                ))
            style_plotly(fig_line, height=360, show_legend=True, legend_bottom=True)
            fig_line.update_layout(clickmode="event+select")
            ev_line = st.plotly_chart(fig_line, width="stretch", on_select="rerun", selection_mode="points", key="ov_traj_line_chart")
            line_pts = extract_plotly_points(ev_line)
            if line_pts:
                lpt = line_pts[0]
                sel_m = str(lpt.get("x", ""))
                c_idx = int(lpt.get("curve_number", 0))
                curve_names = ["Income", liv_series_name, "Investments"]
                sel_curve = curve_names[c_idx] if 0 <= c_idx < len(curve_names) else liv_series_name
                m_slice = m_all[m_all["Month"] == sel_m]
                if sel_curve == "Income":
                    l_sub = m_slice[m_slice["flow_type"] == "Income"]
                    render_chart_txn_drawer("ov_traj", f"{sel_m} · Income Credits", l_sub, amount_col="deposit")
                elif sel_curve == "Investments":
                    l_sub = m_slice[m_slice["flow_type"] == "Investment"]
                    render_chart_txn_drawer("ov_traj", f"{sel_m} · Investments (Stocks/MF)", l_sub, amount_col="net_expense")
                else:
                    l_sub = m_slice[m_slice["spend_tier"] == "Core Personal"] if sep_transfers else m_slice[m_slice["flow_type"].isin(["Expense", "Refund"]) & (m_slice["category"] != "Stocks")]
                    render_chart_txn_drawer("ov_traj", f"{sel_m} · {liv_series_name}", l_sub, amount_col="net_expense")

        # ---- Dedicated Breakdown of "Other" ----
        other_df = living_df[(living_df["category"] == "Other") & (living_df["withdrawal"] > 0)].copy()
        if not other_df.empty:
            st.markdown("<div style='height: 14px;'></div>", unsafe_allow_html=True)
            other_total = other_df["withdrawal"].sum()
            other_pct = (other_total / max(1.0, tot_liv)) * 100
            render_section_header(
                f"Inside 'Other' — {fmt_inr(other_total)} ({other_pct:.1f}% of Living Expenses)",
                "Sub-category breakdown of credit card bills, peer/family transfers, taxes, shopping, and misc spend",
            )

            has_scapia = (df_all["source"] == "Scapia Card").any()
            cc_in_other = other_df[other_df["other_sub"].str.startswith("CC Bill")]["withdrawal"].sum()
            if cc_in_other > 0 and not has_scapia:
                st.info(
                    f"**{fmt_inr(cc_in_other)}** inside 'Other' is from **CRED / Credit Card bills (> ₹10,000)**. "
                    "Upload your **Scapia Card PDFs** in **Statements & Sync** to automatically deduplicate and itemize them."
                )

            ob_l, ob_r = st.columns([1.05, 1.25], gap="medium")
            with ob_l:
                sub_grp = other_df.groupby("other_sub", as_index=False).agg(
                    Txns=("withdrawal", "count"),
                    Amount=("withdrawal", "sum"),
                ).sort_values("Amount", ascending=False)
                sub_grp["Pct"] = (sub_grp["Amount"] / max(1.0, other_total) * 100).round(1)
                fig_oth = px.bar(
                    sub_grp,
                    x="Amount",
                    y="other_sub",
                    orientation="h",
                    text=sub_grp.apply(lambda r: f"{fmt_inr(r['Amount'])} ({r['Pct']:.0f}%)", axis=1),
                    color="other_sub",
                    color_discrete_map=CATEGORY_COLORS,
                    color_discrete_sequence=CHART_PALETTE,
                )
                fig_oth.update_traces(textposition="outside", cliponaxis=False, marker_line_width=0, textfont=dict(color="#E2E8F0", size=11.5))
                style_plotly(fig_oth, height=340, show_legend=False, y_prefix="", x_prefix="₹")
                fig_oth.update_layout(yaxis=dict(autorange="reversed", showgrid=False), xaxis=dict(showgrid=True, gridcolor="rgba(148,163,184,0.09)"), margin=dict(r=110))
                make_bars_selectable(fig_oth)
                ev_oth = st.plotly_chart(fig_oth, width="stretch", on_select="rerun", selection_mode="points", key="ov_other_sub_bar")
                oth_pts = extract_plotly_points(ev_oth)

            with ob_r:
                other_df["Payee"] = extract_clean_payee(other_df["narration"])
                top_payees = other_df.groupby(["Payee", "other_sub"], as_index=False).agg(
                    Txns=("withdrawal", "count"),
                    Total=("withdrawal", "sum"),
                ).sort_values("Total", ascending=False).head(15)
                top_payees["% of Other"] = (top_payees["Total"] / max(1.0, other_total) * 100).round(1)
                top_payees["Amount"] = top_payees["Total"].apply(lambda v: fmt_inr(v, 2))
                st.dataframe(
                    top_payees[["Payee", "other_sub", "Txns", "Amount", "% of Other"]].rename(columns={"other_sub": "Sub-Category"}),
                    width="stretch",
                    hide_index=True,
                    height=340,
                )

            if oth_pts:
                sel_osub = str(oth_pts[0].get("y", ""))
                osub_txns = other_df[other_df["other_sub"] == sel_osub]
                render_chart_txn_drawer("ov_oth_sub", f"Inside 'Other' · {sel_osub}", osub_txns, amount_col="withdrawal")

            with st.expander(f"Inspect all {len(other_df)} 'Other' transactions in this period"):
                oth_all = other_df[["date", "other_sub", "narration", "withdrawal", "note"]].sort_values("withdrawal", ascending=False).copy()
                oth_all["date"] = oth_all["date"].dt.strftime("%d %b %Y")
                oth_all["withdrawal"] = oth_all["withdrawal"].apply(lambda v: fmt_inr(v, 2))
                st.dataframe(
                    oth_all.rename(columns={
                        "date": "Date",
                        "other_sub": "Sub-Category",
                        "narration": "Narration",
                        "withdrawal": "Amount",
                        "note": "Note",
                    }),
                    width="stretch",
                    hide_index=True,
                    height=320,
                )

        # ---- Ledger Reconciliation & Accounting Proof ----
        st.markdown("<div style='height: 10px;'></div>", unsafe_allow_html=True)
        bank_ov = ov_df[~ov_df["source"].apply(is_card_source)]
        card_ov = ov_df[ov_df["source"].apply(is_card_source)]

        bank_tot_cr = float(bank_ov["deposit"].sum()) if not bank_ov.empty else 0.0
        bank_tot_dr = float(bank_ov["withdrawal"].sum()) if not bank_ov.empty else 0.0
        bank_net_actual = bank_tot_cr - bank_tot_dr

        b_inc = float(bank_ov[bank_ov["flow_type"] == "Income"]["deposit"].sum()) if not bank_ov.empty else 0.0
        b_ref = float(bank_ov[bank_ov["flow_type"] == "Refund"]["deposit"].sum()) if not bank_ov.empty else 0.0
        b_other_cr = float(bank_ov[~bank_ov["flow_type"].isin(["Income", "Refund"])]["deposit"].sum()) if not bank_ov.empty else 0.0

        b_exp = float(bank_ov[bank_ov["flow_type"] == "Expense"]["withdrawal"].sum()) if not bank_ov.empty else 0.0
        b_inv = float(bank_ov[bank_ov["flow_type"] == "Investment"]["withdrawal"].sum()) if not bank_ov.empty else 0.0
        b_dedup_cc = float(bank_ov[bank_ov["note"].astype(str).str.startswith("Deduplicated")]["withdrawal"].sum()) if not bank_ov.empty else 0.0
        b_excl_other = float(
            bank_ov[(~bank_ov["flow_type"].isin(["Expense", "Investment"])) & (~bank_ov["note"].astype(str).str.startswith("Deduplicated"))]["withdrawal"].sum()
        ) if not bank_ov.empty else 0.0

        bank_reconciled_cr = b_inc + b_ref + b_other_cr
        bank_reconciled_dr = b_exp + b_inv + b_dedup_cc + b_excl_other
        ledger_diff = abs((bank_reconciled_cr - bank_reconciled_dr) - bank_net_actual)

        card_net_spend = float(card_ov["withdrawal"].sum() - card_ov["deposit"].sum()) if not card_ov.empty else 0.0
        card_vs_bank_delta = card_net_spend - b_dedup_cc

        status_tag = f"Balanced ({fmt_inr(ledger_diff, 2)} diff)" if ledger_diff < 0.01 else f"Diff {fmt_inr(ledger_diff, 2)}"
        with st.expander(f"Ledger Proof & Reconciliation Check — {status_tag}", expanded=False):
            lp1, lp2, lp3, lp4 = st.columns(4)
            lp1.metric("Bank Credits (Total)", fmt_inr(bank_tot_cr, 2))
            lp2.metric("Bank Debits (Total)", fmt_inr(bank_tot_dr, 2))
            lp3.metric("Net Bank Cashflow", fmt_inr(bank_net_actual, 2, signed=True))
            lp4.metric("Ledger Discrepancy", fmt_inr(ledger_diff, 2))

            ledger_rows = [
                {"Bucket": "Bank Inflows — Income (Salary / Div / Interest / Reimb)", "Amount": fmt_inr(b_inc, 2, signed=True), "Role in Dashboard": "Counted in Total Income"},
                {"Bucket": "Bank Inflows — Merchant Refunds", "Amount": fmt_inr(b_ref, 2, signed=True), "Role in Dashboard": "Offsets Living Expenses"},
                {"Bucket": "Bank Inflows — Non-Income Credits (Peer / Self / Reversals)", "Amount": fmt_inr(b_other_cr, 2, signed=True), "Role in Dashboard": "Transfer / Excluded"},
                {"Bucket": "Bank Outflows — Direct Living Expenses", "Amount": fmt_inr(-b_exp, 2), "Role in Dashboard": "Counted in Living Expenses"},
                {"Bucket": "Bank Outflows — Investments (Stocks / MF)", "Amount": fmt_inr(-b_inv, 2), "Role in Dashboard": "Counted in Investments"},
                {"Bucket": "Bank Outflows — FDs, Reversals & Self Transfers", "Amount": fmt_inr(-b_excl_other, 2), "Role in Dashboard": "Transfer / Excluded"},
                {"Bucket": "Bank Outflows — Deduplicated Card Bill Payments", "Amount": fmt_inr(-b_dedup_cc, 2), "Role in Dashboard": "Excluded from Bank (Itemized on Card)"},
                {"Bucket": "Net Bank Cashflow (Credits − Debits)", "Amount": fmt_inr(bank_net_actual, 2, signed=True), "Role in Dashboard": "Matches Statement Balance Δ (₹0.00 diff)"},
            ]
            st.dataframe(pd.DataFrame(ledger_rows), width="stretch", hide_index=True)

            if not card_ov.empty or b_dedup_cc > 0:
                st.caption(
                    f"**Card vs. Bank Cross-Check (Zero Double-Counting):** "
                    f"Itemized Card Net Spend = **{fmt_inr(card_net_spend, 2)}** · "
                    f"Bank Card Bill Payments Excluded = **{fmt_inr(b_dedup_cc, 2)}** · "
                    f"Delta = **{fmt_inr(card_vs_bank_delta, 2, signed=True)}** "
                    "(reflects CRED cashbacks, unbilled cycle timing, or single-month cutoff differences)."
                )

# ==========================================
# TAB 2: MONTHLY BUDGETS & BURN-RATE PACE
# ==========================================
with tab_bgt:
    bgt_fb = st.session_state.get("budget_feedback")
    if bgt_fb:
        getattr(st, bgt_fb[0], st.info)(bgt_fb[1])
        st.session_state["budget_feedback"] = None

    if df.empty:
        st.info("Upload statements first to track monthly budgets and burn-rate pace.")
    else:
        bgt_periods = sorted(df["date"].dt.to_period("M").unique(), reverse=True)
        bgt_labels = [f"{p.to_timestamp().strftime('%b %Y')} ({str(p)})" for p in bgt_periods]
        bgt_lookup = {lbl: str(p) for lbl, p in zip(bgt_labels, bgt_periods)}

        bc1, bc2 = st.columns([2.0, 2.2])
        with bc1:
            sel_bgt_lbl = st.selectbox("Budget Month", bgt_labels, index=0, key="budget_month_sel")
        with bc2:
            st.markdown("<div style='height: 28px'></div>", unsafe_allow_html=True)
            bgt_core_only = st.checkbox(
                "Track against Core Personal Spend (exclude Family & Peer Transfers)",
                value=True,
                key="budget_core_only",
            )

        sel_bgt_ym = bgt_lookup[sel_bgt_lbl]
        bgt_df, bgt_sum = compute_budget_status(df, sel_bgt_ym, rules, exclude_transfers=bgt_core_only)

        bk1, bk2, bk3, bk4 = st.columns(4)
        with bk1:
            render_clickable_kpi_card(
                "bgt_drill", "budget",
                "Monthly Budget",
                fmt_inr(bgt_sum["total_budget"]),
                f"{len(bgt_df)} active categories",
                badge_tone="accent",
                accent="indigo",
                tooltip="Click to inspect budget allocation across categories",
            )
        with bk2:
            pct_u = bgt_sum["pct_used"]
            render_clickable_kpi_card(
                "bgt_drill", "spent",
                "Actual Spend",
                fmt_inr(bgt_sum["total_spent"]),
                f"{pct_u:.1f}% of budget used",
                badge_tone="bad" if pct_u > 100 else ("neutral" if pct_u >= 80 else "good"),
                accent="rose",
                tooltip="Click to inspect top transactions in this month",
            )
        with bk3:
            rem_v = bgt_sum["remaining"]
            render_clickable_kpi_card(
                "bgt_drill", "headroom",
                "Remaining Headroom" if rem_v >= 0 else "Over Budget",
                fmt_inr(abs(rem_v)),
                f"{bgt_sum['over_count']} over · {bgt_sum['watch_count']} watch" if (bgt_sum["over_count"] or bgt_sum["watch_count"]) else "All categories on track",
                badge_tone="good" if rem_v >= 0 else "bad",
                accent="emerald" if rem_v >= 0 else "rose",
                tooltip="Click to diagnose over-budget & watch categories",
            )
        with bk4:
            if bgt_sum["is_partial"]:
                render_clickable_kpi_card(
                    "bgt_drill", "burn",
                    "Projected Month-End",
                    fmt_inr(bgt_sum["projected"]),
                    f"Pace: {fmt_inr(bgt_sum['daily_burn'])}/day · Day {bgt_sum['days_elapsed']}/{bgt_sum['days_in_month']}",
                    badge_tone="bad" if bgt_sum["projected"] > bgt_sum["total_budget"] else "good",
                    accent="amber",
                    tooltip="Click to inspect cumulative daily burn vs ideal budget pace",
                )
            else:
                render_clickable_kpi_card(
                    "bgt_drill", "burn",
                    "Daily Burn Rate",
                    f"{fmt_inr(bgt_sum['daily_burn'])} / day",
                    f"Completed ({bgt_sum['days_in_month']} days)",
                    badge_tone="neutral",
                    accent="sky",
                    tooltip="Click to inspect cumulative daily burn vs ideal budget pace",
                )

        render_budget_drilldown(
            "bgt_drill",
            df=df,
            bgt_df=bgt_df,
            bgt_sum=bgt_sum,
            sel_ym=sel_bgt_ym,
            sel_lbl=sel_bgt_lbl,
            rules=rules,
            core_only=bgt_core_only,
        )

        st.markdown("<div style='height: 16px;'></div>", unsafe_allow_html=True)
        bl_col, br_col = st.columns([1.25, 1.0], gap="medium")

        with bl_col:
            render_section_header(
                f"Category Pace — {sel_bgt_lbl.split(' (')[0]}",
                "Sorted by budget utilization; compare against trailing 3-month average",
            )
            for _, br in bgt_df.iterrows():
                meta = f"{int(br['Txns'])} txn(s) · 3-mo avg: {fmt_inr(br['Avg_3M'])}"
                if bgt_sum["is_partial"] and br["Budget"] > 0:
                    meta += f" · Proj: {fmt_inr(br['Projected'])}"
                render_budget_bar(
                    br["Category"],
                    br["Spent"],
                    br["Budget"],
                    br["Pct_Used"],
                    br["Status"],
                    meta_text=meta,
                )

        with br_col:
            render_section_header("Edit Monthly Targets", "Saved locally to rules.json; changes take effect immediately")
            edit_bgt_df = bgt_df[["Category", "Budget", "Avg_3M"]].rename(
                columns={"Budget": "Monthly Target (₹)", "Avg_3M": "3-Mo Avg (₹)"}
            ).copy()
            edited_bgt = st.data_editor(
                edit_bgt_df,
                column_config={
                    "Category": st.column_config.TextColumn("Category", disabled=True),
                    "Monthly Target (₹)": st.column_config.NumberColumn("Monthly Target (₹)", min_value=0, step=500, format="₹%,.0f"),
                    "3-Mo Avg (₹)": st.column_config.NumberColumn("3-Mo Avg (₹)", format="₹%,.0f", disabled=True),
                },
                width="stretch",
                hide_index=True,
                height=320,
                key="monthly_budget_editor",
            )
            bb1, bb2 = st.columns(2)
            with bb1:
                if st.button("Save Budget Targets", type="primary", width="stretch", key="save_budgets_btn"):
                    new_budgets = dict(rules.get("monthly_budgets", {}))
                    for _, r in edited_bgt.iterrows():
                        new_budgets[str(r["Category"])] = float(r["Monthly Target (₹)"] or 0.0)
                    rules["monthly_budgets"] = new_budgets
                    save_rules(rules)
                    st.session_state["budget_feedback"] = ("success", "Monthly category budget targets saved.")
                    st.rerun()
            with bb2:
                if st.button("Auto-Calibrate from 3-Mo Avg", width="stretch", key="auto_budgets_btn"):
                    new_budgets = dict(rules.get("monthly_budgets", {}))
                    for _, r in edited_bgt.iterrows():
                        avg3 = float(r["3-Mo Avg (₹)"] or 0.0)
                        if avg3 > 0:
                            # Round up to nearest ₹500
                            new_budgets[str(r["Category"])] = float(int((avg3 + 499) // 500) * 500)
                    rules["monthly_budgets"] = new_budgets
                    save_rules(rules)
                    st.session_state["budget_feedback"] = ("success", "Budget targets auto-calibrated from trailing 3-month averages.")
                    st.rerun()

            st.markdown("<div style='height: 14px;'></div>", unsafe_allow_html=True)
            render_section_header("6-Month Budget Adherence (%)", "Green ≤80% · Amber 80–100% · Coral >100% of target")
            hist_pct = compute_budget_history(df, rules, n_months=6, exclude_transfers=bgt_core_only)
            if not hist_pct.empty:
                z_vals = hist_pct.values.clip(0, 160)
                text_vals = [[f"{int(v)}%" for v in row] for row in hist_pct.values]
                fig_hm = go.Figure(data=go.Heatmap(
                    z=z_vals,
                    x=list(hist_pct.columns),
                    y=list(hist_pct.index),
                    text=text_vals,
                    texttemplate="%{text}",
                    textfont=dict(size=11, color="#F8FAFC"),
                    colorscale=[
                        [0.0, "#0F2922"],
                        [0.45, "#10B981"],
                        [0.62, "#D97706"],
                        [0.80, "#F43F5E"],
                        [1.0, "#9F1239"],
                    ],
                    zmin=0,
                    zmax=160,
                    showscale=False,
                    hovertemplate="<b>%{y}</b> · %{x}<br>Budget Used: %{text}<extra></extra>",
                ))
                style_plotly(fig_hm, height=280, show_legend=False, y_prefix="", x_prefix="")
                fig_hm.update_layout(yaxis=dict(autorange="reversed", showgrid=False), xaxis=dict(showgrid=False), margin=dict(l=10, r=10, t=10, b=24))
                st.plotly_chart(fig_hm, width="stretch")


# ==========================================
# TAB 3: INDIAN FINANCIAL YEAR COMPARISON
# ==========================================
with tab_fy:
    if df.empty:
        st.info("Upload statements first to compare Indian Financial Years (Apr–Mar).")
    else:
        fy_df = build_fy_scorecard(df, rules)
        if fy_df.empty:
            st.info("No financial year records found in current filter.")
        else:
            fyc1, fyc2 = st.columns([1.8, 2.2])
            with fyc1:
                fy_mode = st.radio(
                    "Comparison Basis",
                    ["Monthly Run-Rate (Normalized)", "Annual / YTD Totals"],
                    horizontal=True,
                    key="fy_basis_mode",
                    help="Monthly Run-Rate lets you fairly compare partial YTD years (like FY 26–27) against full 12-month FYs.",
                )
            with fyc2:
                st.markdown("<div style='height: 28px'></div>", unsafe_allow_html=True)
                fy_core_only = st.checkbox(
                    "Core Personal Living (separate Family & Peer Transfers)",
                    value=True,
                    key="fy_core_only",
                )
            is_runrate = fy_mode.startswith("Monthly")

            # Executive FY Cards (one per FY — clickable for full FY Dossier)
            fy_cols = st.columns(len(fy_df))
            for idx_fy, (_, r) in enumerate(fy_df.iterrows()):
                inc_v = r["Income_Mo"] if is_runrate else r["Income"]
                liv_v = (r["Core_Mo"] if fy_core_only else r["Living_Mo"]) if is_runrate else (r["Core_Living"] if fy_core_only else r["Total_Living"])
                inv_v = r["Invested_Mo"] if is_runrate else r["Invested"]
                sr_v = r["Core_Sav_Rate"] if fy_core_only else r["All_Sav_Rate"]
                suffix = " / mo" if is_runrate else ""
                accent_c = ["sky", "indigo", "emerald", "amber"][idx_fy % 4]
                with fy_cols[idx_fy]:
                    render_clickable_kpi_card(
                        "fy_drill", str(r["FY"]),
                        r["Label"],
                        f"{fmt_inr(inc_v)}{suffix}",
                        f"Spend {fmt_inr(liv_v)} · Inv {fmt_inr(inv_v)} · Save {sr_v:.1f}%",
                        badge_tone="good" if sr_v >= 40 else "accent",
                        accent=accent_c,
                        tooltip=f"Click to open full {r['FY']} Dossier",
                        key_prefix=f"fy_{idx_fy}",
                    )

            render_fy_drilldown("fy_drill", df=df, fy_df=fy_df, rules=rules, core_only=fy_core_only)

            st.markdown("<div style='height: 16px;'></div>", unsafe_allow_html=True)
            fy_l, fy_r = st.columns([1.15, 1.15], gap="medium")

            with fy_l:
                render_section_header(
                    "FY-over-FY Cash-Flow Pillars",
                    "Normalized monthly averages across financial years" if is_runrate else "Cumulative totals across financial years",
                )
                bar_fig = go.Figure()
                col_suffix = "_Mo" if is_runrate else ""
                pillar_defs = [
                    ("Income", f"Income{col_suffix}", "#10B981"),
                    ("Core Personal", f"Core{col_suffix}" if is_runrate else "Core_Living", "#F43F5E"),
                    ("Family & Peer", f"Transfers{col_suffix}", "#C084FC"),
                    ("Invested", f"Invested{col_suffix}", "#6366F1"),
                ]
                for p_lbl, p_col, p_hex in pillar_defs:
                    bar_fig.add_trace(go.Bar(
                        name=p_lbl,
                        x=fy_df["Label"],
                        y=fy_df[p_col],
                        marker_color=p_hex,
                        marker_line_width=0,
                        hovertemplate=f"<b>{p_lbl}</b><br>%{{x}}<br>₹%{{y:,.0f}}<extra></extra>",
                    ))
                bar_fig.update_layout(barmode="group")
                style_plotly(bar_fig, height=390, show_legend=True, legend_bottom=True)
                make_bars_selectable(bar_fig)
                ev_fy_bar = st.plotly_chart(bar_fig, width="stretch", on_select="rerun", selection_mode="points", key="fy_pillars_bar")
                fy_bar_pts = extract_plotly_points(ev_fy_bar)
                if fy_bar_pts:
                    fpt = fy_bar_pts[0]
                    sel_fy_lbl = str(fpt.get("x", ""))
                    c_idx = int(fpt.get("curve_number", 0))
                    p_name = pillar_defs[c_idx][0] if 0 <= c_idx < len(pillar_defs) else "Core Personal"
                    fy_match = fy_df[fy_df["Label"] == sel_fy_lbl]
                    if not fy_match.empty:
                        sel_fy_code = str(fy_match.iloc[0]["FY"])
                        from analytics import assign_indian_fy as _assign_fy
                        fy_work = tag_spend_tiers(df, rules)
                        fy_work["fy"] = _assign_fy(fy_work["date"])
                        f_slice = fy_work[fy_work["fy"] == sel_fy_code]
                        if p_name == "Income":
                            render_chart_txn_drawer("fy_bar", f"{sel_fy_code} · Income", f_slice[f_slice["flow_type"] == "Income"], amount_col="deposit")
                        elif p_name == "Invested":
                            render_chart_txn_drawer("fy_bar", f"{sel_fy_code} · Invested (Stocks/MF)", f_slice[f_slice["flow_type"] == "Investment"], amount_col="net_expense")
                        elif p_name == "Family & Peer":
                            render_chart_txn_drawer("fy_bar", f"{sel_fy_code} · Family & Peer Transfers", f_slice[f_slice["spend_tier"].isin(["Family Transfer", "Peer Transfer"])], amount_col="net_expense")
                        else:
                            render_chart_txn_drawer("fy_bar", f"{sel_fy_code} · Core Personal Spend", f_slice[f_slice["spend_tier"] == "Core Personal"], amount_col="net_expense")

            with fy_r:
                ov_h1, ov_h2 = st.columns([1.4, 1.0])
                with ov_h1:
                    ov_metric = st.selectbox(
                        "Apr → Mar Trajectory Metric",
                        ["Core Personal", "Income", "Investments", "Total Living"],
                        index=0,
                        key="fy_overlay_metric",
                    )
                with ov_h2:
                    ov_cum = st.radio("Curve", ["Cumulative", "Monthly"], horizontal=True, key="fy_overlay_cum")

                ov_data = build_fy_monthly_overlay(df, rules, metric=ov_metric)
                if not ov_data.empty:
                    y_field = "Cumulative" if ov_cum == "Cumulative" else "Amount"
                    fig_ov = go.Figure()
                    fy_palette = ["#94A3B8", "#38BDF8", "#6366F1", "#10B981"]
                    for i_f, fy_name in enumerate(sorted(ov_data["fy"].unique())):
                        sub_f = ov_data[ov_data["fy"] == fy_name].sort_values("fy_m_idx")
                        is_latest = i_f == ov_data["fy"].nunique() - 1
                        col_h = fy_palette[i_f % len(fy_palette)]
                        fig_ov.add_trace(go.Scatter(
                            x=sub_f["fy_m_name"],
                            y=sub_f[y_field],
                            name=fy_name,
                            mode="lines+markers",
                            line=dict(color=col_h, width=3.0 if is_latest else 1.8, dash="solid" if is_latest else "dot"),
                            marker=dict(size=7 if is_latest else 5, color=col_h),
                            hovertemplate=f"<b>{fy_name}</b> · %{{x}}<br>₹%{{y:,.0f}}<extra></extra>",
                        ))
                    style_plotly(fig_ov, height=330, show_legend=True, legend_bottom=True)
                    fig_ov.update_xaxes(categoryorder="array", categoryarray=FY_MONTH_NAMES)
                    st.plotly_chart(fig_ov, width="stretch")

            st.markdown("<div style='height: 10px;'></div>", unsafe_allow_html=True)
            render_section_header(
                "Category Breakdown by Financial Year",
                "YoY Pace % compares the latest two FYs on normalized monthly run-rate",
            )
            cat_mat = build_fy_category_matrix(df, rules, core_only=fy_core_only, monthly_avg=is_runrate)
            if not cat_mat.empty:
                disp_mat = cat_mat.copy()
                for c in disp_mat.columns:
                    if c.startswith("FY "):
                        disp_mat[c] = disp_mat[c].apply(lambda v: fmt_inr(v))
                    elif c == "YoY Pace %":
                        disp_mat[c] = disp_mat[c].apply(lambda v: f"{v:+.1f}%" if pd.notna(v) else "—")
                st.dataframe(disp_mat, width="stretch", hide_index=True)

            with st.expander("Full FY Executive Summary Table"):
                sc_disp = pd.DataFrame({
                    "Financial Year": fy_df["Label"],
                    "Total Income": fy_df["Income"].apply(fmt_inr),
                    "Core Personal": fy_df["Core_Living"].apply(fmt_inr),
                    "Family Support": fy_df["Family_Transfer"].apply(fmt_inr),
                    "Peer Transfers": fy_df["Peer_Transfer"].apply(fmt_inr),
                    "Invested (Stocks/MF)": fy_df["Invested"].apply(fmt_inr),
                    "Core Savings Rate": fy_df["Core_Sav_Rate"].apply(lambda v: f"{v:.1f}%"),
                    "All-In Savings Rate": fy_df["All_Sav_Rate"].apply(lambda v: f"{v:.1f}%"),
                })
                st.dataframe(sc_disp, width="stretch", hide_index=True)


# ==========================================
# TAB 4: NET WORTH & PORTFOLIO WEALTH
# ==========================================
with tab_nw:
    nw_fb = st.session_state.get("nw_feedback")
    if nw_fb:
        getattr(st, nw_fb[0], st.info)(nw_fb[1])
        st.session_state["nw_feedback"] = None

    ledger_signals = infer_ledger_wealth_signals(df_all, rules, scan_pdfs=False)
    nw = compute_net_worth_summary(holdings_df, accounts_df, ledger_signals["avg_core_monthly_burn"])

    # Live Market Sync Action Bar
    inv_dir = "investments"
    inv_files = sorted(
        f for f in glob.glob(os.path.join(inv_dir, "*"))
        if os.path.isfile(f) and f.lower().endswith((".xlsx", ".xls", ".csv", ".pdf"))
    ) if os.path.isdir(inv_dir) else []

    nw_act1, nw_act2, nw_act3 = st.columns([1.8, 1.6, 2.4])
    with nw_act1:
        if st.button(
            "Refresh Live Prices (NSE + AMFI)",
            type="primary",
            disabled=holdings_df.empty,
            width="stretch",
            key="refresh_live_prices_btn",
            help="Free live NSE/BSE prices via Yahoo Finance + official daily Mutual Fund NAVs via AMFI India.",
        ):
            with st.spinner(f"Fetching live NSE prices & official AMFI NAVs for {len(holdings_df)} holdings..."):
                updated_h, p_stats = refresh_holdings_live_prices(holdings_df)
                update_holdings_live_prices_in_db(updated_h)
            day_str = f" · Equity Day Move: **{fmt_inr(p_stats['day_change_inr'], signed=True)}**" if abs(p_stats["day_change_inr"]) > 0.5 else ""
            fail_str = f" · Unmatched: {', '.join(p_stats['failed'][:4])}" if p_stats["failed"] else ""
            st.session_state["nw_feedback"] = (
                "success" if p_stats["updated"] > 0 else "warning",
                f"Refreshed live market prices for **{p_stats['updated']}/{p_stats['total']}** holdings ({p_stats['timestamp']}){day_str}{fail_str}.",
            )
            st.rerun()
    with nw_act2:
        if inv_files:
            if st.button(
                f"Sync `investments/` ({len(inv_files)} files)",
                width="stretch",
                key="sync_investments_dir_btn",
                help="Imports Groww Stocks & Mutual Funds files from your local investments/ folder.",
            ):
                synced_total = 0
                synced_files = []
                for fp in inv_files:
                    fn = os.path.basename(fp)
                    with open(fp, "rb") as fh:
                        e = get_parsed_file(fn, fh.read())
                    if e["kind"] == "PORTFOLIO_HOLDINGS" and not e["df"].empty:
                        cnt, _ = record_holdings_upload(e["df"], e["filename"], e["file_hash"], replace_same_broker=True)
                        synced_total += cnt
                        synced_files.append(f"`{fn}` ({cnt})")
                if synced_total > 0:
                    st.session_state["nw_feedback"] = ("success", f"Synced **{synced_total}** holdings from `investments/`: {', '.join(synced_files)}.")
                else:
                    st.session_state["nw_feedback"] = ("warning", "No recognized portfolio holdings found in `investments/`.")
                st.rerun()
    with nw_act3:
        if nw["has_live_holdings"]:
            last_upd_vals = [str(v) for v in holdings_df["price_updated_at"].dropna().unique() if str(v).strip()]
            as_of_vals = [str(v) for v in holdings_df["as_of_date"].dropna().unique() if str(v).strip()]
            status_txt = f"Live Prices: {last_upd_vals[0]}" if last_upd_vals else (f"Statement As Of: {max(as_of_vals)}" if as_of_vals else "")
            st.markdown(
                f'<div style="text-align:right;padding-top:9px;font-size:12px;color:#94A3B8;">{status_txt}</div>',
                unsafe_allow_html=True,
            )

    st.markdown("<div style='height: 6px;'></div>", unsafe_allow_html=True)

    nwk1, nwk2, nwk3, nwk4, nwk5 = st.columns(5)
    with nwk1:
        render_clickable_kpi_card(
            "nw_drill", "net_worth",
            "Total Net Worth",
            fmt_inr(nw["net_worth"]),
            "Assets minus liabilities",
            badge_tone="good" if nw["net_worth"] > 0 else "neutral",
            accent="emerald",
            tooltip="Click for complete balance sheet breakdown",
        )
    with nwk2:
        render_clickable_kpi_card(
            "nw_drill", "assets",
            "Total Assets",
            fmt_inr(nw["total_assets"]),
            f"{len(nw['allocation_df'])} asset classes",
            badge_tone="accent",
            accent="indigo",
            tooltip="Click to inspect liquidity tiers across your assets",
        )
    with nwk3:
        render_clickable_kpi_card(
            "nw_drill", "liabilities",
            "Total Liabilities",
            fmt_inr(nw["total_liabilities"]),
            "Debt-free" if nw["total_liabilities"] == 0 else f"{(nw['total_liabilities']/max(1, nw['total_assets'])*100):.1f}% of assets",
            badge_tone="good" if nw["total_liabilities"] == 0 else "bad",
            accent="rose",
            tooltip="Click to inspect liabilities & debt ratio",
        )
    with nwk4:
        rw = nw["runway_months"]
        render_clickable_kpi_card(
            "nw_drill", "runway",
            "Emergency Runway",
            f"{rw:.1f} mo",
            f"Liquid: {fmt_inr(nw['liquid_assets'])}",
            badge_tone="good" if rw >= 6 else ("neutral" if rw >= 3 else "bad"),
            accent="sky",
            tooltip="Click for 3-scenario emergency fund stress test",
        )
    with nwk5:
        if nw["has_live_holdings"]:
            pnl_v = nw["portfolio_pnl"]
            render_clickable_kpi_card(
                "nw_drill", "portfolio",
                "Groww Portfolio",
                fmt_inr(nw["portfolio_current"]),
                f"P&L: {fmt_inr(pnl_v, signed=True)} ({nw['portfolio_pnl_pct']:+.1f}%)",
                badge_tone="good" if pnl_v >= 0 else "bad",
                accent="amber",
                tooltip="Click to view Top 5 Gainers & Top 5 Laggards",
            )
        else:
            render_clickable_kpi_card(
                "nw_drill", "portfolio",
                "Tracked Equity Capital",
                fmt_inr(ledger_signals["stocks_net_invested"]),
                "Cost basis (upload Groww for P&L)",
                badge_tone="neutral",
                accent="amber",
                tooltip="Click for portfolio details",
            )

    render_nw_drilldown(
        "nw_drill",
        nw=nw,
        holdings_df=holdings_df,
        accounts_df=accounts_df,
        df_all=df_all,
        rules=rules,
        ledger_signals=ledger_signals,
    )

    if not nw["has_live_holdings"]:
        render_callout(
            "Ready for Your Groww / CAS Holdings Statement",
            f"Currently tracking {fmt_inr(ledger_signals['stocks_net_invested'])} net invested capital from your HDFC ledger. "
            "Drop your Groww Stocks/Mutual Funds export (CSV/Excel) or NSDL/CDSL CAS PDF below (or click Sync `investments/`) to unlock live market valuations, unrealized P&L, and free daily NSE + AMFI price refresh.",
            tone="info",
        )

    st.markdown("<div style='height: 10px;'></div>", unsafe_allow_html=True)
    nwl, nwr = st.columns([1.0, 1.35], gap="medium")

    with nwl:
        render_section_header("Asset Allocation", "Live mix across equity, mutual funds, FDs, cash, retirement & gold")
        alloc_df = nw["allocation_df"]
        if not alloc_df.empty:
            fig_alloc = go.Figure(data=[go.Pie(
                labels=alloc_df["Asset Class"],
                values=alloc_df["Value"],
                hole=0.62,
                marker=dict(
                    colors=[CATEGORY_COLORS.get(c, CHART_PALETTE[i % len(CHART_PALETTE)]) for i, c in enumerate(alloc_df["Asset Class"])],
                    line=dict(color="#0B0F17", width=2),
                ),
                textinfo="percent",
                textfont=dict(color="#F8FAFC", size=11.5),
                hovertemplate="<b>%{label}</b><br>₹%{value:,.0f} (%{percent})<extra></extra>",
            )])
            fig_alloc.add_annotation(
                text=f"<b>{fmt_inr(nw['net_worth'])}</b><br><span style='font-size:11px;color:#94A3B8'>Net Worth</span>",
                showarrow=False,
                font=dict(size=15, color="#F8FAFC", family="JetBrains Mono, monospace"),
            )
            style_plotly(fig_alloc, height=380, show_legend=True, legend_bottom=True, y_prefix="")
            st.plotly_chart(fig_alloc, width="stretch")
        else:
            st.info("Add accounts below or upload Groww/CAS statements to visualize asset allocation.")

    with nwr:
        if nw["has_live_holdings"]:
            render_section_header(
                "Portfolio P&L Drivers (Winners & Laggards)",
                "Aggregated unrealized P&L across your stocks, ETFs, and mutual funds",
            )
            pnl_grp = holdings_df.groupby("asset_name", as_index=False).agg(
                Invested=("invested_value", "sum"),
                Current=("current_value", "sum"),
                PnL=("unrealized_pnl", "sum"),
            )
            pnl_grp["Ret"] = (pnl_grp["PnL"] / pnl_grp["Invested"].clip(lower=1.0) * 100.0).round(1)
            # Show top 8 winners + top 7 losers sorted by P&L
            pnl_grp = pnl_grp.sort_values("PnL", ascending=False)
            if len(pnl_grp) > 15:
                pnl_plot = pd.concat([pnl_grp.head(8), pnl_grp.tail(7)], ignore_index=True).drop_duplicates("asset_name")
            else:
                pnl_plot = pnl_grp
            pnl_plot["Short"] = pnl_plot["asset_name"].apply(lambda s: s[:28] + "…" if len(s) > 29 else s)
            bar_cols = ["#10B981" if v >= 0 else "#F43F5E" for v in pnl_plot["PnL"]]
            fig_pnl = go.Figure(data=[go.Bar(
                x=pnl_plot["PnL"],
                y=pnl_plot["Short"],
                orientation="h",
                marker_color=bar_cols,
                marker_line_width=0,
                text=[f"{fmt_inr(p, signed=True)} ({r:+.1f}%)" for p, r in zip(pnl_plot["PnL"], pnl_plot["Ret"])],
                textposition="outside",
                cliponaxis=False,
                textfont=dict(color="#CBD5E1", size=10.5),
                hovertemplate="<b>%{y}</b><br>Unrealized P&L: ₹%{x:,.0f}<extra></extra>",
            )])
            style_plotly(fig_pnl, height=380, show_legend=False, y_prefix="", x_prefix="₹")
            fig_pnl.update_layout(
                yaxis=dict(autorange="reversed", showgrid=False),
                xaxis=dict(showgrid=True, gridcolor="rgba(148,163,184,0.09)", zeroline=True, zerolinecolor="rgba(148,163,184,0.35)"),
                margin=dict(r=115),
            )
            st.plotly_chart(fig_pnl, width="stretch")
        else:
            render_section_header("Monthly Equity & MF Contributions (from Ledger)", "Historical capital deployed into Groww / ICCL")
            inv_all = df_all[df_all["flow_type"] == "Investment"].copy()
            if not inv_all.empty:
                inv_all["Month"] = inv_all["date"].dt.to_period("M").astype(str)
                inv_m = inv_all.groupby("Month", as_index=False)["net_expense"].sum()
                inv_m["Cumulative"] = inv_m["net_expense"].cumsum()
                fig_inv = go.Figure()
                fig_inv.add_trace(go.Bar(
                    x=inv_m["Month"], y=inv_m["net_expense"], name="Monthly Deployed",
                    marker_color="#6366F1", marker_line_width=0,
                    hovertemplate="<b>%{x}</b><br>Invested: ₹%{y:,.0f}<extra></extra>",
                ))
                fig_inv.add_trace(go.Scatter(
                    x=inv_m["Month"], y=inv_m["Cumulative"], name="Cumulative Capital",
                    mode="lines+markers", yaxis="y2",
                    line=dict(color="#10B981", width=2.5),
                    marker=dict(size=5, color="#10B981"),
                    hovertemplate="<b>%{x}</b><br>Cumulative: ₹%{y:,.0f}<extra></extra>",
                ))
                style_plotly(fig_inv, height=380, show_legend=True, legend_bottom=True)
                fig_inv.update_layout(
                    yaxis2=dict(overlaying="y", side="right", showgrid=False, tickprefix="₹", tickfont=dict(color="#34D399", size=11))
                )
                st.plotly_chart(fig_inv, width="stretch")
            else:
                st.info("No investment transactions detected yet.")

    # Split Stocks & ETFs vs Mutual Funds Holdings Breakdown
    if nw["has_live_holdings"]:
        is_mf_mask = holdings_df.apply(_is_mutual_fund_row, axis=1)
        mf_h = holdings_df[is_mf_mask].copy()
        eq_h = holdings_df[~is_mf_mask].copy()

        strip_items = []
        if not eq_h.empty:
            eq_inv, eq_cur = float(eq_h["invested_value"].sum()), float(eq_h["current_value"].sum())
            eq_pnl = eq_cur - eq_inv
            eq_pct = (eq_pnl / eq_inv * 100.0) if eq_inv > 0 else 0.0
            strip_items.append((f"Stocks & ETFs ({len(eq_h)})", fmt_inr(eq_cur), f"P&L {fmt_inr(eq_pnl, signed=True)} ({eq_pct:+.1f}%)"))
        if not mf_h.empty:
            mf_inv, mf_cur = float(mf_h["invested_value"].sum()), float(mf_h["current_value"].sum())
            mf_pnl = mf_cur - mf_inv
            mf_pct = (mf_pnl / mf_inv * 100.0) if mf_inv > 0 else 0.0
            strip_items.append((f"Mutual Funds ({len(mf_h)} folios)", fmt_inr(mf_cur), f"P&L {fmt_inr(mf_pnl, signed=True)} ({mf_pct:+.1f}%)"))
        strip_items.append(("Total Invested (Groww)", fmt_inr(nw["portfolio_invested"]), "Cost basis"))
        strip_items.append(("Combined Unrealized P&L", fmt_inr(nw["portfolio_pnl"], signed=True), f"{nw['portfolio_pnl_pct']:+.2f}% overall return"))
        render_metric_strip(strip_items)

        ptab_eq, ptab_mf = st.tabs([
            f"Stocks & ETFs ({len(eq_h)})",
            f"Mutual Funds ({len(mf_h)} folios)",
        ])
        with ptab_eq:
            if eq_h.empty:
                st.info("No Stocks/ETF holdings uploaded yet.")
            else:
                render_groww_holdings_table(eq_h, is_mf=False)
        with ptab_mf:
            if mf_h.empty:
                st.info("No Mutual Fund holdings uploaded yet.")
            else:
                render_groww_holdings_table(mf_h, is_mf=True)

    # Quick Groww / CAS Upload inside Net Worth tab
    st.markdown("<div style='height: 8px;'></div>", unsafe_allow_html=True)
    with st.expander("Import Groww Stocks / Mutual Funds Export or NSDL/CDSL CAS Statement", expanded=not nw["has_live_holdings"]):
        nw_pw = st.text_input("PDF Password (if CAS / Groww PDF is encrypted)", type="password", key="nw_pdf_pw")
        nw_files = st.file_uploader(
            "Drop Groww Holdings (CSV / XLSX / PDF) or NSDL/CDSL CAS PDF",
            type=["csv", "xlsx", "xls", "pdf"],
            accept_multiple_files=True,
            key=f"nw_holdings_up_{st.session_state['nw_uploader_key']}",
        )
        if nw_files:
            if st.button("Sync Holdings into Net Worth", type="primary", key="sync_nw_holdings_btn"):
                total_h = 0
                errs = []
                for uf in nw_files:
                    e = get_parsed_file(uf.name, uf.getvalue(), password=nw_pw)
                    if e["kind"] == "PORTFOLIO_HOLDINGS" and not e["df"].empty:
                        added_h, _ = record_holdings_upload(e["df"], e["filename"], e["file_hash"], replace_same_broker=True)
                        total_h += added_h
                    elif e["kind"] == "PASSWORD_REQUIRED":
                        errs.append(f"`{uf.name}` needs PDF password")
                    else:
                        errs.append(f"`{uf.name}` was detected as `{e['stmt_type']}` (not a holdings report)")
                st.session_state["nw_uploader_key"] += 1
                if total_h > 0:
                    st.session_state["nw_feedback"] = ("success", f"Synced **{total_h}** portfolio holdings into Net Worth." + (f" Warnings: {'; '.join(errs)}" if errs else ""))
                else:
                    st.session_state["nw_feedback"] = ("warning", "Could not import holdings: " + "; ".join(errs))
                st.rerun()

    # Balance Sheet Accounts Editor + Snapshots
    st.markdown("<div style='height: 10px;'></div>", unsafe_allow_html=True)
    render_section_header(
        "Balance Sheet Accounts & Liabilities",
        "Maintain Cash, SBI Savings, Fixed Deposits, EPF, RSUs, Gold, and Credit Card / Loan Liabilities",
    )
    if nw["has_live_holdings"]:
        st.caption("Note: Live Groww/CAS holdings are active, so the auto `Groww / Stocks (Ledger Cost Basis)` row is automatically excluded from Net Worth totals to prevent double-counting.")

    acct_edit_in = accounts_df[["account_id", "account_name", "account_type", "asset_class", "balance", "notes"]].copy() if not accounts_df.empty else pd.DataFrame(
        columns=["account_id", "account_name", "account_type", "asset_class", "balance", "notes"]
    )
    edited_accts = st.data_editor(
        acct_edit_in,
        num_rows="dynamic",
        column_config={
            "account_id": None,
            "account_name": st.column_config.TextColumn("Account Name", required=True),
            "account_type": st.column_config.SelectboxColumn("Type", options=["Asset", "Liability"], default="Asset"),
            "asset_class": st.column_config.SelectboxColumn(
                "Asset / Liability Class",
                options=[
                    "Cash & Bank", "Fixed Deposits", "Indian Equities", "Mutual Funds",
                    "Debt / Liquid MF", "EPF / Retirement", "RSUs / Global Equity",
                    "Gold / Commodities", "Other Assets", "Credit Card Dues", "Loans",
                ],
                default="Cash & Bank",
            ),
            "balance": st.column_config.NumberColumn("Current Value (₹)", min_value=0.0, step=1000.0, format="₹%,.2f"),
            "notes": st.column_config.TextColumn("Notes"),
        },
        width="stretch",
        hide_index=True,
        key=f"wealth_accounts_editor_{st.session_state['acct_editor_key']}",
    )

    ab1, ab2, ab3 = st.columns([1.4, 1.8, 1.6])
    with ab1:
        if st.button("Save Balance Sheet", type="primary", width="stretch", key="save_accts_btn"):
            save_wealth_accounts(edited_accts)
            st.session_state["acct_editor_key"] += 1
            st.session_state["nw_feedback"] = ("success", "Balance sheet accounts saved.")
            st.rerun()
    with ab2:
        if st.button("Sync HDFC Cash, FDs & Ledger Capital", width="stretch", key="sync_ledger_nw_btn"):
            fresh_signals = infer_ledger_wealth_signals(df_all, rules, scan_pdfs=True)
            sync_wealth_accounts_from_ledger(fresh_signals, only_if_empty=False)
            st.session_state["acct_editor_key"] += 1
            st.session_state["nw_feedback"] = (
                "success",
                f"Synced HDFC Balance ({fmt_inr(fresh_signals['hdfc_balance'])}), FDs ({fmt_inr(fresh_signals['fd_total'])}), and Ledger Equity Capital ({fmt_inr(fresh_signals['stocks_net_invested'])}).",
            )
            st.rerun()
    with ab3:
        if st.button("Record Net Worth Snapshot", width="stretch", key="snap_nw_btn"):
            save_nw_snapshot(nw, notes="Manual snapshot")
            st.session_state["nw_feedback"] = ("success", f"Recorded Net Worth snapshot for today: **{fmt_inr(nw['net_worth'])}**.")
            st.rerun()

    if not nw_snapshots_df.empty:
        st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
        render_section_header("Net Worth History", "Saved balance sheet snapshots over time")
        fig_nwh = go.Figure()
        fig_nwh.add_trace(go.Scatter(
            x=nw_snapshots_df["snapshot_date"],
            y=nw_snapshots_df["net_worth"],
            name="Net Worth",
            mode="lines+markers",
            line=dict(color="#10B981", width=2.8),
            marker=dict(size=7, color="#10B981"),
            fill="tozeroy",
            fillcolor="rgba(16, 185, 129, 0.12)",
            hovertemplate="<b>%{x}</b><br>Net Worth: ₹%{y:,.0f}<extra></extra>",
        ))
        style_plotly(fig_nwh, height=280, show_legend=False)
        st.plotly_chart(fig_nwh, width="stretch")

    tax_df = enrich_data.get("tax_returns", pd.DataFrame())
    we_df = enrich_data.get("wealth_events", pd.DataFrame())
    if not tax_df.empty or not we_df.empty:
        st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
        render_section_header(
            "Income Tax (ITR) & Groww / CDSL Activity (from Gmail)",
            "Auto-synced from Income Tax Department acknowledgements, Groww SIP allocations, CDSL Demat & Dividend advices",
        )
        if not tax_df.empty:
            t_disp = tax_df.copy()
            t_disp["Total Income"] = t_disp["total_income"].apply(fmt_inr)
            t_disp["Net Tax"] = t_disp["net_tax_payable"].apply(fmt_inr)
            t_disp["Taxes Paid"] = t_disp["taxes_paid"].apply(fmt_inr)
            t_disp["Status"] = t_disp["status_note"]
            st.dataframe(
                t_disp[["assessment_year", "itr_form", "filed_date", "ack_no", "Total Income", "Net Tax", "Taxes Paid", "Status"]].rename(
                    columns={"assessment_year": "AY", "itr_form": "Form", "filed_date": "Filed Date", "ack_no": "Ack No"}
                ),
                width="stretch",
                hide_index=True,
            )
        if not we_df.empty:
            with st.expander(f"Groww SIPs, CDSL Demat Credits & Dividends ({len(we_df)} events)", expanded=False):
                w_disp = we_df.head(60).copy()
                w_disp["Amount"] = w_disp["amount"].apply(lambda v: fmt_inr(v, 2) if float(v or 0) > 0 else "—")
                st.dataframe(
                    w_disp[["event_date", "event_type", "title", "units", "Amount", "isin_or_ref"]].rename(
                        columns={"event_date": "Date", "event_type": "Type", "title": "Security / Scheme", "units": "Units", "isin_or_ref": "ISIN / Order"}
                    ),
                    width="stretch",
                    hide_index=True,
                    height=280,
                )


# ==========================================
# TAB 5: SPENDING HABITS & BEHAVIOR
# ==========================================
with tab_hab:
    if df.empty:
        st.info("Upload statements first to analyze spending habits.")
    else:
        hab_core_only = st.checkbox(
            "Focus on Core Personal Spend (exclude Family & Peer Transfers from merchant rankings)",
            value=True,
            key="habits_core_only",
        )
        hab_base = tag_spend_tiers(df, rules)
        hab_df = hab_base[(hab_base["flow_type"] == "Expense") & (hab_base["withdrawal"] > 0)].copy()
        if hab_core_only:
            hab_df = hab_df[hab_df["spend_tier"] == "Core Personal"].copy()
        hab_df["merchant_clean"] = extract_clean_payee(hab_df["narration"])

        col1, col2 = st.columns(2, gap="medium")
        with col1:
            render_section_header("Category → Merchant Hierarchy", "Click any category slice to drill into underlying payees")
            top_merch = hab_df.groupby(["category", "merchant_clean"], as_index=False)["withdrawal"].sum()
            top_merch = top_merch.sort_values("withdrawal", ascending=False).head(60)
            fig_sun = px.sunburst(
                top_merch,
                path=["category", "merchant_clean"],
                values="withdrawal",
                color="category",
                color_discrete_map=CATEGORY_COLORS,
                color_discrete_sequence=CHART_PALETTE,
            )
            fig_sun.update_traces(
                hovertemplate="<b>%{label}</b><br>₹%{value:,.0f}<extra></extra>",
                insidetextorientation="radial",
            )
            fig_sun.update_layout(
                height=440,
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                font=dict(family="Inter, sans-serif", size=12, color="#F8FAFC"),
                margin=dict(l=8, r=8, t=12, b=12),
                hoverlabel=dict(bgcolor="#1E293B", bordercolor="#334155", font=dict(color="#F8FAFC")),
            )
            st.plotly_chart(fig_sun, width="stretch")

        with col2:
            render_section_header("Top 15 Payees & Merchants", "Highest cumulative outflows across the selected period")
            m15 = hab_df.groupby("merchant_clean", as_index=False)["withdrawal"].sum().sort_values("withdrawal", ascending=False).head(15)
            fig_m15 = px.bar(
                m15,
                x="withdrawal",
                y="merchant_clean",
                orientation="h",
                text=m15["withdrawal"].apply(lambda v: fmt_inr(v)),
                color_discrete_sequence=["#6366F1"],
            )
            fig_m15.update_traces(textposition="outside", cliponaxis=False, marker_line_width=0, textfont=dict(color="#CBD5E1", size=11))
            style_plotly(fig_m15, height=440, show_legend=False, y_prefix="", x_prefix="₹")
            fig_m15.update_layout(yaxis=dict(autorange="reversed", showgrid=False), xaxis=dict(showgrid=True, gridcolor="rgba(148,163,184,0.09)"), margin=dict(r=85))
            make_bars_selectable(fig_m15)
            ev_m15 = st.plotly_chart(fig_m15, width="stretch", on_select="rerun", selection_mode="points", key="hab_m15_bar")
            m15_pts = extract_plotly_points(ev_m15)

        if m15_pts:
            sel_merch = str(m15_pts[0].get("y", ""))
            m_txns = hab_df[hab_df["merchant_clean"] == sel_merch]
            render_chart_txn_drawer("hab_m15", f"Merchant Transactions · {sel_merch}", m_txns, amount_col="withdrawal")

        st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
        col3, col4 = st.columns(2, gap="medium")
        with col3:
            render_section_header("Day-of-Week Spend Cadence", "Peak spending day highlighted in coral")
            hab_df["weekday"] = hab_df["date"].dt.day_name()
            day_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
            dow = hab_df.groupby("weekday", as_index=False).agg(Total=("withdrawal", "sum"), Txns=("withdrawal", "count"), Avg=("withdrawal", "mean"))
            dow["weekday"] = pd.Categorical(dow["weekday"], categories=day_order, ordered=True)
            dow = dow.sort_values("weekday")
            max_day_val = dow["Total"].max() if not dow.empty else 0
            bar_cols = ["#F43F5E" if v == max_day_val else "#6366F1" for v in dow["Total"]]
            fig_dow = go.Figure(data=[go.Bar(
                x=dow["weekday"].str[:3],
                y=dow["Total"],
                text=[f"{t} txns" for t in dow["Txns"]],
                textposition="outside",
                marker_color=bar_cols,
                marker_line_width=0,
                textfont=dict(color="#94A3B8", size=11),
                hovertemplate="<b>%{x}</b><br>Total: ₹%{y:,.0f}<extra></extra>",
            )])
            style_plotly(fig_dow, height=360, show_legend=False)
            make_bars_selectable(fig_dow)
            ev_dow = st.plotly_chart(fig_dow, width="stretch", on_select="rerun", selection_mode="points", key="hab_dow_bar")
            dow_pts = extract_plotly_points(ev_dow)

        with col4:
            render_section_header("Recurring Merchants & Subscriptions", "Merchants billed across 3 or more distinct months")
            hab_df["ym"] = hab_df["date"].dt.to_period("M").astype(str)
            rec = hab_df.groupby(["merchant_clean", "category"], as_index=False).agg(
                Months=("ym", "nunique"),
                Txns=("withdrawal", "count"),
                Avg_Txn=("withdrawal", "mean"),
                Total_Spend=("withdrawal", "sum"),
            )
            rec = rec[rec["Months"] >= 3].sort_values("Total_Spend", ascending=False)
            rec_disp = rec.copy()
            rec_disp["Avg Txn"] = rec_disp["Avg_Txn"].apply(lambda v: fmt_inr(v))
            rec_disp["Total"] = rec_disp["Total_Spend"].apply(lambda v: fmt_inr(v))
            st.dataframe(
                rec_disp[["merchant_clean", "category", "Months", "Txns", "Avg Txn", "Total"]].rename(
                    columns={"merchant_clean": "Merchant", "category": "Category"}
                ),
                width="stretch",
                hide_index=True,
                height=360,
            )

        if dow_pts:
            sel_day_short = str(dow_pts[0].get("x", ""))
            day_map = {"Mon": "Monday", "Tue": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday", "Fri": "Friday", "Sat": "Saturday", "Sun": "Sunday"}
            sel_day_full = day_map.get(sel_day_short, sel_day_short)
            d_txns = hab_df[hab_df["weekday"] == sel_day_full]
            render_chart_txn_drawer("hab_dow", f"Spending on {sel_day_full}s", d_txns, amount_col="withdrawal")

        st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
        render_section_header("Trips & Travel Breakdown", "Tour & outstation travel spends clustered by trip and enriched with Gmail PNR/routes")
        trip_clusters, trip_bookings = build_trips_breakdown(df, enrich_data.get("bookings", pd.DataFrame()))
        if trip_clusters.empty:
            st.info("No Tour or outstation Travel transactions in the current filter.")
        else:
            tc_disp = trip_clusters.copy()
            for col in ["Flights & Portals", "Hotels / On-Trip Spend", "Rail & Transit", "Total Cost"]:
                tc_disp[col] = tc_disp[col].apply(fmt_inr)
            st.dataframe(
                tc_disp[["Trip / Destination", "Window", "Txns", "Flights & Portals", "Hotels / On-Trip Spend", "Rail & Transit", "Total Cost", "Routes / Notes"]],
                width="stretch",
                hide_index=True,
            )
            if trip_bookings is not None and not trip_bookings.empty:
                with st.expander(f"Parsed Flight, Hotel, Train & Cab Bookings ({len(trip_bookings)})", expanded=False):
                    tb_disp = trip_bookings.copy()
                    tb_disp["Amount"] = tb_disp["amount"].apply(lambda v: fmt_inr(v, 2) if float(v or 0) > 0 else "—")
                    st.dataframe(
                        tb_disp[["booking_date", "provider", "booking_type", "route_or_name", "pnr", "travel_date", "Amount"]].rename(
                            columns={"booking_date": "Booked", "provider": "Provider", "booking_type": "Type", "route_or_name": "Route / Detail", "pnr": "PNR", "travel_date": "Travel Date"}
                        ),
                        width="stretch",
                        hide_index=True,
                        height=280,
                    )

        st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
        render_section_header("High-Spend Outliers", "Transactions above the 95th percentile of expense size")
        p95 = hab_df["withdrawal"].quantile(0.95)
        outliers = hab_df[hab_df["withdrawal"] >= p95].sort_values("withdrawal", ascending=False)[["date", "source", "category", "merchant_clean", "withdrawal", "note"]].head(25).copy()
        outliers["date"] = outliers["date"].dt.strftime("%d %b %Y")
        outliers["withdrawal"] = outliers["withdrawal"].apply(lambda v: fmt_inr(v, 2))
        st.dataframe(
            outliers.rename(columns={
                "date": "Date",
                "source": "Account",
                "category": "Category",
                "merchant_clean": "Payee / Merchant",
                "withdrawal": "Amount",
                "note": "Note",
            }),
            width="stretch",
            hide_index=True,
        )

# ==========================================
# TAB 6: UPLOAD & MANAGE STATEMENTS
# ==========================================
with tab_up:
    # Persistent feedback banner (survives st.rerun)
    fb = st.session_state.get("upload_feedback")
    if fb:
        fb_level, fb_msg = fb
        col_fb, col_x = st.columns([11, 1])
        with col_fb:
            getattr(st, fb_level, st.info)(fb_msg)
        with col_x:
            if st.button("✕", key="dismiss_upload_fb", help="Dismiss message"):
                st.session_state["upload_feedback"] = None
                st.rerun()

    # ---------- LIVE GMAIL AUTO-SYNC (READ-ONLY · macOS KEYCHAIN / OAUTH) ----------
    render_section_header(
        "Live Gmail Auto-Sync (Read-Only · macOS Keychain)",
        "Automatically fetch your latest HDFC, Axis Flipkart, HDFC Swiggy & Scapia spend alerts directly from Gmail — zero plain-text credentials on disk, auto-deduplicated when monthly PDFs arrive.",
    )
    if _gmail_status["connected"]:
        render_callout(
            f"Connected: {_gmail_status['label']}",
            "Strictly read-only access · Queries bank/card alert senders only · Credentials stored encrypted in macOS Keychain.",
            tone="good",
        )
        gs1, gs2, gs3 = st.columns([1.8, 2.0, 1.4])
        with gs1:
            lookback_opt = st.selectbox(
                "Fetch Window",
                ["Since Latest Statement (Recommended)", "Last 7 Days", "Last 14 Days", "Last 30 Days", "Last 60 Days", "Last 90 Days", "Last 1 Year", "Last 2 Years", "Last 3 Years", "Last 4 Years"],
                index=0,
                key="gmail_lookback_sel",
            )
        with gs2:
            st.markdown("<div style='height: 28px'></div>", unsafe_allow_html=True)
            if st.button("Sync Latest Spends from Gmail", type="primary", width="stretch", key="gmail_sync_now_btn"):
                win_days = {
                    "Last 7 Days": 7,
                    "Last 14 Days": 14,
                    "Last 30 Days": 30,
                    "Last 60 Days": 60,
                    "Last 90 Days": 90,
                    "Last 1 Year": 365,
                    "Last 2 Years": 730,
                    "Last 3 Years": 1095,
                    "Last 4 Years": 1460,
                }
                if lookback_opt.startswith("Since Latest"):
                    off_df = df_all[~df_all["source"].astype(str).str.endswith("(Live Email)")] if not df_all.empty else df_all
                    since_dt = (off_df["date"].max().to_pydatetime() - timedelta(days=2)) if not off_df.empty else (datetime.now() - timedelta(days=14))
                    max_em = 250
                else:
                    days_n = win_days.get(lookback_opt, 30)
                    since_dt = datetime.now() - timedelta(days=days_n)
                    max_em = None if days_n > 90 else 250
                with st.spinner("Scanning bank & card alert emails (read-only)..."):
                    try:
                        lvl, msg = sync_live_gmail_into_db(since_dt, rules, max_emails=max_em)
                        st.session_state["upload_feedback"] = (lvl, msg)
                    except Exception as exc:
                        st.session_state["upload_feedback"] = ("error", f"Gmail sync error: {exc}")
                st.rerun()
        with gs3:
            st.markdown("<div style='height: 28px'></div>", unsafe_allow_html=True)
            if st.button("Disconnect & Wipe Keychain", width="stretch", key="gmail_disconnect_btn"):
                disconnect_gmail_keychain()
                st.session_state["upload_feedback"] = ("warning", "Disconnected Gmail and erased all saved credentials from macOS Keychain.")
                st.rerun()

        # ---------- DYNAMIC DEEP GMAIL ENRICHMENT & INCREMENTAL REFRESH ----------
        st.markdown("<div style='height: 8px'></div>", unsafe_allow_html=True)
        last_sync_at = deep_sync_info.get("last_sync_at", "")
        last_sync_lbl = f"Last deep sync: **{last_sync_at}** ({deep_sync_info.get('summary', '')})" if last_sync_at else "No deep enrichment sync run yet."
        st.caption(f"Deep Enrichment (HDFC Swiggy Card + Flipkart/Myntra/Zomato Receipts + Travel PNRs + Groww/CDSL/ITR): {last_sync_lbl}")

        @st.fragment(run_every=2)
        def _render_deep_sync_status():
            prog_info = _get_deep_sync_progress()
            if prog_info["state"] == "running":
                st.progress(min(1.0, max(0.0, prog_info["pct"])), text=f"⏳ {prog_info['text']} (safe to switch tabs)")
            elif prog_info["state"].startswith("done:"):
                lvl = prog_info["state"].split(":", 1)[1]
                getattr(st, lvl, st.success)(prog_info["text"])
                if st.button("Dismiss Sync Status", key="dismiss_deep_sync_state"):
                    _set_deep_sync_progress(0.0, "", state="idle")
                    st.rerun()

        _render_deep_sync_status()
        is_sync_running = _get_deep_sync_progress()["state"] == "running"

        de1, de2, de3, de4 = st.columns([1.7, 1.4, 1.5, 1.6])
        with de1:
            deep_window = st.selectbox(
                "Deep Sync Lookback",
                ["Last 30 Days", "Last 3 Months", "Last 6 Months", "Last 1 Year", "Last 2 Years", "Last 3 Years", "Last 4 Years", "Custom Start Date"],
                index=5,
                key="gmail_deep_window_sel",
            )
        with de2:
            custom_since = st.date_input(
                "Custom Start Date",
                value=(datetime.now() - timedelta(days=90)).date(),
                disabled=(deep_window != "Custom Start Date"),
                key="gmail_deep_custom_dt",
            )
        with de3:
            st.markdown("<div style='height: 28px'></div>", unsafe_allow_html=True)
            if st.button("Run Deep Gmail Sync", type="primary", disabled=is_sync_running, width="stretch", key="gmail_deep_sync_btn"):
                days_map = {
                    "Last 30 Days": 30,
                    "Last 3 Months": 90,
                    "Last 6 Months": 180,
                    "Last 1 Year": 365,
                    "Last 2 Years": 730,
                    "Last 3 Years": 1095,
                    "Last 4 Years": 1460,
                }
                if deep_window == "Custom Start Date":
                    since_dt = datetime.combine(custom_since, datetime.min.time())
                else:
                    since_dt = datetime.now() - timedelta(days=days_map[deep_window])
                start_deep_gmail_sync_background(since_dt, rules)
                st.rerun()
        with de4:
            st.markdown("<div style='height: 28px'></div>", unsafe_allow_html=True)
            if st.button(
                "Refresh Since Last Update",
                disabled=(is_sync_running or not bool(last_sync_at)),
                width="stretch",
                key="gmail_deep_refresh_btn",
                help="Incrementally syncs only new emails since your last Deep Gmail Sync (with a 1-day safety overlap).",
            ):
                last_dt = pd.to_datetime(last_sync_at, errors="coerce")
                since_dt = (last_dt.to_pydatetime() - timedelta(days=1)) if not pd.isna(last_dt) else (datetime.now() - timedelta(days=7))
                start_deep_gmail_sync_background(since_dt, rules)
                st.rerun()
    else:
        with st.expander("Connect Gmail (Read-Only · macOS Keychain or Google OAuth)", expanded=False):
            auth_mode = st.radio(
                "Authentication Method",
                [
                    "Gmail App Password (60-sec Setup · Stored in macOS Keychain · IMAP Read-Only)",
                    "Google OAuth 2.0 (Strict gmail.readonly Scope · Desktop client_secret.json)",
                ],
                horizontal=False,
                key="gmail_auth_mode_radio",
            )
            if auth_mode.startswith("Gmail App Password"):
                st.caption(
                    "**3-step setup:** (1) Go to `myaccount.google.com/apppasswords` (requires 2-Step Verification) · "
                    "(2) Create an App Password named `Wealth Ledger` · "
                    "(3) Paste your Gmail & 16-char App Password below — stored encrypted in **macOS Keychain**, never written to any file."
                )
                gc1, gc2 = st.columns(2)
                g_email = gc1.text_input("Gmail Address", placeholder="you@gmail.com", key="gmail_imap_email")
                g_app_pw = gc2.text_input("16-Character Google App Password", type="password", placeholder="xxxx xxxx xxxx xxxx", key="gmail_imap_pw")
                if st.button("Verify Read-Only & Save to macOS Keychain", type="primary", key="save_gmail_imap_btn"):
                    with st.spinner("Verifying read-only TLS connection to imap.gmail.com..."):
                        ok, msg = test_and_save_imap_credentials(g_email, g_app_pw)
                    st.session_state["upload_feedback"] = ("success" if ok else "error", msg)
                    st.rerun()
            else:
                st.caption(
                    "**Strictest OAuth scope (`gmail.readonly`):** Create a free **Desktop App** OAuth Client ID in Google Cloud Console "
                    "(enable Gmail API → Credentials → Create OAuth Client ID → Desktop App → Download JSON), then upload or paste it below. "
                    "Tokens are stored encrypted in **macOS Keychain**."
                )
                oauth_file = st.file_uploader("Upload Google Desktop `client_secret_*.json`", type=["json"], key="gmail_oauth_json_up")
                oauth_text = st.text_area("Or paste `client_secret.json` contents", height=90, key="gmail_oauth_json_txt")
                if st.button("Authorize Read-Only Gmail in Browser", type="primary", key="start_gmail_oauth_btn"):
                    raw_json = oauth_file.getvalue().decode("utf-8") if oauth_file else oauth_text.strip()
                    if not raw_json:
                        st.error("Upload or paste your Google Desktop client_secret JSON first.")
                    else:
                        with st.spinner("Opening Google consent screen in browser (waiting up to 2 min)..."):
                            ok, msg = run_google_oauth_desktop_flow(raw_json, timeout_sec=120)
                        st.session_state["upload_feedback"] = ("success" if ok else "error", msg)
                        st.rerun()

    st.markdown("---")
    render_section_header(
        "Upload Bank, Credit Card & Portfolio Statements",
        "Auto-detects HDFC Bank, Scapia, Axis Flipkart, HDFC Swiggy, AU Bank Credit Cards, CRED Statements, Groww Holdings (CSV/XLSX/PDF), NSDL/CDSL CAS PDFs, and general CSV/Excel/PDF.",
    )

    # Optional one-click loader if local ./statements/ folder exists
    local_stmt_dir = "statements"
    local_stmt_files = sorted(
        f for f in glob.glob(os.path.join(local_stmt_dir, "*"))
        if os.path.isfile(f) and f.lower().endswith((".pdf", ".csv", ".xlsx", ".xls"))
    ) if os.path.isdir(local_stmt_dir) else []

    if local_stmt_files:
        with st.expander(f"Local `{local_stmt_dir}/` folder detected ({len(local_stmt_files)} files) — One-Click Sync", expanded=False):
            st.caption("Import all new HDFC, Card, CRED, and Groww statements directly from your local `statements/` folder (duplicates skipped automatically).")
            local_pw = st.text_input("Optional PDF Password for encrypted files in folder", type="password", key="local_folder_pw")
            if st.button(f"Scan & Import All New Statements from `{local_stmt_dir}/`", type="primary", key="sync_local_folder_btn"):
                existing_hashes = get_existing_hashes()
                existing_cred_hashes = get_existing_cred_hashes()
                existing_bp_hashes = get_existing_billpay_hashes()
                folder_ready = []
                pw_locked = []
                with st.spinner(f"Scanning {len(local_stmt_files)} files in `{local_stmt_dir}/`..."):
                    for fpath in local_stmt_files:
                        fname = os.path.basename(fpath)
                        with open(fpath, "rb") as fh:
                            raw_b = fh.read()
                        entry = get_parsed_file(fname, raw_b, password=local_pw)
                        if entry["kind"] == "PASSWORD_REQUIRED":
                            pw_locked.append(fname)
                        elif entry["kind"] == "PORTFOLIO_HOLDINGS" and not entry["df"].empty:
                            folder_ready.append(entry)
                        elif entry["kind"] in ("PDF", "PREBUILT_TRACKER"):
                            if entry["stmt_type"] == "CRED Statement":
                                new_c, _ = count_new_vs_existing(entry["df"], existing_cred_hashes, make_cred_hash)
                                new_bp = 0
                            else:
                                new_c, _ = count_new_vs_existing(entry["df"], existing_hashes, make_hash)
                                new_bp, _ = count_new_vs_existing(entry.get("bill_payments_df", pd.DataFrame()), existing_bp_hashes, make_billpay_hash)
                            if new_c > 0 or new_bp > 0:
                                folder_ready.append(entry)
                if folder_ready:
                    lvl, msg = import_batch_entries(folder_ready, df_all, rules)
                    if pw_locked:
                        msg += f" (Skipped password-locked PDFs: {', '.join(pw_locked)})"
                    st.session_state["upload_feedback"] = (lvl, msg)
                elif pw_locked:
                    st.session_state["upload_feedback"] = ("warning", f"Enter PDF password to unlock: {', '.join(pw_locked)}")
                else:
                    rec = reconcile_all_statements(rules)
                    if rec["card_dedup"] or rec["cred_enriched"] or rec["xacct_dedup"]:
                        st.session_state["upload_feedback"] = (
                            "success",
                            f"All files in `{local_stmt_dir}/` are already imported. Reconciled **{rec['card_dedup']}** card bill deduplication(s), **{rec['cred_enriched']}** CRED enrichment(s), and **{rec['xacct_dedup']}** cross-account transfer(s).",
                        )
                    else:
                        st.session_state["upload_feedback"] = ("info", f"All {len(local_stmt_files)} files in `{local_stmt_dir}/` are already up to date in the database.")
                st.rerun()

    batch_pdf_pw = st.text_input(
        "Statement PDF Password (optional — used for password-protected Axis / HDFC Swiggy / CAS PDFs)",
        type="password",
        key="batch_pdf_password",
        placeholder="Leave blank for unlocked PDFs",
    )

    uploaded_files = st.file_uploader(
        "Drag & drop one or more statements",
        type=["pdf", "csv", "xlsx", "xls"],
        accept_multiple_files=True,
        key=f"stmt_uploader_{st.session_state['uploader_key']}",
    )

    if uploaded_files:
        existing_hashes = get_existing_hashes()
        existing_cred_hashes = get_existing_cred_hashes()
        existing_bp_hashes = get_existing_billpay_hashes()
        parsed_entries = []

        with st.spinner(f"Inspecting {len(uploaded_files)} file(s)..."):
            for idx_f, uf in enumerate(uploaded_files):
                raw_bytes = uf.getvalue()
                entry = get_parsed_file(uf.name, raw_bytes, password=batch_pdf_pw)
                e_copy = dict(entry)
                e_copy["idx"] = idx_f

                if entry["kind"] == "PORTFOLIO_HOLDINGS":
                    hdf = entry["df"]
                    extracted = len(hdf)
                    as_of = str(hdf["as_of_date"].iloc[0]) if extracted > 0 and "as_of_date" in hdf.columns else "Today"
                    e_copy.update({
                        "extracted": extracted,
                        "new_cnt": extracted,
                        "new_bp": 0,
                        "dup_cnt": 0,
                        "date_range": f"As of {as_of}",
                        "status": f"Portfolio Ready ({extracted} holdings)" if extracted > 0 else "No holdings found",
                        "ready": extracted > 0,
                    })
                elif entry["kind"] == "PASSWORD_REQUIRED":
                    e_copy.update({
                        "extracted": 0,
                        "new_cnt": 0,
                        "new_bp": 0,
                        "dup_cnt": 0,
                        "date_range": "—",
                        "status": "Password Required (enter above)",
                        "ready": False,
                    })
                elif entry["kind"] in ("PDF", "PREBUILT_TRACKER"):
                    pdf_df = entry["df"]
                    bp_df = entry.get("bill_payments_df", pd.DataFrame())
                    extracted = len(pdf_df)
                    if entry["stmt_type"] == "CRED Statement":
                        new_cnt, dup_cnt = count_new_vs_existing(pdf_df, existing_cred_hashes, make_cred_hash)
                        new_bp = 0
                    else:
                        new_cnt, dup_cnt = count_new_vs_existing(pdf_df, existing_hashes, make_hash)
                        new_bp, _ = count_new_vs_existing(bp_df, existing_bp_hashes, make_billpay_hash)
                    dt_rng = (
                        f"{pdf_df['date'].min().strftime('%d %b %Y')} → {pdf_df['date'].max().strftime('%d %b %Y')}"
                        if extracted > 0 else (
                            f"Bill pay {bp_df['date'].min().strftime('%d %b %Y')}" if not bp_df.empty else "—"
                        )
                    )
                    if extracted == 0 and new_bp == 0:
                        status = "Already Imported (bill pay ref)" if not bp_df.empty else "No transactions found"
                    elif extracted == 0 and new_bp > 0:
                        status = f"Ready ({new_bp} bill-pay dedup ref)"
                    elif new_cnt == 0 and new_bp == 0:
                        status = "Already Imported"
                    elif entry["stmt_type"] == "CRED Statement":
                        status = f"Ready ({new_cnt} CRED lookups)"
                    elif dup_cnt == 0:
                        status = f"Ready ({new_cnt} new)"
                    else:
                        status = f"Ready ({new_cnt} new, {dup_cnt} dup)"
                    e_copy.update({
                        "extracted": extracted,
                        "new_cnt": new_cnt,
                        "new_bp": new_bp,
                        "dup_cnt": dup_cnt,
                        "date_range": dt_rng,
                        "status": status,
                        "ready": (new_cnt > 0 or new_bp > 0),
                    })
                elif entry["kind"] == "GENERIC_TABLE":
                    e_copy.update({
                        "extracted": len(entry["df"]),
                        "new_cnt": 0,
                        "new_bp": 0,
                        "dup_cnt": 0,
                        "date_range": "Map columns below",
                        "status": "Needs Column Mapping",
                        "ready": False,
                    })
                else:
                    e_copy.update({
                        "extracted": 0,
                        "new_cnt": 0,
                        "new_bp": 0,
                        "dup_cnt": 0,
                        "date_range": "—",
                        "status": f"Error: {entry['error']}",
                        "ready": False,
                    })
                parsed_entries.append(e_copy)

        # Summary table for all files currently in the uploader
        queue_summary = pd.DataFrame([
            {
                "File": e["filename"],
                "Detected Format": e["stmt_type"],
                "Extracted": e["extracted"],
                "New": e["new_cnt"],
                "Already in DB": e["dup_cnt"],
                "Date Range": e["date_range"],
                "Status": e["status"],
            }
            for e in parsed_entries
        ])
        st.dataframe(queue_summary, width="stretch", hide_index=True)

        ready_entries = [e for e in parsed_entries if e["ready"]]
        total_ready_rows = sum(e["new_cnt"] for e in ready_entries)

        act1, act2, _ = st.columns([2.2, 1.4, 2.4])
        with act1:
            import_all_clicked = st.button(
                f"Import All Ready Files ({len(ready_entries)} file(s) · {total_ready_rows:,} new rows)",
                type="primary",
                disabled=len(ready_entries) == 0,
                width="stretch",
                key="import_all_btn",
            )
        with act2:
            if st.button("Clear Upload Queue", width="stretch", key="clear_queue_btn"):
                st.session_state["uploader_key"] += 1
                st.session_state["parse_cache"] = {}
                st.session_state["upload_feedback"] = ("info", "Upload queue cleared.")
                st.rerun()

        if import_all_clicked and ready_entries:
            lvl, msg = import_batch_entries(ready_entries, df_all, rules)
            st.session_state["upload_feedback"] = (lvl, msg)
            st.rerun()

        # Per-file expandable previews, individual import buttons & CSV column mapping
        st.markdown("##### File Details & Previews")
        scapia_amts_live = compute_scapia_bill_totals(df_all)

        for e in parsed_entries:
            exp_label = f"{e['status']}  —  {e['filename']}  ({e['stmt_type']})"
            with st.expander(exp_label, expanded=(e["kind"] in ("GENERIC_TABLE", "PASSWORD_REQUIRED"))):
                if e["kind"] == "PASSWORD_REQUIRED":
                    st.warning("This PDF is encrypted. Enter its password in the **Statement PDF Password** box above and press Enter.")
                elif e["kind"] == "ERROR":
                    st.error(f"Could not parse `{e['filename']}`: {e['error']}")
                elif e["kind"] == "PORTFOLIO_HOLDINGS":
                    hdf = e["df"]
                    p1, p2, p3 = st.columns(3)
                    p1.metric("Holdings Found", f"{len(hdf):,}")
                    p2.metric("Invested Value", fmt_inr(hdf["invested_value"].sum()))
                    p3.metric("Current Value", fmt_inr(hdf["current_value"].sum()))
                    st.dataframe(hdf.head(20), width="stretch", hide_index=True)
                    if st.button(f"Sync {len(hdf):,} Holdings into Net Worth", key=f"imp_port_{e['idx']}_{e['file_hash']}"):
                        added_h, _ = record_holdings_upload(hdf, e["filename"], e["file_hash"], replace_same_broker=True)
                        st.session_state["upload_feedback"] = ("success", f"Synced **{added_h:,}** portfolio holdings from `{e['filename']}` into the **Net Worth** tab.")
                        st.rerun()
                elif e["kind"] == "PDF":
                    if e["df"].empty:
                        st.warning("No transactions could be extracted from this PDF.")
                    elif e["stmt_type"] == "CRED Statement":
                        st.info("CRED statements are used to **enrich** opaque HDFC `UPI-CRED CLUB` bills with the exact card name (Swiggy / Axis / Scapia / AU / SBI) without double-counting.")
                        st.dataframe(e["df"].head(15), width="stretch", hide_index=True)
                        if e["new_cnt"] == 0:
                            st.success("All CRED lookup entries from this file are already loaded.")
                        else:
                            if st.button(
                                f"🔗 Load {e['new_cnt']:,} CRED lookup(s) & Enrich HDFC Bills",
                                key=f"imp_cred_{e['idx']}_{e['file_hash']}",
                            ):
                                added, skipped = record_cred_upload(e["df"], e["filename"], e["file_hash"])
                                rec = reconcile_all_statements(rules)
                                st.session_state["upload_feedback"] = (
                                    "success",
                                    f"🔗 Loaded **{added:,}** CRED lookup entries from `{e['filename']}` · reconciled **{rec['card_dedup']}** card bill deduplication(s) and enriched **{rec['cred_enriched']}** HDFC CRED CLUB transaction(s).",
                                )
                                st.rerun()
                    else:
                        bp_df = e.get("bill_payments_df", pd.DataFrame())
                        cat_df = apply_categorization(e["df"], rules, scapia_amts_live) if not e["df"].empty else pd.DataFrame()
                        c_m1, c_m2, c_m3, c_m4 = st.columns(4)
                        c_m1.metric("Extracted Rows", f"{len(cat_df):,}")
                        c_m2.metric("New to Import", f"{e['new_cnt']:,}")
                        c_m3.metric("Total Debits", f"₹{cat_df['withdrawal'].sum():,.2f}" if not cat_df.empty else "₹0.00")
                        c_m4.metric("Total Credits", f"₹{cat_df['deposit'].sum():,.2f}" if not cat_df.empty else "₹0.00")
                        if not cat_df.empty:
                            st.dataframe(cat_df.head(15), width="stretch", hide_index=True)
                        if not bp_df.empty:
                            st.caption(f"🛡️ Detected {len(bp_df)} card bill-payment reference(s) for automatic bank-side deduplication.")

                        if not e["ready"]:
                            st.success("All transactions from this file are already in the database.")
                        else:
                            if st.button(
                                f"✅ Import {e['new_cnt']:,} new row(s) from {e['filename']}",
                                key=f"imp_single_{e['idx']}_{e['file_hash']}",
                            ):
                                added, skipped = record_upload_and_upsert(cat_df, e["filename"], e["file_hash"], e["stmt_type"], bill_payments_df=bp_df)
                                rec = reconcile_all_statements(rules)
                                extras = []
                                if rec["card_dedup"] > 0:
                                    extras.append(f"excluded **{rec['card_dedup']}** card bill payment(s) from bank")
                                if rec["cred_enriched"] > 0:
                                    extras.append(f"enriched **{rec['cred_enriched']}** CRED payment(s)")
                                if rec["xacct_dedup"] > 0:
                                    extras.append(f"excluded **{rec['xacct_dedup']}** self-transfer(s)")
                                extra_note = (" · " + " & ".join(extras)) if extras else ""
                                st.session_state["upload_feedback"] = (
                                    "success",
                                    f"✅ Imported **{added:,}** new transactions from `{e['filename']}` ({skipped:,} duplicate(s) skipped){extra_note}.",
                                )
                                st.rerun()
                elif e["kind"] == "PREBUILT_TRACKER":
                    tdf = e["df"]
                    st.write(f"Pre-built Expense Tracker Excel — **{len(tdf):,}** rows (**{e['new_cnt']:,}** new)")
                    st.dataframe(tdf.head(10), width="stretch", hide_index=True)
                    if e["new_cnt"] == 0:
                        st.success("All rows from this Excel file are already in the database.")
                    else:
                        if st.button(
                            f"✅ Load {e['new_cnt']:,} new row(s) from {e['filename']}",
                            key=f"imp_xl_{e['idx']}_{e['file_hash']}",
                        ):
                            added, skipped = record_upload_and_upsert(tdf, e["filename"], e["file_hash"], e["stmt_type"])
                            reconcile_all_statements(rules)
                            st.session_state["upload_feedback"] = (
                                "success",
                                f"✅ Loaded **{added:,}** new transactions from `{e['filename']}` ({skipped:,} duplicate(s) skipped).",
                            )
                            st.rerun()
                elif e["kind"] == "GENERIC_TABLE":
                    tab_df = e["df"]
                    st.write("General CSV/Excel detected — map your columns below:")
                    st.dataframe(tab_df.head(5), width="stretch", hide_index=True)
                    cols = list(tab_df.columns)
                    c1, c2, c3, c4, c5 = st.columns(5)
                    col_dt = c1.selectbox("Date Column", cols, key=f"dt_{e['idx']}_{e['file_hash']}")
                    col_desc = c2.selectbox("Description / Narration", cols, index=min(1, len(cols) - 1), key=f"ds_{e['idx']}_{e['file_hash']}")
                    col_wd = c3.selectbox("Debit / Withdrawal", ["(None)"] + cols, key=f"wd_{e['idx']}_{e['file_hash']}")
                    col_dp = c4.selectbox("Credit / Deposit", ["(None)"] + cols, key=f"dp_{e['idx']}_{e['file_hash']}")
                    src_name = c5.text_input("Account Label", value=e["filename"].rsplit(".", 1)[0], key=f"sr_{e['idx']}_{e['file_hash']}")
                    default_is_cc = any(k in e["filename"].lower() for k in ["card", "credit", "axis", "swiggy", "scapia", "cc"])
                    is_cc_stmt = st.checkbox(
                        "This is a Credit Card statement (auto-deduplicate bill payments against bank statements)",
                        value=default_is_cc,
                        key=f"iscc_{e['idx']}_{e['file_hash']}",
                    )

                    if st.button(f"✅ Parse & Import {e['filename']}", key=f"imp_gen_{e['idx']}_{e['file_hash']}"):
                        gen = pd.DataFrame()
                        gen["date"] = pd.to_datetime(tab_df[col_dt], dayfirst=True, errors="coerce")
                        gen["narration"] = tab_df[col_desc].astype(str)
                        gen["withdrawal"] = pd.to_numeric(tab_df[col_wd].astype(str).str.replace(",", ""), errors="coerce").fillna(0.0) if col_wd != "(None)" else 0.0
                        gen["deposit"] = pd.to_numeric(tab_df[col_dp].astype(str).str.replace(",", ""), errors="coerce").fillna(0.0) if col_dp != "(None)" else 0.0
                        label_final = src_name if (not is_cc_stmt or is_card_source(src_name)) else f"{src_name} Card"
                        gen["source"] = label_final
                        gen = gen.dropna(subset=["date"])

                        bp_gen = pd.DataFrame()
                        if is_cc_stmt and not gen.empty:
                            # Separate card bill-payment credits so they deduplicate bank debits instead of counting as income
                            is_pay_cr = (gen["deposit"] > 0) & gen["narration"].str.upper().str.contains(
                                "PAYMENT|AUTOPAY|CRED|NEFT|IMPS|UPI|BILLPAY", regex=True, na=False
                            ) & (~gen["narration"].str.upper().str.contains("REFUND|REVERSAL|CASHBACK", regex=True, na=False))
                            if is_pay_cr.any():
                                bp_gen = pd.DataFrame({
                                    "card_source": label_final,
                                    "date": gen.loc[is_pay_cr, "date"],
                                    "amount": gen.loc[is_pay_cr, "deposit"],
                                })
                                gen = gen[~is_pay_cr].copy()

                        cat_gen = apply_categorization(gen, rules, scapia_amts_live) if not gen.empty else pd.DataFrame()
                        added, skipped = record_upload_and_upsert(cat_gen, e["filename"], e["file_hash"], f"CSV/Excel ({label_final})", bill_payments_df=bp_gen)
                        rec = reconcile_all_statements(rules)
                        st.session_state["upload_feedback"] = (
                            "success",
                            f"✅ Imported **{added:,}** new transactions from `{e['filename']}` ({skipped:,} duplicate(s) skipped) · auto-excluded **{rec['card_dedup']}** card bill payment(s) & **{rec['xacct_dedup']}** cross-account transfer(s).",
                        )
                        st.rerun()

    # ---------- SECTION 2: IMPORTED STATEMENTS MANAGER ----------
    st.markdown("---")
    render_section_header(
        "Imported Statements in Database",
        "Audit every loaded file, remove individual statements cleanly, or inspect reconciliation matches.",
    )

    if uploads_df.empty:
        st.info("No statements have been imported yet. Drop files above and click **Import** to populate your dashboard.")
    else:
        u1, u2, u3 = st.columns(3)
        u1.metric("Imported Statements", f"{len(uploads_df)}")
        u2.metric("Total Stored Transactions", f"{len(df_all):,}")
        if not df_all.empty:
            u3.metric(
                "Date Coverage",
                f"{df_all['date'].min().strftime('%d %b %Y')} → {df_all['date'].max().strftime('%d %b %Y')}",
            )

        mgr_df = pd.DataFrame({
            "Remove": False,
            "upload_id": uploads_df["upload_id"],
            "Filename": uploads_df["filename"],
            "Format": uploads_df["stmt_type"],
            "Uploaded At": uploads_df["uploaded_at"],
            "Rows in DB": uploads_df["live_rows"].astype(int),
            "Date Range": uploads_df.apply(
                lambda r: f"{r['date_min']} → {r['date_max']}" if r["date_min"] and r["date_max"] else "—",
                axis=1,
            ),
            "Total Debits (₹)": uploads_df["total_debits"].round(2),
            "Total Credits (₹)": uploads_df["total_credits"].round(2),
        })

        edited_mgr = st.data_editor(
            mgr_df,
            column_config={
                "Remove": st.column_config.CheckboxColumn("Remove", default=False, help="Check statements to delete from database"),
                "upload_id": None,
                "Total Debits (₹)": st.column_config.NumberColumn("Total Debits (₹)", format="₹%,.2f"),
                "Total Credits (₹)": st.column_config.NumberColumn("Total Credits (₹)", format="₹%,.2f"),
            },
            disabled=["Filename", "Format", "Uploaded At", "Rows in DB", "Date Range", "Total Debits (₹)", "Total Credits (₹)"],
            width="stretch",
            hide_index=True,
            key=f"uploads_manager_editor_{st.session_state['mgr_editor_key']}",
        )

        selected_to_remove = edited_mgr[edited_mgr["Remove"] == True]
        n_sel_files = len(selected_to_remove)
        n_sel_rows = int(selected_to_remove["Rows in DB"].sum()) if n_sel_files > 0 else 0

        if st.button(
            f"🗑️ Remove Selected Statement(s) ({n_sel_files} file(s) · {n_sel_rows:,} rows)",
            disabled=n_sel_files == 0,
            key="delete_selected_uploads_btn",
        ):
            uids = selected_to_remove["upload_id"].tolist()
            fnames = [f"`{n}`" for n in selected_to_remove["Filename"].tolist()]
            del_txns, del_files = delete_uploads(uids)
            reconcile_all_statements(rules)
            st.session_state["mgr_editor_key"] += 1
            st.session_state["txn_editor_key"] += 1
            st.session_state["upload_feedback"] = (
                "warning",
                f"🗑️ Removed **{del_files}** statement(s) ({', '.join(fnames)}) — deleted **{del_txns:,}** row(s) and re-reconciled remaining statements.",
            )
            st.rerun()

        # ---------- ANTI-DOUBLE-COUNTING RECONCILIATION AUDIT ----------
        if not df_all.empty:
            dedup_rows = df_all[df_all["note"].astype(str).str.startswith(("Deduplicated", "Cross-Account Transfer", "Reversed/Failed UPI", "Superseded"))].copy()
            cred_rows = df_all[df_all["note"].astype(str).str.startswith("CRED:")].copy()
            if not dedup_rows.empty or not cred_rows.empty:
                dedup_amt = dedup_rows["withdrawal"].sum()
                with st.expander(
                    f"🛡️ Anti-Double-Counting Audit — {len(dedup_rows)} bill/transfer payment(s) excluded (₹{dedup_amt:,.0f}) · {len(cred_rows)} CRED bill(s) enriched",
                    expanded=False,
                ):
                    st.caption(
                        "Bank/CRED debits matching itemized credit card statements (or cross-account transfers) are automatically marked "
                        "**Transfer/Excluded** so the same rupee is never counted twice or thrice. CRED statements enrich remaining bills without adding duplicate rows."
                    )
                    audit_df = pd.concat([dedup_rows, cred_rows], ignore_index=True).sort_values("date", ascending=False)
                    audit_disp = audit_df[["date", "source", "withdrawal", "flow_type", "category", "note"]].copy()
                    audit_disp["date"] = audit_disp["date"].dt.strftime("%d %b %Y")
                    st.dataframe(
                        audit_disp.rename(columns={
                            "date": "Date",
                            "source": "Account",
                            "withdrawal": "Amount (₹)",
                            "flow_type": "Flow Type",
                            "category": "Category",
                            "note": "Reconciliation Reason",
                        }).style.format({"Amount (₹)": "₹{:,.2f}"}),
                        width="stretch",
                        hide_index=True,
                        height=300,
                    )

        with st.expander("⚠️ Danger Zone: Clear Entire Database"):
            st.warning("This permanently deletes **all** imported statements and transactions from `expenses.db`.")
            confirm_wipe = st.checkbox("Yes, delete all statements and transactions", key="confirm_wipe_cb")
            if st.button("🧨 Clear Entire Database", disabled=not confirm_wipe, key="wipe_db_btn"):
                clear_database()
                st.session_state["uploader_key"] += 1
                st.session_state["mgr_editor_key"] += 1
                st.session_state["txn_editor_key"] += 1
                st.session_state["parse_cache"] = {}
                st.session_state["upload_feedback"] = ("warning", "🧨 Database cleared. All statements and transactions have been removed.")
                st.rerun()

# ==========================================
# TAB 4: TRANSACTION EXPLORER & INLINE EDITOR
# ==========================================
with tab_exp:
    render_section_header(
        "Transaction Ledger & Inline Editor",
        "Search across narration, notes, or source filename; reclassify categories or remove individual rows.",
    )
    exp_fb = st.session_state.get("explorer_feedback")
    if exp_fb:
        fb_level, fb_msg = exp_fb
        getattr(st, fb_level, st.info)(fb_msg)
        st.session_state["explorer_feedback"] = None

    if df.empty:
        st.info("No transactions loaded yet.")
    else:
        q = st.text_input("Search narration / merchant / notes / source file")
        df_led = tag_spend_tiers(df, rules)
        view_df = (
            df_led[
                df_led["narration"].str.contains(q, case=False, na=False)
                | df_led["note"].str.contains(q, case=False, na=False)
                | df_led["source_file"].str.contains(q, case=False, na=False)
                | df_led["spend_tier"].str.contains(q, case=False, na=False)
            ]
            if q
            else df_led
        )
        edit_input = view_df[
            ["txn_hash", "date", "source", "source_file", "narration", "withdrawal", "deposit", "flow_type", "category", "spend_tier", "note"]
        ].copy()
        edit_input.insert(0, "Delete", False)

        cat_options = list(dict.fromkeys(
            rules["categories"]
            + ["Salary", "Dividend", "Interest", "Reimbursement", "Inward Remittance", "Self Transfer", "FD", "Peer Credit", "Scapia Bill Payment", "Self/Reversal"]
            + df_all["category"].dropna().astype(str).tolist()
        ))

        edited = st.data_editor(
            edit_input,
            column_config={
                "Delete": st.column_config.CheckboxColumn("Delete", default=False),
                "txn_hash": None,
                "source_file": st.column_config.TextColumn("Source File", disabled=True),
                "date": st.column_config.DateColumn("Date", disabled=True),
                "source": st.column_config.TextColumn("Source", disabled=True),
                "narration": st.column_config.TextColumn("Narration", disabled=True),
                "withdrawal": st.column_config.NumberColumn("Withdrawal (₹)", format="₹%,.2f", disabled=True),
                "deposit": st.column_config.NumberColumn("Deposit (₹)", format="₹%,.2f", disabled=True),
                "category": st.column_config.SelectboxColumn("Category", options=cat_options),
                "spend_tier": st.column_config.TextColumn("Spend Tier", disabled=True),
                "flow_type": st.column_config.SelectboxColumn(
                    "Flow Type",
                    options=["Expense", "Investment", "Income", "Refund", "Transfer/Excluded"],
                ),
            },
            width="stretch",
            hide_index=True,
            height=480,
            key=f"txn_editor_{st.session_state['txn_editor_key']}",
        )

        to_del_hashes = edited[edited["Delete"] == True]["txn_hash"].tolist()
        eb1, eb2, _ = st.columns([1.8, 1.8, 2.4])
        with eb1:
            if st.button("💾 Save Manual Edits to Database", width="stretch"):
                conn = sqlite3.connect(DB_PATH)
                for _, r in edited.iterrows():
                    ne = r["withdrawal"] if r["flow_type"] in ("Expense", "Investment") else (-r["deposit"] if r["flow_type"] == "Refund" else 0.0)
                    conn.execute(
                        "UPDATE transactions SET flow_type=?, category=?, net_expense=?, note=? WHERE txn_hash=?",
                        (r["flow_type"], r["category"], float(ne), str(r["note"]), r["txn_hash"]),
                    )
                conn.commit()
                conn.close()
                st.session_state["explorer_feedback"] = ("success", "💾 Saved manual edits to database.")
                st.rerun()
        with eb2:
            if st.button(
                f"🗑️ Delete Selected Row(s) ({len(to_del_hashes)})",
                disabled=len(to_del_hashes) == 0,
                width="stretch",
            ):
                deleted_cnt = delete_txns_by_hash(to_del_hashes)
                st.session_state["txn_editor_key"] += 1
                st.session_state["mgr_editor_key"] += 1
                st.session_state["explorer_feedback"] = ("warning", f"🗑️ Deleted **{deleted_cnt:,}** selected transaction(s).")
                st.rerun()

# ==========================================
# TAB 5: SMART RULES, CATEGORIES & PROFILE
# ==========================================
with tab_rules:
    render_section_header(
        "Auto-Categorization Rules, Categories & Personal Profile",
        "Customize merchant keywords, custom categories, priority order, credit cards, and personal detection rules — saved locally.",
    )
    rules_fb = st.session_state.get("rules_feedback")
    if rules_fb:
        fb_level, fb_msg = rules_fb
        getattr(st, fb_level, st.info)(fb_msg)
        st.session_state["rules_feedback"] = None

    rtab_kw, rtab_cats, rtab_prof = st.tabs([
        "Category Keywords & Priority",
        "Manage Custom Categories",
        "My Profile & Credit Cards",
    ])

    with rtab_kw:
        all_cats = list(rules.get("categories", ["Other"]))
        if "Other" not in all_cats:
            all_cats.append("Other")
        above_default = rules.get("axis_cc_above_category", "Other")
        below_default = rules.get("axis_cc_below_category", "clothes")
        above_idx = all_cats.index(above_default) if above_default in all_cats else all_cats.index("Other")
        below_idx = all_cats.index(below_default) if below_default in all_cats else 0

        c_t1, c_t2, c_t3 = st.columns(3)
        new_thresh = c_t1.number_input("Credit Card Bill Threshold (₹)", value=int(rules.get("axis_cc_threshold", 10000)), step=1000, key="rules_cc_thresh")
        above_cat = c_t2.selectbox("Category if CC Bill > Threshold", all_cats, index=above_idx, key="rules_cc_above")
        below_cat = c_t3.selectbox("Category if CC Bill ≤ Threshold", all_cats, index=below_idx, key="rules_cc_below")

        editable_rule_cats = [c for c in all_cats if c != "Other"]
        for k in rules.get("keyword_rules", {}).keys():
            if k != "Other" and k not in editable_rule_cats:
                editable_rule_cats.append(k)
        sel_rule_cat = st.selectbox("Edit Keywords for Category", editable_rule_cats, key="rules_sel_cat")
        kw_text = st.text_area(
            "Comma-separated keywords (case-insensitive)",
            value=", ".join(rules.get("keyword_rules", {}).get(sel_rule_cat, [])),
            height=120,
            key="rules_kw_text",
        )

        fam_text = st.text_area(
            "Family Transfer Keywords (separated from Core Personal Spend in Overview, Budgets & FY Compare)",
            value=", ".join(rules.get("family_keywords", [])),
            height=72,
            key="rules_fam_text",
        )

        cur_priority = get_category_priority(rules)
        prio_options = list(dict.fromkeys(cur_priority + editable_rule_cats))
        new_priority = st.multiselect(
            "Category Matching Priority Order (first matching category wins — e.g., keep Groceries before Food)",
            options=prio_options,
            default=cur_priority,
            key="rules_cat_priority",
        )

        c_b1, c_b2 = st.columns(2)
        if c_b1.button("Save Rules", type="primary", key="rules_save_btn"):
            rules["axis_cc_threshold"] = new_thresh
            rules["axis_cc_above_category"] = above_cat
            rules["axis_cc_below_category"] = below_cat
            rules.setdefault("keyword_rules", {})[sel_rule_cat] = [k.strip() for k in kw_text.split(",") if k.strip()]
            rules["family_keywords"] = [k.strip() for k in fam_text.split(",") if k.strip()]
            # Preserve any omitted categories at the end of priority so nothing is silently skipped
            final_prio = list(new_priority) + [c for c in editable_rule_cats if c not in new_priority]
            rules["category_priority"] = final_prio
            save_rules(rules)
            st.session_state["rules_feedback"] = ("success", "Rules, category priority & family keywords saved to `rules.json`.")
            st.rerun()

        if c_b2.button("Re-apply Rules to All Stored Transactions", key="rules_reapply_btn"):
            if not df_all.empty:
                scapia_amts = compute_scapia_bill_totals(df_all)
                re_cat = apply_categorization(df_all[["date", "source", "narration", "withdrawal", "deposit"]], rules, scapia_amts)
                re_cat["txn_hash"] = df_all["txn_hash"].values
                update_categorization_in_place(re_cat)
                rec = reconcile_all_statements(rules)
                st.session_state["rules_feedback"] = (
                    "success",
                    f"🔄 Re-categorized **{len(re_cat):,}** transactions · auto-excluded **{rec['card_dedup']}** card bill payment(s) & enriched **{rec['cred_enriched']}** CRED bill(s).",
                )
                st.rerun()

    with rtab_cats:
        st.caption("Create new spending categories (e.g., `EMI`, `Fitness`, `Pets`, `Education`) or remove unused ones. Saved locally in `rules.json`.")
        mc1, mc2 = st.columns([2, 1])
        new_cat_name = mc1.text_input("New Category Name", placeholder="e.g. Fitness, EMI, Education, Pets", key="new_cat_name_inp").strip()
        new_cat_budget = mc2.number_input("Monthly Budget (₹, optional)", min_value=0, value=0, step=500, key="new_cat_budget_inp")
        new_cat_kws = st.text_input("Initial Keywords (comma-separated, optional)", placeholder="e.g. CULTFIT, GYM, DECATHLON", key="new_cat_kws_inp")

        if st.button("Add Custom Category", type="primary", key="add_custom_cat_btn"):
            if not new_cat_name:
                st.warning("Enter a category name first.")
            elif any(c.lower() == new_cat_name.lower() for c in rules.get("categories", [])):
                st.warning(f"Category `{new_cat_name}` already exists.")
            else:
                cats = list(rules.get("categories", []))
                if "Other" in cats:
                    cats.insert(cats.index("Other"), new_cat_name)
                else:
                    cats.append(new_cat_name)
                rules["categories"] = cats
                rules.setdefault("keyword_rules", {})[new_cat_name] = [k.strip() for k in new_cat_kws.split(",") if k.strip()]
                if new_cat_budget > 0:
                    rules.setdefault("monthly_budgets", {})[new_cat_name] = int(new_cat_budget)
                prio = get_category_priority(rules)
                if new_cat_name not in prio:
                    insert_pos = prio.index("Groceries") if "Groceries" in prio else len(prio)
                    prio.insert(insert_pos, new_cat_name)
                rules["category_priority"] = prio
                save_rules(rules)
                st.session_state["rules_feedback"] = ("success", f"Added custom category **{new_cat_name}** to `rules.json`.")
                st.rerun()

        st.markdown("---")
        protected_cats = {"Other", "Stocks"}
        removable_cats = [c for c in rules.get("categories", []) if c not in protected_cats]
        if removable_cats:
            dc1, dc2 = st.columns([2, 1])
            del_cat = dc1.selectbox("Remove Category from Rules", removable_cats, key="del_custom_cat_sel")
            with dc2:
                st.markdown("<div style='height: 28px'></div>", unsafe_allow_html=True)
                if st.button("Delete Category", key="del_custom_cat_btn"):
                    rules["categories"] = [c for c in rules.get("categories", []) if c != del_cat]
                    rules.get("keyword_rules", {}).pop(del_cat, None)
                    rules.get("monthly_budgets", {}).pop(del_cat, None)
                    rules["category_priority"] = [c for c in get_category_priority(rules) if c != del_cat]
                    if rules.get("axis_cc_above_category") == del_cat:
                        rules["axis_cc_above_category"] = "Other"
                    if rules.get("axis_cc_below_category") == del_cat:
                        rules["axis_cc_below_category"] = "Other"
                    save_rules(rules)
                    st.session_state["rules_feedback"] = ("warning", f"Removed category **{del_cat}** from `rules.json`. Existing ledger rows remain unchanged until re-applied.")
                    st.rerun()

    with rtab_prof:
        user_prof = load_user_profile()
        st.caption(
            "Personal settings are stored strictly locally in gitignored `user_profile.json` so anyone can run this codebase "
            "with their own banks, credit cards, employer, and rent rules without modifying code."
        )

        if not df_all.empty and st.button("Auto-Detect Cards & Employer from Ledger", key="prof_autodetect_btn"):
            import re as _re_prof
            found_cards = []
            seen_l4 = {c.get("last4", "") for c in user_prof.get("cards", []) if c.get("last4")}
            cred_notes = df_all[df_all["note"].astype(str).str.startswith("CRED:", na=False)]["note"].astype(str).unique()
            for cn in cred_notes:
                m_c = _re_prof.search(r"CRED:\s*([A-Z0-9\s]+?)\s+(\d{4})\b", cn, _re_prof.I)
                if m_c and m_c.group(2) not in seen_l4:
                    cname_raw = m_c.group(1).strip().title()
                    l4_found = m_c.group(2)
                    found_cards.append(f"{cname_raw} (••••{l4_found})")
                    seen_l4.add(l4_found)
            sal_rows = df_all[df_all["category"].isin(["Salary", "Reimbursement"])]["narration"].astype(str).head(5).tolist()
            tips = []
            if found_cards:
                tips.append("Detected cards in CRED history not yet in profile: **" + ", ".join(found_cards) + "**")
            if sal_rows:
                tips.append("Sample Salary/Reimbursement narrations: `" + "` · `".join(s[:48] for s in sal_rows[:2]) + "`")
            if tips:
                st.info(" | ".join(tips))
            else:
                st.success("All detected cards from your ledger are already configured in `user_profile.json`.")

        p1, p2 = st.columns(2)
        prof_names = p1.text_input(
            "Account Holder Names (comma-separated)",
            value=", ".join(user_prof.get("account_holder_names", [])),
            placeholder="e.g. Jane Doe, J Doe",
            key="prof_holder_names",
        )
        prof_self = p2.text_input(
            "Self-Transfer Keywords (comma-separated)",
            value=", ".join(user_prof.get("self_transfer_keywords", [])),
            placeholder="e.g. JANE DOE, OWN ACCOUNT",
            key="prof_self_kws",
        )

        p3, p4 = st.columns(2)
        prof_emp = p3.text_input(
            "Employer / Reimbursement Keywords (comma-separated)",
            value=", ".join(user_prof.get("employer_keywords", [])),
            placeholder="e.g. ACME TECHNOLOGIES",
            key="prof_emp_kws",
        )
        prof_hdr_skip = p4.text_input(
            "PDF Header Skip Tokens (city/address/name words)",
            value=", ".join(user_prof.get("statement_header_skip_tokens", [])),
            placeholder="e.g. BENGALURU, KARNATAKA, MRJANEDOE",
            key="prof_hdr_skip",
        )

        st.markdown("**My Credit Cards** (works for any Indian bank — used by Gmail Sync, CRED parser & auto-deduplication)")
        card_cat_options = ["Auto (Threshold)"] + list(rules.get("categories", ["Other"]))
        cards_rows = user_prof.get("cards", [])
        cards_df_init = pd.DataFrame(
            cards_rows if cards_rows else [{"name": "", "bank": "", "last4": "", "itemized_via_gmail": False, "default_category": "Auto (Threshold)"}]
        )
        for col_name, col_def in [
            ("name", ""), ("bank", ""), ("last4", ""), ("itemized_via_gmail", False), ("default_category", "Auto (Threshold)")
        ]:
            if col_name not in cards_df_init.columns:
                cards_df_init[col_name] = col_def
        edited_cards_df = st.data_editor(
            cards_df_init[["name", "bank", "last4", "itemized_via_gmail", "default_category"]],
            num_rows="dynamic",
            width="stretch",
            hide_index=True,
            key="prof_cards_editor",
            column_config={
                "name": st.column_config.TextColumn("Card Name", help="e.g. HDFC Swiggy Card, ICICI Amazon Pay"),
                "bank": st.column_config.TextColumn("Bank", help="e.g. HDFC, ICICI, SBI, AXIS, FEDERAL, KOTAK, AMEX"),
                "last4": st.column_config.TextColumn("Last 4 Digits", max_chars=4),
                "itemized_via_gmail": st.column_config.CheckboxColumn("Itemized via Gmail", help="Check if individual swipes are pulled from Gmail so lump-sum CRED bills are auto-excluded"),
                "default_category": st.column_config.SelectboxColumn("CRED Fallback Category", options=card_cat_options),
            },
        )

        st.markdown("**Rent Amount / Landlord Heuristics** (optional exact-amount or landlord rules)")
        rent_rows = user_prof.get("rent_amount_rules", [])
        rent_df_init = pd.DataFrame(
            rent_rows if rent_rows else [{"keyword": "", "exact_amount": None, "min_amount": None}]
        )
        for col_name in ("keyword", "exact_amount", "min_amount"):
            if col_name not in rent_df_init.columns:
                rent_df_init[col_name] = "" if col_name == "keyword" else None
        edited_rent_df = st.data_editor(
            rent_df_init[["keyword", "exact_amount", "min_amount"]],
            num_rows="dynamic",
            width="stretch",
            hide_index=True,
            key="prof_rent_editor",
            column_config={
                "keyword": st.column_config.TextColumn("Landlord / Narration Keyword (optional)"),
                "exact_amount": st.column_config.NumberColumn("Exact Amount (₹)", min_value=0.0, step=500.0, format="%.0f"),
                "min_amount": st.column_config.NumberColumn("Min Amount (₹)", min_value=0.0, step=500.0, format="%.0f"),
            },
        )

        if st.button("Save Personal Profile & Cards", type="primary", key="prof_save_btn"):
            new_cards = []
            for _, cr in edited_cards_df.iterrows():
                cname = str(cr.get("name") or "").strip()
                cbank = str(cr.get("bank") or "").strip()
                cl4 = str(cr.get("last4") or "").strip()
                if cname or cbank or cl4:
                    new_cards.append({
                        "name": cname,
                        "bank": cbank,
                        "last4": cl4,
                        "itemized_via_gmail": bool(cr.get("itemized_via_gmail", False)),
                        "default_category": str(cr.get("default_category") or "Auto (Threshold)"),
                    })
            new_rent = []
            for _, rr in edited_rent_df.iterrows():
                rkw = str(rr.get("keyword") or "").strip()
                ea = rr.get("exact_amount")
                ma = rr.get("min_amount")
                ea_val = None if pd.isna(ea) or not ea else float(ea)
                ma_val = None if pd.isna(ma) or not ma else float(ma)
                if rkw or ea_val or ma_val:
                    new_rent.append({"keyword": rkw, "exact_amount": ea_val, "min_amount": ma_val})
            save_user_profile({
                "account_holder_names": [k.strip() for k in prof_names.split(",") if k.strip()],
                "self_transfer_keywords": [k.strip() for k in prof_self.split(",") if k.strip()],
                "employer_keywords": [k.strip() for k in prof_emp.split(",") if k.strip()],
                "statement_header_skip_tokens": [k.strip() for k in prof_hdr_skip.split(",") if k.strip()],
                "rent_amount_rules": new_rent,
                "cards": new_cards,
            })
            st.session_state["rules_feedback"] = ("success", f"Saved personal profile & **{len(new_cards)}** credit card(s) locally to `user_profile.json`.")
            st.rerun()

# ==========================================
# TAB 9: PEER & REIMBURSEMENTS
# ==========================================
with tab_peer:
    st.markdown(
        '<div style="margin-bottom:10px;">'
        '<h3 style="margin:0; font-size:1.15rem; font-weight:700; color:#F1F5F9;">Peer Settlements & Reimbursements</h3>'
        '<p style="margin:2px 0 0 0; font-size:0.82rem; color:#94A3B8;">'
        'Monitors money sent to peers and repayments/reimbursements received back via UPI. '
        'Read-only view — does not alter Overview income or Core Personal Spend.</p>'
        '</div>',
        unsafe_allow_html=True,
    )

    if df_all.empty:
        st.info("No transactions loaded yet.")
    else:
        import re as _re_peer

        def _extract_peer_name(narr: str) -> str:
            s = str(narr or "").strip()
            m = _re_peer.match(r"^UPI-([A-Za-z0-9 .&/]+?)(?:-|\s*@|$)", s, flags=_re_peer.IGNORECASE)
            if m:
                name = m.group(1).strip(" -.")
                if name and not name.isdigit():
                    return name.title()
            return s[:32] if s else "Unknown"

        peer_credits_df = df_all[df_all["category"] == "Peer Credit"].copy()
        peer_credits_df["Direction"] = "Received (Peer Credit)"
        peer_credits_df["Peer Amount"] = peer_credits_df["deposit"].astype(float)

        peer_sent_df = pd.DataFrame()
        if not all_living_df.empty and "spend_tier" in all_living_df.columns:
            peer_sent_df = all_living_df[all_living_df["spend_tier"] == "Peer Transfer"].copy()
            peer_sent_df["Direction"] = "Sent (Peer Transfer)"
            peer_sent_df["Peer Amount"] = peer_sent_df["net_expense"].astype(float)

        peer_combined = pd.concat([peer_credits_df, peer_sent_df], ignore_index=True)
        if not peer_combined.empty:
            peer_combined["Person"] = peer_combined["narration"].apply(_extract_peer_name)
            peer_combined = peer_combined.sort_values("date", ascending=False)

        tot_received = float(peer_credits_df["Peer Amount"].sum()) if not peer_credits_df.empty else 0.0
        tot_sent = float(peer_sent_df["Peer Amount"].sum()) if not peer_sent_df.empty else 0.0
        net_peer = tot_received - tot_sent
        core_spend_ref = float(
            all_living_df[all_living_df["spend_tier"] == "Core Living"]["net_expense"].sum()
        ) if (not all_living_df.empty and "spend_tier" in all_living_df.columns) else 0.0
        net_spend_after_peer = max(0.0, core_spend_ref - tot_received)

        pk1, pk2, pk3, pk4 = st.columns(4)
        pk1.metric("Peer Credits Received", fmt_inr(tot_received), f"{len(peer_credits_df)} txns")
        pk2.metric("Peer Transfers Sent", fmt_inr(tot_sent), f"{len(peer_sent_df)} txns")
        pk3.metric("Net Peer Balance", fmt_inr(net_peer, signed=True), "Received − Sent")
        pk4.metric(
            "Core Spend After Peer Credits",
            fmt_inr(net_spend_after_peer),
            f"Reference: {fmt_inr(core_spend_ref)} − {fmt_inr(tot_received)}",
        )

        if peer_combined.empty:
            st.info("No Peer Credit or Peer Transfer transactions found.")
        else:
            st.markdown("#### Counterparty Summary")
            person_grp = (
                peer_combined.groupby("Person", as_index=False)
                .agg(
                    Received=("deposit", "sum"),
                    Sent=("Peer Amount", lambda s: float(s[peer_combined.loc[s.index, "Direction"].str.startswith("Sent")].sum())),
                    Txns=("Person", "count"),
                    Last_Date=("date", "max"),
                )
            )
            person_grp["Net"] = person_grp["Received"] - person_grp["Sent"]
            person_grp = person_grp.sort_values(["Received", "Sent"], ascending=False)
            person_disp = pd.DataFrame({
                "Person": person_grp["Person"],
                "Received (₹)": person_grp["Received"].apply(fmt_inr),
                "Sent (₹)": person_grp["Sent"].apply(fmt_inr),
                "Net (₹)": person_grp["Net"].apply(lambda v: fmt_inr(v, signed=True)),
                "Txns": person_grp["Txns"],
                "Last Activity": person_grp["Last_Date"],
            })
            st.dataframe(person_disp, use_container_width=True, hide_index=True)

            st.markdown("#### Peer Transactions")
            pc1, pc2 = st.columns([1, 2])
            dir_filter = pc1.selectbox(
                "Filter Direction",
                ["All", "Received (Peer Credit)", "Sent (Peer Transfer)"],
                key="peer_dir_filter",
            )
            search_peer = pc2.text_input("Search person or narration", key="peer_search_input", placeholder="e.g. name, amount, UPI note...")

            view_peer = peer_combined.copy()
            if dir_filter != "All":
                view_peer = view_peer[view_peer["Direction"] == dir_filter]
            if search_peer.strip():
                q = search_peer.strip().lower()
                view_peer = view_peer[
                    view_peer["Person"].str.lower().str.contains(q, na=False)
                    | view_peer["narration"].str.lower().str.contains(q, na=False)
                    | view_peer["Peer Amount"].astype(str).str.contains(q, na=False)
                ]

            ledger_disp = pd.DataFrame({
                "Date": view_peer["date"],
                "Person": view_peer["Person"],
                "Direction": view_peer["Direction"],
                "Amount": view_peer["Peer Amount"].apply(fmt_inr),
                "Category": view_peer["category"],
                "Narration": view_peer["narration"],
                "Source": view_peer["source_file"],
            })
            st.dataframe(ledger_disp, use_container_width=True, hide_index=True)
