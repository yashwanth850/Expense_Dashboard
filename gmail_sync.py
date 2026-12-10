import base64
import email
import hashlib
import html as html_lib
import imaplib
import json
import re
import secrets
import ssl
import subprocess
import time
import urllib.parse
import webbrowser
from datetime import datetime, timedelta
from email.header import decode_header
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pandas as pd
import requests

from user_profile import match_card_by_last4_or_text

try:
    import certifi
    _SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _SSL_CTX = ssl.create_default_context()

KEYCHAIN_SERVICE = "LocalExpenseDashboard.Gmail"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"

# Strict bank/card transaction-alert sender filter (excludes marketing/mailer subdomains)
BANK_QUERY_CLAUSES = (
    "from:alerts@hdfcbank.net OR from:alerts@hdfcbank.bank.in "
    "OR from:alerts@axisbank.com "
    "OR from:scapiacards@federalbank.co.in OR from:alerts@federalbank.co.in "
    "OR from:alerts@sbi.co.in OR from:credit_cards@icicibank.com OR from:alerts@aubank.in"
)


# ============================================================
# 1. macOS KEYCHAIN SECRET STORAGE (ZERO PLAIN-TEXT ON DISK)
# ============================================================
def _kc_save(account: str, payload: dict) -> tuple[bool, str]:
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    res = subprocess.run(
        ["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", account, "-w", encoded],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return False, (res.stderr or res.stdout or "Failed to write to macOS Keychain").strip()
    return True, "Saved securely to macOS Keychain."


def _kc_load(account: str) -> dict | None:
    res = subprocess.run(
        ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return None
    raw = res.stdout.strip()
    try:
        return json.loads(base64.b64decode(raw).decode("utf-8"))
    except Exception:
        return None


def _kc_delete(account: str):
    subprocess.run(
        ["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account],
        capture_output=True,
        text=True,
    )


def get_gmail_connection_status() -> dict:
    """Returns current Keychain-backed Gmail connection status without exposing secrets."""
    oauth = _kc_load("oauth_config")
    if oauth and oauth.get("refresh_token"):
        return {
            "connected": True,
            "mode": "oauth",
            "email": oauth.get("email", ""),
            "label": f"Google OAuth (Read-Only) · {oauth.get('email', 'Authorized')}",
        }
    imap_cfg = _kc_load("imap_config")
    if imap_cfg and imap_cfg.get("email") and imap_cfg.get("app_password"):
        return {
            "connected": True,
            "mode": "imap",
            "email": imap_cfg.get("email", ""),
            "label": f"IMAP Keychain (Read-Only) · {imap_cfg.get('email', '')}",
        }
    return {"connected": False, "mode": None, "email": "", "label": "Not Connected"}


def disconnect_gmail_keychain():
    """Completely erases all Gmail IMAP & OAuth secrets from macOS Keychain."""
    _kc_delete("imap_config")
    _kc_delete("oauth_config")


# ============================================================
# 2. MODE A: READ-ONLY GMAIL IMAP (APP PASSWORD IN KEYCHAIN)
# ============================================================
def test_and_save_imap_credentials(gmail_address: str, app_password: str) -> tuple[bool, str]:
    addr = str(gmail_address or "").strip().lower()
    pw = re.sub(r"\s+", "", str(app_password or ""))
    if not addr or "@" not in addr:
        return False, "Enter a valid Gmail address."
    if len(pw) < 8:
        return False, "Enter your 16-character Google App Password."
    try:
        with imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=_SSL_CTX) as M:
            M.login(addr, pw)
            typ, _ = M.select("INBOX", readonly=True)
            if typ != "OK":
                return False, "Logged in, but could not open INBOX in read-only mode."
    except imaplib.IMAP4.error as e:
        return False, f"Gmail rejected login ({e}). Make sure 2-Step Verification is ON and you are using an App Password (not your regular Gmail password)."
    except Exception as e:
        return False, f"Connection error: {e}"

    ok, msg = _kc_save("imap_config", {"email": addr, "app_password": pw, "saved_at": datetime.now().isoformat()})
    if not ok:
        return False, msg
    return True, f"Verified read-only IMAP connection for `{addr}` and saved App Password to macOS Keychain."


def _decode_mime_header(val: str) -> str:
    if not val:
        return ""
    parts = []
    for chunk, enc in decode_header(val):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _html_to_text(html_str: str) -> str:
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html_str, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>|</p>|</tr>|</div>|</li>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_lib.unescape(s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def _extract_email_body(msg: email.message.Message) -> str:
    plain_parts, html_parts = [], []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if "attachment" in disp.lower():
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        txt = "\n".join(plain_parts).strip()
        if len(txt) >= 30:
            return txt
    if html_parts:
        return _html_to_text("\n".join(html_parts))
    return "\n".join(plain_parts).strip()


def fetch_bank_emails_imap(since_date: datetime, max_emails: int = 250) -> list[dict]:
    """Fetches bank/card alert emails via read-only Gmail IMAP using credentials in macOS Keychain."""
    cfg = _kc_load("imap_config")
    if not cfg:
        raise RuntimeError("No Gmail IMAP credentials found in macOS Keychain.")

    after_str = since_date.strftime("%Y/%m/%d")
    raw_query = f"after:{after_str} ({BANK_QUERY_CLAUSES})"
    emails_out = []

    with imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=_SSL_CTX) as M:
        M.login(cfg["email"], cfg["app_password"])
        # Open All Mail (or INBOX fallback) strictly READ-ONLY so nothing is ever marked read or altered
        typ, _ = M.select('"[Gmail]/All Mail"', readonly=True)
        if typ != "OK":
            M.select("INBOX", readonly=True)

        typ, data = M.uid("SEARCH", None, "X-GM-RAW", f'"{raw_query}"')
        if typ != "OK" or not data or not data[0]:
            # Standard IMAP fallback
            imap_since = since_date.strftime("%d-%b-%Y")
            typ, data = M.uid("SEARCH", None, "SINCE", imap_since)

        uids = data[0].split() if (data and data[0]) else []
        # Take most recent up to max_emails (if set) and batch-fetch in chunks of 40 for fast sync
        if max_emails and max_emails > 0:
            uids = uids[-max_emails:]
        uids = list(reversed(uids))

        for start_i in range(0, len(uids), 40):
            chunk = uids[start_i : start_i + 40]
            uid_seq = b",".join(chunk)
            # BODY.PEEK[] guarantees read-only fetch without setting \Seen flag
            ftyp, fdata = M.uid("FETCH", uid_seq, "(BODY.PEEK[])")
            if ftyp != "OK" or not fdata:
                continue
            for item in fdata:
                if not isinstance(item, tuple) or len(item) < 2 or not isinstance(item[1], (bytes, bytearray)):
                    continue
                raw_bytes = item[1]
                msg = email.message_from_bytes(raw_bytes)
                msg_id = str(msg.get("Message-ID") or hashlib.md5(raw_bytes[:512]).hexdigest()).strip()
                subj = _decode_mime_header(msg.get("Subject", ""))
                sender = _decode_mime_header(msg.get("From", ""))
                dt_hdr = msg.get("Date", "")
                try:
                    dt_obj = parsedate_to_datetime(dt_hdr)
                    if dt_obj.tzinfo is not None:
                        dt_obj = dt_obj.astimezone().replace(tzinfo=None)
                except Exception:
                    dt_obj = datetime.now()
                body = _extract_email_body(msg)
                emails_out.append({
                    "msg_id": msg_id,
                    "date": dt_obj,
                    "sender": sender,
                    "subject": subj,
                    "body": body,
                })
    return emails_out


# ============================================================
# 3. MODE B: OFFICIAL GOOGLE OAUTH 2.0 (STRICT gmail.readonly)
# ============================================================
def run_google_oauth_desktop_flow(client_secret_json: str, timeout_sec: int = 120) -> tuple[bool, str]:
    """Runs official Google Desktop OAuth 2.0 + PKCE flow with strict gmail.readonly scope and saves tokens to Keychain."""
    try:
        parsed = json.loads(client_secret_json)
        cfg = parsed.get("installed") or parsed.get("web") or parsed
        client_id = cfg["client_id"]
        client_secret = cfg.get("client_secret", "")
        auth_uri = cfg.get("auth_uri", "https://accounts.google.com/o/oauth2/v2/auth")
        token_uri = cfg.get("token_uri", "https://oauth2.googleapis.com/token")
    except Exception as e:
        return False, f"Invalid Google OAuth client_secret JSON: {e}"

    state = secrets.token_urlsafe(24)
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")

    result_box = {"code": None, "error": None, "state": None}

    class _OAuthCallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            result_box["code"] = (q.get("code") or [None])[0]
            result_box["error"] = (q.get("error") or [None])[0]
            result_box["state"] = (q.get("state") or [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            ok_html = (
                "<html><body style='background:#0B0F17;color:#F8FAFC;font-family:-apple-system,sans-serif;display:flex;"
                "align-items:center;justify-content:center;height:100vh;margin:0;'><div style='text-align:center;"
                "background:#111827;border:1px solid #334155;border-radius:16px;padding:32px 40px;'>"
                "<h2 style='color:#10B981;margin:0 0 8px 0;'>Read-Only Gmail Authorized</h2>"
                "<p style='color:#94A3B8;margin:0;'>You can close this tab and return to Wealth Ledger.</p>"
                "</div></body></html>"
            )
            self.wfile.write(ok_html.encode("utf-8"))

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), _OAuthCallbackHandler)
    port = server.server_port
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    server.timeout = timeout_sec

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GMAIL_READONLY_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    auth_url = f"{auth_uri}?{urllib.parse.urlencode(params)}"
    webbrowser.open(auth_url)

    try:
        server.handle_request()
    finally:
        server.server_close()

    if result_box["error"]:
        return False, f"Google OAuth error: {result_box['error']}"
    if not result_box["code"] or result_box["state"] != state:
        return False, "Authorization timed out or state mismatch. Please try again."

    # Exchange auth code for access + refresh token
    resp = requests.post(
        token_uri,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "code": result_box["code"],
            "code_verifier": code_verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
        timeout=15,
    )
    if resp.status_code != 200:
        return False, f"Token exchange failed ({resp.status_code}): {resp.text[:200]}"
    tok = resp.json()
    access_token = tok.get("access_token", "")
    refresh_token = tok.get("refresh_token", "")
    if not access_token or not refresh_token:
        return False, "Google did not return a refresh token. Try revoking previous access and authorizing again."

    # Fetch user email from Gmail profile
    prof = requests.get(
        "https://gmail.googleapis.com/gmail/v1/users/me/profile",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=10,
    )
    user_email = prof.json().get("emailAddress", "") if prof.status_code == 200 else ""

    ok, msg = _kc_save("oauth_config", {
        "email": user_email,
        "client_id": client_id,
        "client_secret": client_secret,
        "token_uri": token_uri,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": time.time() + int(tok.get("expires_in", 3500)) - 60,
    })
    if not ok:
        return False, msg
    return True, f"Authorized read-only Gmail API (`gmail.readonly`) for `{user_email}` and saved token in macOS Keychain."


def _get_valid_oauth_access_token() -> str:
    cfg = _kc_load("oauth_config")
    if not cfg or not cfg.get("refresh_token"):
        raise RuntimeError("No Google OAuth token found in macOS Keychain.")
    if cfg.get("access_token") and time.time() < float(cfg.get("expires_at", 0)):
        return cfg["access_token"]
    resp = requests.post(
        cfg.get("token_uri", "https://oauth2.googleapis.com/token"),
        data={
            "client_id": cfg["client_id"],
            "client_secret": cfg.get("client_secret", ""),
            "refresh_token": cfg["refresh_token"],
            "grant_type": "refresh_token",
        },
        timeout=15,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Failed to refresh Google OAuth token ({resp.status_code}). Please re-authorize.")
    tok = resp.json()
    cfg["access_token"] = tok["access_token"]
    cfg["expires_at"] = time.time() + int(tok.get("expires_in", 3500)) - 60
    _kc_save("oauth_config", cfg)
    return cfg["access_token"]


def _extract_gmail_api_body(payload: dict) -> str:
    plain_parts, html_parts = [], []

    def _walk(node):
        mime = node.get("mimeType", "")
        body_data = (node.get("body") or {}).get("data")
        if body_data and mime in ("text/plain", "text/html"):
            padded = body_data + "=" * (-len(body_data) % 4)
            decoded = base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
            if mime == "text/plain":
                plain_parts.append(decoded)
            else:
                html_parts.append(decoded)
        for child in node.get("parts") or []:
            _walk(child)

    _walk(payload or {})
    if plain_parts and len("\n".join(plain_parts).strip()) >= 30:
        return "\n".join(plain_parts).strip()
    if html_parts:
        return _html_to_text("\n".join(html_parts))
    return "\n".join(plain_parts).strip()


def fetch_bank_emails_oauth(since_date: datetime, max_emails: int = 250) -> list[dict]:
    """Fetches bank/card alert emails via official Gmail API (strict gmail.readonly scope)."""
    token = _get_valid_oauth_access_token()
    headers = {"Authorization": f"Bearer {token}"}
    after_str = since_date.strftime("%Y/%m/%d")
    q = f"after:{after_str} ({BANK_QUERY_CLAUSES})"

    list_resp = requests.get(
        "https://gmail.googleapis.com/gmail/v1/users/me/messages",
        headers=headers,
        params={"q": q, "maxResults": min(max_emails, 500)},
        timeout=15,
    )
    if list_resp.status_code != 200:
        raise RuntimeError(f"Gmail API list failed ({list_resp.status_code}): {list_resp.text[:200]}")
    msgs = list_resp.json().get("messages") or []

    emails_out = []
    for m in msgs[:max_emails]:
        r = requests.get(
            f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{m['id']}",
            headers=headers,
            params={"format": "full"},
            timeout=12,
        )
        if r.status_code != 200:
            continue
        item = r.json()
        hdrs = {h["name"].lower(): h["value"] for h in (item.get("payload") or {}).get("headers", [])}
        dt_ms = item.get("internalDate")
        if dt_ms:
            dt_obj = datetime.fromtimestamp(int(dt_ms) / 1000.0)
        else:
            dt_obj = datetime.now()
        emails_out.append({
            "msg_id": hdrs.get("message-id") or f"gmail-api-{m['id']}",
            "date": dt_obj,
            "sender": hdrs.get("from", ""),
            "subject": hdrs.get("subject", ""),
            "body": _extract_gmail_api_body(item.get("payload")),
        })
    return emails_out


# ============================================================
# 4. INDIAN BANK & CREDIT CARD ALERT EMAIL PARSER
# ============================================================
_IGNORE_SENDERS = [
    "mailers.hdfcbank",
    "offers.scapia.cards",
    "travel.scapia.cards",
    "protect@cred.club",
    "noreply@cred.club",
]

_IGNORE_PATTERNS = [
    r"\bOTP\b",
    r"ONE[\s-]TIME[\s-]PASSWORD",
    r"VERIFICATION CODE",
    r"LOGIN ALERT",
    r"COINS\s+STATEMENT",
    r"REWARDS\s+STATEMENT",
    r"CREDIT\s+CARD\s+(?:BILL\s+)?PAYMENT\s+WAS\s+SUCCESSFUL",
    r"STATEMENT\s+(?:IS\s+READY|GENERATED|FOR\s+YOUR)",
    r"PAYMENT\s+DUE\s+REMINDER",
    r"MINIMUM\s+AMOUNT\s+DUE",
    r"TRANSACTION\s+(?:DECLINED|FAILED|UNSUCCESSFUL|REVERSED\s+DUE)",
    r"COULD\s+NOT\s+BE\s+PROCESSED",
    r"WAS\s+DECLINED",
    r"INSUFFICIENT\s+FUNDS",
    r"E-STATEMENT",
    r"PROMOTIONAL|OFFER\s+VALID|PRE-APPROVED|LOAN\s+OFFER|APPLY\s+NOW",
    r"SUCCESSFULLY\s+SET\s+UP\s+DEVICE",
]

_AMT_RE = re.compile(r"(?:Rs\.?|INR|₹)\s*([\d,]+(?:\.\d{1,2})?)", re.I)


def _detect_email_source(sender: str, subject: str, body: str) -> str:
    txt = f"{sender} {subject} {body}".upper()
    matched_card = match_card_by_last4_or_text(text=txt)
    if matched_card:
        return f"{matched_card['name']} (Live Email)"
    if "SCAPIA" in txt or "FEDERAL BANK" in txt:
        return "Scapia Card (Live Email)"
    if "AXIS" in txt and ("CREDIT CARD" in txt or "FLIPKART" in txt):
        return "Axis Flipkart Card (Live Email)" if "FLIPKART" in txt else "Axis Credit Card (Live Email)"
    if "HDFC" in txt and ("SWIGGY HDFC" in txt or "CREDIT CARD" in txt):
        if "SWIGGY" in f"{subject} {body[:250]}".upper():
            return "HDFC Swiggy Card (Live Email)"
        return "HDFC Credit Card (Live Email)"
    if "AU BANK" in txt or "AU SMALL FINANCE" in txt:
        return "AU Bank Card (Live Email)"
    if "ICICI" in txt and "CREDIT CARD" in txt:
        return "ICICI Credit Card (Live Email)"
    if "SBI" in txt and ("SBI CARD" in txt or "CREDIT CARD" in txt):
        return "SBI Credit Card (Live Email)"
    if "KOTAK" in txt and "CREDIT CARD" in txt:
        return "Kotak Credit Card (Live Email)"
    if "AMEX" in txt or "AMERICAN EXPRESS" in txt:
        return "Amex Card (Live Email)"
    if "IDFC" in txt and "CREDIT CARD" in txt:
        return "IDFC Credit Card (Live Email)"
    if "HDFC" in txt:
        return "HDFC Bank (Live Email)"
    if "AXIS" in txt:
        return "Axis Bank (Live Email)"
    if "SBI" in txt:
        return "SBI Bank (Live Email)"
    if "ICICI" in txt:
        return "ICICI Bank (Live Email)"
    return "Bank Alert (Live Email)"


def _extract_email_merchant(body: str, subject: str) -> str:
    # 0. Scapia / structured label-value line format:
    #    "Merchant\n Eat Good Technologies Pvt In\n Not you?"
    m_scapia = re.search(
        r"(?:^|\n)\s*Merchant(?:\s+Name)?\s*(?:[:\-]\s*|\n\s*)([^\n]{2,80})",
        body,
        re.I,
    )
    if m_scapia:
        merch = re.sub(r"\s+", " ", m_scapia.group(1)).strip(" -:,.")
        if merch and not re.match(r"^(?:NOT\s+YOU|AMOUNT|DATE|CARD|₹|INR|RS)", merch, re.I):
            return merch[:110]

    clean = re.sub(r"\s+", " ", body).strip()

    # 1. HDFC UPI InstaAlert: "towards/to VPA ***********.brk@validhdfc (MUTUAL FUNDS ICCL) on 02-12-26"
    #    Allow dots inside VPAs (e.g. .brk@valid, .rzp@rxairtel) and capture parenthesized merchant name cleanly.
    m_hdfc_upi = re.search(
        r"(?:towards|to|by|from)\s+VPA\s+([^\s]+)\s*\(([^)]{2,90})\)",
        clean,
        re.I,
    )
    if m_hdfc_upi:
        vpa = m_hdfc_upi.group(1).strip()
        name = re.sub(r"\s+", " ", m_hdfc_upi.group(2)).strip()
        if name:
            return f"{name}-{vpa}"[:120]

    # 2. UPI without parentheses: "towards/to VPA xyz.abc@okaxis MERCHANT NAME on 03-12-26"
    m_vpa = re.search(
        r"(?:towards|to|by|from)\s+VPA\s+([^\n,;]{3,110}?)(?:\s+on\s+\d{1,2}[-/\s]|\s+Your\s+|\s+If\s+you|\s+Info|\s+Ref|\.\s+|$)",
        clean,
        re.I,
    )
    if m_vpa:
        raw_v = re.sub(r"\s+", " ", m_vpa.group(1)).strip(" -:,.")
        if raw_v:
            return raw_v[:120]

    patterns = [
        # Card spend: "at FLIPKART PAYMENTS on 03-12-2026" / "towards SWIGGY on"
        r"(?:\bat\b|\btowards\b|\bpaid\s+to\b)\s+([A-Za-z0-9\*\.\-\&\s/()]{3,85}?)(?:\s+on\s+\d{1,2}[-/\s]|\s+at\s+\d{2}:|\s+Avl|\s+Available|\s+Not\s+you|\.\s+|$)",
        # Credit: "from ACME CORP"
        r"\bfrom\s+([A-Za-z0-9\*\.\-\&\s@/()]{3,85}?)(?:\s+on\s+\d{1,2}[-/\s]|\s+Info|\s+Ref|\.\s+|$)",
        # Axis format: "Merchant Name: FLIPKART"
        r"Merchant(?:\s+Name)?\s*[:\-]\s*([A-Za-z0-9\*\.\-\&\s/]{3,65})",
    ]
    for pat in patterns:
        m = re.search(pat, clean, re.I)
        if m:
            merch = re.sub(r"\s+", " ", m.group(1)).strip(" -:,.")
            if merch and not re.match(r"^(?:YOUR|HDFC|AXIS|ACCOUNT|CARD|INR|RS)\b", merch, re.I):
                return merch[:110]
    return re.sub(r"\s+", " ", subject).strip()[:100]


def parse_bank_alert_email(em: dict) -> dict | None:
    """Parses a single Indian bank/card transaction alert email into a normalized transaction dict, or None if non-txn."""
    sender = str(em.get("sender") or "")
    subject = str(em.get("subject") or "")
    body = str(em.get("body") or "")
    full = f"{subject}\n{body}"
    full_u = full.upper()

    # Reject marketing/mailer/CRED bill-pay-confirmation senders
    sender_l = sender.lower()
    if any(ig in sender_l for ig in _IGNORE_SENDERS):
        return None

    # Reject OTPs, failed alerts, statements, promos
    for pat in _IGNORE_PATTERNS:
        if re.search(pat, full_u, re.I):
            return None

    # Must contain a transaction action verb
    is_debit = bool(re.search(
        r"\b(DEBITED|SPENT|PURCHASE|WITHDRAWN|PAID|USED\s+FOR|USING\s+YOUR\s+[\w\s]{0,30}CARD|CHARGED|SENT\s+FROM|UPI\s+TXN|SUCCESSFULLY\s+PAID)\b",
        full_u,
    ))
    is_credit = bool(re.search(
        r"\b(CREDITED|RECEIVED\s+IN|DEPOSITED|REFUND\s+OF|CASHBACK\s+OF|SALARY\s+CREDITED)\b",
        full_u,
    ))
    if not is_debit and not is_credit:
        return None

    # Prefer debit if text says "debited from your account and credited to ..."
    if is_debit and is_credit:
        d_pos = re.search(r"\b(DEBITED|SPENT|WITHDRAWN|PAID)\b", full_u)
        c_pos = re.search(r"\b(CREDITED|DEPOSITED|REFUND)\b", full_u)
        if d_pos and c_pos and d_pos.start() < c_pos.start():
            is_credit = False
        else:
            is_debit = False

    # Skip credit card payment received alerts (those are bill payments, not expenses)
    source = _detect_email_source(sender, subject, body)
    if "CARD" in source.upper() and is_credit and re.search(r"PAYMENT\s+RECEIVED|THANK\s+YOU\s+FOR\s+(?:YOUR\s+)?PAYMENT", full_u):
        return None

    # Extract transaction amount (first Rs/INR/₹ match in subject+body, ignoring Available Limit/Balance)
    body_no_bal = re.sub(
        r"(?:AVL\.?\s*BAL|AVAILABLE\s+(?:BALANCE|LIMIT|CREDIT\s+LIMIT)|TOTAL\s+LIMIT|CREDIT\s+LIMIT|CLOSING\s+BALANCE)[^\n]{0,40}",
        "",
        full,
        flags=re.I,
    )
    m_amt = _AMT_RE.search(body_no_bal)
    if not m_amt:
        return None
    try:
        amt = float(m_amt.group(1).replace(",", ""))
    except ValueError:
        return None
    if amt <= 0 or amt > 50_000_000:
        return None

    # Extract explicit transaction date if present, else email timestamp
    dt_val = em.get("date") or datetime.now()
    m_dt = re.search(r"\bon\s+(\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{1,2}\s+[A-Za-z]{3}\s+\d{2,4})", body, re.I)
    if m_dt:
        parsed_dt = pd.to_datetime(m_dt.group(1), dayfirst=True, errors="coerce")
        if not pd.isna(parsed_dt):
            dt_val = parsed_dt.to_pydatetime()

    merchant = _extract_email_merchant(body, subject)
    is_upi = "UPI" in full_u or "VPA" in full_u
    prefix = "UPI-" if (is_upi and not merchant.upper().startswith("UPI-")) else ""
    narration = f"{prefix}{merchant}".strip()

    return {
        "date": pd.Timestamp(dt_val.strftime("%Y-%m-%d")),
        "source": source,
        "narration": narration[:160],
        "withdrawal": round(amt, 2) if is_debit else 0.0,
        "deposit": round(amt, 2) if is_credit else 0.0,
        "msg_id": str(em.get("msg_id") or ""),
    }


def fetch_and_parse_live_gmail_txns(since_date: datetime, max_emails: int = 250) -> tuple[pd.DataFrame, dict]:
    """Fetches recent bank/card alert emails using active Keychain credentials (OAuth or IMAP) and returns (df, stats)."""
    status = get_gmail_connection_status()
    if not status["connected"]:
        raise RuntimeError("Gmail is not connected. Save an App Password or authorize Google OAuth first.")

    if status["mode"] == "oauth":
        raw_emails = fetch_bank_emails_oauth(since_date, max_emails=max_emails)
    else:
        raw_emails = fetch_bank_emails_imap(since_date, max_emails=max_emails)

    parsed_rows = []
    seen_ids = set()
    for em in raw_emails:
        mid = em.get("msg_id", "")
        if mid and mid in seen_ids:
            continue
        row = parse_bank_alert_email(em)
        if row:
            seen_ids.add(mid)
            parsed_rows.append(row)

    df = pd.DataFrame(parsed_rows) if parsed_rows else pd.DataFrame(columns=["date", "source", "narration", "withdrawal", "deposit", "msg_id"])
    return df, {
        "mode": status["mode"],
        "email": status["email"],
        "scanned_emails": len(raw_emails),
        "parsed_txns": len(df),
        "since": since_date.strftime("%d %b %Y"),
    }
