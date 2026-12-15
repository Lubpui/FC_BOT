"""งานประจำของบัญชี (ใช้ทั้งโหมดสมัครใหม่และโหมดฟาม)

session(): รับของ -> Draft -> Auto Build -> งานครั้งเดียว -> เล่น H2H -> รับของซ้ำ -> Draft ซ้ำ -> อ่านความคืบหน้า Kick Off

ห้ามกดปุ่มสีเหลือง (PURCHASE / ซื้อ pass) ทุกกรณี: ถ้าเจอหน้าขอให้ซื้อ ให้ปิดด้วย X แล้วหยุดงานนั้น
"""
from __future__ import annotations

import re

import cv2

from . import ui
from .flow import (Ctx, Rule, FlowTimeout, run_rules, go_home, h2h_forced, tap_left_menu, close_popups, handle_rewards, claim_in,
                   claim_mail, open_activity_tab, is_home, _match_running, REWARD_WORDS,
                   DISCONNECT_RULE, UNDERWAY_RULE, is_disconnected, close_disconnect)

# ---------------------------------------------------------------- ตำแหน่งบนจอฐาน
HOME_PLAY = (1105, 525)
HOME_CLUB = (813, 525)
HOME_BANNER = (960, 283)
HOME_QUESTS = (135, 675)
HOME_SIGNINGS = (640, 675)
CLUB_MY_TEAM = (586, 395)
CLUB_PLAYERS = (1045, 335)
TEAM_GAME_PLANS = (195, 468)
TEAM_AUTO_BUILD = (195, 531)
INFO_CLOSE = (1226, 54)


def button_enabled(v, region) -> bool:
    """ปุ่มที่กดได้มีสี (เขียว/เหลือง) ปุ่มที่กดไม่ได้เป็นสีเทา"""
    hsv = cv2.cvtColor(v.crop(region), cv2.COLOR_BGR2HSV)
    return float(hsv[..., 1].mean()) > 90


def _title(c: Ctx, *words, region=(110, 15, 700, 65)) -> bool:
    c.vision.refresh()
    return c.vision.has_text(region, *words)


def _close_info(c: Ctx):
    """หน้าอธิบายระบบ (เข้าครั้งแรก) มีปุ่ม X มุมขวาบน"""
    c.vision.refresh()
    if ui.find_close_x(c.vision) or c.vision.has_text((380, 50, 900, 115), 'TRAINING', 'RANK UP', 'GAME PLAN',
                                                       'STAR SIGNINGS', 'QUICK MATCH'):
        c.tap(*INFO_CLOSE, 3)
    handle_rewards(c, 3)


def open_club(c: Ctx, sub) -> bool:
    go_home(c)
    c.tap(*HOME_CLUB, 6)
    handle_rewards(c, 3)
    c.tap(*sub, 6)
    handle_rewards(c, 3)
    return True


# ---------------------------------------------------------------- Draft
def open_welcome_draft(c: Ctx) -> bool:
    for _ in range(8):           # แบนเนอร์หน้าหลักหมุนเปลี่ยนเรื่อยๆ ลองจนเจออันที่พาเข้าหน้า Draft
        go_home(c)
        c.tap(*HOME_BANNER, 7)
        if _title(c, 'DRAFT', region=(110, 15, 300, 60)):
            break
        c.wait(3)
    else:
        c.log('เข้าหน้า Draft ไม่ได้')
        return False
    handle_rewards(c, 3)
    for _ in range(3):
        c.screen.swipe(125, 600, 125, 200, 500)
        c.wait(0.8)
    c.wait(1.5)
    c.tap(135, 660, 4)
    if _title(c, 'WELCOME', region=(270, 80, 700, 125)):
        return True
    c.log('ไม่เจอ Welcome Draft (อาจหมดเวลาแล้ว)')
    return False


def draft_all(c: Ctx, max_rounds: int = 12) -> int:
    """ใช้ voucher ที่มีให้หมด (10 ทีก่อน แล้ว 1 ที) คืนจำนวนครั้งที่กด"""
    if not open_welcome_draft(c):
        return 0
    n = 0
    for btn in ((1063, 648), (685, 648)):
        for _ in range(max_rounds):
            c.tap(*btn, 7)
            c.vision.refresh()
            if c.vision.has_text((270, 285, 1010, 375), 'Insufficient', 'purchase'):
                c.tap(985, 238, 3)          # ปิดหน้าขอให้ซื้อ (ห้ามกด PURCHASE)
                break
            handle_rewards(c, 6)
            n += 1
    c.log(f'Draft: กด {n} ครั้ง')
    return n


def auto_build(c: Ctx):
    open_club(c, CLUB_MY_TEAM)
    c.tap(*TEAM_AUTO_BUILD, 4)
    handle_rewards(c, 4)
    c.log('Auto Build')


# ---------------------------------------------------------------- งานครั้งเดียว / รายวันเล็กๆ
def train_one(c: Ctx) -> bool:
    open_club(c, CLUB_PLAYERS)
    c.tap(1095, 400, 5)          # TRAINING
    _close_info(c)
    c.tap(617, 260, 2)           # การ์ดใบแรก (OVR ต่ำสุด)
    c.vision.refresh()
    ok = button_enabled(c.vision, (905, 652, 1180, 700))
    if ok:
        c.tap(1041, 675, 5)
        handle_rewards(c, 3)
    c.log(f'Training: {"ทำแล้ว" if ok else "ไม่มีการ์ดให้ใช้"}')
    return ok


