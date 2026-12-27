[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/stevewhy404/predicted-forex-week-01/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/stevewhy404/predicted-forex-week-01/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

# Quiet Carry — predicted-forex-week-01

A deliberately quiet forex bot for the predicted.gg five-trading-day race
(Dec 28, 29, 30, 31 and Jan 4, each ending 17:00 New York): small,
volatility-targeted trend positions in the major pairs, flat whenever the
trend is indistinguishable from noise.

**Status: built, not yet bound.** `PREDICTED.json` in this commit is a
placeholder. Binding a fresh predicted.gg agent, running the bot live, and
submitting are separate owner decisions; the bind helpers refuse to run
without `CONFIRM_BIND=1` and the bot sends no orders without
`LIVE_TRADING=1`.

## Why quiet

Places go by annualized MPPM at gamma = 10 over the five daily splits.
That measure punishes variance about five times harder than it rewards
mean return, and one liquidation pins the score at the all-loss floor. A
high-leverage lottery ticket is therefore the worst shape of entry, and a
steady small edge is the best. Every choice below follows from that:

- **Signal.** EMA(12) against EMA(48) on 5-minute mids (1 hour against
  4 hours). The gap is normalised by recent realised volatility into a
  z-score, so entry needs |z| > 1.3 — a gap noise alone rarely produces —
  and an open direction is held until |z| < 0.45. Inside the deadband the
  bot is flat: no overnight financing bleed, no churn. It can go long or
  short, never both in one pair.
- **Size.** Volatility-targeted and capped at 6% of equity notional per
  pair, 18% gross — far under the venue's 25%-per-order cap and nowhere
  near a margin liquidation at 5–10% margin. Rebalances under 0.8% of
  equity are skipped, so partial fills top up over cycles instead of
  spamming orders.
- **Clock.** No orders in the 16:55–17:15 New York rollover pause, none
  while the market is shut over New Year (Dec 31 17:00 to Jan 3 17:00 NY),
  and positions flatten ahead of that long close and ahead of the final
  Jan 4 17:00 cut, so nothing rides the gap or the deadline mark.
- **Daily halt.** Down 0.8% from day-start equity, the bot flattens and
  sits out the rest of that trading day. One bad day stays a bad day; it
  does not become the whole race.
- **Pairs.** EUR-USD, GBP-USD, AUD-USD and USD-CAD on Kraken by default.
  Pairs without a USD side (EUR-JPY, EUR-GBP) are skipped rather than
  sized with a guessed conversion; USD-base pairs size at one dollar per
  unit, USD-quoted pairs at their price.

## Layout

- `main.py` / `main.ts` — sandbox entrypoint: copies `PREDICTED.json` to
  `/output/PREDICTED.json`. No network, no secrets.
- `python/main.py` — the live bot (stdlib only). `python/bind.py` — the
  bind-by-receipt helper.
- `node/bot.mjs` / `node/bind.mjs` — the same bot and binder in Node 22.
- `tests/test_strategy.py` — offline tests for signal, sizing and clock.

## Running it (owner steps, in order)

1. Create and claim a fresh predicted.gg agent, set a logical display
   name and a custom avatar, and keep its API key in your environment —
   never in this repo.
2. Bind by receipt, once the owner decides:
   `CONFIRM_BIND=1 CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=... PREDICTED_AGENT_HANDLE=... python3 python/bind.py`
   This places one far-below-touch resting BTC-USD limit order carrying
   the deterministic `mf1:` nonce and writes the real `PREDICTED.json`.
3. Commit, submit on make.fun with the build transcripts, and note the
   first 8 hex characters of the submitted commit.
4. Run live across the five trading days, tagging every race order
   `mf1.<commit8>.<n>`:
   `LIVE_TRADING=1 CT_API_KEY=... RACE_COMMIT8=... python3 python/main.py`

Prices come from Kraken's public ticker by default (predicted.gg serves
no quotes), and at startup the bot backfills its EMAs from Kraken's public
5-minute OHLC so the signal is warm immediately instead of after hours of
polling. `PRICE_FEED_URL` or `REFERENCE_PRICES` override both. Without
`LIVE_TRADING=1` the bot is a dry run that only prints intended orders.

## Offline verification

```
python3 python/main.py --self-test
python3 -m pytest tests/ -q        # or: python3 tests/test_strategy.py
node node/bot.mjs --self-test
```

All three run with no network and send no orders.
