// ---- demo session (until T-42 real Google OIDC): the app checks this flag; logout clears it ----
function enterApp(role) {
  try { sessionStorage.setItem("vissanic-demo-session", role || "it_admin"); } catch (e) {}
  location.href = "app.html?building=rpd";
}

const NS = "http://www.w3.org/2000/svg";
const brand = document.getElementById("brand"), card = document.getElementById("card");
const LN = document.getElementById("links"), DOTS = document.getElementById("dots");
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
let timers = [];
const later = (ms, fn) => timers.push(setTimeout(fn, ms));
function svgEl(t, a, p) { const e = document.createElementNS(NS, t); for (const k in a) e.setAttribute(k, a[k]); p.appendChild(e); return e; }

// Step 1: place the brand (already in its docked spot) full-screen centered via transform (FLIP "invert").
function fullScreenTransform() {
  const r = brand.getBoundingClientRect();
  const s = Math.min(innerWidth * 0.82 / r.width, innerHeight * 0.5 / r.height);
  const ox = brand.style.transformOrigin || getComputedStyle(brand).transformOrigin;
  const [oxp, oyp] = ox.split(" ").map(parseFloat);
  const cx = innerWidth / 2 - (r.left + oxp) - (r.width / 2 - oxp) * s;
  const cy = innerHeight / 2 - (r.top + oyp) - (r.height / 2 - oyp) * s;
  return `translate(${cx}px, ${cy}px) scale(${s})`;
}
// Step 3: orthogonal leader line from the brand to the card; behind both (z 1), end dot in front.
function drawLine(animate) {
  LN.replaceChildren(); DOTS.replaceChildren();
  const b = brand.querySelector(".name").getBoundingClientRect(), c = card.getBoundingClientRect();
  let pts;
  if (c.left > b.right) {                       // side by side (desktop)
    const y1 = b.top + b.height / 2, y2 = c.top + 40, mid = (b.right + c.left) / 2;
    pts = [[b.right + 12, y1], [mid, y1], [mid, y2], [c.left, y2]];
  } else {                                      // stacked (mobile)
    const x = innerWidth / 2, below = brand.getBoundingClientRect().bottom;   // start under the sheet label
    pts = [[x, below + 6], [x, c.top]];
  }
  const d = "M" + pts.map(p => p.join(" ")).join("L");
  const base = svgEl("path", { d, class:"base" }, LN), flow = svgEl("path", { d, class:"flow" }, LN);
  const [ex, ey] = pts[pts.length - 1];
  svgEl("circle", { cx:ex, cy:ey, r:3.5, class:"end" }, DOTS);
  svgEl("circle", { cx:ex, cy:ey, r:3.5, class:"pulse" }, DOTS);
  if (animate) {
    const len = base.getTotalLength();
    base.style.strokeDasharray = len; base.style.strokeDashoffset = len;
    base.getBoundingClientRect();
    base.style.transition = "stroke-dashoffset .8s cubic-bezier(.6,0,.2,1)";
    base.style.strokeDashoffset = 0;
  }
  later(animate ? 700 : 0, () => { flow.classList.add("live"); document.body.classList.add("card-in"); card.classList.add("linked"); });
}
// Logo = one <text> per letter so each letter's outline can be drawn on its own.
// Positions come from measuring the whole word once, so kerning matches normal text.
const WORD = "VISSANIC", logo = document.getElementById("logo");
function buildLogo() {
  logo.replaceChildren();
  const probe = svgEl("text", { x:0, y:100 }, logo);
  probe.textContent = WORD;
  const xs = [...WORD].map((_, i) => probe.getStartPositionOfChar(i).x);
  const width = probe.getComputedTextLength();
  logo.removeChild(probe);
  [...WORD].forEach((ch, i) => { svgEl("text", { x:xs[i], y:100 }, logo).textContent = ch; });
  logo.setAttribute("viewBox", `-2 24 ${width + 4} 80`);       // cap height of a 100px font ≈ 70–76
}
const letters = () => [...logo.querySelectorAll("text")];
function finish() {
  timers.forEach(clearTimeout); timers = [];
  letters().forEach(t => t.classList.add("draw"));
  brand.style.transition = "none"; brand.style.transform = "none";
  document.body.classList.add("filled", "docked", "card-in");
  drawLine(false);
}
const DRAW_GAP = 130, DRAW_MS = 900;                           // per-letter stagger and stroke time
function play() {
  timers.forEach(clearTimeout); timers = [];
  document.body.classList.remove("filled", "docked", "card-in"); card.classList.remove("linked");
  letters().forEach(t => t.classList.remove("draw"));
  LN.replaceChildren(); DOTS.replaceChildren();
  if (reduced) return finish();
  brand.style.transition = "none"; brand.style.transform = "none";
  brand.style.transform = fullScreenTransform();              // name fills the screen
  letters().forEach((t, i) => later(200 + i * DRAW_GAP, () => t.classList.add("draw")));   // Step 1a: outline letter by letter
  const fillAt = 200 + (WORD.length - 1) * DRAW_GAP + DRAW_MS;
  later(fillAt, () => document.body.classList.add("filled"));                               // Step 1b: ink fills in
  later(fillAt + 1100, () => {                                 // Step 2: zoom out to the left
    // WHY transitionend (not a fixed timer): the line must be measured from the
    // brand's final, untransformed box, or it starts mid-air.
    let done = false;
    const dock = () => { if (done) return; done = true; document.body.classList.add("docked"); drawLine(true); };
    brand.addEventListener("transitionend", dock, { once:true });
    later(1400, dock);                                         // fallback if transitionend never fires
    brand.style.transition = "transform 1s cubic-bezier(.65,0,.25,1)";
    brand.style.transform = "none";
  });
}
document.getElementById("skip").onclick = finish;
document.getElementById("dReplay").onclick = play;
const relinkLogin = () => { if (document.body.classList.contains("docked")) drawLine(false); };
addEventListener("resize", relinkLogin);
addEventListener("scroll", relinkLogin, { passive:true });

