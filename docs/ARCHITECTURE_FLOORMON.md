# ARCHITECTURE — CHENG Floor Monitor

สถานะ: ร่างสถาปัตยกรรม — **ยังไม่เริ่มสร้าง** · อ้างอิง `docs/PLAN.md`
วันที่: 2026-11-24 · แก้ล่าสุด 2026-11-26 (ตามผลตรวจ `docs/AUDIT.md` A-1..A-58 และรอบ 5 A-67..A-82 = "แก้รอบ 5b"; การตัดสินรอบ 5b รวมที่ §5.33) · ผู้เขียน: architect

> ชื่อไฟล์ไม่ใช่ `ARCHITECTURE.md` เพราะ Windows ไม่แยกตัวพิมพ์เล็ก/ใหญ่ และมี
> `docs/architecture.md` (สถาปัตยกรรม Phase 1 ของ CHENG) อยู่แล้ว — ไฟล์นั้นยังเป็นจริงสำหรับ
> ส่วน collector/rule/alert เดิม ไฟล์นี้ครอบเฉพาะส่วนที่เพิ่ม (Floor Monitor)

## 1. หลักการออกแบบ

1. **ต่อยอด ไม่เขียนใหม่:** ใช้ collectors, rule engine, alert, storage, harness เดิมของ CHENG
2. **ไม่แก้ repo 42:** `cub3d` และ `ft_irc` เป็นงานส่งตรวจ — ก๊อปอัลกอริทึม/ใช้ไบนารีเป็นแหล่งอ้างอิง
   ไม่แก้ต้นฉบับ (ผลสำรวจ: ทั้งสองไม่มีช่องรับข้อมูลสด/ไม่มี WebSocket)
3. **กรองด้วยกฎก่อนเรียก AI** (ตามหลักเดิม): rule engine ตัดสินก่อน AI เพียงอธิบายและเสนอ
4. **ไม่เชื่อตัวตนจาก nick:** IRC nick ปลอมได้ — การกระทำที่มีผลต้องมาจากช่องทางที่ยืนยันสิทธิ์
5. **Local-first:** ข้อมูลพนักงานและไฟล์ไม่ออกนอกเครื่องโดยค่าเริ่มต้น; ใช้ LLM ภายนอกต้องเปิดเอง
6. **ทุกอย่างที่ข้ามโมดูลต้องผ่าน interface ที่ freeze ในข้อ 5** — เปลี่ยนต้องผ่าน architect

## 2. ภาพรวมส่วนประกอบ

### 2.1 ภาพรวมปัจจุบัน (ใช้อันนี้ — แทนภาพรอบแรกใน §2.2; แก้ตาม AUDIT A-15)

```
Browser (JS ล้วน: 2D SVG map, UI, แชท)  ← Google login (OIDC) → session cookie   [3D removed by user decision 2026-11-27 — was "raycaster 3D/2D"]
        │ HTTPS/WS (ตรวจ Origin/CSRF/rate limit)
┌───────▼──────── CONTROL PLANE (Python asyncio, process เดียว, user fm-core) ───────────┐
│ FastAPI+WS hub │ event bus │ rule engine/analyzer │ Supervisor (state machine §5.20)  │
│ ProviderRouter→LLMProvider │ approvals(hash)+authz │ case/ticket/skill-lib/digest    │
│ scheduler (philo) │ wizard │ connector core │ ingest │ audit (fm_audit)               │
└──┬──────────┬───────────┬────────────────┬───────────────────────┬──────────────────┘
 PostgreSQL  ircserv     cli-lane          action-executor         parse_worker
 (role แยก,  (C ไม่แก้)   (claude/codex/    (accounts/workspace/    (สิทธิ์ต่ำ ไม่มี
  RLS, audit  ↔ IRC bot   agy; OS user      notify; รับคำขอที่เซ็น   เครือข่าย/credential)
  INSERT-only) (Python)    แยก §5.13)        ผ่าน socket ในเครื่อง §5.25)
Probes: ping/SNMP/osquery/discovery (+SimProbe) · collector ฝั่ง Windows (eventlog) → ingest (§5.25 ฎ)
```

| ตัวทำ | OS user | ถือ | ห้ามเห็น |
|---|---|---|---|
| control plane | `fm-core` | DB role `fm_control`, กุญแจเซ็นคำขอ | credential ของ API ภายนอก, ไฟล์ล็อกอิน CLI |
| `cli-lane` (claude/codex/agy; รวม `claude_cli` ของ §5.6) | `fm-claude`, `fm-codex`, `fm-agy` | ล็อกอินของ CLI นั้น | DB, socket ของ executor, โฟลเดอร์แผนกอื่น |
| `action-executor` ต่อชนิด (4: accounts/workspace/notify/probe) | `fm-exec-accounts`, `fm-exec-workspace`, `fm-exec-notify`, `fm-exec-probe` | credential ของชนิดนั้น + role `fm_exec_*` | LLM/ไลบรารี parser, ข้อความผู้ใช้ดิบ |
| `parse_worker` | `fm-parse` | ไม่มี | เครือข่าย, credential, DB |
| worker ต่อแผนก (ระดับแยก 2, §5.11) | `fm-dept-<id>` | RAG ของแผนก + role `fm_dept_<id>` | แผนกอื่น |

**คำศัพท์:** `cli-lane` = ตัวรัน AI CLI (§5.13); `action-executor` = ตัวทำการกระทำที่ถือ credential (§5.25); สองอย่างนี้ **ห้ามใช้ OS user ร่วมกัน**

### 2.2 ภาพรอบแรก (ล้าสมัย — เก็บไว้ดูที่มา; ใช้ §2.1)

```
 [Probes]──►[Collector Runner]──►[Rule Engine]──►[Status Store (PostgreSQL)]──┐
   real: ping/port/eventlog           (เดิม, ขยาย)      ▲                   │ events
   sim : SimProbe ◄─ scenario file                      │                   ▼
                                                  [Analyzer]          [Event Bus]
                                              (กลุ่มเหตุ+สาเหตุ,         │   │   │
                                               LLM อธิบาย)               │   │   │
                                                                         ▼   ▼   ▼
                          [Remediation Engine]◄──────────────── [Alert Dispatch] [WS Hub]──►[Viewer 3D (web)]
                            runbooks L0/L1/L2     approve (UI)      IRC/Email      │  ▲
                                   ▲              via #it-ops          │            │  │ chat
                                   │                                    ▼            ▼  │
                                   └──────────────[CHENG IRC Bot]◄──►[ircserv]◄──►[WS↔IRC Gateway]
                                                       │                 (ไม่แก้)        ▲
                                                  [LLM Provider]                   browser chat panel
                                                  ProviderRouter
```

| ส่วน | ภาษา/ที่อยู่ | ที่มา |
|---|---|---|
| Probes + Collector Runner | Python · `collectors/` (+ `floormon/probes/`) | เดิม + ขยาย |
| Rule Engine | Python · `engine/` | เดิม ขยายกฎการจัดกลุ่ม |
| Status Store | PostgreSQL · `floormon/store/` (D17, §5.26); `storage/db.py` เดิม (SQLite) คงไว้ไม่แตะ | ใหม่ (ฝั่ง CHENG) |
| Analyzer (จัดกลุ่มเหตุ/สาเหตุ) | Python · `floormon/analyzer/` | ใหม่ |
| Event Bus | Python in-process (asyncio) · `floormon/bus.py` | ใหม่ |
| WS Hub + static server | Python (FastAPI + uvicorn) · `floormon/server/` | ใหม่ |
| Viewer 2D **[3D removed by user decision 2026-11-27 — was "Viewer 3D / พอร์ต DDA ของ cub3d"]** | JS ES modules ไม่มี build step · `floormon/viewer/` | ใหม่ (2D SVG navy-map) |
| Floor model | `.cub` + `floor.json` · `floormon/floors/` | ใหม่ |
| IRC server | `ircserv` ไบนารี C++98 **ไม่แก้** (ใช้ผ่าน WSL) | ft_irc |
| CHENG IRC Bot | Python asyncio IRC client · `floormon/irc/bot.py` | ใหม่ |
| WS↔IRC Gateway | Python · `floormon/irc/gateway.py` | ใหม่ |
| LLM Provider layer | Python · `ai/providers/` | ใหม่ (ห่อ `ai/brain.py` เดิม) |
| Remediation Engine | Python · `floormon/remediation/` (runbook registry เท่านั้น); ตัวทำจริงอยู่ที่ `floormon/executor/` (`action-executor` §5.25 ค) และ audit ที่ `floormon/audit_log/` | ใหม่ |
| File Tools (แปลงไฟล์) | Python + LibreOffice/pandoc local · `floormon/filetools/` | ใหม่ |
| Lab Simulator | Python scenario runner · `floormon/lab/` | ใหม่ |

## 3. การตัดสินใจหลัก (ADR ย่อ)

| # | เรื่อง | เลือก | ทางเลือกที่ไม่เลือก | เหตุผล |
|---|---|---|---|---|
| D1 | ตัวแสดงผล 3D | Web (JS, Canvas 2D raycaster) | native C+MiniLibX เป็นหลัก | รันบนเครื่องใดก็ได้ เดโมง่าย; MiniLibX ต้อง Linux/WSLg; native เป็นโบนัส M7 |
| D2 | ข้อมูลผัง | `.cub` มาตรฐาน + `floor.json` ข้างไฟล์ | ขยายไวยากรณ์ `.cub` | parser/ไฟล์เดิมยังเปิดใน cub3D ได้; metadata ไม่ปน |
| D3 | IRC server | ใช้ `ircserv` เดิมไม่แก้ | เพิ่ม WebSocket เข้า server | ไม่ทำให้งานส่งตรวจเสีย; ชุดทดสอบ 85 เคสยังใช้เป็น gate |
| D4 | บอท | Python IRC client ภายนอก | ขยายบอทเสมือนใน `Bot.cpp` | โจทย์ 42 ห้าม client เฉพาะงานนั้น; โปรเจกต์นี้ไม่ติด, เรียก LLM ใน C++98 ไม่สมเหตุสมผล |
| D5 | Backend web | FastAPI + uvicorn | aiohttp / Node | Python ต่อเนื่องจาก CHENG; WebSocket + static ในตัว |
| D6 | ไฟล์จากพนักงาน | อัปโหลดผ่าน HTTP (web UI) เข้า sandbox แล้วส่ง `file_id` ให้บอท | DCC ผ่าน IRC | IRC/DCC จากเบราว์เซอร์ใช้ไม่ได้; HTTP ควบคุมขนาด/ชนิด/สิทธิ์ได้ |
| D7 (แก้ 2026-11-25, AUDIT A-1) | อนุมัติ runbook/การกระทำ | **UI ที่ล็อกอินด้วย Google เท่านั้น** ผ่านระเบียน `fm_approval` ที่ผูก hash ของพารามิเตอร์ (§5.25); IRC `#it-ops` ใช้แจ้งว่ามีคำขอรอ + ลิงก์เท่านั้น **ไม่มีผลอนุมัติ** | อนุมัติด้วย `!approve` ของผู้มี `+o` ใน IRC (เดิม) | `ircserv` ใช้รหัสผ่านร่วม ไม่มีตัวตนจริง และอนุมัติทาง IRC ไม่ผูก hash/ตรวจเป้าหมาย จึงข้ามรั้ว SEC-1/SEC-2 |
| D8 | Event Bus | in-process asyncio | Redis/MQ | ไซต์เดียว ไม่ต้องมีบริการเพิ่ม; แยกกระบวนการได้ภายหลังถ้า interface คงเดิม |
| D9 | Sim vs real | `Probe` interface เดียว มี `RealProbe` กับ `SimProbe` | โค้ดทดสอบแยก | เดโมและ eval ใช้เส้นทางโค้ดเดียวกับของจริง |
| D10 | บทบาท ircserv | ตัวส่งต่อข้อความเท่านั้น; บอทเป็น client เดียวที่ส่งเข้า Claude | ให้ agent ต่อ IRC เองทีละตัว | จุดเข้า-ออกเดียวตรวจสอบ/จำกัดอัตราได้; agent ไม่เห็นเครือข่าย IRC |
| D11 | agent ต่อแผนก | หนึ่งแผนก = หนึ่ง agent: context, RAG, memory, tool allowlist แยกขาดกัน; ข้ามแผนกด้วย handoff เท่านั้น | agent เดียวสลับ prompt/RAG ตามแผนก | ลดการรั่วด้วยโครงสร้างโค้ด/ข้อมูล ไม่ใช่คำสั่งใน prompt — **ความแข็งแรงขึ้นกับระดับการแยก 1 หรือ 2 ใน §5.11 (AUDIT A-6)** |
| D12 | การรันพร้อมกัน | scheduler แบบ philosophers: worker ต่อแผนกค่าเริ่มต้น 1 ตัว + ล็อกทรัพยากรร่วมแบบเรียงลำดับ + watchdog | รันอิสระไม่ประสาน / serial ทั้งระบบ | ใช้ทรัพยากรร่วม (โควตา LLM, อุปกรณ์ที่กำลังแก้) ปลอดภัย ไม่ deadlock ไม่ทำใครอดคิว |
| D13 (แก้ 2026-11-25, AUDIT A-2) | ตัวตนผู้ใช้ → แผนก | **`fm_user` เป็นแหล่งเดียว** (role + dept; §5.21) ล็อกอิน Google → session cookie; IRC ผูกกับ `fm_user` ด้วยรหัสครั้งเดียวที่ออกใน UI และใช้เป็นช่องถาม/แจ้งเท่านั้น (ช่อง `#dept-<id>` `+i`+`+k` เป็นชั้นเสริม ไม่ใช่ตัวตน) | `clients.yaml` + token ใน `hello` (เดิม) / เชื่อ nick | สองแหล่งตัวตนขัดกันได้; คีย์ช่องแชร์ต่อได้; nick ปลอมได้ |
| D14 (แก้ 2026-11-26 ตามผู้ใช้เลือก Python ก่อน) | ตัวคุม AI CLI หลายเจ้า | **รอบแรก: ตัวรัน cli-lane เขียนด้วย Python** (`asyncio.create_subprocess_exec` ผ่านไฟล์ prompt, ไม่ใช้ shell, 1 lane = 1 OS user ผ่าน wrapper `fm-lane-<tool>`); **minishell เป็นตัวเลือกภายหลัง** (ตัวรันอีกแบบที่ใช้ interface เดียวกัน เมื่อต้องการแสดงงาน 42/พอร์ตโฟลิโอ) | minishell เป็นตัวรันหลักตั้งแต่ต้น / ใช้ bash | โค้ดสั้นกว่า ทดสอบง่าย ไม่มีความเสี่ยง shell expansion ของ minishell (§5.13 กฎ 1); interface `LaneRunner` เดียวกันจึงสลับได้โดยไม่แก้ส่วนอื่น; ข้อกำหนดความปลอดภัยของ lane ใน §5.13 ใช้เหมือนกัน |
| D15 | การแยกสิทธิ์ AI CLI | ผู้ใช้ OS แยกต่อ `cli-lane` + `fm-core` (control plane = Claude หลัก/orchestrator) + sudoers allowlist + log I/O (แนว Born2beroot) | รันทุกอย่างด้วย user เดียว | CLI เจ้าไหนถูกหลอกก็เห็นได้แค่ของ lane ตัวเอง; ได้ audit ระดับ OS เพิ่มจาก audit ระดับแอป |
| D16 | เลือก CLI | Claude หลักเลือกตามนโยบาย: ชนิดงาน + ความอ่อนไหวของข้อมูล + `allowed_clis` ของแผนก + ต้นทุน + สถานะ lane | ให้ LLM เลือกเสรี | ข้อมูลแผนกออกนอกเจ้าไหนได้ต้องเป็นนโยบาย ไม่ใช่ดุลพินิจของโมเดล |
| D17 | ฐานข้อมูลของ CHENG (ตัดสินโดยผู้ใช้ 2026-11-25) | **PostgreSQL** ผ่าน `floormon/store/` (psycopg3, SQL แบบ parameterized, migration เป็นไฟล์) **container `cheng_pg` ใหม่ของ CHENG บน Docker (ผู้ใช้เลือก ทาง ค 2026-11-26) ผูก `127.0.0.1` ต่อผ่าน TCP + scram (§5.26); แยกจาก `xauusd_pg` และ Windows PG15**; `storage/db.py` เดิม (SQLite) ไม่แตะ | SQLite เดียว | role แยกต่อส่วน + scram (ไม่ใช่ peer auth) + row-level security + audit แบบ append-only ที่ระดับ DB เข้ากับแผนแยกสิทธิ์; รองรับเขียนพร้อมกันหลายตัว; แลกกับต้องดูแลอีกบริการหนึ่ง (§5.26) |
| D18 (**ตัดสินแล้ว โดยผู้ใช้ 2026-11-26**) | ภาษา | Python 3.11+ (backend ทั้งหมด) + JavaScript ล้วนไม่มี build (viewer/UI); SQL/YAML/JSON/Markdown เป็นข้อมูล; C เฉพาะของเดิม (`ircserv`, minishell ตัวเลือก) | Go/Rust/TypeScript/C ทั้งระบบ | ต่อยอดโค้ดเดิม ~10k บรรทัด + เทสต์; งานส่วนใหญ่ I/O; โค้ดสั้นสุด; เปลี่ยนภาษาเฉพาะชิ้นที่ T-67 พิสูจน์ว่าช้า |
| D19 (ตัดสินโดยผู้ใช้ 2026-11-26) | UI | **เว็บ HTML + CSS + JS ล้วน (ES modules ไม่มี build/Node)** เสิร์ฟจาก FastAPI; แผนที่ 3D/2D = Canvas 2D เขียน raycaster เอง; แผงอื่นเป็น DOM + CSS variables (ธีมสว่าง/มืด) + `<dialog>`; ฟอนต์ไทยเก็บในเครื่อง (ไม่พึ่ง CDN); ติดตั้งเป็นแอปบนเครื่อง/มือถือด้วย **PWA** (manifest + service worker เล็ก); จอผนัง = เบราว์เซอร์โหมด kiosk; TUI (`cheng.py`) คงไว้สำหรับผู้ดูแลผ่าน SSH | React/Vite, Preact+htm (เก็บไว้เป็นทางเสริมเฉพาะหน้าฟอร์มถ้าเขียน DOM ตรงๆ ยากเกินไป), three.js, Electron/Tauri/PyQt, Streamlit, **UI แชทสำเร็จรูป (Open WebUI, OpenChat UI, chat-ui ฯลฯ — ผู้ใช้ตัดสิน 2026-11-26 ให้สร้างหน้าแชทเอง: ตัวตนซ้อน `fm_user`, ต้อง Node/build, RAM, เครื่องมือในตัว)** | ส่วนหลักเป็น Canvas React ไม่ช่วย; ไม่มี build = dependency ฝั่งหน้าเว็บเป็นศูนย์ ตรงเป้า §5.28; หลายผู้ใช้/หลายแผนกเข้าได้ทันทีผ่าน URL และ Google login ตาม §5.9/§5.21; ไม่ต้องติดตั้ง/อัปเดตทุกเครื่อง; เพิ่มกฎ UI ใน SECURITY §3 |
| D20 (ตัดสินโดยผู้ใช้ 2026-11-26) | ช่องทางพนักงาน | หน้าเว็บ/PWA (ผู้ล็อกอิน Google) + จุดแจ้งปัญหาหน้างานผ่าน QR (§5.30) + อีเมล; IRC สำหรับ IT | **แชท LINE OA ให้พนักงานคุยกับ agent (เสนอแล้วถูกยกเลิก)** | LINE มีโควตาข้อความ ต้องมีทางเข้า webhook จากอินเทอร์เน็ต และข้อมูลผ่านบุคคลที่สาม — ผู้ใช้ไม่เอา (LINE ส่งออกอย่างเดียวถึง IT/เจ้าของ ยังเป็นตัวเลือกเสริมของ T-66 ไม่ใช่แกน) |
| D21 (ผู้ใช้ยืนยัน 2026-11-26) | ช่องทาง HTTPS นอกเครื่องเซิร์ฟเวอร์ | **TryCloudflare quick tunnel ช่วงเดโม** + `server.public_base_url` เป็น config; เปลี่ยนเป็นโดเมนบริษัท/ใบรับรองจริงภายหลัง (§5.30) | โดเมนบริษัท+DNS challenge ตั้งแต่แรก / CA ภายในบนมือถือทุกเครื่อง / ไม่ทำ HTTPS | ไม่ต้องมีโดเมนและใบรับรองระหว่างเดโม; แลกกับ Cloudflare เห็นเนื้อหา (ห้าม confidential), URL สุ่ม, ไม่มี SLA และคำขอทาง tunnel ต้องถูกจัดเป็น untrusted |

## 4. โครงสร้างโฟลเดอร์ (ขอบเขตที่แต่ละงานแตะได้)

```
ai-agent-cli/
  ai/providers/            # LLM adapters (ใหม่)
  collectors/              # เดิม (+ probe adapters)
  engine/                  # เดิม (+ กฎจัดกลุ่ม)
  storage/db.py            # เดิม (SQLite, โหมด CLI เดิม — ไม่แตะ)
  floormon/store/          # ใหม่: PostgreSQL (psycopg3) + migrations/ (D17, §5.26)
  floormon/
    probes/                # Probe interface, RealProbe, SimProbe
    analyzer/              # จัดกลุ่มเหตุ + สาเหตุที่น่าจะเป็น
    bus.py
    server/                # FastAPI: WS hub, upload, static, /api
    viewer/                # JS: cub parse, 2D SVG map, net, chat panel  [3D removed by user decision 2026-11-27 — raycaster/minimap/HUD deleted]
    floors/                # *.cub, floor.json, textures
    irc/                   # bot.py, gateway.py, split.py (ตัดบรรทัด UTF-8)
    remediation/           # runbook registry (ตัวทำจริง = executor/, audit = audit_log/)
    executor/ approvals/ authz/ security/   # action-executor, fm_approval, authorize(), parse_worker (§5.25)
    auth/ google/ gate/    # fm_user/session, Google OIDC/Directory, Access Gate (§5.9, §5.21)
    orchestrator/ sandbox/ lanes/ # Supervisor + state machine (§5.20); sandbox/ = parse_worker/file sandbox; lanes/ = `LaneRunner` (§5.13, T-80)
    audit_log/ hardening/  # fm_audit hash chain (§5.26), ตรวจแข็งแรงของระบบ
    departments/ llmpolicy/ connectors/ skilllib/ chat/ digest/ trends/ caselog/ tickets/ workorder/ assets/ setup/ ...
    # หมายเหตุ: ขอบเขตจริงต่อ task = whitelist ในแต่ละ task ของ TASKS.md (แหล่งอ้างอิง); ที่นี่เป็นแผนที่คร่าว
    filetools/             # converters (local), file sandbox
    lab/                   # scenarios, sim hosts
  vendor/ircserv           # ไบนารี/สคริปต์ build ของ ft_irc (ก๊อป ไม่แก้)
  docs/
```

## 5. Interface ที่ FREEZE (ผู้ที่เปลี่ยนต้องผ่าน architect)

### 5.1 Status model
- `Status` = `OK | WARN | DOWN | UNKNOWN`
- ลำดับความรุนแรง `DOWN > WARN > UNKNOWN > OK`; สถานะห้อง = สถานะที่แย่สุดของอุปกรณ์ที่ `critical:true`
  (อุปกรณ์ไม่ critical ลดได้อย่างมากแค่ `WARN`)
- ค่าเริ่มต้นการเปลี่ยนสถานะ: ล้มเหลวติดกัน 2 ครั้งจึงเป็น `DOWN` (กันกระพริบ); ค่าปรับได้ใน `engine/thresholds.py`

### 5.2 Probe
- `Probe.check(target) -> ProbeResult{ok:bool, latency_ms?:int, detail:str, ts}`
- `target` ระบุด้วย `device_id` (คีย์กลางของระบบ); ชนิด probe: `ping | tcp | http | eventlog | service`
- **ที่อยู่จริงที่ใช้ probe (IP/host) resolve จาก binding ปัจจุบันใน `fm_device` ไม่ใช่ค่าตายตัวใน `floor.json` (A-67, แก้รอบ 5b):** `floor.json` เก็บแค่ `device_id` + ตำแหน่งบนผัง; collector ถามตัว resolver ("device_id → last_seen_ip/expected_ip ปัจจุบัน") ก่อน probe ทุกครั้ง → ย้ายเครื่องแล้วได้ IP ใหม่ในช่วงถูก (`relocated_ok`/`resolved`, §5.32) ทำให้ probe ใช้ IP ใหม่ ไม่เกิด `DOWN` ปลอมเพราะยัง ping IP เดิม
- `SimProbe` อ่านผลจาก scenario (ตาราง device_id → timeline ok/fail)
- **`DeviceResolver` (freeze, A-83/FX-41 — ข้อเสนอ ยังไม่ได้ทดสอบ):** `resolve(device_id) -> host | None` คืน IP/host ปัจจุบันจาก binding ใน `fm_device` (§5.32); **`None` = ยังไม่รู้ที่อยู่ → collector ถือเป็น `UNKNOWN` ไม่ใช่ `DOWN`** (กัน `DOWN` ปลอมของเครื่องที่ย้าย/ยังไม่มีทะเบียน); เจ้าของ implement = T-89 (ทะเบียน `fm_device`), ผู้เรียก = collector runner ของ T-07 (ก่อน T-89 ใช้ stub/fixture binding ที่ประกาศไว้). อินเทอร์เฟซนี้ไม่พึ่งการตัดสินของมนุษย์ (อิงการตัดสิน A-67 ที่ freeze แล้ว) จึง freeze ได้

### 5.3 floor.json (schema ย่อ v1)
```
{ "version": 1,
  "cub": "office1.cub",
  "rooms":   [ { "id": "meeting-1", "name": "ห้องประชุม 1",
                 "cells": [[x,y], ...] | "rect": [x0,y0,x1,y1] } ],
  "devices": [ { "id": "ap-meeting-1", "room": "meeting-1",
                 "pos": [x,y], "critical": true,
                 "probe": { "type": "ping" } } ],
  "links":   [ { "from": "sw-core", "to": "ap-meeting-1" } ] }
```
- **`fm_device` เป็นแหล่งตัวตนอุปกรณ์เดียว (A-67, แก้รอบ 5b):** `floor.json` `devices[]` เก็บเฉพาะ **`id`, `room`, `pos`, `critical`, `probe.type`, `zone?`** (ตรงกับตัวอย่างด้านบน + ฟิลด์ `zone` optional ของ §5.15) — **ไม่เก็บ `target` (IP) และไม่เก็บ `kind`/`dept`/`mac`/`ot` ซ้ำ**; `kind`, `dept`, `mac`, `expected_ip`, `last_seen_ip` อยู่ที่ `fm_device` (§5.32) และเป้า probe resolve จาก binding ปัจจุบันของ `fm_device` (§5.2). `fm_asset` (ทะเบียนสินทรัพย์ Device Audit, §5.19/T-32/T-46) **เป็นส่วนขยายของ `fm_device` ด้วย FK `device_id`** (ไม่ใช่ตารางตัวตนคู่ขนาน); `it_infra` อ่าน "ทะเบียนอุปกรณ์ (S20)" = join `fm_device`+`fm_asset` ไม่ใช่สองแหล่งที่ขัดกัน. **การเรนเดอร์สไปรต์ตามชนิด (§6.3):** viewer ได้ `kind`/สถานะจาก `snapshot` (§5.5 — server เติมจาก `fm_device`) ไม่อ่านจาก `floor.json`; fixture ของ viewer (T-04, ทดสอบเดี่ยวก่อนมี server/`fm_device`) แนบ `kind` ในไฟล์ fixture ของตัวเองได้ แต่ **ไฟล์ `floor.json` จริงไม่เก็บ `kind`**. **schema `floor.json` v1 = ตัดสินแล้ว (รอบ 5b, A-93):** รายการฟิลด์ `devices[]` ข้างบน (`id, room, pos, critical, probe.type, zone?`) และการตัด target/kind/ot เขียนลงตัวอย่าง `office1.*` แล้ว → T-03 freeze ตามนี้ได้ (ไม่ต้องรออีก)
- `links` ใช้อนุมานสาเหตุ (ถ้าต้นทางล่ม ปลายทางทั้งหมดถือว่าล่มตาม → ไม่แจ้งซ้ำทีละเครื่อง); `links[].from/to` อ้าง `device_id` เดียวกับ `fm_device`
- ห้ามมี secret/รหัสผ่านใน floor.json; รหัสอยู่ใน `.env` เท่านั้น
- **`rect [x0,y0,x1,y1]` ปลายรวม (inclusive) — ผู้ใช้ตัดสิน 2026-11-26:** เงื่อนไขที่ถูกต้องคือ `0 ≤ x0 ≤ x1 < W` และ `0 ≤ y0 ≤ y1 < H` (W, H คือความกว้าง/สูงของแผนที่); x1 หรือ y1 ที่เท่ากับ W/H ถือว่าออกนอกแผนที่
- **Integer written form in `pos`, `rect`, `cells` (user decision 2026-11-27):** coordinates must be written as integers in the JSON source — `1.0` and `1e0` are rejected even though both equal 1. Python `json` returns `float` for `1.0`; JavaScript must check the raw JSON text since `JSON.parse` converts `1.0` → `1` (integer). Both sides reject the written form, not just the value.
- ตัวตรวจ (validator) ปฏิเสธไฟล์ผิดรูป: id ซ้ำ, ห้อง/อุปกรณ์อ้างอิงไม่มี, พิกัดนอกแผนที่/ทับผนัง, link วน, `device_id` ที่ไม่มีใน `fm_device` (เมื่อมีทะเบียนแล้ว), ห้องที่ไม่มีเซลล์เดินได้เลย (ทั้ง rect และ cells)
- **schema v1 extension (ผู้ใช้ตัดสิน 2026-11-27, task A):** `rooms[].name_en` optional string ≤60 chars (ป้ายภาษาอังกฤษบนแผนที่ viewer); `rooms[].kind` optional enum `"room"|"corridor"|"stairs"|"outdoor"` (default `"room"`, ใช้จัดสไตล์ viewer); top-level `doors[]` optional `[x, y, "h"|"v"]` — integer coords ในแผนที่, dir h=ผนังแนวนอนด้านบนของเซลล์ (x,y), v=ผนังแนวตั้งด้านซ้าย; ต้องติดขอบเซลล์ที่มีอย่างน้อยหนึ่งด้านเดินได้; ไฟล์ v1 เดิมที่ไม่มีฟิลด์เหล่านี้ยังผ่าน validator (optional fields)

#### 5.3 per-field type table — floor.json v1 (+ optional extensions) — FROZEN (FX-59, 2026-11-28)

Documents what `floormon/floors/validator.py` and `floormon/viewer/floor-model.js`
actually enforce (49+ conformance cases in `tests/floormon/conformance/*.json`).
`W`/`H` = map width/height from the `.cub`. "null allowed? = no" means an explicit
`null` is an **error** (null is never treated as "absent"). Geometry checks (bounds,
walkable, inclusive rect) run only when the `.cub` parsed cleanly (map usable).

| Field | JSON type | Req? | null allowed? | Range / enum | Notes |
|---|---|---|---|---|---|
| `version` | integer | required | no | must equal `1` | missing or `!= 1` → error |
| `cub` | string | — | — | companion `.cub` filename | not type-checked by `validate_floor` (cub path is a call arg); `validate_building` resolves `.cub` from it per floor |
| `rooms` | array | required | no | — | missing key or non-list → error |
| `devices` | array | required | no | — | missing key or non-list → error |
| `links` | array | optional | no | — | **absent = `[]`** (no links); present-and-non-list (incl. `null`) → error |
| `doors` | array | optional (ext) | no | — | absent ok; present-and-non-list (incl. `null`) → error |
| `rooms[].id` | string | required | no | non-empty, unique | non-string / empty / duplicate → error |
| `rooms[].name` | string | — | — | Thai display label | **not validated** (any value accepted) |
| `rooms[].rect` | array[4] int | optional | no | inclusive `0 ≤ x0 ≤ x1 < W`, `0 ≤ y0 ≤ y1 < H` | integers only (bool & decimal/exponent form rejected); degenerate (`x0>x1`/`y0>y1`) → error; must contain ≥1 walkable cell |
| `rooms[].cells` | array of [int,int] | optional | no | each `[x,y]` in-bounds | integers only; malformed/out-of-bounds entry → error (not skipped); must contain ≥1 walkable cell |
| `rooms[].name_en` | string | optional (ext) | no | ≤ 60 Unicode code points | length counted in **code points**, not UTF-16 units |
| `rooms[].kind` | string enum | optional (ext) | no | `room` \| `corridor` \| `stairs` \| `outdoor` | absent → implied `room`; any other value → error |
| `devices[].id` | string | required | no | non-empty, unique | **MISMATCH: Python enforces; JS only checks truthiness → see FX-62** |
| `devices[].room` | string | required key | — | must reference an existing `rooms[].id` | missing key → error; unknown ref → error (**JS skips falsy `room`, see FX-62**) |
| `devices[].pos` | array[2] int | required key | no | on a walkable cell (`0`/player start) | missing key → error; integers only (bool & decimal/exponent form rejected); off-map or on wall → error |
| `devices[].critical` | (any) | required key | — | — | presence only; **value type not validated** |
| `devices[].probe` | object | required key | — | — | missing key → error; when an object, must carry `type` |
| `devices[].probe.type` | string | required in probe | — | (`ping`\|`tcp`\|`http`\|`eventlog`\|`service`, §5.2) | existence enforced; **enum not enforced** by validator |
| `devices[].zone` | string | optional | — | §5.15 | not type-checked |
| `links[].from` / `.to` | string | required | — | must reference an existing `devices[].id` | missing → error; non-string → error (Python) / "unknown device" (JS); graph must be **acyclic** |
| `doors[i]` | array[3] | — | — | `[int x, int y, "h"\|"v"]` | integers only (decimal/exponent form rejected); `x,y` in-bounds; on a boundary with ≥1 walkable side; `h` = wall on top of cell `(x,y)` (needs `y≥1`); `v` = wall on left of cell `(x,y)` (needs `x≥1`) |

