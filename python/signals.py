"""
signals.py
──────────
Reads latest_signal.json written by server/runner.js.
Validates that signal is fresh (< 90 seconds old).
"""

import json
import time
import logging
from pathlib import Path
from config import SIGNAL_FILE, SIGNAL_MAX_AGE_SEC

logger = logging.getLogger(__name__)


def read_latest_signal() -> dict | None:
    """
    Returns the signal dict if file exists and is fresh.
    Returns None if file is missing, empty, or stale.
    """
    path = Path(SIGNAL_FILE)
    if not path.exists():
        return None

    try:
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return None

        signal = json.loads(raw)

        # Validate required fields
        required = ["timestamp", "direction", "strike", "expiry", "premium", "totalScore"]
        for field in required:
            if field not in signal:
                logger.warning(f"Signal missing field: {field}")
                return None

        # Staleness check
        signal_ts = float(signal["timestamp"])
        age_sec   = time.time() - signal_ts
        if age_sec > SIGNAL_MAX_AGE_SEC:
            logger.info(f"Signal stale ({age_sec:.1f}s > {SIGNAL_MAX_AGE_SEC}s). Skipping.")
            return None

        return signal

    except (json.JSONDecodeError, ValueError, KeyError) as e:
        logger.error(f"Signal parse error: {e}")
        return None


def clear_signal_file():
    """Writes empty JSON to prevent re-reading the same signal."""
    path = Path(SIGNAL_FILE)
    if path.exists():
        path.write_text("{}", encoding="utf-8")
        logger.info("Signal file cleared.")
