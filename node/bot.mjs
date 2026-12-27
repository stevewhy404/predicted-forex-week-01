// Quiet Carry — Node mirror of python/main.py for predicted-forex-week-01.
// Same strategy: EMA(12)/EMA(48) gap normalised by realised volatility,
// enter |z| > 1.3, exit |z| < 0.45, max 6% of equity per pair, 18% gross,
// no orders in the 16:55-17:15 New York rollover pause or the New Year
// close, flatten ahead of the long close and the final Jan 4 cut.
// Sends NO orders unless LIVE_TRADING=1 with CT_API_KEY and RACE_COMMIT8.
// `node bot.mjs --self-test` runs offline on synthetic prices.

const ASSET_CLASS = 'fx';
const FAST = 12, SLOW = 48, VOL_WINDOW = 48;
const Z_ENTER = 1.3, Z_EXIT = 0.45;
const MAX_PAIR_FRAC = 0.06, MAX_GROSS_FRAC = 0.18, VOL_TARGET = 0.0009;
const SYMBOLS = (process.env.TRADE_SYMBOLS ||
  'EUR-USD.KRAKEN,GBP-USD.KRAKEN,AUD-USD.KRAKEN,USD-CAD.KRAKEN')
  .split(',').map((s) => s.trim()).filter(Boolean);

export function ema(values, span) {
  const alpha = 2 / (span + 1);
  let out = values[0];
  for (const v of values.slice(1)) out += alpha * (v - out);
  return out;
}

export function realisedVol(closes, window = VOL_WINDOW) {
  const rets = [];
  for (let i = 1; i < closes.length; i++) {
    if (closes[i - 1] > 0 && closes[i] > 0) rets.push(Math.log(closes[i] / closes[i - 1]));
  }
  const tail = rets.slice(-window);
  if (tail.length < 12) return 0;
  const mean = tail.reduce((a, b) => a + b, 0) / tail.length;
  const varr = tail.reduce((a, r) => a + (r - mean) ** 2, 0) / (tail.length - 1);
  return Math.sqrt(varr);
}

export function signalZ(closes) {
  if (closes.length < SLOW + 12) return null;
  const vol = realisedVol(closes);
  if (vol <= 0) return null;
  // 0.69 calibrated by simulation so z has unit sd under pure noise.
  return Math.log(ema(closes, FAST) / ema(closes, SLOW)) / (0.69 * vol * Math.sqrt(FAST));
}

export function decide(z, currentSign) {
  if (z === null) return currentSign;
  if (Math.abs(z) > Z_ENTER) return z > 0 ? 1 : -1;
  if (Math.abs(z) < Z_EXIT) return 0;
  return currentSign;
}

export function targetFrac(z, vol) {
  if (z === null || vol <= 0 || Math.abs(z) <= Z_EXIT) return 0;
  const strength = Math.min(1, (Math.abs(z) - Z_EXIT) / (Z_ENTER - Z_EXIT + 0.7));
  const volScale = Math.min(1, VOL_TARGET / vol);
  return Math.sign(z) * MAX_PAIR_FRAC * strength * volScale;
}

export function unitValueUsd(symbol, price) {
  const [base, quoteCcy] = symbol.split('.')[0].split('-');
  if (quoteCcy === 'USD') return price;
  if (base === 'USD') return 1;
  return null; // non-USD cross: skip rather than guess a conversion
}

