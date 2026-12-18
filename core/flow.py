"""ตัวรัน flow แบบ "ดูจอ -> เจอหน้าไหน -> ทำอะไร"

แทนที่จะเขียนเป็นลำดับตายตัวแบบ stage 1,2,3 (ของเดิม) แต่ละหน้าในเกมเป็น Rule หนึ่งตัว
ทุกรอบบอทจะจับภาพจอ แล้วไล่เช็ค Rule ทีละตัว ตัวไหนเจอก็ทำ action ของตัวนั้น
ข้อดี: ถ้าเกมเด้ง popup แทรก หรือ restart กลางทาง บอทก็ไปต่อจากหน้าที่เห็นได้เอง

พิกัดทุกตัวในไฟล์นี้เป็นพิกัดจอฐาน 1280x720
"""
from __future__ import annotations

import re
import threading

import cv2
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .adb import Adb
from .game import Game
from .screen import Screen, ui_inset_for
from .touch import MultiTouch
from .vision import Vision

ROOT = Path(__file__).resolve().parent.parent


class Stopped(Exception):
    pass


class FlowTimeout(Exception):
    pass


@dataclass
class Ctx:
    serial: str
    cfg: dict
    log: Callable[[str], None] = print
    stop: threading.Event = field(default_factory=threading.Event)

    def __post_init__(self):
        self.adb = Adb(self.serial)
        self.screen = Screen(self.adb, tuple(self.cfg['base_resolution']), ui_inset_for(self.cfg, self.serial))
        self.vision = Vision(self.screen)
        self.game = Game(self.adb, self.cfg['package'])
        self._touch: MultiTouch | None = None
        self.memo: dict = {}

    @property
    def touch(self) -> MultiTouch:
        if self._touch is None:
            if not self.screen.width:
                self.screen.measure()
            self._touch = MultiTouch(self.screen, self.cfg.get('touch_backend', 'auto'))
        return self._touch

    def wait(self, seconds: float):
        if self.stop.wait(seconds):
            raise Stopped()

    def tap(self, x, y, wait: float = 0.8):
        self.screen.tap(x, y)
        self.wait(wait)

    def press(self, x, y, hold: float = 0.2, wait: float = 0.5):
        """กดปุ่มในแมตช์ (ต้องใช้ touch จริง input tap สั้นเกินไปเกมไม่รับ)"""
        self.touch.run(self.touch.gesture().tap('p', x, y, hold))
        self.wait(wait)


@dataclass
class Rule:
    name: str
    check: Callable[[Vision, Ctx], bool]
    act: Callable[[Ctx], None] = lambda c: None
    done: bool = False          # เจอ rule นี้แล้วถือว่า flow จบ
    max_repeat: int = 40        # เจอหน้าเดิมติดกันเกินนี้ = ค้าง (แมตช์ตั้งให้สูง เพราะแมตช์เต็มใช้หลายนาที)


def run_rules(ctx: Ctx, rules: list[Rule], timeout: float = 900, idle: Callable[[Ctx, float], None] | None = None,
              interval: float = 1.0) -> str:
    """วนดูจอไปเรื่อยๆ จนเจอ rule ที่ done=True คืนชื่อ rule นั้น"""
    end = time.time() + timeout
    last_hit = time.time()
    last_name = ''
    repeat = 0
    while time.time() < end:
        if ctx.stop.is_set():
            raise Stopped()
        v = ctx.vision
        v.refresh()
        hit = None
        for r in rules:
            try:
                if r.check(v, ctx):
                    hit = r
                    break
            except Exception as e:  # rule พังตัวเดียวไม่ควรทำให้ทั้ง flow ล้ม
                ctx.log(f'[rule {r.name}] {e}')
        if hit:
            repeat = repeat + 1 if hit.name == last_name else 0
            if repeat in (0, 5, 20):
                ctx.log(f'หน้า: {hit.name}' + (f' (ซ้ำ {repeat})' if repeat else ''))
            last_name, last_hit = hit.name, time.time()
            if hit.done:
                return hit.name
            hit.act(ctx)
            if repeat >= hit.max_repeat:
                v.save_debug(ROOT / 'logs' / 'stuck', hit.name)
                raise FlowTimeout(f'ค้างที่หน้า {hit.name}')
        else:
            if idle:
                idle(ctx, time.time() - last_hit)
            ctx.wait(interval)
    ctx.vision.save_debug(ROOT / 'logs' / 'stuck', 'timeout')
    raise FlowTimeout(f'เกิน {timeout:.0f}s (หน้าล่าสุด: {last_name or "-"})')


# ======================================================================
# หน้าทั่วไป
# ======================================================================

def is_home(v: Vision, c=None) -> bool:
    return v.has_text((95, 5, 260, 40), 'PLAYER') or v.has_text((60, 650, 250, 700), 'QUESTS')


# popup เน็ตหลุด "DISCONNECTION ERROR / Network Problem" ซ้อนบนหน้าแมตช์: ปุ่ม AUTO + นาฬิกาข้างหลังยังเห็นอยู่
# ถ้าไม่เช็คก่อน rule "แมตช์กำลังเล่น" จะจับได้ก่อน แล้วบอทรอเฉยๆ ~30 นาที (ปุ่ม OK สีฟ้าเขียว pill_with ก็หาไม่เจอ)
DISCONNECT_TITLE = (260, 225, 1020, 280)
DISCONNECT_BODY = (260, 295, 1020, 340)
DISCONNECT_OK = (640, 468)


def is_disconnected(v: Vision, c=None) -> bool:
    return v.has_text(DISCONNECT_TITLE, 'DISCONNECTION', 'CONNECTION ERROR') \
        or v.has_text(DISCONNECT_BODY, 'Network Problem')


def close_disconnect(c: Ctx):
    c.log('เน็ตหลุด (DISCONNECTION ERROR) -> OK')
    c.tap(*DISCONNECT_OK, 5)


DISCONNECT_RULE = Rule('เน็ตหลุด -> OK', is_disconnected, close_disconnect, max_repeat=20)

# popup INFO "Matchmaking failed because a match is already underway." หลังเน็ตหลุดกลางแมตช์ เซิร์ฟเวอร์ยังถือว่าแมตช์เก่าค้าง
# ปุ่ม PLAY ข้างหลังยังเห็นอยู่ ถ้าไม่เช็คก่อน rule "-> PLAY" จะกด PLAY ซ้ำจนค้าง (เคยเกิดกับ 135 ใน Manager Mode)
# กด OK แล้วรอให้แมตช์เก่าหมดไปก่อนค่อยกด PLAY ใหม่
UNDERWAY_BODY = (200, 330, 1080, 380)
UNDERWAY_OK = (640, 436)
UNDERWAY_WAIT = 45


