"""Multi-touch สำหรับตอนเล่นในแมตช์/ด่านฝึก (เช่น ดัน stick ค้างพร้อมกับกด Sprint/Shoot)

`input tap/swipe` แตะได้ทีละนิ้ว ถ้าจะแตะหลายนิ้วพร้อมกันมี 2 ทาง (เลือกให้เอง):

1. sendevent (MuMu / เครื่องที่มีจอสัมผัส): เขียน event ลง /dev/input/eventX ของจอสัมผัสเอง (ต้องมี root)
   พิกัดดิบของจอสัมผัสเป็นแนวธรรมชาติของเครื่อง (MuMu เป็นแนวตั้ง 540x960) แต่เกมแสดงแนวนอน
   จึงต้องแปลงพิกัดตามการหมุนจอ: ROTATION_90 (ทดสอบแล้ว): raw_x = H - y, raw_y = x
2. MaaTouch (bin/maatouch, เครื่องที่ไม่มีจอสัมผัส เช่น มือถือถอดจอ): รันผ่าน app_process แล้ว inject
   MotionEvent หลายนิ้วผ่าน InputManager ไม่ต้องมี /dev/input ของจอสัมผัส ใช้ protocol เดียวกับ minitouch
   https://github.com/MaaAssistantArknights/MaaTouch

config "touch_backend": "auto" (ค่าเริ่ม) | "sendevent" | "maatouch"

วิธีใช้:
    g = touch.gesture()
    g.down('stick', 210, 508).move('stick', 300, 508)   # พิกัดจอฐาน 1280x720
    g.down('btn', 1120, 630).wait(2.5).up('btn').up('stick')
    touch.run(g)
"""
from __future__ import annotations

import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .adb import Adb, AdbError, find_adb
from .screen import Screen

EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT = 0
BTN_TOUCH = 330
ABS_MT_SLOT, ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID = 47, 53, 54, 57
FIRST_SLOT = 5   # เลี่ยง slot ต้นๆ ที่ตัว emu อาจใช้อยู่

MAATOUCH_LOCAL = Path(__file__).resolve().parent.parent / 'bin' / 'maatouch'
MAATOUCH_REMOTE = '/data/local/tmp/maatouch'
MAATOUCH_CLASS = 'com.shxyke.MaaTouch.App'

_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


@dataclass
class TouchDevice:
    path: str
    max_x: int
    max_y: int


def find_touch_device(adb: Adb) -> TouchDevice | None:
    out = adb.sudo('getevent -lp 2>/dev/null', timeout=20)
    for block in re.split(r'\nadd device \d+: ', '\n' + out):
        if 'ABS_MT_POSITION_X' not in block:
            continue
        path = block.split()[0]
        mx = re.search(r'ABS_MT_POSITION_X\s*:.*?max (\d+)', block)
        my = re.search(r'ABS_MT_POSITION_Y\s*:.*?max (\d+)', block)
        if path.startswith('/dev/input/') and mx and my:
            return TouchDevice(path, int(mx.group(1)), int(my.group(1)))
    return None


def display_rotation(adb: Adb) -> int:
    out = adb.shell('dumpsys window displays | grep -m1 -E "DisplayFrames|mRotation"')
    m = re.search(r'DisplayFrames.*? r=(\d)', out) or re.search(r'ROTATION_(\d+)', out)
    if not m:
        return 0
    v = int(m.group(1))
    return v // 90 if v >= 90 else v


def rotate(sx: float, sy: float, w: int, h: int, r: int) -> tuple[float, float, int, int]:
    """พิกัดบนจอที่หมุนแล้ว (w x h) -> พิกัดแนวธรรมชาติของเครื่อง + ขนาดแนวธรรมชาติ"""
    if r == 1:
        return h - sy, sx, h, w
    if r == 2:
        return w - sx, h - sy, w, h
    if r == 3:
        return sy, w - sx, h, w
    return sx, sy, w, h


class Gesture:
    """สะสมท่า (นิ้วลง/ลาก/ยก/รอ) ไว้เป็นพิกัดจอฐาน แล้วส่งไปทีเดียวตอน run เวลาจะได้แม่น"""

    def __init__(self, touch: 'MultiTouch'):
        self.t = touch
        self.ops: list[tuple] = []          # ('d'|'m', slot, x, y) / ('u', slot) / ('w', seconds)
        self.slots: dict[str, int] = {}

    def _slot(self, finger: str) -> int:
        if finger not in self.slots:
            self.slots[finger] = self.t.first_slot + len(self.slots)
        return self.slots[finger]

    def down(self, finger: str, x: float, y: float) -> 'Gesture':
        self.ops.append(('d', self._slot(finger), x, y))
        self.t.active.add(finger)
        # ไม่จำตำแหน่งตอน down ตามของเดิม (move แรกจึงไปถึงปลายทางทันที) ด่านฝึกจูนไว้กับพฤติกรรมนี้
        return self

    def move(self, finger: str, x: float, y: float, steps: int = 1, duration: float = 0) -> 'Gesture':
        slot = self._slot(finger)
        x0, y0 = self.t.last.get(finger, (x, y))
        for i in range(1, steps + 1):
            px, py = x0 + (x - x0) * i / steps, y0 + (y - y0) * i / steps
            self.ops.append(('m', slot, px, py))
            if duration and steps > 1:
                self.wait(duration / steps)
        self.t.last[finger] = (x, y)
        return self

    def up(self, finger: str) -> 'Gesture':
        self.ops.append(('u', self._slot(finger)))
        self.t.active.discard(finger)
        self.t.last.pop(finger, None)
        return self

    def tap(self, finger: str, x: float, y: float, hold: float = 0.08) -> 'Gesture':
        return self.down(finger, x, y).wait(hold).up(finger)

    def wait(self, seconds: float) -> 'Gesture':
        self.ops.append(('w', seconds))
        return self

    def release_all(self) -> 'Gesture':
        for f in list(self.t.active):
            self.up(f)
        return self

    def duration(self) -> float:
        return sum(op[1] for op in self.ops if op[0] == 'w')


