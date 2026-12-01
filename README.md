# VISSANIC — AI IT monitor สำหรับบริษัทขนาดเล็ก

ดูสถานะเครือข่ายจาก **ผังชั้นของจริง** รู้ว่าอะไรล่ม ที่ห้องไหน แล้วตามงานต่อจนปิดได้ในที่เดียว
สำหรับฝ่าย IT ที่มีคนน้อย ใช้ได้ทั้งภาษาไทยและอังกฤษ

> **In English:** a prototype IT monitoring system for a small company. It pings real devices placed
> on floor plans you draw, groups an outage into one incident, turns it into a ticket and an on-site
> work order, and lets IT staff ask an AI assistant about the current state. Python (FastAPI),
> PostgreSQL and plain JavaScript. Runs on one machine; not security audited.

**สถานะ: prototype** — เปิดใช้ได้บนเครื่องเดียว (`127.0.0.1`) ยังไม่ผ่านการ security audit

## ทำอะไรได้

| เรื่อง | รายละเอียด |
|---|---|
| ผังและสถานะ | วาดผังเอง (ห้อง กำแพง ประตู หรือลอกเส้นจากรูป) ค้นอุปกรณ์ในวง LAN แล้วลากลงผัง สถานะมาจากการ ping จริง และดู ARP เพิ่มบน Windows |
| เส้นเชื่อมต่อ | กรองดูได้ (ซ่อน / ทั้งหมด / เฉพาะที่มีปัญหา) เส้นเดินตามกำแพง การต่อที่ยังไม่ได้บันทึกแสดงเป็นเส้นประและบอกว่าเป็นการคาด |
| เหตุการณ์ | อุปกรณ์ต้นทางล่มจนปลายทางหายตาม นับเป็นเหตุเดียวพร้อมต้นเหตุ รับทราบและปิดได้ |
| ตั๋วงานและใบงาน | เปิดตั๋วจากเหตุการณ์ มีเวลา SLA พร้อมแจ้งเตือน; ใบงานมีรายการตรวจตามชนิดอุปกรณ์ ปิดงานทั้งที่อุปกรณ์ยังไม่ปกติต้องบันทึกผล |
| การอนุมัติ | ขั้นที่กระทบการใช้งานต้องให้เจ้าของหรือผู้ดูแล IT อนุมัติ ใช้ได้ครั้งเดียว |
| พนักงานแจ้งปัญหา | พนักงานแจ้งเรื่องและดูสถานะเรื่องของตัวเอง เปิดให้ใช้จากวง LAN ผ่าน HTTPS ได้ (ปิดไว้เป็นค่าเริ่มต้น) รับเชิญด้วยลิงก์ใช้ครั้งเดียว |
| แจ้งเตือน | อีเมล (SMTP ผ่าน TLS) และ IRC; แชททีมในหน้าเว็บ |
| ผู้ใช้ | ชื่อผู้ใช้และรหัสผ่าน หรือ Google sign-in (เฉพาะคนที่ได้รับเชิญ) 5 บทบาท 7 แผนก |
| AI วิเคราะห์เคส | เจ้าของกดส่งตั๋วให้ AI (เห็นข้อความก่อนส่ง) AI เสนอวิธีแก้หรือบอกว่าต้องใช้คน IT อนุมัติข้อความก่อนถึงพนักงาน |
| ตั้งค่าการใช้จากวง LAN | หน้าเซิร์ฟเวอร์: เปิดปิด เลือก IP และพอร์ต เลือกส่วนที่พนักงานใช้ได้ คัดลอกที่อยู่ ดาวน์โหลดใบรับรอง |
| Backup / Cert | เตือนเมื่อไฟล์สำรองไม่มา เล็กผิดปกติ หรือถึงกำหนดทดสอบกู้คืน; ใบรับรอง พอร์ต DNS และวันหมดอายุ (อ่านอย่างเดียว) |
| ที่อยู่ของเครื่อง | เตือนเมื่อ IP ชน เครื่องถูกเปลี่ยน หรือย้าย IP (ดูจาก MAC ในวงเดียวกัน; อ่านอย่างเดียว ยังไม่ได้ลองกับเครือข่ายจริง) |
| สถานะเครื่องพิมพ์ | อ่านกระดาษติด หมึก ข้อความบนจอ และจำนวนหน้า ผ่าน IPP และ SNMP (อ่านอย่างเดียว ยังไม่ได้ลองกับเครื่องจริง) |
| สั่งงานบนคอมพิวเตอร์ | รันคำสั่งจากรายการที่กำหนด (ตรวจสภาพ, DNS, บริการพิมพ์, คิวพิมพ์, รีสตาร์ต) หลังผู้อนุมัติเห็นเครื่อง ผลกระทบ และคำสั่งจริง ผ่านตัวช่วยบนเครื่อง (ยังไม่ได้ติดตั้งบนเครื่องจริง) |
| Audit log | บันทึกว่าใครทำอะไร ต่อกันเป็น hash chain และตรวจความต่อเนื่องได้ |
| ผู้ช่วย AI | ถามเรื่องปัญหา IT โดยเลือกแนบสถานะระบบได้ (ตัดเลข IPv4 ออก) เลือกผู้ให้บริการ: Claude, OpenAI, Gemini, DeepSeek API, โมเดลในเครื่อง (Ollama หรือแบบ OpenAI-compatible) หรือ Codex CLI (ทดลอง เฉพาะเจ้าของ) |