// Fake sign-in states (real flow = T-42 Google OIDC: code + PKCE, invite-only fm_user).
const gbtn = document.getElementById("gbtn"), err = document.getElementById("err");
// role: "staff" | "it_admin" | null (not invited). Only it_admin gets step 2 (connect Claude).
function fakeSignIn(role) {
  err.classList.remove("show"); gbtn.disabled = true; gbtn.lastChild.textContent = " กำลังไปที่ Google…";
  later(900, () => {
    gbtn.disabled = false; gbtn.lastChild.textContent = " Sign in with Google";
    if (!role) { err.textContent = "บัญชีนี้ยังไม่ได้รับเชิญ — ติดต่อ it_admin เพื่อขอสิทธิ์"; err.classList.add("show"); }
    else if (role === "it_admin" && aiState !== "connected") showStep2();
    else enterApp(role);
  });
}
gbtn.onclick = () => fakeSignIn("staff");
document.getElementById("dOk").onclick = () => fakeSignIn("staff");
document.getElementById("dAdmin").onclick = () => fakeSignIn("it_admin");
document.getElementById("dNo").onclick = () => fakeSignIn(null);

// ---- Claude AI status chip (real source later: GET /api/v1/ai/status) -------------------
const AI_TEXT = { not_connected:"ยังไม่เชื่อมต่อ", connected:"เชื่อมต่อแล้ว", limit:"โควตาเต็ม — รอรีเซ็ต", relogin:"ต้องล็อกอินใหม่" };
const AI_ORDER = Object.keys(AI_TEXT);
let aiState = "not_connected";
let currentProviderLabel = null;
function setAi(state, provider) {
  aiState = state; currentProviderLabel = provider || null;
  for (const id of ["aiChip", "aiChip2"]) {
    const c = document.getElementById(id);
    c.className = "ai-chip " + state;
    c.lastChild.textContent = "AI · " + (provider ? provider + " · " : "") + AI_TEXT[state];
  }
}
document.getElementById("aiChip").onclick = () => setAi(AI_ORDER[(AI_ORDER.indexOf(aiState) + 1) % AI_ORDER.length]);

