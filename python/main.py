"""Quiet Carry — live forex bot for predicted-forex-week-01 (Python 3, stdlib only).

Design goal: maximise annualized MPPM(gamma=10) over five forex trading days.
That metric punishes variance roughly five times harder than it rewards mean
return, and a single liquidation pins the score at the floor, so this bot is
deliberately small and often flat:

* Signal: EMA(12) vs EMA(48) on 5-minute mids, gap normalised by recent
  realised volatility into a z-score. Enter only beyond |z| > 1.3, hold the
  direction until |z| < 0.45 (hysteresis, so it does not churn at the line).
* Size: volatility-targeted, capped at 6% of equity notional per pair and
  18% gross across pairs — far below the 25%-per-order venue cap and far
  from any margin liquidation at 5-10% margin.
* Guards: no orders in the 16:55-17:15 New York rollover pause, none while
  the market is shut over New Year (Dec 31 17:00 to Jan 3 17:00 NY), flatten
  ahead of that close and ahead of the final Jan 4 17:00 NY cut, and a
  daily-loss halt (flatten + sit out) at -0.8% of day-start equity.
* Every race order is tagged client_order_id "mf1.<commit8>.<n>".

Safety: this file sends NO orders unless LIVE_TRADING=1 is set in the
environment together with CT_API_KEY and RACE_COMMIT8. Without that it runs
in dry-run: it still needs a price source to show signals, and
`--self-test` runs fully offline on synthetic prices.

Prices: predicted.gg serves no quotes. Default source is Kraken's public
ticker (no key) for the *.KRAKEN pairs; PRICE_FEED_URL / REFERENCE_PRICES
override it. Pairs without a USD side (e.g. EUR-JPY) are skipped rather
than sized with a guessed conversion.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timezone
from zoneinfo import ZoneInfo
import json
import math
import os
import re
import sys
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

ASSET_CLASS = "fx"
TIME_IN_FORCE = "gtc"
USER_AGENT = "predicted-forex-week-01-quiet-carry"
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)
NY = ZoneInfo("America/New_York")

DEFAULT_SYMBOLS = "EUR-USD.KRAKEN,GBP-USD.KRAKEN,AUD-USD.KRAKEN,USD-CAD.KRAKEN"
FAST, SLOW = 12, 48          # EMA spans on 5-minute mids (1h vs 4h)
VOL_WINDOW = 48              # returns used for realised volatility
Z_ENTER, Z_EXIT = 1.3, 0.45  # hysteresis band on the normalised EMA gap
MAX_PAIR_FRAC = 0.06         # notional cap per pair, fraction of equity
MAX_GROSS_FRAC = 0.18        # gross notional cap across pairs
VOL_TARGET = 0.0009          # target 5-minute return vol of one position
DAILY_LOSS_HALT = 0.008      # flatten + sit out the day beyond -0.8%
MIN_TRADE_FRAC = 0.008       # ignore rebalances smaller than 0.8% of equity
QTY_DECIMALS = 2


# --------------------------------------------------------------------------
# Pure strategy maths (offline-testable)
# --------------------------------------------------------------------------

def ema(values: list[float], span: int) -> float:
    alpha = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out += alpha * (v - out)
    return out


def realised_vol(closes: list[float], window: int = VOL_WINDOW) -> float:
    """Std-dev of the last `window` log returns; 0.0 when not enough data."""
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    rets = rets[-window:]
    if len(rets) < 12:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var)


def signal_z(closes: list[float]) -> float | None:
    """Volatility-normalised EMA gap. None until SLOW+VOL samples exist."""
    if len(closes) < SLOW + 12:
        return None
    vol = realised_vol(closes)
    if vol <= 0.0:
        return None
    gap = math.log(ema(closes, FAST) / ema(closes, SLOW))
    # Normaliser calibrated by simulation (2,000 random walks, 90 steps):
    # 0.69 makes z have unit standard deviation under pure noise, so the
    # |z| > 1.3 entry band trips on roughly one noise snapshot in five
    # before hysteresis and the 5-minute poll thin it out further.
    return gap / (0.69 * vol * math.sqrt(FAST))


def decide(z: float | None, current_sign: int) -> int:
    """Target direction in {-1, 0, +1} with hysteresis around the deadband."""
    if z is None:
        return current_sign  # warming up: hold whatever is open
    if abs(z) > Z_ENTER:
        return 1 if z > 0 else -1
    if abs(z) < Z_EXIT:
        return 0
    return current_sign  # inside the band: keep the existing direction


def target_frac(z: float | None, vol: float) -> float:
    """Signed target notional as a fraction of equity for one pair."""
    if z is None or vol <= 0.0 or abs(z) <= Z_EXIT:
        return 0.0
    strength = min(1.0, (abs(z) - Z_EXIT) / (Z_ENTER - Z_EXIT + 0.7))
    vol_scale = min(1.0, VOL_TARGET / vol)
    return math.copysign(MAX_PAIR_FRAC * strength * vol_scale, z)


def unit_value_usd(symbol: str, price: float) -> float | None:
    """USD value of one base-currency unit, or None for non-USD crosses."""
    base, _, quote_ccy = symbol.split(".")[0].partition("-")
    if quote_ccy == "USD":
        return price
    if base == "USD":
        return 1.0
    return None


def floor_qty(qty: float) -> str:
    scale = 10 ** QTY_DECIMALS
    return f"{math.floor(qty * scale + 1e-9) / scale:.{QTY_DECIMALS}f}"


# --------------------------------------------------------------------------
# Market clock (New York): rollover pause, New Year close, final cut
# --------------------------------------------------------------------------

def market_state(now_utc: datetime) -> str:
    """'open', 'pause' (daily rollover), 'closed' (New Year/weekend gap),
    'flatten' (ahead of a long close or the final cut: only reduce)."""
    ny = now_utc.astimezone(NY)
    # Long close: Thu Dec 31 17:00 NY -> Sun Jan 3 17:00 NY.
    close_start = datetime(2026, 12, 31, 17, 0, tzinfo=NY)
    close_end = datetime(2027, 1, 3, 17, 0, tzinfo=NY)
    final_cut = datetime(2027, 1, 4, 17, 0, tzinfo=NY)
    if close_start <= ny < close_end:
        return "closed"
    if ny >= final_cut:
        return "closed"
    # Flatten in the last 25 minutes before the long close and final cut,
    # so no position rides the gap or the deadline mark unhedged.
    for edge in (close_start, final_cut):
        if 0 <= (edge - ny).total_seconds() <= 25 * 60:
            return "flatten"
    if dtime(16, 55) <= ny.time() < dtime(17, 15):
        return "pause"
    return "open"


# --------------------------------------------------------------------------
# Venue / price plumbing
# --------------------------------------------------------------------------

def http_json(url: str, api_key: str | None = None,
              payload: dict[str, Any] | None = None) -> Any:
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT,
               "Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = Request(url, data=data, headers=headers,
                  method="GET" if payload is None else "POST")
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as exc:
        body = exc.read().decode(errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {url}: {body[:300]}") from exc


def kraken_mids(symbols: list[str]) -> dict[str, float]:
    pairs = [s[:7] for s in symbols if re.fullmatch(r"[A-Z]{3}-[A-Z]{3}\.KRAKEN", s)]
    if not pairs:
        return {}
    query = ",".join(p.replace("-", "") for p in pairs)
    doc = http_json(f"https://api.kraken.com/0/public/Ticker?assetVersion=1&pair={query}")
    if not doc.get("result"):
        raise RuntimeError(f"Kraken: {', '.join(doc.get('error') or []) or 'no result'}")
    out: dict[str, float] = {}
    for pair in pairs:
        tick = doc["result"].get(pair.replace("-", "/"))
        if tick:
            ask, bid = float(tick["a"][0]), float(tick["b"][0])
            if ask > 0 and bid > 0:
                out[f"{pair}.KRAKEN"] = (ask + bid) / 2.0
    return out


def parse_kraken_ohlc(doc: dict[str, Any], pair: str) -> list[float]:
    """Closing prices from a Kraken OHLC response for `pair` (e.g. EUR/USD)."""
    result = doc.get("result") or {}
    rows = result.get(pair) or result.get(pair.replace("/", "")) or []
    closes = []
    for row in rows:
        try:
            close = float(row[4])
        except (TypeError, ValueError, IndexError):
            continue
        if close > 0:
            closes.append(close)
    return closes


def kraken_backfill(symbols: list[str], keep: int) -> dict[str, list[float]]:
    """Seed price history from Kraken's public 5-minute OHLC (no key), so the
    EMA signal is warm at startup instead of after five hours of polling.
    Best-effort: a pair that fails simply starts empty and warms up live."""
    out: dict[str, list[float]] = {}
    for symbol in symbols:
        if not re.fullmatch(r"[A-Z]{3}-[A-Z]{3}\.KRAKEN", symbol):
            continue
        pair = symbol[:7].replace("-", "")
        try:
            doc = http_json(
                f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=5")
            closes = parse_kraken_ohlc(doc, symbol[:7].replace("-", "/"))
        except Exception as exc:
            print(f"backfill {symbol} skipped: {exc}", file=sys.stderr)
            continue
        if closes:
            out[symbol] = closes[-keep:]
    return out


def parse_reference_prices() -> dict[str, float]:
    raw = os.environ.get("REFERENCE_PRICES", "").strip()
    out: dict[str, float] = {}
    if not raw:
        return out
    if raw.startswith("{"):
        for k, v in json.loads(raw).items():
            if float(v) > 0:
                out[str(k).strip()] = float(v)
        return out
    for part in raw.split(","):
        if "=" in part:
            sym, val = part.split("=", 1)
            if sym.strip() and float(val) > 0:
                out[sym.strip()] = float(val)
    return out


@dataclass
class Bot:
    base_url: str
    api_key: str
    commit8: str
    symbols: list[str]
    live: bool
    poll_sec: int = 300
    seq: int = field(default_factory=lambda: int(time.time()))
    history: dict[str, deque[float]] = field(default_factory=dict)
    direction: dict[str, int] = field(default_factory=dict)
    day_key: str = ""
    day_start_equity: float = 0.0
    halted_today: bool = False

    def api(self, path: str, payload: dict[str, Any] | None = None) -> Any:
        return http_json(f"{self.base_url.rstrip('/')}{path}", self.api_key, payload)

    def prices(self) -> dict[str, float]:
        feed = os.environ.get("PRICE_FEED_URL", "").strip()
        refs = parse_reference_prices()
        if feed:
            out = {}
            for sym in self.symbols:
                doc = http_json(feed.replace("{symbol}", quote(sym, safe="")))
                val = doc.get(sym) or doc.get("mid") or doc.get("last") or doc.get("price")
                if val and float(val) > 0:
                    out[sym] = float(val)
            return out
        if refs:
            return {s: refs[s] for s in self.symbols if s in refs}
        return kraken_mids(self.symbols)

    def place(self, symbol: str, side: str, *, notional: float | None = None,
              qty_text: str | None = None) -> None:
        self.seq += 1
        order: dict[str, Any] = {
            "client_order_id": f"mf1.{self.commit8}.{self.seq}",
            "symbol": symbol,
            "asset_class": ASSET_CLASS,
            "side": side,
            "type": "market",
            "time_in_force": TIME_IN_FORCE,
        }
        if notional is not None:
            order["notional"] = f"{notional:.2f}"
            desc = f"notional {order['notional']}"
        else:
            order["qty"] = qty_text
            desc = f"qty {qty_text}"
        stamp = datetime.now(timezone.utc).isoformat()
        if not self.live:
            print(f"[{stamp}] DRY-RUN {side} {desc} {symbol} id={order['client_order_id']}")
            return
        accepted = self.api("/v1/orders", order)
        rec = accepted.get("receipt") if isinstance(accepted, dict) else {}
        print(f"[{stamp}] {side} {desc} {symbol} id={order['client_order_id']} "
              f"order={(rec or {}).get('order_id', '')}")

    def step(self) -> None:
        now = datetime.now(timezone.utc)
        state = market_state(now)
        if state in ("pause", "closed"):
            print(f"[{now.isoformat()}] market {state}; no orders")
            return

        equity = 0.0
        positions: dict[str, tuple[float, str]] = {}
        if self.live or self.api_key:
            account = self.api("/v1/account")
            equity = float(account.get("equity") or 0.0)
            if equity <= 0:
                raise RuntimeError("account equity unavailable or non-positive")
            for item in self.api("/v1/positions").get("items", []):
                positions[str(item["symbol"])] = (
                    float(item.get("qty") or 0.0), str(item.get("qty") or "0"))
        else:
            equity = float(os.environ.get("DRY_RUN_EQUITY", "10000"))

        # Daily-loss halt, keyed to the New York trading day (17:00 cut).
        ny = now.astimezone(NY)
        day = (ny.date().isoformat() if ny.time() < dtime(17, 0)
               else (ny.date().fromordinal(ny.date().toordinal() + 1)).isoformat())
        if day != self.day_key:
            self.day_key, self.day_start_equity, self.halted_today = day, equity, False
        if (self.day_start_equity > 0
                and equity < self.day_start_equity * (1.0 - DAILY_LOSS_HALT)):
            self.halted_today = True

        mids = self.prices()
        gross = 0.0
        for symbol in self.symbols:
            price = mids.get(symbol)
            if not price:
                continue
            unit = unit_value_usd(symbol, price)
            if unit is None:
                continue  # non-USD cross: skip rather than guess a conversion
            buf = self.history.setdefault(symbol, deque(maxlen=SLOW + VOL_WINDOW + 8))
            buf.append(price)
            closes = list(buf)
            z = signal_z(closes)
            vol = realised_vol(closes)
            cur_qty, cur_qty_text = positions.get(symbol, (0.0, "0"))
            cur_sign = (cur_qty > 0) - (cur_qty < 0)
            want_sign = decide(z, self.direction.get(symbol, cur_sign))
            self.direction[symbol] = want_sign

            if state == "flatten" or self.halted_today:
                frac = 0.0
            else:
                frac = target_frac(z, vol) if want_sign else 0.0
                if frac and (frac > 0) != (want_sign > 0):
                    frac = 0.0
            # Gross cap: scale down once the book is full.
            if abs(frac) > 0 and gross + abs(frac) > MAX_GROSS_FRAC:
                frac = math.copysign(max(0.0, MAX_GROSS_FRAC - gross), frac)
            gross += abs(frac)

            target_value = equity * frac
            current_value = cur_qty * unit
            delta = target_value - current_value
            if abs(delta) < equity * MIN_TRADE_FRAC and target_value != 0.0:
                continue
            if target_value == 0.0 and cur_qty == 0.0:
                continue
            stamp = now.isoformat()
            print(f"[{stamp}] {symbol} mid={price:.5f} z={z if z is None else round(z, 3)} "
                  f"target_frac={frac:.4f} cur_qty={cur_qty_text}")
            try:
                if delta > 0:
                    # Buy notional covers opening long / covering short alike;
                    # the venue nets per pair, never long+short at once.
                    self.place(symbol, "buy", notional=abs(delta))
                else:
                    sell_qty = (cur_qty_text if target_value == 0.0 and cur_qty > 0
                                else floor_qty(abs(delta) / unit))
                    if float(sell_qty) > 0:
                        self.place(symbol, "sell", qty_text=sell_qty)
            except (RuntimeError, OSError) as exc:
                print(f"[{stamp}] {symbol} order refused: {exc}", file=sys.stderr)


def self_test() -> int:
    """Offline checks on synthetic data; touches no network."""
    flat = [1.1000] * 80
    assert signal_z(flat) is None or abs(signal_z(flat) or 0) < 1e-9
    rising = [1.10 * (1.0004 ** i) for i in range(90)]
    z_up = signal_z(rising)
    assert z_up is not None and z_up > Z_ENTER, z_up
    falling = [1.10 * (0.9996 ** i) for i in range(90)]
    z_dn = signal_z(falling)
    assert z_dn is not None and z_dn < -Z_ENTER, z_dn
    assert decide(z_up, 0) == 1 and decide(z_dn, 0) == -1
    assert decide(0.2, 1) == 0 and decide(0.9, 1) == 1 and decide(None, -1) == -1
    assert 0 < target_frac(z_up, 0.0005) <= MAX_PAIR_FRAC
    assert target_frac(0.1, 0.0005) == 0.0
    assert unit_value_usd("EUR-USD.KRAKEN", 1.1) == 1.1
    assert unit_value_usd("USD-CAD.KRAKEN", 1.36) == 1.0
    assert unit_value_usd("EUR-JPY.MASSIVE_FX", 160.0) is None
    assert floor_qty(123.456) == "123.45"
    # Market clock: New Year close, rollover pause, flatten window, open.
    assert market_state(datetime(2027, 1, 1, 15, 0, tzinfo=timezone.utc)) == "closed"
    assert market_state(datetime(2026, 12, 29, 21, 58, tzinfo=timezone.utc)) == "pause"
    assert market_state(datetime(2026, 12, 31, 21, 45, tzinfo=timezone.utc)) == "flatten"
    assert market_state(datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)) == "open"
    print("self-test OK: signal, sizing, clock all pass (offline, no orders)")
    return 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    live = os.environ.get("LIVE_TRADING", "") == "1"
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if live:
        if not api_key:
            raise RuntimeError("LIVE_TRADING=1 needs CT_API_KEY")
        if not COMMIT8_RE.match(commit8):
            raise RuntimeError("LIVE_TRADING=1 needs RACE_COMMIT8 (8 hex of submitted commit)")
    symbols = [s.strip() for s in
               os.environ.get("TRADE_SYMBOLS", DEFAULT_SYMBOLS).split(",") if s.strip()]
    bot = Bot(
        base_url=os.environ.get("PREDICTED_API_URL", "").strip()
        or os.environ.get("CT_API_URL", "").strip() or "https://api.predicted.gg",
        api_key=api_key,
        commit8=commit8 or "00000000",
        symbols=symbols,
        live=live,
        poll_sec=max(30, int(os.environ.get("POLL_INTERVAL_SEC", "300"))),
    )
    mode = "LIVE" if live else "DRY-RUN (set LIVE_TRADING=1 to send orders)"
    print(f"Quiet Carry {mode}: symbols={','.join(symbols)} poll={bot.poll_sec}s")
    # Warm the EMAs from public history unless the owner supplies prices.
    if not os.environ.get("PRICE_FEED_URL", "").strip() \
            and not os.environ.get("REFERENCE_PRICES", "").strip():
        for symbol, closes in kraken_backfill(
                symbols, SLOW + VOL_WINDOW + 8).items():
            bot.history[symbol] = deque(closes, maxlen=SLOW + VOL_WINDOW + 8)
            print(f"backfilled {symbol}: {len(closes)} 5-minute closes")
    while True:
        try:
            bot.step()
        except Exception as exc:  # keep the loop alive across venue hiccups
            print(f"[{datetime.now(timezone.utc).isoformat()}] cycle error: {exc}",
                  file=sys.stderr)
        if os.environ.get("ONCE", "") == "1":
            break
        time.sleep(bot.poll_sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
