import os
import re
import glob
import calendar
from datetime import date
import pandas as pd
import numpy as np

from categorizer import classify_spend_tier, classify_other_subbucket
from parsers import extract_hdfc_closing_balance
from user_profile import get_account_holder_names

FY_MONTH_NAMES = ["Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "Jan", "Feb", "Mar"]


def _clean_single_payee(raw: str) -> str:
    """Extracts a clean, human-readable merchant / payee name from HDFC Bank, UPI, POS, NEFT, ACH, ATM, or Card narrations."""
    s = re.sub(r"\s+", " ", str(raw or "")).strip().strip("'\"")
    if not s:
        return "Unknown"
    u = s.upper()

    # 1a. Live Email UPI with parenthesized merchant: "UPI-VPA ****@pty (THE GOOD HOUSE CAFE)"
    m_vpa_par = re.match(r"^(?:REV-)?UPI-VPA\s+\S+\s*\(([^)]{2,60})\)", s, re.I)
    if m_vpa_par:
        return m_vpa_par.group(1).strip()[:36]

    # 1b. UPI-<MERCHANT>-<VPA>...
    m_upi = re.match(r"^(?:REV-)?UPI-([A-Za-z0-9\s\.\&\*]+?)(?:-|$)", s, re.I)
    if m_upi:
        name = m_upi.group(1).strip()
        if name:
            return ("REV: " + name) if u.startswith("REV-UPI") else name[:36]

    # 2. HDFC POS Debit Card: "POS 411111XXXXXX1234 [123456789012 30JUN2 6 14:22:38] MERCHANT NAME"
    if u.startswith("POS "):
        # Strip leading "POS <masked_card>"
        rest = re.sub(r"^POS\s+\d{4,6}[X\*]+\d{4}\s*", "", s, flags=re.I)
        # Strip optional numeric ref + date (with possible PDF wrap space like "30JUN2 6") + time HH:MM:SS
        rest = re.sub(r"^\d{6,}\s+\d{1,2}\s*[A-Z]{3}\s*\d\s*\d\s+\d{2}:\d{2}:\d{2}\s*", "", rest, flags=re.I)
        rest = re.sub(r"^\d{6,}\s+", "", rest).strip()
        if rest:
            return rest[:38]

    # 3. ATM Cash Withdrawals: "ATW-411111XXXXXX1234-ATM00001-LOCATION" / "NWD-..."
    m_atm = re.match(r"^(?:ATW|NWD)-[^-]+-[^-]+-(.+)$", s, re.I)
    if m_atm:
        loc = m_atm.group(1).strip()
        return f"ATM · {loc[:28]}"

    # 4. Intl Debit Card Markup / DCC Fees
    if "DC INTL POS TXN" in u:
        return "Intl Debit Card Markup / DCC Fee"

    # 5. Fixed Deposits
    if u.startswith("FD THROUGH NET"):
        return "HDFC Fixed Deposit"

    # 6. NEFT / IMPS / RTGS: "NEFT CR-HDFC0000001-SALARY FOR APR 2025 ..."
    m_neft = re.match(r"^(?:NEFT|IMPS|RTGS)\s*(?:CR|DR)?-[A-Z0-9]+-(.+)$", s, re.I)
    if m_neft:
        body = m_neft.group(1).strip()
        # Trim duplicate company or account-holder suffix if present
        holder_parts = [f"-{re.escape(nm)}" for nm in get_account_holder_names() if len(nm) >= 4]
        split_pat = "|".join(holder_parts + [r"\s+PRIVATE LIMITED"])
        body = re.split(split_pat, body, flags=re.I)[0].strip()
        return body[:38]

    # 7. ACH Dividend / ECS Credits: "ACH C- BERGER FINAL DIV2425-228412"
    m_ach = re.match(r"^ACH\s+[CD]-\s*([^-]+)", s, re.I)
    if m_ach:
        return m_ach.group(1).strip()[:38]

    # 8. Bank / FD Interest
    if "QUARTERLY INTEREST" in u or "INTEREST PAID" in u:
        return "HDFC Bank / FD Interest"

    # 9. Credit Card narrations (e.g., "PYU*Flipkart,Bengaluru" -> "Flipkart (Bengaluru)" or clean merchant)
    clean_card = re.sub(r"^(?:PYU|PTM|RAZORPAY|BPPY)\*", "", s, flags=re.I).strip()
    return clean_card[:38]


def extract_clean_payee(series: pd.Series) -> pd.Series:
    return series.apply(_clean_single_payee)


def tag_spend_tiers(df: pd.DataFrame, rules: dict) -> pd.DataFrame:
    """Adds `spend_tier` ('Core Personal', 'Family Transfer', 'Peer Transfer', or '') to a transactions DataFrame."""
    out = df.copy()
    if out.empty:
        out["spend_tier"] = pd.Series(dtype=str)
        return out
    is_living = out["flow_type"].isin(["Expense", "Refund"]) & (out["category"] != "Stocks")
    tiers = []
    for liv, cat, narr, note in zip(is_living, out["category"], out["narration"], out["note"]):
        if not liv:
            tiers.append("")
        else:
            tiers.append(classify_spend_tier(cat, narr, note, rules))
    out["spend_tier"] = tiers
    return out


def assign_indian_fy(dt_series: pd.Series) -> pd.Series:
    """Maps dates to Indian Financial Year labels (Apr–Mar), e.g. 'FY 24–25'."""
    dt = pd.to_datetime(dt_series)
    start_yr = np.where(dt.dt.month >= 4, dt.dt.year, dt.dt.year - 1)
    end_yr = start_yr + 1
    return pd.Series(
        [f"FY {str(s)[-2:]}–{str(e)[-2:]}" for s, e in zip(start_yr, end_yr)],
        index=dt_series.index,
    )


def assign_fy_month_idx(dt_series: pd.Series) -> pd.Series:
    """Maps calendar month to FY month order: Apr=1, May=2, ..., Mar=12."""
    m = pd.to_datetime(dt_series).dt.month
    return ((m - 4) % 12) + 1


def build_fy_scorecard(df: pd.DataFrame, rules: dict) -> pd.DataFrame:
    """Builds side-by-side Indian Financial Year executive metrics (annual totals + monthly run-rates)."""
    if df.empty:
        return pd.DataFrame()
    work = tag_spend_tiers(df, rules)
    work["fy"] = assign_indian_fy(work["date"])
    work["ym"] = work["date"].dt.to_period("M").astype(str)

    rows = []
    for fy in sorted(work["fy"].unique()):
        grp = work[work["fy"] == fy]
        n_mo = max(1, int(grp["ym"].nunique()))
        inc = float(grp[grp["flow_type"] == "Income"]["deposit"].sum())
        liv_df = grp[grp["flow_type"].isin(["Expense", "Refund"]) & (grp["category"] != "Stocks")]
        core_liv = float(liv_df[liv_df["spend_tier"] == "Core Personal"]["net_expense"].sum())
        fam_tr = float(liv_df[liv_df["spend_tier"] == "Family Transfer"]["net_expense"].sum())
        peer_tr = float(liv_df[liv_df["spend_tier"] == "Peer Transfer"]["net_expense"].sum())
        transfers = fam_tr + peer_tr
        tot_liv = core_liv + transfers
        inv = float(grp[grp["flow_type"] == "Investment"]["net_expense"].sum())
        core_sav = inc - core_liv
        all_sav = inc - tot_liv
        cash_surp = all_sav - inv
        rows.append({
            "FY": fy,
            "Label": f"{fy} (YTD · {n_mo}m)" if n_mo < 12 else f"{fy} (12m)",
            "Months": n_mo,
            "Is_YTD": n_mo < 12,
            "Income": inc,
            "Income_Mo": inc / n_mo,
            "Core_Living": core_liv,
            "Core_Mo": core_liv / n_mo,
            "Family_Transfer": fam_tr,
            "Peer_Transfer": peer_tr,
            "Transfers": transfers,
            "Transfers_Mo": transfers / n_mo,
            "Total_Living": tot_liv,
            "Living_Mo": tot_liv / n_mo,
            "Invested": inv,
            "Invested_Mo": inv / n_mo,
            "Core_Savings": core_sav,
            "Core_Sav_Rate": (core_sav / inc * 100.0) if inc > 0 else 0.0,
            "All_Savings": all_sav,
            "All_Sav_Rate": (all_sav / inc * 100.0) if inc > 0 else 0.0,
            "Cash_Surplus": cash_surp,
        })
    return pd.DataFrame(rows)


def build_fy_category_matrix(df: pd.DataFrame, rules: dict, core_only: bool = True, monthly_avg: bool = False) -> pd.DataFrame:
    """Category × FY spending matrix (either annual totals or normalized monthly run-rate), with YoY % delta."""
    if df.empty:
        return pd.DataFrame()
    work = tag_spend_tiers(df, rules)
    work["fy"] = assign_indian_fy(work["date"])
    work["ym"] = work["date"].dt.to_period("M").astype(str)
    months_per_fy = work.groupby("fy")["ym"].nunique().to_dict()

    liv = work[work["flow_type"].isin(["Expense", "Refund"]) & (work["category"] != "Stocks")].copy()
    if core_only:
        liv = liv[liv["spend_tier"] == "Core Personal"]
    if liv.empty:
        return pd.DataFrame()

    piv = liv.pivot_table(index="category", columns="fy", values="net_expense", aggfunc="sum", fill_value=0.0)
    fys = sorted(piv.columns.tolist())
    piv = piv[fys]

    if monthly_avg:
        for fy in fys:
            piv[fy] = piv[fy] / max(1, months_per_fy.get(fy, 1))

    piv["Total"] = piv[fys].sum(axis=1)
    piv = piv.sort_values("Total", ascending=False).drop(columns=["Total"])

    if len(fys) >= 2:
        prev_fy, curr_fy = fys[-2], fys[-1]
        # Always compute YoY on monthly run-rate so YTD FY is compared fairly against full prior FY
        prev_rate = piv[prev_fy] if monthly_avg else (piv[prev_fy] / max(1, months_per_fy.get(prev_fy, 1)))
        curr_rate = piv[curr_fy] if monthly_avg else (piv[curr_fy] / max(1, months_per_fy.get(curr_fy, 1)))
        piv["YoY Pace %"] = np.where(
            prev_rate.abs() > 1.0,
            ((curr_rate - prev_rate) / prev_rate * 100.0).round(1),
            np.nan,
        )
    return piv.reset_index().rename(columns={"category": "Category"})


def build_fy_monthly_overlay(df: pd.DataFrame, rules: dict, metric: str = "Core Personal") -> pd.DataFrame:
    """Builds Apr→Mar monthly trajectory per FY for overlay comparison."""
    if df.empty:
        return pd.DataFrame()
    work = tag_spend_tiers(df, rules)
    work["fy"] = assign_indian_fy(work["date"])
    work["fy_m_idx"] = assign_fy_month_idx(work["date"])
    work["fy_m_name"] = work["fy_m_idx"].apply(lambda i: FY_MONTH_NAMES[int(i) - 1])

    if metric == "Income":
        sub = work[work["flow_type"] == "Income"]
        val_col = "deposit"
    elif metric == "Investments":
        sub = work[work["flow_type"] == "Investment"]
        val_col = "net_expense"
    elif metric == "Total Living":
        sub = work[work["flow_type"].isin(["Expense", "Refund"]) & (work["category"] != "Stocks")]
        val_col = "net_expense"
    else:  # Core Personal
        sub = work[work["spend_tier"] == "Core Personal"]
        val_col = "net_expense"

    if sub.empty:
        return pd.DataFrame()
    grp = sub.groupby(["fy", "fy_m_idx", "fy_m_name"], as_index=False)[val_col].sum()
    grp = grp.rename(columns={val_col: "Amount"}).sort_values(["fy", "fy_m_idx"])
    grp["Cumulative"] = grp.groupby("fy")["Amount"].cumsum()
    return grp


def compute_budget_status(
    df: pd.DataFrame,
    sel_ym: str,
    rules: dict,
    exclude_transfers: bool = True,
) -> tuple[pd.DataFrame, dict]:
    """Computes category-level budget usage, pace, and projections for a selected YYYY-MM month."""
    budgets = dict(rules.get("monthly_budgets", {}))
    budget_cats = [c for c in rules.get("categories", []) if c != "Stocks"]
    for c in budget_cats:
        budgets.setdefault(c, 0.0)

    yr, mo = map(int, sel_ym.split("-"))
    days_in_month = calendar.monthrange(yr, mo)[1]
    today = date.today()

    work = tag_spend_tiers(df, rules)
    mo_df = work[work["date"].dt.to_period("M").astype(str) == sel_ym].copy()
    liv_mo = mo_df[mo_df["flow_type"].isin(["Expense", "Refund"]) & (mo_df["category"] != "Stocks")].copy()
    if exclude_transfers:
        liv_mo = liv_mo[liv_mo["spend_tier"] == "Core Personal"]

    # Determine elapsed days (for partial/active month vs completed month)
    if (yr, mo) == (today.year, today.month):
        days_elapsed = max(1, min(today.day, days_in_month))
        is_partial = days_elapsed < days_in_month
    elif not mo_df.empty and (yr, mo) >= (today.year, today.month):
        days_elapsed = max(1, int(mo_df["date"].dt.day.max()))
        is_partial = days_elapsed < days_in_month
    else:
        days_elapsed = days_in_month
        is_partial = False

    # 3-month trailing avg per category for context
    all_liv = work[work["flow_type"].isin(["Expense", "Refund"]) & (work["category"] != "Stocks")].copy()
    if exclude_transfers:
        all_liv = all_liv[all_liv["spend_tier"] == "Core Personal"]
    all_liv["ym"] = all_liv["date"].dt.to_period("M").astype(str)
    prior_yms = sorted([m for m in all_liv["ym"].unique() if m < sel_ym])[-3:]
    prior_df = all_liv[all_liv["ym"].isin(prior_yms)]
    n_prior = max(1, len(prior_yms))

    spent_by_cat = liv_mo.groupby("category")["net_expense"].sum().to_dict() if not liv_mo.empty else {}
    txns_by_cat = liv_mo.groupby("category")["net_expense"].count().to_dict() if not liv_mo.empty else {}
    avg3_by_cat = (prior_df.groupby("category")["net_expense"].sum() / n_prior).to_dict() if not prior_df.empty else {}

    rows = []
    for cat in budget_cats:
        bgt = float(budgets.get(cat, 0.0))
        sp = max(0.0, float(spent_by_cat.get(cat, 0.0)))
        rem = bgt - sp
        pct = (sp / bgt * 100.0) if bgt > 0 else (100.0 if sp > 0 else 0.0)
        proj = (sp / days_elapsed * days_in_month) if is_partial else sp
        if bgt <= 0:
            status = "No Budget"
        elif pct > 100.0:
            status = "Over Budget"
        elif pct >= 80.0 or (is_partial and proj > bgt * 1.05):
            status = "Watch"
        else:
            status = "On Track"
        rows.append({
            "Category": cat,
            "Budget": bgt,
            "Spent": sp,
            "Remaining": rem,
            "Pct_Used": round(pct, 1),
            "Projected": round(proj, 0),
            "Avg_3M": round(float(avg3_by_cat.get(cat, 0.0)), 0),
            "Txns": int(txns_by_cat.get(cat, 0)),
            "Status": status,
        })

    res_df = pd.DataFrame(rows).sort_values(["Pct_Used", "Spent"], ascending=[False, False]).reset_index(drop=True)
    tot_budget = float(res_df["Budget"].sum())
    tot_spent = float(res_df["Spent"].sum())
    tot_proj = (tot_spent / days_elapsed * days_in_month) if is_partial else tot_spent
    summary = {
        "total_budget": tot_budget,
        "total_spent": tot_spent,
        "remaining": tot_budget - tot_spent,
        "pct_used": (tot_spent / tot_budget * 100.0) if tot_budget > 0 else 0.0,
        "daily_burn": tot_spent / max(1, days_elapsed),
        "daily_allowance": max(0.0, (tot_budget - tot_spent) / max(1, days_in_month - days_elapsed)) if is_partial else 0.0,
        "projected": tot_proj,
        "days_elapsed": days_elapsed,
        "days_in_month": days_in_month,
        "is_partial": is_partial,
        "over_count": int((res_df["Status"] == "Over Budget").sum()),
        "watch_count": int((res_df["Status"] == "Watch").sum()),
    }
    return res_df, summary


def compute_budget_history(df: pd.DataFrame, rules: dict, n_months: int = 6, exclude_transfers: bool = True) -> pd.DataFrame:
    """Computes % of monthly budget used across the last N months for every category."""
    if df.empty:
        return pd.DataFrame()
    budgets = rules.get("monthly_budgets", {})
    budget_cats = [c for c in rules.get("categories", []) if c != "Stocks" and float(budgets.get(c, 0)) > 0]
    if not budget_cats:
        return pd.DataFrame()

    work = tag_spend_tiers(df, rules)
    liv = work[work["flow_type"].isin(["Expense", "Refund"]) & (work["category"] != "Stocks")].copy()
    if exclude_transfers:
        liv = liv[liv["spend_tier"] == "Core Personal"]
    if liv.empty:
        return pd.DataFrame()

    liv["ym"] = liv["date"].dt.to_period("M").astype(str)
    recent_yms = sorted(liv["ym"].unique())[-n_months:]
    sub = liv[liv["ym"].isin(recent_yms)]
    piv = sub.pivot_table(index="category", columns="ym", values="net_expense", aggfunc="sum", fill_value=0.0)
    piv = piv.reindex(budget_cats, fill_value=0.0)
    for m in recent_yms:
        if m not in piv.columns:
            piv[m] = 0.0
    piv = piv[recent_yms]

    pct_df = piv.copy()
    for cat in budget_cats:
        b = float(budgets.get(cat, 0.0))
        pct_df.loc[cat] = (piv.loc[cat] / b * 100.0).round(0) if b > 0 else 0.0
    return pct_df


def infer_ledger_wealth_signals(
    df_all: pd.DataFrame,
    rules: dict,
    statements_dir: str = "statements",
    scan_pdfs: bool = True,
) -> dict:
    """Auto-infers bank cash balance, active FDs, net broker invested capital, and core burn rate from ledger + PDFs."""
    signals = {
        "hdfc_balance": 0.0,
        "hdfc_balance_date": "",
        "fd_total": 0.0,
        "stocks_net_invested": 0.0,
        "avg_core_monthly_burn": 0.0,
        "avg_all_monthly_burn": 0.0,
    }
    if scan_pdfs and os.path.isdir(statements_dir):
        best_dt = ""
        best_bal = 0.0
        for fp in sorted(glob.glob(os.path.join(statements_dir, "*.pdf"))):
            bn = os.path.basename(fp).upper()
            if "CARD" in bn or "CRED" in bn or "SCAPIA" in bn:
                continue
            try:
                with open(fp, "rb") as fh:
                    res = extract_hdfc_closing_balance(fh.read())
                if res and res[0] >= best_dt:
                    best_dt, best_bal = res
            except Exception:
                continue
        if best_dt:
            signals["hdfc_balance"] = round(best_bal, 2)
            signals["hdfc_balance_date"] = best_dt

    if df_all is not None and not df_all.empty:
        fd_dr = float(df_all[df_all["category"] == "FD"]["withdrawal"].sum())
        fd_cr = float(df_all[df_all["category"] == "FD"]["deposit"].sum())
        signals["fd_total"] = max(0.0, round(fd_dr - fd_cr, 2))

        inv_dr = float(df_all[df_all["flow_type"] == "Investment"]["withdrawal"].sum())
        # Broker payouts (excluding REV-UPI reversals which are already zeroed)
        broker_cr_mask = (
            (df_all["deposit"] > 0)
            & (df_all["narration"].astype(str).str.upper().str.replace(" ", "", regex=False).str.contains("NEXTBILLION|GROWW|ICCL", regex=True, na=False))
            & (~df_all["note"].astype(str).str.startswith("Reversed/Failed UPI"))
        )
        inv_cr = float(df_all[broker_cr_mask]["deposit"].sum())
        signals["stocks_net_invested"] = max(0.0, round(inv_dr - inv_cr, 2))

        # Trailing 6-month core personal burn (more representative of current lifestyle than 2024)
        work = tag_spend_tiers(df_all, rules)
        work["ym"] = work["date"].dt.to_period("M").astype(str)
        recent_6 = sorted(work["ym"].unique())[-6:]
        sub6 = work[work["ym"].isin(recent_6)]
        n6 = max(1, len(recent_6))
        core6 = float(sub6[sub6["spend_tier"] == "Core Personal"]["net_expense"].sum())
        all6 = float(sub6[sub6["flow_type"].isin(["Expense", "Refund"]) & (sub6["category"] != "Stocks")]["net_expense"].sum())
        signals["avg_core_monthly_burn"] = round(core6 / n6, 2)
        signals["avg_all_monthly_burn"] = round(all6 / n6, 2)

    return signals


def compute_net_worth_summary(
    holdings_df: pd.DataFrame,
    accounts_df: pd.DataFrame,
    avg_core_burn: float,
) -> dict:
    """Combines portfolio holdings (Groww/CAS) + manual/synced wealth accounts into an institutional Net Worth breakdown."""
    has_live_holdings = holdings_df is not None and not holdings_df.empty
    p_inv = float(holdings_df["invested_value"].sum()) if has_live_holdings else 0.0
    p_cur = float(holdings_df["current_value"].sum()) if has_live_holdings else 0.0
    p_pnl = p_cur - p_inv
    p_pnl_pct = (p_pnl / p_inv * 100.0) if p_inv > 0 else 0.0

    alloc_map: dict[str, float] = {}
    total_assets = 0.0
    total_liabilities = 0.0
    liquid_assets = 0.0

    # Add holdings by asset class
    if has_live_holdings:
        for cls, grp in holdings_df.groupby("asset_class"):
            val = float(grp["current_value"].sum())
            if val > 0:
                alloc_map[cls] = alloc_map.get(cls, 0.0) + val
                total_assets += val
                if "LIQUID" in str(cls).upper() or "DEBT" in str(cls).upper():
                    liquid_assets += val

    # Add balance sheet accounts (skipping auto-ledger cost basis row if live holdings are loaded)
    if accounts_df is not None and not accounts_df.empty:
        for _, r in accounts_df.iterrows():
            val = float(r.get("balance", 0.0) or 0.0)
            if val <= 0:
                continue
            acct_type = str(r.get("account_type", "Asset"))
            cls = str(r.get("asset_class", "Other Assets"))
            is_auto_inv = str(r.get("account_name", "")).startswith("Groww / Stocks (Ledger Cost Basis)")
            if has_live_holdings and is_auto_inv:
                continue
            if acct_type == "Liability":
                total_liabilities += val
            else:
                alloc_map[cls] = alloc_map.get(cls, 0.0) + val
                total_assets += val
                if any(k in cls.upper() for k in ["CASH", "BANK", "FD", "FIXED DEPOSIT", "LIQUID"]):
                    liquid_assets += val

    net_worth = total_assets - total_liabilities
    runway_months = (liquid_assets / avg_core_burn) if avg_core_burn > 100 else 0.0

    alloc_rows = [
        {"Asset Class": k, "Value": v, "Share (%)": round(v / max(1.0, total_assets) * 100.0, 1)}
        for k, v in sorted(alloc_map.items(), key=lambda kv: -kv[1])
    ]
    return {
        "total_assets": total_assets,
        "total_liabilities": total_liabilities,
        "net_worth": net_worth,
        "liquid_assets": liquid_assets,
        "runway_months": runway_months,
        "has_live_holdings": has_live_holdings,
        "portfolio_invested": p_inv,
        "portfolio_current": p_cur,
        "portfolio_pnl": p_pnl,
        "portfolio_pnl_pct": p_pnl_pct,
        "allocation_df": pd.DataFrame(alloc_rows),
    }
