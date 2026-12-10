import html
import streamlit as st

THEME_VERSION = 3

# ---------- CURATED FINTECH COLOR SYSTEM ----------
CHART_PALETTE = [
    "#6366F1",  # Indigo
    "#10B981",  # Emerald
    "#38BDF8",  # Sky
    "#F59E0B",  # Amber
    "#F43F5E",  # Coral Rose
    "#A78BFA",  # Soft Violet
    "#14B8A6",  # Teal
    "#FB923C",  # Warm Orange
    "#EC4899",  # Magenta
    "#60A5FA",  # Steel Blue
    "#84CC16",  # Lime
    "#94A3B8",  # Slate
]

CATEGORY_COLORS = {
    "Tour": "#38BDF8",
    "rent": "#6366F1",
    "Food": "#F59E0B",
    "Groceries": "#10B981",
    "clothes": "#EC4899",
    "Services": "#A78BFA",
    "Travel/Petrol": "#14B8A6",
    "Flights": "#0EA5E9",
    "Stocks": "#818CF8",
    "Other": "#64748B",
    "Other · CC Bill > ₹10k (Electronics/Major)": "#F43F5E",
    "Other · Peer / Person Transfer": "#FB923C",
    "Other · Family Transfer": "#C084FC",
    "Other · Tax / Govt": "#EF4444",
    "Other · Online Shopping / Books": "#60A5FA",
    "Other · Card Cashback / Refund": "#34D399",
    "Card Cashback / Refund": "#34D399",
    "Other · Medical / Health": "#2DD4BF",
    "Other · Misc Merchant / Other": "#64748B",
    "CC Bill > ₹10k (Electronics/Major)": "#F43F5E",
    "Peer / Person Transfer": "#FB923C",
    "Family Transfer": "#C084FC",
    "Tax / Govt": "#EF4444",
    "Online Shopping / Books": "#60A5FA",
    "Medical / Health": "#2DD4BF",
    "Misc Merchant / Other": "#64748B",
    "Investments (Stocks/MF)": "#6366F1",
    "Cash Surplus": "#10B981",
    "Total Income": "#10B981",
    "Total Outflow": "#F43F5E",
    "Family & Peer Transfers": "#C084FC",
    "Core Personal": "#F43F5E",
    "Indian Equities": "#6366F1",
    "Mutual Funds": "#818CF8",
    "ETFs": "#38BDF8",
    "Fixed Deposits": "#10B981",
    "Debt / Liquid MF": "#14B8A6",
    "Cash & Bank": "#34D399",
    "EPF / Retirement": "#F59E0B",
    "RSUs / Global Equity": "#A78BFA",
    "Gold / Commodities": "#FBBF24",
    "Other Assets": "#64748B",
}

ACCENT_HEX = {
    "emerald": "#10B981",
    "rose": "#F43F5E",
    "indigo": "#6366F1",
    "sky": "#38BDF8",
    "amber": "#F59E0B",
    "slate": "#64748B",
}


def hex_to_rgba(hex_color: str, alpha: float = 0.30) -> str:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return f"rgba(99, 102, 241, {alpha})"
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"rgba({r}, {g}, {b}, {alpha})"


