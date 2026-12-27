# python/risk.py
# Trade state + SL / Target / MTM exit decision engine
#
# KEY RULE CHANGE:
# ₹1,100 MTM hit = EXIT IMMEDIATELY (not trail SL)
# No trailing stop logic — clean exit at ₹1,100 MTM
#
# Exit reasons:
#   MTM_PROFIT  → ₹1,100 gross MTM hit → exit + stop day
#   TARGET      → 20% premium hit → exit + stop day
#   INITIAL_SL  → 15% loss hit → exit, allow next trade
#   EOD_EXIT    → 3:15 PM forced exit
#   HOLD        → no trigger, keep monitoring

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from config import Config

D = Decimal

ExitReason = Literal[
    "MTM_PROFIT",
    "TARGET",
    "INITIAL_SL",
    "EOD_EXIT",
    "HOLD",
]


@dataclass
class Position:
    """
    Represents one open paper trade.
    All price fields use Decimal for precision.

    Three exit conditions only:
    1. MTM >= ₹1,100   → MTM_PROFIT (immediate exit, stop day)
    2. price >= target  → TARGET     (immediate exit, stop day)
    3. price <= sl      → INITIAL_SL (exit, allow next trade if < max)
    """

    # Identity
    symbol        : str
    instrument_key: str
    direction     : str       # "CE" or "PE"
    atm_strike    : int
    expiry        : str

    # Sizing
    lot_size      : int
    quantity      : int       # lot_size × Config.LOTS

    # Fill details
    entry_price   : Decimal   # actual ask-based VWAP fill
    signal_premium: Decimal   # LTP from runner.js (for slippage comparison)
    entry_spot    : Decimal
    entry_delta   : Decimal

    # Timestamps
    entry_time    : str       # "11:53:00 AM" IST

    # Signal context
    signal_name   : str = ""
    confidence    : str = ""
    total_score   : int = 0

    # Calculated at entry — stored for alerts + journal
    initial_sl    : Decimal = field(init=False)
    target        : Decimal = field(init=False)
    mtm_trigger   : Decimal = field(init=False)   # premium at which ₹1,100 MTM fires

    # Running peak MTM — tracked for journal only
    highest_mtm   : Decimal = field(default_factory=lambda: D("0"))

    def __post_init__(self):
        self.entry_price    = D(str(self.entry_price))
        self.signal_premium = D(str(self.signal_premium))
        self.entry_spot     = D(str(self.entry_spot))
        self.entry_delta    = D(str(self.entry_delta))

        if self.quantity <= 0:
            raise ValueError(f"Invalid quantity: {self.quantity}")
        if self.entry_price <= D("0"):
            raise ValueError(f"Invalid entry price: {self.entry_price}")

        # Risk levels — all based on ACTUAL fill price
        self.initial_sl   = self.entry_price * (D("1") - Config.STOP_LOSS)
        self.target       = self.entry_price * (D("1") + Config.TARGET)

        # Premium level at which ₹1,100 gross MTM is reached
        # MTM = (price - entry) * qty = 1100
        # price = entry + (1100 / qty)
        self.mtm_trigger  = (
            self.entry_price + Config.TRAIL_MTM / self.quantity
        )

    # ── Computed properties ────────────────────────────────────────

    @property
    def capital_deployed(self) -> Decimal:
        return self.entry_price * self.quantity

    @property
    def max_risk_rs(self) -> Decimal:
        """Maximum possible loss in ₹ at initial SL."""
        return (self.entry_price - self.initial_sl) * self.quantity

    @property
    def target_profit_rs(self) -> Decimal:
        """Expected profit in ₹ if 20% target hit."""
        return (self.target - self.entry_price) * self.quantity

    @property
    def mtm_profit_rs(self) -> Decimal:
        """Expected profit in ₹ at ₹1,100 MTM trigger."""
        return Config.TRAIL_MTM   # always ₹1,100 by definition

    # ── MTM calculation ───────────────────────────────────────────

    def mtm(self, executable_bid: Decimal) -> Decimal:
        """Gross MTM P&L at current executable bid."""
        return (D(str(executable_bid)) - self.entry_price) * self.quantity

    # ── Main evaluate loop ────────────────────────────────────────

    def evaluate(
        self,
        executable_bid: Decimal,
        force_exit: bool = False,
    ) -> ExitReason:
        """
        Called on every monitoring tick.

        Decision order:
        1. EOD forced exit (3:15 PM)
        2. MTM >= ₹1,100  → MTM_PROFIT (exit + stop day)
        3. price >= target → TARGET     (exit + stop day)
        4. price <= SL     → INITIAL_SL (exit + allow next trade)
        5. HOLD

        Updates highest_mtm on every tick for journal.
        """
        price = D(str(executable_bid))

        if price <= D("0"):
            raise ValueError(f"Invalid executable bid: {price}")

        current_mtm      = self.mtm(price)
        self.highest_mtm = max(current_mtm, self.highest_mtm)

        # 1. EOD forced exit
        if force_exit:
            return "EOD_EXIT"

        # 2. MTM profit exit — ₹1,100 gross reached → exit immediately
        if current_mtm >= Config.TRAIL_MTM:
            return "MTM_PROFIT"

        # 3. 20% target hit
        if price >= self.target:
            return "TARGET"

        # 4. 15% SL hit
        if price <= self.initial_sl:
            return "INITIAL_SL"

        # 5. All good — keep holding
        return "HOLD"

    # ── Summary string for logs ───────────────────────────────────

    def summary(self, current_bid: Decimal) -> str:
        current_mtm = self.mtm(D(str(current_bid)))
        return (
            f"{self.atm_strike} {self.direction} | "
            f"Entry ₹{self.entry_price:.2f} | "
            f"Bid ₹{current_bid:.2f} | "
            f"SL ₹{self.initial_sl:.2f} | "
            f"Target ₹{self.target:.2f} | "
            f"MTM Trigger ₹{self.mtm_trigger:.2f} | "
            f"MTM ₹{current_mtm:.2f}"
        )
