# python/config.py
import os
from decimal import Decimal
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()

D = Decimal

# Allowed values for the workflow dropdown "Trade 2 extended target"
TRADE2_TARGET_CHOICES = ("0.25", "0.30", "0.35", "0.40")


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
    ANALYTICS_TOKEN     = os.getenv("UPSTOX_ANALYTICS_TOKEN")
    # Used by cost_model.py for /v2/charges/brokerage (Q1 confirmed)
    UPSTOX_ACCESS_TOKEN = os.getenv("UPSTOX_ACCESS_TOKEN") or ""

    # ─── Telegram — Ravikiran PAPER TRADING BOT ────────────────────
    PAPER_TG_TOKEN  = os.getenv("PAPER_TELEGRAM_BOT_TOKEN")
    PAPER_TG_CHAT   = os.getenv("PAPER_TELEGRAM_CHAT_ID")

    # ─── Position Sizing ───────────────────────────────────────────
    LOTS            = int(os.getenv("LOTS", "1"))
    DEFAULT_LOT     = 65    # fallback only — lot size fetched live from Upstox

    # ─── Risk Management ───────────────────────────────────────────
    STOP_LOSS       = D("0.15")     # 15% of entry premium → exit
    TARGET          = D("0.20")     # 20% of entry premium → exit + stop day
    TRAIL_MTM       = D("1100")     # ₹1,100 gross MTM
    # Trade 1: ₹1,100 MTM = EXIT IMMEDIATELY + stop day
    # Trade 2: ₹1,100 MTM = move SL to Stage 1 lock (never exit)

    # ─── Trade 2 — Two-Stage Recovery Trail ────────────────────────
    # Stage 1: at ₹1,100 MTM → SL = entry + (1100 + slippage buffer)/qty
    # Stage 2: full recovery reached → SL = entry + (recovery + slippage buffer)/qty
    # Exit: selected target hit OR 14:45 IST forced exit OR moved SL hit
    TRADE2_EXIT_HH          = 14
    TRADE2_EXIT_MM          = 45
    TRADE2_STAGE1_MTM       = TRAIL_MTM
    # Recovery > 20% profit → use workflow dropdown value (0.25/0.30/0.35/0.40),
    # default 0.40. Recovery <= 20% profit → target stays 20%.
    TRADE2_EXTENDED_TARGET  = D(
        os.getenv("TRADE2_EXTENDED_TARGET", "0.40").strip().rstrip("%")
        if os.getenv("TRADE2_EXTENDED_TARGET", "0.40").strip().startswith("0.")
        else str(
            float(os.getenv("TRADE2_EXTENDED_TARGET", "40%").strip().rstrip("%")) / 100
        )
    )

    # ─── Daily Trade Rules ─────────────────────────────────────────
    # Trade 1 profit (MTM ₹1,100 or 20% target) → stop day
    # Trade 1 SL → allow Trade 2 only
    # Trade 2 profit, SL, or 14:45 exit → stop day regardless
    MAX_TRADES_DAY  = 2             # FIXED: only 2 trades per day (no env override)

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
    # Entries start only after 09:30 AM IST on EVERY day (normal + expiry day).
    ENTRY_START_HH   = 9
    ENTRY_START_MM   = 30
    # Expiry day (NIFTY expiry date): entries start only after 09:30 AM
    # and the contract is the NEXT-week expiry ATM strike.
    EXPIRY_DAY_ENTRY_HH = 9
    EXPIRY_DAY_ENTRY_MM = 30
    SQUARE_OFF_HH    = 15
    SQUARE_OFF_MM    = 15
    BOT_START_HH     = 9
    BOT_START_MM     = 10

    # ─── Loop Timing ───────────────────────────────────────────────
    LOOP_INTERVAL_S    = 60     # check for new signal every 60s
    MONITOR_INTERVAL_S = 15     # legacy REST poll (kept for reference)

    # ─── Live 5-Level WebSocket Feed (paper fills) ─────────────────
    ORDER_DELAY_MS          = int(os.getenv("ORDER_DELAY_MS", "500"))
    WS_SILENCE_TIMEOUT_S    = 3     # WS silent > 3s → REST backup + alert
    FALLBACK_POLL_S         = 3     # REST backup poll interval while WS is silent
    WS_RECV_TIMEOUT_S       = 0.5   # socket recv timeout for re-subscribe checks
    UPSTOX_WS_AUTHORIZE_URL = "https://api.upstox.com/v3/feed/market-data-feed/authorize"
    UPSTOX_WS_URL           = "wss://api.upstox.com/v3/feed/market-data-feed"

    # ─── Upstox API Endpoints ──────────────────────────────────────
    UPSTOX_DEPTH_URL    = "https://api.upstox.com/v3/market-quote/quotes"
    UPSTOX_CONTRACT_URL = "https://api.upstox.com/v2/option/contract"
    UPSTOX_BASE_V2      = "https://api.upstox.com/v2"
    UPSTOX_CHARGES_URL  = "https://api.upstox.com/v2/charges/brokerage"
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
        if cls.ORDER_DELAY_MS < 0:
            errors.append("ORDER_DELAY_MS must be 0 or more")
        if cls.MAX_TRADES_DAY != 2:
            errors.append("MAX_TRADES_DAY must be 2 (Trade 1 + Trade 2)")
        if cls.MAX_DAILY_LOSS <= D("0"):
            errors.append("MAX_DAILY_LOSS must be greater than 0")
        if str(cls.TRADE2_EXTENDED_TARGET) not in tuple(
            str(D(x)) for x in TRADE2_TARGET_CHOICES
        ):
            errors.append(
                "TRADE2_EXTENDED_TARGET must be one of 0.25 / 0.30 / 0.35 / 0.40"
            )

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
        print(f"   MTM Exit     : ₹{Config.TRAIL_MTM} → EXIT + STOP DAY (Trade 1)")
        print(f"   Trade 2 Exit : 02:45 PM IST")
        print(f"   Trade 2 Ext  : {Config.TRADE2_EXTENDED_TARGET * 100}%")
        print(f"   Max Trades   : {Config.MAX_TRADES_DAY}/day")
        print(f"   Capital      : ₹{Config.STARTING_CAPITAL}")
    except ValueError as e:
        print(f"❌ {e}")
