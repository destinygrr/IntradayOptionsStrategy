"""
cost_model.py
─────────────
Fetches round-trip charges from Upstox /v2/charges/brokerage API once at startup.
Falls back to precise local calculation if API fails or token is missing.

Auth: Requires UPSTOX_ACCESS_TOKEN (confirmed Q1).
"""

import logging
import requests
from config import UPSTOX_ACCESS_TOKEN, UPSTOX_BASE_V2

logger = logging.getLogger(__name__)

# ── Upstox NIFTY Options intraday charge rates (confirmed until 31 Dec 2026) ──
BROKERAGE_PER_ORDER  = 10.0          # ₹10 per order
STT_SELL_RATE        = 0.0005        # 0.05% on sell side premium
EXC_TRANS_RATE       = 0.0003503     # 0.03503% both sides
STAMP_BUY_RATE       = 0.00003       # 0.003% buy side only
SEBI_RATE            = 0.000001      # 0.0001% both sides
GST_RATE             = 0.18          # 18% on brokerage + exchange + SEBI


class CostModel:
    """
    Usage:
        from cost_model import cost_model
        charges = cost_model.get_round_trip_charges(qty, buy_price, sell_price=None, instrument_token=None)
    """

    def __init__(self):
        self._cached_charges = None   # filled at startup if API works
        logger.info("CostModel initialized.")

    # ── Public Method ──────────────────────────────────────────────────────────
    def get_round_trip_charges(
        self,
        qty: int,
        buy_price: float,
        sell_price: float = None,
        instrument_token: str = None
    ) -> float:
        """
        Returns estimated total round-trip charges (₹).
        If sell_price is None (entry-time estimate), uses buy_price * 1.0 as placeholder.
        """
        if sell_price is None:
            sell_price = buy_price  # symmetric estimate at entry time

        # Try API first
        if UPSTOX_ACCESS_TOKEN and instrument_token:
            api_result = self._fetch_api_charges(instrument_token, qty, buy_price, sell_price)
            if api_result is not None:
                return api_result

        # Fallback to manual
        return self._calculate_manual(qty, buy_price, sell_price)

    # ── API Fetch ──────────────────────────────────────────────────────────────
    def _fetch_api_charges(
        self,
        instrument_token: str,
        qty: int,
        buy_price: float,
        sell_price: float
    ):
        """
        Calls GET /v2/charges/brokerage for BUY leg, then SELL leg.
        Returns combined total or None on any failure.
        """
        try:
            headers = {
                "Authorization": f"Bearer {UPSTOX_ACCESS_TOKEN}",
                "Accept": "application/json"
            }

            total = 0.0
            for txn, price in [("BUY", buy_price), ("SELL", sell_price)]:
                params = {
                    "instrument_token": instrument_token,
                    "quantity":         int(qty),
                    "product":          "I",           # Intraday
                    "transaction_type": txn,
                    "price":            float(price)
                }
                resp = requests.get(
                    f"{UPSTOX_BASE_V2}/charges/brokerage",
                    headers=headers,
                    params=params,
                    timeout=5
                )
                if resp.status_code == 200:
                    data = resp.json().get("data", {})
                    # Upstox returns total_charges per leg
                    total += float(data.get("total_charges", 0))
                else:
                    logger.warning(
                        f"CostModel API [{txn}] HTTP {resp.status_code}: {resp.text[:200]}"
                    )
                    return None  # fall through to manual

            logger.info(f"CostModel API round-trip charges: ₹{total:.2f}")
            return total

        except Exception as e:
            logger.error(f"CostModel API exception: {e}")
            return None

    # ── Manual Fallback ────────────────────────────────────────────────────────
    def _calculate_manual(self, qty: int, buy_price: float, sell_price: float) -> float:
        """
        Precise manual charge calculation per Upstox NIFTY options intraday rules.
        """
        buy_value  = qty * buy_price
        sell_value = qty * sell_price
        turnover   = buy_value + sell_value

        brokerage  = BROKERAGE_PER_ORDER * 2           # ₹10 × 2 orders (buy + sell)
        stt        = sell_value * STT_SELL_RATE         # sell side only
        exc_trans  = turnover   * EXC_TRANS_RATE        # both sides
        stamp      = buy_value  * STAMP_BUY_RATE        # buy side only
        sebi       = turnover   * SEBI_RATE             # both sides
        gst        = (brokerage + exc_trans + sebi) * GST_RATE

        total = brokerage + stt + exc_trans + stamp + sebi + gst
        logger.info(
            f"CostModel manual: brok={brokerage:.2f} stt={stt:.2f} "
            f"exc={exc_trans:.4f} stamp={stamp:.4f} sebi={sebi:.4f} "
            f"gst={gst:.4f} → TOTAL ₹{total:.2f}"
        )
        return total


# ── Singleton ──────────────────────────────────────────────────────────────────
cost_model = CostModel()