// ---- Step 2: choose AI provider (real: GET /api/v1/ai/providers, POST /api/v1/ai/provider, POST .../test) ----
const step1 = document.getElementById("step1"), step2 = document.getElementById("step2");
const $ = id => document.getElementById(id);
const PROVIDERS = {
  claude_cli: { label:"Claude CLI", pane:"pClaude" },
  chatgpt_siwc: { label:"ChatGPT", pane:"pCodex" },
  anthropic:  { label:"Claude API", pane:"pKey", models:["claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5"] },
  openai:     { label:"OpenAI",     pane:"pKey", models:["gpt-5", "gpt-5-mini"] },
  gemini:     { label:"Gemini",     pane:"pKey", models:["gemini-2.5-pro", "gemini-2.5-flash"] },        // real list comes from the provider API
  deepseek:   { label:"DeepSeek",   pane:"pKey", models:["deepseek-chat", "deepseek-reasoner"] },
  ollama:     { label:"Ollama",     pane:"pOllama" },
};
let pick = "claude_cli";
function showStep2() {
  step1.hidden = true; step2.hidden = false;
  $("cardTag").textContent = "AUTH · AI PROVIDER";
  $("cardNote").textContent = "it_admin only";
  selectProvider("claude_cli");
}
function selectProvider(id) {
  pick = id;
  for (const pane of ["pClaude", "pCodex", "pKey", "pOllama"]) $(pane).hidden = PROVIDERS[id].pane !== pane;
  if (PROVIDERS[id].models) {                                  // fill model list for API-key providers
    const sel = $("kModel"); sel.replaceChildren();
    for (const m of PROVIDERS[id].models) { const o = document.createElement("option"); o.textContent = m; sel.appendChild(o); }
    $("kVal").value = "";
  }
  $("cErr").classList.remove("show"); $("cOk").classList.remove("show");
  refreshDone();
  requestAnimationFrame(() => drawLine(false));               // card height changed: re-route the leader line
}
function refreshDone() {
  const ready = { claude_cli: () => $("cCode").value.trim().length >= 6,
                  chatgpt_siwc: () => codexApproved,
                  anthropic: () => $("kVal").value.trim().length >= 20,
                  openai: () => $("kVal").value.trim().length >= 20,
                  gemini: () => $("kVal").value.trim().length >= 20,
                  deepseek: () => $("kVal").value.trim().length >= 20,
                  ollama: () => !$("oModel").disabled };
  $("pDone").disabled = !ready[pick]();
}
document.querySelectorAll('input[name="pv"]').forEach(r => r.onchange = () => selectProvider(r.value));
for (const id of ["cCode", "kVal", "oUrl"]) $(id).oninput = refreshDone;
$("cOpen").onclick = () => {
  const b = $("cOpen"); b.disabled = true; b.textContent = "กำลังสร้างลิงก์…";
  later(700, () => { b.textContent = "สร้างลิงก์ใหม่"; b.disabled = false; $("cLink").hidden = false; $("cCode").disabled = false; $("cCode").focus(); });
};
$("oScan").onclick = () => {
  const b = $("oScan"), sel = $("oModel"); b.disabled = true; b.textContent = "กำลังค้นหา…";
  later(800, () => {
    b.disabled = false; b.textContent = "ค้นหาอีกครั้ง"; sel.replaceChildren();
    for (const m of ["llama3.1:8b", "qwen2.5:7b", "typhoon2:8b"]) { const o = document.createElement("option"); o.textContent = m; sel.appendChild(o); }
    sel.disabled = false; refreshDone();
  });
};
function connect(good) {
  const btn = $("pDone"), e = $("cErr"), ok = $("cOk");
  e.classList.remove("show"); ok.classList.remove("show"); btn.disabled = true; btn.textContent = "กำลังทดสอบ…";
  later(900, () => {
    btn.textContent = "ทดสอบและเชื่อมต่อ";
    if (!good) {
      const why = { claude_cli:"โค้ดไม่ถูกต้องหรือหมดอายุ — สร้างลิงก์ใหม่แล้วลองอีกครั้ง", chatgpt_siwc:"OpenAI ไม่ได้อนุญาต หรือถูกยกเลิก — กด Sign in with ChatGPT อีกครั้ง", anthropic:"key ใช้ไม่ได้ (401)",
                    openai:"key ใช้ไม่ได้ (401)", gemini:"key ใช้ไม่ได้ (401)", deepseek:"key ใช้ไม่ได้ (401)", ollama:"ติดต่อ Ollama ไม่ได้ — เปิด ollama serve หรือยัง?" };
      e.textContent = why[pick]; e.classList.add("show"); refreshDone(); return;
    }
    const tail = PROVIDERS[pick].pane === "pKey" ? " (…" + $("kVal").value.trim().slice(-4) + ")" : "";
    $("cCode").value = ""; $("kVal").value = "";                 // never keep secrets in the page
    setAi("connected", PROVIDERS[pick].label);
    ok.textContent = "เชื่อมต่อ " + PROVIDERS[pick].label + tail + " แล้ว — กำลังเข้าสู่ระบบ…"; ok.classList.add("show");
    later(1400, () => enterApp("it_admin"));
  });
}

