"""สุ่ม (Draft) ในโหมดดอง: เลือกตู้ตามเลข -> กด 1 DRAFT / 10 DRAFTS ตามจำนวนครั้ง -> อ่านชื่อนักเตะที่ได้

ตั้งค่าใน config (แก้ได้ในแท็บตั้งค่าของ GUI):
  gacha_enabled  : ติ๊ก "สุ่มด้วย" ในโหมดดอง
  gacha_boxes    : [{"slot": 3, "x10": false, "count": 5}, ...]
                   slot  = ตู้ที่เท่าไหร่ในรายการซ้ายของหน้า DRAFT (นับจากบน เริ่ม 1)
                   x10   = true กด 10 DRAFTS / false กด 1 DRAFT
                   count = กดกี่ครั้ง (0 = กดจนตั๋วหมดและซื้อด้วยเพชรไม่ไหวแล้ว)
  gacha_buy_gems : ตั๋วไม่พอ -> ซื้อด้วยเพชร (ใบละ 3,000) ไม่ใช้ FC Points (เงินจริง) เด็ดขาด
  gacha_wanted   : ["MARCELO", "PETIT", ...] ได้ตัวไหนชื่อจะไปอยู่หน้าชื่อไฟล์บัญชี (แบบ PES_M)

ลำดับตู้ในหน้า DRAFT เปลี่ยนตามอีเวนต์ของเกม ต้องคอยดูให้เลขตู้ตรงกับตู้ที่ต้องการ (log จะบอกชื่อตู้ที่เลือกได้)
"""
from __future__ import annotations

import re
import time

from . import ui
from .flow import Ctx, go_home, handle_rewards, pick_reward

HOME_BANNER_TITLE = (655, 135, 1240, 178)   # ชื่อแบนเนอร์ขวาบนของหน้าหลัก (หมุนเปลี่ยนเอง)
HOME_BANNER_TAP = (940, 300)
PAGE_TITLE = (110, 15, 520, 60)
BOX_TITLE = (270, 70, 840, 115)              # ชื่อตู้ที่เลือกอยู่ เช่น SHAPESHIFTERS DRAFT C
LIST_X = 128                                 # รายการตู้ด้านซ้าย
LIST_TOP_Y = 145                             # ตู้ที่ 1 (ตอนเลื่อนรายการขึ้นบนสุด)
LIST_STEP = 108                              # ระยะห่างระหว่างตู้
LIST_VISIBLE = 6                             # ตู้ที่ 6 โผล่ครึ่งใบแต่ยังกดได้
BTN_X1 = (655, 648)
BTN_X10 = (1055, 648)
BTN_X1_TEXT = (490, 630, 700, 668)           # ตัวหนังสือ "1 DRAFT" (กรอบกว้างกว่านี้ไอคอนตั๋วทำ OCR เพี้ยน)
GEM_COUNT = (780, 22, 865, 52)               # จำนวนเพชรมุมบนของหน้า DRAFT
SHOP_TEXT = (250, 285, 1030, 380)            # dialog "Insufficient FC Draft Vouchers. Spend 3,000 Gem or ..."
SHOP_BUY_GEM = (450, 481)                    # ปุ่ม PURCHASE ฝั่งเพชร (ฝั่งขวาคือ FC Points ห้ามกด)
SHOP_CLOSE = (1007, 238)
SKIP_TEXT = (480, 662, 800, 708)             # "Tap to Skip" ระหว่างอนิเมชัน
# แถบชื่อนักเตะบนการ์ดในหน้าผลสุ่ม: การ์ดอยู่กลางจอแนวตั้งเสมอ ชื่ออยู่ y ~365-400 ทุกใบ (วัดจาก NWANERI / BECKHAM)
# อ่านทั้งแถบทีเดียว: ชื่อตัวขาว (การ์ดอีเวนต์) ใช้ read_white / ตัวเข้มบนการ์ดทองใช้ read ปกติ
RESULT_BANDS = [(120, 362, 1160, 402)]
MAX_PULLS = 60                               # กันวนไม่จบตอน count = 0


def _norm(s: str) -> str:
    return re.sub(r'[^a-z0-9]', '', s.lower())


def parse_boxes(cfg: dict) -> list[dict]:
    out = []
    for b in cfg.get('gacha_boxes') or []:
        try:
            out.append({'slot': max(1, int(b.get('slot', 1))), 'x10': bool(b.get('x10', False)),
                        'count': max(0, int(b.get('count', 0)))})
        except (TypeError, ValueError, AttributeError):
            continue
    return out


def boxes_to_text(boxes: list[dict]) -> str:
    """[{'slot':3,'x10':False,'count':5}] -> '3:1:5' (ตู้:แบบ:ครั้ง) ไว้แสดงในช่องตั้งค่า"""
    return ', '.join(f"{b['slot']}:{10 if b['x10'] else 1}:{b['count']}" for b in boxes)


