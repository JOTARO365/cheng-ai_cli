/**
 * link-route.js — route a connection line through the walls of a floor plan.
 *
 * A line leaves a device straight to the nearest wall, runs along walls (like a
 * cable in a duct) and drops straight to the other device.  Where walls do not
 * touch each other it may cross open floor, at a much higher cost.
 *
 * Coordinates are grid units: wall corners sit on integers.  Pure functions, no
 * DOM; covered by tests/floormon/viewer/test_link_route.mjs.
 */

const ALONG_WALL = 1;     // cost per unit along a wall
const DROP = 3;           // cost per unit between a device and its wall
const OPEN = 12;          // cost per unit across open floor

const edgeKey = (x, y, dir) => `${x},${y},${dir}`;   // dir "h": to (x+1,y); "v": to (x,y+1)

/**
 * The set of unit wall edges.
 * @param {Iterable<{cells?: Array, rect?: Array}>} rooms
 * @param {Array<[number,number,number,number]>} freeWalls  lines between grid corners
 */
export function wallEdges(rooms, freeWalls = []) {
  const edges = new Set();
  const list = Array.from(rooms);
  const owner = new Map();
  list.forEach((room, i) => (room.cells || []).forEach(([x, y]) => owner.set(`${x},${y}`, i)));
  list.forEach((room, i) => {
    if (Array.isArray(room.cells)) {
      for (const [x, y] of room.cells) {
        if (owner.get(`${x},${y - 1}`) !== i) edges.add(edgeKey(x, y, "h"));
        if (owner.get(`${x},${y + 1}`) !== i) edges.add(edgeKey(x, y + 1, "h"));
        if (owner.get(`${x - 1},${y}`) !== i) edges.add(edgeKey(x, y, "v"));
        if (owner.get(`${x + 1},${y}`) !== i) edges.add(edgeKey(x + 1, y, "v"));
      }
    } else if (Array.isArray(room.rect)) {
      const [x0, y0, x1, y1] = room.rect;               // inclusive cells
      for (let x = x0; x <= x1; x++) { edges.add(edgeKey(x, y0, "h")); edges.add(edgeKey(x, y1 + 1, "h")); }
      for (let y = y0; y <= y1; y++) { edges.add(edgeKey(x0, y, "v")); edges.add(edgeKey(x1 + 1, y, "v")); }
    }
  });
  for (const [x0, y0, x1, y1] of freeWalls) {
    if (y0 === y1) for (let x = Math.min(x0, x1); x < Math.max(x0, x1); x++) edges.add(edgeKey(x, y0, "h"));
    else if (x0 === x1) for (let y = Math.min(y0, y1); y < Math.max(y0, y1); y++) edges.add(edgeKey(x0, y, "v"));
  }
  return edges;
}

/** Ways on from a point to the wall lattice: straight to a wall, then to its corners. */
function _exits([px, py], edges, width, height) {
  const exits = [];
  const cellX = Math.min(Math.floor(px), width - 1);
  const cellY = Math.min(Math.floor(py), height - 1);
  const add = (tap, edge, corners) => {
    const drop = (Math.abs(tap[0] - px) + Math.abs(tap[1] - py)) * DROP;
    for (const c of corners) {
      const along = (Math.abs(c[0] - tap[0]) + Math.abs(c[1] - tap[1])) * ALONG_WALL;
      exits.push({ corner: c, tap, edge, cost: drop + along, drop });
    }
  };
  for (const step of [-1, 1]) {
    for (let y = step < 0 ? Math.floor(py) : Math.ceil(py); y >= 0 && y <= height; y += step) {
      const key = edgeKey(cellX, y, "h");
      if (edges.has(key)) { add([px, y], key, [[cellX, y], [cellX + 1, y]]); break; }
    }
    for (let x = step < 0 ? Math.floor(px) : Math.ceil(px); x >= 0 && x <= width; x += step) {
      const key = edgeKey(x, cellY, "v");
      if (edges.has(key)) { add([x, py], key, [[x, cellY], [x, cellY + 1]]); break; }
    }
  }
  if (!exits.length) {                                   // no wall in sight
    for (const c of [[cellX, cellY], [cellX + 1, cellY], [cellX, cellY + 1], [cellX + 1, cellY + 1]]) {
      const far = (Math.abs(c[0] - px) + Math.abs(c[1] - py)) * OPEN;
      exits.push({ corner: c, tap: null, edge: "", cost: far, drop: far });
    }
  }
  return exits;
}