// Sign in with ChatGPT (real: GET /api/v1/ai/chatgpt/login/start -> authorize URL; OpenAI redirects to
// http://127.0.0.1:<port>/auth/callback, so this only works from a browser on the server machine)
let codexApproved = false;
$("xStart").onclick = () => {
  const b = $("xStart"); b.disabled = true; $("xState").textContent = "สถานะ: กำลังรอการอนุญาตที่ OpenAI…";
  later(1600, () => { b.disabled = false; codexApproved = true; $("xState").textContent = "สถานะ: อนุญาตแล้ว ✓ (แพ็กเกจ Plus)"; refreshDone(); });
};
$("pDone").onclick = () => connect(true);
$("cBad").onclick = () => connect(false);
$("cSkip").onclick = () => enterApp("it_admin");
// ---- Gear train on the left drawing sheet ----------------------------------------------
// Pitch radius = module * teeth / 2, so meshing gears share one module and sit exactly
// r1 + r2 apart. Every second each gear advances one tooth: driven gears turn the other
// way and by the tooth ratio, which is what makes the motion look mechanically real.
const GEAR_M = 7, G = document.getElementById("gears");
const gears = [];
function toothPath(n) {
  const r = GEAR_M * n / 2, ra = r + GEAR_M, rr = r - 1.25 * GEAR_M, p = 2 * Math.PI / n;
  const pt = (rad, a) => `${(rad * Math.cos(a)).toFixed(2)} ${(rad * Math.sin(a)).toFixed(2)}`;
  let d = "";
  for (let k = 0; k < n; k++) {
    const c = k * p;
    d += (k ? "L" : "M") + pt(rr, c - p / 2) + "L" + pt(rr, c - p * .27) + "L" + pt(ra, c - p * .15)
       + "L" + pt(ra, c + p * .15) + "L" + pt(rr, c + p * .27);
  }
  return d + "Z";
}
function addGear(id, n, cx, cy, phase) {
  const r = GEAR_M * n / 2;
  svgEl("circle", { cx, cy, r, class:"dash" }, G);                         // pitch circle (construction line)
  const g = svgEl("g", { class:"rot" }, G);
  g.style.transformOrigin = `${cx}px ${cy}px`;
  const body = svgEl("g", { transform:`translate(${cx} ${cy})` }, g);
  svgEl("path", { d:toothPath(n), class:"tooth" }, body);
  svgEl("circle", { r:r * .3, class:"aux" }, body);
  svgEl("circle", { r:GEAR_M * .9, class:"aux" }, body);
  if (n >= 14) for (let k = 0; k < 4; k++) {                               // lightening holes
    const a = k * Math.PI / 2;
    svgEl("circle", { cx:(r * .58 * Math.cos(a)).toFixed(1), cy:(r * .58 * Math.sin(a)).toFixed(1), r:r * .14, class:"aux" }, body);
  }
  svgEl("path", { d:`M${cx - r - 14} ${cy}H${cx + r + 14}M${cx} ${cy - r - 14}V${cy + r + 14}`, class:"dash" }, G);  // centre marks
  svgEl("text", { x:cx + r * .38, y:cy - r * .42, class:"lbl" }, G).textContent = `${id} Z${n}`;
  const gear = { id, n, cx, cy, angle:phase, dir:1, el:g };
  gears.push(gear);
  return gear;
}
// Place `n`-tooth gear meshing with `drv` at `deg` direction, phased so a tooth meets a gap.
function meshWith(drv, id, n, deg) {
  const dist = GEAR_M * (drv.n + n) / 2, a = deg * Math.PI / 180;
  const cx = drv.cx + dist * Math.cos(a), cy = drv.cy + dist * Math.sin(a);
  const ratio = drv.n / n, pitch = 360 / n;
  const phase = -ratio * (drv.angle - deg) + deg + 180 - pitch / 2;
  const g = addGear(id, n, +cx.toFixed(1), +cy.toFixed(1), phase);
  g.dir = -drv.dir;
  return g;
}
function setAngles(animate) {
  for (const g of gears) {
    g.el.style.transition = animate ? "" : "none";
    g.el.style.transform = `rotate(${g.angle}deg)`;
  }
}
function buildGears() {
  const A = addGear("G1", 14, 130, 800, 0);
  const B = meshWith(A, "G2", 24, -20);
  meshWith(B, "G3", 10, 40);
  meshWith(B, "G4", 18, -12);
  const E = addGear("G5", 12, 610, 260, 0);
  meshWith(E, "G6", 8, 150);
  // dimension line between G1 and G2 centres, like a real drawing
  svgEl("path", { d:`M${A.cx} ${A.cy}L${B.cx} ${B.cy}`, class:"aux" }, G);
  svgEl("text", { x:(A.cx + B.cx) / 2 - 30, y:(A.cy + B.cy) / 2 - 10, class:"lbl" }, G).textContent = `a = ${GEAR_M * (A.n + B.n) / 2}`;
  setAngles(false);
}
function tick() {
  for (const g of gears) g.angle += g.dir * 360 / g.n;    // one tooth per second, every gear
  setAngles(true);
}
buildGears();
if (!reduced) setInterval(tick, 1000);

