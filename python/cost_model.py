"""
cost_model.py
─────────────
Fetches Upstox charge details ONCE each morning from /v2/charges/brokerage,
derives the charge rates, and keeps them in memory for the whole day.
No per-trade API calls.

Fallback: precise local calculation with Upstox NIFTY options intraday rates.

Auth: UPSTOX_ACCESS_TOKEN (confirmed Q1).
"""

import logging
from datetime import date, datetime

import requests

from config import Config

logger = logging.getLogger(__name__)

# ── Fallback rates (used only if the morning API fetch fails) ───────────────
BROKERAGE_PER_ORDER = 10.0        # ₹10 per order (API rate up to 31 Dec 2026)
STT_SELL_RATE       = 0.0015      # 0.15% on sell side premium (from 1 Apr 2026)
EXC_TRANS_RATE      = 0.0003553   # 0.03553% both sides
STAMP_BUY_RATE      = 0.00003     # 0.003% buy side only
SEBI_RATE           = 0.000001    # ₹10 per crore, both sides
IPFT_RATE           = 0.000001    # ₹10 per crore, both sides
GST_RATE            = 0.18        # 18% on brokerage + txn + SEBI + IPFT


def _f(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class CostModel:
    """
    Usage:
        cost_model.ensure_initialized(instrument_token, qty, price)  # once per day
        charges = cost_model.get_round_trip_charges(qty, buy_price, sell_price)
    """

    def __init__(self):
        self._rates       = None      # cached rate set for the day
        self._fetched_on  = None      # date of the morning fetch
        self._source      = "fallback"
        self._fetched_at  = None

    # ── Defaults ──────────────────────────────────────────────────────────
    @staticmethod
    def _default_rates() -> dict:
        return {
            "brokerage_per_order": BROKERAGE_PER_ORDER,
            "stt_sell": STT_SELL_RATE,
            "txn": EXC_TRANS_RATE,
            "stamp_buy": STAMP_BUY_RATE,
            "sebi": SEBI_RATE,
            "ipft": IPFT_RATE,
            "gst": GST_RATE,
        }

    # ── Morning fetch — once per day ──────────────────────────────────────
    def ensure_initialized(
        self,
        instrument_token: str = None,
        qty: int = 65,
        price: float = 100.0,
    ) -> None:
        """
        Called at the first entry each morning. Fetches the charge details
        from Upstox ONCE, derives rates, and caches them in memory all day.
        Safe to call on every entry — repeats on the same day are no-ops.
        """
        today = datetime.now(Config.IST).date()
        if self._rates is not None and self._fetched_on == today:
            return

        if not Config.UPSTOX_ACCESS_TOKEN or not instrument_token:
            logger.warning(
                "CostModel: UPSTOX_ACCESS_TOKEN or instrument token missing — "
                "using fallback rates"
            )
            self._rates      = self._default_rates()
            self._fetched_on = today
            self._source     = "fallback"
            self._fetched_at = datetime.now(Config.IST).isoformat()
            return

        api = self._fetch_api_charges(instrument_token, qty, float(price))
        if api is None:
            self._rates  = self._default_rates()
            self._source = "fallback"
        else:
            self._rates  = self._derive_rates(api, qty, float(price))
            self._source = "upstox-api"

        self._fetched_on = today
        self._fetched_at = datetime.now(Config.IST).isoformat()
        logger.info(
            f"CostModel morning fetch done ({self._source}): {self._rates}"
        )
        print(
            f"💸 Cost model ready for {today.isoformat()} "
            f"(source: {self._source})"
        )

    # ── API fetch ─────────────────────────────────────────────────────────
    def _fetch_api_charges(
        self,
        instrument_token: str,
        qty: int,
        price: float,
    ) -> dict | None:
        """
        Calls GET /v2/charges/brokerage for a BUY leg and a SELL leg.
        Returns summed charge components, or None on any failure.
        """
        try:
            headers = {
                "Authorization": f"Bearer {Config.UPSTOX_ACCESS_TOKEN}",
                "Accept"       : "application/json",
            }
            total = {
                "total": 0.0, "brokerage": 0.0, "stt": 0.0, "stamp": 0.0,
                "txn": 0.0, "sebi": 0.0, "ipft": 0.0, "clearing": 0.0,
                "gst": 0.0,
            }
            for txn in ("BUY", "SELL"):
                resp = requests.get(
                    Config.UPSTOX_CHARGES_URL,
                    headers=headers,
                    params={
                        "instrument_token": instrument_token,
                        "quantity"        : int(qty),
                        "product"         : "I",      # Intraday
                        "transaction_type": txn,
                        "price"           : float(price),
                    },
                    timeout=8,
                )
                if resp.status_code != 200:
                    logger.warning(
                        f"CostModel API [{txn}] HTTP {resp.status_code}: "
                        f"{resp.text[:200]}"
                    )
                    return None

                data    = resp.json().get("data", {}) or {}
                charges = data.get("charges", data) or {}
                taxes   = charges.get("taxes", {}) or {}
                other   = charges.get("other_charges", {}) or {}

                total["brokerage"] += _f(charges.get("brokerage"))
                total["stt"]       += _f(taxes.get("stt"))
                total["stamp"]     += _f(taxes.get("stamp_duty"))
                total["gst"]       += _f(taxes.get("gst"))
                total["txn"]       += _f(other.get("transaction"))
                total["sebi"]      += _f(other.get("sebi_turnover"))
                total["ipft"]      += _f(other.get("ipft"))
                total["clearing"]  += _f(other.get("clearing"))
                total["total"]     += _f(charges.get("total", data.get("total")))

            if total["total"] <= 0:
                total["total"] = (
                    total["brokerage"] + total["stt"] + total["stamp"]
                    + total["txn"] + total["sebi"] + total["ipft"]
                    + total["clearing"] + total["gst"]
                )
            return total
        except Exception as e:
            logger.error(f"CostModel API exception: {e}")
            return None

    # ── Derive rates from API components ──────────────────────────────────
    @staticmethod
    def _derive_rates(api: dict, qty: int, price: float) -> dict:
        rates = CostModel._default_rates()
        buy_value  = qty * price
        sell_value = qty * price
        turnover   = buy_value + sell_value

        if api.get("brokerage", 0) > 0:
            rates["brokerage_per_order"] = api["brokerage"] / 2.0
        if api.get("stt", 0) > 0 and sell_value > 0:
            rates["stt_sell"] = api["stt"] / sell_value
        if api.get("txn", 0) > 0 and turnover > 0:
            rates["txn"] = api["txn"] / turnover
        if api.get("stamp", 0) > 0 and buy_value > 0:
            rates["stamp_buy"] = api["stamp"] / buy_value
        if api.get("sebi", 0) > 0 and turnover > 0:
            rates["sebi"] = api["sebi"] / turnover
        if api.get("ipft", 0) > 0 and turnover > 0:
            rates["ipft"] = api["ipft"] / turnover
        gst_base = (
            api.get("brokerage", 0) + api.get("txn", 0)
            + api.get("sebi", 0) + api.get("ipft", 0)
        )
        if api.get("gst", 0) > 0 and gst_base > 0:
            rates["gst"] = api["gst"] / gst_base

        # Sanity guard — reject impossible values
        if not (0.0 <= rates["gst"] <= 0.5):
            rates["gst"] = GST_RATE
        if not (0.0 <= rates["stt_sell"] <= 0.01):
            rates["stt_sell"] = STT_SELL_RATE
        if not (0.0 <= rates["txn"] <= 0.01):
            rates["txn"] = EXC_TRANS_RATE
        if not (0.0 <= rates["brokerage_per_order"] <= 100.0):
            rates["brokerage_per_order"] = BROKERAGE_PER_ORDER
        return rates

    # ── Public calculation — uses cached rates all day ────────────────────
    def get_round_trip_charges(
        self,
        qty: int,
        buy_price: float,
        sell_price: float = None,
    ) -> float:
        """
        Returns total round-trip charges (₹) using the morning rates in memory.
        sell_price = None (entry-time estimate) uses buy_price.
        """
        if self._rates is None:
            self._rates = self._default_rates()
        if sell_price is None:
            sell_price = buy_price
        return self._calculate(qty, float(buy_price), float(sell_price))

    def _calculate(self, qty: int, buy_price: float, sell_price: float) -> float:
        r = self._rates
        buy_value  = qty * buy_price
        sell_value = qty * sell_price
        turnover   = buy_value + sell_value

        brokerage  = r["brokerage_per_order"] * 2
        stt        = sell_value * r["stt_sell"]
        txn        = turnover   * r["txn"]
        stamp      = buy_value  * r["stamp_buy"]
        sebi       = turnover   * r["sebi"]
        ipft       = turnover   * r["ipft"]
        gst        = (brokerage + txn + sebi + ipft) * r["gst"]

        total = brokerage + stt + txn + stamp + sebi + ipft + gst
        return round(total, 2)


# ── Singleton ─────────────────────────────────────────────────────────────────
cost_model = CostModel()
