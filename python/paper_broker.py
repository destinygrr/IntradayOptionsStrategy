# python/paper_broker.py
# Realistic bid/ask depth-based fill simulation
# Entry  = VWAP of ask levels filled (best ask first)
# Exit   = VWAP of bid levels filled (best bid first)
# Never invents a fill — raises InsufficientLiquidity if depth is thin

from decimal import Decimal, ROUND_HALF_UP
from config import Config

D = Decimal


class InsufficientLiquidity(Exception):
    """Raised when available depth cannot fill the full order quantity."""
    pass


class SpreadTooWide(Exception):
    """Raised when bid-ask spread exceeds MAX_SPREAD_PCT at entry."""
    pass


class PaperBroker:

    @staticmethod
    def _vwap_fill(levels: list, quantity: int) -> dict:
        """
        Walks through price levels and fills as much as available.

        Args:
            levels  : list of (price: Decimal, qty: int)
                      Asks sorted LOW→HIGH for entry
                      Bids sorted HIGH→LOW for exit
            quantity: total shares/units to fill

        Returns:
            {
                average_price : Decimal (VWAP of fills)
                quantity      : int
                total_value   : Decimal
                fills         : list of {price, quantity}
                slippage_levels: int (how many levels needed)
            }

        Raises InsufficientLiquidity if remaining > 0 after all levels exhausted.
        """
        remaining   = quantity
        total_value = D("0")
        fills       = []

        for price, available in levels:
            price     = D(str(price))
            available = int(available)

            if price <= D("0") or available <= 0:
                continue

            filled       = min(remaining, available)
            level_value  = price * filled
            total_value += level_value

            fills.append({
                "price"   : price,
                "quantity": filled,
            })

            remaining -= filled
            if remaining == 0:
                break

        if remaining > 0:
            filled_so_far = quantity - remaining
            raise InsufficientLiquidity(
                f"Could only fill {filled_so_far} of {quantity} units. "
                f"Remaining {remaining} units have no depth. "
                f"Position NOT entered."
            )

        avg_price = (total_value / quantity).quantize(
            D("0.01"), rounding=ROUND_HALF_UP
        )

        return {
            "average_price"  : avg_price,
            "quantity"       : quantity,
            "total_value"    : total_value,
            "fills"          : fills,
            "slippage_levels": len(fills),
        }

    def buy(self, depth: dict, quantity: int) -> dict:
        """
        Simulates a BUY entry using ask-side depth.

        Steps:
        1. Check spread ≤ MAX_SPREAD_PCT (entry quality filter)
        2. Fill at ask levels (lowest ask first)
        3. Return fill details including slippage vs signal premium

        Args:
            depth    : from market_data.MarketData.get_depth()
            quantity : number of units (lot_size × lots)

        Returns fill dict with average_price, quantity, fills etc.

        Raises:
            SpreadTooWide          if spread > Config.MAX_SPREAD_PCT
            InsufficientLiquidity  if ask depth is insufficient
        """
        best_bid = depth["bids"][0][0]
        best_ask = depth["asks"][0][0]

        # Spread check (entry quality filter — does NOT apply on exit)
        spread_pct = ((best_ask - best_bid) / best_ask) * D("100")
        if spread_pct > Config.MAX_SPREAD_PCT:
            raise SpreadTooWide(
                f"Spread {spread_pct:.2f}% exceeds max {Config.MAX_SPREAD_PCT}% — "
                f"entry rejected. Bid ₹{best_bid} / Ask ₹{best_ask}"
            )

        fill = self._vwap_fill(depth["asks"], quantity)
        fill["side"]     = "BUY"
        fill["best_bid"] = best_bid
        fill["best_ask"] = best_ask
        fill["spread_pct"] = spread_pct
        return fill

    def sell(self, depth: dict, quantity: int) -> dict:
        """
        Simulates a SELL exit using bid-side depth.

        Note: NO spread check on exit.
        If depth is insufficient → raises InsufficientLiquidity.
        Caller must retry on next tick — NEVER invent a fill.

        Args:
            depth    : from market_data.MarketData.get_depth()
            quantity : must match original entry quantity

        Returns fill dict with average_price, quantity, fills etc.
        """
        fill = self._vwap_fill(depth["bids"], quantity)
        fill["side"]     = "SELL"
        fill["best_bid"] = depth["bids"][0][0]
        fill["best_ask"] = depth["asks"][0][0]
        return fill

    @staticmethod
    def slippage(signal_premium: Decimal, fill_price: Decimal) -> dict:
        """
        Calculates slippage between signal LTP and actual fill price.

        signal_premium : LTP from runner.js at time of signal
        fill_price     : actual ask-based VWAP fill from paper_broker.buy()

        Returns:
            {
                signal_premium : Decimal
                fill_price     : Decimal
                slippage_rs    : Decimal  (positive = paid more than signal)
                slippage_pct   : Decimal
            }
        """
        signal_premium = D(str(signal_premium))
        fill_price     = D(str(fill_price))
        slippage_rs    = fill_price - signal_premium
        slippage_pct   = (
            (slippage_rs / signal_premium * D("100"))
            if signal_premium > D("0") else D("0")
        )
        return {
            "signal_premium": signal_premium,
            "fill_price"    : fill_price,
            "slippage_rs"   : slippage_rs,
            "slippage_pct"  : slippage_pct,
        }
