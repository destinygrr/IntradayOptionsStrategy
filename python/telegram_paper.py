# python/telegram_paper.py
# All Telegram alerts for Ravikiran PAPER TRADING BOT
# Uses PAPER_TELEGRAM_BOT_TOKEN and PAPER_TELEGRAM_CHAT_ID

from datetime import datetime
from decimal import Decimal

import requests

from config import Config
from risk import Position

D = Decimal


class TelegramPaper:

    def __init__(self):
        self._url = (
            f"https://api.telegram.org/bot"
            f"{Config.PAPER_TG_TOKEN}/sendMessage"
        )

    # ── Internal sender ───────────────────────────────────────────

    def _send(self, message: str) -> bool:
        if not Config.PAPER_TG_TOKEN or not Config.PAPER_TG_CHAT:
            print("⚠️  Paper Telegram credentials missing — alert skipped.")
            return False
        try:
            resp = requests.post(
                self._url,
                json={
                    "chat_id"   : Config.PAPER_TG_CHAT,
                    "text"      : message,
                    "parse_mode": "HTML",
                },
                timeout=8,
            )
            resp.raise_for_status()
            if not resp.json().get("ok"):
                print(f"⚠️  Telegram returned ok=false: {resp.text}")
                return False
            return True
        except requests.RequestException as e:
            print(f"⚠️  Telegram send failed: {e}")
            return False

    # ── Helpers ───────────────────────────────────────────────────

    @staticmethod
    def _now() -> str:
        return datetime.now(Config.IST).strftime("%I:%M:%S %p IST")

    @staticmethod
    def _today() -> str:
        return datetime.now(Config.IST).strftime("%d-%b-%Y")

    # ── ALERT 1: Bot Started ──────────────────────────────────────

    def started(
        self,
        block_repeat   : bool,
        allow_reentry  : bool,
        session_number : int,
    ) -> bool:
        return self._send(
            f"🟢 <b>Ravikiran PAPER TRADING BOT — STARTED</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 Date        : {self._today()}\n"
            f"🧪 Mode        : PAPER TRADING\n"
            f"📈 Index       : NIFTY 50\n"
            f"📡 Data        : UPSTOX (Bid/Ask fills)\n"
            f"📊 Session     : #{session_number}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Strategy       : 7-Rule Signal Engine\n"
            f"Trading        : CE / PE BUYING ONLY\n"
            f"Lots           : {Config.LOTS}\n"
            f"Initial SL     : 15% of fill price\n"
            f"Target         : 20% of fill price\n"
            f"MTM Exit       : ₹{Config.TRAIL_MTM} → EXIT + STOP DAY\n"
            f"Max Trades/Day : {Config.MAX_TRADES_DAY}\n"
            f"Max Daily Loss : ₹{Config.MAX_DAILY_LOSS}\n"
            f"Capital        : ₹{Config.STARTING_CAPITAL:,.0f}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Trade Rules    :\n"
            f"  Trade 1 Profit → STOP DAY\n"
            f"  Trade 1 SL    → Allow Trade 2\n"
            f"  Trade 2 Any   → STOP DAY\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Block Repeat   : {'YES' if block_repeat else 'NO'}\n"
            f"Re-entry       : {'YES' if allow_reentry else 'NO'}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Entry Start    : 09:15 AM\n"
            f"Square-off     : 03:15 PM\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏰ {self._now()}"
        )

    # ── ALERT 2: Entry Filled ─────────────────────────────────────

    def entry_filled(
        self,
        signal  : dict,
        position: Position,
        fill    : dict,
        slippage: dict,
    ) -> bool:
        stars     = "⭐⭐" if signal["confidence"] == "HIGH" else "⭐"
        score     = signal["total_score"]
        score_str = f"+{score}" if score > 0 else str(score)

        rules = signal.get("rule_results", [])

        def fmt(idx):
            if idx >= len(rules):
                return "N/A"
            v = rules[idx].get("score")
            return f"+{v}" if v is not None and v > 0 else str(v) if v is not None else "N/A"

        def val(idx):
            if idx >= len(rules):
                return ""
            return str(rules[idx].get("value", ""))[:60]

        rule_lines = (
            f"PCR       : {fmt(0)}  ({val(0)})\n"
            f"Max Pain  : {fmt(1)}  ({val(1)})\n"
            f"OI S/R    : {fmt(2)}\n"
            f"Change OI : {fmt(3)}  ({val(3)})\n"
            f"IV Skew   : {fmt(4)}\n"
            f"VIX       : {fmt(5)}  ({signal.get('vix', 'N/A')})\n"
            f"Vol-OI    : {fmt(6)}"
        )

        capital_used   = position.entry_price * position.quantity
        slip_rs        = slippage["slippage_rs"]
        slip_indicator = "🔴" if slip_rs > D("0") else "🟢"
        trade_num      = signal.get("trade_number_today", "")
        trade_label    = f" (Trade #{trade_num} today)" if trade_num else ""

        return self._send(
            f"🎯 <b>Ravikiran PAPER TRADING BOT — ENTRY FILLED</b>\n"
            f"🧪 PAPER TRADING{trade_label}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Signal     : <b>{signal['signal_name']}</b>\n"
            f"Confidence : {signal['confidence']} {stars}\n"
            f"Score      : {score_str} / 10\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Spot Price : ₹{float(position.entry_spot):,.2f}\n"
            f"Strike     : {position.atm_strike} {position.direction} (ATM)\n"
            f"Expiry     : {position.expiry}\n"
            f"Quantity   : {position.quantity} (Lot: {position.lot_size})\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Signal LTP : ₹{float(slippage['signal_premium']):,.2f}\n"
            f"Best BID   : ₹{float(fill['best_bid']):,.2f}\n"
            f"Best ASK   : ₹{float(fill['best_ask']):,.2f}\n"
            f"Fill Price : ₹{float(position.entry_price):,.2f}\n"
            f"Capital    : ₹{float(capital_used):,.2f}\n"
            f"{slip_indicator} Slippage : ₹{float(slip_rs):+,.2f}"
            f" ({float(slippage['slippage_pct']):+.2f}%)\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔴 SL      : ₹{float(position.initial_sl):,.3f} (-15%)\n"
            f"🟢 Target  : ₹{float(position.target):,.2f} (+20%)\n"
            f"🟡 MTM Exit: ₹{float(position.mtm_trigger):,.3f}"
            f" (₹{float(Config.TRAIL_MTM):,.0f} MTM → EXIT)\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 RULE BREAKDOWN\n"
            f"{rule_lines}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✅ PAPER POSITION OPENED\n"
            f"⏰ Entry    : {self._now()}\n"
            f"⚠️ Exit by 03:15 PM IST"
        )

    # ── ALERT 3: Exit ─────────────────────────────────────────────
    # Handles: MTM_PROFIT / TARGET / INITIAL_SL / EOD_EXIT

    def exited(
        self,
        position        : Position,
        exit_price      : Decimal,
        exit_fill       : dict,
        reason          : str,
        profitable_today: bool = False,   # True = no more trades today
        trade_number    : int  = 1,
    ) -> bool:

        # Title per reason
        titles = {
            "MTM_PROFIT": "🟢 <b>Ravikiran PAPER TRADING BOT — MTM TARGET HIT!</b>",
            "TARGET"    : "🟢 <b>Ravikiran PAPER TRADING BOT — 20% TARGET HIT!</b>",
            "INITIAL_SL": "🔴 <b>Ravikiran PAPER TRADING BOT — STOP LOSS HIT</b>",
            "EOD_EXIT"  : "🔵 <b>Ravikiran PAPER TRADING BOT — EOD SQUARE-OFF</b>",
        }

        # Reason detail line
        reason_lines = {
            "MTM_PROFIT": f"✅ ₹{float(Config.TRAIL_MTM):,.0f} MTM PROFIT — EXITING FULLY",
            "TARGET"    : f"✅ 20% TARGET ACHIEVED",
            "INITIAL_SL": f"❌ 15% STOP LOSS HIT",
            "EOD_EXIT"  : f"⏰ 03:15 PM EOD FORCED EXIT",
        }

        pnl      = position.mtm(exit_price)
        pnl_pct  = (
            (pnl / (position.entry_price * position.quantity)) * D("100")
            if position.entry_price * position.quantity > D("0") else D("0")
        )
        pnl_icon = "✅" if pnl >= D("0") else "❌"
        title    = titles.get(reason, "🔵 <b>POSITION CLOSED</b>")
        r_line   = reason_lines.get(reason, "POSITION CLOSED")

        # What happens next
        if reason in ("MTM_PROFIT", "TARGET"):
            next_line = "🛑 NO MORE TRADES TODAY (profit taken)"
        elif reason == "INITIAL_SL":
            if trade_number >= Config.MAX_TRADES_DAY:
                next_line = "🛑 NO MORE TRADES TODAY (max trades reached)"
            else:
                next_line = f"🔄 Trade {trade_number + 1} allowed if signal fires"
        else:
            next_line = "🛑 SESSION CLOSED"

        return self._send(
            f"{title}\n"
            f"🧪 PAPER TRADING (Trade #{trade_number})\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Strike     : {position.atm_strike} {position.direction}\n"
            f"Quantity   : {position.quantity}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Entry      : ₹{float(position.entry_price):,.2f}\n"
            f"Exit Fill  : ₹{float(exit_price):,.2f}\n"
            f"Exit BID   : ₹{float(exit_fill.get('best_bid', exit_price)):,.2f}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{r_line}\n"
            f"{pnl_icon} Gross P&L : ₹{float(pnl):+,.2f}\n"
            f"Return     : {float(pnl_pct):+.2f}%\n"
            f"Peak MTM   : ₹{float(position.highest_mtm):+,.2f}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✅ FULL POSITION CLOSED\n"
            f"{next_line}\n"
            f"⏰ {self._now()}"
        )

    # ── ALERT 4: Daily Loss Limit ─────────────────────────────────

    def daily_loss_limit(self, daily_pnl: Decimal) -> bool:
        return self._send(
            f"🛑 <b>Ravikiran PAPER TRADING BOT — DAILY LOSS LIMIT</b>\n"
            f"🧪 PAPER TRADING\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Daily P&L  : ₹{float(daily_pnl):+,.2f}\n"
            f"Limit      : ₹{float(Config.MAX_DAILY_LOSS):,.0f}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🚫 NO MORE ENTRIES TODAY\n"
            f"⏰ {self._now()}"
        )

    # ── ALERT 5: EOD Summary ──────────────────────────────────────

    def eod_summary(
        self,
        session_number : int,
        trades         : list,
        running_capital: Decimal,
    ) -> bool:
        total    = len(trades)
        wins     = sum(1 for t in trades if t["pnl"] > D("0"))
        losses   = sum(1 for t in trades if t["pnl"] < D("0"))
        be       = sum(1 for t in trades if t["pnl"] == D("0"))
        gross    = sum(t["pnl"] for t in trades)
        win_rate = (wins / total * 100) if total > 0 else 0

        trade_lines = ""
        for i, t in enumerate(trades, 1):
            icon = "✅" if t["pnl"] >= D("0") else "❌"
            trade_lines += (
                f"Trade {i} {t['direction']}: "
                f"{icon} ₹{float(t['pnl']):+,.2f} "
                f"({t.get('reason', '')})\n"
            )

        capital_change = running_capital - Config.STARTING_CAPITAL
        capital_pct    = (
            (capital_change / Config.STARTING_CAPITAL) * D("100")
            if Config.STARTING_CAPITAL > D("0") else D("0")
        )

        return self._send(
            f"📊 <b>Ravikiran PAPER TRADING BOT — EOD SUMMARY</b>\n"
            f"🧪 PAPER TRADING\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 Date    : {self._today()}\n"
            f"📊 Session : #{session_number}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Total Trades  : {total}\n"
            f"Winning       : {wins}\n"
            f"Losing        : {losses}\n"
            f"Breakeven     : {be}\n"
            f"Win Rate      : {win_rate:.1f}%\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{trade_lines}"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 Gross P&L  : ₹{float(gross):+,.2f}\n"
            f"Charges        : Not included\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Capital Start  : ₹{float(Config.STARTING_CAPITAL):,.0f}\n"
            f"Capital Now    : ₹{float(running_capital):,.2f}\n"
            f"Total Return   : ₹{float(capital_change):+,.2f}"
            f" ({float(capital_pct):+.2f}%)\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Open Positions : 0\n"
            f"⏰ {self._now()}"
        )

    # ── ALERT 6: Bot Stopped Cleanly ─────────────────────────────

    def stopped(self) -> bool:
        return self._send(
            f"✅ <b>Ravikiran PAPER TRADING BOT — EXITED CLEANLY</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Mode           : PAPER\n"
            f"Open Positions : 0\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🛑 TRADING SESSION CLOSED\n"
            f"⏰ {self._now()}"
        )
