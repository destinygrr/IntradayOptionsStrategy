# python/journal.py
# Cumulative trade journal — CSV, grows every day forever
# Tracks session numbers, weekly summaries, 30-session report
# Never deletes old data — append only
#
# Updated columns: trade_no, recovery_amount, charges, net_pnl
# All win-rate / drawdown stats use NET P&L (after charges).

import csv
import os
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path

from config import Config

D = Decimal

# ── CSV column headers ─────────────────────────────────────────────────────────
HEADERS = [
    "session_number",
    "trade_date",
    "trade_number_today",
    "trade_no",
    "direction",
    "atm_strike",
    "expiry",
    "lot_size",
    "quantity",
    "signal_name",
    "confidence",
    "total_score",
    "signal_premium",
    "best_bid_at_entry",
    "best_ask_at_entry",
    "entry_source",
    "entry_depth",
    "fill_price",
    "slippage_rs",
    "slippage_pct",
    "initial_sl",
    "target",
    "recovery_amount",
    "trail_trigger",
    "trail_activated",
    "trail_activated_at",
    "highest_mtm",
    "exit_price",
    "exit_best_bid",
    "exit_source",
    "exit_depth",
    "exit_reason",
    "gross_pnl",
    "charges",
    "net_pnl",
    "capital_deployed",
    "entry_time",
    "exit_time",
    "entry_spot",
    "vix",
    "support_strike",
    "resistance_strike",
    "running_capital",
]

REPORT_HEADERS = HEADERS + [
    "cumulative_net_pnl",
    "peak_net_pnl",
    "drawdown",
    "cumulative_win_rate",
]


def _ensure_journal():
    """
    Create journal CSV with headers if it does not exist.
    If an older journal has missing columns, migrate it in place.
    """
    Path(Config.JOURNAL_FILE).parent.mkdir(parents=True, exist_ok=True)
    if not os.path.exists(Config.JOURNAL_FILE):
        with open(Config.JOURNAL_FILE, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=HEADERS)
            writer.writeheader()
        return

    with open(Config.JOURNAL_FILE, "r", newline="") as f:
        reader = csv.DictReader(f)
        existing = reader.fieldnames or []
        if existing == HEADERS:
            return
        rows = list(reader)

    migrated = []
    for r in rows:
        nr = {h: r.get(h, "") for h in HEADERS}
        if nr.get("net_pnl", "") == "":
            nr["net_pnl"] = nr.get("gross_pnl", "")
        if nr.get("charges", "") == "":
            nr["charges"] = "0"
        if nr.get("trade_no", "") == "":
            nr["trade_no"] = nr.get("trade_number_today", "")
        if nr.get("recovery_amount", "") == "":
            nr["recovery_amount"] = "0"
        migrated.append(nr)

    with open(Config.JOURNAL_FILE, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=HEADERS)
        writer.writeheader()
        writer.writerows(migrated)


def _row_pnl(row: dict) -> Decimal:
    """Net P&L per row — falls back to gross_pnl for old rows."""
    try:
        net = row.get("net_pnl")
        if net not in (None, ""):
            return D(str(net))
        return D(str(row.get("gross_pnl", "0") or "0"))
    except Exception:
        return D("0")


