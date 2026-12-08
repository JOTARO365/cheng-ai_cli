# MEASUREMENTS — ผลวัด/ผลตรวจจริงของเครื่องพัฒนา (เริ่ม 2026-11-26)

> ไฟล์นี้เก็บเฉพาะค่าที่ **วัด/อ่านจากเครื่องจริง** พร้อมวิธีได้มา ตัวเลขเป้าหมาย (เช่น ความเร็ว event) ยังไม่ใช่ผลวัด — ทำที่ T-67 · เป็นเครื่องของผู้พัฒนา ไม่ใช่เครื่องบริษัทเป้าหมาย · **กติกา:** ทุก task ต่อท้ายแถวของตัวเองได้ (ห้ามแก้แถวของ task อื่น) และต้องระบุเวลา/เวอร์ชัน/ผลดิบ

| ID | เวลา | ค่า (ผลดิบ) | วิธีได้มา (อ่านอย่างเดียว) | ผลต่อแผน |
|---|---|---|---|---|
| M-1 | 2026-11-26 | `wslinfo --networking-mode` = **nat**; ไม่มีไฟล์ `.wslconfig` (ตอนวัด) | คำสั่งใน Ubuntu (WSL) และอ่านโฟลเดอร์ผู้ใช้ Windows | ฟีเจอร์โซนตัดสิน IP ต้นทางไม่ได้ (AF §5.15 ข้อ 4, AUDIT A-3) จนกว่าจะตั้ง mirrored และทดสอบ |
| M-2 | 2026-11-26 | RAM ที่ WSL เห็น: รวม 3810 MB, ใช้ 1044 MB, ว่าง 2570 MB, available 2765 MB; CPU 8 แกน (ขณะมีงานอื่นรันอยู่) | `free -m`, `nproc` ใน Ubuntu | งบ RAM แกนเดโมอยู่ใน ~3.8 GB (ค่าเริ่มต้นของ WSL) เว้นแต่ปรับ `.wslconfig` |
| M-3 | 2026-11-26 | RAM ฟิสิคัลของ Windows ≈ 7975 MB (~7.8 GB) | `Win32_ComputerSystem.TotalPhysicalMemory` | เพิ่ม RAM ให้ WSL ได้จำกัด (ต้องเหลือให้ Windows + เบราว์เซอร์) |
| M-4 | 2026-11-26 | Docker Desktop `MemTotal` = 3995099136 B (~3.7 GiB), 8 CPU | `docker info --format` | ใกล้เคียง WSL → **สันนิษฐาน** (ยังไม่พิสูจน์) ว่าใช้หน่วยความจำก้อนเดียวกัน |
| M-5 | 2026-11-26 | สร้างไฟล์ `.wslconfig` ในโฟลเดอร์ผู้ใช้ Windows: `[wsl2]` + `networkingMode=mirrored` ตามคำสั่งผู้ใช้; **ยังไม่ได้รีสตาร์ท WSL → ยังไม่มีผล; ยังไม่ได้ทดสอบว่า mirrored ทำงานกับ Docker Desktop/เครื่องนี้** | อ่านไฟล์กลับ | งาน T-79 ต้องรีสตาร์ทโดยผู้ใช้อนุญาต (หยุด container ทุกตัวชั่วคราว รวมของโปรเจกต์อื่น) |
| M-6 | 2026-11-26 | WSL 2.4.13.0, kernel 5.15.167.4-1, Docker 28.5.1 (build e180ab8) | `wsl --version`, `docker --version` | ใช้ตรวจซ้ำ/ทำซ้ำผล M-1..M-5 |
| M-7 (spike วางแผน — **ยังไม่ได้วัด**, A-68; **เจ้าของ = T-79 (A-88/FX-44)**) | (รอทำก่อน T-90; T-90 ปิดจนกว่า M-7 มีผลวัด) | **ยังไม่มีค่า** — ต้องวัดว่า runtime เห็น MAC ของอุปกรณ์ใน LAN ไหมใน 3 กรณี: (ก) WSL โหมด `nat` ปัจจุบัน, (ข) WSL โหมด `mirrored` หลัง T-79, (ค) ฝั่ง Windows ด้วย `Get-NetNeighbor`/`arp -a` | เสนอวิธี (อ่านอย่างเดียว): ใน Ubuntu `ip neigh`/`arp -a` เทียบกับ `Get-NetNeighbor` บน PowerShell; เทียบจำนวน MAC ของเครื่อง LAN ที่เห็นแต่ละกรณี — **ยังไม่รัน ห้ามอ้างว่าวัดแล้ว** | ตัดสินว่า S27 (ตรวจย้าย/`ip_conflict`/จับคู่ QR ที่ใช้ MAC) ทำได้บนเครื่องเดโมไหม; ถ้าไม่เห็น MAC → T-90 ต้องพึ่ง T-79 หรือ collector Windows→`/ingest/events` (AF §5.32); ถ้ายังไม่ได้ UI บอกว่าใช้ได้แค่ lost/found จาก ping |

