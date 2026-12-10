import json
import os
import re

USER_PROFILE_PATH = "user_profile.json"

DEFAULT_PROFILE = {
    "account_holder_names": [],
    "self_transfer_keywords": [],
    "employer_keywords": [],
    "statement_header_skip_tokens": [],
    "rent_amount_rules": [],
    "cards": [],
}

_LEGACY_CARD_DEFAULTS = {
    "swiggy_hdfc": ("HDFC Swiggy Card", "HDFC", True, "Food"),
    "axis_flipkart": ("Axis Flipkart Card", "AXIS", False, "Auto (Threshold)"),
    "scapia_federal": ("Scapia Card", "FEDERAL", False, "Auto (Threshold)"),
    "au_bank": ("AU Bank Card", "AU BANK", False, "Auto (Threshold)"),
}


def _normalize_card(card: dict) -> dict | None:
    if not isinstance(card, dict):
        return None
    name = str(card.get("name", "") or "").strip()
    bank = str(card.get("bank", "") or "").strip().upper()
    last4 = re.sub(r"[^0-9]", "", str(card.get("last4", "") or "").strip())[-4:]
    if not name and not last4 and not bank:
        return None
    if not name:
        name = f"{bank or 'Credit'} Card {last4}".strip()
    default_cat = str(card.get("default_category", "") or "Auto (Threshold)").strip() or "Auto (Threshold)"
    return {
        "name": name,
        "bank": bank,
        "last4": last4,
        "itemized_via_gmail": bool(card.get("itemized_via_gmail", False)),
        "default_category": default_cat,
    }


def _migrate_legacy_card_map(legacy_map: dict) -> list[dict]:
    """Converts legacy card_last4_map entries into the dynamic `cards` list format."""
    cards = []
    if not isinstance(legacy_map, dict):
        return cards
    for key, (default_name, bank, itemized, default_cat) in _LEGACY_CARD_DEFAULTS.items():
        val = legacy_map.get(key)
        if not val:
            continue
        vals = val if isinstance(val, list) else [val]
        for v in vals:
            l4 = re.sub(r"[^0-9]", "", str(v or "").strip())[-4:]
            if l4:
                cards.append({
                    "name": default_name,
                    "bank": bank,
                    "last4": l4,
                    "itemized_via_gmail": itemized,
                    "default_category": default_cat,
                })
    return cards


