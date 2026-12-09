import io
import pandas as pd
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

CATEGORIES = ["Groceries", "Food", "clothes", "rent", "Services", "Stocks", "Travel/Petrol", "Tour", "Other"]
DISPLAY_HEADERS = ["Date", "Groceries", "Food", "clothes", "rent", "Services (Netflix,sony..)", "Stocks", "Travel/Petrol", "Tour", "Other", "Total"]


def export_to_excel_bytes(df: pd.DataFrame) -> bytes:
    wb = openpyxl.Workbook()
    ws_daily = wb.active
    ws_daily.title = "Daily Expenses"

    fill_hdr = PatternFill("solid", fgColor="1B365D")
    fill_tot = PatternFill("solid", fgColor="D9E6F2")
    fill_zeb = PatternFill("solid", fgColor="F7FAFC")
    font_hdr = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    font_b   = Font(name="Calibri", size=10, bold=True, color="1B365D")
    font_reg = Font(name="Calibri", size=10, color="1A202C")
    thin = Side(style="thin", color="CBD5E0")
    bdr = Border(left=thin, right=thin, top=thin, bottom=thin)
    inr = '₹#,##,##0.00;[Red]-₹#,##,##0.00;"-"'

    for ci, h in enumerate(DISPLAY_HEADERS, 1):
        c = ws_daily.cell(1, ci, h)
        c.font, c.fill, c.border = font_hdr, fill_hdr, bdr
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws_daily.row_dimensions[1].height = 26

    exp_df = df[df["flow_type"].isin(["Expense", "Investment", "Refund"])].copy()
    exp_df["date"] = pd.to_datetime(exp_df["date"])
    if not exp_df.empty:
        all_days = pd.date_range(exp_df["date"].min(), exp_df["date"].max())
        piv = exp_df.pivot_table(index="date", columns="category", values="net_expense", aggfunc="sum", fill_value=0.0)
        for cat in CATEGORIES:
            if cat not in piv.columns:
                piv[cat] = 0.0
        piv = piv.reindex(all_days, fill_value=0.0)[CATEGORIES].reset_index().rename(columns={"index": "date"})
        piv["ym"] = piv["date"].dt.to_period("M")

        r_ptr = 2
        for ym, grp in piv.groupby("ym"):
            s_r = r_ptr
            for idx_m, (_, row) in enumerate(grp.iterrows()):
                c_dt = ws_daily.cell(r_ptr, 1, row["date"].to_pydatetime())
                c_dt.number_format = "dd/mm/yy"
                c_dt.alignment = Alignment(horizontal="center")
                c_dt.font, c_dt.border = font_reg, bdr
                if idx_m % 2 == 1:
                    c_dt.fill = fill_zeb
                for ci, cat in enumerate(CATEGORIES, 2):
                    val = round(float(row[cat]), 2)
                    c = ws_daily.cell(r_ptr, ci, val if val != 0 else None)
                    c.number_format, c.font, c.border = inr, font_reg, bdr
                    if idx_m % 2 == 1:
                        c.fill = fill_zeb
                ct = ws_daily.cell(r_ptr, 11, f"=SUM(B{r_ptr}:J{r_ptr})")
                ct.number_format, ct.font, ct.border = inr, font_b, bdr
                if idx_m % 2 == 1:
                    ct.fill = fill_zeb
                r_ptr += 1
            e_r = r_ptr - 1
            ws_daily.cell(r_ptr, 1, f"{ym.strftime('%b %Y')} Total").font = font_b
            ws_daily.cell(r_ptr, 1).fill = fill_tot
            ws_daily.cell(r_ptr, 1).border = bdr
            for ci in range(2, 12):
                col_l = get_column_letter(ci)
                cm = ws_daily.cell(r_ptr, ci, f"=SUM({col_l}{s_r}:{col_l}{e_r})")
                cm.number_format, cm.font, cm.fill, cm.border = inr, font_b, fill_tot, bdr
            r_ptr += 2

    ws_daily.freeze_panes = "B2"
    for i, w in enumerate([14, 13, 13, 13, 14, 18, 15, 14, 14, 15, 16], 1):
        ws_daily.column_dimensions[get_column_letter(i)].width = w

    # Transaction Log Tab
    ws_log = wb.create_sheet("Transaction Log")
    log_cols = ["date", "source", "narration", "withdrawal", "deposit", "flow_type", "category", "net_expense", "note"]
    for ci, col in enumerate(log_cols, 1):
        c = ws_log.cell(1, ci, col.replace("_", " ").title())
        c.font, c.fill = font_hdr, fill_hdr
    for ri, (_, r) in enumerate(df.iterrows(), 2):
        for ci, col in enumerate(log_cols, 1):
            val = r.get(col, "")
            if col == "date":
                val = pd.to_datetime(val).to_pydatetime()
            cell = ws_log.cell(ri, ci, val)
            if col == "date":
                cell.number_format = "dd/mm/yy"
            elif col in ("withdrawal", "deposit", "net_expense"):
                cell.number_format = inr
    ws_log.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
