"""อ่านหน้าจอเกม: OCR เฉพาะกรอบ + template matching

ทุกอย่างทำบนภาพที่ย่อ/ขยายเป็นจอฐาน (1280x720) แล้ว พิกัดกรอบ (region) จึงเขียนครั้งเดียวใช้ได้ทุกขนาดจอ
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from .screen import Screen

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = ROOT / 'assets' / 'templates'


def _setup_tesseract():
    import pytesseract
    candidates = [
        os.environ.get('FCBOT_TESSERACT', ''),
        str(ROOT / 'bin' / 'Tesseract-OCR' / 'tesseract.exe'),
        r'C:\Program Files\Tesseract-OCR\tesseract.exe',
    ]
    if getattr(sys, 'frozen', False):
        candidates.insert(0, str(Path(sys.executable).parent / 'bin' / 'Tesseract-OCR' / 'tesseract.exe'))
    for c in candidates:
        if c and Path(c).is_file():
            pytesseract.pytesseract.tesseract_cmd = c
            break
    return pytesseract


_tess = None


def tesseract():
    global _tess
    if _tess is None:
        _tess = _setup_tesseract()
    return _tess


def _norm(s: str) -> str:
    return re.sub(r'[^a-z0-9]', '', s.lower())


class Vision:
    def __init__(self, screen: Screen):
        self.screen = screen
        self.base = (screen.base_w, screen.base_h)
        self.img: np.ndarray | None = None      # BGR ขนาดจอฐาน
        self.shot_time = 0.0
        self._ocr_cache: dict = {}
        self._templates: dict[str, np.ndarray] = {}

    # ---------- จับภาพ ----------
    def refresh(self) -> np.ndarray:
        # adb ผ่าน Wi-Fi (มือถือ) บางทีส่ง PNG มาไม่ครบ: หัวไฟล์ถูกแต่ถอดภาพไม่ได้ (imdecode คืน None)
        # ถ้าส่งต่อเข้า cv2.resize จะได้ error "!ssize.empty()" แล้ว worker ล้ม -> จับใหม่สูงสุด 3 ครั้ง
        raw = None
        for attempt in range(3):
            data = self.screen.capture_png()
            raw = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if raw is not None and raw.size:
                break
            time.sleep(1.0)
        else:
            from .adb import AdbError
            raise AdbError(f'{self.screen.adb.serial}: screencap ได้ภาพเสีย (ถอดภาพไม่ได้ 3 ครั้ง)')
        self.screen.measure(data)
        self.img = self.screen.unpad(cv2.resize(raw, self.base, interpolation=cv2.INTER_AREA))
        self.shot_time = time.time()
        self._ocr_cache.clear()
        return self.img

    def crop(self, region) -> np.ndarray:
        if self.img is None:
            self.refresh()
        x1, y1, x2, y2 = region
        return self.img[y1:y2, x1:x2]

    # ---------- OCR ----------
    def read(self, region, psm: int | None = None) -> str:
        """อ่านข้อความในกรอบ (พิกัดจอฐาน) ขยายภาพ 2 เท่า + ทำขาวดำ แล้วกลับสีถ้าพื้นมืด
        กรอบเตี้ย (<=45px) อ่านเป็นบรรทัดเดียว (psm 7) กรอบสูงอ่านหลายบรรทัด (psm 6)"""
        if psm is None:
            psm = 7 if region[3] - region[1] <= 45 else 6
        key = (tuple(region), psm)
        if key in self._ocr_cache:
            return self._ocr_cache[key]
        th = self._prep(region)
        if th is None:
            return ''
        try:
            text = tesseract().image_to_string(th, config=f'--psm {psm}').strip()
        except Exception:
            text = ''
        self._ocr_cache[key] = text
        return text

    def _prep(self, region) -> np.ndarray | None:
        """ภาพสำหรับ OCR: ขยาย 2 เท่า + ขาวดำ (กลับสีถ้าพื้นมืด) + ขอบขาว 10px"""
        img = self.crop(region)
        if img.size == 0:
            return None
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        g = cv2.resize(g, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        _, th = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        if th.mean() < 127:           # ตัวหนังสือสว่างบนพื้นมืด -> กลับเป็นตัวดำพื้นขาว
            th = 255 - th
        return cv2.copyMakeBorder(th, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)

    def locate(self, region, word: str, psm: int = 11) -> tuple[int, int] | None:
        """หาตำแหน่งคำในกรอบ คืนจุดกลางคำ (พิกัดจอฐาน) หรือ None
        ใช้กับหน้าต่างของ Android เอง (เช่น ตัวเลือกวันเกิด) ที่ตำแหน่งเปลี่ยนตาม DPI ของเครื่อง"""
        found = self.locate_all(region, word, psm)
        return found[0] if found else None

    def locate_all(self, region, word: str, psm: int = 11) -> list[tuple[int, int]]:
        """ทุกตำแหน่งของคำในกรอบ (จุดกลางคำ พิกัดจอฐาน) ตามลำดับที่ tesseract อ่าน"""
        th = self._prep(region)
        if th is None:
            return []
        try:
            d = tesseract().image_to_data(th, config=f'--psm {psm}', output_type='dict')
        except Exception:
            return []
        want = _norm(word)
        out = []
        for i, t in enumerate(d['text']):
            if want and want in _norm(t):
                # กลับจากภาพขยาย 2 เท่า + ขอบ 10px เป็นพิกัดจอฐาน
                cx = (d['left'][i] + d['width'][i] / 2 - 10) / 2 + region[0]
                cy = (d['top'][i] + d['height'][i] / 2 - 10) / 2 + region[1]
                out.append((round(cx), round(cy)))
        return out

    def read_white(self, region, psm: int = 6) -> str:
        """อ่านเฉพาะตัวหนังสือสีขาว (ใช้กับพื้นหลังไล่สี/ลวดลายที่ threshold ปกติอ่านไม่ออก)"""
        img = self.crop(region)
        if img.size == 0:
            return ''
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        m = 255 - cv2.inRange(hsv, (0, 0, 215), (180, 50, 255))
        m = cv2.resize(m, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        m = cv2.copyMakeBorder(m, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)
        try:
            return tesseract().image_to_string(m, config=f'--psm {psm}').strip()
        except Exception:
            return ''

    def has_text(self, region, *words: str, psm: int | None = None) -> bool:
        """มีคำใดคำหนึ่งในกรอบไหม (ไม่สนตัวพิมพ์/เว้นวรรค/เครื่องหมาย)"""
        t = _norm(self.read(region, psm))
        return any(_norm(w) in t for w in words)

    # ---------- template ----------
    def template(self, name: str) -> np.ndarray | None:
        if name not in self._templates:
            p = TEMPLATE_DIR / f'{name}.png'
            self._templates[name] = cv2.imread(str(p), cv2.IMREAD_COLOR) if p.exists() else None
        return self._templates[name]

    def find(self, name: str, region=None, threshold: float = 0.85):
        """หา template บนจอ คืนจุดกลาง (พิกัดจอฐาน) หรือ None"""
        tpl = self.template(name)
        if tpl is None:
            return None
        area = self.crop(region) if region else (self.img if self.img is not None else self.refresh())
        if area.shape[0] < tpl.shape[0] or area.shape[1] < tpl.shape[1]:
            return None
        res = cv2.matchTemplate(area, tpl, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if score < threshold:
            return None
        ox, oy = (region[0], region[1]) if region else (0, 0)
        return ox + loc[0] + tpl.shape[1] // 2, oy + loc[1] + tpl.shape[0] // 2

    def save_template(self, name: str, region):
        TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(TEMPLATE_DIR / f'{name}.png'), self.crop(region))

    def save_debug(self, folder: Path, tag: str) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        p = folder / f'{self.screen.adb.serial.replace(":", "_")}_{tag}_{time.strftime("%H%M%S")}.jpg'
        if self.img is not None:
            cv2.imwrite(str(p), self.img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        return p
