"""
telegram_paper.py
─────────────────
All Telegram alert types for Ravikiran PAPER TRADING BOT.
Sends to PAPER_TELEGRAM_BOT_TOKEN / PAPER_TELEGRAM_CHAT_ID.
"""

import logging
import requests
from io import BytesIO
from config import PAPER_TELEGRAM_BOT_TOKEN, PAPER_TELEGRAM_CHAT_ID

logger = logging.getLogger(__name__)

BOT_NAME = "Ravikiran PAPER TRADING BOT"


class TelegramPaper:

    def __init__(self):
        self.token   = PAPER_TELEGRAM_BOT_TOKEN
        self.chat_id = PAPER_TELEGRAM_CHAT_ID
        self.base    = f"https://api.telegram.org/bot{self.token}"

    # ── Core Send ──────────────────────────────────────────────────────────────
    def send_message(self, text: str):
        if not self.token or not self.chat_id:
            logger.warning("Telegram credentials missing. Skipping alert.")
            return
        try:
            resp = requests.post(
                f"{self.base}/sendMessage",
                json={
                    "chat_id":    self.chat_id,
                    "text":       text,
                    "parse_mode": "Markdown"
                },
                timeout=10
            )
            if resp.status_code != 200:
                logger.error(f"Telegram send failed: {resp.text}")
        except Exception as e:
            logger.error(f"Telegram exception: {e}")

    def send_document(self, file_path: str, caption: str = ""):
        """Sends a file (CSV) to Telegram chat."""
        if not self.token or not self.chat_id:
            return
        try:
            with open(file_path, "rb") as f:
                requests.post(
                    f"{self.base}/sendDocument",
                    data={"chat_id": self.chat_id, "caption": caption},
                    files={"document": f},
                    timeout=15
                )
            logger.info(f"Document sent: {file_path}")
        except Exception as e:
            logger.error(f"Telegram send_document error: {e}")

    # ── Alert 1: Session Start ─────────────────────────────────────────────────
    def alert_session_start(self, session_no: int, capital: float, vix: dict):
        vix_ltp = vix.get("ltp", "N/A")
        vix_chg = vix.get("pct_change", "N/A")
        msg = (
            f"🟢 *{BOT_NAME}*\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"📅 Session #{session_no} Started\n"
            f"💰 Virtual Capital: ₹{capital:,.2f}\n"
            f"📊 India VIX: {vix_ltp} ({vix_chg:+.2f} net chg)\n"
            f"⏰ Max 2 trades today | No entry after 3:00 PM"
        )
        self.send_message(msg)

    # ── Alert 2: Trade 1 Entry ─────────────────────────────────────────────────
    def alert_trade1_entry(self, signal: dict, fill: float, lot_size: int,
                           sl: float, target: float, delta: float,
                           oi_levels: dict, spot: float):
        qty     = lot_size
        cost    = round(fill * qty, 2)
        sl_rs   = round((fill - sl) * qty, 2)
        tgt_rs  = round((target - fill) * qty, 2)

        msg = (
            f"📈 *{BOT_NAME}*\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🔵 *TRADE 1 ENTRY*\n"
            f"Strike: {signal['strike']}{signal['direction']} | Expiry: {signal['expiry']}\n"
            f"Fill Price: ₹{fill:.2f} | 1 Lot Cost: ₹{cost:,.2f}\n"
            f"Lot Size: {lot_size} (live)\n"
            f"🎯 Target: ₹{target:.2f} (+₹{tgt_rs:.2f})\n"
            f"🛑 SL: ₹{sl:.2f} (-₹{sl_rs:.2f})\n"
            f"📐 Delta: {delta:.3f} (live)\n"
            f"≈ Nifty Spot: {spot:.2f} (Approx — display only)\n"
            f"🔼 Resistance: {oi_levels.get('resistance', 'N/A')} CE OI\n"
            f"🔽 Support: {oi_levels.get('support', 'N/A')} PE OI\n"
            f"📊 Signal Score: {signal.get('totalScore', 'N/A')}"
        )
        self.send_message(msg)

    # ── Alert 3: Trade 1 Exit ──────────────────────────────────────────────────
    def alert_trade1_exit(self, fill: float, entry_fill: float, qty: int,
                          reason: str, charges: float, net_pnl: float,
                          slippage_rs: float):
        gross = round((fill - entry_fill) * qty, 2)
        emoji = "✅" if net_pnl > 0 else "❌"

        reason_map = {
            "MTM_1100": "MTM ₹1,100 Hit — Full Exit + Day Stopped",
            "TARGET":   "20% Target Hit — Day Stopped",
            "SL":       "15% SL Hit — Trade 2 Allowed",
            "EOD_T1":   "15:15 EOD Forced Exit"
        }
        reason_label = reason_map.get(reason, reason)

        msg = (
            f"{emoji} *{BOT_NAME}*\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🔴 *TRADE 1 EXIT*\n"
            f"Exit Price: ₹{fill:.2f}\n"
            f"Reason: {reason_label}\n"
            f"Gross P&L: ₹{gross:+.2f}\n"
            f"Charges: ₹{charges:.2f}\n"
            f"Entry Slippage: ₹{slippage_rs:.2f}\n"
            f"*Net P&L: ₹{net_pnl:+.2f}*"
        )
        self.send_message(msg)

    # ── Alert 4: Trade 2 Entry ─────────────────────────────────────────────────
    def alert_trade2_entry(self, signal: dict, fill: float, lot_size: int,
                           sl: float, target_price: float, target_pct: float,
                           case_label: str, recovery_rs: float,
                           delta: float, spot: float):
        qty     = lot_size
        cost    = round(fill * qty, 2)
        sl_rs   = round((fill - sl) * qty, 2)
        tgt_rs  = round((target_price - fill) * qty, 2)

        msg = (
            f"📈 *{BOT_NAME}*\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🟡 *TRADE 2 ENTRY — Case {case_label}*\n"
            f"Strike: {signal['strike']}{signal['direction']} | Expiry: {signal['expiry']}\n"
            f"Fill Price: ₹{fill:.2f} | 1 Lot Cost: ₹{cost:,.2f}\n"
            f"Lot Size: {lot_size} (live)\n"
            f"🎯 Target: ₹{target_price:.2f} (+{target_pct*100:.0f}%, +₹{tgt_rs:.2f})\n"
            f"🛑 Initial SL: ₹{sl:.2f} (-₹{sl_rs:.2f})\n"
            f"💰 Recovery Target: ₹{recovery_rs:.2f}\n"
            f"📐 Delta: {delta:.3f} (live)\n"
            f"≈ Nifty Spot: {spot:.2f} (Approx — display only)\n"
            f"⏰ Forced Exit: 2:45 PM IST"
        )
        self.send_message(msg)

    # ── Alert 5: Trade 2 Stage Trail Triggered ─────────────────────────────────
    def alert_trade2_stage(self, stage: str, new_sl: float,
                           current_mtm: float, recovery_rs: float = 0):
        if stage == "STAGE_1":
            emoji = "🛡️"
            title = "Stage 1 Trail — ₹1,100 Locked"
            detail = f"MTM ₹{current_mtm:.2f} ≥ ₹1,100 threshold."
        elif stage == "STAGE_2":
            emoji = "💰"
            title = "Stage 2 Trail — Recovery Locked"
            detail = f"MTM ₹{current_mtm:.2f} ≥ Recovery ₹{recovery_rs:.2f}."
        else:
            emoji = "⚙️"
            title = stage
            detail = ""

        msg = (
            f"{emoji} *{BOT_NAME}*\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"*{title}*\n"
            f"{detail}\n"
            f"New SL: ₹{new_sl:.2f}\n"
            f"Still holding position — target not yet hit."
        )
        self.send_message(msg)

    # ── Alert 6: Trade 2 Exit ──────────────────────────────────────────────────
    def alert_trade2_exit(self, fill: float, entry_fill: float, qty: int,
                          reason: str, charges: float, net_pnl: float,
                          slippage_rs: float, recovery_rs: float,
                          total_day_pnl: float):
        gross = round((fill - entry_fill) * qty, 2)
        emoji = "✅" if net_pnl > 0 else "❌"
        recovered = "✅ Recovered" if net_pnl >= recovery_rs else "⚠️ Partial"

        reason_map = {
            "TARGET_T2": f"Target Hit — Day Stopped",
            "SL_T2":     "SL Hit",
            "EOD_T2":    "2:45 PM Forced Exit"
        }
        reason_label = reason_map.get(reason, reason)

        msg = (
            f"{emoji} *{BOT_NAME}*\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"🔴 *TRADE 2 EXIT*\n"
            f"Exit Price: ₹{fill:.2f}\n"
            f"Reason: {reason_label}\n"
            f"Gross P&L: ₹{gross:+.2f}\n"
            f"Charges: ₹{charges:.2f}\n"
            f"Entry Slippage: ₹{slippage_rs:.2f}\n"
            f"*Net P&L (Trade 2): ₹{net_pnl:+.2f}*\n"
            f"Recovery Status: {recovered}\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"📊 *Day Total Net P&L: ₹{total_day_pnl:+.2f}*\n"
            f"🏁 Day Complete — See you tomorrow!"
        )
        self.send_message(msg)

    # ── Alert 7: No Trade (day ended, no signal) ───────────────────────────────
    def alert_no_trade(self):
        msg = (
            f"🔕 *{BOT_NAME}*\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"No trade signal received today.\n"
            f"Day ended without any entry."
        )
        self.send_message(msg)

    # ── Alert 8: Friday EOD Weekly Report ─────────────────────────────────────
    def alert_friday_report(self, stats: dict, journal_path: str):
        """
        Sends Win Rate + Drawdown summary and uploads the full CSV journal.
        """
        msg = (
            f"📋 *{BOT_NAME} — Weekly Report*\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"📅 Sessions This Week: {stats['sessions_this_week']}\n"
            f"📊 Total Trades: {stats['total_trades']}\n"
            f"✅ Wins: {stats['wins']} | ❌ Losses: {stats['losses']}\n"
            f"🎯 Win Rate: {stats['win_rate']:.2f}%\n"
            f"📈 Week Net P&L: ₹{stats['week_pnl']:+.2f}\n"
            f"📉 Max Drawdown (All Sessions): ₹{stats['max_drawdown']:.2f}\n"
            f"💰 Current Virtual Capital: ₹{stats['current_capital']:,.2f}\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"Full journal CSV attached below ⬇️"
        )
        self.send_message(msg)
        self.send_document(journal_path, caption="trade_journal.csv — All Sessions")

    # ── Alert 9: 30-Session Milestone Report ──────────────────────────────────
    def alert_30_session_report(self, stats: dict, journal_path: str):
        msg = (
            f"🏆 *{BOT_NAME} — 30 Session Milestone Report*\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"📊 Total Sessions: 30\n"
            f"📊 Total Trades: {stats['total_trades']}\n"
            f"✅ Wins: {stats['wins']} | ❌ Losses: {stats['losses']}\n"
            f"🎯 Win Rate: {stats['win_rate']:.2f}%\n"
            f"📈 Total Net P&L: ₹{stats['total_pnl']:+.2f}\n"
            f"📉 Max Drawdown: ₹{stats['max_drawdown']:.2f}\n"
            f"💰 Final Virtual Capital: ₹{stats['current_capital']:,.2f}\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"Paper trading phase complete. Review before going live.\n"
            f"Full journal CSV attached ⬇️"
        )
        self.send_message(msg)
        self.send_document(journal_path, caption="trade_journal_30sessions.csv")


# ── Singleton ──────────────────────────────────────────────────────────────────
telegram = TelegramPaper()
