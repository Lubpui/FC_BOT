"""งานของ emu แต่ละตัว รันเป็น thread (ไม่ใช่ process แบบของเดิม จึงกิน RAM น้อยกว่ามาก)

โหมด:
- new      : สร้างบัญชี guest ใหม่ เล่น tutorial ช่วงแรก แล้วเก็บเป็น .fcsave ในโฟลเดอร์ output (วนไปเรื่อยๆ)
- daily    : หยิบบัญชีตามลำดับคิว (input + output) -> เข้าเกม -> งานตามแบบเล่น -> เซฟลง output (ลบจาก input)
- dong     : โหลดดอง ทุกบัญชีวันละครั้ง -> รับของ -> (สุ่ม Draft ถ้าติ๊ก gacha_enabled) -> เซฟทับที่เดิม -> บัญชีถัดไป
             สุ่มได้นักเตะใน gacha_wanted ชื่อจะไปอยู่หน้าชื่อไฟล์ (core/gacha.py)

แบบเล่น (play_style ฝังในสถานะบัญชี ตั้งครั้งแรกที่บัญชีถูกเล่น):
- all   : รอบแรกเล่นจนภารกิจ Kick Off ครบ (tasks.session mode='all') วันต่อๆ ไปรับของอย่างเดียว ('claim')
- daily : เล่น H2H วันละ 5 นัด + งานรายวัน ('daily')
"""
from __future__ import annotations

import datetime as dt
import inspect
import tempfile
import threading
import traceback
from pathlib import Path
from queue import Queue

from . import savefile
from .accounts import file_label, STYLES, AccountStore
from .adb import Adb, AdbError
from .density import DensityGuard
from .game import Game
from .flow import Ctx, FlowTimeout, Stopped, first_run, reach_home, tutorial_rest
from . import gacha, tasks

MODES = {
    'new': 'สร้างบัญชีใหม่ (รอบแรก)',
    'daily': 'ฟาร์มบัญชีเดิม (โหลดทีละไฟล์)',
    'dong': 'โหลดดอง (รับของ/สุ่ม)',
}


def _session_takes_mode() -> bool:
    try:
        return 'mode' in inspect.signature(tasks.session).parameters
    except (TypeError, ValueError):
        return False


MAX_ERRORS = 5     # error ติดกันกี่รอบถึงจะยอมหยุด emu นั้น

MODE_SHORT = {'all': 'เล่นจนครบ', 'daily': 'รายวัน', 'claim': 'รับของ'}