### หน้าเว็บ
ใช้งานจริง 17 หน้า: ผังและสถานะ, เหตุการณ์, รออนุมัติ, ผู้ช่วย AI, ใบงาน, ตั๋วงาน/SLA, แจ้งปัญหา IT
(สำหรับพนักงาน), ผังอาคารและชั้น, อุปกรณ์และการตรวจ, การแจ้งเตือน, ผู้ใช้, แผนกและบทบาท,
ผู้ให้บริการ AI, คอมพิวเตอร์ที่สั่งงานได้, เซิร์ฟเวอร์, Backup / Cert, Audit log

ยังเป็นข้อมูลตัวอย่างหรือหน้าเปล่า 7 หน้า: File Doctor, Device Audit, Backup, คลังความรู้,
ตัวเชื่อม, เซิร์ฟเวอร์, Setup Wizard

## โครงสร้างระบบ

```mermaid
flowchart LR
  B["เบราว์เซอร์<br/>HTML + JavaScript"] -->|HTTP, WebSocket| S["web server<br/>FastAPI"]
  B -->|WebSocket| G["chat gateway"]
  G <--> R["chat relay / IRC"]
  S <--> R
  S <--> DB[("PostgreSQL")]
  S -->|ping, ARP| D["อุปกรณ์ในวง LAN"]
  S -->|SMTP| M["อีเมล"]
  S -.->|เมื่อผู้ใช้ถาม| AI["ผู้ให้บริการ AI"]
```

## ลองดูเร็ว ๆ (ไม่ต้องมีฐานข้อมูล)

