"""Offline tests for Quiet Carry. Run: python3 tests/test_strategy.py
(or under pytest). No network, no orders, synthetic prices only."""

from datetime import datetime, timezone
import math
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))
import main as bot  # noqa: E402


def test_trend_signal_direction():
    rising = [1.10 * 1.0004 ** i for i in range(90)]
    falling = [1.10 * 0.9996 ** i for i in range(90)]
    assert bot.signal_z(rising) > bot.Z_ENTER
    assert bot.signal_z(falling) < -bot.Z_ENTER
    assert bot.decide(bot.signal_z(rising), 0) == 1
    assert bot.decide(bot.signal_z(falling), 0) == -1


def test_warmup_and_deadband():
    assert bot.signal_z([1.1] * 30) is None          # not enough samples
    assert bot.decide(None, -1) == -1                # hold while warming up
    assert bot.decide(0.2, 1) == 0                   # inside exit band: flat
    assert bot.decide(0.9, 1) == 1                   # hysteresis: keep long
    assert bot.decide(0.9, 0) == 0                   # ...but do not enter late
    assert bot.target_frac(0.1, 0.0005) == 0.0


def test_sizing_caps():
    for z in (1.4, 2.0, 5.0, -3.0):
        for vol in (0.0001, 0.0009, 0.005):
            frac = bot.target_frac(z, vol)
            assert abs(frac) <= bot.MAX_PAIR_FRAC + 1e-12
            assert (frac > 0) == (z > 0)
    # Higher volatility must not increase size.
    assert abs(bot.target_frac(2.0, 0.004)) < abs(bot.target_frac(2.0, 0.0004))


def test_noise_rarely_enters():
    rng = random.Random(20261228)
    entries = 0
    trials = 400
    for _ in range(trials):
        price, closes = 1.10, []
        for _ in range(90):
            price *= math.exp(rng.gauss(0, 0.0006))
            closes.append(price)
        z = bot.signal_z(closes)
        if z is not None and abs(z) > bot.Z_ENTER:
            entries += 1
    # A pure random walk should trip the entry band only occasionally.
    assert entries / trials < 0.35, entries


def test_unit_values_and_qty():
    assert bot.unit_value_usd("EUR-USD.KRAKEN", 1.1) == 1.1
    assert bot.unit_value_usd("USD-CAD.KRAKEN", 1.36) == 1.0
    assert bot.unit_value_usd("USD-JPY.MASSIVE_FX", 155.0) == 1.0
    assert bot.unit_value_usd("EUR-JPY.MASSIVE_FX", 160.0) is None
    assert bot.floor_qty(123.456) == "123.45"
    assert bot.floor_qty(0.001) == "0.00"


def test_ohlc_backfill_parsing():
    doc = {"result": {"EUR/USD": [
        [1700000000, "1.08", "1.09", "1.07", "1.085", "1.084", "10", 5],
        [1700000300, "1.085", "1.09", "1.08", "1.088", "1.087", "9", 4],
        ["bad", "row"],
    ], "last": 1700000300}}
    assert bot.parse_kraken_ohlc(doc, "EUR/USD") == [1.085, 1.088]
    assert bot.parse_kraken_ohlc({}, "EUR/USD") == []


def test_z_is_unit_variance_on_noise():
    rng = random.Random(99)
    zs = []
    for _ in range(600):
        price, closes = 1.10, []
        for _ in range(90):
            price *= math.exp(rng.gauss(0, 0.0006))
            closes.append(price)
        z = bot.signal_z(closes)
        if z is not None:
            zs.append(z)
    mean = sum(zs) / len(zs)
    sd = math.sqrt(sum((z - mean) ** 2 for z in zs) / len(zs))
    assert 0.8 < sd < 1.25, sd


def test_market_clock():
    utc = timezone.utc
    assert bot.market_state(datetime(2027, 1, 1, 15, 0, tzinfo=utc)) == "closed"
    assert bot.market_state(datetime(2026, 12, 29, 21, 58, tzinfo=utc)) == "pause"
    assert bot.market_state(datetime(2026, 12, 31, 21, 45, tzinfo=utc)) == "flatten"
    assert bot.market_state(datetime(2027, 1, 4, 21, 45, tzinfo=utc)) == "flatten"
    assert bot.market_state(datetime(2027, 1, 4, 22, 30, tzinfo=utc)) == "closed"
    assert bot.market_state(datetime(2026, 12, 29, 15, 0, tzinfo=utc)) == "open"
    # Sunday Jan 3 evening NY: market reopens for Monday's trading day.
    assert bot.market_state(datetime(2027, 1, 3, 23, 0, tzinfo=utc)) == "open"


if __name__ == "__main__":
    for name, fn in sorted(dict(globals()).items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
    print("all offline tests pass")
