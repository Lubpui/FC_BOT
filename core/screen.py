"""จับภาพหน้าจอ และแปลงพิกัดจาก "จอฐาน" (base_resolution ใน config) ไปเป็นพิกัดจริงของแต่ละ emu

แนวคิด: พิกัดทุกจุดในบอทเขียนเป็นพิกัดบนจอฐาน 1280x720 ที่เดียว
แล้ว Screen จะคูณ scale ให้เองตามขนาดจอจริงของ emu นั้น

ขนาดจอจริงวัดจากภาพ screencap ไม่ใช้ `wm size` เพราะบน MuMu `wm size` ตอบเป็นแนวตั้ง
(เช่น 540x960) ทั้งที่เกมแสดงแนวนอน 960x540 ภาพ screencap กับพิกัด input tap ใช้แนวเดียวกันเสมอ
"""
from __future__ import annotations

import struct
import time
from pathlib import Path

from .adb import Adb, AdbError


def png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('ไม่ใช่ไฟล์ PNG')
    return struct.unpack('>II', data[16:24])


class Screen:
    def __init__(self, adb: Adb, base=(1280, 720)):
        self.adb = adb
        self.base_w, self.base_h = base
        self.width = self.height = 0
        self.sx = self.sy = 1.0

    def capture_png(self) -> bytes:
        res = self.adb.run('exec-out', 'screencap', '-p', binary=True, timeout=20)
        data = res.stdout
        if res.returncode != 0 or not data.startswith(b'\x89PNG'):
            raise AdbError(f'{self.adb.serial}: screencap ไม่สำเร็จ')
        return data

    def measure(self, data: bytes | None = None) -> tuple[int, int]:
        """วัดขนาดจอจริงแล้วคำนวณ scale ใหม่ (เรียกซ้ำได้ถ้าจอหมุน/เปลี่ยนขนาด)"""
        w, h = png_size(data or self.capture_png())
        self.width, self.height = w, h
        self.sx, self.sy = w / self.base_w, h / self.base_h
        return w, h

    @property
    def landscape(self) -> bool:
        return self.width >= self.height

    @property
    def aspect_ok(self) -> bool:
        """สัดส่วนจอเท่ากับจอฐานไหม (ไม่สนแนวตั้ง/นอน: มือถือที่ยังไม่เปิดเกมจะได้จอแนวตั้ง เช่น 720x1280
        พอเกมเปิดจะหมุนเป็นแนวนอนเอง และ Vision.refresh วัดจอใหม่ทุกภาพ) ถ้าไม่เท่า ปุ่มที่ชิดขอบอาจกดพลาด"""
        if not self.height or not self.width:
            return False
        a, b = max(self.width, self.height), min(self.width, self.height)
        return abs(a / b - self.base_w / self.base_h) < 0.02

    def to_device(self, x: float, y: float) -> tuple[int, int]:
        if not self.width:
            self.measure()
        return round(x * self.sx), round(y * self.sy)

    def to_base(self, x: float, y: float) -> tuple[int, int]:
        if not self.width:
            self.measure()
        return round(x / self.sx), round(y / self.sy)

    # ---------- input (รับพิกัดจอฐาน) ----------
    def tap(self, x: float, y: float):
        dx, dy = self.to_device(x, y)
        self.adb.shell(f'input tap {dx} {dy}', timeout=10)

    def swipe(self, x1, y1, x2, y2, duration_ms: int = 400):
        a, b = self.to_device(x1, y1)
        c, d = self.to_device(x2, y2)
        self.adb.shell(f'input swipe {a} {b} {c} {d} {duration_ms}', timeout=10 + duration_ms / 1000)

    def back(self):
        self.adb.shell('input keyevent 4', timeout=10)

    # ---------- บันทึกภาพ ----------
    def save(self, folder: str | Path, tag: str = '') -> tuple[Path, Path | None]:
        """เซฟภาพจริง และภาพที่ย่อ/ขยายเป็นจอฐาน (ไว้เปิดวัดพิกัดสำหรับเขียนบอท)"""
        data = self.capture_png()
        self.measure(data)
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        name = f'{self.adb.serial.replace(":", "_")}_{tag or time.strftime("%Y%m%d_%H%M%S")}'
        raw = folder / f'{name}_{self.width}x{self.height}.png'
        raw.write_bytes(data)
        base = None
        try:
            import cv2
            import numpy as np
            img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            img = cv2.resize(img, (self.base_w, self.base_h), interpolation=cv2.INTER_AREA)
            base = folder / f'{name}_base{self.base_w}x{self.base_h}.png'
            cv2.imwrite(str(base), img)
        except ImportError:
            pass
        return raw, base