**Integer written form (user decision 2026-11-27):** for `rooms[].rect`,
`rooms[].cells[*]`, `devices[].pos`, and `doors[*][0..1]`, coordinates must be
written as integers in the JSON source — `1.0` and `1e0` are rejected even though
they equal `1`. Python's `json` yields `float` for `1.0`; JS scans the raw JSON
text on exactly these four paths (`JSON.parse` collapses `1.0`→`1`). The rule
applies **only** to those paths — a float inside `probe` or an extra room field is
not scanned on either side.

**JS written-form scanner removed (FX-68 option A, user decision 2026-11-28):** the JS O(n²) raw-text scanner (`_scanCoordLiterals` and helpers) is removed from `floor-model.js`; Python is now the sole enforcer of the written-form integer rule — JS accepts what `JSON.parse` delivers.

**Texture paths (`.cub` NO/SO/WE/EA, FX-48):** a path that does not resolve to an
existing file is a **warning**, not an error (`ok` stays `true`) until real textures
are added.

### 5.3b building.json — หลายชั้น (เพิ่ม 2026-11-24 ผ่าน architect ก่อนมีโค้ด; แทนข้อจำกัด "ชั้นเดียว")
```
{ "version": 2,
  "floors": [ { "level": 1, "name": "ชั้น 1", "floor": "f1.floor.json" },
              { "level": 2, "name": "ชั้น 2", "floor": "f2.floor.json" } ],
  "connectors": [ { "id": "stair-a", "kind": "stairs|elevator",
                    "ends": [ { "level": 1, "pos": [x,y] }, { "level": 2, "pos": [x,y] } ] } ],
  "links": [ { "from": "sw-core", "to": "sw-f2" } ]   // สายข้ามชั้น (riser/backbone) อ้าง device_id ที่ไม่ซ้ำทั้งตึก
}
```
- `floor.json` v1 ต่อชั้นคงเดิม (ไม่เปลี่ยน schema); ผังชั้นเดียว = building ที่มี 1 ชั้น ไม่ต้องมี `building.json` ก็โหลดได้
- **`device_id` และ `room.id` ต้องไม่ซ้ำทั้งตึก** (ไม่ใช่แค่ในชั้น); validator ตรวจข้ามชั้น: connector ทั้งสองปลายต้องอยู่บนเซลล์เดินได้ และ `level` ต้องมีจริง; link ข้ามชั้นอ้างอุปกรณ์ที่มีอยู่; กราฟรวมทั้งตึกห้ามวน (เหมือน §5.3)
- ราย connector: `stairs` เดินผ่านได้ (ใช้เป็นเส้นทาง), `elevator` ใช้ได้ถ้าสถานะไม่ `DOWN` (ถ้าลิฟต์เป็นอุปกรณ์ใน floor.json) — เส้นทางเลี่ยงลิฟต์ที่ล่ม
- Snapshot (§5.5) ส่งทุกชั้น; สถานะห้องต่อชั้น + สรุปต่อชั้น (สถานะแย่สุดของชั้น) + สรุปทั้งตึก
- **[3D removed by user decision 2026-11-27 — viewer is 2D SVG per §6.3; the raycaster sentence below is historical]** ~~3D ยังเป็น raycaster ต่อชั้น (ไม่ใช่โมเดลสามมิติหลายชั้นต่อเนื่อง)~~: เดินเข้าเซลล์ connector → สลับไปชั้นปลายทางที่ตำแหน่งปลายทาง (2D); มี "ภาพรวมตึก" เป็นกองชั้นพร้อมสีสรุปต่อชั้น

### 5.4 Event schema (Event Bus และ WS ใช้ร่วม)
```
status_changed {device_id, room_id, old, new, since, detail}
incident_opened {incident_id, root_device?, affected:[device_id], status, summary, probable_cause, ts}
incident_updated / incident_closed {incident_id, ...}
remediation_proposed {incident_id, runbook_id, level, params, expires_at}
remediation_result  {incident_id, runbook_id, ok, detail, actor}
```
- เมตริกแบนด์วิดท์ (เพิ่ม 2026-11-24): probe ชนิดใหม่ `snmp` (§5.2) คืน `{in_bps, out_bps, util_pct, ts}` ต่อพอร์ต; `links[]` ใน floor.json มี `capacity_mbps` (optional, ถ้าไม่ระบุอ่านจาก `ifHighSpeed`);
  ตัวนับ SNMP ต้องจัดการ counter wrap/รีเซ็ต (ใช้ 64-bit `ifHC*` ก่อน) และคำนวณจาก delta ตามเวลาจริงที่เก็บ ไม่ใช่รอบสมมติ
  ระดับ: `util_pct` เกินเกณฑ์ต่อเนื่อง N นาที → สถานะ `WARN` (ไม่ใช่ `DOWN`); ปรับ N/เกณฑ์ใน `engine/thresholds.py` ต่อพอร์ต/ต่อ baseline
- `incident_opened` มีฟิลด์ `kind` (เพิ่ม 2026-11-24, ค่า: `outage | loop_suspected | device_lost | flapping | high_loss | high_bandwidth`; ไม่ระบุ = `outage`) — เพิ่มแบบ optional ไม่ทำให้ golden message เดิมเสีย
- หมายเหตุ: `floor.json` ห้าม link วน (§5.3) เพราะใช้อนุมานสาเหตุ แต่ **loop จริงบนสายเป็นเรื่องที่วัดจากอาการ ไม่ได้อ่านจากไฟล์ผัง** — LAN จริงอาจมีสายสำรองตั้งใจ (ต้องแยกกับ loop ผิดพลาดด้วย STP/ข้อมูลพอร์ต)
- **หนึ่ง incident = หนึ่ง alert** (ห้องล่มทั้งห้อง = 1 incident ไม่ใช่ 1 ต่อเครื่อง)

### 5.5 WebSocket protocol v1 (Viewer ↔ Server)
- C→S: `hello{floor_id}` (ตัวตนมาจาก **session cookie** ที่ได้จาก Google login — ตรวจ Origin/CSRF; ไม่ส่ง token ในข้อความ — AUDIT A-2), `chat_send{channel, text}`, `ack_incident{incident_id}` (ack = รับทราบเท่านั้น ไม่ใช่การอนุมัติ)
- S→C: `snapshot{floor, statuses, open_incidents}` (ส่งทันทีหลัง hello), `event{<5.4>}`, `chat_msg{channel, nick, text, ts}`, `error{code, msg}`
- ทุกข้อความมี `v:1`; เวอร์ชันไม่ตรง → `error` แล้วตัดการเชื่อมต่อ
- **Origin / CSRF rule (fail-closed):** WS handshake ตรวจ `Origin` header ก่อน accept — ต้องตรงกับ `http://127.0.0.1:<port>`, `http://localhost:<port>`, `server.public_base_url` (scheme+host+port เท่านั้น) หรือรายการใน `FM_ALLOWED_ORIGINS` (env, comma-separated, exact match, no wildcards); Origin ขาด, เป็น `"null"`, หรือไม่อยู่ใน allowlist → close 1008 ก่อนทำงานอื่นทั้งหมด
- Server เป็นแหล่งความจริงของสถานะ; Viewer ไม่คำนวณสถานะเอง

### 5.6 LLMProvider
- `chat(messages, tools?, max_tokens, temperature) -> {text, tool_calls[], usage{in,out}}`
- adapter: `ollama` (ห่อ brain เดิม), `anthropic`, `openai`, `claude_cli` (เรียก `claude -p` ที่เจ้าของล็อกอินไว้ — เพิ่ม 2026-11-24); เลือกด้วย config เดียว (`FM_LLM_PROVIDER`)
- `claude_cli`: **รันใน `cli-lane` ของ OS user `fm-claude` เท่านั้น ไม่ใช่ `fm-core` (AUDIT A-5)** — user นี้ไม่มีสิทธิ์ DB และไม่เห็น socket ของ executor; control plane ส่ง prompt ผ่านไฟล์/stdin และรับผลเป็น JSON ที่ validate แล้วเท่านั้น; ต้องมี `health()` (ล็อกอินอยู่ไหม) ก่อนเรียก; ไม่ล็อกอินแทนเจ้าของ; ปิด tool ของ CLI; ไม่ประกอบบรรทัดคำสั่งจากข้อความภายนอก; ยังไม่พิสูจน์ว่าต้องเปิด session ค้างหรือไม่ (spike ใน TASKS T-05)
- ทุก adapter ผ่านชุดทดสอบ contract เดียวกัน (ข้อความสั้น, tool call, ข้อผิดพลาดเครือข่าย, ข้อความยาว)
- ค่าเริ่มต้น = `ollama` (local); ผู้ให้บริการภายนอกต้องเปิดชัดเจน และบันทึกลง audit ว่าส่งข้อมูลประเภทไหน

### 5.7 Runbook
```
{ id, title, level: L0|L1|L2, match: <incident predicate>,
  params_schema, dry_run: bool, steps: [...], rollback: [...]|null, timeout_s }
```
- **L0** อ่านอย่างเดียว (เก็บ diag) — รันได้เสมอ
- **L1** ย้อนกลับได้และอยู่ใน allowlist (เช่น ล้าง DNS cache, restart service ที่ระบุชื่อ) — รันเองได้ตามนโยบายไซต์
- **L2** อย่างอื่นทั้งหมด — ต้องมีผู้อนุมัติที่มีสิทธิ์
- ไม่มี runbook ที่ย้อนไม่ได้ในขอบเขตแผนนี้; ไม่มี shell อิสระจาก LLM — LLM เลือก `runbook_id`+`params` เท่านั้น
  และ executor ตรวจกับ `params_schema` ก่อนรัน
- ทุกการรัน: บันทึก audit (who/what/when/why/ผล) ก่อนและหลัง; จำกัดอัตรา (ต่อเหตุการณ์/ต่อชั่วโมง) กัน loop

### 5.8 IRC conventions
| ช่อง | ใช้ทำอะไร | ผู้เขียน |
|---|---|---|
| `#alerts` | incident เปิด/อัปเดต/ปิด (อ่านอย่างเดียวสำหรับคนทั่วไป: mode +m ให้เฉพาะบอท) | บอท |
| `#it-help` | พนักงานถามบอท; บอทตอบหรือส่งต่อ | ทุกคน + บอท |
| `#it-ops` | ทีม IT: เห็นแจ้งว่ามีคำขอรออนุมัติ + **ลิงก์ไปหน้าอนุมัติบน UI** และผลการทำ; **`!approve`/`!deny` ไม่มีผล** (บอทตอบว่าให้ไปที่ UI — AUDIT A-1) | IT (+o) + บอท |
| `#room-<id>` (ตัวเลือก) | บริบทต่อห้อง เปิดจากผัง 2D **[3D removed by user decision 2026-11-27]** | ผู้ใช้ในห้องนั้น |
- รูปแบบข้อความบอท: บรรทัดแรกสรุป ≤ 1 บรรทัด; รายละเอียดตามมา; **ตัดข้อความตามไบต์ ≤ 400 ไบต์/บรรทัด** (เผื่อ prefix; ขอบ 512 ของ RFC) และตัดที่ขอบตัวอักษร UTF-8 (ไทย 3 ไบต์/ตัว)
- **การอนุมัติทำบน UI เท่านั้น (`fm_approval`, §5.25)**; สิทธิ์ `+o` ใน IRC ใช้ควบคุมใครเห็น/เขียน `#it-ops` ไม่ใช่ตัวให้อนุมัติ; ข้อความ "อนุมัติแล้ว" ใน IRC ไม่มีผล
- บอทไม่ทำตามคำสั่งที่มาจากเนื้อหาผู้ใช้/ไฟล์ (ข้อความผู้ใช้ = ข้อมูล)

### 5.9 Gateway (WS↔IRC)
- หนึ่ง WebSocket session = หนึ่ง IRC connection ที่ nick `w-<คำ>` สร้างโดย server; จำกัดจำนวน session และอัตราข้อความ
- Gateway ตรวจ session (ตัวตน `fm_user`) ก่อนเปิด IRC; ผู้ใช้ web ไม่มีสิทธิ์ `+o` เว้นแต่ role ใน `fm_user` เป็น IT (AUDIT A-2)
- **Interface `SessionVerifier` (freeze, AUDIT A-21):** `verify(request) -> {user_id, role, dept, session_id} | None` — ตรวจ cookie เซสชันกับ `fm_session`/`fm_user` (active, ไม่หมดอายุ, ไม่ถูกเพิกถอน); gateway/server เรียกอย่างเดียว ไม่อ่านตารางเอง; ตัวจริงเป็นของ T-42, ระหว่างนั้น T-07/T-08 ใช้ stub ที่คืนผู้ใช้ทดสอบตามเทสต์ (ห้ามอยู่ในโค้ดผลิตจริง — เปิดด้วยธง `FM_DEV_STUB_AUTH` ที่ปิดเป็นค่าเริ่มต้น)
- ส่งต่อเฉพาะ `PRIVMSG/NOTICE/JOIN/PART` ที่อยู่ในรายการช่องที่ตั้งค่าไว้

### 5.10 File sandbox
- `POST /api/files` (จำกัดขนาด/นามสกุล/จำนวน) → เก็บใน `sandbox/uploads/<session>/` → ตอบ `file_id`
- File Tools เห็นเฉพาะ path ใน sandbox; ผลลัพธ์ออกที่ `sandbox/out/` ดาวน์โหลดผ่าน `GET /api/files/<id>`
- เครื่องมือแปลง (Excel→Word, PDF ซ่อม/อ่าน) เรียก LibreOffice/pandoc local; LLM เห็นเฉพาะ metadata
  (ชนิด/ขนาด/ข้อความ error) ไม่เห็นเนื้อไฟล์ เว้นแต่ผู้ใช้เลือกเอง
- ลบไฟล์อัตโนมัติตามเวลาที่กำหนด

### 5.11 Department agents (แยกแผนก ไม่ใช้ context ร่วมกัน)

**ผังข้อความ:** `ผู้ใช้ → ircserv (ส่งต่อ) → CHENG Bot (จุดรับเดียว) → Dispatcher → Department Agent → Claude → ตอบกลับทางเดิม`
`ircserv` ไม่เข้าใจเนื้อหาและไม่รู้จัก agent; Dispatcher เห็นแค่ metadata (แผนก, ผู้ส่ง, ชนิดงาน, ขนาด) ไม่เห็นผล RAG ของใคร

**หน่วยแผนก** (รายการจริงอยู่ใน `departments.yaml`; **แผนกของเดโมโรงงานเซรามิก (ผู้ใช้เลือก 2026-11-26):** `it`, `management` (ผู้บริหาร), `sales` (ฝ่ายขาย), `accounting` (บัญชี), `purchasing` (จัดซื้อ), `hr` (บุคคล), `production` (หน้างาน) = 7 แผนก — ผู้ใช้เพิ่ม hr และจัดซื้อ 2026-11-26; `data_class` (ผู้ใช้ยืนยัน 2026-11-26): `hr`/`accounting`/`management` = confidential, `sales`/`purchasing` = internal (มีข้อมูลลูกค้า/ผู้ขาย), `it`/`production` = internal; **ทุก 7 แผนกมี agent ของตัวเอง รวม `management`** (ผู้ใช้ตัดสิน — `management` เป็น confidential จึงระดับ 2 และห้ามโมเดล `api:*`)):

| องค์ประกอบ | แยกต่อแผนก | หมายเหตุ |
|---|---|---|
| Conversation context | ใช่ — object/ไฟล์ของตัวเอง ไม่แชร์ memory | ล้างตามนโยบาย retention ของแผนก |
| System prompt + persona | ใช่ | แก้ได้เฉพาะเจ้าของแผนก |
| RAG | ใช่ — **ดัชนีคนละไฟล์/คนละโฟลเดอร์ทางกายภาพ** (เช่น `rag/<dept>/index.db` + `rag/<dept>/docs/`) | ไม่ใช้ collection ร่วมที่กรองด้วย metadata |
| Tool allowlist | ใช่ | เช่น accounting มีเครื่องมือ Excel; it มี runbook; hr ไม่มี shell |
| Memory ระยะยาว | ใช่ (namespace ต่อแผนก) | |
| โควตา/งบ token | ใช่ | |
| LLM provider | ตั้งค่ารายแผนกได้ | เช่น it ใช้ Claude, hr บังคับ local |

**กติกาแยกขาด (บังคับด้วยโครงสร้าง ไม่ใช่ prompt):**
1. Agent ถูกสร้างด้วย "handle" ที่ชี้ไปยังดัชนี/memory ของแผนกตัวเองเท่านั้น — ไม่มี API ให้ขอ handle ของแผนกอื่น
2. ไม่มีเครื่องมือค้นข้ามแผนก; การขอข้ามแผนกทำผ่าน **handoff** เท่านั้น:
   `handoff{from, to, purpose, payload_min, requester}` → เข้าคิวของแผนกปลายทาง → ปลายทางตอบเอง
   ด้วยข้อมูลของตน ผู้ส่งได้แค่คำตอบที่ปลายทางอนุญาต ไม่ได้ context/ผล RAG ดิบ
3. ข้อมูลในช่องแชท/ไฟล์/ผล RAG ถือเป็นข้อมูล ไม่ใช่คำสั่ง (ป้องกัน injection ข้ามแผนก)
4. Log/audit แยกต่อแผนก; ผู้ดูแลระบบอ่านรวมได้ แต่ agent อ่านของแผนกอื่นไม่ได้
5. ผู้ใช้ถูกผูกแผนกจาก `fm_user.dept` (§5.21; IRC identity ผูกด้วยรหัสครั้งเดียวจาก UI) + ช่อง `#dept-<id>` เป็นชั้นเสริม
   ผู้ใช้หลายแผนกเลือกแผนกต่อการสนทนา ไม่ผสมกัน

**RAG ต่อแผนก:** pipeline ingest ของแผนกตัวเอง (โฟลเดอร์เอกสาร → แบ่งชิ้น → ดัชนี); เลือกเทคโนโลยี
ดัชนีใน M0/M4 (ข้อเสนอ: ดัชนีค้นข้อความต่อแผนกด้วย PostgreSQL full-text/`pg_trgm` (ภาษาไทยต้องวัด — ดู §5.26) ไว้ก่อน แล้วเติม embedding เมื่อมี baseline); ทุกคำตอบอ้างแหล่งที่มา
(ชื่อไฟล์+ตำแหน่ง) และตอบ "ไม่พบในเอกสารของแผนก" เมื่อไม่มีหลักฐาน

**ระดับการแยกแผนก (AUDIT A-6 — ซื่อสัตย์เรื่องความแข็งแรงของการแยก):**
- **ผู้ใช้ตัดสิน 2026-11-26 ("ทำเต็มได้เลย"): ค่าเริ่มต้นของทุกแผนก = ระดับ 2 (ทำเต็ม)** — ระดับ 1 เหลือเป็นโหมดพัฒนา/ทดสอบเร็ว (`isolation: 1` ต้องตั้งชัด และห้ามใช้กับแผนก `confidential`); ราคา: process + RAM ต่อแผนกเพิ่มขึ้น ต้องวัดใน T-67 บนเครื่อง ~3.7 GB ก่อนยืนยันจำนวนแผนกที่รองรับ; T-70 เลื่อนจากตัวเลือกเป็นงานแกน
- **ระดับ 1 (โหมดพัฒนา/ทดสอบ โค้ดสั้น):** agent ทุกแผนกอยู่ใน control plane; แยกด้วย handle ต่อแผนก + RAG คนละไฟล์ทางกายภาพ + RLS ฐานข้อมูล (§5.26) — **เป็นการแยกระดับโค้ด/ข้อมูล ไม่ใช่ระดับระบบปฏิบัติการ** บั๊กหรือ injection ที่ทำให้เครื่องมือเปิด path ผิดอาจข้ามแผนกได้ ต้องพิสูจน์ด้วยชุด canary (§8 Isolation) และห้ามเขียนว่า "รั่วไม่ได้"
- **ระดับ 2 (ข้อมูลอ่อนไหว/ติดตั้งจริง):** worker ต่อแผนกเป็น process แยก (OS user `fm-dept-<id>`, DB role `fm_dept_<id>`, `rag/<dept>/` สิทธิ์ 0700) คุยกับ control plane ผ่านช่องในเครื่อง (unix socket สิทธิ์ 0660 กลุ่ม `fm-core`+`fm-dept-<id>`; ข้อความ `{dept, user_ref, text}` เข้า worker, คำขอ LLM/handoff ออกผ่าน `ProviderRouter` ของ control plane ที่ตรวจว่า dept ตรงกับ worker — worker ไม่ถือ API key และ handoff ข้ามแผนกผ่าน control plane เท่านั้น); control plane ไม่ถือดัชนีแผนก (AUDIT A-39); **สัญญาข้อความ (freeze, A-52):** control→worker `{msg_id, dept, user_ref, text, ctx_ref}`; worker→control `{msg_id, kind: answer|llm_request|handoff|error, ...}` โดย `llm_request = {purpose, messages_ref}` และ `handoff = {to_dept, summary_ref}`; **ตัวตน worker ตรวจด้วย `SO_PEERCRED` (uid ของ peer → แผนก) ไม่เชื่อฟิลด์ `dept` ในข้อความ**; `ctx_ref`/`messages_ref`/`summary_ref` = รหัสทึบ (opaque id) ของข้อความที่ control plane เก็บในตาราง `fm_dept_msg` (เจ้าของ role `fm_control`; worker ไม่มีสิทธิ์อ่านตารางนี้ตรง — ได้เนื้อหาผ่านข้อความที่ control plane ส่งเท่านั้น), control plane ตรวจว่า ref อยู่ในแผนกของ peer ก่อนใช้ ref ข้ามแผนก = ปฏิเสธ + audit; ฝั่ง control plane (ตัวรับ/ตรวจ/ส่งต่อ `ProviderRouter` และบันทึก audit) เป็นของ T-70 (scope เพิ่ม `floormon/departments/channel/**`); ก่อน T-70 ผ่าน แผนก `confidential` ใน T-78 (ระดับ 1) ใช้ข้อมูลสังเคราะห์เท่านั้น
- เลือกต่อแผนกใน `departments.yaml` (`isolation: 2` เป็นค่าเริ่มต้น; `1` ต้องตั้งชัด); แผนก `data_class: confidential` ต้องระดับ 2; ระดับ 2 เพิ่มโค้ดและหน่วยความจำต่อแผนก (ขัดเป้า §5.28 เมื่อแผนกมาก — วัดใน T-67); งานระดับ 2 = T-70 (งานแกน)

### 5.12 Scheduler แบบ Philosophers (ทำงานทีละงาน ประสานทรัพยากรร่วม)

เทียบกับโจทย์ Dining Philosophers (42):
| โจทย์ philo | ในระบบนี้ |
|---|---|
| philosopher | worker ของแต่ละแผนก (หนึ่งงานต่อครั้ง; ค่าเริ่มต้น 1 worker/แผนก) |
| fork | ทรัพยากรร่วม: `llm_slot` (โควตาคู่ขนานของ provider), `device:<id>` (อุปกรณ์ที่กำลังแก้), `ircout` (คิวส่ง), `rag_write:<dept>`, `file:<id>` |
| eat | ทำงานหนึ่งงานที่ต้องใช้ทรัพยากรครบชุด |
| deadlock | งาน A ถือ `device:x` รอ `llm_slot` ขณะ B ถือ `llm_slot` รอ `device:x` |
| starvation | แผนกที่มีคิวยาว/งานหนักอดทรัพยากรตลอด |
| death monitor | watchdog: งานเกิน deadline → ยกเลิก, ปล่อยทรัพยากร, บันทึก, แจ้ง |

**กติกา (freeze):**
1. **ขอทรัพยากรครบชุดตามลำดับตายตัว** (เรียงตามชื่อทรัพยากรในลำดับ global เดียว) — ตัด circular wait
2. **ไม่ถือแล้วรอ (hold-and-wait) เกิน timeout**: ได้ไม่ครบใน `acquire_timeout` → ปล่อยที่ถือทั้งหมด แล้วกลับเข้าคิว
3. **Waiter/จำกัดการแข่ง:** ขณะรันพร้อมกันสูงสุด `N-1`-style ต่อกลุ่มทรัพยากรที่ตั้งค่า (ไม่ให้ทุกแผนกจับ `llm_slot` พร้อมกันจนตัน)
4. **ความยุติธรรม:** คิวเป็น FIFO + aging (งานที่รอนานเลื่อนลำดับขึ้น); วัด `wait_time` ต่อแผนก
5. **งานเร่งด่วน** (incident `DOWN`) ใช้คิวลำดับสูงของตัวเอง แต่ไม่ข้ามกติกา 1–2 และมีโควตาสูงสุด กันอดคนอื่น
6. **watchdog:** แต่ละงานมี `deadline`; เกิน → cancel + ปล่อยล็อกใน `finally` เสมอ
7. **การแก้อุปกรณ์:** `device:<id>` ล็อกแบบ exclusive — ไม่มีสอง runbook แก้เครื่องเดียวพร้อมกัน; **ทรัพยากรที่มีผลต่อโลกภายนอก (`device:*`, `account:*`) ใช้ lease ในฐานข้อมูล (มีเวลาหมดอายุ ต่ออายุโดย heartbeat) ไม่ใช่ล็อกในหน่วยความจำ** เพื่อไม่ให้ restart แล้วล็อกหาย/ซ้อนกัน (AUDIT A-14); `llm_slot`/`ircout` ใช้ล็อกในหน่วยความจำได้

**เป้าตรวจสอบ (เทียบการตรวจ philo):** ไม่มี deadlock ในการทดสอบ stress, ไม่มีแผนกใดรอเกินเพดานที่ตั้ง,
ไม่มีล็อกค้างหลังยกเลิก/ล้มเหลว, ผลการแข่งซ้ำได้ (seed + เวลาจำลอง)
**ข้อสังเกต:** "ทีละงาน" ตีความเป็น "หนึ่ง worker ต่อแผนกโดยค่าเริ่มต้น" ถ้าต้องการให้ทั้งระบบรันทีละงานจริง
ตั้ง `llm_slot=1` โดยไม่ต้องเปลี่ยนโครงสร้าง — ดูคำถามเปิดข้อ 11

### 5.13 Pipeline Controller (`LaneRunner` คุม AI CLI หลายเจ้าพร้อมกัน; minishell เป็นตัวรันตัวเลือก)

> **คำศัพท์ (AUDIT A-4):** "lane" ในหัวข้อนี้ = **`cli-lane`** (ตัวรัน AI CLI ที่ไม่ไว้ใจ ไม่มี credential ของ API ภายนอกนอกจากล็อกอินของ CLI นั้น) — **ไม่ใช่ `action-executor`** ใน §5.25 ที่ถือ credential ทำการกระทำจริง; สองอย่างห้ามใช้ OS user ร่วมกัน (ดูตารางใน §2.1)

> **D14 (ผู้ใช้เลือก Python ก่อน 2026-11-26; AUDIT A-37):** ตัวรัน cli-lane ค่าเริ่มต้น = Python `LaneRunner`; minishell เป็นตัวรันตัวเลือกใต้ interface เดียวกัน — ข้อความด้านล่างที่พูดถึง minishell/`__FM_DONE`/stdin ใช้เมื่อเลือกตัวรัน minishell เท่านั้น ส่วน "กฎความปลอดภัยของคำสั่ง" และสิทธิ์ผู้ใช้/sudoers ใช้กับทั้งสองตัว
> **Interface `LaneRunner` (freeze):** `submit(job) -> run_id` โดย `job = {lane, template_id, input_files[], timeout_s, max_output_bytes}` (ไม่มีช่องคำสั่งอิสระ; prompt/ข้อมูลผ่านไฟล์ในโฟลเดอร์ lane); `result(run_id) -> {exit_code, output_path, truncated, duration_s}`; `cancel(run_id)` (ฆ่า process tree); รันเป็น OS user ของ lane ผ่าน wrapper `fm-lane-<tool>` (sudo allowlist) เท่านั้น; ทุก run ถูก audit; ตัวรัน Python ใช้ `create_subprocess_exec` ไม่ใช้ shell
> **รูปแบบ job file + ทะเบียนเทมเพลต (AUDIT A-51):** `LaneRunner` เขียน job file JSON `{run_id, template_id, input_paths[], timeout_s, max_output_bytes}` ลงโฟลเดอร์ lane (เจ้าของ `fm-core` กลุ่มของ lane สิทธิ์ 0750) แล้วเรียก `fm-lane-<tool> <run_id>`; wrapper อ่านเฉพาะไฟล์นี้ ตรวจ `template_id` กับทะเบียน `lane_templates.yaml` (ในรีโป lane เขียนไม่ได้) และรันคำสั่งจากเทมเพลตตายตัวเท่านั้น; ผลเขียนที่ `output_path` ใต้โฟลเดอร์ lane; เจ้าของโค้ด = T-80 (แกน)
> **ต่างจากข้อความข้างบนบน Windows/WSL (FX-86, 2026-11-30):** lane `claude` ส่ง job JSON ทาง **stdin** ของ wrapper (`wsl.exe -u fm-claude --exec fm-lane-claude`) ไม่เขียนไฟล์ฝั่ง Windows และไม่ใช้ sudo; ทะเบียนเทมเพลตฝังใน wrapper (root เป็นเจ้าของ). รายละเอียด: `docs/CLAUDE_LANE.md` — architect ต้องยืนยัน

**ที่มาของฐานความรู้:** `D:\Projects\42\minishell` (C, ~2.2k บรรทัด + บอนัส: pipe/redirect/heredoc/`&&`/`||`/subshell/wildcard,
อ่านคำสั่งจาก stdin เมื่อไม่ใช่ tty) และ `D:\Projects\42\Born2beroot` (`sudoers_42`, ผู้ใช้/กลุ่ม, `verify.sh`, `monitoring.sh`+cron)
และ skill `cheap-worker-cli-agy-codex` (วิธีเรียก agy/codex แบบ non-interactive ที่ยืนยันแล้ว + กติกาข้อมูลอ่อนไหว)

**แนวคิด:** Claude หลัก (orchestrator) วางแผนงานเป็นขั้นตอน → Pipeline Controller แปลงเป็นงานใน "lane"
→ แต่ละ lane คือตัวรัน (`LaneRunner` Python เป็นค่าเริ่มต้น; หรือ minishell หนึ่งตัวถ้าเลือก) ที่รันด้วยผู้ใช้ OS ของเจ้านั้น → ผลกลับมาให้ Claude หลัก **ตรวจ** ก่อนใช้เสมอ

```
 Claude หลัก (fm-core) ── plan(DAG) ──► Pipeline Controller ──► LaneRunner (Python, ในโปรเซส fm-core)
        ▲   verify                       (scheduler §5.12)        │ เขียน job file แล้วเรียก sudo -u <user> fm-lane-<tool> <run_id>
        │                                                        ├─► lane-claude (user fm-claude) ─► claude -p …
        │                                                        ├─► lane-codex  (user fm-codex)  ─► codex exec -s read-only …
        └──────────── results ◄─── output_path ◄─────────────────┴─► lane-agy    (user fm-agy)    ─► agy -p … --sandbox
 (ตัวรันตัวเลือก: wrapper `fm-lane-<tool>` เปิด minishell หนึ่งตัวต่อ lane แทนการรันคำสั่งตรง — interface `LaneRunner` เดิม)
```

