"""
run_paper.py
────────────
Entry point for Ravikiran PAPER TRADING BOT.
GitHub Actions runs: python python/run_paper.py

Blocks LIVE trading mode from running on GitHub Actions.
Live mode is for laptop only (future, after 30 sessions).
"""

import os
import sys
import logging
from datetime import datetime

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)

logger = logging.getLogger("run_paper")

# ── Safety Block: LIVE mode blocked on GitHub Actions ─────────────────────────
LIVE_TRADING_ENABLED = os.getenv("LIVE_TRADING_ENABLED", "false").lower() == "true"
IS_GITHUB_ACTIONS    = os.getenv("GITHUB_ACTIONS", "false").lower() == "true"

if LIVE_TRADING_ENABLED and IS_GITHUB_ACTIONS:
    logger.critical(
        "LIVE_TRADING_ENABLED=true is BLOCKED on GitHub Actions. "
        "Live trading runs from laptop only. Exiting."
    )
    sys.exit(1)

if LIVE_TRADING_ENABLED:
    logger.warning("LIVE mode is set. This build does not support live order placement yet.")
    sys.exit(0)

# ── Paper mode only ────────────────────────────────────────────────────────────
logger.info("=" * 60)
logger.info("  Ravikiran PAPER TRADING BOT — Starting")
logger.info(f"  Mode: PAPER | Time: {datetime.now().isoformat()}")
logger.info("=" * 60)

from engine import StrategyEngine

if __name__ == "__main__":
    engine = StrategyEngine()
    engine.run()
