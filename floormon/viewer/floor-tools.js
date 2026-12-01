/**
 * floor-tools.js — the floor editor's drawing tools.
 *
 * One small vocabulary of operations changes a plan.  The person's clicks and
 * the AI's picture draft both go through apply(), so whatever the AI draws can
 * be undone and corrected with the same tools.
 *
 *   {op:"room",  name, x0, y0, x1, y1}   paint a rectangle as a room (same name = extend)
 *   {op:"erase", x0, y0, x1, y1}         clear cells (devices on them go too)
 *   {op:"room_rename", name, new_name}      {op:"room_delete", name}
 *   {op:"room_resize", name, x0, y0, x1, y1}  new outer box of a room (cells)
 *   {op:"wall_add", x0, y0, x1, y1}      straight wall between grid corners
 *   {op:"wall_erase", x0, y0, x1, y1}    remove wall along that line
 *   {op:"wall_erase_run", x, y, dir}     remove the wall through one piece, up to
 *                                        the nearest end or crossing wall
 *   {op:"door_toggle", x, y, dir}        put or remove a door on one wall piece
 *   {op:"device_add", id, type, x, y, ip?}  {op:"device_delete", id}
 *   {op:"device_move", id, x, y}
 *   {op:"device_set", id, new_id?, type?, ip?, sleeps?, critical?}
 *   {op:"link_add", from, to}               {op:"link_delete", from, to}
 *
 * Walls are free lines on the grid.  In a plan they are kept as unit pieces
 * ("h,x,y" / "v,x,y") so any part can be erased.  A wall touching a room follows
 * it: it moves with a resized side, and goes when its part of the room goes.
 *
 * A door sits on one wall piece next to a room, in the floor.json form
 * [x, y, "h"|"v"] ("h" = top edge of cell x,y; "v" = its left edge).  A door
 * whose wall goes away goes with it.
 *
 * An AI may use only the room tools (AI_OPS): devices, cabling, walls and doors
 * are entered by a person.  The server checks everything again (floormon/userfloors).
 *
 * Plain script (window.FloorTools), no DOM access — unit tested in Node.
 */