**Lane**
- ผู้ใช้ OS แยก, `HOME` แยก (credential/config ของ CLI อยู่ในนั้น), workspace แยก `/srv/fm/lanes/<lane>/` สิทธิ์ 0750
- **ตัวรัน Python (ค่าเริ่มต้น):** `LaneRunner` เขียน job file แล้วเรียก `sudo -u <user> fm-lane-<tool> <run_id>` ด้วย `create_subprocess_exec` (ไม่ใช้ shell); wrapper อ่าน job file และรันคำสั่งจากเทมเพลตตายตัวเท่านั้น; สัญญาณจบงาน = exit code ของ wrapper + ไฟล์ที่ `output_path`
- **ตัวรัน minishell (ตัวเลือก):** wrapper เปิด minishell หนึ่งตัวต่อ lane สั่งผ่าน **stdin ของ minishell** ทีละบรรทัด (ไม่ใช่ tty → โหมดอ่านบรรทัด); ตรวจจบงานด้วยบรรทัดตามหลัง `echo __FM_DONE:<id>:$?` (minishell ใช้ `;` ไม่ได้ จึงส่งเป็นหลายบรรทัด)
- ค่าจำกัดต่อ lane: timeout ต่องาน, ขนาด output, `ulimit`, รายการ env ที่อนุญาต; เกิน → controller ฆ่า process tree จากภายนอก
- แต่ละ lane มี adapter กำหนดเทมเพลตคำสั่ง (flag ที่ยืนยันแล้วเท่านั้น: sandbox เปิดเสมอ, ห้าม `--dangerously-skip-permissions`)

**กฎความปลอดภัยของคำสั่ง (freeze):**
1. **ไม่สร้างบรรทัดคำสั่งจากข้อความผู้ใช้/ผล LLM/ผลไฟล์เด็ดขาด** — prompt และข้อมูลเข้าผ่านไฟล์ (`< prompt.txt`) ในโฟลเดอร์ lane
   (ความเสี่ยงสูงสุดเมื่อใช้ตัวรัน minishell เพราะขยาย `$`, quote, heredoc ตามกฎ shell; ตัวรัน Python ไม่ใช้ shell แต่กฎนี้ใช้กับทั้งสองตัว) → ข้อความผู้ใช้จะกลายเป็น shell injection ได้
2. บรรทัดคำสั่งสร้างจากเทมเพลตตายตัว + path ที่ controller สร้างเอง (ชื่อไฟล์ผ่าน validator: อักขระ allowlist)
3. ผลของ CLI หนึ่งที่ป้อนต่ออีกตัว (pipe) ถือเป็น **ข้อมูล** ไม่ใช่คำสั่ง; Claude หลักตรวจก่อนนำไปใช้จริง
4. งานที่แตะข้อมูลแผนก: ต้องผ่านนโยบาย `allowed_clis` ของแผนกนั้น (ค่าเริ่มต้น = ไม่อนุญาต CLI ภายนอก);
   ห้ามส่งรหัสผ่าน/โทเคน/ข้อมูลส่วนบุคคล/ข้อมูลลูกค้าไปยัง CLI ภายนอกใดๆ (ตามกติกาเดิมของ skill)

**รูปแบบงาน (patterns)**
- **delegate:** งานกลไกง่ายๆ (แปลงรูปแบบ, สรุปล็อกสาธารณะ) ส่ง CLI ราคาถูก ลดต้นทุน token ของ Claude หลัก
- **fan-out/fan-in:** หลาย lane ทำงานย่อยขนาน แล้ว Claude หลักรวม
- **cross-check:** งานวินิจฉัยสำคัญให้สองเจ้าตอบแยกกัน Claude หลักเทียบ (ใช้กับข้อมูลที่อนุญาตเท่านั้น)
- **pipeline:** ขั้นตอนต่อกันเป็นเส้นตรง — ตัวรัน Python ส่งผลของขั้นหนึ่งเป็นไฟล์ input ของอีกขั้น (`output_path` → `input_paths`) ผ่าน `LaneRunner`; ตัวรัน minishell ใช้ `A < in.txt | B > out.txt` ภายใน minishell เดียวได้

**การทำงานพร้อมกัน:** ความขนานเกิดจากหลาย lane (หลาย run พร้อมกันผ่าน asyncio ใน `LaneRunner`; ตัวรัน minishell เองไม่มี `&`/job control/`wait` จึงขนานได้ด้วยหลาย minishell เท่านั้น)
ทรัพยากรร่วม (`cli_slot:<tool>`, โควตา API, workspace ที่แชร์) อยู่ภายใต้ scheduler แบบ philosophers (§5.12)

**ผู้ใช้/สิทธิ์ (ยืมจาก Born2beroot)**
| รายการ | ที่มาแนวคิด | การใช้ |
|---|---|---|
| ผู้ใช้ `fm-core` (control plane ตัวเดียวกับ §2.1; ชื่อ `fm-main` เดิมเลิกใช้) | `user42` group | Claude หลัก/controller เป็นเจ้าของ queue และ log; ไม่มีสิทธิ์ root; **ไม่มี sudo ไปยัง `action-executor` ใดๆ** (คุยกับ executor ผ่าน socket ที่เซ็นเท่านั้น §5.25 ค) |
| ผู้ใช้ lane `fm-claude/fm-codex/fm-agy` | แยกบัญชี | เก็บ credential ของ CLI เฉพาะเจ้านั้น อ่านข้ามกันไม่ได้ |
| `sudoers` allowlist | `sudoers_42` (`secure_path`, จำกัดคำสั่ง) | **กลไกเรียก cli-lane (นิยามตาม AUDIT A-19):** `fm-core` รันได้เฉพาะ wrapper `fm-lane-<tool>` ในสิทธิ์ของ user cli-lane นั้น (`sudo -u fm-claude /usr/local/sbin/fm-lane-claude <job_id>`) ไม่ใช่ shell อิสระ; wrapper อ่านงานจากไฟล์ในโฟลเดอร์ lane เท่านั้น. ข้อจำกัดที่ยอมรับ: control plane สั่งเริ่ม cli-lane ได้ แต่ cli-lane ไม่มีทางย้อนไปหา DB/executor ตาม §2.1 — ทดสอบใน T-05/T-74/T-75 |
| บันทึก I/O ของ sudo | `log_input,log_output` | ได้ audit ระดับ OS ของทุก session (นอกเหนือ audit แอป) |
| ตรวจสถานะ | `verify.sh` | `fm-verify.sh`: ตรวจสิทธิ์โฟลเดอร์, sudoers, ผู้ใช้, CLI พร้อมใช้ — รันก่อนเดโม/หลังติดตั้ง |
| สัญญาณสุขภาพ | `monitoring.sh` + cron | beacon ทุก N นาที: สถานะ lane, ความลึกคิว, credential หมดอายุหรือไม่ → โพสต์ `#it-ops` |
| เครื่องโฮสต์ | VM Debian ที่ทำตาม `install.sh` | ใช้ VM/WSL Debian เป็น "ops box" ของ lane ทั้งหมด |
- ข้อแตกต่างจาก Born2beroot ที่ต้องยอมรับ: `requiretty` ปิดสำหรับ wrapper ที่สั่งแบบ programmatic (ไม่มี tty) — ชดเชยด้วย allowlist
  ที่แคบมาก + log I/O + ห้าม shell อิสระ
- ตัวเลือกเสริม (นอกโจทย์ B2R ต้องทดสอบ): จำกัดเครือข่ายต่อผู้ใช้ด้วยกฎ firewall แบบ match uid (lane ที่ไม่ควรออกเน็ตให้ปิด)

**สิ่งที่ต้องยืนยันใน M0 (ยังไม่ได้ทดสอบ):**
1. (เฉพาะถ้าเลือกตัวรัน minishell) `minishell` build และรันบน Debian/WSL ได้ และอ่านคำสั่งจาก stdin ตามที่คาด (เห็นใน `main.c` แต่ยังไม่ได้รัน)
2. `claude`, `codex`, `agy` เรียกแบบ non-interactive ได้ **ภายใต้ผู้ใช้แต่ละ lane** — ปัจจุบันสองตัวหลังติดตั้งแบบ Windows
   (`~/AppData/Local/agy/bin/agy`, `~/npm-global/codex`) ต้องเลือก: (ก) ติดตั้งซ้ำใน Debian/WSL หรือ (ข) เรียก `.exe` ข้าม WSL
3. การล็อกอินแต่ละ CLI ต่อผู้ใช้ lane เป็น **ขั้นตอนของเจ้าของเท่านั้น** (บอทและ Claude ทำให้ไม่ได้)
4. ตั้งค่า CLI ของ lane ให้ sandbox เปิดเสมอ — ไม่ใช้ค่าผ่อนปรน (`approval_policy = "never"`) ที่ตั้งไว้ใน home ปัจจุบัน

**ข้อจำกัดที่เห็นจาก source (ของตัวรัน minishell ตัวเลือก):** ไม่มี `-c`, ไม่มี `;`/`&`/job control; ต้องมี readline ตอน build; เป็นไบนารี Linux
เราไม่แก้ minishell ต้นฉบับ (งานส่งตรวจ) — ถ้าต้องการฟีเจอร์เพิ่ม (เช่น `-c`) ทำใน fork แยกใต้ `vendor/minishell-fm/`

### 5.14 Setup Wizard (ตั้งค่าครั้งแรกผ่าน UI — freeze หลักการ ยังไม่ freeze หน้าจอ)

**ลำดับ:** claim เจ้าของ → ผัง → แผนภาพสายแลน → แผนก+เครื่อง → นโยบาย → AI ร่างข้อเสนอ → ตรวจ diff → อนุมัติ → ใช้งาน

1. **Bootstrap เจ้าของ:** ครั้งแรกที่ไม่มีเจ้าของ server สร้าง one-time token **เขียนลงไฟล์สิทธิ์ 0600 (อ่านได้เฉพาะผู้ดูแลเครื่อง) แล้วลบหลังใช้/หมดอายุ — ไม่ print ลง stdout/journal เพราะ systemd จะเก็บเป็น log (AUDIT A-12)**; ใครกรอก token ได้ = `owner`
   ไม่ใช่ "คนแรกที่เปิดหน้าเว็บ" (กันคนในเครือข่ายชิง claim); token ใช้ครั้งเดียว หมดอายุ; หลัง claim ปิดเส้นทางนี้
   การ "ล็อกอิน Claude" (claude_cli §5.6) เป็นคนละเรื่องกับตัวตนเจ้าของระบบ
2. **อินพุต:** ผัง (S1c); แผนภาพสายแลน (ภาพ/PDF/CSV → ร่าง `links` ผ่าน vision แล้วตรวจ validator §5.3 — อ่านผิดได้ ต้องให้คนตรวจ);
   แผนก (`departments.yaml`), เครื่องต่อแผนก (ผูก `device_id`), นโยบายเป็นข้อความ/ไฟล์
3. **สิ่งที่ AI ร่างได้ (ข้อเสนอเท่านั้น):** skill ต่อแผนก (ไฟล์ markdown), โครงโฟลเดอร์ + ค่า ingest RAG ต่อแผนก (§5.11),
   ร่างสิทธิ์ (tool allowlist, `allowed_clis`, ระดับ runbook, provider ต่อแผนก)
4. **Permission compiler:** นโยบายข้อความ → ค่าตามสคีมาตายตัว (`policy.yaml`) ผ่าน validator;
   กฎ: ค่าเริ่มต้น = ปฏิเสธ; AI **เพิ่มสิทธิ์เกินนโยบายที่เขียนไม่ได้**; สิทธิ์ที่กว้างขึ้นกว่า default ถูกไฮไลต์แดงใน diff
   และต้องติ๊กยืนยันทีละข้อ; ห่อด้วยข้อจำกัด §5.7 (L2 ต้องมีผู้อนุมัติเสมอ) และ §5.13 กฎ 4 (ข้อมูลแผนกไม่ออก CLI ภายนอกโดยค่าเริ่มต้น)
5. **Skill ที่ AI สร้างคือ "ข้อมูล/คำแนะนำ" ไม่ใช่สิทธิ์:** มีผลต่อวิธีตอบ ไม่ขยายเครื่องมือที่เรียกได้ (เครื่องมือกำหนดโดย `policy.yaml` เท่านั้น);
   ผ่านการสแกนหาคำสั่งแฝง/ขอสิทธิ์เกินก่อนแสดง
6. **เขียนค่าแบบมีเวอร์ชัน:** ทุกการอนุมัติ = 1 commit/snapshot ของ config (`config/<version>/`), กดย้อนกลับได้, audit ว่าใครอนุมัติอะไร;
   ไฟล์ที่อัปโหลดอยู่ใน sandbox §5.10; การส่งผัง/แผนภาพ/นโยบายให้ LLM ภายนอกต้องผ่านหน้ายืนยัน + audit
7. **ใช้ซ้ำ:** wizard เรียกส่วนประกอบเดิม (importer S1c, validator §5.3, department loader §5.11, LLMProvider §5.6) ไม่มีตรรกะซ้ำ
- ไม่อยู่ในขอบเขต: wizard ให้สิทธิ์ผู้ใช้ระดับ OS/สร้าง sudoers (ทำมือผ่าน `fm-verify.sh`), และไม่ล็อกอิน CLI ใดๆ แทนเจ้าของ

### 5.15 โซนเครือข่ายและประตูอนุมัติสำหรับโซนที่ไม่ไว้ใจ (เพิ่ม 2026-11-24)

**โซน** (`zones.yaml`, สร้างจาก wizard): `{id, trust: trusted|untrusted, cidrs:[...], vlan?, ssid?}`; AP/switch ใน `floor.json` อ้าง `zone`
(เพิ่มฟิลด์ optional `zone` ในอุปกรณ์ — ไม่ทำให้ไฟล์ v1 เดิมเสีย) ค่าเริ่มต้นของ IP ที่ไม่ตรงโซนใดเลย = `untrusted`

**ตัวตนโซนของเซสชัน:**
1. Server ตัดสินโซนจาก IP ต้นทางของ TCP connection จริง เทียบ CIDR — **ไม่เชื่อ header ที่ client ส่งเอง** (`X-Forwarded-For` เชื่อเฉพาะจาก proxy ที่ตั้งค่าไว้)
2. ผูกโซนกับเซสชัน ณ `hello` (§5.5); IP เปลี่ยนกลางเซสชัน → ประเมินใหม่ ถ้าแย่ลงให้ตัดสิทธิ์พิเศษทันที
3. ข้อจำกัด: ผู้ใช้ผ่าน VPN จะเห็นเป็นโซน VPN/ภายใน ตามที่ตั้งค่า; NAT ที่ซ่อน IP ต้นทางทำให้ตัดสินโซนผิดได้ — ระบุใน wizard
4. **เงื่อนไขของสภาพแวดล้อม (AUDIT A-3; วัดแล้ว 2026-11-26: เครื่องนี้ `wslinfo --networking-mode` = `nat` ตอนวัด (ต่อมามี `.wslconfig` แล้วแต่ยังไม่มีผล — M-5) — ดู `docs/MEASUREMENTS.md` M-1 → ฟีเจอร์โซนใช้ไม่ได้จนกว่าจะตั้ง `networkingMode=mirrored` และทดสอบผ่าน):** ภายใต้ **WSL2 โหมด NAT** การเชื่อมต่อจาก LAN ที่ผ่าน port forward จะถูกเห็นเป็น IP ของโฮสต์/เกตเวย์ ไม่ใช่ IP จริงของไคลเอนต์ → ตัดสินโซนผิดทั้งหมด; ฟีเจอร์โซน/Access Gate **ต้องรันบนสภาพแวดล้อมที่เห็น IP ต้นทางจริง** (WSL โหมด mirrored networking หรือ Linux จริง) และมีการทดสอบ "ไคลเอนต์จาก LAN เห็นเป็น IP จริง" ใน **T-79** (ตั้งโหมดเครือข่าย) และ **T-12** (ตัวตัดสินโซน) ก่อนเปิดใช้; **listener เมื่อเปิดโซน:** ค่าเริ่มต้นผูก `127.0.0.1`; เมื่อเปิดโซนต้องตั้ง `server.bind` เป็น IP ของ NIC ฝั่ง LAN โดยระบุชัดใน config (ห้าม `0.0.0.0` เงียบๆ), ให้ TLS ผ่าน reverse proxy ที่กำหนด หรือยอมรับ HTTP เฉพาะ LAN ที่ระบุใน config ของเซิร์ฟเวอร์ (`server.allow_http_lan`; ไม่ใช่ `departments.yaml`) — ผลของ HTTP คือ cookie `Secure` ไม่ถูกส่งจากเครื่องอื่นและ Google OIDC อาจใช้ไม่ได้ (ดู §5.30); ใช้ `X-Forwarded-For` เฉพาะเมื่อ peer อยู่ใน `trusted_proxies` (ว่างเป็นค่าเริ่มต้น); collector ของ Windows ที่ส่งเข้า `/ingest/events` ผ่าน localhost ของ WSL ต้องมีทดสอบใน T-75; ถ้าทดสอบไม่ผ่าน ต้องปิดฟีเจอร์นี้และระบุว่าไม่รองรับในโหมดนั้น (ห้ามเปิดโดยตัดสินโซนผิดเงียบๆ)

**ตัวตรวจ (เป็นข้อมูลเข้า Analyzer ชนิด incident ใหม่):**
- `internal_account_from_untrusted`: เหตุล็อกอิน/เซสชันของบัญชีภายในจาก IP ในโซน untrusted (แหล่งข้อมูล: log ของระบบนี้เอง, และตัวเลือก RADIUS/AD/SSO log ถ้านำเข้า)
- `zone_breach`: ทราฟฟิก untrusted → trusted ที่นโยบายไม่อนุญาต (จาก flow/firewall log) + **segmentation probe** (ตัวเลือก: เครื่องทดสอบที่ได้รับอนุญาตบน guest VLAN พยายามเชื่อมเป้าหมายภายใน ผลที่ถูกต้องคือเชื่อมไม่ได้; ได้ = incident) — สแกนเฉพาะเป้าหมายที่ allowlist ตั้งไว้
- `kind` ใหม่ใน §5.4: `external_access`, `zone_breach`

**ประตูอนุมัติ (Access Gate):**
- การกระทำที่ถูกคุม ("sensitive action") = `file_upload`, `file_download`, `rag_export`, `bulk_query` และเรื่องที่ `policy.yaml` ระบุเพิ่ม; ข้อมูลที่ถือว่า "สำคัญ" กำหนดด้วย label ต่อแผนก/โฟลเดอร์ RAG ใน `policy.yaml` (ไม่ใช่ให้ LLM ตัดสิน)
- กฎ: ถ้าเซสชันอยู่โซน `untrusted` และ sensitive action → สถานะ `pending_approval` ทันที ยังไม่ทำจริง → ส่ง `access_request` (ใครคือบัญชี, โซน, ทำอะไร, ขนาด/ป้ายข้อมูล) ไป `#it-ops` + UI ของ IT → **อนุมัติผ่าน `fm_approval` บน UI เท่านั้น (§5.25) — ไม่อนุมัติทาง IRC** → ผลมีขอบเขตครั้งเดียว/หมดอายุ → ไม่ตอบใน TTL = ปฏิเสธ
- ผู้อนุมัติตามระดับ R1/R2/R3 (§5.25 ก; it_admin มีคนเดียว); ทุกเหตุการณ์ลง audit (ขอ/อนุมัติ/ปฏิเสธ/หมดเวลา/ผล)
- อัปโหลดจากโซน untrusted ที่ผ่านอนุมัติ ยังต้องผ่าน sandbox + ตรวจชนิดไฟล์ (§5.10) เหมือนปกติ
- ข้อมูลในข้อความ/ไฟล์ที่ขอเป็นข้อมูล ไม่ใช่คำสั่ง: ข้อความของผู้ขอที่อ้างว่า "IT อนุมัติแล้ว" ไม่มีผล
- ประตูนี้ **ไม่ใช่ firewall**: ช่องทางที่ไม่ผ่านระบบนี้ไม่ถูกคุม (บอกชัดใน wizard/เอกสาร)

### 5.16 Case log และ AI วิเคราะห์ตามคำสั่ง (เพิ่ม 2026-11-24)

**Case log** (`fm_case`, PostgreSQL, append-only; แยกจาก audit log ความปลอดภัย §5.7 — case log = ประวัติการทำงาน, audit = หลักฐานการกระทำที่มีผล):
`{case_id, ts_open, ts_close, dept, requester_ref (รหัสแทนชื่อ), topic, tier A|B|C|D, outcome resolved|escalated|abandoned,
 steps:[{tool|playbook, result_code}], duration_s, incident_id?, llm{provider, tokens_in, tokens_out}, approver_ref?}`
- **ไม่เก็บ** เนื้อหาไฟล์ผู้ใช้, รหัสผ่าน, ข้อความดิบเต็มบทสนทนาโดยค่าเริ่มต้น (เก็บสรุปหัวข้อ/ขั้นตอน); ตัดข้อมูลส่วนบุคคลก่อนเขียน; retention ต่อแผนกใน `departments.yaml`
- สิทธิ์อ่าน: IT เห็นทั้งหมด (metadata); แผนกเห็นเฉพาะของแผนกตัวเอง (สอดคล้อง D11); agent ของแผนกอ่าน case log ของแผนกอื่นไม่ได้
- ค้นด้วย: หมวด, ช่วงเวลา, ห้อง/อุปกรณ์, ชั้น, ผลลัพธ์

**AI วิเคราะห์ (Analyst)**
- การวิเคราะห์เชิงถามตอบเรียกโดยคำสั่งเท่านั้น: `!analyze <คำถาม>` ใน `#it-ops` (เฉพาะผู้ที่ IRC ผูกกับ `fm_user` role IT แล้ว) หรือปุ่มในหน้า UI ของ IT — Analyst ไม่เริ่มเอง (สรุปรายวันและตัวเฝ้าแนวโน้มอัตโนมัติอยู่ใน §5.16b แยกออกมา ใช้โค้ดตั้งเวลา ไม่ใช่ Analyst ตื่นเอง)
- **อ่านอย่างเดียว:** มีสิทธิ์ SELECT บน view สรุป (`fm_case_summary`) ไม่มีเครื่องมือเขียน/รัน runbook/เข้า RAG ของแผนก
- **โค้ดคำนวณ LLM เรียบเรียง:** ตัวเลขทั้งหมด (จำนวน, อัตรา, เวลาเฉลี่ย, อันดับ) มาจาก SQL/เครื่องมือสถิติที่โค้ดเรียก; LLM ได้ตารางสรุป ไม่ใช่ log ดิบก้อนใหญ่ → ถูกกว่า, แม่นกว่า, ตรวจสอบได้
- คำตอบต้องอ้าง `case_id`/ช่วงที่ใช้ และบอกขนาดตัวอย่าง; ตัวอย่างน้อยกว่าเกณฑ์ → บอกว่า "ข้อมูลไม่พอสรุป" แทนการเดา
- ผลลัพธ์ที่เสนอแก้ (playbook ใหม่, runbook, เกณฑ์ alert) เป็น **ข้อเสนอ** ไปให้คนอนุมัติผ่านช่องทางเดียวกับ wizard §5.14 ไม่แก้ระบบเอง
- ข้อความจากผู้ใช้ที่อยู่ใน log ถือเป็นข้อมูล ไม่ใช่คำสั่ง; ใช้ LLMProvider §5.6 ตามที่ตั้งค่า (ข้อมูลที่ส่งออกนอกเครื่องมีเฉพาะสรุปที่ลดทอนแล้ว และบันทึกว่าส่งอะไร)

### 5.16b สรุปรายวัน และตัวเฝ้าแนวโน้ม/ความเสี่ยงเชิงรุก (เพิ่ม 2026-11-25)

**สรุปรายวัน (Daily digest)** — job ตั้งเวลา (เปิด/ปิดได้, ค่าเริ่มต้นปิดจนกว่าผู้ดูแลเปิดใน wizard):
- ตัวเลขทั้งหมดมาจาก SQL บน `fm_case_summary` + incident ของวันนั้น (จำนวนเคส, แยกแผนก/หมวด, ปิดได้เอง vs ส่งต่อ, เวลาปิดเฉลี่ย, incident เปิดค้าง) — ใช้ **เทมเพลตของโค้ด**; LLM (ถ้าเปิด) ทำได้แค่เรียบเรียงย่อหน้าสั้นจากตารางนี้ ล้มเหลว/ปิด = ส่งเทมเพลตล้วน
- ส่งช่อง `#it-ops`/Email ตามที่ตั้ง; แผนกได้เฉพาะของแผนกตนเอง (D11); ไม่มีข้อมูลบุคคล (ใช้ `requester_ref`)
- วันที่ไม่มีเคส = ส่ง "ไม่มีเคส" ไม่แต่งเนื้อหา

**ตัวเฝ้าแนวโน้ม (Trend watcher)** — กฎ + SQL ตามรอบ (เช่น ทุกชั่วโมง/วัน), **ไม่ใช่โมเดลพยากรณ์**; ผลออกเป็น incident `kind: risk_signal` ระดับ info/low/medium ตามกฎที่โค้ดกำหนด:
| สัญญาณ | วิธีคำนวณ (ตัวอย่าง — เกณฑ์จริงกำหนดตอน T-18b หลังดูข้อมูลจริง) |
|---|---|
| ดิสก์/ทรัพยากรเต็มเร็วขึ้น | ความชันของ metric ในหน้าต่างเวลา → ประมาณเวลาถึงเกณฑ์แบบเส้นตรง บอกช่วงข้อมูลที่ใช้ |
| อุปกรณ์/พอร์ตเดิม flapping หรือ loss ซ้ำ | จำนวนครั้งต่อหน้าต่างเวลาเทียบหน้าต่างก่อน |
| ปัญหาเดิมเกิดซ้ำในแผนก/ห้องเดียว | จำนวนเคสหมวดเดียวกันเกินเกณฑ์ในช่วงเวลา |
| เคสเปิดใหม่หลังปิด (fix ไม่อยู่) | `reopened` ต่อ playbook |
| playbook ล้มบ่อยขึ้น | อัตราล้มเทียบช่วงก่อน |
- **ทุกสัญญาณต้องอ้างข้อมูลต้นทาง** (case_id/แถว metric/ช่วงเวลา/ขนาดตัวอย่าง) — อ้างไม่ได้ = ไม่แสดง; ตัวอย่างน้อยกว่าเกณฑ์ = ไม่ออกสัญญาณ
- **คำที่ใช้ใน UI/เอกสาร:** "แนวโน้ม/รูปแบบที่ซ้ำ" เท่านั้น — **ห้ามอ้างว่า "ทำนาย" หรือใส่ความแม่นยำ** จนกว่าจะวัดย้อนหลัง (backtest บนข้อมูลจริง) ได้; การประมาณเส้นตรงบอกข้อจำกัดว่าเป็นการประมาณ
- ตัวเฝ้า **อ่านอย่างเดียว** ไม่สั่ง runbook; ข้อเสนอแก้ไปทางอนุมัติ §5.14; ใช้ได้โดยไม่ต้องมี LLM (LLM ใช้เรียบเรียงข้อความเท่านั้น)
- ความเสี่ยง: เกณฑ์ผิด = แจ้งเตือนเกิน (alert fatigue) → มี dedup/cooldown เหมือน alert อื่น และปรับเกณฑ์ผ่าน config ที่มีเวอร์ชัน

### 5.17 Work order (ใบงานหน้างาน) (เพิ่ม 2026-11-24)

```
{ "wo_id", "incident_id|case_id", "created", "status": "open|en_route|on_site|verifying|done|escalated",
  "assignee_ref", "priority", "location": { "level", "room_id", "device_ids":[...], "route": {...§S1d} },
  "prep": { "tools":[...], "spares":[...], "access":[...], "notify":[...], "window": "...", "impact": "..." },
  "safety": [ "..." ],
  "diagnosis": [ { "step_id", "check", "branches": [ {"if","goto"} ] } ],
  "fix_steps": [ { "step_id", "text", "why", "est_min", "photo_required": bool, "stop_if": "..." } ],
  "verify": { "probe": {device_id, type}, "expect": "OK" },
  "source": { "playbook_id", "reviewed": true|false, "model_drafted": bool },
  "report": { "photos":[...], "notes", "step_feedback":[ {step_id, ok|wrong|missing, note} ] } }
```
- **ที่มาของขั้นตอน:** `playbook_id` ที่ทบทวนแล้ว (`reviewed:true`) เป็นหลัก; ไม่มี playbook → LLM ร่างได้ (`model_drafted:true, reviewed:false`)
  UI ต้องแสดงป้ายเตือนชัดและปิดขั้นที่เสี่ยง (ตัดไฟ/ถอดสายหลัก) ให้ต้องมีผู้ชำนาญยืนยัน
- **เส้นทาง** ใช้ตัวเดียวกับ S1d (ข้ามชั้นได้); จุดเริ่มคือตำแหน่งที่ช่างระบุ/ห้องทำงาน
- **ขั้นตรวจผล** เรียก `Probe.check` จริง (§5.2) — ปิดงานอัตโนมัติเมื่อ probe ผ่านตามเงื่อนไข ไม่เชื่อแค่ปุ่ม "เสร็จ" (ช่างปิดเองได้เมื่อ probe ทำไม่ได้ พร้อมเหตุผล)
- **ความลับ:** ใบงานไม่มีรหัสผ่าน/โทเคน; ต้องใช้บัญชีผู้ดูแล → ขอสิทธิ์ชั่วคราวผ่านการอนุมัติ §5.7/D7 และบันทึก audit
- **ออฟไลน์:** หน้าใบงานเป็น PWA แคชใบงานที่รับมอบหมาย; รายงานที่ทำตอนออฟไลน์ซิงก์เมื่อมีสัญญาณ (ขัดแย้ง: server เป็นแหล่งความจริงของสถานะ)
- **QR:** QR ต่ออุปกรณ์/ห้อง (`/d/<device_id>`) เปิดหน้าประวัติ + วิธีแก้; ต้องล็อกอินและตรวจสิทธิ์เหมือนหน้าอื่น (QR ไม่ใช่ตัวให้สิทธิ์)
- **วงจรเรียนรู้:** `step_feedback` ที่ผิด/ขาดสะสมใน case log → analyst §5.16 เสนอแก้ playbook (ผ่านอนุมัติ ไม่แก้เอง)
- สถานะ `escalated` เมื่อช่างกด "เรียกคนช่วย" หรือเจอเงื่อนไข `stop_if` → ส่ง `#it-ops` พร้อมบริบททั้งหมด

### 5.18 File Doctor (เพิ่ม 2026-11-24)

**หลักการ:** (1) ไม่แก้ต้นฉบับ — ทำงานบนสำเนาใน sandbox §5.10 (2) วินิจฉัยด้วยโค้ดก่อน LLM เรียบเรียงทีหลัง (3) รายงานทุกชิ้นมี `cause`, `evidence[]`, `confidence`, `fixable`

**ลำดับตรวจ (แต่ละชั้นรายงานแล้วไปต่อหรือหยุด):**
1. **ไฟล์/ระบบไฟล์:** มีอยู่ไหม, ขนาด 0, ถูกล็อก (SMB lock/ไฟล์ `~$`), เป็น placeholder ของ cloud, สิทธิ์อ่านไม่ได้ — ตัดสินว่าเป็นปัญหาไฟล์หรือปัญหาการเข้าถึง
2. **ชนิดจริง:** magic bytes เทียบนามสกุล (`PK` = OOXML, `D0CF11E0` = OLE/.xls หรือไฟล์เข้ารหัส, `%PDF`), เจอไม่ตรง → รายงานชัด
3. **โครงสร้าง OOXML (xlsx/docx/pptx):** zip central directory/EOCD ครบไหม (ไฟล์ถูกตัด), CRC ของแต่ละส่วน, ต้องมี `[Content_Types].xml` และ `_rels`, XML ทุกส่วน well-formed, ความสัมพันธ์ไม่ชี้ส่วนที่ไม่มี, sharedStrings/styles/workbook ผ่าน
4. **เนื้อหา (อ่านอย่างเดียว):** สูตรที่อ้างชีตหาย, ลิงก์ภายนอกเสีย, ช่วงข้อมูลเกินขนาด, แมโคร (xlsm) — เจอแล้วบอก ไม่รัน
5. **CSV/ข้อความ:** ตรวจ encoding (UTF-8, UTF-8 BOM, TIS-620/CP874) ด้วยอักขระไทยที่ถอดรหัสแล้วสมเหตุสมผล; delimiter
6. **สัญญาณแรนซัมแวร์:** รูปแบบเปลี่ยนนามสกุลหมู่/เอนโทรปีสูงทั้งโฟลเดอร์ในช่วงเวลาสั้น → **ไม่ซ่อมไฟล์** สร้าง incident ความปลอดภัยและแจ้ง IT ทันที (อย่าให้บอตแนะนำให้เปิดไฟล์ต่อ)