class DeviceWorker:
    def __init__(self, serial: str, cfg: dict, store: AccountStore, events: Queue):
        self.serial = serial
        self.cfg = cfg
        self.store = store
        self.events = events
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.mode = 'new'
        self.style = cfg.get('play_style', 'daily')     # แบบเล่นที่เลือกใน GUI (ใช้กับบัญชีที่ยังไม่มี play_style)
        self.current = ''

    # ---------- สื่อสารกับ GUI ----------
    def log(self, msg: str):
        self.events.put(('log', self.serial, msg))

    def status(self, msg: str, color: str = 'info'):
        self.events.put(('status', self.serial, msg, color))

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self, mode: str, style: str | None = None):
        if self.running:
            return
        self.mode = mode
        if style in STYLES:
            self.style = style
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._main, daemon=True, name=f'worker-{self.serial}')
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    # ---------- ตัวงาน ----------
    def _ctx(self) -> Ctx:
        return Ctx(self.serial, self.cfg, log=self.log, stop=self.stop_event)

    def _apply_density(self) -> DensityGuard:
        """ตั้ง density ให้ตรงกับที่จูนพิกัดไว้ (config device_density) เปลี่ยนจริงแล้วเกมเปิดค้าง = ปิดเกมก่อน
        จะได้วาด UI ตาม density ใหม่ตอนเปิดรอบถัดไป"""
        guard = DensityGuard(Adb(self.serial), self.cfg)
        if guard.apply():
            self.log(f'ตั้ง {guard.describe()} (คืนค่าเดิมตอนหยุด)')
            game = Game(guard.adb, self.cfg['package'])
            if game.is_running():
                game.stop()
        return guard

    def _main(self):
        self.status('กำลังทำงาน', 'run')
        density = None
        try:
            density = self._apply_density()
            errors = 0
            while not self.stop_event.is_set():
                try:
                    ok = {'new': self._one_new, 'dong': self._one_dong}.get(self.mode, self._one_daily)()
                    errors = 0
                except Stopped:
                    raise
                except Exception as e:
                    # error ชั่วคราว (adb หลุด/ภาพเสีย) ไม่ควรทำให้ emu หยุดถาวร: ปิดเกม พักแล้วเริ่มบัญชีถัดไปใหม่
                    errors += 1
                    self.log(f'ผิดพลาด ({errors}/{MAX_ERRORS}): {e}\n{traceback.format_exc()}')
                    if self.current:
                        self.store.release(self.current)
                        self.current = ''
                    if errors >= MAX_ERRORS:
                        self.status('error', 'err')
                        return
                    self.status(f'ผิดพลาด รอเริ่มใหม่ ({errors}/{MAX_ERRORS})', 'err')
                    try:
                        Game(Adb(self.serial), self.cfg['package']).stop()
                    except Exception:
                        pass
                    if self.stop_event.wait(30):
                        break
                    self.status('กำลังทำงาน', 'run')
                    continue
                if ok is None:      # ไม่มีงานเหลือ
                    break
        except Stopped:
            pass
        except Exception as e:
            self.log(f'ผิดพลาด: {e}\n{traceback.format_exc()}')
            self.status('error', 'err')
            return
        finally:
            if self.current:
                self.store.release(self.current)
                self.current = ''
            if density is not None and density.saved is not None:
                try:
                    Game(density.adb, self.cfg['package']).stop()   # เกมยังวาดด้วย density ของบอท ปิดก่อนคืนค่า
                    density.restore()
                    self.log('คืน density เดิมแล้ว')
                except AdbError as e:
                    self.log(f'คืน density ไม่สำเร็จ: {e}')
        self.status('หยุดแล้ว', 'idle')

    def _backup_to(self, ctx: Ctx, name: str, stage: str, done: bool = False, stop: bool | None = None, **fields):
        """เซฟบัญชีกลับเป็น .fcsave โดยฝังสถานะไว้ในไฟล์ด้วย ก็อปไฟล์ไปเครื่องอื่นสถานะก็ตามไป
        done=True = เล่นจบรอบแล้ว -> ไฟล์ไปอยู่ output และลบจาก input"""
        # ปิดเกมเฉพาะตอนเซฟสุดท้าย (done) ไฟล์บัญชีไม่เปลี่ยนระหว่างเล่น เซฟกลางทางจึงไม่ต้องปิด/โหลดเกมใหม่
        if stop if stop is not None else done:
            ctx.game.stop()
        state = {k: v for k, v in self.store.state(name).items() if k != 'updated'}
        state.update(fields, stage=stage)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_file = Path(tmp) / f'{name}.fcsave'
            savefile.backup(ctx.adb, self.cfg['package'], tmp_file, self.cfg['save_paths'],
                            self.cfg.get('save_exclude'), extra_meta={'account': name, 'state': state})
            self.store.store(name, tmp_file, done=done, label=file_label(state))
        self.store.update(name, **state)

    def _one_new(self):
        ctx = self._ctx()
        if ctx.game.google_accounts():
            self.log('⚠ emu นี้มีบัญชี Google: เกมจะล็อกอิน Play Games เองและได้บัญชีเดิม '
                     'ลบบัญชี Google ออกก่อน (ตั้งค่า > Passwords & accounts)')
            return None
        name = self.store.new_name(self.serial)
        self.store.claim(name, self.serial)
        self.current = name
        self.status(f'สร้างบัญชี {name}', 'run')
        self.log(f'== เริ่มบัญชีใหม่ {name}')
        savefile.wipe_account(ctx.adb, self.cfg['package'], self.cfg['save_paths'])
        ctx.game.launch()
        try:
            end = first_run(ctx)
        except FlowTimeout as e:
            self.log(f'รอบแรกไม่จบ: {e} (เก็บเซฟไว้ก่อน)')
            self._backup_to(ctx, name, 'first_run_failed', note=str(e))
            self.store.release(name)
            self.current = ''
            return True
        self.log(f'จบช่วงฝึก: {end}')
        if not ctx.memo.get('signin_seen'):
            # เกมไม่ถามวิธีล็อกอิน = ล็อกอินอัตโนมัติ (เช่น Google Play Games) ได้บัญชีเดิมกลับมา ไม่ใช่บัญชีใหม่
            self.log('⚠ เกมไม่ถามวิธีล็อกอิน: น่าจะล็อกอิน Google Play Games อัตโนมัติ ได้บัญชีเดิม (ไม่เก็บ) หยุดโหมดนี้')
            ctx.game.stop()
            self.store.release(name)
            self.current = ''
            return None
        today = dt.date.today().isoformat()
        self._backup_to(ctx, name, 'kickoff_done', created=today, play_style=self.style)   # เซฟไว้ก่อน เผื่อขั้นต่อไปพัง
        try:
            tutorial_rest(ctx)                  # เกมยังเปิดอยู่ เล่นต่อจากหน้าเดิมได้เลย
            self._backup_to(ctx, name, 'tutorial_done')
            self._session(ctx, name, mode='all' if self.style == 'all' else 'daily')
        except (FlowTimeout, AdbError) as e:
            self.log(f'tutorial/งานวันแรกไม่จบ: {e}')
            fails = self.store.state(name).get('fails', 0) + 1
            try:
                self._backup_to(ctx, name, self.store.state(name).get('stage', 'kickoff_done'), note=str(e)[:80],
                                fails=fails)
            except AdbError:
                self.store.update(name, note=str(e)[:80], fails=fails)
        self.store.release(name)
        self.current = ''
        self.log(f'เก็บบัญชี {name} แล้ว')
        return True

    def _session(self, ctx: Ctx, name: str, matches: int | None = None, pre: bool = True, mode: str = 'daily'):
        """งานของวันนี้ตาม mode ('all' / 'daily' / 'claim') แล้วเซฟลง output พร้อมสถานะ Kick Off"""
        st = self.store.state(name)
        style = st.get('play_style') or self.style
        n = matches if matches is not None else int(self.cfg.get('h2h_matches', 5))
        if _session_takes_mode():
            upd = tasks.session(ctx, st, matches=n, mode=mode, pre=pre)
        else:                                   # tasks.session รุ่นเก่ายังไม่มี mode
            if mode == 'claim':
                n = 0
            upd = tasks.session(ctx, st, matches=n, pre=pre)
        upd = dict(upd or {})
        upd.setdefault('kickoff_day', st.get('kickoff_day', 0))
        upd.setdefault('kickoff_todo', st.get('kickoff_todo', []))
        today = dt.date.today().isoformat()
        extra = {'play_style': style, 'last_mode': mode}
        # 'all_finished' = วันที่ภารกิจ Kick Off ครบทั้ง 7 วันจริง (ถ้ายังไม่ครบ วันหน้าจะเล่นแบบ all ต่อ)
        if upd.pop('all_done', False):
            extra['all_finished'] = today
        upd.pop('day_done', None)
        self.log(f"[{mode}] Kick Off วัน {upd['kickoff_day']}/7 ค้าง {len(upd['kickoff_todo'])} ข้อ")
        fields = {k: v for k, v in upd.items() if k not in ('stage', 'done', 'claimed')}
        fields.update(extra, last_daily=today, note='', fails=0)
        self._backup_to(ctx, name, 'tutorial_done', done=True, **fields)

    def _one_dong(self):
        gacha_on = bool(self.cfg.get('gacha_enabled'))
        name = self.store.claim_next(self.serial, mode='dong')
        if not name:
            self.log('ดองครบทุกบัญชีของวันนี้แล้ว')
            return None
        self.current = name
        st = self.store.state(name)
        ctx = self._ctx()
        today = dt.date.today().isoformat()
        self.status(f'ดอง: {name}', 'run')
        self.log(f'== ดองบัญชี {name}: รับของ{" + สุ่ม" if gacha_on else ""}')
        try:
            savefile.restore(ctx.adb, self.cfg['package'], self.store.path(name))
            ctx.game.launch()
            end = reach_home(ctx)
            if 'HOME TEAM' in end.upper() or 'ทีมเหย้า' in end:
                self.log(f'{name}: tutorial ยังไม่จบ -> ข้าม (ใช้โหมดฟาร์มบัญชีเดิมเล่นต่อก่อน)')
                ctx.game.stop()
                self.store.update(name, last_dong=today, note='ดอง: tutorial ยังไม่จบ')
                return True
            tasks.final_claims(ctx)
            players = list(st.get('players') or [])
            if gacha_on:
                for p in gacha.run(ctx, self.cfg):
                    if p not in players:
                        players.append(p)
            self._backup_to(ctx, name, st.get('stage', 'tutorial_done'), stop=True, last_dong=today,
                            players=sorted(players), dong_fails=0, note='')
            self.log(f'เก็บบัญชี {name} แล้ว' + (f' (มี {", ".join(players)})' if players else ''))
        except (FlowTimeout, AdbError) as e:
            self.log(f'{name}: {e}')
            fails = self.store.state(name).get('dong_fails', 0) + 1
            try:
                self._backup_to(ctx, name, self.store.state(name).get('stage', 'tutorial_done'), stop=True,
                                note=str(e)[:80], dong_fails=fails)
            except AdbError:
                self.store.update(name, note=str(e)[:80], dong_fails=fails)
        finally:
            self.store.release(name)
            self.current = ''
        return True

    def _one_daily(self):
        # ลำดับเดียวกับแท็บบัญชี: ยังไม่จบ tutorial -> Kick Off ตามหลัง -> last_daily เก่าสุด
        name = self.store.claim_next(self.serial, default_style=self.style)
        if not name:
            self.log('ไม่มีบัญชีที่ต้องทำวันนี้แล้ว')
            return None
        self.current = name
        st = self.store.state(name)
        if not st.get('play_style'):
            self.store.update(name, play_style=self.style)     # ล็อกแบบเล่นไว้กับบัญชี รอบหน้าจะได้ทำแบบเดิม
        plan = self.store.plan(name, self.style, int(self.cfg.get('h2h_matches', 5)))
        ctx = self._ctx()
        self.status(f'{MODE_SHORT.get(plan["mode"], "")}: {name}', 'run')
        self.log(f'== โหลดบัญชี {name}: {plan["text"]}')
        try:
            savefile.restore(ctx.adb, self.cfg['package'], self.store.path(name))
            ctx.game.launch()
            end = reach_home(ctx)
            stage = self.store.state(name).get('stage', 'kickoff_done')
            if stage != 'tutorial_done' or 'HOME TEAM' in end.upper() or 'ทีมเหย้า' in end:
                self.log('tutorial ยังไม่จบ -> เล่นต่อ')
                tutorial_rest(ctx)
                self._backup_to(ctx, name, 'tutorial_done')
            self._session(ctx, name, mode=plan['mode'] or 'daily')
            self.log(f'เก็บบัญชี {name} แล้ว')
        except (FlowTimeout, AdbError) as e:
            self.log(f'{name}: {e}')
            fails = self.store.state(name).get('fails', 0) + 1
            try:
                self._backup_to(ctx, name, self.store.state(name).get('stage', 'kickoff_done'),
                                note=str(e)[:80], fails=fails)
            except AdbError:
                self.store.update(name, note=str(e)[:80], fails=fails)
        finally:
            self.store.release(name)
            self.current = ''
        return True
