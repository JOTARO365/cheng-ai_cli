# อัปเดตที่ลงลายเซ็น และ rollback (T-97 ส่วนที่สอง)

**สถานะ (2026-12-05): เขียนและทดสอบในโฟลเดอร์จำลอง ยังไม่เคยลองกับระบบที่ติดตั้งจริง ยังไม่ audit**

## หลักการ
- แพ็กเกจอัปเดตคือ zip: `manifest.json` (รายการไฟล์ + sha256 + ขนาด) + `manifest.sig` (ลายเซ็น Ed25519 ของ manifest) + `payload/<ไฟล์>`
- คนออกอัปเดตเก็บ **private key ไว้นอกเครื่องที่ติดตั้ง** เครื่องที่ติดตั้งมีแค่ public key ที่ `deploy\update\trusted_public.key`
- ตรวจทุกอย่างก่อนเขียนไฟล์แรก ถ้าข้อใดไม่ผ่านปฏิเสธทั้งแพ็กเกจ: ลายเซ็น, hash ทุกไฟล์, สมาชิก zip ต้องตรงกับ manifest พอดี (ไม่มีเกิน ไม่มีขาด), ขนาด, ชื่อไฟล์
- ชื่อไฟล์ที่อนุญาต: `floormon/`, `scripts/`, `docs/`, `requirements.txt` และนามสกุลที่กำหนดเท่านั้น **ห้าม** `data/`, `deploy/` (รวมความลับและ public key), `.git`, `.venv`, ไฟล์ซ่อน, `floormon/update/` (ตัวอัปเดตเองจะไม่ถูกแทนด้วยอัปเดต เพราะมันต้องย้อนอัปเดตที่พังได้), เส้นทาง `..` หรือ absolute หรือ `\` หรือไดรฟ์ และลิงก์
- ห้ามย้อนเวอร์ชัน (กันเล่นซ้ำแพ็กเกจเก่าที่มีช่องโหว่) เวอร์ชันต้องใหม่กว่าที่ลงอยู่
- อัปเดตทำเป็นธุรกรรมเดียว: สำรองไฟล์ที่จะถูกแทนที่/ลบ → จดสมุดบันทึกว่า "applying" **ก่อน** เขียนไฟล์แรก → เขียน (ไฟล์ชั่วคราวแล้วสลับ) → ตรวจ (ไฟล์ .py ทุกตัวต้อง compile ผ่าน และ `floormon.launch` กับ `floormon.server.app` ต้อง import ได้) ถ้าพลาดตรงไหน คืนไฟล์ทุกตัว
- เขียนสำเร็จ = สถานะ "pending" แล้วขอให้ตัวดูแลรีสตาร์ตระบบ (ไฟล์ `data\updates\restart.flag` ไม่ต้องสิทธิ์ผู้ดูแล)
  - ระบบรันดีครบ 2 นาที → ยืนยันเอง ("confirmed")
  - ระบบหยุดเองซ้ำ 3 ครั้งระหว่าง pending → **ย้อนกลับเองโดยไม่ต้องมีคน**
  - เครื่องดับกลางการเขียน (สถานะ "applying" ค้าง) → ตอนเริ่มบริการครั้งหน้าย้อนให้
- อัปเดตตัวที่สองต้องรอตัวแรกยืนยันหรือย้อนก่อน เก็บสำรอง 3 ชุดล่าสุด

## ใช้อย่างไร
```
.venv\Scripts\python.exe -m floormon.update keygen --out D:\keys\vissanic        (ครั้งเดียว เก็บ private.key ไว้ที่ปลอดภัย)
copy D:\keys\vissanic\public.key deploy\update\trusted_public.key                  (บนเครื่องที่จะติดตั้ง)
.venv\Scripts\python.exe -m floormon.update build --version 1.0.1 --key D:\keys\vissanic\private.key --out update.zip
.venv\Scripts\python.exe -m floormon.update verify update.zip
.venv\Scripts\python.exe -m floormon.update apply update.zip
.venv\Scripts\python.exe -m floormon.update status | confirm | rollback
```
`build` เอาไฟล์ที่ git ติดตามอยู่ตามกฎข้างบน `keygen` ปฏิเสธการเขียนคีย์ไว้ในโฟลเดอร์ของโปรแกรม

## สิ่งที่ไม่ครอบคลุม (ตั้งใจ)
- **Migration ฐานข้อมูล:** แพ็กเกจไม่รัน migration และ rollback ไม่ย้อน migration ที่ลงไปแล้ว อัปเดตที่ต้องมี migration ให้ลง migration แยกโดยผู้ดูแลและออกแบบให้เวอร์ชันเก่ายังใช้ได้
- **ตัวบริการเอง** (`floormon/service/`) ถูกโหลดอยู่ในโปรเซสของบริการ ถ้าอัปเดตแก้ไฟล์นั้น ต้องรีสตาร์ตบริการ (`Restart-Service VISSANIC`) จึงมีผล
- ไม่มีการเก็บ public key ไว้หลายดอก/การหมุนคีย์ ถ้า private key รั่วต้องเปลี่ยนไฟล์ public key ด้วยมือ
- เครื่องทดสอบที่ลงจริงด้วยอัปเดตที่จงใจให้พัง ยังไม่ได้ทำ (ทดสอบแล้วในโฟลเดอร์จำลอง)
