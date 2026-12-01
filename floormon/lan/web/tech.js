/*
 * The field page: IT staff open their work orders on a phone.  The address
 * fragment names what to show (#wo=3 or #d=device-id, as a printed QR does);
 * it gives no right by itself.  Text from the server or from people is only
 * ever written with textContent.
 */
(function () {
  "use strict";

  const WORDS = {
    th: {
      logout: "ออกจากระบบ", login_title: "ใบงานช่าง IT", username: "ชื่อผู้ใช้", password: "รหัสผ่าน", login: "เข้าสู่ระบบ",
      login_note: "สำหรับเจ้าหน้าที่และผู้ดูแล IT บัญชีเจ้าของใช้ที่หน้านี้ไม่ได้", orders: "ใบงานที่เปิดอยู่", none: "ไม่มีใบงานที่เปิดอยู่",
      mine: "ของฉัน", back: "กลับไปรายการ", ticket: "ตั๋ว", place: "ที่", impact: "กระทบ", tools: "ของที่ต้องเตรียม",
      steps: "ขั้นตอน", risk: "ขั้นเสี่ยง ต้องได้รับอนุมัติ", ask: "ขออนุมัติ", reason: "เหตุผลที่ขอ", asked: "ส่งคำขอแล้ว",
      a_pending: "รออนุมัติ", a_approved: "อนุมัติแล้ว ทำได้", a_rejected: "ไม่อนุมัติ", a_expired: "คำขอหมดอายุ", a_used: "ใช้แล้ว", a_cancelled: "ยกเลิก",
      report: "บันทึกหน้างาน (ห้ามใส่รหัสผ่าน)", save: "บันทึก", saved: "บันทึกแล้ว", status: "สถานะ",
      s_open: "เปิด", s_en_route: "กำลังไป", s_on_site: "ถึงหน้างาน", s_verifying: "ตรวจผล", s_done: "เสร็จ", s_escalated: "เรียกคนช่วย", s_cancelled: "ยกเลิก",
      finish: "ปิดงาน", finish_anyway: "ยังมีข้อที่ไม่เรียบร้อย กดอีกครั้งเพื่อปิดพร้อมบันทึก", device: "อุปกรณ์", d_status: "สถานะเครื่อง", cases: "เคยแก้อย่างไร",
      no_cases: "ยังไม่มีบันทึกที่ทบทวนแล้ว", ended: "ใบงานนี้ปิดแล้ว",
      e_invalid_login: "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง", e_too_many_attempts: "ลองหลายครั้งเกินไป รอสักครู่",
      e_unauthorized: "หมดเวลา เข้าสู่ระบบอีกครั้ง", e_must_change: "ตั้งรหัสผ่านใหม่ที่เครื่องเซิร์ฟเวอร์ก่อน",
      e_part_off: "ฝ่าย IT ปิดหน้านี้ไว้", e_changed: "มีคนแก้ใบงานนี้ระหว่างนั้น โหลดใหม่แล้ว", e_approval_needed: "ขั้นนี้ต้องได้รับอนุมัติก่อน",
      e_steps_left: "ยังมีขั้นที่ไม่ได้ทำ", e_device_not_ok: "ระบบยังตรวจว่าอุปกรณ์ไม่ปกติ", e_report_needed: "เขียนบันทึกหน้างานก่อนปิด",
      e_order_ended: "ใบงานนี้ปิดแล้ว", e_already_requested: "ขอไว้แล้ว", e_not_found: "ไม่พบรายการนี้", e_too_long: "ข้อความยาวเกินไป",
      e_db_update_needed: "ระบบยังตั้งค่าไม่ครบ", e_network: "เชื่อมต่อไม่ได้ ตรวจ Wi-Fi", e_generic: "ทำรายการไม่สำเร็จ",
    },
    en: {
      logout: "Sign out", login_title: "IT field work", username: "User name", password: "Password", login: "Sign in",
      login_note: "For IT staff and administrators. The owner account cannot be used here.", orders: "Open work orders", none: "No open work order",
      mine: "Mine", back: "Back to the list", ticket: "Ticket", place: "Where", impact: "Affects", tools: "Bring",
      steps: "Steps", risk: "Risky step: needs approval", ask: "Ask for approval", reason: "Why", asked: "Request sent",
      a_pending: "Waiting for approval", a_approved: "Approved: go ahead", a_rejected: "Rejected", a_expired: "Request expired", a_used: "Used", a_cancelled: "Cancelled",
      report: "Field notes (no passwords)", save: "Save", saved: "Saved", status: "Status",
      s_open: "Open", s_en_route: "On the way", s_on_site: "On site", s_verifying: "Checking", s_done: "Done", s_escalated: "Call for help", s_cancelled: "Cancelled",
      finish: "Close the order", finish_anyway: "Something is not right yet. Tap again to close with your notes.", device: "Device", d_status: "Device status", cases: "How it was fixed before",
      no_cases: "No reviewed note yet", ended: "This order is closed",
      e_invalid_login: "Wrong user name or password", e_too_many_attempts: "Too many attempts. Wait a little.",
      e_unauthorized: "Timed out. Sign in again.", e_must_change: "Set your own password at the server computer first",
      e_part_off: "IT has switched this page off", e_changed: "Someone changed this order meanwhile. Reloaded.", e_approval_needed: "This step needs an approval first",
      e_steps_left: "Steps are still open", e_device_not_ok: "The device still checks as not OK", e_report_needed: "Write field notes before closing",
      e_order_ended: "This order is closed", e_already_requested: "Already asked", e_not_found: "Not found", e_too_long: "The text is too long",
      e_db_update_needed: "The system is not fully set up", e_network: "Cannot connect. Check Wi-Fi.", e_generic: "That did not work",
    },
  };

  // The same names the main page uses for checklist steps and tools.
  const NAMES = {"th":{"step_confirm":"ยืนยันอาการกับผู้แจ้ง และเวลาที่เริ่มเป็น","step_power_lights":"ตรวจไฟเลี้ยง ปลั๊ก/UPS และไฟสถานะ","step_uplink_cable":"ตรวจสาย uplink ว่าแน่นและไฟพอร์ตติด","step_upstream":"ตรวจว่าอุปกรณ์ต้นทางทำงาน","step_port_lights":"ดูไฟพอร์ตของอุปกรณ์ที่ต่ออยู่","step_restart":"รีสตาร์ตอุปกรณ์","step_verify":"ตรวจว่าสถานะบนผังกลับเป็นปกติ และให้ผู้แจ้งลองใช้","step_isp_link":"ตรวจสายจากผู้ให้บริการเน็ตและไฟ WAN","step_cables":"ตรวจสายแลนและสายไฟทั้งหมด","step_power_poe":"ตรวจไฟเลี้ยงจาก PoE หรืออะแดปเตอร์","step_lights":"ดูไฟสถานะของอุปกรณ์","step_cable_to_switch":"ตรวจสายจากอุปกรณ์ไปสวิตช์ และพอร์ตที่สวิตช์","step_client_test":"ลองเชื่อมต่อด้วยมือถือหรือโน้ตบุ๊ก","step_network_link":"ตรวจสายแลนหรือการเชื่อมต่อ Wi-Fi","step_ip_address":"ตรวจว่าได้ IP ถูกวง","step_ping_gateway":"ping เกตเวย์และเครื่องปลายทาง","step_paper_toner":"ตรวจกระดาษ กระดาษติด และหมึก","step_test_print":"พิมพ์หน้าทดสอบ","step_console":"เข้า console หรือจอ ดูข้อความผิดพลาด","step_services":"ตรวจว่าบริการสำคัญทำงาน และพื้นที่ดิสก์เหลือ","step_view_image":"ดูภาพจากกล้องว่าขึ้นปกติ","tool_laptop":"โน้ตบุ๊ก","tool_console_cable":"สาย console","tool_lan_cable":"สายแลนสำรอง","tool_cable_tester":"เครื่องทดสอบสาย","tool_ladder":"บันได","tool_phone":"มือถือ","tool_usb_drive":"แฟลชไดรฟ์","tool_paper":"กระดาษ","tool_toner":"หมึกสำรอง"},"en":{"step_confirm":"Confirm the symptom and when it started","step_power_lights":"Check power, plug or UPS and status lights","step_uplink_cable":"Check the uplink cable and its port light","step_upstream":"Check that the device upstream works","step_port_lights":"Look at the port lights of connected devices","step_restart":"Restart the device","step_verify":"Check the status is back to normal and ask the reporter to try","step_isp_link":"Check the internet provider line and WAN light","step_cables":"Check all network and power cables","step_power_poe":"Check power from PoE or the adapter","step_lights":"Look at the device's status lights","step_cable_to_switch":"Check the cable to the switch and the switch port","step_client_test":"Try connecting with a phone or laptop","step_network_link":"Check the cable or Wi-Fi connection","step_ip_address":"Check it has an address on the right network","step_ping_gateway":"Ping the gateway and the target","step_paper_toner":"Check paper, jams and toner","step_test_print":"Print a test page","step_console":"Open the console or screen and read errors","step_services":"Check key services and free disk space","step_view_image":"Check the camera picture","tool_laptop":"Laptop","tool_console_cable":"Console cable","tool_lan_cable":"Spare network cable","tool_cable_tester":"Cable tester","tool_ladder":"Ladder","tool_phone":"Phone","tool_usb_drive":"USB drive","tool_paper":"Paper","tool_toner":"Spare toner"}};

  const $ = (id) => document.getElementById(id);
  let lang = "th";
  try { lang = localStorage.getItem("vissanic-lang") === "en" ? "en" : "th"; } catch (e) { /* blocked */ }
  let note = null;
  let me = null;
  let view = null;                 // {kind: "list"|"order"|"device", data}
  let busy = false;
  let sure = false;
  const typed = { report: null, reason: {} };

  const word = (key) => WORDS[lang][key] || key;
  const number = (prefix, value) => prefix + "-" + String(value).padStart(4, "0");
  const named = (prefix, key) => NAMES[lang][prefix + key] || key;

  function node(tag, text, className) {
    const made = document.createElement(tag);
    if (text !== undefined) made.textContent = text;
    if (className) made.className = className;
    return made;
  }
  function button(text, onclick, className) {
    const made = node("button", text, "btn" + (className ? " " + className : ""));
    made.type = "button";
    made.disabled = busy;
    made.addEventListener("click", onclick);
    return made;
  }
  function box(className, ...kids) {
    const made = node("div", undefined, className);
    made.append(...kids);
    return made;
  }

  function say(key, bad) {
    note = key ? { key, bad: Boolean(bad) } : null;
    drawNote();
  }
  function drawNote() {
    const target = $("msg");
    target.hidden = !note;
    if (!note) return;
    target.textContent = WORDS[lang][note.key] || word("e_generic");
    target.className = "msg" + (note.bad ? " bad" : "");
  }

  async function call(path, body) {
    let reply, data;
    try {
      reply = await fetch(path, body === undefined ? { cache: "no-store" }
        : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), cache: "no-store" });
      data = await reply.json();
    } catch (e) {
      throw new Error("network");
    }
    if (!reply.ok) throw new Error((data && data.error && data.error.code) || "generic");
    return data.data;
  }

  function signedOut() {
    me = null;
    view = null;
    typed.report = null;
    typed.reason = {};
    $("work").replaceChildren();
    $("who").textContent = "";
    $("workBox").hidden = $("logout").hidden = true;
    $("loginBox").hidden = false;
  }

  function wanted() {
    const found = /^#(wo|d)=([a-z0-9-]{1,40})$/.exec(location.hash);
    if (!found) return { path: "/api/tech/orders", kind: "list" };
    if (found[1] === "wo") return { path: "/api/tech/orders/" + Number(found[2]), kind: "order" };
    return { path: "/api/tech/devices/" + found[2], kind: "device" };
  }

  async function load() {
    const target = wanted();
    try {
      const data = await call(target.path);
      if (!view || view.kind !== target.kind || (target.kind === "order" && view.data.order.wo_id !== data.order.wo_id)) {
        typed.report = null;
        typed.reason = {};
      }
      view = { kind: target.kind, data };
    } catch (error) {
      if (error.message === "unauthorized") signedOut();
      view = null;
      say("e_" + error.message, true);
    }
    draw();
  }

  async function change(path, body, done) {
    if (busy) return;
    busy = true;
    say("");
    draw();
    try {
      view = { kind: "order", data: await call(path, body) };
      sure = false;
      if (done) say(done);
      if ("report" in body) typed.report = null;
    } catch (error) {
      const code = error.message;
      if (code === "unauthorized") signedOut();
      if (["steps_left", "device_not_ok"].includes(code) && body.status === "done") { sure = true; say("finish_anyway", true); }
      else say("e_" + code, true);
      if (code === "changed") { busy = false; await load(); return; }
    }
    busy = false;
    draw();
  }

  function orderRow(row) {
    const link = node("a", number("WO", row.wo_id) + " " + row.title);
    link.href = "#wo=" + row.wo_id;
    return box("card", link, node("p", [word("s_" + row.status), row.room, row.steps_done + "/" + row.steps,
      row.mine ? word("mine") : row.assignee].filter(Boolean).join(" · "), "sub"));
  }

  function backLink() {
    const link = node("a", "← " + word("back"));
    link.href = "#";
    return box("", link);
  }

  function orderView(order) {
    const path = "/api/tech/orders/" + order.wo_id;
    const head = box("card", node("b", number("WO", order.wo_id) + " " + order.title),
      node("p", [word("ticket") + " " + number("TKT", order.ticket_id), word("s_" + order.status), order.assignee].filter(Boolean).join(" · "), "sub"),
      node("p", [word("place") + " " + [order.floor, order.room].filter(Boolean).join(" · "),
        order.device_id ? word("device") + " " + order.device_id + (order.device_status ? " (" + order.device_status + ")" : "") : ""].filter(Boolean).join(" · "), "sub"));
    if (order.impact.length) head.append(node("p", word("impact") + " " + order.impact.join(", "), "sub"));
    if (order.tools.length) head.append(node("p", word("tools") + " " + order.tools.map((tool) => named("tool_", tool)).join(", "), "sub"));

    const steps = box("card", node("b", word("steps")));
    order.steps.forEach((step, index) => {
      const tick = node("input");
      tick.type = "checkbox";
      tick.checked = step.done;
      tick.disabled = busy || order.ended;
      tick.addEventListener("change", () => change(path, { version: order.version, step: { index, done: tick.checked } }));
      const label = node("label", undefined, "check");
      label.append(tick, node("span", step.text || named("step_", step.key)));
      const line = box("step", label);
      if (step.risk && !step.done) {
        line.append(node("p", word("risk"), "sub warn"));
        const state = order.approvals[String(index)];
        if (state) line.append(node("p", word("a_" + state), "sub"));
        if (order.approvals_on && !order.ended && state !== "pending" && state !== "approved") {
          const reason = node("input");
          reason.maxLength = 500;
          reason.placeholder = word("reason");
          reason.value = typed.reason[index] || "";
          reason.addEventListener("input", () => { typed.reason[index] = reason.value; });
          line.append(reason, button(word("ask"), () => change(path + "/approval",
            { step_index: index, reason: typed.reason[index] || "" }, "asked")));
        }
      }
      steps.append(line);
    });

    const notes = node("textarea");
    notes.rows = 4;
    notes.maxLength = 2000;
    notes.value = typed.report === null ? order.report : typed.report;
    notes.disabled = order.ended;
    notes.setAttribute("aria-label", word("report"));
    notes.addEventListener("input", () => { typed.report = notes.value; });
    const field = box("card", node("b", word("report")), notes);
    if (!order.ended) field.append(button(word("save"), () => change(path, { version: order.version, report: notes.value }, "saved")));

    const parts = [backLink(), head, steps, field];
    if (order.ended) {
      parts.push(node("p", word("ended"), "sub"));
    } else {
      const states = box("card buttons", node("b", word("status")));
      for (const status of ["en_route", "on_site", "verifying", "escalated"]) {
        states.append(button(word("s_" + status), () => change(path, { version: order.version, status }, "saved"),
          order.status === status ? "primary" : ""));
      }
      states.append(button(word("finish"), () => change(path, { version: order.version, status: "done", confirm: sure }, "saved"), "primary"));
      parts.push(states);
    }
    return parts;
  }

  function deviceView(data) {
    const d = data.device;
    const head = box("card", node("b", d.name),
      node("p", [d.kind, d.ip, d.floor, d.room].filter(Boolean).join(" · "), "sub"),
      node("p", word("d_status") + " " + d.status, "sub"));
    const cases = box("card", node("b", word("cases")));
    if (!data.cases.length) cases.append(node("p", word("no_cases"), "sub"));
    for (const row of data.cases) cases.append(box("step", node("div", row.title), node("div", row.resolution, "said")));
    return [backLink(), head, ...(data.orders.length ? data.orders.map(orderRow) : [node("p", word("none"), "sub")]), cases];
  }

  function draw() {
    if (!me) return;
    $("who").textContent = me.name;
    const target = $("work");
    if (!view) { target.replaceChildren(backLink()); return; }
    if (view.kind === "order") target.replaceChildren(...orderView(view.data.order));
    else if (view.kind === "device") target.replaceChildren(...deviceView(view.data));
    else {
      const rows = view.data.orders;
      target.replaceChildren(node("h2", word("orders")), ...(rows.length ? rows.map(orderRow) : [node("p", word("none"), "sub")]));
    }
  }

  async function enter(person) {
    me = person;
    $("loginBox").hidden = true;
    $("workBox").hidden = $("logout").hidden = false;
    await load();
  }

  $("loginForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = event.target.querySelector("button[type=submit]");
    if (submit.disabled) return;
    submit.disabled = true;
    const fields = event.target.elements;
    try {
      const person = await call("/api/tech/login", { username: fields.username.value.trim(), password: fields.password.value });
      $("loginForm").reset();
      say("");
      if (person.must_change) say("e_must_change", true);
      else await enter(person);
    } catch (error) {
      say("e_" + error.message, true);
    }
    submit.disabled = false;
  });

  $("logout").addEventListener("click", async () => {
    try { await call("/api/tech/logout", {}); } catch (error) { say("e_" + error.message, true); return; }
    say("");
    signedOut();
  });

  window.addEventListener("hashchange", () => { if (me) { say(""); sure = false; load(); } });

  function applyLanguage() {
    document.documentElement.lang = lang;
    document.querySelectorAll("[data-t]").forEach((el) => { el.textContent = word(el.dataset.t); });
    document.querySelectorAll("[data-lang]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.lang === lang)));
    drawNote();
    draw();
  }
  document.querySelectorAll("[data-lang]").forEach((chosen) => chosen.addEventListener("click", () => {
    lang = chosen.dataset.lang;
    try { localStorage.setItem("vissanic-lang", lang); } catch (e) { /* blocked */ }
    applyLanguage();
  }));

  async function start() {
    applyLanguage();
    try {
      await enter(await call("/api/tech/me"));
    } catch (error) {
      signedOut();
      if (error.message !== "unauthorized") say("e_" + error.message, true);
    }
  }
  start();
})();
