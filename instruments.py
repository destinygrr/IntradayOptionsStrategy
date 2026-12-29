# python/instruments.py
# Resolves Upstox instrument key for a given NIFTY strike + option type
# Fetches actual lot size from Upstox contracts API (never hardcoded)

from datetime import datetime
from decimal import Decimal

import requests

from config import Config

D = Decimal


def _normalize_expiry(value: str) -> str:
    """
    Accepts expiry in multiple formats and returns YYYY-MM-DD.
    runner.js may send '29-Dec-2026' or '2026-12-29' etc.
    """
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%b %d %Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"Cannot parse expiry date: '{value}'")


# Cached NIFTY expiry list — keyed by IST date string (one API fetch per day)
_EXPIRY_CACHE: dict[str, list[str]] = {}


def get_expiry_dates(token: str) -> list[str]:
    """
    Returns all NIFTY expiry dates (YYYY-MM-DD, sorted) from Upstox.
    The contracts API call is cached for the current IST day.
    """
    today = datetime.now(Config.IST).date().isoformat()
    if today in _EXPIRY_CACHE:
        return _EXPIRY_CACHE[today]

    response = requests.get(
        Config.UPSTOX_CONTRACT_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept"       : "application/json",
        },
        params={"instrument_key": Config.NIFTY_KEY},
        timeout=10,
    )
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "success":
        raise RuntimeError(
            f"Upstox contracts API returned status: {data.get('status')}"
        )

    expiries: set[str] = set()
    for c in data.get("data", []):
        raw = c.get("expiry")
        if not raw:
            continue
        try:
            expiries.add(_normalize_expiry(str(raw)))
        except ValueError:
            continue
    if not expiries:
        raise RuntimeError("Upstox contracts API returned no NIFTY expiries")

    result = sorted(expiries)
    _EXPIRY_CACHE[today] = result
    return result


def get_expiry_info(token: str) -> dict:
    """
    Returns today's expiry calendar status.

    is_expiry_day : True when today is a NIFTY expiry date
    nearest_expiry: nearest expiry on or after today
    next_expiry   : next expiry after today (next week on expiry day)
    """
    today = datetime.now(Config.IST).date().isoformat()
    expiries = get_expiry_dates(token)
    future = [e for e in expiries if e >= today]
    after  = [e for e in expiries if e > today]
    nearest = future[0] if future else None
    return {
        "today"         : today,
        "is_expiry_day" : nearest == today,
        "nearest_expiry": nearest,
        "next_expiry"   : after[0] if after else None,
    }


def resolve_instrument(
    strike: int,
    option_type: str,   # "CE" or "PE"
    expiry: str,        # raw string from signal JSON
    token: str,
) -> dict:
    """
    Calls Upstox v2 option contracts API and returns instrument details.

    Returns:
        {
            instrument_key : str    e.g. "NSE_FO|NIFTY2512925700CE"
            trading_symbol : str    e.g. "NIFTY 25 DEC 25700 CE"
            lot_size       : int    e.g. 75 (fetched live — not hardcoded)
            quantity       : int    lot_size * Config.LOTS
            expiry         : str    "YYYY-MM-DD"
            tick_size      : Decimal
        }
    """
    if option_type not in ("CE", "PE"):
        raise ValueError(f"Invalid option type: {option_type}")

    expiry_iso = _normalize_expiry(expiry)

    response = requests.get(
        Config.UPSTOX_CONTRACT_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept"       : "application/json",
        },
        params={
            "instrument_key": Config.NIFTY_KEY,
            "expiry_date"   : expiry_iso,
        },
        timeout=8,
    )
    response.raise_for_status()

    data = response.json()
    if data.get("status") != "success":
        raise RuntimeError(
            f"Upstox contracts API returned status: {data.get('status')}"
        )

    contracts = data.get("data", [])
    if not contracts:
        raise RuntimeError(
            f"No contracts found for NIFTY expiry {expiry_iso}"
        )

    # Filter for exact match: strike + option_type
    matches = [
        c for c in contracts
        if (
            c.get("underlying_key") == Config.NIFTY_KEY
            and c.get("segment") == "NSE_FO"
            and c.get("expiry") == expiry_iso
            and c.get("instrument_type") == option_type
            and D(str(c.get("strike_price", 0))) == D(str(strike))
        )
    ]

    if len(matches) == 0:
        raise ValueError(
            f"No contract found: NIFTY {expiry_iso} {strike} {option_type}"
        )
    if len(matches) > 1:
        raise ValueError(
            f"Multiple contracts matched: NIFTY {expiry_iso} {strike} {option_type}"
        )

    c        = matches[0]
    lot_size = int(c["lot_size"])

    if lot_size <= 0:
        raise ValueError(f"Invalid lot size from Upstox: {lot_size}")

    return {
        "instrument_key": c["instrument_key"],
        "trading_symbol": c["trading_symbol"],
        "lot_size"      : lot_size,
        "quantity"      : lot_size * Config.LOTS,
        "expiry"        : expiry_iso,
        "tick_size"     : D(str(c.get("tick_size", "0.05"))),
    }
