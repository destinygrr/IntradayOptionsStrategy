# python/engine.py
# Main paper trading engine loop
#
# TRADING RULES:
# Trade 1 → Profit (MTM ₹1,100 or 20% target) → EXIT → STOP DAY
# Trade 1 → SL hit → EXIT → Allow Trade 2
# Trade 2 → Two-stage recovery trail:
#           ₹1,100 MTM → move SL to lock 1,100 + slippage buffer
#           Full recovery → move SL to lock recovery + slippage buffer
#           Selected target hit OR 14:45 IST OR moved SL → EXIT → STOP DAY
# MAX = 2 trades per day (fixed)

import sys
import time
from datetime import datetime
from decimal import Decimal

import signals as sig_module
import instruments
import journal
from config import Config
from cost_model import cost_model
from market_data import MarketData, MarketDepthError, format_depth
from paper_broker import PaperBroker, InsufficientLiquidity, SpreadTooWide
from risk import Position
from telegram_paper import TelegramPaper
from upstox_ws import MarketFeed

D = Decimal


def _ist_now() -> datetime:
    return datetime.now(Config.IST)


def _ist_time_str() -> str:
    return _ist_now().strftime("%I:%M:%S %p")


def _is_entry_allowed(ist: datetime) -> bool:
    t = ist.hour * 100 + ist.minute
    return (
        (Config.ENTRY_START_HH * 100 + Config.ENTRY_START_MM)
        <= t
        < (Config.LAST_ENTRY_HH * 100 + Config.LAST_ENTRY_MM)
    )


def _is_market_open(ist: datetime) -> bool:
    t = ist.hour * 100 + ist.minute
    return 915 <= t < (Config.SQUARE_OFF_HH * 100 + Config.SQUARE_OFF_MM)


def _is_eod(ist: datetime) -> bool:
    t = ist.hour * 100 + ist.minute
    return t >= (Config.SQUARE_OFF_HH * 100 + Config.SQUARE_OFF_MM)


def _is_trade2_exit_time(ist: datetime) -> bool:
    t = ist.hour * 100 + ist.minute
    return t >= (Config.TRADE2_EXIT_HH * 100 + Config.TRADE2_EXIT_MM)