def load_user_profile() -> dict:
    """Loads optional gitignored local personal settings (names, dynamic credit cards, rent/employer rules)."""
    profile = {
        "account_holder_names": [],
        "self_transfer_keywords": [],
        "employer_keywords": [],
        "statement_header_skip_tokens": [],
        "rent_amount_rules": [],
        "cards": [],
    }
    if os.path.exists(USER_PROFILE_PATH):
        try:
            with open(USER_PROFILE_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for k in (
                    "account_holder_names",
                    "self_transfer_keywords",
                    "employer_keywords",
                    "statement_header_skip_tokens",
                    "rent_amount_rules",
                ):
                    if isinstance(raw.get(k), list):
                        profile[k] = raw[k]
                raw_cards = raw.get("cards")
                if isinstance(raw_cards, list) and raw_cards:
                    norm = [_normalize_card(c) for c in raw_cards]
                    profile["cards"] = [c for c in norm if c is not None]
                elif isinstance(raw.get("card_last4_map"), dict):
                    profile["cards"] = _migrate_legacy_card_map(raw["card_last4_map"])
        except Exception:
            pass
    return profile


def save_user_profile(profile: dict):
    """Persists personal profile & dynamic card definitions locally to gitignored `user_profile.json`."""
    clean_cards = []
    for c in profile.get("cards", []):
        nc = _normalize_card(c)
        if nc is not None:
            clean_cards.append(nc)

    clean_rent = []
    for r in profile.get("rent_amount_rules", []):
        if not isinstance(r, dict):
            continue
        item = {}
        kw = str(r.get("keyword", "") or "").strip()
        if kw:
            item["keyword"] = kw
        if r.get("exact_amount") not in (None, "", 0, 0.0):
            try:
                ea = float(r["exact_amount"])
                if ea > 0:
                    item["exact_amount"] = ea
            except (TypeError, ValueError):
                pass
        if r.get("min_amount") not in (None, "", 0, 0.0):
            try:
                ma = float(r["min_amount"])
                if ma > 0:
                    item["min_amount"] = ma
            except (TypeError, ValueError):
                pass
        if item:
            clean_rent.append(item)

    payload = {
        "account_holder_names": [str(x).strip() for x in profile.get("account_holder_names", []) if str(x).strip()],
        "self_transfer_keywords": [str(x).strip() for x in profile.get("self_transfer_keywords", []) if str(x).strip()],
        "employer_keywords": [str(x).strip() for x in profile.get("employer_keywords", []) if str(x).strip()],
        "statement_header_skip_tokens": [str(x).strip() for x in profile.get("statement_header_skip_tokens", []) if str(x).strip()],
        "rent_amount_rules": clean_rent,
        "cards": clean_cards,
    }
    with open(USER_PROFILE_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


def get_account_holder_names() -> list[str]:
    return [str(x).strip().upper() for x in load_user_profile().get("account_holder_names", []) if str(x).strip()]


def get_self_transfer_keywords() -> list[str]:
    return [str(x).strip().upper() for x in load_user_profile().get("self_transfer_keywords", []) if str(x).strip()]


def get_employer_keywords() -> list[str]:
    return [str(x).strip().upper() for x in load_user_profile().get("employer_keywords", []) if str(x).strip()]


def get_statement_header_skip_tokens() -> list[str]:
    return [
        str(x).strip().upper().replace(" ", "")
        for x in load_user_profile().get("statement_header_skip_tokens", [])
        if str(x).strip()
    ]


def get_rent_amount_rules() -> list[dict]:
    rules = load_user_profile().get("rent_amount_rules", [])
    return [r for r in rules if isinstance(r, dict)]


def get_cards() -> list[dict]:
    """Returns all configured credit cards as normalized dicts."""
    return load_user_profile().get("cards", [])


def get_itemized_gmail_cards() -> list[dict]:
    """Returns configured cards whose transactions are itemized via Gmail alerts."""
    return [c for c in get_cards() if c.get("itemized_via_gmail")]


def match_card_by_last4_or_text(last4: str = "", text: str = "") -> dict | None:
    """Finds the best matching configured card by exact last-4 digits or card name/bank tokens."""
    l4 = re.sub(r"[^0-9]", "", str(last4 or "").strip())[-4:]
    txt_u = str(text or "").upper()
    cards = get_cards()
    if l4:
        for c in cards:
            if c.get("last4") == l4:
                return c
    if txt_u:
        # 1. Exact last4 embedded in text (e.g., email body or CRED payee label)
        for c in cards:
            cl4 = c.get("last4", "")
            if cl4 and re.search(rf"\b{re.escape(cl4)}\b", txt_u):
                return c
        # 2. Match distinctive card name tokens (excluding generic words)
        generic = {"CARD", "BANK", "CREDIT", "DEBIT", "PAY", "THE", "LIMITED", "LTD"}
        for c in cards:
            cname_u = c.get("name", "").upper()
            toks = [t for t in re.split(r"[^A-Z0-9]+", cname_u) if len(t) >= 3 and t not in generic]
            if toks and all(t in txt_u for t in toks):
                return c
    return None


def get_card_last4(card_key: str) -> str:
    """Backwards-compatible lookup for common card keys from the dynamic `cards` list."""
    key_u = str(card_key or "").upper()
    for c in get_cards():
        hay = f"{c.get('name', '')} {c.get('bank', '')}".upper()
        if key_u == "SWIGGY_HDFC" and "SWIGGY" in hay:
            return c.get("last4", "")
        if key_u == "AXIS_FLIPKART" and "AXIS" in hay and "FLIPKART" in hay:
            return c.get("last4", "")
        if key_u == "SCAPIA_FEDERAL" and ("SCAPIA" in hay or "FEDERAL" in hay):
            return c.get("last4", "")
        if key_u == "AU_BANK" and ("AU BANK" in hay or c.get("bank", "").upper() == "AU"):
            return c.get("last4", "")
    return ""


def get_card_last4_list(card_key: str) -> list[str]:
    """Backwards-compatible multi-last4 lookup from the dynamic `cards` list."""
    key_u = str(card_key or "").upper()
    out = []
    for c in get_cards():
        hay = f"{c.get('name', '')} {c.get('bank', '')}".upper()
        l4 = c.get("last4", "")
        if not l4:
            continue
        if key_u == "SCAPIA_FEDERAL" and ("SCAPIA" in hay or "FEDERAL" in hay):
            out.append(l4)
        elif key_u == "SWIGGY_HDFC" and "SWIGGY" in hay:
            out.append(l4)
        elif key_u == "AXIS_FLIPKART" and "AXIS" in hay and "FLIPKART" in hay:
            out.append(l4)
        elif key_u == "AU_BANK" and ("AU BANK" in hay or c.get("bank", "").upper() == "AU"):
            out.append(l4)
    return out