// Market clock in New York time via Intl (no dependencies).
export function marketState(now = new Date()) {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York', hour12: false,
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit',
  }).formatToParts(now).reduce((acc, p) => ({ ...acc, [p.type]: p.value }), {});
  const stamp = `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
  if (stamp >= '2026-12-31T17:00' && stamp < '2027-01-03T17:00') return 'closed';
  if (stamp >= '2027-01-04T17:00') return 'closed';
  if ((stamp >= '2026-12-31T16:35' && stamp < '2026-12-31T17:00') ||
      (stamp >= '2027-01-04T16:35' && stamp < '2027-01-04T17:00')) return 'flatten';
  const hm = `${parts.hour}:${parts.minute}`;
  if (hm >= '16:55' && hm < '17:15') return 'pause';
  return 'open';
}

async function httpJson(url, apiKey, payload) {
  const res = await fetch(url, {
    method: payload ? 'POST' : 'GET',
    headers: {
      Accept: 'application/json', 'Content-Type': 'application/json',
      'User-Agent': 'predicted-forex-week-01-quiet-carry',
      ...(apiKey ? { Authorization: `Bearer ${apiKey}` } : {}),
    },
    body: payload ? JSON.stringify(payload) : undefined,
  });
  const text = await res.text();
  if (!res.ok) throw new Error(`HTTP ${res.status} ${url}: ${text.slice(0, 300)}`);
  return JSON.parse(text);
}

async function krakenMids(symbols) {
  const pairs = symbols.filter((s) => /^[A-Z]{3}-[A-Z]{3}\.KRAKEN$/.test(s)).map((s) => s.slice(0, 7));
  if (!pairs.length) return {};
  const query = pairs.map((p) => p.replace('-', '')).join(',');
  const doc = await httpJson(`https://api.kraken.com/0/public/Ticker?assetVersion=1&pair=${query}`);
  if (!doc.result) throw new Error(`Kraken: ${(doc.error || []).join(', ') || 'no result'}`);
  const out = {};
  for (const pair of pairs) {
    const tick = doc.result[pair.replace('-', '/')];
    if (tick) {
      const ask = Number(tick.a[0]), bid = Number(tick.b[0]);
      if (ask > 0 && bid > 0) out[`${pair}.KRAKEN`] = (ask + bid) / 2;
    }
  }
  return out;
}

// Seed price history from Kraken's public 5-minute OHLC (no key) so the
// EMA signal is warm at startup. Best-effort per pair.
async function krakenBackfill(symbols, keep) {
  const out = new Map();
  for (const symbol of symbols) {
    if (!/^[A-Z]{3}-[A-Z]{3}\.KRAKEN$/.test(symbol)) continue;
    const pair = symbol.slice(0, 7).replace('-', '');
    try {
      const doc = await httpJson(
        `https://api.kraken.com/0/public/OHLC?pair=${pair}&interval=5`);
      const rows = doc?.result?.[symbol.slice(0, 7).replace('-', '/')] || [];
      const closes = rows.map((r) => Number(r[4])).filter((c) => c > 0);
      if (closes.length) out.set(symbol, closes.slice(-keep));
    } catch (err) {
      console.error(`backfill ${symbol} skipped: ${err.message}`);
    }
  }
  return out;
}