def fmt_inr(val: float, decimals: int = 0, signed: bool = False) -> str:
    """Formats numbers in authentic Indian comma grouping (e.g. ₹2,08,437 or ₹12,49,540.50)."""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return "₹0"
    neg = num < 0
    num = abs(num)
    fixed = f"{num:.{decimals}f}"
    int_part, *dec_part = fixed.split(".")
    if len(int_part) > 3:
        last3 = int_part[-3:]
        rest = int_part[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        int_fmt = ",".join(reversed(groups)) + "," + last3
    else:
        int_fmt = int_part
    body = f"{int_fmt}.{dec_part[0]}" if dec_part else int_fmt
    if neg:
        return f"-₹{body}"
    if signed and num > 0:
        return f"+₹{body}"
    return f"₹{body}"


def inject_premium_theme():
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@500;600;700&display=swap');

        :root {
            --bg-canvas: #0B0F17;
            --bg-surface: #111827;
            --bg-elevated: #161F31;
            --border-subtle: rgba(148, 163, 184, 0.14);
            --border-strong: rgba(148, 163, 184, 0.24);
            --ink-primary: #F8FAFC;
            --ink-secondary: #94A3B8;
            --ink-muted: #64748B;
            --accent: #6366F1;
            --emerald: #10B981;
            --rose: #F43F5E;
            --amber: #F59E0B;
            --sky: #38BDF8;
        }

        html, body, [class*="css"] {
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, "SF Pro Display", "Segoe UI", sans-serif !important;
            color: var(--ink-primary);
        }

        /* Clean up default Streamlit chrome & spacing */
        #MainMenu { visibility: hidden; }
        footer { visibility: hidden; }
        header[data-testid="stHeader"] {
            background: rgba(11, 15, 23, 0.75) !important;
            backdrop-filter: blur(12px);
            border-bottom: 1px solid var(--border-subtle);
        }
        .block-container,
        div[data-testid="stMainBlockContainer"] {
            padding-top: 2.0rem !important;
            padding-bottom: 3rem !important;
            padding-left: 2.2rem !important;
            padding-right: 2.2rem !important;
            max-width: 100% !important;
            width: 100% !important;
        }

        /* Sidebar refinement */
        section[data-testid="stSidebar"] {
            background: #0E1420 !important;
            border-right: 1px solid var(--border-subtle) !important;
        }
        section[data-testid="stSidebar"] .block-container {
            padding-top: 1.5rem !important;
            padding-left: 1.25rem !important;
            padding-right: 1.25rem !important;
        }
        .sb-brand {
            padding-bottom: 14px;
            margin-bottom: 14px;
            border-bottom: 1px solid var(--border-subtle);
        }
        .sb-eyebrow {
            font-size: 10px;
            font-weight: 700;
            letter-spacing: 0.14em;
            text-transform: uppercase;
            color: #818CF8;
            margin-bottom: 4px;
        }
        .sb-title {
            font-size: 18px;
            font-weight: 700;
            color: var(--ink-primary);
            letter-spacing: -0.02em;
            line-height: 1.2;
        }
        .sb-sub {
            font-size: 12px;
            color: var(--ink-muted);
            margin-top: 4px;
        }
        .sb-stats-pill {
            display: flex;
            justify-content: space-between;
            background: rgba(99, 102, 241, 0.08);
            border: 1px solid rgba(99, 102, 241, 0.22);
            border-radius: 10px;
            padding: 10px 12px;
            margin: 10px 0 18px 0;
        }
        .sb-stat-item {
            display: flex;
            flex-direction: column;
        }
        .sb-stat-val {
            font-family: 'JetBrains Mono', monospace;
            font-size: 14px;
            font-weight: 600;
            color: var(--ink-primary);
        }
        .sb-stat-lbl {
            font-size: 10px;
            text-transform: uppercase;
            letter-spacing: 0.08em;
            color: var(--ink-secondary);
        }

        /* Executive Masthead */
        .masthead {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            justify-content: space-between;
            gap: 16px;
            padding: 6px 0 18px 0;
            margin-bottom: 12px;
            border-bottom: 1px solid var(--border-subtle);
        }
        .masthead-eyebrow {
            font-size: 11px;
            font-weight: 600;
            letter-spacing: 0.14em;
            text-transform: uppercase;
            color: #818CF8;
            margin-bottom: 4px;
        }
        .masthead-title {
            font-size: 26px;
            font-weight: 700;
            letter-spacing: -0.025em;
            color: var(--ink-primary);
            margin: 0;
            line-height: 1.15;
        }
        .masthead-pills {
            display: flex;
            flex-wrap: wrap;
            gap: 8px;
            align-items: center;
        }
        .status-pill {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 6px 12px;
            border-radius: 999px;
            font-size: 12px;
            font-weight: 500;
            background: var(--bg-surface);
            border: 1px solid var(--border-subtle);
            color: var(--ink-secondary);
            font-variant-numeric: tabular-nums;
        }
        .status-pill.balanced {
            background: rgba(16, 185, 129, 0.10);
            border-color: rgba(16, 185, 129, 0.30);
            color: #34D399;
        }
        .status-dot {
            width: 7px;
            height: 7px;
            border-radius: 50%;
            background: #10B981;
            box-shadow: 0 0 8px rgba(16, 185, 129, 0.8);
        }

        /* Segmented Navigation Tabs */
        div[data-testid="stTabs"] [data-baseweb="tab-list"] {
            gap: 6px;
            background: var(--bg-surface);
            padding: 5px;
            border-radius: 12px;
            border: 1px solid var(--border-subtle);
            margin-bottom: 1.25rem;
        }
        div[data-testid="stTabs"] button[data-baseweb="tab"] {
            border-radius: 8px !important;
            padding: 8px 18px !important;
            font-size: 13px !important;
            font-weight: 600 !important;
            color: var(--ink-secondary) !important;
            background: transparent !important;
            border: none !important;
            transition: all 0.15s ease;
        }
        div[data-testid="stTabs"] button[data-baseweb="tab"]:hover {
            color: var(--ink-primary) !important;
            background: rgba(148, 163, 184, 0.08) !important;
        }
        div[data-testid="stTabs"] button[data-baseweb="tab"][aria-selected="true"] {
            background: linear-gradient(135deg, rgba(99, 102, 241, 0.24), rgba(99, 102, 241, 0.12)) !important;
            color: #EEF2FF !important;
            box-shadow: inset 0 0 0 1px rgba(99, 102, 241, 0.45);
        }
        div[data-testid="stTabs"] [data-baseweb="tab-highlight"] {
            display: none !important;
        }
        div[data-testid="stTabs"] [data-baseweb="tab-border"] {
            display: none !important;
        }

        /* Bespoke KPI Cards */
        .kpi-card {
            position: relative;
            background: linear-gradient(180deg, #131B2C 0%, #101726 100%);
            border: 1px solid var(--border-subtle);
            border-radius: 14px;
            padding: 18px 18px 16px 18px;
            overflow: hidden;
            transition: border-color 0.2s ease, transform 0.2s ease;
            min-height: 124px;
            display: flex;
            flex-direction: column;
            justify-content: space-between;
        }
        .kpi-card:hover {
            border-color: var(--border-strong);
            transform: translateY(-1px);
        }
        .kpi-card.clickable {
            cursor: pointer;
        }
        .kpi-card.active {
            border-color: var(--card-accent, #6366F1) !important;
            background: linear-gradient(180deg, #182238 0%, #111827 100%) !important;
            box-shadow: 0 0 0 1px rgba(99, 102, 241, 0.25), 0 12px 28px rgba(0, 0, 0, 0.36);
        }
        .kpi-header-row {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            margin-bottom: 8px;
        }
        .kpi-hint {
            font-size: 10.5px;
            font-weight: 600;
            letter-spacing: 0.03em;
            color: var(--ink-muted);
            opacity: 0.72;
            transition: color 0.15s ease, opacity 0.15s ease;
            white-space: nowrap;
        }
        .kpi-card.active .kpi-hint {
            color: var(--card-accent, #818CF8);
            opacity: 1;
        }

        /* Full-card invisible click overlay for Streamlit 1.39+ keyed containers */
        div[class*="st-key-kpiwrap_"] {
            position: relative !important;
            gap: 0 !important;
        }
        div[class*="st-key-kpiwrap_"] > div[data-testid="stElementContainer"]:has(button) {
            position: absolute !important;
            inset: 0 !important;
            width: 100% !important;
            height: 100% !important;
            z-index: 10 !important;
            margin: 0 !important;
            padding: 0 !important;
        }
        div[class*="st-key-kpiwrap_"] div[data-testid="stButton"],
        div[class*="st-key-kpiwrap_"] div[data-testid="stButton"] > button {
            width: 100% !important;
            height: 100% !important;
            min-height: 100% !important;
            opacity: 0 !important;
            background: transparent !important;
            border: none !important;
            box-shadow: none !important;
            cursor: pointer !important;
            padding: 0 !important;
            margin: 0 !important;
            transform: none !important;
        }
        div[class*="st-key-kpiwrap_"]:hover .kpi-card {
            border-color: var(--card-accent, rgba(129, 140, 248, 0.65));
            transform: translateY(-2px);
            box-shadow: 0 10px 26px rgba(0, 0, 0, 0.34);
        }
        div[class*="st-key-kpiwrap_"]:hover .kpi-hint {
            color: var(--card-accent, #A5B4FC);
            opacity: 1;
        }

        /* Drill-Down Inspection Drawer */
        div[class*="st-key-drillpanel_"] {
            background: linear-gradient(180deg, #121A2C 0%, #0D1321 100%) !important;
            border: 1px solid rgba(99, 102, 241, 0.34) !important;
            border-radius: 16px !important;
            padding: 18px 20px 16px 20px !important;
            margin-top: 14px !important;
            margin-bottom: 10px !important;
            box-shadow: 0 16px 36px rgba(0, 0, 0, 0.35);
        }
        .drill-eyebrow {
            font-size: 10px;
            font-weight: 700;
            letter-spacing: 0.14em;
            text-transform: uppercase;
            color: #818CF8;
            margin-bottom: 3px;
        }
        .drill-title {
            font-size: 17px;
            font-weight: 700;
            color: var(--ink-primary);
            letter-spacing: -0.02em;
            line-height: 1.2;
        }
        .drill-sub {
            font-size: 12.5px;
            color: var(--ink-secondary);
            margin-top: 3px;
        }
        .kpi-accent-bar {
            position: absolute;
            top: 0;
            left: 0;
            right: 0;
            height: 3px;
        }
        .kpi-label {
            font-size: 11px;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.09em;
            color: var(--ink-secondary);
            margin-bottom: 8px;
        }
        .kpi-value {
            font-family: 'JetBrains Mono', monospace;
            font-size: 24px;
            font-weight: 700;
            letter-spacing: -0.03em;
            color: var(--ink-primary);
            font-variant-numeric: tabular-nums;
            line-height: 1.15;
            margin-bottom: 10px;
        }
        .kpi-badge {
            display: inline-flex;
            align-items: center;
            width: fit-content;
            padding: 3px 9px;
            border-radius: 6px;
            font-size: 11.5px;
            font-weight: 500;
            font-variant-numeric: tabular-nums;
        }
        .kpi-badge.good {
            background: rgba(16, 185, 129, 0.12);
            color: #34D399;
            border: 1px solid rgba(16, 185, 129, 0.22);
        }
        .kpi-badge.bad {
            background: rgba(244, 63, 94, 0.12);
            color: #FB7185;
            border: 1px solid rgba(244, 63, 94, 0.22);
        }
        .kpi-badge.accent {
            background: rgba(99, 102, 241, 0.14);
            color: #A5B4FC;
            border: 1px solid rgba(99, 102, 241, 0.25);
        }
        .kpi-badge.neutral {
            background: rgba(148, 163, 184, 0.10);
            color: #94A3B8;
            border: 1px solid rgba(148, 163, 184, 0.18);
        }

        /* Section Headers */
        .sec-hdr {
            margin: 6px 0 12px 0;
        }
        .sec-title {
            font-size: 16px;
            font-weight: 650;
            letter-spacing: -0.015em;
            color: var(--ink-primary);
            margin: 0;
        }
        .sec-sub {
            font-size: 12.5px;
            color: var(--ink-secondary);
            margin-top: 3px;
        }

        /* Elevated Chart & Table Containers */
        div[data-testid="stPlotlyChart"] {
            background: linear-gradient(180deg, #111827 0%, #0F1624 100%);
            border: 1px solid var(--border-subtle);
            border-radius: 14px;
            padding: 10px 10px 4px 10px;
        }
        div[data-testid="stDataFrame"], div[data-testid="stDataEditor"] {
            border: 1px solid var(--border-subtle) !important;
            border-radius: 12px !important;
            overflow: hidden;
        }

        /* Expanders */
        div[data-testid="stExpander"] {
            background: var(--bg-surface) !important;
            border: 1px solid var(--border-subtle) !important;
            border-radius: 12px !important;
        }
        div[data-testid="stExpander"] summary {
            font-weight: 600 !important;
            font-size: 13.5px !important;
            color: var(--ink-primary) !important;
        }

        /* File Uploader Dropzone */
        section[data-testid="stFileUploaderDropzone"] {
            background: linear-gradient(180deg, rgba(99, 102, 241, 0.06), rgba(17, 24, 39, 0.6)) !important;
            border: 1.5px dashed rgba(99, 102, 241, 0.42) !important;
            border-radius: 14px !important;
            padding: 1.25rem !important;
        }
        section[data-testid="stFileUploaderDropzone"]:hover {
            border-color: rgba(129, 140, 248, 0.8) !important;
        }

        /* Buttons */
        .stButton > button, .stDownloadButton > button {
            border-radius: 10px !important;
            font-weight: 600 !important;
            font-size: 13px !important;
            padding: 0.5rem 1rem !important;
            border: 1px solid var(--border-strong) !important;
            transition: all 0.15s ease !important;
        }
        .stButton > button[kind="primary"] {
            background: linear-gradient(135deg, #6366F1 0%, #4F46E5 100%) !important;
            border: 1px solid rgba(165, 180, 252, 0.35) !important;
            color: #FFFFFF !important;
            box-shadow: 0 4px 14px rgba(79, 70, 229, 0.32);
        }
        .stButton > button[kind="primary"]:hover {
            box-shadow: 0 6px 20px rgba(79, 70, 229, 0.48);
            transform: translateY(-1px);
        }

        /* Subtle Horizontal Divider */
        hr {
            border: none !important;
            border-top: 1px solid var(--border-subtle) !important;
            margin: 1.4rem 0 !important;
        }

        /* Metric fallback polish (for secondary compact metrics) */
        div[data-testid="stMetric"] {
            background: var(--bg-surface);
            border: 1px solid var(--border-subtle);
            border-radius: 12px;
            padding: 12px 14px;
        }
        div[data-testid="stMetricValue"] {
            font-family: 'JetBrains Mono', monospace !important;
            font-size: 20px !important;
        }

        /* Budget Progress Card */
        .budget-row {
            background: linear-gradient(180deg, #121A2A 0%, #0F1624 100%);
            border: 1px solid var(--border-subtle);
            border-radius: 12px;
            padding: 13px 16px;
            margin-bottom: 10px;
            transition: border-color 0.15s ease;
        }
        .budget-row:hover {
            border-color: var(--border-strong);
        }
        .budget-top {
            display: flex;
            justify-content: space-between;
            align-items: baseline;
            gap: 12px;
            margin-bottom: 8px;
        }
        .budget-cat {
            font-size: 13.5px;
            font-weight: 600;
            color: var(--ink-primary);
            display: inline-flex;
            align-items: center;
            gap: 8px;
        }
        .budget-dot {
            width: 8px;
            height: 8px;
            border-radius: 50%;
            display: inline-block;
        }
        .budget-nums {
            font-family: 'JetBrains Mono', monospace;
            font-size: 12.5px;
            color: var(--ink-secondary);
            font-variant-numeric: tabular-nums;
        }
        .budget-nums strong {
            color: var(--ink-primary);
            font-weight: 600;
        }
        .budget-track {
            width: 100%;
            height: 7px;
            background: rgba(148, 163, 184, 0.12);
            border-radius: 999px;
            overflow: hidden;
            margin-bottom: 7px;
        }
        .budget-fill {
            height: 100%;
            border-radius: 999px;
            transition: width 0.3s ease;
        }
        .budget-foot {
            display: flex;
            justify-content: space-between;
            align-items: center;
            font-size: 11.5px;
            color: var(--ink-muted);
        }

        /* Compact Metric Strip */
        .metric-strip {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
            gap: 10px;
            margin: 12px 0 16px 0;
        }
        .strip-item {
            background: rgba(17, 24, 39, 0.85);
            border: 1px solid var(--border-subtle);
            border-radius: 10px;
            padding: 10px 14px;
            display: flex;
            flex-direction: column;
            gap: 3px;
        }
        .strip-lbl {
            font-size: 10.5px;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.08em;
            color: var(--ink-muted);
        }
        .strip-val {
            font-family: 'JetBrains Mono', monospace;
            font-size: 15px;
            font-weight: 600;
            color: var(--ink-primary);
            font-variant-numeric: tabular-nums;
        }
        .strip-sub {
            font-size: 11px;
            color: var(--ink-secondary);
        }

        /* Refined Dark-Glass Callout Banner */
        .fx-callout {
            display: flex;
            flex-direction: column;
            gap: 3px;
            padding: 12px 16px;
            border-radius: 12px;
            margin: 10px 0 14px 0;
            border: 1px solid rgba(99, 102, 241, 0.28);
            background: linear-gradient(135deg, rgba(99, 102, 241, 0.10), rgba(17, 24, 39, 0.85));
        }
        .fx-callout.good {
            border-color: rgba(16, 185, 129, 0.30);
            background: linear-gradient(135deg, rgba(16, 185, 129, 0.10), rgba(17, 24, 39, 0.85));
        }
        .fx-callout.warn {
            border-color: rgba(245, 158, 11, 0.32);
            background: linear-gradient(135deg, rgba(245, 158, 11, 0.10), rgba(17, 24, 39, 0.85));
        }
        .fx-callout-title {
            font-size: 12.5px;
            font-weight: 650;
            color: var(--ink-primary);
            letter-spacing: -0.01em;
        }
        .fx-callout-body {
            font-size: 12px;
            color: var(--ink-secondary);
            line-height: 1.45;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_sidebar_brand(n_uploads: int, n_txns: int):
    st.sidebar.markdown(
        f"""
        <div class="sb-brand">
            <div class="sb-eyebrow">Wealth Ledger</div>
            <div class="sb-title">Expense Intelligence</div>
            <div class="sb-sub">Private · Local · Reconciled</div>
        </div>
        <div class="sb-stats-pill">
            <div class="sb-stat-item">
                <span class="sb-stat-val">{n_uploads}</span>
                <span class="sb-stat-lbl">Statements</span>
            </div>
            <div class="sb-stat-item" style="text-align:right;">
                <span class="sb-stat-val">{n_txns:,}</span>
                <span class="sb-stat-lbl">Transactions</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_masthead(n_uploads: int, n_txns: int, date_span: str, is_balanced: bool = True):
    bal_pill = (
        '<span class="status-pill balanced"><span class="status-dot"></span>Ledger Balanced</span>'
        if is_balanced and n_txns > 0
        else '<span class="status-pill">Awaiting Statements</span>'
    )
    span_pill = f'<span class="status-pill">{html.escape(date_span)}</span>' if date_span else ""
    st.markdown(
        f"""
        <div class="masthead">
            <div>
                <div class="masthead-eyebrow">Personal Finance Intelligence</div>
                <h1 class="masthead-title">Wealth & Cash-Flow Ledger</h1>
            </div>
            <div class="masthead-pills">
                {bal_pill}
                {span_pill}
                <span class="status-pill">{n_uploads} Files · {n_txns:,} Txns</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_kpi_card(
    label: str,
    value: str,
    badge_text: str = "",
    badge_tone: str = "neutral",
    accent: str = "indigo",
    tooltip: str = "",
    click_key: str = None,
    active: bool = False,
) -> bool:
    """Renders an elevated KPI card. When `click_key` is provided, the entire card is clickable and returns True on click."""
    bar_color = ACCENT_HEX.get(accent, "#6366F1")
    title_attr = f' title="{html.escape(tooltip)}"' if tooltip else ""
    badge_html = (
        f'<div class="kpi-badge {html.escape(badge_tone)}">{html.escape(badge_text)}</div>'
        if badge_text
        else '<div style="height: 22px;"></div>'
    )
    extra_cls = (" clickable" if click_key else "") + (" active" if active else "")
    hint_html = (
        '<span class="kpi-hint">Viewing ↓</span>'
        if active
        else ('<span class="kpi-hint">Details ↗</span>' if click_key else "")
    )
    card_html = f"""
        <div class="kpi-card{extra_cls}" style="--card-accent: {bar_color};"{title_attr}>
            <div class="kpi-accent-bar" style="background: {bar_color};"></div>
            <div>
                <div class="kpi-header-row">
                    <div class="kpi-label" style="margin-bottom:0;">{html.escape(label)}</div>
                    {hint_html}
                </div>
                <div class="kpi-value">{html.escape(value)}</div>
            </div>
            {badge_html}
        </div>
    """
    if click_key:
        with st.container(key=f"kpiwrap_{click_key}"):
            st.markdown(card_html, unsafe_allow_html=True)
            clicked = st.button(label, key=f"kpibtn_{click_key}", width="stretch")
        return clicked
    st.markdown(card_html, unsafe_allow_html=True)
    return False


def render_clickable_kpi_card(
    state_key: str,
    card_id: str,
    label: str,
    value: str,
    badge_text: str = "",
    badge_tone: str = "neutral",
    accent: str = "indigo",
    tooltip: str = "",
    key_prefix: str = "",
):
    """Stateful clickable KPI card: toggles `st.session_state[state_key]` between `card_id` and None on click."""
    is_active = st.session_state.get(state_key) == card_id
    safe_key = f"{key_prefix}_{card_id}" if key_prefix else f"{state_key}_{card_id}"
    clicked = render_kpi_card(
        label=label,
        value=value,
        badge_text=badge_text,
        badge_tone=badge_tone,
        accent=accent,
        tooltip=tooltip,
        click_key=safe_key,
        active=is_active,
    )
    if clicked:
        st.session_state[state_key] = None if is_active else card_id
        st.rerun()


def render_section_header(title: str, subtitle: str = ""):
    sub_html = f'<div class="sec-sub">{html.escape(subtitle)}</div>' if subtitle else ""
    st.markdown(
        f"""
        <div class="sec-hdr">
            <div class="sec-title">{html.escape(title)}</div>
            {sub_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_budget_bar(category: str, spent: float, budget: float, pct_used: float, status: str, meta_text: str = ""):
    dot_col = CATEGORY_COLORS.get(category, "#6366F1")
    if status == "Over Budget":
        bar_col = "linear-gradient(90deg, #F43F5E, #FB7185)"
        tone = "bad"
    elif status == "Watch":
        bar_col = "linear-gradient(90deg, #F59E0B, #FBBF24)"
        tone = "neutral"
    elif status == "No Budget":
        bar_col = "#64748B"
        tone = "neutral"
    else:
        bar_col = "linear-gradient(90deg, #10B981, #34D399)"
        tone = "good"
    width_pct = min(100.0, max(0.0, float(pct_used)))
    rem = budget - spent
    rem_txt = f"{fmt_inr(rem)} left" if rem >= 0 else f"{fmt_inr(abs(rem))} over"
    st.markdown(
        f"""
        <div class="budget-row">
            <div class="budget-top">
                <span class="budget-cat"><span class="budget-dot" style="background:{dot_col};"></span>{html.escape(category)}</span>
                <span class="budget-nums"><strong>{html.escape(fmt_inr(spent))}</strong> / {html.escape(fmt_inr(budget))} ({pct_used:.0f}%)</span>
            </div>
            <div class="budget-track">
                <div class="budget-fill" style="width:{width_pct:.1f}%; background:{bar_col};"></div>
            </div>
            <div class="budget-foot">
                <span>{html.escape(meta_text)}</span>
                <span class="kpi-badge {tone}" style="padding:2px 8px;font-size:11px;">{html.escape(status)} · {html.escape(rem_txt)}</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_metric_strip(items: list[tuple[str, str, str]]):
    """Renders a compact horizontal strip of (label, value, subtitle) tiles."""
    cards = []
    for lbl, val, sub in items:
        sub_html = f'<span class="strip-sub">{html.escape(sub)}</span>' if sub else ""
        cards.append(
            f'<div class="strip-item">'
            f'<span class="strip-lbl">{html.escape(lbl)}</span>'
            f'<span class="strip-val">{html.escape(val)}</span>'
            f'{sub_html}'
            f'</div>'
        )
    st.markdown(f'<div class="metric-strip">{"".join(cards)}</div>', unsafe_allow_html=True)


def render_callout(title: str, body: str, tone: str = "info"):
    cls = f"fx-callout {tone}" if tone in ("good", "warn") else "fx-callout"
    st.markdown(
        f"""
        <div class="{cls}">
            <div class="fx-callout-title">{html.escape(title)}</div>
            <div class="fx-callout-body">{html.escape(body)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def style_plotly(fig, height: int = 400, show_legend: bool = True, legend_bottom: bool = False, y_prefix: str = "₹", x_prefix: str = ""):
    """Applies a unified executive dark fintech theme to any Plotly figure."""
    legend_cfg = dict(
        orientation="h" if legend_bottom else "v",
        y=-0.22 if legend_bottom else 1.0,
        x=0.0 if legend_bottom else 1.02,
        bgcolor="rgba(0,0,0,0)",
        font=dict(size=11.5, color="#CBD5E1"),
        title_text="",
    )
    fig.update_layout(
        height=height,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Inter, -apple-system, sans-serif", size=12, color="#CBD5E1"),
        showlegend=show_legend,
        legend=legend_cfg,
        margin=dict(l=14, r=18, t=18, b=54 if legend_bottom else 24),
        hoverlabel=dict(
            bgcolor="#1E293B",
            bordercolor="#334155",
            font=dict(family="Inter, sans-serif", size=12, color="#F8FAFC"),
        ),
        bargap=0.28,
    )
    fig.update_xaxes(
        showgrid=False,
        zeroline=False,
        linecolor="rgba(148, 163, 184, 0.16)",
        tickfont=dict(color="#94A3B8", size=11),
        title_text="",
        tickprefix=x_prefix,
    )
    fig.update_yaxes(
        showgrid=True,
        gridcolor="rgba(148,163,184,0.09)",
        gridwidth=1,
        zeroline=False,
        linecolor="rgba(0,0,0,0)",
        tickfont=dict(color="#94A3B8", size=11),
        title_text="",
        tickprefix=y_prefix,
    )
    return fig


def _sparkline_svg(seed_str: str, is_pos: bool) -> str:
    """Generates a deterministic, crisp inline SVG sparkline for each holding row."""
    col = "#10B981" if is_pos else "#F43F5E"
    h = sum(ord(c) * (i + 1) for i, c in enumerate(seed_str))
    pts = []
    y = 14.0 if is_pos else 8.0
    for i in range(14):
        step = (((h >> (i % 8)) + i * 7) % 9) - 4
        bias = -0.35 if is_pos else 0.35
        y = max(2.5, min(21.5, y + step * 0.55 + bias))
        x = round(i * (84.0 / 13.0), 1)
        pts.append(f"{x},{round(y, 1)}")
    return (
        f'<svg width="86" height="24" viewBox="0 0 86 24" fill="none" xmlns="http://www.w3.org/2000/svg">'
        f'<polyline points="{" ".join(pts)}" stroke="{col}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" fill="none"/>'
        f'</svg>'
    )


def render_groww_holdings_table(df, is_mf: bool = False):
    """Renders a Groww-inspired dark obsidian Holdings summary card + clean 5-column holding rows."""
    if df is None or df.empty:
        return
    work = df.copy()
    if is_mf:
        # Consolidate multiple folios of the same Mutual Fund scheme into 1 clean row
        work = work.groupby("asset_name", as_index=False).agg(
            quantity=("quantity", "sum"),
            invested_value=("invested_value", "sum"),
            current_value=("current_value", "sum"),
            unrealized_pnl=("unrealized_pnl", "sum"),
            ltp=("ltp", "max"),
            day_change_pct=("day_change_pct", "mean"),
        )
        work["avg_cost"] = work.apply(
            lambda r: (r["invested_value"] / r["quantity"]) if r["quantity"] > 0 else 0.0, axis=1
        )
        work["pnl_pct"] = work.apply(
            lambda r: (r["unrealized_pnl"] / r["invested_value"] * 100.0) if r["invested_value"] > 0 else 0.0, axis=1
        )
    work = work.sort_values("current_value", ascending=False).copy()
    tot_cur = float(work["current_value"].sum())
    tot_inv = float(work["invested_value"].sum())
    tot_pnl = tot_cur - tot_inv
    tot_pct = (tot_pnl / tot_inv * 100.0) if tot_inv > 0 else 0.0

    # Estimate 1D return from day_change_pct
    day_ret = 0.0
    for _, r in work.iterrows():
        dp = float(r.get("day_change_pct", 0.0) or 0.0)
        cv = float(r.get("current_value", 0.0) or 0.0)
        if abs(dp) > 0.0001 and cv > 0:
            day_ret += cv * (dp / (100.0 + dp))
    day_pct = (day_ret / max(1.0, tot_cur - day_ret) * 100.0) if tot_cur > 0 else 0.0

    pnl_col = "#10B981" if tot_pnl >= 0 else "#F43F5E"
    day_col = "#10B981" if day_ret >= 0 else "#F43F5E"
    unit_lbl = "units" if is_mf else "shares"
    price_hdr = "Live NAV" if is_mf else "Market price (1D%)"

    st.markdown(
        f"""
        <div style="background:#111827;border:1px solid rgba(148,163,184,0.16);border-radius:14px;padding:18px 22px;margin-bottom:12px;">
            <div style="font-size:11px;font-weight:700;letter-spacing:0.10em;text-transform:uppercase;color:#94A3B8;">
                HOLDINGS ({len(work)})
            </div>
            <div style="font-size:28px;font-weight:700;color:#F8FAFC;font-family:'JetBrains Mono',monospace;margin:4px 0 14px 0;">
                {fmt_inr(tot_cur)}
            </div>
            <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:16px;border-top:1px solid rgba(148,163,184,0.12);padding-top:12px;">
                <div>
                    <div style="font-size:11.5px;color:#94A3B8;">Invested value</div>
                    <div style="font-size:15px;font-weight:600;color:#F8FAFC;font-family:'JetBrains Mono',monospace;">{fmt_inr(tot_inv)}</div>
                </div>
                <div>
                    <div style="font-size:11.5px;color:#94A3B8;">1D returns</div>
                    <div style="font-size:15px;font-weight:600;color:{day_col};font-family:'JetBrains Mono',monospace;">
                        {fmt_inr(day_ret, 2, signed=True)} ({day_pct:+.2f}%)
                    </div>
                </div>
                <div style="text-align:right;">
                    <div style="font-size:11.5px;color:#94A3B8;">Total returns</div>
                    <div style="font-size:15px;font-weight:600;color:{pnl_col};font-family:'JetBrains Mono',monospace;">
                        {fmt_inr(tot_pnl, 2, signed=True)} ({tot_pct:+.2f}%)
                    </div>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    rows_html = [
        f"""
        <div style="background:#111827;border:1px solid rgba(148,163,184,0.16);border-radius:14px;overflow:hidden;">
            <div style="display:grid;grid-template-columns:2.4fr 1.0fr 1.3fr 1.3fr 1.4fr;padding:11px 18px;border-bottom:1px solid rgba(148,163,184,0.12);font-size:11.5px;font-weight:600;color:#94A3B8;">
                <div>Company</div>
                <div>Trend</div>
                <div style="text-align:right;">{price_hdr}</div>
                <div style="text-align:right;">Returns (%)</div>
                <div style="text-align:right;">Current (Invested)</div>
            </div>
        """
    ]

    for _, r in work.iterrows():
        name = html.escape(str(r.get("asset_name", "")))
        qty = float(r.get("quantity", 0.0) or 0.0)
        qty_s = f"{qty:,.3f}" if is_mf else (f"{qty:,.0f}" if abs(qty - round(qty)) < 0.001 else f"{qty:,.2f}")
        avg_c = float(r.get("avg_cost", 0.0) or 0.0)
        ltp = float(r.get("ltp", 0.0) or 0.0)
        dp = float(r.get("day_change_pct", 0.0) or 0.0)
        dp_rs = ltp * (dp / (100.0 + dp)) if (ltp > 0 and abs(dp) > 0.0001) else 0.0
        inv = float(r.get("invested_value", 0.0) or 0.0)
        cur = float(r.get("current_value", 0.0) or 0.0)
        pnl = float(r.get("unrealized_pnl", cur - inv) or 0.0)
        pct = float(r.get("pnl_pct", 0.0) or 0.0)

        p_col = "#10B981" if pnl >= 0 else "#F43F5E"
        d_col = "#10B981" if dp >= 0 else "#F43F5E"
        svg = _sparkline_svg(name, pnl >= 0)
        day_sub = f"{dp_rs:+.2f} ({dp:+.2f}%)" if abs(dp) > 0.0001 else "—"

        rows_html.append(
            f'<div style="display:grid;grid-template-columns:2.4fr 1.0fr 1.3fr 1.3fr 1.4fr;align-items:center;padding:13px 18px;border-bottom:1px solid rgba(148,163,184,0.08);">'
            f'<div><div style="font-size:13.5px;font-weight:600;color:#F8FAFC;">{name}</div>'
            f'<div style="font-size:11.5px;color:#94A3B8;margin-top:2px;">{qty_s} {unit_lbl} · Avg. {fmt_inr(avg_c, 2)}</div></div>'
            f'<div>{svg}</div>'
            f'<div style="text-align:right;font-family:\'JetBrains Mono\',monospace;">'
            f'<div style="font-size:13.5px;font-weight:600;color:#F8FAFC;">{fmt_inr(ltp, 2)}</div>'
            f'<div style="font-size:11.5px;color:{d_col};margin-top:2px;">{day_sub}</div></div>'
            f'<div style="text-align:right;font-family:\'JetBrains Mono\',monospace;">'
            f'<div style="font-size:13.5px;font-weight:600;color:{p_col};">{fmt_inr(pnl, 2, signed=True)}</div>'
            f'<div style="font-size:11.5px;color:{p_col};margin-top:2px;">{pct:+.2f}%</div></div>'
            f'<div style="text-align:right;font-family:\'JetBrains Mono\',monospace;">'
            f'<div style="font-size:13.5px;font-weight:600;color:#F8FAFC;">{fmt_inr(cur, 2)}</div>'
            f'<div style="font-size:11.5px;color:#94A3B8;margin-top:2px;">{fmt_inr(inv, 2)}</div></div>'
            f'</div>'
        )

    rows_html.append("</div>")
    st.markdown("".join(rows_html), unsafe_allow_html=True)