class PaperEngine:

    def __init__(self):
        Config.validate()

        self.tg     = TelegramPaper()
        self.md     = MarketData(Config.ANALYTICS_TOKEN)
        self.broker = PaperBroker()
        self.feed   = MarketFeed(Config.UPSTOX_ACCESS_TOKEN)
        self.feed.start()
        self._fallback_active: dict[str, bool] = {}
        self._last_summary_at: float = 0.0

        # Expiry calendar (cached per day) — expiry day: next-week expiry, 09:30 entry
        self._expiry_info: dict | None = None
        self._expiry_error_at: float | None = None

        # Session state
        self.session_num   : int             = journal.get_session_number()
        self.position      : Position | None = None
        self.daily_trades  : int             = 0
        self.last_signal_id: str | None      = None

        # ── KEY DAY STATE ─────────────────────────────────────────
        # True = a profitable trade already taken today (or stop day set)
        # → blocks ALL further entries regardless of signal
        self.profitable_exit_today: bool = False

        # Trade 1 result — used to build Trade 2 recovery amount
        self.trade1_sl_hit      : bool    = False
        self.trade1_gross_loss  : Decimal = D("0")   # positive magnitude
        self.trade1_charges     : Decimal = D("0")
        self.trade1_slippage    : Decimal = D("0")   # entry slippage ₹ (signed)

        # For BLOCK_REPEAT_SIGNAL
        self.last_exit_signal_key: str | None = None

        # Running capital across all sessions (net of charges)
        self.running_capital: Decimal = journal.get_running_capital()

        print(
            f"🐍 Paper Engine started — "
            f"Session #{self.session_num} | "
            f"Capital ₹{float(self.running_capital):,.2f}"
        )

    # ── Live feed helpers ─────────────────────────────────────────

    @staticmethod
    def _order_delay():
        """Wait ORDER_DELAY_MS after a trigger before reading the fill book."""
        delay_ms = Config.ORDER_DELAY_MS
        if delay_ms > 0:
            print(f"⏱️  Order delay: {delay_ms} ms — reading book after trigger...")
            time.sleep(delay_ms / 1000.0)

    def _get_live_depth(self, instrument_key: str) -> dict:
        """
        Returns the latest 5-level book.
        - WebSocket snapshot if the stream updated within WS_SILENCE_TIMEOUT_S.
        - Otherwise a live REST snapshot + one Telegram alert.
        """
        if self.feed.is_fresh(instrument_key, Config.WS_SILENCE_TIMEOUT_S):
            snap = self.feed.get_latest(instrument_key)
            if snap is not None:
                if self._fallback_active.get(instrument_key):
                    self._fallback_active[instrument_key] = False
                    print("✅ WebSocket feed restored — live 5-level stream active")
                    self.tg.feed_status(
                        "✅ <b>WebSocket feed RESTORED</b>\n"
                        f"Instrument : {instrument_key}\n"
                        "Mode       : live 5-level stream"
                    )
                return snap

        age = self.feed.age(instrument_key)
        depth = self.md.get_depth(instrument_key)
        depth["source"] = "rest"
        if not self._fallback_active.get(instrument_key):
            self._fallback_active[instrument_key] = True
            age_txt = "no data yet" if age == float("inf") else f"{age:.1f}s"
            print(
                f"⚠️  WebSocket silent ({age_txt}) — "
                f"using REST backup snapshot"
            )
            self.tg.feed_status(
                "⚠️ <b>Market feed BACKUP ACTIVE</b>\n"
                f"WebSocket silent : {age_txt}\n"
                "Using           : Upstox REST 5-level snapshot\n"
                f"Poll interval   : every {Config.FALLBACK_POLL_S}s\n"
                "Paper trading   : continues on the REST book"
            )
        return depth

    # ── Expiry calendar ───────────────────────────────────────────

    def _get_expiry_info(self, force: bool = False) -> dict | None:
        """
        Returns today's NIFTY expiry calendar status (cached per day).
        On failure, retries at most once every 60 seconds.
        """
        if not force and self._expiry_info is not None:
            return self._expiry_info
        now_m = time.monotonic()
        if (
            not force
            and self._expiry_error_at is not None
            and now_m - self._expiry_error_at < 60
        ):
            return None
        try:
            info = instruments.get_expiry_info(Config.ANALYTICS_TOKEN)
            self._expiry_info = info
            self._expiry_error_at = None
            return info
        except Exception as e:
            self._expiry_error_at = now_m
            print(f"⚠️  Expiry calendar fetch failed: {e}")
            return None

    # ── Entry gate ────────────────────────────────────────────────

    def _can_enter(self) -> tuple[bool, str]:
        """Returns (True, '') or (False, reason)."""

        if self.position is not None:
            return False, "Position already open"

        # Profitable exit already taken today → no more entries
        if self.profitable_exit_today:
            return False, "Profitable trade already taken today — STOP DAY"

        # Max 2 trades reached
        if self.daily_trades >= Config.MAX_TRADES_DAY:
            return False, f"Max {Config.MAX_TRADES_DAY} trades reached today"

        # Trade 2 only after Trade 1 SL
        if self.daily_trades == 1 and not self.trade1_sl_hit:
            return False, "Trade 2 needs Trade 1 STOP LOSS first"

        # Daily loss limit
        daily_pnl = journal.get_daily_pnl()
        if daily_pnl <= -Config.MAX_DAILY_LOSS:
            return False, f"Daily loss limit ₹{Config.MAX_DAILY_LOSS} hit"

        # Past last entry time
        now = _ist_now()
        if not _is_entry_allowed(now):
            return False, "Past last entry time (3:00 PM)"

        # Expiry day: entries only after 09:30 AM (next-week expiry)
        expiry_info = self._get_expiry_info()
        if expiry_info and expiry_info.get("is_expiry_day"):
            t = now.hour * 100 + now.minute
            if t < (
                Config.EXPIRY_DAY_ENTRY_HH * 100
                + Config.EXPIRY_DAY_ENTRY_MM
            ):
                return (
                    False,
                    "Expiry day — entries start 09:30 AM (next week expiry)",
                )

        return True, ""

    # ── Signal handling ───────────────────────────────────────────

    def _process_signal(self, signal: dict) -> bool:
        """Attempts to enter. Returns True if entry successful."""

        can, reason = self._can_enter()
        if not can:
            print(f"⛔ Entry blocked: {reason}")
            return False

        # BLOCK_REPEAT_SIGNAL check
        if Config.BLOCK_REPEAT_SIGNAL:
            sig_key = f"{signal['atm_strike']}_{signal['direction']}"
            if sig_key == self.last_exit_signal_key:
                print(f"⛔ Repeat signal blocked: {sig_key}")
                return False

        # ALLOW_REENTRY check
        if not Config.ALLOW_REENTRY and self.last_signal_id is not None:
            if signal["signal_id"] == self.last_signal_id:
                print("⛔ Re-entry blocked on same signal_id")
                return False

        # ── Expiry-day rule ───────────────────────────────────────
        # On NIFTY expiry day, do not buy the expiring contract.
        # Buy the NEXT-week expiry ATM strike, and only after 09:30 AM.
        signal_expiry = signal["expiry"] or ""
        expiry_info = self._get_expiry_info()
        expiry_day = bool(expiry_info and expiry_info.get("is_expiry_day"))
        if not expiry_day and signal_expiry:
            try:
                if (
                    instruments._normalize_expiry(signal_expiry)
                    == _ist_now().date().isoformat()
                ):
                    expiry_day = True
            except ValueError:
                pass
        trade_expiry = signal_expiry
        if expiry_day:
            ist = _ist_now()
            if ist.hour * 100 + ist.minute < (
                Config.EXPIRY_DAY_ENTRY_HH * 100
                + Config.EXPIRY_DAY_ENTRY_MM
            ):
                print("⛔ Entry blocked: expiry day — entries start 09:30 AM")
                return False
            expiry_info = self._get_expiry_info(force=expiry_info is None)
            next_expiry = expiry_info.get("next_expiry") if expiry_info else None
            if not next_expiry:
                print(
                    "⛔ Entry blocked: expiry day — next-week expiry not found"
                )
                return False
            trade_expiry = next_expiry
            print(
                f"📅 Expiry day — using next-week expiry {trade_expiry} "
                f"(ATM {signal['atm_strike']} {signal['direction']})"
            )

        # Resolve Upstox instrument
        try:
            contract = instruments.resolve_instrument(
                strike      = signal["atm_strike"],
                option_type = signal["direction"],
                expiry      = trade_expiry,
                token       = Config.ANALYTICS_TOKEN,
            )
            print(
                f"🔑 Instrument: {contract['instrument_key']} | "
                f"Lot: {contract['lot_size']} | "
                f"Qty: {contract['quantity']}"
            )
        except Exception as e:
            print(f"⚠️  Instrument resolve failed: {e}")
            return False

        key = contract["instrument_key"]

        # Live WebSocket 5-level feed (mode=full) for this option
        self.feed.subscribe(key)
        self.feed.wait_for_first(key, timeout_s=1.0)

        # Order delay: read the book ORDER_DELAY_MS after the signal trigger
        self._order_delay()

        # Fetch live 5-level market depth (WebSocket, or REST backup + alert)
        try:
            depth = self._get_live_depth(key)
            print(
                f"📊 Depth [{depth.get('source', '?')}]: "
                f"Bid ₹{float(depth['bids'][0][0]):,.2f} | "
                f"Ask ₹{float(depth['asks'][0][0]):,.2f} | "
                f"LTP ₹{float(depth['ltp']):,.2f} | "
                f"Levels {len(depth['bids'])}x{len(depth['asks'])}"
            )
        except MarketDepthError as e:
            self.feed.unsubscribe(key)
            print(f"⚠️  Market depth failed: {e}")
            return False

        # Simulate BUY fill at ask-side depth (lowest ask first, then up levels)
        try:
            fill = self.broker.buy(depth, contract["quantity"])
            fill["source"] = depth.get("source", "")
            print(
                f"✅ BUY fill: ₹{float(fill['average_price']):,.2f} | "
                f"Levels used: {fill['slippage_levels']} | "
                f"Feed: {fill['source']}"
            )
        except SpreadTooWide as e:
            self.feed.unsubscribe(key)
            print(f"⚠️  Entry rejected — spread: {e}")
            return False
        except InsufficientLiquidity as e:
            self.feed.unsubscribe(key)
            print(f"⚠️  Entry rejected — depth: {e}")
            return False

        # One morning cost-model fetch (cached in memory all day)
        try:
            cost_model.ensure_initialized(
                instrument_token = contract["instrument_key"],
                qty              = contract["quantity"],
                price            = float(fill["average_price"]),
            )
        except Exception as e:
            print(f"⚠️  Cost model init failed: {e}")

        slippage = self.broker.slippage(
            signal["entry_premium"],
            fill["average_price"],
        )

        trade_no = self.daily_trades + 1
        fill_price = D(str(fill["average_price"]))
        qty = contract["quantity"]

        # ── Trade 2: compute recovery amount + target ─────────────
        recovery_amount = D("0")
        target_pct      = Config.TARGET

        if trade_no == 2:
            entry_slip_rs = (
                fill_price - D(str(signal["entry_premium"]))
            ) * qty
            t2_est_charges = D(str(cost_model.get_round_trip_charges(
                qty, float(fill_price), float(fill_price)
            )))
            recovery_amount = (
                self.trade1_gross_loss
                + self.trade1_charges
                + self.trade1_slippage
                + t2_est_charges
                + entry_slip_rs
            )
            if recovery_amount < D("0"):
                recovery_amount = D("0")

            profit_20 = fill_price * Config.TARGET * qty
            if recovery_amount <= profit_20:
                target_pct = Config.TARGET          # Case A → 20%
            else:
                target_pct = Config.TRADE2_EXTENDED_TARGET  # Case B → dropdown

        # Create Position
        self.position = Position(
            symbol         = contract["trading_symbol"],
            instrument_key = contract["instrument_key"],
            direction      = signal["direction"],
            atm_strike     = signal["atm_strike"],
            expiry         = contract["expiry"],
            lot_size       = contract["lot_size"],
            quantity       = qty,
            entry_price    = fill["average_price"],
            signal_premium = signal["entry_premium"],
            entry_spot     = signal["entry_spot"],
            entry_delta    = signal["entry_delta"],
            entry_time     = _ist_time_str(),
            signal_name    = signal["signal_name"],
            confidence     = signal["confidence"],
            total_score    = signal["total_score"],
            vix            = str(signal.get("vix") or ""),
            support_strike = str(signal.get("support_strike") or ""),
            resistance_strike = str(signal.get("resistance_strike") or ""),
            entry_best_bid = depth["bids"][0][0],
            entry_best_ask = depth["asks"][0][0],
            entry_source   = depth.get("source", ""),
            entry_depth    = format_depth(depth),
            trade_no       = trade_no,
            recovery_amount= recovery_amount,
            target_pct     = target_pct,
        )

        self.last_signal_id  = signal["signal_id"]
        self.daily_trades   += 1

        # Pass trade number into signal dict for alert
        signal["trade_number_today"] = self.daily_trades

        # Nifty sentiment: one call per trade (alert + log only, never blocks)
        nifty_sent = self.tg.nifty_sentiment_safe()

        print(
            f"📈 Position opened (Trade #{self.daily_trades}): "
            f"{self.position.atm_strike} {self.position.direction} | "
            f"Entry ₹{float(self.position.entry_price):,.2f} | "
            f"SL ₹{float(self.position.initial_sl):,.2f} | "
            f"Target ₹{float(self.position.target):,.2f} "
            f"({float(self.position.target_pct * 100):.0f}%) | "
            f"nifty={nifty_sent}"
        )
        if self.position.trade_no == 2:
            print(
                f"🔁 Trade 2 recovery: ₹{float(self.position.recovery_amount):,.2f} | "
                f"Stage1 SL ₹{float(self.position.stage1_lock):,.3f} | "
                f"Stage2 SL ₹{float(self.position.stage2_lock):,.3f} | "
                f"14:45 forced exit"
            )
        else:
            print(
                f"🟡 MTM Exit ₹{float(self.position.mtm_trigger):,.3f} "
                f"(₹{float(Config.TRAIL_MTM):,.0f} MTM → EXIT)"
            )

        self.tg.entry_filled(
            signal, self.position, fill, slippage, nifty_sent=nifty_sent
        )
        return True

    # ── Position monitoring ───────────────────────────────────────

    def _monitor_position(self, force_exit: bool = False) -> bool:
        """
        Fetches live bid. Evaluates position.
        Returns True if position closed, False if still open.
        """
        if self.position is None:
            return False

        # Fetch live 5-level depth (WebSocket, or REST backup + alert)
        try:
            depth = self._get_live_depth(self.position.instrument_key)
        except MarketDepthError as e:
            print(f"⚠️  Depth fetch failed: {e}")
            return False

        executable_bid = depth["bids"][0][0]
        now_m = time.monotonic()
        if now_m - self._last_summary_at >= 1.0:
            print(self.position.summary(executable_bid))
            self._last_summary_at = now_m

        previous_stage = self.position.stage
        result = self.position.evaluate(executable_bid, force_exit)

        # ── HOLD — keep monitoring ────────────────────────────────
        if result == "HOLD":
            if self.position.trade_no == 2 and self.position.stage > previous_stage:
                self.tg.trade2_stage(
                    position       = self.position,
                    stage          = self.position.stage,
                    previous_stage = previous_stage,
                    current_bid    = executable_bid,
                )
            return False

        # ── EXIT triggered ────────────────────────────────────────
        # Real order delay: read the book ORDER_DELAY_MS after the trigger,
        # then SELL at bid-side depth (highest bid first, then down levels).
        self._order_delay()
        try:
            exit_depth = self._get_live_depth(self.position.instrument_key)
            exit_fill  = self.broker.sell(exit_depth, self.position.quantity)
            exit_fill["source"] = exit_depth.get("source", "")
            exit_price = exit_fill["average_price"]

            # SL exits must never fill below the set SL premium (paper rule).
            # The book can gap or walk down levels after the 500 ms delay.
            # Floor the fill at the set SL level — better price is allowed,
            # lower than SL is not.
            sl_level = None
            if result == "INITIAL_SL":
                sl_level = self.position.initial_sl
            elif result == "TRAIL_SL":
                sl_level = self.position.current_sl
            if sl_level is not None and exit_price < sl_level:
                print(
                    f"🛡️  SL floor: book fill ₹{float(exit_price):,.2f} is below "
                    f"SL ₹{float(sl_level):,.2f} — exit set at SL"
                )
                exit_price = sl_level
                exit_fill["average_price"] = exit_price
                exit_fill["sl_floor_applied"] = True
        except MarketDepthError as e:
            print(f"⚠️  Exit depth fetch failed — retrying: {e}")
            return False
        except InsufficientLiquidity as e:
            print(f"⚠️  Exit depth insufficient — retrying: {e}")
            return False   # Retry next tick — NEVER invent fill

        exit_depth_text = format_depth(exit_depth)

        # Position is flat now — stop streaming this instrument
        self.feed.unsubscribe(self.position.instrument_key)
        self._fallback_active.pop(self.position.instrument_key, None)

        gross_pnl = self.position.mtm(exit_price)
        charges   = D(str(cost_model.get_round_trip_charges(
            self.position.quantity,
            float(self.position.entry_price),
            float(exit_price),
        )))
        net_pnl   = gross_pnl - charges
        self.running_capital += net_pnl
        exit_time = _ist_time_str()

        print(
            f"{'🟢' if net_pnl >= D('0') else '🔴'} "
            f"Trade #{self.position.trade_no} closed: {result} | "
            f"Exit ₹{float(exit_price):,.2f} | "
            f"Gross ₹{float(gross_pnl):+,.2f} | "
            f"Charges ₹{float(charges):,.2f} | "
            f"Net ₹{float(net_pnl):+,.2f}"
        )

        # ── Trade 1 SL → record loss details for Trade 2 recovery ─
        if self.position.trade_no == 1 and result == "INITIAL_SL":
            entry_slip_rs = (
                self.position.entry_price - self.position.signal_premium
            ) * self.position.quantity
            self.trade1_gross_loss = (
                -gross_pnl if gross_pnl < D("0") else gross_pnl
            )
            self.trade1_charges = charges
            self.trade1_slippage = entry_slip_rs
            self.trade1_sl_hit = True
            print(
                f"🔁 Trade 1 SL recorded — loss ₹{float(self.trade1_gross_loss):,.2f} | "
                f"charges ₹{float(self.trade1_charges):,.2f} | "
                f"slippage ₹{float(self.trade1_slippage):,.2f}"
            )

        # ── Determine day-stop flag ───────────────────────────────
        # Trade 1: MTM_PROFIT / TARGET / EOD_EXIT → stop day
        # Trade 1: INITIAL_SL → allow Trade 2
        # Trade 2: any exit → stop day
        if self.position.trade_no == 2:
            self.profitable_exit_today = True
            print("🛑 Day flag set: Trade 2 closed — no more entries today")
        elif result in ("MTM_PROFIT", "TARGET", "EOD_EXIT"):
            self.profitable_exit_today = True
            print("🛑 Day flag set: no more entries today")

        # Send exit Telegram alert
        self.tg.exited(
            position         = self.position,
            exit_price       = exit_price,
            exit_fill        = exit_fill,
            reason           = result,
            profitable_today = self.profitable_exit_today,
            trade_number     = self.position.trade_no,
            charges          = charges,
            net_pnl          = net_pnl,
        )

        # Log to journal
        journal.log_trade(
            position           = self.position,
            exit_price         = exit_price,
            exit_fill          = exit_fill,
            exit_reason        = result,
            exit_time          = exit_time,
            running_capital    = self.running_capital,
            signal             = {
                "vix"              : self.position.vix,
                "support_strike"   : self.position.support_strike,
                "resistance_strike": self.position.resistance_strike,
            },
            trail_activated_at = self.position.trail_activated_at,
            charges            = charges,
            net_pnl            = net_pnl,
            exit_depth_text    = exit_depth_text,
        )

        # Set last exit signal key for BLOCK_REPEAT_SIGNAL
        self.last_exit_signal_key = (
            f"{self.position.atm_strike}_{self.position.direction}"
        )

        # Check daily loss alert (net P&L)
        daily_pnl = journal.get_daily_pnl()
        if daily_pnl <= -Config.MAX_DAILY_LOSS:
            self.tg.daily_loss_limit(daily_pnl)
            self.profitable_exit_today = True   # block further entries

        self.position = None
        return True

    # ── Main loop ─────────────────────────────────────────────────

    def run(self):
        print("🐍 Waiting for 09:15 AM IST...")

        # Wait for market open
        while True:
            ist = _ist_now()
            if ist.weekday() >= 5:
                print("🕐 Weekend — exiting.")
                sys.exit(0)
            if _is_market_open(ist):
                break
            if _is_eod(ist):
                print("🕐 Market already closed — exiting.")
                sys.exit(0)
            time.sleep(15)

        # Expiry-day mode (cached for the day; one API call)
        expiry_info = self._get_expiry_info(force=True)
        expiry_day = bool(expiry_info and expiry_info.get("is_expiry_day"))
        trade_expiry = (
            expiry_info.get("next_expiry") if expiry_day and expiry_info else None
        )
        if expiry_day:
            print(
                f"📅 Expiry day {expiry_info['today']} — entries only after "
                f"09:30 AM | Next-week expiry: {trade_expiry or 'NOT FOUND'}"
            )
            if not trade_expiry:
                print(
                    "⚠️  Next-week expiry not found — entries stay blocked."
                )
            else:
                print(
                    "📅 Expiry day rule: buy next-week expiry ATM strike only."
                )

        # Send started alert
        self.tg.started(
            block_repeat   = Config.BLOCK_REPEAT_SIGNAL,
            allow_reentry  = Config.ALLOW_REENTRY,
            session_number = self.session_num,
            expiry_day     = expiry_day,
            trade_expiry   = trade_expiry,
        )

        print(
            f"🟢 Paper Engine active | "
            f"Session #{self.session_num} | "
            f"{_ist_time_str()}"
        )

        # ── Main trading loop ─────────────────────────────────────
        while True:
            ist = _ist_now()

            # ── EOD check ─────────────────────────────────────────
            if _is_eod(ist):
                print("🏁 15:15 IST — EOD.")

                if self.position is not None:
                    print("⏰ Forcing EOD exit...")
                    self._monitor_position(force_exit=True)

                daily_trades = journal.get_daily_trades()
                self.tg.eod_summary(
                    session_number  = self.session_num,
                    trades          = daily_trades,
                    running_capital = self.running_capital,
                )

                self._check_30_session_report()
                self._check_weekly_summary()

                self.tg.stopped()
                print("✅ Paper Engine shutdown complete.")
                sys.exit(0)

            # ── Day stop → exit now (Trade 1 profit / Trade 2 closed) ──
            if self.position is None:
                day_stop = self._day_stop_reason()
                if day_stop:
                    self._shutdown_day(day_stop)

            # ── Active position → evaluate on every WS update ─────
            if self.position is not None:
                force_exit = (
                    self.position.trade_no == 2
                    and _is_trade2_exit_time(ist)
                )
                if force_exit:
                    print("⏰ 02:45 PM IST — Trade 2 forced exit.")

                key = self.position.instrument_key

                if (
                    not force_exit
                    and self.feed.is_fresh(key, Config.WS_SILENCE_TIMEOUT_S)
                ):
                    # Wait for the next live tick; evaluate on every update
                    before = self.feed.seq(key)
                    self.feed.wait_for_update(
                        key, before, timeout_s=Config.FALLBACK_POLL_S
                    )
                    self._monitor_position(force_exit=False)
                    continue

                # WebSocket silent (or forced exit) → REST backup + alert
                self._monitor_position(force_exit=force_exit)
                if self.position is not None:
                    time.sleep(Config.FALLBACK_POLL_S)
                continue

            # ── No position → check for new signal ───────────────
            signal = sig_module.get_signal(self.last_signal_id)

            if signal is not None:
                print(
                    f"📨 Signal: {signal['signal_name']} | "
                    f"Score {signal['total_score']} | "
                    f"{signal['atm_strike']} {signal['direction']} | "
                    f"₹{float(signal['entry_premium']):,.2f}"
                )
                self._process_signal(signal)
            else:
                # Log reason why not entering
                can, reason = self._can_enter()
                if not can:
                    print(f"⏳ Waiting | Blocked: {reason} | {_ist_time_str()}")
                else:
                    print(f"📭 No signal | {_ist_time_str()}")

            time.sleep(Config.LOOP_INTERVAL_S)

    # ── Day-stop shutdown ─────────────────────────────────────────

    def _day_stop_reason(self) -> str:
        """
        Returns a reason when no more trades are allowed today:
        Trade 1 profit exit, Trade 2 closed, max trades reached,
        or daily loss limit hit.
        """
        if self.profitable_exit_today:
            return "Day stop set (profitable exit or Trade 2 closed)"
        if self.daily_trades >= Config.MAX_TRADES_DAY:
            return f"Max {Config.MAX_TRADES_DAY} trades reached today"
        daily_pnl = journal.get_daily_pnl()
        if daily_pnl <= -Config.MAX_DAILY_LOSS:
            return f"Daily loss limit ₹{Config.MAX_DAILY_LOSS} hit"
        return ""

    def _shutdown_day(self, reason: str):
        """Stops the bot as soon as the day is done (no wait till 15:15)."""
        print(f"🛑 Day stop: {reason} — stopping bot.")

        daily_trades = journal.get_daily_trades()
        self.tg.eod_summary(
            session_number  = self.session_num,
            trades          = daily_trades,
            running_capital = self.running_capital,
        )
        self._check_30_session_report()
        self._check_weekly_summary()

        self.tg.stopped()
        print("✅ Paper Engine shutdown complete.")
        sys.exit(0)

    # ── Milestone reports ─────────────────────────────────────────

    def _check_weekly_summary(self):
        """Friday EOD — send updated win-rate & drawdown journal CSV to Telegram."""
        stats = journal.get_weekly_stats()
        if stats is None:
            return   # not Friday
        try:
            path, report_stats = journal.export_weekly_report()
            caption = self._format_stats(report_stats or stats, "WEEKLY SUMMARY")
            sent = self.tg.send_document(path, caption=caption)
            if not sent:
                self.tg._send(caption)
        except Exception as e:
            print(f"⚠️  Weekly report failed: {e}")
            if stats:
                self.tg._send(self._format_stats(stats, "WEEKLY SUMMARY"))

    def _check_30_session_report(self):
        if self.session_num < 30:
            return
        stats = journal.get_session_stats(30)
        if not stats:
            return
        capital_return = (
            (self.running_capital - Config.STARTING_CAPITAL)
            / Config.STARTING_CAPITAL * D("100")
        )
        self.tg._send(
            f"🏆 <b>Ravikiran PAPER TRADING BOT — 30-SESSION REPORT</b>\n"
            f"🧪 PAPER TRADING\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Sessions      : {stats['sessions']}\n"
            f"Total Trades  : {stats['total_trades']}\n"
            f"Win Rate      : {stats['win_rate']:.1f}%\n"
            f"Gross P&L     : ₹{float(stats['gross_pnl']):+,.2f}\n"
            f"Charges       : ₹{float(stats['charges']):,.2f}\n"
            f"Net P&L       : ₹{float(stats['net_pnl']):+,.2f}\n"
            f"Max Drawdown  : ₹{float(stats['max_drawdown']):,.2f}\n"
            f"Best Trade    : ₹{float(stats['best_trade']):+,.2f}\n"
            f"Worst Trade   : ₹{float(stats['worst_trade']):+,.2f}\n"
            f"Avg Win       : ₹{float(stats['avg_win']):+,.2f}\n"
            f"Avg Loss      : ₹{float(stats['avg_loss']):+,.2f}\n"
            f"Avg R:R       : {float(stats['avg_rr']):.2f}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Capital Start : ₹{float(Config.STARTING_CAPITAL):,.0f}\n"
            f"Capital Final : ₹{float(self.running_capital):,.2f}\n"
            f"Total Return  : {float(capital_return):+.2f}%\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 Review before LIVE decision\n"
            f"⏰ {self.tg._now()}"
        )

    def _format_stats(self, stats: dict, title: str) -> str:
        return (
            f"📊 <b>Ravikiran PAPER TRADING BOT — {title}</b>\n"
            f"🧪 PAPER TRADING\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Sessions     : {stats.get('sessions', 0)}\n"
            f"Total Trades : {stats.get('total_trades', 0)}\n"
            f"Win Rate     : {stats.get('win_rate', 0):.1f}%\n"
            f"Gross P&L    : ₹{float(stats.get('gross_pnl', 0)):+,.2f}\n"
            f"Charges      : ₹{float(stats.get('charges', 0)):,.2f}\n"
            f"Net P&L      : ₹{float(stats.get('net_pnl', 0)):+,.2f}\n"
            f"Max Drawdown : ₹{float(stats.get('max_drawdown', 0)):,.2f}\n"
            f"Avg R:R      : {float(stats.get('avg_rr', 0)):.2f}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📎 Full journal CSV attached (win rate + drawdown updated)\n"
            f"⏰ {self.tg._now()}"
        )