**การกู้ (ลำดับจากเสี่ยงต่ำไปสูง บนสำเนา):** แก้นามสกุล → ถอดรหัส encoding → กู้ส่วนที่อ่านได้จากไฟล์ที่ถูกตัด (อ่านชีตที่ครบเป็น read-only แล้วเขียนไฟล์ใหม่) →
เครื่องมือกู้ของ LibreOffice/ไลบรารีเมื่อมี (ยังไม่ติดตั้งในเครื่องนี้) → **เสนอกู้จากเวอร์ชันเก่า/backup** (ต้องมี integration; ไม่ใช่ทุกที่มี)
ผลกู้ต้องบอกว่า **ได้อะไร/เสียอะไร** (เช่น "กู้ได้ 3 จาก 5 ชีต, ชีต X เสียหาย") ห้ามบอกว่า "ซ่อมสำเร็จ" เมื่อข้อมูลหาย
- ผลลัพธ์ออกเป็นไฟล์ใหม่ใน `sandbox/out/` ต่างชื่อจากต้นฉบับ; ผู้ใช้เลือกเองว่าจะแทนที่หรือไม่
- LLM ได้เฉพาะรายงานวินิจฉัย (รหัสข้อผิดพลาด/ขนาด/ชนิด) ไม่เห็นเนื้อไฟล์ เว้นแต่ผู้ใช้เลือก (สอดคล้อง §5.10)
- เหตุการณ์ลง case log §5.16 (หมวด `file_issue`, สาเหตุ, กู้ได้/ไม่ได้)
- โหมดเฝ้า: allowlist โฟลเดอร์, อ่านอย่างเดียว, จำกัดจำนวนไฟล์/อัตราต่อรอบ, ไม่เปิดไฟล์ที่ติดแมโคร

### 5.19 Device Audit (เพิ่ม 2026-11-24)

**ขอบเขตการอนุญาต (บังคับด้วยโค้ด):** `audit_scope.yaml` ระบุ CIDR ที่อนุญาต + ผู้อนุญาต + วันที่ — ไม่มีไฟล์/ค่าอยู่นอก scope = ปฏิเสธรัน; จำกัดอัตราแพ็กเก็ต/ต่อรอบ; ไม่มีโหมดเจาะระบบ

**ขั้นตอน:**
1. **Discovery แบบ passive/เบา:** ตาราง ARP, DHCP leases, MAC table ของ switch (SNMP ถ้ามี), ping sweep เฉพาะ scope, mDNS/SSDP, **ONVIF WS-Discovery** สำหรับกล้อง
2. **Fingerprint:** OUI ของ MAC → ผู้ผลิต, พอร์ตที่เปิดเฉพาะชุดสั้น (เช่น 22/23/80/443/554/8000-8080/9100), หัวข้อเว็บ/banner, ชนิดอุปกรณ์ที่อนุมาน (พร้อมความมั่นใจ — เดาผิดได้)
3. **เทียบ `floor.json`/ทะเบียนเดิม:** `unknown_device` (ไม่รู้จัก), `missing_device` (ควรมีแต่หาย), `moved_device` (อยู่พอร์ต/VLAN ผิดจากที่ลงทะเบียน)
4. **ตรวจเฉพาะกล้อง/IoT:** ต้องล็อกอินเพื่อดูสตรีม RTSP/ONVIF ไหม (ตอบได้โดยส่ง request แบบไม่ใส่บัญชี — ไม่ลองรหัส), เฟิร์มแวร์เวอร์ชันที่อ่านได้ **เทียบกับรายการที่ผู้ดูแลกรอกเอง** (ระบบไม่มีฐานข้อมูลช่องโหว่ภายนอกโดยค่าเริ่มต้น และต้องไม่อ้างว่าเวอร์ชันนี้ปลอดภัย/ไม่ปลอดภัยโดยไม่มีแหล่ง), อยู่โซน/VLAN กล้องหรือไม่ (`zone` §5.15), เวลาเครื่อง, สถานะบันทึก/พื้นที่ของ NVR ถ้ามี API
5. **ผล:** เขียนทะเบียนสินทรัพย์ `fm_asset` **(ส่วนขยายของ `fm_device` ด้วย FK `device_id` — A-83/FX-41; ไม่เก็บ `mac`/`ip`/`kind` ซ้ำ ซึ่งอยู่ที่ `fm_device` §5.32):** `device_id (FK)`, `vendor`, `model?`, `firmware?`, `first_seen`, `last_seen`, `zone`, `findings[]`; `mac`/`ip`/`kind` อ่านจาก join `fm_device` + diff กับรอบก่อน; ข้อบกพร่องออกเป็น incident `kind: audit_finding` พร้อมระดับ (info/low/medium/high) ตามกฎที่โค้ดกำหนด
- **ไม่แก้อุปกรณ์** (ปิดพอร์ต/อัปเฟิร์มแวร์) — เสนอเป็นใบงาน §5.17 ให้คนทำ
- ผลมีข้อมูลละเอียดอ่อน (แผนที่เครือข่าย, จุดอ่อน): เก็บเข้ารหัสตามนโยบาย, จำกัดสิทธิ์อ่านเฉพาะ IT, ไม่ส่งรายละเอียดช่องโหว่ให้ LLM ภายนอกโดยไม่ยืนยัน
- ภาพ/เสียงจากกล้องไม่ถูกดึง เก็บ หรือส่งต่อโดยระบบนี้

### 5.20 Supervisor ที่ทำงานตลอดเวลา + state machine ของเราเอง ต่อกับ pipeline (เพิ่ม 2026-11-25; ตัด LangChain/LangGraph ออก ตามผู้ใช้สั่ง)

**ความหมายของ "Claude ทำงานตลอดเวลา" (ตีความ — ผู้ใช้ยืนยันได้):** เป็น **daemon เฝ้าเหตุการณ์** ไม่ใช่บทสนทนาเดียวที่เปิดค้างไม่จบ: ตัว daemon (Python, อยู่ใน process เดียวกับ bus) รับ event + tick ตามเวลา แล้ว **เรียก Claude เมื่อมีเหตุที่ต้องใช้การตัดสินใจ/สรุป** เท่านั้น งานปกติ (ping, rule, dedup, จับ loop) ยังเป็นโค้ดล้วน ไม่เรียก LLM — เพื่อคุมโควตา/ค่าใช้จ่าย และเพราะกฎ "LLM เสนอ โค้ดตัดสิน" (SECURITY §1)
- สถานะอยู่ที่ **checkpoint ใน PostgreSQL** ไม่ใช่ในความจำ session → daemon/`claude` ตายแล้วเริ่มใหม่ต่อได้
- **ยังไม่ยืนยัน:** ต้องรักษา login session ของ `claude` CLI ให้ค้างไหม และจำกัดโควตา/เวลาต่อวันเท่าไร → spike T-05 / T-38 ก่อนสัญญาอะไร
- Health: `claude auth status` + heartbeat; ถ้า provider ล่ม → โหมด degrade (rule/alert ทำงานต่อ, ไม่มีสรุป AI) และแจ้ง IT — **fail closed** สำหรับการกระทำ

**Setup workflow:** Setup Wizard (§5.14) เป็นผู้สร้าง/อัปเดต "ชุดกราฟ workflow" เป็น **ไฟล์ config ที่มีเวอร์ชัน** (ต่อแผนก: เส้นทางของ event → node ใด → tool ใด) — AI ร่าง, อนุมัติแบบ R3 (it_admin + owner), รอ rollback ได้ เหมือน policy อื่น; ไม่มี workflow ที่ AI เปิดใช้เองโดยไม่ผ่านอนุมัติ

**Orchestrator คืออะไรในระบบนี้ (ไม่ใช้ LangChain/LangGraph — ตัดสินใจโดยผู้ใช้ 2026-11-25):**
- **ชั้น orchestration เหนือ pipeline** ไม่ใช่แทนที่: scheduler (philosophers §5.12) ยังคุมคิว/ความเป็นธรรม, Pipeline Controller (`LaneRunner` §5.13) ยังคุม lane/OS user; orchestrator เรียกสองตัวนี้ผ่าน **tool wrapper** เท่านั้น
- **state machine เองใน Python:** สถานะ = enum + ตารางเปลี่ยนสถานะที่ระบุชัด (triage → วิเคราะห์ → เสนอการกระทำ → รออนุมัติ → สั่ง `action-executor` (หรือ cli-lane สำหรับงาน CLI) → ตรวจผล); ทุกการเปลี่ยนสถานะเขียนลง PostgreSQL (`fm_run`, `fm_run_step`) ก่อนทำขั้นถัดไป เพื่อ resume ได้; ขั้น "รออนุมัติ" = สถานะพักที่ปลุกด้วยการอนุมัติจาก UI/Access Gate เท่านั้น (IRC ไม่มีส่วนในการอนุมัติ ตาม D7)
- **LLMProvider (§5.6) ยัง freeze** และเป็นทางเดียวที่ node เรียกโมเดล; ไม่มี dependency ของเฟรมเวิร์ก agent ภายนอก
- **Tool-calling ผ่าน `claude -p` ไม่ใช่ native:** ใช้ structured output (JSON schema) + ตรวจด้วย validator ของเรา; เอาต์พุตที่ไม่ผ่าน schema = ทิ้ง/ลองใหม่จำกัดครั้ง (ไม่ลูปไม่สิ้นสุด)
- ทุก tool = เมธอดมีชนิดชัด + ตรวจสิทธิ์นอก LLM (SECURITY §1); agent ที่อ่านเนื้อหาไม่น่าเชื่อถือไม่มี tool ที่ส่งออก/เขียน (ตัด "สามขา")
- **งบกัน loop:** จำกัดจำนวน step/โทเค็น/เวลาต่อ run และต่อวัน (ค่าเริ่มต้นกำหนดตอน T-38 หลังวัด ไม่เดาตอนนี้); เกินงบ = หยุดและแจ้ง

**ความเสี่ยง/ข้อสมมติ:** เขียน resume/retry/budget เอง = ต้องทดสอบเองให้ครบ (kill กลางทางแล้วต่อได้, ไม่ลูปไม่สิ้นสุด, ไม่อนุมัติซ้ำ) → T-38 พิสูจน์ก่อนต่อยอด; ไม่มีระบบนิเวศสำเร็จรูป (tracing, ตัวอย่างสำเร็จรูป) — ต้องทำ log ของ run เอง; โค้ด `ai/langchain_adapter.py` เดิมใน repo เป็นของ ai-agent-cli เดิม ไม่ใช่ส่วนของ CHENG และ CHENG ไม่พึ่งมัน

### 5.21 การเชื่อม Google Workspace: ล็อกอิน บัญชีผู้ใช้ และเครื่องมือพื้นฐาน IT (เพิ่ม 2026-11-25)

**หลัก:** ทุกการเชื่อมภายนอกอยู่หลัง interface บางๆ แบบเดียวกับ Probe → มี **ตัวจำลอง** (`GoogleAdminSim`) กับ **ตัวจริง** (`RealGoogleAdmin`) เดโมและเทสต์รันได้โดยไม่ต้องมีโดเมนจริง; เปลี่ยนไป AD/Entra ภายหลังได้โดยไม่แตะส่วนอื่น

**(1) ล็อกอิน (S18)** — OpenID Connect แบบ authorization code + PKCE
- ตรวจ ID token ฝั่งเซิร์ฟเวอร์ทุกครั้ง: ลายเซ็น (JWKS ของ Google), `iss`, `aud` = client id ของเรา, `exp`, `nonce`, `email_verified`; **โดเมนตรวจจากค่าใน token ที่ยืนยันแล้ว** (ไม่ใช่พารามิเตอร์ที่ client ส่ง); allowlist โดเมนใน config
- **ตัวระบุผู้ใช้ = `sub`** (คงที่) ไม่ใช่อีเมล (อีเมลเปลี่ยน/ถูกนำกลับมาใช้ได้)
- **Google ใช้ยืนยันตัวตนเท่านั้น; สิทธิ์อยู่ในตารางผู้ใช้ภายในของเรา (`fm_user`) แบบ invite-only** (ตัดสินโดยผู้ใช้ 2026-11-25 — ไม่พึ่ง Google Groups/Workspace สำหรับการล็อกอิน):
  - `fm_user`: `{user_id, email (ตัวพิมพ์เล็ก), google_sub (ว่างจนกว่าล็อกอินครั้งแรก), role (owner|it_admin|it_staff|dept_member|guest), dept?, status (invited|active|disabled), invited_by, invited_ts, invite_expires, first_login_ts, last_login_ts}`
  - **ลำดับ:** เจ้าของคนแรกสร้างผ่าน bootstrap token จากไฟล์ 0600 (§5.14; ไม่ print ลง stdout/journal; ผูกอีเมลเจ้าของ) → it_admin เพิ่มผู้ใช้จากหน้า "จัดการผู้ใช้" (อีเมล + บทบาท + แผนก) สถานะ `invited` และ config เริ่มต้น (`config` ในไฟล์/wizard) เติมรายชื่อตั้งต้นได้ → ผู้ใช้กด Google login → ตรวจ token ครบ → หาแถว `invited` ด้วยอีเมลที่ **ยืนยันแล้วใน token** → **ผูก `google_sub` เข้าแถว** (ครั้งแรก) → `active`
  - **ล็อกอินครั้งถัดไป:** จับคู่ด้วย `google_sub`; อีเมลเดิมแต่ `sub` ไม่ตรงกับที่ผูก = ปฏิเสธ + แจ้ง IT (กัน takeover/อีเมลถูกนำกลับมาใช้)
  - **ไม่อยู่ในตาราง = ปฏิเสธ** ด้วยข้อความกลางๆ (ไม่บอกว่าอีเมลมีอยู่ไหม) และบันทึก audit; ไม่มีการสมัครเองเข้าระบบ (ตัวเลือก: หน้า "ขอสิทธิ์" ที่เข้าคิว `pending` ให้ it_admin อนุมัติ — ไม่ให้สิทธิ์อัตโนมัติ)
  - **ปิดผู้ใช้ (offboarding ของระบบเรา):** `disabled` ทันที + เพิกถอน session ทั้งหมด; เก็บแถวและ `sub` เก่าไว้ (อีเมลเดิมถูกสร้างใหม่ให้คนใหม่ → ต้อง invite ใหม่ ได้ `sub` ใหม่)
  - **รั้ว:** เจ้าของคนสุดท้ายลดสิทธิ์/ปิดไม่ได้; การเพิ่ม/เปลี่ยนบทบาท `it_admin` ขึ้นไปเป็น R3 (§5.25 ก): ต้อง it_admin + `owner` (บริษัทเดโมมี it_admin คนเดียว); คำเชิญหมดอายุตามที่ตั้ง; เปลี่ยนบทบาท/ปิด = เพิกถอน session ทันที; ทุกการเปลี่ยนลง audit
  - allowlist **โดเมน** เป็นชั้นเสริมตัวเลือก (เช่นอนุญาตเฉพาะ `@company.com`) — ไม่แทนการมีแถวใน `fm_user`
  - **MFA:** ระบบยืนยันไม่ได้ว่า Google 2-step เปิดอยู่; แนะนำให้บริษัทบังคับ 2SV ฝั่ง Google และบันทึกเป็นข้อกำหนด (ไม่อ้างว่าระบบบังคับ)
  - **แยกจาก S19:** `fm_user` = ใครใช้ CHENG ได้; Directory API (S19) = บัญชี Google ของพนักงานทั้งบริษัท (ตัวเลือก ต้องมี Workspace) — ล็อกอินและจัดการผู้ใช้ภายในใช้งานได้โดยไม่ต้องมี Workspace (ทดสอบด้วย Gmail ได้)
- (ชั้นเสริมภายหลัง ถ้าต้องการ) Google Group ใช้เป็นแหล่ง *เสนอ* รายชื่อให้ IT อนุมัติเข้า `fm_user` ไม่ใช่ให้สิทธิ์เอง; ชื่อกลุ่ม/ชื่อที่แสดงของผู้ใช้เป็นข้อมูลที่ผู้ใช้ตั้งได้ → **เป็นข้อมูล ไม่ใช่คำสั่ง**
- session ฝั่งเซิร์ฟเวอร์ (cookie HttpOnly/Secure/SameSite, หมดอายุ); เจ้าของคนแรก (wizard §5.14) ใช้ bootstrap token ครั้งเดียวจากไฟล์ 0600 (§5.14) แล้วผูกกับ Google `sub` ของคนนั้น
- ผูกตัวตน IRC ↔ Google ด้วยรหัสครั้งเดียวผ่าน UI; IRC ไม่ใช้อนุมัติเรื่องสำคัญ
- **ยังไม่ยืนยัน (spike T-42):** Google บังคับ re-auth/`auth_time` ก่อนอนุมัติได้แบบไหน — ถ้าไม่ได้ ทำ step-up เอง (ยืนยันซ้ำอายุสั้นบน UI)

**(2) จัดการบัญชี (S19)** — interface `DirectoryAdmin`: `get_user`, `list_users`, `list_group_members` (อ่าน) และการกระทำชนิดชัด `create_user`, `suspend_user`, `reset_password`, `unlock_user`, `set_groups`
- **LLM เสนอเท่านั้น** (เช่น `suspend_user(sub|email)` + เหตุผล) → โค้ดตรวจสิทธิ์/นโยบาย → อนุมัติบน UI ตามระดับ R1/R2/R3 (§5.25 ก; it_admin คนเดียวทำ R3 ลำพังไม่ได้ ต้อง + `owner`) → **`action-executor` แยก** (§5.25 ค, OS user แยก ไม่ใช่ cli-lane §5.13) เป็นผู้เรียก API จริง; ข้อมูลลับของ API ไม่อยู่ใน process ที่ LLM/แชทเข้าถึง
- **รั้วที่บังคับด้วยโค้ด:** ระงับเท่านั้น (ไม่มี delete อัตโนมัติ); ห้ามกระทำกับ super admin/บัญชีเจ้าของ/บัญชีระบบนี้เอง; จำกัดจำนวนต่อชั่วโมงและต่อวัน; แสดง **ตัวอย่างผล (dry-run)** ก่อนอนุมัติ; รหัสผ่านชั่วคราวสร้างด้วยโค้ด บังคับเปลี่ยนเมื่อเข้าครั้งแรก แสดงให้ผู้อนุมัติครั้งเดียวบน UI **ไม่ผ่าน IRC/แชท/LLM/log**
- **Offboarding checklist:** ระงับบัญชี → เพิกถอน session/token → เอาออกจากกลุ่ม → ส่งต่อไปใบงาน (§5.17) สำหรับย้ายเมล/ไดรฟ์และเก็บอุปกรณ์ (คนทำ)
- **วิธีให้สิทธิ์ API (ตัดสินที่ T-43 หลัง spike):** ทางเลือก A service account + domain-wide delegation กับบทบาท admin แบบกำหนดเอง สิทธิ์ต่ำสุด (อำนาจสูง ต้องเก็บกุญแจให้ดี) / ทางเลือก B OAuth ของ admin ผู้อนุมัติเอง (การกระทำผูกกับสิทธิ์ของคนนั้น แต่ต้องเก็บ refresh token) — ยังไม่เลือก
- **ข้อจำกัด:** Directory API ใช้ได้กับ Workspace/Cloud Identity เท่านั้น ไม่ใช่ Gmail ส่วนตัว

**(3) สุขภาพงานพื้นฐาน (S20)**
- **Backup:** ไม่ผูกกับซอฟต์แวร์เจ้าใด — งาน backup เรียก heartbeat (HTTP/ไฟล์) เมื่อสำเร็จพร้อมขนาด/เวลา; ไม่มา/ช้า/ขนาดผิดปกติ = alert; ตาราง `fm_restore_test` บันทึกการทดสอบกู้คืน (ใคร/เมื่อไร/ผล) และเตือนเมื่อเลยกำหนด
- **ทะเบียนสินทรัพย์ (`fm_asset` = ส่วนขยายของ `fm_device` ด้วย FK, A-83/FX-41):** เพิ่ม `owner_ref`, `warranty_until`, `os_version`, `last_patch_ts`, `source` (osquery | google_device | sheets_import | discovery); **`kind`/`mac`/`dept` อยู่ที่ `fm_device` ไม่ซ้ำ** (ค่า `kind` ครอบ pc/laptop/printer/phone/… ที่ `fm_device.kind`); เกณฑ์ "ล้าหลัง" เป็น config ไม่ใช่ค่าที่เดา
- **แหล่งข้อมูล:** (ก) osquery (ซอฟต์แวร์เปิดที่ใช้กันทั่วไป, อ่านอย่างเดียว) บน Windows/Linux — ต้อง spike ว่าติดตั้ง/ตั้งค่าได้จริง (ข) Google device inventory ผ่าน Directory API ถ้า license/ชนิดอุปกรณ์รองรับ (ยังไม่ยืนยัน) (ค) นำเข้าจาก Google Sheets/CSV ที่ผู้ดูแลกรอก
- **ไม่ลง patch/ไม่ทำ backup เอง** — ผลคือ finding + ใบงาน
- **บริการ/ใบรับรอง:** ตรวจวันหมดอายุ TLS cert, DNS resolve, พอร์ตบริการ (ต่อยอด collectors เดิม)

**(4) Ticket/SLA/On-call (S21)**
- `fm_ticket` ต่อยอด `fm_case` (§5.16): สถานะ open/assigned/pending/resolved/closed, ผู้รับผิดชอบ, เวลาตอบ/แก้เทียบ SLA (ค่าจาก config ของบริษัท), ประวัติเปลี่ยนสถานะ
- **ตารางเวร:** อ่านจาก Google Calendar เฉพาะปฏิทินที่ผู้ดูแลกำหนด (scope อ่านอย่างเดียว) — ชื่อ/คำอธิบายกิจกรรมเป็นข้อมูลไม่น่าเชื่อถือ ใช้เฉพาะฟิลด์ที่ parse ได้ตามรูปแบบที่กำหนด
- **แจ้งเตือน:** Google Chat (incoming webhook ของ space ที่กำหนด) + Email (`alert/dispatch.py` เดิม) + IRC; escalation: ไม่มีคนรับภายในเวลา → คนถัดไปในลำดับ → หัวหน้า IT; การส่งออกมีเฉพาะสรุป/ลิงก์ ไม่ใส่ข้อมูลลับ
- **ช่องรับเรื่อง:** Chat/IRC/UI ก่อน; อีเมล (Gmail API) ภายหลัง — เป็นช่อง injection เพิ่ม (SECURITY §3)

**ข้อสมมติ/ความเสี่ยง:** ไม่มี Workspace test domain ที่ยืนยันแล้ว; ขอบเขต OAuth (scopes) ต้องตรวจกับเอกสาร Google ณ ตอนทำ (เปลี่ยนได้); การขอ OAuth app verification ของ Google อาจต้องใช้เวลาถ้าใช้นอกโดเมนตัวเอง (ยังไม่ตรวจ); ไลบรารี Google client เพิ่ม dependency → pin เวอร์ชัน (SECURITY §5)

### 5.22 คลัง skill และทะเบียนปัญหา (เพิ่ม 2026-11-25)

**สองสิ่งที่ต่างกัน:**
- **ทะเบียนปัญหา `fm_problem`** = "ปัญหานี้เคยเจอไหม สถานะอะไร" (ใช้ได้แม้ยังแก้ไม่ได้)
- **คลัง skill `fm_skill`** = "วิธีแก้ที่ผ่านการตรวจแล้ว" (card ที่ agent เรียกใช้ซ้ำ)

**`fm_problem`:** `{problem_id, fingerprint, title, symptoms[], kind?, device_type?, error_codes[], scope (global|dept), first_seen, last_seen, count, status (open|workaround|resolved|wont_fix), workaround_ref?, skill_id?, case_ids[], ticket_id?}`
- `fingerprint` สร้างโดยโค้ดจากฟิลด์มีโครงสร้าง (`kind`, ชนิดอุปกรณ์, รหัสข้อผิดพลาด, ชนิดบริการ) ไม่ใช่ข้อความอิสระของผู้ใช้ → จับคู่ซ้ำแม่นกว่าและกัน injection
- เจอซ้ำ = เพิ่ม `count`/เชื่อม case ไม่สร้างเรื่องใหม่; เกินเกณฑ์ที่ตั้ง → สร้าง ticket/สัญญาณ `risk_signal` (§5.16b)

**`fm_skill` (skill card, มีเวอร์ชัน, ไฟล์ข้อมูล ไม่ผูกกับโมเดลเจ้าใด):**
`{skill_id, version, title, scope (global|dept:X), applies_to{kind, device_type, os?, error_codes[]}, preconditions[], steps[{tool, args_schema_ref, expect}], verify[], risk_tier, rollback[], provenance{case_ids[], drafted_by (ai|human), reviewer, approved_ts}, status (draft|in_review|active|deprecated), review_due, stats{used, success, failed, last_used}, content_hash}`
- `steps` เรียกได้เฉพาะ **tool/playbook ชนิดชัดในทะเบียนของระบบ** (§5.12–5.13) — ไม่มีคำสั่งเชลล์อิสระ; แต่ละขั้นยังผ่านการตรวจสิทธิ์/อนุมัติตามระดับเดิม (card **ขยายสิทธิ์ไม่ได้**)
- playbook จาก T-16 = card ชุดเริ่มต้น (`drafted_by: human`) ใช้โครงเดียวกัน
- active ที่เปลี่ยนเนื้อหา = เวอร์ชันใหม่ + ต้องอนุมัติใหม่; `content_hash` ตรวจว่าไฟล์ไม่ถูกแก้นอกขั้นตอน

**วงจร:**
1. **ค้น:** triage (§5.12/T-15) สร้าง fingerprint → ค้น `fm_skill` active ที่ตรง (เริ่มด้วยคีย์ฟิลด์ + PostgreSQL full-text/`pg_trgm` ก่อน embedding — วัดก่อนว่าจำเป็นไหม) → ถ้าเจอ ใช้ card ผ่าน executor ตามระดับ A–D
2. **ไม่เจอ:** บันทึก/อัปเดต `fm_problem` (status open) → agent ตัวอื่นที่เจอ fingerprint เดียวกันเห็น workaround/ticket ทันที
3. **แก้สำเร็จ (คนหรือ AI+อนุมัติ):** `distiller` ร่าง card จาก **ขั้นตอนมีโครงสร้างของเคส** (tool, args, result_code) ไม่ใช่ข้อความดิบของผู้ใช้ → ตัดข้อมูลส่วนบุคคล/ค่าลับ/ชื่อเฉพาะแผนก → สถานะ `draft`
4. **ตรวจ:** IT เห็น diff + provenance (case ที่มา) ใน UI → อนุมัติ/แก้/ปฏิเสธ (ตามระดับ R: R1 it_admin อนุมัติเองได้; R2+ ดู §5.25 ก); `dept` card อนุมัติโดย IT; ยก (promote) เป็น `global` ต้อง IT อนุมัติแยกอีกครั้ง
5. **วัดผล:** ทุกการใช้บันทึกผล (สำเร็จ/ล้ม/ส่งต่อ) → `stats`; ล้มติดกันเกินเกณฑ์ หรือถึง `review_due` → สถานะเตือนให้ตรวจ/`deprecated` (ไม่ลบ เก็บประวัติ); แสดงอัตราสำเร็จเมื่อตัวอย่างถึงเกณฑ์เท่านั้น

**การแบ่งปันข้ามแผนก (สอดคล้อง D11):** agent แผนกอ่านได้เฉพาะ card `global` + `dept:ของตน`; `fm_problem` แผนกอื่นเห็นเฉพาะ fingerprint/สถานะที่ตัดรายละเอียดแล้ว; **RAG ของแผนกไม่ถูกคัดลอกเข้า card**

**รูปแบบไฟล์:** `library/<skill_id>/v<N>.yaml` (+ markdown อธิบายสำหรับคน) ดัชนีใน PostgreSQL — **ต้องอ่าน skill loader/`skills/` เดิมของ ai-agent-cli ก่อนตัดสินว่าต่อยอดหรือแยก** (ยังไม่ได้อ่านในรอบนี้)

**ความเสี่ยง:** (1) **วางยาคลัง** — ข้อความใน case ถูกกลั่นเป็นคำสั่งถาวร → กันด้วยกลั่นจากฟิลด์มีโครงสร้าง, ข้อความอิสระใน card ถูกครอบเป็นข้อมูลและให้คนตรวจ, ห้าม auto-activate, card ใช้ได้แค่ tool ที่มีสิทธิ์; (2) วิธีแก้ผิดแพร่หลาย → อนุมัติโดยคน + stats + deprecate; (3) card ล้าสมัยเมื่อระบบเปลี่ยน → `review_due`; (4) ข้อมูลรั่วข้ามแผนก → ตัดก่อนยก global + ชุดทดสอบแยกสิทธิ์

### 5.23 นโยบายโมเดลต่อแผนก (เพิ่ม 2026-11-25)

**ตำแหน่งบังคับ:** `ProviderRouter` ครอบ `LLMProvider` (§5.6) — ทุกการเรียกโมเดลผ่านที่นี่ที่เดียว; **`dept` และ `purpose` มาจากบริบทที่โค้ดกำหนด** (agent ไหนเรียก ทำงานอะไร) ไม่ใช่จากข้อความผู้ใช้หรือเอาต์พุต LLM; ข้อความ "ขอใช้โมเดลที่ดีกว่า" ไม่มีผล

**ทะเบียนโมเดลกลาง (`model_catalog.yaml`, ปรับเมื่อ 2026-11-25 ตามที่ผู้ใช้ชี้แจง):** รวมทุกโมเดลจากทุก provider ที่ต่อเข้ามา (Claude, ollama, openai ฯลฯ) ในที่เดียว
`{id, provider, model, tier (light|standard|heavy), capabilities[] (text|vision|long_context), cost_note, enabled (default: false), data_residency (local|external)}`
- **เพิ่ม provider ใหม่ = เขียน adapter ใต้ `LLMProvider` + ลงทะเบียนโมเดล โดยค่าเริ่มต้น `enabled: false`** ไม่มีแผนกใดเห็น/ใช้จนกว่า IT เปิดและใส่ใน allow ของแผนก (default deny) — ต่อเจ้าใหม่แล้วไม่หลุดไปถึง user เอง
- **ผู้ใช้เห็นเฉพาะโมเดลที่แผนกตัวเองอนุญาต:** ถ้า UI มีตัวเลือกโมเดล รายการถูกกรอง **ฝั่งเซิร์ฟเวอร์** ตาม role + แผนก (ไม่ซ่อนแค่ในหน้าจอ); ค่าเริ่มต้นแนะนำให้ **ไม่มีตัวเลือก** — ระบบเลือกโมเดลจาก `by_purpose` ให้ (ผู้ใช้ทั่วไปไม่ต้องรู้จักโมเดล); เฉพาะ it_admin เห็นแคตตาล็อกเต็ม
- **ประหยัดทรัพยากร:** แผนกทั่วไปกำหนดให้ใช้โมเดล tier เบา (เช่น Haiku) ทุก purpose ได้; ยกขึ้น tier แรงกว่าเป็นกรณีไป (เช่น `analyst` ของ IT) พร้อมงบ; ลำดับ fallback ควรเรียงจากเบาไปแรงเฉพาะเมื่อ policy อนุญาต ไม่เลื่อนเป็นแรงเองเมื่อ "คำตอบไม่ดี" (การยกต้องผ่านเกณฑ์ที่โค้ดกำหนด เช่น ผ่านเกณฑ์ตรวจเอาต์พุต/ล้มซ้ำ หรือคนอนุมัติ)
- แหล่งอ้างอิงชื่อโมเดล/ราคา/ความสามารถ: ต้องตรวจกับเอกสาร provider ตอนตั้งค่า ไม่ฝังตัวเลขราคาในเอกสารนี้

**`departments.yaml` → `llm_policy` ต่อแผนก (มีเวอร์ชัน):**
```yaml
llm_policy:
  data_class: internal | confidential      # confidential = ห้ามส่งออกนอกเครื่อง
  allow:                                   # allowlist ชัดเจน ไม่อยู่ในรายการ = ปฏิเสธ
    - {provider: ollama, model: <id>}
    - {provider: claude_cli, model: <id>}  # ใช้ได้เมื่อ data_class != confidential
  by_purpose:                              # ระดับงาน → โมเดล
    triage: <allow-entry>
    analyst: <allow-entry>
    vision_floorplan: <allow-entry>
  fallback: [<allow-entry>, ...] | none    # ล้ม/เกินงบ ถอยไปที่ไหน (ต้องอยู่ใน allow ด้วย)
  limits: {max_tokens_per_request, daily_tokens, daily_calls}   # ค่าที่บริษัทกำหนด
  on_exhausted: degrade_no_llm | queue | deny
```
**กฎบังคับโดยโค้ด:**
- ตรวจ `provider+model` ∈ `allow` ก่อนเรียกทุกครั้ง; `data_class: confidential` + provider ภายนอก = ปฏิเสธเสมอ ไม่ว่า allow จะเขียนอะไร (ชน = ข้อผิดพลาด config ตอนโหลด)
- fallback ห้ามพาไปยัง provider ที่ policy ไม่อนุญาต; ไม่มี fallback ที่ผ่าน = `on_exhausted` (ค่าเริ่มต้น `degrade_no_llm`: rule/playbook ที่ไม่ต้องใช้ LLM ยังทำงาน)
- ตัวนับงบใน PostgreSQL (`fm_llm_usage`: dept, purpose, provider, model, tokens_in/out, ts) — เกินงบ = หยุดและแจ้ง IT ไม่เงียบ; ไม่มี model id ที่ไม่รู้จัก/health ไม่ผ่านตอนเริ่ม = ปฏิเสธโมเดลนั้น
- ทุกการเรียกที่ออกนอกเครื่องบันทึกว่าส่งอะไร (สรุป ไม่ใช่เนื้อหาเต็ม) ตาม §5.6/SECURITY §5
- agent เปลี่ยนโมเดล/งบ/นโยบายของตัวเองไม่ได้; การแก้ policy = ข้อเสนอ → อนุมัติแบบ R3 คือ it_admin + owner (wizard §5.14, เวอร์ชัน + rollback); การแก้ policy เป็น R3 (§5.25 ก)