def boxes_from_text(text: str) -> list[dict]:
    """'3:1:5, 6:10:0' -> [{'slot':3,'x10':False,'count':5}, {'slot':6,'x10':True,'count':0}]"""
    out = []
    for part in re.split(r'[,\s]+', text.strip()):
        m = re.fullmatch(r'(\d+):(1|10):(\d+)', part)
        if m:
            out.append({'slot': max(1, int(m.group(1))), 'x10': m.group(2) == '10', 'count': int(m.group(3))})
    return out


def safe_name(name: str) -> str:
    """ชื่อนักเตะสำหรับใส่ในชื่อไฟล์: เหลือแค่ A-Z 0-9 (เช่น 'De Bruyne' -> 'DEBRUYNE')"""
    return re.sub(r'[^A-Z0-9]', '', name.upper())


def read_result(v) -> str:
    """ข้อความในแถบชื่อนักเตะของหน้าผลสุ่ม (รวมทุกวิธีอ่าน)"""
    parts = []
    for band in RESULT_BANDS:
        parts += [v.read(band, psm=7), v.read_white(band, psm=7)]
    return ' '.join(parts)


def names_in(text: str) -> list[str]:
    """คำตัวพิมพ์ใหญ่ยาว 4 ตัวขึ้นไป (ไว้ log ว่าสุ่มได้ใคร)"""
    out = []
    for w in re.findall(r'[A-Z][A-Z\-]{3,}', text):
        if w not in out:
            out.append(w)
    return out


def find_wanted(text: str, wanted: list[str]) -> list[str]:
    t = _norm(text)
    return [w for w in wanted if _norm(w) and _norm(w) in t]


# ---------------------------------------------------------------- เข้าหน้า DRAFT
def on_hub(c: Ctx) -> bool:
    v = c.vision
    return v.has_text(PAGE_TITLE, 'DRAFT') and v.has_text(BTN_X1_TEXT, 'DRAFT')


def open_hub(c: Ctx, tries: int = 6) -> bool:
    """แบนเนอร์หน้าหลักหมุนเปลี่ยนเรื่อยๆ (Draft / Rivals Box / ...) อ่านชื่อก่อน แตะเฉพาะตอนเป็น DRAFT
    ถ้าหมุนไปพอดีจนเข้าหน้าอื่น (เช่น RIVALS BOX) ย้อนกลับแล้วลองใหม่"""
    for _ in range(tries):
        go_home(c)
        for _ in range(30):
            t = c.vision.read(HOME_BANNER_TITLE).upper()
            if 'DRAFT' in t:
                break
            c.wait(0.7)
            c.vision.refresh()
        else:
            continue
        c.tap(*HOME_BANNER_TAP, 7)
        handle_rewards(c, 2)               # ข้อความแนะนำตอนเข้าครั้งแรก
        c.vision.refresh()
        if on_hub(c):
            return True
        c.tap(62, 37, 4)                   # เข้าผิดหน้า -> ย้อนกลับ
    c.log('สุ่ม: เข้าหน้า DRAFT ไม่ได้')
    return False


def select_box(c: Ctx, slot: int) -> str:
    """แตะตู้ที่ slot (นับจากบน) คืนชื่อตู้ที่อ่านได้"""
    for _ in range(3):                     # เลื่อนรายการขึ้นบนสุด
        c.screen.swipe(LIST_X, 250, LIST_X, 650, 300)
        c.wait(0.5)
    c.wait(1)
    if slot <= LIST_VISIBLE:
        y = LIST_TOP_Y + LIST_STEP * (slot - 1)
    else:                                  # ลากช้าๆ (ไม่มีแรงเหวี่ยง) ทีละช่อง ให้ตู้ที่ต้องการมาอยู่แถวที่ 5
        for _ in range(slot - 5):
            c.screen.swipe(LIST_X, 560, LIST_X, 560 - LIST_STEP, 1500)
            c.wait(0.8)
        y = LIST_TOP_Y + LIST_STEP * 4
    c.tap(LIST_X, min(y, 680), 4)
    c.vision.refresh()
    return ' '.join(c.vision.read(BOX_TITLE).split())


def gems(c: Ctx) -> int | None:
    """จำนวนเพชรจากภาพล่าสุด (เรียก c.vision.refresh() ก่อนถ้าหน้าจอเพิ่งเปลี่ยน)"""
    t = c.vision.read(GEM_COUNT, psm=7).replace(',', '').replace('.', '')
    m = re.search(r'\d+', t)
    return int(m.group()) if m else None


