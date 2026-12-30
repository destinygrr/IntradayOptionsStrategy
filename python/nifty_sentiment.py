# ─── nifty_sentiment.py ───────────────────────────────────────────────────────
# One-file Nifty sentiment signal for any Upstox + Python repo.
# Copy this file into the other repo root. No other file is needed.
#
#   from nifty_sentiment import get_nifty_sentiment
#   print(get_nifty_sentiment())        # e.g. "very bullish"
#
# It needs the env var UPSTOX_TOKEN (same token the bot already uses).
import logging
import os

import requests

UPSTOX_API_BASE = "https://api.upstox.com/v2"

# Nifty 50 constituent instrument keys (from PINAKA config.py).
NIFTY50_INSTRUMENT_KEYS = [
    "NSE_EQ|INE423A01024",   # Adani Enterprises
    "NSE_EQ|INE742F01042",   # Adani Ports & SEZ
    "NSE_EQ|INE437A01024",   # Apollo Hospitals
    "NSE_EQ|INE021A01026",   # Asian Paints
    "NSE_EQ|INE238A01034",   # Axis Bank
    "NSE_EQ|INE917I01010",   # Bajaj Auto
    "NSE_EQ|INE296A01032",   # Bajaj Finance
    "NSE_EQ|INE918I01026",   # Bajaj Finserv
    "NSE_EQ|INE263A01024",   # Bharat Electronics (BEL)
    "NSE_EQ|INE397D01024",   # Bharti Airtel
    "NSE_EQ|INE118H01025",   # BSE Ltd
    "NSE_EQ|INE059A01026",   # Cipla
    "NSE_EQ|INE522F01014",   # Coal India
    "NSE_EQ|INE089A01031",   # Dr. Reddy's Laboratories
    "NSE_EQ|INE066A01021",   # Eicher Motors
    "NSE_EQ|INE758T01015",   # Eternal (Zomato)
    "NSE_EQ|INE047A01021",   # Grasim Industries
    "NSE_EQ|INE860A01027",   # HCL Technologies
    "NSE_EQ|INE040A01034",   # HDFC Bank
    "NSE_EQ|INE795G01014",   # HDFC Life Insurance
    "NSE_EQ|INE038A01020",   # Hindalco Industries
    "NSE_EQ|INE030A01027",   # Hindustan Unilever
    "NSE_EQ|INE090A01021",   # ICICI Bank
    "NSE_EQ|INE646L01027",   # IndiGo (InterGlobe Aviation)
    "NSE_EQ|INE009A01021",   # Infosys
    "NSE_EQ|INE154A01025",   # ITC
    "NSE_EQ|INE758E01017",   # Jio Financial Services
    "NSE_EQ|INE019A01038",   # JSW Steel
    "NSE_EQ|INE237A01036",   # Kotak Mahindra Bank
    "NSE_EQ|INE018A01030",   # Larsen & Toubro
    "NSE_EQ|INE101A01026",   # Mahindra & Mahindra
    "NSE_EQ|INE585B01010",   # Maruti Suzuki
    "NSE_EQ|INE027H01010",   # Max Healthcare
    "NSE_EQ|INE239A01024",   # Nestle India
    "NSE_EQ|INE733E01010",   # NTPC
    "NSE_EQ|INE752E01010",   # Power Grid Corporation
    "NSE_EQ|INE002A01018",   # Reliance Industries
    "NSE_EQ|INE123W01016",   # SBI Life Insurance
    "NSE_EQ|INE217B01036",   # Shriram Finance
    "NSE_EQ|INE062A01020",   # State Bank of India
    "NSE_EQ|INE044A01036",   # Sun Pharmaceutical Industries
    "NSE_EQ|INE467B01029",   # TCS
    "NSE_EQ|INE192R01011",   # Tata Consumer Products
    "NSE_EQ|INE155A01022",   # Tata Motors Passenger Vehicles (TMPV)
    "NSE_EQ|INE081A01020",   # Tata Steel
    "NSE_EQ|INE669C01036",   # Tech Mahindra
    "NSE_EQ|INE280A01028",   # Titan Company
    "NSE_EQ|INE849A01020",   # Trent
    "NSE_EQ|INE481G01011",   # UltraTech Cement
    "NSE_EQ|INE075A01022",   # Wipro
]


def evaluate_nifty_sentiment_from_advance_count(advances) -> str:
    """Turn the count of advancing Nifty 50 stocks into a word."""
    if advances is None or (isinstance(advances, float) and advances != advances):
        return "neutral"
    if advances >= 39:
        return "very bullish"
    if advances >= 29:
        return "bullish"
    if advances >= 23:
        return "neutral"
    if advances >= 13:
        return "bearish"
    return "very bearish"


def fetch_breadth(token: str = ""):
    """Count Nifty 50 advances and declines from Upstox quotes.
    Returns {advances, declines, ratio, total} or None on error."""
    token = token or os.getenv("UPSTOX_TOKEN", "")
    try:
        resp = requests.get(
            f"{UPSTOX_API_BASE}/market-quote/quotes",
            params={"instrument_key": ",".join(NIFTY50_INSTRUMENT_KEYS)},
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
            },
            timeout=15,
        )
        if resp.status_code != 200:
            logging.warning(f"breadth HTTP {resp.status_code}")
            return None
        data = resp.json().get("data", {}) or {}
        advances = 0
        declines = 0
        for quote in data.values():
            last_price = quote.get("last_price", 0) or 0
            net_change = quote.get("net_change")
            ohlc = quote.get("ohlc") or {}
            if net_change is not None and last_price:
                prev_close = last_price - net_change
            else:
                prev_close = ohlc.get("close", 0) or quote.get("close", 0) or 0
            if prev_close == 0 or last_price == 0:
                continue
            if last_price > prev_close:
                advances += 1
            elif last_price < prev_close:
                declines += 1
        total = advances + declines
        ratio = advances / declines if declines > 0 else float(advances)
        logging.info(
            f"Breadth: {advances}↑ {declines}↓ ratio={ratio:.2f} "
            f"(resolved {len(data)}/{len(NIFTY50_INSTRUMENT_KEYS)} keys)"
        )
        return {
            "advances": advances,
            "declines": declines,
            "ratio": round(ratio, 2),
            "total": total,
        }
    except Exception as e:
        logging.error(f"fetch_breadth error: {e}")
        return None


def get_nifty_sentiment(token: str = "") -> str:
    """One call: returns 'very bullish' / 'bullish' / 'neutral' /
    'bearish' / 'very bearish'. Returns 'neutral' if the data fails."""
    breadth = fetch_breadth(token) or {}
    return evaluate_nifty_sentiment_from_advance_count(breadth.get("advances"))
