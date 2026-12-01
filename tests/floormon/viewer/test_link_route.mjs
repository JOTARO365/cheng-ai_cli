/**
 * link-route.js: connection lines run along walls.
 * Run: node --test tests/floormon/viewer/test_link_route.mjs
 */
import test from "node:test";
import assert from "node:assert/strict";
import { wallEdges, routeThroughWalls } from "../../../floormon/viewer/link-route.js";

const cells = (x0, y0, x1, y1) => {
  const out = [];
  for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) out.push([x, y]);
  return out;
};
const SIZE = { width: 20, height: 12 };
const ROOM = [{ cells: cells(0, 0, 9, 7) }];

/** Every inner segment is horizontal or vertical; returns the length spent on walls. */
function onWalls(points, edges) {
  let along = 0;
  for (let i = 1; i < points.length; i++) {
    const [ax, ay] = points[i - 1];
    const [bx, by] = points[i];
    assert.ok(ax === bx || ay === by, `slanted segment ${points[i - 1]} → ${points[i]}`);
    if (ay === by && Number.isInteger(ay)) {
      for (let x = Math.floor(Math.min(ax, bx)); x < Math.max(ax, bx); x++) {
        if (edges.has(`${x},${ay},h`)) along += Math.min(x + 1, Math.max(ax, bx)) - Math.max(x, Math.min(ax, bx));
      }
    } else if (ax === bx && Number.isInteger(ax)) {
      for (let y = Math.floor(Math.min(ay, by)); y < Math.max(ay, by); y++) {
        if (edges.has(`${ax},${y},v`)) along += Math.min(y + 1, Math.max(ay, by)) - Math.max(y, Math.min(ay, by));
      }
    }
  }
  return along;
}

test("a room's walls are its boundary only", () => {
  const edges = wallEdges([{ cells: cells(0, 0, 1, 1) }]);
  assert.equal(edges.size, 8);
  assert.ok(edges.has("0,0,h") && edges.has("2,1,v"));
  assert.ok(!edges.has("1,0,v"));
});

test("rect rooms and free walls count too", () => {
  const edges = wallEdges([{ rect: [0, 0, 1, 0] }], [[4, 0, 4, 3], [4, 3, 6, 3]]);
  assert.ok(edges.has("0,1,h") && edges.has("2,0,v"));
  assert.ok(edges.has("4,2,v") && edges.has("5,3,h"));
});

test("the line drops to a wall, runs along it and drops to the device", () => {
  const edges = wallEdges(ROOM);
  const from = [1.5, 1.5];
  const to = [8.5, 6.5];
  const points = routeThroughWalls(edges, from, to, SIZE);
  assert.deepEqual(points[0], from);
  assert.deepEqual(points.at(-1), to);
  assert.ok(points.length >= 4, JSON.stringify(points));
  assert.ok(onWalls(points, edges) >= 8, JSON.stringify(points));   // most of the way is wall
});

test("two devices by the same wall use that wall", () => {
  const edges = wallEdges(ROOM);
  const points = routeThroughWalls(edges, [3.2, 0.5], [3.8, 0.5], SIZE);
  assert.deepEqual(points, [[3.2, 0.5], [3.2, 0], [3.8, 0], [3.8, 0.5]]);
});

test("neighbouring rooms are reached through the shared walls", () => {
  const edges = wallEdges([{ cells: cells(0, 0, 4, 4) }, { cells: cells(5, 0, 9, 4) }]);
  const points = routeThroughWalls(edges, [1.5, 3.5], [8.5, 3.5], SIZE);
  assert.ok(onWalls(points, edges) >= 6, JSON.stringify(points));
});

test("separate buildings are still joined", () => {
  const edges = wallEdges([{ cells: cells(0, 0, 2, 2) }, { cells: cells(10, 6, 12, 8) }]);
  const points = routeThroughWalls(edges, [1.5, 1.5], [11.5, 7.5], SIZE);
  assert.deepEqual(points[0], [1.5, 1.5]);
  assert.deepEqual(points.at(-1), [11.5, 7.5]);
  onWalls(points, edges);                     // still only straight runs
});

test("a floor without walls or size still gives a line", () => {
  const points = routeThroughWalls(new Set(), [1.5, 1.5], [4.5, 3.5], SIZE);
  assert.deepEqual(points[0], [1.5, 1.5]);
  assert.deepEqual(points.at(-1), [4.5, 3.5]);
  assert.deepEqual(routeThroughWalls(new Set(), [1, 1], [2, 2], { width: 0, height: 0 }), [[1, 1], [2, 2]]);
});

test("a large floor with many lines is quick", () => {
  const edges = wallEdges([{ cells: cells(0, 0, 95, 71) }]);
  const began = Date.now();
  for (let i = 0; i < 100; i++) routeThroughWalls(edges, [48.5, 36.5], [1.5 + (i % 90), 1.5], { width: 96, height: 72 });
  assert.ok(Date.now() - began < 4000, `${Date.now() - began} ms`);
});
