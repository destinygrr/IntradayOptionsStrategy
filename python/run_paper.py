# python/run_paper.py
# Entry point for Ravikiran PAPER TRADING BOT
# Called by GitHub Actions nifty-signals.yml
# Usage: python python/run_paper.py

import os
import sys

# ── Path fix: allow imports from python/ folder ───────────────────────────────
sys.path.insert(0, os.path.dirname(__file__))

from config import Config
from engine import PaperEngine


def main():
    print("=" * 50)
    print("  Ravikiran PAPER TRADING BOT")
    print("  Powered by Ravikiran BOT signals")
    print("=" * 50)

    # Validate all secrets and config before starting
    try:
        Config.validate()
        print("✅ Config validation passed")
    except ValueError as e:
        print(f"❌ Config validation failed:\n{e}")
        sys.exit(1)

    # Print key settings
    print(f"   Session mode   : {Config.MODE}")
    print(f"   Block repeat   : {Config.BLOCK_REPEAT_SIGNAL}")
    print(f"   Re-entry       : {Config.ALLOW_REENTRY}")
    print(f"   Max trades/day : {Config.MAX_TRADES_DAY}")
    print(f"   Trail MTM      : ₹{Config.TRAIL_MTM}")
    print(f"   Capital        : ₹{Config.STARTING_CAPITAL:,.0f}")
    print(f"   Signal file    : {Config.SIGNAL_FILE}")
    print(f"   Journal file   : {Config.JOURNAL_FILE}")
    print("-" * 50)

    # Start engine
    engine = PaperEngine()
    engine.run()


if __name__ == "__main__":
    main()
