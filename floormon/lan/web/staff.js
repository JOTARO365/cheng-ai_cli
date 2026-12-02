/*
 * The staff page on the local network: accept an invitation, sign in, report a
 * problem, see one's own reports.  Text from the server or from people is only
 * ever written with textContent.
 */
(function () {
  "use strict";

  const WORDS = {
    th: {
      logout: "ออกจากระบบ", login_title: "แจ้งปัญหา IT", username: "ชื่อผู้ใช้", password: "รหัสผ่าน",
      login: "เข้าสู่ระบบ", login_note: "สำหรับพนักงานแผนก ฝ่าย IT ใช้งานที่เครื่องเซิร์ฟเวอร์ · ลืมรหัสให้ติดต่อฝ่าย IT",
      invite_title: "ตั้งรหัสผ่านของคุณ", hello: "สวัสดี", new_password: "รหัสผ่านใหม่", again: "พิมพ์อีกครั้ง",
      set_password: "บันทึกรหัสผ่าน", password_rule: "อย่างน้อย 10 ตัว และไม่มีชื่อผู้ใช้อยู่ข้างใน",
      change_title: "เปลี่ยนรหัสผ่านชั่วคราว", current: "รหัสชั่วคราว", report_title: "แจ้งปัญหา IT",
      what: "เกิดอะไรขึ้น", place: "อยู่ที่ไหน", detail: "รายละเอียด (ห้ามใส่รหัสผ่าน)", urgent: "ทำงานต่อไม่ได้",
      send: "ส่งเรื่อง", mine: "เรื่องที่ฉันแจ้ง", none: "ยังไม่เคยแจ้งเรื่อง", sent: "ส่งเรื่องแล้ว เลขที่",
      saved: "ตั้งรหัสผ่านแล้ว เข้าสู่ระบบได้เลย", taken: "มีผู้รับเรื่องแล้ว", waiting: "รอฝ่าย IT รับเรื่อง", answer: "คำตอบจากฝ่าย IT",
      t_open: "เปิด", t_in_progress: "กำลังทำ", t_done: "เสร็จ", t_cancelled: "ยกเลิก",
      e_invalid_login: "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง", e_too_many_attempts: "ลองหลายครั้งเกินไป รอสักครู่",
      e_invite_invalid: "ลิงก์นี้ใช้ไม่ได้แล้ว ขอลิงก์ใหม่จากฝ่าย IT", e_password_short: "รหัสผ่านต้องมีอย่างน้อย 10 ตัว",
      e_password_long: "รหัสผ่านยาวเกินไป", e_password_has_username: "รหัสผ่านต้องไม่มีชื่อผู้ใช้อยู่ข้างใน",
      e_password_common: "รหัสนี้เดาง่ายเกินไป", e_password_unchanged: "รหัสใหม่ต้องต่างจากรหัสเดิม",
      e_password_mismatch: "รหัสสองช่องไม่ตรงกัน", e_wrong_password: "รหัสชั่วคราวไม่ถูกต้อง",
      e_too_many: "แจ้งถี่เกินไปหรือมีเรื่องค้างหลายเรื่องแล้ว ติดต่อฝ่าย IT โดยตรง",
      e_title_required: "ต้องบอกว่าเกิดอะไรขึ้น", e_too_long: "ข้อความยาวเกินไป",
      e_unauthorized: "หมดเวลา เข้าสู่ระบบอีกครั้ง", e_db_update_needed: "ระบบยังตั้งค่าไม่ครบ ติดต่อฝ่าย IT",
      e_network: "เชื่อมต่อไม่ได้ ตรวจ Wi-Fi หรือแจ้งฝ่าย IT", e_generic: "ทำรายการไม่สำเร็จ",
      h_urgent_fire: "อันตราย: ถอดปลั๊กถ้าทำได้อย่างปลอดภัย ออกห่าง และบอกฝ่าย IT กับหัวหน้าทันที",
      h_urgent_attack: "อาจถูกโจมตี: ถอดสายแลนและปิด Wi-Fi ของเครื่อง อย่าจ่ายเงินหรือลบอะไร แล้วบอกฝ่าย IT ทันที",
      h_urgent_lost: "ของหาย: บอกฝ่าย IT ทันที เพื่อเปลี่ยนรหัสและตัดสิทธิ์เครื่องนั้น",
      h_it: "เรื่องนี้ฝ่าย IT ต้องทำให้ กดส่งเรื่องได้เลย (ห้ามใส่รหัสผ่าน)",
      h_known: "ฝ่าย IT ประกาศเรื่องนี้ไว้แล้ว ถ้าเป็นเรื่องเดียวกันไม่ต้องแจ้งซ้ำ ถ้าไม่ใช่ ส่งได้ตามปกติ",
      h_advice: "ลองวิธีนี้ก่อน ถ้าไม่หาย ส่งเรื่องได้ตามปกติ",
      news: "ประกาศจากฝ่าย IT", level_problem: "เหตุขัดข้อง", level_info: "แจ้งให้ทราบ", until: "ถึง",
      guides: "วิธีแก้เบื้องต้น ลองก่อนแจ้ง",
      file: "แนบไฟล์ (ไม่บังคับ)", file_hint: "ไฟล์ที่เกี่ยวกับปัญหา เช่น Excel ที่เปิดไม่ได้ ไม่เกิน 10 MB แนบได้ 3 ไฟล์ต่อเรื่อง ห้ามแนบไฟล์ที่มีรหัสผ่านหรือข้อมูลส่วนตัวของคนอื่น",
      attach: "แนบไฟล์", from_it: "ไฟล์ที่ IT ส่งกลับให้:", attached: "แนบแล้ว:", file_failed: "ส่งเรื่องแล้ว แต่แนบไฟล์ไม่สำเร็จ:",
      e_file_type: "แนบไฟล์ชนิดนี้ไม่ได้ (ใช้ได้: xlsx docx pptx pdf csv txt png jpg)", e_file_too_large: "ไฟล์ใหญ่เกิน 10 MB",
      e_too_large: "ไฟล์ใหญ่เกิน 10 MB", e_too_many_files: "แนบได้ไม่เกิน 3 ไฟล์ต่อเรื่อง", e_empty_file: "ไฟล์นี้ว่างเปล่า",
      e_busy: "ระบบกำลังตรวจไฟล์อื่นอยู่ ลองใหม่อีกสักครู่", e_not_found: "ไม่พบเรื่องนี้หรือเรื่องปิดแล้ว",
      e_length_required: "ส่งไฟล์ไม่ได้ ลองใหม่",
      e_part_off: "ฝ่าย IT ปิดส่วนนี้ไว้", nothing: "ตอนนี้ฝ่าย IT ปิดการแจ้งปัญหาผ่านหน้านี้ ติดต่อฝ่าย IT โดยตรง",
    },
    en: {
      logout: "Sign out", login_title: "Report an IT problem", username: "User name", password: "Password",
      login: "Sign in", login_note: "For department staff. IT works at the server computer. Ask IT if you forget your password.",
      invite_title: "Set your password", hello: "Hello", new_password: "New password", again: "Type it again",
      set_password: "Save password", password_rule: "At least 10 characters, without your user name",
      change_title: "Replace the temporary password", current: "Temporary password", report_title: "Report an IT problem",
      what: "What happened", place: "Where", detail: "Details (never a password)", urgent: "I cannot work",
      send: "Send", mine: "My reports", none: "Nothing reported yet", sent: "Sent. Number",
      saved: "Password saved. You can sign in now.", taken: "Someone is on it", waiting: "Waiting for IT", answer: "Answer from IT",
      t_open: "Open", t_in_progress: "In progress", t_done: "Done", t_cancelled: "Cancelled",
      e_invalid_login: "Wrong user name or password", e_too_many_attempts: "Too many attempts. Wait a little.",
      e_invite_invalid: "This link no longer works. Ask IT for a new one.", e_password_short: "The password needs at least 10 characters",
      e_password_long: "The password is too long", e_password_has_username: "The password must not contain your user name",
      e_password_common: "That password is too easy to guess", e_password_unchanged: "The new password must differ",
      e_password_mismatch: "The two passwords differ", e_wrong_password: "The temporary password is wrong",
      e_too_many: "Too many reports for now. Contact IT directly.",
      e_title_required: "Say what happened", e_too_long: "The text is too long",
      e_unauthorized: "Timed out. Sign in again.", e_db_update_needed: "The system is not fully set up. Ask IT.",
      e_network: "Cannot connect. Check Wi-Fi or tell IT.", e_generic: "That did not work",
      h_urgent_fire: "Danger: unplug it if that is safe, keep away, and tell IT and your manager now",
      h_urgent_attack: "This may be an attack: unplug the network cable and turn Wi-Fi off, pay nothing, delete nothing, tell IT now",
      h_urgent_lost: "Lost equipment: tell IT now so passwords and access can be changed",
      h_it: "Only IT can do this: send your report (no passwords)",
      h_known: "IT has announced this. If it is the same fault there is no need to report it; otherwise send as usual.",
      h_advice: "Try this first. If it does not help, send your report as usual.",
      news: "From IT", level_problem: "Fault", level_info: "Notice", until: "until",
      guides: "Things to try before reporting",
      file: "Attach a file (optional)", file_hint: "A file about the problem, such as an Excel file that will not open. Up to 10 MB, 3 files per report. Never a file with passwords or other people's personal data.",
      attach: "Attach a file", from_it: "A file IT sent back to you:", attached: "Attached:", file_failed: "Your report was sent, but the file was not attached:",
      e_file_type: "That kind of file cannot be attached (allowed: xlsx docx pptx pdf csv txt png jpg)", e_file_too_large: "The file is larger than 10 MB",
      e_too_large: "The file is larger than 10 MB", e_too_many_files: "At most 3 files per report", e_empty_file: "The file is empty",
      e_busy: "Another file is being checked. Try again in a moment.", e_not_found: "That report is not found or is closed",
      e_length_required: "The file could not be sent. Try again.",
      e_part_off: "IT has switched this part off", nothing: "IT has switched this page off for now. Contact IT directly.",
    },
  };

  const $ = (id) => document.getElementById(id);
  const BOXES = ["loginBox", "inviteBox", "changeBox", "reportBox"];
  let lang = "th";
  try { lang = localStorage.getItem("vissanic-lang") === "en" ? "en" : "th"; } catch (e) { /* blocked */ }
  let note = null;                 // {key, extra, bad}: redrawn when the language changes
  let reports = [];
  let news = [];
  let guides = [];
  let hint = null;                 // what the server said about the words typed
  let myName = "";
  let parts = { report: true, mine: true, answers: true, news: true, guides: false, files: false };  // what IT lets staff use
  // The token is taken out of the address bar at once, so it is not left in history.
  let token = location.pathname === "/join" ? location.hash.slice(1) : "";
  if (token) history.replaceState(null, "", "/join");

  const word = (key) => WORDS[lang][key] || key;

  function say(key, extra, bad) {
    note = key ? { key, extra: extra || "", bad: Boolean(bad) } : null;
    drawNote();
  }
  function drawNote() {
    const box = $("msg");
    box.hidden = !note;
    if (!note) return;
    box.textContent = (WORDS[lang][note.key] || word("e_generic")) + (note.extra ? " " + note.extra : "");
    box.className = "msg" + (note.bad ? " bad" : "");
  }
  const problem = (error) => say("e_" + error.message, "", true);

  function show(name) {
    for (const id of BOXES) $(id).hidden = id !== name;
    $("logout").hidden = name !== "reportBox" && name !== "changeBox";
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

  /** Send one file for a ticket: the file itself, its name in a header. */
  async function upload(ticketId, file) {
    let reply, data;
    try {
      reply = await fetch("/api/tickets/" + ticketId + "/files", {
        method: "POST", cache: "no-store", body: file,
        headers: { "Content-Type": "application/octet-stream", "X-File-Name": encodeURIComponent(file.name) } });
      data = await reply.json();
    } catch (e) {
      throw new Error("network");
    }
    if (!reply.ok) throw new Error((data && data.error && data.error.code) || "generic");
    return data.data.file;
  }

  /** A button that picks a file and attaches it to an open report. */
  function attachButton(row) {
    const input = document.createElement("input");
    input.type = "file";
    input.hidden = true;
    input.accept = ".xlsx,.xlsm,.docx,.pptx,.pdf,.csv,.txt,.png,.jpg,.jpeg";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn small";
    button.textContent = word("attach");
    button.addEventListener("click", () => input.click());
    input.addEventListener("change", async () => {
      const file = input.files[0];
      input.value = "";
      if (!file) return;
      button.disabled = true;
      try {
        const made = await upload(row.ticket_id, file);
        say("attached", made.name);
      } catch (error) {
        problem(error);
      }
      button.disabled = false;
    });
    const box = document.createElement("div");
    box.className = "attach";
    box.append(button, input);
    return box;
  }

  /** Files IT gave back for this report (a restored or rescued copy), as plain download links. */
  function returnedFiles(row) {
    const box = document.createElement("div");
    box.className = "attach";
    call("/api/tickets/" + row.ticket_id + "/files").then((data) => {
      for (const file of data.files.filter((f) => f.from_it)) {
        const link = document.createElement("a");
        link.className = "btn small";
        link.href = "/api/tickets/" + row.ticket_id + "/files/" + encodeURIComponent(file.id);
        link.rel = "noopener";
        link.textContent = word("from_it") + " " + file.name;
        box.append(link);
      }
    }).catch(() => {});                                  // no files here: the report still shows
    return box;
  }

  function drawReports() {
    const list = $("list");
    $("who").textContent = myName;
    if (!reports.length) {
      const empty = document.createElement("p");
      empty.className = "sub";
      empty.textContent = word("none");
      list.replaceChildren(empty);
      return;
    }
    list.replaceChildren(...reports.map((row) => {
      const ended = row.status === "done" || row.status === "cancelled";
      const line = document.createElement("div");
      line.className = "row";
      const state = document.createElement("span");
      state.className = "pill" + (row.status === "done" ? " done" : "");
      state.textContent = word("t_" + row.status);
      const text = document.createElement("div");
      const title = document.createElement("div");
      title.textContent = "TKT-" + String(row.ticket_id).padStart(4, "0") + " " + row.title;
      const sub = document.createElement("p");
      sub.className = "sub";
      const when = new Date(row.created_at).toLocaleString(lang === "en" ? "en-GB" : "th-TH",
        { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
      sub.textContent = [when, ended || (row.reply && !row.taken) ? "" : word(row.taken ? "taken" : "waiting")].filter(Boolean).join(" · ");
      text.append(title, sub);
      if (parts.files && !ended) text.append(attachButton(row));
      if (parts.files) text.append(returnedFiles(row));
      if (row.reply) {
        const answer = document.createElement("div");
        answer.className = "reply";
        const head = document.createElement("b");
        head.textContent = word("answer");
        const body = document.createElement("div");
        body.textContent = row.reply;
        answer.append(head, body);
        text.append(answer);
      }
      line.append(state, text);
      return line;
    }));
  }

  const shortTime = (iso) => new Date(iso).toLocaleString(lang === "en" ? "en-GB" : "th-TH",
    { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });

  function textNode(tag, text, className) {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function drawExtras() {
    $("newsBox").hidden = !(parts.news && news.length);
    $("news").replaceChildren(...news.map((row) => {
      const box = textNode("div", "", "notice" + (row.level === "problem" ? " fault" : ""));
      box.append(textNode("b", word("level_" + row.level)), textNode("div", row.text, "said"),
        textNode("p", shortTime(row.at) + " · " + word("until") + " " + shortTime(row.until), "sub"));
      return box;
    }));
    $("guidesBox").hidden = !(parts.guides && guides.length);
    // A guide the person opened stays open when the page is redrawn.
    const open = new Set([...$("guides").querySelectorAll("details[open]")].map((d) => d.dataset.id));
    $("guides").replaceChildren(...guides.map((row) => {
      const box = document.createElement("details");
      box.dataset.id = String(row.id);
      box.open = open.has(box.dataset.id);
      box.append(textNode("summary", row.title), textNode("div", row.advice, "said"));
      return box;
    }));
  }

  function drawHint() {
    const box = $("hint");
    box.hidden = !hint || hint.kind === "report";
    if (box.hidden) { box.replaceChildren(); return; }
    box.className = "hint" + (hint.kind === "urgent" ? " fault" : "");
    const parts = [textNode("b", word(hint.kind === "urgent" ? "h_urgent_" + hint.topic : "h_" + hint.kind))];
    for (const row of hint.news) parts.push(textNode("div", row.text, "said"));
    for (const row of hint.advice) parts.push(textNode("div", row.title, "title"), textNode("div", row.advice, "said"));
    box.replaceChildren(...parts);
  }

  let asked = 0;
  /** Look at what was typed.  A hint only: it never stops a report, and trouble is silent. */
  async function askBefore() {
    const form = $("reportForm").elements;
    const text = (form.title.value + " " + form.detail.value).trim();
    const turn = ++asked;
    let found = null;
    if (text.length >= 3 && parts.report) {
      try { found = await call("/api/ask", { text: text.slice(0, 600) }); } catch (error) { found = null; }
    }
    if (turn !== asked) return;
    hint = found;
    drawHint();
  }

  /** Announcements and advice.  Trouble here never hides the rest of the page. */
  async function loadExtras() {
    const fetched = async (part) => {
      if (!parts[part]) return [];
      try { return (await call("/api/" + part))[part]; } catch (error) { return []; }
    };
    [news, guides] = await Promise.all([fetched("news"), fetched("guides")]);
    drawExtras();
  }

  async function loadReports() {
    try {
      reports = (await call("/api/tickets")).tickets;
    } catch (error) {
      if (error.message === "unauthorized") { show("loginBox"); }
      problem(error);
      if (error.message === "part_off") await partsChanged();
      return;
    }
    drawReports();
  }

  /** Show only the parts IT allows.  The server refuses the others anyway. */
  function useParts(chosen) {
    parts = chosen || parts;
    $("reportForm").hidden = !parts.report;
    $("fileBox").hidden = !(parts.report && parts.files);
    $("mineHead").hidden = $("list").hidden = !parts.mine;
    $("nothing").hidden = parts.report || parts.mine;
    drawExtras();
  }

  async function enter(person) {
    myName = person.name;
    useParts(person.parts);
    if (person.must_change) { show("changeBox"); return; }
    show("reportBox");
    $("who").textContent = myName;
    await loadExtras();
    if (parts.mine) await loadReports();
  }

  /** IT changed the parts while this page was open. */
  async function partsChanged() {
    try { await enter(await call("/api/me")); } catch (error) {
      if (error.message === "unauthorized") show("loginBox");
      problem(error);
    }
  }

  // Coming back to the page shows what is new.  No timer: an unattended page
  // must still be signed out when it has been idle.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && !$("reportBox").hidden) partsChanged();
  });

  /** One form submit at a time; the button waits with it. */
  function onSubmit(id, work) {
    $(id).addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = event.target.querySelector("button[type=submit]");
      if (button.disabled) return;
      button.disabled = true;
      try { await work(event.target.elements); } catch (error) {
        problem(error);
        if (error.message === "part_off") await partsChanged();
      }
      button.disabled = false;
    });
  }

  onSubmit("loginForm", async (f) => {
    const person = await call("/api/login", { username: f.username.value.trim(), password: f.password.value });
    $("loginForm").reset();
    say("");
    await enter(person);
  });

  onSubmit("inviteForm", async (f) => {
    if (f.password.value !== f.again.value) throw new Error("password_mismatch");
    const done = await call("/api/invite/accept", { token, password: f.password.value });
    token = "";
    $("inviteForm").reset();
    history.replaceState(null, "", "/");
    show("loginBox");
    $("loginForm").elements.username.value = done.username;
    say("saved");
  });

  onSubmit("changeForm", async (f) => {
    if (f.password.value !== f.again.value) throw new Error("password_mismatch");
    const person = await call("/api/password", { current: f.current.value, new: f.password.value });
    $("changeForm").reset();
    say("");
    await enter(person);
  });

  for (const name of ["title", "detail"]) $("reportForm").elements[name].addEventListener("change", askBefore);

  onSubmit("reportForm", async (f) => {
    const file = parts.files && f.file.files[0];
    const made = await call("/api/tickets", { title: f.title.value, place: f.place.value,
      detail: f.detail.value, urgent: f.urgent.checked });
    $("reportForm").reset();
    asked += 1;
    hint = null;
    drawHint();
    say("sent", "TKT-" + String(made.ticket_id).padStart(4, "0"));
    if (file) {
      try {
        await upload(made.ticket_id, file);
        say("sent", "TKT-" + String(made.ticket_id).padStart(4, "0") + " · " + word("attached") + " " + file.name);
      } catch (error) {
        say("file_failed", word("e_" + error.message), true);
      }
    }
    if (parts.mine) await loadReports();
  });

  $("logout").addEventListener("click", async () => {
    try { await call("/api/logout", {}); } catch (error) { problem(error); return; }
    reports = [];
    news = [];
    guides = [];
    asked += 1;
    hint = null;
    drawHint();
    drawExtras();
    myName = "";
    $("list").replaceChildren();
    $("who").textContent = "";
    $("reportForm").reset();
    say("");
    show("loginBox");
  });

  function applyLanguage() {
    document.documentElement.lang = lang;
    document.querySelectorAll("[data-t]").forEach((el) => { el.textContent = word(el.dataset.t); });
    document.querySelectorAll("[data-lang]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.lang === lang)));
    drawNote();
    if (!$("reportBox").hidden) { drawHint(); drawExtras(); drawReports(); }
    const invited = $("inviteWho").dataset.name;
    if (invited) $("inviteWho").textContent = word("hello") + " " + invited;
  }
  document.querySelectorAll("[data-lang]").forEach((button) => button.addEventListener("click", () => {
    lang = button.dataset.lang;
    try { localStorage.setItem("vissanic-lang", lang); } catch (e) { /* blocked */ }
    applyLanguage();
  }));

  async function start() {
    applyLanguage();
    if (token) {
      try {
        const invite = await call("/api/invite/check", { token });
        $("inviteWho").dataset.name = invite.name + " (" + invite.username + ")";
        $("inviteForm").elements.username.value = invite.username;
        show("inviteBox");
        applyLanguage();
        return;
      } catch (error) {
        token = "";
        show("loginBox");
        problem(error);
        return;
      }
    }
    try {
      await enter(await call("/api/me"));
    } catch (error) {
      show("loginBox");
      if (error.message !== "unauthorized") problem(error);
    }
  }
  start();
})();
