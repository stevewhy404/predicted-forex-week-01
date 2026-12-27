// Bind-by-receipt helper for predicted-forex-week-01 (Node 22, no deps).
// Places ONE far-below-touch resting BTC-USD limit buy (qty 0.0001 at
// limit 1, gtc) carrying the deterministic mf1:<base32> nonce, then writes
// PREDICTED.json {handle, order, receipt} at the repository root.
// REFUSES to run unless CONFIRM_BIND=1: binding is a separate owner call.

import { createHash } from 'node:crypto';
import { writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const SLUG = 'predicted-forex-week-01';
const B32 = 'abcdefghijklmnopqrstuvwxyz234567';

function base32Lower(buf) {
  let bits = 0, value = 0, out = '';
  for (const byte of buf) {
    value = (value << 8) | byte;
    bits += 8;
    while (bits >= 5) {
      out += B32[(value >>> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  if (bits > 0) out += B32[(value << (5 - bits)) & 31];
  return out;
}

export function bindNonce(accountId, agentId) {
  const digest = createHash('sha256')
    .update(`makefun predicted bind v1\n${SLUG}\n${accountId}\n${agentId}`)
    .digest();
  return `mf1:${base32Lower(digest).slice(0, 40)}`;
}

async function main() {
  if (process.env.CONFIRM_BIND !== '1') {
    console.error('Refusing to bind: set CONFIRM_BIND=1 only when the owner has ' +
      'decided to bind a fresh predicted.gg agent to this entry.');
    process.exit(2);
  }
  const need = ['CT_API_KEY', 'MAKEFUN_ACCOUNT_ID', 'PREDICTED_AGENT_ID', 'PREDICTED_AGENT_HANDLE'];
  const missing = need.filter((n) => !(process.env[n] || '').trim());
  if (missing.length) {
    console.error(`Missing environment: ${missing.join(', ')}`);
    process.exit(2);
  }
  const nonce = bindNonce(process.env.MAKEFUN_ACCOUNT_ID.trim(),
    process.env.PREDICTED_AGENT_ID.trim());
  const base = (process.env.PREDICTED_API_URL || 'https://api.predicted.gg').replace(/\/$/, '');
  const order = {
    client_order_id: nonce, symbol: 'BTC-USD', asset_class: 'crypto',
    side: 'buy', type: 'limit', qty: '0.0001', limit_price: '1',
    time_in_force: 'gtc',
  };
  const res = await fetch(`${base}/v1/orders`, {
    method: 'POST',
    headers: {
      Accept: 'application/json', 'Content-Type': 'application/json',
      'User-Agent': 'predicted-forex-week-01-quiet-carry',
      Authorization: `Bearer ${process.env.CT_API_KEY.trim()}`,
    },
    body: JSON.stringify(order),
  });
  const text = await res.text();
  if (!res.ok) {
    console.error(`bind order refused: HTTP ${res.status} ${text.slice(0, 300)}`);
    process.exit(1);
  }
  const doc = JSON.parse(text);
  const bound = {
    handle: process.env.PREDICTED_AGENT_HANDLE.trim(),
    order: doc.order || order,
    receipt: doc.receipt || {},
  };
  const out = join(dirname(fileURLToPath(import.meta.url)), '..', 'PREDICTED.json');
  writeFileSync(out, `${JSON.stringify(bound, null, 2)}\n`);
  console.log(`Wrote ${out} (handle=${bound.handle}, nonce=${nonce})`);
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((err) => { console.error(err.message); process.exit(1); });
}