class SendeventBackend:
    """เขียน event ลงจอสัมผัสจริงด้วย sendevent ใน adb shell ครั้งเดียว (ต้องมี root)"""
    name = 'sendevent'
    first_slot = FIRST_SLOT

    def __init__(self, screen: Screen, dev: TouchDevice):
        self.screen, self.adb, self.dev = screen, screen.adb, dev
        self.rotation = display_rotation(self.adb)
        self._id = 100

    def _next_id(self) -> int:
        self._id = self._id + 1 if self._id < 60000 else 100
        return self._id

    def to_raw(self, x: float, y: float) -> tuple[int, int]:
        """พิกัดจอฐาน -> พิกัดจอจริง -> พิกัดดิบของจอสัมผัส (ตามการหมุนจอ)"""
        sx, sy = self.screen.to_device(x, y)
        nx, ny, nw, nh = rotate(sx, sy, self.screen.width, self.screen.height, self.rotation)
        return round(nx * self.dev.max_x / nw), round(ny * self.dev.max_y / nh)

    def script(self, ops: list[tuple]) -> str:
        lines, down = [], set()
        ev = lambda typ, code, value: lines.append(f'sendevent $D {typ} {code} {value}')
        for op in ops:
            kind = op[0]
            if kind == 'w':
                lines.append(f'sleep {op[1]:.3f}')
                continue
            slot = op[1]
            ev(EV_ABS, ABS_MT_SLOT, slot)
            if kind == 'u':
                ev(EV_ABS, ABS_MT_TRACKING_ID, -1)
                down.discard(slot)
                if not down:
                    ev(EV_KEY, BTN_TOUCH, 0)
            else:
                rx, ry = self.to_raw(op[2], op[3])
                if kind == 'd':
                    ev(EV_ABS, ABS_MT_TRACKING_ID, self._next_id())
                ev(EV_ABS, ABS_MT_POSITION_X, rx)
                ev(EV_ABS, ABS_MT_POSITION_Y, ry)
                if kind == 'd' and not down:
                    ev(EV_KEY, BTN_TOUCH, 1)
                if kind == 'd':
                    down.add(slot)
            ev(EV_SYN, SYN_REPORT, 0)
        return f'D={self.dev.path}; ' + '; '.join(lines)

    def run(self, ops: list[tuple], timeout: float):
        self.adb.sudo(self.script(ops), timeout=timeout)

    def close(self):
        pass


