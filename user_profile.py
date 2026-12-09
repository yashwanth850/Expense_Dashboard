import json
import os

USER_PROFILE_PATH = "user_profile.json"

DEFAULT_PROFILE = {
    "account_holder_names": [],
    "self_transfer_keywords": [],
    "employer_keywords": [],
    "statement_header_skip_tokens": [],
    "rent_amount_rules": [],
    "card_last4_map": {
        "swiggy_hdfc": "",
        "axis_flipkart": "",
        "scapia_federal": [],
        "au_bank": "",
    },
}


def load_user_profile() -> dict:
    """Loads optional gitignored local personal settings (names, card last-4 digits, rent/employer rules)."""
    profile = {
        **DEFAULT_PROFILE,
        "card_last4_map": dict(DEFAULT_PROFILE["card_last4_map"]),
    }
    if os.path.exists(USER_PROFILE_PATH):
        try:
            with open(USER_PROFILE_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if k == "card_last4_map" and isinstance(v, dict):
                        profile["card_last4_map"].update(v)
                    else:
                        profile[k] = v
        except Exception:
            pass
    return profile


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


def get_card_last4(card_key: str) -> str:
    val = load_user_profile().get("card_last4_map", {}).get(card_key, "")
    return str(val or "").strip()


def get_card_last4_list(card_key: str) -> list[str]:
    val = load_user_profile().get("card_last4_map", {}).get(card_key, [])
    if isinstance(val, str):
        return [val.strip()] if val.strip() else []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return []
