"""คลังบัญชี (.fcsave) + คิวแบ่งงานให้หลาย emu

- โฟลเดอร์ 2 ที่ (แบบ PES):
  input  = โฟลเดอร์ดึงไฟล์มาใช้ (ไฟล์ที่ก็อปมาจากที่อื่น / ยังไม่ได้เล่น)
  output = โฟลเดอร์ย้ายไฟล์ไปวาง (ไฟล์ที่เล่นจบรอบแล้ว + บัญชีใหม่ทุกตัว)
  เล่นจบรอบแล้วไฟล์จะถูกเซฟลง output และลบออกจาก input
  ตั้งแค่ accounts_dir อย่างเดียว = ใช้โฟลเดอร์เดียวเป็นทั้ง input และ output (แบบเดิม)
- สถานะของแต่ละบัญชีฝังอยู่ใน .fcsave (fcbot_meta.json) และมีสำเนาไว้อ่านเร็วใน <output>/_state.json
- การจองบัญชีใช้ lock file สร้างแบบ O_EXCL ถ้ามี emu สองตัวแย่งกัน จะได้ไปตัวเดียวแน่นอน
- ลำดับคิว: ยังไม่จบ tutorial ก่อน -> Kick Off ตามหลัง -> ทำรายวันล่าสุดนานสุด
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import threading
import time
from pathlib import Path

_state_lock = threading.Lock()

STYLES = {'all': 'เล่นจบในวันเดียว', 'daily': 'เล่นแยกรายวัน'}
MAX_FAILS = 3


import re as _re
# ป้ายนำหน้าชื่อไฟล์: [นักเตะที่สุ่มได้_]วันKickOff_[ALL|DAY]_  เช่น MARCELO-PETIT_3_[ALL]_fc_xxx
_LABEL = _re.compile(r'^(?:[A-Z0-9\-]+_)?\d+_\[(ALL|DAY)\]_')


def device_tag(serial: str) -> str:
    """ป้ายเครื่องในชื่อบัญชี: มือถือ/เครื่องในเครือข่าย ใช้ IP (10.0.0.135:5555 -> 10.0.0.135)
    emu บนเครื่องนี้ (127.0.0.1 / localhost / emulator-xxxx) IP ซ้ำกันหมด จึงใช้ port แทนเหมือนเดิม"""
    host, _, port = serial.rpartition(':')
    if not host:                                   # ไม่มี port เช่น USB serial / emulator-5554
        return serial.replace('emulator-', '')
    if host in ('127.0.0.1', 'localhost', '0.0.0.0'):
        return port
    return host


def account_id(stem: str) -> str:
    """ตัดป้ายนำหน้าชื่อไฟล์ออก: '3_[ALL]_fc_xxx' -> 'fc_xxx'"""
    return _LABEL.sub('', stem)


def file_label(st: dict) -> str:
    """ป้ายชื่อไฟล์จากสถานะ: [นักเตะที่สุ่มได้ (โหมดดอง)] + วันที่ Kick Off ผ่านแล้ว + แบบเล่น
    (ALL = จบในวันเดียว, DAY = วันต่อวัน) นักเตะเรียงตามตัวอักษรต่อกันด้วย - แบบ PES_M"""
    players = '-'.join(sorted({_re.sub(r'[^A-Z0-9]', '', str(n).upper()) for n in st.get('players') or []} - {''}))
    return (f"{players}_" if players else '') + \
        f"{int(st.get('kickoff_day') or 0)}_[{'ALL' if st.get('play_style') == 'all' else 'DAY'}]_"


def dirs_from_config(cfg: dict, root: str | Path) -> tuple[Path, Path]:
    """input_dir / output_dir จาก config (path สัมพัทธ์นับจากโฟลเดอร์โปรแกรม)
    ไม่ได้ตั้ง = ใช้ accounts_dir แทน"""
    root = Path(root)

    def res(p):
        p = Path(p)
        return p if p.is_absolute() else root / p
    base = cfg.get('accounts_dir') or 'accounts'
    inp = cfg.get('input_dir') or base
    out = cfg.get('output_dir') or base
    return res(inp), res(out)


def kickoff_done(st: dict) -> bool:
    return 'kickoff_todo' in st and not st.get('kickoff_todo') and st.get('kickoff_day', 0) > 0


def plan_for(st: dict, default_style: str = 'daily', today: str | None = None, matches: int = 5) -> dict:
    """ถ้ากดเริ่มตอนนี้ บัญชีนี้จะทำอะไร
    คืน {'action': 'skip'|'tutorial'|'play', 'mode': 'all'|'daily'|'claim'|None, 'style', 'text'}"""
    today = today or dt.date.today().isoformat()
    style = st.get('play_style') or default_style
    if style not in STYLES:
        style = 'daily'
    tag = '' if st.get('play_style') else ' (ใช้แบบที่เลือก)'
    ko = f"KO {st.get('kickoff_day', 0)}/7"
    if st.get('fails', 0) >= MAX_FAILS:
        return {'action': 'skip', 'mode': None, 'style': style,
                'text': f'พลาด {st.get("fails")} ครั้งติด → ข้าม (ดู note)'}
    if st.get('last_daily') == today:
        return {'action': 'skip', 'mode': None, 'style': style, 'text': 'ทำแล้ววันนี้ → ข้าม'}
    if kickoff_done(st) or st.get('all_finished'):
        mode = 'claim'
        what = 'รับของอย่างเดียว'
    elif style == 'all':
        mode = 'all'
        what = 'เล่นจนภารกิจ Kick Off ครบ'
    else:
        mode = 'daily'
        what = f'H2H {matches} นัด + งานรายวัน'
    ko_txt = 'KO ครบแล้ว' if kickoff_done(st) else ko
    if st.get('stage') != 'tutorial_done':
        return {'action': 'tutorial', 'mode': mode, 'style': style,
                'text': f'ยังไม่จบ tutorial → เล่นต่อ แล้ว {what} (แบบ{STYLES[style]}){tag}'}
    return {'action': 'play', 'mode': mode, 'style': style,
            'text': f'{ko_txt}, แบบ{STYLES[style]}{tag} → {what}'}


def plan_dong(st: dict, today: str | None = None, gacha: bool = False) -> dict:
    """โหมดดอง: ทุกบัญชีวันละครั้ง รับของ (+ สุ่ม) แล้วเซฟทับที่เดิม"""
    today = today or dt.date.today().isoformat()
    players = ', '.join(st.get('players') or [])
    have = f'  [มี {players}]' if players else ''
    if st.get('dong_fails', 0) >= MAX_FAILS:
        return {'action': 'skip', 'mode': 'dong', 'text': f'ดองพลาด {st.get("dong_fails")} ครั้งติด → ข้าม (ดู note){have}'}
    if st.get('last_dong') == today:
        return {'action': 'skip', 'mode': 'dong', 'text': f'ดองแล้ววันนี้ → ข้าม{have}'}
    if st.get('stage') != 'tutorial_done':        # เมนูรับของยังไม่ปลดล็อก โหลดไปก็เสียเวลาเปล่า
        return {'action': 'skip', 'mode': 'dong', 'text': 'tutorial ยังไม่จบ → ข้าม (ฟาร์มบัญชีเดิมให้จบก่อน)'}
    return {'action': 'play', 'mode': 'dong', 'text': f'รับของ{" + สุ่ม" if gacha else ""}{have}'}


def queue_key(st: dict, plan: dict, today: str | None = None):
    """ยังไม่จบ tutorial ก่อน -> Kick Off ตามหลังมากสุด -> last_daily เก่าสุด (ข้าม = ท้ายสุด)"""
    today_d = dt.date.fromisoformat(today) if today else dt.date.today()
    ko = st.get('kickoff_day', 0) or 0
    behind = 0
    try:
        days = (today_d - dt.date.fromisoformat(st['created'])).days
        behind = max(0, min(7, days + 1) - ko)
    except (KeyError, ValueError, TypeError):
        pass
    return (plan['action'] == 'skip', st.get('stage') == 'tutorial_done', -behind, ko,
            st.get('last_daily') or '', )


class AccountStore:
    def __init__(self, input_dir: str | Path, output_dir: str | Path | None = None):
        self.in_dir = Path(input_dir)
        self.out_dir = Path(output_dir) if output_dir else self.in_dir
        self.in_dir.mkdir(parents=True, exist_ok=True)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.dir = self.out_dir                         # ของเดิมอ้าง .dir
        self.lock_dir = self.out_dir / '.locks'
        self.lock_dir.mkdir(exist_ok=True)
        self.history_dir = self.out_dir / '_history'
        self.state_file = self.out_dir / '_state.json'
        self.use_output_queue = True                    # บัญชีใน output กลับมาเล่นวันถัดไปได้

    @property
    def single(self) -> bool:
        try:
            return self.in_dir.resolve() == self.out_dir.resolve()
        except OSError:
            return self.in_dir == self.out_dir

    # ---------- state ----------
    def _load(self) -> dict:
        try:
            return json.loads(self.state_file.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            return {}

    def _save(self, data: dict):
        tmp = self.state_file.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, self.state_file)

    @staticmethod
    def _public(s: dict) -> dict:
        return {k: v for k, v in s.items() if not k.startswith('_')}

    def state(self, name: str) -> dict:
        with _state_lock:
            return self._public(self._load().get(name, {}))

    def _mtime(self, name: str) -> float:
        p = self.path(name)
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    def update(self, name: str, **fields):
        with _state_lock:
            data = self._load()
            data.setdefault(name, {}).update(fields, updated=time.strftime('%Y-%m-%d %H:%M:%S'),
                                             _mtime=self._mtime(name))
            self._save(data)

    # ---------- ไฟล์ ----------
    # ชื่อไฟล์จริงมีป้ายนำหน้า เช่น 3_[ALL]_fc_xxx.fcsave (เล่นผ่านกี่วัน + แบบเล่น) ส่วน name ภายในคือ fc_xxx
    def _find(self, d: Path, name: str) -> Path | None:
        hits = [p for p in d.glob(f'*{name}.fcsave') if account_id(p.stem) == name]
        return max(hits, key=lambda p: p.stat().st_mtime) if hits else None

    def _in_path(self, name: str) -> Path:
        return self._find(self.in_dir, name) or self.in_dir / f'{name}.fcsave'

    def _out_path(self, name: str) -> Path:
        return self._find(self.out_dir, name) or self.out_dir / f'{name}.fcsave'

    def path(self, name: str) -> Path:
        """ไฟล์ที่จะใช้: ถ้ามีทั้งสองที่ เอาตัวที่ใหม่กว่า"""
        a, b = self._in_path(name), self._out_path(name)
        if a.exists() and b.exists():
            return a if a.stat().st_mtime > b.stat().st_mtime else b
        return a if a.exists() else b

    def where(self, name: str) -> str:
        if self.single:
            return 'IN=OUT'
        a, b = self._in_path(name).exists(), self._out_path(name).exists()
        return 'IN+OUT' if a and b else 'IN' if a else 'OUT' if b else '-'

    def names(self) -> list[str]:
        """ไฟล์ใน input (เรียงชื่อแบบ PES) + output"""
        ns = {account_id(p.stem) for p in self.in_dir.glob('*.fcsave')}
        if self.use_output_queue or self.single:
            ns |= {account_id(p.stem) for p in self.out_dir.glob('*.fcsave')}
        return sorted(ns)

    def sync_from_files(self):
        """ไฟล์ .fcsave ที่ยังไม่มีใน _state.json หรือไฟล์ใหม่กว่าสถานะที่จำไว้ (ก็อปมาทับ)
        -> ดึงสถานะที่ฝังไว้ในไฟล์มาใส่"""
        from .savefile import read_meta
        with _state_lock:
            data = self._load()
            changed = False
            for n in self.names():
                mt = self._mtime(n)
                cached = data.get(n)
                if cached is not None:
                    if '_mtime' not in cached:              # _state.json แบบเก่า: เชื่อของเดิม
                        cached['_mtime'] = mt
                        changed = True
                        continue
                    if mt <= cached['_mtime'] + 1:
                        continue
                try:
                    st = read_meta(self.path(n)).get('state') or {}
                except Exception:
                    st = {}
                if cached is None:
                    data[n] = {**st, 'note': st.get('note', '') or ('' if st else 'ไม่มีสถานะในไฟล์')}
                else:
                    cached.update(st)
                data[n]['_mtime'] = mt
                changed = True
            if changed:
                self._save(data)

    def summary(self, default_style: str = 'daily', matches: int = 5, mode: str = 'daily',
                gacha: bool = False) -> list[dict]:
        """ทุกบัญชี เรียงตามลำดับที่จะถูกหยิบไปเล่น (mode='dong' = คิวของโหมดดอง: ดองล่าสุดนานสุดก่อน)"""
        self.sync_from_files()
        data = self._load()
        today = dt.date.today().isoformat()
        rows = []
        for n in self.names():
            s = self._public(data.get(n, {}))
            p = plan_dong(s, today, gacha) if mode == 'dong' else plan_for(s, default_style, today, matches)
            locked = self.is_locked(n)
            rows.append({'name': n, 'where': self.where(n), 'stage': s.get('stage', '-'),
                         'last_daily': s.get('last_daily', '-'),
                         'ko': f"KO {s.get('kickoff_day', 0)}/7", 'h2h': s.get('h2h_total', 0),
                         'style': s.get('play_style', ''), 'daily_today': s.get('last_daily') == today,
                         'locked': locked, 'note': s.get('note', ''), 'plan': p,
                         'preview': 'กำลังเล่นอยู่ (ล็อก)' if locked else p['text'],
                         'players': s.get('players') or [], 'last_dong': s.get('last_dong', '-'),
                         '_key': ((p['action'] == 'skip', s.get('last_dong') or '', n) if mode == 'dong'
                                  else queue_key(s, p, today) + (n,))})
        rows.sort(key=lambda r: r['_key'])
        return rows

    def new_name(self, serial: str) -> str:
        return f'fc_{time.strftime("%Y%m%d_%H%M%S")}_{device_tag(serial)}'

    def store(self, name: str, src: Path, done: bool = False, label: str = ''):
        """เก็บไฟล์เซฟ
        done=True  : เล่นจบรอบ -> วางใน output แล้วลบตัวใน input (แบบ PES ย้ายไฟล์ไปที่เก็บ)
        done=False : เซฟกลางทาง -> ทับไฟล์เดิมตรงที่มันอยู่ (บัญชีใหม่ = output)
        ของเดิมถูกก็อปไป <output>/_history เผื่อเซฟพัง"""
        cur = self.path(name)
        old = cur if cur.exists() else None
        dst_dir = (self.out_dir if (done or old is None) else old.parent)
        dst = dst_dir / f'{label}{name}.fcsave'
        if old is not None:
            self.history_dir.mkdir(exist_ok=True)
            shutil.copy2(old, self.history_dir / f'{name}_{time.strftime("%Y%m%d_%H%M%S")}.fcsave')
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(src, dst)
        except OSError:                     # ต่างไดรฟ์
            shutil.move(str(src), str(dst))
        for d in {dst_dir, self.in_dir} if (done and not self.single) else {dst_dir}:
            for p in d.glob(f'*{name}.fcsave'):          # ไฟล์ชื่อ/ป้ายเก่าของบัญชีเดียวกัน
                if p != dst and account_id(p.stem) == name:
                    p.unlink(missing_ok=True)
        return dst

    # ---------- จองบัญชี ----------
    def _lock_path(self, name: str) -> Path:
        return self.lock_dir / f'{name}.lock'

    def is_locked(self, name: str) -> bool:
        return self._lock_path(name).exists()

    def claim(self, name: str, owner: str) -> bool:
        try:
            fd = os.open(self._lock_path(name), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        os.write(fd, owner.encode())
        os.close(fd)
        return True

    def release(self, name: str):
        try:
            self._lock_path(name).unlink()
        except FileNotFoundError:
            pass

    def clear_locks(self):
        for p in self.lock_dir.glob('*.lock'):
            p.unlink(missing_ok=True)

    def claim_next(self, owner: str, want=None, default_style: str = 'daily', mode: str = 'daily') -> str | None:
        """จองบัญชีถัดไปตามลำดับคิว (เหมือนในแท็บบัญชี) ข้ามตัวที่แผนบอกว่าข้าม"""
        for r in self.summary(default_style, mode=mode):
            if r['plan']['action'] == 'skip' or r['locked']:
                continue
            n = r['name']
            if want and not want(n, self.state(n)):
                continue
            if self.claim(n, owner):
                return n
        return None

    def plan(self, name: str, default_style: str = 'daily', matches: int = 5) -> dict:
        return plan_for(self.state(name), default_style, matches=matches)