class MaaTouchBackend:
    """เปิด maatouch ค้างไว้ 1 process ต่อเครื่อง แล้วส่งคำสั่งแบบ minitouch ทาง stdin

    protocol: header "v 1" / "^ <contacts> <max_x> <max_y> <max_pressure>" / "$ <pid>"
    คำสั่ง: d <id> <x> <y> <p> / m <id> <x> <y> <p> / u <id> / c (commit) / w <ms>
    """
    name = 'maatouch'
    first_slot = 0

    def __init__(self, screen: Screen):
        self.screen, self.adb = screen, screen.adb
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.max_x = self.max_y = 0
        self.contacts = 10
        self.pressure = 50
        self._push()
        self._start()

    def _push(self):
        if not MAATOUCH_LOCAL.is_file():
            raise AdbError(f'ไม่มีไฟล์ {MAATOUCH_LOCAL}')
        size = MAATOUCH_LOCAL.stat().st_size
        remote = self.adb.shell(f'stat -c %s {MAATOUCH_REMOTE} 2>/dev/null')
        if remote.strip() != str(size):
            self.adb.push(str(MAATOUCH_LOCAL), MAATOUCH_REMOTE)

    def _start(self):
        self.close()
        cmd = [find_adb(), '-s', self.adb.serial, 'shell',
               f'CLASSPATH={MAATOUCH_REMOTE} app_process / {MAATOUCH_CLASS}']
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, bufsize=1,
                                     encoding='utf-8', errors='replace', creationflags=_NO_WINDOW)
        header: list[str] = []
        got: dict = {}

        def read_header():
            for line in self.proc.stdout:
                line = line.strip()
                header.append(line)
                if line.startswith('^'):
                    parts = line.split()
                    got['caps'] = parts[1:]
                if line.startswith('$'):
                    return

        th = threading.Thread(target=read_header, daemon=True)
        th.start()
        th.join(15)
        if 'caps' not in got:
            self.close()
            raise AdbError(f'{self.adb.serial}: เปิด maatouch ไม่สำเร็จ: {" | ".join(header[-5:]) or "ไม่มี output"}')
        c, mx, my, mp = (int(v) for v in got['caps'][:4])
        self.contacts, self.max_x, self.max_y = c or 10, mx, my
        self.pressure = max(1, min(50, mp)) if mp else 50

    def _orientation_changed(self) -> bool:
        """maatouch ใช้พิกัดตามแนวจอตอนที่มันเริ่ม (ทดสอบบน S9+: เริ่มตอนแนวนอนได้ 1280x720)
        ถ้าจอหมุนหลังจากนั้น ต้องเปิดใหม่ให้ได้แนวใหม่"""
        w, h = self.screen.width, self.screen.height
        return bool(w and h) and (self.max_x >= self.max_y) != (w >= h)

    def to_raw(self, x: float, y: float) -> tuple[int, int]:
        """พิกัดจอฐาน -> พิกัดของ maatouch (แนวเดียวกับจอที่เห็นอยู่ ดู _orientation_changed)"""
        sx, sy = self.screen.to_device(x, y)
        w, h = self.screen.width, self.screen.height
        rx = min(self.max_x, max(0, round(sx * self.max_x / w)))
        ry = min(self.max_y, max(0, round(sy * self.max_y / h)))
        return rx, ry

    def commands(self, ops: list[tuple]) -> str:
        out = []
        for op in ops:
            kind = op[0]
            if kind == 'w':
                out.append(f'w {max(1, round(op[1] * 1000))}')
            elif kind == 'u':
                out += [f'u {op[1]}', 'c']
            else:
                rx, ry = self.to_raw(op[2], op[3])
                out += [f'{kind} {op[1]} {rx} {ry} {self.pressure}', 'c']
        return '\n'.join(out) + '\n'

    def run(self, ops: list[tuple], timeout: float):
        with self.lock:
            if self.proc is not None and self._orientation_changed():
                self._start()
            data = self.commands(ops)
            total = sum(op[1] for op in ops if op[0] == 'w')
            for attempt in (1, 2):
                if self.proc is None or self.proc.poll() is not None:
                    self._start()
                try:
                    self.proc.stdin.write(data)
                    self.proc.stdin.flush()
                    break
                except (BrokenPipeError, OSError, ValueError):
                    self.proc = None
                    if attempt == 2:
                        raise AdbError(f'{self.adb.serial}: ส่งคำสั่งให้ maatouch ไม่ได้')
            # maatouch ทำคำสั่ง w (รอ) ในตัวเอง รอให้ท่าจบก่อนค่อยคืน เหมือน sendevent
            time.sleep(min(total, timeout) + 0.1)

    def close(self):
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            try:
                p.stdin.close()
            except OSError:
                pass
            p.kill()


_maatouch: dict[str, MaaTouchBackend] = {}
_maatouch_lock = threading.Lock()


def maatouch_for(screen: Screen) -> MaaTouchBackend:
    """ใช้ process maatouch ตัวเดียวต่อเครื่อง (Ctx ใหม่แต่ละงานจะไม่เปิด process ซ้อน)"""
    with _maatouch_lock:
        b = _maatouch.get(screen.adb.serial)
        if b is None:
            b = _maatouch[screen.adb.serial] = MaaTouchBackend(screen)
        else:
            b.screen, b.adb = screen, screen.adb
        return b


class MultiTouch:
    def __init__(self, screen: Screen, backend: str = 'auto'):
        self.screen = screen
        self.adb = screen.adb
        self.active: set[str] = set()
        self.last: dict[str, tuple[float, float]] = {}
        dev = None if backend == 'maatouch' else find_touch_device(self.adb)
        if dev:
            self.backend = SendeventBackend(screen, dev)
        elif backend == 'sendevent':
            raise AdbError(f'{self.adb.serial}: หาอุปกรณ์จอสัมผัส (multi-touch) ไม่เจอ '
                           f'(เครื่องที่ไม่มีจอสัมผัสใช้ "touch_backend": "maatouch")')
        else:   # ไม่มีจอสัมผัสใน /dev/input (เช่น มือถือถอดจอ) -> inject ผ่าน maatouch
            self.backend = maatouch_for(screen)

    @property
    def first_slot(self) -> int:
        return self.backend.first_slot

    @property
    def kind(self) -> str:
        return self.backend.name

    def to_raw(self, x: float, y: float) -> tuple[int, int]:
        return self.backend.to_raw(x, y)

    def gesture(self) -> Gesture:
        return Gesture(self)

    def run(self, g: Gesture, timeout: float = 60):
        try:
            self.backend.run(g.ops, timeout)
        finally:
            if self.active:   # กันนิ้วค้างถ้าสคริปต์ไม่ได้ปล่อยเอง
                self.backend.run(self.gesture().release_all().ops, 10)

    def close(self):
        self.backend.close()