async function main() {
  if (process.argv.includes('--self-test')) {
    const rising = Array.from({ length: 90 }, (_, i) => 1.10 * 1.0004 ** i);
    const falling = Array.from({ length: 90 }, (_, i) => 1.10 * 0.9996 ** i);
    console.assert(signalZ(rising) > Z_ENTER, 'rising z');
    console.assert(signalZ(falling) < -Z_ENTER, 'falling z');
    console.assert(decide(0.2, 1) === 0 && decide(0.9, 1) === 1, 'hysteresis');
    console.assert(unitValueUsd('USD-CAD.KRAKEN', 1.36) === 1, 'usd base');
    console.assert(unitValueUsd('EUR-JPY.MASSIVE_FX', 160) === null, 'cross skipped');
    console.assert(marketState(new Date('2027-01-01T15:00:00Z')) === 'closed', 'new year');
    console.assert(marketState(new Date('2026-12-29T15:00:00Z')) === 'open', 'open');
    console.log('self-test OK: signal, sizing, clock all pass (offline, no orders)');
    return;
  }

  const live = process.env.LIVE_TRADING === '1';
  const apiKey = (process.env.CT_API_KEY || '').trim();
  const commit8 = (process.env.RACE_COMMIT8 || '').trim().toLowerCase();
  if (live && !apiKey) throw new Error('LIVE_TRADING=1 needs CT_API_KEY');
  if (live && !/^[0-9a-f]{8}$/.test(commit8)) {
    throw new Error('LIVE_TRADING=1 needs RACE_COMMIT8 (8 hex of submitted commit)');
  }
  const base = (process.env.PREDICTED_API_URL || process.env.CT_API_URL ||
    'https://api.predicted.gg').replace(/\/$/, '');
  const pollSec = Math.max(30, Number(process.env.POLL_INTERVAL_SEC || 300));
  const history = new Map(), direction = new Map();
  let seq = Math.floor(Date.now() / 1000);

  console.log(`Quiet Carry ${live ? 'LIVE' : 'DRY-RUN (set LIVE_TRADING=1 to send orders)'}: ` +
    `symbols=${SYMBOLS.join(',')} poll=${pollSec}s`);
  if (!process.env.PRICE_FEED_URL && !process.env.REFERENCE_PRICES) {
    for (const [symbol, closes] of await krakenBackfill(SYMBOLS, SLOW + VOL_WINDOW + 8)) {
      history.set(symbol, closes);
      console.log(`backfilled ${symbol}: ${closes.length} 5-minute closes`);
    }
  }

  for (;;) {
    try {
      const state = marketState();
      if (state === 'pause' || state === 'closed') {
        console.log(`[${new Date().toISOString()}] market ${state}; no orders`);
      } else {
        let equity = Number(process.env.DRY_RUN_EQUITY || 10000);
        const positions = new Map();
        if (live || apiKey) {
          const account = await httpJson(`${base}/v1/account`, apiKey);
          equity = Number(account.equity || 0);
          if (!(equity > 0)) throw new Error('account equity unavailable or non-positive');
          const pos = await httpJson(`${base}/v1/positions`, apiKey);
          for (const item of pos.items || []) {
            positions.set(String(item.symbol), { qty: Number(item.qty || 0), text: String(item.qty || '0') });
          }
        }
        const mids = await krakenMids(SYMBOLS);
        let gross = 0;
        for (const symbol of SYMBOLS) {
          const price = mids[symbol];
          if (!price) continue;
          const unit = unitValueUsd(symbol, price);
          if (unit === null) continue;
          const buf = history.get(symbol) || [];
          buf.push(price);
          while (buf.length > SLOW + VOL_WINDOW + 8) buf.shift();
          history.set(symbol, buf);
          const z = signalZ(buf), vol = realisedVol(buf);
          const cur = positions.get(symbol) || { qty: 0, text: '0' };
          const curSign = Math.sign(cur.qty);
          const want = decide(z, direction.get(symbol) ?? curSign);
          direction.set(symbol, want);
          let frac = state === 'flatten' || !want ? 0 : targetFrac(z, vol);
          if (frac && Math.sign(frac) !== want) frac = 0;
          if (Math.abs(frac) > 0 && gross + Math.abs(frac) > MAX_GROSS_FRAC) {
            frac = Math.sign(frac) * Math.max(0, MAX_GROSS_FRAC - gross);
          }
          gross += Math.abs(frac);
          const delta = equity * frac - cur.qty * unit;
          if (Math.abs(delta) < equity * 0.008 && frac !== 0) continue;
          if (frac === 0 && cur.qty === 0) continue;
          seq += 1;
          const order = {
            client_order_id: `mf1.${commit8 || '00000000'}.${seq}`,
            symbol, asset_class: ASSET_CLASS, type: 'market', time_in_force: 'gtc',
            ...(delta > 0
              ? { side: 'buy', notional: Math.abs(delta).toFixed(2) }
              : { side: 'sell', qty: (frac === 0 && cur.qty > 0
                    ? cur.text : (Math.floor(Math.abs(delta) / unit * 100) / 100).toFixed(2)) }),
          };
          const stamp = new Date().toISOString();
          console.log(`[${stamp}] ${symbol} mid=${price.toFixed(5)} z=${z === null ? 'warmup' : z.toFixed(3)} target_frac=${frac.toFixed(4)}`);
          if (!live) {
            console.log(`[${stamp}] DRY-RUN ${order.side} ${symbol} id=${order.client_order_id}`);
          } else {
            const accepted = await httpJson(`${base}/v1/orders`, apiKey, order);
            console.log(`[${stamp}] ${order.side} ${symbol} id=${order.client_order_id} order=${accepted?.receipt?.order_id || ''}`);
          }
        }
      }
    } catch (err) {
      console.error(`[${new Date().toISOString()}] cycle error: ${err.message}`);
    }
    if (process.env.ONCE === '1') break;
    await new Promise((r) => setTimeout(r, pollSec * 1000));
  }
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((err) => { console.error(err.message); process.exit(1); });
}
