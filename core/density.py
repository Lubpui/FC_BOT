"""ตั้ง density (DPI) ของเครื่องให้ตรงกับที่บอทจูนพิกัดไว้ แล้วคืนค่าเดิมตอนเลิกใช้

ทำไมต้องตั้ง: เกมและหน้าต่างของ Android วาด UI ตามขนาด dp ถ้า density ต่อความกว้างจอไม่เท่ากับ
เครื่องที่ใช้จูน ตำแหน่ง/ขนาดของทุกหน้าจะเลื่อน (หน้าต่างกลางจอขยายจากกลาง ปุ่มมุมขยายจากมุม)
จึงแก้ด้วยการคูณ scale อย่างเดียวไม่ได้

บอทจูนไว้บน MuMu 960x540 density 160 -> จอ 1280x720 ต้องใช้ 160 * 1280/960 = 213
ตั้งใน config:
    "device_density": 213                                  # ทุกเครื่องที่ใช้
    "device_density": {"10.0.0.135:5555": 213, ...}        # รายเครื่อง
ไม่ตั้ง = ไม่ยุ่งกับ density (แบบเดิม เหมาะกับ MuMu ที่จูนไว้แล้ว)

เครื่องชุดเดียวกันอาจถูกบอทตัวอื่น (เช่น PES_M) ใช้ด้วยซึ่งต้องการ density อื่น บอทแต่ละตัวจึงต้อง
ตั้งค่าที่ตัวเองต้องการตอนเริ่ม และคืนค่าเดิมตอนหยุด
"""
from __future__ import annotations

import re

from .adb import Adb


def wanted_density(cfg: dict, serial: str) -> int | None:
    v = cfg.get('device_density')
    if isinstance(v, dict):
        v = v.get(serial)
    try:
        return int(v) if v else None
    except (TypeError, ValueError):
        return None


def current_density(adb: Adb) -> tuple[int | None, int | None]:
    """(physical, override) จาก wm density (override = None ถ้าไม่ได้ตั้งทับ)"""
    out = adb.shell('wm density', timeout=10)
    phys = re.search(r'Physical density:\s*(\d+)', out)
    over = re.search(r'Override density:\s*(\d+)', out)
    return (int(phys.group(1)) if phys else None, int(over.group(1)) if over else None)


def effective(phys: int | None, over: int | None) -> int | None:
    return over or phys


def set_density(adb: Adb, value: int | None):
    """value = None -> คืนเป็นค่าจริงของเครื่อง (wm density reset)"""
    adb.shell(f'wm density {value}' if value else 'wm density reset', timeout=10)


class DensityGuard:
    """ตั้ง density ตอน apply() และคืนค่าเดิมตอน restore()  (ไม่ได้ตั้งใน config = ไม่ทำอะไร)"""

    def __init__(self, adb: Adb, cfg: dict):
        self.adb = adb
        self.want = wanted_density(cfg, adb.serial)
        self.saved: tuple[int | None, int | None] | None = None

    def apply(self) -> bool:
        """คืน True ถ้าเปลี่ยน density จริง (เกมที่เปิดค้างอยู่ควรปิดเปิดใหม่ ให้วาด UI ตามค่าใหม่)"""
        if not self.want:
            return False
        phys, over = current_density(self.adb)
        if effective(phys, over) == self.want:
            return False
        if self.saved is None:
            self.saved = (phys, over)
        set_density(self.adb, self.want)
        return True

    def restore(self):
        if self.saved is None:
            return
        phys, over = self.saved
        set_density(self.adb, over)          # over = None -> reset กลับเป็นค่าจริงของเครื่อง
        self.saved = None

    def describe(self) -> str:
        if self.saved is None:
            return f'density {self.want}' if self.want else ''
        return f'density {effective(*self.saved)} -> {self.want}'
