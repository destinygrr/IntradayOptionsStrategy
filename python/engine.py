"""
engine.py
─────────
Main strategy engine. Runs two loops:
  - Signal loop:     every 60 seconds
  - Monitoring loop: every 15 seconds (once in position)

Trade rules:
  - Max 2 trades per day
  - No entry after 3:00 PM IST
  - Trade 1: MTM ₹1,100 → immediate full exit + stop day
  - Trade 2: 3-stage trail (Stage1=lock 1100, Stage2=lock recovery, Exit=target/EOD)
  - Trade 1 EOD: 15:15 IST
  - Trade 2 EOD: 14:45 IST (Q2 confirmed)
"""

import time
import logging
from datetime import datetime
import pytz

from config import (
    STARTING_CAPITAL, MAX_TRADES_PER_DAY,
    BLOCK_REPEAT_SIGNAL, ALLOW_REENTRY
)
from signals        import read_latest_signal, clear_signal_file
from instruments    import get_instrument_key, get_lot_size, get_atm_strike
from market_data    import (
    get_market_depth, get_nifty_spot, get_vix,
    get_option_chain, get_atm_delta, get_oi_levels
)
from paper_broker   import paper_broker
from risk           import risk_manager
from cost_model     import cost_model
from telegram_paper import telegram
from journal        import journal

logger = logging.getLogger(__name__)
IST    = pytz.timezone("Asia/Kolkata")

SIGNAL_LOOP_SEC  = 60
MONITOR_LOOP_SEC = 15


