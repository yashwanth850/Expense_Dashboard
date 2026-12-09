import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import pandas as pd

try:
    import certifi
    _SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _SSL_CTX = ssl.create_default_context()

USER_AGENT = "Mozilla/5.0"

# Fast curated ISIN -> Yahoo NSE symbol map (includes user's Groww holdings + major Indian equities/ETFs;
# any unseen ISIN is automatically resolved dynamically via Yahoo Finance search).
ISIN_TO_NSE = {
    "INE418H01029": "ALLCARGO.NS",
    "INE463A01038": "BERGEPAINT.NS",
    "INE465A01025": "BHARATFORG.NS",
    "INE169A01031": "COROMANDEL.NS",
    "INE201P01022": "GRINFRA.NS",
    "INE040A01034": "HDFCBANK.NS",
    "INE009A01021": "INFY.NS",
    "INE154A01025": "ITC.NS",
    "INE758E01017": "JIOFIN.NS",
    "INE987B01026": "NATCOPHARM.NS",
    "INE603J01030": "PIIND.NS",
    "INE318A01026": "PIDILITIND.NS",
    "INE195J01029": "PNCINFRA.NS",
    "INE398R01022": "SYNGENE.NS",
    "INE467B01029": "TCS.NS",
    "INE192A01025": "TATACONSUM.NS",
    "INF277KA1976": "TATAGOLD.NS",
    "INE688A01022": "TCI.NS",
    # Major Nifty / ETFs
    "INE002A01018": "RELIANCE.NS",
    "INE090A01021": "ICICIBANK.NS",
    "INE062A01020": "SBIN.NS",
    "INE018A01030": "LT.NS",
    "INE397D01024": "BHARTIARTL.NS",
    "INE030A01027": "HINDUNILVR.NS",
    "INE238A01034": "AXISBANK.NS",
    "INE237A01028": "KOTAKBANK.NS",
    "INE155A01022": "TATAMOTORS.NS",
    "INE081A01020": "TATASTEEL.NS",
    "INE296A01024": "BAJFINANCE.NS",
    "INE585B01010": "MARUTI.NS",
    "INE044A01036": "SUNPHARMA.NS",
    "INE075A01022": "WIPRO.NS",
    "INE860A01027": "HCLTECH.NS",
    "INF204KB14I2": "NIFTYBEES.NS",
    "INF204KB17I5": "GOLDBEES.NS",
}


def _http_get_text(url: str, timeout: int = 12, retries: int = 2) -> str:
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 429 and attempt < retries:
                time.sleep(0.8 * (attempt + 1))
                # Swap Yahoo host between query1 and query2 on retry
                if "query1.finance.yahoo.com" in url:
                    url = url.replace("query1.finance.yahoo.com", "query2.finance.yahoo.com")
                elif "query2.finance.yahoo.com" in url:
                    url = url.replace("query2.finance.yahoo.com", "query1.finance.yahoo.com")
                continue
            raise
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.4)
                continue
            raise
    raise last_err


def _http_get_json(url: str, timeout: int = 10) -> dict:
    return json.loads(_http_get_text(url, timeout=timeout))


def _norm_scheme(name: str) -> str:
    s = str(name or "").lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    # Remove noise words that differ between Groww and AMFI naming
    noise = {"plan", "option", "regular", "fund", "scheme", "mutual", "direct", "growth"}
    toks = [t for t in s.split() if t and t not in noise]
    return " ".join(toks)


def fetch_amfi_nav_catalog() -> dict:
    """Downloads the official AMFI India daily NAV feed (handles both 6-col and 8-col formats)."""
    text = _http_get_text("https://www.amfiindia.com/spages/NAVAll.txt", timeout=15)
    by_code = {}
    by_isin = {}
    all_schemes = []

    for line in text.splitlines():
        if ";" not in line:
            continue
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 6 or not parts[0].isdigit():
            continue
        code = parts[0]
        isin1 = parts[1]
        isin2 = parts[2]
        sname = parts[3]
        if len(parts) >= 8:
            plan_s, opt_s, nav_s, dt_s = parts[4], parts[5], parts[-2], parts[-1]
        else:
            plan_s, opt_s, nav_s, dt_s = "", "", parts[-2], parts[-1]
        try:
            nav = float(nav_s)
        except ValueError:
            continue
        if nav <= 0:
            continue
        full_desc = f"{sname} {plan_s} {opt_s}".lower()
        is_direct = "direct" in plan_s.lower() or "direct" in sname.lower()
        is_growth = (
            ("growth" in opt_s.lower() or "growth" in sname.lower())
            and "idcw" not in full_desc
            and "dividend" not in full_desc
            and "bonus" not in full_desc
        )
        norm_name = _norm_scheme(sname)
        rec = {
            "code": code,
            "isin": isin1 if isin1 and isin1 != "-" else (isin2 if isin2 and isin2 != "-" else ""),
            "name": sname,
            "norm": norm_name,
            "tokens": set(norm_name.split()),
            "nav": nav,
            "date": dt_s,
            "is_direct": is_direct,
            "is_growth": is_growth,
        }
        by_code[code] = rec
        for isin in (isin1, isin2):
            if isin and isin != "-" and len(isin) == 12:
                by_isin[isin.upper()] = rec
        all_schemes.append(rec)

    return {"by_code": by_code, "by_isin": by_isin, "all": all_schemes}