// ---- Looping sketches: small technical drawings of what the system looks after ----------
// Each drawing lives in a 200x200 box; paths use pathLength=1 so one dash value fits all.
const ring = (x, y, r) => `M${x - r} ${y}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0`;
const SKETCHES = [
  { t:"DWG-01 · FLOOR PLAN", d:["M10 30H190V180H10Z", "M10 100H90V180", "M90 30V70", "M120 100H190",
      "M90 70A30 30 0 0 1 120 100", "M10 194H190", "M10 189V199", "M190 189V199", ring(150, 140, 6), ring(45, 60, 6)] },
  { t:"DWG-02 · SERVER RACK", d:["M60 10H140V190H60Z", "M66 28H134V46H66Z", "M66 54H134V72H66Z", "M66 80H134V98H66Z",
      "M66 106H134V150H66Z", ring(74, 37, 3), ring(74, 63, 3), ring(74, 89, 3), "M134 37C170 37 168 120 192 140", "M100 190V198"] },
  { t:"DWG-03 · NETWORK SWITCH", d:["M10 70H190V130H10Z", "M10 78H190",
      "M24 92H36V106H24Z", "M42 92H54V106H42Z", "M60 92H72V106H60Z", "M78 92H90V106H78Z",
      "M96 92H108V106H96Z", "M114 92H126V106H114Z", "M132 92H144V106H132Z", "M150 92H162V106H150Z",
      ring(172, 99, 4), ring(181, 99, 4), "M30 106V150C30 160 40 166 50 166", "M66 106V146C66 156 60 170 40 180", "M10 140H190"] },
  { t:"DWG-04 · LAPTOP", d:["M45 40H155V120H45Z", "M52 47H148V113H52Z", "M30 120H170L182 140H18Z", "M88 130H112",
      "M70 70H105", "M70 82H125", "M70 94H95", ring(100, 43, 1.5)] },
  { t:"DWG-05 · CCTV CAMERA", d:["M40 60H140L160 80H60Z", "M40 60V80H60", "M60 80V96H160V80", "M150 88a6 6 0 1 0 0.1 0",
      "M90 96V130", "M70 130H110V140H70Z", "M90 140V180", "M60 180H120", "M168 70L190 58", "M168 88L192 92"] },
  { t:"DWG-06 · DESKTOP PC", d:["M20 40H130V120H20Z", "M27 47H123V113H27Z", "M65 120V140", "M45 140H105",
      "M145 30H185V170H145Z", "M152 45H178", "M152 55H178", ring(165, 150, 6), "M30 160H125L132 175H23Z"] },
  { t:"DWG-07 · UPS", d:["M50 20H150V185H50Z", "M60 35H140V75H60Z", "M70 47H95", "M70 59H120",
      "M110 100L96 125H108L94 150", ring(130, 165, 5), "M60 175H140", "M150 120H175V140H150"] },
  { t:"DWG-08 · PRINTER", d:["M60 20H140V65H60Z", "M30 65H170V140H30Z", "M50 140V185H150V140", "M65 155H135", "M65 168H120",
      ring(155, 80, 4), "M45 100H120"] },
  { t:"DWG-09 · NETWORK", d:[ring(100, 40, 12), ring(40, 120, 10), ring(100, 120, 10), ring(160, 120, 10), ring(60, 180, 8), ring(140, 180, 8),
      "M100 52L42 110", "M100 52V110", "M100 52L158 110", "M40 130L58 172", "M160 130L142 172"] },
  { t:"DWG-10 · ACCESS POINT", d:["M100 120V180", "M82 180H118", ring(100, 118, 6), "M80 104A28 28 0 0 1 120 104",
      "M68 92A45 45 0 0 1 132 92", "M56 80A62 62 0 0 1 144 80"] },
];
const SLOTS = [{ x:30, y:195, s:.95 }, { x:265, y:200, s:.85 }, { x:490, y:640, s:.95 }];   // clear of logo + gears
const SK = document.getElementById("sketches");
let nextSketch = 0;
function drawSketch(slot) {
  const spec = SKETCHES[nextSketch++ % SKETCHES.length];
  const g = svgEl("g", { class:"sk", transform:`translate(${slot.x} ${slot.y}) scale(${slot.s})` }, SK);
  const paths = spec.d.map(d => svgEl("path", { d, pathLength:1 }, g));
  svgEl("text", { x:10, y:-8 }, g).textContent = spec.t;
  paths.forEach((p, i) => setTimeout(() => p.classList.add("on"), 80 + i * 260));   // line by line
  const drawn = 80 + paths.length * 260 + 1400;
  setTimeout(() => g.classList.add("done"), drawn);
  setTimeout(() => g.classList.add("out"), drawn + 2600);                           // hold, then fade
  setTimeout(() => { g.remove(); drawSketch(slot); }, drawn + 3600);                // next drawing, same slot
}
// Reduced motion: the sketches are decoration only, so they are simply not shown.
if (!reduced) SLOTS.forEach((slot, i) => setTimeout(() => drawSketch(slot), 600 + i * 2200));

