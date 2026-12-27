# python/engine.py
# Main paper trading engine loop
# Reads signals from latest_signal.json (written by runner.js)
# Fetches bid/ask depth from Upstox
# Simulates fills, tracks positions, sends Telegram alerts
# Writes to trade journal

import sys
import time
from datetime import datetime, date
from decimal import Decimal

import signals as sig_module
import instruments
import journal
from config import Config
from market_data import MarketData, MarketDepthError
from paper_broker import PaperBroker, InsufficientLiquidity, SpreadTooWide
from risk import Position
from telegram_paper import TelegramPaper

D = Decimal


def _ist_now() -> datetime:
    return datetime.now(Config.IST)


def _ist_time_str() -> str:
    return _ist_now().strftime("%I:%M:%S %p")


def _is_entry_allowed(ist: datetime) -> bool:
    """Returns True if current time is within entry window (09:15–15:00)."""
    t = ist.hour * 100 + ist.minute
    return 915 <= t < (Config.LAST_ENTRY_HH * 100 + Config.LAST_ENTRY_MM)


def _is_market_open(ist: datetime) -> bool:
    """Returns True if current time is within trading session (09:15–15:15)."""
    t = ist.hour * 100 + ist.minute
    return 915 <= t < (Config.SQUARE_OFF_HH * 100 + Config.SQUARE_OFF_MM)


def _is_eod(ist: datetime) -> bool:
    """Returns True at or after 15:15 IST."""
    t = ist.hour * 100 + ist.minute
    return t >= (Config.SQUARE_OFF_HH * 100 + Config.SQUARE_OFF_MM)