def is_match_underway(v: Vision, c=None) -> bool:
    return v.has_text(UNDERWAY_BODY, 'already underway', 'Matchmaking failed')


def close_underway(c: Ctx):
    c.log(f'แมตช์เก่ายังค้างอยู่ (Matchmaking failed) -> OK แล้วรอ {UNDERWAY_WAIT}s')
    c.tap(*UNDERWAY_OK, 2)
    for k in ('mm_tap_at', 'h2h_tap_at'):     # ให้กด PLAY ใหม่ได้ทันทีหลังรอ
        c.memo.pop(k, None)
    c.wait(UNDERWAY_WAIT)


UNDERWAY_RULE = Rule('แมตช์เก่ายังค้าง -> OK', is_match_underway, close_underway, max_repeat=15)


# ======================================================================
# รอบแรก: บัญชี guest ใหม่ -> tutorial ฝึกซ้อม -> ถึงหน้าเลือกทีมเหย้า
# ======================================================================

# ตัวเลือกวันเกิดเป็นหน้าต่างของ Android เอง ตำแหน่งแนวตั้งเปลี่ยนตาม DPI ของเครื่อง
# (MuMu: หัว CANCEL/CONTINUE อยู่ y~382, Galaxy S9+ density 280: y~280) คอลัมน์ x ตรงกัน
# พิกัดใน _age_picker เขียนตาม MuMu แล้วเลื่อนตามตำแหน่ง CANCEL ที่หาเจอจริง
AGE_PICKER_SEARCH = (192, 200, 420, 420)
AGE_PICKER_CANCEL_Y = 382


def _age_picker_found(v: Vision, c=None) -> bool:
    # ตำแหน่งปกติ (MuMu / มือถือที่ตั้ง device_density ตรงแล้ว) ก่อน: กรอบกว้างมีทั้งพื้นเข้มของเกมและพื้นขาวของ
    # หน้าต่างนี้ threshold ทั้งกรอบด้วยค่าเดียวจะอ่านไม่ออก จึงใช้ค้นหากว้างเป็นทางสำรองเท่านั้น
    if v.has_text((192, 360, 420, 405), 'CANCEL'):
        if c is not None:
            c.memo['age_picker_dy'] = 0
        return True
    pos = v.locate(AGE_PICKER_SEARCH, 'CANCEL')
    if pos and c is not None:
        c.memo['age_picker_dy'] = pos[1] - AGE_PICKER_CANCEL_Y
    return pos is not None


AGE_PICKER_YEAR = (300, 585, 530, 635)    # แถวที่เลือกอยู่ของคอลัมน์ปี (พิกัด MuMu ก่อนเลื่อน dy)
AGE_PICKER_MAX_YEAR = 2004                # ปีเกิดไม่เกินนี้ (อายุเกิน 18 แน่นอน)


def _picker_year(c: Ctx, dy: int) -> int | None:
    x1, y1, x2, y2 = AGE_PICKER_YEAR
    c.vision.refresh()
    m = re.search(r'(19|20)\d\d', c.vision.read((x1, y1 + dy, x2, y2 + dy), psm=7))
    return int(m.group(0)) if m else None


def _age_picker(c: Ctx):
    """เลือกปีเกิด ~2000 เดือน 01 ในตัวเลือกแบบหมุน (ลากช้าๆ ครั้งละหลายปี)
    MuMu ปัด 4 ครั้งพอดี แต่ความสูงแถวต่างกันตาม DPI จึงอ่านปีที่เลือกอยู่ แล้วปัดต่อจนถึง AGE_PICKER_MAX_YEAR"""
    dy = c.memo.get('age_picker_dy', 0)
    year = _picker_year(c, dy)
    if year and year <= AGE_PICKER_MAX_YEAR:
        # เลือกไว้แล้วจากรอบก่อน แต่กด CONTINUE ไม่ติด (บนมือถือ ตัวเลือกยังหมุนไม่หยุดตอนกด) -> กด CONTINUE อย่างเดียว
        c.log(f'ตัวเลือกวันเกิด: ปี {year} เลือกไว้แล้ว -> CONTINUE')
        c.tap(1015, 381 + dy, 1.5)
        return
    year = None
    for i in range(12):
        c.screen.swipe(416, 650 + dy, 416, 450 + dy, 600)
        c.wait(0.6)
        if i >= 3:
            year = _picker_year(c, dy)
            if year is None or year <= AGE_PICKER_MAX_YEAR:   # อ่านไม่ออก = ทำแบบเดิม (4 ครั้ง)
                break
    c.log(f'ตัวเลือกวันเกิด: ปี {year or "?"} (เลื่อน y {dy:+d})')
    c.screen.swipe(864, 640 + dy, 864, 560 + dy, 600)
    c.wait(2.0)    # รอให้ตัวเลือกหยุดหมุน ปุ่ม CONTINUE ถึงจะกดติด (เดิม 1.0 บนมือถือกดไม่ติดรอบแรก)
    c.tap(1015, 381 + dy, 1.5)


STICK = (210, 508)
STICK_RIGHT = (300, 500)
BTN_SHOOT = (1132, 459)
BTN_SPRINT = (1120, 632)
BTN_PASS = (948, 640)
BTN_THROUGH = (993, 503)


def _swipe_stick(g, to, seconds: float):
    """ลาก stick แบบค่อยๆ ดัน (เหมือน input swipe) ถ้าดันสุดทันที ผู้เล่นจะวิ่งเร็วจนออกนอกเส้น"""
    g.down('s', *STICK).move('s', *to, steps=max(2, int(seconds / 0.1)), duration=seconds).up('s')
    return g