def rank_up_one(c: Ctx) -> bool:
    open_club(c, CLUB_PLAYERS)
    c.tap(1095, 454, 5)          # RANK UP
    _close_info(c)
    c.vision.refresh()
    ok = button_enabled(c.vision, (360, 652, 630, 700))
    if ok:
        c.tap(496, 675, 5)
        handle_rewards(c, 4)
    c.log(f'Rank Up: {"ทำแล้ว" if ok else "แต้มไม่พอ"}')
    return ok


GP_SLOTS = ((181, 628), (487, 628), (793, 628), (1099, 628))   # ช่อง Game Plan 4 ช่องด้านล่าง (ช่อง 2 ปลดล็อกตอนเลเวล ~6)


def _gp_panel(c: Ctx) -> bool:
    c.vision.refresh()
    return c.vision.has_text((650, 85, 800, 120), 'MENTALITY')


def game_plan(c: Ctx) -> bool:
    """ภารกิจ Kick Off วัน 6 "Create a Game Plan": สร้างแผนใหม่ในช่อง 2 (Attacking + 4-3-3 Holding) -> CONFIRM
    (ถ้าช่อง 2 มีแผนแล้ว/ล็อกอยู่ -> แก้ไขแผนช่องที่เลือกอยู่แทน)"""
    open_club(c, CLUB_MY_TEAM)
    c.tap(*TEAM_GAME_PLANS, 5)
    _close_info(c)
    c.vision.refresh()
    if not c.vision.has_text((110, 15, 420, 60), 'GAME PLAN'):
        c.log('Game Plan: เข้าหน้า Game Plans ไม่ได้')
        return False
    slot = c.vision.read((345, 590, 630, 670))
    created = False
    if not re.search(r'\d\s*-\s*\d', slot) and not c.vision.has_text((345, 590, 630, 670), 'Lv', 'Level', 'Unlock'):
        for _ in range(3):                   # แตะครั้งแรกอาจแค่ปิด bubble tutorial
            c.tap(*GP_SLOTS[1], 3)
            if _gp_panel(c):
                created = True
                break
    if not created:
        c.tap(857, 508, 4)                   # EDIT แผนที่เลือกอยู่
        if not _gp_panel(c):
            c.log('Game Plan: เปิดหน้าแก้ไขไม่ได้')
            return False
    c.tap(937, 178, 1.5)                     # Mentality: Attacking
    c.tap(748, 490, 1.5)                     # Formation: ตัวแรกในกลุ่ม RECOMMENDED
    c.tap(937, 673, 3)                       # CONFIRM
    c.vision.refresh()
    done = c.vision.has_text((820, 95, 1260, 190), 'Task Complete', 'Game Plan')
    handle_rewards(c, 3)
    c.log(f'Game Plan: {"สร้างแผนช่อง 2" if created else "แก้ไขแผนเดิม"}' + (' (Kick Off: Task Complete)' if done else ''))
    return True


def try_star_signings(c: Ctx) -> bool:
    go_home(c)
    c.tap(*HOME_SIGNINGS, 7)
    _close_info(c)
    c.log('Star Signings: เปิดดูแล้ว')
    return True


ONCE_TASKS = {'game_plan': game_plan, 'star_signings': try_star_signings}


# ---------------------------------------------------------------- รับของ
QUEST_TABS_Y = (140, 250, 360, 470, 580, 690)     # แท็บไอคอนซ้ายของหน้า Quests (กิจกรรม / Season / Rivals / Link Account / FC / Achievement) แท็บล่างสุดโผล่แค่ครึ่ง (ตอนมีกิจกรรมจะมี 6 แท็บ)


def _claim_quest_list(c: Ctx) -> int:
    for _ in range(3):
        c.screen.swipe(500, 330, 500, 680, 400)
        c.wait(0.4)
    c.wait(1.5)
    n, empty = 0, 0
    for _ in range(12):
        k = claim_in(c, (700, 290, 880, 715))          # กดเฉพาะ CLAIM (ห้ามกด GO ของการผูกบัญชี)
        n += k
        if k:
            empty = 0
            continue
        empty += 1
        if empty > 2:
            break
        c.screen.swipe(500, 620, 500, 330, 700)
        c.wait(2)
    return n + claim_in(c, (905, 615, 1250, 685))      # รางวัลรวมของแท็บ (ขวาล่าง)


def claim_quests(c: Ctx) -> int:
    go_home(c)
    c.tap(*HOME_QUESTS, 6)
    handle_rewards(c, 3)
    n = 0
    for y in QUEST_TABS_Y:
        c.vision.refresh()
        if not c.vision.has_text((110, 15, 700, 60), 'Quests', 'Link', 'Account', 'Season', 'Challenge'):
            c.log('Quests: หลุดออกจากหน้า Quests -> เข้าใหม่')
            go_home(c)
            c.tap(*HOME_QUESTS, 6)
            handle_rewards(c, 3)
        c.tap(68, y, 3)
        n += _claim_quest_list(c)
    c.log(f'รับของ: Quests {n}')
    go_home(c)
    return n


def kickoff_tab_x(day: int) -> int:
    return 240 + (day - 1) * 117


def tap_kickoff_tab(c: Ctx, day: int, wait: float = 3):
    """กดแท็บ DAY ของ Kick Off (kickoff_tab_x = จุดที่อยู่ในแท็บนั้นเสมอ ไม่ว่าแท็บไหนเลือกอยู่ซึ่งจะกว้างกว่าแท็บอื่น)
    แถวแท็บยึดขอบซ้าย -> แปลงด้วย anchor_left บนเครื่องที่มี ui_inset"""
    c.tap(c.screen.anchor_left(kickoff_tab_x(day)), 130, wait)


_FRAC = re.compile(r'(\d+)\s*/\s*(\d+)')
_V1 = re.compile(r'[VIl|]\s*/?\s*(\d{1,3})')


