"""
risk.py
───────
Trade 1 and Trade 2 risk management logic.

Trade 1:
  - 15% SL hit            → EXIT + allow Trade 2
  - 20% target hit         → EXIT + stop day
  - MTM ≥ ₹1,100 (gross)  → IMMEDIATE full exit + stop day (NOT trailing)
  - 15:15 IST EOD          → EXIT + stop day

Trade 2 (3-stage trail):
  - Stage 1: MTM ≥ ₹1,100 → SL moves to lock ₹1,100 (keep holding)
  - Stage 2: MTM ≥ recovery amount → SL moves to lock recovery (keep holding)
  - Full exit: target % hit OR 14:45 IST
  - Case A: recovery ≤ 20% profit → target = 20%
  - Case B: recovery > 20% profit → target = workflow dropdown (25/30/35/40%)
"""

import logging
from config import (
    SL_PCT, TARGET_PCT_T1, TRAIL_MTM,
    FORCED_EXIT_T1, FORCED_EXIT_T2,
    NO_ENTRY_AFTER, TRADE2_EXTENDED_TARGET
)

logger = logging.getLogger(__name__)


class RiskManager:

    # ── Trade 1 ───────────────────────────────────────────────────────────────
    @staticmethod
    def calc_trade1_levels(fill_price: float, qty: int) -> dict:
        """
        Returns SL price, target price, and MTM thresholds for Trade 1.
        SL/Target are PREMIUM-based only.
        """
        sl_price     = round(fill_price * (1 - SL_PCT), 2)
        target_price = round(fill_price * (1 + TARGET_PCT_T1), 2)
        sl_rs        = round((fill_price - sl_price) * qty, 2)
        target_rs    = round((target_price - fill_price) * qty, 2)

        return {
            "sl_price":     sl_price,
            "target_price": target_price,
            "sl_rs":        sl_rs,
            "target_rs":    target_rs
        }

    @staticmethod
    def check_trade1_exit(current_ltp: float, entry_fill: float, qty: int,
                          sl_price: float, target_price: float,
                          current_time_str: str) -> str | None:
        """
        Returns exit reason string or None (hold).
        Exit reasons: 'MTM_1100', 'TARGET', 'SL', 'EOD_T1'
        """
        current_mtm = (current_ltp - entry_fill) * qty

        # ₹1,100 gross MTM hit → immediate full exit, stop day (NOT trailing)
        if current_mtm >= TRAIL_MTM:
            logger.info(f"Trade1: MTM ₹{current_mtm:.2f} ≥ ₹{TRAIL_MTM} → EXIT + STOP DAY")
            return "MTM_1100"

        # Target hit
        if current_ltp >= target_price:
            logger.info(f"Trade1: LTP {current_ltp} ≥ target {target_price} → TARGET EXIT")
            return "TARGET"

        # SL hit
        if current_ltp <= sl_price:
            logger.info(f"Trade1: LTP {current_ltp} ≤ SL {sl_price} → SL EXIT (Trade 2 allowed)")
            return "SL"

        # EOD 15:15
        if current_time_str >= FORCED_EXIT_T1:
            logger.info("Trade1: 15:15 EOD exit.")
            return "EOD_T1"

        return None

    # ── Trade 2 — Recovery Calculation ────────────────────────────────────────
    @staticmethod
    def calculate_recovery_amount(
        t1_gross_loss_rs: float,
        t1_charges_rs: float,
        t1_slippage_rs: float,
        t2_charges_estimate_rs: float,
        t2_entry_slippage_rs: float
    ) -> float:
        """
        Recovery = T1 gross loss + T1 charges + T1 slippage
                 + T2 estimated charges + T2 entry slippage

        Q3 confirmed:
          - T1 slippage already in T1 gross loss tracking → still included separately
            because gross loss = (entry-sl) × qty which is PREMIUM movement, 
            not slippage vs signal price.
          - T2 slippage = T2 actual fill vs T2 signal premium × qty.
        """
        recovery = (
            t1_gross_loss_rs
            + t1_charges_rs
            + t1_slippage_rs
            + t2_charges_estimate_rs
            + t2_entry_slippage_rs
        )
        logger.info(
            f"Recovery amount: ₹{recovery:.2f} "
            f"[T1 loss={t1_gross_loss_rs:.2f} T1 chg={t1_charges_rs:.2f} "
            f"T1 slip={t1_slippage_rs:.2f} T2 chg={t2_charges_estimate_rs:.2f} "
            f"T2 slip={t2_entry_slippage_rs:.2f}]"
        )
        return round(recovery, 2)

    # ── Trade 2 — Target Selection (Case A / Case B) ───────────────────────────
    @staticmethod
    def select_trade2_target(entry_fill: float, qty: int, recovery_rs: float) -> tuple:
        """
        Case A: recovery ≤ 20% profit → target = 20%
        Case B: recovery > 20% profit → target = TRADE2_EXTENDED_TARGET (workflow dropdown)
        Returns (target_pct, target_price, case_label)
        """
        profit_at_20pct = entry_fill * TARGET_PCT_T1 * qty

        if recovery_rs <= profit_at_20pct:
            target_pct   = TARGET_PCT_T1
            case_label   = "A"
        else:
            target_pct   = TRADE2_EXTENDED_TARGET
            case_label   = "B"

        target_price = round(entry_fill * (1 + target_pct), 2)
        logger.info(
            f"Trade2 Case {case_label}: target={target_pct*100:.0f}% "
            f"→ ₹{target_price:.2f} | recovery=₹{recovery_rs:.2f} "
            f"20pct_profit=₹{profit_at_20pct:.2f}"
        )
        return target_pct, target_price, case_label

    # ── Trade 2 — 3-Stage Monitoring ──────────────────────────────────────────
    @staticmethod
    def check_trade2_stages(
        current_ltp: float,
        entry_fill: float,
        qty: int,
        current_sl: float,
        target_price: float,
        recovery_rs: float,
        current_time_str: str,
        stage1_locked: bool,
        stage2_locked: bool
    ) -> dict:
        """
        Returns:
        {
            'exit_reason': str or None,
            'new_sl': float,
            'stage_triggered': str or None,   # 'STAGE_1' | 'STAGE_2' | None
            'stage1_locked': bool,
            'stage2_locked': bool
        }
        """
        current_mtm = (current_ltp - entry_fill) * qty
        new_sl      = current_sl
        stage_triggered = None

        # ── Full Exit check first ──────────────────────────────────────────
        # Forced exit at 14:45 IST (Q2 confirmed)
        if current_time_str >= FORCED_EXIT_T2:
            logger.info("Trade2: 14:45 IST forced exit.")
            return {
                "exit_reason":    "EOD_T2",
                "new_sl":         new_sl,
                "stage_triggered": None,
                "stage1_locked":  stage1_locked,
                "stage2_locked":  stage2_locked
            }

        # Target hit
        if current_ltp >= target_price:
            logger.info(f"Trade2: Target hit at {current_ltp:.2f}.")
            return {
                "exit_reason":    "TARGET_T2",
                "new_sl":         new_sl,
                "stage_triggered": None,
                "stage1_locked":  stage1_locked,
                "stage2_locked":  stage2_locked
            }

        # SL hit
        if current_ltp <= current_sl:
            logger.info(f"Trade2: SL hit at {current_ltp:.2f} ≤ {current_sl:.2f}.")
            return {
                "exit_reason":    "SL_T2",
                "new_sl":         new_sl,
                "stage_triggered": None,
                "stage1_locked":  stage1_locked,
                "stage2_locked":  stage2_locked
            }

        # ── Stage 2: MTM ≥ recovery (higher priority, check first) ────────
        if not stage2_locked and current_mtm >= recovery_rs:
            lock_price = round(entry_fill + (recovery_rs / qty), 2)
            if lock_price > current_sl:
                new_sl      = lock_price
                stage2_locked   = True
                stage_triggered = "STAGE_2"
                logger.info(
                    f"Trade2 Stage 2 LOCKED: SL moved to ₹{new_sl:.2f} "
                    f"(locks recovery ₹{recovery_rs:.2f})"
                )

        # ── Stage 1: MTM ≥ ₹1,100 ─────────────────────────────────────────
        elif not stage1_locked and current_mtm >= TRAIL_MTM:
            lock_price = round(entry_fill + (TRAIL_MTM / qty), 2)
            if lock_price > current_sl:
                new_sl      = lock_price
                stage1_locked   = True
                stage_triggered = "STAGE_1"
                logger.info(
                    f"Trade2 Stage 1 LOCKED: SL moved to ₹{new_sl:.2f} "
                    f"(locks ₹{TRAIL_MTM})"
                )

        return {
            "exit_reason":    None,
            "new_sl":         new_sl,
            "stage_triggered": stage_triggered,
            "stage1_locked":  stage1_locked,
            "stage2_locked":  stage2_locked
        }

    # ── Entry Time Check ───────────────────────────────────────────────────────
    @staticmethod
    def is_entry_allowed(current_time_str: str) -> bool:
        """No new entries after 3:00 PM IST."""
        return current_time_str < NO_ENTRY_AFTER


risk_manager = RiskManager()