class PaperEngine:

    def __init__(self):
        Config.validate()

        self.tg          = TelegramPaper()
        self.md          = MarketData(Config.ANALYTICS_TOKEN)
        self.broker      = PaperBroker()

        # Session state
        self.session_num : int            = journal.get_session_number()
        self.position    : Position | None = None
        self.daily_trades: int            = 0
        self.last_signal_id: str | None   = None
        self.last_exit_signal_id: str | None = None   # for BLOCK_REPEAT_SIGNAL
        self.trail_activated_at: str      = ""

        # Running capital from journal (cumulative across all sessions)
        self.running_capital: Decimal = journal.get_running_capital()

        print(
            f"🐍 Paper Engine started — "
            f"Session #{self.session_num} | "
            f"Capital ₹{float(self.running_capital):,.2f} | "
            f"Block Repeat: {Config.BLOCK_REPEAT_SIGNAL} | "
            f"Re-entry: {Config.ALLOW_REENTRY}"
        )

    # ── Entry gate checks ──────────────────────────────────────────

    def _can_enter(self) -> tuple[bool, str]:
        """Returns (True, '') or (False, reason_string)."""

        if self.position is not None:
            return False, "Position already open"

        if self.daily_trades >= Config.MAX_TRADES_DAY:
            return False, f"Max trades ({Config.MAX_TRADES_DAY}) reached today"

        daily_pnl = journal.get_daily_pnl()
        if daily_pnl <= -Config.MAX_DAILY_LOSS:
            return False, f"Daily loss limit ₹{Config.MAX_DAILY_LOSS} hit"

        if not _is_entry_allowed(_ist_now()):
            return False, "Past last entry time (3:00 PM)"

        return True, ""

    # ── Signal handling ───────────────────────────────────────────

    def _process_signal(self, signal: dict) -> bool:
        """
        Attempts to enter a paper trade on the given signal.
        Returns True if entry successful, False otherwise.
        """
        can, reason = self._can_enter()
        if not can:
            print(f"⛔ Entry blocked: {reason}")
            return False

        # BLOCK_REPEAT_SIGNAL check
        if Config.BLOCK_REPEAT_SIGNAL:
            sig_key = (
                f"{signal['atm_strike']}_{signal['direction']}"
            )
            if sig_key == self.last_exit_signal_id:
                print(
                    f"⛔ Repeat signal blocked: {sig_key} "
                    f"(BLOCK_REPEAT_SIGNAL=YES)"
                )
                return False

        # ALLOW_REENTRY check
        if not Config.ALLOW_REENTRY and self.last_signal_id is not None:
            if signal["signal_id"] == self.last_signal_id:
                print(
                    f"⛔ Re-entry blocked on signal_id {signal['signal_id']} "
                    f"(ALLOW_REENTRY=NO)"
                )
                return False

        # Resolve Upstox instrument key
        try:
            contract = instruments.resolve_instrument(
                strike      = signal["atm_strike"],
                option_type = signal["direction"],
                expiry      = signal["expiry"] or "",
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

        # Fetch market depth
        try:
            depth = self.md.get_depth(contract["instrument_key"])
            print(
                f"📊 Depth: Bid ₹{float(depth['bids'][0][0]):,.2f} | "
                f"Ask ₹{float(depth['asks'][0][0]):,.2f} | "
                f"LTP ₹{float(depth['ltp']):,.2f}"
            )
        except MarketDepthError as e:
            print(f"⚠️  Market depth failed: {e}")
            return False

        # Simulate fill
        try:
            fill = self.broker.buy(depth, contract["quantity"])
            print(
                f"✅ Fill: ₹{float(fill['average_price']):,.2f} | "
                f"Levels: {fill['slippage_levels']}"
            )
        except SpreadTooWide as e:
            print(f"⚠️  Entry rejected — spread too wide: {e}")
            return False
        except InsufficientLiquidity as e:
            print(f"⚠️  Entry rejected — insufficient depth: {e}")
            return False

        slippage = self.broker.slippage(
            signal["entry_premium"],
            fill["average_price"],
        )

        # Create position
        self.position = Position(
            symbol         = contract["trading_symbol"],
            instrument_key = contract["instrument_key"],
            direction      = signal["direction"],
            atm_strike     = signal["atm_strike"],
            expiry         = contract["expiry"],
            lot_size       = contract["lot_size"],
            quantity       = contract["quantity"],
            entry_price    = fill["average_price"],
            signal_premium = signal["entry_premium"],
            entry_spot     = signal["entry_spot"],
            entry_delta    = signal["entry_delta"],
            entry_time     = _ist_time_str(),
            signal_name    = signal["signal_name"],
            confidence     = signal["confidence"],
            total_score    = signal["total_score"],
        )

        self.last_signal_id    = signal["signal_id"]
        self.trail_activated_at = ""
        self.daily_trades      += 1

        print(
            f"📈 Position opened: {self.position.atm_strike} "
            f"{self.position.direction} | "
            f"Entry ₹{float(self.position.entry_price):,.2f} | "
            f"SL ₹{float(self.position.initial_sl):,.2f} | "
            f"Target ₹{float(self.position.target):,.2f}"
        )

        # Send entry alert
        self.tg.entry_filled(signal, self.position, fill, slippage)

        # Send max trades alert if limit hit
        if self.daily_trades >= Config.MAX_TRADES_DAY:
            self.tg.max_trades_hit(self.daily_trades)

        return True

    # ── Position monitoring ───────────────────────────────────────

    def _monitor_position(self, force_exit: bool = False) -> bool:
        """
        Fetches current bid and evaluates position.
        Returns True if position was closed, False if still open.
        """
        if self.position is None:
            return False

        # Fetch current depth
        try:
            depth = self.md.get_depth(self.position.instrument_key)
        except MarketDepthError as e:
            print(f"⚠️  Depth fetch failed during monitoring: {e}")
            return False

        executable_bid = depth["bids"][0][0]

        print(self.position.summary(executable_bid))

        result = self.position.evaluate(executable_bid, force_exit)

        if result == "TRAIL_ACTIVATED":
            self.trail_activated_at = _ist_time_str()
            print(
                f"🟡 Trail activated! MTM ₹{float(self.position.mtm(executable_bid)):+,.2f} "
                f"| New SL ₹{float(self.position.current_sl):,.2f}"
            )
            self.tg.trail_activated(self.position, executable_bid)
            return False   # Position still open

        if result in ("TARGET", "INITIAL_SL", "TRAIL_SL", "EOD_EXIT"):
            # Execute simulated exit
            try:
                exit_fill = self.broker.sell(depth, self.position.quantity)
                exit_price = exit_fill["average_price"]
            except InsufficientLiquidity as e:
                print(f"⚠️  Exit depth insufficient — retrying next tick: {e}")
                return False   # Retry — do NOT invent a fill

            # Calculate gross P&L
            gross_pnl = self.position.mtm(exit_price)
            self.running_capital += gross_pnl

            exit_time = _ist_time_str()

            print(
                f"{'🟢' if gross_pnl >= D('0') else '🔴'} "
                f"Exited: {result} | "
                f"Exit ₹{float(exit_price):,.2f} | "
                f"P&L ₹{float(gross_pnl):+,.2f}"
            )

            # Send exit alert
            self.tg.exited(self.position, exit_price, exit_fill, result)

            # Log to journal
            journal.log_trade(
                position          = self.position,
                exit_price        = exit_price,
                exit_fill         = exit_fill,
                exit_reason       = result,
                exit_time         = exit_time,
                running_capital   = self.running_capital,
                signal            = {
                    "vix"              : self.position.signal_name,
                    "support_strike"   : "",
                    "resistance_strike": "",
                },
                trail_activated_at = self.trail_activated_at,
            )

            # Set last exit signal key for BLOCK_REPEAT_SIGNAL
            self.last_exit_signal_id = (
                f"{self.position.atm_strike}_{self.position.direction}"
            )

            self.position = None
            return True

        return False   # HOLD

    # ── Main run loop ─────────────────────────────────────────────

    def run(self):
        """
        Main loop:
        - Waits for market open
        - Checks for new signals every LOOP_INTERVAL_S seconds
        - Monitors open position every MONITOR_INTERVAL_S seconds
        - Sends EOD summary and exits cleanly at 15:15 IST
        """
        print("🐍 Waiting for market to open (09:15 AM IST)...")

        # Wait for market open
        while True:
            ist = _ist_now()
            if ist.weekday() >= 5:
                print("🕐 Weekend — paper engine exiting.")
                sys.exit(0)
            if _is_market_open(ist):
                break
            if _is_eod(ist):
                print("🕐 Market already closed — paper engine exiting.")
                sys.exit(0)
            time.sleep(15)

        # Send started alert
        self.tg.started(
            block_repeat   = Config.BLOCK_REPEAT_SIGNAL,
            allow_reentry  = Config.ALLOW_REENTRY,
            session_number = self.session_num,
        )

        print(
            f"🟢 Paper Engine active — "
            f"Session #{self.session_num} | "
            f"{_ist_time_str()}"
        )

        # ── Main trading loop ─────────────────────────────────────
        while True:
            ist = _ist_now()

            # ── EOD check ─────────────────────────────────────────
            if _is_eod(ist):
                print("🏁 15:15 IST — EOD square-off.")

                # Force-exit any open position
                if self.position is not None:
                    print("⏰ Forcing EOD exit on open position...")
                    self._monitor_position(force_exit=True)

                # Send EOD summary
                daily_trades = journal.get_daily_trades()
                self.tg.eod_summary(
                    session_number  = self.session_num,
                    trades          = daily_trades,
                    running_capital = self.running_capital,
                )

                # Check 30-session milestone
                self._check_30_session_report()

                # Check weekly summary (Fridays only)
                self._check_weekly_summary()

                # Clean shutdown
                self.tg.stopped()
                print("✅ Paper Engine shutdown complete.")
                sys.exit(0)

            # ── Active position → monitor more frequently ─────────
            if self.position is not None:
                self._monitor_position()
                time.sleep(Config.MONITOR_INTERVAL_S)
                continue

            # ── No position → check for new signal ───────────────
            signal = sig_module.get_signal(self.last_signal_id)

            if signal is not None:
                print(
                    f"📨 New signal: {signal['signal_name']} | "
                    f"Score {signal['total_score']} | "
                    f"{signal['atm_strike']} {signal['direction']} | "
                    f"Premium ₹{float(signal['entry_premium']):,.2f}"
                )
                self._process_signal(signal)
            else:
                print(
                    f"📭 No new signal | Trades: {self.daily_trades} | "
                    f"{_ist_time_str()}"
                )

            time.sleep(Config.LOOP_INTERVAL_S)

    # ── Milestone reports ─────────────────────────────────────────

    def _check_weekly_summary(self):
        stats = journal.get_weekly_stats()
        if stats is None or not stats:
            return
        self.tg._send(self._format_stats_message(stats, "WEEKLY SUMMARY"))

    def _check_30_session_report(self):
        if self.session_num < 30:
            return
        stats = journal.get_session_stats(30)
        if not stats:
            return
        capital_final = self.running_capital
        capital_return = (
            (capital_final - Config.STARTING_CAPITAL)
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
            f"Max Drawdown  : ₹{float(stats['max_drawdown']):,.2f}\n"
            f"Best Trade    : ₹{float(stats['best_trade']):+,.2f}\n"
            f"Worst Trade   : ₹{float(stats['worst_trade']):+,.2f}\n"
            f"Avg Win       : ₹{float(stats['avg_win']):+,.2f}\n"
            f"Avg Loss      : ₹{float(stats['avg_loss']):+,.2f}\n"
            f"Avg R:R       : {float(stats['avg_rr']):.2f}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Capital Start : ₹{float(Config.STARTING_CAPITAL):,.0f}\n"
            f"Capital Final : ₹{float(capital_final):,.2f}\n"
            f"Total Return  : {float(capital_return):+.2f}%\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 Review performance before LIVE decision\n"
            f"⏰ {self.tg._now()}"
        )

    def _format_stats_message(self, stats: dict, title: str) -> str:
        return (
            f"📊 <b>Ravikiran PAPER TRADING BOT — {title}</b>\n"
            f"🧪 PAPER TRADING\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Sessions      : {stats.get('sessions', 0)}\n"
            f"Total Trades  : {stats.get('total_trades', 0)}\n"
            f"Win Rate      : {stats.get('win_rate', 0):.1f}%\n"
            f"Gross P&L     : ₹{float(stats.get('gross_pnl', 0)):+,.2f}\n"
            f"Max Drawdown  : ₹{float(stats.get('max_drawdown', 0)):,.2f}\n"
            f"Avg R:R       : {float(stats.get('avg_rr', 0)):.2f}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏰ {self.tg._now()}"
        )