def _drill(c: Ctx, title: str):
    t = c.touch
    g = t.gesture()
    T = title.upper()
    if 'LEARN TO SHOOT' in T or 'AIM AND SHOOT' in T:
        # ยิงทันทีก่อนจับภาพ: บนมือถือผ่าน wifi จับภาพ ~1.6s + OCR ~0.8s ช้าจนผู้เล่นวิ่งเลยเส้น (STAY ON COURSE)
        c.memo['last_drill'] = title
        c.log(f'ฝึก: {T}')
        t.run(g.tap('b', *BTN_SHOOT, 0.3))
        return
    # ด่านแย่งบอล: ชื่อ dialog บางทียังเป็น LEARN TO SPRINT ดูจากปุ่มขวาล่างแทน
    c.vision.refresh()
    v = c.vision
    if v.has_text((1050, 585, 1210, 690), 'TACKLE') or (
            v.has_text((1060, 590, 1210, 630), 'SPRINT') and not v.has_text((1085, 440, 1210, 480), 'SHOOT')
            and not v.has_text((1050, 630, 1210, 690), 'SKILL')):     # ด่าน Sprint ปุ่มเป็น SPRINT & SKILL
        T = 'LEARN TO DEFEND'
    if 'DRIBBLE AND SHOOT' in T:
        _swipe_stick(g, (300, 508), 3.5)
    elif 'OBSTACLES' in T:
        # เลี้ยงผ่านหุ่นเข้าเขตโทษ แล้วยิงเลย (ถ้าเกมขึ้น AIM AND SHOOT มาก่อน rule ของ dialog จะยิงให้แทน)
        _swipe_stick(g, (300, 508), 2.5).wait(0.3)
        _swipe_stick(g, (300, 505), 3.0)
        c.memo['last_drill'] = title
        c.log(f'ฝึก: {T}')
        t.run(g)
        c.wait(0.3)
        c.vision.refresh()
        if not c.vision.has_text(DRILL_CONTINUE, 'TAP TO CONTINUE'):
            c.log('ยิง')
            t.run(t.gesture().tap('b', *BTN_SHOOT, 0.3))
        return
    elif 'DEFEND' in T:
        # กด Tackle ค้าง เกมจะให้ผู้เล่นไล่เข้าหาคนถือบอลเอง
        g.down('r', *BTN_SPRINT).wait(5.0).up('r')
    elif 'SPRINT' in T:
        g.down('s', *STICK).move('s', *STICK_RIGHT, steps=4, duration=0.2)
        g.down('r', *BTN_SPRINT).wait(4.5).up('r').tap('b', *BTN_SHOOT, 0.25).wait(0.3).up('s')
    elif 'THROUGH PASS' in T:
        g.tap('b', *BTN_THROUGH, 0.2)
    elif 'LEARN TO PASS' in T:
        g.tap('b', *BTN_PASS, 0.2).wait(2.5).tap('b', *BTN_PASS, 0.2)
    elif 'PASS AND SHOOT' in T:
        # ผลแต่ละครั้งไม่เหมือนกัน (ตำแหน่งเพื่อน/กองหลังสุ่ม) พลาดแล้วเปลี่ยนระยะวิ่งก่อนยิง
        n = c.memo['pass_shoot_try'] = c.memo.get('pass_shoot_try', -1) + 1
        run = (3.2, 2.4, 2.8)[n % 3]
        g.tap('b', *BTN_THROUGH, 0.2).wait(1.4)
        g.down('s', *STICK).move('s', 300, 490, steps=3, duration=0.15)
        g.down('r', *BTN_SPRINT).wait(run).up('r').tap('b', *BTN_SHOOT, 0.25).wait(0.3).up('s')
    else:
        return   # เช่น STAY ON COURSE / SUCCESS: แค่กดต่อ เกมจะขึ้น dialog ของด่านให้เล่นใหม่เอง
    c.memo['last_drill'] = title
    c.log(f'ฝึก: {T}' + (f' (dialog: {title})' if T != title.upper() else ''))
    t.run(g)


DRILL_TITLE = (515, 490, 1015, 530)
DRILL_CONTINUE = (640, 635, 870, 670)
# หัวข้อ "Please enter your birth month and year" บน MuMu อยู่ราว y 285-330 แต่บนมือถือ (S9+) อยู่สูงกว่า ~y 275-300
# กรอบเดิมตัดครึ่งบนของตัวอักษรจน OCR อ่านเพี้ยน จึงขยายให้ครอบทั้งสองแบบ
BIRTH_TITLE = (240, 262, 1040, 330)


def _drill_dialog(v: Vision, c: Ctx) -> bool:
    if not v.has_text(DRILL_CONTINUE, 'TAP TO CONTINUE'):
        return False
    c.memo['dialog_title'] = v.read(DRILL_TITLE)
    return True


def _drill_continue(c: Ctx):
    c.memo['idle_retry'] = 0
    title = c.memo.get('dialog_title', '')
    quick = any(k in title.upper() for k in ('LEARN TO SHOOT', 'AIM AND SHOOT'))
    if quick and c.touch.kind == 'maatouch':
        # มือถือผ่าน wifi: input tap ไปกลับ ~0.6s (เปิด process ใหม่ทุกครั้ง) ยิงช้าจนผู้เล่นวิ่งเลยเส้น
        # ส่ง "ปิด dialog -> รอ 0.6s -> ยิง" เป็นท่าเดียวผ่าน maatouch (process เปิดค้างไว้ ส่งถึงทันที) ระยะห่างจะเท่า MuMu
        c.memo['last_drill'] = title
        c.log(f'ฝึก: {title.upper()}')
        c.touch.run(c.touch.gesture().tap('c', 753, 652, 0.05).wait(0.6).tap('b', *BTN_SHOOT, 0.3))
        c.wait(2.5)
        return
    c.tap(753, 652, 0.6 if quick else 1.5)
    if 'SUCCESS' not in title.upper():
        _drill(c, title)
        c.wait(2.5)


def _drill_idle(c: Ctx, idle_for: float):
    """อยู่ในสนามฝึก แต่ไม่มี dialog (เช่น พลาดแล้วเกมเริ่ม attempt ใหม่เอง) -> ทำท่าเดิมซ้ำ"""
    last = c.memo.get('last_drill', '').upper()
    if idle_for > 2 and 'OBSTACLES' in last and c.vision.has_text((1090, 440, 1210, 480), 'SHOOT'):
        c.log('ปุ่ม SHOOT ขึ้นแล้ว -> ยิง')
        c.touch.run(c.touch.gesture().tap('b', *BTN_SHOOT, 0.3))
        c.memo['last_drill'] = ''
        c.wait(2.5)
        return
    if idle_for > 6 and c.vision.has_text((440, 38, 590, 62), 'ATTEMPTS'):
        c.memo.setdefault('last_drill', 'DRIBBLE AROUND OBSTACLES')   # เริ่มกลางด่าน (ไม่รู้ชื่อด่าน)
        # ทำท่าเดิมซ้ำ 2 ครั้งแล้วยังไม่มี dialog = น่าจะเป็นด่านใหม่ที่อ่านชื่อไม่ทัน -> ลองเลี้ยงขวาแล้วยิง
        n = c.memo['idle_retry'] = c.memo.get('idle_retry', 0) + 1
        _drill(c, c.memo['last_drill'] if n % 3 else 'DRIBBLE AROUND OBSTACLES')
        c.wait(2.5)