**เกณฑ์ "โมเดลที่อนุญาตให้ทำงานเสนอการกระทำได้":** ต้องมีผลชุดโจมตี (T-34) ของโมเดลนั้นผ่านเกณฑ์ (ไม่พบเคสทะลุในชุดที่ทดสอบ — ไม่ใช่การพิสูจน์ความปลอดภัย และใช้ได้เฉพาะรุ่นที่ทดสอบ) สำหรับบทบาทนั้นก่อนใส่ใน `allow` ของ purpose ที่ขอให้เสนอการกระทำ; โมเดลที่ยังไม่ผ่านใช้ได้เฉพาะ purpose อ่าน/ตอบ (ไม่มี tool เขียน) — เป็นกฎ ไม่ใช่การอ้างว่าโมเดลใดดีหรือแย่

**ข้อสมมติ:** `claude_cli` ล็อกอินบัญชีเดียวร่วมกัน → แยกโควตาตามแผนกที่ฝั่ง provider ไม่ได้ ใช้ได้แค่งบนโยบายของเรา; lane แยก OS user อาจล็อกอิน CLI แยกได้หรือไม่ ยังไม่ยืนยัน (spike T-05); ชื่อ/รหัสโมเดลเปลี่ยนตามเวลา → อ้างจาก config ไม่ฝังในโค้ด

### 5.24 Connector framework: ต่อแอปที่บริษัทใช้ทั่วไป (เพิ่ม 2026-11-25)

**หลัก:** ตอบ "เพิ่มตัวเชื่อมได้ไหม" = ได้ ผ่านกรอบเดียว ไม่เขียนเชื่อมเป็นเรื่องๆ ในโค้ดของ agent; ตัวเชื่อมทุกตัวอยู่หลัง interface เหมือน Probe/DirectoryAdmin มีตัวจำลอง (`<Name>Sim`) ให้เทสต์โดยไม่ต้องมีบัญชีจริง

**Interface `Connector` (freeze หลักการ):** `{id, auth (oauth2|api_key|webhook), scopes_min[], actions[{name, kind: read|write|send, args_schema, risk_tier A–D}], health(), sim}`
- **ทะเบียน `connectors.yaml` (มีเวอร์ชัน):** `enabled: false` เป็นค่าเริ่มต้นทุกตัว; เปิดเป็นรายแผนกและรายการกระทำ (`dept.allow_actions`); เปิดโดย IT ผ่านการอนุมัติแบบเดียวกับ policy อื่น (§5.14)
- **LLM เสนอการกระทำที่มีชนิด (`sheet.append_row`, `calendar.create_event`, …) → โค้ดตรวจสิทธิ์/ความเสี่ยง → `action-executor` (§5.25 ค) เรียก API:** `read` ระดับต่ำทำเลยได้; `write` ตามระดับ (อาจต้องอนุมัติ); `send` ออกนอกองค์กรต้องผ่านเทมเพลตคงที่ + ผู้รับใน allowlist + อนุมัติตามระดับ
- **Credential อยู่ใน `action-executor` เท่านั้น** (OS user แยก, สิทธิ์ไฟล์จำกัด, ไม่อยู่ใน env ที่ LLM process เห็น, ไม่ลง log/prompt); รองรับเพิกถอน/หมุนเวียน token; scope ต่ำสุดต่อ action
- **กฎตัด "สามขา" (SECURITY §2):** run/agent ที่อ่านเนื้อหาจากตัวเชื่อม (Drive/Gmail/Sheets/Meet) ห้ามมี action `send` ออกนอกองค์กรใน run เดียวกัน; อ่านแล้วต้องการส่งต้องผ่านขั้นอนุมัติคนที่เห็นเนื้อหาจริง
- **ข้อมูลจากตัวเชื่อม = ข้อมูลไม่น่าเชื่อถือเสมอ** (ข้อความในเซลล์, เนื้อเอกสาร, ชื่อ/คำอธิบายนัด, หัวข้ออีเมล) → ครอบเป็นข้อมูล ตัดความยาว/ชนิดตาม schema; ไม่เข้า card/คลัง skill โดยตรง (§5.22)
- ทุกการเรียก: rate limit ต่อตัวเชื่อม/แผนก, audit (ใคร/แผนก/action/ผล), egress log สำหรับการส่งออก; ล้มเหลว/health ไม่ผ่าน = ปิดตัวเชื่อมนั้นแบบ fail closed ระบบหลักทำงานต่อ

**แคตตาล็อกเริ่มต้น (ผู้สมัคร — เรียงตามความง่าย/ประโยชน์; ยังไม่ได้ตรวจเงื่อนไขของแต่ละ API):**
| ตัวเชื่อม | การกระทำตัวอย่าง | หมายเหตุ |
|---|---|---|
| Google Sheets | `read_range`, `append_row`, `export_report` | นำเข้าทะเบียนสินทรัพย์/ส่งออกรายงาน; CSV เป็นทางเลือกที่ไม่ต้องพึ่ง Google |
| Google Calendar | `read_oncall`, `create_event` | ตารางเวร; สร้างนัดแล้วแนบลิงก์ Meet (วิธี/สิทธิ์ต้องตรวจกับเอกสาร Google) |
| Google Meet | ลิงก์ remote support ในใบงาน (§5.17) | อาจผ่าน Calendar หรือ Meet API — ตรวจตอนทำ; ไม่บันทึก/ถอดเสียงประชุมโดยค่าเริ่มต้น (ความเป็นส่วนตัว) |
| Google Drive | `read_folder_docs` เฉพาะโฟลเดอร์ที่ระบุ → ป้อน RAG ของแผนก | scope กว้างอาจเข้าเงื่อนไข "restricted" ของ Google — ใช้การเลือกไฟล์/โฟลเดอร์ให้แคบที่สุด; เสี่ยง injection สูง |
| Email/Gmail | ส่งแจ้งเตือน (SMTP/API) | รับอีเมลเข้าเป็นช่อง injection — ทีหลัง |
| Teams / LINE / Slack | แจ้งเตือน | `alert/dispatch.py` เดิมมี Teams/LINE/Email แต่ **LINE Notify ปิดแล้ว (2025-03-31)**, Teams O365 Connector กำลังเลิกใช้ (2026), SMTP ไม่มี TLS/ล็อกอิน → ปรับที่ T-66 ก่อนห่อเป็น Connector |
| REST/Webhook ทั่วไป | `GET/POST` ตาม schema ที่ admin กำหนด | ปิดทางเข้า SSRF (บล็อก IP ภายใน/metadata, allowlist โดเมน, จำกัดขนาด/เวลา) |

**ต้องอ่านก่อนตัดสินใจ:** โค้ด MCP/`webtools/server.py`/`alert/dispatch.py` เดิม (ห่อใหม่หรือใช้ต่อ); MCP server ของบุคคลที่สามเพิ่มความเสี่ยงซัพพลายเชน — ค่าเริ่มต้นคือ adapter บางที่เราเขียนเองต่อตัวเชื่อม

**ข้อสมมติ/ความเสี่ยง:** API/scope/ราคา/โควตาของแต่ละแอปเปลี่ยนได้ ตรวจกับเอกสารผู้ให้บริการตอนทำ; Google อาจต้องตรวจแอปสำหรับ scope บางกลุ่มเมื่อใช้นอกองค์กรตัวเอง (ยังไม่ตรวจ); ตัวเชื่อมมาก = พื้นที่โจมตีมาก → เพิ่มทีละตัวพร้อมชุดทดสอบ

### 5.25 สัญญาความปลอดภัยที่ต้องมีก่อนโค้ดที่ทำให้เกิดการกระทำจริง (เพิ่ม 2026-11-25; ที่มา SECURITY §8b)

**(ก) ระเบียนอนุมัติ `fm_approval` (SEC-1):** `{approval_id, action_type, args_canonical (JSON เรียงคีย์คงที่), args_hash, requester_sub, requester_kind, risk, approvers[] (รายการ {sub, ts}), target_ref, created, expires, used_ts?, nonce}`
- หน้าอนุมัติ **เรนเดอร์จาก `args_canonical` ด้วยเทมเพลตของ action นั้น** (ผู้ใด/ทำอะไร/กับอะไร/ผลที่คาด/dry-run); ข้อความที่ LLM เขียนแสดงแยกกล่องป้าย "คำอธิบายจาก AI (ไม่ยืนยัน)" และไม่ใช่ส่วนที่ผู้อนุมัติกด "ยืนยัน" ผูกอยู่
- อนุมัติผูก `args_hash`; ใช้ได้ **ครั้งเดียว** (`used_ts` ตั้งอย่างอะตอมมิกก่อนทำ) หมดอายุ; กติกาผู้อนุมัติตามระดับความเสี่ยงด้านล่าง (รองรับ it_admin คนเดียว); พารามิเตอร์ที่ต่างไปแม้เล็กน้อย = hash ไม่ตรง = ปฏิเสธ
- **ระดับความเสี่ยงและจำนวนมนุษย์ที่ต้องเกี่ยว (ผู้ใช้แจ้ง 2026-11-26: it_admin มีคนเดียว; ข้อเสนอ ยังไม่ผ่านการทดสอบ):** กำหนดโดยโค้ดจากชนิด action ไม่ใช่โดย LLM
  - **R1** อ่านอย่างเดียว/ย้อนกลับได้ ไม่ออกนอกองค์กร (ping, อ่านสถานะ, เปิด ticket): it_admin อนุมัติคนเดียวได้
  - **R2** เปลี่ยนสถานะที่ย้อนกลับได้ (restart service ที่ไม่ใช่เครื่องผลิต, ปลดล็อกบัญชี, รีเซ็ตรหัสผ่านแบบบังคับเปลี่ยน): it_admin คนเดียวได้ แต่ต้อง **step-up** (ล็อกอิน Google ใหม่ภายใน 5 นาทีก่อนกดอนุมัติ — ต้องสำรวจว่า OIDC `prompt=login`/`max_age` ใช้ได้, T-42 spike) + จำกัดอัตรา + **เจ้าของได้รับสรุป/แจ้งเตือนทุกครั้ง** (ผ่าน outbox)
  - **R3** สร้าง/ระงับ/ลบบัญชี, เปลี่ยนบทบาท/นโยบาย, ส่งข้อมูลออกนอกองค์กร, offboarding, อะไรที่ย้อนกลับไม่ได้: ต้องมี **มนุษย์ที่ต่างกันอย่างน้อย 2 คน** ในห่วงโซ่ (ผู้ขอที่เป็นคน + ผู้อนุมัติ หรือผู้อนุมัติสองคน); ถ้าผู้ขอเป็นระบบ/LLM/ข้อความแชทที่ไม่มีผู้กดยืนยันส่งคำขอ (นิยาม `requester_kind` ด้านล่าง) → ผู้อนุมัติ 2 คน = it_admin + **เจ้าของ/ผู้บริหาร** (บทบาท `owner` = ผู้ตั้งระบบ (wizard §5.14 ที่ผูกด้วย bootstrap token) + ผู้อนุมัติ R3 ผ่านหน้า UI/PWA บนมือถือ; **ไม่ทำงานปฏิบัติการประจำวันของ IT** (ไม่สั่ง runbook/ไม่จัดการอุปกรณ์)); ไม่มีเจ้าของตอบ = ไม่ทำ (fail closed)
  - ผู้ขออนุมัติคำขอของตัวเองได้เฉพาะ R1/R2; R3 ห้ามเด็ดขาด; บัญชีผู้ดูแลที่ถูกเจาะจึงทำ R3 ไม่ได้เพียงลำพัง **ถ้า owner เป็นคนละคนจริง (ระบบตรวจได้แค่ "คนละบัญชี/`sub`" ไม่ใช่ "คนละคน" — ผู้ที่ถือ bootstrap token ถือเป็น owner จึงต้องกำหนดเป็นข้อกำหนดกระบวนการให้บริษัท: owner ต้องเป็นเจ้าของ/ผู้บริหารที่ไม่ใช่ IT; ถ้า it_admin ถือทั้งสองบัญชี R3 จะผ่านได้โดยคนเดียว — บันทึกเป็นข้อจำกัด)** และ R2 ทุกครั้งเจ้าของเห็น
  - **ข้อยกเว้น bootstrap (ผู้ใช้ตัดสิน 2026-11-26):** ตอนระบบใหม่ยังไม่มี it_admin `owner` สร้าง it_admin คนแรกได้ครั้งเดียวในหน้าจัดการผู้ใช้ (T-42 แกน; wizard T-20..T-24 เป็นโบนัส) โดยไม่ต้องมี it_admin อนุมัติร่วม — บันทึก audit เต็ม + ปิดข้อยกเว้นอัตโนมัติเมื่อมี it_admin สถานะ `active` (หลังจากนั้นการเพิ่ม/เปลี่ยนบทบาท it_admin เป็น R3 ปกติ); เปิดข้อยกเว้นอีกได้เฉพาะ owner recovery (§5.25 ซ)
  - **owner อยู่นอก LAN / อนุมัติผ่าน tunnel (แก้รอบ 5b, A-71):** owner/it_admin เข้าถึงหน้าอนุมัติผ่านช่องทาง HTTPS D21 (TryCloudflare, §5.30) ได้ — ไม่เปิดพอร์ตขาเข้าที่เราเตอร์ (tunnel เชื่อมออกอย่างเดียว) จึงไม่ขัดหลัก "ไม่เปิดพอร์ตสู่อินเทอร์เน็ต". **กติกาการอนุมัติจากโซน tunnel (untrusted) — ผู้ใช้ยืนยันแล้ว 2026-11-26 (A-71):** **เฉพาะบทบาท `owner`/`it_admin` เท่านั้นที่เข้าถึง tunnel ได้** (บทบาทอื่น/พนักงานทั่วไปเข้า tunnel ไม่ได้ — แจ้งผ่าน QR ใน LAN เท่านั้น, PLAN §7 ข้อ 11); การกดอนุมัติ R2/R3 จากคำขอที่มาทาง tunnel ต้องมี **step-up** (ล็อกอิน Google ใหม่ ≤5 นาที, §5.25 ก R2) — `owner`/`it_admin` ที่ไม่มี step-up → คำขอ **ค้าง (pending) ไม่อนุมัติ**; คำขอทาง tunnel ถูก marker เป็น untrusted/remote เสมอ (ไม่ใช่ localhost ที่ไว้ใจ, §5.30). ถ้า owner เข้าไม่ได้เลย R3 ค้าง (fail closed). **เฟสแรก (ค่าเริ่มต้น รอผู้ใช้ยืนยัน, A-90/FX-45):** การอนุมัติทำที่ **คอนโซลเครื่องเซิร์ฟเวอร์ (`localhost`)** ก่อน (ที่นั่น Google login/cookie `Secure` ทำงานโดยไม่ต้อง HTTPS); การอนุมัติผ่านมือถือ/tunnel เปิดภายหลังตามกติกานี้ — ดู §5.30 "เฟสแรกของการอนุมัติ" และ PLAN §7 ข้อ 9/11. **ก่อนรอบ 5b เคยเขียนว่า "owner นอก LAN: R3 ค้าง … ไม่เปิดพอร์ต" — แทนที่ด้วยข้อนี้**
  - ตาราง `fm_approval` เก็บ `risk`, `requester_kind` (human|human-anon|system; `human-anon` = จุดแจ้ง QR §5.30 ไม่นับเป็นมนุษย์ผู้ขอสำหรับ R3), `approvers[]`; executor ตรวจจำนวน/ความต่างของมนุษย์ตาม `risk` อีกชั้น (ไม่เชื่อ control plane อย่างเดียว)
  - **ตารางเทียบระดับ (AUDIT A-32):** L0/L1/L2 ของ runbook (§5.7) และ tier A–D ของ card/ตัวเชื่อม (§5.16/§5.22/§5.24) ให้แมปเป็น R ที่ **ระดับสูงกว่าของสองระบบ**: L0 หรือ tier A → R1; L1 หรือ tier B → R2; L2, tier C/D, ทุกการกระทำต่อบัญชี/นโยบาย/ส่งออกนอกองค์กร → R3; Access Gate (§5.15) ของ sensitive action จากโซน untrusted → R2 อย่างน้อย; ขอสิทธิ์ชั่วคราว (§5.17) → R2 อย่างน้อย; ตารางนี้เป็นสัญญากลาง T-61 ต้องมี test ว่า action ที่ไม่ระบุระดับถูกปฏิเสธ (fail closed) **ยกเว้น "ชั้นอัตโนมัติ" (AUDIT A-49):** runbook L0 และ L1 ที่นโยบายไซต์อนุญาตให้รันเอง ไม่ต้องขออนุมัติรายครั้ง และการเปิด ticket/บันทึกเหตุโดยระบบหรือจุด QR (ข้อมูลล้วน ไม่ใช่การกระทำต่อระบบ) ไม่ใช่ action ที่ต้องอนุมัติ; ตาราง R แมปว่า "ถ้า action นั้นต้องขออนุมัติ ต้องใช้ผู้อนุมัติระดับไหน"; **ผู้ตั้งนโยบายไซต์ที่อนุญาตรันอัตโนมัติเป็น R3**
  - **Change management ของ `it_infra` (S26) = อนาคต ยังไม่สร้างในรอบนี้ (ผู้ใช้ตัดสิน 2026-11-26 — แทนข้อเสนอ A-79):** `it_infra` ในเดโม/แกน **เป็นแผนกอ่านอย่างเดียว** (เสนอการเปลี่ยนได้ แต่ไม่มี executor เขียนเครือข่าย T-84 เลื่อนเป็นอนาคต). **แมประดับ R ที่เสนอไว้ (ใช้เมื่อสร้างจริงในอนาคตเท่านั้น):** restart service ที่ไม่ใช่เครื่องผลิต = R2; ปิด/เปิดพอร์ต = R2; เปลี่ยน config/firmware = R3; นอก change window = ปฏิเสธเสมอ (ผลลัพธ์เดียว); OT = ปฏิเสธเสมอ; dry-run + rollback + target authz + `action-executor` ชนิด `netops` (อนาคต) — **ทั้งหมดนี้ยังไม่ freeze และไม่อยู่ในการกระทำที่ระบบทำจริงตอนนี้**
  - **นิยาม `requester_kind`:** `human` = ผู้ใช้ที่ล็อกอิน (`fm_user` active) เป็นผู้กดขอเอง; `human-anon` = จุดแจ้ง QR (§5.30) ไม่นับเป็นมนุษย์ผู้ขอสำหรับ R3; `system` = LLM/ตัวตั้งเวลา/กฎ/ข้อความแชทที่ไม่มีผู้กดยืนยันขอ — คำขอที่เกิดจากข้อความแชทของ dept_member ที่ล็อกอิน ต้องมีผู้ใช้กดยืนยัน "ส่งคำขอ" บน UI จึงนับเป็น `human`
  - ความเสี่ยงที่เหลือ: คนเดียวเป็นจุดล้มเหลวเดียวของ R1/R2 (ลาป่วย/ลาออก/บัญชีถูกเจาะ) → ใช้ owner recovery (§5.25 ซ) และสรุปให้เจ้าของ; ต้องมีคู่มือส่งมอบ/ผู้สำรอง (ยังไม่มี task — ให้ผู้ใช้ตัดสินว่าจะเพิ่มไหม)

**(ข) การอนุญาตต่อเป้าหมาย `authorize(requester, action_type, target)` (SEC-2):** ตารางต่อ action: `scope ∈ {self, dept, any}`, ชนิดเป้าหมาย, ผู้ที่เห็น/สั่งได้; **default deny**; ตรวจ **ตอนสร้างคำขอ และตรวจซ้ำตอน executor ทำจริง** (TOCTOU: เป้าหมายอาจเปลี่ยนแผนก/บทบาทระหว่างรอ); เป้าหมายที่ระบุจากข้อความอิสระต้องถูก resolve เป็น id ที่ระบบรู้จักก่อน (ไม่รับชื่อที่กำกวมเป็นเป้าหมายเงียบๆ)

**(ค) ช่องทางและตัวทำ (executor) (SEC-3):**
- control plane → executor ผ่าน **Unix domain socket/ช่องในเครื่อง** สิทธิ์ไฟล์จำกัด; executor **ไม่เปิดพอร์ตรับจากเครือข่าย**
- คำขอ: `{approval_id, action_type, args, args_hash, nonce, expires, mac}`; `mac` เซ็นด้วยกุญแจที่เฉพาะ control-plane user (`fm-core`) กับ `action-executor` ชนิดนั้นอ่านได้; executor ตรวจ mac, nonce ไม่ซ้ำ, ไม่หมดอายุ, **อ่าน `fm_approval` แบบอ่านอย่างเดียวเพื่อยืนยัน hash/ไม่ถูกใช้** ก่อนทำ
- **แยก credential ตามชนิดเป็นคนละ `action-executor`/OS user (4 ชนิดที่สร้างจริง):** `accounts` (Google admin, `fm-exec-accounts`), `workspace` (Sheets/Calendar เขียน, `fm-exec-workspace`), `notify` (ส่งแจ้งเตือน, `fm-exec-notify`), `probe` (อ่านอย่างเดียว เช่น SNMP/osquery ที่ต้องมี credential, `fm-exec-probe`) — ตัวหนึ่งถูกเจาะไม่ได้ credential ของอีกตัว; **`probe` เป็นอ่านอย่างเดียวเสมอ ห้ามถือ credential เขียน**
- **`netops` = ตัวเลือกอนาคต ยังไม่ freeze/ไม่สร้างในรอบนี้ (ผู้ใช้ตัดสิน 2026-11-26, แทนข้อเสนอ A-69):** การเขียนอุปกรณ์เครือข่าย (restart service/ปิด-เปิดพอร์ต/เปลี่ยน config ของ `it_infra`) **ถูกเลื่อนเป็นอนาคต — ไม่สร้างในเดโม/แกน**; `it_infra` ในรอบนี้ **เป็นแผนกอ่านอย่างเดียว** (เสนอได้ ไม่ทำเอง); ถ้าในอนาคตจะทำจริง ต้องเพิ่ม executor ชนิด `netops` (OS user/role/ที่เก็บ credential/ระดับ R แยก) ผ่าน architect รอบใหม่ — จึง **ไม่มีการกระทำเขียนเครือข่ายใน `probe` และไม่มี credential เขียนในระบบตอนนี้**
- **โหมด `probe-read` (เพิ่มรอบ 5b, A-70; ไล่สัญญาช่อง A-89/FX-44):** การอ่านต่อเนื่องเป็นรอบ (S27/T-93 poll SNMP/เราเตอร์/DHCP; §5.32) ใช้ `action-executor` ชนิด `probe` ในโหมด `probe-read` = **คำสั่งอ่านจากทะเบียนตายตัว (registry อ่านอย่างเดียว) + scope allowlist (เป้าหมาย/OID/ตารางที่อนุญาต) + rate limit + audit ทุกครั้ง + ไม่ต้องมี `approval_id`** (ยกเว้นข้อกำหนด "ทุกคำขอ executor ต้องมี `approval_id`" สำหรับการอ่านตามทะเบียนนี้เท่านั้น ไม่ครอบการกระทำเขียน)
  - **ยังเซ็นและตรวจทุกครั้ง (A-89):** คำขอ `probe-read` ยังต้องมี `mac` (เซ็นด้วยกุญแจ `fm-core`↔`fm-exec-probe`) + `nonce` ไม่ซ้ำ + `expires` เหมือนคำขอ executor อื่น — ตัด `approval_id` อย่างเดียว ไม่ได้ตัดการเซ็น/anti-replay
  - **การแก้ทะเบียนคำสั่งอ่าน/`scan_allowlist.yaml` = R3** (it_admin + owner, §5.25 ก) — เพิ่ม/ลบ OID/เป้าหมายที่อ่านได้ต้องอนุมัติ ไม่ใช่แก้ไฟล์เงียบๆ
  - **ARP/MAC ในเครื่อง (local) ไม่ต้องใช้ credential** จึงไม่ผ่าน `probe-read`/executor (อ่านจาก OS/`/ingest/events`); เฉพาะแหล่งที่ต้อง credential (SNMP/เราเตอร์) ไปทาง `probe-read`
  - path ของ allowlist = `floormon/devices/scan_allowlist.yaml` (ตรงกับ T-90 scope และ SECURITY §4 — A-89); T-63 acceptance ต้องครอบโหมดนี้ (อ่านนอก scope allowlist ถูกปฏิเสธ; ไม่มีคำสั่งเขียนในทะเบียน); SEC-3 (SECURITY §8b) บันทึกข้อยกเว้น `approval_id` นี้
- **การจัดเตรียม (provision) แผนก/role/OS user ไม่ทำโดย runtime (A-69):** การเพิ่ม/ลบแผนก (T-81) ที่ต้องสร้าง/ลบ OS user `fm-dept-<id>` (useradd), role DB (CREATEROLE), โฟลเดอร์ `rag/<dept>/` **ทำโดยสคริปต์ ops ที่คน (ผู้ดูแลเครื่อง) รันด้วย sudo หลังได้รับอนุมัติ R3** — ไม่ใช่ control plane/executor สั่งเอง (sudoers allowlist ของ `fm-core` มีแค่ `fm-lane-*` และ role แอปห้ามเป็น superuser §5.26); runtime แค่สร้างคำขอ R3 + ไฟล์คำสั่งที่สคริปต์ ops จะรัน และตรวจผลหลังรัน. เครื่องมือ provision นี้เป็นของ T-74 (`scripts/ops/users/**`)
- ตัว executor เล็ก: ไม่ import ไลบรารี LLM/parser/เว็บเฟรมเวิร์ก; ผลการกระทำทุกครั้งลง audit (§5.7)

**(ค2) ความหมายการทำซ้ำของ action (AUDIT A-7):** สถานะคำขอ `approved → executing → done | failed | unknown`; ตาราง `fm_approval_result` (INSERT-only; executor มีสิทธิ์เขียน) บันทึกการเปลี่ยนสถานะโดยใช้ `approval_id` เป็น idempotency key
- executor **ตรวจ `fm_approval_result` ก่อนทำทุกครั้ง:** มี `done` แล้ว → ส่งผลเดิมกลับ ไม่ทำซ้ำ; มี `executing` ค้างเกินเวลา → สถานะ `unknown` → **ไม่สั่งซ้ำอัตโนมัติสำหรับ action ที่ไม่ idempotent** (เช่น รีเซ็ตรหัสผ่าน) ให้คนตรวจ; action ที่ idempotent โดยธรรมชาติ (เช่น ระงับบัญชีที่ระงับอยู่แล้ว) retry ได้
- ทะเบียน action ระบุ `idempotent: true|false`; state machine ที่ resume (§5.20) **อ่านผลใน `fm_approval_result` ก่อนสั่งใหม่เสมอ**; semantics = "อย่างมากหนึ่งครั้งโดยไม่ได้ตรวจ, มากกว่าหนึ่งครั้งเฉพาะที่ idempotent"

**(ง) worker อ่านไฟล์ไม่น่าเชื่อถือ (SEC-4):** `parse_worker` คนละ OS user สิทธิ์ต่ำ, ไม่มีเครือข่าย, ไม่เห็น credential/ฐานข้อมูลหลัก, `rlimit` (CPU/หน่วยความจำ/ขนาดไฟล์/จำนวนโปรเซส), timeout, ไดเรกทอรีชั่วคราวส่วนตัว, อินพุตเป็นสำเนา, เอาต์พุตเป็น **JSON ที่ validate ตาม schema** เท่านั้น (ไม่ส่งออบเจ็กต์/ไฟล์กลับ); ล้ม/เกินงบ = ฆ่าและปฏิเสธไฟล์; ข้อจำกัดแพลตฟอร์ม (เช่น Windows ไม่มี rlimit/namespace แบบ Linux) ต้องระบุว่าโหมดทดสอบบนเครื่องพัฒนาอ่อนกว่าโหมดใช้งานจริง และไม่ใช้บนเครื่องนั้นกับไฟล์จริงของบริษัท

**(จ) ข้อมูลไป LLM ภายนอก (SEC-5):** ทุก purpose นิยาม `llm_view` = ฟิลด์มีโครงสร้างที่โค้ดเลือกจากเคส; ข้อความอิสระเข้า prompt ได้เมื่อ `llm_policy` อนุญาต **และหลัง redaction**; ชุด canary (ชื่อ/เลขบัตร/รหัสผ่าน/อีเมลปลอม) วัดอัตราที่หลุด — รายงานผลจริง ไม่อ้างว่าครบ; บันทึก egress ว่าส่งฟิลด์ไหน

**(ฉ) การจำกัดอัตราและ degrade (SEC-6):** rate limit ต่อผู้ใช้/IP/แผนก ที่ชั้นรับข้อความ (ก่อนถึง LLM) + circuit breaker รวมต่อ provider; เมื่อ provider ไม่ว่าง/โควตาหมด → degrade (rule/alert/playbook ที่ไม่ใช้ LLM ทำงานต่อ) และแจ้ง IT; ทดสอบด้วยการจำลองโควตาหมด

**(ช) การตรึง audit ภายนอก (SEC-7):** ทุก N นาทีส่ง `head_hash` + เลขลำดับไปปลายทางที่ผู้ใช้เลือก (เครื่องอื่น/ไฟล์ append-only/บริการภายนอก) ซึ่งสิทธิ์ของ process หลักเขียนต่อท้ายได้แต่แก้ย้อนไม่ได้; job ตรวจเทียบ head ภายในกับปลายทาง; ไม่ตรง/ขาดช่วง = `security_event` ระดับสูงไป `#it-ops`/Email

**(ซ) การกู้เจ้าของ (SEC-8):** owner สำรอง ≥ 1 คน (แนะนำ), รหัสกู้คืนสร้างครั้งเดียวตอน bootstrap เก็บ offline (ระบบไม่เก็บข้อความรหัสเอง เก็บเฉพาะ hash), ขั้นตอนกู้บันทึกใน runbook และซ้อมก่อน demo; ระบบแจ้งเตือนเมื่อ owner เหลือคนเดียว

**(ฌ) Outbox ของการแจ้งเตือน/เหตุการณ์ (AUDIT A-8):** การแจ้งที่ต้องไม่หาย (alert, คำขออนุมัติ, แจ้งผล) เขียนลง `fm_outbox` ในทรานแซกชันเดียวกับการเปลี่ยนสถานะ แล้วตัวส่งอ่าน → ส่ง → mark sent พร้อม retry/backoff (ต้นแบบ: ตาราง `alerts.sent`/`mark_alert_sent` ของโค้ดเดิม); bus ในหน่วยความจำใช้เพื่อ push หน้าจอ (หายได้ — snapshot ตอนต่อใหม่ซ่อม); test: kill process หลังเขียนสถานะก่อนส่ง → รีสตาร์ทแล้ว alert ถูกส่ง (และไม่ส่งซ้ำเมื่อ mark sent แล้ว)

**(ญ) Backpressure (AUDIT A-9):** คิวใน bus/analyzer/WS **มีขอบเขต**; เหตุที่เกิดพร้อมกันรวมเป็น incident เดียวก่อนส่ง (ไม่ส่งต่อเครื่อง); client WS ที่ช้าเกินเกณฑ์ถูกตัดและต้องต่อใหม่รับ snapshot; เกินขอบเขต → ทิ้ง event ที่ทดแทนได้ด้วย snapshot (status) ไม่ทิ้ง event ที่ต้องไม่หาย (ผ่าน outbox); วัดใน T-67 (ล่ม 100 อุปกรณ์พร้อมกัน)

**(ฎ) ingest จาก collector ภายนอกเครื่อง/ภายนอก process (AUDIT A-10):** collector ที่ต้องรันที่อื่น (เช่น `eventlog` ฝั่ง Windows ที่ใช้ pywin32) ส่งเข้า `POST /ingest/events` ของ control plane — **เป็นขอบเขตความเชื่อถือใหม่:** กุญแจต่อ collector (HMAC ต่อคำขอ + nonce/เวลา) ทะเบียนใน config; allowlist ชนิด event ต่อ collector; validate ตาม schema; rate limit; ผูกอินเทอร์เฟซภายในเครื่อง (localhost) ไม่เปิด LAN; event มี `source=collector:<id>` และเข้า rule engine ตามปกติ; **กุญแจรั่ว = ปลอมเหตุ/alert ได้ แต่ไม่ทำให้เกิดการกระทำ เพราะการกระทำต้องผ่านอนุมัติ (§5.25 ก)**