# ---------------------------------------------------------------- กดสุ่ม 1 ครั้ง
def pull(c: Ctx, x10: bool, buy: bool, wanted: list[str]) -> list[str] | None:
    """กด 1 DRAFT / 10 DRAFTS หนึ่งครั้ง แล้วกดผ่านหน้าผลจนกลับมาหน้า DRAFT
    คืนชื่อนักเตะใน wanted ที่เจอ (list ว่าง = สุ่มแล้วไม่เจอ) / None = สุ่มไม่ได้แล้ว (ตั๋วหมดและซื้อไม่ได้)"""
    c.tap(*(BTN_X10 if x10 else BTN_X1), 4)
    found: list[str] = []
    seen_result = False
    end = time.time() + 120
    while time.time() < end:
        v = c.vision
        v.refresh()
        if v.has_text(SHOP_TEXT, 'Insufficient', 'purchase'):
            if seen_result:                # กดซ้ำไปแล้ว ไม่ควรเกิด กันพลาด
                c.tap(*SHOP_CLOSE, 3)
                return found
            m = re.search(r'Spend\s*([\d,]+)\s*Gem', v.read(SHOP_TEXT))
            cost = int(m.group(1).replace(',', '')) if m else None
            have = gems(c)
            if not buy or (cost and have is not None and have < cost):
                c.log(f'สุ่ม: ตั๋วหมด ({"ไม่ซื้อด้วยเพชร" if not buy else f"เพชร {have} ไม่พอ {cost}"}) -> หยุด')
                c.tap(*SHOP_CLOSE, 3)
                return None
            c.log(f'สุ่ม: ซื้อตั๋วด้วยเพชร {cost or "?"} (มี {have if have is not None else "?"})')
            c.tap(*SHOP_BUY_GEM, 5)        # ซื้อแล้วเกมสุ่มต่อให้เลย
            v.refresh()
            if v.has_text(SHOP_TEXT, 'Insufficient', 'purchase', 'Gem'):     # ซื้อไม่ผ่าน (เพชรไม่พอ)
                c.log('สุ่ม: ซื้อตั๋วไม่สำเร็จ -> หยุด')
                c.tap(*SHOP_CLOSE, 3)
                return None
            continue
        if seen_result and on_hub(c):
            return found
        if v.has_text(SKIP_TEXT, 'Skip'):
            c.tap(640, 685, 2)
            continue
        pt = ui.pill_with(v, 'CONTINUE', 'REVEAL ALL', 'TAP TO OPEN')
        if pt:
            seen_result = True
            text = read_result(v)
            c.log(f"สุ่ม: ได้ {', '.join(names_in(text)) or '(อ่านชื่อไม่ออก)'}")
            hit = find_wanted(text, wanted)
            for h in hit:
                if h not in found:
                    found.append(h)
            c.tap(*pt, 3)
            continue
        if pick_reward(c):
            continue
        b = ui.tutor_bubble(v)
        if b:
            c.tap(*b, 2)
            continue
        if not seen_result and on_hub(c):  # ยังไม่เริ่ม (แอนิเมชันโหลดช้า) / กดไม่ติด
            if time.time() > end - 100:
                c.tap(*(BTN_X10 if x10 else BTN_X1), 4)
                end = min(end, time.time() + 40)
            continue
        c.wait(1.5)
    c.log('สุ่ม: รอหน้าผลนานเกิน -> หยุด')
    return None


# ---------------------------------------------------------------- ทั้งรอบ
def run(c: Ctx, cfg: dict) -> list[str]:
    """สุ่มตาม gacha_boxes คืนรายชื่อนักเตะใน gacha_wanted ที่ได้ (ไม่ซ้ำ)"""
    boxes = parse_boxes(cfg)
    wanted = [w for w in (cfg.get('gacha_wanted') or []) if str(w).strip()]
    buy = bool(cfg.get('gacha_buy_gems', True))
    got: list[str] = []
    if not boxes:
        c.log('สุ่ม: ยังไม่ได้ตั้งตู้ (gacha_boxes) -> ข้าม')
        return got
    if not open_hub(c):
        return got
    stop_all = False
    for b in boxes:
        if stop_all:
            break
        if not on_hub(c) and not open_hub(c):
            break
        name = select_box(c, b['slot'])
        times = b['count'] or MAX_PULLS
        c.log(f"สุ่ม: ตู้ {b['slot']} ({name or '?'}) แบบ {'10 DRAFTS' if b['x10'] else '1 DRAFT'} "
              f"{b['count'] or 'จนหมด'} ครั้ง  เพชร {gems(c)}")
        n = 0
        for _ in range(times):
            r = pull(c, b['x10'], buy, wanted)
            if r is None:
                stop_all = True            # ตั๋ว/เพชรหมด ตู้ต่อไปก็สุ่มไม่ได้เหมือนกัน
                break
            n += 1
            for h in r:
                if h not in got:
                    got.append(h)
                    c.log(f'สุ่ม: ได้ {h} !')
        c.log(f"สุ่ม: ตู้ {b['slot']} กดไป {n} ครั้ง")
    go_home(c)
    return got
