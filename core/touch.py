"""Multi-touch ผ่าน sendevent สำหรับตอนเล่นในแมตช์ (เช่น ดัน stick ค้างพร้อมกับกด Sprint/Shoot)

`input tap/swipe` แตะได้ทีละนิ้ว ถ้าจะแตะหลายนิ้วพร้อมกันต้องเขียน event ลง /dev/input/eventX ของจอสัมผัสเอง
(ต้องมี root) ทั้งนี้พิกัดดิบของจอสัมผัสเป็นแนวธรรมชาติของเครื่อง (MuMu เป็นแนวตั้ง 540x960)
แต่เกมแสดงแนวนอน จึงต้องแปลงพิกัดตามการหมุนจอ:
    ROTATION_90 (ทดสอบแล้ว): raw_x = H - y, raw_y = x

วิธีใช้:
    g = touch.gesture()
    g.down('stick', 210, 508).move('stick', 300, 508)   # พิกัดจอฐาน 1280x720
    g.down('btn', 1120, 630).wait(2.5).up('btn').up('stick')
    touch.run(g)
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .adb import Adb, AdbError
from .screen import Screen

EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT = 0
BTN_TOUCH = 330
ABS_MT_SLOT, ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID = 47, 53, 54, 57
FIRST_SLOT = 5   # เลี่ยง slot ต้นๆ ที่ตัว emu อาจใช้อยู่


@dataclass
class TouchDevice:
    path: str
    max_x: int
    max_y: int


def find_touch_device(adb: Adb) -> TouchDevice:
    out = adb.sudo('getevent -lp 2>/dev/null', timeout=20)
    for block in re.split(r'\nadd device \d+: ', '\n' + out):
        if 'ABS_MT_POSITION_X' not in block:
            continue
        path = block.split()[0]
        mx = re.search(r'ABS_MT_POSITION_X\s*:.*?max (\d+)', block)
        my = re.search(r'ABS_MT_POSITION_Y\s*:.*?max (\d+)', block)
        if path.startswith('/dev/input/') and mx and my:
            return TouchDevice(path, int(mx.group(1)), int(my.group(1)))
    raise AdbError(f'{adb.serial}: หาอุปกรณ์จอสัมผัส (multi-touch) ไม่เจอ')


def display_rotation(adb: Adb) -> int:
    out = adb.shell('dumpsys window displays | grep -m1 -E "DisplayFrames|mRotation"')
    m = re.search(r'DisplayFrames.*? r=(\d)', out) or re.search(r'ROTATION_(\d+)', out)
    if not m:
        return 0
    v = int(m.group(1))
    return v // 90 if v >= 90 else v


class Gesture:
    """สะสมคำสั่ง sendevent ไว้ แล้วส่งไปรันใน adb shell ทีเดียว เวลาจะได้แม่น"""

    def __init__(self, touch: 'MultiTouch'):
        self.t = touch
        self.lines: list[str] = []
        self.slots: dict[str, int] = {}

    def _ev(self, typ, code, value):
        self.lines.append(f'sendevent $D {typ} {code} {value}')

    def _slot(self, finger: str) -> int:
        if finger not in self.slots:
            self.slots[finger] = FIRST_SLOT + len(self.slots)
        return self.slots[finger]

    def down(self, finger: str, x: float, y: float) -> 'Gesture':
        first = not any(True for _ in self.t.active)
        slot = self._slot(finger)
        rx, ry = self.t.to_raw(x, y)
        self._ev(EV_ABS, ABS_MT_SLOT, slot)
        self._ev(EV_ABS, ABS_MT_TRACKING_ID, self.t.next_id())
        self._ev(EV_ABS, ABS_MT_POSITION_X, rx)
        self._ev(EV_ABS, ABS_MT_POSITION_Y, ry)
        if first:
            self._ev(EV_KEY, BTN_TOUCH, 1)
        self._ev(EV_SYN, SYN_REPORT, 0)
        self.t.active.add(finger)
        return self

    def move(self, finger: str, x: float, y: float, steps: int = 1, duration: float = 0) -> 'Gesture':
        slot = self._slot(finger)
        x0, y0 = self.t.last.get(finger, (x, y))
        for i in range(1, steps + 1):
            px, py = x0 + (x - x0) * i / steps, y0 + (y - y0) * i / steps
            rx, ry = self.t.to_raw(px, py)
            self._ev(EV_ABS, ABS_MT_SLOT, slot)
            self._ev(EV_ABS, ABS_MT_POSITION_X, rx)
            self._ev(EV_ABS, ABS_MT_POSITION_Y, ry)
            self._ev(EV_SYN, SYN_REPORT, 0)
            if duration and steps > 1:
                self.wait(duration / steps)
        self.t.last[finger] = (x, y)
        return self

    def up(self, finger: str) -> 'Gesture':
        self._ev(EV_ABS, ABS_MT_SLOT, self._slot(finger))
        self._ev(EV_ABS, ABS_MT_TRACKING_ID, -1)
        self.t.active.discard(finger)
        self.t.last.pop(finger, None)
        if not self.t.active:
            self._ev(EV_KEY, BTN_TOUCH, 0)
        self._ev(EV_SYN, SYN_REPORT, 0)
        return self

    def tap(self, finger: str, x: float, y: float, hold: float = 0.08) -> 'Gesture':
        return self.down(finger, x, y).wait(hold).up(finger)

    def wait(self, seconds: float) -> 'Gesture':
        self.lines.append(f'sleep {seconds:.3f}')
        return self

    def release_all(self) -> 'Gesture':
        for f in list(self.t.active):
            self.up(f)
        return self

    def script(self) -> str:
        return f'D={self.t.dev.path}; ' + '; '.join(self.lines)


class MultiTouch:
    def __init__(self, screen: Screen):
        self.screen = screen
        self.adb = screen.adb
        self.dev = find_touch_device(self.adb)
        self.rotation = display_rotation(self.adb)
        self.active: set[str] = set()
        self.last: dict[str, tuple[float, float]] = {}
        self._id = 100

    def next_id(self) -> int:
        self._id = self._id + 1 if self._id < 60000 else 100
        return self._id

    def to_raw(self, x: float, y: float) -> tuple[int, int]:
        """พิกัดจอฐาน -> พิกัดจอจริง -> พิกัดดิบของจอสัมผัส (ตามการหมุนจอ)"""
        sx, sy = self.screen.to_device(x, y)
        w, h = self.screen.width, self.screen.height     # ขนาดตามที่เห็นบนจอ (หมุนแล้ว)
        r = self.rotation
        if r == 1:
            nx, ny, nw, nh = h - sy, sx, h, w
        elif r == 2:
            nx, ny, nw, nh = w - sx, h - sy, w, h
        elif r == 3:
            nx, ny, nw, nh = sy, w - sx, h, w
        else:
            nx, ny, nw, nh = sx, sy, w, h
        return round(nx * self.dev.max_x / nw), round(ny * self.dev.max_y / nh)

    def gesture(self) -> Gesture:
        return Gesture(self)

    def run(self, g: Gesture, timeout: float = 60):
        try:
            self.adb.sudo(g.script(), timeout=timeout)
        finally:
            if self.active:   # กันนิ้วค้างถ้าสคริปต์ไม่ได้ปล่อยเอง
                self.adb.sudo(self.gesture().release_all().script(), timeout=10)