ข้อมูลจำลอง เก็บในหน่วยความจำ และ **ข้ามการล็อกอิน** ใช้บนเครื่องตัวเองเท่านั้น
พัฒนาและทดสอบบน Windows 11 กับ Python 3.11

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
powershell -ExecutionPolicy Bypass -File scripts\dev\run_demo.ps1
```

เปิด http://127.0.0.1:8765/viewer/app.html?building=rpd (อาคารตัวอย่าง)
ลองทำให้อุปกรณ์ล่มจากอีกหน้าต่างหนึ่ง แล้วสั่งคืนค่า:

```powershell
.\.venv\Scripts\python.exe -m floormon.lab down sw-core --scenario floormon/lab/scenarios/rpd_all_ok.json
.\.venv\Scripts\python.exe -m floormon.lab reset --scenario floormon/lab/scenarios/rpd_all_ok.json
```

## ติดตั้งแบบใช้จริง (ล็อกอินจริง + PostgreSQL)

ต้องมี Docker Desktop เพิ่ม

```powershell
.\scripts\db\generate_passwords.ps1                      # สร้างไฟล์รหัสผ่านฐานข้อมูล (ไม่อยู่ใน git)
cd deploy\db; docker compose up -d; cd ..\..             # PostgreSQL ที่ 127.0.0.1:5434
.\.venv\Scripts\python.exe -m floormon.store.migration_runner --password-file deploy\db\secrets\pg_superuser_password
# ตั้งรหัสให้ role ของฐานข้อมูล: docs/DB_SETUP.md หัวข้อ "Set role passwords"
.\.venv\Scripts\python.exe -m floormon.accounts.cli create-owner
.\scripts\start.cmd
```

เปิด http://127.0.0.1:8785/viewer/login.html · หยุดด้วย Ctrl+C
(ยังไม่ได้ลองติดตั้งจากเครื่องเปล่ารวดเดียวครบทุกขั้น)

คู่มือแยกเรื่อง: [เปิดระบบ](docs/RUNNING.md) · [ฐานข้อมูล](docs/DB_SETUP.md) ·
[บัญชีและ Google sign-in](docs/ACCOUNTS.md) · [ผู้ให้บริการ AI](docs/AI_PROVIDERS.md) ·
[ตั๋วงานและใบงาน](docs/TICKETS.md) ·
[ใช้จากวง LAN](docs/LAN.md) ·
[สั่งงานบนคอมพิวเตอร์](docs/AGENT.md) ·
[สถานะเครื่องพิมพ์](docs/PRINTERS.md) ·
[ที่อยู่ของเครื่อง](docs/ADDRESSES.md) ·
[Backup / Cert](docs/WATCH.md) ·
[ของที่มีเทียบแผน](docs/STATUS_VS_PLAN.md) · [อีเมล](docs/EMAIL_SETUP.md) · [API](docs/API_V1.md)

## ความปลอดภัยที่ทำไว้
- ระบบหลักในโหมดล็อกอินจริงฟังเฉพาะ `127.0.0.1`; คำขอที่ผ่าน proxy หรือ tunnel ถูกปฏิเสธเป็นค่าเริ่มต้น
- การใช้จากวง LAN เป็นเว็บแยกผ่าน HTTPS ที่มีเฉพาะหน้าของพนักงาน บัญชีเจ้าของและ IT ล็อกอินจากที่นั่นไม่ได้
- เมื่อเปิดล็อกอินจริง API ปิดไว้ก่อน ต้องมีบทบาทที่อนุญาต; คำขอเขียนตรวจ Origin
- รหัสผ่านเก็บเป็น scrypt hash; session cookie เป็น HttpOnly และ SameSite=Strict
- หน้าเว็บใช้ CSP และแสดงข้อความจากผู้ใช้เป็นข้อความล้วน
- รหัสผ่านฐานข้อมูล API key และ client secret อยู่นอก git
- ระบบส่งข้อความให้ AI ภายนอกเฉพาะเมื่อผู้ใช้สั่ง (ถามผู้ช่วย ลองส่งข้อความ ให้ AI วิเคราะห์ตั๋ว หรือให้ AI วาดผังจากรูป)

รายละเอียดการออกแบบ: [docs/SECURITY.md](docs/SECURITY.md) (บางข้อเป็นแผน ยังไม่ได้ทำ)

## ทดสอบ

```powershell
.\.venv\Scripts\python.exe -m pytest tests\floormon\test_work.py -q     # ทีละไฟล์ (เครื่องแรมน้อย)
node --test tests/floormon/viewer/*.mjs
```

ผลบนเครื่องพัฒนา 2026-12-01: Python (`tests/floormon`, `tests/providers`) ผ่าน 2,326 ข้อ ข้าม 1,
JavaScript ผ่าน 914 ข้อ บางชุดต้องมี PostgreSQL และใช้ฐานข้อมูลชั่วคราว

## ข้อจำกัดตอนนี้
- ฝ่าย IT ใช้จากเครื่องที่รันเซิร์ฟเวอร์เท่านั้น จากเครื่องอื่นใช้ได้เฉพาะหน้าแจ้งปัญหาของพนักงาน และยังไม่ได้ทดลองบนอุปกรณ์จริง
- ระบบหา topology ของสายเองไม่ได้ (ต้องอ่านจากสวิตช์ที่จัดการได้)
- ตัวตรวจ loop / flapping / packet loss และแบนด์วิดท์ มีตรรกะและชุดทดสอบด้วยข้อมูลจำลอง ยังไม่ต่อกับอุปกรณ์จริง
- ผู้ให้บริการ AI แบบคลาวด์และโมเดลในเครื่องทดสอบด้วยตัวจำลองเท่านั้น; Sign in with ChatGPT ยังเข้าไม่สำเร็จ
- ขั้นตอนในใบงานเป็นแม่แบบที่ยังไม่ผ่านการทบทวนโดยฝ่าย IT; ยังไม่มีการส่งต่อเวรเมื่อไม่มีคนรับเรื่อง
- การแก้อุปกรณ์อัตโนมัติ, chatbot สำหรับพนักงาน และ agent ต่อแผนก อยู่ในแผน ยังไม่ได้สร้าง

## โครงสร้างโฟลเดอร์

| โฟลเดอร์ | เนื้อหา |
|---|---|
| `floormon/` | ระบบ VISSANIC: server, viewer, ผังของผู้ใช้, analyzer, บัญชี, AI, ตั๋วงาน |
| `floormon/store/migrations/` | โครงสร้างฐานข้อมูล |
| `deploy/`, `scripts/` | PostgreSQL ใน Docker และสคริปต์เปิดระบบ |
| `tests/` | ชุดทดสอบ |
| `docs/` | การออกแบบ ([architecture](docs/ARCHITECTURE_FLOORMON.md)), รายการงาน, ผลตรวจรับ |
| `ai/`, `main.py`, `cheng.py` และอื่น ๆ | โปรแกรม agent ในเทอร์มินัลที่เป็นจุดเริ่มต้น: [docs/CLI_AGENT.md](docs/CLI_AGENT.md) |