def _get_session_number() -> int:
    """
    Returns today's session number.
    Increments counter file once per calendar day.
    """
    Path(Config.SESSION_FILE).parent.mkdir(parents=True, exist_ok=True)

    today_str = date.today().isoformat()

    # Format of session file: "DATE,SESSION_NUMBER"
    if os.path.exists(Config.SESSION_FILE):
        with open(Config.SESSION_FILE, "r") as f:
            content = f.read().strip()
        if content:
            parts = content.split(",")
            if len(parts) == 2:
                stored_date, stored_num = parts[0], parts[1]
                if stored_date == today_str:
                    return int(stored_num)   # Same day — return existing number

    # New day — increment
    # Find the last session number from the journal CSV
    last_num = 0
    if os.path.exists(Config.JOURNAL_FILE):
        with open(Config.JOURNAL_FILE, "r", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                try:
                    n = int(row.get("session_number", 0))
                    if n > last_num:
                        last_num = n
                except (ValueError, TypeError):
                    pass

    new_num = last_num + 1

    with open(Config.SESSION_FILE, "w") as f:
        f.write(f"{today_str},{new_num}")

    return new_num


def get_session_number() -> int:
    """Public wrapper — returns today's session number."""
    return _get_session_number()


def _count_trades_today() -> int:
    """Returns number of trades logged today (for trade_number_today)."""
    if not os.path.exists(Config.JOURNAL_FILE):
        return 0
    today_str = date.today().isoformat()
    count = 0
    with open(Config.JOURNAL_FILE, "r", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("trade_date") == today_str:
                count += 1
    return count


def log_trade(
    position,              # risk.Position
    exit_price: Decimal,
    exit_fill : dict,
    exit_reason: str,
    exit_time : str,
    running_capital: Decimal,
    signal    : dict,
    trail_activated_at: str = "",
    charges   : Decimal = D("0"),
    net_pnl   : Decimal = None,
    exit_depth_text: str = "",
) -> int:
    """
    Appends one completed trade to the journal CSV.
    Returns the session number for this trade.
    """
    _ensure_journal()
    session_num     = _get_session_number()
    trade_num_today = _count_trades_today() + 1
    today_str       = date.today().isoformat()

    gross_pnl = position.mtm(exit_price)
    if net_pnl is None:
        net_pnl = gross_pnl - charges
    slippage  = position.entry_price - position.signal_premium  # positive = paid more
    trail_at  = trail_activated_at or getattr(position, "trail_activated_at", "")

    row = {
        "session_number"     : session_num,
        "trade_date"         : today_str,
        "trade_number_today" : trade_num_today,
        "trade_no"           : getattr(position, "trade_no", trade_num_today),
        "direction"          : position.direction,
        "atm_strike"         : position.atm_strike,
        "expiry"             : position.expiry,
        "lot_size"           : position.lot_size,
        "quantity"           : position.quantity,
        "signal_name"        : position.signal_name,
        "confidence"         : position.confidence,
        "total_score"        : position.total_score,
        "signal_premium"     : float(position.signal_premium),
        "best_bid_at_entry"  : float(
            position.entry_best_bid or exit_fill.get("best_bid", 0)
        ),
        "best_ask_at_entry"  : float(
            position.entry_best_ask or exit_fill.get("best_ask", 0)
        ),
        "entry_source"       : getattr(position, "entry_source", ""),
        "entry_depth"        : getattr(position, "entry_depth", ""),
        "fill_price"         : float(position.entry_price),
        "slippage_rs"        : float(slippage),
        "slippage_pct"       : float(
            slippage / position.signal_premium * 100
            if position.signal_premium > D("0") else D("0")
        ),
        "initial_sl"         : float(position.initial_sl),
        "target"             : float(position.target),
        "recovery_amount"    : float(getattr(position, "recovery_amount", D("0"))),
        "trail_trigger"      : float(position.trail_trigger),
        "trail_activated"    : "YES" if position.trail_activated else "NO",
        "trail_activated_at" : trail_at,
        "highest_mtm"        : float(position.highest_mtm),
        "exit_price"         : float(exit_price),
        "exit_best_bid"      : float(exit_fill.get("best_bid", 0)),
        "exit_source"        : exit_fill.get("source", ""),
        "exit_depth"         : exit_depth_text,
        "exit_reason"        : exit_reason,
        "gross_pnl"          : float(gross_pnl),
        "charges"            : float(charges),
        "net_pnl"            : float(net_pnl),
        "capital_deployed"   : float(position.capital_deployed),
        "entry_time"         : position.entry_time,
        "exit_time"          : exit_time,
        "entry_spot"         : float(position.entry_spot),
        "vix"                : signal.get("vix", ""),
        "support_strike"     : signal.get("support_strike", ""),
        "resistance_strike"  : signal.get("resistance_strike", ""),
        "running_capital"    : float(running_capital),
    }

    with open(Config.JOURNAL_FILE, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=HEADERS)
        writer.writerow(row)

    print(
        f"📒 Journal: Session #{session_num} Trade #{trade_num_today} "
        f"logged — {exit_reason} gross ₹{float(gross_pnl):+,.2f} "
        f"charges ₹{float(charges):,.2f} net ₹{float(net_pnl):+,.2f}"
    )
    return session_num


def get_daily_pnl() -> Decimal:
    """Returns total NET P&L for today from journal."""
    if not os.path.exists(Config.JOURNAL_FILE):
        return D("0")
    today_str = date.today().isoformat()
    total = D("0")
    with open(Config.JOURNAL_FILE, "r", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("trade_date") == today_str:
                total += _row_pnl(row)
    return total


def get_running_capital() -> Decimal:
    """Returns current capital = starting capital + all historical NET P&L."""
    if not os.path.exists(Config.JOURNAL_FILE):
        return Config.STARTING_CAPITAL
    total_pnl = D("0")
    with open(Config.JOURNAL_FILE, "r", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total_pnl += _row_pnl(row)
    return Config.STARTING_CAPITAL + total_pnl


def get_daily_trades() -> list:
    """Returns list of today's trades for EOD summary."""
    if not os.path.exists(Config.JOURNAL_FILE):
        return []
    today_str = date.today().isoformat()
    trades = []
    with open(Config.JOURNAL_FILE, "r", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("trade_date") == today_str:
                trades.append({
                    "trade_no"  : row.get("trade_no", row.get("trade_number_today", "")),
                    "direction" : row["direction"],
                    "atm_strike": row["atm_strike"],
                    "pnl"       : _row_pnl(row),
                    "gross_pnl" : D(str(row.get("gross_pnl", "0") or "0")),
                    "charges"   : D(str(row.get("charges", "0") or "0")),
                    "reason"    : row["exit_reason"],
                })
    return trades


def get_weekly_stats() -> dict | None:
    """
    Returns weekly stats if today is Friday.
    Returns None on other days.
    """
    if datetime.now(Config.IST).weekday() != 4:   # 4 = Friday
        return None
    return _compute_stats(days=5)


def get_session_stats(session_count: int) -> dict:
    """Returns cumulative stats across given number of sessions."""
    return _compute_stats(sessions=session_count)


def _compute_stats(days: int = None, sessions: int = None) -> dict:
    """Internal stats calculator — win rate and drawdown on NET P&L."""
    if not os.path.exists(Config.JOURNAL_FILE):
        return {}

    with open(Config.JOURNAL_FILE, "r", newline="") as f:
        reader = csv.DictReader(f)
        all_rows = list(reader)

    rows = []
    if days:
        cutoff = date.today().toordinal() - days
        for r in all_rows:
            try:
                if date.fromisoformat(r["trade_date"]).toordinal() >= cutoff:
                    rows.append(r)
            except Exception:
                pass
    elif sessions:
        all_sessions = sorted(set(
            int(r["session_number"]) for r in all_rows
            if r.get("session_number")
        ))
        if len(all_sessions) >= sessions:
            cutoff_session = all_sessions[-sessions]
            rows = [
                r for r in all_rows
                if int(r.get("session_number", 0)) >= cutoff_session
            ]
        else:
            rows = all_rows
    else:
        rows = all_rows

    if not rows:
        return {}

    pnls        = [_row_pnl(r) for r in rows]
    gross_pnls  = [D(str(r.get("gross_pnl", "0") or "0")) for r in rows]
    wins        = [p for p in pnls if p > D("0")]
    losses      = [p for p in pnls if p < D("0")]
    total_pnl   = sum(pnls)
    gross_total = sum(gross_pnls)
    win_rate    = len(wins) / len(pnls) * 100 if pnls else 0

    # Max drawdown: largest drop from running peak (net P&L)
    running = D("0")
    peak    = D("0")
    max_dd  = D("0")
    for p in pnls:
        running += p
        if running > peak:
            peak = running
        dd = peak - running
        if dd > max_dd:
            max_dd = dd

    # Average R:R (avg win / avg loss magnitude)
    avg_win  = sum(wins) / len(wins)   if wins   else D("0")
    avg_loss = sum(losses) / len(losses) if losses else D("0")
    avg_rr   = (
        abs(avg_win / avg_loss)
        if avg_loss != D("0") else D("0")
    )

    unique_sessions = len(set(r.get("session_number") for r in rows))

    return {
        "sessions"    : unique_sessions,
        "total_trades": len(pnls),
        "wins"        : len(wins),
        "losses"      : len(losses),
        "win_rate"    : win_rate,
        "gross_pnl"   : gross_total,
        "charges"     : gross_total - total_pnl,
        "net_pnl"     : total_pnl,
        "max_drawdown": max_dd,
        "avg_win"     : avg_win,
        "avg_loss"    : avg_loss,
        "avg_rr"      : avg_rr,
        "best_trade"  : max(pnls) if pnls else D("0"),
        "worst_trade" : min(pnls) if pnls else D("0"),
    }


def export_weekly_report() -> tuple:
    """
    Friday EOD report file.
    Writes a COMPLETELY UPDATED copy of the full journal CSV with
    cumulative win-rate and drawdown columns added.
    Returns (file_path, stats_dict).
    """
    _ensure_journal()

    with open(Config.JOURNAL_FILE, "r", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    running = D("0")
    peak    = D("0")
    wins    = 0
    out_rows = []

    for i, row in enumerate(rows, 1):
        pnl     = _row_pnl(row)
        running += pnl
        if running > peak:
            peak = running
        dd = peak - running
        if pnl > D("0"):
            wins += 1

        rep = {h: row.get(h, "") for h in HEADERS}
        rep["cumulative_net_pnl"]  = float(running)
        rep["peak_net_pnl"]        = float(peak)
        rep["drawdown"]            = float(dd)
        rep["cumulative_win_rate"] = round(wins / i * 100, 2)
        out_rows.append(rep)

    report_dir = os.path.join(
        os.path.dirname(Config.JOURNAL_FILE)
    )
    Path(report_dir).mkdir(parents=True, exist_ok=True)
    path = os.path.join(
        report_dir,
        f"weekly_report_{date.today().isoformat()}.csv",
    )

    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=REPORT_HEADERS)
        writer.writeheader()
        writer.writerows(out_rows)

    print(
        f"📁 Weekly report CSV written: {path} "
        f"({len(out_rows)} rows, win rate & drawdown updated)"
    )
    return path, _compute_stats()