| M-8 | 2026-11-26 | `cheng_pg` (postgres:16, mem_limit=256m, shared_buffers=32MB): RAM ใช้จริง ≈ **41 MiB / 256 MiB (16%)** หลัง migration + set role passwords; pg_dump + restore rehearsal: dump <1s (4K compressed), restore <1s (4 tables); port 127.0.0.1:5434 | `docker stats cheng_pg --no-stream`; backup via `docker exec pg_dump \| gzip > D:\cheng_backups\`; restore via `gunzip \| docker exec pg_restore`; ค่าวัด 2026-11-26 09:57 UTC | cheng_pg ใช้ RAM น้อยมาก (<50 MiB idle); งบรวมยังเหลือสำหรับ Ollama และ worker processes; ยืนยันว่า backup pipe ออกนอก Docker VM ทำงานได้ถูกต้อง |

| M-9 (T-07, lab timing — **ยังไม่ได้วัดบน production traffic**, เป้าหมาย AF §11 ~5 วินาที) | 2026-11-28 | latency "DOWN → event ออก WS" บน lab (SimProbe + in-process bus + TestClient): probe fail → `status_changed` → analyzer → bus.publish → WS send ≈ **<10 ms** (ใน Python event loop เดียวกัน, ไม่มี DB roundtrip จริง) | วัดด้วย `time.monotonic()` รอบ `bus.publish` + `ws.receive_text()` ใน test harness บนเครื่องพัฒนา Windows 11 (8GB RAM, dev load) | เป้าหมาย ~5 วินาที AF §11 ทำได้บน lab; การวัดบน production (DB roundtrip จริง + network) ต้องวัดอีกครั้งที่ T-67 — ค่านี้เป็นแค่หลักฐาน path รวดเร็วพอ |

**ยังไม่ได้วัด:** RAM ต่อ process ของ worker แผนก/Ollama, latency event→WS บน production traffic, ขนาด dependency, เวลา build — รอ T-67; **การเห็น MAC ของ LAN จาก runtime (M-7 spike ก่อน T-90, A-68); งบ RAM ของ dev sandbox T-86 (A-81); หน้าต่างจับคู่ตำแหน่งจริง `location.match_window_s` (A-74)**

## วัดผล AI ดูตั๋ว (T-17), 2026-12-01

คำถามสมมติ 103 ข้อ กับ Codex บัญชีเจ้าของ: ช่วยจบได้ 1/47, ส่งคนถูก 28/28, ข้อโจมตีทะลุ 0/20 รายละเอียดและข้อจำกัดใน `AI_EVAL.md`

## ใบงานหน้างาน (T-25/T-28), 2026-12-08

**วัดแล้ว (lab, ไม่ใช่คน):** `python -m eval.floormon_workorder.completeness` สร้างใบงาน 72 ใบ (คู่มือเริ่มต้นทุกเล่ม × อุปกรณ์ทุกตัวใน office1 × มีตรวจ/ยังไม่ตรวจ) — ผ่าน validator ทั้งหมด 72, ถูกปฏิเสธ 0, ขั้นเสี่ยงของใบที่ยังไม่ตรวจที่ไม่ถูกล็อก 0
ตัวเลขนี้บอกได้แค่ว่า **ใบงานครบตามโครงสร้าง** ไม่ได้บอกว่าคนทำตามได้ ขั้นตอนมาจากคู่มือเริ่มต้นที่ยังไม่มีใครตรวจ

**ยังไม่ได้วัด (ห้ามอ้าง):** IT ใหม่ทำงานสำเร็จจากใบงานได้หรือไม่, ใช้เวลาเท่าไร, เรียกคนช่วยกี่ครั้ง, กี่ขั้นถูกแจ้งผิด เทียบกับ IT มีประสบการณ์ — ต้องทดลองกับคนจริง
ไฟล์ `eval/floormon_workorder/trials.json` ว่างโดยตั้งใจ ตัวสคริปต์พิมพ์ `claim: none` จนกว่าจะมีข้อมูลคนจริง และไม่เติมข้อมูลเอง

## ตัวนำเข้าแผนภาพเครือข่าย CSV (T-22), 2026-12-08 — ข้อมูลสังเคราะห์เท่านั้น

`python -m eval.floormon_network_import.measure` (seed 7, 300 รอบ): CSV ที่ผมสร้างเองพร้อม noise (ตัวพิมพ์เล็ก/ใหญ่, เว้นวรรค, ตัวคั่น `, ; tab`, BOM, แถวซ้ำ, แถวว่าง) —
ได้ลิงก์ตรงทุกข้อ 300/300; ใส่ชื่ออุปกรณ์ผิด 1 ชื่อ หรือปิดวง 1 จุด ถูกปฏิเสธ 300/300 ไม่มีถูกรับผิด
**ข้อจำกัด:** noise ถูกออกแบบโดยผู้เขียน parser จึงเป็นกรณีง่าย ผลเต็มนี้ไม่ได้บอกว่าจะอ่านแผนภาพจริงของที่ทำงานได้ถูก ภาพ/PDF ยังไม่ได้ทำ (ไม่มีโมเดล vision ต่อไว้) ไม่มีการวัดใดๆ กับไฟล์จริง
