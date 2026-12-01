/**
 * tests/floormon/viewer/test_floor_trace.mjs
 * ------------------------------------------
 * The line tracer (floor-trace.js) on small synthetic drawings.
 *
 * Run:
 *   node --test tests/floormon/viewer/test_floor_trace.mjs
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join, dirname } from "node:path";
import vm from "node:vm";

const VIEWER = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "floormon", "viewer");
const ctx = {};
vm.runInNewContext(readFileSync(join(VIEWER, "floor-trace.js"), "utf8"), ctx);
vm.runInNewContext(readFileSync(join(VIEWER, "floor-tools.js"), "utf8"), ctx);

const plain = (value) => JSON.parse(JSON.stringify(value));
const W = 1200;
const H = 900;

/** A white picture with helpers to draw black lines on it. */
function paper(width = W, height = H) {
  const data = new Uint8ClampedArray(width * height * 4).fill(255);
  const fill = (x0, y0, x1, y1, v = 0) => {
    for (let y = y0; y <= y1; y++) {
      for (let x = x0; x <= x1; x++) data.set([v, v, v, 255], (y * width + x) * 4);
    }
  };
  const box = (x0, y0, x1, y1) => {
    fill(x0, y0, x1, y0 + 2);
    fill(x0, y1 - 2, x1, y1);
    fill(x0, y0, x0 + 2, y1);
    fill(x1 - 2, y0, x1, y1);
  };
  return { width, height, data, fill, box };
}

const trace = (img, options) => plain(ctx.FloorTrace.trace(img, options));

/** Cells per room name, applied with the editor's own tools. */
function rooms(result) {
  const plan = ctx.FloorTools.newPlan("t");
  plan.width = result.width;
  plan.height = result.height;
  for (const op of result.ops) assert.ok(ctx.FloorTools.applyAi(plan, op).ok, JSON.stringify(op));
  return plan.rooms;
}

/** Cell of a picture point, and whether room r holds it. */
const has = (result, room, x, y, width = W, height = H) =>
  room.cells.has(Math.floor(x * result.width / width) + "," + Math.floor(y * result.height / height));

function twoRooms() {
  const img = paper();
  img.box(100, 100, 600, 700);
  img.box(598, 100, 1100, 400);
  return img;
}

test("two rooms, top-left first, placed where they are drawn", () => {
  const result = trace(twoRooms());
  assert.equal(result.rooms, 2);
  assert.deepEqual([result.width, result.height], [96, 72]);
  const [a, b] = rooms(result);
  assert.ok(has(result, a, 350, 400) && !has(result, b, 350, 400));
  assert.ok(has(result, b, 850, 250) && !has(result, a, 850, 250));
  assert.ok(!has(result, a, 850, 600) && !has(result, b, 850, 600));
});

test("the same picture always gives the same drawing", () => {
  const first = JSON.stringify(trace(twoRooms()));
  for (let i = 0; i < 4; i++) assert.equal(JSON.stringify(trace(twoRooms())), first);
});

test("a small copy of the picture is read like the large one", () => {
  const small = paper(600, 450);
  small.box(50, 50, 300, 350);
  small.box(299, 50, 550, 200);
  assert.equal(trace(small).rooms, 2);
});

test("a dotted line still separates two rooms", () => {
  const img = paper();
  img.box(100, 100, 1100, 700);
  for (let y = 102; y < 700; y += 4) img.fill(600, y, 602, y + 1);
  assert.equal(trace(img).rooms, 2);
});

test("stair lines belong to the room around them", () => {
  const img = paper();
  img.box(100, 100, 1100, 700);
  for (let y = 300; y <= 450; y += 7) img.fill(102, y, 260, y + 2);
  img.fill(260, 300, 262, 450);
  const result = trace(img);
  assert.equal(result.rooms, 1);
  assert.ok(has(result, rooms(result)[0], 180, 375), "stair area is floor");
});

test("ground between an outer boundary and the rooms is skipped unless asked for", () => {
  const draw = () => {
    const img = paper();
    img.box(30, 30, 1170, 870);
    img.box(200, 200, 500, 500);
    img.box(700, 300, 1000, 700);
    return img;
  };
  assert.equal(trace(draw()).rooms, 2);
  const all = trace(draw(), { skipSurround: false });
  assert.equal(all.rooms, 3);
});

test("a single room filling the drawing is kept", () => {
  const img = paper();
  img.box(30, 30, 1170, 870);
  assert.equal(trace(img).rooms, 1);
});

test("room names come from the caller", () => {
  const result = trace(twoRooms(), { roomName: (n) => "ห้อง " + n });
  assert.deepEqual([...new Set(result.ops.map((o) => o.name))], ["ห้อง 1", "ห้อง 2"]);
});

test("nothing closed → error", () => {
  assert.throws(() => ctx.FloorTrace.trace(paper()), /no_rooms/);
  assert.throws(() => ctx.FloorTrace.trace(paper(8, 8)), /no_rooms/);
});
