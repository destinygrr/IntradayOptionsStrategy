"""
instruments.py
──────────────
Resolves Upstox instrument_key for a NIFTY options contract.
Fetches lot size LIVE from Upstox contracts API.
Lot size 65 is a fallback ONLY — never hardcoded for real logic.
"""

import logging
import requests
from config import UPSTOX_ACCESS_TOKEN, UPSTOX_BASE_V2, LOT_SIZE_FALLBACK

logger = logging.getLogger(__name__)


def get_instrument_key(strike: int, option_type: str, expiry: str) -> str | None:
    """
    Builds and validates instrument_key for given NIFTY option.
    expiry format: YYYY-MM-DD
    option_type: CE or PE
    Returns instrument_key string or None on failure.
    """
    try:
        url    = f"{UPSTOX_BASE_V2}/option/chain"
        params = {
            "instrument_key": "NSE_INDEX:Nifty 50",
            "expiry_date":    expiry
        }
        headers = {
            "Authorization": f"Bearer {UPSTOX_ACCESS_TOKEN}",
            "Accept":        "application/json"
        }
        resp = requests.get(url, headers=headers, params=params, timeout=8)
        resp.raise_for_status()

        chain = resp.json().get("data", [])
        for row in chain:
            if int(row.get("strike_price", 0)) == int(strike):
                key_field = "call_options" if option_type == "CE" else "put_options"
                opt = row.get(key_field, {})
                ikey = opt.get("instrument_key", "")
                if ikey:
                    logger.info(f"Resolved instrument_key: {ikey}")
                    return ikey

        logger.warning(f"Strike {strike}{option_type} not found in chain for expiry {expiry}.")
        return None

    except Exception as e:
        logger.error(f"get_instrument_key error: {e}")
        return None


def get_lot_size(instrument_key: str) -> int:
    """
    Fetches live lot size from Upstox contracts API.
    Returns LOT_SIZE_FALLBACK (65) if fetch fails.
    """
    try:
        url     = f"{UPSTOX_BASE_V2}/instruments/master"
        headers = {
            "Authorization": f"Bearer {UPSTOX_ACCESS_TOKEN}",
            "Accept":        "application/json"
        }
        params = {"instrument_key": instrument_key}
        resp   = requests.get(url, headers=headers, params=params, timeout=8)
        resp.raise_for_status()

        data = resp.json().get("data", [])
        if data:
            lot_size = int(data[0].get("lot_size", LOT_SIZE_FALLBACK))
            logger.info(f"Live lot size fetched: {lot_size}")
            return lot_size

    except Exception as e:
        logger.error(f"get_lot_size error: {e}. Using fallback {LOT_SIZE_FALLBACK}.")

    return LOT_SIZE_FALLBACK


def get_atm_strike(spot: float) -> int:
    """Rounds spot price to nearest 50 to get ATM strike."""
    return int(round(spot / 50) * 50)