def _parse_tasks(text: str) -> list[tuple[str, int, int]]:
    """ข้อความคอลัมน์ภารกิจ: ชื่อภารกิจ (1-2 บรรทัด) ตามด้วยบรรทัด x/y"""
    out, buf = [], []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = _FRAC.fullmatch(line) or (_FRAC.match(line) if len(line) <= 9 else None)
        v1 = _V1.fullmatch(line)           # OCR อ่าน "1/1" เป็น "V1" / "I1" / "l/1"
        if m or v1:
            x, y = (int(m.group(1)), int(m.group(2))) if m else (1, int(v1.group(1)))
            if buf:
                out.append((' '.join(buf[-2:]), x, y))
            buf = []
        elif re.search(r'[A-Za-z]{3}', line):
            buf.append(line)
    return out


def kickoff_all(c: Ctx) -> dict:
    """รับของ Kick Off ทุกวันที่ปลดล็อก + อ่านความคืบหน้าทั้ง 7 วัน"""
    go_home(c)
    tap_left_menu(c, 'ACTIVITIES')
    handle_rewards(c, 4)
    if not open_activity_tab(c, 'KICK OFF'):
        return {}
    unlocked, todo, claimed = 0, [], 0
    for d in range(1, 8):
        tap_kickoff_tab(c, d)
        for _ in range(2):
            c.screen.swipe(500, 300, 500, 650, 400)
            c.wait(0.4)
        c.wait(1.5)
        claimed += claim_in(c, (680, 220, 845, 690))
        c.vision.refresh()
        top = c.vision.read((295, 215, 690, 690), psm=6)
        locked = c.vision.has_text((880, 580, 1240, 690), 'Unlocks')
        for _ in range(2):
            c.screen.swipe(500, 650, 500, 250, 600)
            c.wait(0.4)
        c.wait(1.5)
        claimed += claim_in(c, (680, 220, 845, 690))
        if not locked:
            claimed += claim_in(c, (880, 610, 1230, 680))
            unlocked = d
        c.vision.refresh()
        bottom = c.vision.read((295, 215, 690, 690), psm=6)
        seen = set()
        # อ่านแยกบน/ล่าง แถวที่โดนตัดครึ่งจะได้ไม่จับคู่ชื่อกับตัวเลขผิดแถว
        for title, x, y in _parse_tasks(top) + _parse_tasks(bottom):
            if (title, y) in seen or 'Log in' in title:
                continue
            seen.add((title, y))
            if x < y:
                todo.append(f'D{d} {title[:28]} {x}/{y}')
    c.log(f'Kick Off: ปลดล็อกถึงวัน {unlocked}, กดรับ {claimed}, ค้าง {len(todo)} ข้อ')
    return {'kickoff_day': unlocked, 'kickoff_todo': todo, 'claimed': claimed}


def claim_everything(c: Ctx) -> dict:
    """ล็อกอิน / Tasks / Pass / จดหมาย (จาก flow.daily_claims) + Quests"""
    from .flow import daily_claims
    got = daily_claims(c)
    got['quests'] = claim_quests(c)
    return got


# ---------------------------------------------------------------- Head to Head
def _h2h_screen(v, c=None):
    # มีกรอบเขียว = tutorial บังคับกดจุดอื่นก่อน ให้ rule กรอบเขียวจัดการ
    return v.has_text((110, 30, 480, 65), 'HEAD TO HEAD') and v.has_text((960, 655, 1240, 705), 'PLAY') \
        and not ui.find_highlight(v.img)


def _h2h_count(c: Ctx):
    c.memo['h2h_played'] = False
    if not c.memo.get('h2h_counted'):
        c.memo['h2h_counted'] = True
        c.memo['h2h_done'] += 1
        c.log(f"H2H: จบแมตช์ {c.memo['h2h_done']}")


def _h2h_play(c: Ctx):
    # เห็นแมตช์เล่นอยู่ แล้วกลับมาหน้า H2H = จบแมตช์ แม้หน้าผู้เล่นยอดเยี่ยมจะไม่ขึ้น (บางแมตช์ข้ามไปหน้ารางวัลเลย)
    if c.memo.get('h2h_played'):
        _h2h_count(c)
    if c.memo['h2h_done'] >= c.memo['h2h_target']:
        c.memo['h2h_finished'] = True
        return
    import time as _t
    if _t.time() - c.memo.get('h2h_tap_at', 0) < 30:     # กำลังหาคู่ อย่ากดซ้ำ (อาจไปยกเลิกการค้นหา)
        c.wait(3)
        return
    c.memo['h2h_tap_at'] = _t.time()
    c.log(f"H2H: เริ่มแมตช์ที่ {c.memo['h2h_done'] + 1}/{c.memo['h2h_target']}")
    c.memo['h2h_counted'] = False
    c.tap(1099, 680, 8)


def _h2h_motm(c: Ctx):
    _h2h_count(c)
    c.tap(640, 657, 5)


def _h2h_wait_match(c: Ctx):
    c.memo['h2h_played'] = True
    c.wait(10)


def _h2h_disconnect(c: Ctx):
    # แมตช์ที่เน็ตหลุดไม่นับเป็นแมตช์ที่เล่นจบ (กลับมาหน้า H2H แล้วจะเริ่มแมตช์ใหม่แทน)
    if c.memo.get('h2h_played'):
        c.log(f"H2H: แมตช์ที่ {c.memo['h2h_done'] + 1} เน็ตหลุด ไม่นับ")
    c.memo['h2h_played'] = False
    close_disconnect(c)


def _pill(*words):
    def chk(v, c):
        c.memo['pill'] = ui.pill_with(v, *words)
        return bool(c.memo['pill'])
    return chk


