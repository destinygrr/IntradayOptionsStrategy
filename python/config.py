import os
from decimal import Decimal
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()

D = Decimal


class Config:

    # ─── Bot Identity ──────────────────────────────────────────────
    BOT_NAME        = "Ravikiran PAPER TRADING BOT"
    MODE            = "PAPER"
    IST             = ZoneInfo("Asia/Kolkata")

    # ─── Signal Source ─────────────────────────────────────────────
    # runner.js writes this file when a valid entry signal fires.
    # engine.py reads it on every loop tick.
    SIGNAL_FILE     = os.path.join(
                        os.path.dirname(__file__),
                        "data", "latest_signal.json"
                      )

    # ─── Trade Journal ─────────────────────────────────────────────
    JOURNAL_FILE    = os.path.join(
                        os.path.dirname(__file__),
                        "data", "trade_journal.csv"
                      )

    SESSION_FILE    = os.path.join(
                        os.path.dirname(__file__),
                        "data", "session_counter.txt"
                      )

    # ─── Upstox Credentials ────────────────────────────────────────
    # Analytics token = read-only 1-year token for market data.
    # Already set as UPSTOX_ANALYTICS_TOKEN in GitHub Secrets.
    ANALYTICS_TOKEN = os.getenv("UPSTOX_ANALYTICS_TOKEN")

    # ─── Telegram — Ravikiran PAPER TRADING BOT (new bot) ──────────
    PAPER_TG_TOKEN  = os.getenv("PAPER_TELEGRAM_BOT_TOKEN")
    PAPER_TG_CHAT   = os.getenv("PAPER_TELEGRAM_CHAT_ID")

    # ─── Position Sizing ───────────────────────────────────────────
    LOTS            = int(os.getenv("LOTS", "1"))
    # Lot size is fetched live from Upstox contracts API.
    # 65 is used only as a fallback if API call fails.
    DEFAULT_LOT     = 65

    # ─── Risk Management ───────────────────────────────────────────
    STOP_LOSS       = D("0.15")        # 15% of entry premium
    TARGET          = D("0.20")        # 20% of entry premium
    TRAIL_MTM       = D("1150")        # ₹1,150 gross MTM activates trail
    # When trail activates → SL moves to entry premium (breakeven)

    # ─── Daily Safety Limits ───────────────────────────────────────
    MAX_TRADES_DAY  = int(os.getenv("MAX_TRADES_PER_DAY", "3"))
    MAX_DAILY_LOSS  = D(os.getenv("MAX_DAILY_LOSS", "3000"))  # ₹3,000

    # ─── Entry Quality Filters ─────────────────────────────────────
    MAX_SPREAD_PCT  = D("1.0")         # Max 1% bid-ask spread at entry
    LAST_ENTRY_HH   = 15               # No new entry after 3:00 PM IST
    LAST_ENTRY_MM   = 0

    # ─── Session Toggles (set via GitHub Actions workflow inputs) ───
    # workflow_dispatch inputs are passed as env vars by the workflow.
    # Default = YES block repeated signal, NO re-entry after exit.
    BLOCK_REPEAT_SIGNAL = (
        os.getenv("BLOCK_REPEAT_SIGNAL", "YES").upper() == "YES"
    )
    ALLOW_REENTRY   = (
        os.getenv("ALLOW_REENTRY", "NO").upper() == "YES"
    )

    # ─── Virtual Capital ───────────────────────────────────────────
    STARTING_CAPITAL = D("20000")      # ₹20,000 paper capital

    # ─── Market Timing ─────────────────────────────────────────────
    MARKET_OPEN_HH   = 9
    MARKET_OPEN_MM   = 15
    ENTRY_START_HH   = 9
    ENTRY_START_MM   = 15
    SQUARE_OFF_HH    = 15
    SQUARE_OFF_MM    = 15
    BOT_START_HH     = 9
    BOT_START_MM     = 10

    # ─── Loop Timing ───────────────────────────────────────────────
    LOOP_INTERVAL_S  = 60              # Check signal every 60 seconds
    MONITOR_INTERVAL_S = 15            # Check open position every 15 seconds

    # ─── Upstox API Endpoints ──────────────────────────────────────
    UPSTOX_DEPTH_URL = (
        "https://api.upstox.com/v3/market-quote/quotes"
    )
    UPSTOX_CONTRACT_URL = (
        "https://api.upstox.com/v2/option/contract"
    )
    NIFTY_KEY        = "NSE_INDEX|Nifty 50"

    # ─── Validation ────────────────────────────────────────────────
    @classmethod
    def validate(cls):
        errors = []

        if not cls.ANALYTICS_TOKEN:
            errors.append(
                "UPSTOX_ANALYTICS_TOKEN secret is missing"
            )

        if not cls.PAPER_TG_TOKEN:
            errors.append(
                "PAPER_TELEGRAM_BOT_TOKEN secret is missing"
            )

        if not cls.PAPER_TG_CHAT:
            errors.append(
                "PAPER_TELEGRAM_CHAT_ID secret is missing"
            )

        if cls.LOTS < 1:
            errors.append(
                "LOTS must be 1 or more"
            )

        if not D("0") < cls.STOP_LOSS < D("1"):
            errors.append(
                "STOP_LOSS must be between 0 and 1"
            )

        if cls.TARGET <= D("0"):
            errors.append(
                "TARGET must be greater than 0"
            )

        if cls.TRAIL_MTM <= D("0"):
            errors.append(
                "TRAIL_MTM must be greater than 0"
            )

        if cls.MAX_TRADES_DAY < 1:
            errors.append(
                "MAX_TRADES_PER_DAY must be at least 1"
            )

        if cls.MAX_DAILY_LOSS <= D("0"):
            errors.append(
                "MAX_DAILY_LOSS must be greater than 0"
            )

        # Block live trading mode entirely in this file.
        # This module is PAPER only.
        if os.getenv("GITHUB_ACTIONS") != "true":
            # Running locally — warn but do not block
            pass

        if errors:
            raise ValueError(
                "Config validation failed:\n"
                + "\n".join(f"  ✗ {e}" for e in errors)
            )

        return True


# ─── Convenience: print summary on direct run ──────────────────────
if __name__ == "__main__":
    try:
        Config.validate()
        print("✅ Config validation passed")
        print(f"   Bot         : {Config.BOT_NAME}")
        print(f"   Mode        : {Config.MODE}")
        print(f"   Lots        : {Config.LOTS}")
        print(f"   SL          : {Config.STOP_LOSS * 100}%")
        print(f"   Target      : {Config.TARGET * 100}%")
        print(f"   Trail MTM   : ₹{Config.TRAIL_MTM}")
        print(f"   Max Trades  : {Config.MAX_TRADES_DAY}/day")
        print(f"   Max Loss    : ₹{Config.MAX_DAILY_LOSS}/day")
        print(f"   Capital     : ₹{Config.STARTING_CAPITAL}")
        print(f"   Block Repeat: {Config.BLOCK_REPEAT_SIGNAL}")
        print(f"   Re-entry    : {Config.ALLOW_REENTRY}")
    except ValueError as e:
        print(f"❌ {e}")
