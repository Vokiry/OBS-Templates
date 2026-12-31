"""Donation goal parsing and calculation service."""

import math
import re


def parse_amount(val) -> float:
    """Extract numeric float from strings like '500 ₽', '1 500,50 RUB', '1,500.50 USD', or raw numbers."""
    if val is None or isinstance(val, bool):
        return 0.0
    if isinstance(val, (int, float)):
        num = float(val)
        return num if math.isfinite(num) else 0.0
    s = re.sub(r"\s+", "", str(val))
    # Extract the numeric token containing digits, commas, and dots
    token_match = re.search(r"[-+]?\d[\d.,]*|[-+]?[.,]\d+", s)
    if not token_match:
        return 0.0
    num_str = token_match.group(0).rstrip(".,")
    if not num_str or num_str in ("+", "-"):
        return 0.0
    if "," in num_str and "." in num_str:
        # Whichever separator comes last is the decimal point; the other is thousands separator
        if num_str.rfind(".") > num_str.rfind(","):
            num_str = num_str.replace(",", "")
        else:
            num_str = num_str.replace(".", "").replace(",", ".")
    elif "," in num_str:
        # Multiple commas like 1,000,000 -> thousands separators;
        # Single comma matching X,XXX (e.g. $1,000) -> thousands separator; otherwise decimal (RU/EU)
        if num_str.count(",") > 1 or re.fullmatch(r"[-+]?[1-9]\d{0,2},\d{3}", num_str):
            num_str = num_str.replace(",", "")
        else:
            num_str = num_str.replace(",", ".")
    elif num_str.count(".") > 1:
        num_str = num_str.replace(".", "")

    try:
        num = float(num_str)
        return num if math.isfinite(num) else 0.0
    except ValueError:
        return 0.0
