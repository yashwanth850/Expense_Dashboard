# Wealth & Cash-Flow Ledger (Local Personal Finance Dashboard)

A **100% local, privacy-first** personal finance, spending intelligence, and net worth dashboard built with Streamlit, Plotly, and SQLite.

All bank statements, credit card bills, investments, and SQLite databases stay strictly on your own machine — zero cloud servers, zero third-party aggregators.

## Features
- **Multi-Source Statement Parsing:** Auto-parses HDFC Bank, Scapia Federal Credit Card, CRED (Classic & CCBP), Groww/CDSL holdings, and generic CSV/Excel/PDF statements with automatic duplicate & credit-card bill deduplication.
- **Cash-Flow & Spending Analytics:** Interactive Overview KPIs, Sankey cash-flow allocation with bucket inspection, monthly category drilldowns, Indian Financial Year (FY) comparison, budgeting, habits, and a read-only Peer & Reimbursements tracker.
- **Net Worth & Holdings:** Groww-style stocks/MF holdings view with live price refresh and historical net-worth trajectory.
- **Optional Read-Only Gmail Sync:** Uses `BODY.PEEK[]` and macOS Keychain credentials (IMAP App Password or Google OAuth `gmail.readonly`) to pull live UPI/card alerts, Flipkart/Myntra/Zomato order receipts, travel PNRs/trip clusters, and Groww/CDSL/ITR summaries.
- **Excel Export:** Export your categorized ledger to a formatted multi-column `.xlsx` workbook anytime.

## Quick Setup

1. **Clone the repository** and create a virtual environment (Python 3.10+):
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. **(Optional) Configure personal rules, categories & credit cards:**
   - Open the **Rules** tab in the UI to add custom categories, adjust category matching priority, configure any number of credit cards (HDFC, ICICI, SBI, Axis, Federal, Kotak, Amex, etc.), and set your name/employer/rent rules — everything is saved locally in gitignored `rules.json` and `user_profile.json` (no manual JSON editing required; see `user_profile.example.json` for schema reference).
3. **Run the dashboard locally:**
   ```bash
   streamlit run app.py
   ```
   Open `http://localhost:8501` in your browser and upload your bank/card statements in the **Statements** tab.

## Privacy & Security
- `expenses.db`, `statements/`, `investments/`, `rules.json`, `user_profile.json`, `client_secret*.json`, and all `.pdf` / `.xlsx` / `.csv` files are excluded via `.gitignore`.
- Gmail sync is strictly user-triggered and read-only (`readonly=True`, `BODY.PEEK[]`).