FIRST_RUN_RULES = [
    Rule('เลือกทีมเหย้า (จบรอบแรก)', lambda v, c: v.has_text((110, 15, 700, 60), 'HOME TEAM'), done=True),
    DISCONNECT_RULE,
    Rule('ตัวเลือกวันเกิด', _age_picker_found, _age_picker),
    Rule('ยอมรับข้อตกลง', lambda v, c: v.has_text((540, 415, 740, 455), 'ACCEPT'), lambda c: c.tap(640, 434, 3)),
    Rule('กรอกวันเกิด', lambda v, c: v.has_text(BIRTH_TITLE, 'birth'), lambda c: c.tap(640, 369, 1.5)),
    # ไม่มีบัญชี Google ใน emu -> Play Games จะเปิดหน้าล็อกอิน Google ขึ้นมาก่อน กด back ข้ามไป
    Rule('หน้าล็อกอิน Google -> ข้าม', lambda v, c: ui.google_signin(v), lambda c: (c.screen.back(), c.wait(4))),
    Rule('เลือกวิธีล็อกอิน -> guest', lambda v, c: v.has_text((180, 150, 720, 200), 'SIGN IN'),
         lambda c: (c.memo.__setitem__('signin_seen', True), c.tap(640, 345, 5))),
    Rule('ยินดีต้อนรับ', lambda v, c: v.has_text((380, 390, 890, 440), 'Welcome'), lambda c: c.tap(640, 415, 1.5)),
    Rule('บทเรียนแรก', lambda v, c: v.has_text((380, 390, 890, 470), 'first lesson'), lambda c: c.tap(640, 440, 1.5)),
    # การ์ด OBJECTIVE อยู่ในแถวที่เลื่อนซ้ายขวาได้ ตำแหน่ง x ขยับได้ (มือถือเห็นขอบซ้ายที่ x~781) จึงเริ่มกรอบที่ 770
    Rule('เริ่มฝึก (PLAY)', lambda v, c: v.has_text((770, 150, 1270, 210), 'OBJECTIVE'), lambda c: c.tap(1040, 660, 15)),
    Rule('ปุ่ม TRAIN', lambda v, c: v.has_text((200, 600, 585, 645), 'TRAIN'), lambda c: c.tap(390, 622, 3)),
    Rule('dialog ฝึกซ้อม', _drill_dialog, _drill_continue),
    Rule('ผลฝึกซ้อม', lambda v, c: v.has_text((200, 115, 700, 160), 'SKILL GAME'), lambda c: c.tap(640, 583, 6)),
    Rule('เปิด pack', lambda v, c: v.has_text((490, 600, 790, 650), 'TAP TO OPEN'), lambda c: c.tap(640, 625, 5)),
    Rule('pack: continue', lambda v, c: v.has_text((960, 655, 1270, 710), 'CONTINUE'), lambda c: c.tap(1115, 683, 4)),
    Rule('หน้าหลัก: GO NOW', lambda v, c: v.has_text((220, 535, 580, 580), 'GO NOW'), lambda c: c.tap(399, 557, 6)),
]


def first_run(ctx: Ctx, timeout: float = 1200) -> str:
    return run_rules(ctx, FIRST_RUN_RULES, timeout=timeout, idle=_drill_idle, interval=1.5)


# ======================================================================
# เปิดเกมจนถึงหน้าหลัก (ใช้ตอนโหลดบัญชีจากไฟล์)
# ======================================================================

def _rh_google(v, c):
    from . import ui as _ui
    return _ui.google_signin(v)


def _rh_popup(v, c):
    from . import ui as _ui
    return v.has_text((210, 35, 700, 85), 'LINK ACCOUNTS') or v.has_text((270, 230, 800, 275), 'MISS A BEAT') \
        or bool(_ui.find_close_x(v))


def _rh_close(c):
    from . import ui as _ui
    v = c.vision
    if v.has_text((210, 35, 700, 85), 'LINK ACCOUNTS'):
        c.tap(1043, 58, 3)
    elif v.has_text((270, 230, 800, 275), 'MISS A BEAT'):
        c.tap(640, 468, 3)
    else:
        x = _ui.find_close_x(v)
        if x:
            c.tap(*x, 3)


def h2h_forced(v, c=None) -> bool:
    """tutorial บังคับให้กดการ์ด Head to Head (แตะที่อื่นเกมไม่รับ)"""
    from . import ui as _ui
    return v.has_text((110, 15, 270, 60), 'PLAY') and v.has_text((345, 135, 630, 175), 'HEAD TO HEAD') \
        and bool(_ui.find_highlight(v.img))


REACH_HOME_RULES = [
    Rule('tutorial บังคับเล่น H2H', h2h_forced, done=True),
    DISCONNECT_RULE,
    Rule('หน้าล็อกอิน Google -> ข้าม', _rh_google, lambda c: (c.screen.back(), c.wait(4))),
    Rule('popup -> ปิด', _rh_popup, _rh_close),
    # แพ็ก "Choose Your Rewards" ที่ยังไม่ได้เลือก (เช่น Kick Off Day 2 Reward Pack) เด้งขึ้นทันทีที่เปิดเกม ไม่เลือกจะไปต่อไม่ได้
    Rule('แพ็กเลือกรางวัล', lambda v, c: v.has_text((300, 70, 980, 115), 'Choose Your Rewards')
         or v.has_text(CONFIRM_CLAIM_TEXT, *CONFIRM_CLAIM_WORDS), lambda c: pick_reward(c)),
    Rule('ปุ่มเขียว (รับของค้าง)', lambda v, c: bool(__import__('core.ui', fromlist=['x']).pill_with(
        v, 'CONTINUE', 'TAP TO OPEN', 'REVEAL ALL', 'CLAIM REWARD')),
         lambda c: c.tap(*__import__('core.ui', fromlist=['x']).pill_with(
             c.vision, 'CONTINUE', 'TAP TO OPEN', 'REVEAL ALL', 'CLAIM REWARD'), 3)),
    Rule('หน้าหลัก', is_home, done=True),
    Rule('เลือกทีมเหย้า', lambda v, c: v.has_text((110, 15, 700, 60), 'HOME TEAM'), done=True),
    Rule('เลือกวิธีล็อกอิน (เซฟไม่ครบ?)', lambda v, c: v.has_text((180, 150, 720, 200), 'SIGN IN'),
         lambda c: (_ for _ in ()).throw(FlowTimeout('เกมถามวิธีล็อกอิน: ไฟล์เซฟไม่มี loginSetting'))),
    Rule('กรอกวันเกิด (เซฟไม่ครบ?)', lambda v, c: v.has_text(BIRTH_TITLE, 'birth'),
         lambda c: (_ for _ in ()).throw(FlowTimeout('เกมถามวันเกิด: ไฟล์เซฟไม่มี shared_prefs'))),
]


def reach_home(ctx: Ctx, timeout: float = 300) -> str:
    def idle(c: Ctx, idle_for: float):
        if idle_for > 20 and not c.game.is_running():
            c.log('เกมปิดไปเอง เปิดใหม่')
            c.game.launch()
            c.wait(10)
        elif idle_for > 10 and c.game.is_running():
            c.tap(1220, 36, 4)          # อยู่หน้าอื่นในเกม -> ปุ่มบ้าน (ถ้ายังโหลดอยู่ การแตะตรงนี้ไม่มีผล)
    return run_rules(ctx, REACH_HOME_RULES, timeout=timeout, idle=idle, interval=3)