(function (global) {
  "use strict";

  const WIDTH = 32;
  const HEIGHT = 24;
  const MAX_ROOMS = 40;
  const MAX_DEVICES = 100;
  const MAX_WALLS = 600;        // straight segments, as stored
  const MAX_DOORS = 400;
  const TYPES = ["router", "switch", "ap", "server", "pc", "laptop",
                 "tablet", "phone", "printer", "camera"];
  const SLEEPY = ["laptop", "tablet", "phone"];
  const AI_OPS = ["room", "erase"];
  const ID_RE = /^[a-z0-9][a-z0-9-]{0,30}$/;

  const key = (x, y) => x + "," + y;

  function newPlan(name) {
    return { name: name || "", width: WIDTH, height: HEIGHT, rooms: [], walls: new Set(),
             doors: new Set(), devices: [], links: [] };
  }

  function clone(plan) {
    return {
      name: plan.name, width: plan.width, height: plan.height,
      rooms: plan.rooms.map((r) => ({ name: r.name, cells: new Set(r.cells) })),
      walls: new Set(plan.walls),
      doors: new Set(plan.doors),
      devices: plan.devices.map((d) => Object.assign({}, d)),
      links: plan.links.map((l) => Object.assign({}, l)),
    };
  }

  const findDevice = (plan, id) => plan.devices.find((d) => d.id === id);
  const deviceAt = (plan, x, y) => plan.devices.find((d) => d.x === x && d.y === y);
  const roomIndexAt = (plan, x, y) => plan.rooms.findIndex((r) => r.cells.has(key(x, y)));

  /** Cells of the rectangle that are inside the drawable area, or null if bad input. */
  function rectCells(plan, op) {
    const v = [op.x0, op.y0, op.x1, op.y1];
    if (!v.every(Number.isInteger)) return null;
    const x0 = Math.max(1, Math.min(v[0], v[2]));
    const x1 = Math.min(plan.width - 2, Math.max(v[0], v[2]));
    const y0 = Math.max(1, Math.min(v[1], v[3]));
    const y1 = Math.min(plan.height - 2, Math.max(v[1], v[3]));
    const cells = [];
    for (let y = y0; y <= y1; y++) {
      for (let x = x0; x <= x1; x++) cells.push(key(x, y));
    }
    return cells;
  }

  function removeDevices(plan, test) {
    const gone = new Set(plan.devices.filter(test).map((d) => d.id));
    plan.devices = plan.devices.filter((d) => !gone.has(d.id));
    plan.links = plan.links.filter((l) => !gone.has(l.from) && !gone.has(l.to));
  }

  /** Drop rooms with no cells, and devices and doors that lost their place. */
  function tidy(plan) {
    plan.rooms = plan.rooms.filter((r) => r.cells.size);
    removeDevices(plan, (d) => roomIndexAt(plan, d.x, d.y) < 0);
    dropLooseDoors(plan);
  }

  const cleanName = (value) =>
    typeof value === "string" && value.trim() && value.trim().length <= 60 ? value.trim() : null;

  function reaches(plan, from, to) {
    const seen = new Set();
    const todo = [from];
    while (todo.length) {
      const node = todo.pop();
      if (node === to) return true;
      if (seen.has(node)) continue;
      seen.add(node);
      for (const l of plan.links) if (l.from === node) todo.push(l.to);
    }
    return false;
  }

  /** The unit pieces of the straight line between two grid corners, or null.
   *  A slanted drag becomes the horizontal or vertical line it is closest to. */
  function wallUnits(plan, op) {
    const v = [op.x0, op.y0, op.x1, op.y1];
    if (!v.every(Number.isInteger)) return null;
    const clamp = (n, max) => Math.max(0, Math.min(max, n));
    const x0 = clamp(v[0], plan.width), y0 = clamp(v[1], plan.height);
    const x1 = clamp(v[2], plan.width), y1 = clamp(v[3], plan.height);
    const units = [];
    if (Math.abs(x1 - x0) >= Math.abs(y1 - y0)) {
      for (let x = Math.min(x0, x1); x < Math.max(x0, x1); x++) units.push("h," + x + "," + y0);
    } else {
      for (let y = Math.min(y0, y1); y < Math.max(y0, y1); y++) units.push("v," + x0 + "," + y);
    }
    return units;
  }

  /** Unit pieces joined into as few straight segments [x0,y0,x1,y1] as possible. */
  function wallSegments(walls) {
    const lines = new Map();      // "h,<y>" or "v,<x>" -> starting positions
    for (const unit of walls) {
      const [dir, x, y] = unit.split(",");
      const line = dir + "," + (dir === "h" ? y : x);
      if (!lines.has(line)) lines.set(line, []);
      lines.get(line).push(Number(dir === "h" ? x : y));
    }
    const out = [];
    for (const [line, starts] of lines) {
      const [dir, fixed] = [line[0], Number(line.slice(2))];
      starts.sort((a, b) => a - b);
      let from = starts[0];
      for (let i = 1; i <= starts.length; i++) {
        if (starts[i] === starts[i - 1] + 1) continue;
        const to = starts[i - 1] + 1;
        out.push(dir === "h" ? [from, fixed, to, fixed] : [fixed, from, fixed, to]);
        from = starts[i];
      }
    }
    return out.sort((a, b) => a[1] - b[1] || a[0] - b[0] || a[3] - b[3] || a[2] - b[2]);
  }

  /** The two cells a wall piece separates. */
  function cellsBeside(unit) {
    const [dir, xs, ys] = unit.split(",");
    const x = Number(xs), y = Number(ys);
    return [key(x, y), dir === "h" ? key(x, y - 1) : key(x - 1, y)];
  }

  const inRoom = (plan, cell) => plan.rooms.some((r) => r.cells.has(cell));

  /** Cells in *removed* are gone: drop walls beside them that no room touches. */
  function trimWalls(plan, removed) {
    for (const unit of [...plan.walls]) {
      const beside = cellsBeside(unit);
      if (beside.some((c) => removed.has(c)) && !beside.some((c) => inRoom(plan, c))) {
        plan.walls.delete(unit);
      }
    }
  }

  /** Walls drawn along a resized side travel with it; the rest of the same line
   *  that no room touches (an overshoot) is removed. */
  function moveWalls(plan, before, cells) {
    const after = roomBox({ cells });
    const old = roomBox({ cells: before });
    for (const side of ["x0", "x1", "y0", "y1"]) {
      if (old[side] === after[side]) continue;
      const vertical = side[0] === "x";
      const far = side[1] === "1" ? 1 : 0;
      const from = old[side] + far, to = after[side] + far;
      const unit = (line, along) => (vertical ? "v," + line + "," + along
        : "h," + along + "," + line);
      const inside = (line, along) => (vertical
        ? key(line - far, along) : key(along, line - far));
      const moved = [];
      for (const piece of [...plan.walls]) {
        const [dir, xs, ys] = piece.split(",");
        const x = Number(xs), y = Number(ys);
        if (dir !== (vertical ? "v" : "h") || (vertical ? x : y) !== from) continue;
        const along = vertical ? y : x;
        if (!before.has(inside(from, along)) || !cells.has(inside(to, along))) continue;
        moved.push(along);
      }
      moved.forEach((along) => plan.walls.delete(unit(from, along)));
      for (const along of moved) {
        for (const step of [-1, 1]) {
          for (let at = along + step; plan.walls.has(unit(from, at)); at += step) {
            if (cellsBeside(unit(from, at)).some((c) => before.has(c) || inRoom(plan, c))) break;
            plan.walls.delete(unit(from, at));
          }
        }
      }
      moved.forEach((along) => plan.walls.add(unit(to, along)));
    }
  }

  /** True when another wall (drawn, or a room outline) crosses at grid corner x,y
   *  a wall running in direction *dir*. */
  function crossedAt(plan, dir, x, y) {
    const across = dir === "h" ? ["v," + x + "," + y, "v," + x + "," + (y - 1)]
      : ["h," + x + "," + y, "h," + (x - 1) + "," + y];
    return across.some((unit) => {
      if (plan.walls.has(unit)) return true;
      const [a, b] = cellsBeside(unit).map((c) => plan.rooms.findIndex((r) => r.cells.has(c)));
      return a !== b;
    });
  }

  /** True when a door may sit on this wall piece ("h,x,y" / "v,x,y"): a room is
   *  next to it, and there is a wall there (room outline or a drawn wall). */
  function doorFits(plan, unit) {
    const [dir, xs, ys] = unit.split(",");
    const x = Number(xs), y = Number(ys);
    const a = roomIndexAt(plan, x, y);
    const b = dir === "h" ? roomIndexAt(plan, x, y - 1) : roomIndexAt(plan, x - 1, y);
    return (a >= 0 || b >= 0) && (a !== b || plan.walls.has(unit));
  }

  function dropLooseDoors(plan) {
    for (const unit of [...plan.doors]) if (!doorFits(plan, unit)) plan.doors.delete(unit);
  }

  /** Doors on a resized side travel with it. */
  function moveDoors(plan, before, cells) {
    const after = roomBox({ cells });
    const old = roomBox({ cells: before });
    for (const side of ["x0", "x1", "y0", "y1"]) {
      if (old[side] === after[side]) continue;
      const vertical = side[0] === "x";
      const far = side[1] === "1" ? 1 : 0;      // the line lies after the last cell
      const from = old[side] + far, to = after[side] + far;
      for (const unit of [...plan.doors]) {
        const [dir, xs, ys] = unit.split(",");
        const x = Number(xs), y = Number(ys);
        if (dir !== (vertical ? "v" : "h") || (vertical ? x : y) !== from) continue;
        const inside = (line, along) => (vertical
          ? key(line - far, along) : key(along, line - far));
        const along = vertical ? y : x;
        if (!before.has(inside(from, along)) || !cells.has(inside(to, along))) continue;
        plan.doors.delete(unit);
        plan.doors.add(dir + "," + (vertical ? to : x) + "," + (vertical ? y : to));
      }
    }
  }

  /** Outer box of a room's cells: {x0, y0, x1, y1}. */
  function roomBox(room) {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const c of room.cells) {
      const [x, y] = c.split(",").map(Number);
      x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y);
    }
    return { x0, y0, x1, y1 };
  }

  /** Move one side of a room to *target*: shrink cuts cells off; grow extends
   *  the cells that touch that side into free space. */
  function moveSide(plan, room, cells, side, target) {
    const box = roomBox({ cells });
    const horizontal = side === "x0" || side === "x1";
    const outward = side === "x1" || side === "y1" ? 1 : -1;
    const edge = box[side];
    if ((target - edge) * outward < 0) {
      for (const c of [...cells]) {
        const at = Number(c.split(",")[horizontal ? 0 : 1]);
        if ((at - target) * outward > 0) cells.delete(c);
      }
      return;
    }
    const touching = [...cells].map((c) => c.split(",").map(Number))
      .filter((p) => p[horizontal ? 0 : 1] === edge);
    for (const p of touching) {
      for (let at = edge + outward; (target - at) * outward >= 0; at += outward) {
        const next = horizontal ? key(at, p[1]) : key(p[0], at);
        if (plan.rooms.some((r) => r !== room && r.cells.has(next))) break;
        cells.add(next);
      }
    }
  }

  // Each tool returns "" on success or an error code; it changes the plan only on success.
  const TOOLS = {
    room(plan, op) {
      const name = cleanName(op.name);
      if (!name) return "name_needed";
      const cells = rectCells(plan, op);
      if (!cells) return "bad_op";
      let room = plan.rooms.find((r) => r.name === name);
      const free = cells.filter((c) => !plan.rooms.some((r) => r !== room && r.cells.has(c)));
      if (!free.length) return "occupied";
      if (!room) {
        if (plan.rooms.length >= MAX_ROOMS) return "too_many_rooms";
        room = { name, cells: new Set() };
        plan.rooms.push(room);
      }
      free.forEach((c) => room.cells.add(c));
      return "";
    },
    erase(plan, op) {
      const cells = rectCells(plan, op);
      if (!cells) return "bad_op";
      plan.rooms.forEach((r) => cells.forEach((c) => r.cells.delete(c)));
      trimWalls(plan, new Set(cells));
      tidy(plan);
      return "";
    },
    room_resize(plan, op) {
      const room = plan.rooms.find((r) => r.name === op.name);
      const v = [op.x0, op.y0, op.x1, op.y1];
      if (!room || !v.every(Number.isInteger)) return "bad_op";
      const target = {
        x0: Math.max(1, v[0]), y0: Math.max(1, v[1]),
        x1: Math.min(plan.width - 2, v[2]), y1: Math.min(plan.height - 2, v[3]),
      };
      if (target.x0 > target.x1 || target.y0 > target.y1) return "bad_resize";
      const cells = new Set(room.cells);
      const before = roomBox(room);
      for (const side of ["x1", "x0", "y1", "y0"]) {
        if (target[side] === before[side] || !cells.size) continue;
        moveSide(plan, room, cells, side, target[side]);
      }
      if (!cells.size) return "bad_resize";
      if (cells.size === room.cells.size && [...cells].every((c) => room.cells.has(c))) return "occupied";
      const left = plan.devices.some((d) => room.cells.has(key(d.x, d.y)) && !cells.has(key(d.x, d.y)));
      if (left) return "device_in_way";
      const oldCells = room.cells;
      room.cells = cells;
      moveDoors(plan, oldCells, cells);
      moveWalls(plan, oldCells, cells);
      trimWalls(plan, new Set([...oldCells].filter((c) => !cells.has(c))));
      return "";
    },
    wall_add(plan, op) {
      const units = wallUnits(plan, op);
      if (!units || !units.length) return "bad_wall";
      const walls = new Set(plan.walls);
      units.forEach((u) => walls.add(u));
      if (wallSegments(walls).length > MAX_WALLS) return "too_many_walls";
      plan.walls = walls;
      return "";
    },
    wall_erase(plan, op) {
      const units = wallUnits(plan, op);
      if (!units || !units.some((u) => plan.walls.has(u))) return "no_wall";
      units.forEach((u) => plan.walls.delete(u));
      return "";
    },
    wall_erase_run(plan, op) {
      if (!Number.isInteger(op.x) || !Number.isInteger(op.y) || !["h", "v"].includes(op.dir)) {
        return "bad_op";
      }
      const flat = op.dir === "h";
      const unit = (at) => (flat ? "h," + at + "," + op.y : "v," + op.x + "," + at);
      const start = flat ? op.x : op.y;
      if (!plan.walls.has(unit(start))) return "no_wall";
      const corner = (at) => (flat ? [at, op.y] : [op.x, at]);
      let first = start, last = start;
      while (plan.walls.has(unit(first - 1))
             && !crossedAt(plan, op.dir, ...corner(first))) first--;
      while (plan.walls.has(unit(last + 1))
             && !crossedAt(plan, op.dir, ...corner(last + 1))) last++;
      for (let at = first; at <= last; at++) plan.walls.delete(unit(at));
      return "";
    },
    door_toggle(plan, op) {
      if (!Number.isInteger(op.x) || !Number.isInteger(op.y) || !["h", "v"].includes(op.dir)) {
        return "bad_op";
      }
      const unit = op.dir + "," + op.x + "," + op.y;
      if (plan.doors.delete(unit)) return "";
      if (!doorFits(plan, unit)) return "door_no_wall";
      if (plan.doors.size >= MAX_DOORS) return "too_many_doors";
      plan.doors.add(unit);
      return "";
    },
    room_rename(plan, op) {
      const room = plan.rooms.find((r) => r.name === op.name);
      const next = cleanName(op.new_name);
      if (!room) return "bad_op";
      if (!next) return "name_needed";
      if (plan.rooms.some((r) => r !== room && r.name === next)) return "name_taken";
      room.name = next;
      return "";
    },
    room_delete(plan, op) {
      const index = plan.rooms.findIndex((r) => r.name === op.name);
      if (index < 0) return "bad_op";
      const [gone] = plan.rooms.splice(index, 1);
      trimWalls(plan, gone.cells);
      tidy(plan);
      return "";
    },
    device_add(plan, op) {
      if (typeof op.id !== "string" || !ID_RE.test(op.id)) return "bad_id";
      if (findDevice(plan, op.id)) return "id_taken";
      if (!TYPES.includes(op.type)) return "bad_op";
      if (plan.devices.length >= MAX_DEVICES) return "too_many_devices";
      if (roomIndexAt(plan, op.x, op.y) < 0) return "outside_room";
      if (deviceAt(plan, op.x, op.y)) return "occupied";
      plan.devices.push({ id: op.id, name: op.id, type: op.type, x: op.x, y: op.y,
                          ip: typeof op.ip === "string" ? op.ip.trim() : "",
                          sleeps: SLEEPY.includes(op.type), critical: false });
      return "";
    },
    device_move(plan, op) {
      const device = findDevice(plan, op.id);
      if (!device) return "bad_op";
      if (roomIndexAt(plan, op.x, op.y) < 0) return "outside_room";
      const there = deviceAt(plan, op.x, op.y);
      if (there && there !== device) return "occupied";
      device.x = op.x;
      device.y = op.y;
      return "";
    },
    device_set(plan, op) {
      const device = findDevice(plan, op.id);
      if (!device) return "bad_op";
      if (op.new_id !== undefined && op.new_id !== op.id) {
        if (typeof op.new_id !== "string" || !ID_RE.test(op.new_id)) return "bad_id";
        if (findDevice(plan, op.new_id)) return "id_taken";
      }
      if (op.type !== undefined && !TYPES.includes(op.type)) return "bad_op";
      if (op.type !== undefined && op.type !== device.type) {
        device.type = op.type;
        device.sleeps = SLEEPY.includes(op.type);
      }
      if (op.ip !== undefined) device.ip = String(op.ip).trim();
      if (op.sleeps !== undefined) device.sleeps = Boolean(op.sleeps);
      if (op.critical !== undefined) device.critical = Boolean(op.critical);
      if (op.new_id !== undefined && op.new_id !== device.id) {
        plan.links.forEach((l) => {
          if (l.from === device.id) l.from = op.new_id;
          if (l.to === device.id) l.to = op.new_id;
        });
        if (device.name === device.id) device.name = op.new_id;
        device.id = op.new_id;
      }
      return "";
    },
    device_delete(plan, op) {
      if (!findDevice(plan, op.id)) return "bad_op";
      removeDevices(plan, (d) => d.id === op.id);
      return "";
    },
    link_add(plan, op) {
      if (!findDevice(plan, op.from) || !findDevice(plan, op.to) || op.from === op.to) return "bad_link";
      if (plan.links.some((l) => l.from === op.from && l.to === op.to)) return "";
      if (reaches(plan, op.to, op.from)) return "loop";
      plan.links.push({ from: op.from, to: op.to });
      return "";
    },
    link_delete(plan, op) {
      const index = plan.links.findIndex((l) => l.from === op.from && l.to === op.to);
      if (index < 0) return "bad_op";
      plan.links.splice(index, 1);
      return "";
    },
  };

  /** Run one operation.  @returns {{ok: boolean, error: string}} */
  function apply(plan, op) {
    const tool = op && Object.prototype.hasOwnProperty.call(TOOLS, op.op) ? TOOLS[op.op] : null;
    const error = tool ? tool(plan, op) : "bad_op";
    if (!error) dropLooseDoors(plan);
    return { ok: !error, error };
  }

  /** Like apply(), limited to the tools an AI is allowed to use. */
  function applyAi(plan, op) {
    if (!op || !AI_OPS.includes(op.op)) return { ok: false, error: "not_allowed" };
    return apply(plan, op);
  }

  function isPrivateIp(ip) {
    if (!/^(\d{1,3}\.){3}\d{1,3}$/.test(ip)) return false;
    const p = ip.split(".").map(Number);
    if (p.some((v) => v > 255)) return false;
    return p[0] === 10 || (p[0] === 172 && p[1] >= 16 && p[1] <= 31) || (p[0] === 192 && p[1] === 168);
  }

  /** A free, readable device id for a device found on the network. */
  function idFor(plan, found) {
    let base = String(found.name || "").split(".")[0].toLowerCase()
      .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 26).replace(/-+$/, "");
    if (!base) {
      base = found.gateway ? "router" : found.self ? "this-pc"
        : "device-" + String(found.ip || "").split(".").pop();
    }
    if (!ID_RE.test(base)) base = "device";
    let id = base;
    for (let n = 2; findDevice(plan, id); n++) id = base + "-" + n;
    return id;
  }

  /** The operation that puts a found device on a cell: onto a device already
   *  there it only gives that device the address. */
  function placeOp(plan, found, x, y) {
    const here = deviceAt(plan, x, y);
    if (here) return { op: "device_set", id: here.id, ip: found.ip };
    return { op: "device_add", id: idFor(plan, found), type: found.gateway ? "router" : "laptop",
             x, y, ip: found.ip };
  }

  /** What stops this plan from being saved: [{code, id}]. */
  function problems(plan) {
    const out = [];
    if (!cleanName(plan.name)) out.push({ code: "plan_name", id: "" });
    if (!plan.rooms.length) out.push({ code: "no_room", id: "" });
    const seen = new Set();
    for (const d of plan.devices) {
      if (!d.ip) continue;
      if (!isPrivateIp(d.ip)) out.push({ code: "bad_ip", id: d.id });
      else if (seen.has(d.ip)) out.push({ code: "dup_ip", id: d.id });
      seen.add(d.ip);
    }
    return out;
  }

  /** Editor plan → API body. */
  function toPayload(plan) {
    return {
      name: plan.name.trim(), width: plan.width, height: plan.height,
      rooms: plan.rooms.map((r) => ({
        name: r.name, cells: [...r.cells].map((c) => c.split(",").map(Number)),
      })),
      walls: wallSegments(plan.walls),
      doors: [...plan.doors].map((u) => u.split(","))
        .map(([dir, x, y]) => [Number(x), Number(y), dir])
        .sort((a, b) => a[1] - b[1] || a[0] - b[0] || a[2].localeCompare(b[2])),
      devices: plan.devices.map((d) => ({
        id: d.id, name: d.name, type: d.type, pos: [d.x, d.y], ip: d.ip,
        critical: d.critical, sleeps: d.sleeps,
      })),
      links: plan.links.map((l) => ({ from: l.from, to: l.to })),
    };
  }

  /** API plan → editor plan.  Room names are made unique: the tools address rooms by name. */
  function fromPayload(data) {
    const used = new Set();
    const rooms = data.rooms.map((r) => {
      let name = r.name;
      for (let n = 2; used.has(name); n++) name = r.name.slice(0, 54) + " (" + n + ")";
      used.add(name);
      return { name, cells: new Set(r.cells.map((c) => key(c[0], c[1]))) };
    });
    const walls = new Set();
    for (const [x0, y0, x1, y1] of data.walls || []) {
      for (const unit of wallUnits(data, { x0, y0, x1, y1 }) || []) walls.add(unit);
    }
    const doors = new Set((data.doors || []).map(([x, y, dir]) => dir + "," + x + "," + y));
    return {
      name: data.name, width: data.width, height: data.height, rooms, walls, doors,
      devices: data.devices.map((d) => ({
        id: d.id, name: d.name, type: d.type, x: d.pos[0], y: d.pos[1], ip: d.ip,
        critical: d.critical, sleeps: d.sleeps,
      })),
      links: data.links.map((l) => ({ from: l.from, to: l.to })),
    };
  }

  global.FloorTools = {
    WIDTH, HEIGHT, TYPES, SLEEPY, AI_OPS,
    newPlan, clone, apply, applyAi, problems, isPrivateIp, toPayload, fromPayload,
    findDevice, deviceAt, roomIndexAt, tidy, roomBox, wallSegments, idFor, placeOp,
  };
}(typeof window !== "undefined" ? window : globalThis));
