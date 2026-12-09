import html
import pandas as pd

DRILL_VERSION = 2
import numpy as np
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from analytics import assign_indian_fy, tag_spend_tiers, extract_clean_payee as _extract_payee
from market_prices import _is_mutual_fund_row
from ui_theme import (
    CHART_PALETTE,
    CATEGORY_COLORS,
    fmt_inr,
    render_metric_strip,
    style_plotly,
)


def extract_plotly_points(event) -> list:
    """Safely extracts selected point dicts from a Streamlit `st.plotly_chart(..., on_select='rerun')` return value."""
    if not event:
        return []
    sel = event.get("selection") if isinstance(event, dict) else getattr(event, "selection", None)
    if not sel:
        return []
    pts = sel.get("points", []) if isinstance(sel, dict) else getattr(sel, "points", [])
    return list(pts) if pts else []


def make_bars_selectable(fig):
    """Configures Plotly click-selection so clicked bars stay vivid while unselected bars subtly dim."""
    fig.update_layout(clickmode="event+select")
    fig.update_traces(
        selected=dict(marker=dict(opacity=1.0)),
        unselected=dict(marker=dict(opacity=0.38)),
        selector=dict(type="bar"),
    )
    return fig


def render_chart_txn_drawer(
    drawer_key: str,
    title: str,
    txns_df: pd.DataFrame,
    amount_col: str = "withdrawal",
    subtitle: str = "",
):
    """Renders a sleek inline transaction drawer right under any clicked chart bar."""
    with st.container(key=f"drillpanel_bar_{drawer_key}"):
        if txns_df is None or txns_df.empty:
            st.markdown(
                f'<div class="drill-eyebrow">Chart Selection</div><div class="drill-title">{html.escape(title)}</div>',
                unsafe_allow_html=True,
            )
            st.info("No matching transactions found for this selection.")
            return

        work = txns_df.copy()
        if amount_col not in work.columns:
            amount_col = "net_expense" if "net_expense" in work.columns else "withdrawal"
        tot_amt = float(work[amount_col].sum())
        sub_txt = subtitle or f"{len(work):,} transaction(s) · Total {fmt_inr(tot_amt, 2)} · Double-click empty chart area to clear"
        st.markdown(
            f"""
            <div style="margin-bottom:8px;">
                <div class="drill-eyebrow">Selected Bar Transactions</div>
                <div class="drill-title">{html.escape(title)}</div>
                <div class="drill-sub">{html.escape(sub_txt)}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        work = work.sort_values([amount_col, "date"], ascending=[False, False])
        disp = pd.DataFrame({
            "Date": pd.to_datetime(work["date"]).dt.strftime("%d %b %Y"),
            "Account": work["source"].astype(str),
            "Category": work["category"].astype(str),
            "Merchant": _extract_payee(work["narration"]),
            "Amount": work[amount_col].apply(lambda v: fmt_inr(v, 2)),
            "Note": work["note"].astype(str) if "note" in work.columns else "",
            "Full Narration": work["narration"].astype(str),
        })
        st.dataframe(disp, width="stretch", hide_index=True, height=min(360, 42 + 35 * min(len(disp), 9)))


def _drawer_header(state_key: str, eyebrow: str, title: str, subtitle: str):
    h1, h2 = st.columns([9.5, 1.3])
    with h1:
        st.markdown(
            f"""
            <div style="margin-bottom:8px;">
                <div class="drill-eyebrow">{html.escape(eyebrow)}</div>
                <div class="drill-title">{html.escape(title)}</div>
                <div class="drill-sub">{html.escape(subtitle)}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with h2:
        if st.button("✕ Close", key=f"close_{state_key}", width="stretch"):
            st.session_state[state_key] = None
            st.rerun()


# ============================================================
# 1. OVERVIEW TAB DRILL-DOWNS
# ============================================================
def render_overview_drilldown(
    state_key: str,
    ov_df: pd.DataFrame,
    df_tagged: pd.DataFrame,
    living_df: pd.DataFrame,
    all_living_df: pd.DataFrame,
    inc_df: pd.DataFrame,
    inv_df: pd.DataFrame,
    sep_transfers: bool,
    is_single_month: bool,
    period_label: str,
    n_months: int,
):
    active = st.session_state.get(state_key)
    if not active:
        return

    with st.container(key=f"drillpanel_ov_{active}"):
        if active == "income":
            tot_inc = float(inc_df["deposit"].sum())
            _drawer_header(
                state_key,
                "Income Drill-Down",
                f"Income Breakdown — {period_label}",
                f"Total inflows of {fmt_inr(tot_inc)} across {len(inc_df)} credit transaction(s)",
            )
            if inc_df.empty:
                st.info("No income transactions in this period.")
                return

            sal = float(inc_df[inc_df["category"] == "Salary"]["deposit"].sum())
            passive = float(inc_df[inc_df["category"].isin(["Interest", "Dividend"])]["deposit"].sum())
            other_inc = tot_inc - sal - passive
            render_metric_strip([
                ("Salary Income", fmt_inr(sal), f"{(sal / max(1, tot_inc) * 100):.1f}% of income"),
                ("Passive (Interest + Div)", fmt_inr(passive), f"{(passive / max(1, tot_inc) * 100):.1f}% of income"),
                ("Reimb / Remittance", fmt_inr(other_inc), f"{(other_inc / max(1, tot_inc) * 100):.1f}% of income"),
                ("Monthly Average", fmt_inr(tot_inc / max(1, n_months)), f"Across {n_months} month(s)"),
            ])

            c1, c2 = st.columns([1.0, 1.35], gap="medium")
            with c1:
                src_grp = inc_df.groupby("category", as_index=False).agg(
                    Txns=("deposit", "count"),
                    Amount=("deposit", "sum"),
                ).sort_values("Amount", ascending=False)
                fig = px.bar(
                    src_grp, x="Amount", y="category", orientation="h",
                    text=src_grp.apply(lambda r: f"{fmt_inr(r['Amount'])} ({r['Amount']/max(1,tot_inc)*100:.1f}%)", axis=1),
                    color_discrete_sequence=["#10B981"],
                )
                fig.update_traces(textposition="outside", cliponaxis=False, marker_line_width=0, textfont=dict(color="#CBD5E1", size=11))
                style_plotly(fig, height=280, show_legend=False, y_prefix="", x_prefix="₹")
                fig.update_layout(yaxis=dict(autorange="reversed", showgrid=False), margin=dict(r=110))
                make_bars_selectable(fig)
                inc_ev = st.plotly_chart(fig, width="stretch", on_select="rerun", selection_mode="points", key="drill_inc_bar_sel")
                inc_pts = extract_plotly_points(inc_ev)
                sel_stream = inc_pts[0].get("y") if inc_pts else None
            with c2:
                inc_view = inc_df[inc_df["category"] == sel_stream] if sel_stream else inc_df
                if sel_stream:
                    st.caption(f"Filtered to **{sel_stream}** ({len(inc_view)} credits · {fmt_inr(inc_view['deposit'].sum(), 2)})")
                disp = inc_view.sort_values("date", ascending=False).head(40)[["date", "category", "narration", "deposit"]].copy()
                disp["Date"] = disp["date"].dt.strftime("%d %b %Y")
                disp["Amount"] = disp["deposit"].apply(lambda v: fmt_inr(v, 2))
                st.dataframe(
                    disp[["Date", "category", "narration", "Amount"]].rename(columns={"category": "Stream", "narration": "Narration"}),
                    width="stretch",
                    hide_index=True,
                    height=280,
                )

        elif active == "living":
            tot_liv = float(living_df["net_expense"].sum())
            title_lbl = "Core Personal Spend" if sep_transfers else "Living Expenses"
            _drawer_header(
                state_key,
                "Expense Drill-Down",
                f"{title_lbl} — {period_label}",
                f"{fmt_inr(tot_liv)} across {len(living_df)} transactions · Avg ticket {fmt_inr(tot_liv / max(1, len(living_df)))}",
            )
            if living_df.empty:
                st.info("No living expenses in this period.")
                return

            c1, c2 = st.columns([1.05, 1.35], gap="medium")
            with c1:
                cat_g = living_df.groupby("display_category", as_index=False).agg(
                    Txns=("net_expense", "count"),
                    Amount=("net_expense", "sum"),
                ).sort_values("Amount", ascending=False).head(12)
                cat_g["Label"] = cat_g.apply(
                    lambda r: (
                        f"{fmt_inr(r['Amount'])} (Refund/Cashback)"
                        if r["Amount"] < 0
                        else f"{fmt_inr(r['Amount'])} ({r['Amount']/max(1,tot_liv)*100:.0f}%)"
                    ),
                    axis=1,
                )
                fig = px.bar(
                    cat_g, x="Amount", y="display_category", orientation="h",
                    text="Label",
                    color="display_category",
                    color_discrete_map=CATEGORY_COLORS,
                    color_discrete_sequence=CHART_PALETTE,
                )
                fig.update_traces(
                    textposition="outside",
                    cliponaxis=False,
                    marker_line_width=0,
                    textfont=dict(color="#CBD5E1", size=11),
                    hovertemplate="<b>%{y}</b><br>Net: %{text}<extra></extra>",
                )
                style_plotly(fig, height=330, show_legend=False, y_prefix="", x_prefix="₹")
                min_v = float(cat_g["Amount"].min()) if not cat_g.empty else 0.0
                max_v = float(cat_g["Amount"].max()) if not cat_g.empty else 1.0
                x_pad_left = min_v * 1.45 if min_v < 0 else 0.0
                x_pad_right = max(100.0, max_v * 1.32)
                fig.update_layout(
                    yaxis=dict(autorange="reversed", showgrid=False),
                    xaxis=dict(range=[x_pad_left, x_pad_right], zeroline=True, zerolinecolor="rgba(148,163,184,0.35)"),
                    margin=dict(l=16, r=24, t=12, b=24),
                )
                make_bars_selectable(fig)
                liv_ev = st.plotly_chart(fig, width="stretch", on_select="rerun", selection_mode="points", key="drill_liv_bar_sel")
                liv_pts = extract_plotly_points(liv_ev)
                sel_dcat = liv_pts[0].get("y") if liv_pts else None
            with c2:
                liv_sub = living_df[living_df["display_category"] == sel_dcat] if sel_dcat else living_df
                if sel_dcat:
                    st.caption(f"Filtered to **{sel_dcat}** ({len(liv_sub)} txn(s) · Net {fmt_inr(liv_sub['net_expense'].sum(), 2)})")
                top_tx = liv_sub[liv_sub["net_expense"].abs() > 0].copy()
                top_tx["_abs_amt"] = top_tx["net_expense"].abs()
                top_tx = top_tx.sort_values("_abs_amt", ascending=False).head(40)
                top_tx["Date"] = top_tx["date"].dt.strftime("%d %b %Y")
                top_tx["Payee"] = _extract_payee(top_tx["narration"])
                top_tx["Net Amount"] = top_tx.apply(
                    lambda r: f"{fmt_inr(r['net_expense'], 2)} (Refund)" if r["net_expense"] < 0 else fmt_inr(r["net_expense"], 2),
                    axis=1,
                )
                st.dataframe(
                    top_tx[["Date", "category", "Payee", "Net Amount", "source", "note"]].rename(
                        columns={"category": "Category", "source": "Account", "note": "Note"}
                    ),
                    width="stretch",
                    hide_index=True,
                    height=330,
                )

            if sep_transfers:
                tr_df = all_living_df[all_living_df["spend_tier"].isin(["Family Transfer", "Peer Transfer"])].copy()
                if not tr_df.empty:
                    with st.expander(f"Inspect {len(tr_df)} Separated Family & Peer Transfers ({fmt_inr(tr_df['net_expense'].sum())})"):
                        tr_d = tr_df.sort_values("withdrawal", ascending=False).head(30).copy()
                        tr_d["Date"] = tr_d["date"].dt.strftime("%d %b %Y")
                        tr_d["Payee"] = _extract_payee(tr_d["narration"])
                        tr_d["Amount"] = tr_d["withdrawal"].apply(lambda v: fmt_inr(v, 2))
                        st.dataframe(
                            tr_d[["Date", "spend_tier", "Payee", "Amount", "narration"]].rename(columns={"spend_tier": "Tier", "narration": "Narration"}),
                            width="stretch",
                            hide_index=True,
                            height=240,
                        )

        elif active == "invested":
            tot_inv = float(inv_df["net_expense"].sum())
            _drawer_header(
                state_key,
                "Investment Ledger Drill-Down",
                f"Capital Deployed (Stocks / MF) — {period_label}",
                f"{fmt_inr(tot_inv)} deployed across {len(inv_df)} order(s)",
            )
            if inv_df.empty:
                st.info("No investment debits recorded in this period.")
                return

            avg_ord = float(inv_df["withdrawal"].mean())
            max_ord = float(inv_df["withdrawal"].max())
            render_metric_strip([
                ("Total Deployed", fmt_inr(tot_inv), f"{fmt_inr(tot_inv / max(1, n_months))} / mo"),
                ("Order Count", f"{len(inv_df)}", "SIP + lump-sum debits"),
                ("Average Order", fmt_inr(avg_ord), "Mean investment ticket"),
                ("Largest Single Order", fmt_inr(max_ord), "Peak deployment"),
            ])

            c1, c2 = st.columns([1.05, 1.3], gap="medium")
            with c1:
                inv_c = inv_df.copy()
                inv_c["Bucket"] = inv_c["date"].dt.strftime("%d %b") if is_single_month else inv_c["date"].dt.to_period("M").astype(str)
                grp = inv_c.groupby("Bucket", as_index=False)["net_expense"].sum()
                fig = px.bar(grp, x="Bucket", y="net_expense", color_discrete_sequence=["#6366F1"])
                fig.update_traces(marker_line_width=0, hovertemplate="<b>%{x}</b><br>₹%{y:,.0f}<extra></extra>")
                style_plotly(fig, height=280, show_legend=False)
                make_bars_selectable(fig)
                inv_ev = st.plotly_chart(fig, width="stretch", on_select="rerun", selection_mode="points", key="drill_inv_bar_sel")
                inv_pts = extract_plotly_points(inv_ev)
                sel_bkt = inv_pts[0].get("x") if inv_pts else None
            with c2:
                inv_view = inv_c[inv_c["Bucket"] == sel_bkt] if sel_bkt else inv_df
                if sel_bkt:
                    st.caption(f"Filtered to **{sel_bkt}** ({len(inv_view)} order(s) · {fmt_inr(inv_view['net_expense'].sum(), 2)})")
                disp = inv_view.sort_values("date", ascending=False).head(40).copy()
                disp["Date"] = disp["date"].dt.strftime("%d %b %Y")
                disp["Platform"] = _extract_payee(disp["narration"])
                disp["Amount"] = disp["withdrawal"].apply(lambda v: fmt_inr(v, 2))
                st.dataframe(
                    disp[["Date", "Platform", "Amount", "note"]].rename(columns={"note": "Rule"}),
                    width="stretch",
                    hide_index=True,
                    height=280,
                )

        elif active == "savings":
            tot_inc = float(inc_df["deposit"].sum())
            tot_core = float(all_living_df[all_living_df["spend_tier"] == "Core Personal"]["net_expense"].sum())
            tot_tr = float(all_living_df[all_living_df["spend_tier"].isin(["Family Transfer", "Peer Transfer"])]["net_expense"].sum())
            tot_inv = float(inv_df["net_expense"].sum())
            cash_surplus = tot_inc - tot_core - tot_tr - tot_inv
            _drawer_header(
                state_key,
                "Cash-Flow Bridge",
                f"Net Savings & Cash Surplus Waterfall — {period_label}",
                "Exact rupee-for-rupee bridge from Total Income down to unallocated Cash Surplus",
            )
            c1, c2 = st.columns([1.3, 1.0], gap="medium")
            with c1:
                fig_wf = go.Figure(go.Waterfall(
                    orientation="v",
                    measure=["absolute", "relative", "relative", "relative", "total"],
                    x=["Total Income", "Core Personal", "Family & Peer", "Invested", "Cash Surplus"],
                    y=[tot_inc, -tot_core, -tot_tr, -tot_inv, cash_surplus],
                    text=[
                        fmt_inr(tot_inc),
                        fmt_inr(-tot_core),
                        fmt_inr(-tot_tr),
                        fmt_inr(-tot_inv),
                        fmt_inr(cash_surplus, signed=True),
                    ],
                    textposition="outside",
                    textfont=dict(color="#E2E8F0", size=11.5),
                    increasing=dict(marker=dict(color="#10B981")),
                    decreasing=dict(marker=dict(color="#F43F5E")),
                    totals=dict(marker=dict(color="#38BDF8" if cash_surplus >= 0 else "#F59E0B")),
                    connector=dict(line=dict(color="rgba(148,163,184,0.28)", width=1)),
                ))
                style_plotly(fig_wf, height=320, show_legend=False)
                st.plotly_chart(fig_wf, width="stretch")
            with c2:
                bridge_rows = [
                    {"Step": "1. Total Income", "Amount": fmt_inr(tot_inc), "% of Income": "100.0%"},
                    {"Step": "2. Less: Core Personal Spend", "Amount": fmt_inr(-tot_core), "% of Income": f"-{(tot_core/max(1,tot_inc)*100):.1f}%"},
                    {"Step": "= Core Net Savings", "Amount": fmt_inr(tot_inc - tot_core), "% of Income": f"{((tot_inc - tot_core)/max(1,tot_inc)*100):.1f}%"},
                    {"Step": "3. Less: Family & Peer Transfers", "Amount": fmt_inr(-tot_tr), "% of Income": f"-{(tot_tr/max(1,tot_inc)*100):.1f}%"},
                    {"Step": "= All-In Net Savings", "Amount": fmt_inr(tot_inc - tot_core - tot_tr), "% of Income": f"{((tot_inc - tot_core - tot_tr)/max(1,tot_inc)*100):.1f}%"},
                    {"Step": "4. Less: Invested (Stocks / MF)", "Amount": fmt_inr(-tot_inv), "% of Income": f"-{(tot_inv/max(1,tot_inc)*100):.1f}%"},
                    {"Step": "= Net Cash Surplus", "Amount": fmt_inr(cash_surplus, signed=True), "% of Income": f"{(cash_surplus/max(1,tot_inc)*100):+.1f}%"},
                ]
                st.dataframe(pd.DataFrame(bridge_rows), width="stretch", hide_index=True, height=320)

        elif active == "savings_rate":
            _drawer_header(
                state_key,
                "Savings Efficiency",
                "Monthly Savings Rate Trend (Target Benchmark: 40%)",
                "Compares your Core Personal Savings Rate every month across the filtered range",
            )
            m_df = df_tagged.copy()
            m_df["Month"] = m_df["date"].dt.to_period("M").astype(str)
            m_inc = m_df[m_df["flow_type"] == "Income"].groupby("Month")["deposit"].sum()
            if sep_transfers:
                m_liv = m_df[m_df["spend_tier"] == "Core Personal"].groupby("Month")["net_expense"].sum()
            else:
                m_liv = m_df[m_df["flow_type"].isin(["Expense", "Refund"]) & (m_df["category"] != "Stocks")].groupby("Month")["net_expense"].sum()
            sr = pd.DataFrame({"Income": m_inc, "Spend": m_liv}).fillna(0.0).reset_index()
            sr = sr[sr["Income"] > 0].copy()
            sr["Rate"] = ((sr["Income"] - sr["Spend"]) / sr["Income"] * 100.0).round(1)
            if sr.empty:
                st.info("Not enough income months to plot savings rate trend.")
                return

            best_r = sr.loc[sr["Rate"].idxmax()]
            worst_r = sr.loc[sr["Rate"].idxmin()]
            med_r = float(sr["Rate"].median())
            above_40 = int((sr["Rate"] >= 40.0).sum())
            render_metric_strip([
                ("Median Savings Rate", f"{med_r:.1f}%", "Typical monthly efficiency"),
                ("Months ≥ 40% Target", f"{above_40} / {len(sr)}", f"{(above_40/len(sr)*100):.0f}% consistency"),
                ("Best Month", f"{best_r['Month']} ({best_r['Rate']:.1f}%)", f"Saved {fmt_inr(best_r['Income'] - best_r['Spend'])}"),
                ("Tightest Month", f"{worst_r['Month']} ({worst_r['Rate']:.1f}%)", f"Spent {fmt_inr(worst_r['Spend'])}"),
            ])
            bar_cols = ["#10B981" if v >= 40 else ("#F59E0B" if v >= 20 else "#F43F5E") for v in sr["Rate"]]
            fig_sr = go.Figure(data=[go.Bar(
                x=sr["Month"], y=sr["Rate"],
                marker_color=bar_cols, marker_line_width=0,
                text=[f"{v:.0f}%" for v in sr["Rate"]],
                textposition="outside",
                textfont=dict(color="#CBD5E1", size=10.5),
                hovertemplate="<b>%{x}</b><br>Savings Rate: %{y:.1f}%<extra></extra>",
            )])
            fig_sr.add_hline(y=40, line_dash="dash", line_color="#38BDF8", annotation_text="40% Target", annotation_font_color="#38BDF8")
            style_plotly(fig_sr, height=300, show_legend=False, y_prefix="")
            fig_sr.update_yaxes(ticksuffix="%")
            make_bars_selectable(fig_sr)
            sr_ev = st.plotly_chart(fig_sr, width="stretch", on_select="rerun", selection_mode="points", key="drill_sr_bar_sel")
            sr_pts = extract_plotly_points(sr_ev)
            if sr_pts:
                sel_m = str(sr_pts[0].get("x", ""))
                m_sub = m_df[(m_df["Month"] == sel_m) & (m_df["flow_type"].isin(["Expense", "Refund"])) & (m_df["category"] != "Stocks")]
                if sep_transfers:
                    m_sub = m_sub[m_sub["spend_tier"] == "Core Personal"]
                render_chart_txn_drawer(f"sr_{sel_m}", f"Expenses in {sel_m}", m_sub, amount_col="net_expense")


# ============================================================
# 2. BUDGETS TAB DRILL-DOWNS
# ============================================================
def render_budget_drilldown(
    state_key: str,
    df: pd.DataFrame,
    bgt_df: pd.DataFrame,
    bgt_sum: dict,
    sel_ym: str,
    sel_lbl: str,
    rules: dict,
    core_only: bool,
):
    active = st.session_state.get(state_key)
    if not active:
        return

    work = tag_spend_tiers(df, rules)
    mo_df = work[work["date"].dt.to_period("M").astype(str) == sel_ym]
    liv_mo = mo_df[mo_df["flow_type"].isin(["Expense", "Refund"]) & (mo_df["category"] != "Stocks")].copy()
    if core_only:
        liv_mo = liv_mo[liv_mo["spend_tier"] == "Core Personal"].copy()

    with st.container(key=f"drillpanel_bgt_{active}"):
        if active == "budget":
            _drawer_header(
                state_key,
                "Budget Allocation",
                f"Monthly Budget Blueprint — {fmt_inr(bgt_sum['total_budget'])}",
                "Fixed vs. essential vs. discretionary budget distribution",
            )
            b_pos = bgt_df[bgt_df["Budget"] > 0].sort_values("Budget", ascending=False)
            if not b_pos.empty:
                fig = px.bar(
                    b_pos, x="Budget", y="Category", orientation="h",
                    text=b_pos.apply(lambda r: f"{fmt_inr(r['Budget'])} ({r['Budget']/max(1,bgt_sum['total_budget'])*100:.0f}%)", axis=1),
                    color="Category", color_discrete_map=CATEGORY_COLORS, color_discrete_sequence=CHART_PALETTE,
                )
                fig.update_traces(textposition="outside", cliponaxis=False, marker_line_width=0, textfont=dict(color="#CBD5E1", size=11))
                style_plotly(fig, height=290, show_legend=False, y_prefix="", x_prefix="₹")
                fig.update_layout(yaxis=dict(autorange="reversed", showgrid=False), margin=dict(r=110))
                st.plotly_chart(fig, width="stretch")

        elif active == "spent":
            _drawer_header(
                state_key,
                "Spend Audit",
                f"Top Transactions in {sel_lbl.split(' (')[0]}",
                f"{fmt_inr(bgt_sum['total_spent'])} across {len(liv_mo)} transaction(s)",
            )
            if liv_mo.empty:
                st.info("No expenses recorded in this month.")
            else:
                top15 = liv_mo[liv_mo["withdrawal"] > 0].sort_values("withdrawal", ascending=False).head(15).copy()
                top15["Date"] = top15["date"].dt.strftime("%d %b %Y")
                top15["Payee"] = _extract_payee(top15["narration"])
                top15["Amount"] = top15["withdrawal"].apply(lambda v: fmt_inr(v, 2))
                st.dataframe(
                    top15[["Date", "category", "Payee", "Amount", "source"]].rename(columns={"category": "Category", "source": "Account"}),
                    width="stretch",
                    hide_index=True,
                    height=310,
                )

        elif active == "headroom":
            flagged = bgt_df[bgt_df["Status"].isin(["Over Budget", "Watch"])]
            _drawer_header(
                state_key,
                "Budget Alert Diagnostic",
                f"Over-Budget & Watch Categories — {sel_lbl.split(' (')[0]}",
                f"{len(flagged)} flagged category(ies)" if not flagged.empty else "Every category is comfortably within budget!",
            )
            if flagged.empty:
                st.success("All categories are On Track this month — zero budget overruns!")
                top_head = bgt_df.sort_values("Remaining", ascending=False)[["Category", "Budget", "Spent", "Remaining", "Pct_Used"]].copy()
                for c in ("Budget", "Spent", "Remaining"):
                    top_head[c] = top_head[c].apply(fmt_inr)
                top_head["Used %"] = top_head["Pct_Used"].apply(lambda v: f"{v:.0f}%")
                st.dataframe(top_head[["Category", "Budget", "Spent", "Remaining", "Used %"]], width="stretch", hide_index=True)
            else:
                f_cats = flagged["Category"].tolist()
                f_txns = liv_mo[(liv_mo["category"].isin(f_cats)) & (liv_mo["withdrawal"] > 0)].sort_values("withdrawal", ascending=False).head(15).copy()
                f_txns["Date"] = f_txns["date"].dt.strftime("%d %b %Y")
                f_txns["Payee"] = _extract_payee(f_txns["narration"])
                f_txns["Amount"] = f_txns["withdrawal"].apply(lambda v: fmt_inr(v, 2))
                st.dataframe(
                    f_txns[["Date", "category", "Payee", "Amount", "note"]].rename(columns={"category": "Flagged Category", "note": "Note"}),
                    width="stretch",
                    hide_index=True,
                    height=290,
                )

        elif active == "burn":
            _drawer_header(
                state_key,
                "Daily Pace Curve",
                f"Cumulative Spend vs. Ideal Daily Budget Pace — {sel_lbl.split(' (')[0]}",
                f"Actual burn: {fmt_inr(bgt_sum['daily_burn'])}/day vs. target allowance: {fmt_inr(bgt_sum['total_budget'] / max(1, bgt_sum['days_in_month']))}/day",
            )
            days = list(range(1, bgt_sum["days_in_month"] + 1))
            ideal = [bgt_sum["total_budget"] * d / bgt_sum["days_in_month"] for d in days]
            daily_map = liv_mo.groupby(liv_mo["date"].dt.day)["net_expense"].sum().to_dict() if not liv_mo.empty else {}
            elapsed = bgt_sum["days_elapsed"]
            act_days = days[:elapsed]
            act_cum = np.cumsum([daily_map.get(d, 0.0) for d in act_days])

            fig_p = go.Figure()
            fig_p.add_trace(go.Scatter(
                x=days, y=ideal, name="Ideal Budget Pace",
                mode="lines", line=dict(color="#64748B", width=1.8, dash="dash"),
                hovertemplate="Day %{x}<br>Ideal Pace: ₹%{y:,.0f}<extra></extra>",
            ))
            fig_p.add_trace(go.Scatter(
                x=act_days, y=act_cum, name="Actual Cumulative Spend",
                mode="lines+markers", line=dict(color="#F43F5E" if act_cum[-1] > ideal[elapsed - 1] else "#10B981", width=2.8),
                marker=dict(size=5),
                fill="tozeroy",
                fillcolor="rgba(244, 63, 94, 0.10)" if act_cum[-1] > ideal[elapsed - 1] else "rgba(16, 185, 129, 0.10)",
                hovertemplate="Day %{x}<br>Cumulative Spend: ₹%{y:,.0f}<extra></extra>",
            ))
            style_plotly(fig_p, height=290, show_legend=True, legend_bottom=True)
            fig_p.update_xaxes(title_text="Day of Month")
            st.plotly_chart(fig_p, width="stretch")


# ============================================================
# 3. FY COMPARE TAB DRILL-DOWN
# ============================================================
def render_fy_drilldown(state_key: str, df: pd.DataFrame, fy_df: pd.DataFrame, rules: dict, core_only: bool):
    active_fy = st.session_state.get(state_key)
    if not active_fy:
        return
    row_match = fy_df[fy_df["FY"] == active_fy]
    if row_match.empty:
        return
    r = row_match.iloc[0]

    work = tag_spend_tiers(df, rules)
    work["fy"] = assign_indian_fy(work["date"])
    sub = work[work["fy"] == active_fy].copy()
    inc_sub = sub[sub["flow_type"] == "Income"]
    liv_sub = sub[sub["flow_type"].isin(["Expense", "Refund"]) & (sub["category"] != "Stocks")].copy()
    if core_only:
        liv_sub = liv_sub[liv_sub["spend_tier"] == "Core Personal"]

    with st.container(key=f"drillpanel_fy_{active_fy}"):
        _drawer_header(
            state_key,
            "Financial Year Dossier",
            f"{r['Label']} — Complete Annual Breakdown",
            f"Income {fmt_inr(r['Income'])} · Core Spend {fmt_inr(r['Core_Living'])} · Family/Peer {fmt_inr(r['Transfers'])} · Invested {fmt_inr(r['Invested'])}",
        )
        render_metric_strip([
            ("Avg Monthly Income", fmt_inr(r["Income_Mo"]), f"Annual: {fmt_inr(r['Income'])}"),
            ("Avg Core Personal / Mo", fmt_inr(r["Core_Mo"]), f"Core Savings Rate: {r['Core_Sav_Rate']:.1f}%"),
            ("Family & Peer Support", fmt_inr(r["Transfers"]), f"Family {fmt_inr(r['Family_Transfer'])} · Peer {fmt_inr(r['Peer_Transfer'])}"),
            ("Invested (Stocks / MF)", fmt_inr(r["Invested"]), f"{fmt_inr(r['Invested_Mo'])} / mo"),
        ])
        c1, c2 = st.columns([1.0, 1.35], gap="medium")
        with c1:
            if not inc_sub.empty:
                st.caption("**Income Streams**")
                ig = inc_sub.groupby("category", as_index=False)["deposit"].sum().sort_values("deposit", ascending=False)
                ig["Amount"] = ig["deposit"].apply(fmt_inr)
                ig["Share"] = (ig["deposit"] / max(1, r["Income"]) * 100).apply(lambda v: f"{v:.1f}%")
                st.dataframe(ig[["category", "Amount", "Share"]].rename(columns={"category": "Stream"}), width="stretch", hide_index=True, height=180)
            if not liv_sub.empty:
                st.caption("**Top Categories**")
                cg = liv_sub.groupby("category", as_index=False)["net_expense"].sum().sort_values("net_expense", ascending=False)
                cg["Amount"] = cg["net_expense"].apply(fmt_inr)
                cg["Avg / Mo"] = (cg["net_expense"] / max(1, r["Months"])).apply(fmt_inr)
                st.dataframe(cg[["category", "Amount", "Avg / Mo"]].rename(columns={"category": "Category"}), width="stretch", hide_index=True, height=220)
        with c2:
            st.caption(f"**Top 15 Largest Outflows in {active_fy}**")
            top_fy = liv_sub[liv_sub["withdrawal"] > 0].sort_values("withdrawal", ascending=False).head(15).copy()
            if not top_fy.empty:
                top_fy["Date"] = top_fy["date"].dt.strftime("%d %b %Y")
                top_fy["Payee"] = _extract_payee(top_fy["narration"])
                top_fy["Amount"] = top_fy["withdrawal"].apply(lambda v: fmt_inr(v, 2))
                st.dataframe(
                    top_fy[["Date", "category", "Payee", "Amount", "source"]].rename(columns={"category": "Category", "source": "Account"}),
                    width="stretch",
                    hide_index=True,
                    height=410,
                )


# ============================================================
# 4. NET WORTH TAB DRILL-DOWNS
# ============================================================
def render_nw_drilldown(
    state_key: str,
    nw: dict,
    holdings_df: pd.DataFrame,
    accounts_df: pd.DataFrame,
    df_all: pd.DataFrame,
    rules: dict,
    ledger_signals: dict,
):
    active = st.session_state.get(state_key)
    if not active:
        return

    with st.container(key=f"drillpanel_nw_{active}"):
        if active == "net_worth":
            _drawer_header(
                state_key,
                "Balance Sheet Statement",
                f"Complete Net Worth Breakdown — {fmt_inr(nw['net_worth'])}",
                "Every active asset and liability line item with % share of Net Worth",
            )
            rows = []
            if nw["has_live_holdings"]:
                for cls, grp in holdings_df.groupby("asset_class"):
                    val = float(grp["current_value"].sum())
                    rows.append({"Line Item": f"Groww · {cls} ({len(grp)})", "Type": "Asset", "Value": val})
            if not accounts_df.empty:
                for _, r in accounts_df.iterrows():
                    val = float(r.get("balance", 0.0) or 0.0)
                    if val <= 0:
                        continue
                    if nw["has_live_holdings"] and str(r.get("account_name", "")).startswith("Groww / Stocks (Ledger Cost Basis)"):
                        continue
                    rows.append({
                        "Line Item": str(r["account_name"]),
                        "Type": str(r["account_type"]),
                        "Value": -val if str(r["account_type"]) == "Liability" else val,
                    })
            bs = pd.DataFrame(rows).sort_values("Value", ascending=False)
            if not bs.empty:
                bs["Share of NW"] = (bs["Value"] / max(1, nw["net_worth"]) * 100.0).apply(lambda v: f"{v:.1f}%")
                bs["Amount"] = bs["Value"].apply(fmt_inr)
                st.dataframe(bs[["Line Item", "Type", "Amount", "Share of NW"]], width="stretch", hide_index=True)

        elif active == "assets":
            _drawer_header(
                state_key,
                "Liquidity Tiers",
                f"Asset Composition & Liquidity — {fmt_inr(nw['total_assets'])}",
                "Grouped by how quickly each asset can be converted to cash",
            )
            alloc = nw["allocation_df"].copy()
            if not alloc.empty:
                def _tier(cls):
                    u = str(cls).upper()
                    if any(k in u for k in ["CASH", "BANK", "FD", "LIQUID", "DEBT"]):
                        return "Tier 1 · Liquid / Near-Cash"
                    if any(k in u for k in ["EQUIT", "MUTUAL", "ETF", "GOLD"]):
                        return "Tier 2 · Market-Linked (T+2)"
                    return "Tier 3 · Long-Term / Retirement"
                alloc["Liquidity Tier"] = alloc["Asset Class"].apply(_tier)
                t_grp = alloc.groupby("Liquidity Tier", as_index=False)["Value"].sum().sort_values("Value", ascending=False)
                t_grp["Share"] = (t_grp["Value"] / max(1, nw["total_assets"]) * 100).round(1)
                render_metric_strip([
                    (r["Liquidity Tier"], fmt_inr(r["Value"]), f"{r['Share']:.1f}% of total assets")
                    for _, r in t_grp.iterrows()
                ])
                alloc["Amount"] = alloc["Value"].apply(fmt_inr)
                st.dataframe(alloc[["Asset Class", "Liquidity Tier", "Amount", "Share (%)"]], width="stretch", hide_index=True)

        elif active == "liabilities":
            _drawer_header(
                state_key,
                "Debt & Obligations",
                f"Liabilities Summary — {fmt_inr(nw['total_liabilities'])}",
                "Credit card dues, EMIs, and loans tracked on your balance sheet",
            )
            liabs = accounts_df[(accounts_df["account_type"] == "Liability") & (accounts_df["balance"] > 0)] if not accounts_df.empty else pd.DataFrame()
            if liabs.empty:
                st.success("You currently have **₹0 recorded liabilities** (0.0% Debt-to-Asset ratio). Add unbilled credit card dues or loans in the Balance Sheet editor below if you'd like to track them.")
            else:
                ld = liabs[["account_name", "asset_class", "balance", "notes"]].copy()
                ld["Balance"] = ld["balance"].apply(fmt_inr)
                st.dataframe(ld[["account_name", "asset_class", "Balance", "notes"]].rename(columns={"account_name": "Liability", "asset_class": "Type", "notes": "Notes"}), width="stretch", hide_index=True)

        elif active == "runway":
            _drawer_header(
                state_key,
                "Emergency Fund Stress-Test",
                f"Liquid Survival Runway — {nw['runway_months']:.1f} Months",
                f"Based on {fmt_inr(nw['liquid_assets'])} in liquid reserves (Cash + FDs + Liquid MF)",
            )
            # Compute lean survival burn (Rent + Groceries + Food + Services over trailing 6 months)
            work = tag_spend_tiers(df_all, rules)
            work["ym"] = work["date"].dt.to_period("M").astype(str)
            rec6 = sorted(work["ym"].unique())[-6:]
            sub6 = work[work["ym"].isin(rec6)]
            n6 = max(1, len(rec6))
            lean_burn = float(sub6[sub6["category"].isin(["rent", "Groceries", "Food", "Services"]) & (sub6["spend_tier"] == "Core Personal")]["net_expense"].sum()) / n6
            core_burn = max(1.0, ledger_signals["avg_core_monthly_burn"])
            all_burn = max(1.0, ledger_signals["avg_all_monthly_burn"])

            scen_rows = [
                {"Scenario": "1. Lean Survival (Rent + Groceries + Food + Services)", "Monthly Burn": fmt_inr(lean_burn), "Runway": f"{nw['liquid_assets'] / max(1.0, lean_burn):.1f} months", "Benchmark": "6–12 mo recommended"},
                {"Scenario": "2. Core Personal Lifestyle (Trailing 6-Mo Avg)", "Monthly Burn": fmt_inr(core_burn), "Runway": f"{nw['liquid_assets'] / core_burn:.1f} months", "Benchmark": "6+ mo healthy"},
                {"Scenario": "3. Full Outflow (Core + Family & Peer Support)", "Monthly Burn": fmt_inr(all_burn), "Runway": f"{nw['liquid_assets'] / all_burn:.1f} months", "Benchmark": "Stress-test floor"},
            ]
            st.dataframe(pd.DataFrame(scen_rows), width="stretch", hide_index=True)

        elif active == "portfolio":
            _drawer_header(
                state_key,
                "Groww Portfolio Executive Snapshot",
                f"Live Portfolio — {fmt_inr(nw['portfolio_current'])} ({fmt_inr(nw['portfolio_pnl'], signed=True)} / {nw['portfolio_pnl_pct']:+.2f}%)",
                "Top gainers, biggest laggards, and sub-category exposure across Stocks, ETFs & Mutual Funds",
            )
            if not nw["has_live_holdings"]:
                st.info("Upload Groww Holdings or click `Sync investments/` to see live portfolio analytics.")
                return

            agg = holdings_df.groupby("asset_name", as_index=False).agg(
                Invested=("invested_value", "sum"),
                Current=("current_value", "sum"),
                PnL=("unrealized_pnl", "sum"),
            )
            agg["Return %"] = (agg["PnL"] / agg["Invested"].clip(lower=1.0) * 100.0).round(1)
            c1, c2 = st.columns(2, gap="medium")
            with c1:
                st.caption("**Top 5 Gainers**")
                w5 = agg.sort_values("PnL", ascending=False).head(5).copy()
                w5["Current"] = w5["Current"].apply(fmt_inr)
                w5["P&L"] = w5["PnL"].apply(lambda v: fmt_inr(v, signed=True))
                w5["Ret %"] = w5["Return %"].apply(lambda v: f"{v:+.1f}%")
                st.dataframe(w5[["asset_name", "Current", "P&L", "Ret %"]].rename(columns={"asset_name": "Holding"}), width="stretch", hide_index=True)
            with c2:
                st.caption("**Top 5 Laggards**")
                l5 = agg.sort_values("PnL", ascending=True).head(5).copy()
                l5["Current"] = l5["Current"].apply(fmt_inr)
                l5["P&L"] = l5["PnL"].apply(lambda v: fmt_inr(v, signed=True))
                l5["Ret %"] = l5["Return %"].apply(lambda v: f"{v:+.1f}%")
                st.dataframe(l5[["asset_name", "Current", "P&L", "Ret %"]].rename(columns={"asset_name": "Holding"}), width="stretch", hide_index=True)
