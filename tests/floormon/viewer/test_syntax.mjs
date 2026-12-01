/**
 * tests/floormon/viewer/test_syntax.mjs
 * -------------------------------------
 * Every script under floormon/viewer/ must parse.
 *
 * WHY: app-main.js shipped with a syntax error while all other tests passed —
 * no test loaded that file, so the app's cards silently stopped working.
 *
 * Set FM_VIEWER_DIR to check another copy of the viewer (used to prove the
 * test fails on a broken file).
 *
 * Run:
 *   node --test tests/floormon/viewer/test_syntax.mjs
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { copyFileSync, mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";
import { join, dirname } from "node:path";

const __dirname = dirname(fileURLToPath(import.meta.url));
const VIEWER_DIR = process.env.FM_VIEWER_DIR
  || join(__dirname, "..", "..", "..", "floormon", "viewer");

for (const name of readdirSync(VIEWER_DIR).filter(f => f.endsWith(".js"))) {
  test(`${name} parses`, () => {
    const src = readFileSync(join(VIEWER_DIR, name), "utf8");
    // `node --check` picks the parse goal from the extension: .mjs = ES module,
    // .cjs = classic script (how the browser loads files without import/export).
    const ext = /^(import|export)\s/m.test(src) ? ".mjs" : ".cjs";
    const dir = mkdtempSync(join(tmpdir(), "fm-syntax-"));
    try {
      const copy = join(dir, name.replace(/\.js$/, ext));
      copyFileSync(join(VIEWER_DIR, name), copy);
      const run = spawnSync(process.execPath, ["--check", copy], { encoding: "utf8" });
      assert.equal(run.status, 0, run.stderr);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
}
