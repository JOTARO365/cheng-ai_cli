# AUDIT — สถาปัตยกรรม CHENG Floor Monitor (ก่อนเริ่มสร้าง)

วันที่: 2026-11-25 · ผู้ตรวจ: Claude (ทำหน้าที่ auditor แบบอ่านเอกสาร) · ขอบเขต: `ARCHITECTURE_FLOORMON.md` (เวอร์ชันที่มี §5.1–§5.28), เทียบกับ `SECURITY.md`, `TASKS.md`, `GAPS.md`, และโค้ดเดิมที่อ่านแล้ว (§5.27)

**ข้อจำกัดของการตรวจนี้:** ตรวจจากเอกสารเท่านั้น ไม่มีโค้ดใหม่ให้รันหรือทดสอบ; ไม่ได้อ่านเอกสารทุกบรรทัดของ §5.22–§5.27 ซ้ำในรอบนี้ (เขียนเองในเซสชันนี้); ข้อ "ตัวเลข/พฤติกรรมของ WSL/Google/LINE/Teams" ที่อ้างมาจากการอ่านเครื่อง/ค้นเว็บ ณ วันนี้ และอาจเปลี่ยน; รายการอาจไม่ครบ

ระดับ: **H** = ขัดกันเองหรือเปิดช่องความปลอดภัย แก้ก่อนลงมือสร้างส่วนที่เกี่ยว · **M** = ช่องว่างที่จะทำให้ต้องรื้อภายหลัง · **L** = ความเรียบร้อยของเอกสาร

## ข้อผิดพลาด/ข้อขัดแย้ง

| ID | ระดับ | พบอะไร | หลักฐาน (ในเอกสาร) | ผลถ้าไม่แก้ | ทางแก้ที่เสนอ |
|---|---|---|---|---|---|
| A-1 | H | **มีสองระบบอนุมัติที่ขัดกัน:** D7/§5.8/§5.15/§6.1 ให้ `!approve` ใน IRC โดยผู้มี `+o` อนุมัติ แต่ SECURITY §4 และ §5.25 (SEC-1) ให้อนุมัติบน UI ที่ล็อกอิน Google ผูก hash ของพารามิเตอร์ | D7 (บรรทัด ~68), §5.8 (~196), §5.15 (~369), §6.1 (~730) เทียบ §5.25 | ผู้พัฒนาสร้างทางลัดผ่าน IRC ที่ไม่มี hash/ตัวตนที่ยืนยันแล้ว → ข้ามรั้ว SEC-1/SEC-2 ทั้งหมด (ircserv ใช้รหัสผ่านร่วม ไม่มีตัวตนจริง) | ให้ `fm_approval` (UI) เป็นทางเดียว; `!approve` ใน IRC เหลือแค่ลิงก์/แจ้งว่ามีคำขอรอ ไม่มีผลอนุมัติ; แก้ D7, §5.8, §5.15, §6.1 |
| A-2 | H | **มีสองระบบตัวตน:** D13/§5.9 ใช้ token ใน `clients.yaml` + ช่อง IRC ต่อแผนก แต่ S18/§5.21 ใช้ Google + `fm_user` | D13, §5.9, §5.5 `hello{token}` เทียบ §5.21 | แผนก/สิทธิ์ขัดกันได้, ผู้ใช้สองแหล่ง, token แชร์รั่ว | `fm_user` เป็นแหล่งเดียว (role+dept); WS ใช้ session cookie ที่ได้จาก Google login (ตรวจ Origin) ไม่ส่ง token ใน `hello`; IRC ผูกกับ `fm_user` ด้วยรหัสครั้งเดียวผ่าน UI และเป็นช่องแจ้ง/ถามเท่านั้น |
| A-3 | H | **การตัดสินโซนจาก IP ต้นทาง TCP ใช้ไม่ได้ภายใต้ WSL2 โหมด NAT:** การเชื่อมต่อจาก LAN ผ่าน port forward จะเห็นเป็นที่อยู่ของโฮสต์/เกตเวย์ ไม่ใช่ IP จริงของไคลเอนต์ และ "ผูก 127.0.0.1" ทำให้เครื่องอื่นเข้าไม่ได้ | §5.15 ข้อ 1 เทียบ การตัดสินใจใช้ WSL | Access Gate/โซนตัดสินผิดทั้งหมด (ทุกคนดูเป็นโซนเดียว) | ระบุเป็นข้อกำหนด: ฟีเจอร์โซนต้องใช้ WSL โหมด mirrored networking หรือ Linux จริงที่เห็น IP ต้นทางถูก; ทดสอบก่อนอ้างว่าทำงาน (ใน T-65/T-14); ถ้าทำไม่ได้ ให้ปิดฟีเจอร์โซนและเขียนว่าไม่รองรับบนโหมดนั้น |
| A-4 | H | **"lane" ชนกันสองความหมาย:** (ก) lane ของ AI CLI ใน §5.13 (minishell ต่อ OS user สำหรับ claude/codex/agy) (ข) executor lane ใน §5.25 (ถือ credential ทำการกระทำ: accounts/workspace_rw/notify) | §5.13 เทียบ §5.25 | ผู้ลงมือสับสน/ผสมสองอย่าง → AI CLI ที่ประมวลผลข้อความผู้ใช้อาจได้ credential ของ executor | ตั้งชื่อแยก: `cli-lane` กับ `action-executor`; ห้ามใช้ OS user ร่วมกัน; เขียนตารางว่าใครถืออะไร (ดูข้างล่าง) |
| A-5 | H | **ไม่ได้ระบุว่า `claude -p` (claude_cli) รันด้วย OS user ใด:** ถ้ารันด้วย user ของ control plane จะอยู่ใน user เดียวกับ DB role `fm_control` (อ่าน/เขียนทั้งหมด) และไฟล์ล็อกอินของเจ้าของ | §5.6, T-05 | โมเดลที่ประมวลผลข้อความไม่น่าเชื่อถือรันในสิทธิ์เดียวกับระบบหลัก; CLI ที่ถูกหลอกเข้าถึง DB ได้ | รัน `claude_cli` ใน `cli-lane` ของ user แยก (`fm-claude`) ที่ไม่มีสิทธิ์ DB/ไม่เห็น socket executor; control plane ส่งข้อความผ่านไฟล์/stdin และรับผลเป็น JSON ที่ validate แล้วเท่านั้น |
| A-6 | H | **การแยกข้อมูลแผนก (D11) ทำ "โดยโครงสร้าง" แต่ agent ทุกแผนกอยู่ใน process เดียวกัน** ที่ถือ handle/ดัชนีทุกแผนก — เป็นข้อตกลงในโค้ด ไม่ใช่เส้นแบ่งของระบบปฏิบัติการ/ฐานข้อมูล | D11, §5.11 ข้อ 1–2, §5.26 RLS (ตั้ง `fm.dept` โดย control plane เอง) | ช่องโหว่ในโค้ดเครื่องมือ/injection อาจอ่านดัชนีแผนกอื่นได้ ขัดกับคำสั่ง "รั่วไม่ได้โดยโครงสร้าง" | ข้อเสนอ: worker ต่อแผนกเป็น process แยก (user/DB role/โฟลเดอร์ RAG ของตัวเอง) หรืออย่างน้อยเขียนในเอกสารว่าเป็นการแยกระดับโค้ด + RLS เป็นชั้นเสริม แล้วเลือกตามผลทดสอบ canary; ตัดสินก่อนเริ่ม M4b |
| A-7 | M | **ความหมายการทำซ้ำของ action ไม่ชัด (at-most/at-least-once):** `used_ts` ถูกตั้งก่อนทำ (§5.25) แต่ถ้าล้มหลังตั้งก่อนทำจริง การกระทำหาย; ถ้า state machine resume (§5.20) อาจสั่งซ้ำ | §5.20, §5.25, §5.26 | บัญชีถูกระงับสองครั้ง/ไม่ถูกระงับเลยโดยไม่มีใครรู้ | กำหนดสถานะ `approved → executing → done/failed` พร้อม idempotency key ใน executor; บันทึกผลลง `fm_approval_result`; resume ตรวจผลก่อนสั่งใหม่ |
| A-8 | M | **Event bus ใน process ไม่ทนล้ม:** เหตุเกิด→เขียนสถานะ→ปล่อย event→แจ้งเตือน ถ้า process ตายกลางทาง alert หาย | D8, §6.1 | alert หายเงียบ | ใช้แพตเทิร์น outbox: บันทึก alert ก่อน (ตารางเดิมมี `alerts.sent` อยู่แล้ว) แล้วตัวส่งอ่านและ retry; test kill กลางทาง |
| A-9 | M | **ไม่มีงบ backpressure/พายุ event:** switch หลักล่ม → หลายร้อย event; client WS ช้า; คิว analyzer | §5.5, §6.1 | หน่วยความจำโต/หน้าจอค้าง | คิวมีขอบเขต, รวม event ต่อ incident, ตัด client ที่ช้าเกินเกณฑ์, วัดใน T-67 |
| A-10 | M | **เส้นทางเข้าของ collector ฝั่ง Windows ไม่ได้ออกแบบ:** `eventlog` ใช้ pywin32 ต้องรันบน Windows แต่ control plane อยู่ใน WSL — ข้อมูลเข้าอย่างไร ยืนยันตัวตนอย่างไร | §5.27 | เปิดช่องรับ event ที่ไม่มี auth = ช่องปลอม incident | กำหนด endpoint ingest ที่ผูกด้วยกุญแจต่อ collector + ตรวจรูปแบบ + rate limit; จัดเป็นขอบเขตความเชื่อถือใหม่ใน SECURITY |
| A-11 | M | **งบทรัพยากรเครื่อง WSL ไม่ได้คำนวณ:** RAM ที่ WSL เห็น ~3.7 GB ต้องรองรับ PostgreSQL + Python + (ตัวเลือก) Ollama + CLI + เบราว์เซอร์ฝั่ง Windows | §5.26 ข้อสมมติ | OOM/ช้า ทำให้สรุปผลวัดผิด | ตั้ง `.wslconfig` และวัดการใช้หน่วยความจำใน T-65/T-67 ก่อนสรุปความเร็ว; ไม่ใช้ Ollama ขนาดใหญ่บนเครื่องนี้โดยไม่วัด |
| A-12 | M | **Bootstrap token พิมพ์ที่ console** — ภายใต้ systemd จะไปอยู่ใน journal (log) ซึ่งขัดกับกฎ "ไม่มี secret ใน log" | §5.14 ข้อ 1, §5.21 | token รั่วทาง log | สร้าง token เขียนลงไฟล์สิทธิ์ 0600 ที่เจ้าของอ่านครั้งเดียวแล้วลบ ไม่ print ลง stdout ของบริการ |
| A-13 | M | **จุด audit สองที่:** SECURITY §7 เป็นไฟล์ hash chain + สำเนาแยก ส่วน §5.26 เป็นตาราง PostgreSQL append-only | SECURITY §7 เทียบ §5.26 | ไม่รู้อะไรเป็นหลักฐาน | เลือกอย่างเดียว: ตาราง `fm_audit` เป็นแหล่งหลัก (hash chain ในแถว) + ตรึง head ออกนอกเครื่อง; ไฟล์เป็นตัวสำรองเท่านั้น |
| A-14 | M | **Scheduler ถือล็อกในหน่วยความจำ** (philosophers §5.12) — เมื่อ process ตายล็อกหาย/อุปกรณ์ถูกสองงานแก้พร้อมกันหลัง restart | §5.12 กฎ 7 | `device:<id>` ซ้อนกันหลังล้ม | ล็อกแบบ lease ในฐานข้อมูล (หมดอายุเอง) สำหรับทรัพยากรที่มีผลภายนอก; ล็อกในหน่วยความจำสำหรับ `llm_slot` ได้ |
| A-15 | L | แผนภาพ §2 และตาราง §2 ล้าสมัย: ไม่มี Store ใหม่/Executor/Approvals/Connector/Supervisor/Analyst; ยังเขียน LINE และ `ollama|claude|openai` | §2 | ผู้อ่านใหม่เข้าใจผิด | วาดแผนภาพรวมใหม่ 1 รูป (T-68) แล้วให้ §5.x เป็นรายละเอียด |
| A-16 | L | §9 (milestone) และ §10 (batch ของ sub-agent) ไม่ตรงกับ TASKS.md ปัจจุบัน (ไม่มี S13–S24, T-38..T-67) | §9, §10 | ผู้วางงานใช้ข้อมูลผิด | ลบ §9/§10 หรือชี้ไปที่ TASKS.md เป็นแหล่งเดียว |
| A-17 | L | ลำดับ D16/D17 สลับ, ไม่มี D18 (ภาษา: Python+JS) ทั้งที่คุยกันแล้ว, ส่วนหัวเอกสารยังเขียนวันที่ 2026-11-24 | §3, หัวเอกสาร | | เติม D18 (รอผู้ใช้ยืนยัน) และปรับหัวเอกสาร |
| A-18 | L | ข้อความ "เป้า ~5 วินาที" ซ้ำหลายที่และเป็นเป้า ไม่ใช่ผลวัด — ถูกต้องตามเดิมแต่ควรอ้างแหล่งเดียว | §11, T-07 | | อ้างถึง `docs/MEASUREMENTS.md` ที่เดียว |

## ตารางแยกบทบาทที่ควรใช้ (แก้ A-4/A-5)

| ตัวทำ | OS user | ถือ | ห้ามเห็น |
|---|---|---|---|
| control plane (FastAPI, bus, rules, state machine) | `fm-core` | DB role `fm_control`, กุญแจเซ็นคำขอ | credential ของ API ภายนอก, ไฟล์ล็อกอิน CLI |
| `cli-lane` (claude/codex/agy ผ่าน minishell หรือ Python) | `fm-claude`, `fm-codex`, `fm-agy` | ล็อกอินของ CLI นั้นเท่านั้น | DB, socket ของ executor, โฟลเดอร์แผนกอื่น |
| `action-executor` ต่อชนิด | `fm-exec-accounts`, `fm-exec-workspace`, `fm-exec-notify` | credential ของชนิดนั้น, role `fm_exec_*` (อ่าน `fm_approval`) | LLM/ไลบรารี parser, ข้อความผู้ใช้ดิบ |
| `parse_worker` | `fm-parse` | ไม่มี | เครือข่าย, credential, DB |
| viewer/ผู้ใช้ | เบราว์เซอร์ | session cookie | ทุกอย่างข้างบน |

## สิ่งที่ตรวจแล้วไม่พบปัญหา (ณ ระดับเอกสาร)
- กฎ "LLM เสนอ โค้ดตัดสิน" สอดคล้องกันใน §5.7, §5.14, §5.20, §5.25
- `Store`/`Probe`/`Connector`/`Provider` ใช้แพตเทิร์น interface + Sim เดียวกัน
- โครงสร้าง floor.json/building.json/Event schema/WS protocol ไม่ขัดกันเอง (ยกเว้น `hello{token}` ใน A-2)

## สถานะการแก้ (อัปเดต 2026-11-25 หลังแก้เอกสาร — **ผู้แก้ตรวจเอง รอ auditor อิสระตรวจซ้ำก่อนปิด**)

| ID | สถานะ | แก้ที่ไหน | ที่ยังเหลือ |
|---|---|---|---|
| A-1 | แก้ในเอกสารแล้ว | AF D7, §5.8 (ตาราง+ข้อความ), §5.15, §5.16, §6.1, §7; SECURITY §2/§4/§7; PLAN S14; TASKS T-08/T-13 | ต้องมีโค้ดที่ทำให้ `!approve` ไม่มีผล (T-08 test) |
| A-2 | แก้ในเอกสารแล้ว | AF D13, §5.5 (`hello` ไม่มี token), §5.9, §5.11 ข้อ 5, §9; SECURITY §4 | T-42 ต้องรองรับ session cookie + ผูก IRC ด้วยรหัสครั้งเดียว |
| A-3 | แก้ในเอกสารแล้ว (เป็นเงื่อนไข) | AF §5.15 ข้อ 4; TASKS T-13, T-65; SECURITY | **ยังไม่รู้ว่า WSL2 mirrored networking ทำงานบนเครื่องผู้ใช้ไหม — ต้องทดสอบใน T-65** |
| A-4 | แก้ในเอกสารแล้ว | AF §2.1 (ตารางบทบาท), §5.13 (หมายเหตุคำศัพท์); T-63 test | |
| A-5 | แก้ในเอกสารแล้ว | AF §5.6, §2.1; SECURITY | T-05 ต้องทำตาม (spike ต้องรันใน `fm-claude`) |
| A-6 | แก้ในเอกสารแล้ว **โดยแสดงระดับ 1/2 ตรงๆ** ไม่ได้ตัดสินแทนผู้ใช้ | AF D11, §5.11 (ระดับการแยก); TASKS T-70 | **ผู้ใช้ต้องเลือกค่าเริ่มต้น** (ข้อเสนอ: ระดับ 1 สำหรับเดโม, 2 สำหรับ confidential) |
| A-7 | แก้ในเอกสารแล้ว | AF §5.25 ค2, §5.26 role; TASKS T-61, T-63 | |
| A-8 | แก้ในเอกสารแล้ว | AF §5.25 ฌ; TASKS T-07 | |
| A-9 | แก้ในเอกสารแล้ว | AF §5.25 ญ; TASKS T-07, T-67 | |
| A-10 | แก้ในเอกสารแล้ว | AF §5.25 ฎ; SECURITY | |
| A-11 | แก้ในเอกสารแล้ว (เป็นข้อกำหนดวัด) | AF §5.26; TASKS T-65 | ยังไม่ได้วัด |
| A-12 | แก้ในเอกสารแล้ว | AF §5.14 ข้อ 1; SECURITY §4 | |
| A-13 | แก้ในเอกสารแล้ว | AF §5.26; SECURITY §7 | |
| A-14 | แก้ในเอกสารแล้ว | AF §5.12 กฎ 7 | |
| A-15 | แก้ในเอกสารแล้ว | AF §2.1 (แผนภาพ+ตารางใหม่), §2.2 (ภาพเก่าติดป้ายล้าสมัย, แก้ LINE/provider ในภาพ) | |
| A-16 | แก้ในเอกสารแล้ว | AF §9, §10 ติดป้ายล้าสมัยและชี้ไป TASKS/GAPS | ไม่ได้ลบเนื้อหาเก่า |
| A-17 | แก้แล้ว | AF D16/D17 เรียงใหม่, D18 เพิ่ม; **ผู้ใช้ยืนยัน D18 (Python + JS) และ D19 (UI = HTML+CSS+JS ล้วน + PWA) เมื่อ 2026-11-26** | — |
| A-18 | แก้ในเอกสารแล้ว | AF §11 ชี้ `MEASUREMENTS.md` | |

**ข้อผิดพลาดใหม่ที่พบระหว่างแก้:** ไม่มีใหม่ แต่พบว่าส่วนหนึ่งของ AUDIT เองต้องอ่านเอกสารที่ตัวเองเขียน — จึงต้องการผู้ตรวจอิสระ (agent `auditor`) ตรวจซ้ำก่อนปิด

**งานต่อ:** T-68 (WIP — รอตรวจซ้ำ), T-69 (เครื่องมือ), T-70 (ตัวเลือก)

---

## Re-audit T-68 2026-11-25 (auditor อิสระ — ไม่เชื่อตารางสถานะข้างบน ตรวจเองจาก grep/อ่าน)

**วิธีตรวจ:** อ่าน `ARCHITECTURE_FLOORMON.md` (AF) ทั้งไฟล์ 879 บรรทัด, `TASKS.md` ทั้งไฟล์, `SECURITY.md` ทั้งไฟล์, `GAPS.md` ทั้งไฟล์, grep `PLAN.md`; grep คำ `!approve|clients.yaml|token|console|lane|fm-main|127.0.0.1` ทุกไฟล์ใน docs ที่ระบุ · **ข้อจำกัด:** ตรวจเอกสารเท่านั้น ไม่มีโค้ด/เทสต์ให้รัน; เลขบรรทัดอ้าง ณ เวลาตรวจ; ไม่ได้อ่าน PLAN ทุกบรรทัด (grep เท่านั้น)

**สรุป:** PASS 10 · PARTIAL 6 · FAIL 2 · ข้อใหม่ A-19..A-28 (H 2, M 3, L 5) → **ยังปิด T-68 ไม่ได้** (acceptance ของ T-68 ที่ TASKS:332 "ทุกการอ้าง lane ระบุชนิด" ไม่ผ่าน)

### ผลต่อข้อ

| ID | ผล | หลักฐาน |
|---|---|---|
| A-1 | **PARTIAL** | แก้แล้ว: AF:97 (D7 UI เท่านั้น), AF:223, AF:226 (`!approve` ไม่มีผล, `+o` ไม่ใช่ตัวอนุมัติ), AF:407 (§5.15), AF:780 (§6.1), AF:802 (§7), SECURITY:27, :55, PLAN:68, TASKS:168 (T-08 acceptance), TASKS:206 (T-13). **ค้าง:** AF:518 (§5.20 state machine) "ขั้นรออนุมัติ = สถานะพักที่ปลุกด้วยการอนุมัติจาก UI/Access Gate เท่านั้น **(ไม่ใช่ข้อความ IRC อย่างเดียว)**" — ถ้อยคำนี้อ่านได้ว่า IRC เป็นส่วนหนึ่งของการปลุก ขัดกับ D7 ตรงจุดที่ resume ทำงานจริง |
| A-2 | **PARTIAL** | แก้แล้ว: AF:103 (D13), AF:194 (`hello{floor_id}` + session cookie), AF:231 (§5.9), AF:265, AF:839, SECURITY:52. **ค้าง (แหล่ง token เดิมยังอยู่):** AF:804 "gateway เป็นจุดตรวจ token"; AF:808 "ผูก 127.0.0.1; token"; AF:869 §11 "ผูกแผนกด้วยช่อง+คีย์+โทเคนเว็บ"; SECURITY:63 "token ต่อเซสชัน"; TASKS:142 (T-07 output) "ผูก `127.0.0.1` ค่าเริ่มต้น + token"; TASKS:167 (T-08 gateway) "ตรวจ token" — T-08 input (TASKS:166) ไม่มี §5.21/`fm_user` และ T-08 อยู่ Batch B ขณะ `fm_user` อยู่ใน T-42 รอบ 3 → worker ทำตาม D13 ไม่ได้ (ดู A-21) |
| A-3 | **PARTIAL** | แก้แล้ว: AF:398 (§5.15 ข้อ 4), TASKS:206 (T-13 เงื่อนไข), TASKS:324 (T-65 acceptance), SECURITY:62. **ค้าง:** (1) AF:398 อ้างทดสอบใน "T-14/T-65" แต่ T-14 (TASKS:208) เป็นงาน viewer ไม่มี acceptance เลย; ตัวตัดสินโซนจริงคือ **T-12** (TASKS:204–205) ซึ่ง **ไม่มี** เงื่อนไขเห็น IP จริง (2) AF:808, SECURITY:63, TASKS:142 ยังกำหนด "ผูก 127.0.0.1 ค่าเริ่มต้น" — ผู้ใช้ LAN เข้าไม่ได้เลย ฟีเจอร์โซนต้องมี listener ฝั่ง LAN แต่ไม่มีเอกสารใดกำหนด (bind ไหน, TLS/reverse proxy, รายการ proxy ที่เชื่อ `X-Forwarded-For` ที่ AF:395 พูดถึง) |
| A-4 | **FAIL** | ตารางและคำศัพท์มีที่ AF:39–47, AF:305, TASKS:267 (test แยก OS user). **แต่ขัดกันตรงๆ:** AF:549 (§5.21) "**executor lane แยก (Pipeline Controller §5.13, OS user แยก)** เป็นผู้เรียก API จริง" และ AF:642 (§5.24) "executor lane (§5.13) เรียก API", AF:643 "Credential อยู่ใน executor lane" — ชี้ action-executor ไปที่ §5.13 (cli-lane) ซึ่งเป็นความสับสนที่ A-4 เตือนไว้พอดี. "lane" ไม่ระบุชนิดอีก: AF:673–674 (§5.25 ค "lane นั้น", "คนละ lane/OS user"), AF:703, AF:705 (`fm_exec_<lane>`), SECURITY:56, :59, :60, PLAN:101, TASKS:263/267 (T-63 "lane `notify`"), TASKS:285 (T-44), TASKS:313 (T-56), TASKS:323 (T-65) → acceptance T-68 (TASKS:332) ไม่ผ่าน |
| A-5 | **FAIL** | AF:202 (§5.6) "รันใน `cli-lane` ของ `fm-claude` **เท่านั้น**" และ AF:42, SECURITY:62 ตรงกัน. **ขัด:** SECURITY:48 "รันใน lane/ผู้ใช้ OS แยก**เมื่อทำ M4d**"; TASKS:81 (T-05) "ผูกกับ M4d: **เมื่อมี lane `fm-claude` ให้ย้าย**การเรียกไปอยู่ใน lane" → T-05 (Batch A) จะสร้าง `claude_cli` ที่รันด้วย user ของเจ้าของ/control plane ก่อน ซึ่งคือปัญหาเดิมของ A-5; T-05 acceptance (TASKS:75) ไม่มีข้อ OS user. ตารางสถานะ (AUDIT:55) บอกว่า "T-05 ต้องทำตาม" แต่ T-05 ไม่ถูกแก้. นอกจากนี้กลไกที่ `fm-core` สั่ง process ใน `fm-claude` ไม่ถูกนิยาม (ดู A-19) |
| A-6 | PASS | AF:101 (D11 อ้างระดับ 1/2), AF:272–275 (ระดับ 1 เขียนตรงว่า "ไม่ใช่ระดับ OS… ห้ามเขียนว่ารั่วไม่ได้"), AF:710 (RLS = ชั้นเสริม), TASKS:336–337 (T-70 รายงานผลแยกระดับ). ค่าเริ่มต้นยังรอผู้ใช้ (บันทึกที่ AUDIT:56) — ไม่ใช่ข้อบกพร่องของเอกสาร. หมายเหตุ L ดู A-28 |
| A-7 | PASS | AF:677–679 (§5.25 ค2 สถานะ `approved→executing→done/failed/unknown`, `fm_approval_result` idempotency key, `idempotent: true|false`, resume อ่านผลก่อนสั่ง), AF:705 (role executor INSERT `fm_approval_result`), TASKS:263 (T-61), TASKS:267 (T-63 kill กลางทาง), TASKS:274 (T-38 resume ไม่ทำซ้ำ) |
| A-8 | PASS | AF:691 (§5.25 ฌ `fm_outbox` ในทรานแซกชันเดียว + test kill), AF:779 (§6.1 ผ่าน outbox), TASKS:143 (T-07 acceptance). หมายเหตุ: ตารางนี้ไม่มี task ใดถือ migration (ดู A-23) |
| A-9 | PASS | AF:693 (§5.25 ญ คิวมีขอบเขต, ตัด client ช้า, ทิ้งเฉพาะ event ที่ snapshot แทนได้), TASKS:143 (T-07 ทดสอบ 100 อุปกรณ์) |
| A-10 | PASS | AF:695 (§5.25 ฎ HMAC+nonce ต่อ collector, allowlist ชนิด, schema, rate limit, localhost), SECURITY:62, TASKS:143. หมายเหตุ: collector ฝั่ง Windows → `localhost` ของ control plane ใน WSL พึ่ง localhostForwarding/mirrored ซึ่งยังไม่มี task ทดสอบ (รวมไว้ใน FX-4) |
| A-11 | PASS | AF:724 (ข้อกำหนด `.wslconfig` + งบหน่วยความจำ), TASKS:324 (T-65 acceptance) — ยังไม่ได้วัดตามที่ระบุ |
| A-12 | **PARTIAL** | แก้แล้ว: AF:372 (§5.14 ไฟล์ 0600 ไม่ print), SECURITY:53. **ค้าง:** AF:535 "bootstrap token **ที่ console**", AF:544 "token ครั้งเดียว**ที่ console**" (§5.21 ขัด §5.14); T-20 acceptance (TASKS:193) ไม่ตรวจว่า token ไม่ลง stdout/journal และไฟล์เป็น 0600 |
| A-13 | **PARTIAL** | แก้แล้ว: AF:708 (`fm_audit` แหล่งเดียว + ตรึง head), SECURITY:86. **ค้าง:** T-36 (TASKS:257–258) ยังเป็น "hash chain + **ส่งสำเนาแยก**", acceptance "แก้/ลบ**บรรทัดกลางไฟล์**ถูกตรวจพบ" (สัญญาแบบไฟล์), scope `floormon/audit_log/**` ไม่มี migration ของ `fm_audit` และไม่อ้าง AF §5.26 → contract ของ task ไม่ตรงกับสถาปัตยกรรม |
| A-14 | PASS | AF:296 (§5.12 กฎ 7 lease ใน DB สำหรับ `device:*`/`account:*`). หมายเหตุ: ไม่มีตาราง lease ใน §5.26 และ scheduler (M4c) ยังไม่แตก task — ต้องใส่ตอนแตก (FX-8) |
| A-15 | PASS | AF:22–47 (แผนภาพ+ตารางใหม่), AF:49 (§2.2 ติดป้ายล้าสมัย), AF:60 (IRC/Email ไม่มี LINE). หมายเหตุ L: Analyst (§5.16) ไม่ปรากฏในภาพ; §4 โครงโฟลเดอร์ไม่ได้อัปเดต (A-25) |
| A-16 | PASS | AF:828, AF:846 ติดป้ายล้าสมัยชี้ TASKS/GAPS. หมายเหตุ L: AF:878 (§12) ยังบอก "แตกเป็น TASKS ตาม §10" |
| A-17 | **PARTIAL** (รอผู้ใช้ ไม่ใช่ความผิดเอกสาร) | AF:106–108 D16→D17→D18 เรียงถูก; AF:108 D18 "เสนอ — รอผู้ใช้ยืนยัน"; AF:4 หัวเอกสารมี "แก้ล่าสุด 2026-11-25". ปิดได้เมื่อผู้ใช้ยืนยัน D18 |
| A-18 | PASS | AF:862 (§11 ชี้ `docs/MEASUREMENTS.md` ที่เดียว), TASKS:143 (T-07 "เป้า ไม่ใช่ผลวัด"), TASKS:327 (T-67 ห้ามตัวเลขลอย) |

### ข้อใหม่ที่พบ (เกิดจาก/เผยระหว่างการแก้)

| ID | ระดับ | พบอะไร | หลักฐาน |
|---|---|---|---|
| A-19 | **H** | **ตัวตน OS ของ "Claude หลัก/control plane" มีสองชื่อ และกลไกเรียก cli-lane ไม่ถูกนิยาม:** §2.1 ใช้ `fm-core` แต่ D15 และ §5.13 ใช้ `fm-main` (+ กลุ่ม `fm-ops`) ที่ถือ sudoers allowlist เพื่อรัน `fm-lane-<tool>`; ตาราง §2.1 ไม่มี `fm-main` เลย → ไม่รู้ว่า `fm-core` (ซึ่งถือ DB role `fm_control` + กุญแจเซ็น executor) ถือ sudo ไปยัง lane ด้วยหรือไม่ ถ้าใช่ = control plane ที่ถือกุญแจ executor สั่ง process ใน lane ได้ (ขยายพื้นผิว), ถ้าไม่ = ไม่มีทางเรียก `claude_cli` ตาม §5.6 | AF:105, AF:315, AF:347, AF:349 vs AF:27, AF:41 |
| A-20 | **H** | **ลำดับพึ่งพาขาด:** T-02 (Batch A, ต้องเสร็จก่อน Gate A) "พึ่งพา: T-65" แต่ T-65 อยู่ท้ายไฟล์ในหมวด connector, "ลงมือได้เมื่อผู้ใช้สั่ง + sudo", ไม่อยู่ในกราฟพึ่งพา และไม่อยู่ในแกนเดโมของ GAPS → Batch A เริ่มไม่ได้ตามเอกสาร หรือ worker จะข้าม T-65 | TASKS:50, TASKS:323, TASKS:341–345 (ไม่มี T-65), GAPS:26–30 |
| A-21 | M | **contract ของ T-07/T-08 ไม่ตรงสถาปัตยกรรมหลังแก้:** T-07 input "`storage/db.py` fm_*" (D17 ย้ายเป็น `floormon/store/` จาก T-02); T-07 output "127.0.0.1 + token"; T-08 gateway "ตรวจ token" ไม่มี input §5.21 และไม่มีพึ่งพา T-42/T-35 ทั้งที่ AF §5.9 บังคับตรวจ session `fm_user` | TASKS:141, :142, :166–167 vs AF:73, AF:231 |
| A-22 | M | SECURITY §8b ระบุฟีเจอร์ที่ทำให้เกิดการกระทำจริงเป็น "T-40, T-44, **T-14**, T-57 write" — T-14 เป็น viewer แสดงโซน; ควรเป็น T-13 (Access Gate) → รั้ว "ห้ามเริ่มก่อน T-61..T-63" ไปคุมผิด task | SECURITY:100 vs TASKS:206, :208 |
| A-23 | M | **ไม่มี task ใดได้ scope เขียน migration ของตารางที่การแก้เพิ่ม:** `fm_outbox` (T-07 scope ไม่มี `floormon/store/**`), `fm_user` (T-42 scope `floormon/auth/google/**` เท่านั้น), `fm_audit` (T-36 scope `floormon/audit_log/**`), ตาราง lease (§5.12 — ไม่มี task); ขณะที่ T-18/T-50/T-54/T-61 ได้ "`floormon/store/**` (migration ใหม่เท่านั้น)" → worker ต้องเขียนนอก whitelist หรือทำไม่ได้ | TASKS:140, :281, :257, :219, :262 vs AF:691, AF:534, AF:708, AF:296 |
| A-24 | L | ถ้อยคำ §5.20 ทำให้ IRC ดูเป็นส่วนหนึ่งของการปลุกขั้นรออนุมัติ (รายละเอียดใน A-1) | AF:518 |
| A-25 | L | §4 "โครงสร้างโฟลเดอร์ (ขอบเขตที่แต่ละงานแตะได้)" ไม่มีโฟลเดอร์ที่ task ใช้จริง (`floormon/approvals`, `authz`, `executor`, `auth`, `gate`, `sandbox`, `orchestrator`, `audit_log`, `connectors` ฯลฯ); §2.2 ยังวาง executor/audit ไว้ใต้ `floormon/remediation/` ขัด T-63 (`floormon/executor`) และ T-36 | AF:110–131, AF:83 vs TASKS:260–266, :257 |
| A-26 | L | GAPS ระบุเครื่องมือล็อกอินเป็น "Google OIDC, **Google Groups**" ขัด AF §5.21 ที่ตัดสินไม่พึ่ง Groups | GAPS:46 vs AF:533 |
| A-27 | L | จำนวนชนิด executor ไม่ตรง: §2.1 มี 3 (`accounts/workspace/notify`) แต่ §5.25 ค และ T-63 มี 4 (`+readonly_probe`); §5.26 ไม่มี role `fm_dept_<id>` ของระดับแยก 2 (มีแค่ใน §2.1/T-70) | AF:43, AF:674, TASKS:266, AF:705 vs AF:45, TASKS:336 |
| A-28 | L | **ขอบเขตการแก้ของ T-68 ล้ำ whitelist:** T-68 scope = "`ARCHITECTURE_FLOORMON.md`, `SECURITY.md` เท่านั้น (ไม่แตะ PLAN scope)" แต่ตารางสถานะบันทึกว่าแก้ PLAN S14 และ TASKS T-07/T-08/T-13/T-61/T-63/T-65 ด้วย (ถ้อยคำ PLAN:68 ไม่เปลี่ยน scope และ architect เป็นเจ้าของ TASKS ตามกติกา — แต่ task entry ควรบันทึกว่าขยาย scope); T-68 ยังระบุว่าแก้ "A-1..A-6, A-12..A-18" ขณะที่ A-7..A-11 ก็ถูกแก้ด้วย | TASKS:331, AUDIT:51, :57–61 |

### Integration gate (เอกสาร → พร้อมเริ่มสร้างหรือยัง)
- build/test: ไม่มีโค้ด — N/A
- contract ระหว่างเอกสาร: **ไม่ผ่าน** (A-2, A-4, A-5, A-13, A-19, A-21, A-23)
- scope ของผู้แก้: ล้ำ whitelist ที่ประกาศ (A-28, ระดับ L)
- **ผล: ปิด (CLOSED)** — ไม่ควรเริ่ม T-00/Batch A จนกว่า FX-1..FX-3 และ FX-7 ผ่าน และ auditor ตรวจซ้ำ

### งานแก้ที่เสนอ (ยังไม่เพิ่มใน TASKS.md ตามคำสั่ง — ให้ architect เพิ่ม)

| FX | ปิดข้อ | สาเหตุราก | สิ่งที่ต้องทำ | agent / scope |
|---|---|---|---|---|
| FX-1 | A-4, A-19, A-27 | แก้ศัพท์เฉพาะใน §2.1/§5.13 แต่ไม่ได้ grep แทนทั้งเอกสาร และไม่ได้กำหนดตัวตนของ orchestrator ให้ตรงกับ control plane | เลือกชื่อเดียว (`fm-core` หรือ `fm-main`) และนิยามกลไกเรียก cli-lane (sudoers wrapper / lane daemon ผ่าน socket) ในตาราง §2.1; แทน "executor lane"/"lane" ที่หมายถึง executor ทั้งหมดเป็น `action-executor` (AF:549, :642–643, :673–674, :703–705; SECURITY:56, :59, :60; TASKS T-44/T-56/T-63/T-65); ลบการอ้าง §5.13 ในฐานะที่อยู่ของ executor; ทำรายการชนิด executor ให้ตรงกันทุกที่ (รวม/ตัด `readonly_probe`) | architect · AF, SECURITY, TASKS |
| FX-2 | A-5 | แก้ §5.6 แต่ไม่ย้อนแก้ task/SECURITY ที่ผูก "ย้ายเข้า lane ทีหลัง (M4d)" | T-05: เพิ่ม acceptance "`claude_cli` รันใน `fm-claude` เท่านั้น ไม่มี `fm_control`/socket executor (test)" และระบุว่า spike รันใน user นั้น; ตัด "เมื่อมี lane ให้ย้าย" (TASKS:81); SECURITY:48 ตัด "เมื่อทำ M4d"; ถ้า Batch A ทำ lane ไม่ได้ ให้ `claude_cli` เป็น `[BLOCKED]` จนมี lane ขั้นต่ำ | architect · TASKS, SECURITY |
| FX-3 | A-2, A-21 | การแก้ตัวตนทำที่ D13/§5.5/§5.9 แต่ไม่ได้ไล่แก้ §7/§11/SECURITY §4 และ contract ของ task ใน Batch B | แก้ AF:804, :808, :869, SECURITY:63 เป็น session cookie/`fm_user`; T-07 input → `floormon/store` (T-02), output ตัด "token"; T-08 input เพิ่ม AF §5.21, เพิ่มพึ่งพา T-42 (หรือย้าย T-42 ส่วนขั้นต่ำเข้า Batch A/B) และ acceptance "gateway ปฏิเสธ WS ที่ไม่มี session `fm_user`" | architect · AF, SECURITY, TASKS |
| FX-4 | A-3, (A-10 หมายเหตุ) | เงื่อนไขโซนผูกกับ task ผิดตัว และไม่มีการออกแบบ listener ฝั่ง LAN | ย้าย/เพิ่มเงื่อนไข "เห็น IP จริงของ LAN" ไปที่ T-12 acceptance; แก้ AF:398 จาก T-14 เป็น T-12; เพิ่มหัวข้อใน §5.15 หรือ §7: bind ที่ใช้เมื่อเปิดโซน, TLS/reverse proxy, รายการ proxy ที่เชื่อ XFF; เพิ่มทดสอบ collector Windows → `/ingest/events` ผ่าน localhost ของ WSL ใน T-65 หรือ T-07 | architect · AF, TASKS |
| FX-5 | A-12 | §5.21 เขียนก่อน A-12 และไม่ถูกไล่แก้ | AF:535, :544 เปลี่ยน "ที่ console" เป็นไฟล์ 0600 ตาม §5.14; T-20 acceptance เพิ่ม "token ไม่อยู่ใน stdout/journal (test จับ output), ไฟล์โหมด 0600, ลบหลังใช้" | architect · AF, TASKS |
| FX-6 | A-13 | แก้ AF/SECURITY แต่ T-36 ยังเป็นสัญญาแบบไฟล์ | เขียน T-36 ใหม่: แหล่ง = ตาราง `fm_audit` (hash chain ในแถว) + ตรึง head (SEC-7); acceptance "UPDATE/DELETE แถวกลางสายถูกตรวจพบ" แทน "บรรทัดกลางไฟล์"; ให้ scope migration ของ `fm_audit` | architect · TASKS |
| FX-7 | A-20 | T-65 ถูกเพิ่มทีหลังโดยไม่ได้แทรกในกราฟพึ่งพา | ย้าย T-65 ไปก่อน Batch A (หลัง T-00) ในกราฟ TASKS:341–345 และในแกนเดโมของ GAPS; ระบุว่า Batch A รอผู้ใช้อนุญาต sudo หรือกำหนดทางเลือก (เช่น T-02 ทำ `Store` protocol + SQLite ก่อน) | architect · TASKS, GAPS |
| FX-8 | A-23, A-14 หมายเหตุ | ไม่มีเจ้าของ migration กลาง ตารางใหม่จาก fix ไม่มีใครถือ | กำหนดกติกาเดียว: ทุก task ที่สร้างตารางได้ `floormon/store/migrations/**` (ไฟล์ใหม่เท่านั้น) หรือให้ db-worker ถือ migration ทั้งหมด; ใส่ `fm_outbox` (T-07), `fm_user` (T-42), `fm_audit` (T-36/T-65), lease (task scheduler M4c ตอนแตก) และเพิ่มตาราง lease ใน §5.26 | architect · AF, TASKS |
| FX-9 | A-1, A-15/16, A-22, A-24..A-26, A-28 | ความเรียบร้อยหลังแก้ | AF:518 ตัด "(ไม่ใช่ข้อความ IRC อย่างเดียว)" เป็น "UI/Access Gate เท่านั้น"; SECURITY:100 T-14 → T-13; อัปเดต §4 โครงโฟลเดอร์ + §2.2 ตำแหน่ง executor/audit; §12 ชี้ TASKS แทน §10; GAPS:46 ตัด Google Groups; T-68 บันทึก scope ที่แก้จริง | architect · AF, SECURITY, GAPS, TASKS |

**สถานะ T-68:** ไม่ปิด — คงเป็น WIP จนกว่า FX-1..FX-9 เสร็จและ auditor ตรวจซ้ำ (ไม่ได้แก้สถานะใน TASKS.md ตามคำสั่ง)

### สถานะแก้รอบ 2 (architect, 2026-11-25) — ยังไม่ผ่านการตรวจซ้ำโดย auditor

| FX | ที่แก้ (สรุป) | ค้าง/หมายเหตุ |
|---|---|---|
| FX-1 (A-4, A-19, A-27) | เลือก `fm-core` ชื่อเดียว (D15, §5.13 แก้, `fm-main` เลิกใช้); นิยามกลไกเรียก cli-lane = `sudo -u fm-<tool> fm-lane-<tool>` allowlist เฉพาะ `fm-core` ไม่มี sudo ไป executor; "executor lane" → `action-executor` (AF §5.21/§5.24/§5.25/§5.26, SECURITY, PLAN S19, T-44/T-56/T-63/T-65); executor 4 ชนิด (+`fm-exec-probe`) ตรงทุกที่ | ข้อจำกัดที่ยอมรับ (control plane สั่งเริ่ม cli-lane ได้) เขียนไว้ที่ §5.13 |
| FX-2 (A-5) | T-05: `claude_cli` รันเป็น `fm-claude` ตั้งแต่ spike แรก + acceptance OS user/ต่อ DB-socket ไม่ได้; ไม่มี "ย้ายทีหลัง"; SECURITY ข้อสังเกต `claude_cli` แก้ | ไม่มี user/wrapper = `[BLOCKED]` เฉพาะ adapter นี้ |
| FX-3 (A-2, A-21) | AF §7/§11, SECURITY ใช้ session `fm_user`; T-07 input→`floormon/store`; T-08 ใช้ `SessionVerifier` (stub จน T-42) + acceptance ปฏิเสธ WS ไม่มี session | ตัวจริงของ verifier อยู่ T-42 |
| FX-4 (A-3) | เงื่อนไข IP จริงย้ายไป T-12; AF §5.15 ข้อ 4 เพิ่มสเปก listener LAN/`trusted_proxies`/TLS; ทดสอบ collector Windows ผ่าน localhost ใน T-65 (อ้างใน AF) | ยังไม่ได้ทดสอบจริง (ต้องมีเครื่อง) |
| FX-5 (A-12) | §5.21 ใช้ไฟล์ 0600; T-20 acceptance ตรวจไม่ลง stdout/journal | |
| FX-6 (A-13) | T-36 เขียนใหม่เป็นตาราง `fm_audit` + migration ใน scope | |
| FX-7 (A-20) | T-65 ใส่ในกราฟก่อน Batch A + GAPS แกนเดโม; T-02 ระบุทางเลือก SQLite `Store` ถ้ายังไม่อนุญาต sudo | **ผู้ใช้ต้องตัดสิน** |
| FX-8 (A-23, A-14) | กติกา migration (`floormon/store/migrations/**` ไฟล์ใหม่) ใน AF §5.26 + scope T-02/T-07/T-36/T-42; ตาราง `fm_lease` และรายการตารางหลักใน §5.26 | lease ถูกใช้ตอนแตก task scheduler (M4c) |
| FX-9 (A-1, A-22, A-24..A-26, A-28) | §5.20 ถ้อยคำ; SECURITY §8b T-14→T-13; §4 โครงโฟลเดอร์/ตารางส่วนประกอบ; §12; GAPS ตัด Google Groups; T-68 scope บันทึกตามจริง | |

### ข้อใหม่ 2026-11-26 (architect, ไม่ใช่ผลของ auditor)

| ID | ระดับ | พบอะไร | หลักฐาน |
|---|---|---|---|
| A-29 | M | เลือก PostgreSQL แบบ container (ทาง ค; ก่อนหน้านี้เลือก ข แล้วเปลี่ยน) → peer auth ที่ผูก OS user กับ DB role ใช้ไม่ได้ ต้องใช้ scram + ไฟล์รหัสผ่าน: การแยกฐานข้อมูลของ cli-lane/dept worker อ่อนลงจาก "ระบบบังคับ" เป็น "พึ่งสิทธิ์ไฟล์"; ความเสี่ยงเฉพาะ container: พอร์ตเปิดสู่ LAN ถ้าผูก `0.0.0.0` (ตัวอย่าง `xauusd_pg`), Docker Desktop หยุด = ฐานล่ม | AF §5.26, SECURITY, T-65 (แก้ในเอกสารแล้ว; ต้องทดสอบจริงที่ T-65) |

---

## Re-audit T-68 round 2 2026-11-26 (auditor อิสระ — ไม่เชื่อตารางสถานะ "สถานะแก้รอบ 2" และ "ข้อใหม่ 2026-11-26" ข้างบน)

**วิธีตรวจ:** อ่านทั้งไฟล์ `ARCHITECTURE_FLOORMON.md` (AF, 917 บรรทัดตามตัวอ่าน), `TASKS.md`, `SECURITY.md`, `GAPS.md`; อ่าน `PLAN.md` §1–§1.2, S22–S25, §7 และ grep ส่วนที่เหลือ; grep ทั้ง 5 ไฟล์หา `fm-main|executor lane|line-relay|fm_line|T-73|§5.29|peer|ext4|unix socket|LINE|lane|ผู้ขอ ≠|admin ≥ 2|console|LaneRunner|SessionVerifier|trusted_proxies|Web Push|OS user|sudoers|ต้องเป็น 0`. เลขบรรทัด = ตามตัวอ่านไฟล์ ณ วันนี้ · **ข้อจำกัด:** ตรวจเอกสารเท่านั้น ไม่มีโค้ด/เทสต์ให้รัน (build/test = N/A); ไม่ได้ตรวจกับเอกสารภายนอก (Google OAuth, เบราว์เซอร์, Docker) — ข้อที่อ้างพฤติกรรมของระบบภายนอกระบุว่า "ต้องตรวจ"; การตัดสินใจที่อ้างว่า "ผู้ใช้ตัดสิน" ตรวจไม่ได้จากเอกสาร จึงตรวจแค่ความสอดคล้อง

**สรุป:** A-1..A-29: **PASS 23 · PARTIAL 5 · FAIL 1** · ข้อใหม่ A-30..A-44: **H 6 · M 7 · L 2** → **T-68 ยังปิดไม่ได้; integration gate = CLOSED**

### ผลต่อข้อ A-1..A-29

| ID | ผล | หลักฐาน (ไฟล์:บรรทัด ปัจจุบัน) |
|---|---|---|
| A-1 | PASS | AF:97 (D7 UI เท่านั้น), AF:231, :234 (`!approve` ไม่มีผล, `+o` ไม่ใช่ผู้อนุมัติ), AF:416 (§5.15), AF:527 (§5.20 แก้แล้ว "IRC ไม่มีส่วนในการอนุมัติ ตาม D7"), AF:817, :839; SECURITY:27, :55; TASKS:169 (T-08), :207 (T-13). grep ไม่พบ `!approve` ที่มีผล |
| A-2 | PASS | AF:103 (D13), :202 (`hello{floor_id}` + cookie), :239, :273, :841, :845, :906 (แก้เป็น session `fm_user`); SECURITY:52, :63; TASKS:143 (T-07), :167–169 (T-08). `clients.yaml` เหลือเฉพาะในฐานะทางเลือกที่ไม่เลือก (AF:103) และหมายเหตุ §9 (AF:876). ส่วนที่ค้างของ verifier ดู A-21 |
| A-3 | **PARTIAL** | แก้แล้ว: AF:407 (เงื่อนไข IP จริง, `server.bind`, `trusted_proxies`), TASKS:206 (T-12 acceptance). **ค้าง:** (1) AF:407 อ้างว่า "collector ของ Windows ที่ส่งเข้า `/ingest/events` ผ่าน localhost ของ WSL ต้องมีทดสอบใน T-65" แต่ T-65 acceptance (TASKS:325) **ไม่มี**ข้อนี้ (FX-4 ในตารางสถานะบอกว่า "อ้างใน AF" เท่านั้น); (2) §5.30 เพิ่ม reverse proxy หน้า control plane ที่ผูก 127.0.0.1 (AF:797) ซึ่งทำให้ IP ต้นทางที่ server เห็นเป็นของ proxy — ขัดกับ §5.15 ข้อ 4 (ดู A-33) |
| A-4 | PASS | "executor lane" ไม่เหลือ (grep 0 ครั้ง); AF:558, :651–652, :688–690, :721 ใช้ `action-executor`; การใช้ "lane" ที่ไม่ระบุชนิดนอก §5.13 (AF:105, :106, :526, :643, :719, :848–849; PLAN:176, :208, :227) ล้วนอยู่ในบริบท CLI ไม่กำกวมกับ executor. หมายเหตุ: AF:788 เรียกตัวรัน cli-lane ภาษา Python ว่า "executor Python" — คำศัพท์ถอยหลัง (รวมใน A-37) |
| A-5 | PASS | AF:210, :42; TASKS:81–82 (T-05 รันเป็น `fm-claude` ตั้งแต่ spike, `[BLOCKED]` ถ้าไม่มี user, acceptance OS user/DB/socket); SECURITY:48 ("ตั้งแต่ T-05"). หมายเหตุ: ไม่มี task ใดสร้าง user/wrapper นี้ → `claude_cli` จะ BLOCKED ถาวร (ดู A-35); SECURITY:48 ประโยคแรก "รันด้วยสิทธิ์บัญชีของเจ้าของ" กำกวม (A-43) |
| A-6 | PASS | AF:101, :281–284 (ระดับ 2 เป็นค่าเริ่มต้น, ระดับ 1 ห้ามกับ confidential, "ห้ามเขียนว่ารั่วไม่ได้"), TASKS:337–338 (T-70 งานแกน), PLAN:32 (RAM ยังไม่รู้ + ทางถอย) |
| A-7 | PASS | AF:693–695 (§5.25 ค2), :721; TASKS:264, :268, :275 |
| A-8 | PASS | AF:707 (§5.25 ฌ), :816; TASKS:144 |
| A-9 | PASS | AF:709; TASKS:144 |
| A-10 | PASS (ระดับออกแบบ) | AF:711 (HMAC+nonce, allowlist, localhost). การทดสอบเส้นทาง Windows→WSL ยังไม่มีเจ้าของ (นับใน A-3) |
| A-11 | PASS | AF:742; TASKS:325 (`.wslconfig` + งบหน่วยความจำ + RAM ของ `cheng_pg`) — ยังไม่ได้วัด |
| A-12 | PASS | AF:381, :544, :553 (ไฟล์ 0600, ไม่ print); SECURITY:53; TASKS:194 (T-20 test จับ stdout/journal). grep "console" = 0 ครั้ง |
| A-13 | PASS | AF:724; SECURITY:86; TASKS:258–259 (T-36 เป็นตาราง `fm_audit`, test UPDATE/DELETE แถวกลางสาย). เจ้าของ migration ของ `fm_audit` ขัดกัน — ดู A-23 |
| A-14 | PASS | AF:305, :730 (`fm_lease` + คอลัมน์); TASKS:48 (T-02) |
| A-15 | PASS | AF:22–47. หมายเหตุ L: Analyst ยังไม่อยู่ในภาพ (AF:29) |
| A-16 | PASS | AF:865, :883, :915 (§12 ชี้ TASKS/GAPS) |
| A-17 | PASS | AF:108 (D18 ตัดสินแล้ว), :110 (D19). หมายเหตุ L: D20 (AF:109) อยู่ก่อน D19, หัวเอกสาร AF:4 ยัง "แก้ล่าสุด 2026-11-25" (A-44) |
| A-18 | PASS | AF:899; TASKS:144, :328 |
| A-19 | PASS | ชื่อเดียว `fm-core`: AF:27, :41, :105, :324, :356 ("`fm-main` เดิมเลิกใช้"); กลไกเรียก AF:358 (`sudo -u fm-claude /usr/local/sbin/fm-lane-claude`, ไม่มี sudo ไป executor) |
| A-20 | **PARTIAL** | แก้แล้ว: กราฟ TASKS:348 `T-00 ─► T-65 ─► Batch A`; GAPS:26. **ค้าง:** T-65 ต้องผ่านก่อน Batch A (TASKS:50) แต่ acceptance ของ T-65 (TASKS:325) ต้องใช้ของที่เกิดทีหลัง — control plane fail closed (T-07, Batch B), RLS บน `fm_case` (T-18, รอบ 3), trigger บนตาราง audit (T-36), cli-lane user (ไม่มี task — A-35) → T-65 เป็น `[DONE]` ก่อน Batch A ไม่ได้ (ดู A-36) |
| A-21 | **PARTIAL** | แก้แล้ว: T-07 input `floormon/store` (TASKS:142), T-08 input §5.21 + `SessionVerifier` stub (TASKS:167–169). **ค้าง:** `SessionVerifier` ไม่ถูกนิยาม/freeze ใน AF §5 (grep AF = 0 ครั้ง; อยู่แค่ TASKS:143, :168) — T-07 กับ T-08 อยู่ Batch B ขนานกันและ T-42 เป็นผู้ทำตัวจริง จึงไม่มีสัญญากลางให้ Gate B ตรวจ |
| A-22 | PASS | SECURITY:100 (T-13) |
| A-23 | **FAIL** | สี่ตารางที่ A-23 เดิมชี้แก้แล้ว (`fm_outbox` TASKS:48/:141, `fm_user`/`fm_session` :282, `fm_audit` :258, `fm_lease` :48) และกติกาเขียนไว้ที่ AF:730. **แต่กติกาไม่ถูกใช้กับทุก task ที่สร้างตาราง:** `fm_ticket` (T-48, TASKS:292 scope `floormon/tickets/**` ไม่มี migrations), `fm_asset` (T-32 :248, T-46 :289), `fm_restore_test` (T-45 :288), คอลัมน์ `source`/`requester_kind` ของ ticket (T-71 :340). **เจ้าของซ้ำ/ขัด:** `fm_audit` — AF:730 ว่า "อยู่ที่ T-02/T-65" แต่ TASKS:258 ให้ T-36 และ T-02 scope (:48) ไม่ระบุ `fm_audit`; `fm_approval*` ทั้ง T-02 (:48) และ T-61 (:263); `fm_outbox` T-02 และ T-07 "ถ้ายังไม่มี" (:141) |
| A-24 | PASS | AF:527 |
| A-25 | PASS | AF:112–140, :83. หมายเหตุ L: `deploy/`, `scripts/` (T-65, T-72) และ `floormon/zones|accounts|scheduler` ไม่อยู่ในแผนที่ (มี "..." และหมายเหตุว่า whitelist ใน TASKS เป็นหลัก) |
| A-26 | PASS | GAPS:47; AF:542 |
| A-27 | **PARTIAL** | executor 4 ชนิดตรงกัน: AF:43, :690, :721; TASKS:267. **ค้าง:** รายการ role ของ §5.26 (AF:721) ยังไม่มี `fm_dept_<id>` ทั้งที่ AF:45, :283 และ T-65 (TASKS:324) ใช้ |
| A-28 | **PARTIAL** | T-68 scope (TASKS:332) บันทึกการขยายรอบ 1–2 แล้ว. **ค้าง:** การแก้ 2026-11-26 (PLAN §1.1/§1.2/S25/§7 ข้อ 8–9, AF D14/D19/D20/§5.11/§5.25 ก/§5.26/§5.30, สร้าง T-70..T-72) ไม่ถูกบันทึกใน T-68 และ PLAN ถูกแก้เกิน "ถ้อยคำ S14" ที่ scope ระบุ (architect ต้องไม่เปลี่ยน PLAN scope — ถ้าผู้ใช้สั่ง ให้บันทึกว่าใครสั่ง) |
| A-29 | PASS (ข้อเท็จจริงในข้อถูกต้องและสะท้อนในเอกสาร) | AF:107, :717, :720 (scram, เสียชั้น OS user→DB role, cli-lane ต้องไม่มีรหัสผ่าน), SECURITY:60, TASKS:324–325, GAPS:72, :98. คำที่ค้างจากทางเลือกเดิม: "sudo" TASKS:50, :348, GAPS:26; "ไฟล์ดิสก์ของ WSL" AF:736 (volume อยู่ใน VM ของ Docker Desktop) → รวมใน A-36/A-44 |

### ข้อใหม่ (A-30..A-44)

| ID | ระดับ | พบอะไร | หลักฐาน |
|---|---|---|---|
| A-30 | **H** | **บทบาท `owner` "อนุมัติได้อย่างเดียว" ขัดกับเส้นทาง bootstrap และทำให้สร้าง it_admin คนแรกไม่ได้:** §5.25 ก/T-61 ให้ `owner` ไม่มีสิทธิ์อื่นนอกจากอนุมัติผ่าน PWA มือถือ แต่ผู้กรอก bootstrap token = `owner` และเป็นผู้เดินขั้น wizard (claim → ผัง → … → อนุมัติ), อนุมัติ workflow/policy; ขณะที่การเพิ่มบทบาท it_admin เป็น R3 ต้อง "it_admin + owner" → ระบบใหม่ที่ยังไม่มี it_admin เพิ่ม it_admin คนแรกไม่ได้ (deadlock) และ owner ทำ wizard ไม่ได้ | AF:680, TASKS:264 ("บทบาท `owner` ทำอย่างอื่นนอกจากอนุมัติไม่ได้") vs AF:379, :381–382, :523, :544, :548, :639; TASKS:194 (T-20), :278 (T-41 "owner อนุมัติ"), :310 (T-55) |
| A-31 | **H** | **กติกา "ผู้ขอ ≠ ผู้อนุมัติ" แบบไม่มีเงื่อนไขยังเหลือหลายที่ ขัดกับ R1/R2 ที่ให้อนุมัติเองได้ (it_admin คนเดียว):** worker ทำ acceptance ทั้งสองแบบพร้อมกันไม่ได้ | SECURITY:27 ("ผู้ขอ ≠ ผู้อนุมัติ"), :54 ("ผู้ขอ ≠ ผู้อนุมัติ; …ต้องสองคน (ตัวเลือกใน policy)" — ขัด R3 ที่บังคับ), :56; TASKS:207 (T-13 "แยกผู้ขอ≠ผู้อนุมัติ"), :263 (หัว T-61 "ผู้ขอ ≠ ผู้อนุมัติ" ขัด acceptance ตัวเองที่ :264), **:283 (T-42 "ผู้ทำ=ผู้อนุมัติถูกปฏิเสธเมื่อมี admin ≥ 2" — ถ้อยคำเดิมที่ผู้ใช้ถามถึง ยังอยู่)**, :287 (T-44 "ผู้ขออนุมัติเองไม่ได้" ขัด R2 ที่รวมปลดล็อก/รีเซ็ตรหัส AF:679), :301 (T-51); AF:599 (§5.22 card ต้อง it_admin ≠ ผู้ร่าง — ถ้า it_admin คนเดียวร่างเอง ไม่มีใครอนุมัติได้), :639; PLAN:33 ("ต้องกำหนดทางออก" — ตอบแล้วที่ :271) |
| A-32 | M | **ระดับความเสี่ยงสามชุดไม่มีตารางเทียบ + ฟิลด์อนุมัติไม่ตรงกัน:** L0/L1/L2 (§5.7), A–D (`tier`/`risk_tier` §5.16/§5.22/§5.24, T-52), R1/R2/R3 (§5.25 ก) — ไม่บอกว่า runbook L1 หรือ card tier B เป็น R อะไร; §5.17 ขอสิทธิ์ชั่วคราวอ้าง "§5.7/D7" ไม่อ้าง R; Access Gate ไม่ระบุ R; `requester_kind` มี `human|human-anon|system` แต่ R3 พูดถึง "แชทพนักงาน" แยก — ไม่รู้ว่าคำขอจาก dept_member ที่ล็อกอินนับเป็น `human` (ทำให้ it_admin คนเดียวผ่าน R3 ได้) หรือ `system`; สคีมา `fm_approval` มี `approver_sub` ตัวเดียว แต่อีกบรรทัดให้เก็บ `approvers[]`, `risk`, `requester_kind` | AF:216–221, :426, :590, :649, :476, :417, :674 vs :682, :680; TASKS:302 |
| A-33 | **H** | **โครงทางเข้า LAN สองแบบขัดกัน → ตัดสินโซนผิดเงียบๆ (A-3 กลับมา):** §5.15 ข้อ 4 ให้ตั้ง `server.bind` เป็น NIC ฝั่ง LAN และ `trusted_proxies` ว่างเป็นค่าเริ่มต้น; §5.30 ให้ reverse proxy ผูก NIC และ "control plane ยังผูก 127.0.0.1 ด้านหลัง" → ทุกคำขอมาจาก IP ของ proxy; ไม่มีที่ใดกำหนดให้ใส่ proxy ใน `trusted_proxies` หรือทดสอบผ่าน proxy (T-12 ทดสอบแบบ bind ตรง); proxy ที่รันใน WSL โหมด NAT ก็เห็น IP ของ NAT; จุดแจ้ง QR "ปฏิเสธจากโซน guest/untrusted" พึ่งโซน แต่ไม่บอกว่าเมื่อฟีเจอร์โซนถูกปิด (§5.15 ข้อ 4) QR ทำอย่างไร | AF:404, :407 vs :797, :803; TASKS:206 vs :341 |
| A-34 | **H** | **HTTPS ถูกวางเป็นตัวเลือก ทั้งที่ล็อกอินแกนเดโมน่าจะต้องใช้:** §5.30 ให้ทาง ค "ไม่มี HTTPS → หน้าเว็บปกติ" และ §5.15 ยอม "HTTP เฉพาะ LAN"; แต่ session cookie กำหนด `Secure` (เบราว์เซอร์ไม่ส่ง cookie `Secure` บน http ที่ไม่ใช่ localhost) และผมเข้าใจว่า Google OAuth สำหรับเว็บแอปต้องใช้ redirect URI แบบ https ยกเว้น localhost และไม่รับ IP ตรงๆ — **ยังไม่ได้ตรวจเอกสาร Google ณ วันนี้** ถ้าจริง: เครื่องอื่นใน LAN ล็อกอิน Google ไม่ได้เลยโดยไม่มี HTTPS + ชื่อโดเมน → T-72 เป็นเงื่อนไขของ T-42 (แกน) ไม่ใช่โบนัส; และ "HTTP เฉพาะ LAN ที่ระบุใน `departments.yaml`" เป็นที่เก็บ config ผิดที่ | AF:553 (`Secure`), :407, :796 (ทาง ค), :797; GAPS:47 (T-42 แกน) vs :55 (T-72 โบนัส); TASKS:342–343 (T-72 ไม่ทดสอบ OIDC/cookie) |
| A-35 | **H** | **ไม่มี task ใดสร้าง OS user/กลุ่ม/sudoers/wrapper:** `fm-core`, `fm-claude/codex/agy`, `fm-exec-*` (4), `fm-parse`, `fm-dept-<id>` (7), `/usr/local/sbin/fm-lane-*`, `fm-verify.sh`; T-05 ชี้ไป "(T-65/ops box)" แต่ T-65 scope (`deploy/**`, `scripts/db/**`, …) ไม่มีงาน OS user; M4d ยังไม่แตก → `claude_cli` BLOCKED ถาวร, acceptance ของ T-60/T-63/T-65/T-70 ที่ต้องทดสอบ "บนระบบเป้าหมาย" ด้วย OS user แยกทำไม่ได้ | TASKS:81 vs :324; :261–262 (T-60), :268 (T-63 "OS user คนละตัว (test)"), :325 ("cli-lane ไม่มีไฟล์รหัสผ่าน… OS user หนึ่งอ่านไฟล์ของ role อื่นไม่ได้"), :337–338 (T-70); AF:358–360; grep TASKS `sudoers|useradd|fm-verify` พบแค่ :81 |
| A-36 | **H** | **T-65 ถูกวางก่อน Batch A แต่ acceptance พึ่งของที่เกิดทีหลัง + ซ้ำซ้อน:** (1) "Docker Desktop หยุด → control plane fail closed (test)" ต้องมี T-07; "RLS fm.dept" ต้องมีตาราง `fm_case` (T-18); trigger ตาราง audit ต้องมี `fm_audit` (T-36); test cli-lane ต้องมี OS user (A-35); "ไคลเอนต์ LAN เห็น IP จริง" ต้องมี server/T-12 (2) ซ้ำกับ T-12 (LAN IP) และ T-18 (แผนก A อ่าน B ไม่ได้); `fm_exec_*` ระบุสองครั้งในประโยคติดกัน (3) T-02 บอก T-65 "ต้องผ่านก่อน Batch A" แต่ในบรรทัดเดียวกันให้ทางถอย SQLite "ถ้าผู้ใช้ยังไม่อนุญาต sudo/ติดตั้ง" — ไม่ชัดว่าเป็นประตูบังคับหรือไม่ และ "sudo" เป็นคำค้างจากทางติดตั้งใน WSL (ทาง ค ไม่ต้อง sudo สำหรับ DB) | TASKS:325 vs :144, :221, :258; :206; :50, :348; GAPS:26 |
| A-37 | M | **D14 (Python LaneRunner ก่อน, minishell ทีหลัง) ไม่ถูกไล่แก้:** §5.13 ยังเขียนว่า "แต่ละ lane คือ minishell หนึ่งตัว", สั่งงานผ่าน stdin ของ minishell + `__FM_DONE`, แผนภาพ lane เป็น minishell; §5.20 "Pipeline Controller (minishell §5.13)"; §7 "Shell injection ผ่าน minishell"; §9 M4d; PLAN S12 "lane ที่ใช้ minishell", M4d acceptance; SECURITY §6 "minishell ของ cli-lane"; **interface `LaneRunner` ที่ D14 อ้างว่าทำให้สลับได้ไม่ถูก freeze ใน §5** (grep พบแค่ AF:104, TASKS:277); AF:788 เรียกตัวรัน cli-lane ว่า "executor Python" (ปะทะคำศัพท์ A-4) | AF:312, :321, :324–326, :331–332, :350, :526, :846, :878, :788 vs :104; PLAN:176, :227; SECURITY:75 |
| A-38 | M | **ช่องว่างการบังคับ D19/SECURITY §6:** (1) ไม่มี task ที่ถือการส่ง header CSP — T-04 ไม่มี server, T-07 acceptance ไม่มี CSP (2) T-09 แผงแชท (เรนเดอร์ข้อความ IRC = ช่อง XSS หลัก) ไม่มี acceptance XSS (3) PWA ถูกผูกไว้ใน T-14 ซึ่งไม่มี acceptance เลย และอยู่กลุ่ม "ตัดไว้ทีหลัง" (GAPS:39) ทั้งที่ D19 ตัดสินแล้วและ T-71/T-72 พึ่ง T-14 (4) service worker ใต้ `floormon/viewer/pwa/` คุมได้แค่ path นั้นโดยค่าเริ่มต้น (ต้องวางที่ราก/ส่ง header `Service-Worker-Allowed` — ต้องตรวจ) (5) T-26 ต้องแคชใบงาน (ข้อมูลจาก API) ออฟไลน์ ขัดกับ "SW ไม่แคชคำตอบของ API" (6) T-04 (Batch A) ใช้ Playwright แต่เครื่องมือมาจาก T-69 ที่ไม่อยู่ในกราฟ | AF:110, :477; SECURITY:77; TASKS:67, :143–144, :175–176, :209, :233–234, :334, :348 |
| A-39 | M | **กราฟพึ่งพา/ลำดับความสำคัญไม่สอดคล้อง:** T-40 ↔ T-63 พึ่งกันเป็นวง; T-70/T-71/T-72 ไม่อยู่ในกราฟ; งานแกนพึ่งงานที่เลื่อน/โบนัส — T-71 (แกน GAPS:55) → T-12, T-14 (ตัดไว้ทีหลัง GAPS:39), T-48 (โบนัส GAPS:52); T-70 (แกน) → T-63 → T-40 (โบนัส GAPS:36); T-61 (แกน) → T-35 (โบนัส GAPS:35) และ T-42 "แทน SSO ของ T-35" แต่พึ่ง T-35; T-70 เป็นแกนแต่ M4b (agent ต่อแผนก + RAG) ไม่มี task เลยและช่องสื่อสาร worker ระดับ 2 ↔ control plane ไม่ถูกนิยาม/freeze (ใครเรียก LLM, handoff ผ่านอะไร); อ้าง task ผิดตัวที่น่าจะพิมพ์ผิด: T-46 พึ่ง T-31 (ตัวเฝ้าแรนซัมแวร์) ทั้งที่ `fm_asset` มาจาก T-32, T-55 พึ่ง T-22 (importer สายแลน) ทั้งที่น่าจะเป็น T-21 (wizard UI) | TASKS:267, :277, :337, :340, :342, :347–351, :282, :263, :289, :310, :6; AF:283; GAPS:30–39, :52, :55 |
| A-40 | M | **จุดแจ้ง QR แบบไม่ล็อกอินเป็นขอบเขตความเชื่อถือใหม่ แต่ SECURITY ไม่มี threat model:** ตาราง §3/§4/§6 ไม่มีแถว endpoint ไม่ล็อกอิน (SECURITY §8 บังคับทำ threat model ต่อฟีเจอร์ใหม่); `source`/`requester_kind` ถูกวางบน `fm_ticket` ใน T-71 แต่นิยามเป็นฟิลด์ของ `fm_approval` และสคีมา `fm_ticket` ไม่มี; T-71 มีสอง agent ในงานเดียวและใช้ไฟล์เทสต์ร่วม (ผิดกติกา one file → one agent); scope ทับ: T-71 `floormon/server/report/**` อยู่ใต้ T-07 `floormon/server/**`, T-72 `deploy/**` = T-65 `deploy/**` | SECURITY:32–43, :50–63, :78, :93; AF:572, :682, :803; TASKS:340, :141, :342, :324 |
| A-41 | M | **ข้อสมมติที่อ่านเหมือนตัดสินแล้ว (Web Push / owner มือถือ):** Web Push ส่งผ่าน push service ของผู้ผลิตเบราว์เซอร์ (ต้องออกอินเทอร์เน็ตและผ่านบุคคลที่สาม — ตามที่ผมเข้าใจ ยังไม่ได้ตรวจ) ไม่ถูกระบุที่ใด ทั้งที่ D20 ตัด LINE เพราะ "ข้อมูลผ่านบุคคลที่สาม"; owner อนุมัติ R3 ได้ทางเดียวคือ PWA มือถือ แต่ห้ามเปิดพอร์ตสู่อินเทอร์เน็ต → owner อยู่นอก LAN = R3 ค้าง (fail closed) และ PWA ขึ้นกับ T-72 ที่อาจจบที่ทาง ค (ไม่มี PWA); PLAN §7 ข้อ 9 ยัง "รอผู้ใช้ยืนยันว่าเจ้าของยอมอนุมัติผ่านมือถือ" แต่ T-61 acceptance บังคับไว้แล้ว | AF:109, :680, :795–798, :807; TASKS:264, :343; PLAN:271 |
| A-42 | M | **คำกล่าว "มนุษย์ที่ต่างกันอย่างน้อย 2 คน" ตรวจได้จริงแค่ "2 แถว `fm_user`/`sub` ต่างกัน":** ในเดโม ผู้ถือ bootstrap token (ผู้ดูแลเครื่อง) มักเป็นคนเดียวกับ it_admin → คนเดียวมีสองบัญชี Google ผ่าน R3 ได้; AF:681 เขียนว่า "บัญชีผู้ดูแลที่ถูกเจาะจึงทำ R3 ไม่ได้เพียงลำพัง" แบบไม่มีเงื่อนไข ต้องระบุข้อจำกัดและข้อกำหนดว่า owner ต้องเป็นคนละคน (ตรวจได้ด้วยกระบวนการ ไม่ใช่โค้ด) | AF:680–681, :381, :548 |
| A-43 | L | **ถ้อยคำที่อ่านเหมือนยืนยันแล้ว:** T-17 "เคสโจมตีที่ผ่านทะลุ (ต้องเป็น 0)" ไม่มีตัวกำกับ SEC-9 (SECURITY:112 อ้างว่าแก้ครบแล้ว); AF:717 และ GAPS:72 "ไม่มีค่า license" ขณะที่ Docker Desktop (ไม่ใช่โอเพนซอร์ส) ยังไม่ได้ตรวจเงื่อนไข และไม่อยู่ในตารางต้นทุน GAPS §2c; AF:742 "~3.7 GB (วัดแล้ว)" ไม่มีไฟล์หลักฐาน (`docs/MEASUREMENTS.md` ยังไม่มี) และตอนนี้ Docker Desktop ใช้หน่วยความจำก้อนเดียวกับ WSL; SECURITY:48 "รันด้วยสิทธิ์บัญชีของเจ้าของ" อ่านได้ว่ารันด้วย OS user ของเจ้าของ | TASKS:218; SECURITY:48, :112; AF:717, :742; GAPS:72–80 |
| A-44 | L | **ความเรียบร้อยหลัง 2026-11-26:** เลขหัวข้อกระโดด §5.28 → §5.30 (ไม่มี §5.29 — grep ไม่พบการอ้าง §5.29/line-relay/fm_line/T-73 ที่ค้าง ✓); D20 อยู่ก่อน D19 และยังเขียน QR "ออกแบบทีหลัง" ทั้งที่มี §5.30; หัว AF:4 และ GAPS:3 วันที่เก่า; PLAN S25 (:134) และ §7 ข้อ 7–8 (:269–270) "ยังไม่ออกแบบจุดแจ้งปัญหา" ขัด PLAN:34; สถานะ LINE สำหรับ **การแจ้งเตือน** ไม่ชัด (D20 ตัดเฉพาะแชท แต่ PLAN:16, :36, :266, AF:665, TASKS:320 (T-66 ก), GAPS:56, :74, :102 ยังเสนอ LINE Messaging API) — เหตุผล "บุคคลที่สาม/โควตา" ของ D20 ใช้กับการแจ้งเตือนด้วย; AF:254 "ข้อเสนอ รอผู้ใช้ยืนยัน" ปนกับ "ผู้ใช้ตัดสิน" ในประโยคเดียว; PLAN:32, :44 "6 แผนก" vs 7; AF:736 "ไฟล์ดิสก์ของ WSL" | AF:4, :109–110, :254, :665, :736, :768–790; PLAN:16, :32, :34, :36, :44, :134, :269–270; GAPS:3, :102; TASKS:320 |

### ตรวจเฉพาะที่ผู้สั่งงานถาม (สรุปพร้อมชี้ข้อ)
- **D18/D19 + CSP/textContent + T-04/T-14:** D18 (AF:108) และ D19 (AF:110) ตรงกับ D1/§5.28; SECURITY:77 มีกฎ textContent/CSP; T-04 acceptance (TASKS:67) มีครบ; T-14 ได้ PWA แต่ไม่มี acceptance → A-38
- **D14 + ระดับ 2 ทุกแผนก + 7 แผนก:** ระดับ 2 สอดคล้องกัน (AF:281–284, PLAN:32, TASKS:337, GAPS:30); RAM ระบุตรงๆ ว่ายังไม่วัด ✓; D14 ไม่ถูกไล่แก้ → A-37; M4b ไม่มี task → A-39
- **it_admin คนเดียว / R1–R3 / owner / step-up:** AF:677–683, TASKS:264, SECURITY:56 ตรงกันในหลัก; ค้าง → A-30, A-31 (รวม "admin ≥ 2" ที่ TASKS:283), A-32, A-41, A-42
- **PostgreSQL ทาง ค:** สอดคล้องใน AF D17/§5.26, SECURITY:60, T-65, GAPS, A-29 ✓; ไม่พบ peer auth/unix socket/ext4 ที่อ้างเป็นทางปัจจุบัน (AF:720 กล่าวถึง peer เฉพาะเป็นสิ่งที่เสียไป/ทางเลือก ก) ✓; คำค้าง "sudo" และลำดับ T-65 → A-36
- **LINE ถูกยกเลิก:** ไม่พบ §5.29, line-relay, fm_line, T-73 หรือ T-71..T-72 ที่หมายถึง LINE ✓; T-71/T-72 มี ID ไม่ซ้ำ, dependency ทุกตัวมีอยู่จริง (T-07, T-48, T-12, T-14, T-65) แต่ไม่อยู่ในกราฟ → A-39; สถานะ LINE ของการแจ้งเตือน → A-44
- **§5.30 vs §5.15/§5.9/SECURITY/PLAN:** → A-33, A-34, A-40, A-41

### Integration gate (เอกสาร → เริ่ม T-00/T-65/Batch A ได้หรือยัง)
- build/test: ไม่มีโค้ด — N/A
- contract ระหว่างเอกสาร: **ไม่ผ่าน** — A-23 (FAIL), A-30, A-31, A-33, A-34, A-35, A-36 (H)
- interface ที่ freeze: `SessionVerifier` (A-21) และ `LaneRunner` (A-37) ถูกอ้างโดย task แต่ไม่อยู่ใน AF §5
- scope: whitelist ทับกัน (A-40); บันทึก scope ของ T-68 ไม่ครอบการแก้ 2026-11-26 (A-28)
- **ผล: ปิด (CLOSED)** — T-00 (เขียน BASELINE อย่างเดียว) ไม่ถูกกระทบและเริ่มได้ถ้าผู้ใช้สั่ง; **T-65 และ Batch A ไม่ควรเริ่มจนกว่า FX-13, FX-14 ผ่าน**; งานรอบ 3 ที่แตะการอนุมัติ/ตัวตน (T-13, T-42, T-44, T-61) ไม่ควรเริ่มจนกว่า FX-10, FX-11 ผ่าน

### งานแก้ที่เสนอ (ยังไม่เพิ่มใน TASKS.md ตามคำสั่ง — ให้ architect เพิ่ม; ID task ใหม่ให้ architect กำหนด **และไม่ควรใช้ T-73 ซ้ำ** เพื่อไม่สับสนกับ ID ของ LINE ที่ถูกยกเลิก)

| FX | ปิดข้อ | สาเหตุราก | สิ่งที่ต้องทำ | agent / scope |
|---|---|---|---|---|
| FX-10 | A-30, A-42, A-41 (ส่วน owner) | เพิ่มกติกา it_admin คนเดียวโดยนิยาม `owner` ใหม่ แต่ไม่ไล่เส้นทาง bootstrap/wizard ที่ใช้ owner เดิม | แยกนิยาม "ผู้ตั้งระบบ (bootstrap)" กับ "owner ผู้อนุมัติ" หรือให้ owner ทำ wizard ได้; กำหนดข้อยกเว้น bootstrap ที่ audit ได้สำหรับ it_admin คนแรก; ระบุข้อจำกัด "2 บัญชี ≠ 2 คน" + ข้อกำหนดกระบวนการ; ตัดสินเส้นทางอนุมัติของ owner เมื่ออยู่นอก LAN (หรือยอมรับว่า R3 ค้าง) — รอผู้ใช้ยืนยัน PLAN §7 ข้อ 9 ก่อนบังคับใน T-61 | architect · AF §5.14/§5.21/§5.25, TASKS T-20/T-41/T-42/T-55/T-61 |
| FX-11 | A-31, A-32 | เพิ่ม R1–R3 ที่ §5.25 ก แต่ไม่ grep แทนกติกาเดิม และไม่มีตารางเทียบระดับความเสี่ยง | ตารางเดียวใน §5.25 ก: action/runbook L0–L2/card tier A–D/Access Gate/§5.17 → R1–R3; นิยาม `requester_kind` ของ dept_member ที่ล็อกอิน; สคีมา `fm_approval` ให้ตรง (`approvers[]`, `risk`, `requester_kind`); แทนถ้อยคำที่ SECURITY:27, :54, :56; TASKS:207, :263, :283, :287, :301; AF:599, :639; PLAN:33 (planner) | architect (+planner สำหรับ PLAN) · AF, SECURITY, TASKS |
| FX-12 | A-33, A-34, A-3 (ส่วน proxy) | §5.30 เพิ่ม proxy/HTTPS โดยไม่ย้อนเทียบ §5.15 ข้อ 4 และเงื่อนไขของ cookie/OIDC | เลือกโครงเดียว (proxy + `trusted_proxies` = proxy, ทดสอบ XFF ผ่าน proxy ใน T-12) หรือ bind ตรง; ตรวจเอกสาร Google ว่า redirect URI ต้อง https/ห้าม IP หรือไม่ แล้วตัดสินว่า HTTPS เป็นเงื่อนไขของ T-42 สำหรับเครื่องอื่นใน LAN; กำหนดพฤติกรรม QR เมื่อโซนปิด (fail closed); ย้าย "HTTP เฉพาะ LAN" ออกจาก `departments.yaml` | architect · AF §5.15/§5.21/§5.30, TASKS T-12/T-42/T-71/T-72, GAPS |
| FX-13 | A-35, A-5 (หมายเหตุ) | การแยก OS user ถูกออกแบบใน §2.1/§5.13 แต่ M4d ไม่เคยแตก จึงไม่มีเจ้าของงานสร้าง user | เพิ่ม task "ops users + sudoers + wrapper `fm-lane-*` + `fm-verify.sh`" (scope เช่น `deploy/ops/**`, `scripts/ops/**`, `docs/OPS_USERS.md`) วางก่อน T-05 (`claude_cli`), T-60, T-63, T-70 และก่อนส่วนทดสอบ lane ของ T-65 | architect · TASKS, AF §5.13 |
| FX-14 | A-36, A-20, A-29 (คำค้าง) | T-65 รวม "ตั้ง DB" กับ "ตรวจการผสานทั้งระบบ" ไว้ใน task เดียวที่ถูกวางไว้ต้นกราฟ | แยกเป็น T-65a (container, role, migrator, backup/ซ้อมกู้, พอร์ต 127.0.0.1, RAM — ก่อน Batch A) และ T-65b (fail closed ของ control plane, RLS, trigger audit, cli-lane ต่อ DB ไม่ได้, collector Windows→`/ingest/events` ตาม AF:407 — หลัง T-07/T-18/T-36/FX-13); ตัดข้อซ้ำกับ T-12/T-18; T-02:50 ระบุชัดว่าเป็นประตูบังคับหรือทางถอย SQLite; ลบ "sudo" ที่ TASKS:50, :348, GAPS:26 | architect · TASKS, GAPS |
| FX-15 | A-37 | D14 เปลี่ยนตัวรันแต่แก้แค่ D14/T-40 | เขียน §5.13 ใหม่ให้ Python `LaneRunner` เป็นค่าเริ่มต้น (minishell เป็นตัวรันตัวเลือก), freeze `LaneRunner` ใน §5; แก้ AF:526, :788, :846, :878; SECURITY:75; PLAN S12/M4d (planner) | architect (+planner) · AF, SECURITY, PLAN |
| FX-16 | A-38 | D19 ถูกเพิ่มเป็นกฎใน SECURITY/T-04 แต่ไม่ถูกแจกไปยัง task ที่ส่ง header/เรนเดอร์ข้อความ/ทำ PWA | T-07 acceptance: header CSP; T-09 acceptance: XSS ใน `chat_msg`; แยก PWA ออกจาก T-14 เป็น task ของตัวเองพร้อม acceptance (ตำแหน่ง/ขอบเขต SW, ไม่แคช API) และกำหนดข้อยกเว้นแคชใบงานของ T-26 ให้ตรง SECURITY:77; ระบุแหล่ง Playwright ก่อน T-04 | architect · TASKS, SECURITY |
| FX-17 | A-39, A-21 | task ใหม่ถูกเพิ่มทีละตัวโดยไม่อัปเดตกราฟ/ลำดับความสำคัญ และ interface ที่ task อ้างไม่ถูก freeze | ตัดวง T-40↔T-63; ใส่ T-70/T-71/T-72 ในกราฟ; ปรับ GAPS ให้งานแกนไม่พึ่งงานโบนัส/เลื่อน (หรือยกงานที่พึ่งขึ้นแกน); แตก M4b ขั้นต่ำหรือเลื่อน T-70; freeze `SessionVerifier` และช่องสื่อสาร worker ระดับ 2 ใน AF §5; แก้อ้างอิง T-46→T-32, T-55→T-21 (ยืนยันก่อน) | architect · AF §5, TASKS, GAPS |
| FX-18 | A-40 | §5.30 ไม่ผ่านขั้น threat model ของ SECURITY §8 | เพิ่มแถว endpoint ไม่ล็อกอินใน SECURITY §3/§4/§6; เพิ่ม `source`/`requester_kind` ในสคีมา `fm_ticket` (AF:572) พร้อมเจ้าของ migration; แยก T-71 เป็นสอง task (viewer/server) ไฟล์ไม่ทับ; ระบุว่า T-71/T-72 ทับ whitelist ของ T-07/T-65 แบบลำดับเวลา หรือแคบ scope | architect · SECURITY, AF §5.21/§5.30, TASKS |
| FX-19 | A-23, A-27, A-28, A-43, A-44 | กติกา migration/ถ้อยคำ/ความเรียบร้อยไม่ถูกไล่ใช้ทั้งไฟล์หลังแก้ | ให้ `floormon/store/migrations/**` (ไฟล์ใหม่) กับ T-32, T-45, T-46, T-48, T-71; เจ้าของเดียวสำหรับ `fm_audit` (T-36 หรือ T-02 — แก้ AF:730 ให้ตรง), `fm_approval*`, `fm_outbox`; เติม `fm_dept_<id>` ใน AF:721; บันทึก scope การแก้ 2026-11-26 ใน T-68; แก้ถ้อยคำ T-17 ตาม SEC-9, license Docker Desktop ใน GAPS §2c, "วัดแล้ว" ให้อ้างหลักฐาน, SECURITY:48; จัดเลขหัวข้อ/วันที่/สถานะ LINE สำหรับการแจ้งเตือน/จำนวนแผนก | architect (+planner สำหรับ PLAN) · AF, SECURITY, TASKS, GAPS, PLAN |

**สถานะ T-68:** ไม่ปิด — คงเป็น WIP (ไม่ได้แก้สถานะใน TASKS.md ตามคำสั่ง); ปิดได้เมื่อ FX-10..FX-19 เสร็จและ auditor ตรวจซ้ำรอบ 3

### สถานะแก้รอบ 3 (architect, 2026-11-26) — ยังไม่ผ่านการตรวจซ้ำโดย auditor

ผู้ใช้ตัดสิน: A-30 = owner สร้าง it_admin คนแรกได้ครั้งเดียวใน wizard (ข้อยกเว้น bootstrap); A-34 = HTTPS ใน LAN เป็นโบนัส

| FX | ที่แก้ | ค้าง/หมายเหตุ |
|---|---|---|
| FX-10 (A-30, A-41, A-42) | นิยาม owner ใหม่ (ผู้ตั้งระบบ + ผู้อนุมัติ R3), ข้อยกเว้น bootstrap, ข้อจำกัด "2 บัญชี ≠ 2 คน", owner นอก LAN = R3 ค้าง (fail closed), T-61 test | PLAN §7 ข้อ 9 ยังรอผู้ใช้ยืนยันว่า owner ยอมอนุมัติผ่านมือถือ |
| FX-11 (A-31, A-32) | ลบถ้อยคำ "ผู้ขอ ≠ ผู้อนุมัติ" เดิม (SECURITY, T-13/T-42/T-44/T-51/T-61, AF §5.22/§5.17-ถ้อยคำ, PLAN:33); ตารางเทียบ L/tier/Gate → R; นิยาม `requester_kind` | สคีมา `fm_approval` ฟิลด์ `approver_sub` เดี่ยวใน AF ยังไม่เปลี่ยนเป็น `approvers[]` (ตรวจใน T-61) |
| FX-12 (A-33, A-34, A-3) | proxy → `trusted_proxies` + T-12 ทดสอบผ่าน proxy; QR เมื่อโซนปิดใช้ `report.allowed_cidrs`; HTTP-LAN config ย้ายจาก `departments.yaml`; HTTPS เป็นโบนัสพร้อมผลต่อล็อกอินเครื่องอื่น | **ยังไม่ได้ตรวจเอกสาร Google** (spike T-42) |
| FX-13 (A-35) | T-74 ops users + sudoers + wrapper | ต้อง sudo ใน WSL ขออนุญาตตอนทำ |
| FX-14 (A-36, A-20, A-29) | T-65 แยกเหลือส่วน DB; T-75 ตรวจผสาน; ลบ "sudo" ใน T-02/กราฟ/GAPS; T-65 scope `deploy/db/**` | |
| FX-15 (A-37) | D14 ลง §5.13; freeze `LaneRunner`; แก้ §5.20/§7/§9/SECURITY | PLAN S12/M4d ถ้อยคำ minishell ยังไม่แก้ (ต้อง planner/ผู้ใช้สั่ง) |
| FX-16 (A-38) | CSP ใน T-07, XSS ใน T-09, T-76 PWA แยก, ข้อยกเว้นแคชใบงาน T-26 | แหล่ง Playwright (T-69) ยังไม่ผูกกับ T-04 |
| FX-17 (A-39, A-21) | ตัดวง T-40↔T-63; ใส่ T-70..T-77 ในกราฟ; freeze `SessionVerifier` + ช่อง worker ระดับ 2; T-46→T-32 | T-55→T-22 vs T-21 ยังไม่ยืนยัน; M4b ไม่มี task; GAPS งานแกนพึ่งโบนัสบางส่วนยังไม่จัดใหม่ |
| FX-18 (A-40) | แถว threat model QR ใน SECURITY; `fm_report` แทน `fm_ticket`; T-71/T-77 แยก agent; scope deploy ไม่ทับ | |
| FX-19 (A-23, A-27, A-28, A-43, A-44) | เจ้าของ migration ต่อตาราง; `fm_dept_<id>` ใน role; T-17 ถ้อยคำ; SECURITY:48; วันที่หัว AF; "วัดแล้ว"; D20 สถานะ LINE ส่งออก; T-68 scope | หัวข้อเลข §5.29 ว่าง, D20/D19 ลำดับ, license Docker Desktop ใน GAPS §2c ยังไม่แก้ |

**แก้ส่วนที่ค้างของรอบ 3 (architect, 2026-11-26):** PLAN S12 ถ้อยคำ minishell → `LaneRunner` (D14); T-55 พึ่ง T-21 แทน T-22; `approver_sub` → `requester_kind`/`risk`/`approvers[]` ใน §5.25 ก; เพิ่ม **T-78** (M4b agent ต่อแผนก + RAG + `departments.yaml` loader, T-70 พึ่ง T-78/T-74); ตัดการพึ่งโบนัสของงานแกน (T-61 ไม่พึ่ง T-35, T-42 ไม่พึ่ง T-35, T-71 ไม่พึ่ง T-12/T-48); Docker Desktop license ลง GAPS §2c — **ยังค้าง:** PLAN §7 ข้อ 9 (owner ยอมอนุมัติผ่านมือถือ?), หัวข้อ §5.29 ว่าง/ลำดับ D19–D20, ผลทั้งหมดยังไม่ผ่าน auditor รอบ 3

---

## Re-audit T-68 round 3 2026-11-26 (auditor อิสระ — ไม่เชื่อตาราง "สถานะแก้รอบ 3" และย่อหน้า "แก้ส่วนที่ค้างของรอบ 3" ข้างบน)

**วิธีตรวจ:** อ่านทั้งไฟล์ `ARCHITECTURE_FLOORMON.md` (AF, 928 บรรทัดตามตัวอ่าน), `TASKS.md` (373), `SECURITY.md` (126), `GAPS.md` (109), `MEASUREMENTS.md`; grep `PLAN.md` (`minishell|ผู้ขอ ≠|admin ≥|peer|sudo|owner|ข้อ 9|M4b|M4d|S25|LINE|6 แผนก`); grep ทั้ง 5 ไฟล์หา `ผู้ขอ ≠|≠ ผู้ขอ|admin ≥|executor lane|fm-main|T-73|ext4|apt install|T-65/ops|T-05/T-65|ไฟล์ดิสก์ของ WSL|executor Python|peer|unix socket`; ไล่ ID/หัว task ของ TASKS ทั้งหมด (ไม่ซ้ำ, ไม่มี T-73). เลขบรรทัด = ตามตัวอ่าน ณ วันนี้ · **ข้อจำกัด:** ตรวจเอกสารเท่านั้น ไม่มีโค้ด/เทสต์ (build/test = N/A); ไม่ได้รัน/ติดตั้งอะไร; ไม่ได้ตรวจเอกสารภายนอก (Google, Docker, Apple) ซ้ำ — ตรวจแค่ว่าเอกสารอ้างอย่างระมัดระวังและสอดคล้องกันเอง; คำว่า "ผู้ใช้ตัดสิน/ยืนยัน" ตรวจไม่ได้จากเอกสาร จึงตรวจแค่ความสอดคล้อง

**สรุป:** ข้อรอบ 2 ที่ตรวจ (A-3, A-20, A-21, A-23, A-27, A-28, A-30..A-44 = 21 ข้อ): **PASS 12 · PARTIAL 9 · FAIL 0** · spot-check A-1..A-22: ไม่พบการถอยหลังใหม่นอกจากที่นับใน A-3/A-37/A-47 · ข้อใหม่ A-45..A-58: **H 4 · M 7 · L 3** → **T-68 ยังปิดไม่ได้; integration gate = CLOSED สำหรับ T-65/Batch A (T-00 เปิด)**

### ผลต่อข้อ (รอบ 2 ที่เคย FAIL/PARTIAL + A-30..A-44)

| ID | ผล | หลักฐาน (ไฟล์:บรรทัด ปัจจุบัน) |
|---|---|---|
| A-3 | **PARTIAL** | แก้แล้ว: proxy/`trusted_proxies` ตรงกันที่ AF:805 และ TASKS:206 (T-12 ทดสอบ XFF ผ่าน proxy); collector Windows→`/ingest/events` อยู่ใน T-75 (TASKS:347). **ค้าง (อ้างอิงค้างหลังแยก T-65):** AF:411 ยังบอกว่า "ทดสอบ… ใน **T-12 และ T-65**" และ "collector … ต้องมีทดสอบใน **T-65**" แต่ T-65 acceptance (TASKS:325) ไม่มีทั้งสองข้อแล้ว (ย้ายไป T-12/T-75); ผลวัด M-1 (NAT) ทำให้เงื่อนไขนี้มีผลจริงกับฟีเจอร์แกน — ดู A-46 |
| A-20 | PASS | T-65 acceptance (TASKS:325) ระบุ "ส่วนที่ต้องมีระบบอื่นย้ายไป T-75" และเหลือแต่ของที่ทำได้ก่อน Batch A (template/ตารางทดสอบ); T-02 ระบุประตูบังคับชัด (TASKS:50 "ทางถอย SQLite ใช้ได้เฉพาะเมื่อผู้ใช้สั่งเปลี่ยน D17"); กราฟ TASKS:360–361. ปัญหาพึ่งพาใหม่ T-65↔T-74 แยกเป็น A-53 |
| A-21 | PASS | `SessionVerifier` freeze ที่ AF:240 (signature + stub `FM_DEV_STUB_AUTH` ปิดค่าเริ่มต้น); T-07 TASKS:143, T-08 TASKS:168 อ้างตรง. หมายเหตุ L: T-42 (TASKS:282) ผู้ทำตัวจริงไม่ได้อ้างชื่อ interface นี้ใน output |
| A-23 | **PARTIAL** | แก้แล้ว: `fm_ticket` T-48 (TASKS:292), `fm_asset` T-32/T-46 (:248, :289 — T-46 ขยายตามลำดับ), `fm_restore_test` T-45 (:288), `fm_report` T-71 (:340), `fm_outbox` T-07 เท่านั้น (:141, :48), `fm_approval*` T-61 เท่านั้น (:48, :263). **ค้าง:** `fm_audit` ยังมีเจ้าของสองแบบ — AF:738 "ตารางข้ามฟีเจอร์ (`fm_lease`, `fm_audit`) อยู่ที่ **T-02/T-65**" vs TASKS:48 "`fm_audit`→**T-36**" และ TASKS:258 (T-36 scope migration ของ `fm_audit`) — คือจุดที่ FX-19 สั่งให้แก้ AF ให้ตรงแต่ไม่ถูกแก้; ผลกระทบระดับ H ดู A-47 |
| A-27 | PASS | `fm_dept_<id>` อยู่ในรายการ role ของ §5.26 แล้ว (AF:729); executor 4 ชนิดตรงกัน AF:43, :698; TASKS:267 |
| A-28 | PASS (หมายเหตุ L) | T-68 scope บันทึกการแก้ 2026-11-26 และรอบ 3 (TASKS:332). หมายเหตุ: ป้ายสถานะ T-68 ยังเขียน "รอ auditor ตรวจซ้ำรอบ 2" (TASKS:332) และวลี "(เฉพาะถ้อยคำ S14 — ไม่เปลี่ยน scope)" วางผิดที่ ทำให้อ่านเหมือนการแก้รอบ 3 จำกัดแค่ S14 — รวมใน A-56 |
| A-30 | PASS | นิยาม owner = ผู้ตั้งระบบ + ผู้อนุมัติ R3 ไม่ทำงานปฏิบัติการ (AF:684); ข้อยกเว้น bootstrap ครั้งเดียว ปิดเมื่อมี it_admin active (AF:686); test ที่ T-61 (TASKS:264) และ T-42 (TASKS:283). หมายเหตุ L: AF:686 บอกว่าข้อยกเว้นอยู่ "ใน wizard" แต่ wizard (T-20..T-24) เป็นโบนัส (GAPS:37) ส่วนที่ทำจริงคือหน้าจัดการผู้ใช้ของ T-42 (แกน) |
| A-31 | **PARTIAL** | แก้แล้ว: T-13 (TASKS:207), T-42 (:283 ไม่มี "admin ≥ 2" แล้ว — grep 0), T-44 (:287), T-61 (:263–264), PLAN:33, SECURITY:27, :54. **ค้าง:** SECURITY:56 ยังเขียนแบบไม่มีเงื่อนไข "อนุมัติโดย **it_admin ≠ ผู้ขอ**" (ขัด R2 ที่ให้ it_admin อนุมัติคำขอตัวเองได้ เช่น ปลดล็อก/รีเซ็ต AF:683); T-51 (TASKS:301) "card ระดับ **R2+ ต้อง owner อนุมัติร่วม**" ขัด AF:683 (R2 = it_admin คนเดียว + step-up + แจ้ง owner) — รวมใน A-50 |
| A-32 | **PARTIAL** | แก้แล้ว: ตารางเทียบ L/tier/Gate/§5.17 → R (AF:689), นิยาม `requester_kind` (AF:690), สคีมา `fm_approval` มี `requester_kind`, `risk`, `approvers[]` (AF:678). **ค้าง:** ตารางเทียบทำให้ L0→R1, L1→R2 ซึ่งต้องมีผู้อนุมัติ (+ step-up สำหรับ R2, AF:682–683) ขัดกับ L0 "รันได้เสมอ"/L1 "รันเองได้ตามนโยบายไซต์" (AF:219–220) และ §6.1 (AF:828) — ดู A-49; AF:684 ยังเขียน "ผู้ขอเป็นระบบ/LLM/**แชทพนักงาน**" ขณะที่ AF:690 ให้แชทที่ผู้ใช้กดยืนยัน = `human` (T-61 TASKS:264 ใช้ "LLM/แชท" เช่นกัน) |
| A-33 | PASS | โครงเดียว: proxy → `trusted_proxies = [IP ของ proxy]` + T-12 ทดสอบ XFF ผ่าน proxy + proxy ต้องเห็น IP จริงไม่งั้นปิดโซน (AF:805, TASKS:206); QR เมื่อโซนปิดใช้ `report.allowed_cidrs` fail closed ถ้าว่าง (AF:809). ปัญหา NAT ของ `allowed_cidrs` แยกเป็น A-46 |
| A-34 | PASS (ตามการตัดสินของผู้ใช้) | HTTPS เป็นโบนัสพร้อมผลกระทบเขียนไว้ตรงๆ: cookie `Secure` + ผลค้น Google แบบมีเงื่อนไข "ไม่พบข้อความที่ยืนยันกรณี IP ส่วนตัวโดยตรง ต้องทดสอบ… spike ใน T-42" (AF:807); T-72 ระบุว่าอาจกลายเป็นเงื่อนไขของล็อกอินเครื่องอื่น (TASKS:342); `server.allow_http_lan` ย้ายออกจาก `departments.yaml` (AF:411). ผลขัดกับการตัดสินอีกข้อของผู้ใช้ → A-45 |
| A-35 | PASS | T-74 (TASKS:345–346) สร้าง user/กลุ่ม/sudoers/wrapper/`fm-verify.sh` มี acceptance และวางก่อน T-05/T-60/T-63/T-70/T-75 (TASKS:360); T-70 พึ่ง T-74 (:337). หมายเหตุ L: T-05 (TASKS:81) ยังอ้าง "(T-65/ops box)" แทน T-74 (A-56) |
| A-36 | PASS | T-65 เหลือส่วน DB (TASKS:324–325), ส่วนผสานย้ายไป T-75 (TASKS:347 พึ่ง T-65/T-74/T-07/T-18/T-36); ไม่ซ้ำ T-12/T-18 (RLS ใช้ "ตารางทดสอบในฐาน template"); `fm_exec_*` ระบุครั้งเดียว; "sudo" เหลือเฉพาะ T-74 ที่ต้องใช้จริง (TASKS:345, :360, GAPS:26) |
| A-37 | **PARTIAL** | แก้แล้ว: D14 ลง §5.13 (AF:317), freeze `LaneRunner` (AF:318), §5.20 ใช้ `LaneRunner` (AF:530), §7 (AF:857), §9 M4d (AF:889), SECURITY:76, PLAN:176. **ค้าง:** AF:325 "แต่ละ lane **คือ minishell หนึ่งตัว**", แผนภาพ AF:328–330 ทุก lane เป็น minishell, AF:352/:354 อธิบาย pipeline/ความขนานด้วย minishell (มีหมายเหตุ AF:317 ครอบไว้ แต่ประโยค "แนวคิด" ยังเป็นค่าเริ่มต้นผิด); **AF:796 ยังเรียกตัวรัน cli-lane ว่า "executor Python"** (จุดที่ FX-15 สั่งแก้ — ชนคำศัพท์ `action-executor` ของ A-4); PLAN:227 (M4d acceptance) ยังทดสอบ payload shell แบบ minishell — รับได้ถ้าตั้งเป็นเคสของตัวรันตัวเลือก |
| A-38 | **PARTIAL** | แก้แล้ว: CSP header ใน T-07 (TASKS:144), XSS แชทใน T-09 (:176), PWA แยกเป็น T-76 มี acceptance (:349–350), ข้อยกเว้นแคชใบงานตรงกันระหว่าง T-26 (:233) และ SECURITY:78. **ค้าง:** T-04 (Batch A, TASKS:67) ยังบังคับ Playwright แต่ไม่พึ่ง/ไม่อ้าง T-69 และ T-69 ไม่อยู่ในกราฟ (TASKS:360–366); ตำแหน่ง service worker ของ T-76 ทำไม่ได้ภายใน whitelist ของตัวเอง (A-54) |
| A-39 | **PARTIAL** | แก้แล้ว: วง T-40↔T-63 ถูกตัด (TASKS:267, :277); T-70..T-78 อยู่ในกราฟ (TASKS:360, :366); M4b มี T-78 (:354); T-46→T-32 (:289), T-55→T-21 (:310); T-61/T-42 ไม่พึ่ง T-35 (:263, :282); T-71 ไม่พึ่ง T-12/T-48 (:340); ช่อง worker ระดับ 2 นิยามที่ AF:284. **ค้าง (แกนยังพึ่งโบนัส):** T-75 (แกน GAPS:31) พึ่ง **T-36** (โบนัส GAPS:37) (TASKS:347); T-64 ("ก่อน demo ให้คนอื่นใช้" GAPS:33) พึ่ง **T-35, T-39** (โบนัส GAPS:37–38) (TASKS:269); เจ้าของ `fm_audit` เป็นโบนัส (A-47); ช่องระดับ 2 ฝั่ง control plane ไม่มีเจ้าของ (A-52) — รวมใน A-55 |
| A-40 | PASS | threat model จุด QR ใน SECURITY:61 (ผู้โจมตี/ภัย/มาตรการ/test); `fm_report` ในรายการตาราง (AF:738) เจ้าของ T-71 (TASKS:340); T-71 (endpoint) กับ T-77 (viewer, TASKS:351) แยก agent/ไฟล์; T-71 อยู่ใต้ `floormon/server/**` ของ T-07 แบบระบุว่า "ทำหลัง T-07 ผ่าน Gate B ไม่ขนาน"; `deploy/db/**` (T-65) / `deploy/proxy/**` (T-72) / `deploy/ops/**` (T-74) ไม่ทับกัน |
| A-41 | PASS | Web Push ผ่านเซิร์ฟเวอร์บุคคลที่สาม เนื้อหาไม่มีข้อมูลลับ (AF:808); owner นอก LAN = R3 ค้าง fail closed (AF:687); PLAN:271 บันทึก "ผู้ใช้ยืนยัน… owner อนุมัติ R3 ผ่านมือถือ" (ตารางสถานะของ architect ข้างบนยังบอกว่า "ค้าง" — PLAN ใหม่กว่า). ผลขัดกับ HTTPS โบนัส → A-45 |
| A-42 | PASS | AF:685 ระบุข้อจำกัด "ระบบตรวจได้แค่คนละบัญชี/`sub` ไม่ใช่คนละคน" + ข้อกำหนดกระบวนการ owner ต้องไม่ใช่ IT |
| A-43 | **PARTIAL** | แก้แล้ว: T-17 (TASKS:218) ใช้ถ้อยคำ SEC-9; SECURITY:48 เขียนใหม่ชัด; "วัดแล้ว" อ้าง MEASUREMENTS (AF:411 → M-1, AF:750 → M-2..M-4 — ตรงกับ MEASUREMENTS:7–10); license Docker Desktop อยู่ใน GAPS:75 พร้อมเงื่อนไขที่ค้นได้และบอกว่าบริษัทต้องตรวจเอง. **ค้าง:** AF:725 ยังเขียน "เงื่อนไข license ของ Docker Desktop … **ยังไม่ได้ตรวจเงื่อนไขล่าสุด**" และปิดย่อหน้าด้วย "ซอฟต์แวร์โอเพนซอร์ส **ไม่มีค่า license**" ต่อจากเรื่อง Docker Desktop — ขัด GAPS:75 และอ่านได้ว่า Docker Desktop ฟรี (A-58) |
| A-44 | **PARTIAL** | แก้แล้ว: หัว AF:4 วันที่ 2026-11-26; D20 สถานะ LINE ขาออกเป็นตัวเลือกของ T-66 (AF:109); PLAN:32/:44 "6 แผนก" = ออฟฟิศ 6 แผนก + `production` หน้างาน → สอดคล้องกับ 7 (ไม่ใช่ข้อผิด). **ค้าง:** เลขหัวข้อ §5.28 → §5.30 (AF:776, :798) ยังไม่มี §5.29; D20 (AF:109) อยู่ก่อน D19 (AF:110) และยังเขียน QR "ออกแบบทีหลัง"; GAPS:3 "อัปเดต: 2026-11-25"; PLAN:134, :269, :270 ยัง "ยังไม่ออกแบบจุดแจ้งปัญหา" ขัด PLAN:34; AF:744 "ไฟล์ดิสก์ของ WSL"; AF:255 รายชื่อแผนก "ข้อเสนอ… รอผู้ใช้ยืนยัน" ขณะที่ PLAN:32 "ผู้ใช้เลือก" |

**Spot-check A-1..A-22 (ถอยหลังจากการแก้รอบ 3?):** A-1 คงอยู่ (AF:97, :231, :531); A-2 (AF:202, :240); A-4 grep "executor lane" = 0 แต่ AF:796 "executor Python" (นับใน A-37); A-5 (TASKS:81–82); A-12 (AF:385); A-13 แหล่งเดียว `fm_audit` (SECURITY:87, TASKS:258) แต่เจ้าของขัดกัน (A-23/A-47); A-19 (AF:360); A-22 (SECURITY:101) — ไม่พบการถอยหลังอื่น

### ข้อใหม่ (A-45..A-58)

| ID | ระดับ | พบอะไร | หลักฐาน | ทางแก้ที่เสนอ (ไม่ได้แก้เอง) |
|---|---|---|---|---|
| A-45 | **H** | **การตัดสินสองข้อของผู้ใช้ขัดกัน: "owner อนุมัติ R3 ผ่านมือถือ" กับ "HTTPS เป็นโบนัส":** cookie เซสชันเป็น `Secure` และ AF เองสรุปว่าถ้าผล spike เป็นจริง "แกนเดโมล็อกอิน Google ได้เฉพาะที่เครื่องเซิร์ฟเวอร์ (`localhost`)" → owner (มือถือ), it_admin (คอมตัวเอง) และ dept_member ที่คุยกับ agent แผนก (T-78 แกน) ล็อกอินจากเครื่องอื่นไม่ได้ในแกนเดโม; R3/R2 step-up ทำได้เฉพาะที่หน้าจอเซิร์ฟเวอร์ ซึ่งยังเพิ่มความเสี่ยง "สองบัญชีคนเดียว" (A-42) เพราะทั้งสองบทบาทต้องใช้เครื่องเดียวกัน; §5.25 ก, T-61, PLAN §7 ข้อ 9 และ GAPS ไม่กล่าวถึงผลนี้ | AF:557 (`Secure`), :807, :684 ("UI/PWA บนมือถือ"); PLAN:271; GAPS:31 (T-72 โบนัส, T-76 "ถ้ามีเวลา"), :49 (T-42 แกน); TASKS:342, :349 | ถามผู้ใช้ให้เลือกหนึ่ง: (ก) ยก "HTTPS ใน LAN" ของ T-72 เป็นแกน (แยก Web Push/PWA มือถือเป็นโบนัส) หรือ (ข) เขียนชัดใน AF §5.25 ก/§5.30, T-61, PLAN §7 ข้อ 9, GAPS ว่าแกนเดโม = ล็อกอิน/อนุมัติที่เครื่องเซิร์ฟเวอร์เท่านั้น พร้อมข้อจำกัด A-42 · architect (+planner) |
| A-46 | **H** | **ผลวัด M-1 (WSL โหมด NAT) กระทบฟีเจอร์แกน ไม่ใช่แค่ฟีเจอร์โซนที่ถูกเลื่อน:** จุด QR (T-71/T-77 แกน) ต้องให้มือถือใน LAN เข้าถึงเซิร์ฟเวอร์ใน WSL และตัดสิน `report.allowed_cidrs` จาก IP ต้นทาง — ภายใต้ NAT การเชื่อมจาก LAN ต้องผ่าน port forward และเห็นเป็น IP ของโฮสต์/เกตเวย์ (ตามที่ AF:411 เขียนเอง) → ถ้า `allowed_cidrs` เป็นซับเน็ต LAN จะปฏิเสธทุกคน, ถ้าใส่ IP เกตเวย์จะรับทุกคนรวม guest; T-71 acceptance "คำขอจากโซน guest ถูกปฏิเสธ" พิสูจน์ไม่ได้บนเครื่องนี้; ไม่มี task ใดตั้ง `networkingMode=mirrored` หรือ port forward ฝั่ง Windows (T-65 ตั้ง `.wslconfig` เฉพาะหน่วยความจำ) และ AF:809/SECURITY:61 ไม่บอกข้อจำกัดนี้ | MEASUREMENTS:7 (M-1); AF:411, :809; SECURITY:61; TASKS:325, :340–341; GAPS:31 | ใส่ขั้น "เลือกโหมดเครือข่าย WSL + ทดสอบว่าไคลเอนต์ LAN เห็นเป็น IP จริง" เป็นงานแกนที่มีเจ้าของ (T-65 หรือ task ใหม่) ก่อน T-71; ให้ `allowed_cidrs` อยู่ใต้เงื่อนไขสภาพแวดล้อมเดียวกับโซน (ไม่ผ่าน = ปิดจุด QR หรือใช้ kiosk บนเครื่องเซิร์ฟเวอร์) และเขียนใน AF §5.30/SECURITY:61 · architect |
| A-47 | **H** | **ตาราง audit (`fm_audit`) ถือโดยงานโบนัส แต่ถูกเขียนโดยงานแกนตั้งแต่ Batch A, และ AF กับ TASKS ระบุเจ้าของต่างกัน:** T-36 (เจ้าของ migration ตาม TASKS) อยู่กลุ่มโบนัส; งานแกนที่ต้องเขียน audit: T-05 ("บันทึก audit ว่าส่งข้อมูลประเภทใด", Batch A), T-42 (audit การปฏิเสธล็อกอิน/เปลี่ยนบทบาท), T-61/T-63 (executor "ผลการกระทำทุกครั้งลง audit"), T-78 (handoff "บันทึก audit"), T-20; T-75 (แกน) พึ่ง T-36 ตรงๆ; AF:738 บอก T-02/T-65 | TASKS:48, :258, :75, :283, :347, :355; AF:699, :738, AF:550; GAPS:37 | เลือกเจ้าของเดียว: ย้ายตาราง `fm_audit` + ตัวเขียน INSERT/hash chain ขั้นต่ำเข้า T-02 (แกน) และให้ T-36 เหลือ SEC-7 (ตรึง head + ตัวตรวจ) เป็นโบนัส หรือยก T-36 เป็นแกน; แก้ AF:738 และ TASKS:48 ให้ตรงกัน · architect |
| A-48 | **H** | **RLS ที่ผูกกับค่า session `fm.dept` ปลอมได้โดย worker ระดับ 2:** AF ให้ RLS ใช้ค่า `fm.dept` "ที่ control plane ตั้งต่อ session" แต่ระดับ 2 (ค่าเริ่มต้นทุกแผนก) worker ต่อ DB เองด้วย role `fm_dept_<id>` — ค่า custom GUC ตั้งได้โดย session ใดก็ได้ (`SET fm.dept = 'B'`) จึงไม่ใช่ขอบเขตความปลอดภัยเมื่อผู้ต่อไม่ใช่ control plane; AF:729 บอกแค่ "`fm_dept_<id>` เห็นเฉพาะแถวของแผนกตัวเอง" โดยไม่ระบุกลไก; T-65 ทดสอบเฉพาะ "RLS `fm.dept=A` เห็นแถว B ไม่ได้", T-70 ทดสอบแค่ "เชื่อมต่อ DB role ของ B ไม่ได้" | AF:734, :729, :284; TASKS:325, :338 | policy สำหรับ role `fm_dept_<id>` ผูกกับ `current_user`/การเป็นสมาชิก role ไม่ใช่ GUC; ใช้ GUC เฉพาะ role `fm_control`; เพิ่ม test ใน T-65/T-70: เชื่อมด้วย `fm_dept_A` แล้ว `SET fm.dept='B'` ต้องไม่เห็นแถว B · architect |
| A-49 | M | **ตารางเทียบระดับ (A-32) ขัดกับการรันอัตโนมัติของ runbook:** L0→R1 และ L1→R2 (R2 = it_admin อนุมัติ + step-up ≤5 นาที + แจ้ง owner) แต่ §5.7 ให้ L0 "รันได้เสมอ" และ L1 "รันเองได้ตามนโยบายไซต์", §6.1 ให้ L1 รันเอง; R1 รวม "เปิด ticket" ซึ่งจุด QR/ระบบทำโดยไม่มีผู้อนุมัติ — ไม่ชัดว่า R1/R2 หมายถึง "ต้องขออนุมัติ" หรือ "ชั้นของผู้อนุมัติถ้าต้องขอ"; T-61 ถูกสั่งให้ปฏิเสธ action ที่ไม่ระบุระดับ จึงจะชนกับ runbook อัตโนมัติ | AF:219–220, :682–683, :689, :828; TASKS:264 | เพิ่มชั้น "อัตโนมัติ (ไม่ต้องอนุมัติ)" หรือเขียนว่า L0/L1 ที่นโยบายอนุญาตได้รับยกเว้นและใครอนุญาตนโยบายนั้น (เป็น R3?); ปรับ test ของ T-61 · architect |
| A-50 | M | **ผู้อนุมัติการแก้ policy/workflow/card ยังไม่ตรงกับ R1–R3 (เศษของ A-31):** AF:643 "owner/it_admin อนุมัติ" (คนใดคนหนึ่ง) แต่ประโยคเดียวกันบอก "การแก้ policy เป็น R3" (ต้องทั้งสอง เมื่อผู้ขอ = AI/ระบบ); AF:527, T-41, T-55 "AI ร่าง … owner อนุมัติ" (คนเดียว); T-51 "R2+ ต้อง owner อนุมัติร่วม" ขัด AF:683; SECURITY:56 "it_admin ≠ ผู้ขอ" แบบไม่มีเงื่อนไข; AF:684 "แชทพนักงาน" vs AF:690 | AF:527, :643, :683–684, :690; TASKS:278, :301, :310; SECURITY:56 | grep แล้วแทนทุกจุดด้วยการอ้าง §5.25 ก + ระดับ R ที่ชัด (policy/workflow ที่ AI ร่าง = R3 → it_admin + owner) · architect |
| A-51 | M | **`LaneRunner` freeze แล้วแต่ไม่มีเจ้าของในแกน:** ผู้ทำคือ T-40 (โบนัส GAPS:38, พึ่ง T-61..T-63) ขณะที่ T-05 `claude_cli` (แกน, Batch A) เรียก `sudo -u fm-claude fm-lane-claude` เองโดยไม่ผ่าน `LaneRunner` → สองโค้ดทำเรื่องเดียวกัน; แผนที่โฟลเดอร์ AF:132 วาง "cli-lane controller" ไว้ใต้ `floormon/sandbox/` (scope ของ T-60 parse_worker) แต่ T-40 ใช้ `floormon/orchestrator/tools/**`; รูปแบบไฟล์งานที่ wrapper `fm-lane-<tool>` (T-74) อ่าน ไม่ผูกกับ `job` ของ `LaneRunner` และไม่มีใครถือทะเบียน `template_id` | AF:132, :318, :362; TASKS:81, :277, :345; GAPS:38 | ตั้ง `LaneRunner` ขั้นต่ำ (Python) เป็นงานแกนเจ้าของเดียว วางก่อน T-05 ส่วน `claude_cli`; ระบุรูปแบบ job file ที่ wrapper อ่านใน AF §5.13; แก้ §4 · architect |
| A-52 | M | **ช่องสื่อสาร worker ระดับ 2 ฝั่ง control plane ไม่มีเจ้าของ และสัญญาไม่ครบ:** AF:284 กำหนด unix socket + `ProviderRouter` ตรวจ dept ตรงกับ worker แต่ T-70 scope มีแค่ `floormon/departments/worker/**`, T-78 รันในโปรเซส (ระดับ 1), T-54 ไม่มีส่วนรับคำขอจาก worker; นิยามแค่ข้อความเข้า `{dept, user_ref, text}` ไม่มี schema ของคำตอบ/คำขอ LLM/handoff/ข้อผิดพลาด; T-70 acceptance ไม่ทดสอบ "worker A ขอ LLM ในนาม dept B ถูกปฏิเสธ"; ก่อน T-70 เสร็จ แผนก `confidential` รันระดับ 1 ใน T-78 ซึ่ง AF:283, :285 ห้าม (ควรจำกัดเป็นข้อมูลสังเคราะห์) | AF:283–285; TASKS:337–338, :354–355, :308 | freeze schema ข้อความทั้งสองทางใน §5.11; มอบฝั่ง control plane ให้ T-78 หรือ T-70 (ขยาย scope); เพิ่ม test dept ปลอม; ระบุใน T-78 ว่าใช้ข้อมูลสังเคราะห์จนกว่า T-70 ผ่าน · architect |
| A-53 | M | **T-65 กับ T-74 วางขนานกันแต่ T-65 ต้องใช้ผลของ T-74:** T-65 ข้อ (3) "ไฟล์รหัสผ่านต่อ role สิทธิ์ 0600 ใน WSL" และ AF:728 ให้ "เจ้าของเป็น OS user ของ role นั้น" — OS user (`fm-core`, `fm-exec-*`, `fm-dept-<id>`) สร้างโดย T-74 | TASKS:324, :345, :360–361; AF:728 | ให้ T-65 ข้อ (3) พึ่ง T-74 (หรือให้ T-74 เป็นผู้ chown ไฟล์ที่ T-65 สร้าง) และแก้กราฟ · architect |
| A-54 | M | **T-76 ทำตามสเปกของตัวเองไม่ได้ภายใน whitelist:** service worker ต้อง "วางที่ราก path ที่ serve หรือส่ง `Service-Worker-Allowed`" แต่ scope = `floormon/viewer/pwa/**` เท่านั้น (ราก `floormon/viewer/` เป็นของ T-04, header เป็นของ T-07 `floormon/server/**`) | TASKS:349, :64, :141 | เพิ่มไฟล์ SW ที่ราก (เช่น `floormon/viewer/sw.js`) ใน whitelist ของ T-76 แบบลำดับเวลา หรือเพิ่ม header ใน T-07 · architect |
| A-55 | M | **ความสัมพันธ์แกน/โบนัสที่ยังขาด (เศษของ A-39):** T-64 (ต้องมีก่อน demo) พึ่ง T-35/T-39 (โบนัส); T-75 (แกน) พึ่ง T-36 (โบนัส); T-66 (อีเมล TLS = ช่องแจ้ง owner/IT หลักของ R2 และจุด QR) ไม่ถูกจัดกลุ่มใน GAPS §2 เลย; T-78 ใช้ `llm_policy`/บล็อก `api:*` (T-54) แต่ไม่ระบุพึ่ง T-54; T-71 acceptance ต้องให้ executor/authz ปฏิเสธ `human-anon` (T-61..T-63) แต่ไม่ระบุพึ่ง; T-04 ใช้ Playwright จาก T-69 ที่ไม่อยู่ในกราฟ; T-72↔T-76 พึ่งกันแบบมีเงื่อนไข (วงอ่อน) | TASKS:269, :347, :320, :354, :341, :67, :342, :349; GAPS:31–38; AF:683, :818 | จัดกลุ่ม T-66 (น่าจะแกน); แยกส่วนที่ T-64 ต้องการออกจาก T-35/T-39 หรือยกขึ้นแกน; เติม dependency ที่ขาด; ใส่ T-69 ก่อน T-04 ในกราฟ · architect |
| A-56 | L | **อ้างอิงค้างหลังแยก T-65/เพิ่ม T-74:** AF:362 "ทดสอบใน T-05/T-65", AF:411 (T-65 ทดสอบ LAN IP/collector), AF:728 "test ใน T-05/T-65" → ควรเป็น T-74/T-75/T-12; TASKS:81 "(T-65/ops box)" → T-74; ป้ายสถานะ T-68 "รอ auditor ตรวจซ้ำรอบ 2" (TASKS:332); หัว TASKS "(รอบ 1–2)" และ "รอบ 3–7 ยังไม่แตก" (TASKS:1, :6) ขัดกับ T-70..T-78 ที่แตกแล้ว | ตามที่อ้าง | แก้ถ้อยคำ · architect |
| A-57 | L | **กติกาไฟล์ร่วมยังเปิดช่องชนกัน:** migration "ไฟล์เลขใหม่เท่านั้น" ไม่มีวิธีจัดสรรเลขเมื่อหลาย task รอบ 3 ทำขนาน (T-18/T-45/T-46/T-48/T-50/T-54/T-61/T-71 ล้วนได้ `floormon/store/migrations/**`) → สองคนเลือกเลขเดียวกัน; `docs/MEASUREMENTS.md` ถูกสั่งให้เขียนโดย T-03b, T-07, T-70, T-75 ที่ไม่มีไฟล์นี้ใน whitelist (มีเฉพาะ T-17/T-28/T-67) | AF:738; TASKS:109, :144, :338, :348, :217, :237, :327 | ตั้งชื่อ migration ด้วย prefix ต่อ task หรือ timestamp + ตัวรันตรวจลำดับ; เพิ่ม MEASUREMENTS ใน whitelist แบบ "ต่อท้ายส่วนของ task ตัวเองเท่านั้น" · architect |
| A-58 | L | **ความแม่นของข้อความที่อ่านเหมือนยืนยันแล้ว:** AF:725 Docker Desktop "ยังไม่ได้ตรวจ" + "ไม่มีค่า license" ขัด GAPS:75; MEASUREMENTS ไม่บันทึกผลดิบ/เวอร์ชัน (WSL, Docker Desktop, เวลา) ที่ทำให้ตรวจซ้ำได้ตามมาตรฐานที่ T-67 กำหนดเอง (TASKS:328) และ M-4 "ใช้หน่วยความจำก้อนเดียวกัน" เป็นข้อสันนิษฐาน (เขียนไว้ถูกต้อง) แต่ PLAN:32/AF:282 ใช้เป็นฐานงบ RAM; T-65 acceptance "ตรวจเงื่อนไข license ของ Docker Desktop" ปิดไม่ได้โดย worker เพราะต้องรู้รายได้/บริษัทแม่ของบริษัท (GAPS:75) | AF:725, :282; GAPS:75; MEASUREMENTS:3–12; TASKS:325, :328; PLAN:32 | แก้ AF:725 ให้อ้าง GAPS:75; เพิ่มคอลัมน์ "ผลดิบ/เวอร์ชัน/เวลา" ใน MEASUREMENTS; เปลี่ยน acceptance ของ T-65 เป็น "บันทึกเงื่อนไขและส่งให้บริษัทยืนยัน" · architect |

### ตรวจเฉพาะที่ผู้สั่งงานถาม
- **(a) task ใหม่ T-74..T-78, T-71/T-72/T-65 ที่ปรับ:** ID ไม่ซ้ำ (ไล่หัว task ทั้งไฟล์; ไม่มี T-73) ✓; dependency ที่อ้างมีอยู่จริงทั้งหมด ✓; ไม่มีวงแข็ง (T-40↔T-63 ตัดแล้ว) — มีวงอ่อน T-72↔T-76 (A-55) และพึ่งพาที่ขาด T-65→T-74 (A-53); scope ไม่ทับในลำดับเดียวกัน ยกเว้น SW ของ T-76 (A-54) และ MEASUREMENTS (A-57); ทุก task ใหม่มี acceptance ✓; อยู่ในกราฟ TASKS:360–366 และ GAPS:31 ✓
- **(b) โมเดลอนุมัติ:** owner/bootstrap/ตารางเทียบ/`requester_kind` มีครบ (AF:678–690) ✓; T-13/T-42/T-44/T-61 สอดคล้อง ✓; "admin ≥ 2" grep 0 ✓; ค้าง: SECURITY:56, T-51, T-41/T-55, AF:643 (A-50) และความหมาย L0/L1 อัตโนมัติ (A-49)
- **(c) freeze:** `SessionVerifier` (AF:240) ตรงกับ T-07/T-08 ✓ (T-42 ไม่อ้างชื่อ — L); `LaneRunner` (AF:318) ไม่มีเจ้าของในแกน (A-51)
- **(d) ตาราง vs เจ้าของ migration:** ทุกตารางที่ task สร้างมีเจ้าของ ✓ ยกเว้น `fm_audit` ที่มีสองแบบและเจ้าของเป็นโบนัส (A-23/A-47); เลข migration ชนกันได้ (A-57)
- **(e) ช่อง worker ระดับ 2:** นิยามที่ AF:284 สอดคล้องกับ T-70/T-78 ในหลัก ✓ แต่ฝั่ง control plane ไม่มีเจ้าของ/สัญญาไม่ครบ (A-52) และ RLS ปลอมได้ (A-48)
- **(f) PostgreSQL ทาง ค:** สอดคล้องใน AF D17 (:107), §5.26 (:725–738), SECURITY:60, T-65, GAPS:74–75, :101 ✓; "peer" เหลือเฉพาะในความหมาย "ไม่ใช้/เสียไป/ทางเลือก ก" (AF:107, :728; SECURITY:60) และ "peer ของ proxy" (AF:411, TASKS:206) ✓; "unix socket" ใช้กับ executor/worker ไม่ใช่ DB ✓; ไม่พบการติดตั้ง PostgreSQL ใน WSL เป็นทางปัจจุบัน ✓; คำค้าง: AF:744 "ไฟล์ดิสก์ของ WSL" (A-44)
- **(g) แกนพึ่งโบนัส:** ยังมี T-75→T-36, T-64→T-35/T-39, เจ้าของ `fm_audit`, owner มือถือ→HTTPS (A-45, A-47, A-55)

### Honesty checks
- ตรงกับหลักฐาน: AF:411 อ้าง M-1 ถูกต้องและสรุป "ฟีเจอร์โซนใช้ไม่ได้จนกว่าตั้ง mirrored" ✓; AF:750 อ้าง M-2..M-4 ✓ (M-2 = 3810 MB ≈ 3.7 GiB); M-4 เขียนว่าเป็นข้อสันนิษฐาน ✓; ผลค้น Google/iOS/Docker ระบุแหล่งและขอบเขตความไม่แน่นอน (AF:807, :808, GAPS:75) ✓
- ยังอ่านเหมือนยืนยัน/สมมติ: ผล NAT (M-1) ถูกนำไปใช้กับโซนแต่ไม่ถูกนำไปใช้กับ `allowed_cidrs`/การเข้าถึงจาก LAN ของจุด QR (A-46); AF:725 "ไม่มีค่า license" (A-58); M-2 วัด "ขณะมีงานอื่นรันอยู่" — ใช้เป็นงบได้แค่คร่าวๆ (เขียนไว้แล้ว ✓); ไม่พบคำว่า "วัดแล้ว" ที่ไม่มีหลักฐานในรอบนี้

### Integration gate (เอกสาร → เริ่ม T-00/T-65/Batch A ได้หรือยัง)
- build/test: ไม่มีโค้ด — N/A
- contract ระหว่างเอกสาร: **ไม่ผ่าน** — H: A-45, A-46, A-47, A-48
- interface ที่ freeze: `SessionVerifier` ผ่าน; `LaneRunner` freeze แล้วแต่ไม่มีเจ้าของแกน (A-51)
- scope: ไม่มีการทับในลำดับขนาน ยกเว้น A-54/A-57 (M/L); บันทึก scope ของ T-68 ครบ (ป้ายสถานะค้าง — A-56)
- **ผล:** **T-00 เปิด** (เขียน `docs/BASELINE.md` อย่างเดียว ไม่พึ่งข้อใดข้างบน — เริ่มได้เมื่อผู้ใช้สั่ง) · **T-65 ปิด** จนกว่า A-47 (เจ้าของ/trigger `fm_audit`), A-48 (การออกแบบ/test RLS ใน acceptance ของ T-65), A-53 (พึ่ง T-74) แก้ในเอกสาร และควรตัดสิน A-46 (โหมดเครือข่าย WSL อยู่ใน `.wslconfig` ที่ T-65 ตั้ง) · **Batch A ปิด** เพราะต้องหลัง T-65 ตามกราฟ และ T-02 (scope ตาราง audit — A-47), T-05 (`LaneRunner` — A-51) ได้รับผลกระทบ; T-01/T-03/T-04 ไม่ถูกกระทบโดยตรง (T-04 ต้องระบุแหล่ง Playwright — A-38) · งานรอบ 3 ที่แตะอนุมัติ (T-13, T-41, T-42, T-44, T-51, T-55, T-61) ไม่ควรเริ่มจนกว่า A-45, A-49, A-50 แก้; T-70/T-78 ไม่ควรเริ่มจนกว่า A-48, A-52

### งานแก้ที่เสนอ (ให้ architect เพิ่มใน TASKS.md — ไม่ได้แก้ TASKS.md ตามคำสั่ง)

| FX | ปิดข้อ | สาเหตุราก | agent / scope |
|---|---|---|---|
| FX-20 | A-45, A-46 | การตัดสินเรื่องเครือข่าย (HTTPS โบนัส, WSL NAT ที่วัดได้) ถูกบันทึกเป็นข้อเท็จจริงแยกจุด แต่ไม่ถูกไล่ผลไปยังฟีเจอร์แกนที่ต้องให้เครื่องอื่นเข้าถึง (ล็อกอิน, อนุมัติ owner, จุด QR) | architect (+ถามผู้ใช้ 1 คำถาม: HTTPS แกนหรือแกนเดโมเครื่องเดียว) · AF §5.15/§5.25 ก/§5.30, SECURITY:61, TASKS T-61/T-65/T-71/T-72, GAPS, PLAN §7 ข้อ 9 (planner) |
| FX-21 | A-47, A-23 | กติกา migration แก้ทีละตารางแต่ไม่ตรวจว่าเจ้าของอยู่กลุ่มแกนและไม่ไล่ AF:738 | architect · AF:738, TASKS T-02/T-36/T-75, GAPS |
| FX-22 | A-48, A-52 | ระดับ 2 ถูกยกเป็นค่าเริ่มต้นโดยใช้กลไก RLS ที่ออกแบบไว้สำหรับ control plane ที่ไว้ใจได้ และฝั่ง control plane ของช่องไม่ถูกมอบหมาย | architect · AF §5.11/§5.26, TASKS T-65/T-70/T-78 |
| FX-23 | A-49, A-50, A-31, A-32 | ตาราง R1–R3 เพิ่มหลังระบบ L0–L2/อนุมัติ policy เดิม โดยไม่กำหนดความหมาย "อัตโนมัติ" และไม่ grep จุดอนุมัติ policy/workflow/card | architect · AF §5.7/§5.20/§5.23/§5.25 ก/§6.1, SECURITY:56, TASKS T-41/T-51/T-55/T-61 |
| FX-24 | A-51, A-37 | D14 เปลี่ยนตัวรันและ freeze interface แต่ไม่กำหนดเจ้าของโค้ดในแกน | architect · AF §4/§5.13/§5.28, TASKS T-05/T-40/T-74 (+ task ใหม่ถ้าแยก `LaneRunner`) |
| FX-25 | A-53, A-54, A-55, A-57, A-38 | task ใหม่ถูกเพิ่มโดยตรวจ ID/กราฟแต่ไม่ตรวจว่า output ทำได้ภายใน whitelist และพึ่งพาครบ | architect · TASKS (T-04/T-64/T-65/T-66/T-71/T-72/T-76/T-78 + กติกา migration/MEASUREMENTS), GAPS §2 |
| FX-26 | A-56, A-58, A-43, A-44, A-3 | ถ้อยคำ/อ้างอิงไม่ถูกไล่ทั้งไฟล์หลังแยก task | architect (+planner สำหรับ PLAN:134/:269/:270) · AF, TASKS, GAPS, PLAN, MEASUREMENTS |

**สถานะ T-68:** ไม่ปิด — คงเป็น WIP (ไม่ได้แก้สถานะใน TASKS.md ตามคำสั่ง); ปิดได้เมื่อ FX-20..FX-26 เสร็จและ auditor ตรวจซ้ำรอบ 4

### สถานะแก้รอบ 4 (architect, 2026-11-26) — FX-20..FX-26 ยังไม่ผ่านการตรวจซ้ำโดย auditor

ผู้ใช้ตอบ: A-45 = "ได้" (ผมตีความเป็น: HTTPS ใน LAN เป็นงานแกน — ถ้าหมายถึงอีกทาง ให้แจ้ง); A-46 = ตั้ง WSL เป็น mirrored networking (สร้าง `.wslconfig` แล้ว **ยังไม่ได้รีสตาร์ท WSL เพราะจะหยุด Docker Desktop และ container ของโปรเจกต์อื่น** — เป็นงาน T-79 ที่ขออนุญาตก่อน)

| FX | ที่แก้ | ค้าง |
|---|---|---|
| FX-20 (A-45, A-46) | T-72 ส่วน HTTPS = แกน, Push/PWA = โบนัส; T-79 (mirrored + ทดสอบ IP จริง + firewall เฉพาะพอร์ต); T-12/T-71/T-72 พึ่ง T-79; จุด QR ภายใต้ NAT = ปิดจาก LAN; M-5/M-6 | ยังไม่รีสตาร์ท WSL ยังไม่ทราบว่า mirrored เข้ากับ Docker Desktop ของเครื่องนี้ไหม; ยังไม่ทราบว่าบริษัทมีโดเมนสำหรับใบรับรองไหม |
| FX-21 (A-47, A-23) | `fm_audit` + ตัวเขียนขั้นต่ำ → T-02 (แกน); T-36 เหลือ SEC-7; T-75 พึ่ง T-02; แก้ AF §5.26 | |
| FX-22 (A-48, A-52) | RLS ผูก role ไม่ใช่ GUC + test `SET fm.dept='B'`; สัญญาข้อความ worker + `SO_PEERCRED`; ฝั่ง control plane เป็นของ T-70; confidential ระดับ 1 ใช้ข้อมูลสังเคราะห์ | schema ละเอียดของ `ctx_ref`/`messages_ref` ยังไม่นิยาม |
| FX-23 (A-49, A-50, A-31, A-32) | ชั้นอัตโนมัติ (runbook L0/L1 ตามนโยบายไซต์ = ไม่ต้องขออนุมัติ; นโยบายนั้นเป็น R3); แทนถ้อยคำผู้อนุมัติที่ AF/T-41/T-51/T-55/SECURITY | §6.1/§5.7 ยังไม่เขียนอ้างตารางเทียบใหม่ |
| FX-24 (A-51, A-37) | T-80 `LaneRunner` ขั้นต่ำ (แกน) + job file/ทะเบียนเทมเพลต; T-05 เรียกผ่าน T-80; แผนที่โฟลเดอร์ `lanes/`; แก้ "executor Python" | แผนภาพ lane ใน §5.13 ยังวาดเป็น minishell (มีหมายเหตุ D14 ครอบ) |
| FX-25 (A-53..A-55, A-57, A-38) | T-65(3) รอ T-74; T-76 เพิ่มไฟล์ `sw.js`; T-78/T-71 เติม dependency; กฎชื่อ migration; กติกา MEASUREMENTS; T-04 Playwright → DOM test เบา | T-64→T-35/T-39 แค่ระบุในกลุ่ม ยังไม่แยก task |
| FX-26 (A-56, A-58, A-43, A-44, A-3) | อ้างอิง T-65→T-74/T-75/T-79; ป้ายสถานะ T-68; license Docker Desktop; หัว/วันที่ | หัว TASKS "รอบ 1–2"/"รอบ 3–7 ยังไม่แตก", เลข §5.29 ว่าง, D20/D19 ลำดับ ยังไม่แก้ |

---

## Re-audit T-68 round 4 2026-11-26 (auditor อิสระ — ไม่เชื่อตาราง "สถานะแก้รอบ 4" ข้างบน)

**วิธีตรวจ:** อ่านทั้งไฟล์ `ARCHITECTURE_FLOORMON.md` (AF, 929 บรรทัด), `TASKS.md` (377), `SECURITY.md` (125), `GAPS.md` (109), `MEASUREMENTS.md` (16); grep `PLAN.md` (`HTTPS|ข้อ 9|mirrored|S25|ยังไม่ออกแบบ|minishell|T-72|T-79|T-80|LaneRunner|โบนัส|ผู้ใช้ตัดสิน|ผู้ใช้ตอบ|owner`); grep ทั้ง 6 ไฟล์หา `executor Python|ผู้ขอ ≠|≠ ผู้ขอ|admin ≥|fm\.dept|ไฟล์ดิสก์ของ WSL|ไม่มี .wslconfig`; ไล่หัว task ทั้งไฟล์ด้วย grep (ID ไม่ซ้ำ: T-00..T-80 ยกเว้น T-73 ที่ตั้งใจเว้น); อ่านไฟล์ `C:\Users\<user>\.wslconfig` (อ่านอย่างเดียว) = `[wsl2]` + `networkingMode=mirrored` ตรงกับ M-5. เลขบรรทัด = ตามตัวอ่าน ณ วันนี้ · **ข้อจำกัด:** ตรวจเอกสารเท่านั้น ไม่มีโค้ด/เทสต์ (build/test = N/A); ไม่ได้รันคำสั่งใดนอกจากอ่าน/grep (ไม่ได้รัน `wslinfo`/`docker`); ไม่ได้ตรวจเอกสารภายนอก (Google, Apple, Docker) ซ้ำ; คำว่า "ผู้ใช้ตัดสิน/ตอบ" ตรวจไม่ได้จากเอกสาร ตรวจแค่ความสอดคล้องกับบันทึกของ architect เอง (AUDIT:366)

**สรุป:** 23 ข้อที่ตรวจ (A-45..A-58 + A-3, A-23, A-31, A-32, A-37, A-38, A-39, A-43, A-44): **PASS 11 · PARTIAL 12 · FAIL 0** · ข้อใหม่ A-59..A-66: **H 1 · M 4 · L 3** → **T-68 ยังปิดไม่ได้**

### ผลต่อข้อ

| ID | ผล | หลักฐาน (ไฟล์:บรรทัด ปัจจุบัน) |
|---|---|---|
| A-3 | PASS | AF:412 อ้างทดสอบที่ **T-79** (โหมดเครือข่าย) + **T-12** (ตัวตัดสินโซน) + collector Windows→`/ingest/events` ใน **T-75** — ตรงกับ TASKS:206 (T-12 "ต้องรันหลัง T-79"), :347 (T-75), :357–358 (T-79). หมายเหตุ L: AF:412 ยังเขียน "ไม่มี `.wslconfig`" ซึ่งไม่จริงแล้ว (M-5) → A-64 |
| A-23 | PASS | `fm_audit` เจ้าของเดียว = T-02: AF:739 "schema ฐานและตารางข้ามฟีเจอร์ (`fm_lease`, `fm_audit`) อยู่ที่ T-02 (T-65 มีแค่ role/grant/template)"; TASKS:48 (T-02 scope มี `fm_audit` + trigger/REVOKE + ตัวเขียน hash chain); TASKS:258 (T-36 "ตาราง/ตัวเขียนขั้นต่ำเป็นของ T-02; T-36 = ตรึง head + ตัวตรวจ — โบนัส", scope ไม่มี migrations) |
| A-31 | PASS | SECURITY:54, :56 ไม่มี "it_admin ≠ ผู้ขอ" แล้ว (grep `ผู้ขอ ≠|≠ ผู้ขอ|admin ≥` = 0 ใน 6 ไฟล์); T-51 TASKS:301 ใช้ R1/R2/R3 ตรง AF:683–685 |
| A-32 | PASS | AF:685 "ข้อความแชทที่ไม่มีผู้กดยืนยันส่งคำขอ (นิยาม `requester_kind` ด้านล่าง)" สอดคล้อง AF:691; สคีมา AF:679 มี `requester_kind`, `risk`, `approvers[]`. หมายเหตุ L: T-61 TASKS:264 ยังใช้คำว่า "ผู้ขอเป็น LLM/แชท" (ควรเป็น `requester_kind=system`) |
| A-37 | **PARTIAL** (L) | แก้แล้ว: AF:326 "แต่ละ lane คือตัวรัน (`LaneRunner` Python เป็นค่าเริ่มต้น; หรือ minishell…)"; grep "executor Python" = 0; AF:859 (§7). **ค้าง:** แผนภาพ AF:329–331 ยังวาดทุก lane เป็น `minishell`; AF:336–337, :353, :355 อธิบาย stdin/`__FM_DONE`/pipeline/ความขนานแบบ minishell (มีหมายเหตุ AF:317 ครอบ — รับได้ แต่ภาพยังชี้ค่าเริ่มต้นผิด) |
| A-38 | PASS | T-04 TASKS:67 "Playwright เมื่อ T-69 พร้อม; ก่อนนั้นใช้ DOM test เบา เช่น jsdom แบบ dev-only"; T-76 TASKS:349 มี `floormon/viewer/sw.js`. หมายเหตุ L: jsdom ต้องใช้ Node (dev-only) แต่ T-69 (TASKS:334) ไม่ได้ระบุ Node/jsdom |
| A-39 | **PARTIAL** | แก้แล้ว: T-75 พึ่ง T-02 (TASKS:347), T-64 อธิบายส่วนที่พึ่ง T-35/T-39 ว่าไม่ใช่แกนเดโมแรก (GAPS:33). **ค้าง:** งานแกน T-72 (ส่วน HTTPS) พึ่ง **T-12** ซึ่งอยู่กลุ่ม "ตัดไว้ทีหลัง" (TASKS:342 vs GAPS:42) → A-60; วงแบบมีเงื่อนไข T-72↔T-76 ยังอยู่ (TASKS:342 "T-76 เฉพาะส่วน Push" vs :349 "T-72 ถ้าต้องการติดตั้ง/Push") |
| A-43 | PASS | AF:726 "PostgreSQL เป็นโอเพนซอร์ส (ไม่มีค่า license); Docker Desktop มีเงื่อนไข license — ดู GAPS §2c" ตรง GAPS:76; T-65 TASKS:325 "worker ปิดข้อนี้เองไม่ได้" |
| A-44 | **PARTIAL** (L) | แก้แล้ว: GAPS:3 "อัปเดต: 2026-11-26"; AF:745 "นอก VM ของ WSL… (WSL/Docker Desktop)"; PLAN:134 ชี้ AF §5.30. **ค้าง:** ไม่มี §5.29 (AF:777 §5.28 → AF:799 §5.30); D20 (AF:109) อยู่ก่อน D19 (AF:110); PLAN:270 ยัง "ยังเปิด: ออกแบบจุดแจ้งปัญหาหน้างาน" ขัด AF §5.30/PLAN:134 |
| A-45 | **PARTIAL** | แก้แล้วในแกนความหมาย: AF:808 และ GAPS:31 ยก HTTPS ใน LAN เป็นแกน, Web Push/PWA เป็นโบนัส; T-72 แยกส่วน (TASKS:342). **ค้าง:** (1) การตัดสินบันทึกว่า "ผู้ใช้ตัดสิน" ทั้งที่ผู้ใช้ตอบแค่ "ได้" และ architect เขียนเองว่าเป็นการตีความ (AUDIT:366) → A-59 (2) GAPS ขัดกันเอง และงานแกนพึ่งงานที่ตัดไว้ทีหลัง → A-60 (3) acceptance ของ T-72 ไม่พิสูจน์ผลที่ทำให้เป็นแกน → A-61 (4) PLAN §7 ข้อ 9 (PLAN:271) ไม่พูดถึงผลต่อ HTTPS ตามที่ FX-20 ขอ → A-66 |
| A-46 | **PARTIAL** | แก้แล้ว: T-79 มี acceptance + ทางถอยไป NAT แบบไม่เงียบ (TASKS:357–358); T-12/T-71/T-72 พึ่ง T-79 (TASKS:206, :340, :342); AF:810 ห้ามใส่ IP เกตเวย์ NAT ใน `allowed_cidrs`; SECURITY:61 ระบุข้อจำกัด NAT; M-5 ซื่อสัตย์ว่ายังไม่มีผล/ไม่ได้ทดสอบ (MEASUREMENTS:13). **ค้าง:** ลำดับ/ขอบเขตของ T-79 กับ T-65/T-74 ขัดกัน → A-62 |
| A-47 | PASS | ดู A-23; T-75 พึ่ง T-02 (TASKS:347); T-80 พึ่ง T-02 สำหรับ `fm_audit` (TASKS:359). หมายเหตุ L: ย่อหน้ากราฟ TASKS:371 ยังเขียน "T-75 (ตรวจผสาน DB หลัง T-07/T-18/**T-36**/T-74)" → A-64 |
| A-48 | **PARTIAL** | แก้แล้ว: AF:735 RLS ของ `fm_dept_<id>` ผูก `current_user` ไม่ใช่ GUC, GUC ใช้กับ `fm_control` เท่านั้น "ไม่ใช่ขอบเขตความปลอดภัย", test `SET fm.dept='B'`; T-70 TASKS:338 มี test นี้. **ค้าง:** T-65 acceptance (TASKS:325) ยังทดสอบแค่ "RLS `fm.dept=A` เห็นแถว B ไม่ได้" (เส้นทาง GUC ที่ AF เองบอกว่าไม่ใช่ขอบเขตความปลอดภัย) และไม่มี test แบบผูก role; ผู้เขียน policy RLS บนตารางจริงไม่ถูกบังคับให้ผูก role → A-63 |
| A-49 | PASS | AF:690 "ชั้นอัตโนมัติ": L0 และ L1 ที่นโยบายไซต์อนุญาตไม่ต้องขออนุมัติรายครั้ง, การเปิด ticket/บันทึกเหตุไม่ใช่ action, "ผู้ตั้งนโยบายไซต์ที่อนุญาตรันอัตโนมัติเป็น R3"; สอดคล้อง AF:219–221 (§5.7) และ AF:830 (§6.1 ข้อ 5). หมายเหตุ L: T-61 acceptance (TASKS:264) ไม่มี test ว่าชั้นอัตโนมัติไม่ถูกปฏิเสธโดยกฎ "action ไม่ระบุระดับ = ปฏิเสธ" |
| A-50 | **PARTIAL** (L) | แก้แล้ว: AF:644 "อนุมัติแบบ R3 คือ it_admin + owner"; T-41 TASKS:278, T-55 :310 "R3 (it_admin + owner)"; T-51 :301; SECURITY:56. **ค้าง:** AF:528 (§5.20 Setup workflow) ยัง "AI ร่าง, **owner อนุมัติ**" (คนเดียว) — workflow ที่ AI ร่างเป็นการแก้นโยบาย = R3 ตาม AF:685/:690 |
| A-51 | **PARTIAL** (L) | แก้แล้ว: T-80 (TASKS:359–360) เจ้าของ `LaneRunner` แกน (GAPS:31), job file + `lane_templates.yaml` (AF:319), `floormon/lanes/` (AF:132), T-05 เรียกผ่าน T-80 (TASKS:81). **ค้าง:** T-40 (TASKS:277) ยังเขียนว่า Pipeline Controller "รอบแรก = ตัวรัน cli-lane แบบ Python `LaneRunner`" ในงานของตัวเอง (อ่านได้ว่า T-40 สร้างซ้ำ); T-05 BLOCKED เฉพาะ "ถ้ายังไม่มี user/wrapper (T-74)" ไม่รวม T-80 (TASKS:81); T-80 "วางก่อน: T-05, T-40" (TASKS:359) แต่กราฟ TASKS:365 ว่า "ก่อน T-05/T-60/T-63/T-70/T-75" |
| A-52 | **PARTIAL** (L) | แก้แล้ว: สัญญาข้อความสองทาง + `SO_PEERCRED` (AF:284), ฝั่ง control plane เป็นของ T-70 (scope `floormon/departments/channel/**`, TASKS:337), test dept ปลอมด้วยตัวตน peer (TASKS:338), T-78 ใช้ข้อมูลสังเคราะห์จน T-70 ผ่าน (TASKS:354). **ค้าง:** `ctx_ref`, `messages_ref`, `summary_ref` อยู่ในสัญญาที่ "freeze" แต่ไม่นิยามว่าอ้างถึงอะไร/เก็บที่ไหน/ใครอ่านได้ (architect ยอมรับที่ AUDIT:372) — ref ที่ชี้ไฟล์/แถวที่ worker อ่านได้เองคือช่องข้ามแผนกแบบใหม่ ต้อง freeze ก่อน T-70 |
| A-53 | PASS | T-65 ข้อ (3) "รอ T-74; ก่อนมี T-74 ใช้ไฟล์ของผู้พัฒนาเฉพาะฐานทดสอบ แล้ว T-74 เปลี่ยนเจ้าของ" (TASKS:324); กราฟ TASKS:365 "ส่วน (3) ของ T-65 รอ T-74" |
| A-54 | PASS | T-76 scope มี `floormon/viewer/sw.js` + "T-04 ต้องไม่ใช้ชื่อนี้" (TASKS:349) |
| A-55 | **PARTIAL** | แก้แล้ว: T-66 จัดเป็นแกน (GAPS:31); T-78→T-54 (TASKS:354); T-71→T-61/T-62 (TASKS:340); T-04 มีทางสำรองแทน Playwright (TASKS:67); T-75→T-02. **ค้าง:** แกน T-72→T-12 (ตัดไว้ทีหลัง) และ GAPS:32/:58 ยังเรียก T-72 ว่าโบนัส → A-60; วงมีเงื่อนไข T-72↔T-76 (ดู A-39) |
| A-56 | **PARTIAL** (L) | แก้แล้ว: AF:363, :412, :729 อ้าง T-74/T-75/T-79; TASKS:81 อ้าง T-74; ป้าย T-68 "รอ auditor ตรวจซ้ำรอบ 4" (TASKS:332). **ค้าง:** หัว TASKS:1 "(รอบ 1–2)" และ TASKS:6–7 "รอบ 3–7… ยังไม่แตก" ขัดกับ T-12..T-80 ที่แตกแล้ว; TASKS:371 (ดู A-47, A-60) |
| A-57 | **PARTIAL** (L) | แก้แล้ว: ชื่อ migration `YYYYMMDDHHMM_<task>_<ชื่อ>.sql` + ปฏิเสธชื่อซ้ำ/checksum เปลี่ยน (AF:739); กติกาต่อท้าย MEASUREMENTS (MEASUREMENTS:16); T-79 มี MEASUREMENTS ใน scope (TASKS:357). **ค้าง:** AF:741 ยังเขียน "migration เป็นไฟล์ SQL **ลำดับเลข**" ขัด AF:739; กติกา MEASUREMENTS อยู่แค่ในไฟล์ MEASUREMENTS เอง ไม่อยู่ใน whitelist ของ task ที่ถูกสั่งให้เขียน — T-03b (TASKS:106 vs :109), T-07 (:141 vs :144), T-70 (:337 vs :338), T-75 (:347 vs :348) ขณะที่ AF:135 บอกว่า whitelist ใน TASKS เป็นแหล่งอ้างอิง |
| A-58 | PASS | AF:726 (license → GAPS §2c); M-6 บันทึกเวอร์ชัน WSL/kernel/Docker + คำสั่ง (MEASUREMENTS:14); T-65 acceptance เปลี่ยนเป็น "บันทึกเงื่อนไขแล้วส่งให้บริษัทยืนยัน" (TASKS:325). ปัญหารูปแบบตารางของ MEASUREMENTS → A-65 |

### ตรวจเฉพาะที่ผู้สั่งงานถาม
- **ID/พึ่งพา/วง:** ID ไม่ซ้ำ T-00..T-80 (ไม่มี T-73) ✓; ทุก dependency ที่อ้างมีอยู่จริง ✓; ไม่มีวงแข็ง; วงแบบมีเงื่อนไข T-72↔T-76 (A-39) และ T-79↔T-65 (A-62)
- **scope ทับในลำดับเดียวกัน:** T-79 `scripts/ops/net/**`, `tests/ops/test_net_mode.py` อยู่ภายใน T-74 `scripts/ops/**`, `tests/ops/**` (TASKS:357 vs :345) และทั้งสองไม่มีลำดับต่อกัน (กราฟ TASKS:365) → A-62; T-02 `floormon/store/**` กับ T-65 `floormon/store/migrations/**` ทับแต่เป็นลำดับเวลา (T-65 ก่อน T-02) + กฎชื่อ migration ✓; T-70 `departments/channel/**` / T-78 `departments/core|rag/**` / T-80 `lanes/**` ไม่ทับ ✓
- **acceptance:** ทุก task ใหม่/ที่แก้มี acceptance ✓ (T-79 :358, T-80 :360, T-72 :343 — แต่ไม่ครอบส่วนที่เป็นแกน A-61)
- **แกน/โบนัส:** ละเมิด "งานแกนไม่พึ่งงานโบนัส/เลื่อน" ที่ T-72→T-12 (A-60); GAPS:31 vs :32/:58 ขัดกัน (A-60)
- **`fm_audit` เจ้าของเดียว:** ผ่าน (A-23/A-47)
- **RLS wording AF §5.26 / T-65 / T-70:** AF:735 กับ T-70:338 ตรงกัน; **T-65:325 ไม่ตรง** (A-63)
- **LaneRunner vs T-05/T-40/T-74:** เจ้าของ = T-80 ใน AF:319/TASKS:359; T-74 = wrapper/user ✓; ถ้อยคำ T-40/T-05/กราฟค้าง (A-51)
- **ถ้อยคำ "ผู้ใช้ตัดสิน":** AF:808 และ TASKS:342 "ผู้ใช้ตัดสิน 2026-11-26 ตอบ A-45" ขัดกับบันทึกของ architect เอง (AUDIT:366 "ผู้ใช้ตอบ… 'ได้' (ผมตีความเป็น…)") และ TASKS:332 ยังบันทึกการตัดสินของผู้ใช้รอบ 3 ว่า "HTTPS เป็นโบนัส" → A-59. ข้ออื่นที่อ้างว่าผู้ใช้ตัดสิน (bootstrap AF:687, mirrored ตาม M-5, 7 แผนก AF:255) ไม่ขัดกับบันทึกใดที่พบ

### Honesty checks (เทียบ MEASUREMENTS)
- ✓ M-5 (MEASUREMENTS:13) เขียนชัดว่า "ยังไม่ได้รีสตาร์ท WSL → ยังไม่มีผล; ยังไม่ได้ทดสอบว่า mirrored ทำงานกับ Docker Desktop/เครื่องนี้"; ไฟล์ `.wslconfig` ที่อ่านได้ตรงกับที่บันทึก
- ✓ AF:810, SECURITY:61, T-71 (TASKS:340), T-79 (TASKS:358) ระบุว่าจุด QR/โซนจาก LAN ใช้ได้ "เมื่อ T-79 ผ่านเท่านั้น" — ไม่มีจุดใดอ้างว่า mirrored ใช้ได้แล้ว
- ✓ AF:726 บอกว่า "Docker Desktop ปล่อยพอร์ตให้ WSL เรียก 127.0.0.1 ได้ในโหมดเครือข่ายที่เลือกหรือไม่" ยังไม่รู้ — สอดคล้องกับ T-79 ที่ต้องตรวจว่า `cheng_pg` ยังทำงาน
- ✗ AF:412 "วัดแล้ว 2026-11-26: … และ**ไม่มี `.wslconfig`**" — ล้าสมัยตั้งแต่ M-5 (ไฟล์มีแล้ว ยังไม่มีผล) → A-64
- ✗ AF:808/TASKS:342 นำเสนอการตีความเป็นการตัดสินของผู้ใช้ → A-59
- หมายเหตุ: AF:751 ว่า RAM ~3.7 GB "เห็นจากคำสั่งตรวจในเซสชัน 2026-11-25" แต่ M-2 ลงวันที่ 2026-11-26 (L, รวมใน A-64)

### ข้อใหม่ (A-59..A-66)

| ID | ระดับ | พบอะไร | หลักฐาน | ทางแก้ที่เสนอ (ไม่ได้แก้เอง) |
|---|---|---|---|---|
| A-59 | M | **การตีความของ architect ถูกบันทึกเป็นการตัดสินของผู้ใช้:** คำถาม A-45 ให้เลือก (ก) HTTPS แกน หรือ (ข) แกนเดโมเครื่องเดียว — ผู้ใช้ตอบ "ได้" ซึ่งไม่ระบุทาง; architect บันทึกตรงที่ AUDIT:366 ว่า "ผมตีความ… ถ้าหมายถึงอีกทาง ให้แจ้ง" แต่ AF:808 และ TASKS:342 เขียน "ผู้ใช้ตัดสิน 2026-11-26 ตอบ A-45"; ขณะเดียวกัน TASKS:332 (บันทึก scope ของ T-68) ยังเขียนว่าผู้ใช้ตัดสิน "HTTPS เป็นโบนัส" → เอกสารมีการตัดสินของผู้ใช้สองแบบที่ขัดกัน และการยกงานแกน (T-72 HTTPS → T-79 ที่ต้อง `wsl --shutdown` กระทบ container ของโปรเจกต์อื่น) วางอยู่บนการตีความ | AF:808; TASKS:342, :332; AUDIT:366 | ถามผู้ใช้ด้วยคำถามปิด (ก/ข) แล้วบันทึกคำตอบตามจริง; จนกว่าจะยืนยัน เขียน "ข้อเสนอของ architect (ตีความจากคำตอบ 'ได้' — รอยืนยัน)" ที่ AF:808, TASKS:342; แก้ TASKS:332 ให้ระบุว่าการตัดสินรอบ 3 ถูกแทนแล้ว · architect |
| A-60 | **H** | **การจัดกลุ่มแกน/โบนัสของ T-72 ขัดกันเอง และงานแกนพึ่งงานที่ตัดไว้ทีหลัง:** GAPS:31 "T-72 (ส่วน HTTPS ใน LAN)… เป็นงานแกน" แต่บรรทัดถัดไป GAPS:32 "T-72 HTTPS/Push เป็นโบนัส", GAPS:58 "T-72 เป็นโบนัส", TASKS:371 "T-72 (HTTPS/Push, โบนัส)"; และ T-72 ส่วน HTTPS "พึ่งพา: T-65, **T-12**, T-79 (ส่วน HTTPS)" (TASKS:342) ขณะที่ T-12 อยู่กลุ่ม "ตัดไว้ทีหลัง (ไม่ทำก่อนหางานได้)" (GAPS:42) → worker/ผู้วางลำดับทำตามทั้งสองแบบไม่ได้; ล็อกอิน Google/อนุมัติ owner จากเครื่องอื่น (แกน ตาม AF:808) ถูกผูกกับฟีเจอร์โซนที่เลื่อนไป | GAPS:31, :32, :42, :58; TASKS:342, :371; AF:808 | ตัดสินว่า T-72 (HTTPS) พึ่ง T-12 จริงหรือไม่ — proxy + `trusted_proxies` จำเป็นต่อ T-12 แต่ HTTPS ไม่จำเป็นต้องมีตัวตัดสินโซน: ย้ายการทดสอบ XFF ผ่าน proxy ไปเป็นเงื่อนไขของ T-12 (หลัง T-72) แทนที่ T-72 พึ่ง T-12; แก้ GAPS:32, :58 และ TASKS:371 ให้ตรงกับ GAPS:31 · architect |
| A-61 | M | **acceptance ของ T-72 ไม่พิสูจน์ส่วนที่ทำให้เป็นงานแกน และยังเปิดทางจบแบบไม่มี HTTPS:** acceptance (TASKS:343) ทดสอบแค่ PWA/Web Push บนมือถือ, พอร์ตไม่เปิดสู่อินเทอร์เน็ต, กุญแจ 0600 และ "ถ้าทำ HTTPS ไม่ได้ บันทึกชัดว่าแกนเดโมใช้หน้าเว็บปกติ + อีเมล" — แต่ AF:808 บอกว่าไม่มี HTTPS = ล็อกอิน Google ได้เฉพาะ `localhost` และ owner อนุมัติ R3 จากมือถือไม่ได้ (คือแกนพัง ไม่ใช่ทางถอยที่ยอมรับ); ทาง ค ใน AF:805 ยังเขียน "(แกนเดโมไม่ขึ้นกับ Push)" โดยไม่บอกผลต่อล็อกอิน; ไม่มีเกณฑ์ "เครื่องอื่นใน LAN ล็อกอิน Google + cookie `Secure` ถูกส่ง + เปิดหน้าอนุมัติได้ผ่าน HTTPS"; scope `deploy/proxy/**` ไม่ครอบ config ฝั่ง server (`server.bind`, `trusted_proxies`, cookie) ของ T-07 และ redirect URI ของ T-42; spike "ทดสอบ URI จริงใน Cloud Console (spike ใน T-42)" (AF:808) ไม่อยู่ใน acceptance ของ T-42 (TASKS:283 มีแค่ re-auth) | TASKS:342–343, :283; AF:805, :808 | เพิ่ม acceptance แกนของ T-72: ล็อกอิน Google จากเครื่องอื่นใน LAN ผ่าน HTTPS สำเร็จ, cookie `Secure`/`HttpOnly` ถูกตั้งและส่ง, หน้าอนุมัติเปิดจากมือถือใน LAN ได้; กำหนดว่าถ้า HTTPS ทำไม่ได้ = แกนไม่ผ่าน → กลับไปถามผู้ใช้ทาง (ข) ไม่ใช่ปิดงาน; เพิ่ม spike redirect URI (IP ส่วนตัว/ชื่อภายใน) ใน acceptance ของ T-42; ระบุเจ้าของการตั้งค่าฝั่ง server · architect |
| A-62 | M | **ลำดับและขอบเขตของ T-79 ขัดกับ T-65/T-74:** (1) T-79 "วางก่อน: … T-65 (ส่วนทดสอบ LAN)" แต่ acceptance ของ T-79 ต้อง "ตรวจว่า Docker Desktop กับ `cheng_pg` (127.0.0.1) ยังทำงาน" ซึ่ง `cheng_pg` เกิดใน T-65 → วงแบบอ่อน และกราฟ TASKS:365–366 ไม่วาง T-79 ก่อน/หลัง T-65 เลย; (2) T-79 scope `scripts/ops/net/**`, `tests/ops/test_net_mode.py` อยู่ภายใน whitelist ของ T-74 (`scripts/ops/**`, `tests/ops/**`) ทั้งคู่เป็น ops-worker และไม่มีลำดับต่อกัน (ผิดกติกา one file → one agent ต่อ batch); (3) ไฟล์ `C:\Users\<user>\.wslconfig` ถูกแก้โดยสอง task — T-65 ("ตั้ง `.wslconfig` และบันทึกงบหน่วยความจำ") และ T-79 (`networkingMode`) — แต่ไม่อยู่ใน whitelist ของใคร และการแก้ memory ของ T-65 ก็ต้องรีสตาร์ท WSL (กระทบ `xauusd_pg`) เหมือน T-79 | TASKS:324–325, :345, :357–358, :365–366; MEASUREMENTS:13 | กำหนดลำดับเดียว: T-65 → T-79 (หรือรวมการแก้ `.wslconfig` ทั้งสองคีย์ไว้ใน T-79 ที่เดียวพร้อมรีสตาร์ทครั้งเดียว) แล้วให้ส่วนทดสอบ LAN ของ T-65 ระบุว่ารันซ้ำหลัง T-79; ใส่ `.wslconfig` ใน whitelist ของ task เดียว; แยก `scripts/ops/net/**` ออกจาก whitelist ของ T-74 หรือกำหนดว่า T-79 ทำหลัง T-74; วาด T-79 ในกราฟ · architect |
| A-63 | M | **การผูก RLS กับ role ไม่ถูกส่งต่อไปยัง task ที่ตั้ง policy จริงและ T-65:** AF:735 กำหนด policy ของ `fm_dept_<id>` ผูก `current_user` บน `fm_case`, `fm_ticket`, `fm_problem`, `fm_skill` แต่ task เจ้าของตาราง — T-18 (TASKS:220–221 "แผนก A อ่านของแผนก B ไม่ได้ (test)"), T-48 (:292), T-50 (:298–299) — ไม่มีข้อกำหนด/ test แบบผูก role; T-65 (:325) ทดสอบเฉพาะเส้นทาง GUC (`fm.dept=A`) ที่ AF บอกว่า "ไม่ใช่ขอบเขตความปลอดภัย"; test `SET fm.dept='B'` มีแค่ T-70 (:338) ซึ่งมาทีหลังทั้งหมด → policy ถูกเขียนแบบ GUC ก่อนแล้วค่อยพบตอน T-70 | AF:735; TASKS:220–221, :292, :298–299, :325, :338 | T-65: เปลี่ยน test template เป็น "ต่อด้วย `fm_dept_A` แล้ว `SET fm.dept='B'` ไม่เห็นแถว B" (และคง test GUC ของ `fm_control` แยกโดยระบุว่าเป็นความสะดวก); T-18/T-48/T-50: เพิ่มข้อกำหนด "policy ของ `fm_dept_<id>` ผูก `current_user` ตาม AF §5.26" + test เดียวกัน · architect |
| A-64 | L | **อ้างอิง/ถ้อยคำค้างหลังรอบ 4:** AF:412 "ไม่มี `.wslconfig`" (มีแล้ว M-5); AF:528 "owner อนุมัติ" (A-50); AF:741 "ลำดับเลข" vs AF:739 timestamp (A-57); AF:751 วันที่วัด RAM 2026-11-25 vs M-2 2026-11-26; TASKS:1/:6–7 หัวไฟล์ (A-56); TASKS:371 "T-75 หลัง … T-36", "T-72 … โบนัส" (A-47/A-60); TASKS:277 T-40 ยังอ้างสร้าง `LaneRunner` (A-51); TASKS:81 T-05 ไม่อ้าง T-80 ในเงื่อนไข BLOCKED; TASKS:332 บันทึก scope ของ T-68 ไม่รวมการแก้รอบ 4 (T-79, T-80, `MEASUREMENTS.md` M-5/M-6) และ**การสร้างไฟล์ระบบ `.wslconfig` นอก docs** ซึ่งอยู่นอกบทบาท architect (writes docs only) — ต้องบันทึกว่าทำตามคำสั่งผู้ใช้โดยตรง | ตามที่อ้าง | แก้ถ้อยคำ/อ้างอิง; บันทึกใน T-68 ว่ารอบ 4 แก้ไฟล์ใดและการแก้ `.wslconfig` ทำตามคำสั่งผู้ใช้ (ใคร/เมื่อไร) · architect |
| A-65 | L | **MEASUREMENTS.md รูปแบบเสีย:** แถว M-5/M-6 (MEASUREMENTS:13–14) อยู่หลังย่อหน้า "ยังไม่ได้วัด" (:12) จึงไม่ต่อกับตาราง (:5–10) — เรนเดอร์เป็นข้อความ `|…|` ไม่ใช่แถวตาราง; ไม่มีคอลัมน์เวลา/ผลดิบตามที่กติกาของไฟล์เอง (:16) และ T-67 (TASKS:328) กำหนด | MEASUREMENTS:5–16 | ย้าย M-5/M-6 เข้าตารางก่อนย่อหน้า "ยังไม่ได้วัด"; เพิ่มคอลัมน์ เวลา/เวอร์ชัน/ผลดิบ ให้ทุกแถว · architect (หรือ task เจ้าของแถว) |
| A-66 | L | **PLAN ไม่สะท้อนการยกขอบเขตรอบ 4:** HTTPS ใน LAN เป็นงานแกน และ WSL mirrored (T-79 ที่ต้องหยุด container ของโปรเจกต์อื่น) ไม่ปรากฏใน PLAN (grep `HTTPS|mirrored` = 0); PLAN §7 ข้อ 9 (:271) ไม่พูดถึงผลของ HTTPS ต่อการอนุมัติผ่านมือถือ (FX-20 ขอ); PLAN:270 ยัง "ยังเปิด: ออกแบบจุดแจ้งปัญหา" | PLAN:270–271 | planner (ตามคำสั่งผู้ใช้) เพิ่มใน PLAN §7/ความเสี่ยง: HTTPS แกน (เมื่อผู้ใช้ยืนยัน A-59), ผลกระทบของ T-79 ต่อโปรเจกต์อื่น; แก้ PLAN:270 · planner |

### Integration gate (เอกสาร → เริ่ม T-00/T-65/Batch A ได้หรือยัง)
- build/test: ไม่มีโค้ด — N/A
- contract ระหว่างเอกสาร: **ไม่ผ่าน** — H: A-60; M: A-59, A-61, A-62, A-63
- interface ที่ freeze: `SessionVerifier` (AF:240) ผ่าน; `LaneRunner` (AF:318–319) มีเจ้าของแกน T-80 ผ่าน (ถ้อยคำค้าง L); สัญญาช่อง worker ระดับ 2 (AF:284) ยังมี ref ที่ไม่นิยาม (A-52)
- scope: ทับกันระหว่าง T-74/T-79 และไฟล์ `.wslconfig` ไม่มีเจ้าของเดียว (A-62); บันทึก scope ของ T-68 ไม่ครอบรอบ 4 (A-64)
- **ผล:**
  - **T-00 เปิด** — เขียน `docs/BASELINE.md` อย่างเดียว ไม่พึ่งข้อใดข้างบน (เริ่มได้เมื่อผู้ใช้สั่ง)
  - **T-65 ปิด (เงื่อนไขเล็ก)** — A-47/A-53 ที่เคยปิดประตูผ่านแล้ว; เหลือ A-63 (test RLS ใน acceptance ของ T-65 เอง) และ A-62 (ลำดับกับ T-79 + เจ้าของ `.wslconfig` — T-65 ข้อ "ตั้ง `.wslconfig`" ชนกับ T-79 และต้องรีสตาร์ท WSL เหมือนกัน) — แก้ในเอกสารได้โดยไม่ต้องเปลี่ยนสถาปัตยกรรม
  - **Batch A ปิดตามลำดับเท่านั้น** (ต้องหลัง T-65 ตาม TASKS:366) — เนื้อหาของ T-01/T-02/T-03/T-04 ไม่ถูกกระทบโดยข้อใดในรอบนี้; T-05 ทำได้ยกเว้น adapter `claude_cli` ที่จะ `[BLOCKED]` จน T-74 + T-80 (ถูกต้องตามออกแบบ — ควรระบุ T-80 ในเงื่อนไข, A-64)
  - งานที่ไม่ควรเริ่มจนกว่าแก้: T-72 (A-60, A-61, รอผู้ใช้ยืนยัน A-59), T-79 (A-62 + ต้องขออนุญาตผู้ใช้/แจ้งโปรเจกต์อื่นก่อน `wsl --shutdown`), T-70 (A-52 refs), T-18/T-48/T-50 (A-63)

### งานแก้ที่เสนอ (ให้ architect เพิ่มใน TASKS.md — ไม่ได้แก้ TASKS.md ตามคำสั่ง)

| FX | ปิดข้อ | สาเหตุราก | agent / scope |
|---|---|---|---|
| FX-27 | A-59, A-45, A-66 | คำตอบสั้นของผู้ใช้ถูกแปลงเป็นการตัดสินในเอกสารโดยไม่ยืนยัน และไม่ส่งต่อไป PLAN | architect (+ถามผู้ใช้ 1 คำถามปิด ก/ข; planner สำหรับ PLAN) · AF:808, TASKS:332, :342, PLAN §7 |
| FX-28 | A-60, A-61, A-39, A-55 | ยก T-72 เป็นแกนโดยแก้หัวข้อ/บรรทัดเดียว แต่ไม่ไล่ dependency (T-12), กลุ่มใน GAPS ทุกบรรทัด และ acceptance ที่พิสูจน์ผลแกน | architect · TASKS T-12/T-42/T-72/T-76 + กราฟ, GAPS §2, AF §5.30 |
| FX-29 | A-62, A-46 | เพิ่ม T-79 โดยไม่เทียบลำดับ/whitelist กับงาน ops/DB ที่แตะไฟล์และการรีสตาร์ทเดียวกัน | architect · TASKS T-65/T-74/T-79 + กราฟ |
| FX-30 | A-63, A-48 | แก้กลไก RLS ที่ AF/T-70 แต่ไม่ไล่ไปยัง task ที่สร้างตาราง/ตั้ง policy และ test template ของ T-65 | architect · TASKS T-18/T-48/T-50/T-65 |
| FX-31 | A-52 | freeze สัญญาข้อความโดยยังไม่นิยามความหมายของฟิลด์ ref | architect · AF §5.11 |
| FX-32 | A-37, A-44, A-50, A-51, A-56, A-57, A-64, A-65 | ถ้อยคำ/อ้างอิง/รูปแบบไม่ถูกไล่ทั้งไฟล์หลังแก้ | architect · AF, TASKS, MEASUREMENTS (+planner สำหรับ PLAN:270) |

**สถานะ T-68:** ไม่ปิด — คงเป็น WIP (ไม่ได้แก้สถานะใน TASKS.md ตามคำสั่ง); ปิดได้เมื่อ FX-27..FX-32 เสร็จและ auditor ตรวจซ้ำรอบ 5

### สถานะแก้รอบ 5 (architect, 2026-11-26) — FX-27..FX-32 ยังไม่ผ่านการตรวจซ้ำโดย auditor

ผู้ใช้ยืนยัน: "ได้เลย" ต่อข้อเสนอ — HTTPS สำหรับเครื่อง/มือถือนอกเครื่องเซิร์ฟเวอร์ใช้ TryCloudflare ช่วงเดโม เปลี่ยนเป็นโดเมนบริษัทภายหลัง (A-59 ปิดด้วยการยืนยัน; การตัดสินรอบ 3 ที่ว่า HTTPS เป็นโบนัสถูกแทนที่และบันทึกใน T-68)

| FX | ที่แก้ | ค้าง |
|---|---|---|
| FX-27 (A-59, A-45, A-66) | ถ้อยคำ "ผู้ใช้ยืนยัน" ตรงกับคำตอบจริง; PLAN §7 ข้อ 9/11; แก้ PLAN:270; T-68 บันทึกการแทนที่การตัดสินเดิม | ผู้ที่ต้องเข้าผ่าน tunnel ช่วงเดโม (ข้อสันนิษฐาน owner + it_admin) ยังไม่ได้รับคำตอบ |
| FX-28 (A-60, A-61) | T-72 เขียนใหม่ (แกน = tunnel + `server.public_base_url`; Push/PWA โบนัส) ไม่พึ่ง T-12/T-79; acceptance 9 ข้อรวม login Google ผ่าน HTTPS, คำขอทาง tunnel = untrusted (กัน bypass localhost), allowlist เส้นทาง, confidential ปิด, WS ผ่าน tunnel, เปลี่ยน base URL ได้; T-42 เพิ่ม spike redirect URI; GAPS:31/32/58 + TASKS กราฟตรงกัน; D21 + SECURITY | ผลค้นว่าด่านอีเมลของ Cloudflare ใช้กับ quick tunnel ได้ — ยังไม่ได้ตรวจ; WebSocket ผ่าน tunnel ยังไม่ทดสอบ |
| FX-29 (A-62) | T-79 หลัง T-65, เป็นเจ้าของ `.wslconfig` คนเดียว; แยก whitelist T-74 (`scripts/ops/users/**`) / T-79 (`scripts/ops/net/**`); วาดในกราฟ | |
| FX-30 (A-63) | T-65 test RLS ผูก role; T-18/T-48/T-50 เพิ่มข้อกำหนด+test | |
| FX-31 (A-52) | นิยาม `ctx_ref`/`messages_ref`/`summary_ref` = opaque id ใน `fm_dept_msg` + ตรวจแผนกของ peer | schema ละเอียดของตาราง `fm_dept_msg` ยังไม่เขียน (T-70) |
| FX-32 (A-37, A-44, A-50, A-51, A-56, A-57, A-64, A-65) | ถ้อยคำ/อ้างอิง/หัวไฟล์; MEASUREMENTS เป็นตารางจริงมีคอลัมน์เวลา; whitelist MEASUREMENTS ให้ T-03b/T-07/T-70/T-75; T-40/T-05 อ้าง T-80/T-74 | แผนภาพ lane §5.13 ยังเป็น minishell (มีหมายเหตุ D14); เลข §5.29 ว่าง; ลำดับ D19/D20/D21 |

**แก้เพิ่ม 2026-11-26 (ตามผู้ใช้: ให้ผมวาดแผนภาพ lane เอง):** AF §5.13 วาดแผนภาพใหม่เป็น `LaneRunner` → wrapper `fm-lane-<tool>` → CLI ต่อ OS user; แยกบูลเล็ตตัวรัน Python (ค่าเริ่มต้น) กับ minishell (ตัวเลือก); แก้ pipeline/ความขนาน/กฎข้อ 1/M0 ข้อ 1; หมายเหตุเลข §5.29 ว่างโดยตั้งใจ — ปิดส่วนที่ค้างของ A-37/A-44 (รอ auditor ยืนยัน)

**เพิ่มขอบเขต 2026-11-26 (ผู้ใช้สั่ง): S26 แผนกเทคนิค/การจัดการแผนก (โบนัสหลัก) — T-81..T-88, AF §5.31, SECURITY (แถว `it_infra`/`it_fullstack`), GAPS; ยังไม่ผ่าน auditor (รอบ 5 ต้องตรวจ: dependency/scope ไม่ทับ, T-83 อ้างงานโบนัสอื่น, ห้าม run_command/ai/code_tools เดิม, ระดับ R ของ change management)**

**เพิ่มขอบเขต 2026-11-26 (ผู้ใช้สั่ง): S27 ระบบจดจำ IP/ตรวจย้ายเครื่อง (งานแกน) — T-89..T-91, AF §5.32, SECURITY, GAPS; ยังไม่ผ่าน auditor (ต้องตรวจ: ความขัดกับ T-10/T-12/โซน, T-90 แก้ scope ของ `floormon/probes/**` ร่วมกับ T-01/T-07 หรือไม่, ความสามารถจริงขึ้นกับ managed switch/SNMP ที่ยังไม่ทราบ)**

**เพิ่ม 2026-11-26 (ผู้ใช้ตอบ "ได้"): ตัวหาตำแหน่ง 3 ระดับ + ค่าพื้นฐานระดับ 1 (แจ้งก่อนย้าย/จับคู่เครื่องที่เพิ่งกลับมา/QR ที่ปลั๊ก) — AF §5.32, T-92 (แกน), T-93 (โบนัส), T-89/T-90/T-91 เพิ่มข้อกำหนด; ยังไม่ผ่าน auditor (ต้องตรวจ: T-92 scope `floormon/server/**` ซ้อนกับ T-07/T-71, `/loc/*` เป็นช่องไม่ล็อกอินที่สองต่อจาก `/r/*`, ความแม่นของ "จับคู่ใน 2 นาที")**

---

## Re-audit T-68 round 5 2026-11-26 (auditor อิสระ — ไม่เชื่อตาราง "สถานะแก้รอบ 5" และย่อหน้า "แก้เพิ่ม/เพิ่มขอบเขต" ข้างบน)

**วิธีตรวจ:** อ่าน AF §5.11 (บรรทัด 280–286), §5.13 (314–339), §5.25–§5.26 (681–755), §5.30–§5.32 (803–889), §5.3 (156–170), ตาราง D (104–111); อ่าน `TASKS.md` บรรทัด 1–150 และ 150–409 ทั้งหมด; อ่าน `GAPS.md` ทั้งไฟล์ (112), `MEASUREMENTS.md` ทั้งไฟล์ (15), `PLAN.md` 200–284 + grep (`S26|S27|PDPA|non-goal|HTTPS|tunnel|OT|VLAN|change management`), `SECURITY.md` 40–79 + grep; สคริปต์ตรวจ ID: หัว task ทุกตัว T-00..T-93 มีครั้งเดียว ไม่มี T-73 (ตั้งใจ) ไม่มีการอ้าง ID เกิน T-93 ในทั้ง 5 ไฟล์. เลขบรรทัด = ตามตัวอ่าน ณ วันนี้ (AF = `ARCHITECTURE_FLOORMON.md`) · **ข้อจำกัด:** ตรวจเอกสารเท่านั้น ไม่มีโค้ด/เทสต์ (build/test/code style = N/A); ไม่ได้รันคำสั่งระบบ (`wslinfo`/`docker`/`arp`); ไม่ได้ตรวจเอกสารภายนอก (Cloudflare, Google, ผู้ผลิต switch) ซ้ำ — ข้อที่อาศัยความรู้ภายนอกเขียนกำกับว่า "ความเข้าใจของ auditor ยังไม่ได้ตรวจ"; คำว่า "ผู้ใช้ยืนยัน/ตอบ" ตรวจได้แค่ความสอดคล้องระหว่างเอกสาร

**สรุป:** ข้อรอบ 4 ที่ตรวจซ้ำ 20 ข้อ: **PASS 11 · PARTIAL 9 · FAIL 0** · ข้อใหม่ A-67..A-82: **H 3 · M 12 · L 1** → **T-68 ยังปิดไม่ได้**

### ผลต่อข้อรอบ 4 (FX-27..FX-32)

| ID | ผล | หลักฐาน |
|---|---|---|
| A-37 | PASS | แผนภาพ AF:329–335 วาด `LaneRunner` → `sudo -u <user> fm-lane-<tool>` → CLI; minishell เป็นหมายเหตุตัวเลือก (AF:335, :341, :357, :359) |
| A-39 | PARTIAL (L) | T-72 ไม่พึ่ง T-12 แล้ว (TASKS:342); วงมีเงื่อนไข T-72 "ส่วนโบนัส … (ต้อง T-76)" (TASKS:342) ↔ T-76 "(T-72 ถ้าต้องการติดตั้ง/Push)" (TASKS:349) ยังอยู่ |
| A-44 | PARTIAL (L) | หมายเหตุ §5.29 ว่างโดยตั้งใจ ✓ (AF:803); PLAN ข้อ 7 ✓ (PLAN:273); ลำดับตาราง D ยัง D21 (AF:109) → D20 (:110) → D19 (:111) |
| A-45 | PARTIAL | แกน = tunnel ✓ (AF:812–813, TASKS:342, GAPS:32, PLAN:277) แต่ส่วนที่เหลือของ §5.30/§5.25 ก ไม่ถูกไล่ตาม D21 → A-71 |
| A-46 | PASS | T-79 หลัง T-65 (TASKS:357, กราฟ :394); ทางถอย NAT ไม่เงียบ (:358) |
| A-48 | PASS | T-65 test ผูก role (TASKS:325) ตรง AF:739 |
| A-50 | PASS | AF:532 "AI ร่าง, อนุมัติแบบ R3 (it_admin + owner)" |
| A-51 | PARTIAL (L) | T-40 ใช้ T-80 ไม่สร้างซ้ำ ✓ (TASKS:277); T-05 BLOCKED อ้าง T-74+T-80 ✓ (:80); ค้าง: T-80 "วางก่อน: T-05, T-40" (:359) vs กราฟ "ก่อน T-05/T-60/T-63/T-70/T-75" (:394) |
| A-52 | PARTIAL (M) | ref นิยามแล้ว = opaque id ใน `fm_dept_msg` เจ้าของ `fm_control` (AF:285) ✓; ค้าง: AF:743 กำหนดว่า task ที่สร้างตารางต้องมี `floormon/store/migrations/**` ใน whitelist แต่ T-70 (เจ้าของ `fm_dept_msg` ตาม AF:743) ไม่มี (TASKS:337) → A-75 |
| A-55 | PASS | GAPS:32–33 และกราฟ TASKS:402 ตรงกันว่า T-72 (tunnel) แกน |
| A-56 | PARTIAL (L) | หัว TASKS:1 "(T-00..T-80)" และ :6 "(T-12..T-80)" ล้าสมัย (มีถึง T-93); ป้าย T-68 (:332) ยัง "รอ auditor ตรวจซ้ำรอบ 4" |
| A-57 | PASS | AF:745 ชื่อ timestamp; MEASUREMENTS อยู่ใน whitelist T-03b (:105), T-07 (:140), T-70 (:337), T-75 (:347), T-79 (:357) |
| A-59 | PASS | AF:813, TASKS:342 เขียน "ผู้ใช้ยืนยัน … ตอบ 'ได้เลย' ต่อข้อเสนอ"; T-68 บันทึกการแทนที่การตัดสินรอบ 3 (TASKS:332) |
| A-60 | PASS | T-72 ไม่พึ่ง T-12/T-79 (TASKS:342); T-12 รันหลัง T-72 (:206); GAPS:32/:33/:60 ไม่ขัดกันแล้ว |
| A-61 | PARTIAL (M) | acceptance แกน 9 ข้อ ✓ (TASKS:343); spike redirect URI ใน T-42 ✓ (:283); ค้าง: เจ้าของงานฝั่ง server ที่ acceptance ต้องใช้ไม่ถูกกำหนด → A-73 |
| A-62 | PARTIAL (L) | T-79 เป็นเจ้าของ `.wslconfig` คนเดียว (TASKS:357), T-65 ส่งต่อ (:325), whitelist แยก `scripts/ops/users/**` / `scripts/ops/net/**` ✓; ค้าง: AF:755 ยัง "ตั้ง `.wslconfig` (memory/swap) … ใน T-65/T-67" |
| A-63 | PASS | ข้อกำหนด+test ผูก role ใน T-18 (:220), T-48 (:292), T-50 (:298), T-65 (:325) |
| A-64 | PARTIAL (L) | AF:416, :532, :745, :755 (วันที่), TASKS:402 แก้แล้ว; ค้างเฉพาะหัว TASKS (ดู A-56) |
| A-65 | PASS | MEASUREMENTS:5–12 เป็นตารางเดียวมีคอลัมน์เวลา/ผลดิบ |
| A-66 | PASS (L ค้าง) | PLAN ข้อ 9/11 (PLAN:275, :277) พูดถึง HTTPS/T-79; หมายเหตุ: PLAN:274 ยัง "ยังเปิด: ช่องแจ้งเตือนเจ้าของ/IT" ทั้งที่ AF:825 ออกแบบแล้ว |

สรุป FX: FX-27 ผ่าน · FX-28 บางส่วน (A-61/A-39) · FX-29 บางส่วน (AF:755) · FX-30 ผ่าน · FX-31 บางส่วน (scope migration ของ T-70) · FX-32 บางส่วน (หัว TASKS, ลำดับ D, ลำดับ T-80)

### ตรวจเฉพาะที่ผู้สั่งงานถาม
- **ID:** T-00..T-93 ไม่ซ้ำ, ขาดเฉพาะ T-73 (ตั้งใจ) ✓; ทุก ID ที่อ้างมีอยู่จริง ✓
- **วง/กราฟ:** ไม่มีวงแข็งในรายการ "พึ่งพา"; วงระดับ acceptance T-85↔T-88 (A-76); ขอบที่ขาด T-92→T-91 (A-76); วงมีเงื่อนไข T-72↔T-76 (A-39)
- **แกนพึ่งโบนัส/เลื่อน:** T-90 (แกน) ต้องจำกัด scope ตาม allowlist ของ Device Audit (SECURITY:63) ซึ่งเป็น T-32 (ตัดไว้ทีหลัง, GAPS:44); T-83 (โบนัสหลัก) พึ่ง T-32/T-46 → T-12 (ตัดไว้ทีหลัง) (A-76); T-72 (แกน) ต้องใช้ `channels.tunnel` ของ T-78 แต่ไม่ระบุพึ่ง (A-73)
- **R1–R3:** เพิ่ม/ลบแผนกและแก้ allowlist = R3 สอดคล้องกัน (AF:831, :843, TASKS:363, :365, SECURITY:62) ✓; change management ไม่แมประดับ (A-79); ตัวทำการกระทำใหม่ไม่มีเจ้าของ credential (A-69)
- **tunnel = untrusted:** สอดคล้องกันที่ AF:812, SECURITY:61, TASKS:343(3) ✓; แต่การอนุมัติที่กดจากโซน untrusted และ owner นอก LAN ขัดกับ AF:692/:694 (A-71); ด่านอีเมลยังไม่ยืนยัน (A-72); `/loc/*` ไม่อยู่ในรายการตัดออกของ AF:812/SECURITY:61/TASKS:343(4) (A-74)
- **OT อ่านอย่างเดียว:** ระบุครบ AF:836, :861, SECURITY:63, TASKS:369, :382 ✓ แต่ไม่มีฟิลด์ระบุว่าอุปกรณ์ใดเป็น OT (A-77)
- **ไม่เปลี่ยน IP/VLAN เอง:** AF:861, PLAN:138, SECURITY:63, TASKS:380 ("ไม่มีสิทธิ์เขียนเครือข่ายใดๆ"), :384 ✓
- **PDPA:** มีเฉพาะเรื่องแท็ก (AF:888) และข้อความทั่วไป (SECURITY:75, GAPS:102); PLAN ไม่มีคำว่า PDPA (grep = 0) → A-80
- **ส่วน "ทางเลือกตำแหน่งแบบไม่ต้องกด" (AF:876–889):** หลัก "ไม่เดาจาก latency" และ "ไม่ทราบห้อง" ดี ✓; ปัญหาความหมายของ FDB/uplink และ LLDP → A-78; ความขัดกับข้อมูลบริษัทเดโม → A-78
- **ถ้อยคำค้าง:** รวมใน A-82

### ข้อใหม่ (A-67..A-82)

| ID | ระดับ | พบอะไร | หลักฐาน | ทางแก้ที่เสนอ (ไม่ได้แก้เอง) |
|---|---|---|---|---|
| A-67 | **H** | **ตัวตนอุปกรณ์มี 3 แหล่งที่ไม่ผูกกัน และ monitor แกนจะ ping IP เก่าหลังย้าย:** `floor.json` `devices[].probe.target` เป็น IP ตายตัว (AF:162–163, เจ้าของ T-03; T-07 ใช้เป็นเป้า probe); S27 ผูก MAC↔IP ใน `fm_device` (AF:848, T-89) และ `relocated_ok`/`resolved` "อัปเดต binding" (AF:854, :856); Device Audit/ทะเบียนสินทรัพย์มี `fm_asset` (id, mac, ip, kind, last_seen — AF:520, :575; T-32/T-46) ซ้อนกับ `fm_device` เกือบทั้งหมด; `it_infra` อ่าน "ทะเบียนอุปกรณ์ (S20)" = `fm_asset` (AF:834, TASKS:366). ไม่มี task ใดซิงก์ IP ใหม่กลับไปที่เป้า probe → หลังย้ายแบบถูกต้อง (IP ใหม่ในช่วง) collector แกนยัง ping IP เดิม → `DOWN`/incident ปลอมต่อเนื่อง; `kind` ใน floor.json (AF:162) ก็ไม่ตรงกับ `fm_device.kind` | AF:162–163, :520, :575, :834, :848, :854, :856; TASKS:140–142, :248, :289, :366, :379 | architect ตัดสินแหล่งตัวตนเดียว (เสนอ: `fm_device` เป็นหลัก, floor.json อ้าง `device_id` + ตำแหน่ง ส่วนเป้า probe resolve จาก binding ปัจจุบัน; `fm_asset` เป็นส่วนขยายด้วย FK) และแก้ §5.2/§5.3/§5.19/§5.21 ก่อน T-03 freeze schema; T-89 acceptance เพิ่ม "ย้ายพร้อม IP ใหม่ → probe ใช้ IP ใหม่ ไม่เกิด DOWN ปลอม" |
| A-68 | **H** | **แหล่งข้อมูล MAC ของ S27 ใช้ไม่ได้ในสภาพแวดล้อมที่รันจริงตอนนี้ และไม่มี task รับผิดชอบ:** ระดับ 1 (ค่าพื้นฐาน) ต้องรู้ "lost/found, MAC, IP, IP ซ้ำ" (AF:866) จาก ARP/DHCP lease (AF:857, :871) แต่ control plane รันใน WSL ซึ่งวัดแล้วเป็น `nat` และ mirrored ยังไม่มีผล (MEASUREMENTS:7, :11; AF:416); ความเข้าใจของ auditor (ยังไม่ได้ทดสอบ): ภายใต้ NAT ตาราง ARP ของ VM ไม่มี MAC ของเครื่องใน LAN และใน mirrored ยังไม่มีใครวัด; T-89/T-90/T-92 ไม่พึ่ง T-79 (TASKS:379, :381, :386) และไม่มีตัวเก็บฝั่ง Windows ส่งเข้า `/ingest/events` แบบที่ทำกับ `eventlog` (AF:724) → การตรวจย้าย/`ip_conflict`/จับคู่ QR (ทั้งหมดใช้ MAC) อาจทำไม่ได้เลยบนเครื่องเดโม ขณะที่ S27 เป็นงานแกน (GAPS:29, PLAN:137) | AF:416, :724, :857, :866, :871; MEASUREMENTS:7, :11; TASKS:379–387; GAPS:29 | เพิ่ม spike วัด "เห็น MAC ของอุปกรณ์ LAN จาก runtime ไหม (NAT/mirrored/Windows `Get-NetNeighbor`)" ลง MEASUREMENTS ก่อน T-90; T-90 พึ่ง T-79 หรือกำหนด collector ฝั่ง Windows ผ่าน `/ingest/events` (allowlist ชนิด event ใหม่); ถ้าไม่มี MAC → UI บอกว่าใช้ได้แค่ lost/found จาก ping · architect |
| A-69 | **H** | **การกระทำแบบมีสิทธิ์สูงชนิดใหม่ไม่มีตัวทำ/credential/OS user ที่ freeze:** (1) T-84 ทำ restart/ปิด-เปิดพอร์ต/เปลี่ยน config ผ่าน "`action-executor` `probe`/ชนิดใหม่ตามที่ T-63 กำหนด" (TASKS:368) แต่ `probe` เป็นชนิด **อ่านอย่างเดียว** (AF:703, :871, :889) และ T-63 freeze แค่ 4 ชนิด (TASKS:267) — ไม่มีชนิดที่ถือ credential เขียนอุปกรณ์เครือข่าย; (2) T-81 เพิ่ม/ลบแผนกหลังอนุมัติ R3 "ระบบสร้าง … role `fm_dept_<id>` + OS user `fm-dept-<id>`" (AF:831, TASKS:362–363) ต้องใช้ root (useradd) และ CREATEROLE แต่ sudoers allowlist อนุญาตแค่ `fm-core` → `fm-lane-*` (TASKS:345) และ role DB ของแอปห้ามเป็น superuser (AF:734) — ไม่มีตัวทำที่มีสิทธิ์นี้; T-81 scope (`floormon/departments/templates/**`, `dept_templates/**`) ไม่มี migrations/ops/`rag/**` จึงสร้าง/ลบ role, OS user, โฟลเดอร์ไม่ได้ตาม acceptance "ไม่ทิ้ง role/OS user ค้าง" → worker จะต้องเลือกเองว่าจะเอา credential เขียนไปไว้ใน executor ที่ออกแบบเป็นอ่านอย่างเดียว หรือเพิ่ม sudo ให้ control plane | AF:703, :734, :831, :835, :871, :889; TASKS:267, :345, :362–363, :368 | architect freeze ชนิด executor ใหม่ (เช่น `netops`, `provision`) พร้อม OS user, role `fm_exec_<type>`, ที่เก็บ credential, ระดับ R และอัปเดต T-63/T-65/T-74; หรือกำหนดว่าการเพิ่มแผนกทำโดยสคริปต์ ops ที่คนรันด้วย sudo หลังอนุมัติ (ไม่ใช่ runtime) แล้วแก้ AF:831/T-81 ให้ตรง |
| A-70 | M | **การอ่านต่อเนื่องผ่าน `action-executor probe` ขัดกับสัญญาช่อง executor:** executor ทุกชนิดรับคำขอที่มี `approval_id` และ "อ่าน `fm_approval` … เพื่อยืนยัน hash/ไม่ถูกใช้ ก่อนทำ" (AF:702); ข้อยกเว้น "ชั้นอัตโนมัติ" ครอบแค่ runbook L0/L1 (AF:694); แต่ S27/T-93 ต้อง poll SNMP/เราเตอร์/DHCP ทุกรอบ (AF:871–872, :889; TASKS:388) ผ่าน `probe` — ไม่ได้กำหนดว่าอ่านเป็นรอบโดยไม่มีอนุมัติได้อย่างไร | AF:694, :702–703, :871–872, :889; TASKS:388 | เพิ่มโหมด "probe-read" ใน §5.25 ค: คำสั่งอ่านจากทะเบียนตายตัว, scope allowlist, rate limit, audit, ไม่ต้องมี `approval_id`; T-63 acceptance ครอบโหมดนี้ · architect |
| A-71 | M | **D21 (tunnel) ไม่ถูกไล่ทั่ว §5.30 และ §5.25 ก:** AF:807 หัว "HTTPS ใน LAN", AF:809 "ทางที่เสนอ (เลือกเมื่อทำ T-72 หลังผู้ใช้ตัดสิน): (ก)(ข)(ค) … (ค) ไม่มี HTTPS" ทั้งที่ตัดสินแล้ว; AF:811 "ห้ามเปิดพอร์ตสู่อินเทอร์เน็ต" ไม่บอกว่า tunnel ทำให้เข้าถึงจากอินเทอร์เน็ตได้ (SECURITY:61 บอก); AF:813 "ต้องมีโดเมน … ยังไม่ทราบว่าบริษัทมีโดเมนไหม" เป็นเงื่อนไขเดิม; **AF:692 "owner อยู่นอก LAN: R3 ค้าง … ไม่เปิดพอร์ตสู่อินเทอร์เน็ตเพื่อเรื่องนี้"** และ PLAN:275 "ข้อจำกัดเรื่อง owner นอก LAN ยังอยู่" ขัดกับ T-72(2) ที่เปิดหน้าอนุมัติจากมือถือผ่าน tunnel (ใช้ได้จากที่ใดก็ได้); AF:694 "Access Gate ของ sensitive action จากโซน untrusted → R2 อย่างน้อย" ไม่บอกว่าการกดอนุมัติ R2/R3 จากโซน tunnel (untrusted) ได้หรือไม่; PLAN:277 "ผู้ที่เข้าผ่าน tunnel = owner + it_admin (ผู้ใช้ยืนยัน)" ไม่มีข้อบังคับ/test ใน T-72 และขัดกับบันทึก AUDIT:475 "ยังไม่ได้รับคำตอบ" | AF:692, :694, :807–813; PLAN:275, :277; SECURITY:61; TASKS:342–343; AUDIT:475 | แก้ §5.30 ให้ D21 เป็นทางเดียวช่วงเดโม (ย้าย ก/ข/ค เป็น "ภายหลัง"); แก้ AF:692/PLAN:275 ว่า owner อนุมัติผ่าน tunnel ได้หรือไม่; กำหนดกติกาการอนุมัติจากโซน tunnel; เพิ่ม acceptance T-72 "บทบาทอื่นนอก owner/it_admin เข้า tunnel ไม่ได้ (test)"; แก้ AUDIT:475 ให้ตรง PLAN:277 · architect (+planner PLAN:275) |
| A-72 | M | **ด่านอีเมลของ Cloudflare ถูกนับเป็นมาตรการแล้วทั้งที่ยังไม่ยืนยัน:** SECURITY:61 "ด่านอีเมลของ Cloudflare + ล็อกอิน Google + อนุมัติบน UI เสมอ" เขียนเป็นมาตรการปัจจุบัน แต่ T-72(6) ยังต้อง "ตรวจว่า … ใช้ได้จริงกับ quick tunnel" (TASKS:343) และ AF:812 ไม่พูดถึงด่านนี้เลย; ความเข้าใจของ auditor (ยังไม่ได้ตรวจเอกสาร Cloudflare): Access ต้องผูกกับ hostname ในโซนที่บัญชีเป็นเจ้าของ ซึ่ง `*.trycloudflare.com` ไม่ใช่ → มีแนวโน้มใช้ไม่ได้ ถ้าเป็นจริง ด่านที่เหลือคือ URL สุ่ม (ความลับแบบซ่อน) + ล็อกอิน Google invite-only | SECURITY:61; AF:812; TASKS:343 | SECURITY:61 เขียนเป็น "เงื่อนไขที่ต้องยืนยัน (T-72(6))"; AF:812 ระบุด่านนี้และทางสำรองเมื่อใช้ไม่ได้ (named tunnel + โดเมน หรือ allowlist เฉพาะ `/login`,`/approve*` + ตรวจบทบาท) ก่อนเริ่ม T-72 · architect |
| A-73 | M | **acceptance แกนของ T-72 ต้องใช้งานนอก whitelist และไม่มีเจ้าของ (ค้างจาก A-61):** scope T-72 = `deploy/proxy/**`, `scripts/ops/tunnel/**`, `docs/LAN_TLS.md` (TASKS:342) แต่ acceptance (3) server ต้องเชื่อ marker ของ proxy และจัดคำขอเป็น untrusted, (2)(7) server ใช้ `server.public_base_url` สร้าง cookie/Origin/CSRF/ลิงก์อีเมล, (5) `channels.tunnel: denied` ใน `departments.yaml` — โค้ดเหล่านี้อยู่ใน `floormon/server/**` ของ T-07 (TASKS:140) และ `departments.yaml` ของ T-78 (TASKS:354) ซึ่ง acceptance ของทั้งสองไม่มีข้อนี้ (grep `marker|channels.tunnel` ใน TASKS = เฉพาะ :343); T-72 พึ่ง T-07 แต่ไม่พึ่ง T-78 | TASKS:140–143, :342–343, :354 | เพิ่มข้อกำหนด marker/zone + `public_base_url` ใน T-07 (หรือ task ใหม่ใน `floormon/server/tunnel/**`) และ `channels.tunnel` ใน T-78; T-72 พึ่ง T-78 · architect |
| A-74 | M | **จุด QR ที่ปลั๊ก (`/loc/*`) อ่อนกว่า `/r/*` ที่อ้างว่าเท่ากัน:** (1) "ถ้ามีหลายเครื่อง = ให้ผู้สแกนเลือก" (AF:869) = แสดงรายการอุปกรณ์ที่เพิ่งกลับมา (ชื่อ/ชนิด) ต่อผู้ไม่ล็อกอิน ขัดกับหลัก "ไม่มีข้อมูลภายในให้ดู" ของ `/r/*` (AF:820); T-92 acceptance (TASKS:387) แค่ "ไม่ตัดสินเอง" ไม่จำกัดสิ่งที่แสดง; (2) T-92 ไม่พึ่ง T-79 ขณะที่ AF:815 กำหนดว่าภายใต้ NAT `allowed_cidrs` ใช้ไม่ได้และต้องปิดจาก LAN (T-71 พึ่ง T-79 แล้ว TASKS:340); (3) `/loc/*` ไม่อยู่ในรายการตัดออกจาก tunnel ที่ AF:812, SECURITY:61, TASKS:343(4) (มีแค่ใน SECURITY:63) และ T-92 test "ไม่เข้าผ่าน tunnel" อยู่นอก scope ของ T-92 (proxy เป็นของ T-72); (4) หน้าต่าง "2 นาที" ฮาร์ดโค้ด ไม่เป็น config ไม่มี test ขอบเวลา และไม่เทียบกับรอบ probe 15–30 วินาที (AF:894) + เกณฑ์ lost N รอบ + เวลาบูตเครื่อง | AF:812, :815, :820, :869, :894; SECURITY:61, :63; TASKS:340, :343, :386–387 | ให้ผู้สแกนเลือกได้แค่ "ไม่แน่ใจ/รอ IT" (ไม่แสดงรายการ) หรือแสดงเฉพาะรหัสที่ติดบนเครื่อง; T-92 พึ่ง T-79; เพิ่ม `/loc/*` ในรายการตัดออกของ AF:812/SECURITY:61/T-72(4); หน้าต่างจับคู่เป็น config + test ขอบเวลา + บันทึกผลวัดจริงใน MEASUREMENTS · architect |
| A-75 | M | **scope ทับ/ขาด:** (1) T-90 `floormon/probes/**` (TASKS:381) ครอบ T-10 `floormon/probes/netcheck/**` (:148) และ T-11 `floormon/probes/bandwidth/**` (:157) โดยไม่มีลำดับกัน; (2) T-91 `floormon/viewer/devices/**` (:383) ครอบ T-93 `floormon/viewer/devices/learn/**` (:388) ทั้งคู่ทำหลัง T-92 ไม่มีลำดับกัน; (3) T-70 ไม่มี `floormon/store/migrations/**` แต่เป็นเจ้าของ `fm_dept_msg` (AF:743 กติกาบังคับ) (:337); (4) T-81 ไม่มี scope สำหรับ role/OS user/`rag/<dept>/` (ดู A-69); (5) T-82, T-89, T-91 ระบุสอง agent "แยก scope" ในงานเดียวแต่ไม่บอกว่าใครถือไฟล์ใด (:364, :379, :383) | TASKS:148, :157, :337, :362, :364, :379, :381, :383, :388; AF:743 | T-90 ระบุโฟลเดอร์ย่อยเฉพาะ (เช่น `floormon/probes/arp/**`); T-91 ตัด `learn/**` ออกหรือกำหนดลำดับ T-91 → T-93; เพิ่ม migrations ให้ T-70; แตก T-82/T-89/T-91 เป็น sub-task ต่อ agent · architect |
| A-76 | M | **dependency/ลำดับขัดกัน:** (1) T-85 acceptance "ใช้ชุดของ T-88" (TASKS:371) แต่ T-88 พึ่ง T-83..T-87 (:376) → วงระดับ acceptance; (2) กราฟ "T-92 → T-91" (:401) และ T-92 "ฝั่ง viewer ใช้งานผ่าน T-91" (:386) แต่ T-91 พึ่งแค่ T-90/T-09/T-66/T-18 (:383) ทั้งที่ต้องแสดงปุ่มแจ้งย้าย/ช่อง `found_unlocated`/ป้าย source ของ T-92; (3) T-83 (โบนัสหลัก) พึ่ง T-32, T-46 (:366) และ T-46 → T-32 (:289) → T-12 (:248) ซึ่งอยู่กลุ่ม "ตัดไว้ทีหลัง" (GAPS:44) → โบนัสหลักติดหลังงานที่ตั้งใจไม่ทำ; (4) T-90 (แกน) ต้องจำกัดตัวสแกนตาม "allowlist ของ Device Audit" (SECURITY:63) ซึ่งคือ `audit_scope.yaml` ของ T-32 (ตัดไว้ทีหลัง) และ acceptance ของ T-90 ไม่มี test scope | TASKS:248, :289, :366, :371, :376, :381–383, :386, :401; GAPS:44; SECURITY:63 | T-85 ใช้ชุดขั้นต่ำของตัวเอง แล้ว T-88 รันซ้ำ; T-91 พึ่ง T-92; T-83 ใช้ข้อมูลจำลองแทนและลบ T-32/T-46 จาก "พึ่งพา"; ย้ายไฟล์ scope allowlist ของตัวสแกนไปเป็นของ T-89/T-90 (แกน) + test "นอก scope ไม่สแกน" · architect |
| A-77 | M | **state machine/schema ของ S27 ไม่ครบและไม่ freeze:** สถานะใน AF:850–856 (6 ค่า) และ event ใน AF:848 ไม่มี `moving`, `found_unlocated`, `ไม่ทราบห้อง`, `zone_breach` ที่ AF:861/:867–869 ใช้; ตาราง `fm_device_location` (T-92, TASKS:386) ไม่มีใน AF และไม่อยู่ในรายการตาราง AF:743; สอง task เขียน `fm_device.state` (T-90 ตรรกะ lost; T-92 `moving`→`lost` เมื่อหมดอายุ) โดยไม่มีตารางการเปลี่ยนสถานะกลาง; ไม่กำหนดความสัมพันธ์กับสถานะ `DOWN`/incident ของ §5.1/§6.1 (AF:895 ล้ม 2 ครั้ง → alert) → ถอดเครื่องที่ "แจ้งก่อนย้าย" แล้วยังได้ alert `DOWN` + เหตุ lost ซ้อน; ไม่มีฟิลด์ระบุอุปกรณ์ OT ใน `fm_device` (AF:848) หรือ `kind` ของ floor.json (AF:162) ขณะที่ T-84/T-90 ต้องทดสอบ "OT ถูกปฏิเสธเสมอ" (TASKS:369, :382); §5.31/§5.32 อยู่ใต้ "§5 Interface ที่ FREEZE" แต่หัวข้อเขียน "ข้อเสนอ" — สถานะ freeze กำกวม | AF:162, :743, :848, :850–856, :861, :867–869, :895; TASKS:369, :382, :386 | เขียนตารางสถานะ/การเปลี่ยนสถานะเดียว (รวม moving/found_unlocated) ระบุเจ้าของแต่ละ transition; นิยาม `fm_device_location`; กฎ "moving ระงับ alert DOWN ของเครื่องนั้นจนหมดอายุ" + lost/DOWN รวมเป็น incident เดียว; เพิ่มฟิลด์ `ot: bool` (หรือ zone OT) ที่ freeze; ระบุว่า §5.31/§5.32 freeze แล้วหรือยัง · architect |
| A-78 | M | **ความหมายของตำแหน่งจาก switch ไม่ถูกต้องในเครือข่ายที่มี switch ไม่ managed ต่อท้าย:** AF:881 "switch managed + SNMP/LLDP (ตาราง MAC→พอร์ต) … ได้ระดับพอร์ต/ปลั๊ก" — ตาราง MAC (FDB) ของ switch managed จะเห็นทุกเครื่องหลัง switch ไม่ managed บนพอร์ต uplink เดียว และเห็น MAC ทั้งหมดบนพอร์ต trunk/uplink; AF/T-93 ไม่ได้กำหนดการตัดพอร์ต uplink/trunk หรือการผูก "พอร์ตเดียว = หลายห้อง"; LLDP ให้ข้อมูลเพื่อนบ้านที่พูด LLDP ไม่ใช่ตาราง MAC→พอร์ต ของเครื่องพิมพ์/PC ทั่วไป (ความเข้าใจของ auditor); บริษัทเดโมใน PLAN:42 มี "switch 3 (แกน 1 managed + 2 unmanaged)" และ VLAN (PLAN:43) ซึ่ง (ก) ขัดกับ AF:866 ที่ว่าระดับ 1 (ซับเน็ตเดียว+switch ธรรมดา) เป็น "ค่าพื้นฐานของเดโม" และ (ข) ขัดกับ GAPS:108/AF:862 ที่ว่ายังไม่รู้ว่า switch managed ไหม | AF:862, :866, :881; PLAN:42–43; GAPS:108; TASKS:388–389 | T-93: ทะเบียนพอร์ต uplink/trunk (ไม่ใช้ระบุตำแหน่ง), พอร์ตที่ต่อ switch ไม่ managed ให้ผลระดับ "กลุ่มห้อง" + confidence ต่ำ, test Sim กรณีนี้; แก้ AF:881 (FDB/BRIDGE-MIB แทน LLDP); ทำให้ PLAN §1.1/GAPS/AF:866 ตรงกันว่าโปรไฟล์เดโมเป็นระดับใด · architect (+planner PLAN:42) |
| A-79 | M | **change management ไม่มีระดับ R ที่ทดสอบได้ และขัดกับ GAPS:** AF:835 "เครื่องมือเปลี่ยนสถานะ (R2/R3)" ไม่บอกว่าชนิดใดเป็น R2/R3 และไม่อยู่ในตารางเทียบ AF:694 (ปิดพอร์ต/เปลี่ยน config ยังไม่ถูกแมป); T-84 acceptance "นอก change window ถูกปฏิเสธ (หรือยกระดับเป็น R3 ตามนโยบายที่กำหนด)" (TASKS:369) เป็นสองผลลัพธ์ที่ worker เลือกเอง; GAPS:63 ยังเขียน "ยังไม่ทำ (ตัดไว้ทีหลัง): config เครือข่าย/firewall, … change management" ขัดกับ S26 (PLAN:135, AF:835, T-84) | AF:694, :835; TASKS:368–369; GAPS:63; PLAN:135 | เพิ่มแถวใน AF:694: restart service ไม่ใช่เครื่องผลิต = R2, ปิด/เปิดพอร์ต = R2 (ย้อนได้) หรือ R3, เปลี่ยน config/firmware = R3, นอก change window = ปฏิเสธ (ทางเดียว); แก้ GAPS:63 · architect |
| A-80 | M | **ข้อมูลส่วนบุคคลจาก S26/S27 ไม่มีมาตรการ/retention:** S27 เก็บประวัติตำแหน่ง/เวลา online ของอุปกรณ์รวม PC (`fm_device.kind=pc`, `dept`, `fm_device_event`, `last_seen_*` — AF:848) ซึ่งผูกกับคนได้ผ่าน `fm_asset.owner_ref` (AF:575) = ข้อมูลการมาทำงาน/ตำแหน่งของพนักงานโดยอ้อม; `/loc/*` เก็บ IP ผู้สแกน; `it_fullstack` อ่าน log/ฐานข้อมูลสำเนา (AF:838) ซึ่งอาจมีข้อมูลส่วนบุคคล — AF §5.31/§5.32 พูดถึงความเป็นส่วนตัวเฉพาะแท็ก (AF:888); ไม่มี retention/การลดทอนข้อมูลใน T-89..T-92; PLAN ไม่มีคำว่า PDPA (grep = 0; มีแค่ข้อความทั่วไปที่ PLAN:92) | AF:575, :838, :848, :888; SECURITY:75; PLAN:92; TASKS:379–387 | เพิ่มใน §5.32/SECURITY §5: retention ของ `fm_device_event`/ตำแหน่ง, ไม่ผูกชื่อบุคคลในหน้าจอย้ายเครื่อง, ระบุว่าฐานสำเนาของ `it_fullstack` ใช้ข้อมูลสังเคราะห์เท่านั้น (PLAN:215); acceptance T-89 test retention; planner เพิ่ม PDPA ในความเสี่ยง PLAN §6 · architect + planner |
| A-81 | M | **สิทธิ์ของ dev sandbox (T-86) ไม่ถูกกำหนด:** ต้องสร้าง container (TASKS:372) แต่ไม่ระบุว่า OS user ใดสั่ง Docker; การเข้าถึง socket ของ Docker เทียบเท่า root ของ VM และ T-74 ห้ามผู้ใช้อยู่กลุ่ม docker "เว้นที่กำหนด" (TASKS:346) โดยยังไม่กำหนดใคร; container รันโค้ดที่ AI ร่างบน Docker Desktop ตัวเดียวกับ `cheng_pg` และ `xauusd_pg` ของโปรเจกต์อื่น (AF:730) — หลุด sandbox = ถึงฐานข้อมูลทั้งสอง; RAM ~3.7 GB (MEASUREMENTS:8) ยังไม่ได้งบให้ sandbox | TASKS:346, :372–373; AF:730, :844; MEASUREMENTS:8 | กำหนด OS user/ช่องสั่ง container (เช่น executor ชนิดใหม่ที่เรียกได้แค่เทมเพลต `docker run` ตายตัว) + runtime ที่แยก (rootless/gVisor หรือ VM อื่น) หรือระบุข้อจำกัดว่าห้ามใช้บนเครื่องที่มี DB ของโปรเจกต์อื่น; งบ RAM · architect |
| A-82 | L | **ถ้อยคำ/อ้างอิงค้าง:** TASKS:1 "(T-00..T-80)", :6 "(T-12..T-80)"; TASKS:332 ป้าย T-68 "รอ auditor ตรวจซ้ำรอบ 4" และบันทึก scope ไม่รวมการเพิ่ม S26/S27 (AF §5.31/§5.32, T-81..T-93, SECURITY:62–63, PLAN:135/:137); AF:755 `.wslconfig` ใน T-65/T-67 (เจ้าของคือ T-79); ลำดับ D21/D20/D19 (AF:109–111); T-80 ลำดับ (TASKS:359 vs :394); TASKS:404–408 คำถามที่ตอบแล้ว (LINE, แผนกตั้งต้น); GAPS:38 "T-10 loop/lost detector" และ T-10 output (1) ยังสร้างทะเบียน `lost` (TASKS:150) ขัดกับหมายเหตุ TASKS:146; PLAN:282 "TASKS … รอบ 1–2"; PLAN:274 "ยังเปิด"; PLAN:215 non-goal "ไม่ต่อกับระบบจริงของบริษัทใด" vs T-93 "ทดสอบกับ switch จริงเมื่อบริษัทมี" (TASKS:388); T-85 acceptance ไม่มี test ปฏิเสธ `run_command` ตรงๆ (TASKS:371; มีใน T-83 :367) | ตามที่อ้าง | แก้ถ้อยคำ/อ้างอิงทั้งไฟล์ · architect (+planner สำหรับ PLAN) |

### Integration gate (เอกสาร → เริ่ม T-00/T-65/Batch A/S26/S27 ได้หรือยัง)
- build/test/code style: ไม่มีโค้ด — N/A
- contract ระหว่างเอกสาร: **ไม่ผ่าน** — H: A-67, A-68, A-69; M: A-70..A-81
- interface ที่ freeze: `SessionVerifier`, `LaneRunner` ผ่าน; สัญญาช่อง worker ระดับ 2 ผ่านด้านความหมาย (A-52 เหลือ scope migration); **§5.3 floor.json (device/probe target) ต้องตัดสินใหม่ตาม A-67**; §5.25 ค (ชนิด executor) ไม่ครอบการกระทำใหม่ (A-69, A-70); §5.32 ไม่ครบ (A-77)
- scope: ทับ T-90/T-10/T-11 และ T-91/T-93; T-70/T-81 output นอก whitelist (A-75)
- **ผล:**
  - **T-00 เปิด** — เขียน `docs/BASELINE.md` อย่างเดียว (เริ่มเมื่อผู้ใช้สั่ง)
  - **T-65 เปิดฝั่งเอกสาร** — A-62/A-63 ที่เคยปิดประตูแก้แล้ว; ค้างแค่ L (AF:755) — ยังต้องรอผู้ใช้สั่ง/อนุญาตสร้าง container
  - **Batch A เปิดบางส่วน (หลัง T-65):** T-02, T-04, T-05 (ยกเว้น `claude_cli` ที่ BLOCKED ตามออกแบบ), T-01 (probe ผูก `device_id` ไม่กระทบ) เริ่มได้; **T-03 ไม่ควร freeze schema floor.json** จนกว่า A-67 ตัดสิน (เป้า probe/ตัวตนอุปกรณ์/ฟิลด์ OT)
  - **S27 (T-89..T-93) ไม่ควรเริ่ม** จนกว่า A-67, A-68, A-70, A-74, A-77 แก้
  - **S26 (T-81..T-88) ไม่ควรเริ่ม** จนกว่า A-69, A-79, A-81 แก้ (และ A-76 ลำดับ)
  - **T-72 ไม่ควรเริ่ม** จนกว่า A-71, A-72, A-73 แก้ (และต้องขออนุญาตก่อนติดตั้ง `cloudflared`)

### งานแก้ที่เสนอ (ให้ architect เพิ่มใน TASKS.md — ไม่ได้แก้ TASKS.md ตามคำสั่ง)

| FX | ปิดข้อ | สาเหตุราก | agent / scope |
|---|---|---|---|
| FX-33 | A-67 | S27 เพิ่มทะเบียนอุปกรณ์ใหม่โดยไม่เทียบกับแหล่งตัวตนเดิม (floor.json ที่ freeze, `fm_asset`) และไม่ไล่ว่าใครใช้ IP เป็นเป้า probe | architect · AF §5.2/§5.3/§5.19/§5.21/§5.32; TASKS T-01/T-03/T-07/T-32/T-46/T-83/T-89 |
| FX-34 | A-68, A-78 | ออกแบบตัวตรวจจากความสามารถของเครือข่ายทั่วไป แต่ไม่ตรวจกับสภาพแวดล้อมรันจริง (WSL NAT ที่วัดแล้ว) และโทโพโลยีของบริษัทเดโม | architect (+planner PLAN §1.1) · AF §5.32, TASKS T-79/T-90/T-93, MEASUREMENTS (spike), GAPS |
| FX-35 | A-69, A-70, A-79 | เพิ่มการกระทำ/การอ่านชนิดใหม่โดยไม่ขยายสัญญา executor ที่ freeze (§5.25 ค) และตารางระดับ R (§5.25 ก) | architect · AF §5.25 ก/ค, §5.31; TASKS T-63/T-65/T-74/T-81/T-84/T-90/T-93; GAPS:63 |
| FX-36 | A-71, A-72, A-73 | ตัดสิน D21 แล้วแก้เฉพาะบูลเล็ตใหม่ ไม่ไล่ข้อความเดิมของ §5.30/§5.25 ก และไม่มอบงานฝั่ง server | architect (+planner PLAN:275) · AF §5.25 ก/§5.30, SECURITY:61, TASKS T-07/T-72/T-78, AUDIT:475 |
| FX-37 | A-74, A-77 | เพิ่มสถานะ/ช่องไม่ล็อกอินใหม่เป็นบูลเล็ตต่อท้าย โดยไม่ปรับตารางสถานะ/schema กลาง และไม่เทียบกับกติกาของ `/r/*` | architect · AF §5.1/§5.32/§6.1, SECURITY:63, TASKS T-89..T-92 |
| FX-38 | A-75, A-76, A-52 | task ใหม่ถูกเพิ่มโดยตรวจ ID แต่ไม่ตรวจ whitelist ซ้อน/การผลิต output ได้ภายใน scope/ขอบ dependency กับงานที่ตัดไว้ทีหลัง | architect · TASKS T-10/T-11/T-70/T-81/T-82/T-83/T-85/T-88/T-89..T-93 + กราฟ |
| FX-39 | A-80, A-81 | S26/S27 เพิ่มข้อมูลและสิทธิ์ใหม่โดยไม่ผ่านรายการตรวจ PDPA/สิทธิ์ระดับ OS | architect + planner · AF §5.31/§5.32, SECURITY §5, PLAN §6, TASKS T-74/T-86/T-89 |
| FX-40 | A-82, A-39, A-44, A-51, A-56, A-62, A-64 | ถ้อยคำ/อ้างอิงไม่ถูกไล่ทั้งไฟล์หลังเพิ่มขอบเขต | architect (+planner) · AF, TASKS, GAPS, PLAN |

**สถานะ T-68:** ไม่ปิด — คงเป็น WIP (ไม่ได้แก้สถานะใน TASKS.md ตามคำสั่ง); ปิดได้เมื่อ FX-33..FX-40 เสร็จและ auditor ตรวจซ้ำรอบ 6

---

## สถานะแก้รอบ 5b (architect, 2026-11-26) — ยังไม่ผ่านการตรวจซ้ำโดย auditor (รอรอบ 6)

> architect เพิ่มตารางนี้ตามคำสั่งผู้ใช้ (ไม่แก้ข้อความ auditor รอบ 5 ด้านบน). **การตัดสินรวมที่ AF §5.33.** รวมคำสั่งผู้ใช้ 2026-11-26: T-84 change management + T-86 dev sandbox **เลื่อนเป็นอนาคต (ไม่สร้าง)**, `netops` executor **เป็นตัวเลือกอนาคต (ไม่ freeze)**, `it_infra`/`it_fullstack` อ่านอย่างเดียวในเดโม, การเพิ่ม/ลบแผนกทำโดยคน IT รันสคริปต์ sudo หลัง R3 (ไม่ใช่ runtime).

| finding | ผล | ที่แก้ (file refs) |
|---|---|---|
| A-67 (H) | fixed | AF §5.2/§5.3/§5.32 (`fm_device` แหล่งตัวตนเดียว, probe resolve จาก binding, `fm_asset` ขยายด้วย FK), §5.33; TASKS T-01/T-03/T-32/T-46/T-89/T-90 |
| A-68 (H) | partial (needs spike) | AF §5.32 (แหล่ง MAC ใต้ NAT); MEASUREMENTS M-7 (spike ยังไม่วัด); TASKS T-90 พึ่ง T-79/collector + กราฟ — **ยังต้องรัน spike จริงก่อน T-90** |
| A-69 (H) | resolved by user decision: feature deferred | `netops`/T-84 เลื่อนเป็นอนาคต (AF §5.25 ค/§5.31/§5.33; SECURITY §4; TASKS T-63/T-65/T-74/T-84). **ส่วน provision แผนกโดยสคริปต์ ops (คนรัน sudo หลัง R3) = fixed** (AF §5.25 ค; TASKS T-74/T-81) |
| A-70 (M) | fixed | AF §5.25 ค (โหมด `probe-read`); TASKS T-63 acceptance |
| A-71 (M) | partial / needs user | AF §5.25 ก/§5.30/§5.33, SECURITY §4, PLAN §7(9/11), TASKS T-72(10); **กติกาอนุมัติจากโซน tunnel รอผู้ใช้ยืนยัน**. หมายเหตุ AUDIT:475 ("ยังไม่ได้รับคำตอบ") สอดคล้องกับ PLAN:277 แล้วผ่านตารางนี้ (ไม่แก้ข้อความรอบ 5) |
| A-72 (M) | fixed | SECURITY §4 (ด่านอีเมล = "เงื่อนไขที่ต้องยืนยัน T-72(6)"); AF §5.30/§5.33; TASKS T-72(6) |
| A-73 (M) | fixed | TASKS T-07 (marker/`public_base_url`), T-78 (`channels.tunnel`), T-72 พึ่ง T-78; AF §5.33 |
| A-74 (M) | fixed | AF §5.32/§5.30 (`/loc/*` ไม่โชว์รายการ, หน้าต่างจับคู่ = config, ตัดจาก tunnel); SECURITY §4; TASKS T-92 (พึ่ง T-79) |
| A-75 (M) | fixed | TASKS T-70(migrations)/T-82/T-89/T-90(`probes/arp/**`)/T-91(ตัด `learn/**`) split per agent |
| A-76 (M) | fixed | TASKS T-83(ตัด T-32/T-46)/T-85(fixture เอง)/T-88/T-90(scan allowlist)/T-91(พึ่ง T-92); GAPS §2 (แกนไม่พึ่งโบนัส) |
| A-77 (M) | fixed | AF §5.32 (ตารางสถานะเดียว + `fm_device_location` + `ot:bool` + moving ระงับ DOWN + lost/DOWN รวม incident + freeze); §6.1; TASKS T-90 |
| A-78 (M) | fixed | AF §5.32 (FDB/BRIDGE-MIB, uplink/trunk, group-room, เดโม=ระดับ1); PLAN §1.2; GAPS §3; TASKS T-89 |
| A-79 (M) | resolved by user decision: feature deferred | change management R mapping ร่างไว้สำหรับอนาคต (AF §5.25 ก/§5.33); SECURITY §4; GAPS:63; TASKS T-84 |
| A-80 (M) | fixed (needs company confirmation) | AF §5.32/§5.31 (retention/ไม่โชว์ชื่อ/ฐานสังเคราะห์); SECURITY §5; PLAN §6 (PDPA risk); TASKS T-89 retention test — **PDPA ต้องให้บริษัทยืนยัน** |
| A-81 (M) | resolved by user decision: feature deferred | dev sandbox/T-86 เลื่อนเป็นอนาคต; `it_fullstack` อ่าน+ร่าง patch (AF §5.31/§5.33; SECURITY §4; TASKS T-85/T-86) |
| A-82 (L) + PARTIALs (A-39/A-44/A-51/A-52/A-56/A-61/A-62/A-64) | fixed | TASKS หัว T-00..T-93, T-68 label, T-80 order, T-10 lost, T-85 `run_command` test, answered questions; AF ลำดับ D19/D20/D21, §5.29 note, AF:755 `.wslconfig` เจ้าของ T-79; PLAN:215/:274/:282; T-72↔T-76 loop |

**คงเหลือให้ auditor/ผู้ใช้:** (1) spike M-7 ต้องรันจริงก่อน T-90 (A-68); (2) กติกาอนุมัติจากโซน tunnel (A-71) และการจัดกลุ่ม T-67/T-69 core/bonus รอผู้ใช้ยืนยัน; (3) PDPA (A-80) รอบริษัทยืนยัน. **T-68 คง [WIP].**

---

## Re-audit T-68 round 6 2026-11-26 (auditor อิสระ — ไม่เชื่อตาราง "สถานะแก้รอบ 5b" ข้างบน ตรวจเองจากไฟล์)

**วิธีตรวจ:** อ่าน AF (`ARCHITECTURE_FLOORMON.md`) ทั้งไฟล์ (1–1049) โดยเฉพาะ §5.2–§5.3 (151–171), §5.19 (513–525), §5.21 (575–580), §5.25 ก/ค (683–731), §5.26 (734–761), §5.30–§5.33 (809–939), §6.1 (943–950); `TASKS.md` ทั้งไฟล์ (1–409); `GAPS.md` ทั้งไฟล์ (1–119); `MEASUREMENTS.md` ทั้งไฟล์ (1–15); `PLAN.md` grep + บรรทัด 42–43, 135–138, 215, 261, 270–283; `SECURITY.md` 55–90 + grep `approval_id|probe-read|SEC-3|netops`; สคริปต์ grep ตรวจ ID: หัว task T-00..T-93 มีครบไม่ซ้ำ, ไม่มี T-73 ในเอกสารใดนอก AUDIT (ตั้งใจ), ไม่มีการอ้าง ID > T-93 · **การตัดสินของผู้ใช้ที่เคารพ (ไม่นับเป็นข้อผิด):** T-84/T-86 เลื่อนเป็นอนาคต (`netops` ไม่ freeze); provision แผนก = คน IT รันสคริปต์ ops; อนุมัติจากโซน tunnel = owner/it_admin + step-up ≤5 นาที, อื่น pending, เฟสแรกผ่านเดสก์ท็อป/LAN; T-67/T-69 = CORE; BONUS = S26 (ยกเว้นที่เลื่อน) + T-29..T-33; ที่เหลือ CORE · **ข้อจำกัด:** เอกสารเท่านั้น (build/test/code style/O(n²) = N/A ไม่มีโค้ด); ไม่รันคำสั่งระบบ; ความรู้ภายนอก (Cloudflare/Google/SNMP) ไม่ได้ตรวจซ้ำ

**สรุป:** ตรวจซ้ำ 24 ข้อ (A-67..A-82 + PARTIAL A-39/44/51/52/56/61/62/64): **PASS 16 · PARTIAL 8 · FAIL 0** · ข้อใหม่ A-83..A-95: **H 0 · M 8 · L 5** → **T-68 ยังปิดไม่ได้**

### ผลต่อข้อ

| ID | ผล | หลักฐาน |
|---|---|---|
| A-67 | PARTIAL (M) | แก้แล้ว: AF:153–154, :163–168, :858–859; TASKS:41, :57, :249, :290, :378–379. ค้าง: (1) เจ้าของ collector คือ T-07 แต่ T-07 ไม่มี resolver ใน output/acceptance และไม่พึ่ง T-89 (TASKS:141–144) ขณะที่ T-01 ส่งงาน resolve ให้ "T-07/T-89" (TASKS:41) → ก่อน T-89 `RealProbe` ไม่มีแหล่ง IP เลย (floor.json ไม่มี target แล้ว AF:168); (2) `fm_asset` ยังนิยามฟิลด์ `mac, ip, kind` (AF:522) และ "`kind` เพิ่ม pc/laptop/…" (AF:577) ซ้ำกับ `fm_device` ขัด AF:168/:859/TASKS:290 ("`kind`/`mac`/`dept` อยู่ที่ `fm_device` ไม่ซ้ำ"); (3) T-32 acceptance เทียบ "ไม่อยู่ใน floor.json → `unknown_device`" (TASKS:250) แทนทะเบียน `fm_device` → A-83 |
| A-68 | PARTIAL (H — ปิดประตู T-90 อย่างซื่อสัตย์) | M-7 ยัง "ยังไม่ได้วัด" (MEASUREMENTS:13); T-90 พึ่ง "T-79 หรือ collector ฝั่ง Windows" (TASKS:380) แต่ **ไม่มี task เป็นเจ้าของ spike M-7 และไม่มีเจ้าของ collector ARP ฝั่ง Windows/ชนิด event `arp_table`** — T-07 (เจ้าของ `/ingest/events`) acceptance ไม่มีชนิดนี้ (TASKS:144) → A-88 |
| A-69 | PASS (resolved by user decision) | `netops` อนาคต AF:707, :697, :740; T-63 (TASKS:268), T-65 (:325), T-74 (:346) ตัดออก; provision โดยคนรัน AF:709, TASKS:346, :363–364, SECURITY:62. ค้าง L: AF:839 ยังเขียน "ระบบสร้างโฟลเดอร์ … role … OS user" → A-94 |
| A-70 | PARTIAL (M) | โหมด `probe-read` AF:708 + T-63 acceptance (TASKS:269) ✓; ค้าง: SECURITY SEC-3 (SECURITY:111) ยังว่า "executor ตรวจอนุมัติเอง" ไม่บันทึกข้อยกเว้น; AF:708 ไม่บอกว่ายังต้อง `mac`/`nonce`/`expires` ไหม; T-90 (แกนที่ poll) ไม่พึ่ง T-63 (TASKS:380) → A-89 |
| A-71 | PARTIAL (L/M) | AF:694, :815, :817; SECURITY:61; PLAN:278; TASKS:344(10) ✓. ค้าง: PLAN:276 (ข้อ 9) ยัง "รอผู้ใช้ยืนยันกติกาอนุมัติจากโซน tunnel" ขัด AF:694/:930 และ TASKS:408 ("ยืนยันแล้ว"); AF:819 ยัง "ต้องมีโดเมน … ถ้าไม่มี ใช้ CA ภายใน — ยังไม่ทราบว่าบริษัทมีโดเมนไหม" ขัด AF:815 (D21 ทางเดียว); "เฟสแรกอนุมัติผ่านเดสก์ท็อป (LAN)" (AF:694, :930) ขัด AF:819 → A-90, A-91 |
| A-72 | PASS | SECURITY:61 เขียนเป็นเงื่อนไขที่ต้องยืนยัน + ทางที่เหลือเมื่อใช้ไม่ได้; AF:931; TASKS:344(6) |
| A-73 | PASS | T-07 acceptance marker/`public_base_url` (TASKS:144); T-78 `channels.tunnel` (TASKS:355–356); T-72 พึ่ง T-78 และ scope ไม่แตะ server (TASKS:343) — แต่การพึ่ง T-78 สร้างวงใหม่ → A-86 |
| A-74 | PASS (L ค้าง) | `/loc/*` ไม่โชว์รายการ AF:895, TASKS:386, SECURITY:63; ตัดจาก tunnel AF:817–818, SECURITY:61, TASKS:344(10); หน้าต่างจับคู่ = config + boundary test AF:896, TASKS:386; T-92 พึ่ง T-79 (TASKS:385). ค้าง L: TASKS:343 หัว T-72 "ตัด `/r/*`" และ acceptance (4) (TASKS:344) ไม่มี `/loc/*` → A-95 |
| A-75 | PASS | T-90 `floormon/probes/arp/**` (TASKS:380); T-91 ยกเว้น `learn/**` (TASKS:382) vs T-93 (TASKS:387); T-70 migrations (TASKS:338); T-82/T-89/T-91 แยกไฟล์ต่อ agent (TASKS:365, :378, :382). ส่วนที่ซ้อน `floormon/server/**` (T-07) กับ `server/report|location|devices|deptadmin` เป็นลำดับ (ทำหลัง Gate B) ไม่ใช่ batch เดียวกัน |
| A-76 | PARTIAL (M) | แก้แล้ว: T-83 ตัด T-32/T-46 (TASKS:367), T-85 fixture เอง (:371), T-88 (:375), T-90 scan allowlist (:380–381), T-91 พึ่ง T-92 (:382), GAPS:27. ค้าง: T-46 (CORE ตามกติกา GAPS:26 "ที่เหลือเป็น core") พึ่ง T-32 (BONUS) (TASKS:290) ขัด GAPS:27; วงใหม่ T-90↔T-92 และ T-42↔T-72 → A-85, A-86, A-87 |
| A-77 | PARTIAL (M) | ตารางสถานะเดียว + `fm_device_location` + `ot` + freeze (AF:856–878, §6.1 AF:948) ✓. ค้าง: กฎ "moving ระงับ DOWN" และ "lost+DOWN รวม incident" มอบให้ analyzer (T-07) (AF:877) แต่ไม่มีใน acceptance/scope ของ T-07 (TASKS:141–144) และ T-90 ไม่มี `floormon/analyzer/**` ใน scope (TASKS:380) → A-84; transition ออกจาก `moving`/`found_unlocated` และ `moving` หมดอายุ→`lost` ไม่ตรงทริกเกอร์ `lost` → A-92 |
| A-78 | PARTIAL (L) | AF:892, :908, :916–917; PLAN:43; GAPS:107; T-89 `uplink_ports/trunk_ports` (TASKS:378) ✓; ค้าง: AF:916 กำหนดว่า **T-93** ต้องมี test Sim กรณี MAC หลายตัวบนพอร์ตเดียว/group-room แต่ acceptance T-93 (TASKS:388) ไม่มี → A-95 |
| A-79 | PASS (resolved by user decision) | AF:697, :937; GAPS:70; SECURITY:62; TASKS:369 |
| A-80 | PARTIAL (L) | AF:886, SECURITY:76, PLAN:261, T-89 retention test (TASKS:379) ✓; ค้าง: retention ของ "ประวัติตำแหน่ง" ทดสอบใน T-89 แต่ตาราง `fm_device_location` เป็นของ T-92 ที่ทำทีหลัง (AF:861, TASKS:385); การลดทอน IP ผู้สแกน `/loc/*` (AF:886(3)) ไม่อยู่ใน acceptance T-92 (TASKS:386) → A-95 |
| A-81 | PASS (resolved by user decision) | AF:847, :939; SECURITY:62; TASKS:372 |
| A-82 | PASS | TASKS:1, :6, :333 ("รอ auditor ตรวจซ้ำรอบ 6"), :393, :404–408; AF:108–111 (D18→D21), :761; GAPS:45; TASKS:151; PLAN:215, :275, :283; TASKS:371 (`run_command`) |
| A-39 | PASS | TASKS:343 และ :350 แกนไม่พึ่งกัน เฉพาะ Push/PWA บนมือถือที่ต้องมีทั้งคู่ |
| A-44 | PASS | AF:108–111 เรียง D18, D19, D20, D21; §5.29 ว่างโดยตั้งใจ AF:809 |
| A-51 | PASS | T-80 "วางก่อน T-05/T-40" (TASKS:360) = กราฟ (TASKS:393) |
| A-52 | PASS | T-70 scope มี migrations ของ `fm_dept_msg` (TASKS:338) ตาม AF:749 |
| A-56 | PASS | หัว TASKS:1, :6 = T-00..T-93 / T-12..T-93; ป้าย T-68 (TASKS:333) |
| A-61 | PASS | งานฝั่ง server ของ T-72 มีเจ้าของ = T-07 (TASKS:144) |
| A-62 | PASS | AF:761 `.wslconfig` เจ้าของ T-79 คนเดียว; TASKS:326, :358 |
| A-64 | PASS | ถ้อยคำหัว TASKS แก้แล้ว (ดู A-56) |

### ตรวจเฉพาะที่ผู้สั่งงานถาม

- **floor.json v1 ↔ T-01/T-03/T-07/T-32/T-46:** T-01/T-03 ตรงกับ AF:163–168 ✓; T-07 ไม่รับงาน resolver (A-83); T-32 ยังเทียบกับ floor.json (A-83); T-46 FK ✓ (TASKS:290); ตัวอย่างมี `room` แต่ข้อความระบุ "เก็บแค่ device_id+pos+critical+probe.type" (A-93)
- **`fm_device`/`fm_device_location`/`ot`:** นิยาม freeze AF:858–861, :878 ✓; `fm_asset` ยังซ้ำฟิลด์ (A-83); ไม่มีเจ้าของตรวจค่า `ot` ตอนนำเข้า (T-89 acceptance TASKS:379 ไม่มี) (A-95); ตาราง S27 ไม่อยู่ในรายการ AF:749 (A-92)
- **probe-read vs สัญญาอนุมัติ:** ข้อยกเว้นอยู่ใน AF/T-63 แต่ไม่อยู่ใน SECURITY และไม่ระบุ mac/nonce (A-89)
- **ตารางสถานะ:** ครบ 9 สถานะ แต่ไม่มี transition ออก/การหมดอายุที่ชัด และหัว T-90 ยังระบุ 6 สถานะ (A-92)
- **§5.33 decision log:** ครบ A-67..A-81 (AF:926–939) ✓; แถว A-71 ว่า "ผู้ใช้ยืนยัน" แต่ PLAN:276/TASKS:333 ยังว่ารอ (A-91)
- **whitelist ซ้อน:** ไม่พบซ้อนในงานขนาน (ดู A-75); path scan allowlist ไม่ตรงกัน SECURITY:63 (`floormon/devices/registry`) vs TASKS:380 (`floormon/devices/scan_allowlist.yaml`) (A-89)
- **วง/ขอบที่ขาด/แกนพึ่งโบนัส-เลื่อน:** วง T-90↔T-92 (A-85), T-42↔T-72 (A-86); T-46 (core)→T-32 (bonus) (A-87); ไม่มีงานแกนพึ่ง T-84/T-86 ✓ (T-88 ตัดแล้ว TASKS:375); ID T-00..T-93 ไม่ซ้ำ ขาด T-73 ตามตั้งใจ ✓
- **R1–R3:** provision แผนก R3 + คนรัน (AF:709, :839 ค้างถ้อยคำ), tunnel approve เฉพาะ owner/it_admin + step-up (AF:694, SECURITY:61) ✓; `moving` = R2 (AF:868) ✓
- **tunnel untrusted:** AF:818, SECURITY:61, T-07 (TASKS:144), T-72(3) ✓
- **OT อ่านอย่างเดียว:** AF:844, :878, :884; PLAN:42; SECURITY:63; T-90 acceptance (TASKS:381) ✓
- **ไม่เปลี่ยน IP/VLAN เอง:** AF:884, PLAN:138, SECURITY:63, TASKS:379 ✓; ทะเบียน `probe-read` ไม่มีคำสั่งเขียน (TASKS:269) ✓
- **PDPA/retention:** AF:886, SECURITY:76, PLAN:261 ✓ ค้าง L (A-80 → A-95); ยังต้องให้บริษัทยืนยัน (ไม่ใช่ข้อผิดของเอกสาร)

### ข้อใหม่ (A-83..A-95)

| ID | ระดับ | พบอะไร | หลักฐาน | ทางแก้ที่เสนอ (ไม่ได้แก้เอง) |
|---|---|---|---|---|
| A-83 | M | **A-67 แก้ไม่ถึงผู้บริโภคของ binding:** collector runner เป็นของ T-07 แต่ T-07 ไม่มี resolver `device_id → IP` ใน output/acceptance และไม่พึ่ง T-89; ก่อน T-89 ไม่มีแหล่ง IP ของ `RealProbe` เลย; `fm_asset` ยังมีฟิลด์ `mac/ip/kind` ซ้ำ `fm_device`; T-32 เทียบ `unknown_device` กับ floor.json | AF:154, :168, :522, :577, :859; TASKS:41, :141–144, :250, :290, :378–379 | T-07: เรียก resolver interface (freeze ใน AF §5.2: `resolve(device_id) -> host|None`, ไม่มี = `UNKNOWN` ไม่ใช่ `DOWN`) + พึ่ง T-89 หรือ stub; แก้ AF §5.19 ข้อ 5/§5.21 ให้ `fm_asset` ไม่มี `mac/ip/kind`; T-32 เทียบกับ `fm_device` · architect |
| A-84 | M | **กฎรวม incident ของ S27 ตกนอก scope เจ้าของ (แพตเทิร์นเดียวกับ A-73):** "moving ระงับ DOWN" และ "lost+DOWN = incident เดียว" มอบให้ analyzer (T-07) แต่ T-07 ไม่มี acceptance ข้อนี้ และ T-90 ที่ทดสอบข้อนี้ไม่มี `floormon/analyzer/**`/`engine/rules.py` ใน scope | AF:877, :948; TASKS:141–144, :380–381 | เพิ่ม acceptance ใน T-07 (หรือ task ย่อยของ analyzer หลัง T-89) + กำหนดว่า T-90 ส่งสัญญาณผ่าน event schema §5.4 (`device_lost`) เท่านั้น · architect |
| A-85 | M | **วงพึ่งพา T-90↔T-92 ระดับข้อมูล/acceptance:** `relocated_*` (เจ้าของ T-90) ต้องรู้ห้องใหม่จากแหล่ง 1–5 ซึ่งในระดับ 1 (ค่าพื้นฐานเดโม) มาจาก T-92 เท่านั้น (`declared`/`user_reported`); acceptance T-90 ทดสอบ `moving` ที่ T-92 เป็นผู้ตั้ง; แต่ T-92 พึ่ง T-90 | AF:868, :871, :892, :900; TASKS:380–381, :385 | freeze interface `LocationSource.current(device_id) -> {location_id?, source, confidence}` + ค่า `moving` อ่านจาก `fm_device.state`; T-90 ทดสอบด้วย stub ของ interface นี้ (ไม่พึ่ง T-92) แล้ว T-92 เป็นผู้ implement · architect |
| A-86 | M | **วงพึ่งพา T-42↔T-72:** T-42 spike ต้องทดสอบ redirect URI ของ TryCloudflare (ต้องมี tunnel ที่ T-72 สร้าง) แต่ T-72 พึ่ง T-78 → T-42 และ acceptance (2) ต้องล็อกอิน Google ได้แล้ว | TASKS:284, :343–344, :355 | แยก spike (ข) ของ T-42 ไปเป็นขั้นหนึ่งของ T-72 หรือให้ T-42 ใช้ tunnel ชั่วคราวด้วยมือ (ขออนุญาตผู้ใช้) แล้วระบุลำดับในกราฟ; พิจารณาว่า T-72 ต้องพึ่ง T-78 ทั้งงานหรือเฉพาะ acceptance (5) · architect |
| A-87 | M | **การจัด CORE/BONUS หลังรอบ 5b ไม่ถูกไล่ทั้งไฟล์ และแกนพึ่งโบนัส:** GAPS:26/:45 "ที่เหลือเป็น core" แต่ GAPS:42 "T-40 (โบนัส)", ตาราง GAPS:60–68 ยังติด "โบนัส" ให้ T-43..T-49, T-55..T-59, TASKS:259 T-36 "— โบนัส", TASKS:283 "T-35 ที่เหลือเป็นโบนัส"; และ T-46 (core ตามกติกา) พึ่ง T-32 (bonus) ขัด GAPS:27 | GAPS:26–27, :42, :45, :60–68; TASKS:259, :283, :290 | แก้ป้ายทั้ง GAPS §2b/TASKS ให้ตรงกติกาผู้ใช้; ตัด T-32 ออกจาก "พึ่งพา" ของ T-46 (ใช้ `fm_device` เป็นฐาน, ต่อ `fm_asset` ของ Device Audit แบบไม่บล็อก) หรือถามผู้ใช้ว่า T-46 อยู่กลุ่มใด · architect (+ผู้ใช้) |
| A-88 | M | **แหล่ง MAC ของ S27 (A-68) ไม่มีเจ้าของงาน:** ไม่มี task ที่รัน spike M-7 และไม่มี task สร้าง collector ARP ฝั่ง Windows + ชนิด event `arp_table` ใน allowlist `/ingest/events` (เจ้าของ endpoint คือ T-07 ซึ่ง acceptance ไม่มีชนิดนี้) — ทาง "หรือ collector" ใน T-90 จึงไม่มีใครทำ | AF:730, :881; MEASUREMENTS:13; TASKS:144, :380, :400 | เพิ่ม task spike M-7 (scope `docs/MEASUREMENTS.md` แถวตัวเอง, อ่านอย่างเดียว) ก่อน T-90; เพิ่ม task/ส่วนของ collector Windows (`collectors/arp_windows` + ชนิด event + test HMAC/allowlist) หรือเขียนชัดว่าทางเดียวคือ T-79 · architect |
| A-89 | M | **`probe-read` ยังไม่ถูกไล่ในเอกสารความปลอดภัยและสัญญาช่อง:** SECURITY SEC-3/§4 ไม่บันทึกข้อยกเว้น "ไม่ต้องมี `approval_id`"; AF:708 ไม่บอกว่าคำขอยังต้องเซ็น `mac`+`nonce`+`expires` จาก `fm-core`; ระดับ R ของการแก้ทะเบียนคำสั่งอ่าน/scan allowlist ไม่กำหนด; T-90 (แกนที่ poll) ไม่พึ่ง T-63; path ของ scan allowlist ไม่ตรงกัน | AF:705, :708; SECURITY:63, :111; TASKS:269, :380 | AF §5.25 ค: ระบุว่า probe-read ยังเซ็นและตรวจ nonce ทุกครั้ง, การแก้ทะเบียน/allowlist = R3; SECURITY §8b SEC-3 เพิ่มข้อยกเว้น; T-90 พึ่ง T-63 สำหรับแหล่งที่ต้องใช้ credential (ARP ในเครื่องไม่ต้อง — ระบุ); ทำ path ให้ตรงกัน · architect |
| A-90 | M | **"เฟสแรกอนุมัติผ่านเดสก์ท็อป (LAN)" ทำไม่ได้ตามเอกสารเอง:** AF:819 ระบุว่าไม่มี HTTPS → ล็อกอิน Google/cookie `Secure` ใช้ได้เฉพาะเครื่องเซิร์ฟเวอร์ (`localhost`); เดสก์ท็อปของ owner ใน LAN (คนละเครื่อง) จึงอนุมัติ R3 ไม่ได้หากไม่ผ่าน tunnel; ไม่มีช่อง HTTPS ใน LAN อื่นในเดโม (AF:815 ย้ายทาง ก/ข เป็นภายหลัง) | AF:694, :815, :819, :930; PLAN:278; TASKS:344 | ระบุให้ชัดว่า "เดสก์ท็อป" = คอนโซลเครื่องเซิร์ฟเวอร์ (`localhost`) หรือเดสก์ท็อป LAN ผ่าน URL ของ tunnel; ถ้าอย่างหลัง กติกา tunnel (step-up) ใช้ตั้งแต่เฟสแรก · architect (+ผู้ใช้ยืนยันความหมาย) |
| A-91 | L | **สถานะ "รอผู้ใช้ยืนยัน" ค้างทั้งที่ยืนยันแล้ว:** PLAN:276 ข้อ 9 "รอผู้ใช้ยืนยันกติกาอนุมัติจากโซน tunnel"; ป้าย T-68 (TASKS:333) ยังระบุ A-71, `netops`/provision, dev sandbox, T-67/T-69 เป็น "ยังต้องให้ผู้ใช้ยืนยัน" ขัด AF:694, :928, :930, :939 และ TASKS:408; T-72(10) "บทบาทอื่นเข้า tunnel ไม่ได้" vs AF:694/SECURITY:61 "บทบาทอื่น = pending" (ข้อหนึ่งห้ามเข้า อีกข้ออนุญาตเข้าแต่ค้างอนุมัติ) | PLAN:276; TASKS:333, :344, :408; AF:694; SECURITY:61 | แก้ถ้อยคำให้ตรงกัน; เลือกกติกาเดียวสำหรับบทบาทอื่น (เสนอ: เข้าไม่ได้ตาม PLAN:278 → AF:694/SECURITY:61 เขียนตาม) · architect + planner (PLAN) |
| A-92 | L | **ตารางสถานะ S27 ยังไม่ครบ transition:** ไม่มีขาออกของ `moving` เมื่อเครื่องกลับมา (→ `normal`/`relocated_*`?) และของ `found_unlocated` เมื่อ IT เลือกห้อง; `moving` หมดอายุ → `lost` ทันที (AF:894, TASKS:386, เจ้าของ T-92) ไม่ผ่านทริกเกอร์ `lost` "ping ล้ม N รอบ" (AF:869, เจ้าของ T-90); หัว T-90 ระบุ 6 สถานะ ไม่มี `zone_breach` ที่ T-90 เป็นเจ้าของ (TASKS:380 vs AF:874); `fm_device`/`fm_device_event`/`fm_device_location` ไม่อยู่ในรายการตาราง AF:749; ผู้แจ้งย้าย "it_admin (หรือผู้ที่ได้สิทธิ์)" (AF:894) vs "ผู้ไม่ใช่ it_admin แจ้งย้ายไม่ได้" (TASKS:386) | AF:749, :866–875, :894; TASKS:380, :386 | เพิ่มคอลัมน์ "ทริกเกอร์ออก" ในตาราง §5.32; กำหนดเจ้าของ `moving→lost`; ไล่หัว T-90; เติมรายการตาราง §5.26; เลือกผู้แจ้งย้ายชุดเดียว · architect |
| A-93 | L | **floor.json v1 ถ้อยคำไม่ตรงตัวอย่าง:** ตัวอย่างมี `room` (AF:163) และ §5.15 เพิ่ม `zone` optional (AF:411) แต่ AF:168/TASKS:57 ว่า `devices[]` "เก็บแค่ `device_id`+`pos`+`critical`+`probe.type`"; AF:168 ยังว่า "T-03 ต้องไม่ freeze … จนกว่าข้อนี้ถูกเขียนลงตัวอย่าง" ทั้งที่เขียนแล้ว (ประตูกำกวม) | AF:163, :168, :411; TASKS:57 | แก้รายการฟิลด์เป็น `id, room, pos, critical, probe.type, zone?` และเปลี่ยนประโยคประตูเป็น "ตัดสินแล้ว รอบ 5b" · architect |
| A-94 | L | **provision แผนกยังเขียนว่า "ระบบสร้าง":** AF:839 "ระบบสร้างโฟลเดอร์ `rag/<dept>/` + role + OS user (ผ่าน T-74)" ขัด AF:709/TASKS:363 (คนรันสคริปต์ ops); T-81 acceptance "ลบแผนกแล้ว ops script … ไม่ทิ้ง role/OS user ค้าง" ทดสอบพฤติกรรมของสคริปต์ T-74 ที่อยู่นอก scope ทดสอบของ T-81 | AF:709, :839; TASKS:346, :363–364 | แก้ AF:839; ย้าย test ล้าง role/OS user ไป T-74 (`tests/ops/users/**`) · architect |
| A-95 | L | **ถ้อยคำ/acceptance ตกหล่นเล็ก:** (1) T-72 หัวงาน "ตัด `/r/*`" และ acceptance (4) ไม่มี `/loc/*` (TASKS:343–344); (2) AF:819 ยังว่า "ต้องมีโดเมน/CA ภายใน — ยังไม่ทราบว่าบริษัทมีโดเมน" ขัด AF:815; (3) T-93 acceptance ไม่มี test uplink/trunk/group-room ที่ AF:916 บังคับ (TASKS:388); (4) T-92 acceptance ไม่มีการลดทอน IP ผู้สแกน `/loc/*` ตาม AF:886(3) (TASKS:386) และ retention ของ `fm_device_location` ทดสอบใน T-89 ที่มาก่อนตาราง (TASKS:379 vs :385); (5) T-89 ไม่มี acceptance ตรวจ/ตั้งค่า `ot` ตอนนำเข้า; (6) SECURITY:63 ยังเรียก T-32 ว่า "ตัดไว้ทีหลัง" (ตอนนี้เป็น BONUS) | ตามที่อ้าง | ไล่แก้ถ้อยคำ/acceptance · architect |

### Integration gate (เอกสาร → เริ่มอะไรได้)

- build/test/code style: ไม่มีโค้ด — N/A
- contract ระหว่างเอกสาร: **ยังไม่ผ่านทั้งหมด** — H ค้าง 1 (A-68 ปิดประตูเฉพาะ T-90/T-92 อย่างซื่อสัตย์); M: A-83..A-90
- interface ที่ freeze: `SessionVerifier`, `LaneRunner`, ช่อง worker ระดับ 2, §5.3 floor.json v1 (ตัดสินแล้ว, ค้างถ้อยคำ L A-93) ผ่าน; §5.2 ขาด resolver interface (A-83); §5.25 ค `probe-read` ขาดเงื่อนไขการเซ็น (A-89); §5.32 ขาด transition ออก (A-92)
- scope: ไม่พบไฟล์ซ้อนในงานขนาน batch เดียวกัน
- **ผล:**
  - **T-00 เปิด** — เขียน `docs/BASELINE.md` อย่างเดียว เมื่อผู้ใช้สั่ง
  - **T-65 เปิดฝั่งเอกสาร** — ยังต้องรอผู้ใช้สั่งและอนุญาตสร้าง container/volume
  - **Batch A เปิด (หลัง T-65):** T-01, T-02, T-04, T-05 (`claude_cli` คง BLOCKED ตามออกแบบ); **T-03 เปิด** — schema floor.json ตัดสินแล้ว (AF:163–168) ให้ worker ทำตามตัวอย่าง (มี `room`) ; แนะนำ architect แก้ A-93 ก่อนหรือขนาน
  - **S27:** T-89 เปิดได้หลัง T-01/T-02 (schema/registry); **T-90, T-92, T-91 ปิด** จนกว่า (1) spike M-7 วัดจริงและมีเจ้าของ (A-68/A-88), (2) A-83/A-84 (resolver + กฎรวม incident ใน T-07), (3) A-85 (วง T-90↔T-92), (4) A-89 (`probe-read`)
  - **S26 (BONUS):** การเลื่อน T-84/T-86 สอดคล้องทั้งเอกสาร; T-81..T-83/T-85/T-87/T-88 ไม่มีข้อปิดประตูนอกจาก A-94 (L) — เริ่มได้ตาม dependency เมื่อแกนเสร็จ
  - **T-72 ปิด** — A-71/A-72/A-73 ด้านเนื้อหาผ่าน แต่ (1) วง T-42↔T-72 (A-86), (2) dependency T-07/T-65/T-78 ยังไม่มี, (3) "อนุมัติผ่านเดสก์ท็อป LAN" ต้องตีความก่อน (A-90), (4) ต้องขออนุญาตก่อนติดตั้ง `cloudflared`; หมายเหตุ: acceptance (6) มีแนวโน้มล้มถ้าด่านอีเมล Cloudflare ใช้กับ quick tunnel ไม่ได้ — เอกสารกำหนดให้ถามผู้ใช้ ไม่ปิดงานเอง (TASKS:344)

### งานแก้ที่เสนอ (ให้ architect เพิ่มใน TASKS.md — ไม่ได้แก้ TASKS.md ตามคำสั่ง)

| FX | ปิดข้อ | สาเหตุราก | agent / scope |
|---|---|---|---|
| FX-41 | A-83, A-84 | การแก้ A-67/A-77 เปลี่ยนสัญญาที่ฝั่งผู้ผลิตข้อมูล (S27) แต่ไม่ไล่ไปที่ผู้บริโภค (collector/analyzer ของ T-07) และไม่ไล่ฟิลด์เดิมใน §5.19/§5.21 | architect · AF §5.2/§5.19/§5.21/§5.32; TASKS T-07/T-32/T-89/T-90 |
| FX-42 | A-85, A-86 | เพิ่ม dependency เพื่อปิดข้อเดิม (A-73, A-76) โดยไม่ตรวจวงย้อนกลับในกราฟ | architect · TASKS T-42/T-72/T-78/T-90/T-92 + กราฟ |
| FX-43 | A-87 | กติกา CORE/BONUS ใหม่ของผู้ใช้ถูกเขียนเป็นย่อหน้าเพิ่ม ไม่ไล่ป้ายเดิมทั้ง GAPS §2b/TASKS | architect (+ผู้ใช้สำหรับ T-46) · GAPS §2/§2b, TASKS T-35/T-36/T-40/T-46 |
| FX-44 | A-88, A-89 | ทางเลือก "หรือ collector"/`probe-read` ถูกเพิ่มเป็นข้อความ ไม่มี task เจ้าของ และไม่ขยายไปที่ SECURITY §8b | architect · AF §5.25 ค/ฎ, SECURITY SEC-3/§4, TASKS T-07/T-63/T-90 + task spike M-7 |
| FX-45 | A-90, A-91 | คำตัดสินของผู้ใช้ ("เฟสแรกผ่านเดสก์ท็อป") ถูกบันทึกโดยไม่เทียบกับข้อจำกัด HTTPS ของ AF:819 และไม่ไล่สถานะ "รอยืนยัน" เดิม | architect + planner · AF §5.25 ก/§5.30, PLAN §7 ข้อ 9, TASKS T-68/T-72, SECURITY:61 |
| FX-46 | A-92, A-93, A-94, A-95 | ถ้อยคำ/acceptance ไม่ถูกไล่ทั้งไฟล์หลังแก้รอบ 5b | architect · AF §5.3/§5.26/§5.30/§5.31/§5.32, TASKS T-72/T-81/T-89/T-90/T-92/T-93, SECURITY:63 |

**สถานะ T-68:** ไม่ปิด — คงเป็น WIP (ไม่ได้แก้สถานะใน TASKS.md ตามคำสั่ง); ปิดได้เมื่อ FX-41..FX-46 เสร็จ, spike M-7 มีผลวัดจริง และ auditor ตรวจซ้ำรอบ 7

---

## สถานะแก้รอบ 6b (architect, 2026-11-26) — ยังไม่ผ่านการตรวจซ้ำโดย auditor (รอรอบ 7)

> architect เพิ่มตารางนี้ตามคำสั่งผู้ใช้ (ไม่แก้ข้อความ auditor รอบ 6 ด้านบน). แก้ FX-41..FX-46 = A-83..A-95 + PARTIAL A-67/68/70/71/76/77/78/80. **การแก้เป็น "ข้อเสนอ ยังไม่ได้ทดสอบ" (ไม่มีโค้ด/เทสต์ให้รัน).** คำสั่งผู้ใช้ที่เคารพ (ไม่ถือเป็นข้อผิด): T-84/T-86 เลื่อนอนาคต, `netops` ไม่ freeze, provision โดยคน IT รัน sudo หลัง R3, กติกาอนุมัติจากโซน tunnel (owner/it_admin + step-up ≤5 นาที, อื่น pending) ยืนยันแล้ว, T-67/T-69 = CORE, bonus = S26 (ยกเว้นที่เลื่อน) + T-29..T-33. **ไม่ freeze interface ที่ขึ้นกับการตัดสินของมนุษย์ที่ยังไม่ยืนยัน** (บทเรียนจาก 5b): `DeviceResolver`/`LocationSource` freeze เพราะอิง A-67/A-77 ที่ตัดสินแล้ว ไม่ขึ้นกับคำตอบที่ค้าง; A-90 เป็นค่าเริ่มต้นไม่ freeze.

| finding | ผล | ที่แก้ (file refs) |
|---|---|---|
| A-67 (PARTIAL→) | fixed | AF §5.2 (`DeviceResolver.resolve` freeze: None=UNKNOWN), §5.3/§5.19/§5.21 (`fm_asset` ส่วนขยาย FK, ไม่ซ้ำ `mac/ip/kind`); TASKS T-07 (เรียก resolver + stub), T-32 (เทียบ `fm_device` ไม่ใช่ floor.json), T-46 (พึ่ง T-89 ไม่ใช่ T-32) — A-83 |
| A-68 (PARTIAL→) | partial / needs spike | AF §5.32 (เจ้าของ spike M-7 = T-79, collector `arp_table`); MEASUREMENTS M-7 (เจ้าของ T-79); TASKS T-79 (รัน M-7), T-90 (ปิดจน M-7 วัด) — A-88. **spike M-7 ต้องรันจริงก่อน T-90 (ผลวัด ไม่ใช่ doc)** |
| A-70 (PARTIAL→) | fixed | AF §5.25 ค (probe-read เซ็น mac/nonce, allowlist path, แก้=R3); SECURITY SEC-3 + §4 (ข้อยกเว้น `approval_id`); TASKS T-90 (พึ่ง T-63) — A-89 |
| A-71 (PARTIAL→) | fixed (กติกา) / needs user (A-90) | AF §5.25 ก/§5.30/§5.33 (เฉพาะ owner/it_admin เข้า tunnel + step-up; เฟสแรก=localhost), PLAN §7(9), TASKS T-68 label, T-72(10) — A-91. **A-90 เป็นค่าเริ่มต้นรอผู้ใช้ยืนยัน** |
| A-76 (PARTIAL→) | fixed | AF §5.32 (`LocationSource` freeze ตัดวง); TASKS T-90 (stub ไม่พึ่ง T-92), T-42/T-72 (ย้าย spike ตัดวง), กราฟ; GAPS §2b note + §2(42) — A-85/A-86/A-87 |
| A-77 (PARTIAL→) | fixed | AF §5.32 (ทริกเกอร์ออก/`moving`→`lost` เจ้าของ T-90/ผู้แจ้งย้าย=it_admin); TASKS T-07 (analyzer รวม incident ผ่าน event `device_lost`), T-90 (state list + zone_breach) — A-84/A-92 |
| A-78 (PARTIAL→) | fixed | TASKS T-93 acceptance (test uplink/trunk/group-room, AF §5.32 ข้อ 916) — A-95(3) |
| A-80 (PARTIAL→) | fixed (needs company) | TASKS T-89 (retention `fm_device_event` + ตรวจ `ot`), T-92 (retention `fm_device_location` + ลดทอน IP `/loc/*`) — A-95(4/5). **PDPA ต้องให้บริษัทยืนยัน** |
| A-83 (M) | fixed | AF §5.2/§5.3/§5.19/§5.21; TASKS T-07/T-32/T-46 (ดู A-67) |
| A-84 (M) | fixed | AF §6.1/§5.32 (เดิม) + TASKS T-07 acceptance (analyzer เป็นเจ้าของกฎรวม, รับผ่าน event schema §5.4) |
| A-85 (M) | fixed | AF §5.32 (`LocationSource.current` freeze + อ่าน `moving` จาก `fm_device.state`); TASKS T-90 (stub) + กราฟ |
| A-86 (M) | fixed | TASKS T-42 (ตัด spike ข), T-72 acceptance(2) (รับ spike TryCloudflare) + กราฟ |
| A-87 (M) | fixed | GAPS §2(42) T-40, §2b หมายเหตุ superseding; TASKS T-36(259)/T-42(283)/T-46(290) ป้าย core + ตัด T-32 จากพึ่งพา T-46 |
| A-88 (M) | partial / needs spike | AF §5.32; MEASUREMENTS M-7 (เจ้าของ T-79); TASKS T-79 (spike), T-07 (`arp_table` allowlist), T-90 (collector scope) — spike ยังไม่รัน |
| A-89 (M) | fixed | AF §5.25 ค; SECURITY SEC-3 + §4 (path `scan_allowlist.yaml`); TASKS T-90 (พึ่ง T-63) |
| A-90 (M) | **needs user (ค่าเริ่มต้นใส่แล้ว)** | AF §5.30 (เฟสแรก=คอนโซล localhost), §5.25 ก, §5.33 (แถว A-90 ⚠); PLAN §7(9); TASKS T-68 label. **option 1 เป็น default ติดป้าย "ค่าเริ่มต้นรอผู้ใช้ยืนยัน"** |
| A-91 (L) | fixed | PLAN §7(9) (tunnel ยืนยันแล้ว), TASKS T-68 label (ไล่ข้อค้าง), AF §5.25 ก + SECURITY §4 (เฉพาะ owner/it_admin เข้า tunnel — ตรง PLAN §7(11)) |
| A-92 (L) | fixed | AF §5.32 (คอลัมน์/ย่อหน้าทริกเกอร์ออก, `moving`→`lost` เจ้าของ T-90, ผู้แจ้งย้าย it_admin), §5.26 (เพิ่ม `fm_device`/`fm_device_event`/`fm_device_location`); TASKS T-90 (state list + zone_breach) |
| A-93 (L) | fixed | AF §5.3 (ฟิลด์ `id, room, pos, critical, probe.type, zone?` + ประตู "ตัดสินแล้ว"); TASKS T-03(57) |
| A-94 (L) | fixed | AF §5.31 (provision = สคริปต์ ops คนรัน, ไม่ใช่ "ระบบสร้าง"); TASKS T-81 (ย้าย test ล้าง role/OS user ไป T-74) |
| A-95 (L) | fixed | TASKS T-72 (header/acc `/loc/*`), T-93 (uplink/trunk), T-92 (ลดทอน IP + retention), T-89 (`ot`); SECURITY §4 (T-32 = BONUS, path allowlist) |

**คงเหลือให้ auditor/ผู้ใช้:** (1) **A-90 เฟสแรกอนุมัติที่คอนโซลเซิร์ฟเวอร์ (localhost) = ค่าเริ่มต้นที่ coordinator เสนอ + ผู้ใช้สั่ง "ส่งไปแก้" แต่ยังไม่ยืนยันความหมาย — ต้องให้ผู้ใช้ยืนยัน**; (2) spike M-7 ต้องรันจริงก่อน T-90 (A-68/A-88 — ผลวัด แก้ด้วย doc ไม่ได้); (3) PDPA (A-80) รอบริษัทยืนยัน. **T-68 คง [WIP].**

---

## Gate A — auditor integration check (2026-11-26, auditor อิสระ)

**ผล: Gate A ปิด (CLOSED)** — ผ่าน 3 ข้อ / ล้ม 3 ข้อ จาก 6 ข้อ (ข้อ 3 และ 5 ล้ม; ข้อ 2 ผ่านบนเครื่องนี้แต่ทำซ้ำในเครื่องใหม่ไม่ได้ จึงนับล้ม). เปิด fix task FX-47..FX-53 ใน `docs/TASKS.md` (ต่อท้ายหัวข้อ Gate A). รอบ 2 / Batch B ยังห้ามเริ่มจนกว่า FX ที่ blocking (FX-47, FX-48, FX-49, FX-50) ปิดและ Gate A ถูกตรวจซ้ำ.

เงื่อนไขการตรวจ: branch `feat/database-container-setup`, ไม่มี commit ใหม่, auditor ไม่แก้ source. Python 3.11.9 (`./.venv/Scripts/python.exe`), รันทีละไฟล์ด้วย `timeout 90` ตาม BASELINE (ไม่รัน `pytest tests` รวด, ไม่รัน `tests/test_tui.py`). **การเปลี่ยนสภาพระบบโดย auditor:** ตอนเริ่มตรวจ `cheng_pg` อยู่ในสถานะ `Exited (0)` (`docker ps -a`) จึงสั่ง `docker start cheng_pg` (container ของโปรเจกต์นี้เอง ไม่ได้สร้างใหม่, ไม่แตะ `xauusd_pg` ซึ่งยัง `Exited`) และปล่อยให้รันต่อหลังตรวจ (`Up (healthy) 127.0.0.1:5434->5432/tcp`).

| # | ข้อตรวจ | ผล |
|---|---|---|
| 1 | `tests/` เดิมผ่านเท่า BASELINE | **PASS** |
| 2 | เทสต์ใหม่ของ T-01..T-05 ผ่านทั้งหมด | **FAIL (บางส่วน)** — ผ่านทั้งหมดบนเครื่องนี้ แต่ `test_db_roles.py` พึ่ง `psycopg2` ที่ไม่อยู่ใน `requirements.txt` (G-A3) |
| 3 | `floors/office1.*` โหลดใน viewer ของ T-04 + validator สองฝั่งได้ผลตรงกัน | **FAIL** — office1 ผ่านทั้งสองฝั่ง แต่กฎสองฝั่งไม่ตรงกัน 3 กรณี, ทั้งสองฝั่ง crash กับ JSON รูปผิด, `err_badpath.cub` ไม่ถูกทดสอบและผ่านทั้งสองฝั่ง, หน้า viewer โหลด `floors/office1.*` ไม่ได้ (G-A1, G-A2, G-A4, G-A4b) |
| 4 | `Status`/`ProbeResult` ตรง AF §5.1–5.2 | **PASS** (ข้อสังเกตไม่บล็อก G-A7) |
| 5 | ไม่มี task แตะไฟล์นอก scope | **FAIL (ระดับต่ำ)** — ไฟล์นอก whitelist 3 กลุ่ม + 1 ไฟล์ไม่ทราบที่มา (G-A5) |
| 6 | ไม่มี secret | **PASS** สำหรับ repo / `docker inspect` / `docker logs`; ACL ของไฟล์รหัสผ่านแยกเป็น G-A6 (ข้ออ้าง 0600 ของ T-65 ไม่จริง) |

### ข้อ 1 — ชุดเทสต์เดิม เทียบ BASELINE → PASS
คำสั่ง: `for f in tests/test_*.py; do [ "$f" = tests/test_tui.py ] && continue; PYTHONIOENCODING=utf-8 timeout 90 ./.venv/Scripts/python.exe -m pytest "$f" -q -p no:cacheprovider; done`

ผลรวม 36 ไฟล์ = **293 passed / 3 failed / 2 skipped** — ตรงกับตาราง BASELINE ทุกไฟล์ (เช่น `test_auth 14 passed`, `test_hardcore 28 passed`, `test_langchain_adapter 1 skipped`, `test_pydantic_agent 1 skipped`). เทสต์ที่ล้มเป็นชุดเดียวกับ BASELINE:
```
FAILED tests/test_cli_commands.py::test_tui_handles_every_command_without_asking_model
FAILED tests/test_mcp_client.py::test_connect_list_and_call - AssertionError:...
FAILED tests/test_search_mcp_server.py::test_search_server_exposes_tools - As...
```
`tests/test_tui.py` ไม่ได้รัน (ค้างที่เทสต์ที่ 6 ตาม BASELINE). ไฟล์ที่ผู้ใช้แก้ค้างไว้ไม่ถูก task แตะ: mtime ของ `.env.example`, `ai/brain.py`, `cheng.py`, `cheng_tui.py`, `tests/test_brain_remote.py`, `tests/test_tui.py` เป็น 2026-06-15 ทั้งหมด ก่อน BASELINE (2026-11-26 16:37). `collectors/ping.py` และ `storage/db.py` ไม่อยู่ใน `git diff --name-only` (ไม่ถูกแก้ ตามข้อกำหนด T-01/T-02).

### ข้อ 2 — เทสต์ใหม่ → FAIL (บางส่วน)
| ไฟล์ | ผล (รันทีละไฟล์) |
|---|---|
| `tests/floormon/test_probes.py` | 40 passed |
| `tests/floormon/test_lab.py` | 31 passed |
| `tests/floormon/test_floor_validator.py` | 35 passed |
| `tests/floormon/test_store.py` | 17 passed (หลัง start `cheng_pg`; ตอน container หยุด = 17 skipped) |
| `tests/floormon/test_db_roles.py` | 12 passed (หลัง start `cheng_pg`; ตอน container หยุด = 12 skipped) |
| `tests/floormon/viewer/test_viewer_static.py` | 14 passed |
| `tests/providers/test_contract.py` | 31 passed |
| `node --test tests/floormon/viewer/test_parser.mjs` | `tests 23 / pass 23 / fail 0` |

รวม Python 180 passed + Node 23 passed บนเครื่องนี้.

**G-A3 (blocking):** `tests/floormon/test_db_roles.py:14` `import psycopg2` ระดับโมดูล แต่ `requirements.txt` ประกาศเพียง `psycopg[binary,pool]>=3.2` (psycopg3). ใน venv มี `psycopg2-binary 2.9.13` ที่ติดตั้งนอก requirements (`pip show`), ขณะที่ `docs/STORE_DESIGN.md:19` เขียนว่า "NOT used: psycopg2". เครื่องที่ติดตั้งจาก `requirements.txt` จะเจอ ImportError ตอน collect (ไม่ใช่ skip) จึงทำผลเทสต์ซ้ำไม่ได้. ข้อสังเกต: เทสต์ DB ทั้งสองไฟล์ skip เงียบเมื่อ container หยุด — รายงาน "passed" ของ T-02/T-65 จึงขึ้นกับว่า container รันอยู่หรือไม่ ทุก Gate ต้องบันทึกสถานะ container ตอนตรวจ.

### ข้อ 3 — office1 ใน viewer + ความตรงกันของ validator สองฝั่ง → FAIL
วิธีตรวจ: สคริปต์ชั่วคราวใน scratchpad (ไม่อยู่ใน repo). `js_check.mjs` import `parseCub` จาก `floormon/viewer/cub-parser.js` และ `buildFloorModel` จาก `floor-model.js` (ส่ง grid เฉพาะเมื่อ `.cub` ok เหมือน `validator.py:405`). `py_check.py` เรียก `floormon.floors.validator.validate_floor`.

**ส่วนที่ผ่าน** (ok และรายการ error ตรงกันทุกตัวอักษร):
```
floors/office1.cub + office1.floor.json  PY ok=true | JS ok=true  w=22 h=13 player=[10,6] rooms=7 devices=13
viewer/fixtures/office1.*                PY ok=true | JS ok=true  w=24 h=14 rooms=6 devices=14
err_badchar     PY/JS: ".cub map (3,1): invalid character '2'"
err_color       PY/JS: ".cub header 'F': component 0 value 300 exceeds 255"
err_dup         PY/JS: "line 2: duplicate header 'NO'"
err_missing_tex PY/JS: ".cub missing required header 'EA'"
err_no_player   PY/JS: ".cub map has no player start position (N/S/E/W)"
err_open        PY/JS: ".cub map (6,1): floor cell adjacent to map boundary (not enclosed)"
err_two_player  PY/JS: ".cub map has 2 player start positions; must be exactly 1"
good.cub, building/f1..f3  PY ok=true | JS ok=true
```

**G-A1 (blocking) — กฎสองฝั่งไม่ตรงกัน** (output ของ T-04 กำหนด "validator ฝั่ง JS (กฎเดียวกับ T-03)"). ทดสอบกับ `good.cub`:

| อินพุต floor.json | Python | JS | ต้นเหตุ |
|---|---|---|---|
| `pos: [1.5, 1]` | reject "pos must be [x, y] integers" | **ok** | `validator.py:324` ใช้ `isinstance(c, int)` แต่ `floor-model.js:66` ใช้ `typeof === "number"` |
| ไม่มีคีย์ `links` | **ok** | reject "'links' must be a list" | `validator.py:266-278` ใช้ `data.get("links", [])` แต่ `floor-model.js:35-37` ใช้ `Array.isArray(data.links)` |
| `pos: [true, 1]` | **ok** (bool เป็น subclass ของ int) | reject | `validator.py:324` |

**G-A2 (blocking) — ทั้งสองฝั่ง crash กับ JSON รูปผิด** (validator ต้องรับอินพุตที่ไม่น่าเชื่อถือ เช่น ร่างจาก LLM ของ T-03b; acceptance ของ T-04 ระบุ "ผังผิดรูปแจ้ง error ... ไม่ค้าง"):
```
floor.json = []        PY: AttributeError: 'list' object has no attribute 'get'     JS: ok=false (แจ้ง error ถูกต้อง)
floor.json = null      PY: AttributeError: 'NoneType' ...   JS: TypeError: Cannot read properties of null (reading 'version')
rooms: ["x"]           PY: AttributeError: 'str' object has no attribute 'get' (validator.py:283)
devices: [null]        PY: AttributeError   JS: TypeError (reading 'id')  (floor-model.js:52)
```
`viewer.js:126` เรียก `buildFloorModel` นอก try/catch → TypeError หลุดออกจาก `loadFloor` และหน้าไม่แสดงข้อความ error.

**G-A4 (blocking) — `err_badpath.cub` และช่องว่างของกฎ:** รายงาน T-03 บอกว่าใช้ `err_*.cub` ครบทุกไฟล์ ซึ่งไม่จริง. `tests/floormon/test_floor_validator.py:135-161` มี 7 เคส (open, no_player, two_player, dup, badchar, color, missing_tex) ไม่มี `err_badpath` (grep `err_badpath` ใน `tests/`, `floormon/`, `docs/` นอกตัว fixture = 0 hit). ทั้งสองฝั่งรับ `err_badpath.cub` (`NO ./assets/does_not_exist.xpm`) เป็น ok=true, และ AF §5.3 ไม่ได้กำหนดกฎ texture path (architect ต้องตัดสิน: ปฏิเสธ path ที่ไม่มีอยู่หรือหลุดออกนอก `floormon/floors/textures/`, หรือประกาศว่าไม่ใช้ texture path แล้วเขียนเทสต์ว่ารับไว้โดยตั้งใจ). เพิ่มเติม: room `rect: [100,100,200,200]` บนแผนที่ 16×9 ผ่านทั้งสองฝั่ง ทั้งที่ AF §5.3 (บรรทัด 172) ให้ปฏิเสธ "พิกัดนอกแผนที่" — validator ตรวจเฉพาะ `pos` ของอุปกรณ์.

**G-A4b (blocking, อยู่ใน FX-49) — หน้า viewer โหลด `floors/office1.*` ไม่ได้:** `floormon/viewer/viewer.js:239` ฮาร์ดโค้ด `loadFloor("fixtures/office1.cub", "fixtures/office1.floor.json")` และไม่มีทางเลือกผังจาก URL หรือตัวเลือกใด (grep `location|URLSearchParams` ใน `floormon/viewer/*.js` = 0). server ทดสอบที่ 127.0.0.1:8765 ใช้ `floormon/viewer/` เป็น root: `GET /fixtures/office1.cub` → 200, `GET /index.html` → 200 และไม่มีเส้นทางไป `floormon/floors/`. fixture ของ viewer ต่างจากผังจริง (`diff` บรรทัด 8–21: 24×14 vs 22×13, ห้อง 6 vs 7, อุปกรณ์ 14 vs 13). สรุปคือผังของ T-03 ผ่าน parser/model ของ T-04 ในระดับโมดูล แต่ผู้ใช้เปิดดูผังนี้ใน viewer จริงไม่ได้.

### ข้อ 4 — Status / ProbeResult เทียบ AF §5.1–5.2 → PASS
- `floormon/probes/base.py:22-28` `Status` = `OK|WARN|DOWN|UNKNOWN` (ตรวจด้วย introspection ได้ 4 สมาชิก). ลำดับความรุนแรงที่ `base.py:57-62` คือ OK=0 < UNKNOWN=1 < WARN=2 < DOWN=3 ตรงกับ AF §5.1 "DOWN > WARN > UNKNOWN > OK"; `Status.worst([WARN,UNKNOWN,OK])` → `WARN`.
- `base.py:65-79` `ProbeResult(ok: bool, detail: str, ts: datetime, latency_ms: Optional[int]=None)` ตรงกับ AF §5.2 `ProbeResult{ok, latency_ms?, detail, ts}`.
- `base.py:101` `Probe.check(device_id) -> ProbeResult` ตรงกับ AF §5.2 (target = device_id). `real.py:36-54` `RealProbe` รับ host ที่ resolve แล้ว และใช้ `ping_host` ไม่ใช่ `check_node` (`real.py:20`) ตาม A-67. `issubclass(SimProbe, Probe)` = True.
- **G-A7 (ไม่บล็อก):** (ก) output ของ T-01 ระบุ "`Probe` ABC" แต่โค้ดเป็น `Protocol` (`base.py:90-91`) — สัญญาเมธอดตรงกันและไม่ขัด AF แต่ไม่ตรงถ้อยคำ task. (ข) `ProbeResult.status()` (`base.py:81-87`) คืน `DOWN` จากการล้มครั้งเดียว ขณะที่ AF §5.1 กำหนดล้ม 2 ครั้งติดจึงเป็น `DOWN` — docstring บอกว่า debounce อยู่ที่ collector แต่ชื่อเมธอดชวนให้ผู้เรียกข้ามขั้น debounce. (ค) สัญญา Status ข้ามโมดูลไม่ถูกบังคับที่ชั้น store: `floormon/store/migrations/202411260002_t02_fm_schema.sql:18` เป็น `status text NOT NULL` ไม่มี CHECK และ `floormon/store/models.py:18` เป็น `status: str` → ค่าอย่าง `"BROKEN"` เขียนลงฐานได้.

### ข้อ 5 — ไฟล์นอก scope → FAIL (ระดับต่ำ)
เทียบ `git status --porcelain -uall` (8 modified + 80 untracked) กับ whitelist ของแต่ละ task:

| ไฟล์ | เจ้าของ (ตามเวลา/เนื้อหา) | อยู่ใน whitelist? |
|---|---|---|
| `ai/providers/**`, `tests/providers/**` | T-05 | ใช่ |
| `floormon/__init__.py`, `floormon/probes/**`, `floormon/lab/**`, `tests/floormon/test_probes.py`, `test_lab.py` | T-01 | ใช่ |
| `floormon/store/**` (ยกเว้น migration 0001), `tests/floormon/test_store.py` | T-02 | ใช่ |
| `floormon/store/migrations/202411260001_t65_roles_grants.sql`, `deploy/db/**`, `scripts/db/**`, `docs/DB_SETUP.md`, `tests/floormon/test_db_roles.py` | T-65 | ใช่ |
| `floormon/floors/**`, `tests/floormon/test_floor_validator.py` | T-03 | ใช่ |
| `floormon/viewer/**`, `tests/floormon/viewer/**` | T-04 | ใช่ |
| `docs/BASELINE.md` | T-00 | ใช่ |
| `requirements.txt` (+psycopg3), `.gitignore` (+`deploy/db/secrets/`, `backups/`) | T-02 / T-65 | ไม่อยู่ใน whitelist แต่ผู้ใช้อนุมัติ (ตามที่ผู้สั่งตรวจแจ้ง) — ยอมรับ |
| `docs/STORE_DESIGN.md` | T-02 | ไม่อยู่ใน scope แต่ input ของ T-02 สั่งให้บันทึกที่ไฟล์นี้ (`TASKS.md:48`) — ยอมรับ แต่ต้องเติม scope |
| **`tests/floormon/__init__.py`** (mtime 18:08:59) | ไม่มี task ใดเป็นเจ้าของ | **ไม่ใช่** |
| **`tests/floormon/fixtures/*.cub`** (9 ไฟล์) | T-03 | **ไม่อยู่ใน scope** (`TASKS.md:55`) แต่ acceptance สั่งให้ก๊อปไว้ใน `tests/` (`TASKS.md:60`) — scope กับ acceptance ขัดกันเอง |
| **`docs/MEASUREMENTS.md` แถว M-8** (RAM/pg_dump ของ `cheng_pg`, mtime 16:57) | T-65 | **ไม่ใช่** — task อื่นมี "docs/MEASUREMENTS.md (ต่อท้ายแถวของตัวเอง)" ใน scope แต่ T-65 ไม่มี (`TASKS.md:325`) |
| **`docs/prototypes/viewer3d.html`** (สร้าง 2026-11-26 18:07:48 ระหว่าง Batch A; บรรทัด 57 "ต้นแบบข้อมูลปลอม … ไม่ใช่โค้ดจริงของ T-04") | ไม่ทราบ — ไม่มี task ใดอ้างถึง (grep `viewer3d`/`prototypes` ใน docs = 0) | **ยังไม่ยืนยัน** ว่าเป็นงานของ worker หรือของ session หลัก (ต้นแบบตามกติกา "Design first") |
| `_probe_out.txt`, `.env.example`, `ai/brain.py`, `cheng.py`, `cheng_tui.py`, `tests/test_brain_remote.py`, `tests/test_tui.py` | ผู้ใช้ (ก่อน BASELINE, mtime 2026-06-15) | ไม่ใช่ผลงาน task |
| `docs/ARCHITECTURE_FLOORMON.md`, `AUDIT.md`, `GAPS.md`, `MAP.md`, `PLAN.md`, `SECURITY.md`, `TASKS.md` | architect/auditor (มีอยู่ก่อน BASELINE) | ไม่ใช่ผลงาน Batch A |

ไฟล์ ignored ที่เกิดใหม่มีเฉพาะ `deploy/db/secrets/` (T-65 ตามแผน); `data/`, `logs/` ไม่มีไฟล์ใหม่กว่า BASELINE (`find -newer docs/BASELINE.md` = ว่าง).

### ข้อ 6 — Secret → PASS (มีข้อบกพร่อง G-A6)
- สแกน path ของ task ทั้ง 88 รายการด้วย pattern คีย์ (`sk-…`, `sk-ant-`, `AKIA…`, `ghp_…`, `BEGIN … PRIVATE`, `xox[bp]-`, `AIza…`) และรหัสผ่าน literal/DSN: พบเฉพาะ canary ปลอม `tests/providers/test_contract.py:345` (`"sk-ant-super-secret-key-12345"` ใช้ทดสอบว่าคีย์ไม่หลุดลง log) กับ placeholder `floormon/store/pg_store.py:13` (`fm_control:pw@` ใน docstring) และ `tests/floormon/test_store.py:15` (`<pw>`) — ไม่ใช่ secret จริง.
- ค้นค่ารหัสผ่านจริงทั้ง 16 ไฟล์ใน `deploy/db/secrets/` แบบ fixed-string ทั่ว repo (ยกเว้น `.venv`, `.git`, โฟลเดอร์ secrets) → 0 hit; ใน `docker inspect cheng_pg` และ `docker logs cheng_pg` → 0 hit (ไม่ได้พิมพ์ค่าออกมา). env ของ container มีเพียง `POSTGRES_PASSWORD_FILE` (ไม่มี `POSTGRES_PASSWORD`). `deploy/db/docker-compose.yml:26` ปัก image ด้วย digest, `:33` `127.0.0.1:5434:5432`, `:40` `POSTGRES_PASSWORD_FILE`; `deploy/db/pg_hba.conf:12-16` ไม่มี `trust`. `.gitignore` กัน `deploy/db/secrets/` (`git status --ignored` แสดงเป็น `!!`).
- **G-A6 (ไม่บล็อก Gate A แต่ต้องแก้ก่อน T-74 หรือก่อนใช้นอกเครื่องพัฒนา):** `icacls deploy\db\secrets\pg_superuser_password` → `BUILTIN\Users:(I)(RX)`, `NT AUTHORITY\Authenticated Users:(I)(M)` — ทุกบัญชีในเครื่องอ่านและแก้ไฟล์รหัสผ่าน superuser ได้. `docs/DB_SETUP.md:80,164,267` อ้างว่าไฟล์เป็น 0600 ซึ่งไม่จริงบน NTFS; `scripts/db/generate_passwords.ps1:4` เขียนว่า "Windows NTFS cannot enforce 0600" (ไม่ถูก: ตัด inheritance ด้วย `icacls /inheritance:r /grant:r <user>:F` ได้) และ `chmod 0600` ใน `generate_passwords.sh:52` ไม่มีผลบน `/mnt/d` (DrvFs ไม่มี metadata) → acceptance ข้อ (3) ของ T-65 ไม่ผ่านตามที่อ้าง.

### Code style (ตาม `~/.claude/CLAUDE.md`, ไม่บล็อก)
ฟังก์ชันยาวเกิน ~40 บรรทัดที่อ่านรอบเดียวไม่จบ: `floormon/floors/validator.py:417` `validate_building` 166 บรรทัด, `:252` `_validate_floor_json` 113, `:129` `_validate_cub_map` 61, `:44` `_parse_cub` 54; `floormon/viewer/floor-model.js:24` `buildFloorModel` 118; `cub-parser.js:118` `_validateMapContent` 57; `minimap.js:23` `drawMinimap` 52; `raycaster.js:159` `_drawBillboards` 52. `_has_cycle` (`validator.py:226`) และ `_hasCycle` (`floor-model.js:144`) เป็น DFS แบบ recursive — สายลิงก์ที่ยาวเกินราว 1000 อุปกรณ์จะเกิด `RecursionError` ใน Python (ไม่ใช่ O(n²) แต่จำกัดขนาดอินพุตแบบเงียบ). ข้ออ้างเรื่องประสิทธิภาพ (`cub-parser.js:196`, `floor-model.js:20`) มี comment WHY แต่ไม่มี benchmark.

### ที่ยังไม่ได้ตรวจ
- `tests/test_tui.py` (ค้างตาม BASELINE) และ `eval/` (ต้องมี Ollama).
- การโหลด viewer ในเบราว์เซอร์จริงและ FPS (ไม่ได้เปิด Chrome; ตรวจผ่าน Node และ HTTP เท่านั้น).
- acceptance รายข้อของ T-01..T-05/T-65 ที่อยู่นอก 6 ข้อของ Gate A (เช่น snapshot frame ของ T-04, checksum migration ของ T-02, การทดสอบพอร์ตจากเครื่องอื่นใน LAN ของ T-65) — นอกขอบเขต Gate นี้.
- ที่มาของ `docs/prototypes/viewer3d.html`.

---

## Gate A — round 2 (2026-11-26, auditor อิสระ, ตรวจซ้ำหลัง FX-47..FX-50 รายงาน DONE)

**ผล: Gate A ยังปิด (CLOSED)** — ผ่าน 5 / ล้ม 1 จาก 6 ข้อ (ข้อ 3 ล้ม). เปิด fix task ใหม่ FX-54, FX-55, FX-56 (blocking) และ FX-57 (ไม่บล็อก) ใน `docs/TASKS.md` หัวข้อ "Fix tasks จาก Gate A รอบ 2"; หมายเหตุบน T-02 (acceptance checksum ยังไม่ถูกพิสูจน์). Batch B ห้ามเริ่มจนกว่า FX-54..FX-56 ปิดและตรวจรอบ 3.

เงื่อนไข: branch `feat/database-container-setup`, ไม่มี commit, auditor ไม่แก้ source/เทสต์. Python 3.11.9 `./.venv/Scripts/python.exe`, รันทีละไฟล์ด้วย `timeout 90`, ไม่รัน `tests/test_tui.py`. สถานะ container ตอนตรวจ (`docker ps -a`): `cheng_pg Up (healthy) 127.0.0.1:5434->5432/tcp`, `xauusd_pg Exited (0)` — ไม่ได้แตะทั้งคู่. static server 127.0.0.1:8765 (root = `floormon/`) ใช้ fetch อย่างเดียว ไม่ได้หยุด. สคริปต์ตรวจชั่วคราวอยู่ใน scratchpad ของ session (ไม่อยู่ใน repo).

| # | ข้อตรวจ | รอบ 1 | รอบ 2 |
|---|---|---|---|
| 1 | `tests/` เดิมเท่า BASELINE | PASS | **PASS** |
| 2 | เทสต์ใหม่ T-01..T-05 ผ่านทั้งหมด | FAIL | **PASS** (มีข้อสังเกต G-A10 — เทสต์ checksum ผ่านแต่ไม่พิสูจน์อะไร) |
| 3 | office1 ใน viewer + validator สองฝั่งผลตรงกัน | FAIL | **FAIL** — G-A8 (`1.0` ได้ ok ต่างกัน), G-A9 (ขอบเขตห้องยังไม่บังคับ) |
| 4 | `Status`/`ProbeResult` ตรง AF §5.1–5.2 | PASS | **PASS** |
| 5 | ไม่มีไฟล์นอก scope | FAIL (ต่ำ) | **PASS** (การเปลี่ยนหลังรอบ 1 อยู่ใน scope ทั้งหมด; FX-52 ยังเปิดสำหรับของรอบ 1) |
| 6 | ไม่มี secret | PASS | **PASS** (FX-51 ACL ยังเปิดตามที่ผู้ใช้ให้รอ) |

### ข้อ 1 — ชุดเทสต์เดิม → PASS
`for f in tests/test_*.py; do [ "$f" = tests/test_tui.py ] && continue; PYTHONIOENCODING=utf-8 timeout 90 ./.venv/Scripts/python.exe -m pytest "$f" -q -p no:cacheprovider </dev/null; done` → 36 ไฟล์ รวม **293 passed / 3 failed / 2 skipped / 0 error** = BASELINE (`docs/BASELINE.md:23`). ล้มชุดเดิม:
```
FAILED tests/test_cli_commands.py::test_tui_handles_every_command_without_asking_model
FAILED tests/test_mcp_client.py::test_connect_list_and_call - AssertionError:...
FAILED tests/test_search_mcp_server.py::test_search_server_exposes_tools - As...
```

### ข้อ 2 — เทสต์ใหม่ → PASS (0 skipped)
| ไฟล์ | รอบ 2 |
|---|---|
| `tests/floormon/test_probes.py` | 40 passed |
| `tests/floormon/test_lab.py` | 31 passed |
| `tests/floormon/test_floor_validator.py` | 51 passed (รอบ 1: 35; +12 conformance +4 FX-48) |
| `tests/floormon/test_store.py` | 17 passed, 0 skipped |
| `tests/floormon/test_db_roles.py` | 12 passed, 0 skipped |
| `tests/floormon/viewer/test_viewer_static.py` | 19 passed |
| `tests/providers/test_contract.py` | 31 passed |
| `node --test tests/floormon/viewer/test_parser.mjs` | `tests 36 / pass 36 / fail 0 / skipped 0` |

รวม Python 201 passed / 0 skipped + Node 36 passed.

- **FX-50 ยืนยัน:** `grep -rn psycopg2 tests/ floormon/ --include=*.py` = 0 บรรทัด. รันด้วย import hook ที่บล็อก `psycopg2` (จำลอง venv จาก `requirements.txt`; `psycopg2-binary 2.9.13` ยังอยู่ใน `.venv` รออนุญาตถอน): `test_store.py` 17 passed, `test_db_roles.py` 12 passed. **ยังไม่ได้ตรวจ** กรณี container หยุด = 12 skipped (ไม่หยุด `cheng_pg` ตามคำสั่ง). output ของ FX-50 "แก้ `docs/DB_SETUP.md` บรรทัด 34" ไม่ได้ทำ — `DB_SETUP.md:34` ยังเป็น `| Python venv (psycopg2-binary) | 2.9.13 |` → FX-57(3).
- **การแก้ `test_store.py` ของ session หลัก (ข้อสงสัยข้อ 5) → PASS, เปลี่ยนแค่ driver:** เทียบกับสำเนาก่อนแก้ใน file-history ของ Claude Code (`~/.claude/file-history/<session>/7db003237e22cfa7@v1`, 18:14:23) ด้วย `diff`:
```
57c57        docstring: "using psycopg2 (which is always installed)" -> "using psycopg (v3, the driver in requirements.txt)"
62,63c62,63  import psycopg2 / psycopg2.connect(  ->  import psycopg / psycopg.connect(
177c177      import psycopg2 -> import psycopg
191c191      psycopg2.connect( -> psycopg.connect(
193c193 + 195d194   conn.autocommit = True (บรรทัดแยก) -> autocommit=True ใน connect()
```
ไม่มี `assert`, SQL หรือ fixture อื่นเปลี่ยน; การย้าย `autocommit` เทียบเท่ากัน (psycopg3 รับเป็น kwarg).
- **G-A10 (ข้อสงสัยข้อ 3) — `test_migration_runner_detects_tampered_checksum` เป็น tautology → acceptance ของ T-02 ยังไม่พิสูจน์:** `tests/floormon/test_store.py:164-227` (ก) INSERT `bad_checksum` ลง `_fm_migration_log` (บรรทัด 199-203) (ข) SELECT ค่าเดิมกลับ (207-213) (ค) assert ว่า `stored != real_checksum` และ `stored == bad_checksum` (216-220) — พิสูจน์แค่ว่า PostgreSQL เก็บค่าที่ INSERT ได้; ไม่มีการเรียกตัวรัน migration ใด ๆ (ตัวรันจริงคือ `scripts/db/run_migration.sh:56-68`; ไม่มีเทสต์ใดเรียก) และ docstring อ้าง "enforces the checksum at the SQL level" ซึ่งไม่มี (ตารางไม่มี constraint/trigger เรื่อง checksum). เทสต์ต่อ `dbname=PG_DB` = `cheng` (บรรทัด 34, 192) ด้วย superuser — เขียนลงฐานจริง (มี cleanup ใน `finally`) ขัดกับ acceptance T-02 "test ใหม่ใช้ฐานชั่วคราว (`FM_TEST_DSN`)"; fixture `test_db` (125-127) ก็ `execute` ไฟล์ SQL ตรง ไม่ผ่านตัวรันและไม่บันทึก checksum. **ข้อบกพร่องเพิ่มในตัวรัน:** `run_migration.sh:72-73` `psql ... -f "$sql_file"` ไม่มี `-v ON_ERROR_STOP=1` — psql คืนรหัส 0 แม้คำสั่ง SQL ในไฟล์ล้ม (คืน 3 เฉพาะเมื่อตั้ง ON_ERROR_STOP) จึงไปถึง `:75-78` บันทึก checksum ว่า applied; ไม่มี `--single-transaction`; `:58`, `:78` ต่อ `${filename}` เข้า SQL เป็น string. (ตรวจจากการอ่านโค้ดและพฤติกรรมที่ระบุในเอกสาร psql — ไม่ได้รันตัวรันจริงเพราะเป็น bash/WSL และจะเขียนลงฐาน `cheng`.) → **FX-56 (blocking)**: Batch B (T-07 `fm_outbox` ฯลฯ) จะเพิ่ม migration ผ่านตัวรันนี้.

### ข้อ 3 — office1 ใน viewer + validator สองฝั่ง → FAIL
**ส่วนที่ผ่าน (FX-47/48/49 ทำงานตามที่ acceptance เขียน):**
- ชุด conformance `tests/floormon/conformance/*.json` 12 เคส (ครบทุกกรณีของ G-A1/G-A2 รอบ 1: `pos_float`, `pos_bool`, `no_links_key`, `top_level_array`, `top_level_null`, `rooms_string_item`, `devices_null_item` + `badpath`, `room_rect_outside`, `dup_device_id`, `link_cycle`, `good_basic`) — pytest `TestConformance` 12 passed และ Node `conformance: …` 12 pass; ไม่มี exception ทั้งสองฝั่ง. `viewer.js:157-165` ครอบ `buildFloorModel` ด้วย try/catch. `_validate_floor_json` 113→48 บรรทัด, `buildFloorModel` 118→~48.
- `err_badpath.cub`: Python ok=True + 4 warnings; JS ok=true (ตามการตัดสินผู้ใช้ "เตือน ไม่ปฏิเสธ").
- HTTP 127.0.0.1:8765: `/viewer/index.html?floor=office1` 200, `/floors/office1.cub` 200, `/floors/office1.floor.json` 200. `validate_floor('floormon/floors/office1.cub', …office1.floor.json)` → `True []`.

**G-A8 (blocking → FX-54) — ok ไม่ตรงกันสองฝั่งกับเลขจำนวนเต็มเขียนแบบทศนิยม** (ทดสอบกับ `tests/floormon/fixtures/good.cub` 16×9):
```
pos_1point0   {"pos":[1.0,1]}        PY ok=False "device 'd' pos must be [x, y] integers"       | JS ok=true errors=[]
rect_1point0  {"rect":[1.0,1,14,7]}  PY ok=False "room 'a' rect must be [x0,y0,x1,y1] integers" | JS ok=true errors=[]
links_null    {"links":null}         PY ok=False | JS ok=false  (ตรงกัน)
```
ต้นเหตุ: Python `json` ให้ `float` สำหรับ `1.0` (`validator.py:304,368` `isinstance(c, int)`) ส่วน JS `JSON.parse("1.0") === 1` และ `Number.isInteger(1)` (`floor-model.js:100,152`) — JS มองไม่เห็นรูปเขียน. การตัดสินผู้ใช้ "ห้ามทศนิยม" ไม่ได้ถูกนิยามระดับ JSON ใน AF §5.3 (`docs/ARCHITECTURE_FLOORMON.md` mtime 14:09 — ไม่ถูกแก้ตั้งแต่ก่อน FX-47/48 ทั้งที่ FX-47 สั่ง "บันทึกใน AF §5.3"). ชุด conformance ไม่มีเคสนี้. ร่าง `floor.json` จาก LLM (T-03b) เขียน `1.0` ได้จริง.

**G-A9 (blocking → FX-55) — ขอบเขตห้อง (ข้อสงสัยข้อ 1):**
```
rect_end_far_beyond  {"rect":[1,1,1000,1000]}  PY ok=True | JS ok=true
rect_end_eq_width    {"rect":[1,1,16,9]}       PY ok=True | JS ok=true
cells_outside        {"cells":[[500,500]]}     PY ok=True | JS ok=true
rect_all_wall        {"rect":[0,0,0,0]}        PY ok=True | JS ok=true
```
- สองฝั่ง **ตรงกัน** (จึงไม่ใช่ความต่าง Python/JS) แต่ขัด AF §5.3 (`ARCHITECTURE_FLOORMON.md:172` "ปฏิเสธ … พิกัดนอกแผนที่/ทับผนัง") และคำถามของ FX-48 ("rect/cells นอกแผนที่หรือทับผนังทั้งห้อง") ไม่เคยถูกตัดสิน — ไม่มีใน AF และไม่มีในบรรทัดการตัดสินผู้ใช้ (`TASKS.md` หัว Fix tasks Gate A).
- **ปลายรวมหรือไม่รวม:** AF §5.3 (`:163` `"rect": [x0,y0,x1,y1]`) ไม่ได้กำหนด. หลักฐานในโค้ดและข้อมูลชี้ว่า **ปลายรวม (inclusive)**: `floor-model.js:196-198` `_buildLookup` วน `y <= y1`, `x <= x1`; rect ของ `floors/office1.floor.json` ตรงกับช่องว่างของแผนที่แบบปลายรวมพอดี (เช่น `[1,1,6,3]` = คอลัมน์ 1–6 ว่าง, คอลัมน์ 7–8 เป็นผนัง `11` ในแถว 1–3).
- **เหตุผลของ worker ไม่จริง:** `validator.py:297-299` "office1.floor.json server room x1=22 on a 22-wide map" และ `floor-model.js:96` อ้าง "ARCHITECTURE §5.3 note on x1=width" — ไม่มี note นั้นใน AF; ตรวจทุกไฟล์ผังด้วยกติกาปลายรวม `x1 < W && y1 < H`: `floors/office1` 22×13 → ไม่มีห้องเกิน (x1 สูงสุด 20); `viewer/fixtures/office1` 24×14 → ไม่มีเกิน (`server-1` x1=22 < 24); `building/f1..f3` 10×8 → ไม่มีเกิน. การตรวจมุมปลายเต็มรูปแบบจึงไม่ทำให้ไฟล์ใดล้ม.
- **ชุด conformance ครอบคลุมหรือไม่:** ไม่ — มีเพียง `room_rect_outside.json` (มุมเริ่ม `[100,100]` อยู่นอก); ไม่มีเคสมุมปลายเกิน, ปลาย = ความกว้าง, `cells` นอกแผนที่, ห้องทับผนังทั้งห้อง. `cells` ไม่ถูกตรวจขอบทั้งสองฝั่ง (`validator.py:347-350` ตรวจเฉพาะ `rect`; `floor-model.js:87-89` เช่นกัน).
- ผลต่อ acceptance: FX-48 "มีเทสต์ห้องนอกแผนที่" — มีตามตัวอักษร (`test_floor_validator.py:549-562`) แต่ครอบแค่มุมเริ่ม; T-03 acceptance "ปฏิเสธพิกัดนอกแผนที่" ยังไม่ครบสำหรับห้อง.

**ข้อสงสัยข้อ 2 — warning ของ texture มีเฉพาะฝั่ง Python → ไม่ใช่ความขัดแย้งตามสัญญา (PASS, มีข้อสังเกต):** สัญญาของ FX-47 คือ "ok/error ตรงกัน" — ตัวอ่านเคสทั้งสองฝั่งตรวจเฉพาะ `expected.ok` และ `errors_contain` (`test_floor_validator.py:503-512`, `test_parser.mjs:303-317`); ไม่มีฟิลด์ warning ในเคส. การตัดสินผู้ใช้ทำให้ texture ที่หายเป็น warning (ไม่กระทบ ok) และ browser ตรวจการมีอยู่ของไฟล์ในเครื่องไม่ได้ ฝั่ง JS จึงไม่มีอะไรให้ตรวจ — `ok` ของ `badpath` ตรงกันสองฝั่ง. ข้อสังเกต: (ก) AF §5.3 ไม่ได้บันทึกว่า warning อยู่นอกสัญญา conformance — รวมไว้ใน FX-54/55 ให้ architect บันทึก; (ข) warning ไม่แยกแยะ: `good.cub` และ `floors/office1.cub` ก็ได้ 4 warning (`./textures/*.xpm` ไม่มีจริง — `floormon/floors/textures/` มีแค่ `README.txt`) ดังนั้น `test_err_badpath_has_warnings` (`test_floor_validator.py:535-547`) ผ่านได้แม้ไม่ได้ตรวจ path ของ badpath → FX-57(4).

**ข้อสงสัยข้อ 4 — allowlist ของ `?floor=` → PASS (ข้อสังเกตต่ำ):** `fetch` มีที่เดียว (`viewer.js:141` `fetch(cubUrl), fetch(jsonUrl)`); ผู้เรียก `loadFloor` มีสองจุด: `viewer.js:293` `loadFloor(entry.cub, entry.json)` (entry จาก `FLOOR_ALLOWLIST`, `:49-54` ค่าคงที่ `../floors/office1.*`) และ `:296` ค่าคงที่ fixture. ค่า `floorName` จาก query ใช้เป็น key ค้นหาและแสดงผ่าน `textContent` (`:288`) เท่านั้น — ไม่ถึง `fetch`. จำลองการค้นหาใน Node:
```
"office1" -> ../floors/office1.cub ; "../../etc/passwd" -> rejected ; "https://evil.example/x" -> rejected
"__proto__" / "constructor" / "toString" / "hasOwnProperty" -> entry truthy, cub=undefined
```
ชื่อที่สืบทอดจาก prototype ผ่านการตรวจ `if (!entry)` แล้ว `fetch(undefined)` → `GET /viewer/undefined` (server ตอบ 404) แสดง "ไม่พบ undefined (404)" แทน "Unknown floor" — URL เป็นค่าคงที่ "undefined" ไม่ใช่ข้อมูลจาก query จึงไม่ใช่ช่องโหว่ แต่ allowlist ไม่เข้มตามที่ comment อ้าง → FX-57(1). เทสต์ของ FX-49 (`test_parser.mjs:326-336`, `test_viewer_static.py:184-218`) เป็นการค้นข้อความในซอร์ส ไม่มีเทสต์พฤติกรรมที่โหลด `floormon/floors/office1.*` แล้วเทียบชื่อห้องตามที่ acceptance FX-49 "(มีเทสต์)" ระบุ → FX-57(2). (ยืนยันด้วย HTTP + โมดูลใน Node เท่านั้น ไม่ได้เปิดเบราว์เซอร์จริง.)

### ข้อ 4 — Status / ProbeResult → PASS
`floormon/probes/` ไม่ถูกแก้หลังรอบ 1 (ไม่อยู่ในรายการไฟล์ใหม่กว่า 19:00). `base.py:22-28` `Status` 4 ค่า, `ProbeResult(ok, detail, ts, latency_ms=None)`, `Probe.check(device_id) -> ProbeResult` คงเดิม. G-A7/FX-53 ยังเปิด (ไม่บล็อก).

### ข้อ 5 — scope → PASS
ไฟล์ที่ mtime ใหม่กว่า AUDIT รอบ 1 (20:35:37) นอก `.venv/.git/__pycache__/.pytest_cache`: `docs/DB_SETUP.md` 20:44 + `tests/floormon/test_db_roles.py` 20:46 (FX-50 scope), `tests/floormon/test_store.py` 20:53 (ผู้ใช้อนุมัติ, diff ด้านบน), `tests/floormon/conformance/*.json` 20:57-20:58 (FX-47), `tests/floormon/test_floor_validator.py` 20:58 (FX-47), `tests/floormon/viewer/test_viewer_static.py` 20:58 + `test_parser.mjs` 20:59 (FX-47/49), `floormon/floors/validator.py` 21:02 (FX-47), `floormon/viewer/floor-model.js` 21:02 (FX-47), `floormon/viewer/viewer.js` 21:03 (FX-49 scope `floormon/viewer/**`), `docs/TASKS.md` 21:04. ทุกไฟล์อยู่ใน whitelist ของ FX ที่เกี่ยวข้อง. `floormon/viewer/{raycaster,minimap,hud}.js`, `index.html`, `viewer.css`, `PERF.md` (20:02-20:05) เปลี่ยนก่อน AUDIT รอบ 1 และอยู่ใน scope T-04. ข้อสังเกต: งาน architect ของ FX-47/48 (แก้ AF §5.3) **ไม่ได้ทำ** — ไม่ใช่การแตะนอก scope แต่เป็นต้นเหตุของ G-A8/G-A9. FX-52 (ของรอบ 1) ยังเปิด.

### ข้อ 6 — secret → PASS
สแกนไฟล์ใน `floormon/ tests/ docs/` ที่ใหม่กว่า 20:35 ด้วย pattern (`sk-…`, `sk-ant-`, `AKIA…`, `ghp_…`, `BEGIN … PRIVATE`, `xox[bp]-`, `AIza…`, DSN มีรหัสผ่าน) → hit เดียวคือข้อความอธิบาย pattern ใน `docs/AUDIT.md:854` (ไม่ใช่ secret). ค้นค่ารหัสผ่านจริงจากทุกไฟล์ใน `deploy/db/secrets/` แบบ fixed-string ในไฟล์ชุดเดียวกัน → 0 hit (ไม่พิมพ์ค่า). `git status --ignored deploy/db/secrets` → `!!` (ถูก ignore). `test_store.py` อ่านรหัส superuser จากไฟล์ secrets และไม่พิมพ์. FX-51 (ACL) ยังเปิดตามที่ผู้ใช้ให้รอ.

### Code style (ไม่บล็อก)
หลัง FX-47: `validator.py` ยังมีฟังก์ชันเกิน ~40 บรรทัด — `validate_building` 174 (`:574`), `_validate_cub_map` 61 (`:132`), `_parse_cub` 54 (`:47`), `validate_floor` 53 (`:515`), `_validate_floor_json` 48 (`:461`); `floor-model.js` `buildFloorModel` ~48 (`:24`). `_has_cycle`/`_hasCycle` เปลี่ยนเป็น iterative DFS แล้ว (แก้ข้อสังเกต RecursionError รอบ 1). comment ใน `validator.py:297-299` และ `floor-model.js:96` อ้างข้อเท็จจริงที่ไม่จริง (ดู G-A9) — comment WHY ที่ผิดแย่กว่าไม่มี.

### สรุปสถานะ FX รอบ 1
| FX | acceptance ตามที่เขียน | หมายเหตุ |
|---|---|---|
| FX-47 | ผ่าน (ทุกเคสรอบ 1 อยู่ใน conformance และตรงกัน, ไม่มี exception) | ไม่ได้บันทึกการตัดสินใน AF §5.3 → เกิด G-A8 (FX-54) |
| FX-48 | ผ่านบางส่วน — มีเทสต์ badpath และ room-outside | ไม่มีการตัดสิน rect/cells/ทับผนังใน AF; ตรวจแค่มุมเริ่ม → FX-55; เทสต์ warning ไม่แยกแยะ → FX-57(4) |
| FX-49 | ผ่านในพฤติกรรม (HTTP 200 + allowlist) | "(มีเทสต์)" เป็นเทสต์ค้นข้อความ; prototype key → FX-57(1,2) |
| FX-50 | ผ่าน (psycopg3 ทั้งหมด, 29 passed เมื่อบล็อก psycopg2) | `DB_SETUP.md:34` ยังอ้าง psycopg2 → FX-57(3); กรณี container หยุดไม่ได้ตรวจ |

### ที่ยังไม่ได้ตรวจ (รอบ 2)
- `test_db_roles.py`/`test_store.py` เมื่อ `cheng_pg` หยุด (= skipped ไม่ใช่ error) — ไม่ได้หยุด container.
- การรัน `scripts/db/run_migration.sh` จริง (bash/WSL; จะเขียนลงฐาน `cheng`) — ข้อบกพร่อง ON_ERROR_STOP มาจากการอ่านโค้ด.
- การโหลด viewer ในเบราว์เซอร์จริง/FPS; `tests/test_tui.py`; `eval/`.
- ถอน `psycopg2-binary` ออกจาก `.venv` (รอผู้ใช้อนุญาต).

## Gate A — round 3 (2026-11-27, auditor อิสระ, ตรวจซ้ำหลัง FX-54, FX-55, FX-56 และการสร้าง T-04 ใหม่ (2D SVG) รายงาน DONE)

**ผล: Gate A ยังปิด (CLOSED)** — ผ่าน 4 / ล้ม 2 จาก 6 ข้อ (ข้อ 3 ล้ม = blocking; ข้อ 5 ล้มระดับต่ำ = บัญชี scope ไม่บล็อก). เปิด fix task FX-58, FX-59 (blocking) และ FX-60, FX-61 (ไม่บล็อก) ใน `docs/TASKS.md` หัวข้อ "Fix tasks จาก Gate A รอบ 3". Batch B ห้ามเริ่มจนกว่า FX-58, FX-59 ปิดและตรวจรอบ 4.

เงื่อนไข: branch `feat/database-container-setup`, ไม่มี commit, auditor ไม่แก้ source/เทสต์. Python 3.11.9 `./.venv/Scripts/python.exe`, รันทีละไฟล์ด้วย `timeout 90`, ไม่รัน `tests/test_tui.py`. `docker ps -a` ตอนเริ่ม: `cheng_pg Up 9 hours (healthy) 127.0.0.1:5434->5432/tcp`, `xauusd_pg Up 9 hours (healthy)` — ไม่ได้แตะทั้งคู่. ไม่ได้เปิด server ค้าง. สคริปต์/ภาพตรวจอยู่ใน scratchpad ของ session (ไม่อยู่ใน repo). **การเขียนฐานโดย auditor:** สร้างฐานชั่วคราว `fm_audit_<hex>` 1 ฐานเพื่อทดสอบ rollback ของตัวรัน migration แล้ว `DROP` ทันที (ไม่แตะตารางในฐาน `cheng`).

| # | ข้อตรวจ | รอบ 2 | รอบ 3 |
|---|---|---|---|
| 1 | `tests/` เดิมเท่า BASELINE | PASS | **PASS** |
| 2 | เทสต์ใหม่ T-01..T-05 + FX ผ่านทั้งหมด (0 skipped) | PASS | **PASS** |
| 3 | office1 ใน viewer + validator สองฝั่งผลตรงกัน | FAIL | **FAIL** — office1 โหลดได้และผ่านทั้งสองฝั่ง แต่: G-A12 (viewer ไม่ใช้กฎรูปเขียนจำนวนเต็ม → `1.0` ผ่านในหน้าจริง), G-A13 (ตัวสแกนรูปเขียนครอบฟิลด์ไม่ตรง Python), G-A14/G-A15 (ผลต่างกัน 21 จาก 49 เคสทดลอง รวม Python crash 4 เคส) |
| 4 | `Status`/`ProbeResult` ตรง AF §5.1–5.2 | PASS | **PASS** |
| 5 | ไม่มีไฟล์นอก scope | PASS | **FAIL (ต่ำ, ไม่บล็อก)** — G-A17: งาน T-04 ใหม่แก้ไฟล์ของ T-03/architect โดยไม่มี task ที่ให้ scope (ผู้ใช้สั่งเนื้องาน 2026-11-27 แต่ไม่ได้ลงบัญชี) |
| 6 | ไม่มี secret | PASS | **PASS** |

### ข้อ 1 — ชุดเทสต์เดิม → PASS
`for f in tests/test_*.py; do [ "$f" = tests/test_tui.py ] && continue; PYTHONIOENCODING=utf-8 timeout 90 ./.venv/Scripts/python.exe -m pytest "$f" -q -p no:cacheprovider </dev/null; done` → รวม **293 passed / 3 failed / 2 skipped / 0 error** = BASELINE (`docs/BASELINE.md:23`). ล้ม/ข้ามเฉพาะชุดเดิม:
```
tests/test_cli_commands.py :: 1 failed, 27 passed
tests/test_mcp_client.py :: 1 failed, 1 passed
tests/test_search_mcp_server.py :: 1 failed
tests/test_langchain_adapter.py :: 1 skipped ; tests/test_pydantic_agent.py :: 1 skipped
```

### ข้อ 2 — เทสต์ใหม่ → PASS (0 skipped)
| ไฟล์ | รอบ 2 | รอบ 3 |
|---|---|---|
| `tests/floormon/test_probes.py` | 40 | **40 passed** |
| `tests/floormon/test_lab.py` | 31 | **31 passed** |
| `tests/floormon/test_floor_validator.py` | 51 | **66 passed** (+15 conformance: FX-55 ×3, FX-54 ×4, T-04 ×8) |
| `tests/floormon/test_store.py` | 17 | **19 passed, 0 skipped** (+3 runner FX-56, −1 เทสต์ tautology เดิม) |
| `tests/floormon/test_db_roles.py` | 12 | **12 passed, 0 skipped** |
| `tests/floormon/viewer/test_viewer_static.py` | 19 | **20 passed** (+`test_error_banner_hidden_override`) |
| `tests/providers/test_contract.py` | 31 | **31 passed** |
| `node --test tests/floormon/viewer/test_parser.mjs` | 36 | **tests 47 / pass 47 / fail 0 / skipped 0** (−4 เทสต์ raycaster ที่ลบตามการตัด 3D, +conformance) |

รวม Python **219 passed / 0 skipped** + Node **47 passed**. (worker รายงาน "Python 188/188" = 5 ไฟล์ไม่รวม store/db_roles: 66+31+40+31+20 = 188 — ตรง.)

**FX-56 ยืนยันเชิงพฤติกรรม → PASS:** `floormon/store/migration_runner.py:110-166` อ่าน checksum ด้วย query มีพารามิเตอร์, ปฏิเสธ checksum เปลี่ยน (`MigrationTamperedError` `:126-132`), ทำ SQL + INSERT log ใน transaction เดียว (`:145-155`); `scripts/db/run_migration.sh:51-58` เหลือแค่ `exec python -m floormon.store.migration_runner` (ไม่มี psql/ไม่ต่อ string เข้า SQL). เทสต์ (ก)(ข)(ค) `tests/floormon/test_store.py:200-280` บนฐาน `fm_test_<uuid>` จาก `template0` (fixture `empty_db` `:168-197`). เทสต์ tautology เดิมถูกลบ. **ตรวจเพิ่มเอง** (acceptance (ค) "ไม่มีผลค้าง" — ไฟล์เสียในเทสต์มีคำสั่งเดียว จึงไม่พิสูจน์ rollback บางส่วน): ไฟล์ `CREATE TABLE partial_probe…; INSERT…; SELECT * FROM no_such_table_xyz;` บนฐานชั่วคราว →
```
MigrationSQLError raised
partial_probe exists: None
log rows: 0
temp db dropped
```
= rollback ทั้งไฟล์จริง. ข้อสังเกต (ไม่บล็อก → FX-61): `test_db_roles.py:24,44,64,77,149-278` ยัง INSERT/UPDATE/DELETE ตาราง `fm_t65_test_*` ในฐาน `cheng` — ขัดถ้อยคำ acceptance FX-56 "ไม่มีเทสต์ใดเขียนลงฐาน `cheng`" ถ้าอ่านทั้งชุด (เทสต์ของ T-65 นอก scope FX-56); เทสต์ (ค) ควรมีไฟล์หลายคำสั่งแบบที่ auditor ใช้.

### ข้อ 3 — office1 ใน viewer + validator สองฝั่ง → FAIL

**ส่วนที่ผ่าน:**
- ไฟล์จริงทั้ง 5 ชุดผ่านทั้งสองฝั่ง (Python `validate_floor`; JS `parseCub` + `buildFloorModel` พร้อมข้อความดิบ):
```
PY floormon/floors/office1.cub True 0 warn 4          | JS true 0 rooms 14 devices 12
PY floormon/viewer/fixtures/office1.cub True 0 warn 4 | JS true 0 rooms 14 devices 12
PY building f1/f2/f3 True 0 warn 4                    | JS f1 true (2 rooms/3 dev), f2 true (1/3), f3 true (1/3)
PY validate_building(building.json) True []
```
`cmp floormon/floors/office1.* floormon/viewer/fixtures/office1.*` → เหมือนกันทุก byte. ห้อง 14 ห้องไม่ทับกัน (ตรวจทุกคู่). ชุด conformance 27 เคสผ่านทั้งสองฝั่ง.
- **FX-55 → PASS:** `validator.py:287-336` และ `floor-model.js:225-266` บังคับ `0 ≤ x0 ≤ x1 < W`, `0 ≤ y0 ≤ y1 < H` + ต้องมีเซลล์เดินได้; `cells` ตรวจขอบทั้งสองฝั่ง; comment "x1=22" ถูกลบ; AF §5.3 `ARCHITECTURE_FLOORMON.md:172` บันทึกปลายรวม. เคสรอบ 2 ทั้ง 4 + rect กลับด้าน/ติดลบ/มุมสุดท้ายที่ถูกต้อง `[0,0,15,8]` ให้ผลตรงกัน (ตาราง G-A15 ด้านล่างไม่มีเคสเหล่านี้เพราะตรงกัน). conformance มี `rect_end_outside_map` (`[1,1,16,9]` = ปลาย = W และ = H), `cells_outside_map`, `room_no_walkable_cell`.
- **viewer โหลด `?floor=office1` ได้จริง** (headless Chrome `--allow-file-access-from-files`, 1440×1000 และ 1440×1500, light/dark): ครบ 14 ห้อง ป้ายภาษาอังกฤษตรง `name_en`, ประตูเหลือง 14 จุด, อุปกรณ์ 12 ตัวพร้อม icon, ตาราง "อุปกรณ์ทั้งหมด" 12 แถว, KPI ปกติ 12. **การแก้ของ session หลัก:** (ก) `viewer.css:258-259` `.error-banner[hidden] { display: none; }` — ไม่มีชั้นมืดทับแผนที่แล้ว และ `?floor=zzz` ยังแสดงแถบ "Unknown floor: zzz" ได้ (การแก้ไม่ทำให้ error ซ่อน) → PASS; (ข) `_fitViewBox` (`viewer.js:539-551`) ใช้มุมต่ำสุดจริงของห้อง — "Terrace 2" (`rect [2,0,11,1]`) แสดงเต็มขอบบน ไม่ถูกตัด → PASS; (ค) `.icon-legend` ย้ายไปขวาบน (`viewer.css:186-187`) → ขัดเอกสาร ดูข้อสังเกต T-04 ด้านล่าง. ทดสอบสถานะผ่านหน้าทดลองใน scratchpad (สำเนา `index.html` + `<base>` ชี้ `floormon/viewer/` + เรียก `setStatuses({srv:down, sw-core:down, pc-acc2:lost, lobby:warn, pc-acc1:warn})`): ห้อง down ย้อมม่วงแดง, ห้อง warn ย้อมน้ำตาล, อุปกรณ์ lost เป็นวงประ + "?", ใส่ class `blink` (`viewer.js:337,467`), ตารางแจ้งเตือน 5 แถว.

**G-A12 (blocking → FX-58) — กฎ "จำนวนเต็มตามรูปเขียน" (FX-54) ไม่ทำงานในหน้า viewer จริง:** `viewer.js:166-167` `cubText = await cubResp.text(); floorData = await jsonResp.json();` และ `:181` `buildFloorModel(floorData, cubResult.grid, jsonUrl)` — ไม่ส่งข้อความดิบ; `floor-model.js:98` `rawJson = null` เป็นค่าตั้งต้น และ `:143` `if (rawJson)` ข้ามการตรวจทั้งหมด. ผู้เรียกที่ส่งข้อความดิบมีที่เดียวคือตัวอ่าน conformance (`test_parser.mjs:225-231`) และส่งเฉพาะเคสที่มี `floor_json_raw`. ผลทดลอง (ข้อความ `floor.json` เดียวกัน; "JSraw" = ส่งข้อความดิบ, "JSviewer" = ทางเดียวกับ `loadFloor`):
```
pos_1point0         {"pos":[1.0,1]}          PY=ERR JSraw=ERR JSviewer=ok
rect_1point0        {"rect":[1.0,1,14,7]}    PY=ERR JSraw=ERR JSviewer=ok
cells_1point0       {"cells":[[1.0,1]]}      PY=ERR JSraw=ERR JSviewer=ok
pos_pretty_1point0  "pos" :\n [ 1.0 ,\n 1 ]   PY=ERR JSraw=ERR JSviewer=ok
```
**ต้นเหตุ:** FX-54 ทำกฎเป็นพารามิเตอร์เสริมที่ไม่บังคับ แล้วต่อสายเฉพาะในตัวอ่านเทสต์ — เทสต์ conformance เรียกฟังก์ชันด้วยวิธีที่ production ไม่ได้เรียก จึงผ่านทั้งที่หน้าจริงไม่ทำตาม; ไม่มีเทสต์ใดผ่านเส้นทาง `loadFloor`. ขัดการตัดสินผู้ใช้ 2026-11-27 (`TASKS.md:126` "ฝั่ง JS ต้องตรวจจากข้อความ JSON ดิบ") และ AF §5.3 `:173` "Both sides reject the written form".

**G-A13 (blocking → FX-58) — ตัวสแกนรูปเขียนครอบฟิลด์ไม่ตรงกับ Python:** `floor-model.js:62-81` ใช้ regex `"(pos|rect|cells)"\s*:` ค้นทั้งเอกสาร ไม่ผูกกับตำแหน่งใน schema และไม่รวม `doors`:
```
door_1point0               "doors":[[1.0,1,"h"]]                  PY=ERR JSraw=ok   (validator.py:576 ปฏิเสธ float)
probe_extra_rect_float     "probe":{"type":"ping","rect":[1.5]}   PY=ok  JSraw=ERR  (คีย์ "rect" ในออบเจ็กต์อื่น)
room_extra_meta_pos_float  ห้องมี "meta":{"pos":[0.5,0.5]}         PY=ok  JSraw=ERR
name_with_escaped_pos      ชื่อห้องมี \"pos\": [1.5]                 PY=ok  JSraw=ok   (ตรงกัน — escape ถูกข้ามถูกต้อง)
```
**ต้นเหตุ:** AF §5.3 กำหนดกฎรูปเขียนให้ "pos, rect, cells" (`:173`) แต่ `doors[]` ที่เพิ่มทีหลัง (`:175`) เขียนแค่ "integer coords" ไม่บอกว่ากฎรูปเขียนใช้ด้วยหรือไม่ — Python ได้กฎจาก `isinstance(int)` โดยอัตโนมัติ แต่ JS ต้องเพิ่มคีย์เองและไม่ได้เพิ่ม; การสแกนข้อความด้วย regex ตามชื่อคีย์ (แทนการรู้ path) ทำให้ต่างจาก Python ที่ตรวจตาม path.

**G-A14 (blocking → FX-59) — ฟิลด์เสริมใหม่ของ T-04 (`name_en`, `kind`, `doors`) ให้ผลต่างกัน และทำให้ Python crash:**
```
name_en_null       "name_en":null           PY=ok  JS=ERR  (validator.py:418 `is not None` vs floor-model.js:198 `!== undefined`)
kind_null          "kind":null              PY=ok  JS=ERR
doors_null         "doors":null             PY=ok  JS=ERR  (validator.py:666 vs floor-model.js:130)
name_en_astral_31  😀×31 (31 code points)   PY=ok  JS=ERR  "exceeds 60 characters (62)" — JS นับ UTF-16 code unit
kind_list          "kind":["room"]          PY=EXC TypeError: unhashable type: 'list' (validator.py:432 `kind not in _ROOM_KINDS`) | JS=ERR
```
เคสที่ตรงกัน: `name_en` = ตัวเลข / 60 / 61 ตัว; `kind` = "Room"; `doors` = `{}` / ไอเท็มเป็นออบเจ็กต์ / ยาว 2 / นอกแผนที่ / `h` ที่ y=0 / ผนังทั้งสองด้าน / ทิศ "x".

**G-A15 (blocking → FX-59) — ชนิด/ค่าว่างของฟิลด์เดิมยังต่างกัน และ Python crash กับค่าที่ hash ไม่ได้** (หลุดจากรอบ 2 เพราะไม่อยู่ในรายการเคส; ขัด acceptance FX-47 "ไม่มีอินพุต JSON ใดทำให้เกิด exception"):
```
missing_rooms_key    ไม่มี "rooms"             PY=ok  JS=ERR "'rooms' must be a list" (validator.py:635 .get("rooms", []) vs floor-model.js:120)
missing_devices_key  ไม่มี "devices"           PY=ok  JS=ERR
rect_null            "rect":null               PY=ok  JS=ERR
pos_null             "pos":null                PY=ok  JS=ERR  (validator.py:448 `if pos is None: return` vs floor-model.js:330 `=== undefined`)
cells_bool_entry     "cells":[[true,1],[1,1]]  PY=ERR JS=ok   (floor-model.js:274-275 ข้ามไอเท็มผิดรูปเงียบ ๆ "structural check elsewhere" — ไม่มีที่อื่นตรวจ)
cells_string_entry   [["x",1],[1,1]]           PY=ERR JS=ok
cells_short_entry    [[1],[1,1]]               PY=ERR JS=ok
room_id_emptyobj     "id":{}                   PY=ERR (falsy) | JS=ok (truthy)
room_id_list         "id":["a"]                PY=EXC TypeError: unhashable type: 'list' (validator.py:401) | JS=ok
device_room_list     "room":["a"]              PY=EXC TypeError (validator.py:487) | JS=ERR
link_from_list       "from":["d"]              PY=EXC TypeError (validator.py:524) | JS=ERR
```
สรุปชุดทดลอง 49 เคส (บน `tests/floormon/fixtures/good.cub` 16×9): ตรงกันทุกทาง 28 เคส, ต่างกัน 21 เคส (รวม Python exception 4 เคส). สคริปต์ `cases.py` / `run_py.py` / `run_js.mjs` อยู่ใน scratchpad ของ session (ไม่อยู่ใน repo) — FX-59 ต้องย้ายเคสเหล่านี้เข้า `tests/floormon/conformance/`.
**ต้นเหตุ G-A14/G-A15:** AF §5.3 ไม่มีตารางชนิดต่อฟิลด์ (ไม่มีคีย์ vs `null` vs ผิดชนิด; `id`/`room`/`from`/`to` ต้องเป็น string ไม่ว่าง; หน่วยนับความยาว `name_en`) — แต่ละฝั่งจึงใช้ความหมายของภาษาตัวเอง (Python `is not None`/truthiness/ต้อง hash ได้; JS `!== undefined`/truthiness/`.length` เป็น UTF-16); ชุด conformance มีแค่เคสที่มีคนนึกออก ไม่มีเทสต์ที่สร้างอินพุตผิดรูปแล้วเทียบสองฝั่งอัตโนมัติ; เคสลบใหม่ของ T-04 5 เคส (`door_bad_coords`, `door_bad_dir`, `door_no_walkable`, `kind_invalid`, `name_en_too_long`) ไม่มี `errors_contain` จึงผ่านได้แม้ error มาจากสาเหตุอื่น.

**ข้อสังเกตต่อ T-04 เทียบเกณฑ์ `docs/prototypes/viewer-blueprint.html` (ไม่บล็อก Gate A → FX-60)** — เทียบภาพ headless 1440×1000/1500 ของ viewer กับ prototype:
- กล่อง "Device icons" อยู่ **มุมขวาบน** (`viewer.css:186-187` `right: 12px; top: 12px;` — session หลักย้าย) แต่การตัดสินผู้ใช้ที่บันทึกไว้ (`TASKS.md:126` "กล่อง legend 'Device icons' มุมซ้ายบน — ผู้ใช้ยืนยัน 'ตรงใจแล้ว'") และ AF §6.3 (`ARCHITECTURE_FLOORMON.md:976` "icon legend box top-left of map") ยังระบุซ้ายบน; ที่ 1440×1500 กล่องทับป้าย "Client Meeting 1" เหลือ "Client Meeti" (prototype ที่ขนาดเดียวกันทับพื้นที่ "Terrace 2" ที่ไม่มีป้าย). ต้องให้ผู้ใช้ยืนยันตำแหน่ง แล้วแก้เอกสารหรือโค้ดให้ตรงกัน. เมื่อ `?floor=zzz` กล่อง legend ว่างยังแสดง (เล็กน้อย).
- KPI "ห้องล่ม" นับอุปกรณ์ที่ down รวมด้วย (`viewer.js:701-704` `else if (s === "down") down++` ในลูปอุปกรณ์): หน้าทดลอง (ห้อง down 1 + อุปกรณ์ down 1) แสดง "ห้องล่ม 2"; prototype (STORE + Switch + Server down) แสดง "ห้องล่ม 1".
- บันไดเป็นน้ำเงินอ่อน (`viewer.js:310` `P_FLOOR_STAIRS`) แต่ AF §6.3 `:976` เขียน "green stairs" และ prototype เป็นลายเขียว.
- ไม่มีของตกแต่งในห้อง (โต๊ะ/สุขภัณฑ์), ตัวเลือกชั้น/breadcrumb/ปุ่มจำลอง — ไม่อยู่ในรายการที่ผู้ใช้ยืนยัน (`TASKS.md:126`) และตัวเลือกชั้นเป็นงาน T-04d จึงไม่นับเป็นข้อบกพร่อง.
- เอกสารยังอธิบาย 3D: เนื้อ T-04 `TASKS.md:66-67` (output "DDA raycaster…", acceptance "เดิน/หัน", "snapshot test ของเฟรมคงที่", "วัด FPS") ไม่ถูกเขียนใหม่ทั้งที่หัวเรื่องบอกตัด 3D; AF `:25,59,77,91 (D1),109 (D19),127,191,239,810,968` ยังเป็น raycaster/โลก 3D; T-04c (`TASKS.md:85-91` ลูกศรใน 3D), T-04b (`:116` "ดูใน 3D"). `tests/floormon/viewer/PERF.md` "Measurement status: unmeasured" แต่มี "typically < 5 ms" ใต้ "Expected characteristics" — ตัวเลขที่ไม่ได้วัด (ขัดกฎ "ห้ามอ้างโดยไม่วัด" ของ T-04).

**การแก้ assertion เทสต์เดิม 7 จุดของ worker (ข้อสงสัยของผู้สั่งงาน) → PASS ทุกจุด ไม่ทำให้การตรวจอ่อนลง.** หลักฐาน = old/new string จาก transcript ของ worker (`subagents/agent-aaa3b506cdfd03d54.jsonl`, Edit 2026-11-26T22:35–22:38Z) เทียบกับ fixture ใหม่:

| # | ไฟล์ / เทสต์ | เดิม → ใหม่ | ตรวจกับ fixture ใหม่ |
|---|---|---|---|
| 1 | `test_viewer_static.py` `test_fixture_floor_json_rooms` | 6 → 14 ห้อง | `len(rooms)=14` ✓ |
| 2 | `test_viewer_static.py` `test_fixture_floor_json_devices` | 14 → 12 อุปกรณ์ | `len(devices)=12` ✓ (ยัง ≥ 12 ตาม T-03) |
| 3 | `test_parser.mjs` เทสต์ cycle | ต่อกลับ `pc-meeting-1→ap-meeting-1` → `pc-acc1→sw-core` | ลิงก์ `sw-core→pc-acc1` มีจริงใน `links` → ยังเป็นวงจริง ✓ |
| 4 | `test_parser.mjs` `roomAt` | `(3,2)=meeting-1`, `(9,2)=accounting-1` → `srv`, `meet2` | `srv [2,2,5,5]`, `meet2 [6,2,9,5]` ✓ — (9,2) อยู่ที่ปลาย x1 พอดี จึงทดสอบปลายรวมด้วย (แข็งขึ้น); `(0,0)=""` คงเดิม |
| 5 | `test_parser.mjs` `rooms.size` | 6 → 14 | ✓ |
| 6 | `test_parser.mjs` ตำแหน่งผู้เล่น | (11,7) → (12,15) | `office1.cub` แถว 15 `110000000000N000001` → N ที่ x=12 ✓ |
| 7 | `test_parser.mjs` ขนาดกริด | 14×24 → 24×19 | 24 แถว × 19 คอลัมน์ ✓ |

ส่วนที่ถูก **ลบ** (ไม่ใช่แก้): 4 เทสต์ raycaster (`castRay`, `snapshotZbuf` ×3; Edit 21:50Z) — ตามการตัด 3D ของผู้ใช้ 2026-11-27; ผลคือ acceptance "snapshot test ของเฟรมคงที่" ของ T-04 ไม่มีเทสต์รองรับอีก → ต้องเขียน acceptance T-04 ใหม่ (FX-60). `test_floor_validator.py` ไม่ถูกแก้ (mtime 2026-11-26 20:58) — เคสใหม่มาจากไฟล์ conformance.

### ข้อ 4 — Status / ProbeResult → PASS
`floormon/probes/*`, `floormon/lab/*` mtime 2026-11-26 18:07–18:10 (ไม่ถูกแก้ตั้งแต่ Batch A). `base.py:22-28` `Status` 4 ค่า `OK/WARN/DOWN/UNKNOWN`. ข้อสังเกตสำหรับ T-09 (ไม่บล็อก): `viewer.js:126-129` `setStatuses` รับ `"ok"|"warn"|"down"|"lost"` (ตัวเล็ก + `lost` จาก `fm_device` §5.32) ไม่ใช่ค่า `Status` — ตัวแปลงต้องอยู่ที่ T-09/snapshot และ `UNKNOWN` ต้องแสดงสีเทาตาม AF §6.3 `:978`; ตอนนี้ค่าที่ไม่รู้จักตกเป็นสี down (`viewer.js:246-250`).

### ข้อ 5 — scope → FAIL (ต่ำ, ไม่บล็อก → FX-61)
ไฟล์ที่ mtime ใหม่กว่า AUDIT รอบ 2 (2026-11-26 21:18) นอก `.venv/.git/__pycache__` (36 ไฟล์ + การลบ `raycaster.js`, `minimap.js`, `hud.js`) เทียบ whitelist:

| path | ผู้แก้ | scope |
|---|---|---|
| `floormon/store/migration_runner.py`, `scripts/db/run_migration.sh`, `tests/floormon/test_store.py`, `docs/STORE_DESIGN.md` | FX-56 | FX-56 ✓ |
| `docs/DB_SETUP.md` (21:26 — แถว `run_migration.sh` `:271`) | FX-56 | **ไม่อยู่ใน FX-56** (อยู่ใน FX-50/51/57) |
| `tests/floormon/conformance/{rect_end_outside_map,cells_outside_map,room_no_walkable_cell}.json` | FX-55 | FX-55 ✓ |
| `tests/floormon/conformance/{pos,rect,cells}_integral_decimal.json`, `pos_exponent.json`, `floormon/floors/validator.py`, `floormon/viewer/floor-model.js`, AF §5.3 | FX-54 | FX-54 ✓ |
| `tests/floormon/viewer/test_parser.mjs` (ส่ง raw, Edit 21:42Z) | FX-54 | **ไม่อยู่ใน FX-54** (อยู่ใน T-04/FX-47) |
| `floormon/viewer/{index.html,viewer.js,viewer.css}`, ลบ `raycaster.js/minimap.js/hud.js`, `floormon/viewer/fixtures/office1.*`, `tests/floormon/viewer/{test_viewer_static.py,test_parser.mjs,PERF.md}` | T-04 ใหม่ + session หลัก (CSS, `_fitViewBox`) | T-04 ✓ |
| `floormon/floors/validator.py` (name_en/kind/doors), `floormon/floors/office1.cub`, `office1.floor.json`, `tests/floormon/conformance/{door_*,kind_*,name_en_*}.json` (8), `docs/ARCHITECTURE_FLOORMON.md` §5.3/§6.3 | T-04 ใหม่ | **ไม่อยู่ใน T-04** (เป็นของ T-03 / FX-47 / architect) — ผู้ใช้สั่งเนื้องาน ("ผังตัวอย่างหลัก = prototype", "ช่องเสริม … ต้องผ่าน validator ทั้งสองฝั่ง", `TASKS.md:126`) แต่ไม่มี task ใดถือ scope นี้ |
| `docs/TASKS.md` | workers (บรรทัดสถานะ) | ตามธรรมเนียม |
| `docs/prototypes/viewer-blueprint.html` (11-27 04:37), `docs/prototypes/Screenshot 2026-11-26 213510.png` (21:35) | session หลัก / ผู้ใช้ (ภาพผังที่ผู้ใช้ส่ง) | ไม่ใช่ผลงาน worker (เจ้าของ `docs/prototypes/**` ยังค้างใน FX-52) |

ไฟล์ tracked ที่แก้อยู่ (`.env.example`, `.gitignore`, `ai/brain.py`, `cheng.py`, `cheng_tui.py`, `requirements.txt`, `tests/test_brain_remote.py`, `tests/test_tui.py`) และ `_probe_out.txt` (mtime 06-15) ไม่ถูกแตะหลังรอบ 2 — เป็นของผู้ใช้ตามรอบ 1. ไม่มีการแตะโค้ดนอก `floormon/`, `tests/floormon/`, `scripts/db/`, `docs/`.

### ข้อ 6 — secret → PASS
สแกน 36 ไฟล์ที่ใหม่กว่า 21:18 ใน `floormon/ tests/ docs/ scripts/` ด้วย pattern (`sk-…`, `sk-ant-`, `AKIA…`, `ghp_…`, `BEGIN … PRIVATE`, `xox[bp]-`, `AIza…`, DSN `postgres(ql)://user:pw@`) → hit มีแค่ template ที่ใช้ตัวแปร (`test_store.py:15` `<pw>`, `:107,186` f-string `{su_pw}`) ไม่ใช่ค่าจริง. ค้นค่ารหัสผ่านจริงทุกไฟล์ใน `deploy/db/secrets/` แบบ fixed-string ในไฟล์ชุดเดียวกัน → **0 hit** (ไม่พิมพ์ค่า). `git status --ignored deploy/db/secrets` → `!!`. `migration_runner.py` รับรหัสทาง `--password-file` ไม่ใช่ค่าใน argv. FX-51 (ACL) ยังเปิดตามที่ผู้ใช้ให้รอ.

### Code style (ไม่บล็อก)
ฟังก์ชันเกิน ~40 บรรทัด: `viewer.js` `_drawDevices` **110** (`:427`), `loadFloor` 55 (`:153`), `_init` 42; `floor-model.js` `buildFloorModel` 73 (`:98`, โตจาก ~48 ในรอบ 2), `_validateDoors` 61 (`:375`), `_validateRooms` 42; `validator.py` `validate_building` 174 (`:736`), `_validate_doors` 69 (`:544`), `_validate_cub_map` 61, `_validate_floor_json` 56, `_parse_cub` 54, `_validate_rooms` 54, `validate_floor` 53, `_validate_room_rect` 49. `_ROOM_KINDS` ถูกสร้างใหม่ทุกรอบลูป (`validator.py:430`, `floor-model.js:207`) — ควรเป็นค่าคงที่ระดับโมดูล. comment `floor-model.js:274-275` "structural check elsewhere" ไม่จริง (G-A15) — comment WHY ที่ผิด. ไม่พบ O(n²) บนอินพุตไม่จำกัด.

### สรุปสถานะ FX รอบ 2 + T-04
| งาน | acceptance ตามที่เขียน | หมายเหตุ |
|---|---|---|
| FX-54 | ผ่านตามตัวอักษร (เคส conformance ตรงกัน; AF §5.3 `:173` มีนิยาม) | ไม่ทำงานในหน้า viewer (G-A12); ไม่ครอบ `doors` และครอบเกินด้วย regex (G-A13) → FX-58 |
| FX-55 | **ผ่าน** | — |
| FX-56 | **ผ่าน** (auditor ตรวจ rollback หลายคำสั่งเพิ่ม) | เทสต์ (ค) ไม่ครอบผลค้าง; `test_db_roles.py` ยังเขียน `cheng` → FX-61 |
| T-04 (ใหม่) | โหลดผังได้; ไม่มี `innerHTML`/`eval`; CSP ไม่อนุญาต inline script (เทสต์ static ผ่าน) | ฟิลด์เสริมให้ผลต่างสองฝั่ง (G-A14 → FX-59); legend/KPI/บันได/เอกสาร 3D (→ FX-60); scope (G-A17 → FX-61) |

### ที่ยังไม่ได้ตรวจ (รอบ 3)
- `test_db_roles.py`/`test_store.py` เมื่อ `cheng_pg` หยุด (= skipped ไม่ใช่ error) — ไม่ได้หยุด container.
- ตัวรัน migration ผ่าน bash/WSL จริง (`run_migration.sh`) — ตรวจเฉพาะโมดูล Python ที่ wrapper `exec`.
- XSS ด้วยชื่อห้อง `<img onerror>` ในเบราว์เซอร์จริง (ตรวจแค่ว่าใช้ `textContent` ที่ `viewer.js:378,533,764` และ grep ไม่มี `innerHTML`); จอมือถือ; การกระพริบจริง (ภาพนิ่งเห็นแค่ class `blink`); เวลาเรนเดอร์ SVG (PERF.md ยังไม่วัด).
- `tests/test_tui.py`; `eval/`; ถอน `psycopg2-binary` ออกจาก `.venv` (รอผู้ใช้อนุญาต).

---

## Gate A — round 4 (2026-11-28, auditor อิสระ, ตรวจซ้ำหลัง FX-58, FX-59, FX-60, FX-62 รายงาน DONE)

**ผล: Gate A ยังปิด (CLOSED)** — ผ่าน 5 / ล้ม 1 จาก 6 ข้อ (ข้อ 3 ล้ม = blocking). sweep เทียบสองฝั่งที่ auditor สร้างเอง **661 เคส: ตรงกัน 613, ต่าง/exception/ค้าง 48** (Python exception 0; JS `buildFloorModel` throw 23, ค้าง 1). เปิด fix task FX-63, FX-64, FX-65 (blocking) และ FX-66, FX-67 (ไม่บล็อก) ใน `docs/TASKS.md` หัวข้อ "Fix tasks จาก Gate A รอบ 4". Batch B ห้ามเริ่มจนกว่า FX-63..FX-65 ปิดและตรวจรอบ 5.

เงื่อนไข: branch `feat/database-container-setup`, ไม่มี commit, auditor ไม่แก้ source/เทสต์. Python 3.11.9 `./.venv/Scripts/python.exe` รันทีละไฟล์ (`timeout 90`, validator `timeout 120`), ไม่รัน `tests/test_tui.py`. `docker ps -a` ตอนเริ่ม: `cheng_pg Up 39 hours (healthy) 127.0.0.1:5434->5432/tcp`, `xauusd_pg Up` — ไม่แตะทั้งคู่. ไม่เปิด server, ไม่ใช้ Chrome ของผู้ใช้ (headless + `--user-data-dir` แยกใน scratchpad). สคริปต์/ผล/ภาพอยู่ใน scratchpad ของ session `...\scratchpad\g4\` (`gen_cases.py`, `run_py.py`, `run_js.mjs`, `drive_js.py`, `compare.py`, `compare.txt`, `cases.json`, `py.json`, `js.json`, `huge.mjs`, `viewer_light.png`, `viewer_dark.png`, `proto.png`, `harness.png`) — ไม่อยู่ใน repo.

| # | ข้อตรวจ | รอบ 3 | รอบ 4 |
|---|---|---|---|
| 1 | `tests/` เดิมเท่า BASELINE | PASS | **PASS** |
| 2 | เทสต์ใหม่ T-01..T-05 + FX ผ่านทั้งหมด (0 skipped) | PASS | **PASS** |
| 3 | office1 ใน viewer + validator สองฝั่งผลตรงกัน | FAIL | **FAIL** — office1/ไฟล์จริง 5 ชุดผ่านทั้งสองฝั่ง, ทศนิยมรูปปกติถูกปฏิเสธในหน้าจริง, แต่ sweep พบ: JS throw 23 แบบ + ค้าง 1 (G-A18), ตัวสแกนรูปเขียนไม่รู้ path จริง 13 แบบ (G-A19), กฎฟิลด์ต่างกัน 3 ต้นเหตุ (G-A20), JSON dialect 3 แบบ (G-A21) |
| 4 | `Status`/`ProbeResult` ตรง AF §5.1–5.2 | PASS | **PASS** |
| 5 | ไม่มีไฟล์นอก scope | FAIL (ต่ำ) | **PASS สำหรับ diff รอบนี้** (ค้างเดิม G-A17 ยังเปิดใน FX-61, ไม่บล็อก) |
| 6 | ไม่มี secret | PASS | **PASS** |

### ข้อ 1 — ชุดเทสต์เดิม → PASS
`for f in tests/test_*.py; do [ "$f" = tests/test_tui.py ] && continue; PYTHONIOENCODING=utf-8 timeout 90 ./.venv/Scripts/python.exe -m pytest "$f" -q -p no:cacheprovider </dev/null; done` → รวม **293 passed / 3 failed / 2 skipped** = BASELINE (`docs/BASELINE.md:23`); ล้มเฉพาะชุดเดิม (`test_cli_commands.py` 1, `test_mcp_client.py` 1, `test_search_mcp_server.py` 1), ข้ามเฉพาะ `test_langchain_adapter.py`/`test_pydantic_agent.py`.

### ข้อ 2 — เทสต์ใหม่ → PASS (0 skipped)
| ไฟล์ | รอบ 3 | รอบ 4 |
|---|---|---|
| `tests/floormon/test_probes.py` | 40 | **40 passed** |
| `tests/floormon/test_lab.py` | 31 | **31 passed** |
| `tests/floormon/test_floor_validator.py` | 66 | **201 passed** (conformance + เทสต์เทียบ Py/JS ต่อเคส) |
| `tests/floormon/test_store.py` | 19 | **19 passed, 0 skipped** |
| `tests/floormon/test_db_roles.py` | 12 | **12 passed, 0 skipped** |
| `tests/floormon/viewer/test_viewer_static.py` | 20 | **20 passed** |
| `tests/providers/test_contract.py` | 31 | **31 passed** |
| `node --test tests/floormon/viewer/test_parser.mjs` | 47 | **tests 104 / pass 104 / fail 0 / skipped 0** |

รวม Python **354 passed / 0 skipped** + Node **104 passed** (ตรงกับที่ session หลักรายงาน "Node 104/0, Python validator 201/0").

### ข้อ 3 — office1 ใน viewer + validator สองฝั่ง → FAIL

**ส่วนที่ผ่าน:**
- ไฟล์จริง 5 ชุด: `PY office1 / fixtures/office1 / building f1,f2,f3 → True 0 errors (warn 4)`, `validate_building → True []`; `JS ... true 0 rooms 14 devices 12` (office1 ×2), f1 `2/3`, f2 `1/3`, f3 `1/3`.
- **(b) หน้าจริงปฏิเสธทศนิยมรูปปกติ → PASS:** `loadFloor` อ่าน `jsonResp.text()` แล้วส่ง `rawJsonText` (`viewer.js:166-170,184`). ใน sweep เส้นทาง `loadFloor` ถูกขับด้วย `Response` จริงของ Node (bytes → `text()`) — 16 เคส `1.0`/`1e0` ใน `rect[0]`, `rect[2]`, `cells[0][0..1]`, `pos[0..1]`, `doors[0][0..1]` ได้ `PY=ERR page=ERR` ทุกเคส เช่น `ข้อผิดพลาด: floor.json ผิดรูปแบบ: t.floor.json: doors coordinate must be an integer — '1.0' …`. ยกเว้นรูปแบบใน G-A19 ที่หน้าจริงยังรับ.
- ตาราง G-A12..G-A15 ของรอบ 3 (49 เคส) อยู่ใน `tests/floormon/conformance/` ครบ (ตรวจชื่อ: missing = `[]`) และผลตรงกันสองฝั่ง. FX-62: 5 เคส `device_id_{object,list,number,bool}`, `device_room_zero` ได้ ok=false ทั้งสองฝั่ง.
- **(c) render headless 1440×1250 light+dark → PASS (เทียบ prototype):** `viewer_light.png`/`viewer_dark.png` — legend "Device icons" อยู่ในแถบหัวการ์ด "ผังชั้น" ไม่ทับห้องใด (ตรงการตัดสินผู้ใช้ 2026-11-28, `TASKS.md:126`); บันไดลายเขียว; ประตูเหลือง; ป้ายภาษาอังกฤษตาม `name_en` 14 ห้อง; อุปกรณ์ 12 ตัว. หน้าทดลอง `harness.png` (สำเนา index.html + `<base>`, เรียก `setStatuses({srv:down, sw-core:down, pc-acc2:lost, lobby:warn, pc-acc1:warn, cam-01:"unknown", meet2:"bogus"})`): **KPI "ห้องล่ม" = 1** (ห้อง down 1 + อุปกรณ์ down 1 → ถูกต้องตาม FX-60), อุปกรณ์ `cam-01` สถานะไม่รู้จัก = วงสีเทา, ห้อง `meet2` สถานะไม่รู้จัก = เทา. ข้อบกพร่องที่เหลือดู FX-67.

**G-A18 (blocking → FX-63) — JS `buildFloorModel` throw 23 แบบและค้าง (loop ไม่จบ) 1 แบบ บนอินพุต JSON:** ขัด acceptance FX-47 "ไม่มีอินพุต JSON ใดทำให้เกิด exception" และ FX-59 "ไม่มี exception จากอินพุต JSON ใด (มีเทสต์ทั้งสองฝั่ง)".
```
rooms[].rect = {} | {"a":1} | true | 1 | -1 | 1.5 | 1.0 | 1e0 | 1e400     PY=ERR JSraw=EXC "TypeError: … is not iterable"   (9 เคส)
rooms[].cells = [1] ; cells[0] = null|{}|{"a":1}|true|false|0|1|-1|1.5|1.0|1e0|-0|1e400
                                                                             PY=ERR JSraw=EXC "TypeError: .for is not iterable" (14 เคส)
rooms[].rect[2] = 1e400 (→ Infinity)                                         PY=ERR JSraw=HANG JSpage=HANG (>8 s, kill)
```
หน้าจริงจับ throw ได้ (`viewer.js:183-187` try/catch → แสดง error) จึงผลลัพธ์ ok/ERR ตรงกัน แต่ฟังก์ชัน validator ยัง throw; เคส `Infinity` ทำให้แท็บค้างถาวร. วัดเวลาเพิ่ม (`huge.mjs`, rect `[1,1,x1,7]` จำนวนเต็มถูกรูปแบบ): `x1=1000 → 1.1 ms`, `1000000 → 12.5 ms`, `100000000 → 962 ms` — เวลาโตตามพื้นที่ที่ประกาศ ไม่ใช่ขนาดแผนที่ (`[0,0,1e8,1e8]` = ค้างโดยปริยาย).
**ต้นเหตุ:** `_validateRooms` ใส่ห้องลง `rooms` Map ก่อนตรวจรูปทรง (`floor-model.js:300` แล้วค่อย `:302-307`) และ `_buildLookup` (`floor-model.js:571-593`) วนทุกห้องใน Map รวมห้องที่ rect/cells ผิด — `const [x0,y0,x1,y1] = room.rect` (`:578`) destructure ค่าที่ไม่ใช่ array, `for (const [x, y] of room.cells)` (`:586`) destructure ไอเท็มที่ไม่ใช่ array, และ `for (x = x0; x <= x1; x++)` (`:579-580`) วนตามพิกัดที่ประกาศ (ตรวจขอบแค่ข้างใน loop `:581`) แทนการ clamp กับแผนที่. Python ไม่สร้างตาราง lookup จึงไม่มีปัญหา. ชุด conformance มี `rect_null`, `cells_bool_entry` (`[true,1]` destructure ได้) แต่ไม่มี rect ที่เป็นตัวเลข/ออบเจ็กต์ หรือไอเท็ม cells ที่ไม่ใช่ array จึงไม่มีอะไรจับ — เทสต์เทียบที่สร้างอินพุตอัตโนมัติตาม FX-59 output ไม่ได้ถูกเขียน.

**G-A19 (blocking → FX-64) — ตัวสแกนรูปเขียนจำนวนเต็มไม่ผูกกับ path จริงใน schema (13 เคส; 9 เคสหน้าจริงรับทศนิยมที่ Python ปฏิเสธ):**
```
scan_decoy_toplevel_rooms     "meta":{"rooms":0} ก่อน "rooms":[{…"rect":[1.0,1,6,7]}]   PY=ERR JSraw=ok JSpage=ok
scan_decoy_toplevel_devices   "meta":{"devices":0} ก่อน devices ที่มี "pos":[2.0,2]      PY=ERR JSraw=ok JSpage=ok
scan_decoy_toplevel_doors     "meta":{"doors":0} ก่อน "doors":[[3.0,1,"h"]]              PY=ERR JSraw=ok JSpage=ok
scan_room_meta_rect_scalar_then_dec_rect  ห้อง {"meta":{"rect":0},"rect":[1.0,…]}       PY=ERR JSraw=ok JSpage=ok
scan_dev_extra_pos_scalar_then_dec_pos    อุปกรณ์ {"x":{"pos":0},"pos":[2.0,2]}         PY=ERR JSraw=ok JSpage=ok
scan_dup_pos_int_then_dec     "pos":[2,2],"pos":[2.0,2] (ทั้งสอง parser ใช้ค่าหลัง)      PY=ERR JSraw=ok JSpage=ok
scan_escaped_key_rooms / _pos / _rect   คีย์ "rooms" / "pos" / "rect"     PY=ERR JSraw=ok JSpage=ok   (3 เคส)
scan_room_meta_rect_float_before_rect   ห้อง {"meta":{"rect":[1.5]},"rect":[1,1,6,7]}   PY=ok  JSraw=ERR JSpage=ERR
scan_dev_probe_pos_float_before_pos     {"probe":{"type":"ping","pos":[1.5]},"pos":[2,2]} PY=ok JSraw=ERR JSpage=ERR
scan_room_meta_cells_float_before_cells {"meta":{"cells":[0.5]},"cells":[[9,1]]}         PY=ok  JSraw=ERR JSpage=ERR
scan_dup_pos_dec_then_int     "pos":[2.0,2],"pos":[2,2]                                  PY=ok  JSraw=ERR JSpage=ERR
```
เคสที่ตรงกัน (ตัวสแกนผ่าน): ชื่อมี `]}[{\"rect\":[1.5]`, ชื่อจบด้วย `\\`, ช่องว่าง/ขึ้นบรรทัดใน cells, ทิศประตู `"1.5"`.
**ต้นเหตุ:** `_topLevelArrayStart` (`floor-model.js:64-69`) ใช้ regex หา `"rooms"\s*:` ตัวแรกในเอกสาร ไม่ใช่คีย์ระดับบนสุด — comment WHY ที่ `:55-63` ("Find the top-level value… we walk the top level once using _extractDelimited") **ไม่ตรงกับโค้ด**; `_keyArrayInObj` (`:76-82`) หา `"rect"`/`"cells"`/`"pos"` ตัวแรกในออบเจ็กต์รวมออบเจ็กต์ซ้อน; regex ไม่ถอด `\uXXXX` ในชื่อคีย์และไม่รู้กฎ "คีย์ซ้ำใช้ค่าหลัง" ที่ `JSON.parse`/`json.loads` ใช้. AF §5.3 (ย่อหน้าหลังตาราง) กำหนดให้สแกน "exactly these four paths" — การสแกนข้อความด้วยชื่อคีย์ไม่สามารถรู้ path ได้; ต้องใช้ tokenizer ที่ติดตาม path (หรือ `JSON.parse` reviver ที่เข้าถึง source text — ให้ architect เลือกตามเบราว์เซอร์ที่รองรับ). **เพิ่มเติม:** `buildFloorModel(data, grid, source, rawJson)` (`:198`) เมื่อไม่ส่ง `rawJson` จะข้ามการตรวจเงียบ ๆ (`_scanCoordLiterals` `:141` `if (!rawJson) return bad`) — ขัด FX-58 output "ห้ามมีค่าตั้งต้นที่ข้ามการตรวจ"; comment `:243-244` เขียนว่า "always required" แต่ไม่บังคับ. ใน sweep เส้นทางไม่ส่ง raw ให้ผลต่างจากส่ง raw **22 เคส**; ผู้เรียกใน repo ที่ไม่ส่ง: `test_parser.mjs:167,175,184,200,211,224,321` (production `viewer.js:184` ส่งถูกต้อง).

**G-A20 (blocking → FX-65) — กฎฟิลด์ยังต่างกัน 3 ต้นเหตุ (8 เคส):**
```
version=true / sem_version_true      PY=ok  JS=ERR   validator.py:662 `data.get("version") != 1` — True == 1 ใน Python  | floor-model.js:211 `!== 1`
devices[].room=null (×2)             PY=ok  JS=ERR   validator.py:509 `room_ref is not None and …` ข้าม null | floor-model.js:445 `"room" in d && typeof d.room !== "string"`
devices[].probe=[] / [1] / ["type"]  PY=ok  JS=ERR   validator.py:523 ตรวจ `type` เฉพาะ dict | floor-model.js:452 `typeof [] === "object"` → "probe missing 'type'"  (4 เคส)
```
**ต้นเหตุ:** ตาราง AF §5.3 (FROZEN) ใส่ "—" ในคอลัมน์ null ของ `devices[].room`, `devices[].probe` และไม่ได้กำหนดว่า `version` ห้ามเป็น bool — ช่องว่างของสัญญาทำให้แต่ละฝั่งใช้ความหมายของภาษา (Python `True == 1`, JS `typeof [] === "object"`). `devices[].room=null` **เกิดใหม่จากการแก้ FX-62 ของ session หลัก** (`floor-model.js:445`; ก่อนแก้ JS `if (d.room && …)` ข้าม null เหมือน Python) — การแก้ไม่ทำให้การตรวจ id อ่อนลง แต่สร้างความต่างใหม่เพราะทำตาม Python ไม่ครบ (Python แยก `None` ออกก่อน). ตารางยังเขียน "**MISMATCH: … see FX-62**" ในแถว `devices[].id`/`devices[].room` ทั้งที่ FX-62 ปิดแล้ว (เอกสารค้าง); และแถว `devices[].room` เขียน "must reference an existing rooms[].id" แต่ทั้งสองฝั่งรับ `"room": ""` (ตรงกันแต่ขัดตาราง).

**G-A21 (blocking ส่วน NaN/Infinity, ต่ำส่วน BOM → FX-65) — JSON dialect:**
```
dialect_nan_critical      "critical":NaN       PY=ok  JS=ERR (JSON.parse: Unexpected token 'N')
dialect_infinity_zone     "zone":Infinity      PY=ok  JS=ERR
dialect_bom               UTF-8 BOM นำหน้า     PY=ERR ("Unexpected UTF-8 BOM")  JSpage=ok (Response.text() ตัด BOM)
```
**ต้นเหตุ:** `validator.py:751` `json.loads(...)` รับ `NaN`/`Infinity`/`-Infinity` ซึ่งไม่ใช่ JSON มาตรฐาน (RFC 8259) โดยค่าตั้งต้น และอ่านด้วย `encoding="utf-8"` (ไม่ใช่ `utf-8-sig`) ขณะที่เบราว์เซอร์ตัด BOM. AF §5.3 ไม่กำหนด dialect.

**สถิติ sweep (ตอบ (a)):** `gen_cases.py` แทนค่าทุกฟิลด์ในตาราง AF §5.3 (35 path รวมระดับไอเท็ม เช่น `rect[0]`, `cells[0][1]`, `doors[0][2]`) × 18 แบบ (`null`, `[]`, `[1]`, `{}`, `{"a":1}`, `"x"`, `""`, `true`, `false`, `0`, `1`, `-1`, `1.5`, `1.0` เขียนตรง, `1e0`, `-0`, `1e400`, ไม่มีคีย์) = 630 เคส + เคสเจาะตัวสแกน/dialect/ความหมาย 30 เคส + baseline 1 = **661 เคส**, บน `tests/floormon/fixtures/good.cub`. JS รัน 3 ทาง (validator+raw, validator ไม่ส่ง raw, `loadFloor` จริงด้วย `Response`), แต่ละเคสมี timeout 8 s. ผล: **ตรงกันสามทาง 613, ต่าง 48** = JS throw 23 + ค้าง 1 (G-A18) + ตัวสแกน 13 (G-A19) + กฎฟิลด์ 8 (G-A20) + dialect 3 (G-A21). **Python exception = 0** (FX-59 แก้ unhashable crash ได้จริง).

### ข้อ 4 — Status / ProbeResult → PASS
`floormon/probes/*`, `floormon/lab/*` mtime ล่าสุด 2026-11-26 18:10 (ไม่ถูกแก้); `base.py:22-28` `Status` = `OK/WARN/DOWN/UNKNOWN`.

### ข้อ 5 — scope → PASS (diff รอบนี้)
ไฟล์ที่ mtime ใหม่กว่ารอบ 3 (2026-11-27 06:03) นอก `.venv/.git/__pycache__/.pytest_cache`:

| path | ผู้แก้ | scope |
|---|---|---|
| `docs/ARCHITECTURE_FLOORMON.md` (§5.3 ตาราง, path รูปเขียน, ส่วน 3D) | architect | FX-58/59/60 ✓ |
| `floormon/floors/validator.py` | floor-worker | FX-58/59 ✓ |
| `floormon/viewer/floor-model.js` | viewer-worker + session หลัก (FX-62 `:433-448`) | FX-58/59/62 ✓ |
| `floormon/viewer/viewer.js`, `index.html`, `viewer.css` | viewer-worker + session หลัก (`_drawStairSteps`) | FX-58 (`loadFloor`), FX-60 ✓ |
| `tests/floormon/conformance/*.json`, `tests/floormon/test_floor_validator.py`, `tests/floormon/viewer/test_parser.mjs`, `tests/floormon/viewer/PERF.md` | workers + session หลัก | FX-58/59/60/62 ✓ |
| `docs/TASKS.md` | session หลัก/workers | ตามธรรมเนียม ✓ |
| `docs/prototypes/viewer-blueprint.html` (2026-11-28 09:54) | session หลัก (ย้าย legend เข้าหัวการ์ดตามการตัดสิน 2026-11-28) | ไม่ใช่งาน worker; เจ้าของ `docs/prototypes/**` ยังค้างใน FX-52 — **หมายเหตุ:** เกณฑ์ตรวจรับถูกแก้หลังผู้ใช้ยืนยัน; การแก้ตรงกับการตัดสินที่บันทึกไว้ |

ไม่มีการแตะไฟล์นอก `floormon/`, `tests/floormon/`, `docs/`. ไฟล์ tracked ของผู้ใช้ (`.env.example`, `ai/brain.py`, …) ไม่ถูกแตะ. ค้างเดิม G-A17 (FX-61) ยังเปิด — ไม่บล็อก.

**(d) การแก้ของ session หลักหลัง worker:**
- `viewer.js:325-331` `_drawStairSteps` — วาดเส้น `<line>` สีเขียว `#22c55e` ผ่าน `_el` (createElementNS, ไม่มี `innerHTML`), loop จำกัดด้วยกรอบห้อง `b.w` ที่ผ่านการตรวจขอบแล้ว, วาดก่อนชั้นสถานะ (`:342-345`) ทำให้ห้องบันไดที่ down ยังย้อมสีทับได้; เทสต์ static 20 ผ่าน → **ไม่ทำให้อะไรอ่อนลง**. ข้อสังเกต: docstring `:326` "Green tread lines + direction arrow" แต่ไม่ได้วาดลูกศร (prototype มีลูกศร) → FX-67.
- `floor-model.js:433-448` (FX-62) — `devices[].id` ตรวจ `typeof !== "string" || === ""` เหมือน `rooms[].id` (`:295`) และตรวจชนิด `room` → 5 เคสใหม่ ok=false สองฝั่ง, ไม่มีเคสใดใน sweep ที่ id ผิดชนิดผ่าน → **ไม่ทำให้อ่อนลง**; แต่สร้างความต่างใหม่ `room: null` (G-A20). 5 ไฟล์ conformance ใหม่ไม่มี `errors_contain` (ขัด FX-62 output) → FX-66.

### ข้อ 6 — secret → PASS
สแกน 65 ไฟล์ใน `docs/ floormon/ tests/` ที่ใหม่กว่ารอบ 3 ด้วย pattern (`sk-…`, `sk-ant-`, `AKIA…`, `ghp_…`, `BEGIN … PRIVATE`, `xox[bp]-`, `AIza…`, DSN `postgres(ql)://user:pw@`) → **0 hit**; ค้นค่าจริงทุกไฟล์ใน `deploy/db/secrets/` แบบ fixed-string → **0 hit** (ไม่พิมพ์ค่า); `git status --ignored deploy/db/secrets` → `!!`.

### Code style (ไม่บล็อก ยกเว้นที่ระบุ)
- **O(พื้นที่ที่ประกาศ) บนอินพุตไม่จำกัด** — `_buildLookup` `floor-model.js:579-583` (G-A18, blocking ผ่าน FX-63).
- comment WHY ที่ผิด: `floor-model.js:55-63` (อ้างว่าเดินระดับบนสุด — จริงคือ regex ตัวแรก), `:243-244` ("rawJson is always required" — ไม่บังคับ), `viewer.js:326` (ลูกศรที่ไม่ได้วาด).
- ฟังก์ชันยาว: `buildFloorModel` **80 บรรทัด** (`floor-model.js:198-277`, โตจาก 73; บล็อก if/else สร้างข้อความ 4 แบบ `:246-268` แยกเป็นตารางข้อความได้), `_validateDoors` 61, `_validateRooms` 51; `validator.py` `validate_building` ~174, `_validate_doors` ~70.
- `Math.max(...grid.map(...))` (`floor-model.js:287,514,573`) — spread ทั้งกริดเป็นอาร์กิวเมนต์ (ขนาดกริดจำกัดโดยไฟล์ .cub — ไม่เร่งด่วน).
- เทสต์เทียบ Py/JS ใน `test_floor_validator.py` (`test_py_and_js_agree`) **skip** เมื่อ Node subprocess error/คืนค่าไม่ใช่ JSON — JS throw จะกลายเป็น skip ไม่ใช่ fail ในเทสต์นั้น (ฝั่ง `test_parser.mjs:262-268` fail ถูกต้อง) → FX-66.

### สรุปสถานะ FX รอบ 3
| งาน | acceptance ตามที่เขียน | หมายเหตุ |
|---|---|---|
| FX-58 | **ผ่านตามตัวอักษร** (ตาราง G-A12/G-A13 ตรงกันสามทาง; มีเทสต์ `loadFloor` `test_parser.mjs:333-386`) | output "rawJson บังคับ ห้ามค่าตั้งต้นที่ข้าม" และ "ตรวจตาม path" ไม่ครบ (G-A19) → FX-64 |
| FX-59 | **ไม่ผ่าน** ข้อ "ไม่มี exception จากอินพุต JSON ใด" — JS throw 23 แบบ/ค้าง 1 (G-A18); ข้อ 49 เคส + ไฟล์จริงผ่าน | output "เพิ่ม `errors_contain` ทุกเคสลบ" ไม่ครบ (14 ไฟล์), ไม่มีเทสต์เทียบที่สร้างอินพุตอัตโนมัติ → FX-63, FX-66 |
| FX-62 | **ผ่าน** (5 เคส ok=false สองฝั่ง, ไฟล์จริงผ่าน) | สร้างความต่าง `room:null` (G-A20 → FX-65); 5 ไฟล์ไม่มี `errors_contain` (→ FX-66); ตาราง §5.3 ยังเขียน MISMATCH |
| FX-60 | ผ่าน: legend ในหัวการ์ด, KPI ห้องล่ม = 1, unknown = เทา (ยืนยันด้วยภาพ) | เทสต์ FX-60 เป็นการ grep source ไม่ใช่เทสต์พฤติกรรม; KPI "ปกติ" นับ unknown; AF `:59,:91,:109` ยังเป็น 3D ไม่มีป้ายประวัติ → FX-67 |

### ที่ยังไม่ได้ตรวจ (รอบ 4)
- `test_db_roles.py`/`test_store.py` เมื่อ `cheng_pg` หยุด (ไม่ได้หยุด container).
- sweep รันบน `good.cub` 16×9 แผนที่เดียว และกับ `validate_floor` เท่านั้น — ไม่ได้ sweep `validate_building`/`building.json` (ฝั่ง JS ยังไม่มี building validator ให้เทียบ — งาน T-04d).
- XSS ในเบราว์เซอร์จริง, จอมือถือ, การกระพริบจริง, เวลาเรนเดอร์ SVG (PERF.md ยังไม่วัด); render ที่ 1440×1000/1500 (ตรวจแค่ 1250 — legend อยู่นอกผังจึงไม่ขึ้นกับความสูง).
- เบราว์เซอร์อื่นนอก Chromium/Node (Firefox/Safari) สำหรับเส้นทาง `loadFloor`.
- `tests/test_tui.py`; `eval/`.

## Gate A — round 5 (2026-11-28, auditor อิสระ, ตรวจซ้ำหลัง FX-63 รายงาน DONE + เกณฑ์ข้อ 3 ใหม่ตามการตัดสินผู้ใช้ 2026-11-28)

**ผล: Gate A ยังปิด (CLOSED)** — ผ่าน 5 / ล้ม 1 จาก 6 ข้อ. ข้อ 3 แยกตามเกณฑ์ใหม่: (i) PASS, (ii) PASS, **(iii) FAIL**, (iv) PASS. JS ค้างหรือ throw บนไฟล์ที่ **Python ยอมรับ** 3 แบบผ่านเส้นทางหน้าจริง (`loadFloor`): ค้าง 66 วินาที (G-A22), `parseCub` throw `RangeError` (G-A23), throw `TypeError` ตอนวาด (G-A24). เปิด FX-68 (blocking) และ FX-69 (Python crash — ไม่บล็อกตามตัวอักษรของเกณฑ์ใหม่ แต่ควรปิดก่อน T-07) ใน `docs/TASKS.md` หัวข้อ "Fix tasks จาก Gate A รอบ 5". FX-63 ผ่าน acceptance ตามตัวอักษร (24 เคส G-A18 ได้ ERR ไม่ throw, rect ใหญ่/Infinity ≤ 0.5 ms). Batch B ห้ามเริ่มจนกว่า FX-68 ปิดและตรวจรอบ 6.

**เกณฑ์ข้อ 3 รอบนี้ (ผู้ใช้ตัดสิน 2026-11-28, `TASKS.md` บล็อกคำตัดสินก่อน "## รอบ 2"):** Python `validate_floor` = ตัวตัดสินเดียว; JS `buildFloorModel` ต้องวาดอย่างปลอดภัย (ไม่ throw, ไม่ค้าง, แสดง error) ไม่ต้องตรงกับ Python. ข้อ 3 = (i) ผังจริงทุกไฟล์ผ่านสองฝั่ง (ii) ชุด conformance เดิมผ่านสองฝั่ง (iii) JS ไม่ throw/ไม่ค้างกับ input ใด (FX-63) (iv) หน้าจริงวาด office1 ตรง prototype `docs/prototypes/viewer-blueprint.html`. FX-64 ยกเลิก; FX-65 ไม่บล็อก. ความต่าง Python/JS ที่เหลือ **ไม่นับเป็นข้อล้ม** (รายงานเป็นข้อมูลเท่านั้น).

เงื่อนไข: branch `feat/database-container-setup`, ไม่มี commit, auditor ไม่แก้ source/เทสต์. Python 3.11.9 `./.venv/Scripts/python.exe` รันทีละไฟล์ `timeout 120` (ไม่รัน `tests/test_tui.py`). `docker ps -a` ตอนเริ่ม: `cheng_pg Up 45 hours (healthy) 127.0.0.1:5434->5432/tcp`, `xauusd_pg Up` — ไม่แตะทั้งคู่. ไม่เปิด server, ไม่รัน `ircserv`, ไม่ใช้ Chrome ของผู้ใช้ (headless + `--user-data-dir` แยกใน scratchpad). สคริปต์/ผล/ภาพอยู่ใน scratchpad `...\scratchpad\g5\` (`gen_cases.py` (จากรอบ 4), `gen_extra.py`, `run_py.py`, `run_js.mjs`, `drive_js.py`, `analyze.py`, `analyze.txt`, `hang_probe.mjs`, `cub_probe.mjs`, `real.py`, `real.mjs`, `tests.txt`, `py.json`, `js.json`, `pyvalid_decoy_200k.floor.json`, `hostile_name.floor.json`, `rows150k.cub`/`.floor.json`, `viewer_light.png`, `viewer_dark.png`, `proto_light.png`) — ไม่อยู่ใน repo.

| # | ข้อตรวจ | รอบ 4 | รอบ 5 |
|---|---|---|---|
| 1 | `tests/` เดิมเท่า BASELINE | PASS | **PASS** |
| 2 | เทสต์ใหม่ T-01..T-05 + FX ผ่านทั้งหมด (0 skipped) | PASS | **PASS** |
| 3 | (เกณฑ์ใหม่) (i) ผังจริง (ii) conformance (iii) JS ไม่ throw/ค้าง (iv) render ตรง prototype | FAIL | **FAIL** — (i) PASS, (ii) PASS, (iii) **FAIL** (G-A22, G-A23, G-A24), (iv) PASS |
| 4 | `Status`/`ProbeResult` ตรง AF §5.1–5.2 | PASS | **PASS** |
| 5 | ไม่มีไฟล์นอก scope (รวม T-06) | PASS | **PASS** |
| 6 | ไม่มี secret (รวม T-06) | PASS | **PASS** |

### ข้อ 1 — ชุดเทสต์เดิม → PASS
รันทีละไฟล์ `PYTHONIOENCODING=utf-8 timeout 120 ./.venv/Scripts/python.exe -m pytest "$f" -q -p no:cacheprovider -rs </dev/null` (ข้าม `tests/test_tui.py`) → รวมไฟล์เดิม **293 passed / 3 failed / 2 skipped** = BASELINE (`docs/BASELINE.md:23`). ล้มเฉพาะชุดเดิม: `test_cli_commands.py` (`'summarize'` ไม่อยู่ใน handled), `test_mcp_client.py`, `test_search_mcp_server.py` (`ModuleNotFoundError: No module named 'mcp.server.fastmcp'` — mcp 2.x). ข้ามเฉพาะ `test_langchain_adapter.py` (`langchain_core`), `test_pydantic_agent.py` (`pydantic_ai`).

### ข้อ 2 — เทสต์ใหม่ → PASS (0 skipped)
| ไฟล์ | รอบ 4 | รอบ 5 |
|---|---|---|
| `tests/floormon/test_probes.py` | 40 | **40 passed** |
| `tests/floormon/test_lab.py` | 31 | **31 passed** |
| `tests/floormon/test_floor_validator.py` | 201 | **201 passed** (ไม่มีบรรทัด SKIPPED ใน `-rs`) |
| `tests/floormon/test_store.py` | 19 | **19 passed, 0 skipped** (cheng_pg 5434) |
| `tests/floormon/test_db_roles.py` | 12 | **12 passed, 0 skipped** |
| `tests/floormon/viewer/test_viewer_static.py` | 20 | **20 passed** |
| `tests/providers/test_contract.py` | 31 | **31 passed** |
| `node --test tests/floormon/viewer/test_parser.mjs` | 104 | **tests 734 / pass 734 / fail 0 / skipped 0** (+630 เคส "FX-63 sweep") |

รวม Python **354 passed / 0 skipped** + Node **734 passed**. (T-06 ไม่มีเทสต์ใน repo — ตรวจในข้อ 5/6 และหัวข้อ T-06 ข้างล่าง.)

### ข้อ 3 — เกณฑ์ใหม่ → FAIL (เฉพาะ (iii))

**(i) ผังจริงทุกไฟล์ผ่านสองฝั่ง → PASS** (`g5/real.py`, `g5/real.mjs`):
```
PY floormon/floors/office1              True errors 0 warn 4   | JS cub true model true rooms 14 devices 12 []
PY floormon/viewer/fixtures/office1     True errors 0 warn 4   | JS cub true model true rooms 14 devices 12 []
PY floormon/floors/building/f1|f2|f3    True errors 0 warn 4   | JS true/true rooms 2|1|1 devices 3|3|3 []
PY validate_building(building.json) -> ValidationResult(ok=True, errors=[], warnings=[])
```

**(ii) ชุด conformance เดิมผ่านสองฝั่ง → PASS:** 81 ไฟล์ใน `tests/floormon/conformance/` (ไม่มีไฟล์ใหม่กว่ารอบ 4 — ล่าสุด `device_room_zero.json` 2026-11-28 10:29); ฝั่ง Python `test_floor_validator.py` 201 passed 0 skipped (รวม `test_py_and_js_agree`); ฝั่ง Node `test_parser.mjs:246` `conformance: …` ผ่านทั้งหมด (734/0).

**(iii) JS ไม่ throw/ไม่ค้างกับ input ใด → FAIL.**
sweep = 661 เคสของรอบ 4 (35 path × 18 แบบ + เคสเจาะ 31) + **65 เคสใหม่** (`gen_extra.py`: สตริงวงเล็บยาว, ค่าที่แปลงเป็นสตริงไม่ได้ `{"toString":1,"valueOf":1}`, คีย์ `__proto__`/`constructor`, ซ้อนลึก 1000/100000 ชั้น, อาร์เรย์ใหญ่ 50k–300k, literal `±1e400`/`1e308`/`2^53+1`/`1e8` ในทุก path พิกัด) = **726 เคส**. JS รัน 3 ทาง (validator+raw, validator ไม่ส่ง raw, `loadFloor` จริงด้วย `Response` จาก bytes) จับเวลาทุกทาง, timeout 8 s ต่อเคส (`drive_js.py` kill แล้วเริ่มใหม่ที่เคสถัดไป). stub DOM รอบนี้แปลง `textContent`/`setAttribute` ด้วย `String()` เหมือนเบราว์เซอร์ (stub รอบ 4 รับทุกค่า).
```
raw   Counter({'ERR': 559, 'ok': 164, 'HANG': 3})      EXC 0
noraw Counter({'ERR': 536, 'ok': 187, 'HANG': 3})      EXC 0
page  Counter({'ERR': 558, 'ok': 165, 'HANG': 3})      THROW 0
HANG: q_rooms_str_braces_200000, q_devices_str_braces_200000, q_doors_str_brackets_200000
ช้าสุดที่ไม่ค้าง: q_rooms_strs_many_brace_200000 3501.7 ms; big_devices_50k_chain 790.3; q_*_20000 ≈ 620–700
```
- **ส่วนที่ผ่าน (FX-63):** 24 เคส G-A18 ของรอบ 4 ได้ `PY=ERR raw=ERR page=ERR` ทุกเคส ไม่มี throw, ช้าสุด 0.1 ms; `rect:[1,1,1e400,7]` 0 ms, `rect:[0,0,1e8,1e8]` 0.1 ms, `[0,0,1e400,1e400]` 0.0 ms (acceptance ≤ 50 ms). ค่าที่แปลงเป็นสตริงไม่ได้ใน `kind`/`links[].from|to` ไม่ throw ออกนอกฟังก์ชัน — catch-all `floor-model.js:198-212` เปลี่ยนเป็น `unexpected internal error — Cannot convert object to primitive value`.

**G-A22 (blocking → FX-68) — ตัวสแกนรูปเขียนเป็น O(n²) → หน้าค้างบนไฟล์ที่ Python รับ:**
```
hang_probe.mjs  pyvalid_decoy  (top-level "meta":{"rooms":["{{{…{"]} ก่อน "rooms" จริง; ส่วนอื่น = baseline ถูกต้อง)
  n=10000 raw -> ok true   189 ms        n=40000 ->  2788 ms        n=200000 -> 66134 ms
  n=20000 raw -> ok true   733 ms        n=80000 -> 10883 ms        noraw n=200000 -> 2 ms
  pyvalid_decoy_doors n=40000 -> 2643 ms;  rooms_str (rooms:["{…{"]) n=40000 2764 / n=80000 10682 ms
Python validate_floor(good.cub, pyvalid_decoy_200k.floor.json [200504 bytes]) -> ok True [] 2 ms
```
ขนาด ×2 → เวลา ×4 (กำลังสอง); ไม่ส่ง raw = 2 ms → ต้นเหตุอยู่ในตัวสแกนเท่านั้น. **ต้นเหตุ:** `_iterObjects` (`floor-model.js:85-92`) และ `_iterArrayEntries` (`:95-102`) เดินทีละอักขระโดย**ไม่ข้าม string literal** — ทุก `{`/`[` ในสตริงเรียก `_extractDelimited` (`:25-46`) ซึ่งสแกนถึงท้ายอาร์เรย์แล้วคืน `null` จากนั้น loop ขยับ 1 อักขระแล้วสแกนใหม่ → O(n²). เส้นทางนี้ถึงได้จากไฟล์ที่ Python รับ เพราะ `_topLevelArrayStart` (`:64-69`) ใช้ regex หาคีย์ `"rooms"`/`"devices"`/`"doors"` ตัวแรกในเอกสาร (รวมในออบเจ็กต์ที่ไม่รู้จักเช่น `meta`) — ปัญหาเดียวกับ G-A19 ซึ่งยกเลิกในแง่ parity แต่ตอนนี้ทำให้ค้าง. comment `:59-62` ("Tracking whether we are inside a string at every byte would be O(n²); instead we walk the top level once") **ผิดทั้งสองส่วน**: การติดตามสถานะสตริงเป็น O(n) และโค้ดที่เขียนเป็น O(n²). เทสต์ "FX-63 sweep" (`test_parser.mjs:417-589`) สร้างเฉพาะการแทนค่าฟิลด์ขนาดเล็ก ไม่มีการวัดเมื่อขนาด input โต จึงจับไม่ได้.

**G-A23 (blocking → FX-68) — `parseCub` throw `RangeError` กับ `.cub` แถวเยอะ และ `loadFloor` ไม่จับ:**
```
cub_probe.mjs  cub_rows_150k     THROW RangeError: Maximum call stack size exceeded   (loadError ว่าง)
               cub_rows_300k_w3  THROW RangeError: Maximum call stack size exceeded
               cub_wide_1M / cub_2000x2000 / cub_empty / cub_binary / cub_crlf_good -> ERR หรือ ok ตามปกติ
Python validate_floor(rows150k.cub, rows150k.floor.json) -> ok True []
```
**ต้นเหตุ:** `cub-parser.js:209` `Math.max(...cleanRows.map((r) => r.length))` ส่งทุกแถวเป็นอาร์กิวเมนต์ (เกินขีดจำกัด stack ราว 1.2 แสนอาร์กิวเมนต์); `viewer.js:176` เรียก `parseCub` **นอก** try/catch → promise ของ `loadFloor` reject, หน้าค้างที่ "กำลังโหลด…" ไม่มีข้อความ error. รูปแบบเดียวกันที่ `floor-model.js:304,531,606` (อยู่ใน `buildFloorModel` จึงถูก catch-all จับ แต่ผลคือผังที่ Python รับกลายเป็น "unexpected internal error").

**G-A24 (blocking → FX-68) — วาดผังที่ Python รับแล้ว throw `TypeError` ไม่แสดง error:**
```
cub_probe.mjs render_hostile_name_down  (baseline; rooms[0] ไม่มี name_en, name = {"toString":1,"valueOf":1})
  -> THROW TypeError: Cannot convert object to primitive value
Python validate_floor(good.cub, hostile_name.floor.json) -> ok True []
```
**ต้นเหตุ:** AF §5.3 `ARCHITECTURE_FLOORMON.md:194` กำหนด `rooms[].name` = "**not validated** (any value accepted)" ทั้งสองฝั่ง; `viewer.js:392` `t.textContent = room.name_en || room.name` ให้เบราว์เซอร์แปลงค่าเป็นสตริง (ออบเจ็กต์ที่ `toString`/`valueOf` ไม่ใช่ฟังก์ชัน → `TypeError`); `_buildIconLegend()`/`_render()` (`viewer.js:208-209`) และ `setStatuses` (`:128`, `:138`) ไม่มี try/catch → ไม่มี error boundary ในการวาด. (ToPrimitive เป็นกฎ ECMAScript เดียวกันในเบราว์เซอร์ — แต่ไม่ได้ยืนยันในแท็บจริง.)

**ต้นเหตุร่วมของ G-A22..G-A24:** FX-63 ใส่การรับประกัน "ไม่ throw" ไว้ที่ `buildFloorModel` ชั้นเดียว (catch-all `floor-model.js:198-212`); ส่วนอื่นของเส้นทางหน้าจริง (`parseCub`, เวลาของตัวสแกน, การวาด) ไม่มีขอบเขตเวลาหรือ error boundary และเทสต์อัตโนมัติไม่ได้ป้อน input ที่ขนาดโต, `.cub`, หรือการวาด.

**ข้อมูลประกอบ (ไม่นับล้มตามการตัดสิน 2026-11-28):** Python vs หน้าจริงต่างกัน 26 เคส — Python รับ/JS ปฏิเสธ 14 (`version=true`, `devices[].room=null`, `probe=[]|[1]|["type"]`, NaN/Infinity, ตัวสแกนเจอค่าซ้อน/คีย์ซ้ำ 4); Python ปฏิเสธ/JS รับ 12 (ตัวสแกน decoy/escape/คีย์ซ้ำ 9, BOM, ซ้อนลึก 2 ที่ Python crash — G-A25).

**G-A25 (ไม่บล็อกตามตัวอักษรของเกณฑ์ใหม่ → FX-69; ควรปิดก่อน T-07) — Python `validate_floor` (ตัวตัดสินเดียว) crash แทนการคืนผล:**
```
deep_rooms_1000 / deep_rooms_100000   PY=EXC RecursionError: maximum recursion depth exceeded while decoding a JSON array … @ decoder.py:353
nesting_900   -> True []          nesting_1000 -> EXC RecursionError
invalid_utf8 (bytes \xff\xfe ในสตริง) -> EXC UnicodeDecodeError: 'utf-8' codec can't decode byte 0xff in position 42
```
**ต้นเหตุ:** `validator.py:751-752` `json.loads(json_path.read_text(encoding="utf-8"))` จับเฉพาะ `json.JSONDecodeError`; `RecursionError` และ `UnicodeDecodeError` หลุดออก (รูปแบบเดียวกันที่ `:796-797`, `:834-835` ใน `validate_building`). ขัด acceptance FX-47 "ไม่มีอินพุต JSON ใดทำให้เกิด exception" และ FX-59. ไม่อยู่ใน (i)–(iv) ของเกณฑ์ใหม่จึงไม่บล็อก Gate A ตามตัวอักษร แต่เมื่อ Python เป็นตัวตัดสินเดียวที่ server (T-07) จะเรียกตอนนำเข้า/บันทึก การ crash = ไม่มีคำตัดสิน → ผู้ใช้อาจเลื่อนเป็น blocking ได้.

**(iv) หน้าจริงวาด office1 ตรง prototype → PASS.** คำสั่ง (เหมือนรอบ 4): `chrome.exe --headless=new --disable-gpu --no-first-run --user-data-dir=<scratchpad>\g5\prof --allow-file-access-from-files --hide-scrollbars --window-size=1440,1250 --virtual-time-budget=6000 --screenshot=<g5>\viewer_<t>.png "file:///D:/claude_workspace/ai-agent-cli/floormon/viewer/index.html?floor=office1&theme=<light|dark>"`. ผล: `cmp g4/viewer_light.png g5/viewer_light.png` และ `…dark…` → **byte-identical กับรอบ 4** (ซึ่งเทียบ prototype แล้วผ่าน). ดูภาพยืนยัน: 14 ห้องตำแหน่ง/ขนาดตรง `proto_light.png`, ป้ายอังกฤษตาม `name_en`, ประตูเหลือง, บันไดลายเขียว, legend "Device icons" ในหัวการ์ด, อุปกรณ์ 12 ตัว, ธีมมืดเปลี่ยนเฉพาะ UI ส่วนผังคงสี navy. ความต่างที่เหลือ (ลูกศรบันได, เฟอร์นิเจอร์, KPI กับสถานะไม่รู้จัก) อยู่ใน FX-67 (ไม่บล็อก). `proto_light.png` = `proto_dark.png` (prototype ไม่อ่าน prefers-color-scheme; สลับธีมด้วยปุ่มเท่านั้น).

### ข้อ 4 — Status / ProbeResult → PASS
ไม่มีไฟล์ใน `floormon/probes|lab|store|floors/*.py` ใหม่กว่ารอบ 4 (`find -newer docs/AUDIT.md` ว่าง); `floormon/probes/base.py:22-28` `Status` = `OK/WARN/DOWN/UNKNOWN`.

### ข้อ 5 — scope (รวม T-06) → PASS
`find . (ไม่รวม .venv/.git/__pycache__/.pytest_cache) -newer docs/AUDIT.md` (AUDIT รอบ 4 แก้ล่าสุด 2026-11-28 11:31:19) → 7 ไฟล์:

| path | ผู้แก้ | scope |
|---|---|---|
| `floormon/viewer/floor-model.js` (catch-all `:198-212`, guard + clamp ใน `_buildLookup` `:604-652`) | viewer-worker | FX-63 ✓ |
| `tests/floormon/viewer/test_parser.mjs` (`:417-589` FX-63 sweep) | viewer-worker | FX-63 ✓ |
| `vendor/ircserv/ircserv`, `ircserv.sha256`, `build.sh` (2026-11-28 11:38) | irc-worker | T-06 `vendor/ircserv/**` ✓ |
| `docs/IRC_VERIFY.md` | irc-worker | T-06 ✓ |
| `docs/TASKS.md` | session หลัก/workers | ตามธรรมเนียม ✓ |

ไม่มีไฟล์ conformance ใหม่ (FX-63 output ขอไว้ — ดูตาราง FX ข้างล่าง). ไฟล์ tracked ของผู้ใช้ไม่ถูกแตะ. **ต้นฉบับ `D:\Projects\42\ft_irc` ไม่ถูกแตะ:** `find . -newermt 2026-11-27` ว่าง (ตรวจทั้งก่อนและหลัง build ของ auditor); ไฟล์ใหม่สุดในต้นฉบับ `obj/main.o` 2026-08-09 20:56; โฟลเดอร์ราก mtime 2026-08-09 20:56:15; ไบนารีในต้นฉบับ (`b064da89…`) ≠ ไบนารีใน vendor (`09cbec1e…`) — ยืนยันว่า build ใหม่ ไม่ได้คัดลอกไบนารีเก่า. build dir อยู่ที่ `~/cheng_ircserv_build` ใน WSL (นอก repo ตาม `build.sh:20`). ค้างเดิม G-A17 (FX-61) ยังเปิด — ไม่บล็อก.

### ข้อ 6 — secret (รวม T-06) → PASS
สแกน `docs/IRC_VERIFY.md`, `docs/TASKS.md`, `vendor/ircserv/**` (รวมไบนารี), `floor-model.js`, `test_parser.mjs` ด้วย pattern (`sk-…`, `sk-ant-`, `AKIA…`, `ghp_…`, `BEGIN … PRIVATE`, `xox[bp]-`, `AIza…`, DSN `postgres(ql)://user:pw@`) → **0 hit**; ค้นค่าจริงของทั้ง 16 ไฟล์ใน `deploy/db/secrets/` แบบ fixed-string ในไฟล์ชุดเดียวกัน → **0 hit** (ไม่พิมพ์ค่า); `git status --ignored deploy/db/secrets` → `!!`. `IRC_VERIFY.md:174` มีรหัสผ่านทดสอบ `testpass_utf8` ของ ircserv ชั่วคราวที่ปิดไปแล้ว — ค่าทดสอบ ไม่ใช่ secret ของระบบ.

### T-06 — spot-check ข้ออ้าง
| ข้ออ้าง | หลักฐาน auditor | ผล |
|---|---|---|
| checksum `09cbec1e…3995` | `sha256sum vendor/ircserv/ircserv` = ค่าใน `ircserv.sha256` | **ตรง** |
| build ทำซ้ำได้ | auditor build เองใน WSL (`~/g5_irc_audit_check`, คัดลอกจากต้นฉบับ, `make fclean && make`, ลบทิ้งหลังตรวจ) → `09cbec1e…3995` **ตรงทุกไบต์**; คำเตือน 2 บรรทัดเป็น `make: Clock skew detected` ไม่ใช่ compiler warning | **ผ่าน** |
| ELF 64-bit, 340 KB | `file` → `ELF 64-bit LSB pie executable, x86-64 … not stripped`, 347208 bytes | **ตรง** |
| driver.py 68/68 (L1+L2 40, L3–L5 28) | นับเคสใน `ft_irc/tests/driver.py`: L1 17 + L2 23 = 40, L3 9 + L4 7 + L5 12 = 28 → จำนวนตรง; **ไม่ได้รันซ้ำ** (ห้ามรัน ircserv) | จำนวนตรง / ผลยังไม่ยืนยัน |
| ไทย UTF-8 relay | ไม่ได้รันซ้ำ (ห้ามรัน ircserv) | ยังไม่ยืนยัน |
| bind 0.0.0.0 (`IRC_VERIFY.md:189`) | `ft_irc/src/Server.cpp:53` `addr.sin_addr.s_addr = htonl(INADDR_ANY)` | **ตรง** — ข้อสังเกต: ข้อเสนอ `SO_BINDTODEVICE` ต้องแก้ซอร์สที่ห้ามแตะ; ทางที่ทำได้คือ firewall/namespace ของ WSL → ให้ T-08 ตัดสิน (ไม่บล็อก) |

### Code style (ไม่บล็อก ยกเว้นที่ระบุ)
- **O(n²) บนอินพุตไม่จำกัด** — `_iterObjects`/`_iterArrayEntries` + `_extractDelimited` (`floor-model.js:25-46,85-102`) — G-A22, **blocking** ผ่าน FX-68. comment ที่ผิด `:59-62`.
- **catch-all ซ่อนต้นเหตุ** — `floor-model.js:198-212` ทำให้บั๊กจริงกลายเป็น "unexpected internal error — …" (พบใน sweep: `${r.kind}` template กับค่าที่แปลงไม่ได้, `${lnk.from}`, `bad.push(..._scanNumbersInText(...))` spread 200k อาร์กิวเมนต์ → "Maximum call stack size exceeded"). เป็น safety net ที่ยอมรับได้ตามเกณฑ์ใหม่ แต่เทสต์ `assert.doesNotThrow` (`test_parser.mjs:572`) จึงผ่านเสมอโดยไม่แยก "ป้องกันแล้ว" กับ "ถูกกลบ".
- `Math.max(...array)` 4 จุด (`cub-parser.js:209`, `floor-model.js:304,531,606`) — G-A23.
- `buildFloorModel` แยกเป็น wrapper 15 บรรทัด + `_buildFloorModelInner` (`:215-297`, ~83 บรรทัด) — ยังเกิน ~40; บล็อกข้อความ 4 แบบ `:257-279` แยกเป็นตารางได้.

### สรุปสถานะ FX รอบ 4
| งาน | acceptance ตามที่เขียน | หมายเหตุ |
|---|---|---|
| FX-63 | **ผ่านตามตัวอักษร:** 24 เคส G-A18 ERR ไม่ throw สองฝั่ง; rect ใหญ่/Infinity ≤ 0.5 ms (≤ 50 ms); เทสต์สร้างอินพุตอัตโนมัติอยู่ในชุด (630 เคส); ผังจริง 5 ชุดผ่าน | output ไม่ครบ: ไม่มีไฟล์ conformance ใหม่ (ขอเคส G-A18 รวม `[0,0,100000000,100000000]`); เทสต์ไม่ assert `ok=false` และใช้เกณฑ์เวลา 1 s ไม่ใช่ 50 ms; ไม่มีเคส `[0,0,1e8,1e8]` ในตัวสร้าง → เพิ่มใน FX-66 (ไม่บล็อก). การรับประกัน "ไม่ throw/ไม่ค้าง" ไม่ครอบคลุมเส้นทางหน้าจริงทั้งหมด → FX-68 |
| FX-64 | ยกเลิกโดยผู้ใช้ 2026-11-28 | ตัวสแกนที่ FX-64 จะแก้ยังอยู่ และเป็นต้นเหตุ G-A22 |
| FX-65 | ไม่บล็อก (เหลือกฎฝั่ง Python ที่ตาราง §5.3 ยังเว้น) | ยังเปิด |

### ที่ยังไม่ได้ตรวจ (รอบ 5)
- G-A24 ยืนยันด้วย stub DOM ที่แปลงค่าแบบเบราว์เซอร์ ไม่ได้ยืนยันในเบราว์เซอร์จริง; G-A22 วัดใน Node (V8 เดียวกับ Chrome) ไม่ได้วัดในแท็บจริง.
- driver.py 68/68 และการทดสอบไทย UTF-8 ของ T-06 (ห้ามรัน ircserv) — ยืนยันได้เฉพาะจำนวนเคสและ checksum.
- sweep ยังใช้ `good.cub` แผนที่เดียว + `.cub` 9 แบบ; ไม่ได้ sweep `validate_building` (ฝั่ง JS ยังไม่มี — T-04d).
- `test_db_roles.py`/`test_store.py` เมื่อ `cheng_pg` หยุด; Firefox/Safari; `tests/test_tui.py`; `eval/`.

## Gate A — round 6 (2026-11-28, auditor อิสระ, ตรวจซ้ำหลัง FX-68 และ FX-69 รายงาน DONE)

**ผล: Gate A ผ่าน (PASSED)** — ผ่าน 6 / ล้ม 0 จาก 6 ข้อ; ข้อ 3 ตามเกณฑ์ที่ผู้ใช้ตัดสิน 2026-11-28 (เหมือนรอบ 5): (i) PASS, (ii) PASS, (iii) PASS, (iv) PASS. FX-68 ผ่าน acceptance ทุกข้อ (G-A22: 66 s → 25 ms; G-A23: 150k แถว 134 ms วาดได้; G-A24: ไม่ throw ทั้งใน Node และ Chrome headless จริง). FX-69 ผ่าน acceptance (2 อาการ × 3 ระดับ คืน `ok=False` ไม่ raise). **ไม่มีข้อล้มที่บล็อก** → Batch B เริ่มได้. พบข้อใหม่ที่ **ไม่บล็อก** 3 ข้อ (เหตุผลระบุทีละข้อ) → FX-70, FX-71, FX-72 ใน `docs/TASKS.md` หัวข้อ "Fix tasks จาก Gate A รอบ 6".

เงื่อนไข: branch `feat/database-container-setup`, ไม่มี commit, auditor ไม่แก้ source/เทสต์. Python 3.11.9 `./.venv/Scripts/python.exe` รันทีละไฟล์ `timeout 120` (ไม่รัน `tests/test_tui.py`). `docker ps -a` ตอนเริ่ม: `cheng_pg Up 45 hours (healthy) 127.0.0.1:5434->5432/tcp`, `xauusd_pg Up` — ไม่แตะทั้งคู่. ไม่เปิด server, ไม่รัน `ircserv`, ไม่ใช้ Chrome ของผู้ใช้ (headless + `--user-data-dir` แยกใน scratchpad). สคริปต์/ผล/ภาพอยู่ใน scratchpad `...\scratchpad\g6\` (`run_js.mjs`, `drive_js.py`, `run_py.py`, `analyze.py` + `analyze.txt` (จากรอบ 5), `probe6.mjs` (ใหม่ — แทน `hang_probe.mjs`/`cub_probe.mjs` ที่เรียก `buildFloorModel(raw)` ตรง ๆ ซึ่งพึ่งตัวสแกนที่ถูกถอด; รอบนี้ทุกเคสผ่าน `loadFloor` จริง), `override_py.py`, `fx69_probe.py` + `fx69_probe.txt`, `harness2.html`/`harness2.js` (Chrome จริง), `tests.txt`, `node_names.txt`, `viewer_light.png`, `viewer_dark.png`) — ไม่อยู่ใน repo.

| # | ข้อตรวจ | รอบ 5 | รอบ 6 |
|---|---|---|---|
| 1 | `tests/` เดิมเท่า BASELINE | PASS | **PASS** |
| 2 | เทสต์ใหม่ T-01..T-05 + FX ผ่านทั้งหมด (0 skipped) | PASS | **PASS** |
| 3 | (เกณฑ์ 2026-11-28) (i) ผังจริง (ii) conformance (iii) JS ไม่ throw/ค้าง (iv) render ตรง prototype | FAIL ((iii)) | **PASS** — (i) PASS, (ii) PASS, (iii) PASS, (iv) PASS |
| 4 | `Status`/`ProbeResult` ตรง AF §5.1–5.2 | PASS | **PASS** |
| 5 | ไม่มีไฟล์นอก scope | PASS | **PASS** |
| 6 | ไม่มี secret | PASS | **PASS** |

### ข้อ 1 — ชุดเทสต์เดิม → PASS
รันทีละไฟล์ `PYTHONIOENCODING=utf-8 timeout 120 ./.venv/Scripts/python.exe -m pytest "$f" -q -p no:cacheprovider -rs </dev/null` (ข้าม `tests/test_tui.py`) → ไฟล์เดิมรวม **293 passed / 3 failed / 2 skipped** = BASELINE (`docs/BASELINE.md:23`). ล้มเฉพาะชุดเดิม: `test_cli_commands.py:67` (`'summarize'` ไม่อยู่ใน handled), `test_mcp_client.py`, `test_search_mcp_server.py` (`ModuleNotFoundError: No module named 'mcp.server.fastmcp'` — mcp 2.x). ข้ามเฉพาะ `test_langchain_adapter.py` (`langchain_core`), `test_pydantic_agent.py` (`pydantic_ai`).

### ข้อ 2 — เทสต์ใหม่ → PASS (0 skipped)
| ไฟล์ | รอบ 5 | รอบ 6 |
|---|---|---|
| `tests/floormon/test_probes.py` | 40 | **40 passed** |
| `tests/floormon/test_lab.py` | 31 | **31 passed** |
| `tests/floormon/test_floor_validator.py` | 201 | **208 passed** (+7 FX-69 `:734-812`; ไม่มีบรรทัด SKIPPED ใน `-rs`) |
| `tests/floormon/test_store.py` | 19 | **19 passed, 0 skipped** (cheng_pg 5434) |
| `tests/floormon/test_db_roles.py` | 12 | **12 passed, 0 skipped** |
| `tests/floormon/viewer/test_viewer_static.py` | 20 | **20 passed** |
| `tests/providers/test_contract.py` | 31 | **31 passed** |
| `node --test tests/floormon/viewer/test_parser.mjs` | 734 | **tests 737 / pass 737 / fail 0 / skipped 0** |

Node 734 → 737 = +4 เทสต์ FX-68 (`test_parser.mjs:426-517`) −1 เทสต์ FX-58 "loadFloor: decimal in pos is rejected" ที่ถูกลบพร้อมเหตุผล (`:336-344` — ตัวสแกนถูกถอดตามทาง A; การตรวจรูปเขียนย้ายเป็นฝั่ง Python ผ่าน conformance 9 เคสที่ Python ยังต้องได้ `ok=false`). รวม Python **361 passed / 0 skipped** + Node **737 passed**.

### ข้อ 3 — เกณฑ์ 2026-11-28 → PASS

**(i) ผังจริงทุกไฟล์ผ่านสองฝั่ง → PASS** (`g6/real.py`, `g6/real.mjs`):
```
PY floormon/floors/office1              True errors 0 warn 4   | JS cub true model true rooms 14 devices 12 []
PY floormon/viewer/fixtures/office1     True errors 0 warn 4   | JS cub true model true rooms 14 devices 12 []
PY floormon/floors/building/f1|f2|f3    True errors 0 warn 4   | JS true/true rooms 2|1|1 devices 3|3|3 []
PY validate_building(building.json) -> ValidationResult(ok=True, errors=[], warnings=[])
```

**(ii) conformance เดิมผ่านสองฝั่ง → PASS; override `js_ok` 9 เคสมีเหตุผลจากการถอดตัวสแกนเท่านั้น.** 81 ไฟล์ (จำนวนเท่ารอบ 5; ไม่มีไฟล์ถูกลบ). ไฟล์ที่เปลี่ยนหลังรอบ 5 = 9 ไฟล์ (mtime 17:43:53) — ทุกไฟล์เพิ่มเฉพาะ `"js_ok": true`; `expected` ยังเป็น `ok:false` + `errors_contain` เดิม จึงฝั่ง Python ยังถูกบังคับเหมือนเดิม (`test_floor_validator.py:710-714` assert `py_result.ok == expected.ok` เสมอ; `js_ok` ใช้กับฝั่ง JS เท่านั้น; `test_parser.mjs:275` เช่นกัน). พิสูจน์ว่าแต่ละเคสต่างจากเอกสารที่ถูกต้องแค่ "รูปเขียนทศนิยม" (`g6/override_py.py`: Python บนข้อความดิบ แล้วบนเอกสารเดียวกันที่แปลง float ที่เป็นจำนวนเต็มเป็น int):
```
cells_1point0 / cells_integral_decimal   PY raw ok=False "cells entry must be [x, y] integers"   | PY normalized ok=True []
door_1point0                             PY raw ok=False "doors[0] x and y must be integers"     | PY normalized ok=True []
pos_1point0 / pos_exponent (1e0) / pos_integral_decimal / pos_pretty_1point0
                                         PY raw ok=False "pos must be [x, y] integers"           | PY normalized ok=True []
rect_1point0 / rect_integral_decimal     PY raw ok=False "rect must be [x0,y0,x1,y1] integers"   | PY normalized ok=True []
```
ทั้ง 9 เคสเป็นเคสรูปเขียนของ FX-54/FX-58 ล้วน (`1.0` หรือ `1e0` ในพิกัด 4 path) — ไม่มีเคสอื่นได้ `js_ok`. 7 เคส raw-text อื่นที่ไม่มี override (`name_with_escaped_pos`, `pos_1e400`, `pos_bigint`, `probe_extra_rect_float`, `room_extra_meta_pos_float`, `top_level_array`, `top_level_null`) ยังต้องตรงกันสองฝั่งและผ่าน. ไม่มีการคลายกฎอื่น.

**(iii) JS ไม่ throw/ไม่ค้างผ่าน `loadFloor` จริง → PASS.**
sweep 726 เคสของรอบ 5 (สคริปต์เดิม 3 ทาง, timeout 8 s/เคส, stub DOM แปลงค่าด้วย `String()` แบบเบราว์เซอร์):
```
raw   Counter({'ERR': 539, 'ok': 187})     noraw Counter({'ERR': 539, 'ok': 187})
page  Counter({'ERR': 538, 'ok': 188})     JS throw/hang/crash cases: 0       PY EXC: []
ช้าสุด: big_devices_50k_chain 817 ms; big_rooms_50k 549; big_doors_200k 519; big_cells_300k 147; อื่น ≤ 66 ms
(รอบ 5: HANG 3 เคส q_*_braces_200000; ตอนนี้ q_rooms_strs_many_brace_200000 4.6 ms)
```
G-A22/23/24 + probe ใหม่ผ่าน `loadFloor` (`g6/probe6.mjs`, process ละเคส, `timeout 60-90`):
```
pyvalid_decoy (meta.rooms "{"×n, Python รับ)  n=20k 31 ms | 200k 25 ms | 2M 37 ms   -> ok(rendered)   (รอบ 5: 200k = 66 134 ms)
pyvalid_decoy_doors                          200k 27 ms | 2M 41 ms                 -> ok(rendered)
rooms:["{"×n]                                20k 24 | 200k 35 | 2M 29 ms           -> ERR "rooms[0] must be an object"
devices:["{"×200k] 25 ms / doors:["["×200k] 22 ms                                  -> ERR (ข้อความ)
cub 15k/150k/300k/1.5M แถว × 3                62 / 134 / 256 / 1280 ms              -> ok(rendered)  (รอบ 5: 150k = RangeError)
cub กว้าง 1M 198 ms; cub 2000×2000 812 ms; cub binary 1 MB 26 ms (ERR)
hostile_name_down (ไม่มี name_en, name={"toString":1,"valueOf":1}) + setStatuses -> ok(rendered) | setStatuses ok
```
เวลา 10n/n ของเคสสตริงวงเล็บ ≤ 1.5× (acceptance ≤ ~10×). **ยืนยันในเบราว์เซอร์จริง** (Chrome headless, `g6/harness2.html` = `index.html` ของจริงที่ตัด CSP meta และให้ `fetch` คืน `office1` ที่แก้ห้องแรก แล้วเรียก `loadFloor` + `setStatuses({<ห้องแรก>:"down"})` + คลิกปุ่มธีม):
```
[none]    loadFloor resolved; banner=(hidden); setStatuses ok; kpiDown=1; alerts=1; labels=26; errors=[]
[hostile] loadFloor resolved; banner=(hidden); setStatuses ok; kpiDown=1; alerts=1; labels=26; errors=[]      <- G-A24 ปิดแล้ว
```
**ข้อมูลประกอบ (ไม่นับล้ม):** Python vs หน้าจริงต่างกัน 41 เคส — Python รับ/JS ปฏิเสธ 10 (`version=true`, `devices[].room=null`, `probe=[]|[1]`, NaN/Infinity — FX-65); Python ปฏิเสธ/JS รับ 31 (รูปเขียนทศนิยม 17 + ตัวสแกน decoy/escape 11 — ตามที่ตัดสินทาง A, BOM, ซ้อนลึก 1000/100000 ที่ตอนนี้ Python คืน ERR แทน crash).

**ข้อใหม่ที่ไม่บล็อก (iii)** — ไม่มีข้อใดทำให้ `loadFloor`/`setStatuses` throw หรือค้าง (เกณฑ์ (iii)); เหตุผลการจัดระดับอยู่ในแต่ละข้อ:

- **G-A26 (ไม่บล็อก → FX-70; ต้องปิดก่อน T-09) — ตารางแจ้งเตือน/อุปกรณ์ใช้ `room.name` ที่ไม่ผ่านการตรวจโดยตรง.** Chrome จริง:
  ```
  [noname]  (ห้องไม่มี "name" — AF §5.3 :194 ให้ name ไม่บังคับ) + setStatuses({room:"down"})
            setStatuses ok; banner="ข้อผิดพลาดในการวาดผัง: Cannot read properties of undefined (reading 'cls')";
            kpiDown=0; alerts=0; errors=["onerror:Uncaught TypeError: Cannot read properties of undefined (reading 'cls')"]
  [textobj] (name={"text":{"toString":1,"valueOf":1}}) -> banner "Failed to set the 'textContent' ...", kpiDown=0, alerts=0, onerror 1
  Node: number_name_devtable (name=101) -> ok(rendered) แต่ช่อง "ห้อง" ในตารางอุปกรณ์ว่าง
  ```
  **ต้นเหตุ:** `_makeRow` (`viewer.js:672-688`) ถือว่าทุกค่าที่ไม่ใช่ string เป็นออบเจ็กต์ `{text, cls}` (`:677`, `:681-682`) แต่ `_renderAlertTable` ส่ง `room.name` ดิบ (`:701`) และ `_renderDeviceTable`/alert ของอุปกรณ์ส่ง `_rooms.get(dev.room).name || dev.room` (`:707`, `:740`) → `undefined`/`null` = TypeError (render หยุดก่อน `_updateKpis` → KPI "ห้องล่ม" ค้างที่ 0 และตารางแจ้งเตือนว่างทั้งที่ห้องล่ม), ตัวเลข/อาร์เรย์ = ช่องว่าง. FX-68 output (c) ใส่ `_safeLabel` เฉพาะป้ายบนผัง (`:432`) ไม่ครอบตาราง และ fallback เป็น `""` ไม่ใช่ id ตามที่ output (c) ระบุ. นอกจากนี้ผู้เรียก `_render()` ตรง 2 จุดข้าม error boundary: ปุ่มธีม (`:819`) และคลิกแถวแจ้งเตือน (`:721`) → exception หลุดเป็น `onerror` (เห็นในผลข้างบน). **เหตุผลไม่บล็อก:** ไม่มีอะไรหลุดออกจาก `loadFloor`/`setStatuses` (ถูก `_safeRender` จับและแสดงแบนเนอร์ = ตรงตัวอักษรของ (iii)); สถานะห้องที่ไม่ใช่ `ok` มาจาก `setStatuses` ซึ่งยังไม่มีผู้เรียกจริงจนกว่า T-09 — ผังจริงทั้ง 5 ชุดมี `name` ครบ. แต่เมื่อ T-09 ต่อสถานะสด ห้องที่ไม่มี `name` (ถูกต้องตาม AF) จะทำให้ KPI/ตารางแจ้งเตือนผิดตอนที่ห้องล่มพอดี → ต้องปิดก่อน T-09.
- **G-A27 (ไม่บล็อก → FX-71; ควรปิดก่อน T-07/T-04d) — `validate_building` ยัง raise กับ building.json/floor ที่โครงสร้างผิดชนิด 31 รูปแบบ** (`g6/fx69_probe.txt`; รายละเอียดในหัวข้อ FX-69 ข้างล่าง). **เหตุผลไม่บล็อก:** การ crash ของ Python ไม่อยู่ใน (i)–(iv) (เหมือน G-A25 รอบ 5) และยังไม่มีโค้ดที่ทำงานจริงเรียก `validate_building` (T-07 server, T-04d หลายชั้น ยังไม่เริ่ม). รูปแบบที่ผู้ใช้เจอได้จริงที่สุด = floor ในตึกที่ลืมคีย์ `"cub"` → `PermissionError` แทนข้อความ → ผู้ใช้เลื่อนเป็น blocking ได้.
- **G-A28 (ไม่บล็อก → FX-72) — ความทนทานที่เหลือ + ช่องว่างของเทสต์/เอกสาร FX-68:** (a) `cub-parser.js:205` `errors.push(...mapErrors)` ยังเป็น spread → `.cub` ที่มีอักขระผิด ~200k ตัวได้ข้อความ "Maximum call stack size exceeded" แทนรายการ error (จับได้ ไม่ throw); (b) แบนเนอร์ error ไม่จำกัดความยาว — `cub_badchars 50000` → 2 138 928 อักขระ, `cells_malformed 300000` → 21 300 106 อักขระ ใน `textContent` (`viewer.js:187`, `:200` `errors.join("; ")`); ไม่ได้วัดเวลา layout ในเบราว์เซอร์; (c) O(n²) บนจำนวนอุปกรณ์: `_drawDevices` ตรวจชนป้ายด้วย `placed.some` (`viewer.js:490-492`, `:575`) และเรียก `_roomBounds` (วนทุก cell ของห้อง) ต่ออุปกรณ์ (`:504`, `:562`) — 2 000 / 20 000 / 50 000 อุปกรณ์ = 78 / 475 / 2 095 ms (ไม่มี WHY/benchmark); (d) เทสต์ FX-68 ไม่ครบ output (d): ไม่มีเคส `rooms:["{"×200000]`/`devices`/`doors` ผ่าน `loadFloor`, และ assertion `setStatuses` ของ G-A24 (`test_parser.mjs:513-516`) รันหลัง `_runLoadFloor` คืน stub เดิมที่ `textContent` ไม่แปลงค่า → ผ่านได้แม้บนโค้ดก่อนแก้ (ส่วน `loadFloor` ใน `_runLoadFloor` เป็น fail-first จริง); เกณฑ์อัตราส่วน `< 20` (`:469`) หลวมกว่า acceptance ~10×; (e) เอกสาร/comment ค้าง: AF §5.3 `:173` ("JavaScript must check the raw JSON text … Both sides reject") และ `:212-213` ("JS scans the raw JSON text on exactly these four paths") ขัดกับ `:217`; `viewer.js:167-168` (อ่าน raw "so buildFloorModel can enforce integer written form") และ `:176` ("parseCub can throw RangeError … Math.max spread") ไม่จริงแล้ว; พารามิเตอร์ `rawJson` ไม่ถูกใช้ (`floor-model.js:12-13,33`). **เหตุผลไม่บล็อก:** (a)(b) เกิดเฉพาะไฟล์ที่ Python ปฏิเสธ (server ส่งเฉพาะผังที่ผ่าน — T-07) และมีขนาดผิดปกติ; (c) สำนักงานจริงมีอุปกรณ์หลักสิบ–ร้อย (office1 = 12) — 50 000 ยังวาดเสร็จใน ~2 s; (d)(e) ไม่กระทบพฤติกรรม.

**(iv) หน้าจริงวาด office1 ตรง prototype → PASS.** คำสั่งเดียวกับรอบ 4/5 (`--user-data-dir=<scratchpad>\g6\prof`). `cmp g5/viewer_light.png g6/viewer_light.png` และ `…dark…` → **byte-identical** (sha256 light `f983cd68…5d2`, dark `1d550860…ddd`) กับรอบ 5 ซึ่ง byte-identical กับรอบ 4 ที่เทียบ prototype แล้ว. ดูภาพยืนยัน: 14 ห้อง, ป้ายอังกฤษ, ประตูเหลือง, บันไดลายเขียว, legend "Device icons" ในหัวการ์ด, อุปกรณ์ 12 ตัว, KPI 0/0/0/12. ตรง acceptance FX-68 "ภาพ headless office1 light/dark ไม่เปลี่ยนจากรอบ 5".

### ข้อ 4 — Status / ProbeResult → PASS
ไม่มีไฟล์ใน `floormon/probes|lab|store` ใหม่กว่ารอบ 5 (`find -newer docs/AUDIT.md`); `floormon/probes/base.py:22-28` `Status` = `OK/WARN/DOWN/UNKNOWN`.

### ข้อ 5 — scope → PASS
`find . (ไม่รวม .venv/.git/__pycache__/.pytest_cache/node_modules) -newer docs/AUDIT.md` (AUDIT รอบ 5 แก้ล่าสุด 2026-11-28 17:32:52) → 17 ไฟล์:

| path | งาน | scope |
|---|---|---|
| `floormon/viewer/floor-model.js`, `cub-parser.js`, `viewer.js` | FX-68 | ✓ |
| `tests/floormon/viewer/test_parser.mjs` | FX-68 | ✓ `tests/floormon/viewer/**` |
| `tests/floormon/conformance/` 9 ไฟล์ (`*_1point0`, `*_integral_decimal`, `pos_exponent`, `pos_pretty_1point0`) | FX-68 | ✓ `tests/floormon/conformance/**` |
| `floormon/floors/validator.py` | FX-69 | ✓ |
| `tests/floormon/test_floor_validator.py` (`:705-714` js_ok, `:715-812` FX-69) | FX-68 + FX-69 | ✓ ทั้งสองงานมีไฟล์นี้ใน scope |
| `docs/ARCHITECTURE_FLOORMON.md` (§5.3 `:217`) | FX-68 (architect) | ✓ |
| `docs/TASKS.md` | session หลัก/workers | ตามธรรมเนียม ✓ |

ไฟล์ tracked ของผู้ใช้ 8 ไฟล์ (`git status` ` M`) ไม่มีไฟล์ใดใหม่กว่ารอบ 5.

### ข้อ 6 — secret → PASS
สแกน 17 ไฟล์ข้างบนด้วย pattern (`sk-…`, `sk-ant-`, `AKIA…`, `ghp_…`, `BEGIN … PRIVATE`, `xox[bp]-`, `AIza…`, DSN `postgres(ql)://user:pw@`) → **0 hit**; ค้นค่าจริงของทั้ง 16 ไฟล์ใน `deploy/db/secrets/` แบบ fixed-string → **0 hit** (ไม่พิมพ์ค่า); `git status --ignored deploy/db/secrets` → `!!`.

### FX-68 — acceptance ทีละข้อ
| ข้อ acceptance | หลักฐาน | ผล |
|---|---|---|
| `meta.rooms` `{`×200000 (Python รับ) ผ่าน `loadFloor` ≤ 1 s ไม่ reject → วาดได้/แสดง error | 25 ms ok(rendered); 2M = 37 ms | **PASS** |
| `rooms`/`devices`/`doors` สตริงวงเล็บ 200000 → แสดง error | 35 / 25 / 22 ms, ERR พร้อมข้อความ | **PASS** |
| `.cub` 150000×3 (`1N1` แถว 2) + floor.json ที่ Python รับ → วาดได้/แสดง error | 134 ms ok(rendered); `cub-parser.js:210` และ `floor-model.js:112,340,416` ใช้ `reduce`; `viewer.js:180-185` try/catch | **PASS** |
| ห้องไม่มี `name_en` + `name` hostile แล้ว `setStatuses({a:"down"})` ไม่ throw | Node probe + Chrome จริง `[hostile]` errors=[] | **PASS** |
| เวลา 10n ≤ ~10× n (สตริงวงเล็บ) | 20k→200k: 24→35 ms; 200k→2M: 35→29 ms | **PASS** |
| ผังจริง 5 ชุดผ่าน | ข้อ 3 (i) | **PASS** |
| ภาพ headless light/dark ไม่เปลี่ยนจากรอบ 5 | byte-identical | **PASS** |
| output (a) ทาง A: ถอดตัวสแกน + AF §5.3 | `floor-model.js` ไม่มีนิยาม `_scanCoordLiterals`/`_extractDelimited`/`_iterObjects` (`grep` พบเฉพาะ comment `:10`); AF `:217` | **PASS** (เอกสารส่วนเก่า `:173`, `:212-213` ค้าง → FX-72) |
| output (c) ป้ายห้อง: string เท่านั้น มิฉะนั้นใช้ id | `_safeLabel` (`viewer.js:246-251`) แปลงเป็น `""` ไม่ใช่ id; ตารางไม่ได้ป้องกัน | **บางส่วน** → FX-70 |
| output (d) เทสต์ Node ผ่าน `loadFloor` ทุกเคสในอาการ | 4 เทสต์ (`test_parser.mjs:426-517`); ขาดเคส rooms/devices/doors; assertion setStatuses ไม่ fail-first | **บางส่วน** → FX-72 |

### FX-69 — acceptance + sweep "ไม่ raise"
**acceptance → PASS** (`g6/fx69_probe.py` Part A):
```
floor nested array depth 900       ok=True              | 1000 / 100000 / 1000000 -> ok=False "JSON too deeply nested (exceeds Python recursion limit)"
floor nested object depth 5000     ok=False (same)      | floor invalid UTF-8 -> ok=False "cannot decode as UTF-8: …"
floor UTF-16 / NUL bytes / BOM / 5000-digit int -> ok=False พร้อมข้อความ (ไม่ raise)
building.json depth 100000 / invalid UTF-8            -> ok=False "building.json: …"
floor-in-building depth 100000 / invalid UTF-8        -> ok=False "floor level 1: f1.floor.json: …"
building baseline ok=True; ผังจริง 5 ชุด + validate_building ok (ข้อ 3 (i)); test_floor_validator.py 208 passed 0 skipped
```
helper เดียว `_read_json_file` (`validator.py:710-732`) ใช้ทั้ง 3 จุด (`:779`, `:823`, `:858`) ตาม output.

**sweep เพิ่ม (ตามคำขอ "ไม่ raise เลย") → ยัง raise 32 รูปแบบ → FX-71 (ไม่บล็อก — เหตุผลใน G-A27):**
```
validate_floor(cub_path=<directory>, …)            RAISE PermissionError @ pathlib.py:1044   (validator.py:761 ใช้ exists() แล้ว :59 read_text)
building.json top-level [] / null / "x" / 2         RAISE AttributeError 'list' object has no attribute 'get' @ validator.py:827
floors=[1] / [null]                                 RAISE AttributeError @ :842
floors[0].level=[1] / {}                            RAISE TypeError unhashable @ :871
floors[0].floor=5 / ["x"]                           RAISE TypeError WindowsPath / int @ :850
connectors={} / [1] / [null] / "x"                  RAISE AttributeError @ :902
connectors[0].ends=5 / [1,2]                        RAISE TypeError no len() @ :909 / AttributeError @ :915
connectors[0].ends[0].pos=["a","b"] / [1.5,2]       RAISE TypeError @ :242 / :247 (_is_walkable)
connectors[0].ends[0].level=[1]                     RAISE TypeError unhashable @ :917
links={} / [1] / [null]; links[0].from=["x"] / {}   RAISE AttributeError @ :940 / TypeError unhashable @ :942
floor-in-building json=[] / null                    RAISE AttributeError @ :863
floor-in-building "cub"=5 / "" / "." (หรือไม่มีคีย์ cub)  RAISE TypeError @ :864 / PermissionError (cub_path = โฟลเดอร์)
floor-in-building devices+={"id":["x"]}; links=[1]  RAISE TypeError unhashable @ :878 / AttributeError @ :956
(ไม่ raise: floors={}, floor="..", floor มี NUL, pos=[1e9,-5], rooms+={"id":{}}, devices={}, rooms="x"; pos=[true,1] -> ok=True)
```
**ต้นเหตุ:** FX-47/FX-59 ทำ guard ชนิดข้อมูลให้ `_validate_floor_json` (ระดับชั้น) แต่ `validate_building` (`validator.py:797-…`) ยังเรียก `.get`/`len`/ใช้เป็น dict key/`Path /` กับค่าที่ไม่ได้ตรวจชนิด; `fdata.get("cub", "")` ทำให้ไม่มีคีย์ `cub` = path ของโฟลเดอร์ แล้ว `exists()` (ไม่ใช่ `is_file()`) ปล่อยให้ `read_text` บนโฟลเดอร์; ชุด conformance และ sweep ทั้งหมดเป็นระดับ floor ไม่มี building.json ผิดรูป.

### Code style (ไม่บล็อก)
- O(n²) บนจำนวนอุปกรณ์ใน `_drawDevices` (`viewer.js:490-492`, `:504`, `:562`) ไม่มี benchmark/WHY — FX-72 (c).
- `_makeRow` (`viewer.js:672-688`) แยกชนิดด้วย `typeof c === "string"` ทำให้ค่าผู้ใช้ที่ไม่ใช่ string ถูกตีความเป็นออบเจ็กต์ภายใน — FX-70.
- comment ค้าง/พารามิเตอร์ไม่ใช้ — FX-72 (e).
- `_buildFloorModelInner` (`floor-model.js:53-101`) ~49 บรรทัด อ่านจบในรอบเดียวได้ (ดีขึ้นจากรอบ 5 ~83 บรรทัด).

### ที่ยังไม่ได้ตรวจ (รอบ 6)
- แบนเนอร์ error ยาว 2–21 MB: วัดเฉพาะใน Node (เวลาสร้างสตริง) ไม่ได้วัด layout ในเบราว์เซอร์จริง.
- sweep 726 เคสและ `probe6.mjs` ใช้ stub DOM ใน Node; ยืนยันในเบราว์เซอร์จริงเฉพาะ 4 เคส (`harness2`: none / hostile / noname / textobj). headless ด้วย `--virtual-time-budget` + `fetch` ไฟล์ให้ผลไม่สม่ำเสมอ จึงใช้ `harness2.js` ที่ฝังข้อมูลและ import แบบ static.
- driver.py 68/68 และการทดสอบไทย UTF-8 ของ T-06 (ห้ามรัน ircserv) — ไม่ได้ตรวจซ้ำรอบนี้.
- `test_db_roles.py`/`test_store.py` เมื่อ `cheng_pg` หยุด; Firefox/Safari; `tests/test_tui.py`; `eval/`.

## Gate B — round 1 (2026-11-28, auditor อิสระ)

เงื่อนไข: branch `feat/database-container-setup`, ไม่มี commit, auditor ไม่แก้ source/เทสต์. Python 3.11.9 `./.venv/Scripts/python.exe` รันทีละไฟล์ `timeout 120` (ไม่รัน `tests/test_tui.py`), `node --test` ทีละไฟล์ (Node v24.15.0). `docker ps -a` ตอนเริ่ม: `cheng_pg Up 2 days (healthy) 127.0.0.1:5434->5432/tcp`, `xauusd_pg Exited` — ไม่แตะทั้งคู่. **ไม่รัน `ircserv`** (ใช้ FakeIRCServer ของ `tests/floormon/test_e2e_gate_b.py:64` แทน). server ทุกตัวที่ auditor เปิด bind `127.0.0.1` พอร์ตสุ่ม อายุไม่กี่วินาที และหยุดแล้ว (ตรวจท้ายรอบ: `netstat` ไม่มี LISTEN ค้าง, ไม่มี `chrome.exe`/`python.exe` ที่ command line อ้าง scratchpad, `wsl pgrep ircserv` ว่าง, `git status` ไม่มีไฟล์ใหม่ใน repo รวมทั้ง `sim_state.json`). Chrome headless ใช้ `--user-data-dir` ใน scratchpad เสมอ. สคริปต์/ผลดิบอยู่ใน scratchpad `gb/` (ไม่อยู่ใน repo): `cascade_probe.py/.txt`, `real_entry.py/.txt`, `composed_e2e.py` + `composed_cli.txt`/`composed_inproc.txt`, `statefile_probe.py/.txt`, `offline_probe.py/.txt`, `latency.py/.txt`, `sec_probe.py/.txt`, `replay_probe.py/.txt`, `fx70_probe.py/.txt`, `fx71_probe.py/.txt`, ภาพ `*.png`.

**ผล: Gate B = CLOSED (ไม่ผ่าน).** blocking 3 ข้อ (FX-73, FX-74, FX-75) — ทั้งหมดผู้ใช้เจอได้ตรงๆ บนผัง office1 จริง: (ก) `python -m floormon.lab down sw-core` ไม่มีผลต่อระบบที่กำลังรันเลย และ entry point จริงไม่ได้ต่อ viewer/collector/บอท; (ข) จำนวน incident/ข้อความ `#alerts` ขึ้นกับลำดับการ probe — cascade เดียวกันได้ 1 หรือ 12 ข้อความ, ห้องล่มทั้งห้องได้ข้อความต่อเครื่อง; (ค) viewer แสดง "ปกติ" ค้างทั้งตอนออฟไลน์และตอนเปิดหน้าหลังเกิดเหตุ.

### ข้อ 1 — end-to-end บน lab → FAIL (blocking)

**1a. `tests/floormon/test_e2e_gate_b.py` → 10 passed** แต่ไม่ได้ทดสอบสิ่งที่ข้อ 1 ถาม: ไม่เรียก lab CLI (สั่ง `sim_probe.mark_down("sw-core")` ในโปรเซสเดียวกัน `:388`, `:763`), ประกอบ server/runtime/บอทเองในเทสต์ (`:325-363`) ไม่ใช้ entry point จริง, ไม่มี viewer, และเคส office1 probe แค่ `device_ids=["sw-core"]` (`:752-758`) ไม่ใช่ cascade.

**1b. entry point จริง `python -m floormon.server.run`** (`FM_DEV_STUB_AUTH=1`, `FM_SERVER_PORT=<สุ่ม>`, `gb/real_entry.txt`):
```
GET /health -> 200
GET /viewer/index.html?floor=office1 -> 404      # run.py:35 create_app() ไม่ส่ง viewer_dir
GET /floors/office1.cub -> 404                   # ไม่ส่ง floors_dir -> route ไม่ถูกสร้าง (app.py:192)
WS Origin http://127.0.0.1:<port เดียวกัน> -> HTTP 403   # allowlist = public_base_url ค่าเริ่มต้น :8765 เท่านั้น (app.py:127,171-175)
WS Origin http://127.0.0.1:8765 -> snapshot floor={} statuses=[]
lab CLI `down sw-core` rc 0 -> events ภายใน 6 s: []   # ไม่มี collector runtime ใน run.py เลย
```
ไม่มีโค้ดผลิตใดเรียก `CollectorRuntime`/`BusBotAdapter`/`IRCBot` (grep: มีแค่ใน `tests/floormon/test_e2e_gate_b.py`).

**1c. auditor ประกอบชิ้นส่วนจริงเอง** (`create_app(viewer_dir, floors_dir, public_base_url=<พอร์ตจริง>)` + `CollectorRuntime.from_scenario` 12 อุปกรณ์ office1 + `BusBotAdapter` + `IRCBot` -> FakeIRC; `run_loop(0.5 s)`; ภาพจาก Chrome headless ผ่าน CDP 1440×1250 — `--virtual-time-budget=6000` อย่างเดียวจบใน ~1.3 s จริงก่อน event มาถึง จึงใช้ CDP รอเวลาจริง 4 s):
```
MODE cli   : lab CLI `python -m floormon.lab down sw-core --scenario <scratch>` rc 0
             runtime statuses sw-core: OK ; DOM kpiOk=12 "ปกติทั้งหมด" ; #alerts PRIVMSG = 0 ; open incidents = []
MODE inproc: runner.mark_down("sw-core") ในโปรเซสเดียวกัน (ข้าม CLI)
             DOM {"kpiOk":"11","summary":"ล่ม/หาย 1 รายการ","alerts":["sw-coreSTOREล่ม-"]} ; #alerts PRIVMSG = 1
             "[INCIDENT 88f90980-...] Upstream device sw-core DOWN — 11 downstream device(s) affected ..."
             หน้าเปิดใหม่หลัง sw-core DOWN: {"kpiOk":"12","summary":"ปกติทั้งหมด","alerts":[]}
```
ภาพ: `gb/inproc_gb2_live_down.png` (sw-core สีแดง, แจ้งเตือน 1), `gb/cli_gb2_live_down.png` (ทุกเครื่องเขียว), `gb/inproc_gb3_after_reload.png` (เขียวทั้งหมดทั้งที่ sw-core DOWN).
**ต้นเหตุ CLI ไม่มีผล** (`gb/statefile_probe.txt`): CLI เขียน `sim_state.json` = `{"sw-core": false}` แล้ว แต่ runtime 3 รอบยัง `OK` และ `runner overrides in memory: {}` — `ScenarioRunner` อ่าน state ครั้งเดียวตอนสร้าง (`floormon/lab/runner.py:63`) และ `build_probe` ใช้สำเนาในหน่วยความจำ (`:129-132`); docstring `floormon/runtime.py:22-23`, `:190-192` อ้างว่าอ่านไฟล์ทุกรอบ — ไม่จริง. นอกจากนี้ `run_once` สร้าง SimProbe ใหม่ทุกรอบ (`runtime.py:191-192`) -> index ของ timeline รีเซ็ตเป็น 0 ทุกรอบ -> scenario แบบ timeline ไม่เดินเลย (C5 ข้างล่าง: `core_switch_down.json` 6 รอบ = 0 event).

**1d. CASCADE บน office1 จริง** (`gb/cascade_probe.txt`; CollectorRuntime + Analyzer + Bus จริง, store = `_StubStore` ของชุดเทสต์, นับสิ่งที่บอทจะโพสต์ = incident_opened/updated/closed ตาม `bot.py:335-366`):
```
C1 ทั้ง 12 เครื่องล่ม, probe sw-core ก่อน (ลำดับในไฟล์)   -> incident_opened 1 (root sw-core, affected 12); #alerts 1       PASS
C2 ทั้ง 12 เครื่องล่ม, probe sw-core ทีหลัง              -> incident_opened 12; #alerts 12; open 9:
   [('srv-01',1),('ap-meet',1),('prn-off',1),('show2',2),('cam-01',1),('pc-srv',1),('lobby',3),('pc-meet2',1),('sw-core',12)]   FAIL
C3 lab down sw-core อย่างเดียว                           -> 1 incident root sw-core; #alerts 1                           PASS
C4 ห้อง lobby (pc-acc1, pc-acc2, ap-lobby) ล่ม, sw-core ปกติ -> incident_opened 3 (pc-acc1, pc-acc2, lobby); #alerts 3;
   store: pc-acc1/pc-acc2 'closed' โดยไม่มี incident_closed event                                                     FAIL
C5 core_switch_down.json ผ่าน from_scenario 6 รอบ         -> 0 event (timeline ไม่เดิน — 1c)                               FAIL
C6 อุปกรณ์ของ core_switch_down ทั้งหมด `lab down` บน office1 -> 5 incidents/5 ข้อความ
   (sw-meeting, sw-acct, ap-meeting-1, pc-acct-1 ไม่มีใน office1)                                                     FAIL (ข้อมูล lab)
```
**ต้นเหตุ C2/C4** (`floormon/analyzer/engine.py`): ตัดสินทันทีทีละ event — ลูกที่ล่มก่อนต้นทางเข้าทาง room check/standalone (`:244-259`) เปิด incident ต่อเครื่อง; เมื่อต้นทางล่มทีหลัง `_open_incident` (`:383-398`) แค่เขียนทับ mapping ไม่ปิด/รวม incident เดิม; room check ยังไม่ถึง threshold สำหรับ N-1 เครื่องแรก (`:299-301`) จึงตกไป standalone แล้วปิดเงียบด้วย `update_incident(status="closed")` (`:326-329`) โดยไม่ส่ง `incident_closed`. C1 ผ่านเพราะ runtime probe ทีละเครื่องตามลำดับใน floor.json (`runtime.py:194-195`) — แต่ T-07 output บังคับ probe พร้อมกันแบบจำกัดจำนวน (AF §5.28) ซึ่งทำให้ลำดับสุ่ม และบนเครือข่ายจริงลูกตอบช้า/ล้มก่อนสวิตช์ได้. เทสต์ไม่จับเพราะตรวจแค่ incident ที่ยัง `open` ใน store ไม่ตรวจ event ที่ส่งออก (`tests/floormon/test_analyzer.py:297-310`, `test_e2e_gate_b.py:840-856`).

**1e. ห้องล่มโดยไม่มีต้นทางร่วม -> 1 room-level incident:** `test_room_incident_no_shared_upstream` ผ่าน (`open` = 1, root `lab-a`) แต่บน bus มี `incident_opened` 2 ครั้ง (pc-lab1 ก่อน แล้ว lab-a) — กลไกเดียวกับ C4. **FAIL** (acceptance T-07 "ห้องล่มทั้งห้องไม่สร้าง alert ต่อเครื่อง" ไม่ผ่าน).

### ข้อ 2 — golden messages ตรงกันทั้งสามฝั่ง -> FAIL (ไม่บล็อก Gate B; ต้องปิดก่อนส่วนแชทของ T-09 -> FX-76)

ทั้งสามชุดอ่าน `tests/fixtures/golden/protocol_v1.json` จริง แต่ assert กับผลจริงไม่ครบ:

| ฝั่ง | assert ผลจริงกับ golden | ตรวจแค่ golden กับตัวเอง |
|---|---|---|
| server | snapshot keys (`test_protocol_golden.py:341-355`), error keys + code (`:357-371`), incident_opened keys ใน e2e (`test_e2e_gate_b.py:431-434`) | event wrapper (`test_protocol_golden.py:373-389` — docstring ยอมรับว่า "validates the golden file itself"); `status_changed` สดไม่เทียบ golden |
| viewer (`test_net.mjs`) | `hello.v`/`hello.kind` (`:185-196`) | ข้อความที่ป้อนให้ net.js เป็น literal เขียนมือ ไม่ใช่ `GOLDEN.snapshot`/`GOLDEN.event_status_changed` (`:198-278`); `:238-243`, `:507-529` ตรวจ golden กับตัวเอง |
| gateway | **ไม่มี** | `test_golden_incident_opened_shape` (`test_irc_gateway_live.py:561-598`) ตรวจแค่ไฟล์ golden; ไม่มีเทสต์ gateway/บอทใดเทียบ golden |

**contract diff** (AF §5.5 `ARCHITECTURE_FLOORMON.md:255-257`: ทุกข้อความมี `v:1`; C->S `chat_send{channel,text}`; S->C `chat_msg{channel,nick,text,ts}`, `error{code,msg}`): gateway รับ `{"action":"chat_send",...}` (`floormon/irc/gateway.py:385-399`), ส่ง `{"type":"chat_msg","channel","nick","text"}` ไม่มี `v`/`kind`/`ts` (`:458-465`) และ `{"type":"error",...}` ไม่มี `v`/`kind` (`:403-430`); server ใช้ `kind == "chat_send"` (`floormon/server/app.py:463-467`) — ข้อความเดียวกันสองรูปแบบ. golden ไม่มี chat_send/chat_msg เลย. ไม่บล็อกเพราะยังไม่มีแผงแชท (ผู้ใช้เลื่อน) จึงยังไม่มีผู้ใช้เจอ; แต่ chat.js ที่ทำตาม golden/AF จะคุยกับ gateway ไม่ได้ทุกข้อความ.

### ข้อ 3 — checksum `ircserv` -> PASS
`sha256sum vendor/ircserv/ircserv` = `09cbec1e9eb6e6edd7a8e23fc837c155943ff22432a01a5182df741f0b563995` = `vendor/ircserv/ircserv.sha256` = `docs/IRC_VERIFY.md:72` = ค่าที่ round 5 ตรวจ. `test_irc_bot.py::test_b10_ircserv_checksum_unchanged` ผ่าน.

### ข้อ 4 — เทสต์เดิม + เทสต์ใหม่ -> PASS
- เดิม (`tests/test_*.py` ยกเว้น `test_tui.py`): **293 passed / 3 failed / 2 skipped** = BASELINE; ล้ม 3 ตัวตรงชื่อเดิม (`test_cli_commands::test_tui_handles_every_command_without_asking_model`, `test_mcp_client::test_connect_list_and_call`, `test_search_mcp_server::test_search_server_exposes_tools`); skip 2 = `test_langchain_adapter`, `test_pydantic_agent`.
- ใหม่ Python (`-rs`, ไม่มีบรรทัด SKIPPED): analyzer 15, bandwidth 36, db_roles 12, e2e_gate_b 10, floor_validator 308, irc_bot 10, irc_gateway 24, irc_gateway_live 10, irc_split 42, lab 31, netcheck 48, probes 40, protocol_golden 18, server 36, store 19, viewer_static 20, providers/contract 31 = **710 passed, 0 failed, 0 skipped** (DB จริง `cheng_pg` — store/db_roles ไม่ skip).
- Node: `test_net.mjs` 20/20, `test_parser.mjs` 743/743, skipped 0.
- หมายเหตุ: ผ่านทั้งหมดแต่ไม่จับ FAIL ข้อ 1 — ช่องว่างเทสต์อยู่ใน FX-73/74/75.

### ข้อ 5 — scope -> FAIL (ต่ำ, ไม่บล็อก -> FX-81)
ไฟล์ที่เปลี่ยนหลัง Gate A round 6 (mtime > 2026-11-28 18:05) เทียบ whitelist — อยู่ใน scope: netcheck/** + `anomaly_*.json` (T-10), bandwidth/** + `bandwidth_*.json` (T-11; JSON แทน YAML ตามมติ session lead), `floormon/irc/**` + `test_irc_*.py` (T-08), `bus.py`/`server/**`/`analyzer/**`/`t07_fm_outbox.sql`/`engine/rules.py` (+`decide_probe_result`, `find_root_device` เท่านั้น — `git diff`)/`engine/thresholds.py` (+`probe_down_consecutive_min` เท่านั้น)/`test_server.py`/`test_analyzer.py`/`test_protocol_golden.py`/`MEASUREMENTS.md` แถว M-9 (T-07), `viewer.js` + `test_parser.mjs` (FX-70), `validator.py` + `test_floor_validator.py` + AF §5.3b (FX-71), `net.js`/`index.html`/`test_net.mjs` (T-09). **นอก whitelist ทุก task:** `floormon/runtime.py`, `floormon/origin.py`, `tests/floormon/test_e2e_gate_b.py`, `tests/fixtures/golden/protocol_v1.json`, `requirements.txt` (+`websockets>=12`), `docs/ARCHITECTURE_FLOORMON.md` §5.5 (Origin rule — T-08 DONE note บอกว่า worker แก้เอง; AF เป็นของ architect). **"wiring task" ที่ผู้สั่งงานระบุ (รวม scope ขยายไป `floormon/analyzer/engine.py` เพื่อแก้ลำดับ link-vs-room) ไม่มีรายการใน `TASKS.md`** — ตรวจกับ whitelist ไม่ได้; ตัว `engine.py` เองอยู่ใน `analyzer/**` ของ T-07 อยู่แล้ว. ไฟล์ tracked ของผู้ใช้ (`.env.example`, `ai/brain.py`, `cheng.py`, `cheng_tui.py`, `tests/test_brain_remote.py`, `tests/test_tui.py`) mtime ก่อน Batch B — ไม่ถูกแตะ.

### ข้อ 6 — MEASUREMENTS มาจากการรันจริงและรันซ้ำได้ -> FAIL (ไม่บล็อก -> FX-79)
- **M-8 -> PASS:** `docker stats cheng_pg --no-stream` รันซ้ำได้; auditor รันซ้ำ = `51.12MiB / 256MiB 19.97%` (บันทึก 41 MiB / 16% — ลำดับเดียวกัน).
- **M-9 -> FAIL:** (i) ไม่มี harness ใน repo ที่วัดค่านี้ (grep `monotonic|latency` ใน `tests/floormon`, `floormon/server`, `runtime.py` = มีแค่ helper รอเงื่อนไข) และไม่มีผลดิบ — "<10 ms" ตรวจซ้ำไม่ได้; (ii) auditor วัดทางเดียวกันบน socket จริง (uvicorn 127.0.0.1 + websockets client, `gb/latency.txt`): `bus.publish -> WS recv` n=50 **median 111.11 ms, max 119.34 ms** — ไม่ตรง "<10 ms" (ค่าเดิมน่าจะมาจาก TestClient ในโปรเซส); (iii) M-9 วัดแค่ publish->send ไม่ใช่ "ล่ม -> event ออก" ตาม acceptance T-07: กฎล้ม 2 ครั้งติด × `run_loop(interval_sec=30.0)` ค่าเริ่มต้น (`runtime.py:199`) = 30–60 s; วัดที่ interval 1.0 s ได้ **1.66 / 1.32 / 1.93 s** (3 รอบ, = 1–2 × interval) — ข้อสรุป M-9 "เป้าหมาย ~5 วินาที AF §11 ทำได้บน lab" ไม่จริงสำหรับค่าเริ่มต้น.

### Acceptance ราย task (Batch B + FX-70/71)

| task | ข้อ | ผล | หลักฐาน |
|---|---|---|---|
| T-07 | switch ล่ม -> 1 incident root=switch | **FAIL** (ขึ้นกับลำดับ) | C1 ผ่าน / C2 12 incidents |
| T-07 | ห้องล่มทั้งห้องไม่สร้าง alert ต่อเครื่อง | **FAIL** | C4 3 ข้อความ, 1e |
| T-07 | moving ถูกระงับ; device_lost รวม incident | PASS ระดับ analyzer / ไม่ต่อ ingest | `test_analyzer.py:158-222`; `/ingest/events` publish ลง bus ตรง (`app.py:401-403`) และ analyzer ไม่ได้ subscribe bus -> device_lost จาก collector ไม่ถึง analyzer |
| T-07 | alert ผ่าน outbox (kill->restart ส่งครั้งเดียว) | **FAIL** | `test_server.py:193-232` ทดสอบ list ในเทสต์เอง ไม่เรียกโค้ดผลิต; ไม่มีโค้ดใดอ่าน/เขียน `fm_outbox` (grep); runtime publish ตรง (`runtime.py:328-336`); `Analyzer.rebuild_cache` ไม่มีผู้เรียก -> รีสตาร์ทระหว่างเหตุ = incident ซ้ำ (อ่านจากโค้ด) |
| T-07 | คิว/WS มีขอบเขต, client ช้าถูกตัด, 100 อุปกรณ์ | PASS | `test_server.py:143-191` |
| T-07 | `/ingest/events` กุญแจ+schema+rate limit; `arp_table` | PASS มีข้อบกพร่อง | `ingest.py:28-35`; replay ได้ — ดูความปลอดภัย |
| T-07 | version mismatch -> error + ตัด | PASS | `test_protocol_golden.py`, `test_server.py:446` |
| T-07 | WS หลุดแล้วต่อใหม่ได้ snapshot ใหม่ | **FAIL (เนื้อหา)** | snapshot `statuses: []` เสมอ: `PgStore` ไม่มี `list_device_statuses` (`app.py:428` เรียกผ่าน `hasattr`), runtime ไม่เคยเรียก `upsert_device_status` |
| T-07 | เวลา "ล่ม -> event" ใน MEASUREMENTS | **FAIL** | ข้อ 6 |
| T-07 | CSP header | PASS | `app.py:56-76`; WS ภายใต้ CSP ของหน้า (`index.html` meta) ทำงานใน Chrome (inproc) |
| T-07 | proxy marker / `public_base_url` | PASS บางส่วน | marker (`app.py:79-101`, `test_server.py:262`); แต่ `run.py` ไม่ส่ง `public_base_url`/พอร์ต -> Origin same-port 403 (1b) ขัด AF §5.5 `:258` ที่ให้รับ `http://127.0.0.1:<port>` |
| T-07 output | probe พร้อมกันแบบจำกัดจำนวน + `DeviceResolver.resolve` ก่อน probe | **FAIL** | `runtime.py:194-195` ทีละเครื่อง; grep `DeviceResolver|Semaphore|gather` ใน `floormon/` = ไม่มี |
| T-08 | ตัวตัด UTF-8 property test | PASS | `test_irc_split.py` 42 |
| T-08 | บอทโพสต์ `#alerts` | PASS | 1c inproc: PRIVMSG 1; `bot.py:166-168` ตัดผ่าน `split_utf8` |
| T-08 | ผู้ใช้ทั่วไปเขียน `#alerts` ไม่ได้ (+m) | PASS ฝั่ง gateway / ยังไม่ยืนยันกับ ircserv | `test_g7`; `bot.py:201` ส่ง `MODE #alerts +m` — ผลบน ircserv จริงไม่ได้ตรวจ (ห้ามรัน) |
| T-08 | ปฏิเสธไม่มี session / แผนกไม่ตรง; `!approve` ไม่มีผล; checksum | PASS | `test_irc_gateway.py:304`, `:274`, `test_irc_bot.py:423-470`, ข้อ 3 |
| T-08 | protocol ตาม AF §5.5 | **FAIL (ไม่บล็อก)** | ข้อ 2 contract diff |
| T-09 | event DOWN -> เปลี่ยนสี | PASS | `gb/inproc_gb2_live_down.png` |
| T-09 | หลุด -> แถบออฟไลน์ **และห้ามแสดง OK ค้าง** | **FAIL** | `gb/offline_probe.txt`: หยุด server ที่ 1.5 s -> แถบแสดง แต่ `{"kpiOk":"12","summary":"ปกติทั้งหมด"}`; ต้นเหตุ `viewer.js:209-210` ตั้งทุกห้อง/อุปกรณ์ที่ไม่มีสถานะเป็น `"ok"`, `net.js:92-99` ทำเทาเฉพาะ id ที่เคยเห็นจาก snapshot/event (snapshot ว่างเสมอ) |
| T-09 | เวอร์ชันผิด -> error ไม่ค้าง | PASS | `test_net.mjs` 20/20 |
| T-09 | XSS แชท | ไม่ตรวจ (แชทเลื่อนตามมติผู้ใช้ — ไม่นับ FAIL) | — |
| T-10/T-11 | unit acceptance | PASS | 48 + 36 |
| T-10/T-11 | "ผลเข้า analyzer / เชื่อมแสดงผลที่ Gate B" | **FAIL (ไม่บล็อก)** | `route_detector_event`/`route_bandwidth_event` (`runtime.py:227-278`) ไม่มีผู้เรียกและไม่มีเทสต์ (grep); สร้าง incident_id สุ่มที่ไม่อยู่ใน store ไม่มีวันปิด และข้าม analyzer; `link_util` ไม่อยู่ใน snapshot |
| FX-70 | ไม่มีแบนเนอร์, KPI=1, แถวเดียว, ปุ่มธีมไม่ error (5 รูปแบบ name) | PASS | `gb/fx70_probe.txt` (Chrome จริงผ่าน server): ทุกแบบ `banner:null, kpiDown:"1"`, errors `[]` |
| FX-70 | แสดงชื่อห้องเฉพาะค่า string (`name`->`name_en`->`id`) | **FAIL (ไม่บล็อก)** | `name:101` -> แถว "101"; `name:{"text":{...}}` -> "[object Object]" — `_safeLabel` แปลง number/object ด้วย `String()` (`viewer.js:246-251`) ขัด comment `:728` |
| FX-70 | ภาพ office1 byte-identical กับรอบ 6 | ถูกแทนที่ | คำสั่งเดิม (file://) ได้ sha256 light `5d5eda80…06e2`, dark `fc84ea17…3ba7` ≠ `f983cd68…`/`1d550860…` เพราะ T-09 แสดงแถบออฟไลน์ทับทั้งหน้าเมื่อเปิดแบบ file:// (`gb/viewer_light.png`) — ต้องตั้งภาพอ้างอิงใหม่ (FX-80) |
| FX-71 | 32 รูปแบบไม่ raise; ผังจริง + building.json ผ่าน | PASS | `gb/fx71_probe.txt`: 33 เคส raised 0 (รวม floor ในตึกที่ `cub` หาย/""/"."/5 -> ok=False พร้อมข้อความ, `validate_floor(<โฟลเดอร์>)` -> ok=False); office1 ok, building.json ok; sweep `test_floor_validator.py:1064-1093` |

### ความปลอดภัยของพื้นผิว server ใหม่

| รายการ | ผล | หลักฐาน |
|---|---|---|
| Origin check (server + gateway) | PASS ในเทสต์ / config ผิดใน entry point | fail-closed missing/null/foreign/lookalike (`origin.py`, 7+7 เทสต์); แต่ `run.py` -> same-port 403 (1b) |
| `/floors/` allowlist + traversal + validate ก่อนเสิร์ฟ | PASS | `gb/sec_probe.txt`: `%2e%2e%2f…`, `..%2F…`, `office1.cub%00`, `OFFICE1.cub`, `building.json`, `office1..cub` -> 403; `../…` -> 404; office1 ทั้งสองไฟล์ 200; `app.py:205-248` |
| `FM_DEV_STUB_AUTH` ถูกปฏิเสธนอก loopback | **FAIL (ไม่บล็อก)** | `=1` + `0.0.0.0` -> exit 1 "refusing to start" (ถูก); แต่ `=0`/`false`/`true` + `0.0.0.0` -> ไปถึง `uvicorn.run(host='0.0.0.0')` และ verifier = `_StubVerifier` (admin) — `auth.py:60` เช็ค truthy, `run.py:33` เช็ค `== "1"` (ตรวจโดยแทน `uvicorn.run` ในโปรเซส — ไม่ได้ bind จริง) |
| ingest HMAC/nonce | **FAIL (ไม่บล็อก)** | `gb/replay_probe.txt`: signed 200, replay ทันที 401, ส่งคำขอ**ลายเซ็นผิด** 256 ครั้ง (401 ทั้งหมด) แล้ว replay คำขอที่ดักไว้ -> **200** — nonce ถูกบันทึกและ token bucket ถูกใช้ก่อนตรวจ HMAC (`ingest.py:100-116`) + ไม่มีขอบเวลา; body JSON แบบ list ที่เซ็นถูก -> `AttributeError` (500) (`ingest.py:119`) |
| default bind 127.0.0.1 | PASS | `run.py:24,31`; netstat ของ run จริงมีแต่ `127.0.0.1:<port>` |
| ไม่รัน ircserv | PASS | ไม่เคยเรียก; `wsl pgrep ircserv` ว่าง |
| พอร์ตชน | หมายเหตุ | gateway `FM_GW_PORT` ค่าเริ่มต้น 8765 (`gateway.py:51`) = server `DEFAULT_PORT` 8765 (`run.py:25`) |

### Code style (ไม่บล็อก)
- `ws_endpoint` ยาว ~110 บรรทัด (`app.py:261-373`), ใช้ `_` เป็นตัวแปรจริง (`:338`), `import asyncio` ในลูป (`:330`), อ่าน `_bus._subscribers` ส่วนตัว (`:356`), สร้าง/ยกเลิก `ws.receive_text()` ทุกรอบ (ข้อความ client อาจหายตอน cancel — ไม่มีเทสต์).
- `run_loop` (`runtime.py:209-223`) อ่านยาก (`ensure_future(stop_event.wait() if … else sleep)` ใน `wait_for`).
- `_handle_down` ~70 บรรทัด (`engine.py:190-259`); `_all_downstream` ใช้ `list.pop(0)` (`engine.py:56`) = O(n²) บนจำนวนอุปกรณ์ที่ไม่จำกัด ไม่มี WHY/benchmark (ใช้ deque); `find_root_device` สร้าง map ใหม่ทุกครั้ง (`rules.py:163-169`) — มี WHY (<200 อุปกรณ์).

### ที่ยังไม่ได้ตรวจ (รอบ 1)
- `ircserv` จริง (+m, ไทย UTF-8 ผ่านบอท) — ห้ามรัน; ใช้ FakeIRC.
- PgStore จริงใน e2e (auditor ใช้ `_StubStore` ของชุดเทสต์); พฤติกรรมรีสตาร์ทระหว่างเหตุอ่านจากโค้ด ไม่ได้รัน.
- ภาพด้วย `--virtual-time-budget=6000` อย่างเดียวจับ event สดไม่ได้ จึงใช้ CDP + รอเวลาจริงในเบราว์เซอร์ headless เดียวกัน; Firefox/Safari ไม่ได้ตรวจ.
- XSS แชท (เลื่อน), `tests/test_tui.py`, `eval/`.

## Gate B — round 2 (2026-11-29, auditor อิสระ)

เงื่อนไข: branch `feat/database-container-setup`, ไม่มี commit, auditor ไม่แก้ source/เทสต์. ใช้ `./.venv/Scripts/python.exe` (Python 3.11.9) เท่านั้น รันทีละไฟล์ `timeout 300`; Node v24.15.0 `node --test` ทีละไฟล์. `docker ps -a`: `cheng_pg Up 2 days (healthy) 127.0.0.1:5434`, `xauusd_pg Exited` — ไม่แตะ. ไม่รัน `vendor/ircserv` (ใช้ `FakeIRCServer` จาก `tests/floormon/test_e2e_gate_b.py:64`). server ทุกตัวที่ auditor เปิดคือ entry point จริง `python -m floormon.server.run` บน `127.0.0.1` พอร์ตสุ่ม (เช่น 21184; ไม่ใช่ 8765) ด้วย env ตามคำสั่ง (`FM_DEV_STUB_AUTH=1 FM_MOCK_API=1 FM_MONITOR_FLOORS=rpd/rpd1,rpd/rpd2,rpd/rpd3 FM_LAB_SCENARIO=floormon/lab/scenarios/rpd_all_ok.json FM_ALLOWED_ORIGINS=http://127.0.0.1:<port>`) + `FM_IRC_HOST/PORT` = FakeIRC + `FM_SECRETS_DIR` = scratchpad (ไม่แตะไฟล์ลับจริง) และหยุดทุกตัวแล้ว. lab state ก่อนเริ่ม = `sw-core, pc-acc2, ap-lib` DOWN → สำรอง `sim_state.json` แล้วคืนแบบ byte-identical หลังทุกสคริปต์ (`STATE BYTES IDENTICAL: True`; `python -m floormon.lab status` = `DOWN ap-lib | DOWN pc-acc2 | DOWN sw-core`). โปรเซส `floormon.server.run` PID 15108/24888 (เริ่ม 05:02 ก่อนรอบนี้ ไม่ใช่ของ auditor) ไม่ถูกแตะ. สคริปต์/ผลดิบใน scratchpad `gb2/` (ไม่อยู่ใน repo): `flow.py` → `flow_out.txt` (46 เช็ค: 42 ผ่าน/4 ล้ม), `flow2.py` → `flow2_out.txt` (cascade สะอาด down/up/down/up), `flow3.py` → `flow3_out.txt` (#alerts กับ FakeIRC ที่ไม่ตัด idle), `flow4.py` (เขียน mock โดยไม่มี session), `flow5.py` (คำขอรูป tunnel โดยไม่มี gate), `tests_new.txt`, `tests_old.txt`, `server*.log`.

**ผล: Gate B = CLOSED (ยังไม่ผ่าน).** FX-73/74/75 ผ่านส่วนหลักที่ entry point จริง (lab CLI มีผลกับระบบที่รันอยู่, snapshot มีสถานะจริง, cascade เดียว = 1 incident / 1 ข้อความ) แต่พบ blocking ใหม่ 3 ข้อ: **FX-82** incident ไม่เคยปิดหลังอุปกรณ์กลับมา (ไม่มี `incident_closed`, incident ซ้อน, ล่มซ้ำไม่มี alert), **FX-83** กฎ "loopback เท่านั้น" ของ stub login / mock API ถูกข้ามได้ผ่าน tunnel เมื่อไม่ได้ตั้ง `FM_TUNNEL_TOKEN`, **FX-84** `test_protocol_golden.py` ล้ม 4 เคสหลัง FX-77 (เกณฑ์ข้อ 4 "ทุกเทสต์ผ่าน"). ไม่บล็อกแต่ต้องแก้ก่อนใช้ provider/ตั้งค่า AI จริง: FX-85 (DeepSeek key ถูกส่งไป OpenRouter, สถานะ/ทดสอบ provider ปลอม), FX-86 (LaneRunner ไม่ตรง AF §5.13/acceptance, โหมดบัญชีสมัครสมาชิกใช้ไม่ได้), FX-87 (สัญญา API v1), FX-88 (login ปลอม + scope), FX-89 (alert หายเงียบเมื่อ IRC หลุด), FX-90 (รายการเล็ก).

### ผลเทสต์ที่รันจริง (ทีละไฟล์)

| ไฟล์ | ผล |
|---|---|
| test_analyzer.py | 15 passed |
| test_analyzer_fx74.py | 21 passed |
| test_api_v1.py | 40 passed |
| test_api_v1_ai.py | 18 passed |
| test_bandwidth.py | 36 passed |
| test_building_route.py | 22 passed |
| test_db_roles.py | 13 passed (cheng_pg จริง, ไม่ skip) |
| test_e2e_gate_b.py | 11 passed |
| test_floor_validator.py | 308 passed |
| test_irc_bot.py / test_irc_gateway.py / test_irc_gateway_live.py / test_irc_split.py | 10 / 24 / 10 / 42 passed |
| test_lab.py | 35 passed |
| test_lanes.py | 14 passed |
| test_netcheck.py / test_probes.py | 48 / 40 passed |
| **test_protocol_golden.py** | **4 failed, 14 passed** — `TestIngestEndpoint::test_valid_request_accepted`, `test_replay_rejected`, `test_arp_table_event_allowed` (`assert 401 == 200`), `test_unknown_event_kind_rejected` (`assert 401 == 422`, `test_protocol_golden.py:327`) |
| test_server.py | 56 passed |
| test_siwc.py | 34 passed |
| test_store.py | 20 passed (cheng_pg จริง) |
| test_tunnel_gate.py | 15 passed |
| viewer/test_viewer_static.py | 20 passed |
| providers/test_claude_cli.py / providers/test_contract.py | 17 / 31 passed |
| node: test_app_api.mjs / test_app_session.mjs / test_net.mjs / test_parser.mjs / test_room_label.mjs / test_room_status.mjs | 12/12, 5/5, 20/20, 749/749, 4/4, 7/7 (skipped 0) |
| เดิม `tests/test_*.py` 36 ไฟล์ (ไม่รวม `test_tui.py`) | **293 passed / 3 failed / 2 skipped** = BASELINE; ล้มชื่อเดิม (`test_cli_commands::test_tui_handles_every_command_without_asking_model`, `test_mcp_client::test_connect_list_and_call`, `test_search_mcp_server`) |

รวมเทสต์ใหม่ Python: 1,014 passed / 4 failed / 0 skipped; Node 797/797.

### เกณฑ์ Gate B (TASKS.md:269)

**ข้อ 1 — end-to-end บน lab → FAIL (blocking → FX-82).** หลักฐาน entry point จริง (`flow_out.txt`, `flow2_out.txt`, `flow3_out.txt`):
```
GET /viewer/app.html 200, /viewer/login.html 200, /viewer/index.html?floor=office1 200, /floors/rpd/building.json 200 (มี CSP ทุกตัว)
WS snapshot (Origin พอร์ตเดียวกัน): n_statuses=35 down=['ap-lib','pc-acc2','sw-core'] open_incidents=2 roots=['sw-core','ap-lib']   <- FX-75 ผ่านที่ entry point
--- จากสถานะสะอาด (lab reset) ---
lab down sw-core (โปรเซสแยก) -> status_changed sw-core x2, incident_opened 1 (root sw-core, affected 17); FakeIRC (ไม่ตัด idle) #alerts = 1   <- PASS
lab up sw-core               -> status_changed sw-core เท่านั้น; ไม่มี incident_closed; open incidents: [('sw-core', 17)]                 <- FAIL
lab down sw-core (ครั้งที่ 2) -> incident_opened ใหม่; open incidents: [('sw-core',17), ('sw-core',17)]                                  <- FAIL (เหตุซ้อน)
--- จากสถานะของผู้ใช้ (pc-acc2, ap-lib ล่มค้าง) ---
lab up sw-core -> status_changed OK, #alerts +0 ; lab down sw-core -> status_changed DOWN, incident_opened 0, #alerts +0              <- FAIL (ล่มซ้ำไม่แจ้ง)
```
ต้นเหตุ: `Analyzer._open_incident` ผูกทุกเครื่องใน `affected` (รวมลูกที่ไม่เคยรายงาน DOWN) เข้า `_device_incident` (`floormon/analyzer/engine.py:681-682`) แล้ว `_handle_recovery` ถือว่า "ยังผูกอยู่ = ยังล่ม" (`engine.py:647` `still_down = [d for d in inc.affected if d in self._device_incident]`) — ลูกที่ไม่เคยล่มไม่มีวันส่ง recovery จึงปิด incident ไม่ได้ตลอดไป; รอบล่มถัดไป `sw-core` ยังผูก incident เก่า (สถานะผู้ใช้ → ไม่แจ้ง) หรือเปิดซ้อน (สถานะสะอาด). เทสต์ FX-73 ไม่จับเพราะหลัง `lab up` ตรวจแค่ `status_changed` OK ไม่ตรวจ `incident_closed` และไม่มี FakeIRC (`tests/floormon/test_e2e_gate_b.py:938-1110`) — ขัด acceptance FX-73 "`lab up` → `incident_closed`" และ "FakeIRC ได้ PRIVMSG `#alerts` = 1". สีบน viewer ไม่ได้ถ่ายภาพ headless ซ้ำรอบนี้ (ยืนยันผ่าน WS event + snapshot + `/api/v1/status`).
พบเพิ่ม (ไม่บล็อก → FX-89): FakeIRC ตัดการเชื่อมต่อที่ idle 10 s → task `bus-bot-adapter` ตายด้วย `ConnectionResetError` ("Task exception was never retrieved" ใน `server_clean.log`; `floormon/runtime.py:95` → `floormon/irc/bot.py:163`) ไม่มีการต่อใหม่ → alert หลังจากนั้นหายเงียบตลอดอายุโปรเซส; บอท log "posted …" ทั้งที่ส่งไม่ถึง.

**ข้อ 2 — golden สามฝั่ง → FAIL (ไม่บล็อก, FX-76 ยังเปิด).** `floormon/irc/gateway.py:392` ยังอ่าน `msg.get("action")` และส่ง `"type": "error"` (`:405`, `:416`, `:427`) — ไม่เปลี่ยนจากรอบ 1.

**ข้อ 3 — checksum `ircserv` → PASS.** `sha256sum vendor/ircserv/ircserv` = `09cbec1e9eb6e6edd7a8e23fc837c155943ff22432a01a5182df741f0b563995` = `vendor/ircserv/ircserv.sha256`.

**ข้อ 4 — เทสต์เดิม + ใหม่ → FAIL (blocking → FX-84).** `test_protocol_golden.py` 4 failed — FX-77 เพิ่ม `X-Collector-TS` เข้า HMAC (`floormon/server/ingest.py:89`, `app.py:492`) แต่เทสต์ ingest ในไฟล์นี้ไม่ส่ง header นี้ (grep `X-Collector-TS` ใน `test_protocol_golden.py` = 0); รายงาน DONE ของ FX-77 อ้างแค่ "51/51 test_server + 34/34 irc-gateway" ไม่ได้รันไฟล์นี้. เทสต์เดิม = baseline.

**ข้อ 5 — scope → FAIL (ไม่บล็อก → FX-88).** ไฟล์ที่เปลี่ยนหลังรอบ 1 (mtime > 2026-11-28 23:00) ที่ **ไม่มี task ใดใน TASKS.md เป็นเจ้าของ** (grep `tunnel_gate|login.js|app-session` ใน `docs/` = ว่าง): `floormon/server/tunnel_gate.py`, `tests/floormon/test_tunnel_gate.py`, `floormon/viewer/login.html`, `login.js`, `app-session.js`, `tests/floormon/viewer/test_app_session.mjs`, `scripts/dev/run_demo.ps1`. นอก whitelist ของ T-80 (`floormon/lanes/**`, `tests/floormon/test_lanes.py`): `floormon/server/{ai_config,ai_status_cache,siwc}.py`, ส่วน AI ของ `api_v1.py`, `app.py` (mount SIWC), `ai/providers/chatgpt_siwc.py`, `deploy/ops/fm-lane-claude`, `scripts/ops/users/*.sh` (ของ T-74 ที่ยังไม่เริ่ม), `floormon/viewer/img/providers/*.svg`, `tests/floormon/test_{api_v1_ai,siwc}.py`, `docs/CLAUDE_LANE.md`. T-09c ห้ามแก้ `viewer.js/viewer.css/index.html` — ไฟล์เหล่านี้เปลี่ยนในช่วงเดียวกับ T-04d/T-09 (แยกเจ้าของจาก mtime ไม่ได้). `floormon/lanes/lane_templates.yaml` ซ้ำกับ `.json` (โหลดแค่ `.json`, `runner.py:46`) = ไฟล์ตาย.

**ข้อ 6 — MEASUREMENTS → FAIL (ไม่บล็อก, FX-79 ยังเปิด).** `docs/MEASUREMENTS.md` mtime 2026-11-28 18:20; แถว M-9 ยังเป็น "<10 ms" เดิม.

### Acceptance ราย task (ขอบเขตรอบนี้)

| task | ข้อ | ผล | หลักฐาน |
|---|---|---|---|
| FX-73 | entry point ประกอบระบบ, viewer 200, WS Origin พอร์ตจริง, lab CLI โปรเซสแยกมีผล | PASS | `flow_out.txt`: GET 200 x4, snapshot ผ่าน Origin `http://127.0.0.1:21184`, `lab down` → `status_changed` ใน 1.66 s; `run.py:260-304` |
| FX-73 | `lab up` → `incident_closed`; FakeIRC `#alerts` = 1 ในเทสต์ | **FAIL** | ข้อ 1 (FX-82); เทสต์ไม่มี FakeIRC และไม่ตรวจ closed |
| FX-73 | scenario office1 id ตรง, sim_state gitignore | PASS | `office1_core_switch_down.json`; `git check-ignore -v` → `.gitignore:19:sim_state.json` |
| FX-73 | ภาพ headless ขณะ sw-core DOWN | ไม่ได้ตรวจซ้ำ | ไม่มีเทสต์/ภาพใน repo |
| FX-74 | ≥20 ลำดับสุ่ม + sw-core ท้ายสุด = 1 incident_opened; lobby = 1; assert จาก event ที่ส่ง | PASS | `test_analyzer_fx74.py:274-422` (21 passed) assert จาก event; entry point: cascade = 1 incident / 1 `#alerts` (`flow3_out.txt`) |
| FX-75 | viewer เริ่ม `unknown`, ออฟไลน์เทาทั้งผัง, snapshot มีสถานะจริง | PASS (Node + WS จริง) | `viewer.js:260-264`, `net.js:106-115`, `test_net.mjs` offline 4 เคส; snapshot 35 สถานะ |
| FX-75 | store จริง `cheng_pg` ที่ entry point + Chrome headless + ภาพ sha256 ใหม่ | **ไม่ครบ (ไม่บล็อก → FX-90)** | `run.py:284` ใช้ `_LabStore()` เสมอ ไม่มีทางเลือก PgStore; `PgStore.list_device_statuses` ทดสอบใน `test_store.py` เท่านั้น; ไม่มีภาพอ้างอิงใหม่ใน repo |
| FX-76 | gateway พูด v1 | **FAIL (ยังเปิด, ไม่บล็อก)** | ข้อ 2 |
| FX-77 | stub flag `== "1"` ทุกที่ | PASS | `auth.py:54-61`, ใช้ใน `run.py:244` และ `irc/session.py` |
| FX-77 | replay หลัง 256 ลายเซ็นผิด → 401; หน้าต่างเวลา | PASS | `test_server.py::TestIngestSecurity` (56 passed) |
| FX-77 | body `[1]` เซ็นถูก → **422** | **FAIL (ต่ำ → FX-90)** | `app.py:486-488` ตอบ 400 และตรวจก่อน HMAC |
| FX-77 | server + gateway ค่าเริ่มต้นไม่ชน | PASS | `gateway.py:51` = 8766; docstring `:24` ยังเขียน 8765 |
| FX-77 | ไม่ทำเทสต์อื่นพัง | **FAIL (blocking → FX-84)** | `test_protocol_golden.py` 4 failed |
| T-07 | (เปิดอยู่) 1 incident ต่อเหตุ / ห้องล่ม | PASS ระดับ analyzer + entry point | FX-74 |
| T-07 | incident ปิดเมื่ออุปกรณ์กลับมา | **FAIL** | FX-82 |
| T-07 | outbox / resolver / pool / ingest→analyzer | FAIL (FX-78 ยังเปิด) | ไม่เปลี่ยน |
| T-09 (net) | event DOWN เปลี่ยนสถานะ, ออฟไลน์ไม่ค้าง OK, เวอร์ชันผิด error | PASS | FX-75; `test_net.mjs` 20/20; `test_room_status.mjs` 7/7 |
| T-09c | `/api/v1/status`, `/incidents` envelope `source:"live"` จาก store เดียวกับ WS | PASS | `flow_out.txt`: `v=1 source=live down=[ap-lib,pc-acc2,sw-core]` = snapshot |
| T-09c | mock มี `source:"mock"`; mock + host ไม่ใช่ loopback → ไม่ start | PASS | `/api/v1/users source=mock n=6`; `FM_MOCK_API=1 FM_SERVER_HOST=0.0.0.0` → `refusing to start: FM_MOCK_API=1 with non-loopback host '0.0.0.0'` |
| T-09c | Origin ผิด/ไม่มีบนคำขอเขียน = 403; Origin ถูก = 201 | PASS | `flow_out.txt` 403 / 403 / 201, DELETE 200 |
| T-09c | คำขอเขียนผ่าน **session verifier** เดียวกับ WS | **FAIL → FX-87** | ไม่ตั้ง `FM_DEV_STUB_AUTH` (`_NullVerifier`): `POST /api/v1/users` Origin ถูก → **201** (`flow4.py`); `api_v1.py:194-210`, `:240-255`, `:262-274`, `:281-295` เรียกแค่ `_check_write_origin` |
| T-09c | error ทุกตัวเป็น `{"v":1,"error":{code,msg}}` | **FAIL → FX-87** | 403 Origin → `{"detail":"Origin not allowed for write routes"}` (`api_v1.py:113`); mock ปิด → `{"detail":{"code":"not_implemented",...}}` (`:182-187`); `/ai/providers` ไม่มี session → `{"detail":"Authentication required"}` (`:360`); ไม่มี exception handler ใน `app.py`; `test_api_v1.py:160-166`, `:212-224` ตรวจแค่ status code |
| T-09c | body ผิดรูป → 4xx | **FAIL → FX-87** | `POST /api/v1/users` body `[1]` → **500**; `POST /api/v1/approvals/x/decision` body `"approved"` → **500** (`api_v1.py:202`, `:249` เรียก `body.get` บน list/str) |
| T-09c | (4) mock ปิด → หน้าเว็บขึ้น "ยังไม่มี backend" | **FAIL → FX-87** | `app-api.js:53-61` อ่านแค่ `body.error`; คำตอบจริงเป็น `body.detail` → แสดง "HTTP 404: Not Found"; grep `not_implemented` ใน `app-main.js` = 0 |
| T-09c | (6) flow test server จริง + headless Chrome; (8) ไม่มี h-scroll ที่ 375px | **FAIL (ไม่บล็อก → FX-87)** | grep `chrome|headless|playwright|375` ใน `tests/floormon` = ว่าง; หลักฐานใน DONE note เป็น id ภาพ (`ss_12593cwot` ฯลฯ) ที่ไม่อยู่ใน repo ทำซ้ำไม่ได้ |
| T-09c | D19 ไม่มี innerHTML/eval; `app-api.js` เป็นจุดเดียวที่ fetch API | PASS | grep `innerHTML|insertAdjacentHTML|document.write|eval(|new Function` ใน `floormon/viewer/*.js` = มีแค่ใน comment; fetch อยู่ที่ `app-api.js:36` (+ `viewer.js:215,317` โหลดไฟล์ผัง) |
| T-80 | metachar ไม่เข้า argv; template นอกทะเบียนถูกปฏิเสธ; `create_subprocess_exec` ไม่มี shell | PASS | `runner.py:171-176`, `:255-259`; `test_lanes.py:105`, `:153`; grep `shell=True` ใน `floormon/` `ai/` = 0 |
| T-80 | เกิน timeout/**ขนาด** → ฆ่า process **tree** (test) | **FAIL → FX-86** | `_kill_tree` ฆ่าแค่ `wsl.exe` (`runner.py:378-387`) ไม่ถึงโปรเซสใน WSL; เกินขนาด = อ่านครบแล้วตัดทีหลัง ไม่ฆ่า และหน่วยความจำไม่จำกัด (`:261-285`); เทสต์ timeout ไม่ตรวจโปรเซสลูก (`test_lanes.py:186-199`), เทสต์ขนาด assert แค่ `isinstance(lr, LaneResult)` (`:207-226`) |
| T-80 | ทุก run มีแถว audit | **FAIL → FX-86** | `audit_callback` ค่าเริ่ม `None` และทุกจุดเรียกจริงสร้าง `LaneRunner()` เปล่า (`api_v1.py:464`, `:493`; `claude_cli.py:163`) → ไม่มี audit เลย; timeout ยิง audit 2 ครั้ง (`runner.py:274` + `:301`) |
| T-80 | รันเป็น OS user ของ lane (ตรวจจาก process); สัญญา job file AF §5.13 | **FAIL / ตรวจไม่ได้ → FX-86** | `wsl -d Ubuntu -- getent passwd fm-claude` = ว่าง, `/usr/local/sbin/fm-lane-claude` ไม่มี (T-74 ยังไม่ทำ); job file อยู่ใน temp ของ Windows และส่ง path `C:\...` ให้ wrapper ใน Linux (`runner.py:180`, `:313-318`) ขัด AF §5.13 (`ARCHITECTURE_FLOORMON.md:373` โฟลเดอร์ lane 0750 + wrapper ตรวจ `template_id` กับทะเบียน); wrapper ไม่ตรวจ `template_id` (`deploy/ops/fm-lane-claude:82-87`) |
| T-05/T-80 | `claude_cli` ใช้บัญชีสมัครสมาชิกช่วงทดลอง และรองรับ API key โดยไม่แก้โค้ด (ผู้ใช้ตัดสิน 2026-11-29, TASKS.md:142) | **FAIL → FX-86** | wrapper ใส่ `--bare` เสมอ (`fm-lane-claude:150`) ซึ่งตาม `docs/CLAUDE_CLI_SPIKE.md:18` อ่านแค่ `ANTHROPIC_API_KEY` ไม่อ่าน OAuth → โหมดบัญชีสมัครสมาชิกใช้ไม่ได้; `login_start`/`login_finish` เป็น stub ตอบ `unverified` (`:122-136`); "claude_cli UNBLOCKED" ใน T-05 (TASKS.md:71) อ้างเกินจริง |
| T-05/T-80 | สถานะ/ทดสอบ provider จาก API | **FAIL → FX-85** | `POST /api/v1/ai/provider/test {"id":"claude_cli"}` → `unavailable` เสมอ: log `claude_cli health_detail error: Cannot run the event loop while another loop is running` (`claude_cli.py:131-133` เรียก `new_event_loop().run_until_complete` จาก route async); `openai` ไม่มีกุญแจ → `{"ok":true}` (`api_v1.py:591-605` คืน True โดยไม่ทดสอบ; `:598-603` dead code); `ai_status_cache.py:78-81` openai/deepseek = "connected" ถ้ามีไฟล์กุญแจ; `chatgpt_siwc` ไม่มี branch → "unavailable" เสมอ และ `is_configured` อ่าน `.key` ที่ SIWC ไม่เขียน (`ai_config.py:228-237`) |
| T-05 | ส่งกุญแจไปเฉพาะผู้ให้บริการที่ตั้ง | **FAIL (ความปลอดภัย) → FX-85** | `FM_LLM_PROVIDER=deepseek` (กุญแจ dummy): `brain.api_base= https://openrouter.ai/api/v1`, กุญแจถูกใส่ใน brain, `_base_url` ที่ตั้งไว้ไม่มีใครอ่าน (`ai/providers/__init__.py:93-94`; `openai.py:41-51` ใช้ `api_base`) → **DEEPSEEK_API_KEY ถูกส่งไป OpenRouter**; ผู้ให้บริการ/กุญแจที่เลือกผ่าน `POST /api/v1/ai/provider` ไม่ถูกใช้โดย `get_provider` (อ่านแค่ `FM_LLM_PROVIDER`; grep `get_api_key|get_active_provider_id` ใน `ai/` = 0); `base_url`/`model` ใน body ถูกตรวจแล้วทิ้ง (`api_v1.py:397-409`) |
| SIWC | start เฉพาะเบราว์เซอร์บนเครื่อง; PKCE S256 + state; callback state ปลอม | PASS | `flow_out.txt`: XFF / cf-connecting-ip / Host สาธารณะ / X-CHENG-Proxy → 403 `local_only`; ตรงเครื่อง → 200 `code_challenge_method=S256`, redirect `http://127.0.0.1:<port>/auth/callback`; `/auth/callback?state=bogus` → 307 `siwc_error=invalid_state`; `api_v1.py:79-93` |
| SIWC | token เก็บไฟล์ลับสิทธิ์เจ้าของ ไม่ log | PASS บางส่วน | ไม่ log token (`siwc.py:117-131` log แค่ `sub` / 4 ตัวท้าย client_id); `_atomic_write` ไม่ตั้ง ACL บน Windows — อาศัย ACL ของ `%LOCALAPPDATA%` (`siwc.py:86-100`); ลายเซ็น id_token ยังไม่ตรวจ (ประกาศ UNVERIFIED, `:377-405`) |
| Tunnel gate | ไม่มีกุญแจ 403; `?k=` → 303 + cookie `HttpOnly; Secure; SameSite=Strict; Path=/` + ลบกุญแจจาก Location; เขียนถูกบล็อก; WS ต้องมี cookie; กุญแจสั้นไม่ start; ไม่ log กุญแจ | PASS | `flow_out.txt`: 403/403/403, 303 `location=/viewer/app.html?building=rpd`, cookie → 200, POST/PATCH/DELETE/PUT → 403 `read_only_demo`, WS ไม่มี cookie → HTTP 403, มี cookie → snapshot, `FM_TUNNEL_TOKEN=short` → `refusing to start`, `leaked_in=[]` |
| Tunnel gate | กฎ loopback (stub/mock) ข้ามไม่ได้ผ่าน tunnel | **FAIL (blocking) → FX-83** | ไม่ตั้ง `FM_TUNNEL_TOKEN` (ค่าเริ่ม — gate เป็น opt-in, `run.py:367-369`): คำขอรูป tunnel (`Host: abc-def.trycloudflare.com`, `cf-connecting-ip`, `X-Forwarded-For`) → `GET /api/v1/ai/providers` (it_admin) **200**, mock users **200**, `POST /api/v1/approvals/x/decision` พร้อม `Origin: http://127.0.0.1:<port>` (ไคลเอนต์ที่ไม่ใช่เบราว์เซอร์ตั้งได้) ผ่าน auth + Origin ถึง handler (404 เพราะ id ไม่มี) (`flow5.py`) — กฎ loopback ของ stub/mock ตรวจแค่ bind host (`run.py:244-256`) แต่ tunnel ต่อเข้ามาจาก 127.0.0.1; มีแค่ SIWC ที่ใช้ `_is_direct_local_browser` |
| Login/app session | D19, ภาษาเก็บ localStorage ห่อ try/catch, logout แบบ replace | PASS | `test_app_session.mjs` 5/5; `login.js:338-354`; `app-session.js:22-28` |
| Login/app session | หน้าที่ server เสิร์ฟดึงข้อมูลผ่าน API จริง (คำสั่งผู้ใช้ใน T-09c) | **FAIL → FX-88** | `login.js` fetch = 0: ล็อกอิน `fakeSignIn` (`:104-117`), ป้าย AI ค่าตายตัว/กดวน (`:118-131`), เลือก provider / ทดสอบ / SIWC เป็น `setTimeout` ปลอมแล้วขึ้น "เชื่อมต่อ … แล้ว" (`:188-212`) ทั้งที่ API `/api/v1/ai/*` มีแล้ว; session เป็นแค่ `sessionStorage` ฝั่ง client (`app-session.js:18-28`); ไม่มี task/acceptance ใน TASKS.md |
| FX-51 | ACL ไฟล์รหัสผ่าน = เจ้าของ + SYSTEM + Administrators | PASS (สถานะจริง) | `icacls deploy\db\secrets\fm_control_password` และ `pg_superuser_password` = `BUILTIN\Administrators:(F) NT AUTHORITY\SYSTEM:(F) <COMPUTER>\<user>:(F)` |
| FX-51 | เทสต์ล้มเมื่อมี **บัญชีอื่นใด** นอกจากเจ้าของ/SYSTEM/Admins | **FAIL (ต่ำ → FX-90)** | `test_db_roles.py:91-94`, `:165-169` เป็น denylist เฉพาะ `Users`/`Authenticated Users` — `Everyone` หรือผู้ใช้อื่นไม่ทำให้ล้ม; `_ALLOWED_PRINCIPAL_SUFFIXES` (`:97`) ประกาศแต่ไม่ถูกใช้ |

### Security checklist (SECURITY.md §6) — โค้ดที่แตะรอบนี้

| รายการ | ผล | หลักฐาน |
|---|---|---|
| ไม่มี secret ใน log/response (API key, SIWC token, โค้ด login) | PASS มีข้อสังเกต | key ไม่ถูกส่งกลับ (`/ai/providers` ไม่มี `api_key`, มีแค่ `key_hint`); server log ไม่มีกุญแจ tunnel; โค้ด login ไปไฟล์ ไม่ log (`api_v1.py:491-499`); `ai_config.py:215` log 4 ตัวท้ายของ API key (ต่ำ, FX-90) |
| secret ไปผิดปลายทาง | **FAIL** | DeepSeek key → OpenRouter (FX-85) |
| ไม่มี `shell=True`/คำสั่งประกอบสตริงใน LaneRunner | PASS | `runner.py:255`; argv = `["wsl.exe","-d","Ubuntu","-u","fm-claude","--",wrapper,job]`; prompt ผ่าน stdin จากไฟล์ (`fm-lane-claude:164`) |
| D19 viewer JS | PASS (script) / ข้อสังเกต (style) | ไม่มี innerHTML/eval; แต่ CSP ของ server และ `login.html`/`app.html` อนุญาต `style-src 'unsafe-inline'` (`app.py:55-62`, `login.html:7-8`, inline `style=` ใน `app.html:26,168-174`) ขัด SECURITY §6 "ไม่อนุญาต inline script/style" และ `connect-src ws: wss:` เปิดทุก host (FX-90) |
| Origin/CSRF บนทุกการเขียน | PASS (Origin) / **FAIL (session)** | Origin ครบทุก route เขียน; mock writes ไม่ผ่าน verifier (FX-87) |
| กฎ loopback (stub, mock, SIWC) ข้ามด้วย header tunnel ไม่ได้ | SIWC PASS / stub+mock **FAIL** | FX-83 |
| SSRF | ข้อสังเกต | `_is_safe_base_url` รับ `http://127.0.0.1:80@evil.example/` (regex `api_v1.py:553` ไม่กัน userinfo) — ตอนนี้ไม่อันตรายเพราะ `base_url` ไม่ถูกใช้ (FX-85) |
| open redirect ใน tunnel gate | ต่ำ | `Location` สร้างจาก `scope["path"]` (`tunnel_gate.py:76`) — path `//evil.example` + `?k=<key>` → redirect ออกนอก (ต้องมีกุญแจ) (FX-90) |

### Code style (ไม่บล็อก — รวมใน FX-90)
- `run.py:main` ~120 บรรทัด (`:237-357`); `api_v1.create_router` ~415 บรรทัด (`:120-536`); `_test_provider` ~85 บรรทัดและมี dead code (`:598-605`).
- `engine.py:76` `queue.pop(0)` ใน BFS อุปกรณ์ (O(n²) บนจำนวนอุปกรณ์ไม่จำกัด; แจ้งแล้วรอบ 1 ยังไม่แก้, ไม่มี WHY/benchmark).
- ไฟล์/โค้ดตาย: `lane_templates.yaml`, `_ALLOWED_PRINCIPAL_SUFFIXES`; docstring `gateway.py:24` (8765) ไม่ตรงโค้ด.

### ที่ยังไม่ได้ตรวจ (รอบ 2)
- ภาพ Chrome headless ของ viewer/app (สี, 375px) — ใช้ WS/HTTP แทน; ไม่มีเทสต์ใน repo ให้รันซ้ำ.
- `ircserv` จริง (+m, ไทย) — ห้ามรัน.
- Lane จริงใน WSL (ไม่มี `fm-claude`/wrapper/`claude`), SIWC กับ OpenAI จริง, provider ภายนอกจริง — ไม่มีกุญแจ/ไม่เรียกเครือข่ายภายนอก.
- `tests/test_tui.py`, `eval/`.

## Gate B — round 3 (2026-11-29, auditor อิสระ, ตรวจซ้ำเฉพาะ blocking ของรอบ 2: FX-82, FX-83, FX-84 + regression)

เงื่อนไข: ไม่ commit/push, auditor ไม่แก้ source/เทสต์. `./.venv/Scripts/python.exe` ทีละไฟล์ `timeout 300`; Node `node --test` ทีละไฟล์. server ทุกตัวคือ entry point จริง `python -m floormon.server.run` บน `127.0.0.1` พอร์ตสุ่ม, `FM_DEV_STUB_AUTH=1 FM_MONITOR_FLOORS=rpd/rpd1,rpd/rpd2,rpd/rpd3 FM_LAB_SCENARIO=floormon/lab/scenarios/rpd_all_ok.json FM_ALLOWED_ORIGINS=http://127.0.0.1:<port>` (+ `FM_PROBE_INTERVAL_S=1` และ FakeIRC ที่ไม่ตัด idle สำหรับ FX-82; + `FM_MOCK_API=1` สำหรับ FX-83). สคริปต์/ผลอยู่ใน scratchpad `gb3/` (`flow82.py`, `flow83.py`, `flow83ws.py`, `flow83pub.py`, `*_out.txt`, `server*.log`) ไม่อยู่ในรีโป. ทุก server ที่เปิดถูกปิดแล้ว (terminate + wait). ไม่แตะ `xauusd_pg`, ไม่พิมพ์ secret (กุญแจ tunnel สุ่มในสคริปต์ ไม่พิมพ์; ค้นใน server log → ไม่พบ).

**สถานะ lab ของผู้ใช้:** ก่อนเริ่ม `sha256(floormon/lab/scenarios/sim_state.json) = 7251f823c98354a4a1cc76e31af7d9a2502eec5a86d0f7cded9d1d97d1efb898` (`sw-core`, `pc-acc2`, `ap-lib` = false) — สำรองไบต์แล้วคัดกลับหลังรัน; หลังจบ hash เดิมทุกไบต์.

**ผลข้างเคียงที่ auditor ก่อและแก้คืนแล้ว:** การยิง `POST /api/v1/ai/provider {"id":"openai"}` ตรงจากเครื่อง (เพื่อยืนยันว่าทางตรงยังใช้ได้) เขียน `%LOCALAPPDATA%\vissanic\secrets\active_provider.json` จริง (route ใช้โฟลเดอร์ลับจริงเมื่อไม่ตั้ง `FM_SECRETS_DIR`). ก่อนรันไม่มีโฟลเดอร์ `secrets` (mtime ของ `vissanic\` = เวลาที่สร้าง, ข้างในมีแค่ไฟล์นี้) → ลบไฟล์ + โฟลเดอร์ว่างที่ auditor สร้าง (เกิด 2 ครั้ง ลบทั้ง 2 ครั้ง); ตอนนี้ `vissanic\` มีแค่ `bin` ตามเดิม. ไม่มีไฟล์กุญแจถูกเขียน (body ไม่มี `api_key`). บทเรียน: สคริปต์ตรวจรอบหน้าควรตั้ง `FM_SECRETS_DIR` ไปที่ scratchpad.

**server อื่นที่รันอยู่ก่อน (ไม่ใช่ของ auditor, ไม่ได้แตะ):** PID 15108 (`.venv\Scripts\python.exe -m floormon.server.run`, เริ่ม 2026-11-29 05:02) + ลูก PID 24888. ถ้า server นี้ใช้ `rpd_all_ok.json` เดียวกัน มันเห็นสถานะ lab ที่ auditor สลับระหว่าง ~20:40–20:47 (reset, down/up sw-core หลายรอบ) จึงอาจมี incident เปิด/ปิดและข้อความ `#alerts` เพิ่มในช่วงนั้น; ไฟล์คืนค่าเดิมแล้ว server จะกลับไปเห็น sw-core/pc-acc2/ap-lib ล่มตามเดิม. รอบหน้าควรใช้สำเนา scenario ใน scratchpad (state file อยู่ข้าง scenario) เพื่อไม่ชนกับ server ที่ผู้ใช้เปิดไว้.

**ผล: Gate B ยังไม่ผ่าน (CLOSED ตามคำในเอกสารนี้).** FX-82 PASS (พฤติกรรม), FX-84 PASS, regression PASS ทั้งหมด. FX-83 ปิดช่องโหว่หลักได้ (it_admin / mock / WS ผ่าน tunnel ไม่มีกุญแจ → 403 ทุก header; มี token → อ่านได้ เขียน 403) แต่ output ของ FX-83 "ทุกคำขอ (HTTP+WS) ที่มี forwarding header หรือ Host ไม่ใช่ loopback ถูกปฏิเสธ (fail-closed)" และ acceptance "→ 403 ทั้ง GET/POST" **ไม่ครบ**: route ที่ไม่ใช้ session ยังตอบ 200 ผ่าน tunnel ไม่มีกุญแจ (สถานะอุปกรณ์, incident, ผังอาคาร, viewer, `/docs`, `/openapi.json`) → blocking ใหม่ **FX-92**.

### ข้อ 1 — FX-82 (incident ปิด/เปิดใหม่) → PASS (พฤติกรรมที่ entry point) / รูปแบบเทสต์ตาม acceptance FAIL (ไม่บล็อก → FX-93)

`flow82_out2.txt` (WS client ส่ง `hello` แล้วอ่าน event; `lab` เป็นโปรเซสแยก; incident_id ตัด 8 ตัว):
```
--- phase A: clean state (lab reset) ---
initial open: [] | first WS kinds: ['snapshot']
A1 down sw-core | events=[('incident_opened','74d1d4da')] | #alerts +1 | open=[(sw-core,17)]
A2 up sw-core   | events=[('incident_closed','74d1d4da')] | #alerts +1 ("Closed — resolved") | open=[]
A3 down sw-core | events=[('incident_opened','db301fd1')] | #alerts +1 | open=[(sw-core,17)]   <- incident ใหม่ ไม่ซ้อน ไม่เงียบ
A4 up sw-core   | events=[('incident_closed','db301fd1')] | #alerts +1 | open=[]
--- phase B: user state (pc-acc2, ap-lib ล่มค้าง) ---
B0 down pc-acc2 / ap-lib -> incident ของแต่ละเครื่อง 1 อัน, #alerts +1 ต่อเครื่อง
B1 down sw-core | events=[('incident_opened','6ddfcb46')] | #alerts +1 | open=[1,1,17]
B2 up sw-core   | events=[('incident_closed','6ddfcb46')] | #alerts +1 | open=[1,1]
B3 down sw-core | events=[('incident_opened','815692ca')] | #alerts +1 | open=[1,1,17]       <- รอบ 2 ได้ 0 alert; รอบนี้ได้ 1
```
root ของแถว 17 = sw-core ยืนยันจากข้อความ `#alerts` "Upstream device sw-core DOWN — 16 downstream device(s) affected" (`flow82_out.txt`); `/api/v1/incidents` ใช้ key `root_device` ซึ่งสคริปต์อ่านผิด key จึงพิมพ์ `None` ในไฟล์ผล. open incident ของ sw-core ไม่เกิน 1 ทุกจุด; ทุกการปิดมี `incident_closed` ทาง WS และ PRIVMSG. `server82.log`: `Task exception`/`Traceback` = 0.

ช่องว่าง acceptance (ไม่บล็อก): FX-82 กำหนด "เทสต์ subprocess ที่ spawn `python -m floormon.server.run` + FakeIRC ที่ไม่ตัด idle + `python -m floormon.lab` โปรเซสแยก" แต่เทสต์ที่เพิ่มเป็น in-process (`tests/floormon/test_e2e_gate_b.py:552-562`, docstring "WHY in-process (not subprocess) … Subprocess is covered by FX-73") และเทสต์ subprocess ของ FX-73 หลัง `lab up` ยังรอแค่ `status_changed` OK (`test_e2e_gate_b.py:1256-1284`) ไม่ assert `incident_closed`/PRIVMSG → ถ้า entry point ต่อสายผิดอีก (สาเหตุของรอบ 1) เทสต์ในรีโปจะไม่จับ → FX-93. พฤติกรรมจริงผ่านตามหลักฐานข้างบน จึงไม่บล็อก.

### ข้อ 2 — FX-83 (กฎ loopback ข้ามด้วย tunnel) → FAIL บางส่วน (blocking → FX-92)

`flow83_out.txt` + `flow83ws_out.txt`; server ไม่มี `FM_TUNNEL_TOKEN`, stub + mock เปิด, ทุกคำขอส่ง `Origin: http://127.0.0.1:<port>`:
```
direct             GET /ai/providers=200 GET /users=200 POST /approvals/x/decision=400 POST /ai/provider=200
cf-connecting-ip   GET /ai/providers=403 GET /users=403 POST /approvals/x/decision=403 POST /ai/provider=403
x-forwarded-for    403 403 403 403
forwarded          403 403 403 403
x-cheng-proxy      403 403 403 403
public Host        403 403 403 403
WS direct -> accepted (snapshot); WS cf-connecting-ip / x-forwarded-for / forwarded / x-cheng-proxy -> HTTP 403 (ก่อน accept)
WS Host abc-def.trycloudflare.com (Host เดียว ผ่าน socket ที่ต่อไว้) -> HTTP 403; WS Host loopback -> accepted
```
(แถว "WS public Host" ใน `flow83_out.txt` = HTTP 400 เกิดจากสคริปต์ส่ง Host ซ้ำ 2 ตัว — วัดใหม่ด้วย Host เดียวใน `flow83ws_out.txt` ได้ 403.)

มี `FM_TUNNEL_TOKEN` (สุ่ม ไม่พิมพ์) + header รูป tunnel:
```
GET /viewer/app.html?k=<key> -> 303, Location ไม่มีกุญแจ, cookie Path=/; Max-Age=28800; HttpOnly; Secure; SameSite=Strict
ไม่มี cookie: GET /users -> 403
มี cookie:   GET /users 200, GET /devices 200, GET /ai/providers 200
             POST /approvals/x/decision 403, POST /ai/provider 403, PATCH /workorders/x 403, DELETE /users/x 403
WS + cookie (Host สาธารณะ + cf headers) -> accepted snapshot; WS ไม่มี cookie -> HTTP 403
กุญแจใน server log: ไม่พบ
```
ตรงจากเครื่องโดยไม่มี cookie ขณะตั้ง token → 403: gate ใช้กับทุกคำขอตามเดิม (`tunnel_gate.py:84-86`) — รอบ 2 บันทึกพฤติกรรมนี้ว่า PASS; ไม่ใช่ regression.

**ส่วนที่ไม่ผ่าน** (`flow83pub_out.txt`; ไม่มี token, stub + mock เปิด, `cf-connecting-ip` + `Host: abc-def.trycloudflare.com`, GET เท่านั้น):
```
GET /api/v1/status -> 200 (2893 B)     GET /api/v1/incidents -> 200      GET /api/v1/ai/status -> 200
GET /floors/rpd/building.json -> 200   GET /viewer/app.html -> 200       GET /docs -> 200   GET /openapi.json -> 200   GET /health -> 200
```
ต้นเหตุ: FX-83 ใส่ด่านที่ระดับ route (`_guard_mock_local` `api_v1.py:189-200`, `_guard_it_admin_local` `api_v1.py:379-394`, WS `app.py:361-375`) แทน middleware ที่ output ของ FX-83 กำหนด ("ทุกคำขอ … fail-closed"; scope ระบุ `app.py (middleware)`) → route ที่ไม่เรียก guard (`/api/v1/status` `api_v1.py:138`, `/api/v1/incidents` `:156`, `/api/v1/ai/status` `:396`, `/floors/*` `app.py:233`, `:309`, mount `/viewer`, `/docs`, `/openapi.json`) เปิดให้อินเทอร์เน็ตอ่านรายชื่อ/สถานะอุปกรณ์ทั้งอาคาร, สรุป incident และผังอาคาร เมื่อมีคนเปิด tunnel โดยไม่ตั้งกุญแจ — สถานการณ์เดียวกับที่ทำให้ FX-83 เป็น blocking ("ต้องปิดก่อนเปิด tunnel ใดๆ"). ไม่มีช่องเขียนหรือยกสิทธิ์เหลือ (ระดับ: เปิดเผยข้อมูล). ผู้ใช้ลดระดับเป็นไม่บล็อกได้ถ้ายอมรับว่าห้ามเปิด tunnel โดยไม่มี token.

**app.routes (สำหรับ FX-91, ไม่บล็อก)** — ไล่ `create_app(...)` รวม router ย่อย (stub + mock เปิด) แล้วตรวจซอร์สของ endpoint:
- route ที่ใช้ session (`_require_it_admin` / `verify(`) **มีด่าน locality ครบทุกตัว**: 5 route `/api/v1/ai/*` (`_guard_it_admin_local`), `/api/v1/ai/chatgpt/login/start` (`_is_direct_local_browser`), `/ws` (`is_local_or_gate_ok`). 22 route mock มี `_guard_mock_local` ครบ (mock ไม่เรียก verifier — FX-87a).
- route ที่ไม่มีทั้ง session และด่าน: `/api/v1/status`, `/api/v1/incidents`, `/api/v1/ai/status`, `/floors/{filename:path}`, `/floors/{building_id}/building.json`, mount `/viewer`, `/docs`, `/docs/oauth2-redirect`, `/redoc`, `/openapi.json`, `/health`, `/ingest/events` (HMAC — ถูกต้องที่ไม่มี session), `/auth/callback` (ตรวจ `state`). → ไม่พบ route ที่ "ต้องมี session แต่ไม่มีด่าน" ณ ตอนนี้; ความเสี่ยงของ FX-91 (route ใหม่ลืมเรียก guard) ยังอยู่; รายการไม่มี session ข้างบน (ยกเว้น ingest/callback/health) คือสิ่งที่ FX-92 ต้องปิด.
- ข้อสังเกต (ไม่บล็อก, เพิ่มเข้า FX-91): `locality.is_direct_local` ถือ peer `"testclient"` เป็น local (`floormon/server/locality.py:43-46`, `:52-54`) — ทางลัดของเทสต์อยู่ในโค้ด production; peer จริงจาก socket เป็น IP จึงยังใช้โจมตีไม่ได้ แต่ควรย้ายไปที่ fixture.

### ข้อ 3 — FX-84 → PASS

`test_protocol_golden.py` **18 passed**. `_sign(body, secret, nonce, ts)` (`tests/floormon/test_protocol_golden.py:238`) และส่ง `X-Collector-TS` ทุกคำขอ ingest (`:257`, `:275`, `:292`, `:317`, `:337`); ค่าที่คาดยังเป็น 200/401/422 (`:262`, `:280`, `:298`, `:301`, `:322`, `:342`) — ไม่ลดเงื่อนไข.

### ข้อ 4 — Regression (ทีละไฟล์) → PASS

| ไฟล์ | ผล |
|---|---|
| test_analyzer.py | 20 passed |
| test_analyzer_fx74.py | 21 passed |
| test_e2e_gate_b.py | 12 passed |
| test_lab.py | 35 passed |
| test_server.py | 74 passed |
| test_api_v1.py | 40 passed |
| test_api_v1_ai.py | 18 passed |
| test_siwc.py | 34 passed |
| test_tunnel_gate.py | 15 passed |
| test_protocol_golden.py | 18 passed |
| test_irc_bot.py | 10 passed |
| test_store.py | 20 passed |
| viewer/test_net.mjs (node) | 20 pass / 0 fail |
| viewer/test_app_session.mjs (node) | 5 pass / 0 fail |

`sim_state.json` hash ไม่เปลี่ยนหลังรันเทสต์ทั้งชุด.

### Fix tasks ใหม่ (รายละเอียดใน `docs/TASKS.md` หัวข้อ "Fix tasks จาก Gate B รอบ 3")

| id | ระดับ | สรุป |
|---|---|---|
| FX-92 | **BLOCKING** | ส่วนที่ขาดของ FX-83: ด่าน locality ต้องเป็น middleware ทั้งแอป (fail-closed) เมื่อ stub/mock เปิดและไม่มี token — ตอนนี้ `/api/v1/status`, `/incidents`, `/ai/status`, `/floors/*`, `/viewer`, `/docs`, `/openapi.json` ตอบ 200 ผ่าน tunnel |
| FX-93 | ไม่บล็อก | เทสต์ subprocess ตาม acceptance FX-82 (entry point + FakeIRC + lab โปรเซสแยก, assert `incident_closed` + PRIVMSG) |

ไม่บล็อกที่ยังเปิดตามเดิม: FX-76, FX-79, FX-85, FX-86, FX-87, FX-88, FX-89, FX-90, FX-91.

### ที่ยังไม่ได้ตรวจ (รอบ 3)
- ภาพ headless ของ viewer (สีเปลี่ยน) — ยืนยันผ่าน WS event แทน.
- เทสต์ไฟล์นอกรายการที่สั่ง (เช่น test_floor_validator, test_db_roles, test_irc_gateway*) — นอกขอบเขตรอบนี้; ไฟล์ที่ FX-82/83/84 แตะอยู่ในรายการที่รันครบ.
- เกณฑ์ข้อ 2/5/6 ของ Gate B — ผูกกับ FX-76/FX-88/FX-79 ที่ไม่บล็อก ไม่ได้ตรวจซ้ำ.

## Gate B — round 3b (FX-92) (2026-11-29, auditor อิสระ — FX-92 แก้โดย session lead จึงตรวจโดยคนอื่น)

เงื่อนไข: ไม่ commit/push, auditor ไม่แก้ source/เทสต์. server ทุกตัวคือ entry point จริง `python -m floormon.server.run` บน `127.0.0.1` พอร์ตสุ่ม, `FM_DEV_STUB_AUTH=1 FM_MOCK_API=1 FM_MONITOR_FLOORS=rpd/rpd1,rpd/rpd2,rpd/rpd3 FM_ALLOWED_ORIGINS=http://127.0.0.1:<port>`; `FM_LAB_SCENARIO` = **สำเนา** `rpd_all_ok.json` ใน scratchpad (ไม่ชนกับ server ของผู้ใช้ PID 15108 ที่ไม่ได้แตะ), `FM_SECRETS_DIR` = scratchpad (บทเรียนรอบ 3). สคริปต์/ผล: scratchpad `gb3b/` (`probe.py`, `probe2.py`, `probe_out.txt`, `probe2_out.txt`, `tests_out.txt`, `server_*.log`) ไม่อยู่ในรีโป. ทุก server ที่เปิดถูกปิดแล้ว (terminate + wait; เหลือแค่ PID 15108/24888 ของผู้ใช้). `sim_state.json` sha256 `7251f823…b898` ก่อน = หลัง. `%LOCALAPPDATA%\vissanic` ยังมีแค่ `bin` (GET `/api/v1/ai/chatgpt/login/start` เขียน `chatgpt_siwc_registration.json` ลง `FM_SECRETS_DIR` ใน scratchpad เท่านั้น). กุญแจ tunnel สุ่มในสคริปต์ ไม่พิมพ์; ค้นใน `server_B.log`/`server_B2.log` → ไม่พบ. ไม่แตะ `xauusd_pg`.

**ผล: FX-92 PASS (พฤติกรรมที่ entry point จริง). Gate B = PASSED / ผ่าน.** ไม่มี blocking เหลือ; ข้อที่ไม่ตรง acceptance ของ FX-92 ไม่เปิดช่องโหว่ (เข้มกว่าที่กำหนด หรือเป็นรูปแบบเทสต์) → ไม่บล็อก FX-94, FX-95 (ตามแบบรอบ 3 ที่ FX-82 PASS พฤติกรรม + FX-93 ไม่บล็อก).

### ข้อ 1 — ไม่มี token: ทุก route ใน `app.routes` ผ่านคำขอรูป tunnel → 403 → PASS

โค้ด: `LocalityMiddleware` (`floormon/server/locality.py:98-126`) ครอบทั้งแอปที่ `run.py:357` `uvicorn.run(_wrap_asgi(app), …)`; ลำดับ gate → locality → app (`run.py:360-367`). route ไล่จาก app จริง (patch `uvicorn.run` ให้จับ app แล้วขยาย `_IncludedRouter.original_router.routes`) = **42 รายการ** (HTTP 41 method/path + WS 1; รวม `/docs`, `/docs/oauth2-redirect`, `/redoc`, `/openapi.json`, mount `/viewer`, `/floors/*`, `/health`, `/ingest/events`, `/auth/callback`, ทุก `/api/v1/*`). ทุกตัวยิง 6 แบบ: `cf-connecting-ip`, `X-Forwarded-For`, `Forwarded`, `X-Real-IP`, `X-CHENG-Proxy` (+Host loopback) และ `Host: abc-def.trycloudflare.com` (`probe_out.txt`):
```
LEAKS (tunnel-shaped not refused): none        <- 41 HTTP x 6 = 403 {"code":"local_only"}; WS /ws x 6 = HTTP 403 ก่อน accept
GET /api/v1/status, /incidents, /ai/status, /floors/x, /viewer/app.html, /docs, /openapi.json, /health ... tunnel=['403(local_only)']
direct-local (GET): /api/v1/* 200, /docs 200, /openapi.json 200, /viewer/app.html 200, /health 200, /auth/callback 307,
                    /floors/rpd/building.json 200 (probe2), WS hello -> 101 + snapshot (probe2)
```
(`/openapi.json` direct ถูกสคริปต์ติดป้าย `local_only` เพราะ schema มีคำนั้นในเนื้อ — สถานะจริง 200; `/floors/x` direct 403 = route ปฏิเสธชื่อไฟล์ `x` เอง ไม่ใช่ middleware. write route ตรงจากเครื่องไม่ได้ยิงเพื่อเลี่ยงผลข้างเคียง; middleware ไม่แยก method — `locality.py:111-126`.)

**`/health` และ `/ingest/events` ถูกปฏิเสธผ่าน tunnel — ยอมรับได้:** ARCHITECTURE_FLOORMON §5.30 (บรรทัด 872) กำหนดให้ tunnel "ตัด `/r/*`,`/loc/*`,`/ingest/*`,แอดมิน" และ §5.25 ฎ (บรรทัด 785) ให้ ingest "ผูก localhost ไม่เปิด LAN" — collector ที่ส่งผ่าน localhost (ไม่มี forwarding header) ยังเข้าได้. ผลกระทบ: monitor ภายนอกเช็ก `/health` ผ่าน tunnel ไม่ได้โดยไม่มีกุญแจ (มี cookie → 200; ข้อ 2) — ไม่มีส่วนใดในรีโปพึ่งสิ่งนี้.

### ข้อ 2 — มี `FM_TUNNEL_TOKEN` + cookie ผ่านคำขอรูป tunnel → PASS
```
GET /viewer/app.html?k=<key> -> 303, cookie set, Location ไม่มีกุญแจ
GET /api/v1/status|incidents|ai/status|users, /floors/rpd/building.json, /viewer/app.html, /health : no-cookie 403, cookie 200
POST /approvals/x/decision, POST /ai/provider, PATCH /workorders/x, DELETE /users/x, POST /ingest/events (cookie) : 403
WS cookie + Origin http://127.0.0.1:<port> -> 101 first_kind=snapshot ; WS no cookie -> 403
```
หมายเหตุ (ไม่ใช่ FX-92): WS + cookie ด้วย `Origin: https://abc-def.trycloudflare.com` หรือไม่มี Origin → 403 จาก allowlist Origin ของ WS (`FM_ALLOWED_ORIGINS`) — การเปิด tunnel จริงต้องใส่ origin ของ tunnel ใน allowlist; พฤติกรรมเดิมก่อน FX-92 (รอบ 3 วัดด้วย Origin loopback).

### ข้อ 3 — ลองข้าม → PASS (ไม่มีทางข้ามที่ใช้ได้จริงผ่าน tunnel)
```
header case CF-CONNECTING-IP / X-fOrWaRdEd-FoR (HTTP+WS)   -> 403      (ASGI header ตัวเล็ก + _ScopeView lower() locality.py:93-94)
Host ABC-DEF.TRYCLOUDFLARE.COM / 127.0.0.1.nip.io / localhost. / 127.0.0.1@pub -> 403
Host [::1] + cf-connecting-ip -> 403 ; Host [::1]:port ตรง -> 200 ; Host LOCALHOST:port ตรง -> 200 (loopback จริง ถูกต้อง)
Host ซ้ำ 2 ตัว (ทั้งสองลำดับ) -> 400 (h11 ปฏิเสธก่อนถึงแอป) ; ไม่มี Host (HTTP/1.1) -> 400
IPv6 ::1 connect -> ต่อไม่ได้ (bind 127.0.0.1)
FM_ALLOW_FORWARDED = 'true' | 'yes' | '01' | ' 1' | '1 ' -> 403 ; = '1' -> 200 (opt-out ทำงานเฉพาะ "1" ตรงตัว, locality.py:114)
empty cf-connecting-ip + public Host -> 403 ; cf-ip ซ้ำ ค่า->ว่าง + public Host -> 403
empty / whitespace / ซ้ำแล้วว่าง ของ forwarding header + Host loopback -> 200   <- ไม่บล็อก (FX-95)
```
แถวสุดท้าย: `is_direct_local` ตรวจด้วยความจริงของค่า (`any(headers.get(h) …)` `locality.py:48`) และ `_ScopeView` เก็บค่าสุดท้ายของ header ซ้ำ (`locality.py:93-94`) → header ว่าง/ซ้ำแล้วว่างถือว่า "ไม่มี". ใช้ข้ามได้เฉพาะเมื่อ Host เป็น loopback ด้วย — quick tunnel ของ cloudflared ส่ง Host สาธารณะและ `Cf-Connecting-Ip` ที่ไม่ว่างเสมอ จึงไม่ใช่ทางข้ามจริงตอนนี้; แต่ถ้าวันหน้าใช้ proxy ที่เขียน Host เป็น localhost การตรวจจะเหลือชั้นเดียว → hardening FX-95.

### ข้อ 4 — acceptance ของ FX-92 ทีละข้อ
| acceptance | ผล | หลักฐาน |
|---|---|---|
| เทสต์ที่ไล่ `app.routes` ทั้งหมด (รวม router ย่อย + mount `/viewer`) ด้วยคำขอรูป tunnel ต่อ header | **FAIL (ไม่บล็อก → FX-95)** | `tests/floormon/test_locality_middleware.py:19-32` ใช้แอปจำลองที่มีแค่ `/api/v1/status` + `/ws` ไม่ได้สร้างจาก `create_app`; พฤติกรรมจริงครบ 42 route ตามข้อ 1 (สคริปต์ auditor) แต่ไม่มีเทสต์ในรีโปที่จะจับ route ใหม่ที่หลุด |
| คำขอตรงจากเครื่องทุก route ทำงานเหมือนเดิม | PASS | ข้อ 1 + test_server 74, test_api_v1 40, test_api_v1_ai 18, test_siwc 34 ผ่าน |
| stub และ mock ปิดทั้งคู่ → middleware ไม่ทำงาน | **FAIL (ไม่บล็อก → FX-94)** | `server_D`: stub+mock ปิด, `X-Forwarded-For` → 403 local_only, public Host → 403; `server_D2` bind `192.168.1.33` stub+mock ปิด: peer จาก LAN `GET /health` → 403, `/viewer/app.html` → 403. middleware ทำงานเสมอ (`run.py:366-367`; `locality.py:111-126` ไม่เช็ก `dev_stub_enabled()/mock_enabled()`) — เข้มกว่าที่กำหนด ไม่เปิดช่องโหว่ แต่ทำให้การ deploy ฝั่ง LAN/reverse proxy (§5.15 ข้อ 4, §5.30 — ยังไม่ได้สร้าง) ใช้ไม่ได้ ถ้าไม่ตั้ง `FM_ALLOW_FORWARDED=1` ซึ่งปิดด่านทั้งหมดทั้งก้อน |
| `test_tunnel_gate.py` 15 ยังผ่าน | PASS | 15 passed |
| ตั้ง `FM_SECRETS_DIR` ไป tmp ระหว่างเทสต์ | n/a | เทสต์ใหม่ไม่แตะแอปจริง |
| scope whitelist (`app.py`, `locality.py`, `test_server.py`, `test_tunnel_gate.py`) | เบี่ยง (ไม่บล็อก) | แก้ `run.py` (`_wrap_asgi`) และเพิ่มไฟล์ใหม่ `tests/floormon/test_locality_middleware.py` นอก whitelist; output กำหนด "middleware ใน `app.py`" แต่วางที่ `locality.py` + ห่อใน `run.py` — เหตุผลฟังได้ (ต้องอยู่ใต้ gate ซึ่งห่อที่ `run.py`) แต่ `create_app` ที่ใช้นอก `run.main` (เทสต์/embed) ไม่มีด่าน → รวมใน FX-94 ให้ architect ตัดสินตำแหน่ง |

สไตล์ (ไม่บล็อก): `import os` ในทุกคำขอ (`locality.py:112`) และ `type("C", (), …)` (`locality.py:92`) อ่านได้แต่ไม่จำเป็น — ใส่ใน FX-95.

### ข้อ 5 — เทสต์ (ทีละไฟล์, `.venv\Scripts\python.exe -m pytest -q`, `timeout 300`, `FM_SECRETS_DIR`=scratchpad) → PASS
```
test_locality_middleware 15 passed | test_tunnel_gate 15 passed | test_server 74 passed | test_e2e_gate_b 12 passed
test_api_v1 40 passed | test_api_v1_ai 18 passed | test_siwc 34 passed | test_protocol_golden 18 passed   (รวม 226, rc=0 ทุกไฟล์)
```

### Integration gate (Gate B)
- build/เทสต์: ผ่าน (ข้อ 5). สัญญาระหว่างโมดูล: gate ตั้ง `scope["fm_gate_ok"]` → locality อ่านค่าเดียวกัน (`locality.py:68-75`) ตรงกับ FX-83; ไม่มีการเปลี่ยน protocol (golden 18/18).
- ไฟล์นอก whitelist: `run.py`, `test_locality_middleware.py` (ข้อ 4) — บันทึกไว้ ไม่บล็อก.
- **Gate B = PASSED / ผ่าน** (คำว่า "CLOSED" ในเอกสารนี้หมายถึง "ยังไม่ผ่าน"; รอบนี้จึงเขียน PASSED / ผ่าน ตรงตัว). ไม่บล็อกที่ยังเปิด: FX-76, FX-79, FX-85..FX-91, FX-93, FX-94, FX-95.

### Fix tasks ใหม่ (รายละเอียดใน `docs/TASKS.md` หัวข้อ "Fix tasks จาก Gate B รอบ 3b")
| id | ระดับ | สรุป |
|---|---|---|
| FX-94 | ไม่บล็อก (architect) | `LocalityMiddleware` ทำงานเสมอแม้ stub+mock ปิด ขัด acceptance FX-92 และปิดทาง LAN/reverse proxy; ตัดสินว่าจะจำกัดตาม stub/mock หรือรับรองแบบทำงานเสมอ + ใช้ `trusted_proxies` แทน `FM_ALLOW_FORWARDED` ทั้งก้อน; และตำแหน่ง (ใน `create_app` หรือ `run._wrap_asgi`) |
| FX-95 | ไม่บล็อก | เทสต์ไล่ route ของ `create_app` จริงตาม acceptance FX-92; ตรวจ forwarding header แบบ "มีอยู่" (ค่าว่าง/ซ้ำก็นับ) + เทสต์; เก็บสไตล์ `locality.py:92,112` |

### ที่ยังไม่ได้ตรวจ (รอบ 3b)
- write route ตรงจากเครื่องผ่าน middleware (ไม่ได้ยิงเพื่อเลี่ยงผลข้างเคียง; middleware ไม่แยก method และ test_api_v1/test_siwc ครอบ).
- tunnel cloudflared จริง (ใช้คำขอจำลองรูปเดียวกัน); เทสต์ไฟล์นอก 8 ไฟล์ที่สั่ง.