class StrategyEngine:

    def __init__(self):
        self.virtual_capital      = STARTING_CAPITAL
        self.trade_count          = 0
        self.stop_day             = False

        # ── BUG FIX: moved to instance variable so _attempt_entry can set it ──
        self.trade_entered_today  = False

        # Active position
        self.position             = None      # dict when in trade

        # Trade 1 stats (passed to Trade 2 recovery calc)
        self.t1_gross_loss_rs     = 0.0
        self.t1_charges_rs        = 0.0
        self.t1_slippage_rs       = 0.0

        # Trade 2 state
        self.t2_recovery_rs       = 0.0
        self.t2_stage1_locked     = False
        self.t2_stage2_locked     = False
        self.t2_target_price      = 0.0
        self.t2_target_pct        = 0.0
        self.t2_case_label        = "A"

        # Repeat signal guard
        self.last_signal_key      = None

        # Day P&L accumulator
        self.day_net_pnl          = 0.0

        logger.info("StrategyEngine initialized.")

    # ── Time Helper ────────────────────────────────────────────────────────────
    @staticmethod
    def _ist_time_str() -> str:
        return datetime.now(IST).strftime("%H:%M")

    # ── Entry ──────────────────────────────────────────────────────────────────
    def _attempt_entry(self, signal: dict):
        t = self._ist_time_str()

        if not risk_manager.is_entry_allowed(t):
            logger.info("No entry after 3:00 PM. Skipping.")
            return

        if self.trade_count >= MAX_TRADES_PER_DAY:
            logger.info("Max trades reached. Skipping signal.")
            return

        if self.stop_day:
            logger.info("Day stopped. No new entries.")
            return

        # ── Repeat signal guard ────────────────────────────────────────────────
        sig_key = f"{signal['strike']}{signal['direction']}{signal['expiry']}"
        if BLOCK_REPEAT_SIGNAL and sig_key == self.last_signal_key:
            logger.info(f"Repeat signal blocked: {sig_key}")
            return

        # ── Re-entry guard (Trade 2 from same signal as Trade 1) ──────────────
        if self.trade_count == 1 and not ALLOW_REENTRY:
            if sig_key == self.last_signal_key:
                logger.info("Re-entry blocked (ALLOW_REENTRY=NO).")
                return

        # ── Resolve instrument ─────────────────────────────────────────────────
        ikey = get_instrument_key(
            signal["strike"], signal["direction"], signal["expiry"]
        )
        if not ikey:
            logger.warning("Could not resolve instrument key. Skipping.")
            return

        lot_size = get_lot_size(ikey)
        qty      = lot_size

        # ── Fetch depth ────────────────────────────────────────────────────────
        depth = get_market_depth(ikey)
        if not depth:
            logger.warning("No depth data. Will retry next tick.")
            return

        # ── Simulate BUY fill ──────────────────────────────────────────────────
        fill_result = paper_broker.simulate_buy(depth, qty)
        if fill_result is None:
            logger.warning("InsufficientLiquidity on BUY. Will retry.")
            return
        if fill_result.get("rejected"):
            logger.warning("BUY rejected: spread too wide. Will retry.")
            return

        entry_fill  = fill_result["fill_price"]
        signal_prem = float(signal["premium"])
        slippage_rs = abs(entry_fill - signal_prem) * qty
        entry_time  = self._ist_time_str()

        # ── Supplementary market data ──────────────────────────────────────────
        spot      = get_nifty_spot() or 0.0
        chain     = get_option_chain(signal["expiry"])
        atm       = get_atm_strike(spot)
        delta     = get_atm_delta(chain, atm, signal["direction"])
        oi_levels = get_oi_levels(chain)

        # ══════════════════════════════════════════════════════════════════════
        # TRADE 1
        # ══════════════════════════════════════════════════════════════════════
        if self.trade_count == 0:
            levels = risk_manager.calc_trade1_levels(entry_fill, qty)

            self.position = {
                "trade_no":    1,
                "ikey":        ikey,
                "signal":      signal,
                "entry_fill":  entry_fill,
                "signal_prem": signal_prem,
                "qty":         qty,
                "lot_size":    lot_size,
                "sl_price":    levels["sl_price"],
                "target_price":levels["target_price"],
                "slippage_rs": slippage_rs,
                "entry_time":  entry_time
            }

            self.trade_count        += 1
            self.trade_entered_today = True   # ── BUG FIX applied here ──
            self.last_signal_key     = sig_key

            clear_signal_file()

            telegram.alert_trade1_entry(
                signal, entry_fill, lot_size,
                levels["sl_price"], levels["target_price"],
                delta, oi_levels, spot
            )
            logger.info(f"Trade 1 entered at ₹{entry_fill:.2f}")

        # ══════════════════════════════════════════════════════════════════════
        # TRADE 2
        # ══════════════════════════════════════════════════════════════════════
        elif self.trade_count == 1:

            # Estimate T2 round-trip charges at entry time (sell_price unknown → symmetric)
            t2_charges_est = cost_model.get_round_trip_charges(
                qty, entry_fill, entry_fill, ikey
            )

            # Recovery amount (Q3 confirmed formula)
            self.t2_recovery_rs = risk_manager.calculate_recovery_amount(
                self.t1_gross_loss_rs,
                self.t1_charges_rs,
                self.t1_slippage_rs,
                t2_charges_est,
                slippage_rs          # T2 entry slippage
            )

            # Case A / Case B target selection
            tgt_pct, tgt_price, case = risk_manager.select_trade2_target(
                entry_fill, qty, self.t2_recovery_rs
            )
            self.t2_target_price = tgt_price
            self.t2_target_pct   = tgt_pct
            self.t2_case_label   = case

            # T2 initial SL = 15% of fill
            sl_price = round(entry_fill * (1 - 0.15), 2)

            self.position = {
                "trade_no":    2,
                "ikey":        ikey,
                "signal":      signal,
                "entry_fill":  entry_fill,
                "signal_prem": signal_prem,
                "qty":         qty,
                "lot_size":    lot_size,
                "sl_price":    sl_price,
                "target_price":tgt_price,
                "slippage_rs": slippage_rs,
                "entry_time":  entry_time
            }

            self.t2_stage1_locked    = False
            self.t2_stage2_locked    = False
            self.trade_count        += 1
            self.trade_entered_today = True   # ── BUG FIX applied here ──
            self.last_signal_key     = sig_key

            clear_signal_file()

            telegram.alert_trade2_entry(
                signal, entry_fill, lot_size,
                sl_price, tgt_price, tgt_pct,
                case, self.t2_recovery_rs,
                delta, spot
            )
            logger.info(
                f"Trade 2 entered at ₹{entry_fill:.2f} | "
                f"Case {case} | Recovery ₹{self.t2_recovery_rs:.2f}"
            )

    # ── Exit ───────────────────────────────────────────────────────────────────
    def _execute_exit(self, ltp: float, reason: str):
        pos  = self.position
        ikey = pos["ikey"]
        qty  = pos["qty"]

        # Simulate SELL fill from live depth
        depth = get_market_depth(ikey)
        if depth:
            sell_result = paper_broker.simulate_sell(depth, qty)
            exit_fill   = sell_result["fill_price"] if sell_result else ltp
        else:
            exit_fill = ltp   # Fallback to last known LTP

        exit_time = self._ist_time_str()

        # Actual round-trip charges now that both sides are known
        charges = cost_model.get_round_trip_charges(
            qty, pos["entry_fill"], exit_fill, ikey
        )

        gross_pnl = round((exit_fill - pos["entry_fill"]) * qty, 2)
        net_pnl   = round(gross_pnl - charges - pos["slippage_rs"], 2)

        self.day_net_pnl     += net_pnl
        self.virtual_capital += net_pnl

        # Write to cumulative journal CSV
        journal.log_trade(
            trade_no        = pos["trade_no"],
            direction       = pos["signal"]["direction"],
            strike          = pos["signal"]["strike"],
            expiry          = pos["signal"]["expiry"],
            lot_size        = pos["lot_size"],
            signal_premium  = pos["signal_prem"],
            entry_fill      = pos["entry_fill"],
            exit_fill       = exit_fill,
            qty             = qty,
            charges         = charges,
            slippage_rs     = pos["slippage_rs"],
            exit_reason     = reason,
            entry_time      = pos["entry_time"],
            exit_time       = exit_time,
            recovery_target = self.t2_recovery_rs if pos["trade_no"] == 2 else 0.0
        )

        # ── Trade 1 exit handling ──────────────────────────────────────────────
        if pos["trade_no"] == 1:
            # Carry forward T1 stats to T2 recovery formula
            if gross_pnl < 0:
                self.t1_gross_loss_rs = abs(gross_pnl)
            self.t1_charges_rs  = charges
            self.t1_slippage_rs = pos["slippage_rs"]

            telegram.alert_trade1_exit(
                exit_fill, pos["entry_fill"], qty,
                reason, charges, net_pnl, pos["slippage_rs"]
            )

            # SL = allow Trade 2. All other exits = stop day.
            if reason != "SL":
                self.stop_day = True

        # ── Trade 2 exit handling ──────────────────────────────────────────────
        elif pos["trade_no"] == 2:
            telegram.alert_trade2_exit(
                exit_fill, pos["entry_fill"], qty,
                reason, charges, net_pnl, pos["slippage_rs"],
                self.t2_recovery_rs, self.day_net_pnl
            )
            self.stop_day = True   # Always stop day after Trade 2 exit

        self.position = None
        logger.info(
            f"Trade {pos['trade_no']} exit: {reason} | "
            f"gross=₹{gross_pnl:.2f} | net=₹{net_pnl:.2f}"
        )

    # ── Monitoring Loop ────────────────────────────────────────────────────────
    def _monitor_position(self):
        pos  = self.position
        ikey = pos["ikey"]
        qty  = pos["qty"]

        depth = get_market_depth(ikey)
        if not depth:
            logger.warning("No depth in monitor loop. Waiting next tick.")
            return

        ltp = depth.get("ltp", pos["entry_fill"])
        t   = self._ist_time_str()

        # ══════════════════════════════════════════════════════════════════════
        # TRADE 1 MONITORING
        # ══════════════════════════════════════════════════════════════════════
        if pos["trade_no"] == 1:
            reason = risk_manager.check_trade1_exit(
                ltp,
                pos["entry_fill"],
                qty,
                pos["sl_price"],
                pos["target_price"],
                t
            )
            if reason:
                self._execute_exit(ltp, reason)

        # ══════════════════════════════════════════════════════════════════════
        # TRADE 2 MONITORING — 3-stage trail
        # ══════════════════════════════════════════════════════════════════════
        elif pos["trade_no"] == 2:
            result = risk_manager.check_trade2_stages(
                current_ltp      = ltp,
                entry_fill       = pos["entry_fill"],
                qty              = qty,
                current_sl       = pos["sl_price"],
                target_price     = self.t2_target_price,
                recovery_rs      = self.t2_recovery_rs,
                current_time_str = t,
                stage1_locked    = self.t2_stage1_locked,
                stage2_locked    = self.t2_stage2_locked
            )

            # Update SL in live position dict if trail moved it
            if result["new_sl"] != pos["sl_price"]:
                pos["sl_price"] = result["new_sl"]

            # Persist stage lock flags
            self.t2_stage1_locked = result["stage1_locked"]
            self.t2_stage2_locked = result["stage2_locked"]

            # Send trail alert only on the tick the stage first triggers
            current_mtm = (ltp - pos["entry_fill"]) * qty
            if result["stage_triggered"] == "STAGE_1":
                telegram.alert_trade2_stage(
                    "STAGE_1",
                    result["new_sl"],
                    current_mtm
                )
            elif result["stage_triggered"] == "STAGE_2":
                telegram.alert_trade2_stage(
                    "STAGE_2",
                    result["new_sl"],
                    current_mtm,
                    self.t2_recovery_rs
                )

            # Execute exit if any stage returned an exit reason
            if result["exit_reason"]:
                self._execute_exit(ltp, result["exit_reason"])

    # ── Main Run Loop ──────────────────────────────────────────────────────────
    def run(self):
        logger.info("Engine started.")

        # Session start alert with live VIX
        vix = get_vix()
        telegram.alert_session_start(
            journal.get_session_no(),
            self.virtual_capital,
            vix
        )

        while True:
            t = self._ist_time_str()

            # Hard stop at 15:30 — all exits done by now
            if t >= "15:30" and not self.position:
                break

            if self.position:
                # ── Monitoring loop — 15 second interval ──────────────────────
                self._monitor_position()
                time.sleep(MONITOR_LOOP_SEC)

            else:
                if not self.stop_day:
                    # ── Signal loop — 60 second interval ──────────────────────
                    signal = read_latest_signal()
                    if signal:
                        self._attempt_entry(signal)
                time.sleep(SIGNAL_LOOP_SEC)

        # ══════════════════════════════════════════════════════════════════════
        # EOD REPORTS
        # ══════════════════════════════════════════════════════════════════════

        # ── BUG FIX: now uses self.trade_entered_today (instance variable) ───
        if not self.trade_entered_today:
            telegram.alert_no_trade()

        # Friday EOD — weekly stats + full CSV upload to Telegram
        if journal.is_friday_eod():
            stats = journal.get_weekly_stats()
            telegram.alert_friday_report(
                stats,
                journal_path="python/data/trade_journal.csv"
            )

        # 30-session milestone report
        if journal.is_30th_session():
            stats = journal.get_30_session_stats()
            telegram.alert_30_session_report(
                stats,
                journal_path="python/data/trade_journal.csv"
            )

        logger.info(
            f"Engine stopped. "
            f"Day Net P&L: ₹{self.day_net_pnl:.2f} | "
            f"Virtual Capital: ₹{self.virtual_capital:.2f}"
        )