H2H_RULES = [
    Rule('H2H ครบแล้ว', lambda v, c: c.memo.get('h2h_finished', False), done=True),
    Rule('เน็ตหลุด -> OK', is_disconnected, _h2h_disconnect, max_repeat=20),
    UNDERWAY_RULE,
    Rule('หน้า Head to Head -> PLAY', _h2h_screen, _h2h_play),
    Rule('กำลังหาคู่แข่ง', lambda v, c: v.has_text((240, 160, 400, 200), 'Searching')
         or v.has_text((880, 60, 1050, 90), 'Opponent found'), lambda c: c.wait(4), max_repeat=90),
    Rule('ห้องรอ -> READY', lambda v, c: v.has_text((480, 590, 800, 640), 'READY'), lambda c: c.tap(640, 612, 5)),
    Rule('แมตช์กำลังเล่น (AUTO)', _match_running, _h2h_wait_match, max_repeat=150),
    Rule('จบแมตช์ (FULLTIME)', lambda v, c: v.has_text((440, 645, 840, 680), 'FULLTIME'), lambda c: c.wait(5)),
    Rule('ผู้เล่นยอดเยี่ยม -> แตะ', lambda v, c: v.has_text((440, 640, 840, 675), 'TAP TO CONTINUE')
         and not v.has_text((440, 40, 840, 110), 'AMATEUR', 'SEMI', 'PRO', 'WORLD'), _h2h_motm),
    Rule('ปุ่มเขียว', _pill(*REWARD_WORDS, 'OK'), lambda c: c.tap(*c.memo['pill'], 3)),
    Rule('โค้ชพูด', lambda v, c: bool(ui.tutor_bubble(v)), lambda c: c.tap(*ui.tutor_bubble(c.vision), 2)),
    Rule('ดาว/อันดับ -> แตะ', lambda v, c: v.has_text((440, 670, 840, 710), 'TAP TO CONTINUE')
         or v.has_text((510, 455, 770, 490), 'MATCH REWARDS'),
         lambda c: c.tap(640, 690, 4)),          # "TAP TO CONTINUE" อยู่ล่างสุด
    Rule('popup -> X', lambda v, c: bool(ui.find_close_x(v)), lambda c: c.tap(*ui.find_close_x(c.vision), 3)),
    Rule('Leaderboard -> ย้อนกลับ', lambda v, c: v.has_text((110, 25, 490, 65), 'LEADERBOARD'), lambda c: c.tap(62, 37, 4)),
    Rule('หน้า PLAY -> การ์ด Head to Head', lambda v, c: v.has_text((110, 15, 270, 60), 'PLAY')
         and v.has_text((345, 135, 630, 175), 'HEAD TO HEAD'), lambda c: c.tap(486, 360, 8)),
    Rule('กรอบเขียว (tutorial)', lambda v, c: bool(ui.find_highlight(v.img)),
         lambda c: c.tap(*(lambda h: (h[0] + h[2] // 2, h[1] + h[3] // 2))(ui.find_highlight(c.vision.img)), 4)),
]


def _goto_h2h(c: Ctx):
    go_home(c)
    c.tap(*HOME_PLAY, 6)
    handle_rewards(c, 3)
    c.tap(418, 675, 4)           # แท็บ DIVISION RIVALS
    handle_rewards(c, 2)
    c.tap(486, 360, 8)           # การ์ด HEAD TO HEAD
    handle_rewards(c, 4)         # หน้า Welcome to Rivals (CONTINUE) / โค้ชพูด ตอนเข้าครั้งแรก


def play_h2h(c: Ctx, matches: int = 5) -> int:
    if matches <= 0:
        return 0
    c.vision.refresh()
    here = c.vision.has_text((110, 30, 480, 65), 'HEAD TO HEAD')
    if not here and not h2h_forced(c.vision):     # อยู่หน้า H2H หรือ tutorial บังคับอยู่แล้ว ไม่ต้องเดินไปเอง
        _goto_h2h(c)
    c.memo.update(h2h_done=0, h2h_target=matches, h2h_finished=False, h2h_played=False)

    def idle(cc: Ctx, idle_for: float):
        if idle_for > 90 and not cc.game.is_running():
            raise FlowTimeout('เกมปิดระหว่าง H2H')
        if idle_for > 20:
            if is_home(cc.vision):   # หลุดกลับมาหน้าหลัก (popup/แบนเนอร์บังตอนเดินเข้า) -> เดินเข้า H2H ใหม่
                cc.log('H2H: อยู่หน้าหลัก -> เข้า H2H ใหม่')
                _goto_h2h(cc)
            else:                    # หน้าที่ไม่รู้จัก -> ย้อนกลับ (ปุ่มลูกศรมุมซ้ายบน)
                cc.tap(62, 37, 4)
    try:
        run_rules(c, H2H_RULES, timeout=matches * 900 + 300, idle=idle, interval=2)
    except FlowTimeout as e:
        c.log(f'H2H หยุดก่อนครบ: {e}')
    done = c.memo['h2h_done']
    c.log(f'H2H: เล่นไป {done} แมตช์')
    go_home(c)
    return done


# ---------------------------------------------------------------- Manager Mode
# เกมแข่งเองทั้งแมตช์ (เราเป็นผู้จัดการ) ~7 นาที/แมตช์, นับภารกิจยิงประตู Kick Off + Daily Task "Score Goals"
# รางวัลแมตช์รายวัน 5 ครั้ง (อ่านจาก AUTO MATCH SETTINGS "(x / 5)")
# กด PLAY = เล่น 1 แมตช์ / กด AUTO = เล่นต่อเองมีนับถอยหลัง 10 วิ (COUNTDOWN -> CANCEL) บอทใช้ PLAY เท่านั้น
def _mm_screen(v, c=None):
    return v.has_text((110, 30, 540, 65), 'MANAGER MODE') and v.has_text((960, 655, 1240, 705), 'PLAY') \
        and not v.has_text((375, 190, 640, 235), 'COUNTDOWN') and not ui.find_highlight(v.img)


def _mm_play(c: Ctx):
    if c.memo['mm_done'] >= c.memo['mm_target']:
        c.memo['mm_finished'] = True
        return
    import time as _t
    if _t.time() - c.memo.get('mm_tap_at', 0) < 30:
        c.wait(3)
        return
    c.memo['mm_tap_at'] = _t.time()
    c.memo['mm_counted'] = False
    c.log(f"Manager: เริ่มแมตช์ที่ {c.memo['mm_done'] + 1}/{c.memo['mm_target']}")
    c.tap(1100, 679, 8)


def _mm_stats(c: Ctx):
    if not c.memo.get('mm_counted'):
        c.memo['mm_counted'] = True
        c.memo['mm_done'] += 1
        c.log(f"Manager: จบแมตช์ {c.memo['mm_done']}")
    c.tap(950, 648, 5)


def _mm_running(v, c):
    return ui.has_clock(v, (500, 20, 640, 70)) or v.has_text((900, 30, 1060, 62), 'CONTROL') or _match_running(v, c)


MM_RULES = [
    Rule('Manager ครบแล้ว', lambda v, c: c.memo.get('mm_finished', False), done=True),
    DISCONNECT_RULE,
    UNDERWAY_RULE,
    Rule('นับถอยหลัง auto -> CANCEL', lambda v, c: v.has_text((375, 190, 640, 235), 'COUNTDOWN'),
         lambda c: c.tap(640, 508, 3)),
    Rule('หน้า Manager Mode -> PLAY', _mm_screen, _mm_play),
    Rule('โหลด/หน้าพบคู่แข่ง', lambda v, c: v.has_text((40, 640, 600, 700), 'Connecting', 'Loading')
         or v.has_text((500, 60, 780, 95), 'MANAGER MODE'), lambda c: c.wait(4), max_repeat=60),
    Rule('แมตช์กำลังเล่น', _mm_running, lambda c: c.wait(10), max_repeat=150),
    Rule('สรุปผลแมตช์ -> CONTINUE', lambda v, c: v.has_text((150, 625, 680, 675), 'ADD FRIEND')
         and v.has_text((690, 625, 1215, 675), 'CONTINUE'), _mm_stats),
    Rule('แพ็ค REVEAL/CONTINUE', lambda v, c: v.has_text((960, 655, 1270, 710), 'REVEAL', 'CONTINUE'),
         lambda c: c.tap(1116, 683, 4)),
    Rule('ปุ่มเขียว', _pill(*REWARD_WORDS, 'OK'), lambda c: c.tap(*c.memo['pill'], 3)),
    Rule('โค้ชพูด', lambda v, c: bool(ui.tutor_bubble(v)), lambda c: c.tap(*ui.tutor_bubble(c.vision), 2)),
    Rule('ดาว/อันดับ -> แตะ', lambda v, c: v.has_text((440, 640, 840, 710), 'TAP TO CONTINUE', 'TAP TO OPEN')
         or v.has_text((60, 495, 420, 535), 'Match'), lambda c: c.tap(640, 620, 4)),
    Rule('popup -> X', lambda v, c: bool(ui.find_close_x(v)), lambda c: c.tap(*ui.find_close_x(c.vision), 3)),
    Rule('หน้า PLAY -> การ์ด Manager Mode', lambda v, c: v.has_text((110, 15, 270, 60), 'PLAY')
         and v.has_text((660, 135, 940, 175), 'MANAGER'), lambda c: c.tap(800, 360, 8)),
    Rule('กรอบเขียว (tutorial)', lambda v, c: bool(ui.find_highlight(v.img)),
         lambda c: c.tap(*(lambda h: (h[0] + h[2] // 2, h[1] + h[3] // 2))(ui.find_highlight(c.vision.img)), 4)),
]


def _goto_mm(c: Ctx):
    go_home(c)
    c.tap(*HOME_PLAY, 6)
    handle_rewards(c, 3)
    c.tap(418, 675, 4)           # แท็บ DIVISION RIVALS
    handle_rewards(c, 2)
    c.tap(800, 360, 8)           # การ์ด MANAGER MODE
    handle_rewards(c, 4)


def mm_rewards_left(c: Ctx) -> int | None:
    """จำนวนรางวัลแมตช์รายวันที่เหลือ (อ่านจาก AUTO MATCH SETTINGS) ต้องอยู่หน้า Manager Mode; อ่านไม่ได้ -> None"""
    c.tap(875, 679, 3)           # ปุ่ม AUTO (เปิดหน้าตั้งค่า ยังไม่เริ่ม)
    c.vision.refresh()
    left = None
    if c.vision.has_text((200, 40, 800, 80), 'AUTO MATCH'):
        m = re.search(r'(\d+)\s*/\s*(\d+)', c.vision.read((200, 160, 640, 205)))
        if m:
            left = max(0, int(m.group(2)) - int(m.group(1)))
        c.tap(1044, 59, 2)       # X ปิด (ห้ามกด SAVE & START)
    return left


def play_manager(c: Ctx, matches: int = 5) -> int:
    if matches <= 0 or c.memo.get('mm_capped'):
        return 0
    c.vision.refresh()
    if not _mm_screen(c.vision):
        _goto_mm(c)
        c.vision.refresh()
    if not _mm_screen(c.vision):
        c.log('Manager: เข้าหน้า Manager Mode ไม่ได้')
        go_home(c)
        return 0
    left = mm_rewards_left(c)
    c.log(f'Manager: รางวัลรายวันเหลือ {left}')
    if left is not None:
        if left <= 0:
            c.memo['mm_capped'] = True
            go_home(c)
            return 0
        matches = min(matches, left)
    c.memo.update(mm_done=0, mm_target=matches, mm_finished=False)

    def idle(cc: Ctx, idle_for: float):
        if idle_for > 90 and not cc.game.is_running():
            raise FlowTimeout('เกมปิดระหว่าง Manager Mode')
        if idle_for > 20:
            if is_home(cc.vision):
                cc.log('Manager: อยู่หน้าหลัก -> เข้าใหม่')
                _goto_mm(cc)
            else:
                cc.tap(62, 37, 4)
    try:
        run_rules(c, MM_RULES, timeout=matches * 900 + 300, idle=idle, interval=2)
    except FlowTimeout as e:
        c.log(f'Manager หยุดก่อนครบ: {e}')
    done = c.memo['mm_done']
    if left is not None and done >= left:
        c.memo['mm_capped'] = True
    c.log(f'Manager: เล่นไป {done} แมตช์')
    go_home(c)
    return done


def play_matches(c: Ctx, n: int) -> int:
    """เล่นแมตช์ตามลำดับโหมดใน config 'match_modes' (ค่าเริ่ม: Manager Mode จนรางวัลรายวันครบ แล้วต่อ H2H)"""
    got = 0
    for mode in c.cfg.get('match_modes', ['manager', 'h2h']):
        if got >= n:
            break
        if mode == 'manager':
            got += play_manager(c, n - got)
        elif mode == 'h2h':
            got += play_h2h(c, n - got)
    return got


# ---------------------------------------------------------------- Gauntlet
# ยังหาโหมด Gauntlet ไม่เจอในบัญชีเลเวล 8 (ดูแล้ว: PLAY > RECOMMENDED / DIVISION RIVALS (VS Attack, H2H, Manager Mode,
# Quick Match, Rewards) / LIVE EVENTS (Rivals, Shapeshifters, Signature Archive) / CHRONICLES (A Nation's Story) /
# FOOTBALL CENTRE (UCL Dream V, Showdown, ...) / Handbook / Kick Off chapter) -> น่าจะเปิดพร้อม Kick Off วันที่ 7
# จึงหาแบบไม่ผูกตำแหน่ง: (1) ปุ่ม GO ของแถว "Gauntlet" ใน Kick Off วัน 7  (2) อ่านชื่อการ์ดทุกแท็บของหน้า PLAY
PLAY_TABS_X = (139, 418, 697, 975, 1200)


def _find_gauntlet_kickoff(c: Ctx) -> bool:
    go_home(c)
    tap_left_menu(c, 'ACTIVITIES')
    handle_rewards(c, 3)
    if not open_activity_tab(c, 'KICK OFF'):
        return False
    tap_kickoff_tab(c, 7)
    for _ in range(3):
        c.vision.refresh()
        for (x, y, w, h) in ui.find_pills(c.vision.img):
            cx, cy = x + w // 2, y + h // 2
            if 680 <= cx <= 845 and 220 <= cy <= 690 and c.vision.has_text((x, y, x + w, y + h), 'GO', psm=7) \
                    and c.vision.has_text((295, max(215, cy - 90), 690, min(690, cy + 40)), 'Gauntlet'):
                c.tap(cx, cy, 7)
                return True
        c.screen.swipe(500, 650, 500, 300, 600)
        c.wait(1.5)
    return False


def _find_gauntlet_play(c: Ctx) -> bool:
    go_home(c)
    c.tap(*HOME_PLAY, 6)
    handle_rewards(c, 3)
    for tx in PLAY_TABS_X:
        c.tap(tx, 675, 3)
        for _ in range(4):
            c.vision.refresh()
            for x0 in range(80, 1200, 300):     # ชื่อการ์ดอยู่แถบล่างของการ์ด / หัวการ์ด
                for box in ((x0, 500, x0 + 320, 550), (x0, 135, x0 + 320, 172)):
                    if c.vision.has_text(box, 'GAUNTLET'):
                        c.tap(x0 + 160, 330, 8)
                        return True
            c.screen.swipe(1100, 330, 300, 330, 600)
            c.wait(2)
            c.vision.refresh()
            if not c.vision.has_text((110, 15, 270, 60), 'PLAY'):     # หน้านี้เลื่อนไม่ได้ swipe กลายเป็นกดการ์ด -> ย้อนกลับ
                c.tap(62, 37, 4)
                handle_rewards(c, 2)
                break
    return False


def _gauntlet_play_btn(v, c):
    if not v.has_text((110, 10, 700, 70), 'GAUNTLET') or ui.find_highlight(v.img):
        return False
    c.memo['pill'] = ui.pill_with(v, 'PLAY', 'START', 'NEXT MATCH', region=(600, 560, 1280, 720))
    return bool(c.memo['pill'])


def _gauntlet_start(c: Ctx):
    if c.memo.get('g_started'):            # เล่นจบ 1 แมตช์แล้วกลับมาหน้า Gauntlet -> จบ
        c.memo['g_finished'] = True
        return
    c.memo['g_started'] = True
    c.log('Gauntlet: เริ่มแมตช์')
    c.tap(*c.memo['pill'], 8)


GAUNTLET_RULES = [
    Rule('Gauntlet จบแล้ว', lambda v, c: c.memo.get('g_finished', False), done=True),
    DISCONNECT_RULE,
    UNDERWAY_RULE,
    Rule('หน้า Gauntlet -> PLAY', _gauntlet_play_btn, _gauntlet_start),
    Rule('แมตช์กำลังเล่น (AUTO)', _match_running, lambda c: c.wait(10), max_repeat=150),
    Rule('จบแมตช์ (FULLTIME)', lambda v, c: v.has_text((440, 645, 840, 680), 'FULLTIME'), lambda c: c.wait(5)),
    Rule('TAP TO CONTINUE', lambda v, c: v.has_text((440, 630, 840, 710), 'TAP TO CONTINUE'), lambda c: c.tap(640, 680, 4)),
    Rule('ห้องรอ -> READY', lambda v, c: v.has_text((480, 590, 800, 640), 'READY'), lambda c: c.tap(640, 612, 5)),
    Rule('ปุ่มเขียว', _pill(*REWARD_WORDS, 'OK', 'SKIP'), lambda c: c.tap(*c.memo['pill'], 3)),
    Rule('โค้ชพูด', lambda v, c: bool(ui.tutor_bubble(v)), lambda c: c.tap(*ui.tutor_bubble(c.vision), 2)),
    Rule('popup -> X', lambda v, c: bool(ui.find_close_x(v)), lambda c: c.tap(*ui.find_close_x(c.vision), 3)),
    Rule('กรอบเขียว (tutorial)', lambda v, c: bool(ui.find_highlight(v.img)),
         lambda c: c.tap(*(lambda h: (h[0] + h[2] // 2, h[1] + h[3] // 2))(ui.find_highlight(c.vision.img)), 4)),
]


def play_gauntlet(c: Ctx) -> bool:
    """เล่น Gauntlet 1 แมตช์ (AUTO) สำหรับภารกิจ Kick Off วัน 7 ถ้ายังไม่เปิด/หาไม่เจอ คืน False แล้ว log ไว้"""
    found = _find_gauntlet_kickoff(c) or _find_gauntlet_play(c)
    if not found:
        c.log('Gauntlet: ยังไม่เจอโหมด (น่าจะเปิดพร้อม Kick Off วันที่ 7 / ต้องเลเวลสูงขึ้น) -> ข้าม')
        go_home(c)
        return False
    handle_rewards(c, 4)
    c.vision.refresh()
    if c.vision.has_text((200, 200, 1080, 520), 'Unlock', 'Locked', 'Reach Level', 'Requires'):
        c.log(f"Gauntlet: ล็อกอยู่ ({' '.join(c.vision.read((200, 200, 1080, 520)).split())[:120]})")
        go_home(c)
        return False
    c.memo.update(g_started=False, g_finished=False)

    def idle(cc: Ctx, idle_for: float):
        if idle_for > 60:
            raise FlowTimeout('Gauntlet: หน้าไม่รู้จัก')
    ok = False
    try:
        run_rules(c, GAUNTLET_RULES, timeout=1200, idle=idle, interval=2)
        ok = True
    except FlowTimeout as e:
        c.log(f'Gauntlet หยุด: {e}')
        ok = bool(c.memo.get('g_started'))
    c.log(f'Gauntlet: {"เล่นแล้ว" if ok else "เล่นไม่ได้"}')
    go_home(c)
    return ok


# ---------------------------------------------------------------- รวม
_TODO = re.compile(r'^D(\d)\s+(.*?)\s+(\d+)/(\d+)$')


def _todo_items(todo: list[str], max_day: int = 7) -> list[tuple[int, str, int, int]]:
    """'D3 Score 10 Goals in Any Mode 7/10' -> (3, 'score 10 goals in any mode', 7, 10) เฉพาะวัน <= max_day"""
    out = []
    for t in todo:
        m = _TODO.match(t.strip())
        if m and int(m.group(1)) <= max_day:
            out.append((int(m.group(1)), m.group(2).lower(), int(m.group(3)), int(m.group(4))))
    return out


def _match_need(items) -> int:
    """ประมาณจำนวนแมตช์ H2H ที่ยังต้องเล่น จากภารกิจยิงประตู / เล่นแมตช์ (AUTO ยิงได้ราว 2 ลูกต่อแมตช์)"""
    need = 0
    for d, t, x, y in items:
        rem = max(0, y - x)
        if 'gauntlet' in t or 'vs attack' in t:     # โหมดอื่น เล่น Manager/H2H ไม่ช่วย
            continue
        if d == 0 and 'skill game' in t:   # Daily Task "Complete a Skill Game or Match" นับเฉพาะ Live Event Rivals (ปุ่ม GO พาไป) H2H ไม่นับ
            continue
        if 'goal' in t and 'score' in t:
            need = max(need, -(-rem // 2))
        elif ('match' in t or 'skill game' in t) and any(w in t for w in ('play', 'complete', 'win')):
            need = max(need, rem)
    return need


def _daily_task_items(c: Ctx) -> list[tuple[int, str, int, int]]:
    """Daily Tasks ของวันนี้ (อ่านตอน claim_daily_tasks) ในรูปเดียวกับ _todo_items (day=0)"""
    out = []
    for t in c.memo.get('daily_tasks_todo', []):
        m = re.match(r'^(.*?)\s+(\d+)/(\d+)$', t)
        if m:
            out.append((0, m.group(1).lower(), int(m.group(2)), int(m.group(3))))
    return out


def read_daily_tasks(c: Ctx) -> list:
    go_home(c)
    tap_left_menu(c, 'ACTIVITIES')
    handle_rewards(c, 3)
    if open_activity_tab(c, 'TASKS'):
        from .flow import claim_daily_tasks
        claim_daily_tasks(c)
    return _daily_task_items(c)


def _do_side_tasks(c: Ctx, items, done: set):
    """ภารกิจที่ไม่ใช่การเล่นแมตช์: Train / Rank Up / Game Plan / Star Signings / Gauntlet (ทำครั้งเดียวต่อ session)"""
    text = ' | '.join(t for _, t, _, _ in items)
    jobs = (('train', 'train', train_one), ('rank up', 'rank up', rank_up_one), ('game plan', 'game plan', game_plan),
            ('star signings', 'star signings', try_star_signings), ('gauntlet', 'gauntlet', play_gauntlet))
    for key, word, fn in jobs:
        if word in text and key not in done:
            done.add(key)
            try:
                fn(c)
            except FlowTimeout as e:
                c.log(f'{key}: {e}')


def final_claims(c: Ctx) -> dict:
    """รับของทั้งหมดรอบเดียวตอนท้าย: Login(+สะสม) / Kick Off / Tasks ทุก Day / Featured / Star Pass / Inbox 2 แท็บ / Quests"""
    got = claim_everything(c)
    c.log(f'รับของรอบสุดท้าย: {got}')
    return got


def session(c: Ctx, state: dict, matches: int = 5, pre: bool = True, mode: str = 'daily',
            max_matches: int = 40) -> dict:
    """ทำงานของวันนี้ คืน dict ที่จะอัปเดตลงสถานะบัญชี

    mode='daily' : เล่น H2H อย่างน้อย `matches` แมตช์ แล้วเล่น/ทำต่อจนภารกิจ Kick Off ของวันที่ปลดล็อกแล้ว
                   (D <= kickoff_day) + Daily Tasks วันนี้ครบ (ไม่เกิน max_matches)
    mode='all'   : เหมือน daily แต่ไล่ให้ครบทั้ง 7 วัน (ภารกิจของวันที่ยังล็อกก็นับความคืบหน้าได้)
    mode='claim' : รับของอย่างเดียว ไม่เล่นแมตช์
    ลำดับ: (tutorial บังคับ H2H) -> Kick Off (รับ voucher + อ่านภารกิจ) -> Draft/Auto Build -> งานเสริม -> H2H วน
           -> รับของทั้งหมดรอบเดียวตอนท้าย -> Draft ซ้ำถ้ามี voucher ใหม่ -> อ่าน Kick Off ล่าสุด
    คืน kickoff_day, kickoff_todo, h2h_total, day_done, all_done"""
    played = 0
    c.vision.refresh()
    if mode != 'claim' and h2h_forced(c.vision):     # tutorial บังคับเล่น H2H ก่อน (กดอย่างอื่นไม่ได้จนกว่าจะเล่น)
        c.log('tutorial บังคับ H2H -> เล่นก่อน')
        played = play_h2h(c, max(1, matches))
    ko = {}
    if mode != 'claim':
        # รับของรอบเล็กตอนต้น: เฉพาะ Kick Off (ได้ Draft voucher มาใช้ก่อนลงแข่ง) + อ่านภารกิจที่ค้าง
        ko = kickoff_all(c) if pre else {}
        if pre:
            draft_all(c)
            auto_build(c)
            train_one(c)                    # ภารกิจ Train + Achievement Training Master
        day = ko.get('kickoff_day', state.get('kickoff_day', 0)) or 1
        todo = ko.get('kickoff_todo', state.get('kickoff_todo', []))
        scope = 7 if mode == 'all' else day
        items = _todo_items(todo, scope) + (read_daily_tasks(c) if mode == 'daily' else [])
        side_done: set = {'train'} if pre else set()
        if pre:
            _do_side_tasks(c, items, side_done)
        target = max(0, matches - played)
        last_need, stall = None, 0
        while played < max_matches:
            mneed = _match_need(items)
            if target <= 0 and last_need is not None:
                stall = stall + 1 if mneed >= last_need else 0
                if stall >= 2:             # เล่นไป 2 รอบแล้วภารกิจแมตช์ไม่ขยับ (เช่นนับเฉพาะโหมดอื่น) -> เลิก
                    c.log(f'[{mode}] ภารกิจแมตช์ไม่ขยับ -> หยุด')
                    break
            last_need = mneed if target <= 0 else None
            need = max(target, mneed)
            if need <= 0:
                break
            batch = min(need, 5, max_matches - played)
            c.log(f'[{mode}] เล่นแมตช์อีก {batch} (ประมาณว่าต้องการ {need}, เล่นแล้ว {played}/{max_matches})')
            got = play_matches(c, batch)
            played += got
            target = max(0, target - got)
            if got == 0:
                c.log('เล่นแมตช์ไม่ได้ -> หยุดวน')
                break
            if target > 0:                 # ยังไม่ครบขั้นต่ำ ไม่ต้องเสียเวลาอ่านภารกิจ
                continue
            ko = kickoff_all(c)            # อ่านความคืบหน้าใหม่ (รับของ Kick Off ไปด้วย)
            todo = ko.get('kickoff_todo', todo)
            items = _todo_items(todo, scope) + (read_daily_tasks(c) if mode == 'daily' else [])
            _do_side_tasks(c, items, side_done)       # ภารกิจใหม่ที่เพิ่งปลดล็อก (เช่น Rank Up ของวันถัดไป)
    # ---- รับของทั้งหมดรอบเดียวตอนท้าย (ก่อนเซฟ)
    final_claims(c)
    if draft_all(c):
        auto_build(c)
    ko = kickoff_all(c) or ko
    if ko.get('claimed') and draft_all(c):           # Kick Off เพิ่งให้ voucher เพิ่ม
        auto_build(c)
    go_home(c)
    day = ko.get('kickoff_day', state.get('kickoff_day', 0))
    todo = ko.get('kickoff_todo', state.get('kickoff_todo', []))
    daily_left = _daily_task_items(c)
    return {'kickoff_day': day,
            'kickoff_todo': todo,
            'h2h_total': state.get('h2h_total', 0) + played,
            'day_done': not _todo_items(todo, day) and not daily_left,
            'all_done': not _todo_items(todo, 7)}