def match_amfi_scheme(name: str, isin: str, cached_ticker: str, catalog: dict) -> dict | None:
    """Matches a Mutual Fund holding to its official AMFI NAV entry."""
    if not catalog:
        return None
    if cached_ticker and str(cached_ticker).startswith("AMFI:"):
        code = str(cached_ticker).split(":", 1)[1]
        if code in catalog["by_code"]:
            return catalog["by_code"][code]
    if isin and str(isin).upper() in catalog["by_isin"]:
        return catalog["by_isin"][str(isin).upper()]

    want_direct = "direct" in str(name).lower()
    want_growth = "growth" in str(name).lower() and "idcw" not in str(name).lower()
    norm_q = _norm_scheme(name)
    q_toks = set(norm_q.split())
    if not q_toks:
        return None
    first_tok = norm_q.split()[0]

    best_rec = None
    best_score = 0.0
    for rec in catalog["all"]:
        if want_direct and not rec["is_direct"]:
            continue
        if want_growth and not rec["is_growth"]:
            continue
        if rec["norm"] == norm_q:
            return rec
        if first_tok not in rec["tokens"]:
            continue
        inter = len(q_toks & rec["tokens"])
        union = len(q_toks | rec["tokens"])
        # Favor high recall of query tokens AND tight Jaccard similarity
        score = (inter / len(q_toks)) * 0.65 + (inter / max(1, union)) * 0.35
        if score > best_score:
            best_score = score
            best_rec = rec

    return best_rec if best_score >= 0.72 else None


def resolve_nse_symbol(name: str, isin: str, cached_ticker: str = "") -> str:
    """Resolves an Indian stock/ETF to its Yahoo Finance .NS/.BO ticker symbol."""
    if cached_ticker and (cached_ticker.endswith(".NS") or cached_ticker.endswith(".BO")):
        return cached_ticker
    isin_u = str(isin or "").strip().upper()
    if isin_u in ISIN_TO_NSE:
        return ISIN_TO_NSE[isin_u]

    # Dynamic lookup via Yahoo Finance search (by ISIN first, then by company name)
    queries = [q for q in [isin_u, re.sub(r"\b(LTD|LIMITED|INDIA|I)\b", "", str(name or ""), flags=re.I).strip()] if q]
    for q in queries:
        try:
            url = f"https://query1.finance.yahoo.com/v1/finance/search?q={urllib.parse.quote(q)}&quotesCount=6&newsCount=0"
            data = _http_get_json(url, timeout=8)
            quotes = data.get("quotes", [])
            # Prefer NSE (.NS), fallback BSE (.BO)
            for suffix in (".NS", ".BO"):
                for item in quotes:
                    sym = str(item.get("symbol", ""))
                    if sym.endswith(suffix):
                        return sym
        except Exception:
            continue
    return ""


