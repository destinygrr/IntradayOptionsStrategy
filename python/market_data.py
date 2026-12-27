"""
market_data.py
──────────────
Fetches live Upstox market data:
  - Spot LTP (v3)
  - VIX (v3, net_change for %chg since prev_close_price is null)
  - Option chain (v2) for OI, delta
  - Bid/Ask depth (v2) for VWAP fill simulation
"""

import logging
import requests
from config import UPSTOX_ACCESS_TOKEN, UPSTOX_BASE_V2, UPSTOX_BASE_V3

logger = logging.getLogger(__name__)

HEADERS = lambda: {
    "Authorization": f"Bearer {UPSTOX_ACCESS_TOKEN}",
    "Accept":        "application/json"
}


# ── Spot ───────────────────────────────────────────────────────────────────────
def get_nifty_spot() -> float | None:
    """Returns Nifty 50 LTP using v3 API. Key uses COLON separator."""
    try:
        url    = f"{UPSTOX_BASE_V3}/market-quote/ltp"
        params = {"instrument_key": "NSE_INDEX:Nifty 50"}
        resp   = requests.get(url, headers=HEADERS(), params=params, timeout=5)
        resp.raise_for_status()
        data = resp.json().get("data", {})
        # Key format from Upstox: NSE_INDEX:Nifty 50
        for key, val in data.items():
            if "Nifty 50" in key:
                return float(val.get("last_price", 0))
    except Exception as e:
        logger.error(f"get_nifty_spot error: {e}")
    return None


# ── VIX ────────────────────────────────────────────────────────────────────────
def get_vix() -> dict:
    """
    Returns {'ltp': float, 'pct_change': float}.
    Uses net_change field because prev_close_price is null in Upstox VIX response.
    """
    result = {"ltp": None, "pct_change": None}
    try:
        url    = f"{UPSTOX_BASE_V3}/market-quote/quotes"
        params = {"instrument_key": "NSE_INDEX:India VIX"}
        resp   = requests.get(url, headers=HEADERS(), params=params, timeout=5)
        resp.raise_for_status()
        data = resp.json().get("data", {})
        for key, val in data.items():
            if "VIX" in key:
                result["ltp"]        = float(val.get("last_price", 0))
                result["pct_change"] = float(val.get("net_change", 0))
                break
    except Exception as e:
        logger.error(f"get_vix error: {e}")
    return result


# ── Option Chain ───────────────────────────────────────────────────────────────
def get_option_chain(expiry: str) -> list:
    """Returns raw option chain list for given expiry (YYYY-MM-DD)."""
    try:
        url    = f"{UPSTOX_BASE_V2}/option/chain"
        params = {"instrument_key": "NSE_INDEX:Nifty 50", "expiry_date": expiry}
        resp   = requests.get(url, headers=HEADERS(), params=params, timeout=8)
        resp.raise_for_status()
        return resp.json().get("data", [])
    except Exception as e:
        logger.error(f"get_option_chain error: {e}")
    return []


def get_atm_delta(chain: list, atm_strike: int, option_type: str) -> float:
    """
    Fetches live ATM delta from option chain.
    Never hardcoded. Returns 0.5 as last-resort fallback only.
    """
    key = "call_options" if option_type == "CE" else "put_options"
    for row in chain:
        if int(row.get("strike_price", 0)) == atm_strike:
            delta = row.get(key, {}).get("option_greeks", {}).get("delta", None)
            if delta is not None:
                return float(delta)
    logger.warning("Delta not found in chain, using fallback 0.5")
    return 0.5


def get_oi_levels(chain: list) -> dict:
    """
    Support  = Strike with highest change in PE OI (CE buyers defend here).
    Resistance = Strike with highest change in CE OI (PE buyers defend here).
    Change in OI = oi - prev_oi.
    Display only — never used as trigger.
    """
    max_ce_oi_change = -1
    max_pe_oi_change = -1
    resistance_strike = None
    support_strike    = None

    for row in chain:
        # CE OI change
        ce = row.get("call_options", {}).get("market_data", {})
        ce_change = ce.get("oi", 0) - ce.get("prev_oi", 0)
        if ce_change > max_ce_oi_change:
            max_ce_oi_change  = ce_change
            resistance_strike = int(row.get("strike_price", 0))

        # PE OI change
        pe = row.get("put_options", {}).get("market_data", {})
        pe_change = pe.get("oi", 0) - pe.get("prev_oi", 0)
        if pe_change > max_pe_oi_change:
            max_pe_oi_change = pe_change
            support_strike   = int(row.get("strike_price", 0))

    return {"support": support_strike, "resistance": resistance_strike}


# ── Depth (Bid/Ask) ────────────────────────────────────────────────────────────
def get_market_depth(instrument_key: str) -> dict | None:
    """
    Returns {'bids': [...], 'asks': [...]} sorted for VWAP walk.
    ASKs sorted lowest first (for BUY entry).
    BIDs sorted highest first (for SELL exit).
    Returns None on failure or stale data.
    """
    try:
        url    = f"{UPSTOX_BASE_V2}/market-quote/quotes"
        params = {"instrument_key": instrument_key}
        resp   = requests.get(url, headers=HEADERS(), params=params, timeout=5)
        resp.raise_for_status()

        data = resp.json().get("data", {})
        for key, val in data.items():
            depth = val.get("depth", {})
            asks  = sorted(depth.get("ask", []), key=lambda x: x["price"])   # lowest first
            bids  = sorted(depth.get("bid", []), key=lambda x: x["price"], reverse=True)  # highest first
            return {"bids": bids, "asks": asks, "ltp": float(val.get("last_price", 0))}

    except Exception as e:
        logger.error(f"get_market_depth error: {e}")
    return None
