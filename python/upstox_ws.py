# python/upstox_ws.py
# Live Upstox Market Data Feed V3 (WebSocket + protobuf, mode=full = 5 levels)
#
# - Runs in a background thread.
# - Keeps the latest 5-level bid/ask snapshot for each subscribed instrument.
# - Wakes the paper engine on EVERY update (no 3s/15s polling gap).
# - The engine falls back to a REST snapshot when the stream is silent for
#   Config.WS_SILENCE_TIMEOUT_S (3 seconds) and sends a Telegram alert.

import json
import ssl
import threading
import time
import uuid
from datetime import datetime
from decimal import Decimal

import requests
import websocket

import MarketDataFeedV3_pb2 as pb
from config import Config

D = Decimal


class MarketFeed:

    def __init__(self, access_token: str):
        self._token  = (access_token or "").strip()
        self._enabled = bool(self._token)

        self._keys    = set()          # instruments we want data for
        self._pending = set()          # keys not yet sent in a "sub" message
        self._lock    = threading.Lock()
        self._cond    = threading.Condition(self._lock)

        self._latest    = {}           # key -> snapshot dict
        self._latest_at = {}           # key -> time.monotonic() of last update
        self._seq       = {}           # key -> update counter

        self._ws     = None
        self._stop   = threading.Event()
        self._thread = None

    # ── Lifecycle ─────────────────────────────────────────────────

    def start(self) -> bool:
        if not self._enabled:
            print("⚠️  WebSocket feed: UPSTOX_ACCESS_TOKEN missing — REST backup only")
            return False
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._run,
                name="upstox-ws",
                daemon=True,
            )
            self._thread.start()
        return True

    def stop(self):
        self._stop.set()
        with self._lock:
            ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    # ── Subscription ──────────────────────────────────────────────

    def subscribe(self, instrument_key: str):
        if not self._enabled:
            return
        self.start()
        with self._lock:
            if instrument_key not in self._keys:
                self._keys.add(instrument_key)
                self._pending.add(instrument_key)
            ws = self._ws
        if ws is not None:
            self._try_send_sub([instrument_key])

    def unsubscribe(self, instrument_key: str):
        with self._lock:
            self._keys.discard(instrument_key)
            self._pending.discard(instrument_key)
            self._latest.pop(instrument_key, None)
            self._latest_at.pop(instrument_key, None)
            self._seq.pop(instrument_key, None)
            ws = self._ws
        if ws is not None:
            self._send(
                ws,
                {
                    "guid": str(uuid.uuid4()),
                    "method": "unsub",
                    "data": {"instrumentKeys": [instrument_key]},
                },
            )

    # ── Reads used by the engine ──────────────────────────────────

    def age(self, instrument_key: str) -> float:
        """Seconds since the last WebSocket update for this key."""
        with self._lock:
            at = self._latest_at.get(instrument_key)
            if at is None:
                return float("inf")
            return max(0.0, time.monotonic() - at)

    def is_fresh(self, instrument_key: str, max_age_s: float) -> bool:
        with self._lock:
            if instrument_key not in self._latest:
                return False
            at = self._latest_at.get(instrument_key)
            return at is not None and (time.monotonic() - at) <= max_age_s

    def get_latest(self, instrument_key: str):
        """Latest snapshot dict, or None. Snapshot is replaced, never mutated."""
        with self._lock:
            return self._latest.get(instrument_key)

    def seq(self, instrument_key: str) -> int:
        with self._lock:
            return self._seq.get(instrument_key, 0)

    def wait_for_update(
        self,
        instrument_key: str,
        after_seq: int,
        timeout_s: float,
    ) -> bool:
        """Blocks until a newer WS update arrives, or timeout."""
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while self._seq.get(instrument_key, 0) <= after_seq:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            return True

    def wait_for_first(self, instrument_key: str, timeout_s: float) -> bool:
        """Blocks until the first WS snapshot arrives for this key, or timeout."""
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while instrument_key not in self._latest:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            return True

    # ── Internals ─────────────────────────────────────────────────

    @staticmethod
    def _send(ws, payload: dict) -> bool:
        try:
            ws.send(
                json.dumps(payload).encode("utf-8"),
                opcode=websocket.ABNF.OPCODE_BINARY,
            )
            return True
        except Exception as e:
            print(f"⚠️  WS send failed: {e}")
            return False

    def _try_send_sub(self, keys):
        with self._lock:
            ws = self._ws
        if ws is None or not keys:
            return
        ok = self._send(
            ws,
            {
                "guid": str(uuid.uuid4()),
                "method": "sub",
                "data": {
                    "mode": "full",
                    "instrumentKeys": list(keys),
                },
            },
        )
        if ok:
            with self._lock:
                for k in keys:
                    self._pending.discard(k)

    def _authorized_uri(self) -> str:
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
        }
        try:
            resp = requests.get(
                Config.UPSTOX_WS_AUTHORIZE_URL,
                headers=headers,
                timeout=8,
            )
            resp.raise_for_status()
            payload = resp.json()
            uri = (payload.get("data") or {}).get("authorized_redirect_uri")
            if uri:
                return uri
            raise ValueError(f"no authorized_redirect_uri in response: {payload}")
        except Exception as e:
            print(f"⚠️  WS authorize failed ({e}) — trying direct endpoint")
            return Config.UPSTOX_WS_URL

    def _run(self):
        backoff = 1.0
        while not self._stop.is_set():
            ws = None
            try:
                uri = self._authorized_uri()
                ws = websocket.create_connection(
                    uri,
                    header=[f"Authorization: Bearer {self._token}"],
                    timeout=5,
                    sslopt={"cert_reqs": ssl.CERT_NONE, "check_hostname": False},
                )
                ws.settimeout(Config.WS_RECV_TIMEOUT_S)
                with self._lock:
                    self._ws = ws
                    keys = sorted(self._keys)
                if keys:
                    self._try_send_sub(keys)
                print(
                    f"🔌 Upstox WebSocket connected (mode=full, 5 levels) | "
                    f"keys={len(keys)}"
                )
                backoff = 1.0

                while not self._stop.is_set():
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        with self._lock:
                            pending = sorted(self._pending)
                        if pending:
                            self._try_send_sub(pending)
                        continue
                    if raw is None or raw == "" or raw == b"":
                        raise ConnectionError("WebSocket closed by server")
                    self._handle_message(raw)

            except Exception as e:
                if not self._stop.is_set():
                    print(
                        f"⚠️  WebSocket disconnected: {e} — "
                        f"reconnect in {backoff:.0f}s"
                    )
            finally:
                with self._lock:
                    self._ws = None
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
                # Re-subscribe every wanted key on reconnect
                with self._lock:
                    self._pending = set(self._keys)

            if not self._stop.is_set():
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 10.0)

    def _handle_message(self, raw):
        if isinstance(raw, str):
            print(f"⚠️  WS text message ignored: {raw[:120]}")
            return

        resp = pb.FeedResponse()
        try:
            resp.ParseFromString(raw)
        except Exception as e:
            print(f"⚠️  WS decode failed: {e}")
            return

        if resp.type == pb.market_info:
            return

        now = time.monotonic()
        ts_str = datetime.now(Config.IST).isoformat()
        with self._lock:
            watched = set(self._keys)

        for key, feed in resp.feeds.items():
            target = key if key in watched else key.replace(":", "|")
            if target not in watched:
                continue
            if not feed.HasField("fullFeed"):
                continue
            ff = feed.fullFeed
            if not ff.HasField("marketFF"):
                continue
            mff = ff.marketFF

            quotes = mff.marketLevel.bidAskQuote
            bids = sorted(
                [
                    (D(str(q.bidP)), int(q.bidQ))
                    for q in quotes
                    if q.bidP > 0 and q.bidQ > 0
                ],
                reverse=True,      # Highest bid first
            )
            asks = sorted(
                [
                    (D(str(q.askP)), int(q.askQ))
                    for q in quotes
                    if q.askP > 0 and q.askQ > 0
                ],
            )                      # Lowest ask first

            if not bids or not asks:
                continue

            ltp = D(str(mff.ltpc.ltp)) if mff.HasField("ltpc") else D("0")

            snapshot = {
                "bids"     : bids,
                "asks"     : asks,
                "ltp"      : ltp,
                "timestamp": ts_str,
                "source"   : "websocket",
            }

            with self._cond:
                self._latest[target]    = snapshot
                self._latest_at[target] = now
                self._seq[target]       = self._seq.get(target, 0) + 1
                self._cond.notify_all()
