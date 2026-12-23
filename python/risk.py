# python/risk.py
# Trade state + SL / Target / Trail decision engine
# Shared logic for PAPER (and future LIVE) model
# signalEngine.js is NEVER touched — this is purely execution-side risk

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from config import Config

D = Decimal

ExitReason = Literal[
    "TARGET",
    "INITIAL_SL",
    "TRAIL_SL",
    "EOD_EXIT",
    "TRAIL_ACTIVATED",
    "HOLD",
]


@dataclass
class Position:
    """
    Represents one open paper trade.
    All price fields use Decimal for precision.
    """

    # Identity
    symbol        : str
    instrument_key: str
    direction     : str          # "CE" or "PE"
    atm_strike    : int
    expiry        : str

    # Sizing
    lot_size      : int
    quantity      : int          # lot_size × Config.LOTS

    # Fill details (from paper_broker.py)
    entry_price   : Decimal      # actual simulated fill (ask-based VWAP)
    signal_premium: Decimal      # signal LTP from runner.js (for comparison)
    entry_spot    : Decimal
    entry_delta   : Decimal

    # Timestamps
    entry_time    : str          # IST time string e.g. "11:53:00 AM"

    # Risk levels (calculated at entry from actual fill price)
    initial_sl    : Decimal = field(init=False)
    target        : Decimal = field(init=False)
    trail_trigger : Decimal = field(init=False)   # premium at which trail activates

    # State
    trail_active  : bool    = False
    current_sl    : Decimal = field(init=False)
    highest_mtm   : Decimal = field(default_factory=lambda: D("0"))

    # Signal context (for journal + alerts)
    signal_name   : str     = ""
    confidence    : str     = ""
    total_score   : int     = 0

    def __post_init__(self):
        self.entry_price   = D(str(self.entry_price))
        self.signal_premium = D(str(self.signal_premium))
        self.entry_spot    = D(str(self.entry_spot))
        self.entry_delta   = D(str(self.entry_delta))

        if self.quantity <= 0:
            raise ValueError(f"Invalid quantity: {self.quantity}")
        if self.entry_price <= D("0"):
            raise ValueError(f"Invalid entry price: {self.entry_price}")

        # Risk levels based on ACTUAL fill price (not signal premium)
        self.initial_sl    = self.entry_price * (D("1") - Config.STOP_LOSS)
        self.target        = self.entry_price * (D("1") + Config.TARGET)
        self.trail_trigger = (
            self.entry_price + Config.TRAIL_MTM / self.quantity
        )
        self.current_sl    = self.initial_sl

    # ── Computed properties ────────────────────────────────────────

    @property
    def capital_deployed(self) -> Decimal:
        return self.entry_price * self.quantity

    @property
    def max_risk_rs(self) -> Decimal:
        """Maximum possible loss in ₹ (at initial SL)."""
        return (self.entry_price - self.initial_sl) * self.quantity

    @property
    def target_profit_rs(self) -> Decimal:
        """Expected profit in ₹ if target hit."""
        return (self.target - self.entry_price) * self.quantity

    # ── MTM calculation ───────────────────────────────────────────

    def mtm(self, executable_bid: Decimal) -> Decimal:
        """
        Gross MTM P&L based on current executable bid (best bid from depth).
        Positive = profit, negative = loss.
        """
        return (D(str(executable_bid)) - self.entry_price) * self.quantity

    # ── Main evaluate loop ────────────────────────────────────────

    def evaluate(
        self,
        executable_bid: Decimal,
        force_exit: bool = False,
    ) -> ExitReason:
        """
        Called on every monitoring tick with the current best executable bid.

        Decision priority (in order):
        1. EOD forced exit
        2. Target hit
        3. SL hit (initial or trailed)
        4. Trail activation check
        5. HOLD

        Updates:
        - highest_mtm: running peak MTM
        - trail_active: set True once trail activates (never resets)
        - current_sl: moves to entry_price when trail activates

        Returns ExitReason string.
        """
        price = D(str(executable_bid))

        if price <= D("0"):
            raise ValueError(f"Invalid executable bid: {price}")

        current_mtm = self.mtm(price)
        self.highest_mtm = max(current_mtm, self.highest_mtm)

        # 1. EOD forced exit
        if force_exit:
            return "EOD_EXIT"

        # 2. Target hit
        if price >= self.target:
            return "TARGET"

        # 3. SL hit
        if price <= self.current_sl:
            return "TRAIL_SL" if self.trail_active else "INITIAL_SL"

        # 4. Trail activation (only once)
        if not self.trail_active and current_mtm >= Config.TRAIL_MTM:
            self.trail_active = True
            self.current_sl   = self.entry_price   # Move SL to breakeven
            return "TRAIL_ACTIVATED"

        # 5. All good
        return "HOLD"

    # ── Summary string for logs ───────────────────────────────────

    def summary(self, current_bid: Decimal) -> str:
        return (
            f"{self.atm_strike} {self.direction} | "
            f"Entry ₹{self.entry_price:.2f} | "
            f"Bid ₹{current_bid:.2f} | "
            f"SL ₹{self.current_sl:.2f} | "
            f"Target ₹{self.target:.2f} | "
            f"Trail {'ON' if self.trail_active else 'OFF'} | "
            f"MTM ₹{self.mtm(current_bid):.2f}"
        )