/** Tiny binary heap of [cost, node]. */
function _push(heap, item) {
  heap.push(item);
  let i = heap.length - 1;
  while (i > 0) {
    const up = (i - 1) >> 1;
    if (heap[up][0] <= item[0]) break;
    heap[i] = heap[up];
    i = up;
  }
  heap[i] = item;
}
function _pop(heap) {
  const top = heap[0];
  const last = heap.pop();
  if (heap.length) {
    let i = 0;
    for (;;) {
      let child = 2 * i + 1;
      if (child >= heap.length) break;
      if (child + 1 < heap.length && heap[child + 1][0] < heap[child][0]) child++;
      if (heap[child][0] >= last[0]) break;
      heap[i] = heap[child];
      i = child;
    }
    heap[i] = last;
  }
  return top;
}

/** Drop repeated points and the middle of straight runs. */
function _simplify(points) {
  const out = [];
  for (const p of points) {
    const a = out[out.length - 2];
    const b = out[out.length - 1];
    if (b && b[0] === p[0] && b[1] === p[1]) continue;
    if (a && ((a[0] === b[0] && b[0] === p[0] && (b[1] - a[1]) * (p[1] - b[1]) > 0)
      || (a[1] === b[1] && b[1] === p[1] && (b[0] - a[0]) * (p[0] - b[0]) > 0))) out.pop();
    out.push(p);
  }
  return out;
}

/**
 * @param {Set<string>} edges   from wallEdges()
 * @param {[number,number]} from
 * @param {[number,number]} to
 * @param {{width:number, height:number}} size  floor size in cells
 * @returns {Array<[number,number]>} the points of the line, from → to
 */
export function routeThroughWalls(edges, from, to, { width, height }) {
  if (!(width > 0 && height > 0)) return [from, to];
  const stride = width + 1;
  const total = stride * (height + 1);
  const id = ([x, y]) => y * stride + x;
  const cost = new Float64Array(total).fill(Infinity);
  const came = new Int32Array(total).fill(-1);
  const start = new Map();                               // node → exit that begins there
  const heap = [];
  for (const exit of _exits(from, edges, width, height)) {
    const n = id(exit.corner);
    if (exit.cost < cost[n]) { cost[n] = exit.cost; start.set(n, exit); _push(heap, [exit.cost, n]); }
  }
  while (heap.length) {
    const [here, n] = _pop(heap);
    if (here > cost[n]) continue;
    const x = n % stride;
    const y = (n - x) / stride;
    for (const [nx, ny, key] of [[x + 1, y, edgeKey(x, y, "h")], [x - 1, y, edgeKey(x - 1, y, "h")],
      [x, y + 1, edgeKey(x, y, "v")], [x, y - 1, edgeKey(x, y - 1, "v")]]) {
      if (nx < 0 || ny < 0 || nx > width || ny > height) continue;
      const m = ny * stride + nx;
      const next = here + (edges.has(key) ? ALONG_WALL : OPEN);
      if (next < cost[m]) { cost[m] = next; came[m] = n; start.delete(m); _push(heap, [next, m]); }
    }
  }
  let best = null;
  const exits = _exits(to, edges, width, height);
  for (const exit of exits) {
    const total_ = cost[id(exit.corner)] + exit.cost;
    if (!best || total_ < best.total) best = { total: total_, exit };
  }
  // Both devices tapping the same wall piece need not go round by a corner.
  let direct = null;
  for (const a of _exits(from, edges, width, height)) {
    for (const b of exits) {
      if (!a.edge || a.edge !== b.edge) continue;
      const along = (Math.abs(a.tap[0] - b.tap[0]) + Math.abs(a.tap[1] - b.tap[1])) * ALONG_WALL;
      const sum = a.drop + b.drop + along;
      if (!direct || sum < direct.total) direct = { total: sum, points: [from, a.tap, b.tap, to] };
    }
  }
  if (!best || !Number.isFinite(best.total)) return direct ? _simplify(direct.points) : [from, to];
  if (direct && direct.total <= best.total) return _simplify(direct.points);
  const corners = [];
  let n = id(best.exit.corner);
  let first = n;
  while (n !== -1) {
    corners.unshift([n % stride, Math.floor(n / stride)]);
    first = n;
    if (start.has(n)) break;
    n = came[n];
  }
  const begin = start.get(first);
  return _simplify([from, ...(begin && begin.tap ? [begin.tap] : []), ...corners,
    ...(best.exit.tap ? [best.exit.tap] : []), to]);
}
