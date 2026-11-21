"""Phone numbers: find one in free text and normalise it to E.164 (+21699123456)."""

import re

TUNISIA_PREFIX = "216"
# Tunisian national numbers have 8 digits and start with 2-5 (mobile) or 7-9 (landline / special); 0 and 1 are never leading.
_TN_START = "[2-57-9]"

# Order matters: international forms first, so "+216 99 123 456" is not read as the bare number "99 123 456".
_CANDIDATES = [
    re.compile(r"(?<![\w+])(?:\+|00)\d{1,3}(?:[ .-]?\d){6,12}(?!\d)"),  # +216 99 123 456, 00216 99.123.456, +33 6 12 34 56 78
    re.compile(rf"(?<![\d+./-]){_TN_START}\d{{7}}(?![\d])"),  # 99123456
    re.compile(rf"(?<![\d+./-]){_TN_START}\d ?\d{{3}} ?\d{{3}}(?!\d)"),  # 99 123 456
    re.compile(rf"(?<![\d+./-]){_TN_START}\d ?\d{{2}} ?\d{{2}} ?\d{{2}}(?!\d)"),  # 99 12 34 56
]
# "20 000 000 dinars", "50000000 TND": an amount, not a phone number.
_CURRENCY_AFTER = re.compile(r"\s*(?:tnd|dt|dinars?|eur|euros?|usd|gbp|€|\$|£|دينار)", re.IGNORECASE)
_TRUNK = re.compile(r"[\s.\-()]")


def normalize_phone(raw: str) -> str | None:
    """E.164 form of `raw`, or None when it is not a plausible number.

    Accepts "+216 99 123 456", "00216 99123456", a bare Tunisian "99 123 456" and other international "+33 6 12 34 56 78".
    """
    compact = _TRUNK.sub("", raw or "")
    if compact.startswith("00"):
        compact = "+" + compact[2:]
    if compact.startswith("+"):
        digits = compact[1:]
        if not digits.isdigit() or digits.startswith("0"):
            return None
        if digits.startswith(TUNISIA_PREFIX):
            return f"+{digits}" if re.fullmatch(rf"{TUNISIA_PREFIX}{_TN_START}\d{{7}}", digits) else None
        return f"+{digits}" if 8 <= len(digits) <= 15 else None
    if re.fullmatch(rf"{_TN_START}\d{{7}}", compact):
        return f"+{TUNISIA_PREFIX}{compact}"
    return None


def extract_phone(text: str) -> tuple[str | None, str]:
    """First phone number in `text` as (E.164, text with the number blanked out).

    The number is blanked so the other extractors cannot read its digits as a date, a budget or a traveller count."""
    for pattern in _CANDIDATES:
        for match in pattern.finditer(text):
            if _CURRENCY_AFTER.match(text, match.end()):
                continue
            phone = normalize_phone(match.group())
            if phone:
                return phone, f"{text[:match.start()]} {text[match.end():]}".strip()
    return None, text


def mask_phone(phone: str) -> str:
    """For logs: "+21699123456" -> "+216*****456"."""
    return f"{phone[:4]}{'*' * max(len(phone) - 7, 0)}{phone[-3:]}" if len(phone) > 7 else "***"
