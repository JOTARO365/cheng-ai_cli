/**
 * tests/floormon/viewer/test_floor_tools.mjs
 * ------------------------------------------
 * The drawing tools shared by the person and the AI (floor-tools.js).
 *
 * Run:
 *   node --test tests/floormon/viewer/test_floor_tools.mjs
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join, dirname } from "node:path";
import vm from "node:vm";

const VIEWER = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "floormon", "viewer");

const ctx = {};
vm.runInNewContext(readFileSync(join(VIEWER, "floor-tools.js"), "utf8"), ctx);
const Tools = ctx.FloorTools;
const plain = (value) => JSON.parse(JSON.stringify(value));   // drop the vm realm

const room = (name, x0, y0, x1, y1) => ({ op: "room", name, x0, y0, x1, y1 });

function sample() {
  const plan = Tools.newPlan("My room");
  assert.ok(Tools.apply(plan, room("A", 1, 1, 6, 6)).ok);
  assert.ok(Tools.apply(plan, { op: "device_add", id: "router", type: "router", x: 2, y: 2 }).ok);
  assert.ok(Tools.apply(plan, { op: "device_add", id: "phone", type: "phone", x: 4, y: 4 }).ok);
  assert.ok(Tools.apply(plan, { op: "link_add", from: "router", to: "phone" }).ok);
  return plan;
}

test("room: draws, extends by name, never steals another room's cells", () => {
  const plan = Tools.newPlan("p");
  Tools.apply(plan, room("A", 1, 1, 3, 3));
  Tools.apply(plan, room("B", 3, 1, 5, 3));
  Tools.apply(plan, room("A", 1, 4, 2, 5));
  assert.equal(plan.rooms.length, 2);
  assert.equal(plan.rooms[0].cells.size, 9 + 4);
  assert.equal(plan.rooms[1].cells.size, 6);
  assert.equal(Tools.apply(plan, room("C", 1, 1, 2, 2)).error, "occupied");
  assert.equal(plan.rooms.length, 2);
});

test("room: stays inside the outer wall and accepts any corner order", () => {
  const plan = Tools.newPlan("p");
  assert.ok(Tools.apply(plan, room("A", 99, 99, -5, -5)).ok);
  assert.equal(plan.rooms[0].cells.size, (Tools.WIDTH - 2) * (Tools.HEIGHT - 2));
  assert.equal(Tools.apply(plan, room("A", 1.5, 1, 2, 2)).error, "bad_op");
});

test("erase and room_delete remove devices that lose their floor, with their cables", () => {
  const plan = sample();
  Tools.apply(plan, { op: "erase", x0: 4, y0: 4, x1: 4, y1: 4 });
  assert.deepEqual(plain(plan.devices.map((d) => d.id)), ["router"]);
  assert.equal(plan.links.length, 0);
  Tools.apply(plan, { op: "room_delete", name: "A" });
  assert.equal(plan.devices.length, 0);
});

test("devices: placement, defaults and renaming", () => {
  const plan = sample();
  const phone = Tools.findDevice(plan, "phone");
  assert.equal(phone.sleeps, true);
  assert.equal(Tools.findDevice(plan, "router").sleeps, false);
  const add = (id, x, y) => Tools.apply(plan, { op: "device_add", id, type: "pc", x, y }).error;
  assert.equal(add("pc1", 20, 20), "outside_room");
  assert.equal(add("pc1", 2, 2), "occupied");
  assert.equal(add("phone", 3, 3), "id_taken");
  assert.equal(add("Bad Id", 3, 3), "bad_id");
  assert.ok(Tools.apply(plan, { op: "device_set", id: "phone", new_id: "iphone" }).ok);
  assert.deepEqual(plain(plan.links), [{ from: "router", to: "iphone" }]);
  assert.equal(Tools.apply(plan, { op: "device_set", id: "iphone", new_id: "router" }).error, "id_taken");
  Tools.apply(plan, { op: "device_set", id: "iphone", type: "printer" });
  assert.equal(Tools.findDevice(plan, "iphone").sleeps, false);
});

test("cables: no self links, no loops, no duplicates", () => {
  const plan = sample();
  assert.equal(Tools.apply(plan, { op: "link_add", from: "phone", to: "phone" }).error, "bad_link");
  assert.equal(Tools.apply(plan, { op: "link_add", from: "phone", to: "router" }).error, "loop");
  assert.ok(Tools.apply(plan, { op: "link_add", from: "router", to: "phone" }).ok);
  assert.equal(plan.links.length, 1);
});

test("an AI may use the room tools only", () => {
  const plan = sample();
  for (const op of [
    { op: "device_add", id: "x", type: "pc", x: 3, y: 3 }, { op: "link_delete", from: "router", to: "phone" },
    { op: "device_delete", id: "router" }, { op: "room_delete", name: "A" }, { op: "__proto__" }, null,
  ]) {
    assert.equal(Tools.applyAi(plan, op).error, "not_allowed");
  }
  assert.equal(plan.devices.length, 2);
  assert.ok(Tools.applyAi(plan, room("B", 8, 8, 9, 9)).ok);
});

test("unknown or inherited operation names are refused", () => {
  const plan = Tools.newPlan("p");
  for (const name of ["constructor", "toString", "__proto__", "paint"]) {
    assert.equal(Tools.apply(plan, { op: name }).error, "bad_op");
  }
});

test("problems: name, rooms and addresses", () => {
  assert.deepEqual(plain(Tools.problems(Tools.newPlan("  ")).map((p) => p.code)), ["plan_name", "no_room"]);
  const plan = sample();
  Tools.apply(plan, { op: "device_set", id: "router", ip: "192.168.1.1" });
  Tools.apply(plan, { op: "device_set", id: "phone", ip: "192.168.1.1" });
  assert.deepEqual(plain(Tools.problems(plan)), [{ code: "dup_ip", id: "phone" }]);
  Tools.apply(plan, { op: "device_set", id: "phone", ip: "8.8.8.8" });
  assert.deepEqual(plain(Tools.problems(plan)), [{ code: "bad_ip", id: "phone" }]);
  for (const ok of ["10.0.0.5", "172.16.4.1", "172.31.0.9", "192.168.100.2"]) assert.ok(Tools.isPrivateIp(ok), ok);
  for (const no of ["172.32.0.1", "127.0.0.1", "300.1.1.1", "192.168.1", "a.b.c.d"]) assert.ok(!Tools.isPrivateIp(no), no);
});

test("payload round trip keeps the plan; clone is independent", () => {
  const plan = sample();
  const body = Tools.toPayload(plan);
  assert.deepEqual(plain(body.devices[0].pos), [2, 2]);
  assert.deepEqual(plain(Tools.toPayload(Tools.fromPayload(plain(body)))), plain(body));
  const copy = Tools.clone(plan);
  Tools.apply(copy, { op: "device_set", id: "phone", ip: "10.0.0.2" });
  Tools.apply(copy, room("A", 10, 10, 11, 11));
  assert.equal(Tools.findDevice(plan, "phone").ip, "");
  assert.equal(plan.rooms[0].cells.size, 36);
});

test("rooms with the same name from the API are told apart", () => {
  const plan = Tools.fromPayload({ name: "p", width: 20, height: 12, devices: [], links: [],
    rooms: [{ name: "A", cells: [[1, 1]] }, { name: "A", cells: [[3, 3]] }] });
  assert.deepEqual(plain(plan.rooms.map((r) => r.name)), ["A", "A (2)"]);
});

// ── walls and resizing ─────────────────────────────────────────────────────

const wall = (op, x0, y0, x1, y1) => ({ op, x0, y0, x1, y1 });
const segments = (plan) => plain(Tools.toPayload(plan).walls);
const box = (plan, name) => plain(Tools.roomBox(plan.rooms.find((r) => r.name === name)));
const resize = (name, x0, y0, x1, y1) => ({ op: "room_resize", name, x0, y0, x1, y1 });

test("walls: straight, joined, snapped from a slanted drag, kept inside the grid", () => {
  const plan = sample();
  assert.ok(Tools.apply(plan, wall("wall_add", 2, 3, 5, 4)).ok);       // slanted -> horizontal
  assert.ok(Tools.apply(plan, wall("wall_add", 8, 3, 5, 3)).ok);       // touches, reversed
  assert.deepEqual(segments(plan), [[2, 3, 8, 3]]);
  assert.ok(Tools.apply(plan, wall("wall_add", 4, -5, 4, 999)).ok);
  assert.deepEqual(segments(plan), [[4, 0, 4, plan.height], [2, 3, 8, 3]]);
  assert.equal(Tools.apply(plan, wall("wall_add", 3, 3, 3, 3)).error, "bad_wall");
  assert.equal(plan.rooms[0].cells.size, 36, "walls do not change rooms");
});

test("walls: any part can be erased; erasing nothing is refused", () => {
  const plan = sample();
  Tools.apply(plan, wall("wall_add", 1, 2, 9, 2));
  assert.ok(Tools.apply(plan, wall("wall_erase", 4, 2, 6, 2)).ok);
  assert.deepEqual(segments(plan), [[1, 2, 4, 2], [6, 2, 9, 2]]);
  assert.equal(Tools.apply(plan, wall("wall_erase", 4, 2, 5, 2)).error, "no_wall");
  assert.equal(Tools.apply(plan, wall("wall_erase", 1, 7, 9, 7)).error, "no_wall");
});

test("walls: survive a payload round trip and a clone; old plans have none", () => {
  const plan = sample();
  Tools.apply(plan, wall("wall_add", 1, 1, 1, 6));
  const body = plain(Tools.toPayload(plan));
  assert.deepEqual(segments(Tools.fromPayload(body)), [[1, 1, 1, 6]]);
  const copy = Tools.clone(plan);
  Tools.apply(copy, wall("wall_erase", 1, 1, 1, 6));
  assert.deepEqual(segments(plan), [[1, 1, 1, 6]]);
  delete body.walls;
  assert.deepEqual(segments(Tools.fromPayload(body)), []);
});

test("walls and resizing are for people, not the AI", () => {
  const plan = sample();
  assert.equal(Tools.applyAi(plan, wall("wall_add", 1, 1, 5, 1)).error, "not_allowed");
  assert.equal(Tools.applyAi(plan, resize("A", 1, 1, 9, 9)).error, "not_allowed");
});

test("resize: grows and shrinks a room on every side", () => {
  const plan = sample();                                   // A = 1..6, devices at 2,2 and 4,4
  assert.ok(Tools.apply(plan, resize("A", 1, 1, 10, 8)).ok);
  assert.deepEqual(box(plan, "A"), { x0: 1, y0: 1, x1: 10, y1: 8 });
  assert.equal(plan.rooms[0].cells.size, 80);
  assert.ok(Tools.apply(plan, resize("A", 2, 2, 5, 5)).ok);
  assert.equal(plan.rooms[0].cells.size, 16);
  assert.equal(plan.devices.length, 2);
});

test("resize: never cuts off a device, never takes another room's cells", () => {
  const plan = sample();
  assert.equal(Tools.apply(plan, resize("A", 1, 1, 3, 6)).error, "device_in_way");
  assert.equal(plan.rooms[0].cells.size, 36, "unchanged");
  assert.ok(Tools.apply(plan, room("B", 9, 1, 12, 6)).ok);
  assert.ok(Tools.apply(plan, resize("A", 1, 1, 11, 6)).ok);
  assert.equal(box(plan, "A").x1, 8, "stops at the neighbour");
  assert.equal(plan.rooms[1].cells.size, 24);
  assert.equal(Tools.apply(plan, resize("A", 1, 1, 12, 6)).error, "occupied");
});

test("resize: stays inside the outer wall and refuses nonsense", () => {
  const plan = sample();
  assert.ok(Tools.apply(plan, resize("A", -9, -9, 999, 999)).ok);
  assert.deepEqual(box(plan, "A"), { x0: 1, y0: 1, x1: plan.width - 2, y1: plan.height - 2 });
  assert.equal(Tools.apply(plan, resize("A", 5, 1, 2, 6)).error, "bad_resize");
  assert.equal(Tools.apply(plan, resize("nobody", 1, 1, 2, 2)).error, "bad_op");
  assert.equal(Tools.apply(plan, resize("A", 1.5, 1, 6, 6)).error, "bad_op");
});

// ── doors ──────────────────────────────────────────────────────────────────

const door = (x, y, dir) => ({ op: "door_toggle", x, y, dir });
const doors = (plan) => plain(Tools.toPayload(plan).doors);

test("door: on a room outline, toggled by a second click", () => {
  const plan = sample();                                   // A = cells 1..6
  assert.ok(Tools.apply(plan, door(7, 3, "v")).ok);        // right outline
  assert.ok(Tools.apply(plan, door(3, 1, "h")).ok);        // top outline
  assert.deepEqual(doors(plan), [[3, 1, "h"], [7, 3, "v"]]);
  assert.ok(Tools.apply(plan, door(7, 3, "v")).ok);
  assert.deepEqual(doors(plan), [[3, 1, "h"]]);
});

test("door: refused without a wall or away from every room", () => {
  const plan = sample();
  assert.equal(Tools.apply(plan, door(3, 3, "h")).error, "door_no_wall");    // open floor
  assert.equal(Tools.apply(plan, door(15, 15, "v")).error, "door_no_wall");
  Tools.apply(plan, wall("wall_add", 14, 14, 18, 14));                       // wall in the open
  assert.equal(Tools.apply(plan, door(15, 14, "h")).error, "door_no_wall");
  assert.equal(Tools.apply(plan, door(3, 3, "x")).error, "bad_op");
  Tools.apply(plan, wall("wall_add", 1, 3, 6, 3));                           // wall inside A
  assert.ok(Tools.apply(plan, door(3, 3, "h")).ok);
});

test("door: goes away with its wall or its room", () => {
  const plan = sample();
  Tools.apply(plan, wall("wall_add", 1, 3, 6, 3));
  Tools.apply(plan, door(3, 3, "h"));
  Tools.apply(plan, door(7, 5, "v"));
  assert.ok(Tools.apply(plan, wall("wall_erase", 3, 3, 4, 3)).ok);
  assert.deepEqual(doors(plan), [[7, 5, "v"]]);
  assert.ok(Tools.apply(plan, { op: "room_delete", name: "A" }).ok);
  assert.deepEqual(doors(plan), []);
});

test("door: travels with the side of a resized room", () => {
  const plan = sample();
  for (const d of [door(7, 3, "v"), door(1, 4, "v"), door(2, 7, "h"), door(5, 1, "h")]) {
    assert.ok(Tools.apply(plan, d).ok);
  }
  assert.ok(Tools.apply(plan, resize("A", 1, 1, 10, 9)).ok);
  assert.deepEqual(doors(plan), [[5, 1, "h"], [11, 3, "v"], [1, 4, "v"], [2, 10, "h"]]
    .sort((a, b) => a[1] - b[1] || a[0] - b[0]));
});

test("door: payload round trip, clone, old plans, and not for the AI", () => {
  const plan = sample();
  Tools.apply(plan, door(7, 3, "v"));
  const body = plain(Tools.toPayload(plan));
  assert.deepEqual(doors(Tools.fromPayload(body)), [[7, 3, "v"]]);
  const copy = Tools.clone(plan);
  Tools.apply(copy, door(7, 3, "v"));
  assert.deepEqual(doors(plan), [[7, 3, "v"]]);
  delete body.doors;
  assert.deepEqual(doors(Tools.fromPayload(body)), []);
  assert.equal(Tools.applyAi(plan, door(7, 4, "v")).error, "not_allowed");
});

// ── moving and placing devices ─────────────────────────────────────────────

const move = (id, x, y) => ({ op: "device_move", id, x, y });
const found = (ip, over = {}) => ({ ip, name: "", mac: "", gateway: false, self: false, ...over });

test("move: a device goes to a free cell in a room and keeps its cables", () => {
  const plan = sample();
  assert.ok(Tools.apply(plan, move("phone", 6, 6)).ok);
  const phone = Tools.findDevice(plan, "phone");
  assert.deepEqual([phone.x, phone.y], [6, 6]);
  assert.equal(plan.links.length, 1);
  assert.ok(Tools.apply(plan, move("phone", 6, 6)).ok, "staying put is fine");
});

test("move: refused outside rooms, onto another device, or for the AI", () => {
  const plan = sample();
  assert.equal(Tools.apply(plan, move("phone", 12, 12)).error, "outside_room");
  assert.equal(Tools.apply(plan, move("phone", 2, 2)).error, "occupied");
  assert.equal(Tools.apply(plan, move("ghost", 3, 3)).error, "bad_op");
  assert.equal(Tools.applyAi(plan, move("phone", 3, 3)).error, "not_allowed");
  assert.deepEqual([Tools.findDevice(plan, "phone").x, Tools.findDevice(plan, "phone").y], [4, 4]);
});

test("found devices get readable, free ids", () => {
  const plan = sample();
  assert.equal(Tools.idFor(plan, found("192.168.1.35")), "device-35");
  assert.equal(Tools.idFor(plan, found("192.168.1.1", { gateway: true })), "router-2");
  assert.equal(Tools.idFor(plan, found("192.168.1.9", { self: true })), "this-pc");
  assert.equal(Tools.idFor(plan, found("192.168.1.7", { name: "LAPTOP-AB12.local" })), "laptop-ab12");
  for (const name of ["--", "x".repeat(80), "ไอแพด", "<img>"]) {
    assert.match(Tools.idFor(plan, found("10.0.0.5", { name })), /^[a-z0-9][a-z0-9-]{0,30}$/);
  }
});

test("placing a found device creates it with its address", () => {
  const plan = sample();
  const op = Tools.placeOp(plan, found("192.168.1.35"), 3, 3);
  assert.ok(Tools.apply(plan, op).ok);
  const device = Tools.findDevice(plan, "device-35");
  assert.deepEqual([device.ip, device.type, device.sleeps, device.x, device.y],
    ["192.168.1.35", "laptop", true, 3, 3]);
  const router = Tools.placeOp(plan, found("192.168.1.1", { gateway: true }), 5, 5);
  assert.equal(router.type, "router");
});

test("placing a found device onto a device gives it the address", () => {
  const plan = sample();
  assert.ok(Tools.apply(plan, Tools.placeOp(plan, found("192.168.1.35"), 4, 4)).ok);
  assert.equal(plan.devices.length, 2);
  assert.equal(Tools.findDevice(plan, "phone").ip, "192.168.1.35");
});

test("placing outside a room is refused", () => {
  const plan = sample();
  const op = Tools.placeOp(plan, found("192.168.1.35"), 12, 12);
  assert.equal(Tools.apply(plan, op).error, "outside_room");
  assert.equal(plan.devices.length, 2);
});

// ── walls follow the room ──────────────────────────────────────────────────
// sample(): room A = cells 1..6, so its outline runs on grid lines 1 and 7.

const withWalls = (...lines) => {
  const plan = sample();
  for (const [x0, y0, x1, y1] of lines) {
    assert.ok(Tools.apply(plan, wall("wall_add", x0, y0, x1, y1)).ok);
  }
  return plan;
};

test("shrink: a partition is cut to the new size", () => {
  const plan = withWalls([1, 3, 7, 3], [5, 1, 5, 7]);
  assert.ok(Tools.apply(plan, resize("A", 1, 1, 5, 5)).ok);     // outline now 1..6
  assert.deepEqual(segments(plan), [[5, 1, 5, 6], [1, 3, 6, 3]]);
});

test("shrink: a wall wholly in the cut-off part disappears", () => {
  const plan = withWalls([6, 5, 6, 7]);
  assert.ok(Tools.apply(plan, resize("A", 1, 1, 4, 6)).ok);
  assert.deepEqual(segments(plan), []);
});

test("shrink and grow: a wall drawn along a side travels with that side", () => {
  const plan = withWalls([7, 1, 7, 7]);
  assert.ok(Tools.apply(plan, resize("A", 1, 1, 4, 6)).ok);
  assert.deepEqual(segments(plan), [[5, 1, 5, 7]]);
  assert.ok(Tools.apply(plan, resize("A", 1, 1, 9, 6)).ok);
  assert.deepEqual(segments(plan), [[10, 1, 10, 7]]);
});

test("shrink: the overshoot of a wall along the moved side is removed", () => {
  const plan = withWalls([7, 0, 7, 10]);                        // sticks out both ends
  assert.ok(Tools.apply(plan, resize("A", 1, 1, 4, 6)).ok);
  assert.deepEqual(segments(plan), [[5, 1, 5, 7]]);
});

test("shrink from a corner: the wall along the side is also shortened", () => {
  const plan = withWalls([7, 1, 7, 7]);
  assert.ok(Tools.apply(plan, resize("A", 1, 1, 4, 4)).ok);
  assert.deepEqual(segments(plan), [[5, 1, 5, 5]]);
});

test("shrink: walls elsewhere and walls of a neighbour room stay", () => {
  const plan = withWalls([15, 15, 20, 15], [10, 2, 10, 5]);
  assert.ok(Tools.apply(plan, room("B", 8, 1, 12, 6)).ok);
  assert.ok(Tools.apply(plan, resize("A", 1, 1, 4, 6)).ok);
  assert.deepEqual(segments(plan), [[10, 2, 10, 5], [15, 15, 20, 15]]);
});

test("a refused resize leaves the walls alone", () => {
  const plan = withWalls([5, 1, 5, 7]);
  assert.equal(Tools.apply(plan, resize("A", 1, 1, 3, 6)).error, "device_in_way");
  assert.deepEqual(segments(plan), [[5, 1, 5, 7]]);
});

test("erasing area or a room removes the walls left in the open", () => {
  const erased = withWalls([5, 2, 5, 6], [10, 10, 14, 10], [20, 2, 22, 2]);
  assert.ok(Tools.apply(erased, { op: "erase", x0: 9, y0: 9, x1: 15, y1: 11 }).ok);
  assert.deepEqual(segments(erased), [[5, 2, 5, 6], [20, 2, 22, 2]]);
  assert.ok(Tools.apply(erased, { op: "room_delete", name: "A" }).ok);
  assert.deepEqual(segments(erased), [[20, 2, 22, 2]]);
});

test("one click removes a wall only up to the next crossing", () => {
  const plan = withWalls([2, 3, 12, 3], [4, 1, 4, 6]);
  const click = (x, y, dir) => ({ op: "wall_erase_run", x, y, dir });
  assert.ok(Tools.apply(plan, click(9, 3, "h")).ok);            // the part past the outline
  assert.deepEqual(segments(plan), [[4, 1, 4, 6], [2, 3, 7, 3]]);
  assert.ok(Tools.apply(plan, click(2, 3, "h")).ok);            // up to the crossing wall
  assert.deepEqual(segments(plan), [[4, 1, 4, 6], [4, 3, 7, 3]]);
  assert.equal(Tools.apply(plan, click(15, 3, "h")).error, "no_wall");
  assert.equal(Tools.apply(plan, click(1, 1, "z")).error, "bad_op");
  assert.equal(Tools.applyAi(plan, click(4, 3, "h")).error, "not_allowed");
});