# ======================================================================
# tutorial ช่วงหลัง: เลือกทีมเหย้า -> ตั้งชื่อ -> แมตช์อุ่นเครื่อง -> Draft -> จัดทีม -> หน้า Kickoff Missions
# ใช้ตัวจับแบบทั่วไป (กรอบเขียว / bubble โค้ช / ปุ่มเขียว) เป็นหลัก + rule เฉพาะบางหน้า
# ======================================================================

import random as _random
import string as _string

from . import ui

REWARD_WORDS = ('TAP TO OPEN', 'REVEAL ALL', 'CONTINUE', 'CLAIM REWARD')


def random_name() -> str:
    head = _random.choice(['Kai', 'Nox', 'Rio', 'Zed', 'Ace', 'Max', 'Leo', 'Jin', 'Tom', 'Ray'])
    return head + ''.join(_random.choices(_string.ascii_lowercase + _string.digits, k=_random.randint(5, 8)))


def _reset_quiet(c: Ctx):
    c.memo['quiet'] = 0


def _chk_bubble(v, c):
    c.memo['bubble'] = ui.tutor_bubble(v)
    return bool(c.memo['bubble'])


def _act_bubble(c):
    _reset_quiet(c)
    c.tap(*c.memo['bubble'], 2.0)


def _chk_pill(*words):
    def chk(v, c):
        c.memo['pill'] = ui.pill_with(v, *words)
        return bool(c.memo['pill'])
    return chk


def _act_pill(c):
    _reset_quiet(c)
    c.tap(*c.memo['pill'], 3.0)


# ชื่อหน้า "Kickoff Missions" ยาวถึง x~492 (กรอบเดิมจบที่ 470 บนมือถืออ่านได้แค่ "Kickoff Mission")
KICKOFF_TITLE = (110, 15, 500, 60)


def _chk_highlight(v, c):
    hl = ui.find_highlight(v.img)
    if hl and hl[1] < 190 and hl[0] >= 180 and v.has_text(KICKOFF_TITLE, 'Kickoff Missions'):
        # ขอบเขียวของแท็บ DAY ที่เลือกอยู่ ไม่ใช่ไฮไลต์ของ tutorial (มือถือวาดจอ 1280x720 ตรงๆ เส้นคมจนผ่านเกณฑ์สี
        # MuMu 960x540 ขยายแล้วเส้นเบลอจึงไม่ติด) ถ้ากดซ้ำ ตัวนับ quiet จะถูกรีเซ็ตจนจบ tutorial ไม่ได้
        hl = None
    c.memo['hl'] = hl
    return bool(hl)