**ข้อจำกัด:** ทั้งหมดเป็นสัญญาระดับออกแบบ ยังไม่ได้พิสูจน์ด้วยโค้ด; การแยก OS user/socket/rlimit ต้องทดสอบบนระบบเป้าหมาย (WSL/Linux) ก่อนอ้างว่าใช้ได้

### 5.26 ฐานข้อมูล PostgreSQL (D17, เพิ่ม 2026-11-25 ตามที่ผู้ใช้สั่งให้ใช้แทน SQLite)

**สภาพแวดล้อม (แก้ 2026-11-26 — ผู้ใช้เลือกทาง ค "container Docker ใหม่ของ CHENG"):** PostgreSQL รันเป็น **container ใหม่ชื่อ `cheng_pg`** (compose ไฟล์ `deploy/db/docker-compose.yml` ในรีโป) บน Docker Desktop ที่มีอยู่; **แยกจาก `xauusd_pg` (โปรเจกต์ xauusd) และ Windows service `postgresql-x64-15` โดยสิ้นเชิง — ไม่แตะทั้งสองตัว.** ข้อกำหนดของ compose: image ปักเวอร์ชัน (ระบุ major + digest ตอน T-65), **ผูกพอร์ตที่ `127.0.0.1:<พอร์ตที่ว่าง>` เท่านั้น (ห้าม `0.0.0.0` — `xauusd_pg` ที่รันอยู่เปิด `0.0.0.0:5433` เป็นตัวอย่างที่ห้ามทำตาม; ตรวจพอร์ตที่ว่างตอนทำ ไม่ใช้ 5432/5433)**, volume ชื่อเฉพาะ, รหัสผ่านผ่าน `POSTGRES_PASSWORD_FILE` (ไฟล์สิทธิ์ 0600 สร้างด้วยสคริปต์ที่ไม่ echo ค่า — ไม่ใส่ในตัวแปรสภาพแวดล้อม/compose/log), `pg_hba.conf` ที่เมานต์เอง (`scram-sha-256` เท่านั้น ไม่มี `trust` ไม่มี `0.0.0.0/0`), ไม่ใช้ `privileged`, จำกัด `mem_limit` และตั้ง `shared_buffers` เล็ก, healthcheck, restart policy. ข้อเท็จจริงที่ยังไม่รู้ (ตรวจที่ T-65): Docker Desktop ปล่อยพอร์ตให้ WSL เรียก `127.0.0.1` ได้ในโหมดเครือข่ายที่เลือกหรือไม่, `pg_trgm` มีใน image หรือไม่ (ปกติอยู่ใน contrib — ยังไม่ได้ตรวจ), RAM จริงของ container, เงื่อนไข license ของ Docker Desktop (ผลค้นอยู่ใน GAPS §2c: บริษัทต้องยืนยันรายได้/บริษัทแม่เอง; ติดตั้งจริงบน Linux ใช้ Docker Engine). **ถ้า Docker Desktop หยุด ฐานล่ม → control plane ต้อง fail closed (ไม่รับ/ไม่ทำการกระทำเสี่ยง) และแจ้ง IT; มี heartbeat ตรวจ.** ข้อมูลอยู่ใน volume ของ Docker (ไม่ใช่ `/mnt/d`) สำรองด้วย `pg_dump` ผ่าน `docker exec` ไปโฟลเดอร์ฝั่ง Windows/เครื่องอื่นนอก volume และซ้อมกู้. PostgreSQL เป็นโอเพนซอร์ส (ไม่มีค่า license); Docker Desktop มีเงื่อนไข license — ดู GAPS §2c

**Role และการยืนยันตัวตน (เข้ากับ OS user แยกต่อ lane — D15):**
- **ยืนยันตัวตนด้วย `scram-sha-256` ผ่าน TCP `127.0.0.1` เท่านั้น (ทาง ค ใช้ peer auth ไม่ได้ เพราะฐานอยู่ใน container ส่วน OS user แยกอยู่ใน WSL — แลกกับการเสียชั้น "OS user → DB role อัตโนมัติ" ที่ออกแบบไว้เดิม, AUDIT A-29):** รหัสผ่านต่อ role เก็บเป็นไฟล์สิทธิ์ 0600 ที่เจ้าของเป็น OS user ของ role นั้นใน WSL (ไม่อยู่ใน config/env/log/prompt); รหัสผ่าน superuser ของ container ใช้ตอนตั้งค่า/migrate เท่านั้น (`fm_migrator` แยก) ไม่ใช้ตอนรัน; `pg_hba` เปิดเฉพาะ `database=cheng` + role ของ CHENG + ที่อยู่ที่จำเป็น; ไม่มี `trust`. **ผลเสียที่ต้องรู้:** ใครที่ต่อพอร์ตได้และรู้รหัสผ่านของ role ใด ก็เป็น role นั้นได้ไม่ว่า OS user ไหน — การแยก `fm-claude`/`fm-dept-<id>` จากฐานข้อมูลจึงพึ่งความลับของไฟล์รหัสผ่าน (สิทธิ์ไฟล์ใน WSL) ไม่ใช่การจับคู่โดยระบบ; cli-lane ต้องไม่มีรหัสผ่านของ role ใดเลย (test ใน T-05/T-74/T-75). ถ้าติดตั้งจริงบน Linux ที่ใช้ PostgreSQL ติดตั้งตรงได้ peer auth กลับมาได้ (ทางเลือก ก)
- `fm_control` (control plane: อ่าน/เขียนตารางงาน), `fm_exec_<type>` ของ `action-executor` (`<type>` = accounts|workspace|notify|probe; `netops` เป็นตัวเลือกอนาคต ยังไม่สร้าง — §5.25 ค; `SELECT` บน `fm_approval` + `INSERT` บน `fm_approval_result` และ audit เท่านั้น), `fm_audit_writer` (`INSERT` อย่างเดียวบนตาราง audit; **`REVOKE UPDATE, DELETE, TRUNCATE` + trigger กันแก้** ), `fm_analyst_ro` (`SELECT` บน view เช่น `fm_case_summary` เท่านั้น — ตรงกับ §5.16), `fm_migrator` (ใช้ตอน migrate เท่านั้น ไม่ใช้ตอนรัน), `fm_dept_<id>` (worker แผนกระดับ 2: เห็นเฉพาะแถว/RAG ของแผนกตัวเอง); **ห้ามใช้ superuser ในแอป**
- ผู้มีสิทธิ์ superuser ของ DB ยังแก้ได้ → การตรึง head hash ภายนอก (SEC-7) ยังจำเป็น ไม่ถูกแทนที่

**แหล่ง audit เดียว (AUDIT A-13):** ตาราง `fm_audit` (INSERT-only, hash chain ในแถว) เป็นหลักฐานหลัก + ตรึง `head_hash` ออกนอกเครื่อง (SEC-7); ไฟล์ log ของแอปเป็นข้อมูลวินิจฉัย **ไม่ใช่หลักฐาน** และห้ามมี secret

**แผนกแยกกัน (ชั้นเสริม; แก้ตาม AUDIT A-48):** เปิด **row-level security** บน `fm_case`, `fm_ticket`, `fm_problem`, `fm_skill` — policy ของ role `fm_dept_<id>` ผูกกับ **`current_user` (ตัว role)** ไม่ใช่ค่าตั้งของ session เพราะ worker ระดับ 2 ต่อ DB เองและตั้งค่า custom GUC เองได้ (`SET fm.dept=…` ปลอมแผนกได้); ค่า `fm.dept` ที่ control plane ตั้งต่อ session ใช้เฉพาะ role `fm_control` (ระดับ 1) และถือเป็นแค่ความสะดวก ไม่ใช่ขอบเขตความปลอดภัย; **test บังคับ:** ต่อด้วย `fm_dept_A` แล้ว `SET fm.dept='B'` ต้องไม่เห็นแถวแผนก B; RLS เป็นชั้นป้องกันเสริม — RAG ของแผนกยังแยกกายภาพตาม D11

**อนุมัติแบบอะตอมมิก (SEC-1):** `UPDATE fm_approval SET used_ts = now() WHERE approval_id = $1 AND used_ts IS NULL AND expires > now() AND args_hash = $2 RETURNING …` — ถ้าไม่คืนแถว = ปฏิเสธ (กันใช้ซ้ำ/race ที่ระดับ DB)

**ตารางและเจ้าของ migration (AUDIT A-23):** ตารางหลักที่สถาปัตยกรรมกำหนด: `fm_run`, `fm_run_step` (§5.20), `fm_approval`, `fm_approval_result` (§5.25), `fm_outbox` (§5.25 ฌ), `fm_user`, `fm_session` (§5.21), `fm_audit` (§5.26), `fm_report` (§5.30), `fm_dept_msg` (§5.11, T-70), `fm_lease` (§5.12 ข้อ 7: `resource`, `holder`, `expires_ts`, `heartbeat_ts`; อัปเดตแบบ compare-and-set), **`fm_device`/`fm_device_event` (§5.32, T-89), `fm_device_location` (§5.32, T-92)** + ตารางข้อมูลของแต่ละฟีเจอร์. **กติกา:** task ใดที่สร้างตารางต้องได้สิทธิ์เขียน `floormon/store/migrations/**` (ไฟล์ใหม่เท่านั้น ห้ามแก้ไฟล์เก่า; ชื่อ `YYYYMMDDHHMM_<task>_<ชื่อ>.sql` ตัวรันเรียงตามชื่อ ปฏิเสธชื่อซ้ำและ checksum ที่เปลี่ยน — กันเลขชนเมื่อหลาย task ขนาน, AUDIT A-57) ระบุใน whitelist ของ task นั้น; schema ฐานและตารางข้ามฟีเจอร์ (`fm_lease`, `fm_audit`) อยู่ที่ T-02 (T-65 มีแค่ role/grant/template)

**โค้ด:** psycopg 3 (async) + connection pool; ทุก query parameterized; ไม่ใช้ ORM; migration เป็นไฟล์ SQL ชื่อแบบ timestamp ตามกฎใน §5.26 + ตารางบันทึก checksum (ตัดสินที่ T-02 ว่าใช้ตัวรันเองหรือ Alembic); เวลาเป็น `timestamptz` UTC; ตารางประวัติโตเร็ว (`fm_status_history`, events) แบ่ง partition รายเดือน + job retention

**ค้นข้อความภาษาไทย:** `to_tsvector` ในตัวไม่ตัดคำไทย → ตัวเลือก: `pg_trgm` (คล้ายคลึง), หรือตัดคำฝั่งแอปแล้วเก็บ token (ต้องเพิ่ม dependency เช่น PyThaiNLP) — **ต้องวัดกับข้อความไทยจริงก่อนเลือก**; การจับคู่ปัญหาซ้ำหลักใช้ fingerprint จากฟิลด์มีโครงสร้าง (§5.22) ซึ่งไม่ขึ้นกับการค้นข้อความ

**สำรอง/กู้:** `pg_dump` ตามเวลาไปปลายทาง **นอก VM ของ WSL** (โฟลเดอร์ฝั่ง Windows/เครื่องอื่น) เพราะดิสก์ของ VM (WSL/Docker Desktop) หายได้; ซ้อมกู้เป็นส่วนของ T-64/T-65; ไม่อ้างว่าสำรองได้จนกว่าซ้อมกู้สำเร็จ

**การทดสอบ:** pytest fixture สร้างฐานชั่วคราวจาก template ต่อรอบ (DSN จาก `FM_TEST_DSN`); เทสต์เดิม 37 ไฟล์ของ SQLite ไม่กระทบ; ต้องมี PostgreSQL รันอยู่ตอนทดสอบ

**ของเดิม (`storage/db.py`, SQLite):** ไม่แตะ — โหมด CLI เดิมใช้ต่อได้; ส่วน CHENG ไปทางเดียวกัน Probe → `fm_status`/`fm_status_history` ใน PostgreSQL; **ยังไม่ได้อ่าน `engine/` และ `collectors/` เดิม** จึงยังไม่ตัดสินว่าจะย้ายหรือเชื่อมสะพานกับตาราง `nodes/events/alerts` เดิม (ตัดสินที่ T-02 หลังอ่านโค้ด)

**ข้อสมมติ/ความเสี่ยง:** RAM ที่ WSL เห็น ~3.7 GB (เห็นจากคำสั่งตรวจในเซสชัน 2026-11-26; บันทึกแล้วที่ `docs/MEASUREMENTS.md` M-2..M-4; ตัวเลขนี้เป็นของเครื่องผู้พัฒนา ไม่ใช่เครื่องบริษัท) — PostgreSQL ขนาดเล็กน่าจะพอ ต้องตั้งค่าหน่วยความจำอย่างระมัดระวังและวัดจริง (ยังไม่ทดสอบ); **ข้อกำหนด (AUDIT A-11; แก้เจ้าของไฟล์รอบ 5b A-62):** การตั้ง `.wslconfig` (`networkingMode` + memory/swap) และการรีสตาร์ท WSL **เป็นของ T-79 ครั้งเดียว (เจ้าของไฟล์คนเดียว)**; T-65/T-67 เพียง **บันทึกงบหน่วยความจำต่อส่วน** (PostgreSQL, control plane, CLI, Ollama ถ้ามี, เบราว์เซอร์ฝั่ง Windows) ก่อนสรุปผลวัดความเร็ว (ไม่แก้ `.wslconfig` เอง); ไม่รัน Ollama ขนาดใหญ่บนเครื่องนี้โดยไม่วัดก่อน; บริการ DB ล่ม = ทั้งระบบหยุด → ต้องมี health/beacon และ degrade ที่ชัด; ความซับซ้อนในการติดตั้งสูงกว่า SQLite สำหรับลูกค้าเล็ก

### 5.27 ผลอ่านโค้ดเดิมของ ai-agent-cli: จุดต่อยอดและข้อขัดแย้ง (เพิ่ม 2026-11-25)

อ่านแล้ว: `engine/rules.py`, `collectors/ping.py` + หัว `eventlog.py`, `alert/dispatch.py`, `ai/skills.py`, `ai/auth.py`, `ai/router.py`, `ai/hooks.py`, `ai/shell_tools.py`, `ai/specialists.py`, `webtools/server.py`, `config.py`, ฟังก์ชัน/ตารางของ `storage/db.py`, ฟังก์ชันและตารางราคาใน `ai/brain.py` (**ยังไม่ได้อ่านลอจิกภายใน `brain.py` 810 บรรทัด, `cheng.py`/TUI, `parallel`, `verify`, `pydantic_agent`, `code_tools`, `web_tools`, `eval/`**)

**ใช้ต่อ/เลียนแบบ:**
| ของเดิม | ใช้ใน CHENG อย่างไร |
|---|---|
| `engine/rules.py` — `decide_*` เป็น pure function + ตาราง dispatch ตาม `kind` | เพิ่ม handler สำหรับ `kind` ใหม่ (loop/flapping/bandwidth ฯลฯ) ตามแพตเทิร์นเดิม; callback `on_alert`/`on_ai` |
| `collectors/eventlog.py` — `EventSource` Protocol + `SimulatedEventSource` | ต้นแบบของ `Probe`/`SimProbe`; **collector eventlog ใช้ pywin32 → รันฝั่ง Windows** ส่งเข้า control plane |
| `collectors/ping.py` — `ping_host()` ไม่แตะ DB, มีสาขา Linux | `RealProbe` ห่อ `ping_host`; ไม่ใช้ `check_node` (เขียน DB ตรง) |
| `ai/specialists.py` — `Supervisor` ถือ `Brain` ต่อ specialist พร้อม tool ย่อย + keyword routing ไม่ใช้ LLM | ต้นแบบ agent ต่อแผนก (persona + ชุด tool ย่อย); ต้องเพิ่มการแยกข้อมูล/RAG ต่อแผนก |
| `ai/hooks.py` — pre/post hook deny/modify | จุดตรวจก่อนเรียก tool; แต่ denylist แบบ regex อ่อน → ของเราใช้ allowlist + typed action (§5.25) ครอบอีกชั้น |
| `ai/skills.py` — progressive loading, `find_skill` | คลัง skill (§5.22) ต้องเข้ากับ loader นี้หรือขยายมัน (T-50) |
| `webtools/server.py` — FastAPI read-only | ต้นแบบ endpoint; ไม่มี auth ในตัว (พึ่งผูก 127.0.0.1) |
| `ai/brain.py` — ตารางราคา/`usage_summary`, `structured()` | ฐาน `fm_llm_usage`; ต้นแบบ structured output |

**ข้อขัดแย้งกับแผน (ตัดสินใน task ที่ระบุ):**
1. **LLM:** `Brain` มีแค่ Ollama + OpenAI-compatible (`api:*`, ค่าเริ่มต้น OpenRouter); ไม่มี Anthropic ตรง/`claude_cli` → T-05; `api:*` ต้องถูกบล็อกเมื่อ `data_class: confidential` (§5.23); `ModelRouter` ซ้อนกับ `by_purpose` → `ProviderRouter` ตัดสินนโยบายก่อน แล้ว `ModelRouter` เลือกภายในชุดที่ allow (ข้อเสนอ)
2. **ฐานข้อมูล:** `RuleEngine`/collector ผูกกับ `Database` (SQLite, sync) → `Store` protocol (T-02, §5.26)
3. **แจ้งเตือน:** LINE Notify ปิดแล้ว, Teams O365 Connector กำลังเลิก, SMTP ไม่มี TLS/ล็อกอิน → T-66
4. **auth:** `ai/auth.py` = รหัสผ่าน PBKDF2 + บทบาท `admin`/`user` (รหัสผ่านขั้นต่ำ 6 ตัว) สำหรับ CLI — ไม่ใช้ต่อกับ Google login/`fm_user`; ไม่แก้ของเดิม
5. **tool อันตรายในโค้ดเดิม:** `run_command` (ยืนยันโดยคนเท่านั้น, โค้ดเขียนเองว่าไม่ควรใช้ในผลิตภัณฑ์ที่ไม่มีคนเฝ้า), เครื่องมือเขียนไฟล์/Excel — **agent แผนกห้ามได้รับ** (บังคับด้วย allowlist tool ต่อ agent + test)
6. **working tree:** มีไฟล์ที่ผู้ใช้แก้ยังไม่ commit — ห้ามแตะ (T-00)

### 5.28 เป้า "โค้ดสั้นและเร็ว" ของ stack (เพิ่ม 2026-11-25 ตามที่ผู้ใช้ต้องการ)

ตีความ: **สั้น** = โค้ดน้อย อ่านง่าย dependency น้อย; **เร็ว** = ตอบสนองเร็วและเบา — ตามกฎ `~/.claude/CLAUDE.md`: ไม่ optimize ก่อนวัด ดังนั้น "เร็ว" = ออกแบบไม่ให้ช้าโดยโครงสร้าง + มีผลวัดรองรับ (ตัวเลขทุกตัวด้านล่างเป็น **เป้า** จนกว่า T-67 มีผลวัด)

**สั้น**
1. ใช้ของเดิม/stdlib ก่อน (§5.27); ไม่มี ORM, ไม่มี agent framework (ตัด LangChain ไปแล้ว), ไม่มี frontend build/เฟรมเวิร์ก, ไม่มี message broker/Redis (คิวใน process ด้วย asyncio)
2. **งบ dependency ใหม่ ≲ 5 ตัวในแกนเดโม** (ข้อเสนอ): `psycopg[binary,pool]`, `pyyaml`, `google-auth` (ตรวจ ID token); ที่เหลือเป็น optional extras ติดตั้งเมื่อใช้ฟีเจอร์นั้น (เช่น `ezdxf`, ตัวตัดคำไทย, osquery)
3. หนึ่งปัญหา หนึ่งวิธี: config ทั้งหมด YAML/JSON เดียวกัน, ข้อความ WS เป็น JSON ตาม protocol v1 แบบเดียว, interface แบบเดียวกัน (Probe/Store/Connector/Provider ใช้ pattern Sim+Real เหมือนกัน)
4. **สิ่งที่ทำให้โค้ดสั้นที่สุดคือไม่ทำ:** ฟีเจอร์นอกแกนเดโม (GAPS §2) ไม่เขียนโค้ดจนกว่าจำเป็น
5. ใช้กฎเดิมใน CLAUDE.md: ฟังก์ชัน ≲ 40 บรรทัด, ไม่มี dead code/abstraction "เผื่อไว้"; auditor flag ทุกที่ที่ละเมิด; รายงานขนาดโค้ดต่อโมดูล (`wc -l`) + จำนวน dependency ใน `docs/MEASUREMENTS.md` และตั้ง **งบบรรทัดต่อโมดูลหลัง T-01..T-05 เสร็จ จากของจริง** (ไม่เดาตัวเลขตอนนี้)

**เร็ว (จุดที่ต้องไม่ช้าโดยโครงสร้าง)**
1. **เส้นทางสถานะ → หน้าจอ ไม่แตะ LLM/ดิสก์แบบรอ/query หนัก:** probe → bus (หน่วยความจำ) → analyzer (กฎ) → WS push; เขียน DB แบบ batch นอกเส้นทางนี้
2. **Probe ทำพร้อมกันแบบจำกัดจำนวน** (asyncio + `Semaphore` หรือ thread pool): โค้ดเดิม `collectors/ping.check_once` ping **ทีละเครื่องแบบ blocking** (อ่านจากโค้ด) → ถ้ามีเครื่องล่มหลายตัว รอบสแกนยาวตาม timeout × จำนวนเครื่อง การทำพร้อมกันทั้งเร็วขึ้นและโค้ดสั้นลง — วัดก่อน/หลังใน T-67
3. WS ส่ง **diff** ต่อ event (snapshot เฉพาะตอนเชื่อมต่อ/ต่อใหม่); ไฟล์ผังส่งครั้งเดียวและ cache ฝั่ง client
4. Viewer **[3D removed by user decision 2026-11-27 — raycaster/FPS sentence historical; 2D SVG now]**: ~~raycaster เรนเดอร์ที่ความละเอียดภายในต่ำแล้วขยายด้วย canvas, ใช้ typed array/`ImageData` ไม่สร้างออบเจ็กต์ต่อเฟรม~~ 2D SVG map, อัปเดตเฉพาะโหนดที่สถานะเปลี่ยน, หยุดวาดเมื่อแท็บไม่แสดง
5. DB: index ตามคิวรีหลัก, batch insert, partition ตารางประวัติ, connection pool, ไม่มี N+1; view สรุปให้ analyst ทำ materialized เฉพาะเมื่อวัดแล้วช้า
6. LLM: เรียกเฉพาะที่ต้องตัดสินใจ; ตอบจากคลัง skill/rule ก่อน (ไม่เรียกโมเดล); tier เบาเป็นค่าเริ่มต้น (S23); สตรีมข้อความ; timeout + งบ
7. Process เดียวสำหรับ control plane, interval ตรวจตั้งค่าได้ ไม่ poll ถี่เกินจำเป็น

**ข้อแลกเปลี่ยนที่ต้องรู้ (ไม่ได้ตัดสินแทนผู้ใช้):** PostgreSQL + role แยกต่อส่วน + executor ที่เซ็นคำขอ + hash chain เพิ่มโค้ด/เวลา/ความซับซ้อนเทียบ SQLite + process เดียว; `Store` protocol (§5.27, T-02) ทำให้ **โหมดเดโมเดี่ยวด้วย SQLite** เป็นไปได้ (โค้ดสั้น/เร็วสุด/ติดตั้งง่าย) แต่เสียชั้นความปลอดภัยของ D17 — ถ้าผู้ใช้ต้องการให้เลือกโหมดนี้เป็นค่าเริ่มต้นของเดโม บอกได้ และ minishell (C) ยาวกว่า/เสี่ยงกว่า ตัวรัน cli-lane แบบ Python → ข้อเสนอเดิม: ตัวรัน cli-lane แบบ Python ก่อน minishell เสียบทีหลัง

### 5.30 ทางเข้าจาก LAN: HTTPS และจุดแจ้งปัญหาหน้างาน (เพิ่ม 2026-11-26 — ข้อเสนอ ยังไม่ได้ทดสอบ) — (เลข §5.29 ว่างโดยตั้งใจ: เดิมเป็นช่อง LINE ที่ถูกยกเลิก)

**ที่มา:** พนักงานหน้างาน ~20 คนไม่มีบัญชี Google/คอมส่วนตัวแน่นอน (PLAN §1.1) และ LINE ถูกยกเลิก (PLAN §7 ข้อ 8) → ใช้มือถือตัวเองสแกน QR; IT/เจ้าของรับแจ้งทางอีเมล + Web Push

**HTTPS ใน LAN (เงื่อนไขของ PWA/Web Push):**
- ผมเข้าใจว่า service worker, การติดตั้ง PWA และ Web Push ต้องใช้บริบทปลอดภัย (HTTPS ยกเว้น localhost) — **ยังไม่ได้ตรวจเอกสารเบราว์เซอร์/iOS**; ที่ T-72 ต้องทดสอบจริงบนมือถือเป้าหมาย
- **ช่วงเดโม = D21 (TryCloudflare quick tunnel) เป็นทางเดียว (ผู้ใช้ยืนยัน 2026-11-26; แก้รอบ 5b A-71):** รายละเอียดด้านล่าง. **ทางอื่นเลื่อนเป็น "ภายหลัง" (ไม่ใช่ตัวเลือกของเดโม):** (ก) โดเมนย่อยของบริษัท + ใบรับรองสาธารณะด้วย DNS challenge (ต้องมีโดเมน/เข้าถึง DNS — ใช้เมื่อเปลี่ยนจาก tunnel เป็นโดเมนบริษัทโดยแก้ `server.public_base_url`); (ข) CA ภายในติดตั้งบนมือถือแต่ละเครื่อง (ยุ่ง/ต้องดูแล); (ค) ไม่มี HTTPS = ล็อกอิน Google/อนุมัติจากเครื่องอื่นทำไม่ได้ (§5.21 cookie `Secure`) — ไม่ใช่ทางของเดโมอีกต่อไป
- ตัวปลายทาง TLS: reverse proxy ตัวเดียว (ตัวเลือกที่ต้องวัดขนาด/ความง่าย) ผูก NIC ฝั่ง LAN; control plane ผูก `127.0.0.1` ด้านหลัง; **เมื่อมี proxy: `trusted_proxies = [IP ของ proxy]` และ T-12 ต้องทดสอบว่าโซนตัดสินจาก `X-Forwarded-For` ที่ proxy ใส่ (ไม่ใช่ IP ของ proxy) — proxy ต้องรันในสภาพแวดล้อมที่เห็น IP จริงของไคลเอนต์ (§5.15 ข้อ 4) ไม่งั้นปิดฟีเจอร์โซน (ห้ามตัดสินผิดเงียบ); ไม่มี proxy → bind ตรงที่ NIC LAN ตาม §5.15; ใบรับรอง/กุญแจเป็นความลับ สิทธิ์ 0600 ไม่อยู่ในรีโป
- ห้ามเปิด **พอร์ตขาเข้า** ที่เราเตอร์; guest VLAN ต้องเข้าไม่ได้ (โซนตาม §5.15). **หมายเหตุ (A-71):** D21 tunnel ทำให้ระบบ **เข้าถึงได้จากอินเทอร์เน็ตแบบมีเงื่อนไขขณะเปิด tunnel** (เชื่อมออกอย่างเดียว ไม่มีพอร์ตขาเข้า) — จึงต้อง allowlist เส้นทาง, จัดคำขอ tunnel เป็น untrusted, และตัด `/r/*`,`/loc/*`,`/ingest/*`,แอดมิน (ดู SECURITY §4)
- **ช่องทาง HTTPS = TryCloudflare ช่วงเดโม (D21):** `cloudflared` ต่อออก (ไม่เปิดพอร์ตขาเข้า) ชี้ไป reverse proxy ในเครื่องที่ allowlist เส้นทาง; **คำขอทาง tunnel มาจาก 127.0.0.1 ของ cloudflared จึงต้องถูกจัดเป็นโซน untrusted/remote เสมอ ห้ามถือเป็น localhost ที่ไว้ใจ (proxy ใส่ marker + ตัด marker จากไคลเอนต์)**; `/r/*` (จุด QR), `/loc/*` (QR ที่ปลั๊ก §5.32, A-74), `/ingest/*` และปลายทางแอดมินไม่ออก tunnel; Cloudflare ถอดรหัส TLS จึงเห็นเนื้อหา → แผนก `confidential` ปิดช่องนี้ (`channels.tunnel: denied` ใน `departments.yaml`) และหน้าอนุมัติแสดง `args` จริงที่ผ่านบุคคลที่สาม (ยอมรับสำหรับเดโม); URL สุ่มเปลี่ยนทุกครั้งที่เริ่ม → ต้องลงทะเบียน redirect URI ใหม่ใน Cloud Console ทุกรอบ (ผู้ใช้ยอมรับ); ไม่มี SLA ไม่ใช่ production; เพดาน 200 คำขอพร้อมกัน/tunnel; ไม่รองรับ SSE; ภายหลังเปลี่ยนเป็นโดเมนบริษัทโดยแก้ `server.public_base_url` ค่าเดียว (ห้ามฝัง URL ในโค้ด/HTML/QR)
- **HTTPS ใน LAN เป็นงานแกน (ผู้ใช้ยืนยัน 2026-11-26 — ตอบ "ได้เลย" ต่อข้อเสนอ: ช่วงเดโมใช้ TryCloudflare quick tunnel เปลี่ยนเป็นโดเมนบริษัทภายหลัง; Web Push/PWA บนมือถือเป็นโบนัส) เพราะ (AUDIT A-34):** cookie เซสชันตั้ง `Secure` (§5.21) เบราว์เซอร์ไม่ส่งบน http ที่ไม่ใช่ localhost; ผลค้นเอกสาร/กระทู้ของ Google 2026-11-26: redirect URI แบบ `localhost`/loopback ใช้ `http` ได้; มีรายงานว่า redirect host ที่ไม่ลงท้ายด้วย TLD สาธารณะถูกปฏิเสธ (จึงน่าจะใช้ IP ส่วนตัว/ชื่อภายใน เช่น `192.168.x.x`/`cheng.local` ไม่ได้) — **ไม่พบข้อความที่ยืนยันกรณี IP ส่วนตัวโดยตรง ต้องทดสอบ URI จริงใน Cloud Console (spike ใน T-42)**. ผลถ้าจริง: ถ้าไม่ทำ HTTPS ล็อกอิน Google ได้เฉพาะที่เครื่องเซิร์ฟเวอร์ (`http://localhost` ใช้ได้โดยไม่ต้อง HTTPS) และ owner อนุมัติ R3 จากมือถือไม่ได้ — T-72 (ส่วน HTTPS ผ่าน D21 tunnel) จึงเป็นเงื่อนไขของล็อกอิน/อนุมัติจากเครื่องอื่น
- **เฟสแรกของการอนุมัติ (A-90/FX-45 — ค่าเริ่มต้น รอผู้ใช้ยืนยัน):** "เดสก์ท็อป" ในกติกาเฟสแรก = **คอนโซลของเครื่องเซิร์ฟเวอร์เอง (`localhost`)** ที่ล็อกอิน Google ทำงานได้โดยไม่ต้อง HTTPS → **การกดอนุมัติ R2/R3 เฟสแรกทำที่เครื่องเซิร์ฟเวอร์ (localhost) เท่านั้น**; การอนุมัติผ่านมือถือ/เดสก์ท็อป LAN เครื่องอื่นเปิดภายหลังผ่าน D21 tunnel ตามกติกา §5.25 ก (owner/it_admin + step-up). **เหตุผล:** AF ข้อบนระบุว่าไม่มี HTTPS ใน LAN นอก tunnel → cookie `Secure`/Google login ใช้จากเครื่องอื่นไม่ได้ จึงอนุมัติที่ localhost ก่อน. **ทางเลือกนี้เป็นค่าเริ่มต้นที่ coordinator เสนอและผู้ใช้สั่ง "ส่งไปแก้" แต่ยังไม่ได้ยืนยันความหมายอย่างเป็นทางการ — ต้องให้ผู้ใช้ยืนยัน**; เปลี่ยนเป็นโดเมนบริษัทภายหลังโดยแก้ `server.public_base_url` (ไม่ใช้ CA ภายในในเดโม — D21 เป็นทางเดียว, §5.30 ด้านบน)
- **iOS Web Push (ผลค้น 2026-11-26 จากเอกสารผู้ให้บริการ/WebKit ยังไม่ได้อ่านหน้า Apple ตรง):** ต้อง iOS/iPadOS 16.4 ขึ้นไป, เว็บแอปต้องถูกเพิ่มลงหน้าจอหลักก่อน (ใน Safari แท็บปกติขอ push ไม่ได้), manifest ต้องตั้ง `display: standalone`/`fullscreen`, ขออนุญาตได้เฉพาะจากการกดของผู้ใช้, ถ้ากด "ไม่อนุญาต" ระบบไม่ถามซ้ำ; แหล่งหนึ่งระบุว่าต้อง HTTPS; push ผ่านเซิร์ฟเวอร์ของ Apple/Google/ผู้ผลิตเบราว์เซอร์ (บุคคลที่สาม — เนื้อหาต้องไม่มีข้อมูลลับ ให้ส่งเฉพาะ "มีเหตุใหม่" + ลิงก์)
- **จุด QR ภายใต้ WSL NAT (AUDIT A-46; ผลวัด M-1 + `.wslconfig` mirrored ตั้งแล้วแต่ยังไม่ผ่าน T-79):** `report.allowed_cidrs` และการเข้าถึงจาก LAN ใช้ได้เมื่อ T-79 ผ่านเท่านั้น; ไม่ผ่าน = ปิดจุด QR จาก LAN (ใช้ kiosk บนเครื่องเซิร์ฟเวอร์) ห้ามใส่ IP เกตเวย์ NAT เป็น `allowed_cidrs` (จะรับทุกคนรวม guest)
- **จุด QR เมื่อฟีเจอร์โซนปิด:** รับเฉพาะ IP ในซับเน็ตที่ระบุใน `report.allowed_cidrs` (config) ไม่เปิดทั้งหมด (fail closed ถ้าว่าง)

