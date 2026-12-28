# python/risk.py
# Trade state + SL / Target / MTM exit decision engine
#
# TRADE 1 (trade_no = 1):
#   MTM_PROFIT → ₹1,100 gross MTM hit → EXIT IMMEDIATELY + stop day
#   TARGET     → 20% premium hit → EXIT + stop day
#   INITIAL_SL → 15% loss hit → EXIT, allow Trade 2
#   EOD_EXIT   → 3:15 PM forced exit
#
# TRADE 2 (trade_no = 2) — Two-stage recovery trail:
#   Stage 1: at ₹1,100 MTM → SL = entry + (1100 + slippage buffer) / qty
#   Stage 2: full recovery MTM reached → SL = entry + (recovery + slippage buffer) / qty
#   Target  : entry × (1 + selected target %)
#   Exit    : TARGET / TRAIL_SL / INITIAL_SL / 14:45 EOD_EXIT
#   Trade 2 NEVER exits at ₹1,100 MTM.

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from config import Config

D = Decimal

ExitReason = Literal[
    "MTM_PROFIT",
    "TARGET",
    "TRAIL_SL",
    "INITIAL_SL",
    "EOD_EXIT",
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
    vix              : str = ""
    support_strike   : str = ""
    resistance_strike: str = ""

    # Trade 2 inputs
    trade_no        : int     = 1
    recovery_amount : Decimal = field(default_factory=lambda: D("0"))
    target_pct      : Decimal = field(default_factory=lambda: D("0"))

    # Fill proof at entry — best bid/ask + full 5-level book + feed source
    entry_best_bid  : Decimal = field(default_factory=lambda: D("0"))
    entry_best_ask  : Decimal = field(default_factory=lambda: D("0"))
    entry_source    : str     = ""
    entry_depth     : str     = ""

    # Calculated at entry — stored for alerts + journal
    initial_sl    : Decimal = field(init=False)
    target        : Decimal = field(init=False)
    mtm_trigger   : Decimal = field(init=False)   # premium at ₹1,100 MTM

    # Running peak MTM — tracked for journal only
    highest_mtm   : Decimal = field(default_factory=lambda: D("0"))

    # Trade 2 trail state
    slippage_buffer    : Decimal = field(init=False, default_factory=lambda: D("0"))
    stage1_lock        : Decimal = field(init=False, default_factory=lambda: D("0"))
    stage2_lock        : Decimal = field(init=False, default_factory=lambda: D("0"))
    current_sl         : Decimal = field(init=False, default_factory=lambda: D("0"))
    trail_trigger      : Decimal = field(init=False, default_factory=lambda: D("0"))
    trail_activated    : bool    = field(init=False, default=False)
    trail_activated_at : str     = field(init=False, default="")
    stage              : int     = field(init=False, default=0)

    def __post_init__(self):
        self.entry_price    = D(str(self.entry_price))
        self.signal_premium = D(str(self.signal_premium))
        self.entry_spot     = D(str(self.entry_spot))
        self.entry_delta    = D(str(self.entry_delta))
        self.trade_no       = int(self.trade_no)
        self.recovery_amount = D(str(self.recovery_amount))
        self.target_pct     = D(str(self.target_pct))
        self.entry_best_bid = D(str(self.entry_best_bid or "0"))
        self.entry_best_ask = D(str(self.entry_best_ask or "0"))

        if self.quantity <= 0:
            raise ValueError(f"Invalid quantity: {self.quantity}")
        if self.entry_price <= D("0"):
            raise ValueError(f"Invalid entry price: {self.entry_price}")

        # Approx slippage buffer = Trade 2 actual entry slippage ₹ (fill - LTP) × qty
        entry_slip_rs = (self.entry_price - self.signal_premium) * self.quantity
        self.slippage_buffer = entry_slip_rs if entry_slip_rs > D("0") else D("0")

        # Initial SL — same 15% rule for both trades
        self.initial_sl = self.entry_price * (D("1") - Config.STOP_LOSS)
        self.current_sl = self.initial_sl

        # Premium level at which ₹1,100 gross MTM is reached
        self.mtm_trigger = self.entry_price + Config.TRAIL_MTM / self.quantity

        if self.trade_no == 2:
            pct = (
                self.target_pct
                if self.target_pct > D("0")
                else Config.TRADE2_EXTENDED_TARGET
            )
            self.target_pct = pct
            self.target       = self.entry_price * (D("1") + pct)
            self.stage1_lock  = (
                self.entry_price
                + (Config.TRAIL_MTM + self.slippage_buffer) / self.quantity
            )
            self.stage2_lock  = (
                self.entry_price
                + (self.recovery_amount + self.slippage_buffer) / self.quantity
            )
            self.trail_trigger = self.stage1_lock
        else:
            if self.target_pct <= D("0"):
                self.target_pct = Config.TARGET
            self.target        = self.entry_price * (D("1") + self.target_pct)
            self.trail_trigger = self.mtm_trigger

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
        """Expected profit in ₹ if target hit."""
        return (self.target - self.entry_price) * self.quantity

    @property
    def mtm_profit_rs(self) -> Decimal:
        """Expected profit in ₹ at ₹1,100 MTM trigger."""
        return Config.TRAIL_MTM   # always ₹1,100 by definition

    @property
    def is_trade2(self) -> bool:
        return self.trade_no == 2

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

        Trade 1 order:
          1. EOD forced exit
          2. MTM >= ₹1,100  → MTM_PROFIT (exit + stop day)
          3. price >= target → TARGET     (exit + stop day)
          4. price <= SL     → INITIAL_SL (exit + allow Trade 2)
          5. HOLD

        Trade 2 order:
          1. EOD forced exit (14:45 handled by engine)
          2. price >= target → TARGET (exit + stop day)
          3. Recovery amount reached → move SL to Stage 2 lock
          4. MTM >= ₹1,100 → move SL to Stage 1 lock (never exit)
          5. price <= current SL → TRAIL_SL (if staged) else INITIAL_SL
          6. HOLD
        """
        price = D(str(executable_bid))

        if price <= D("0"):
            raise ValueError(f"Invalid executable bid: {price}")

        current_mtm      = self.mtm(price)
        self.highest_mtm = max(current_mtm, self.highest_mtm)

        # 1. EOD forced exit
        if force_exit:
            return "EOD_EXIT"

        # ── TRADE 2 — two-stage recovery trail ────────────────────
        if self.trade_no == 2:
            # 2. Target
            if price >= self.target:
                return "TARGET"

            # 3. Stage 2 — full recovery covered → lock recovery + slippage
            #    Trigger only when price has reached the Stage 2 lock level,
            #    so the lock is never placed above the current bid.
            if (
                self.stage < 2
                and self.recovery_amount > D("0")
                and price >= self.stage2_lock
            ):
                if self.stage2_lock > self.current_sl:
                    self.current_sl = self.stage2_lock
                self.stage = 2
            # 4. Stage 1 — ₹1,100 MTM + slippage buffer covered → lock it
            elif self.stage < 1 and price >= self.stage1_lock:
                if self.stage1_lock > self.current_sl:
                    self.current_sl = self.stage1_lock
                self.stage = 1

            if self.stage >= 1 and not self.trail_activated:
                self.trail_activated = True
                from datetime import datetime
                self.trail_activated_at = datetime.now(
                    Config.IST
                ).strftime("%I:%M:%S %p")

            # 5. SL — staged lock (strictly below) or initial 15% SL
            if self.stage >= 1:
                if price < self.current_sl:
                    return "TRAIL_SL"
            elif price <= self.initial_sl:
                return "INITIAL_SL"

            return "HOLD"

        # ── TRADE 1 — unchanged rules ─────────────────────────────
        if current_mtm >= Config.TRAIL_MTM:
            return "MTM_PROFIT"
        if price >= self.target:
            return "TARGET"
        if price <= self.initial_sl:
            return "INITIAL_SL"
        return "HOLD"

    # ── Summary string for logs ───────────────────────────────────

    def summary(self, current_bid: Decimal) -> str:
        current_mtm = self.mtm(D(str(current_bid)))
        sl_txt = (
            f"SL ₹{self.current_sl:.2f} (Stage {self.stage})"
            if self.trade_no == 2
            else f"SL ₹{self.initial_sl:.2f}"
        )
        return (
            f"Trade #{self.trade_no} | {self.atm_strike} {self.direction} | "
            f"Entry ₹{self.entry_price:.2f} | "
            f"Bid ₹{current_bid:.2f} | "
            f"{sl_txt} | "
            f"Target ₹{self.target:.2f} | "
            f"MTM ₹{current_mtm:.2f}"
        )
