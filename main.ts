// Sandbox entrypoint for predicted-forex-week-01 (program/v1, Node 22).
// Copies PREDICTED.json from the repository root (/bot) to
// /output/PREDICTED.json, byte for byte. No network, no secrets: the live
// bot (python/main.py, or node/bot.mjs) runs on the entrant's own machine.

import { copyFileSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';

const BOT_DIR = process.env.MAKEFUN_BOT_DIR ?? '/bot';
const OUTPUT_DIR = process.env.MAKEFUN_OUTPUT_DIR ?? '/output';

mkdirSync(OUTPUT_DIR, { recursive: true });
try {
  copyFileSync(join(BOT_DIR, 'PREDICTED.json'), join(OUTPUT_DIR, 'PREDICTED.json'));
} catch (err) {
  console.error(`PREDICTED.json could not be copied from ${BOT_DIR}: ${(err as Error).message}`);
  process.exit(1);
}