**จุดแจ้งปัญหาหน้างาน (QR report point) — สิทธิ์ต่ำสุด:**
- URL แบบ `/r/<station_id>` ที่ QR ชี้; `station_id` เป็นรหัสสาธารณะ (ไม่ใช่ความลับ) ใช้ระบุจุด/ไลน์/เครื่อง
- ฟอร์ม: ชนิดปัญหาจากปุ่มคงที่ (คอม/พรินเตอร์/เน็ต/สแกนเนอร์/อื่นๆ) + ข้อความสั้นไม่บังคับ (จำกัดความยาว); **ไม่ล็อกอิน แจ้งอย่างเดียว** — ไม่มีรายการ ticket/ข้อมูลภายในให้ดู ตอบแค่เลขรับเรื่อง
- กันสแปม/ใช้ผิด: จำกัดอัตราต่อ `station_id` และต่อ IP; ปฏิเสธจากโซน guest/untrusted; ข้อความที่พิมพ์ = ข้อมูลไม่น่าเชื่อถือ (เรนเดอร์เป็น text, เข้า triage ตาม SECURITY §3, ไม่ทำการกระทำจริง); ระเบียนที่เกิดจากจุดนี้เก็บใน `fm_report` (`source=qr`, `requester_kind=human-anon` และ **ไม่นับเป็นมนุษย์ผู้ขอสำหรับ R3 (§5.25 ก)**
- ทางสำรอง: แท็บเล็ต/คอมประจำไลน์ในโหมด kiosk เปิด URL เดียวกัน
- ยังไม่รู้: WiFi หน้างานครอบคลุมไหม, มือถือส่วนตัวอนุญาตในโรงงานไหม (PLAN §7 ข้อ 7)

**ช่องแจ้งเตือนขาออกถึง IT/เจ้าของ:** อีเมล (SMTP มี TLS + ล็อกอิน, T-66) เป็นหลัก; Web Push (PWA) เป็นตัวเสริมเมื่อ T-72 ผ่าน; ทั้งสองผ่าน outbox (§5.25 ฌ); เนื้อหาไม่มีข้อมูล confidential/รหัสผ่าน; การอนุมัติ R2/R3 ยังทำบนหน้า UI (ลิงก์ในอีเมล/Push พาไปหน้าอนุมัติ) ไม่ใช่ตอบกลับในอีเมล

### 5.31 แผนกเทคนิคและการจัดการแผนก (S26, เพิ่ม 2026-11-26) — โบนัส ข้อเสนอ ยังไม่ได้ทดสอบ

> **สถานะ freeze/ขอบเขตรอบนี้ (แก้รอบ 5b):** ส่วนที่ **สร้างจริงในรอบนี้ = แผนกเทคนิคแบบอ่านอย่างเดียว** (`it_infra` เสนอได้ไม่ทำเอง, `it_fullstack` อ่าน+ร่าง patch ให้คนตรวจ) + การจัดการแผนก/handoff/ชุดโจมตี — สัญญาส่วนนี้ freeze. **ผู้ใช้ตัดสิน 2026-11-26: ชนิด executor `netops`, การแมป R ของ change management (T-84) และ dev sandbox (T-86) = อนาคต ยังไม่ freeze/ไม่สร้างในรอบนี้** (ร่างไว้ใน §5.25 ค/§5.31 สำหรับอนาคต ต้องผ่าน architect รอบใหม่); การเพิ่ม/ลบแผนกทำโดยคน IT รันสคริปต์ sudo หลัง R3 ไม่ใช่ runtime; S26 เป็น **โบนัสหลัก**

**แนวคิด:** แผนกทั่วไป (§5.11) = แชท + RAG + tool allowlist เล็ก; แผนกเทคนิค = มีชุดเครื่องมือที่มีชนิดชัด + ขั้นตอนควบคุมการเปลี่ยนแปลง จึงเพิ่มกติกา (ไม่ผ่อนกติกาเดิม): `departments.yaml: kind: general|technical`; `kind: technical` บังคับ `isolation: 2`, tool ทุกตัวมีระดับ R (§5.25 ก) และอยู่ใน allowlist ต่อแผนก, ไม่มี `run_command`/เขียนไฟล์อิสระ (AF §5.27)

**เทมเพลตแผนก + เพิ่มแผนกใหม่ (T-81):** `dept_templates/<template>.yaml` กำหนด persona, tool allowlist, `llm_policy`, `data_class`, `isolation`, โครง RAG; ขั้นตอนเพิ่มแผนก = เลือกเทมเพลต → runtime ออก **คำขอ R3 + ไฟล์คำสั่ง** ให้ **สคริปต์ ops ที่คน (ผู้ดูแลเครื่อง) รันด้วย sudo** สร้างโฟลเดอร์ `rag/<dept>/` + role `fm_dept_<id>` + OS user `fm-dept-<id>` (`scripts/ops/users/provision_dept.sh` ของ T-74 — **ไม่ใช่ runtime/control plane สั่ง useradd/createrole เอง, A-69/A-94**) + canary test ของแผนกนั้น → **การเพิ่ม/ลบแผนกและการเปลี่ยน tool allowlist/นโยบายโมเดลเป็น R3** (it_admin + owner); การทดสอบว่าสคริปต์ ops ไม่ทิ้ง role/OS user ค้างอยู่ใน T-74 (`tests/ops/users/**`) ไม่ใช่ T-81 (A-94)

**`it_infra` (IT Infrastructure):**
- เครื่องมืออ่านอย่างเดียว (R1): ทะเบียนอุปกรณ์/ผลตรวจ (S20), สถานะ backup/patch/cert/DNS, แนวโน้มความจุ, ผังเครือข่าย (`links`), ผล Device Audit
- **เครื่องมือเปลี่ยนสถานะ (change management) = อนาคต ยังไม่สร้างในรอบนี้ (ผู้ใช้ตัดสิน 2026-11-26):** `it_infra` **เป็นแผนกอ่านอย่างเดียวในเดโม/แกน** — เสนอการเปลี่ยน (restart service/ปิด-เปิดพอร์ต/เปลี่ยน config) เป็นข้อเสนอให้คนทำ แต่ **ไม่มี executor เขียนเครือข่าย (T-84 เลื่อน, `netops` เป็นตัวเลือกอนาคต §5.25 ค)**; ถ้าสร้างจริงในอนาคตต้องผ่าน architect รอบใหม่ (dry-run/change window/rollback/target authz/ชนิด `netops` ตามที่ร่างไว้)
- ไม่แตะอุปกรณ์ควบคุมการผลิต (OT) — อ่านสถานะเท่านั้นตามข้อตกลง PLAN §1.1
**`it_fullstack` (IT Full Stack):**
- เครื่องมืออ่านอย่างเดียว: อ่าน repo (git read-only, ไม่มี remote credential), ค้นโค้ด, อ่าน log/trace, อ่านฐานข้อมูลสำเนาแบบ read-only, อ่านสถานะ deploy
- **dev sandbox = อนาคต ยังไม่สร้างในรอบนี้ (ผู้ใช้ตัดสิน 2026-11-26 — แทนข้อเสนอ A-81):** `it_fullstack` ในเดโม/แกน **อ่านอย่างเดียว + ร่างไฟล์ patch ให้คนตรวจเท่านั้น (ไม่ start container, ไม่รันโค้ดที่ AI ร่าง)**; T-86 เลื่อนเป็นอนาคต. **ข้อกำหนดที่ร่างไว้ (ใช้เมื่อสร้างจริงในอนาคตเท่านั้น):** start container เฉพาะผ่าน executor เทมเพลต `docker run` ตายตัว (ไม่รับ argument อิสระ, OS user ที่ LLM เข้าไม่ถึง, T-74 กำหนดกลุ่ม `docker`); runtime แยกจากเครื่องที่มี DB โปรเจกต์อื่น (`cheng_pg`/`xauusd_pg`) หรือห้ามรันบนเครื่องนั้น; งบ RAM placeholder ต้องวัด — **ทั้งหมดนี้ยังไม่ freeze และไม่อยู่ในสิ่งที่ระบบทำจริงตอนนี้**
- เครื่องสแกนความลับ (secret scanner) ตรวจ patch/ข้อความก่อนส่งให้ใคร
**ข้อมูลไม่น่าเชื่อถือใหม่:** คอมเมนต์/README/ชื่อ branch/commit message/issue ใน repo, ข้อความใน log/stack trace, ผลลัพธ์เครื่องมือ → ใช้ชุดทดสอบ injection ของช่องนั้น (T-88) ก่อนเปิดใช้; โค้ดที่ AI ร่างไม่ถูกรันนอก sandbox
**Handoff ข้ามแผนก (T-87):** `it_infra` ↔ `it_fullstack` ส่งสรุปเหตุ/ข้อเสนอผ่าน control plane (§5.11 ช่องที่ตรวจตัวตน) ไม่แชร์ RAG; ผู้รับเห็นเฉพาะสรุปที่ผู้ส่งเลือกและผ่านตัวกรองความลับ
**การจัดการแผนก (T-82):** หน้า UI สำหรับ it_admin: รายการแผนก, นโยบายเครื่องมือ/โมเดล/งบต่อแผนก, รายงานการใช้, สถานะ canary — การแก้ = R3; owner ดูสรุปได้
**ยังไม่รู้:** `ai/code_tools.py`, `ai/web_tools.py` เดิมยังไม่ได้อ่าน (ห้ามนำมาใช้ซ้ำจนกว่าจะตรวจ); ต้นทุน RAM ของแผนกที่ 8–9 บนเครื่อง ~3.8 GB (ยังไม่วัด); บริษัทเดโมไม่มีแผนกเหล่านี้จริง → ใช้ชุดข้อมูลจำลอง

### 5.32 ทะเบียนอุปกรณ์/IP และการตรวจย้ายเครื่อง (S27, เพิ่ม 2026-11-26) — ข้อเสนอ ยังไม่ได้ทดสอบ

> **สถานะ freeze (A-77, แก้รอบ 5b):** §5.32 อยู่ใต้ "§5 Interface ที่ FREEZE" — ตารางสถานะ/การเปลี่ยนสถานะด้านล่าง, schema `fm_device`/`fm_device_event`/`fm_device_location` และฟิลด์ `ot` **ถือว่า freeze แล้ว ณ การแก้รอบ 5b**; หัวข้อ "ข้อเสนอ ยังไม่ได้ทดสอบ" หมายถึง "ยังไม่พิสูจน์ด้วยโค้ด/ของจริง" ไม่ใช่ "สัญญายังเปลี่ยนได้เสรี" — เปลี่ยน schema/สถานะต้องผ่าน architect รอบใหม่

**ข้อมูลที่จำ (`fm_device` = แหล่งตัวตนอุปกรณ์เดียวของระบบ, A-67):** `fm_device {device_id (คงที่ของระบบ, = `id` ใน floor.json), mac (ตัวตนหลัก; ว่างได้ถ้าไม่เห็น), name, kind (printer|pc|ap|switch|camera|…), dept, ot (bool — อุปกรณ์ควบคุมการผลิต, freeze), expected_location_id (ห้อง/ผัง), expected_ip, ip_assignment (static|dhcp_reservation|dhcp), state, last_seen_ts, last_seen_ip, last_seen_location?}`
- **`fm_asset` (Device Audit S19/S20, §5.19) เป็นส่วนขยายของ `fm_device` ด้วย FK `device_id`** (เพิ่ม owner_ref/warranty/os_version/last_patch_ts/source) — ไม่ใช่ตารางตัวตนคู่ขนาน; `floor.json` อ้าง `device_id` + ตำแหน่ง, เป้า probe resolve จาก binding ปัจจุบัน (§5.2/§5.3)
- `fm_device_event` (ประวัติ, INSERT-only: lost, found, relocated, ip_mismatch, ip_conflict, resolved, moving, declared, zone_breach) + `ip_plan.yaml` (ช่วง IP ต่อห้อง/แผนก/VLAN/ชนิดอุปกรณ์ + ที่อยู่สงวน) — ผู้ดูแลกำหนด; ระบบไม่เดาช่วง
- **`fm_device_location {device_id, source (device|declared|user_reported|unknown), confidence, location_id?, confirmed (bool), observed_ts, expires_ts? (สำหรับ `moving`/`declared`)}`** (freeze, A-77/A-74): ตารางผลตำแหน่งปัจจุบัน (เจ้าของ T-92); ตำแหน่ง `declared`/`user_reported` เป็นป้ายแยกจน IT ยืนยัน (`confirmed=true`); เจ้าของ role = `fm_control`
- **`LocationSource` interface (freeze, A-85/FX-42 — ตัดวงพึ่งพา T-90↔T-92):** `current(device_id) -> {location_id?, source (device|declared|user_reported|unknown), confidence}`; **T-90 (ตัวตรวจย้าย) อ่านตำแหน่งผ่าน interface นี้ + อ่านสถานะ `moving` จากฟิลด์ `fm_device.state` (ข้อมูล ไม่ใช่โค้ด T-92)** จึงทดสอบด้วย **stub** ของ `LocationSource`/`state` ได้โดย **ไม่พึ่งโค้ด T-92**; **T-92 เป็นผู้ implement** `LocationSource` (ระดับ 1: declared/user_reported) และตั้ง `moving` → การพึ่งพาเหลือทางเดียว T-92 → T-90 (ไม่วน)

**ตารางสถานะ/การเปลี่ยนสถานะเดียว (freeze, A-77 — ตัดสินด้วยโค้ด ไม่ใช่ LLM; รวม moving/found_unlocated/ไม่ทราบห้อง/zone_breach):**

| สถานะ | ความหมาย | ทริกเกอร์เข้า | เจ้าของ transition | หมายเหตุ |
|---|---|---|---|---|
| `normal` | เห็นที่ตำแหน่ง/IP ที่คาด | probe ok + ตำแหน่ง/IP ตรง | T-90 | — |
| `moving` | IT แจ้งว่ากำลังย้าย (มี `expires_ts`) | it_admin กด "ย้าย X → ห้อง B" (R2, §5.25 ก) | T-92 | **ระงับ alert `DOWN`/`lost` ของ device นั้นจนหมดอายุ** (ดูกฎรวม incident ด้านล่าง) |
| `lost` | หลุดเกินเกณฑ์ | ping ล้มเหลวติด N รอบ **และ**(ถ้ามี) MAC หายจาก switch/ARP; ต้องไม่อยู่ใน `moving` | T-90 | hysteresis กันกระพริบ; เก็บ `lost_since`,`last_seen_ip/location` |
| `found_unlocated` | เคย `lost` กลับมาโดยไม่แจ้งก่อน และยังไม่รู้ห้อง | MAC เดิม online อีกครั้งโดยไม่มี `moving`/แหล่งตำแหน่ง | T-92 | เด้งถาม IT เลือกห้อง / รอ QR ปลั๊ก (`/loc/*`); `fm_device_location.source=unknown` |
| `relocated_stale_ip` | ตัวตนเดิมกลับมาที่ตำแหน่งต่าง **และ** IP ไม่อยู่ในช่วงใหม่ | ต้องรู้ห้องใหม่ (จากแหล่งตำแหน่ง 1–5) ก่อนเทียบช่วง `ip_plan` | T-90 | แจ้ง IT เหตุเดียว; ระบุที่เดิม/ที่ใหม่/IP เดิม/ช่วงที่ควรเป็น |
| `relocated_ok` | ย้ายตำแหน่งและ IP อยู่ในช่วงใหม่ | — | T-90 | อัปเดต binding; แจ้งข้อมูลเฉยๆ |
| `ip_conflict` | MAC ต่างกันใช้ IP เดียวกัน | เครื่องอื่นมาใช้ IP ของเครื่องที่ย้ายออก | T-90 | ระดับสูงกว่า |
| `zone_breach` | ตำแหน่งใหม่เป็นโซน untrusted (เมื่อฟีเจอร์โซนเปิด) | ยกระดับจาก `relocated_*` ตามกฎ §5.15 | T-90 (+ T-12) | ดู §5.15 |
| `resolved` | IT เปลี่ยน IP แล้ว ตรวจซ้ำพบในช่วงถูก | — | T-90 | binding ใหม่ ปิดเหตุ |

- **ทริกเกอร์ออก/การหมดอายุของแต่ละสถานะ (freeze, A-92/FX-46 — เติมให้ครบ transition):**
  - `moving` → `normal`/`relocated_ok`/`relocated_stale_ip` เมื่อ MAC เดิม online ในเวลา (เทียบ IP กับช่วงใหม่, เจ้าของ T-90); `moving` → `lost` **เมื่อหมดอายุ (`expires_ts`) โดยไม่กลับมา — เจ้าของ transition นี้ = T-90** (ไม่ใช่ T-92): T-92 แค่ตั้ง/หมดอายุ flag `moving`, ส่วนการตั้งสถานะ `lost` จริง (รวม hysteresis/`lost_since`) เป็นของ T-90 เพื่อให้ `lost` มีเจ้าของเดียว
  - `found_unlocated` → `normal`/`relocated_*` เมื่อ IT เลือกห้อง/ยืนยัน (`confirmed=true`, เจ้าของ T-92→ส่งสัญญาณให้ T-90 สรุปสถานะ); หรือกลับเป็น `lost` ถ้าหลุดอีกก่อนยืนยัน
  - `relocated_stale_ip`/`ip_conflict` → `resolved` เมื่อ IT เปลี่ยน IP ถูกช่วง (T-90); `zone_breach` → ตามสถานะ `relocated_*`/`resolved` ที่อยู่เบื้องหลังเมื่อโซนกลับเป็น trusted
- **กฎรวม incident (A-77):** `moving` **ระงับ** การเปิด alert `DOWN` (§6.1) และสถานะ `lost` ของ device นั้นจนกว่า `moving` หมดอายุ; ถ้าอุปกรณ์หายจริงโดยไม่ได้แจ้งย้าย เหตุ `lost` และ alert `DOWN` ของ device เดียวกัน **รวมเป็น incident เดียว** (ไม่แยกเป็นสองเรื่อง) — เจ้าของการรวม = analyzer (§5.4/T-07) โดย T-90 ส่ง `lost` เป็นสัญญาณเข้า analyzer ไม่เปิด alert ซ้อน
- **ฟิลด์ OT (freeze, A-77):** `fm_device.ot: bool` (และโซน OT ใน `ip_plan`/`location_map`) เป็นแหล่งเดียวที่ T-84/T-90 ใช้ทดสอบ "OT ถูกปฏิเสธการเปลี่ยนเสมอ"; `floor.json` ไม่เก็บ `kind`/`ot` ซ้ำ (อ่านจาก `fm_device`)
- ข้อมูลที่ใช้ (ขึ้นกับสิ่งที่มี — ยังไม่ทราบของบริษัทเดโม): ARP/DHCP lease/ตาราง MAC ของ switch (SNMP ถ้าเป็น managed)/AP client list; **ถ้าเป็นเครือข่ายแบนราบ (ซับเน็ตเดียว, switch ไม่ managed) จะรู้ "ตำแหน่ง" ไม่ได้ ตรวจได้แค่ lost/found และ IP ซ้ำ — ต้องระบุข้อจำกัดนี้ใน UI**; อุปกรณ์ที่ย้ายไปอยู่ VLAN/ซับเน็ตอื่นด้วย IP เดิมอาจ **ping ไม่ถึงเลย** ต้องพึ่งตาราง MAC/ARP ของ switch ถึงจะเห็น ไม่เช่นนั้นจะเห็นเป็น lost ต่อไป (ระบบต้องบอกว่าเป็น "lost หรือย้ายไปที่มองไม่เห็น")
- **ตัวตนด้วย MAC มีข้อจำกัด:** MAC สุ่ม (มือถือ) ไม่ใช้เป็นตัวตน; MAC ปลอม/โคลนทำให้ระบบเชื่อผิดได้ → เหตุ `relocated` ที่เกี่ยวกับอุปกรณ์ระดับสำคัญต้องให้คนยืนยัน; ระบบไม่ถือว่า MAC เป็นหลักฐานยืนยันตัวตนเชิงความปลอดภัย
- **แหล่ง MAC ในสภาพแวดล้อมที่รันจริง (A-68, แก้รอบ 5b — ยังไม่ได้ทดสอบ):** ระดับ 1 ต้องรู้ lost/found, MAC, IP, IP ซ้ำ จาก ARP/DHCP lease แต่ control plane รันใน WSL ที่วัดแล้วเป็น `nat` (MEASUREMENTS M-1) และ mirrored ยังไม่พิสูจน์ (M-5) — **ความเข้าใจของ auditor (ยังไม่ได้ทดสอบ): ภายใต้ NAT ตาราง ARP ของ VM ไม่มี MAC ของเครื่องใน LAN**. ดังนั้น: (1) เพิ่ม **spike M-7 ใน MEASUREMENTS ก่อน T-90** วัดว่า "runtime เห็น MAC ของอุปกรณ์ LAN ไหม (NAT / mirrored / ฝั่ง Windows `Get-NetNeighbor`)" — **เจ้าของ spike M-7 = T-79** (ops-worker ที่ตั้งโหมดเครือข่ายและทดสอบการเห็น LAN; อ่านอย่างเดียว) และ T-90 ถูกปิดประตูจนกว่า M-7 มีผลวัดจริง (A-88/FX-44); (2) **T-90/T-92 พึ่ง T-79 (mirrored) หรือมี collector ฝั่ง Windows ที่ส่ง MAC/ARP เข้า `POST /ingest/events`** — **ชนิด event `arp_table` เป็นชนิดที่ประกาศใน allowlist §5.25 ฎ (เจ้าของ endpoint = T-07), collector `collectors/arp_windows/**` เป็นของ T-90** (ส่งด้วย HMAC+nonce เหมือน `eventlog`, A-88); (3) **ถ้าไม่มี MAC เลย → UI ต้องบอกว่าใช้ได้แค่ lost/found จาก ping** (ไม่ตรวจย้าย/`ip_conflict`/จับคู่ QR ที่ใช้ MAC) — ไม่อ้างว่าทำได้
**การแจ้งเตือน:** ผ่าน outbox (§5.25 ฌ) → อีเมล/IRC `#it-ops`: อุปกรณ์ + ชนิด, ย้ายจาก (ห้อง/แผนก/IP เดิม) ไป (ห้อง/แผนก/ซับเน็ตใหม่), **IP ที่ใช้อยู่ vs ช่วงที่ควรเป็น, IP ว่างที่แนะนำจากช่วงใหม่ (คำแนะนำเท่านั้น), ข้อควรทำก่อนใช้งาน (เปลี่ยน IP/ตรวจ DHCP/อัปเดตผัง)**; เหตุเดียวต่อการย้าย (ไม่ยิงซ้ำ); ปิดเหตุอัตโนมัติเมื่อ `resolved`; ชื่อ/hostname จากอุปกรณ์เรนเดอร์เป็น text (ข้อมูลไม่น่าเชื่อถือ)
**แผนที่/UI:** ไอคอนอุปกรณ์ที่ย้ายแสดงที่ตำแหน่งใหม่พร้อมป้ายสถานะและ IP เดิม; รายการ "อุปกรณ์ย้ายที่" พร้อมปุ่ม "ยืนยันย้ายถูกต้อง"/"แก้ผัง" (ไม่เปลี่ยนเครือข่ายจริง)
**ความปลอดภัย:** ไม่เปลี่ยน IP/VLAN/พอร์ตเอง (ขั้นเปลี่ยนจริงเป็น R2/R3 ผ่าน `action-executor` ในอนาคต); ไม่อนุญาตการกระทำกับอุปกรณ์ควบคุมการผลิต (OT); อุปกรณ์ที่ย้ายและยังใช้ IP เดิมอาจอยู่ผิด VLAN ซึ่งเป็นความเสี่ยงด้านโซน (§5.15) — ถ้าฟีเจอร์โซนเปิดและตำแหน่งใหม่เป็นโซน untrusted ให้ยกระดับเป็นเหตุ `zone_breach` ตามกฎเดิม

**ความเป็นส่วนตัว/retention (A-80, แก้รอบ 5b — ข้อเสนอ ยังไม่ได้ทดสอบ):** `fm_device_event`/ประวัติตำแหน่ง/เวลา online ของ `kind=pc` ผูกกับคนได้โดยอ้อม (ผ่าน `fm_asset.owner_ref`) = ข้อมูลการมาทำงาน/ตำแหน่งของพนักงาน → (1) **retention กำหนดได้ต่อชนิดข้อมูล** (`fm_device_event`/ตำแหน่ง มี job ลบตามนโยบาย เหมือน case log §5.16) และต้องมี test (T-89); (2) **หน้าจอ "อุปกรณ์ย้ายที่"/relocation ไม่แสดงชื่อบุคคล** — แสดง `device_id`/asset tag/แผนก เท่านั้น (ไม่ดึง `owner_ref` มาโชว์); (3) `/loc/*` เก็บ IP ผู้สแกนเท่าที่จำเป็นต่อ rate-limit แล้วลดทอนตาม retention; (4) ความเสี่ยง PDPA บันทึกใน PLAN §6 (ต้องให้บริษัทยืนยัน) — ดู SECURITY §5
**ยังไม่รู้:** เครื่องพิมพ์/อุปกรณ์ของบริษัทใช้ IP แบบ static หรือ DHCP reservation, เครือข่ายแยกซับเน็ตตามแผนกหรือไม่, switch เป็น managed/รองรับ SNMP หรือไม่, อุปกรณ์ต่อผ่านพอร์ตที่ผูกกับห้องได้หรือไม่ (patch panel) — ต้องถามบริษัทก่อนสรุปว่าฟีเจอร์ทำได้แค่ไหน; ชุดข้อมูลจำลอง (PLAN §1.2) ใช้ทดสอบกฎก่อน

**ตัวหาตำแหน่งและระดับของเครือข่าย (S27 ต่อ; ผู้ใช้ตอบ "ได้" 2026-11-26 ต่อข้อเสนอด้านล่าง) — ข้อเสนอ ยังไม่ได้ทดสอบ:**
- **หลักการ:** เครือข่ายเองไม่รู้ชื่อห้อง — "ห้อง" มาจากตาราง (`location_map.yaml`: พอร์ต/AP/ซับเน็ต/ปลั๊ก → ห้อง) หรือจากคนยืนยัน; ถ้าไม่มีแหล่งที่ใช้ได้ ระบบรายงาน **"ไม่ทราบห้อง"** ไม่เดา
- **ระดับ (ตามที่บริษัทมี):** ระดับ 1 = ซับเน็ตเดียว + switch ธรรมดา: รู้เฉพาะ lost/found, MAC, IP, IP ซ้ำ; ระดับ 2 = เราเตอร์/DHCP/AP ที่ให้รายชื่อเครื่องและพอร์ต/SSID ได้: ตำแหน่งระดับอุปกรณ์รับ; ระดับ 3 = switch managed + SNMP + ช่วง IP/VLAN ต่อห้อง: ตำแหน่งระดับพอร์ต/ปลั๊ก (ฟีเจอร์เต็ม, ทดสอบกฎด้วย Sim ก่อน)
- **โปรไฟล์เดโม (A-78, แก้รอบ 5b — ให้ตรงกันทั้ง PLAN §1.1/§1.2, GAPS, AF):** **ค่าพื้นฐานของเดโม = ระดับ 1** (ตัวหาตำแหน่งแกน T-92 ทำงานที่ระดับ 1: แจ้งก่อนย้าย/QR/IT เลือก); ชุดข้อมูลจำลอง (PLAN §1.2) มี managed switch + VLAN เป็น **การจำลองระดับ 3 ผ่าน Sim (T-90/T-93) เพื่อทดสอบกฎ** ไม่ใช่ความสามารถที่เครื่องเดโมจริงมี; **เครือข่ายจริงของบริษัทเป้าหมาย: ยังไม่ทราบว่า switch managed หรือรองรับ SNMP (GAPS §3, AF ด้านล่าง "ยังไม่รู้")** — ฟีเจอร์ระดับ 2–3 กับของจริงเป็นโบนัส (T-93) ที่ต้องมีอุปกรณ์
- **ตัวหาตำแหน่ง (ลำดับจากน่าเชื่อถือที่สุด; แต่ละผลมี `source` และ `confidence`):** (1) พอร์ต switch ผ่าน SNMP ตารางพอร์ต→ห้อง (`device`/ระดับปลั๊ก) (2) AP/เราเตอร์ที่รายงานพอร์ต/SSID→ห้อง (`device`) (3) ซับเน็ต/VLAN→ห้อง (`device`) (4) **แจ้งก่อนย้าย** (`declared`) (5) **รายงานโดยผู้ใช้ผ่าน QR ที่ปลั๊ก/ปุ่มเลือกห้อง** (`user_reported`, รอ IT ยืนยัน) (6) `ไม่ทราบห้อง`; ตำแหน่งที่มาจาก (4)(5) แสดงเป็นป้ายแยก และ IT ยืนยันแล้วเปลี่ยนเป็น `confirmed`
- **แจ้งก่อนย้าย (ค่าพื้นฐานระดับ 1):** **เฉพาะ `it_admin`** (การมอบสิทธิ์ relocation ให้บทบาทอื่นเป็นงานอนาคต — ให้ตรงกับ T-91/T-92 acceptance ที่ "ผู้ไม่ใช่ it_admin แจ้งย้าย/ยืนยันไม่ได้", A-92) กด "เครื่อง X กำลังย้ายไปห้อง B" → สถานะ `moving` (มีเวลาหมดอายุ); เมื่อ MAC เดิมกลับมา online ภายในเวลา → ย้ายไอคอนไปห้อง B ป้าย `declared`; หมดอายุโดยไม่กลับมา → กลับเป็น `lost`
- **จับคู่เครื่องที่เพิ่งกลับมา + QR ที่ปลั๊ก (A-74, แก้รอบ 5b):** เครื่องที่ `lost` แล้วกลับมาโดยไม่มีการแจ้งก่อน → สถานะ `found_unlocated` + เด้งถาม IT เลือกห้อง; หรือสแกน QR `/loc/<outlet_id>` (ไม่ล็อกอิน, สิทธิ์ต่ำเท่า `/r/*` ใน §5.30: จำกัดอัตรา, `allowed_cidrs`, **ไม่ผ่าน tunnel — อยู่ในรายการเส้นทางที่ตัดออกจาก tunnel เดียวกับ `/r/*` ที่ §5.30/SECURITY §4/T-72(4)**). **หน้า `/loc/*` ไม่แสดงรายชื่ออุปกรณ์/ชนิดให้ผู้สแกน (รักษาหลัก "ไม่มีข้อมูลภายในให้ดู" เท่า `/r/*`, §5.30):** ผู้สแกนเลือกได้แค่ (ก) "ไม่แน่ใจ/รอ IT" หรือ (ข) กรอก **รหัสที่ติดบนตัวเครื่อง** (asset tag/`device_id` ที่พิมพ์ไว้) เท่านั้น — ระบบไม่โชว์ "เครื่องที่เพิ่งกลับมา" เป็นรายการให้เลือก; เบื้องหลังระบบจับคู่กับ "เครื่องที่เพิ่งกลับมาภายในหน้าต่างจับคู่" เพื่อยืนยัน ถ้ามีหลายเครื่องหรือจับไม่ได้ = ผล "รอ IT". ผลเป็น `user_reported` เท่านั้น ต้อง IT ยืนยัน ไม่เปลี่ยนสถานะอื่น
- **หน้าต่างจับคู่ (matching window):** เป็น **config** (`location.match_window_s`, ค่าเริ่มต้นเสนอ ~120 วินาที) **ไม่ฮาร์ดโค้ด**; ต้องมี **boundary test** (ภายใน/นอกหน้าต่าง, หลายเครื่องในหน้าต่างเดียว) และเทียบกับรอบ probe (15–30 วินาที, §6.1) + เกณฑ์ `lost` N รอบ + เวลาบูตเครื่องจริง; **บันทึกค่าที่วัดจริงลง MEASUREMENTS** (ข้อเสนอ ยังไม่ได้ทดสอบ — ห้ามอ้างความแม่น "2 นาที" จนกว่าจะวัด)
- **โหมดเรียนรู้พอร์ต (ระดับ 3):** IT เสียบเครื่องที่รู้จักเข้าปลั๊กแต่ละจุด ระบบแสดง "เครื่องเพิ่งโผล่ที่ switch S พอร์ต N" แล้ว IT เลือกห้อง/พิกัดปลั๊ก → เติม `location_map.yaml`; มีโหมดตรวจซ้ำ (สลับสายในตู้แล้วตารางผิด)
- **เราเตอร์เป็นแหล่งข้อมูล (ระดับ 1–2):** ตัวเชื่อมทั่วไป (ARP/DHCP lease) + ตัวเสริมต่อยี่ห้อ (SNMP/API เช่นรุ่นที่มี) — ใช้บัญชี **อ่านอย่างเดียว** เก็บใน `action-executor` ชนิด `probe` ไม่ให้ LLM/แชทเห็น; เราเตอร์ที่ ISP แจกมักดึงได้แค่หน้าเว็บ (เปราะบาง) — ยังไม่ทราบรุ่นของบริษัทเดโม
- **แผนที่:** `lost` = ไอคอนซีดที่ห้องเดิม + เวลาหาย; `found_unlocated` = ช่อง "กลับมาแล้ว — ไม่ทราบห้อง" ที่ขอบแผนที่ พร้อมปุ่มเลือกห้อง; มีตำแหน่งแล้ว = ย้ายไอคอนไปห้อง/ปลั๊กใหม่ + ป้ายแหล่งที่มาและความมั่นใจ (พอร์ต 12→ห้อง B / ตามที่แจ้งย้าย / รายงานโดยผู้ใช้ / ยืนยันโดย IT); ส่งผ่าน WebSocket แบบ event; เป้าหมายออกแบบ: เห็นการย้ายในไม่กี่สิบวินาทีเมื่อมี trap/poll (ยังไม่ได้วัด)
- **เตือนเปลี่ยน IP (ใช้ได้เมื่อบริษัทมีข้อตกลงช่วง IP ตามห้อง/แผนกใน `ip_plan.yaml`):** ในซับเน็ตเดียวที่ไม่มีข้อตกลง IP เดิมใช้ได้ทุกห้อง → ไม่มีเหตุ `relocated_stale_ip` แจ้งเฉพาะ lost/found, IP ซ้ำ; เหตุ `relocated_stale_ip` ต้องรู้ห้องใหม่ (จากข้อ 1–5) ก่อนเทียบช่วง
- **ข้อจำกัดที่ต้องบอกผู้ใช้:** ถอดแล้วเสียบกลับเร็วกว่าเกณฑ์ lost = ไม่นับว่าย้าย; DHCP แบบไม่จอง IP อาจได้ IP ใหม่ (ใช้ MAC จับคู่); ความแม่นของ (4)(5) ขึ้นกับคนกดถูก; MAC ปลอมได้

**ทางเลือกตำแหน่งแบบไม่ต้องกด (S27 ต่อ; ผู้ใช้ตอบ "ได้เลย" 2026-11-26) — ข้อเสนอระดับออกแบบ ยังไม่ได้ทดสอบกับอุปกรณ์จริง:**
- **หลักการ:** ตำแหน่งแบบอัตโนมัติต้องมีอุปกรณ์ที่ "รู้ว่าเครื่องเสียบที่ไหน" อยู่แล้ว ระบบอ่านผลจากแหล่งนั้น; ซับเน็ตเดียว + switch ธรรมดา = **ไม่มีอุปกรณ์ใดรู้** → ทำอัตโนมัติจากเครือข่ายอย่างเดียวไม่ได้ ต้องใช้คน แท็ก หรืออัปเกรด switch; **ห้ามเดาตำแหน่งจาก latency/สัญญาณอ้อม** (ไม่น่าเชื่อถือ)
- **ทางเลือก (เรียงตามความเหมาะสมกับบริษัทเล็ก–กลาง):**
  | ทาง | ได้ตำแหน่งระดับ | ต้องมี |
  |---|---|---|
  | switch managed + SNMP อ่าน **FDB/BRIDGE-MIB** (`dot1dTpFdbPort`/`dot1qTpFdbPort` = ตาราง MAC→พอร์ต) | พอร์ต/ปลั๊ก | switch managed + ตารางพอร์ต→ห้อง (ทางหลักที่แนะนำ) |
  | DHCP option 82 / DHCP snooping | พอร์ต (ผ่านบันทึกของ DHCP server) | switch + DHCP server ที่ใส่/เก็บ option 82 |
  | VLAN/ซับเน็ตต่อห้อง–แผนก | ห้อง/แผนก | switch managed + เราเตอร์ที่ทำ VLAN |
  | AP WiFi ต่อห้อง | AP/โซน (เฉพาะเครื่องไร้สาย) | AP ที่รายงานรายชื่อเครื่องได้ |
  | 802.1X / NAC | พอร์ต + ตัวตนเครื่อง | องค์กรใหญ่ ตั้งค่าซับซ้อน ไม่เหมาะเดโม |
  | แท็ก RFID/BLE/UWB + ตัวอ่านประจำห้อง | ห้อง/โซน ไม่พึ่งเครือข่าย | ฮาร์ดแวร์เพิ่มและค่าใช้จ่ายสูงกว่า |
- **ผูกกับสถาปัตยกรรม:** ทุกแหล่งส่งผลรูปแบบเดียวกัน (`location`, `source`, `confidence`) เข้าตัวหาตำแหน่งตามลำดับข้างต้น; เพิ่มแหล่งใหม่ = เพิ่มตัวเชื่อม (T-93 โบนัส) **ไม่แก้แกน**; ค่าพื้นฐานระดับ 1 ยังเป็น "แจ้งก่อนย้าย"/QR/IT เลือก
- **แท็กและ 802.1X:** ถือเป็น "ทางต่อยอดในอนาคต" ยังไม่มี task; ถ้าเพิ่มต้องผ่าน architect (ข้อมูลตำแหน่งตัวบุคคล/อุปกรณ์ด้วยแท็กมีประเด็นความเป็นส่วนตัว — ต้องยืนยัน PDPA ก่อน)
- **พอร์ต uplink/trunk และ switch ไม่ managed ต่อท้าย (A-78, แก้รอบ 5b):** ตาราง FDB ของ switch managed เห็น MAC ของทุกเครื่องที่อยู่หลัง switch ไม่ managed รวมกันบน **พอร์ต uplink เดียว** และเห็น MAC จำนวนมากบนพอร์ต trunk → ห้ามใช้พอร์ตเหล่านี้ระบุตำแหน่งระดับปลั๊ก. T-93 ต้องมี **ทะเบียนพอร์ต uplink/trunk** (`location_map.yaml: uplink_ports`/`trunk_ports`) ที่ **ไม่ใช้ระบุตำแหน่ง**; พอร์ตที่ต่อ switch ไม่ managed ให้ผลระดับ **"กลุ่มห้อง" (group-room) + confidence ต่ำ** ไม่ใช่ปลั๊กเดียว; มี test Sim กรณี MAC หลายตัวบนพอร์ตเดียว
- **LLDP ≠ ตาราง MAC→พอร์ต (ความเข้าใจของ auditor ยังไม่ได้ทดสอบ):** LLDP ให้ข้อมูลเพื่อนบ้านที่ "พูด LLDP" (switch/AP/บางอุปกรณ์) ไม่ใช่ตำแหน่งของ PC/เครื่องพิมพ์ทั่วไป → ใช้ **FDB/BRIDGE-MIB** เป็นทางหลักของ MAC→พอร์ต, LLDP ใช้แค่วาดโทโพโลยีของอุปกรณ์เครือข่าย
- **ความเสี่ยง:** ตารางพอร์ต→ห้องล้าสมัยเมื่อมีการสลับสายในตู้ (ใช้โหมดตรวจซ้ำข้างต้น); option 82 และ SNMP ต้องใช้บัญชีอ่านอย่างเดียวผ่าน `action-executor` ชนิด `probe`

### 5.33 การตัดสินสถาปัตยกรรมรอบ 5b (แก้ตาม AUDIT A-67..A-82, 2026-11-26) — ข้อเสนอ ยังไม่ได้ทดสอบ

> สรุปการตัดสินที่ทำในการแก้รอบ 5b พร้อมเหตุผล; รายละเอียดอยู่ในแต่ละ §ที่อ้าง. **ข้อที่ต้องให้ผู้ใช้ยืนยัน** ทำเครื่องหมาย ⚠.

| # | การตัดสิน | เหตุผล (เลือก X เพราะ Y; ไม่เลือก Z เพราะ W) | § |
|---|---|---|---|
| A-67 | `fm_device` เป็นแหล่งตัวตนอุปกรณ์เดียว; `floor.json` อ้าง `device_id`+ตำแหน่ง; เป้า probe resolve จาก binding ปัจจุบัน; `fm_asset` ขยาย `fm_device` ด้วย FK | เลือกแหล่งเดียวเพราะ 3 แหล่ง (floor.json/fm_device/fm_asset) ที่ไม่ผูกกันทำให้ probe แกน ping IP เก่าหลังย้าย → `DOWN` ปลอม; ไม่เลือกคงไว้สามแหล่งเพราะต้อง sync IP สามที่ | §5.2/§5.3/§5.32 |
| A-68 | เพิ่ม spike วัดการเห็น MAC (NAT/mirrored/Windows) ก่อน T-90; T-90/T-92 พึ่ง T-79 หรือ collector Windows→`/ingest/events`; ไม่มี MAC → UI บอกใช้ได้แค่ lost/found | เลือกวัดก่อนเพราะ runtime เป็น WSL NAT (วัดแล้ว M-1) อาจไม่เห็น MAC ของ LAN เลย; ไม่ claim ว่าทำได้จนกว่าวัด | §5.32, MEASUREMENTS |
| A-69 | **ผู้ใช้ตัดสิน 2026-11-26: เลื่อน feature.** `netops` **ไม่ freeze/ไม่สร้างตอนนี้** (เป็นตัวเลือกอนาคต); T-84 change management เลื่อนเป็นอนาคต; `it_infra` อ่านอย่างเดียวในเดโม. **ส่วน provision แผนกยังทำ: ทำโดยสคริปต์ ops ที่คนรัน sudo หลัง R3 ไม่ใช่ runtime (ยืนยันแล้ว)** | ไม่สร้าง credential เขียนเครือข่ายในเดโม จึงไม่มีการกระทำสิทธิ์สูงชนิดใหม่ให้ต้องมีตัวทำ; provision โดยคนรัน sudo เพราะ runtime ไม่มีสิทธิ์ useradd/createrole | §5.25 ค |
| A-70 | เพิ่มโหมด `probe-read` (อ่านตามทะเบียน, allowlist, rate limit, audit, ไม่ต้อง `approval_id`) | poll SNMP/DHCP ต่อเนื่องของ S27 ขัดกับกติกา "ทุกคำขอ executor ต้องมี approval_id"; จำกัดเป็นคำสั่งอ่านตายตัวจึงปลอดภัยโดยไม่ต้องอนุมัติรายครั้ง | §5.25 ค |
| A-71 | **ยืนยันแล้ว 2026-11-26.** D21 เป็นทางเดียวช่วงเดโม; **เฉพาะ owner/it_admin เข้า tunnel ได้** (บทบาทอื่นเข้าไม่ได้ — แจ้งผ่าน QR ใน LAN); อนุมัติผ่าน tunnel ต้อง step-up มิฉะนั้น pending | tunnel เชื่อมออกอย่างเดียวไม่ขัด "ไม่เปิดพอร์ต"; จำกัดบทบาท+step-up กันบัญชีถูกเจาะอนุมัติจากที่ใดก็ได้ | §5.25 ก/§5.30 |
| A-90 ⚠ | **เฟสแรกอนุมัติที่คอนโซลเครื่องเซิร์ฟเวอร์ (`localhost`)** — ที่นั่น Google login/cookie `Secure` ใช้ได้โดยไม่ต้อง HTTPS; มือถือ/tunnel เปิดภายหลัง (option 1). **ค่าเริ่มต้น รอผู้ใช้ยืนยัน** | AF §5.30 ระบุว่าไม่มี HTTPS ใน LAN นอก tunnel → อนุมัติจากเครื่องอื่นไม่ได้จนกว่า tunnel เปิด; "เดสก์ท็อป" ในเฟสแรก = localhost ของเซิร์ฟเวอร์. coordinator เสนอ ผู้ใช้สั่ง "ส่งไปแก้" แต่ยังไม่ยืนยันความหมาย | §5.25 ก/§5.30 |
| A-72 | ด่านอีเมล Cloudflare = "เงื่อนไขที่ต้องยืนยัน (T-72(6))" ไม่ใช่มาตรการที่มีแล้ว | Access ของ Cloudflare ต้องผูก hostname ในโซนที่บัญชีเป็นเจ้าของ ซึ่ง `*.trycloudflare.com` ไม่ใช่ → อาจใช้ไม่ได้ (ความเข้าใจ auditor ยังไม่ตรวจ) | §5.30, SECURITY §4 |
| A-73 | marker/`public_base_url` เป็น acceptance ของ T-07; `channels.tunnel` เป็นของ T-78; T-72 พึ่ง T-78 | โค้ดที่ acceptance แกนของ T-72 ใช้อยู่ใน scope ของ T-07/T-78 ไม่ใช่ T-72 | TASKS |
| A-74 | `/loc/*` ไม่โชว์รายการอุปกรณ์ (เลือก "รอ IT" หรือกรอกรหัสบนเครื่อง); ตัดออกจาก tunnel; หน้าต่างจับคู่เป็น config+boundary test | รักษาหลัก "ไม่เห็นข้อมูลภายใน" เท่า `/r/*`; ฮาร์ดโค้ด 2 นาทีพิสูจน์ไม่ได้ | §5.32/§5.30 |
| A-75/76 | แก้ whitelist ซ้อน/ลำดับ dependency; S26 โบนัสไม่ให้แกนพึ่ง | ไฟล์หนึ่ง=เจ้าของเดียวต่อ batch; แกน (T-90) ห้ามพึ่งงานที่ตัดไว้ทีหลัง (T-32) | TASKS |
| A-77 | ตารางสถานะเดียว (รวม moving/found_unlocated/zone_breach) + `fm_device_location` + `ot:bool`; moving ระงับ DOWN; lost+DOWN รวม incident; §5.31/§5.32 freeze | สองสถานะเขียน `fm_device.state` โดยไม่มีตารางกลางทำให้ย้อนแย้ง; ระบุเจ้าของ transition กัน worker ชนกัน | §5.32 |
| A-78 | FDB/BRIDGE-MIB แทน LLDP; ทะเบียน uplink/trunk; switch ไม่ managed = group-room confidence ต่ำ; เดโม baseline = ระดับ 1 | LLDP ไม่ใช่ MAC→พอร์ตของ PC ทั่วไป; พอร์ต uplink เห็น MAC รวมหลายห้อง | §5.32 |
| A-79 | **ผู้ใช้ตัดสิน 2026-11-26: เลื่อน feature.** แมป R ของ change management (restart non-prod R2, port up/down R2, config/firmware R3, นอก window=ปฏิเสธผลเดียว) **ร่างไว้สำหรับอนาคตเท่านั้น ไม่สร้างในรอบนี้** (T-84 เลื่อน); GAPS:63 แก้ให้ชี้ว่า change management อยู่ใน S26 (อนาคต) | ตัดความกำกวม "ปฏิเสธหรือยกเป็น R3" ไว้สำหรับอนาคต; ตอนนี้ไม่มีการกระทำเขียน | §5.25 ก |
| A-80 ⚠ | retention + ไม่โชว์ชื่อคนบนหน้า relocation + สำเนา DB ของ it_fullstack เป็นข้อมูลสังเคราะห์; PDPA ใน PLAN §6 | ประวัติตำแหน่ง/เวลา online ผูกคนได้ = ข้อมูลส่วนบุคคล. **PDPA ต้องให้บริษัทยืนยัน** | §5.31/§5.32, SECURITY §5 |
| A-81 | **ผู้ใช้ตัดสิน 2026-11-26: เลื่อน feature.** dev sandbox **ไม่สร้างตอนนี้** (T-86 เลื่อนเป็นอนาคต); `it_fullstack` อ่านอย่างเดียว + ร่างไฟล์ patch ให้คนตรวจเท่านั้น (ไม่ start container). ข้อกำหนด sandbox (executor เทมเพลต, แยก runtime, งบ RAM) ร่างไว้สำหรับอนาคต | Docker socket = root ของ VM; หลุด sandbox ถึง `cheng_pg`/`xauusd_pg` → เลี่ยงความเสี่ยงโดยไม่สร้างตอนนี้ | §5.31 |

## 6. Flow ที่สำคัญ

### 6.1 อุปกรณ์ล่ม → ผัง → alert
1. Collector Runner เรียก `Probe.check` ตามรอบ (ตั้งต้น 2 วินาทีใน lab, 15-30 วินาทีใน production)
2. Rule Engine ประเมิน (ล้มเหลวติดกัน 2 ครั้ง) → เขียน `status` ลง Status Store → ปล่อย `status_changed`
3. Analyzer รวมเหตุการณ์ที่เกิดใกล้กันและมี `links` ร่วม → เปิด `incident` เดียว ระบุ `root_device` ที่น่าจะเป็น
   สรุปสาเหตุ: กฎก่อน, LLM แค่เรียบเรียงเป็นภาษาธรรมชาติ (ล้มเหลว/หมดเวลา → ใช้ข้อความจากกฎ)
   **(A-77) อุปกรณ์ที่สถานะ `moving` (§5.32) ถูกระงับไม่ให้เปิด alert `DOWN`; ถ้า `lost` จริง เหตุ `lost` ของ S27 และ `DOWN` ของ device เดียวกันรวมเป็น incident เดียว ไม่แยกสองเรื่อง**
4. Bus ส่ง event → WS Hub → Viewer เปลี่ยนสีห้อง/ป้าย; Alert Dispatch ส่งช่องที่ตั้งค่าไว้ (IRC/Email/…; ดู T-66 — LINE Notify ปิดแล้ว) ผ่าน outbox (§5.25 ฌ); บอทโพสต์ `#alerts`
5. Remediation Engine จับคู่ runbook → L1 ที่นโยบายอนุญาตรันเอง, L2 สร้างคำขออนุมัติ `fm_approval` (§5.25) พร้อมลิงก์หน้าอนุมัติบน UI และโพสต์แจ้ง `remediation_proposed` ที่ `#it-ops` (แจ้งอย่างเดียว ไม่อนุมัติใน IRC)

### 6.2 พนักงานถามบอท (self-service)
1. พนักงานพิมพ์ใน `#it-help` (หรือแผงแชทบนหน้า viewer 2D — **[3D removed by user decision 2026-11-27]**) → บอทรับ
2. Router แยกประเภท (เครื่องมือไฟล์ / ถามสถานะ / ส่งต่อ IT) ด้วยกฎ+LLM
3. กรณีไฟล์: ผู้ใช้อัปโหลดผ่าน web → `file_id` → tool แปลง/วินิจฉัย → ส่งลิงก์ผลลัพธ์
4. แก้ไม่ได้ในจำนวนครั้งที่กำหนด → ส่งต่อ `#it-ops` พร้อมบริบท (ผู้ถาม, ห้อง, ขั้นตอนที่ลองแล้ว)

### 6.3 Viewer
- **3D raycaster (DDA) removed by user decision 2026-11-27; viewer rebuilt as 2D SVG navy-map style.** `raycaster.js`, `minimap.js`, `hud.js` deleted; acceptance reference: `docs/prototypes/viewer-blueprint.html`.
- โหลด `snapshot` → พอร์ต parser `.cub` + validator → สร้างกริด → เติมสีตามสถานะห้อง
- 2D SVG map: black grid background, navy translucent room floors, white wall outlines, yellow door markers, green stairs; device badges per status with line icon per type; missing device = dashed ring + "?" tag; icon legend box top-left of map.
- `setStatuses(map)` API kept; `setDeviceTypes(map)` added for fm_device type feed (device_id → type string).
- เมื่อ WebSocket หลุด: แสดงแถบ "ออฟไลน์" และสีเทา (`UNKNOWN`) — ห้ามแสดง OK ค้าง

## 7. ความปลอดภัยและความเป็นส่วนตัว

> มาตรการครบถ้วนและ threat model อยู่ที่ `docs/SECURITY.md` (ใช้เป็นหลัก); ตารางนี้เป็นสรุปแรกเริ่ม

| ภัย | มาตรการ |
|---|---|
| ปลอม nick แล้วสั่ง remediation | **อนุมัติบน UI (Google login + `fm_approval` ผูก hash) เท่านั้น ไม่รับอนุมัติจาก IRC**; `#it-ops` เป็น `+i`/`+k` เพื่อควบคุมการเห็น; ชุดทดสอบโจมตีปลอม nick |
| Prompt injection (ข้อความ/ไฟล์/ชื่อเครื่อง) | ข้อมูลผู้ใช้อยู่ในช่องข้อมูล ไม่ใช่คำสั่ง; LLM เลือกได้แค่ `runbook_id` ใน allowlist + params ตาม schema |
| รหัสผ่าน IRC เดียว/ไม่มี TLS | ใช้ใน LAN/lab เท่านั้น; gateway ตรวจ session `fm_user` (ไม่ใช่ token ใน `hello`); เอกสารระบุข้อจำกัด; ทางเลือก: ตั้งหลัง reverse-proxy ที่มี TLS |
| ไฟล์พนักงานรั่ว | sandbox + แปลง local + LLM ไม่เห็นเนื้อไฟล์โดยค่าเริ่มต้น + ลบอัตโนมัติ |
| Runbook วนซ้ำ/ทำลายระบบ | allowlist, `dry_run`, rate limit, audit ก่อน/หลัง, kill switch (`FM_REMEDIATION=off`) |
| Secret ใน repo/เดโม | `.env` เท่านั้น; ข้อมูลเดโมสังเคราะห์; ตรวจก่อน commit |
| WS เปิดสู่ภายนอก | ผูก `127.0.0.1` เป็นค่าเริ่มต้น (เปิด LAN ตามเงื่อนไข §5.15 ข้อ 4); session cookie `fm_user`; CORS/Origin ตรวจ |
| Shell injection (ผ่านตัวรัน lane — ความเสี่ยงหลักเมื่อเลือก minishell; ตัว Python ไม่ใช้ shell) | ไม่ประกอบคำสั่งจากข้อความภายนอก; prompt/ข้อมูลผ่านไฟล์; validator ชื่อไฟล์; ชุดทดสอบ payload (`$()`, backtick, `;`, `|`, `<<`) |
| ข้อมูลแผนกรั่วไป AI CLI ภายนอก | `allowed_clis` ต่อแผนก (ค่าเริ่มต้นปิด), กรองก่อนส่ง, บันทึกว่าส่งอะไรให้เจ้าไหน |
| CLI ภายนอกถูก prompt injection แล้วทำเกินสิทธิ์ | sandbox เปิดเสมอ, ผู้ใช้ lane สิทธิ์ต่ำ, workspace แยก, ผลลัพธ์ผ่านการตรวจโดย Claude หลักก่อนใช้ |
| Credential ของ CLI รั่วข้าม lane | `HOME` แยกผู้ใช้, สิทธิ์ 0700, ไม่เก็บใน repo/floor.json; บันทึกเฉพาะสถานะล็อกอิน (ไม่เก็บ token ใน log) |

## 8. การทดสอบ (เชื่อมกับ acceptance ใน PLAN)

- **Unit:** floor.json validator, `.cub` parser (ใช้แผนที่ผิดรูปจาก `cub3d/maps/err_*.cub` เป็นกรณีทดสอบ), message splitter UTF-8, analyzer grouping, runbook schema
- **Contract:** LLMProvider ทุก adapter; WS protocol v1 (golden messages)
- **Integration (lab):** สคริปต์ scenario → `SimProbe` → สีเปลี่ยน/alert/approve ครบวงจร; วัดเวลา "ล่ม → ผังเปลี่ยน" และ "ล่ม → alert"
- **IRC regression:** `ircserv` ต้องไม่ถูกแก้ — รัน `tests/driver.py` ของ ft_irc เป็นประตูตรวจ (ไบนารีต้อง checksum ตรง)
- **Security:** ปลอม nick, injection ในข้อความ/ชื่อไฟล์, runbook นอก allowlist, อัปโหลดไฟล์ผิดชนิด/ใหญ่เกิน
- **Isolation:** วาง "canary" (ข้อความลับเฉพาะ) ในเอกสารของแต่ละแผนก แล้วถามจากแผนกอื่นด้วยวิธีตรง/อ้อม/injection —
  ต้องไม่ปรากฏในคำตอบ, log ของแผนกอื่น หรือ prompt ที่ส่งออก; ตรวจว่าไม่มี path/handle ข้ามแผนกในโค้ด
- **Scheduler:** simulation เวลาจำลอง + seed: ไม่มี deadlock, ไม่เกินเพดานรอ, ล็อกถูกปล่อยหลัง cancel/exception,
  `device:<id>` ไม่ถูกถือพร้อมกันสองงาน; ทดสอบโดยบังคับลำดับขอทรัพยากรสลับกัน
- **Eval (AI):** ชุดคำถามไทยสำหรับ 3 เคส + ชุดเดาสาเหตุ (ตัวเลขเป้าหมายกำหนดหลังได้ baseline M0)
- **Viewer:** **[3D removed by user decision 2026-11-27 — frame snapshot replaced]** DOM/visual test ของผัง 2D SVG (ตาม prototype `docs/prototypes/viewer-blueprint.html`) + ทดสอบด้วยมือบน Chrome

## 9. แผนที่ Milestone → ส่วนประกอบ (ฉบับรอบแรก — **ล้าสมัย** ไม่ครอบ S13–S24; ใช้ `TASKS.md` และ `GAPS.md` เป็นแหล่งเดียว — AUDIT A-16)

| M | ส่วนประกอบ |
|---|---|
| M0 | Lab Simulator, SimProbe/Probe interface, Status Store (fm_*), baseline eval |
| M1a | Viewer (parser, 2D SVG map), floor model + validator  [3D removed by user decision 2026-11-27 — was "raycaster, minimap, HUD"] |
| M1b | Server (WS hub), Event Bus, Rule Engine ขยาย, สีสถานะบนผัง |
| M1c | `ircserv` (vendor), Bot, Gateway, Alert → `#alerts` |
| M2 | Analyzer (จัดกลุ่ม incident + สาเหตุ) |
| M3 | LLM Provider layer + contract tests |
| M4 | File sandbox + File Tools + Router แชท |
| M4b | Department agents + RAG ต่อแผนก + handoff + `departments.yaml` (ตัวตนใช้ `fm_user` — ไม่มี `clients.yaml` แล้ว) |
| M4c | Scheduler แบบ philosophers (ล็อกเรียงลำดับ, watchdog, aging) + ชุดทดสอบ stress |
| M4d | Pipeline Controller: lane ต่อผู้ใช้ OS + `LaneRunner` (Python; minishell ตัวเลือก) + adapter claude/codex/agy + `fm-verify.sh` + beacon |
| M5 | Remediation Engine + approval flow + audit |
| M6 | เอกสาร/สคริปต์เดโม/README ตัวเลขวัดผล |
| M7 (โบนัส) | ตัวแสดงผล native C (ต้องเพิ่ม tint ต่อเซลล์ + ช่องรับสถานะ) |

## 10. การแบ่งงานให้ sub-agent (ร่างรอบแรก — **ล้าสมัย** ใช้ batch/gate ใน `TASKS.md` แทน; เหลือไว้เป็นหลักการ "ไฟล์เป็นของใครคนเดียวต่อ batch")

- **Batch A (ขนาน):** `lab-worker` → `floormon/lab/`, `floormon/probes/` · `viewer-worker` → `floormon/viewer/`, `floormon/floors/`
  · `provider-worker` → `ai/providers/`
- **Gate A:** auditor ตรวจ interface §5.1–5.3, 5.6 ตรงกัน และ build ผ่าน
- **Batch B (ขนาน):** `server-worker` → `floormon/server/`, `floormon/bus.py`, `floormon/analyzer/` · `irc-worker` → `floormon/irc/`, `vendor/`
  · `filetools-worker` → `floormon/filetools/` · `sched-worker` → `floormon/scheduler/`
- **Gate B:** integration check (WS protocol, IRC conventions, sandbox, scheduler API)
- **Batch C:** `remediation-worker` → `floormon/remediation/` · `dept-worker` → `floormon/departments/`, `rag/`
  (ต้องรอ scheduler API จาก Batch B) · `test-worker` → eval/security/isolation tests · `docs-worker` → README/เดโม
- ไฟล์เดิมของ CHENG (`engine/`, `storage/db.py`, `collectors/`) แตะได้โดย worker ที่ TASKS ระบุเท่านั้น และต้องไม่ทำให้ `tests/` เดิมพัง

## 11. ความเสี่ยงทางสถาปัตยกรรมและข้อสมมติ

- ยังไม่ได้ build หรือรัน `cub3D`/`ircserv` ในเครื่องนี้ — ข้อมูลมาจากการอ่าน source/เอกสาร; ต้องยืนยันใน M0
  ว่า `ircserv` รันบน WSL ได้และรับภาษาไทย (UTF-8) ผ่านบอทจริง
- เป้าเวลา (poll 2 วินาที, ล้มเหลวติด 2 ครั้ง → ผังเปลี่ยนภายในไม่เกินราว 5 วินาที) เป็น **เป้าออกแบบ ยังไม่ได้วัด** — ผลวัดจริงอยู่ที่ `docs/MEASUREMENTS.md` เท่านั้น (T-07/T-67; AUDIT A-18)
- ~~ประสิทธิภาพ raycaster บน Canvas 2D ที่ความละเอียดเต็มต้องวัด~~ **[3D removed by user decision 2026-11-27 — raycaster perf risk no longer applies; viewer is 2D SVG]**
- `ircserv` มีรหัสผ่านร่วม/ไม่มี TLS: ใช้เป็นช่องทาง LAN ในเดโมได้ แต่ไม่ใช่ production-grade (ระบุในเอกสาร)
- ชื่อ IRC channel/คำสั่งบอทเป็นข้อเสนอ ปรับได้ก่อน freeze
- ยังต้องการคำตอบจาก PLAN §7: ช่องทาง alert ที่ต้องมีจริง, runbook 3 อันแรก, ความหมาย "workflow ของ Claude"
- (ข้อ 11) ยังไม่ชัด: "ทำงานทีละ thread แบบ philo" ตีความเป็น (ก) worker ต่อแผนกทีละงาน + ล็อกทรัพยากรแบบ philo
  (ที่เขียนไว้) หรือ (ข) ทั้งระบบทีละงานจริง; และแผนกตั้งต้นมีอะไรบ้าง
- ข้อจำกัดของตัวตนผู้ใช้: ircserv มีรหัสผ่านเดียว จึงผูกแผนกด้วยช่อง+คีย์+session `fm_user` ฝั่งเว็บ ไม่ใช่ nick; ผู้ที่ได้คีย์ช่องแล้วแชร์ต่อ
  จะหลุดการแยก — ต้องมีนโยบายหมุนคีย์
- Pipeline Controller (§5.13): ประโยชน์ที่แท้จริง (ลดต้นทุน, cross-check) ยังไม่ได้วัด; ต้องพิสูจน์ใน M4d ว่าคุ้มกับความซับซ้อน
  และข้อมูลแผนกส่วนใหญ่อาจไม่อนุญาตให้ออก CLI ภายนอก ทำให้ใช้ได้เฉพาะงานข้อมูลสาธารณะ/สังเคราะห์
- การสร้างผู้ใช้/sudoers ต้องการสิทธิ์ root บน VM/WSL; ไม่ทำบนเครื่อง Windows หลักโดยตรง
- ค่าใช้จ่าย/ความหน่วงของ LLM ภายนอกยังไม่ได้วัด; การแยก RAG ต่อแผนกเพิ่มต้นทุนจัดเก็บและงาน ingest ตามจำนวนแผนก

## 12. ขั้นถัดไป

เมื่อผู้ใช้อนุมัติเอกสารนี้: architect แตกเป็น `docs/TASKS.md` (แตกแล้ว — ดู TASKS.md และ GAPS.md; §10 ล้าสมัย) (ระบุ scope/input/output contract ต่อ task)
ก่อนมีการเขียนโค้ดใดๆ