def fetch_yahoo_quote(symbol: str, host_idx: int = 0) -> dict | None:
    """Fetches live/latest price + previous close from Yahoo Finance v8 chart API (free, no key)."""
    if not symbol:
        return None
    host = "query2.finance.yahoo.com" if host_idx % 2 == 1 else "query1.finance.yahoo.com"
    try:
        url = f"https://{host}/v8/finance/chart/{urllib.parse.quote(symbol)}?interval=1d&range=5d"
        data = _http_get_json(url, timeout=10)
        res = (data.get("chart") or {}).get("result") or []
        if not res:
            return None
        meta = res[0].get("meta", {})
        price = meta.get("regularMarketPrice")
        prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")

        # Refine previous close from daily closes when available
        closes = [
            c for c in (((res[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or [])
            if c is not None and c > 0
        ]
        if price is None and closes:
            price = closes[-1]
        if len(closes) >= 2:
            # If market is closed and regularMarketPrice == closes[-1], prev close is closes[-2]
            if price is not None and abs(float(price) - float(closes[-1])) < 0.02:
                prev_close = closes[-2]
            else:
                prev_close = closes[-1]

        if price is None or float(price) <= 0:
            return None
        price = float(price)
        prev_close = float(prev_close) if prev_close and float(prev_close) > 0 else price
        day_chg_pct = ((price - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
        mkt_ts = meta.get("regularMarketTime")
        dt_str = datetime.fromtimestamp(mkt_ts).strftime("%Y-%m-%d %H:%M") if mkt_ts else datetime.now().strftime("%Y-%m-%d %H:%M")
        return {
            "price": round(price, 2),
            "prev_close": round(prev_close, 2),
            "day_change_pct": round(day_chg_pct, 2),
            "price_date": dt_str,
            "symbol": symbol,
        }
    except Exception:
        return None


def _is_mutual_fund_row(r: pd.Series) -> bool:
    cls = str(r.get("asset_class", "")).upper()
    brk = str(r.get("broker", "")).upper()
    folio = str(r.get("folio_no", "")).strip()
    return ("MUTUAL" in cls or "DEBT / LIQUID MF" in cls or "MUTUAL FUNDS" in brk or bool(folio))


def refresh_holdings_live_prices(holdings_df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """
    Refreshes live NSE/BSE prices (Yahoo Finance) and official daily MF NAVs (AMFI India)
    for all holdings in `holdings_df`. Returns (updated_df, stats_dict).
    """
    if holdings_df is None or holdings_df.empty:
        return holdings_df, {"updated": 0, "total": 0, "failed": [], "day_change_inr": 0.0, "timestamp": ""}

    out = holdings_df.copy()
    now_str = datetime.now().strftime("%d %b %Y, %I:%M %p")
    mf_indices = [idx for idx, r in out.iterrows() if _is_mutual_fund_row(r)]
    eq_indices = [idx for idx, r in out.iterrows() if idx not in mf_indices]

    updated = 0
    failed = []
    total_day_chg_inr = 0.0

    # 1. Refresh Mutual Funds via AMFI India NAVAll.txt
    if mf_indices:
        amfi_catalog = None
        try:
            amfi_catalog = fetch_amfi_nav_catalog()
        except Exception:
            amfi_catalog = None

        for idx in mf_indices:
            r = out.loc[idx]
            rec = match_amfi_scheme(r["asset_name"], r.get("isin", ""), r.get("ticker", ""), amfi_catalog)
            if rec and rec["nav"] > 0:
                nav = float(rec["nav"])
                qty = float(r["quantity"] or 0.0)
                inv = float(r["invested_value"] or 0.0)
                prev_ltp = float(r.get("ltp", 0.0) or 0.0)
                # Guard against accidental bad match (>5x deviation from known NAV)
                if prev_ltp > 0 and not (0.25 * prev_ltp <= nav <= 4.0 * prev_ltp):
                    failed.append(str(r["asset_name"]))
                    continue
                cur = round(qty * nav, 2) if qty > 0 else float(r["current_value"])
                pnl = round(cur - inv, 2)
                pnl_pct = round((pnl / inv * 100.0), 2) if inv > 0 else 0.0
                out.at[idx, "ltp"] = round(nav, 4)
                out.at[idx, "current_value"] = cur
                out.at[idx, "unrealized_pnl"] = pnl
                out.at[idx, "pnl_pct"] = pnl_pct
                out.at[idx, "ticker"] = f"AMFI:{rec['code']}"
                if not str(r.get("isin", "")).strip() and rec.get("isin"):
                    out.at[idx, "isin"] = rec["isin"]
                out.at[idx, "price_updated_at"] = f"AMFI {rec['date']}"
                updated += 1
            else:
                failed.append(str(r["asset_name"]))

    # 2. Refresh Equities & ETFs in parallel via Yahoo Finance NSE
    if eq_indices:
        sym_map = {}
        for idx in eq_indices:
            r = out.loc[idx]
            sym = resolve_nse_symbol(r["asset_name"], r.get("isin", ""), r.get("ticker", ""))
            sym_map[idx] = sym

        unique_syms = sorted({s for s in sym_map.values() if s})
        quotes_by_sym = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = {}
            for i_s, s in enumerate(unique_syms):
                futs[pool.submit(fetch_yahoo_quote, s, i_s)] = s
                time.sleep(0.08)
            for fut in as_completed(futs):
                s = futs[fut]
                try:
                    q = fut.result()
                    if q:
                        quotes_by_sym[s] = q
                except Exception:
                    pass

        for idx in eq_indices:
            r = out.loc[idx]
            sym = sym_map.get(idx, "")
            q = quotes_by_sym.get(sym)
            if not q:
                failed.append(str(r["asset_name"]))
                continue
            price = float(q["price"])
            prev_ltp = float(r.get("ltp", 0.0) or 0.0)
            if prev_ltp > 0 and not (0.20 * prev_ltp <= price <= 5.0 * prev_ltp):
                failed.append(str(r["asset_name"]))
                continue
            qty = float(r["quantity"] or 0.0)
            inv = float(r["invested_value"] or 0.0)
            cur = round(qty * price, 2) if qty > 0 else float(r["current_value"])
            pnl = round(cur - inv, 2)
            pnl_pct = round((pnl / inv * 100.0), 2) if inv > 0 else 0.0
            day_inr = (price - float(q["prev_close"])) * qty
            total_day_chg_inr += day_inr

            out.at[idx, "ltp"] = round(price, 2)
            out.at[idx, "current_value"] = cur
            out.at[idx, "unrealized_pnl"] = pnl
            out.at[idx, "pnl_pct"] = pnl_pct
            out.at[idx, "day_change_pct"] = float(q["day_change_pct"])
            out.at[idx, "ticker"] = sym
            out.at[idx, "price_updated_at"] = f"NSE {now_str}"
            updated += 1

    return out, {
        "updated": updated,
        "total": len(out),
        "failed": failed,
        "day_change_inr": round(total_day_chg_inr, 2),
        "timestamp": now_str,
    }
