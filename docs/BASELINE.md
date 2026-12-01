# BASELINE — ผลเทสต์ชุดเดิมก่อนแตะโค้ด (T-00)

วัดเมื่อ 2026-11-26 บนเครื่องของผู้ใช้ (Windows 11, RAM ราว 8 GB) ก่อนเริ่ม task ใด ๆ ของ CHENG Floor Monitor
ผลนี้นับจากสภาพ working tree ที่มีการแก้ของผู้ใช้ค้างอยู่ (ดูหัวข้อสถานะ) — T-00 ไม่แก้ source และไม่แตะไฟล์เหล่านั้น

## สภาพแวดล้อม
- ระบบรัน: Windows (ไม่ได้รันใน WSL)
- Python 3.11.9, pytest 9.2.0, textual 8.2.8 (ติดตั้งใน `.venv/` ของโปรเจกต์ ตาม `requirements.txt` + `pytest`; ผู้ใช้อนุมัติ 2026-11-26; `.venv/` อยู่ใน `.gitignore` แล้ว)
- ไม่มี Ollama / เครือข่ายภายนอกที่ใช้เป็นเงื่อนไขของเทสต์ (ไม่ได้ตรวจว่าเทสต์ใดต้องใช้)

## สถานะ working tree (ก่อนรัน)
ไฟล์ที่ผู้ใช้แก้และยังไม่ commit (ห้ามแตะ/revert/commit แทน): `.env.example`, `ai/brain.py`, `cheng.py`, `cheng_tui.py`, `tests/test_brain_remote.py`, **`tests/test_tui.py`** (ข้อกำหนดเดิมของ T-00 ไม่ได้ระบุไฟล์นี้; พบตอนรัน — mtime ของไฟล์เป็นก่อนการรันนี้)
ไฟล์ untracked: `_probe_out.txt` และ `docs/*.md` ของงานนี้

## คำสั่งรัน (ทีละไฟล์ กัน RAM หมด)
```
cd D:\claude_workspace\ai-agent-cli
for f in tests/test_*.py; do PYTHONIOENCODING=utf-8 timeout 90 ./.venv/Scripts/python.exe -m pytest "$f" -q -p no:cacheprovider; done
```
เหตุผลที่ไม่รันทั้งชุดในคำสั่งเดียว: ครั้งแรก (`pytest tests`) ค้างเกิน 10 นาทีแล้วระบบหยุดงานเพราะหน่วยความจำของเครื่องเหลือน้อย — ไม่ใช่ผลของเทสต์

## ผลรวม (37 ไฟล์ใน `tests/`)
- ผ่าน **293**, ล้ม **3**, ข้าม **2** (ไม่นับ `tests/test_tui.py` ดูด้านล่าง)
- `tests/test_tui.py`: เก็บได้ 11 เทสต์ ผ่าน 5 ก่อนค้างที่เทสต์ที่ 6 (ครบเกิน timeout 90 วินาที) — อีก 5 เทสต์ไม่ได้รัน
- ข้อสังเกต: นับ `def test_` ได้ 243 แต่ผ่าน 293 เพราะมีเทสต์แบบ parametrize
- ผลทีละไฟล์: ดูตารางท้ายไฟล์

## เทสต์ที่ล้ม/ค้างอยู่แล้ว (ไม่แก้)
| เทสต์ | อาการ (ข้อความสั้น) |
|---|---|
| `tests/test_cli_commands.py::test_tui_handles_every_command_without_asking_model` | assert ว่าคำสั่ง `summarize` ต้องอยู่ในรายการคำสั่งของ TUI ไม่ผ่าน (อาจเกี่ยวกับไฟล์ที่ผู้ใช้แก้ค้างอยู่ ยังไม่ได้สรุปสาเหตุ) |
| `tests/test_mcp_client.py::test_connect_list_and_call` | `assert 'echo' in []` — client ไม่เห็นเครื่องมือจาก MCP server (ยังไม่ทราบสาเหตุ อาจเป็น subprocess/สภาพแวดล้อม Windows) |
| `tests/test_search_mcp_server.py::test_search_server_exposes_tools` | `{'fetch','search'} <= set()` — ไม่เห็นเครื่องมือ (อาการเดียวกับข้างบน) |
| `tests/test_tui.py::test_tui_slash_menu_filters_and_completes_command` (เทสต์ที่ 6) | ค้างเกิน 90 วินาที (ไม่ทราบว่าวนหรือรอ) — ที่เหลือในไฟล์ไม่ได้รัน |

สาเหตุเบื้องต้นยังไม่ได้สอบสวน (T-00 ห้ามแก้) ข้อมูลนี้ใช้แยกว่าอะไรพังเพราะงานของเราและอะไรพังอยู่แล้ว

## ที่ยังไม่ได้ทำ
- ไม่ได้รัน `eval/` (ต้องมี Ollama; ไม่ได้ตรวจ) — ถ้าต้องการ ให้ระบุเป็น task แยก
- รันซ้ำรอบที่ 2 (ทุกไฟล์ยกเว้น `test_tui.py`): ได้ 293 ผ่าน / 3 ล้ม / 2 ข้าม เท่ารอบแรก; `test_tui.py` ไม่ได้รันซ้ำ (ค้างทุกครั้งที่เจอ ใช้เวลา 90 วินาทีและกินแรม)
- ไม่ได้รันที่ WSL

## ผลทีละไฟล์
| ไฟล์ | เวลา | ผล |
|---|---|---|
| test_auth | 6s | 14 passed |
| test_brain | 4s | 8 passed |
| test_brain_remote | 2s | 7 passed |
| test_cli_commands | 2s | 1 failed, 27 passed |
| test_code_tools | 2s | 9 passed |
| test_compaction | 3s | 5 passed |
| test_diff_preview | 0s | 8 passed |
| test_eval | 1s | 2 passed |
| test_eventlog | 1s | 5 passed |
| test_excel_tools | 1s | 9 passed |
| test_fs_tools | 1s | 9 passed |
| test_handle_command | 4s | 8 passed |
| test_hardcore | 3s | 28 passed |
| test_hooks | 1s | 24 passed |
| test_integration | 1s | 5 passed |
| test_langchain_adapter | 1s | 1 skipped |
| test_mcp_client | 3s | 1 failed, 1 passed |
| test_memory | 2s | 5 passed |
| test_mentions | 1s | 6 passed |
| test_parallel | 1s | 5 passed |
| test_pydantic_agent | 0s | 1 skipped |
| test_retry | 2s | 5 passed |
| test_router | 0s | 8 passed |
| test_rules | 1s | 17 passed |
| test_search_mcp_server | 3s | 1 failed |
| test_session_key | 1s | 6 passed |
| test_sessions | 1s | 7 passed |
| test_shell_tools | 3s | 5 passed |
| test_skills | 2s | 14 passed |
| test_specialists | 1s | 12 passed |
| test_structured | 2s | 8 passed |
| test_tool_gating | 1s | 5 passed |
| test_tool_server | 3s | 7 passed |
| test_tui | 90s (timeout) | 5 passed, ค้างที่เทสต์ที่ 6, ที่เหลือไม่ได้รัน |
| test_usage | 2s | 5 passed |
| test_verify | 1s | 4 passed |
| test_web_tools | 0s | 5 passed |
