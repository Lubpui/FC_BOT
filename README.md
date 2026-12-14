# FC_BOT — บอท FC Mobile บน MuMu

**ติดตั้งบนเครื่องใหม่: ดู [docs/SETUP.md](docs/SETUP.md)** (สรุป: `git clone` → `setup.bat` → `run_fcbot.bat`)
เปิดหน้าควบคุม: ดับเบิลคลิก `run_fcbot.bat` (หรือ `python gui.py`)

## ไม่ต้องตั้ง port / ขนาดจอเอง
- หา emu จาก `MuMuManager.exe info -v all` (ได้ adb_port ของทุก instance) ถ้าไม่มี จะสแกน port 16384+32*i, 5555-5585
- emu ตัวเดียวที่เปิดหลาย port จะตัดตัวซ้ำออก โดยดูจาก boot_id
- ใช้เฉพาะบางเครื่อง (เช่น มือถือจริงผ่าน adb wifi): ใส่ใน `config.local.json` เช่น
  `{"devices": ["10.0.0.135:5555", "10.0.0.150:5555"]}` บอทจะใช้แค่เครื่องเหล่านี้ ไม่หา MuMu / ไม่สแกน port
- ขนาดจอวัดจากภาพ screencap จริง (`wm size` บน MuMu ให้ค่าแนวตั้ง จึงไม่ใช้)
- พิกัดและกรอบ OCR ทั้งหมดเขียนบนจอฐาน 1280x720 แล้วจะคูณ scale ให้ตามจอจริง (ถ้าจอไม่ใช่ 16:9 GUI จะเตือน)
- ปุ่มในแมตช์ใช้ multi-touch ผ่าน sendevent (ต้องมี root) ซึ่งแปลงพิกัดตามการหมุนจอให้เอง
- เครื่องที่ไม่มีจอสัมผัสใน /dev/input (เช่น มือถือถอดจอ) จะใช้ `bin/maatouch` แทนเอง
  ([MaaTouch](https://github.com/MaaAssistantArknights/MaaTouch) v1.1.0, push ไป `/data/local/tmp` ให้อัตโนมัติ)
  บังคับได้ด้วย `"touch_backend": "maatouch"` / `"sendevent"` เช็คด้วย `python fcbot.py touchtest -s SERIAL`

## โครงสร้าง
| ไฟล์ | หน้าที่ |
|---|---|
| `gui.py` | หน้าควบคุม (dark) แท็บ อุปกรณ์ / บัญชี / ตั้งค่า |
| `fcbot.py` | CLI สำหรับทดสอบทีละคำสั่ง |
| `core/emulator.py` | หา emu + ต่อ adb |
| `core/screen.py` | จับจอ + แปลงพิกัดจอฐาน -> จอจริง |
| `core/touch.py` | multi-touch (stick + ปุ่ม พร้อมกัน) |
| `core/vision.py` | OCR เฉพาะกรอบ + template matching |
| `core/flow.py` | ตัวรัน flow แบบ "เห็นหน้าไหน ทำอะไร" + flow รอบแรก |
| `core/savefile.py` | backup / restore / ล้างบัญชี |
| `core/accounts.py` | คลังบัญชี `.fcsave` + คิว (lock file) |
| `core/worker.py` | งานของ emu แต่ละตัว (thread) |

## ไฟล์เซฟของบัญชี (ทดสอบย้ายข้ามเครื่องแล้ว)
อยู่ใน `/data/data/com.ea.gp.fifamobile/`:
- `files/Electronic Arts/.../eadp-sdk/persistence/PROD/*.dat` ตัวตนบัญชี (`eadp.identity_0.anonymous.dat`) + deviceUuid
- `files/loginSetting`, `files/LastLoginTimeStamp` ถ้าไม่มี เกมจะถามวิธีล็อกอินใหม่
- `shared_prefs` ถ้าไม่มี เกมจะถามวันเกิดใหม่
- `databases`

ไฟล์ resource ใหญ่ (`files/WO4RT...` ~270MB, `cache_fcm`) ไม่ต้องย้าย และตอนล้างบัญชีจะไม่ถูกลบ

ไฟล์ `.fcsave` = tar.gz + `fcbot_meta.json` ตอน restore จะลบเซฟเดิมก่อน → แตกไฟล์ → chown เป็น uid ของแอป → restorecon

สถานะบัญชี (stage, last_daily, kickoff_day, play_style, note ฯลฯ) เก็บ 2 ที่: `<output>/_state.json` (ไว้อ่านเร็ว) และใน `fcbot_meta.json` ของแต่ละไฟล์
ก็อปแค่ไฟล์ `.fcsave` ไปเครื่องอื่นได้เลย บอทจะดึงสถานะจากในไฟล์มาสร้าง `_state.json` ให้เอง (ไฟล์ที่ใหม่กว่าสถานะที่จำไว้จะถูกอ่านใหม่)

## โฟลเดอร์ input / output (แบบ PES) + แบบเล่น
ตั้งในแท็บ ตั้งค่า (บันทึกลง `config.local.json`):
- `input_dir` โฟลเดอร์ดึงไฟล์มาใช้: โหมดฟาร์มหยิบ `.fcsave` จากที่นี่ (เรียงชื่อ) + lock กันสอง emu แย่งกัน
- `output_dir` โฟลเดอร์ย้ายไฟล์ไปวาง: เล่นจบรอบแล้วเซฟลงที่นี่และลบจาก input, บัญชีใหม่เก็บที่นี่, มี `_history`, `.locks`, `_state.json`
- `daily_from_output` (true) บัญชีใน output กลับมาเล่นวันถัดไปด้วย
- ไม่ตั้ง input/output = ใช้ `accounts_dir` เป็นทั้งสองอย่าง (แบบเดิม)

แบบเล่น (เลือกบนหัวโปรแกรมก่อนกดเริ่ม, `play_style`; ฝังลงบัญชีครั้งแรกที่เล่น รอบหลังจะทำแบบเดิมเสมอ):
- เล่นจบในวันเดียว (`all`): รอบแรกเล่นจนภารกิจ Kick Off 7 วันครบ วันต่อไปเข้ามารับของอย่างเดียว (`claim`)
- เล่นแยกรายวัน (`daily`): เล่นวันละ `h2h_matches` นัด + งานรายวัน

แมตช์เล่นตาม `match_modes` (ค่าเริ่ม `["manager", "h2h"]`): Manager Mode ก่อน (เกมเล่นเอง ~7 นาที, รางวัลวันละ 5 ตา
อ่านจากหน้า AUTO MATCH SETTINGS แล้วปิดด้วย X) ครบแล้วต่อ H2H (เจอผู้เล่นจริง) ทั้งสองโหมดนับภารกิจยิงประตู
- Kick Off ครบ 7/7 แล้ว = รับของอย่างเดียวทุกแบบ

ลำดับคิว (แท็บบัญชี + ตอนหยิบงานจริงใช้ลำดับเดียวกัน): ยังไม่จบ tutorial → Kick Off ตามหลัง (นับจาก `created`) → `last_daily` เก่าสุด
ทำแล้ววันนี้ / พลาด 3 ครั้งติด = ข้าม  แท็บบัญชีมีช่อง "ถ้ากดเริ่มตอนนี้จะทำอะไร" บอกแผนของแต่ละบัญชี

## emu ที่ใช้ฟาร์มต้องไม่มีบัญชี Google
ถ้ามี เกมจะล็อกอิน Google Play Games เอง (ผ่าน Google Play Services ปิดแอป Play Games ไม่ช่วย) แล้วได้บัญชีเดิมทุกครั้ง
GUI จะเตือน และโหมดสร้างบัญชีใหม่จะไม่รันบน emu ที่มีบัญชี Google

## CLI
```
python fcbot.py devices
python fcbot.py launch --all
python fcbot.py screenshot -s 127.0.0.1:16416
python fcbot.py tap 640 360 -s ...
python fcbot.py backup x.fcsave -s ...
python fcbot.py restore x.fcsave -s ... --launch
python fcbot.py wipe -s ...            # ล้างเฉพาะบัญชี (--full = ทั้งแอป)
python fcbot.py snapshot NAME -s ... / diff A B   # หาไฟล์ที่เปลี่ยน
```
