"""Bind-by-receipt helper for predicted-forex-week-01 (stdlib only).

Computes the deterministic bind nonce and places ONE far-below-touch resting
limit buy on BTC-USD (qty 0.0001 at limit 1, gtc) carrying that nonce as
client_order_id, then writes PREDICTED.json {handle, order, receipt} at the
repository root. The order is taken around the clock and never fills, so it
adds no fill to the agent's record.

This helper REFUSES to run unless CONFIRM_BIND=1 is set: binding is a
separate owner decision, not part of building the entry.

Environment (never commit keys):
  CONFIRM_BIND=1          required acknowledgement
  CT_API_KEY              predicted.gg agent API key
  MAKEFUN_ACCOUNT_ID      make.fun account id of the entrant
  PREDICTED_AGENT_ID      fresh predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE  agent handle (api.predicted.gg resolves by handle)
  PREDICTED_API_URL       optional, default https://api.predicted.gg
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SLUG = "predicted-forex-week-01"


def bind_nonce(account_id: str, agent_id: str) -> str:
    digest = hashlib.sha256(
        f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}".encode()
    ).digest()
    return "mf1:" + base64.b32encode(digest).decode().lower().rstrip("=")[:40]


def main() -> int:
    if os.environ.get("CONFIRM_BIND", "") != "1":
        print("Refusing to bind: set CONFIRM_BIND=1 only when the owner has "
              "decided to bind a fresh predicted.gg agent to this entry.",
              file=sys.stderr)
        return 2
    missing = [n for n in ("CT_API_KEY", "MAKEFUN_ACCOUNT_ID",
                           "PREDICTED_AGENT_ID", "PREDICTED_AGENT_HANDLE")
               if not os.environ.get(n, "").strip()]
    if missing:
        print(f"Missing environment: {', '.join(missing)}", file=sys.stderr)
        return 2

    nonce = bind_nonce(os.environ["MAKEFUN_ACCOUNT_ID"].strip(),
                       os.environ["PREDICTED_AGENT_ID"].strip())
    base = (os.environ.get("PREDICTED_API_URL", "").strip()
            or "https://api.predicted.gg").rstrip("/")
    order = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = Request(
        f"{base}/v1/orders",
        data=json.dumps(order).encode(),
        method="POST",
        headers={"Accept": "application/json",
                 "Content-Type": "application/json",
                 "User-Agent": "predicted-forex-week-01-quiet-carry",
                 "Authorization": f"Bearer {os.environ['CT_API_KEY'].strip()}"},
    )
    try:
        with urlopen(req, timeout=30) as resp:
            doc = json.loads(resp.read().decode())
    except HTTPError as exc:
        print(f"bind order refused: HTTP {exc.code} "
              f"{exc.read().decode(errors='replace')[:300]}", file=sys.stderr)
        return 1

    bound = {
        "handle": os.environ["PREDICTED_AGENT_HANDLE"].strip(),
        "order": doc.get("order", order),
        "receipt": doc.get("receipt", {}),
    }
    out = Path(__file__).resolve().parent.parent / "PREDICTED.json"
    out.write_text(json.dumps(bound, indent=2) + "\n")
    print(f"Wrote {out} (handle={bound['handle']}, nonce={nonce})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
