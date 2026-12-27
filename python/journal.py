"""
journal.py
──────────
Cumulative CSV journal across all sessions. Never deleted.
Tracks: session, date, trade no, direction, entry/exit fills, P&L, charges, slippage, win/loss.
Generates weekly stats every Friday EOD.
Generates 30-session milestone report after session 30.
"""

import os
import csv
import logging
from datetime import datetime, date, timedelta
from pathlib import Path
import pandas as pd
import numpy as np
from config import JOURNAL_CSV, SESSION_FILE, STARTING_CAPITAL

logger = logging.getLogger(__name__)

JOURNAL_FIELDS = [
    "session_no", "date", "trade_no", "direction",
    "strike", "expiry", "lot_size",
    "signal_premium", "entry_fill", "exit_fill",
    "qty", "gross_pnl", "charges", "slippage_rs",
    "net_pnl", "recovery_target", "result",
    "exit_reason", "entry_time", "exit_time"
]


class JournalManager:

    def __init__(self):
        self._ensure_csv()
        self.session_no = self._load_or_create_session()

    # ── Setup ──────────────────────────────────────────────────────────────────
    def _ensure_csv(self):
        path = Path(JOURNAL_CSV)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with open(JOURNAL_CSV, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=JOURNAL_FIELDS)
                writer.writeheader()
            logger.info("Journal CSV created.")

    def _load_or_create_session(self) -> int:
        today_str = date.today().isoformat()
        path      = Path(SESSION_FILE)

        if path.exists():
            lines = path.read_text().strip().splitlines()
            for line in reversed(lines):
                parts = line.split(",")
                if len(parts) == 2:
                    if parts[0].strip() == today_str:
                        logger.info(f"Resuming session #{parts[1].strip()} for today.")
                        return int(parts[1].strip())
            # New day — increment
            last_session = int(lines[-1].split(",")[1].strip()) if lines else 0
            new_session  = last_session + 1
        else:
            new_session = 1

        path.parent.mkdir(parents=True, exist_ok=True)
        with open(SESSION_FILE, "a") as f:
            f.write(f"{today_str},{new_session}\n")
        logger.info(f"New session #{new_session} created.")
        return new_session

    # ── Write Trade Row ────────────────────────────────────────────────────────
    def log_trade(
        self,
        trade_no: int,
        direction: str,
        strike: int,
        expiry: str,
        lot_size: int,
        signal_premium: float,
        entry_fill: float,
        exit_fill: float,
        qty: int,
        charges: float,
        slippage_rs: float,
        exit_reason: str,
        entry_time: str,
        exit_time: str,
        recovery_target: float = 0.0
    ):
        gross_pnl = round((exit_fill - entry_fill) * qty, 2)
        net_pnl   = round(gross_pnl - charges - slippage_rs, 2)
        result    = "WIN" if net_pnl > 0 else "LOSS"

        row = {
            "session_no":      self.session_no,
            "date":            date.today().isoformat(),
            "trade_no":        trade_no,
            "direction":       direction,
            "strike":          strike,
            "expiry":          expiry,
            "lot_size":        lot_size,
            "signal_premium":  signal_premium,
            "entry_fill":      entry_fill,
            "exit_fill":       exit_fill,
            "qty":             qty,
            "gross_pnl":       gross_pnl,
            "charges":         round(charges, 2),
            "slippage_rs":     round(slippage_rs, 2),
            "net_pnl":         net_pnl,
            "recovery_target": round(recovery_target, 2),
            "result":          result,
            "exit_reason":     exit_reason,
            "entry_time":      entry_time,
            "exit_time":       exit_time
        }

        with open(JOURNAL_CSV, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=JOURNAL_FIELDS)
            writer.writerow(row)

        logger.info(f"Journal: Session {self.session_no} Trade {trade_no} logged. Net={net_pnl}")
        return net_pnl

    # ── Stats Calculation ──────────────────────────────────────────────────────
    def _load_df(self) -> pd.DataFrame:
        try:
            df = pd.read_csv(JOURNAL_CSV)
            if df.empty:
                return df
            df["net_pnl"] = pd.to_numeric(df["net_pnl"], errors="coerce").fillna(0)
            df["date"]    = pd.to_datetime(df["date"], errors="coerce")
            return df
        except Exception as e:
            logger.error(f"Journal load error: {e}")
            return pd.DataFrame()

    def get_all_time_stats(self) -> dict:
        df = self._load_df()
        if df.empty:
            return {}

        total_trades  = len(df)
        wins          = len(df[df["result"] == "WIN"])
        losses        = total_trades - wins
        win_rate      = (wins / total_trades * 100) if total_trades > 0 else 0.0
        total_pnl     = df["net_pnl"].sum()

        # Max drawdown using cumulative P&L from STARTING_CAPITAL
        df_sorted       = df.sort_values(["date", "trade_no"])
        df_sorted["cum_pnl"] = df_sorted["net_pnl"].cumsum() + STARTING_CAPITAL
        rolling_max     = df_sorted["cum_pnl"].cummax()
        drawdown_series = df_sorted["cum_pnl"] - rolling_max
        max_drawdown    = float(drawdown_series.min())
        current_capital = float(df_sorted["cum_pnl"].iloc[-1]) if not df_sorted.empty else STARTING_CAPITAL

        return {
            "total_trades":    total_trades,
            "wins":            wins,
            "losses":          losses,
            "win_rate":        round(win_rate, 2),
            "total_pnl":       round(float(total_pnl), 2),
            "max_drawdown":    round(max_drawdown, 2),
            "current_capital": round(current_capital, 2)
        }

    def get_weekly_stats(self) -> dict:
        df = self._load_df()
        if df.empty:
            return {}

        # This week = Mon–Fri of current week
        today        = pd.Timestamp.today().normalize()
        week_start   = today - timedelta(days=today.weekday())  # Monday
        week_df      = df[df["date"] >= week_start]

        total_trades     = len(week_df)
        wins             = len(week_df[week_df["result"] == "WIN"])
        losses           = total_trades - wins
        win_rate         = (wins / total_trades * 100) if total_trades > 0 else 0.0
        week_pnl         = float(week_df["net_pnl"].sum())
        sessions_this_wk = int(week_df["session_no"].nunique()) if total_trades > 0 else 0

        # All-time stats for drawdown + capital
        all_stats = self.get_all_time_stats()

        return {
            "sessions_this_week": sessions_this_wk,
            "total_trades":       total_trades,
            "wins":               wins,
            "losses":             losses,
            "win_rate":           round(win_rate, 2),
            "week_pnl":           round(week_pnl, 2),
            "max_drawdown":       all_stats.get("max_drawdown", 0.0),
            "current_capital":    all_stats.get("current_capital", STARTING_CAPITAL)
        }

    def get_30_session_stats(self) -> dict:
        return self.get_all_time_stats()

    # ── Trigger Checks ─────────────────────────────────────────────────────────
    def is_friday_eod(self) -> bool:
        """True if today is Friday and time is 15:30 IST or later."""
        now = datetime.now()
        return now.weekday() == 4 and now.hour == 15 and now.minute >= 30

    def is_30th_session(self) -> bool:
        return self.session_no == 30

    def get_session_no(self) -> int:
        return self.session_no


# ── Singleton ──────────────────────────────────────────────────────────────────
journal = JournalManager()
