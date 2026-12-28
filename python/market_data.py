# python/market_data.py
# Fetches 5-level bid/ask market depth from Upstox v3 REST API
# Used by paper_broker.py for realistic fill simulation

from datetime import datetime, timezone
from decimal import Decimal

import requests

from config import Config

D = Decimal


class MarketDepthError(Exception):
    """Raised when market depth cannot be fetched or is invalid."""
    pass


class MarketData:

    def __init__(self, token: str):
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept"       : "application/json",
        })

    def get_depth(self, instrument_key: str) -> dict:
        """
        Fetches full market quote including 5-level bid/ask depth.

        Returns:
            {
                bids      : list of (price: Decimal, qty: int) sorted HIGH→LOW
                asks      : list of (price: Decimal, qty: int) sorted LOW→HIGH
                ltp       : Decimal
                timestamp : datetime (IST-aware)
            }

        Raises MarketDepthError if data is stale, crossed or empty.
        """
        try:
            resp = self._session.get(
                Config.UPSTOX_DEPTH_URL,
                params={"instrument_key": instrument_key},
                timeout=5,
            )
            resp.raise_for_status()
        except requests.RequestException as e:
            raise MarketDepthError(f"Upstox API request failed: {e}") from e

        payload = resp.json()

        if payload.get("status") != "success":
            raise MarketDepthError(
                f"Upstox returned non-success status: {payload.get('status')}"
            )

        # Upstox v3 response: data is a dict keyed by instrument_key
        data_map = payload.get("data", {})

        # Find our instrument in the response
        quote = None
        for key, item in data_map.items():
            if (
                item.get("instrument_token") == instrument_key
                or key == instrument_key
                or key.replace(":", "|") == instrument_key
            ):
                quote = item
                break

        if quote is None:
            raise MarketDepthError(
                f"Instrument {instrument_key} not found in Upstox response"
            )

        # Parse timestamp and check freshness
        raw_ts = quote.get("timestamp") or quote.get("last_trade_time")
        if raw_ts:
            try:
                ts = datetime.fromisoformat(str(raw_ts))
                # Make timezone-aware if naive
                if ts.tzinfo is None:
                    from zoneinfo import ZoneInfo
                    ts = ts.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
                now_utc = datetime.now(timezone.utc)
                age_s = (now_utc - ts.astimezone(timezone.utc)).total_seconds()
                if age_s > 10:
                    raise MarketDepthError(
                        f"Stale market data: {age_s:.0f}s old"
                    )
            except (ValueError, TypeError):
                pass  # Cannot parse timestamp — proceed cautiously

        # Parse LTP
        ltp_raw = quote.get("last_price") or quote.get("ltp") or 0
        ltp = D(str(ltp_raw))

        # Parse depth
        depth = quote.get("depth", {})
        raw_bids = depth.get("buy", [])
        raw_asks = depth.get("sell", [])

        bids = sorted(
            [
                (D(str(x["price"])), int(x["quantity"]))
                for x in raw_bids
                if x.get("price", 0) > 0 and x.get("quantity", 0) > 0
            ],
            reverse=True,       # Highest bid first
        )

        asks = sorted(
            [
                (D(str(x["price"])), int(x["quantity"]))
                for x in raw_asks
                if x.get("price", 0) > 0 and x.get("quantity", 0) > 0
            ],
        )                        # Lowest ask first

        if not bids:
            raise MarketDepthError("No valid bid levels in market depth")
        if not asks:
            raise MarketDepthError("No valid ask levels in market depth")

        # Sanity check: best ask must be >= best bid
        if asks[0][0] < bids[0][0]:
            raise MarketDepthError(
                f"Crossed market: best ask {asks[0][0]} < best bid {bids[0][0]}"
            )

        return {
            "bids"     : bids,
            "asks"     : asks,
            "ltp"      : ltp,
            "timestamp": raw_ts,
            "source"   : "rest",
        }

    def get_ltp(self, instrument_key: str) -> Decimal:
        """Convenience wrapper — returns LTP only."""
        depth = self.get_depth(instrument_key)
        return depth["ltp"]

    def get_best_bid(self, instrument_key: str) -> Decimal:
        """Returns best (highest) bid price only."""
        depth = self.get_depth(instrument_key)
        return depth["bids"][0][0]


def format_depth(depth: dict) -> str:
    """
    Compact JSON of the full 5-level book — stored in the journal CSV
    so every paper fill can be verified against the book that made it.
    """
    import json

    return json.dumps(
        {
            "source" : depth.get("source", ""),
            "ltp"    : str(depth.get("ltp", "")),
            "bids"   : [[str(p), int(q)] for p, q in depth.get("bids", [])],
            "asks"   : [[str(p), int(q)] for p, q in depth.get("asks", [])],
        },
        separators=(",", ":"),
    )
