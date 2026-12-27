# python/config.py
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
    ANALYTICS_TOKEN = os.getenv("UPSTOX_ANALYTICS_TOKEN")

    # ─── Telegram — Ravikiran PAPER TRADING BOT ────────────────────
    PAPER_TG_TOKEN  = os.getenv("PAPER_TELEGRAM_BOT_TOKEN")
    PAPER_TG_CHAT   = os.getenv("PAPER_TELEGRAM_CHAT_ID")

    # ─── Position Sizing ───────────────────────────────────────────
    LOTS            = int(os.getenv("LOTS", "1"))
    DEFAULT_LOT     = 65    # fallback only — lot size fetched live from Upstox

    # ─── Risk Management ───────────────────────────────────────────
    STOP_LOSS       = D("0.15")     # 15% of entry premium → exit
    TARGET          = D("0.20")     # 20% of entry premium → exit + stop day
    TRAIL_MTM       = D("1100")     # ₹1,100 gross MTM → EXIT IMMEDIATELY + stop day
    # NOTE: ₹1,100 MTM = EXIT trade completely, NO more trades today
    # This is NOT a trailing SL — it is a profit-lock exit trigger

    # ─── Daily Trade Rules ─────────────────────────────────────────
    # Trade 1 profit (MTM ₹1,100 or 20% target) → stop day
    # Trade 1 SL → allow Trade 2 only
    # Trade 2 profit or SL → stop day regardless
    MAX_TRADES_DAY  = 2             # max 2 trades per day

    # ─── Daily Safety Limits ───────────────────────────────────────
    MAX_DAILY_LOSS  = D(os.getenv("MAX_DAILY_LOSS", "3000"))

    # ─── Entry Quality Filters ─────────────────────────────────────
    MAX_SPREAD_PCT  = D("1.0")      # max 1% bid-ask spread at entry
    LAST_ENTRY_HH   = 15
    LAST_ENTRY_MM   = 0             # no new entry after 3:00 PM IST

    # ─── Session Toggles ───────────────────────────────────────────
    BLOCK_REPEAT_SIGNAL = (
        os.getenv("BLOCK_REPEAT_SIGNAL", "YES").upper() == "YES"
    )
    ALLOW_REENTRY   = (
        os.getenv("ALLOW_REENTRY", "NO").upper() == "YES"
    )

    # ─── Virtual Capital ───────────────────────────────────────────
    STARTING_CAPITAL = D("20000")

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
    LOOP_INTERVAL_S    = 60     # check for new signal every 60s
    MONITOR_INTERVAL_S = 15     # check open position every 15s

    # ─── Upstox API Endpoints ──────────────────────────────────────
    UPSTOX_DEPTH_URL    = "https://api.upstox.com/v3/market-quote/quotes"
    UPSTOX_CONTRACT_URL = "https://api.upstox.com/v2/option/contract"
    NIFTY_KEY           = "NSE_INDEX|Nifty 50"

    # ─── Validation ────────────────────────────────────────────────
    @classmethod
    def validate(cls):
        errors = []

        if not cls.ANALYTICS_TOKEN:
            errors.append("UPSTOX_ANALYTICS_TOKEN secret is missing")
        if not cls.PAPER_TG_TOKEN:
            errors.append("PAPER_TELEGRAM_BOT_TOKEN secret is missing")
        if not cls.PAPER_TG_CHAT:
            errors.append("PAPER_TELEGRAM_CHAT_ID secret is missing")
        if cls.LOTS < 1:
            errors.append("LOTS must be 1 or more")
        if not D("0") < cls.STOP_LOSS < D("1"):
            errors.append("STOP_LOSS must be between 0 and 1")
        if cls.TARGET <= D("0"):
            errors.append("TARGET must be greater than 0")
        if cls.TRAIL_MTM <= D("0"):
            errors.append("TRAIL_MTM must be greater than 0")
        if cls.MAX_TRADES_DAY < 1:
            errors.append("MAX_TRADES_DAY must be at least 1")
        if cls.MAX_DAILY_LOSS <= D("0"):
            errors.append("MAX_DAILY_LOSS must be greater than 0")

        if errors:
            raise ValueError(
                "Config validation failed:\n"
                + "\n".join(f"  ✗ {e}" for e in errors)
            )
        return True


if __name__ == "__main__":
    try:
        Config.validate()
        print("✅ Config validation passed")
        print(f"   Bot          : {Config.BOT_NAME}")
        print(f"   SL           : {Config.STOP_LOSS * 100}%")
        print(f"   Target       : {Config.TARGET * 100}%")
        print(f"   MTM Exit     : ₹{Config.TRAIL_MTM} → EXIT + STOP DAY")
        print(f"   Max Trades   : {Config.MAX_TRADES_DAY}/day")
        print(f"   Capital      : ₹{Config.STARTING_CAPITAL}")
    except ValueError as e:
        print(f"❌ {e}")
