# เปิดระบบ VISSANIC บนเครื่องนี้

## เปิด
- ดับเบิลคลิก `scripts\start.cmd` หรือ
- ใน PowerShell: `powershell -ExecutionPolicy Bypass -File scripts\start.ps1`

รอจนขึ้น `VISSANIC is running` แล้วเปิด http://127.0.0.1:8785/viewer/login.html
หน้าต่างต้องเปิดค้างไว้ **หยุดด้วย Ctrl+C** (หยุดครบทั้งเว็บเซิร์ฟเวอร์ แชท และตัวส่งต่อแชท)

## สิ่งที่สคริปต์ทำ
1. สตาร์ตคอนเทนเนอร์ฐานข้อมูล `cheng_pg` ถ้าหยุดอยู่ (ไม่แตะคอนเทนเนอร์อื่น)
2. เปิดตัวส่งต่อแชทภายในเครื่อง (`floormon/irc/local_server.py`) รหัสผ่านสุ่มใหม่ทุกครั้ง ไม่เก็บข้อความ
3. เปิดเว็บเซิร์ฟเวอร์และ chat gateway: ล็อกอินจริง, PostgreSQL, ฟังเฉพาะ `127.0.0.1`
4. จำลองอาคารตัวอย่างสำหรับหน้า "ผังตัวอย่าง" (ใช้สำเนาไฟล์ใน `data\run`)

สคริปต์ไม่แก้ฐานข้อมูล ถ้าขาดการอัปเดตจะแจ้งเป็นบรรทัด `note:`

## ตัวเลือก (ต่อท้ายคำสั่ง)
| ตัวเลือก | ผล |
|---|---|
| `--no-sample` | ไม่จำลองอาคารตัวอย่าง |
| `--floor-ai` | ให้ Codex CLI วาดผังจากรูป (**รูปถูกส่งไป OpenAI**) |
| `--port N` / `--chat-port N` | เปลี่ยนพอร์ต (Google sign-in ต้องตรงกับที่ลงทะเบียนไว้) |

## ครั้งแรกบนเครื่องใหม่
Python 3.11, `python -m venv .venv`, `.venv\Scripts\pip install -r requirements.txt`,
ฐานข้อมูลตาม `docs/DB_SETUP.md` (รวม migration ใน `floormon/store/migrations`),
สร้างบัญชีเจ้าของตาม `docs/ACCOUNTS.md`

## ถ้าเปิดไม่ได้
- `port ... is already in use` — มีระบบเปิดอยู่แล้ว ปิดก่อน
- `cannot connect to PostgreSQL` — เปิด Docker Desktop แล้วลองใหม่
- อื่น ๆ — ดู `data\logs\server.log` และ `gateway.log` (รอบก่อนหน้าคือ `.previous.log`)

## ข้อจำกัด
- เปิดจากเครื่องนี้เท่านั้น ยังไม่รองรับเครื่องอื่นในวง LAN (ต้องมี HTTPS)
- หน้าที่ยังไม่ได้สร้างจริงยังแสดงข้อมูลตัวอย่าง
- ไม่ได้ตั้งให้เปิดเองตอนบูตเครื่อง
