/**
 * floor-trace.js — trace rooms from a line-drawing floor plan, in the browser.
 *
 * A fixed calculation, no AI: the same pixels always give the same drawing, and
 * the picture never leaves the machine.  It reads plans with dark lines on a
 * light background (blueprints, game maps, CAD exports, neat sketches).  Photos
 * and coloured renderings need the AI draft instead.
 *
 * The result uses the editor's own tools (floor-tools.js "room" operations).
 *
 * Steps: dark pixels are walls (grown by one pixel to close dotted openings) →
 * connected light areas → areas touching the picture edge are outside, and so is
 * (option skipSurround) an area wrapping around the whole plan → hatching such as
 * stair lines is given to the room beside it → rooms take back the pixel the wall
 * growth borrowed → each grid cell takes the room that covers it.
 *
 * Plain script (window.FloorTrace), no DOM access — unit tested in Node.
 */
(function (global) {
  "use strict";

  const WALL_BELOW = 200;        // brightness (0-255) under which a pixel is wall
  const MIN_AREA_SHARE = 0.0005; // smaller light areas are hatching or lettering
  const MIN_AREA_PX = 40;
  const SPAN_SHARE = 0.8;          // "wraps the whole plan": this share of the drawing's size
  const JOIN_PX = 5;             // hatching strips this close belong together
  const STAIR_STRIPS = 3;        // this many strips together are stairs
  const MIN_SIDE = 1000;         // smaller pictures are doubled etc. before tracing
  const MAX_GRID = 96;
  const MAX_ROOMS = 40;

  const OUTSIDE = -2;
  const NONE = -1;

  function wallMask(image) {
    const { width: w, height: h, data } = image;
    const dark = new Uint8Array(w * h);
    for (let i = 0, p = 0; i < dark.length; i++, p += 4) {
      const light = data[p + 3] < 128 ? 255
        : (data[p] * 299 + data[p + 1] * 587 + data[p + 2] * 114) / 1000;
      dark[i] = light < WALL_BELOW ? 1 : 0;
    }
    return { dark, wall: grow(dark, w, h, 1) };
  }

  /** Size of the box around all the lines of the drawing. */
  function inkBox(dark, w) {
    let x0 = Infinity;
    let y0 = Infinity;
    let x1 = -1;
    let y1 = -1;
    for (let i = 0; i < dark.length; i++) {
      if (!dark[i]) continue;
      const x = i % w;
      const y = (i - x) / w;
      if (x < x0) x0 = x;
      if (x > x1) x1 = x;
      if (y < y0) y0 = y;
      if (y > y1) y1 = y;
    }
    return { width: x1 - x0, height: y1 - y0 };
  }

  /** Every set pixel spreads r pixels in x and y. */
  function grow(mask, w, h, r) {
    const across = new Uint8Array(w * h);
    const out = new Uint8Array(w * h);
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        if (!mask[y * w + x]) continue;
        for (let i = Math.max(0, x - r); i <= Math.min(w - 1, x + r); i++) across[y * w + i] = 1;
      }
    }
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        if (!across[y * w + x]) continue;
        for (let j = Math.max(0, y - r); j <= Math.min(h - 1, y + r); j++) out[j * w + x] = 1;
      }
    }
    return out;
  }

  /** 4-connected areas of the set pixels: {label per pixel, list of areas}. */
  function areasOf(mask, w, h) {
    const label = new Int32Array(w * h).fill(NONE);
    const areas = [];
    const queue = new Int32Array(w * h);
    for (let start = 0; start < mask.length; start++) {
      if (!mask[start] || label[start] !== NONE) continue;
      const id = areas.length;
      const area = { size: 0, edge: false, x0: w, y0: h, x1: 0, y1: 0, pixels: null };
      let head = 0;
      let tail = 0;
      queue[tail++] = start;
      label[start] = id;
      while (head < tail) {
        const i = queue[head++];
        const x = i % w;
        const y = (i - x) / w;
        if (x === 0 || y === 0 || x === w - 1 || y === h - 1) area.edge = true;
        if (x < area.x0) area.x0 = x;
        if (x > area.x1) area.x1 = x;
        if (y < area.y0) area.y0 = y;
        if (y > area.y1) area.y1 = y;
        const next = [x > 0 ? i - 1 : -1, x < w - 1 ? i + 1 : -1,
                      y > 0 ? i - w : -1, y < h - 1 ? i + w : -1];
        for (const j of next) {
          if (j >= 0 && mask[j] && label[j] === NONE) {
            label[j] = id;
            queue[tail++] = j;
          }
        }
      }
      area.size = tail;
      area.pixels = queue.slice(0, tail);
      areas.push(area);
    }
    return { label, areas };
  }

  /** Room id (>= 0), OUTSIDE or NONE (wall) for every pixel. */
  function classify(image, skipSurround) {
    const { width: w, height: h } = image;
    const { dark, wall } = wallMask(image);
    const ink = inkBox(dark, w);
    const open = wall.map((v) => (v ? 0 : 1));
    const { label, areas } = areasOf(open, w, h);
    const minArea = Math.max(MIN_AREA_PX, Math.round(w * h * MIN_AREA_SHARE));

    const kind = areas.map((area, id) => {
      if (area.edge) return OUTSIDE;
      if (area.size < minArea) return NONE;
      return id;
    });
    if (skipSurround) {
      areas.forEach((area, id) => {
        const spans = area.x1 - area.x0 >= ink.width * SPAN_SHARE
          && area.y1 - area.y0 >= ink.height * SPAN_SHARE;
        // Only the ground around other rooms: a plan with one room keeps it.
        if (kind[id] === id && spans && kind.some((k, other) => k === other && other !== id)) {
          kind[id] = OUTSIDE;
        }
      });
    }
    const owner = new Int32Array(w * h).fill(NONE);
    const small = new Uint8Array(w * h);
    for (let i = 0; i < owner.length; i++) {
      const id = label[i];
      if (id === NONE) continue;
      owner[i] = kind[id];
      if (kind[id] === NONE) small[i] = 1;
    }
    giveHatchingToRooms(owner, small, label, w, h);
    return restoreEdges(owner, dark, w, h);
  }

  /** Give rooms back the light pixels that wall growth took from their edges. */
  function restoreEdges(owner, dark, w, h) {
    const out = owner.slice();
    for (let i = 0; i < owner.length; i++) {
      if (owner[i] !== NONE || dark[i]) continue;
      const x = i % w;
      const y = (i - x) / w;
      for (const j of [x > 0 ? i - 1 : -1, x < w - 1 ? i + 1 : -1, y > 0 ? i - w : -1, y < h - 1 ? i + w : -1]) {
        if (j >= 0 && owner[j] >= 0) { out[i] = owner[j]; break; }
      }
    }
    return out;
  }

  /** Stair lines and the like leave thin strips; join each group to the room beside it. */
  function giveHatchingToRooms(owner, small, label, w, h) {
    const joined = grow(small, w, h, JOIN_PX);
    for (let i = 0; i < joined.length; i++) {
      if (owner[i] !== NONE) joined[i] = 0;       // rooms and outside keep their pixels
    }
    const { areas } = areasOf(joined, w, h);
    const REACH = JOIN_PX + 3;
    for (const blob of areas) {
      const votes = new Map();
      let all = 0;
      const strips = new Set();                    // separate small areas in this group
      for (const i of blob.pixels) {
        if (small[i]) strips.add(label[i]);
        const x = i % w;
        const y = (i - x) / w;
        for (const [nx, ny] of [[x - REACH, y], [x + REACH, y], [x, y - REACH], [x, y + REACH]]) {
          if (nx < 0 || ny < 0 || nx >= w || ny >= h) continue;
          const seen = owner[ny * w + nx];
          if (seen === NONE) continue;
          all++;
          if (seen >= 0) votes.set(seen, (votes.get(seen) || 0) + 1);
        }
      }
      if (!strips.size || !votes.size) continue;
      let best = NONE;
      let count = 0;
      let rooms = 0;
      for (const [id, n] of votes) {
        rooms += n;
        if (n > count || (n === count && id < best)) { best = id; count = n; }
      }
      // A lone mark mostly outside stays outside; stairs belong to the room they reach.
      if (strips.size < STAIR_STRIPS && rooms < all * 0.3) continue;
      for (const i of blob.pixels) owner[i] = best;
    }
  }

  /** Repeat pixels so small pictures are judged like large ones (no blurring). */
  function enlarge(image) {
    const k = Math.ceil(MIN_SIDE / Math.max(image.width, image.height));
    if (k <= 1) return image;
    const width = image.width * k;
    const height = image.height * k;
    const data = new Uint8Array(width * height * 4);
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const from = (Math.floor(y / k) * image.width + Math.floor(x / k)) * 4;
        data.set(image.data.subarray(from, from + 4), (y * width + x) * 4);
      }
    }
    return { width, height, data };
  }

  function gridSize(width, height) {
    if (width >= height) return [MAX_GRID, Math.max(5, Math.round(MAX_GRID * height / width))];
    return [Math.max(5, Math.round(MAX_GRID * width / height)), MAX_GRID];
  }

  /** Each cell goes to the largest room in it when rooms cover at least half of it. */
  function toCells(owner, w, h, gw, gh) {
    const cells = new Int32Array(gw * gh).fill(NONE);
    for (let gy = 1; gy < gh - 1; gy++) {
      for (let gx = 1; gx < gw - 1; gx++) {
        const x0 = Math.floor(gx * w / gw);
        const x1 = Math.floor((gx + 1) * w / gw);
        const y0 = Math.floor(gy * h / gh);
        const y1 = Math.floor((gy + 1) * h / gh);
        const count = new Map();
        let covered = 0;
        for (let y = y0; y < y1; y++) {
          for (let x = x0; x < x1; x++) {
            const id = owner[y * w + x];
            if (id >= 0) { covered++; count.set(id, (count.get(id) || 0) + 1); }
          }
        }
        if (covered * 2 < (x1 - x0) * (y1 - y0) || !covered) continue;
        let best = NONE;
        let most = 0;
        for (const [id, n] of count) {
          if (n > most || (n === most && id < best)) { best = id; most = n; }
        }
        cells[gy * gw + gx] = best;
      }
    }
    // Close pin holes left by lettering or symbols.
    const filled = cells.slice();
    for (let gy = 1; gy < gh - 1; gy++) {
      for (let gx = 1; gx < gw - 1; gx++) {
        const i = gy * gw + gx;
        if (cells[i] !== NONE) continue;
        const near = [cells[i - 1], cells[i + 1], cells[i - gw], cells[i + gw]];
        const id = near.find((v) => v !== NONE && near.filter((n) => n === v).length >= 3);
        if (id !== undefined) filled[i] = id;
      }
    }
    return filled;
  }

  /** Cover a set of cells with rectangles: row runs, merged downwards. */
  function rectangles(cells, gw) {
    const rows = new Map();
    for (const i of cells) {
      const y = Math.floor(i / gw);
      if (!rows.has(y)) rows.set(y, []);
      rows.get(y).push(i % gw);
    }
    const done = [];
    let open = new Map();
    for (const y of [...rows.keys()].sort((a, b) => a - b)) {
      const xs = rows.get(y).sort((a, b) => a - b);
      const next = new Map();
      for (let k = 0; k < xs.length; k++) {
        const x0 = xs[k];
        while (k + 1 < xs.length && xs[k + 1] === xs[k] + 1) k++;
        const key = x0 + "-" + xs[k];
        const above = open.get(key);
        if (above && above.y1 === y - 1) {
          above.y1 = y;
          next.set(key, above);
        } else {
          const rect = { x0, y0: y, x1: xs[k], y1: y };
          done.push(rect);
          next.set(key, rect);
        }
      }
      open = next;
    }
    return done;
  }

  /**
   * @param {{width:number, height:number, data:Uint8Array|Uint8ClampedArray}} image  RGBA pixels
   * @param {{roomName?: function(number): string, skipSurround?: boolean}} [options]
   *        skipSurround (default true): the ground between an outer boundary line
   *        and the rooms inside it is not a room.
   * @returns {{width:number, height:number, rooms:number, ops:object[]}}
   * @throws {Error} message "no_rooms" when nothing closed is found
   */
  function trace(image, options) {
    const name = (options && options.roomName) || ((n) => "Room " + n);
    if (!image || !(image.width >= 16) || !(image.height >= 16)) throw new Error("no_rooms");
    const [gw, gh] = gridSize(image.width, image.height);
    const skipSurround = !options || options.skipSurround !== false;
    const large = enlarge(image);
    const cells = toCells(classify(large, skipSurround), large.width, large.height, gw, gh);

    const rooms = new Map();                       // insertion order = top-left first
    cells.forEach((id, i) => {
      if (id === NONE) return;
      if (!rooms.has(id)) rooms.set(id, []);
      rooms.get(id).push(i);
    });
    let list = [...rooms.values()];
    if (list.length > MAX_ROOMS) {
      const keep = new Set([...list].sort((a, b) => b.length - a.length || a[0] - b[0]).slice(0, MAX_ROOMS));
      list = list.filter((r) => keep.has(r));
    }
    if (!list.length) throw new Error("no_rooms");

    const ops = [];
    list.forEach((room, index) => {
      for (const rect of rectangles(room, gw)) {
        ops.push(Object.assign({ op: "room", name: name(index + 1) }, rect));
      }
    });
    return { width: gw, height: gh, rooms: list.length, ops };
  }

  global.FloorTrace = { trace };
}(typeof window !== "undefined" ? window : globalThis));
