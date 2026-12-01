/**
 * floor-editor.js — the "Building & floors" page: list, draw, save the user's plans.
 *
 * Every change goes through FloorTools.apply() (floor-tools.js); this file only
 * turns clicks into operations and draws the result.  The AI picture draft is
 * replayed through the same tools, one operation at a time.
 *
 * Security (D19): textContent / DOM APIs only.
 */
(function () {
  "use strict";

  const Tools = window.FloorTools;
  const NS = "http://www.w3.org/2000/svg";
  const CELL = 20;
  const API = "/api/v1/floorplans";
  const DRAFT_TIMEOUT_MS = 200000;
  const REPLAY_MS = 350;         // pause between AI operations
  const REPLAY_TOTAL_MS = 3000;  // longest replay when there are many operations
  const MAX_PICTURE_SIDE = 1600; // sent to the AI
  const MAX_TRACE_SIDE = 2400;
  const SHORT = { router: "RT", switch: "SW", ap: "AP", server: "SV", pc: "PC", laptop: "NB",
                  tablet: "TB", phone: "PH", printer: "PR", camera: "CM" };

  const $ = (id) => document.getElementById(id);
  const tr = (key) => (typeof window.t === "function" ? window.t(key) : key);

  let ai = null;            // name of the connected picture AI, or null
  let listed = [];
  let edit = null;          // editing state, null while the list is shown
  let confirmDelete = "";   // floor id waiting for a second click
  let lan = { devices: [], busy: false, error: "" };   // last network search

  function el(tag, props, ...kids) {
    const node = Object.assign(document.createElement(tag), props || {});
    node.append(...kids);
    return node;
  }

  function svg(tag, attrs, parent) {
    const node = document.createElementNS(NS, tag);
    for (const k in attrs) node.setAttribute(k, attrs[k]);
    parent.appendChild(node);
    return node;
  }

  function say(text, good) {
    const box = $("feMsg");
    box.hidden = !text;
    box.textContent = text || "";
    box.className = "fe-msg " + (good ? "ok" : "bad");
  }

  const relink = () => { if (window.appLinks) window.appLinks.redraw(); };

  // ── list ──────────────────────────────────────────────────────────────────

  async function loadList() {
    const rows = $("feRows");
    try {
      const { data } = await window.apiFetch(API);
      listed = data.plans;
      ai = data.image_draft ? data.ai : null;
      renderList();
    } catch (err) {
      rows.replaceChildren(el("div", { className: "fe-row fe-muted",
        textContent: tr("msg.load_failed") + err.message }));
    }
  }

  function renderList() {
    const rows = $("feRows");
    if (!listed.length) {
      rows.replaceChildren(el("div", { className: "fe-row fe-muted", textContent: tr("floor.none") }));
      relink();
      return;
    }
    rows.replaceChildren(...listed.map((p) => {
      const meta = p.broken ? tr("floor.broken")
        : p.rooms + " " + tr("floor.rooms_unit") + " · " + p.devices + " " + tr("floor.devices_unit");
      const view = el("a", { className: "btn", textContent: tr("floor.view"),
        href: "app.html?floor=" + encodeURIComponent(p.id) });
      const change = el("button", { className: "btn", type: "button", textContent: tr("floor.edit") });
      change.onclick = () => openExisting(p.id);
      const remove = el("button", { className: "btn danger", type: "button",
        textContent: tr(confirmDelete === p.id ? "floor.confirm_delete" : "btn.delete") });
      remove.onclick = () => removePlan(p.id);
      const row = el("div", { className: "fe-row" },
        el("span", { className: "fe-grow", textContent: p.name }),
        el("span", { className: "fe-muted", textContent: meta }));
      if (!p.broken) row.append(view, change);
      row.append(remove);
      return row;
    }));
    relink();
  }

  async function removePlan(id) {
    if (confirmDelete !== id) { confirmDelete = id; renderList(); return; }
    confirmDelete = "";
    try {
      await window.apiDelete(API + "/" + encodeURIComponent(id));
    } catch (err) {
      alert(tr("msg.delete_failed") + err.message);
    }
    loadList();
  }

  // ── editor open / close ───────────────────────────────────────────────────

  function openEditor(floorId, plan) {
    edit = { floorId, plan, undo: [], tool: "room", room: "", picked: "", linkFrom: "",
             drag: null, busy: false, way: "draw" };
    $("feListBox").hidden = true;
    $("feAdd").hidden = true;
    $("feEditor").hidden = false;
    $("feName").value = plan.name;
    $("feFile").value = "";
    $("feConsent").checked = false;
    say("");
    render();
    scanNetwork();
  }

  async function openExisting(id) {
    try {
      const { data } = await window.apiFetch(API + "/" + encodeURIComponent(id));
      openEditor(id, Tools.fromPayload(data.plan));
    } catch (err) {
      alert(tr("msg.load_failed") + err.message);
    }
  }

  function closeEditor() {
    edit = null;
    $("feEditor").hidden = true;
    $("feListBox").hidden = false;
    $("feAdd").hidden = false;
    loadList();
  }

  // ── devices found on the network ──────────────────────────────────────────

  const SCAN_TIMEOUT_MS = 40000;
  const DRAG_START_PX = 6;

  async function scanNetwork() {
    if (lan.busy) return;
    lan.busy = true;
    lan.error = "";
    renderFound();
    try {
      const { data } = await window.apiPost(API + "/lan-scan", {}, { timeoutMs: SCAN_TIMEOUT_MS });
      lan.devices = data.devices;
    } catch (err) {
      lan.error = tr("floor.scan_failed") + " " + err.message;
    } finally {
      lan.busy = false;
      if (edit) render();
    }
  }

  const foundLabel = (d) => d.name.split(".")[0]
    || tr(d.gateway ? "floor.found_router" : d.self ? "floor.found_self" : "floor.found_device");

  /** Put a found device on the cell under the pointer; false if not on the grid. */
  function placeAt(found, event) {
    const under = document.elementFromPoint(event.clientX, event.clientY);
    if (!under || !$("feCanvas").contains(under)) return false;
    const [x, y] = cellAt(event);
    const op = Tools.placeOp(edit.plan, found, x, y);
    if (run(op)) { edit.picked = op.id; render(); }
    return true;
  }

  /** Drag a list entry onto the plan; a plain click arms it for the next click. */
  function grabFound(found, event) {
    if (!edit || edit.busy || event.button > 0) return;
    event.preventDefault();
    const start = [event.clientX, event.clientY];
    let ghost = null;
    const move = (e) => {
      if (!ghost && Math.hypot(e.clientX - start[0], e.clientY - start[1]) < DRAG_START_PX) return;
      if (!ghost) {
        ghost = el("div", { className: "fe-ghost", textContent: foundLabel(found) + " " + found.ip });
        document.body.append(ghost);
      }
      ghost.style.left = e.clientX + 12 + "px";
      ghost.style.top = e.clientY + 12 + "px";
    };
    const end = (e) => {
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", end);
      document.removeEventListener("pointercancel", end);
      const dragged = !!ghost;
      if (ghost) ghost.remove();
      if (!edit || e.type === "pointercancel") return;
      if (dragged) { placeAt(found, e); return; }
      armFound(found);
    };
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", end);
    document.addEventListener("pointercancel", end);
  }

  function armFound(found) {
    edit.placing = edit.placing && edit.placing.ip === found.ip ? null : found;
    say(edit.placing ? tr("floor.place_now") + " " + found.ip : "", true);
    render();
  }

  function renderFound() {
    if (!edit) return;
    $("feScan").disabled = lan.busy;
    $("feScan").textContent = tr(lan.busy ? "floor.scanning" : "floor.scan");
    $("feIpList").replaceChildren(...lan.devices.map((d) => new Option(foundLabel(d), d.ip)));
    const box = $("feFound");
    if (lan.error || !lan.devices.length) {
      const text = lan.error || tr(lan.busy ? "floor.scanning" : "floor.found_none");
      box.replaceChildren(el("div", { className: "fe-row fe-muted", textContent: text }));
      return;
    }
    box.replaceChildren(...lan.devices.map((d) => {
      const used = edit.plan.devices.find((p) => p.ip === d.ip);
      const armed = edit.placing && edit.placing.ip === d.ip;
      const row = el("button", { type: "button",
          className: "fe-row fe-found" + (armed ? " on" : "") + (used ? " used" : ""),
          disabled: !!used, title: d.mac },
        el("span", { className: "fe-grow", textContent: foundLabel(d) }),
        el("span", { className: "fe-muted",
          textContent: used ? tr("floor.found_placed") + " " + used.id : d.ip }));
      if (!used) {
        row.onpointerdown = (e) => grabFound(d, e);
        // Keyboard activation sends a click with no pointer events before it.
        row.onclick = (e) => { if (e.detail === 0) armFound(d); };
      }
      return row;
    }));
  }

  // ── operations ────────────────────────────────────────────────────────────

  /** Apply one tool operation with undo; shows the reason when it is refused. */
  function run(op) {
    if (!edit || edit.busy) return false;
    const before = Tools.clone(edit.plan);
    const result = Tools.apply(edit.plan, op);
    if (result.ok) {
      edit.undo.push(before);
      if (edit.undo.length > 50) edit.undo.shift();
      say("");
    } else {
      say(tr("floor.err_" + result.error), false);
    }
    render();
    return result.ok;
  }

  function undo() {
    if (!edit || edit.busy || !edit.undo.length) return;
    edit.plan = edit.undo.pop();
    edit.plan.name = $("feName").value;
    edit.room = edit.picked = edit.linkFrom = "";
    edit.placing = null;
    say("");
    render();
  }

  function nextName(prefix, taken, joiner) {
    let n = 1;
    while (taken(prefix + joiner + n)) n++;
    return prefix + joiner + n;
  }

  function cellAt(event) {
    const canvas = $("feCanvas");
    const point = canvas.createSVGPoint();
    point.x = event.clientX;
    point.y = event.clientY;
    const at = point.matrixTransform(canvas.getScreenCTM().inverse());
    const clamp = (v, size) => Math.max(1, Math.min(size - 2, Math.floor(v / CELL)));
    return [clamp(at.x, edit.plan.width), clamp(at.y, edit.plan.height)];
  }

  /** Pointer position in grid units (fractions kept). */
  function gridPoint(event) {
    const canvas = $("feCanvas");
    const point = canvas.createSVGPoint();
    point.x = event.clientX;
    point.y = event.clientY;
    const at = point.matrixTransform(canvas.getScreenCTM().inverse());
    return [at.x / CELL, at.y / CELL];
  }

  /** The grid corner nearest to the pointer (walls run between corners). */
  const cornerAt = (event) => gridPoint(event).map((v) => Math.round(v));

  const isWallTool = (tool) => tool === "wall" || tool === "wall_erase";

  const dragOp = () => ({
    x0: edit.drag.a[0], y0: edit.drag.a[1], x1: edit.drag.b[0], y1: edit.drag.b[1],
  });

  /** The dragged wall, forced straight along its longer direction. */
  function straight(op) {
    return Math.abs(op.x1 - op.x0) >= Math.abs(op.y1 - op.y0)
      ? Object.assign(op, { y1: op.y0 }) : Object.assign(op, { x1: op.x0 });
  }

  // ── resizing ──────────────────────────────────────────────────────────────

  const GRAB = 0.7;   // how close (in cells) the pointer must be to take a side

  /** Which sides of *box* the pointer holds, or null. */
  function sidesAt(box, [px, py]) {
    const left = box.x0, right = box.x1 + 1, top = box.y0, bottom = box.y1 + 1;
    if (px < left - GRAB || px > right + GRAB || py < top - GRAB || py > bottom + GRAB) return null;
    const near = (a, b) => Math.abs(a - b) <= GRAB;
    const sides = {};
    if (near(px, right)) sides.x1 = true; else if (near(px, left)) sides.x0 = true;
    if (near(py, bottom)) sides.y1 = true; else if (near(py, top)) sides.y0 = true;
    return Object.keys(sides).length ? sides : null;
  }

  function resizedBox(drag, [px, py]) {
    const box = Object.assign({}, drag.from);
    if (drag.sides.x0) box.x0 = Math.min(Math.round(px), box.x1);
    if (drag.sides.x1) box.x1 = Math.max(Math.round(px) - 1, box.x0);
    if (drag.sides.y0) box.y0 = Math.min(Math.round(py), box.y1);
    if (drag.sides.y1) box.y1 = Math.max(Math.round(py) - 1, box.y0);
    box.x0 = Math.max(1, box.x0); box.y0 = Math.max(1, box.y0);
    box.x1 = Math.min(edit.plan.width - 2, box.x1); box.y1 = Math.min(edit.plan.height - 2, box.y1);
    return box;
  }

  const selectedRoom = () => edit.plan.rooms.find((r) => r.name === edit.room);

  const cursorFor = (sides) => {
    if (!sides) return "default";
    const x = sides.x0 || sides.x1, y = sides.y0 || sides.y1;
    if (x && y) return (!!sides.x0 === !!sides.y0) ? "nwse-resize" : "nesw-resize";
    return x ? "ew-resize" : "ns-resize";
  };

  /** Select tool: take a side of the selected room, or select another room. */
  function startSelect(event) {
    const point = gridPoint(event);
    let room = selectedRoom();
    let sides = room && sidesAt(Tools.roomBox(room), point);
    if (!sides) {
      const [x, y] = cellAt(event);
      const index = Tools.roomIndexAt(edit.plan, x, y);
      room = index < 0 ? null : edit.plan.rooms[index];
      edit.room = room ? room.name : "";
      sides = room && sidesAt(Tools.roomBox(room), point);
    }
    if (room && sides) {
      const from = Tools.roomBox(room);
      edit.drag = { resize: true, sides, from, box: from };
      $("feCanvas").setPointerCapture(event.pointerId);
    }
    render();
  }

  function finishDrag() {
    if (edit.drag.move) {
      const { move, a, b } = edit.drag;
      edit.drag = null;
      edit.picked = move;
      if (a[0] !== b[0] || a[1] !== b[1]) {
        run({ op: "device_move", id: move, x: b[0], y: b[1] });
      }
      render();
      return;
    }
    if (edit.drag.resize) {
      const { box, from } = edit.drag;
      edit.drag = null;
      if (["x0", "y0", "x1", "y1"].some((k) => box[k] !== from[k])) {
        run(Object.assign({ op: "room_resize", name: edit.room }, box));
      } else {
        render();
      }
      return;
    }
    const rect = dragOp();
    const clicked = edit.drag.click;
    edit.drag = null;
    if (isWallTool(edit.tool)) {
      const line = straight(rect);
      const still = line.x0 === line.x1 && line.y0 === line.y1;
      if (edit.tool === "wall_erase" && still) {
        const near = unitNear(clicked);
        run({ op: "wall_erase_run", x: near.x0, y: near.y0,
              dir: near.y0 === near.y1 ? "h" : "v" });
      } else if (still) {
        say(tr("floor.err_bad_wall"), false);       // a click draws nothing: say why
        render();
      } else {
        run(Object.assign({ op: edit.tool === "wall" ? "wall_add" : "wall_erase" }, line));
      }
      return;
    }
    if (edit.tool === "erase") { run(Object.assign({ op: "erase" }, rect)); return; }
    const name = edit.room
      || nextName(tr("floor.room_word"), (n) => edit.plan.rooms.some((r) => r.name === n), " ");
    run(Object.assign({ op: "room", name }, rect));
    edit.room = "";
    render();
  }

  /** The one-cell wall piece closest to a clicked point. */
  function unitNear([px, py]) {
    const dx = Math.abs(px - Math.round(px));      // distance to a vertical grid line
    const dy = Math.abs(py - Math.round(py));
    if (dy <= dx) {
      const x = Math.floor(px), y = Math.round(py);
      return { x0: x, y0: y, x1: x + 1, y1: y };
    }
    const x = Math.round(px), y = Math.floor(py);
    return { x0: x, y0: y, x1: x, y1: y + 1 };
  }

  function tap(x, y) {
    const here = Tools.deviceAt(edit.plan, x, y);
    if (edit.tool === "link") {
      if (!here) { say(tr("floor.pick_device"), false); return; }
      if (!edit.linkFrom) {
        edit.linkFrom = here.id;
        say(tr("floor.link_from") + " " + here.id, true);
        render();
        return;
      }
      const from = edit.linkFrom;
      edit.linkFrom = "";
      run({ op: "link_add", from, to: here.id });
      return;
    }
    if (here) { edit.picked = here.id; render(); return; }
    const id = nextName("device", (n) => Tools.findDevice(edit.plan, n), "-");
    if (run({ op: "device_add", id, type: "laptop", x, y })) { edit.picked = id; render(); }
  }

  // ── drawing ───────────────────────────────────────────────────────────────

  function drawCanvas() {
    const canvas = $("feCanvas");
    const plan = edit.plan;
    // Markers keep a readable size on large (traced) grids.
    const k = Math.max(1, Math.max(plan.width, plan.height * 4 / 3) / Tools.WIDTH * 0.8);
    canvas.setAttribute("viewBox", "0 0 " + plan.width * CELL + " " + plan.height * CELL);
    canvas.replaceChildren();
    for (let x = 0; x <= plan.width; x++) {
      svg("line", { x1: x * CELL, y1: 0, x2: x * CELL, y2: plan.height * CELL, class: "fe-gl" }, canvas);
    }
    for (let y = 0; y <= plan.height; y++) {
      svg("line", { x1: 0, y1: y * CELL, x2: plan.width * CELL, y2: y * CELL, class: "fe-gl" }, canvas);
    }
    const SIDES = [[0, -1, 0, 0, 1, 0], [0, 1, 0, 1, 1, 1], [-1, 0, 0, 0, 0, 1], [1, 0, 1, 0, 1, 1]];
    plan.rooms.forEach((room) => {
      const points = [...room.cells].map((c) => c.split(",").map(Number));
      for (const [x, y] of points) {
        svg("rect", { x: x * CELL, y: y * CELL, width: CELL, height: CELL,
          class: room.name === edit.room ? "fe-cell sel" : "fe-cell" }, canvas);
        for (const [dx, dy, ax, ay, bx, by] of SIDES) {
          if (!room.cells.has((x + dx) + "," + (y + dy))) {
            svg("line", { x1: (x + ax) * CELL, y1: (y + ay) * CELL,
              x2: (x + bx) * CELL, y2: (y + by) * CELL, class: "fe-wall" }, canvas);
          }
        }
      }
      const top = Math.min(...points.map((p) => p[1]));
      const row = points.filter((p) => p[1] === top);
      const centre = row.reduce((sum, p) => sum + p[0] + 0.5, 0) / row.length;
      svg("text", { x: centre * CELL, y: top * CELL + 14 * k, class: "fe-room-name",
        "font-size": 12 * k }, canvas).textContent = room.name;
    });
    for (const [x0, y0, x1, y1] of Tools.wallSegments(plan.walls)) {
      svg("line", { x1: x0 * CELL, y1: y0 * CELL, x2: x1 * CELL, y2: y1 * CELL,
        class: "fe-userwall" }, canvas);
    }
    for (const unit of plan.doors) {
      const [dir, x, y] = unit.split(",");
      const across = dir === "h";
      svg("rect", {
        x: Number(x) * CELL + (across ? 3 : -3), y: Number(y) * CELL + (across ? -3 : 3),
        width: across ? CELL - 6 : 6, height: across ? 6 : CELL - 6, class: "fe-door",
      }, canvas);
    }
    for (const link of plan.links) {
      const a = Tools.findDevice(plan, link.from);
      const b = Tools.findDevice(plan, link.to);
      svg("path", { class: "fe-cable",
        d: "M" + (a.x + 0.5) * CELL + " " + (a.y + 0.5) * CELL
           + "H" + (b.x + 0.5) * CELL + "V" + (b.y + 0.5) * CELL }, canvas);
    }
    for (const d of plan.devices) {
      const on = d.id === edit.picked || d.id === edit.linkFrom;
      const group = svg("g", { class: on ? "fe-dev sel" : "fe-dev" }, canvas);
      const cx = (d.x + 0.5) * CELL;
      const cy = (d.y + 0.5) * CELL;
      svg("circle", { cx, cy, r: (on ? 12 : 10) * k }, group);
      svg("text", { x: cx, y: cy + 3 * k, class: "code", "font-size": 8 * k }, group)
        .textContent = SHORT[d.type] || "?";
      svg("text", { x: cx, y: cy + 20 * k, class: "name", "font-size": 9 * k }, group)
        .textContent = d.id;
    }
    const room = edit.tool === "select" && selectedRoom();
    if (room) {
      const box = edit.drag && edit.drag.resize ? edit.drag.box : Tools.roomBox(room);
      const left = box.x0 * CELL, top = box.y0 * CELL;
      const wide = (box.x1 - box.x0 + 1) * CELL, high = (box.y1 - box.y0 + 1) * CELL;
      svg("rect", { x: left, y: top, width: wide, height: high, class: "fe-select" }, canvas);
      for (const fx of [0, 0.5, 1]) {
        for (const fy of [0, 0.5, 1]) {
          if (fx === 0.5 && fy === 0.5) continue;
          svg("rect", { x: left + wide * fx - 5 * k, y: top + high * fy - 5 * k,
            width: 10 * k, height: 10 * k, class: "fe-handle" }, canvas);
        }
      }
    }
    if (edit.drag && edit.drag.move) {
      const [mx, my] = edit.drag.b;
      svg("circle", { cx: (mx + 0.5) * CELL, cy: (my + 0.5) * CELL, r: 11 * k,
        class: "fe-moving" }, canvas);
    } else if (edit.drag && !edit.drag.resize && isWallTool(edit.tool)) {
      const line = straight(dragOp());
      svg("line", { x1: line.x0 * CELL, y1: line.y0 * CELL, x2: line.x1 * CELL, y2: line.y1 * CELL,
        class: edit.tool === "wall" ? "fe-userwall drag" : "fe-userwall drag erase" }, canvas);
    } else if (edit.drag && !edit.drag.resize) {
      const { x0, y0, x1, y1 } = dragOp();
      svg("rect", { x: Math.min(x0, x1) * CELL, y: Math.min(y0, y1) * CELL,
        width: (Math.abs(x0 - x1) + 1) * CELL, height: (Math.abs(y0 - y1) + 1) * CELL,
        class: edit.tool === "erase" ? "fe-drag erase" : "fe-drag" }, canvas);
    }
  }

  const emptyRow = (key) => el("div", { className: "fe-row fe-muted", textContent: tr(key) });

  function drawSide() {
    const plan = edit.plan;

    $("feRooms").replaceChildren(...(plan.rooms.length ? plan.rooms.map((room) => {
      const name = el("input", { value: room.name, className: "fe-grow", maxLength: 60 });
      name.setAttribute("aria-label", tr("floor.room_name"));
      name.onchange = () => run({ op: "room_rename", name: room.name, new_name: name.value });
      const pick = el("button", { className: "btn" + (edit.room === room.name ? " on" : ""),
        type: "button", textContent: tr("floor.extend") });
      pick.onclick = () => {
        edit.room = edit.room === room.name ? "" : room.name;
        selectTool("room");
      };
      const remove = el("button", { className: "btn danger", type: "button", textContent: tr("btn.delete") });
      remove.onclick = () => { edit.room = ""; run({ op: "room_delete", name: room.name }); };
      return el("div", { className: "fe-row" }, name, pick, remove);
    }) : [emptyRow("floor.no_rooms")]));

    $("feDevices").replaceChildren(...(plan.devices.length ? plan.devices.map((d) => {
      const row = el("button", { type: "button",
          className: "fe-row fe-pick" + (d.id === edit.picked ? " on" : "") },
        el("b", { textContent: SHORT[d.type] || "?" }),
        el("span", { className: "fe-grow", textContent: d.id }),
        el("span", { className: "fe-muted", textContent: d.ip || tr("floor.no_ip") }));
      row.onclick = () => { edit.picked = d.id; render(); };
      return row;
    }) : [emptyRow("floor.no_devices")]));

    $("feLinks").replaceChildren(...(plan.links.length ? plan.links.map((l) => {
      const remove = el("button", { className: "btn danger", type: "button", textContent: tr("btn.delete") });
      remove.onclick = () => run({ op: "link_delete", from: l.from, to: l.to });
      return el("div", { className: "fe-row" },
        el("span", { className: "fe-grow fe-muted", textContent: l.from + " → " + l.to }), remove);
    }) : [emptyRow("floor.no_links")]));

    const device = Tools.findDevice(plan, edit.picked);
    $("feDeviceCard").hidden = !device;
    if (!device) return;
    $("feDevType").replaceChildren(...Tools.TYPES.map((v) => new Option(tr("floor.type_" + v), v)));
    $("feDevId").value = device.id;
    $("feDevType").value = device.type;
    $("feDevIp").value = device.ip;
    $("feDevSleeps").checked = device.sleeps;
    $("feDevCrit").checked = device.critical;
  }

  function render() {
    if (!edit) return;
    document.querySelectorAll("#feEditor [data-tool]").forEach((b) => {
      b.classList.toggle("on", b.dataset.tool === edit.tool);
      b.setAttribute("aria-pressed", String(b.dataset.tool === edit.tool));
      b.title = tr("floor.tool_" + b.dataset.tool);        // icon buttons: name on hover
    });
    $("feUndo").title = tr("floor.undo");
    document.querySelectorAll("#feEditor [data-way]").forEach((b) =>
      b.classList.toggle("on", b.dataset.way === edit.way));
    $("feImageBox").hidden = $("feAiBox").hidden = edit.way !== "image";
    $("feTrace").disabled = edit.busy || !$("feFile").files.length;
    $("feHint").textContent = tr("floor.tool_" + edit.tool) + " — " + tr("floor.hint_" + edit.tool);
    $("feAiNote").textContent = ai ? tr("floor.ai_connected") + " " + ai : tr("floor.ai_none");
    $("feDraft").disabled = edit.busy || !ai || !$("feFile").files.length || !$("feConsent").checked;
    $("feDraft").textContent = tr(edit.busy ? "floor.drawing" : "floor.draw_ai");
    $("feSave").disabled = edit.busy;
    $("feUndo").disabled = edit.busy || !edit.undo.length;
    drawCanvas();
    drawSide();
    renderFound();
    relink();
  }

  function selectTool(tool) {
    edit.tool = tool;
    edit.linkFrom = "";
    edit.placing = null;
    if (tool !== "room" && tool !== "select") edit.room = "";
    $("feCanvas").style.cursor = tool === "select" ? "default" : "";
    say("");                       // an earlier tool's message no longer applies
    render();
  }

  // ── AI draft ──────────────────────────────────────────────────────────────

  /** Re-encode the picture in the browser: smaller, and camera data (GPS) is dropped. */
  async function pictureBase64(file) {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, MAX_PICTURE_SIDE / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const pen = canvas.getContext("2d");
    pen.fillStyle = "#fff";
    pen.fillRect(0, 0, canvas.width, canvas.height);
    pen.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/jpeg", 0.92).split(",")[1];
  }

  /** Replace the rooms with the operations of a draft, using the editor's own tools. */
  async function replay(session, data) {
    session.undo.push(Tools.clone(session.plan));   // one Undo removes the whole draft
    const kept = Tools.clone(session.plan);         // the person's devices and cables
    session.plan = Object.assign(Tools.newPlan($("feName").value),
      { width: data.width, height: data.height });
    session.room = session.picked = session.linkFrom = "";
    const pause = Math.min(REPLAY_MS, REPLAY_TOTAL_MS / data.ops.length);
    // Replayed one by one so the drawing can be watched.
    for (const op of data.ops) {
      if (edit !== session) return 0;
      Tools.applyAi(session.plan, op);
      render();
      await new Promise((done) => setTimeout(done, pause));
    }
    // Devices keep the same relative place if the grid size changed.
    const sx = data.width / kept.width;
    const sy = data.height / kept.height;
    session.plan.devices = kept.devices.map((d) => Object.assign({}, d,
      { x: Math.floor((d.x + 0.5) * sx), y: Math.floor((d.y + 0.5) * sy) }));
    session.plan.links = kept.links;
    // Walls belong to a grid size; on the same grid they stay where they were.
    if (sx === 1 && sy === 1) {
      session.plan.walls = new Set(kept.walls);
      session.plan.doors = new Set(kept.doors);   // tidy() keeps only those still on a wall
    }
    Tools.tidy(session.plan);           // devices left outside every room are removed
    return kept.devices.length - session.plan.devices.length;
  }

  const removedText = (lost) => (lost ? " · " + tr("floor.devices_removed") + " " + lost : "");

  /** Read the picture's own pixels (no colour conversion, no smoothing). */
  async function picturePixels(file) {
    const bitmap = await createImageBitmap(file,
      { colorSpaceConversion: "none", premultiplyAlpha: "none" });
    const scale = Math.min(1, MAX_TRACE_SIDE / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const pen = canvas.getContext("2d", { willReadFrequently: true });
    pen.imageSmoothingEnabled = false;
    pen.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return pen.getImageData(0, 0, canvas.width, canvas.height);
  }

  /** Trace the lines of the picture: a fixed calculation on this computer. */
  async function traceFromPicture() {
    const session = edit;
    const file = $("feFile").files[0];
    if (!session || session.busy || !file) return;
    session.busy = true;
    render();
    try {
      let pixels;
      try {
        pixels = await picturePixels(file);
      } catch (_err) {
        throw new Error(tr("err.bad_image"));
      }
      let data;
      try {
        data = window.FloorTrace.trace(pixels, {
          skipSurround: $("feOutline").checked,
          roomName: (n) => tr("floor.room_word") + " " + n,
        });
      } catch (_err) {
        throw new Error(tr("floor.trace_none"));
      }
      if (edit !== session) return;
      const lost = await replay(session, data);
      say(tr("floor.traced") + " " + data.rooms + removedText(lost), true);
    } catch (err) {
      if (edit === session) say(err.message, false);
    } finally {
      session.busy = false;
      if (edit === session) render();
    }
  }

  async function draftFromPicture() {
    const session = edit;
    const file = $("feFile").files[0];
    if (!session || session.busy || !file || !$("feConsent").checked) return;
    session.busy = true;
    say(tr("floor.drawing_wait"), true);
    render();
    try {
      let image;
      try {
        image = await pictureBase64(file);
      } catch (_err) {
        throw new Error(tr("err.bad_image"));
      }
      const { data } = await window.apiPost(API + "/draft", { image, consent: true },
        { timeoutMs: DRAFT_TIMEOUT_MS });
      if (edit !== session) return;       // the user left the editor meanwhile
      const lost = await replay(session, data);
      say(tr("floor.drawn") + removedText(lost), true);
    } catch (err) {
      if (edit === session) say(err.message, false);
    } finally {
      session.busy = false;
      if (edit === session) render();
    }
  }

  // ── save ──────────────────────────────────────────────────────────────────

  async function save() {
    if (!edit || edit.busy) return;
    edit.plan.name = $("feName").value;
    const found = Tools.problems(edit.plan);
    if (found.length) {
      say(found.map((p) => (p.id ? p.id + ": " : "") + tr("floor.err_" + p.code)).join(" · "), false);
      return;
    }
    const session = edit;
    session.busy = true;
    render();
    try {
      const body = Tools.toPayload(session.plan);
      if (session.floorId) {
        await window.apiPut(API + "/" + encodeURIComponent(session.floorId), body);
      } else {
        await window.apiPost(API, body);
      }
      if (edit === session) closeEditor();
    } catch (err) {
      if (edit !== session) return;
      const details = Array.isArray(err.details) ? " — " + err.details.join(" · ") : "";
      say(err.message + details, false);
      session.busy = false;
      render();
    }
  }

  // ── wiring ────────────────────────────────────────────────────────────────

  function wire() {
    if (!$("feCanvas")) return;
    $("feAdd").onclick = () => openEditor("", Tools.newPlan(""));
    $("feCancel").onclick = closeEditor;
    $("feUndo").onclick = undo;
    $("feSave").onclick = save;
    $("feName").oninput = () => { if (edit) edit.plan.name = $("feName").value; };
    document.querySelectorAll("#feEditor [data-tool]").forEach((b) => {
      b.onclick = () => selectTool(b.dataset.tool);
    });
    document.querySelectorAll("#feEditor [data-way]").forEach((b) => {
      b.onclick = () => { edit.way = b.dataset.way; render(); };
    });
    $("feFile").onchange = $("feConsent").onchange = render;
    $("feDraft").onclick = draftFromPicture;
    $("feScan").onclick = scanNetwork;
    $("feTrace").onclick = traceFromPicture;

    const canvas = $("feCanvas");
    canvas.onpointerdown = (e) => {
      if (!edit || edit.busy) return;
      // Without this a drag selects the room names, and the next drag becomes a
      // text drag that cancels the pointer half way.
      e.preventDefault();
      const cell = cellAt(e);
      if (edit.placing) {                      // a found device waits to be put down
        const found = edit.placing;
        edit.placing = null;
        placeAt(found, e);
        return;
      }
      const grabbed = (edit.tool === "select" || edit.tool === "device")
        && Tools.deviceAt(edit.plan, cell[0], cell[1]);
      if (grabbed) {                           // drag to move, click to pick
        canvas.setPointerCapture(e.pointerId);
        edit.picked = grabbed.id;
        edit.drag = { move: grabbed.id, a: cell, b: cell };
        render();
        return;
      }
      if (edit.tool === "room" || edit.tool === "erase") {
        canvas.setPointerCapture(e.pointerId);
        edit.drag = { a: cell, b: cell };
        drawCanvas();
      } else if (isWallTool(edit.tool)) {
        canvas.setPointerCapture(e.pointerId);
        const corner = cornerAt(e);
        edit.drag = { a: corner, b: corner, click: gridPoint(e) };
        drawCanvas();
      } else if (edit.tool === "select") {
        startSelect(e);
      } else if (edit.tool === "door") {
        const near = unitNear(gridPoint(e));
        run({ op: "door_toggle", x: near.x0, y: near.y0, dir: near.y0 === near.y1 ? "h" : "v" });
      } else if (edit.tool === "device" || edit.tool === "link") {
        tap(cell[0], cell[1]);        // only these two tools act on a single click
      }
    };
    canvas.onpointermove = (e) => {
      if (!edit) return;
      if (!edit.drag) {
        const room = edit.tool === "select" && selectedRoom();
        if (edit.tool === "select") {
          canvas.style.cursor = cursorFor(room && sidesAt(Tools.roomBox(room), gridPoint(e)));
        }
        return;
      }
      if (edit.drag.resize) edit.drag.box = resizedBox(edit.drag, gridPoint(e));
      else edit.drag.b = isWallTool(edit.tool) ? cornerAt(e) : cellAt(e);
      drawCanvas();
    };
    canvas.onpointerup = () => { if (edit && edit.drag) finishDrag(); };
    canvas.onpointercancel = () => { if (edit) { edit.drag = null; drawCanvas(); } };

    const set = (change) => run(Object.assign({ op: "device_set", id: edit.picked }, change));
    $("feDevId").onchange = () => {
      const next = $("feDevId").value.trim().toLowerCase();
      if (set({ new_id: next })) { edit.picked = next; render(); }
    };
    $("feDevType").onchange = () => set({ type: $("feDevType").value });
    $("feDevIp").onchange = () => set({ ip: $("feDevIp").value });
    $("feDevSleeps").onchange = () => set({ sleeps: $("feDevSleeps").checked });
    $("feDevCrit").onchange = () => set({ critical: $("feDevCrit").checked });
    $("feDevDelete").onclick = () => {
      const id = edit.picked;
      edit.picked = "";
      run({ op: "device_delete", id });
    };
    document.addEventListener("vissanic:langchange", () => {
      if (edit) render(); else renderList();
    });
  }

  /** Called when the page is shown.  Never discards a plan being edited. */
  function show() {
    confirmDelete = "";
    if (edit) render(); else loadList();
  }

  wire();
  window.floorEditor = { show };
}());
