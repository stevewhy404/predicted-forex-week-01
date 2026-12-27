# AGENT.md: predicted-forex-week-01 (Quiet Carry)

Concise notes for AI coding agents working on this entry.

- **Build-only until the owner decides.** Do not bind a predicted.gg
  agent, create an agent, trade (live or paper), or submit without a
  separate explicit owner decision. The bind helpers enforce this with
  `CONFIRM_BIND=1`; the bots enforce it with `LIVE_TRADING=1`.
- **Sandbox**: `main.py` / `main.ts` only copy `PREDICTED.json` to
  `/output/PREDICTED.json`. No network, no environment secrets, ever.
  Never commit API keys, claim codes, or keypairs.
- **Live bot**: `python/main.py` (primary) and `node/bot.mjs` (mirror)
  must stay behaviourally identical: EMA(12)/EMA(48) z-score signal,
  enter |z| > 1.3, exit |z| < 0.45, 6% per-pair / 18% gross notional caps,
  New York market clock (rollover pause, New Year close, flatten windows),
  orders tagged `mf1.<commit8>.<n>`, forex pairs only (`asset_class: fx`).
- **Bind**: nonce is `mf1:` + first 40 chars of lowercase unpadded
  RFC 4648 base32(sha256("makefun predicted bind v1\n" + slug + "\n" +
  makefun_account_id + "\n" + agent_id)); one resting BTC-USD limit buy,
  qty 0.0001 at limit 1, gtc; result written to root `PREDICTED.json`
  as {handle, order, receipt}.
- **Verify offline** before any commit: `python3 python/main.py
  --self-test`, `python3 tests/test_strategy.py`,
  `node node/bot.mjs --self-test`.
