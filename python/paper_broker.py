"""
paper_broker.py
───────────────
Simulates realistic fills using Upstox depth data.
BUY  = walk ASK levels lowest first  → VWAP
SELL = walk BID levels highest first → VWAP

Spread > 1% at ENTRY = reject (InsufficientLiquidity).
No spread check on EXIT.
Never invent a fill — if liquidity is insufficient, return None (retry next tick).
"""

import logging
from config import LOT_SIZE_FALLBACK

logger = logging.getLogger(__name__)

SPREAD_REJECT_PCT = 0.01   # 1% max spread at entry


class PaperBroker:

    @staticmethod
    def _vwap_fill(levels: list, qty_needed: int) -> float | None:
        """
        Walks through bid or ask levels filling qty_needed lots.
        Returns VWAP fill price or None if insufficient liquidity.
        """
        filled_qty   = 0
        filled_value = 0.0

        for level in levels:
            price     = float(level.get("price", 0))
            available = int(level.get("quantity", 0))

            if price <= 0 or available <= 0:
                continue

            take = min(available, qty_needed - filled_qty)
            filled_qty   += take
            filled_value += price * take

            if filled_qty >= qty_needed:
                break

        if filled_qty < qty_needed:
            logger.warning(
                f"InsufficientLiquidity: needed {qty_needed}, got {filled_qty}. Will retry next tick."
            )
            return None

        return round(filled_value / filled_qty, 2)

    # ── Entry (BUY) ────────────────────────────────────────────────────────────
    def simulate_buy(self, depth: dict, qty: int) -> dict | None:
        """
        Simulates a BUY fill.
        Checks spread > 1% → rejects with reason.
        Returns {'fill_price': float, 'spread_pct': float} or None.
        """
        asks = depth.get("asks", [])
        bids = depth.get("bids", [])

        if not asks or not bids:
            logger.warning("Empty depth — cannot simulate BUY.")
            return None

        best_ask = float(asks[0]["price"])
        best_bid = float(bids[0]["price"])

        spread_pct = (best_ask - best_bid) / best_ask if best_ask > 0 else 1.0

        if spread_pct > SPREAD_REJECT_PCT:
            logger.warning(
                f"BUY rejected: spread {spread_pct*100:.2f}% > 1%. "
                f"best_bid={best_bid} best_ask={best_ask}"
            )
            return {"fill_price": None, "spread_pct": spread_pct, "rejected": True}

        fill = self._vwap_fill(asks, qty)
        if fill is None:
            return None

        logger.info(f"BUY FILL: ₹{fill:.2f} | spread={spread_pct*100:.2f}%")
        return {"fill_price": fill, "spread_pct": spread_pct, "rejected": False}

    # ── Exit (SELL) ────────────────────────────────────────────────────────────
    def simulate_sell(self, depth: dict, qty: int) -> dict | None:
        """
        Simulates a SELL fill.
        No spread check on exit.
        Returns {'fill_price': float} or None if insufficient liquidity.
        """
        bids = depth.get("bids", [])

        if not bids:
            logger.warning("Empty bids — cannot simulate SELL.")
            return None

        fill = self._vwap_fill(bids, qty)
        if fill is None:
            return None

        logger.info(f"SELL FILL: ₹{fill:.2f}")
        return {"fill_price": fill}


# ── Singleton ──────────────────────────────────────────────────────────────────
paper_broker = PaperBroker()
