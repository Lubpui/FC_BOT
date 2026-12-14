"""ตัวจับองค์ประกอบ UI ของ FC Mobile แบบไม่ผูกตำแหน่ง (ใช้ได้ทุกหน้า ทุกขนาดจอ เพราะทำบนภาพจอฐาน)

- find_highlight : กรอบเขียวเรืองแสงที่ tutorial ใช้ชี้ปุ่มที่ต้องกด
- find_pills     : ปุ่มทึบสีเขียว-ฟ้าไล่สี (CONTINUE / CLAIM / TAP TO OPEN / REVEAL ALL / OK ...)
- pill_with      : ปุ่มที่มีคำที่ต้องการ (OCR ยืนยันก่อนกด)
- tutor_bubble   : ตำแหน่ง bubble ของโค้ช (Mbappe) ถ้ามี
- find_close_x   : ปุ่ม X ปิด popup
"""
from __future__ import annotations

import cv2
import numpy as np

from .vision import Vision


def find_highlight(img) -> tuple[int, int, int, int] | None:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (65, 200, 170), (80, 255, 255))
    # เก็บเฉพาะเส้นตรงยาว ตัดลูกศร/วงกลมสีเขียวทิ้ง
    horiz = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (40, 1)))
    vert = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 20)))
    lines = cv2.dilate(cv2.bitwise_or(horiz, vert), np.ones((3, 3), np.uint8))
    cnts, _ = cv2.findContours(lines, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best = None
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        if w < 50 or h < 30:
            continue
        m = lines[y:y + h, x:x + w] > 0
        b = 6
        sides = [m[:b].any(0).mean(), m[-b:].any(0).mean(), m[:, :b].any(1).mean(), m[:, -b:].any(1).mean()]
        if min(sides) < 0.6 or m.mean() > 0.5:
            continue
        if best is None or w * h > best[2] * best[3]:
            best = (x, y, w, h)
    return best


def find_pills(img) -> list[tuple[int, int, int, int]]:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (68, 120, 180), (105, 255, 255))
    # ตัดเส้นบางๆ (นีออนพื้นหลัง) ที่อาจติดกับปุ่มทิ้งก่อน ปุ่มเป็นก้อนทึบจึงยังเหลืออยู่
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (31, 9)))
    # เชื่อมแถบบน-ล่างของปุ่มที่ตัวหนังสือใหญ่ผ่ากลางกลับเข้าด้วยกัน
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (21, 35)))
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        if w >= 90 and 28 <= h <= 80 and w / h >= 1.6 and cv2.countNonZero(mask[y:y + h, x:x + w]) / (w * h) > 0.7:
            out.append((max(0, x - 5), max(0, y - 3), w + 10, h + 6))   # ขยายกลับเท่าที่ถูกกัดขอบไป
    return out


def pill_with(v: Vision, *words: str, region=None):
    """ปุ่มเขียวที่มีคำใดคำหนึ่ง คืนจุดกลาง (x, y) หรือ None"""
    for (x, y, w, h) in find_pills(v.img):
        if region and not (region[0] <= x + w // 2 <= region[2] and region[1] <= y + h // 2 <= region[3]):
            continue
        box = (x, y, x + w, y + h)
        if v.has_text(box, *words, psm=7) or v.has_text(box, *words, psm=6):   # ปุ่มเล็กอ่านแบบบรรทัดเดียวแม่นกว่า
            return x + w // 2, y + h // 2
    return None


def tutor_bubble(v: Vision):
    """มีโค้ชพูดอยู่ไหม คืนจุดที่ควรแตะ (บน bubble) หรือ None"""
    tpl = v.template('tutor_face')
    if tpl is None:
        return None
    r = cv2.matchTemplate(v.img, tpl, cv2.TM_CCOEFF_NORMED)
    _, s, _, (fx, fy) = cv2.minMaxLoc(r)
    if s < 0.8:
        return None
    return max(60, fx - 300), min(680, fy + 250)


def _white(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, (0, 0, 215), (180, 60, 255))


def find_close_x(v: Vision):
    """ปุ่ม X ปิด popup (เทียบเฉพาะรูปทรงสีขาว ไม่สนสีพื้นหลัง) ดูเฉพาะครึ่งบนของจอ"""
    tpl = v.template('close_x')
    if tpl is None:
        return None
    area = _white(v.img[:360])
    best = None
    for s in (1.0, 0.9, 0.8):
        t = _white(cv2.resize(tpl, None, fx=s, fy=s))
        r = cv2.matchTemplate(area, t, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(r)
        if score > 0.75 and (best is None or score > best[0]):
            best = (score, loc[0] + t.shape[1] // 2, loc[1] + t.shape[0] // 2)
    return best[1:] if best else None


def google_signin(v: Vision) -> bool:
    # หน้านี้เป็นของ Google (ไม่มีขอบ safe area) บนมือถือที่มี ui_inset ภาพถูกยืด โลโก้ Google จะอ่านเพี้ยน (เช่น '3o0ogle')
    return (v.has_text((540, 185, 740, 235), 'Sign in')
            and (v.has_text((560, 130, 720, 175), 'Google', 'oogle', 'ogle')
                 or v.has_text((200, 400, 1000, 470), 'Email or phone', 'Email'))) \
        or v.has_text((30, 150, 400, 200), 'Checking info')


import re as _re
_CLOCK = _re.compile(r'\d{1,3}\s*[:.]\s*\d{2}')


def has_clock(v: Vision, region) -> bool:
    """มีนาฬิกาแบบ 66:03 ในกรอบไหม (has_text ใช้กับ ':' ไม่ได้ เพราะตัดสัญลักษณ์ทิ้งก่อนเทียบ)"""
    return bool(_CLOCK.search(v.read(region)))


def in_match(v: Vision) -> bool:
    """อยู่ในแมตช์ (ปุ่ม AUTO ของ stick หรือป้ายสกอร์) ให้รอเฉยๆ"""
    return v.has_text((165, 490, 260, 530), 'AUTO')
