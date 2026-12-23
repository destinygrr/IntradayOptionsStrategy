# python/signals.py
# Reads latest_signal.json written by runner.js
# Returns parsed signal dict or None if no new signal

import json
import os
from decimal import Decimal
from datetime import datetime, timezone

from config import Config

D = Decimal


def _load_raw() -> dict | None:
    """Load raw JSON from file. Returns None if file missing or unreadable."""
    if not os.path.exists(Config.SIGNAL_FILE):
        return None
    try:
        with open(Config.SIGNAL_FILE, "r") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def get_signal(last_signal_id: str | None) -> dict | None:
    """
    Returns signal dict if a NEW signal is present, else None.

    A signal is considered NEW if its signal_id differs from last_signal_id.
    This prevents Python from re-entering on the same signal after a loop tick.

    Returns None when:
    - File does not exist (no signal fired yet, or trade was closed)
    - signal_id matches last_signal_id (already processed this signal)
    - File is malformed
    """
    raw = _load_raw()
    if raw is None:
        return None

    signal_id = raw.get("signal_id")
    if not signal_id:
        return None

    # Already processed this signal
    if signal_id == last_signal_id:
        return None

    # Validate required fields
    required = [
        "direction", "atm_strike", "entry_premium",
        "entry_spot", "sl_price", "trail_price",
        "target_price", "signal_name", "confidence",
        "total_score", "written_at",
    ]
    for field in required:
        if raw.get(field) is None:
            print(f"⚠️  signals.py: missing field '{field}' — skipping signal")
            return None

    # Validate direction
    if raw["direction"] not in ("CE", "PE"):
        print(f"⚠️  signals.py: invalid direction '{raw['direction']}'")
        return None

    # Validate score direction matches option type
    score = int(raw["total_score"])
    if raw["direction"] == "CE" and score < 3:
        print(f"⚠️  signals.py: CE signal but score {score} < 3")
        return None
    if raw["direction"] == "PE" and score > -3:
        print(f"⚠️  signals.py: PE signal but score {score} > -3")
        return None

    # Validate premiums are positive
    for field in ("entry_premium", "sl_price", "trail_price", "target_price"):
        val = raw.get(field, 0)
        if D(str(val)) <= D("0"):
            print(f"⚠️  signals.py: {field} is zero or negative")
            return None

    # Check signal age — reject if written_at > 90 seconds ago
    # This protects against Python reading a stale signal after restart
    try:
        written_at = datetime.fromisoformat(
            raw["written_at"].replace("Z", "+00:00")
        )
        age_s = (
            datetime.now(timezone.utc) - written_at
        ).total_seconds()
        if age_s > 90:
            print(
                f"⚠️  signals.py: signal is {age_s:.0f}s old — too stale, skipping"
            )
            return None
    except (ValueError, KeyError):
        print("⚠️  signals.py: could not parse written_at timestamp")
        return None

    return {
        "signal_id"        : signal_id,
        "direction"        : raw["direction"],           # "CE" or "PE"
        "atm_strike"       : int(raw["atm_strike"]),
        "entry_premium"    : D(str(raw["entry_premium"])),
        "entry_spot"       : D(str(raw["entry_spot"])),
        "entry_delta"      : D(str(raw.get("entry_delta", "0.5"))),
        "sl_price"         : D(str(raw["sl_price"])),
        "trail_price"      : D(str(raw["trail_price"])),
        "target_price"     : D(str(raw["target_price"])),
        "signal_name"      : raw["signal_name"],
        "confidence"       : raw["confidence"],
        "total_score"      : score,
        "rule_results"     : raw.get("rule_results", []),
        "expiry"           : raw.get("expiry"),
        "vix"              : raw.get("vix"),
        "support_strike"   : raw.get("support_strike"),
        "resistance_strike": raw.get("resistance_strike"),
        "written_at"       : raw["written_at"],
    }


def is_signal_active() -> bool:
    """Returns True if latest_signal.json exists (trade still open in Node)."""
    return os.path.exists(Config.SIGNAL_FILE)