def _act_highlight(c):
    _reset_quiet(c)
    x, y, w, h = c.memo['hl']
    c.tap(x + w // 2, y + h // 2, 4.0)


def _act_name(c):
    _reset_quiet(c)
    name = random_name()
    c.tap(640, 293, 1.5)
    c.adb.shell('input keyevent 123 ' + ' '.join(['67'] * 20))   # ลบชื่อเดิม (ถ้ามี)
    c.adb.shell(f"input text '{name}'")
    c.wait(1.0)
    c.adb.shell('input keyevent 66')
    c.wait(1.5)
    c.log(f'ตั้งชื่อ: {name}')
    c.memo['player_name'] = name
    c.tap(640, 572, 4.0)


def _find_chevrons(img):
    """ลูกศรเขียว <<< ที่ tutorial ใช้ชี้ตำแหน่งปลายทางตอนลากการ์ด"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (65, 200, 170), (80, 255, 255))
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    pts = []
    for cnt in cnts:
        x, y, w, h = cv2.boundingRect(cnt)
        if 8 <= w <= 60 and 15 <= h <= 70 and x < 760:
            pts.append((x, y + h // 2))
    if len(pts) < 2:
        return None
    x, y = min(pts)
    return x, y


def _act_drag_reserve(c):
    """จัดทีม: ลากการ์ดใบแรกใน Reserves ไปวางตำแหน่งที่ลูกศรชี้"""
    _reset_quiet(c)
    target = _find_chevrons(c.vision.img)
    tx, ty = (target[0] - 60, target[1]) if target else (575, 320)
    c.log(f'ลากการ์ดเข้าทีม -> ({tx},{ty})')
    c.screen.swipe(866, 150, tx, ty, 1200)
    c.wait(3)


def _match_running(v, c):
    # ปุ่ม AUTO ของ stick หรือนาฬิกาแมตช์ (แบบกิจกรรมอยู่กลางบน แบบอุ่นเครื่องอยู่ซ้ายบน)
    return ui.in_match(v) or ui.has_clock(v, (452, 25, 545, 65)) or ui.has_clock(v, (38, 78, 105, 102))


def _act_wait_match(c):
    _reset_quiet(c)
    c.wait(10)


def _chk_kickoff_done(v, c):
    if not v.has_text(KICKOFF_TITLE, 'Kickoff Missions'):
        return False
    c.memo['quiet'] = c.memo.get('quiet', 0) + 1
    return c.memo['quiet'] >= 3


import cv2  # noqa: E402  (ใช้ใน _find_chevrons)

TUTORIAL_RULES = [
    DISCONNECT_RULE,
    Rule('หน้าล็อกอิน Google -> ข้าม', lambda v, c: ui.google_signin(v), lambda c: (c.screen.back(), c.wait(4))),
    Rule('Head to Head -> ย้อนกลับ (ไม่เล่น PvP)', lambda v, c: v.has_text((110, 30, 480, 65), 'HEAD TO HEAD'),
         lambda c: c.tap(62, 37, 4)),
    Rule('แมตช์กำลังเล่น (AUTO)', _match_running, _act_wait_match, max_repeat=150),
    Rule('ตั้งชื่อผู้เล่น', lambda v, c: v.has_text((260, 120, 700, 175), 'ENTER A NAME'), _act_name),
    Rule('ผูกบัญชี -> ปิด', lambda v, c: v.has_text((210, 35, 700, 85), 'LINK ACCOUNTS'), lambda c: c.tap(1043, 58, 3)),
    Rule('ขอเปิดแจ้งเตือน -> OK', lambda v, c: v.has_text((270, 230, 800, 275), 'MISS A BEAT'), lambda c: c.tap(640, 468, 3)),
    Rule('ผลแมตช์ -> CONTINUE', lambda v, c: v.has_text((440, 635, 840, 680), 'CONTINUE')
         and ui.has_clock(v, (540, 140, 740, 175)), lambda c: c.tap(640, 657, 6)),
    Rule('ปุ่มเขียว (CONTINUE/เปิดของ)', _chk_pill(*REWARD_WORDS), _act_pill),
    Rule('โค้ชพูด -> แตะ', _chk_bubble, _act_bubble),
    # ปุ่ม FILTER: กรอบเดิมของ MuMu + กรอบที่เลื่อนขวา (มือถือที่มี ui_inset ภาพถูกยืด ตัวหนังสือไปอยู่ x~1190-1255)
    Rule('ลากนักเตะเข้าทีม', lambda v, c: v.has_text((1110, 25, 1245, 60), 'FILTER')
         or v.has_text((1150, 22, 1270, 60), 'FILTER'), _act_drag_reserve),
    Rule('เลือกทีมเหย้า -> SELECT', lambda v, c: v.has_text((110, 15, 700, 60), 'HOME TEAM'),
         lambda c: (_reset_quiet(c), c.tap(1063, 675, 5))),
    Rule('กรอบเขียว -> กด', _chk_highlight, _act_highlight),
    Rule('popup -> X', lambda v, c: bool(ui.find_close_x(v)), lambda c: c.tap(*ui.find_close_x(c.vision), 3)),
    Rule('จบ tutorial (หน้า Kickoff Missions)', _chk_kickoff_done, done=True),
]


def tutorial_rest(ctx: Ctx, timeout: float = 1500) -> str:
    """ต่อจากหน้าเลือกทีมเหย้า จนจบ tutorial ที่หน้า Kickoff Missions"""
    def idle(c: Ctx, idle_for: float):
        if idle_for > 40 and not c.game.is_running():
            c.log('เกมปิดไปเอง เปิดใหม่')
            c.game.launch()
            c.wait(15)
    return run_rules(ctx, TUTORIAL_RULES, timeout=timeout, idle=idle, interval=2)


# ======================================================================
# รับของรายวัน: ล็อกอิน / Kick Off / Tasks / Star Pass / จดหมาย
# ======================================================================

def handle_rewards(c: Ctx, max_steps: int = 15):
    """หลังกด CLAIM จะมี pack / เลเวลอัป / ข้อความโค้ช ซ้อนกันหลายชั้น กดผ่านให้หมด"""
    empty = 0
    for _ in range(max_steps):
        v = c.vision
        v.refresh()
        pt = ui.pill_with(v, *REWARD_WORDS)
        if pt:
            empty = 0
            c.tap(*pt, 3)
            continue
        b = ui.tutor_bubble(v)
        if b:
            empty = 0
            c.tap(*b, 2)
            continue
        if pick_reward(c):            # แพ็กแบบ "Pick 1 from 2/3" ต้องเลือกก่อนถึงจะไปต่อได้
            empty = 0
            continue
        if _popup_close(c):           # popup ที่เด้งมาช้า (แจ้งเตือน / ผูกบัญชี / INFO)
            empty = 0
            continue
        empty += 1
        if empty >= 2:          # แพ็กบางอันขึ้นช้า เช็คซ้ำอีกรอบก่อนถือว่าหมด
            return
        c.wait(2)


CONFIRM_CLAIM_TEXT = (250, 330, 1020, 380)
CONFIRM_CLAIM_WORDS = ('selected rewards', 'claiming the')


def pick_reward(c: Ctx) -> bool:
    """หน้า "Choose Your Rewards To Continue" (เลือก 1 จาก 2/3): เลือกใบซ้ายสุด (ใบแรก) -> CLAIM -> CONFIRM"""
    v = c.vision
    # dialog ยืนยัน "Confirm claiming the selected rewards?" OCR มักอ่าน C เป็น Z ("Zonfirm") จับจากท้ายประโยคแทน
    if v.has_text(CONFIRM_CLAIM_TEXT, *CONFIRM_CLAIM_WORDS):         # ค้างอยู่ที่ dialog ยืนยัน
        c.tap(828, 435, 5)
        return True
    if not v.has_text((300, 70, 980, 115), 'Choose Your Rewards'):
        return False
    hsv = cv2.cvtColor(v.img, cv2.COLOR_BGR2HSV)
    row = hsv[600]
    xs = [x for x in range(100, 1180) if row[x, 2] > 150 and row[x, 1] < 70]    # ขอบล่างของการ์ด (สีเทาอ่อน)
    x0 = xs[0] if xs else 392
    c.log('เลือกรางวัล: ใบแรก')
    c.tap(x0 + 120, 400, 2)
    v.refresh()
    pt = ui.pill_with(v, 'CLAIM', region=(300, 630, 980, 710)) or (640, 670)
    c.tap(*pt, 4)
    v.refresh()
    if v.has_text(CONFIRM_CLAIM_TEXT, *CONFIRM_CLAIM_WORDS):
        c.tap(828, 435, 5)                # CONFIRM (ปุ่มเขียว ไม่ใช่การซื้อ)
    return True


def _popup_close(c: Ctx) -> bool:
    v = c.vision
    if is_disconnected(v):
        close_disconnect(c); return True
    if is_match_underway(v):
        c.tap(*UNDERWAY_OK, 3); return True
    if v.has_text((270, 230, 800, 275), 'MISS A BEAT'):
        c.tap(640, 468, 3); return True
    if v.has_text((210, 35, 700, 85), 'LINK ACCOUNTS'):
        c.tap(1043, 58, 3); return True
    x = ui.find_close_x(v)
    if x:
        c.tap(*x, 3); return True
    return False


LEFT_LABEL_YS = (196, 240, 295, 340, 394, 439, 493, 537, 592)   # แถวชื่อปุ่มเมนูซ้าย (ตำแหน่งเลื่อนตามจำนวนปุ่มที่ปลดล็อก)


def tap_left_menu(c: Ctx, label: str, wait: float = 7) -> bool:
    """กดปุ่มเมนูซ้ายของหน้าหลัก (ACTIVITIES / FEATURED / STAR PASS / EXTRA TIME) จากชื่อที่อ่านได้"""
    import difflib
    import re as _re
    from .vision import tesseract
    img = c.vision.refresh()
    tpl = c.vision.template('menu_' + label.lower().replace(' ', '_'))
    if tpl is not None:          # มีรูปไอคอน -> จับจากรูป (แม่นกว่าอ่านตัวหนังสือเล็ก)
        r = cv2.matchTemplate(img[80:640, 20:140], tpl, cv2.TM_CCOEFF_NORMED)
        _, sc, _, loc = cv2.minMaxLoc(r)
        if sc > 0.8:
            c.tap(81, loc[1] + 80 + tpl.shape[0] // 2, wait)
            return True
    want = label.lower().replace(' ', '')
    best = (0.0, None)
    for y in LEFT_LABEL_YS:      # ตัวหนังสือเล็กมาก: ขยาย 4 เท่าแล้วเทียบแบบคลาดเคลื่อนได้
        g = cv2.cvtColor(img[y - 12:y + 12, 38:124], cv2.COLOR_BGR2GRAY)
        g = cv2.resize(g, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
        _, th = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        txt = _re.sub(r'[^a-z]', '', tesseract().image_to_string(th, config='--psm 7').lower())
        r = difflib.SequenceMatcher(None, txt, want).ratio()
        if r > best[0]:
            best = (r, y)
    if best[0] >= 0.6:
        c.tap(81, best[1] - 45, wait)
        return True
    c.log(f'ไม่เจอปุ่ม {label} ที่เมนูซ้าย')
    return False


def close_popups(c: Ctx, tries: int = 6):
    for _ in range(tries):
        v = c.vision
        v.refresh()
        if ui.google_signin(v):
            c.screen.back(); c.wait(4); continue
        if is_disconnected(v):
            close_disconnect(c); continue
        if is_match_underway(v):
            c.tap(*UNDERWAY_OK, 3); continue
        if v.has_text((210, 35, 700, 85), 'LINK ACCOUNTS'):
            c.tap(1043, 58, 3); continue
        if v.has_text((270, 230, 800, 275), 'MISS A BEAT'):
            c.tap(640, 468, 3); continue
        x = ui.find_close_x(v)
        if x:
            c.tap(*x, 3); continue
        return


def go_home(c: Ctx, tries: int = 6) -> bool:
    for _ in range(tries):
        if not c.game.is_running():
            c.log('เกมปิดไปเอง -> เปิดใหม่')
            c.game.launch()
            reach_home(c)
        close_popups(c)
        if is_home(c.vision):
            h = ui.find_highlight(c.vision.img)
            # tutorial บังคับกดปุ่มเมนูซ้าย (กรอบเล็กทางซ้าย) ส่วนกรอบเขียวรอบปุ่ม PLAY เป็นของถาวร ไม่ต้องกด
            if h and h[0] < 200 and h[2] < 150:
                c.log('tutorial บนหน้าหลัก -> กดตาม')
                c.tap(h[0] + h[2] // 2, h[1] + h[3] // 2, 5)
                handle_rewards(c, 6)
                c.tap(1220, 36, 5)
                continue
            return True
        if c.vision.has_text((1185, 36, 1260, 58), 'ms'):    # หน้า VS Attack / Manager Mode มีไอคอนสัญญาณ (ping) ขวาสุด
            c.tap(1158, 36, 5)   # ปุ่มบ้านเลื่อนมาทางซ้าย 1 ช่อง
        else:
            c.tap(1220, 36, 5)   # ปุ่มบ้านมุมขวาบน มีเกือบทุกหน้า
    return is_home(c.vision)


def claim_in(c: Ctx, region, words=('CLAIM',), rounds: int = 10) -> int:
    n = 0
    for _ in range(rounds):
        c.vision.refresh()
        pt = ui.pill_with(c.vision, *words, region=region)
        if not pt:
            break
        c.tap(*pt, 3)
        handle_rewards(c)
        n += 1
    return n


ACTIVITY_TABS = [(20, 150, 115, 180), (20, 260, 115, 290), (20, 370, 115, 400), (20, 480, 115, 510)]


def open_activity_tab(c: Ctx, label: str) -> bool:
    for _ in range(3):       # หลังกดรับของ อาจมีแอนิเมชัน/popup บังอยู่ ลองซ้ำ
        c.vision.refresh()
        if _popup_close(c):
            c.vision.refresh()
        for (x1, y1, x2, y2) in ACTIVITY_TABS:
            if c.vision.has_text((x1, y1, x2, y2), label):
                c.tap((x1 + x2) // 2, y1 - 30, 4)
                handle_rewards(c, 5)
                return True
        handle_rewards(c, 3)
        c.wait(2)
    c.log(f'หาแท็บ {label} ไม่เจอ')
    return False


LOGIN_MILESTONES_X = (561, 669, 787, 981, 1190)     # รางวัลสะสม 2/3/5/10/15 วัน (แถบล่างหน้า LOGIN)


def claim_login_milestones(c: Ctx) -> int:
    """หน้า Daily Login Rewards: วงกลมเพชรสะสมที่รับได้จะเรืองแสงเหลือง (ที่รับแล้วมีแค่ขอบเหลือง+ติ๊ก)"""
    n = 0
    for _ in range(len(LOGIN_MILESTONES_X)):
        hsv = cv2.cvtColor(c.vision.refresh(), cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, (20, 120, 200), (38, 255, 255))
        glow = [x for x in LOGIN_MILESTONES_X if cv2.countNonZero(mask[590:670, x - 45:x + 45]) > 1200]
        if not glow:
            break
        c.tap(glow[0], 630, 3)
        handle_rewards(c, 5)
        n += 1
    return n


DAY_TABS_X = (253, 460, 648)          # Daily Tasks: แท็บ Day 1 / Day 2 / Day 3


def claim_daily_tasks(c: Ctx) -> int:
    """Daily Tasks: กดรับทุกแท็บ Day ที่ปลดล็อก + กล่องรางวัลรวมมุมขวาบน (ครบ 4 ข้อ)
    ภารกิจ Watch Ad ข้าม (ไม่ดูโฆษณา) / ปุ่มรีเฟรชภารกิจเสียเพชร ห้ามกด"""
    import re as _re
    n = 0
    todo = {}
    for x in DAY_TABS_X:
        c.tap(x, 148, 2.5)
        n += claim_in(c, (140, 580, 1245, 650))
        v = c.vision
        v.refresh()
        for i in range(4):          # การ์ดภารกิจ 4 ใบ: ชื่อ + x/y
            dx = i * 279
            box, frac = (150 + dx, 295, 400 + dx, 375), (290 + dx, 548, 400 + dx, 582)
            title = ' '.join((v.read(box, psm=6) or v.read_white(box)).split())     # การ์ดพื้นไล่สีต้องอ่านแบบตัวขาว
            m = _re.search(r'(\d+)\s*/\s*(\d+)', v.read(frac)) or _re.search(r'(\d+)\s*/\s*(\d+)', v.read_white(frac, 7))
            if title and m and int(m.group(1)) < int(m.group(2)):
                todo[title] = f'{title[:40]} {m.group(1)}/{m.group(2)}'
    c.tap(1197, 143, 2.5)                 # กล่อง DAILY REWARDS
    n += claim_in(c, (840, 615, 1200, 685))
    c.tap(600, 690, 1.5)                  # ปิดกล่อง (แตะที่ว่าง)
    c.memo['daily_tasks_todo'] = [t for k, t in todo.items() if not _re.search(r'\bAds?\b', k)]   # ข้าม Watch Ad
    c.log(f"Daily Tasks: ค้าง {list(todo.values())}")
    return n


def _featured_cards(v) -> list[int]:
    """KICK OFF - LOGIN BONUS: ปุ่ม CLAIM ของวันที่รับได้มีสี (เขียว-เหลือง) วันที่ล็อกเป็นสีเทา"""
    hsv = cv2.cvtColor(v.img, cv2.COLOR_BGR2HSV)
    out = []
    for i in range(7):
        x = round(v.screen.fixed(267 + 154 * i))     # หน้านี้เต็มจอ ไม่เว้นขอบ safe area
        a = hsv[580:602, x - 35:x + 35]
        if float(a[..., 1].mean()) > 100 and float(a[..., 2].mean()) > 150:
            out.append(x)
    return out


FEATURED_TAB_YS = (143, 222, 303, 385, 465, 545)


def claim_featured(c: Ctx) -> int:
    """เมนูซ้าย FEATURED: แท็บ KICK OFF - LOGIN BONUS (Day 1-7) กด CLAIM ทุกวันที่รับได้
    (บางวันเป็นแพ็กเลือก 1 จาก 2/3 -> pick_reward เลือกใบแรก) แท็บอื่นเป็นโฆษณา ไม่มีของฟรี"""
    n = 0
    for _ in range(8):
        go_home(c)
        if not tap_left_menu(c, 'FEATURED'):
            break
        c.vision.refresh()
        # หน้า FEATURED เองมีปุ่ม X มุมขวาบน ถ้าเรียก handle_rewards ตอนอยู่หน้านี้แล้ว มันจะมองเป็น popup แล้วกดปิดทิ้ง
        if not c.vision.has_text((0, 100, 215, 420), 'LOGIN', 'DRAFT', 'KICKOFF'):
            handle_rewards(c, 2)
            c.vision.refresh()
        if not c.vision.has_text((200, 80, 620, 190), 'LOGIN BONUS', 'OGIN BONUS'):
            for y in FEATURED_TAB_YS:         # หาแท็บ Login Bonus
                if c.vision.has_text((0, y - 35, 180, y + 35), 'LOGIN'):
                    c.tap(90, y, 3)
                    c.vision.refresh()
                    break
        xs = _featured_cards(c.vision) if c.vision.has_text((200, 80, 620, 190), 'LOGIN BONUS', 'OGIN BONUS') else []
        if not xs:
            break
        sc = c.screen
        c.log(f'Featured: รับ Login Bonus วันที่ {round((xs[0] - sc.fixed(267)) / (sc.fixed(421) - sc.fixed(267))) + 1}')
        c.tap(xs[0], 591, 8)              # รับแล้วเกมจะเปิดแพ็ก แล้วกลับหน้าหลักเอง
        handle_rewards(c)
        n += 1
    close_popups(c)
    go_home(c)
    return n


def claim_star_pass(c: Ctx) -> int:
    """Star Pass ทุกแท็บ (STAR PASS / SHAPESHIFTERS PASS ...) กด CLAIM ALL
    ปุ่ม CLAIM ALL ค่อยๆ fade ขึ้นมาและตำแหน่ง x เลื่อนได้ -> อ่านซ้ำหลายรอบ ห้ามกดปุ่มเหลือง (PURCHASE)"""
    go_home(c)
    if not tap_left_menu(c, 'STAR PASS', 6):
        return 0
    handle_rewards(c, 3)
    n = 0
    for tab in ((320, 673), (960, 673)):
        c.tap(*tab, 3)
        for _ in range(4):
            c.vision.refresh()
            if c.vision.has_text((480, 140, 850, 240), 'Pass Ticket'):
                c.tap(*(ui.find_close_x(c.vision) or (1226, 42)), 3)      # หน้าเสนอขาย pass -> ปิด
                continue
            pt = ui.pill_with(c.vision, 'CLAIM', region=(380, 570, 940, 640))
            if not pt and c.vision.has_text((400, 575, 920, 632), 'CLAIM ALL'):
                pt = (660, 603)
            if pt:
                c.tap(*pt, 4)
                handle_rewards(c)
                n += 1
                break
            c.wait(1.5)
    return n


def daily_claims(c: Ctx) -> dict:
    """รับของที่รับได้ทั้งหมดของวันนี้ คืนจำนวนที่กดรับแต่ละหมวด"""
    got = {}
    c.log('รับของ: เข้า Activities')
    go_home(c)
    tap_left_menu(c, 'ACTIVITIES')
    handle_rewards(c, 6)                  # ข้อความแนะนำ / INFO ที่เด้งตอนเข้า
    if open_activity_tab(c, 'LOGIN'):
        got['login'] = claim_in(c, (960, 500, 1270, 580)) + claim_login_milestones(c)
        c.log(f"รับของ: ล็อกอินรายวัน {got['login']}")
    if open_activity_tab(c, 'KICK OFF'):
        got['kickoff'] = claim_in(c, (680, 220, 845, 690)) + claim_in(c, (880, 610, 1230, 680))
        c.log(f"รับของ: Kick Off {got['kickoff']}")
    if open_activity_tab(c, 'TASKS'):
        got['tasks'] = claim_daily_tasks(c)
        c.log(f"รับของ: Daily Tasks {got['tasks']}")
    got['featured'] = claim_featured(c)
    c.log(f"รับของ: Featured {got['featured']}")
    got['pass'] = claim_star_pass(c)
    c.log(f"รับของ: Pass {got['pass']}")
    got['mail'] = claim_mail(c)
    c.log(f"รับของ: จดหมาย {got['mail']}")
    go_home(c)
    return got


INBOX_TABS = ((68, 133), (68, 243))       # ANNOUNCEMENT (โทรโข่ง) / MAIL (ซองจดหมาย)


def claim_mail(c: Ctx) -> int:
    """Inbox: ทั้งแท็บ ANNOUNCEMENT และ MAIL กด RECEIVE ALL (ปุ่มขอบฟ้า ถ้ากดไม่ได้จะเป็นสีเทา)"""
    go_home(c)
    c.tap(1160, 36, 5)
    n = 0
    for tab in INBOX_TABS:
        c.tap(*tab, 3)
        for _ in range(3):
            v = c.vision
            v.refresh()
            hsv = cv2.cvtColor(v.crop((180, 615, 495, 665)), cv2.COLOR_BGR2HSV)
            if float(hsv[..., 1].mean()) < 60 or not v.has_text((180, 615, 495, 665), 'RECEIVE'):
                break
            c.tap(336, 640, 4)
            handle_rewards(c)
            n += 1
        n += claim_in(c, (1040, 600, 1240, 680), rounds=3)      # เผื่อมีจดหมายที่ต้องกด CLAIM ทีละฉบับ
    go_home(c)
    return n
