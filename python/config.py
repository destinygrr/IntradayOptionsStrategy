import os
from dotenv import load_dotenv

load_dotenv()

# ── Upstox API ──────────────────────────────────────────────────
UPSTOX_ACCESS_TOKEN   = os.getenv("UPSTOX_ACCESS_TOKEN", "")
UPSTOX_ANALYTICS_TOKEN = os.getenv("UPSTOX_ANALYTICS_TOKEN", "")
UPSTOX_API_KEY        = os.getenv("UPSTOX_API_KEY", "")

# ── Telegram ─────────────────────────────────────────────────────
PAPER_TELEGRAM_BOT_TOKEN = os.getenv("PAPER_TELEGRAM_BOT_TOKEN", "")
PAPER_TELEGRAM_CHAT_ID   = os.getenv("PAPER_TELEGRAM_CHAT_ID", "1759907853")

# ── Trade Logic ──────────────────────────────────────────────────
TRAIL_MTM           = 1100          # ₹1,100 — Stage 1 trail trigger AND Trade 1 immediate exit
TARGET_PCT_T1       = 0.20          # 20% target for Trade 1
SL_PCT              = 0.15          # 15% SL for both trades
MAX_TRADES_PER_DAY  = 2
STARTING_CAPITAL    = 20000

# ── Timing (IST) ─────────────────────────────────────────────────
FORCED_EXIT_T1      = "15:15"       # Trade 1 EOD forced exit
FORCED_EXIT_T2      = "14:45"       # Trade 2 EOD forced exit (confirmed Q2)
NO_ENTRY_AFTER      = "15:00"       # No new entries after 3:00 PM

# ── Workflow Dispatch Inputs (injected via GitHub Actions env) ───
BLOCK_REPEAT_SIGNAL      = os.getenv("BLOCK_REPEAT_SIGNAL", "YES").strip().upper() == "YES"
ALLOW_REENTRY            = os.getenv("ALLOW_REENTRY", "NO").strip().upper() == "YES"

# Trade 2 Case B extended target — from workflow dropdown (0.25/0.30/0.35/0.40)
_t2_target_raw           = os.getenv("TRADE2_EXTENDED_TARGET", "0.40").strip()
TRADE2_EXTENDED_TARGET   = float(_t2_target_raw)

# ── Paths ────────────────────────────────────────────────────────
SIGNAL_FILE         = "python/data/latest_signal.json"
JOURNAL_CSV         = "python/data/trade_journal.csv"
SESSION_FILE        = "python/data/session_counter.txt"

# ── Upstox Base URLs ─────────────────────────────────────────────
UPSTOX_BASE_V2      = "https://api.upstox.com/v2"
UPSTOX_BASE_V3      = "https://api.upstox.com/v3"

# ── Signal Staleness ─────────────────────────────────────────────
SIGNAL_MAX_AGE_SEC  = 90

# ── Fallback lot size (NEVER hardcode for real trades — always fetch live) ──
LOT_SIZE_FALLBACK   = 65