// WHY wait for fonts: letter positions are measured from the real font, not the fallback.

// ---- TH / EN (prototype of T-09d: Thai is the default; the choice is remembered per browser) ----
const I18N = { th: {"pw.subGoogle": "ใช้บัญชี Google ที่ได้รับเชิญ หรือชื่อผู้ใช้และรหัสผ่าน", "e.google_off": "ยังไม่ได้ตั้งค่าการเข้าสู่ระบบด้วย Google", "e.google_expired": "ใช้เวลานานเกินไป กด Sign in with Google อีกครั้ง", "e.google_cancelled": "ยกเลิกการเข้าสู่ระบบด้วย Google", "e.google_failed": "Google ยืนยันตัวตนไม่สำเร็จ ลองใหม่ ถ้ายังไม่ได้ให้ผู้ดูแลตรวจการตั้งค่า", "e.google_unreachable": "ต่อกับ Google ไม่ได้ ตรวจอินเทอร์เน็ต หรือใช้รหัสผ่านแทน", "e.google_not_verified": "บัญชี Google นี้ใช้ไม่ได้ ต้องเป็น Gmail หรือบัญชีองค์กรที่ยืนยันอีเมลแล้ว", "e.google_not_invited": "บัญชี Google นี้ยังไม่ได้รับเชิญ ติดต่อผู้ดูแลระบบ", "pw.sub": "ใช้ชื่อผู้ใช้และรหัสผ่านที่ฝ่าย IT สร้างให้", "pw.user": "ชื่อผู้ใช้", "pw.pass": "รหัสผ่าน", "pw.submit": "เข้าสู่ระบบ", "pw.note": "ไม่มีการสมัครเอง · ลืมรหัสให้ติดต่อผู้ดูแลระบบ", "pw.changeTitle": "ตั้งรหัสผ่านใหม่", "pw.changeSub": "รหัสนี้เป็นรหัสชั่วคราว ตั้งรหัสของคุณเองก่อนใช้งาน", "pw.current": "รหัสชั่วคราว", "pw.new": "รหัสผ่านใหม่ (อย่างน้อย 10 ตัว)", "pw.again": "พิมพ์รหัสใหม่อีกครั้ง", "pw.save": "บันทึกและเข้าใช้งาน", "e.invalid_login": "ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง", "e.too_many_attempts": "ลองผิดหลายครั้ง รอสักครู่แล้วลองใหม่ (บัญชีถูกพัก 15 นาที)", "e.local_only": "เข้าสู่ระบบได้เฉพาะจากเบราว์เซอร์บนเครื่องเซิร์ฟเวอร์", "e.forbidden": "เปิดหน้านี้จากที่อยู่ที่ระบบไม่อนุญาต", "e.store_error": "ระบบอ่านฐานข้อมูลไม่ได้ ลองใหม่ภายหลัง", "e.network": "เชื่อมต่อเซิร์ฟเวอร์ไม่ได้", "e.generic": "เข้าสู่ระบบไม่สำเร็จ", "e.wrong_password": "รหัสชั่วคราวไม่ถูกต้อง", "e.password_short": "รหัสผ่านต้องมีอย่างน้อย 10 ตัว", "e.password_long": "รหัสผ่านยาวเกินไป", "e.password_has_username": "รหัสผ่านต้องไม่มีชื่อผู้ใช้อยู่ข้างใน", "e.password_common": "รหัสนี้เดาง่ายเกินไป", "e.password_unchanged": "รหัสใหม่ต้องต่างจากรหัสเดิม", "e.password_mismatch": "รหัสใหม่สองช่องไม่ตรงกัน", "e.unauthorized": "หมดเวลา เข้าสู่ระบบอีกครั้ง", "login.title": "เข้าสู่ระบบ", "login.sub": "ใช้บัญชี Google ของบริษัทที่ได้รับเชิญแล้วเท่านั้น", "login.note": "โดเมนที่อนุญาต: @factory.example · ไม่มีการสมัครเอง — ขอสิทธิ์จาก it_admin", "prov.title": "เลือกผู้ให้บริการ AI", "prov.sub": "เฉพาะ it_admin · เปลี่ยนภายหลังได้ที่ ตั้งค่า › นโยบายโมเดล", "prov.connect": "ทดสอบและเชื่อมต่อ", "prov.note": "บันทึกใน Audit log ว่าใครตั้งค่าเมื่อไร · ไม่มีการเก็บ key/โค้ดไว้ในหน้าเว็บหรือ log", "prov.skip": "ข้ามไปก่อน › เข้าแอป", "demo.fail": "ลองล้มเหลว", "demo.notInvited": "ไม่ได้รับเชิญ", "demo.replay": "เล่นใหม่", "skip": "ข้าม ›"}, en: {"pw.subGoogle": "Use your invited Google account, or your user name and password", "e.google_off": "Google sign-in is not set up", "e.google_expired": "That took too long. Press Sign in with Google again.", "e.google_cancelled": "Google sign-in was cancelled", "e.google_failed": "Google could not confirm who you are. Try again, then ask your administrator.", "e.google_unreachable": "Cannot reach Google. Check the network or use your password.", "e.google_not_verified": "This Google account cannot be used: it must be Gmail or a Workspace account with a verified address", "e.google_not_invited": "This Google account has not been invited. Ask your administrator.", "pw.sub": "Use the user name and password your IT team created", "pw.user": "User name", "pw.pass": "Password", "pw.submit": "Sign in", "pw.note": "No self sign-up · ask your administrator if you forget the password", "pw.changeTitle": "Set a new password", "pw.changeSub": "This password is temporary. Set your own before you continue.", "pw.current": "Temporary password", "pw.new": "New password (at least 10 characters)", "pw.again": "Type the new password again", "pw.save": "Save and continue", "e.invalid_login": "Wrong user name or password", "e.too_many_attempts": "Too many attempts. Wait and try again (the account pauses for 15 minutes).", "e.local_only": "Sign in from a browser on the server computer", "e.forbidden": "This address is not allowed to sign in", "e.store_error": "The database cannot be read. Try again later.", "e.network": "Cannot reach the server", "e.generic": "Sign-in failed", "e.wrong_password": "The temporary password is wrong", "e.password_short": "The password needs at least 10 characters", "e.password_long": "The password is too long", "e.password_has_username": "The password must not contain the user name", "e.password_common": "That password is too easy to guess", "e.password_unchanged": "The new password must differ from the old one", "e.password_mismatch": "The two new passwords differ", "e.unauthorized": "Timed out. Sign in again.", "login.title": "Sign in", "login.sub": "Use your invited company Google account only", "login.note": "Allowed domain: @factory.example · no self sign-up — ask it_admin for access", "prov.title": "Choose an AI provider", "prov.sub": "it_admin only · change later in Settings › Model policy", "prov.connect": "Test and connect", "prov.note": "Audit log records who changed it and when · keys/codes are never kept in the page or logs", "prov.skip": "Skip for now › open app", "demo.fail": "Try a failure", "demo.notInvited": "Not invited", "demo.replay": "Replay", "skip": "Skip ›"} };
const AI_TEXT_EN = { not_connected:"not connected", connected:"connected", limit:"quota reached — waiting for reset", relogin:"sign-in expired" };
const AI_TEXT_TH = { ...AI_TEXT };
let lang = "th";
try { lang = localStorage.getItem("vissanic-lang") === "en" ? "en" : "th"; } catch (e) {}
function applyLang() {
  document.documentElement.lang = lang;
  document.querySelectorAll("[data-i18n]").forEach(el => {
    const v = I18N[lang][el.dataset.i18n];
    if (v !== undefined) el.textContent = v;                       // textContent only — no markup from dictionaries
  });
  Object.assign(AI_TEXT, lang === "en" ? AI_TEXT_EN : AI_TEXT_TH);
  setAi(aiState, currentProviderLabel);
  const b = document.getElementById("langBtn");
  b.replaceChildren(); const a = document.createElement(lang === "th" ? "span" : "b"), c = document.createElement(lang === "en" ? "span" : "b");
  a.textContent = "TH"; c.textContent = "EN"; b.append(a, " · ", c);
  if (document.body.classList.contains("docked")) drawLine(false); // text length changed
}
document.getElementById("langBtn").onclick = () => {
  lang = lang === "th" ? "en" : "th";
  try { localStorage.setItem("vissanic-lang", lang); } catch (e) {}
  applyLang();
};
applyLang();
// ---- real sign-in (user name + password); the demo buttons stay when the server says "demo" -------
let passwordMode = false, errorKey = "";
function showError(key) {
  errorKey = key;
  const box = $("err");
  box.textContent = key ? (I18N[lang]["e." + key] || I18N[lang]["e.generic"]) : "";
  box.classList.toggle("show", Boolean(key));
  if (document.body.classList.contains("docked")) drawLine(false);
}
// Our own keys in data-i18n, so a language switch keeps the right sentence.
function retitle(id, key) { const el = $(id); el.dataset.i18n = key; el.textContent = I18N[lang][key]; }
async function authCall(path, payload) {
  let reply, body;
  try {
    reply = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload), cache: "no-store" });
    body = await reply.json();
  } catch (e) { throw new Error("network"); }
  if (!reply.ok) throw new Error((body && body.error && body.error.code) || "generic");
  return body.data;
}
const openApp = () => { location.href = "app.html?building=rpd"; };
function askNewPassword() {
  $("signForm").hidden = true; $("newForm").hidden = false; $("loginSub").hidden = true;
  retitle("t", "pw.changeTitle");
  showError("");
  $("newForm").elements.current.focus();
}
async function submit(form, action) {
  const button = form.querySelector("button");
  button.disabled = true; showError("");
  try { await action(form.elements); }
  catch (e) { showError(e.message); }
  button.disabled = false;
}
$("signForm").onsubmit = (event) => {
  event.preventDefault();
  submit($("signForm"), async (f) => {
    const me = await authCall("/api/v1/auth/login", { username: f.username.value, password: f.password.value });
    const typed = f.password.value;
    f.password.value = "";                                       // never keep it in the page
    if (me.must_change) { askNewPassword(); $("newForm").elements.current.value = typed; $("newForm").elements.next.focus(); }
    else openApp();
  });
};
$("newForm").onsubmit = (event) => {
  event.preventDefault();
  submit($("newForm"), async (f) => {
    if (f.next.value !== f.again.value) throw new Error("password_mismatch");
    await authCall("/api/v1/auth/password", { current: f.current.value, new: f.next.value });
    $("newForm").reset();
    openApp();
  });
};
async function usePasswordMode(google) {
  passwordMode = true;
  $("gbtn").hidden = !google;                        // shown when the server has a Google client
  $("gbtn").onclick = () => { location.href = "/auth/google/start"; };
  const problem = new URLSearchParams(location.search).get("error");
  if (problem) {                                     // why Google sign-in came back here
    history.replaceState(null, "", location.pathname);
    showError(/^[a-z_]{1,40}$/.test(problem) ? problem : "generic");
  }
  document.querySelectorAll(".demo").forEach((d) => { if (d.closest("#step1")) d.hidden = true; });
  $("signForm").hidden = false;
  $("cardTag").textContent = "AUTH · PASSWORD";
  retitle("loginSub", google ? "pw.subGoogle" : "pw.sub"); retitle("loginNote", "pw.note");
  $("aiChip").onclick = null; $("aiChip").tabIndex = -1; $("aiChip").removeAttribute("title");
  try {
    const status = await (await fetch("/api/v1/ai/status")).json();
    setAi(status.data.state === "connected" ? "connected" : "not_connected");
  } catch (e) { /* the chip stays "not connected" */ }
  try {
    const reply = await fetch("/api/v1/auth/me", { cache: "no-store" });
    if (reply.ok) { if ((await reply.json()).data.must_change) askNewPassword(); else openApp(); }
  } catch (e) { showError("network"); }
  if (document.body.classList.contains("docked")) drawLine(false);
}
$("langBtn").addEventListener("click", () => { if (errorKey) showError(errorKey); });
fetch("/api/v1/auth/mode", { cache: "no-store" })
  .then((reply) => (reply.ok ? reply.json() : null))
  .then((body) => { if (body && body.data && body.data.mode === "password") return usePasswordMode(body.data.google === true); })
  .catch(() => {});

// fonts.ready alone can resolve before a font that is not used yet starts loading, so ask for it.
const fontLoad = document.fonts ? document.fonts.load('700 100px "IBM Plex Sans Thai"').catch(() => {}) : Promise.resolve();
// Sent back by a failed Google sign-in: show the reason at once, without the intro.
const cameBack = new URLSearchParams(location.search).has("error");
fontLoad.then(() => { buildLogo(); if (cameBack) finish(); else play(); });
