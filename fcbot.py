"""FC Mobile bot — MVP (CLI)

    python fcbot.py devices                      หา emu + ต่อ adb + วัดจอ
    python fcbot.py launch  [-s SERIAL|--all]    เปิดเกม
    python fcbot.py stop    [-s SERIAL|--all]    ปิดเกม
    python fcbot.py screenshot [-s ...]          เซฟภาพจอจริง + ภาพขนาดจอฐาน ไว้วัดพิกัด
    python fcbot.py tap X Y [-s ...]             กดที่พิกัดจอฐาน (1280x720) ระบบคูณ scale ให้เอง
    python fcbot.py touchtest [-s ...] [X Y [X2 Y2]]  ดู backend multi-touch (sendevent/maatouch) + ลองกด
    python fcbot.py snapshot NAME -s SERIAL      จดรายชื่อไฟล์ของเกมทั้งหมด
    python fcbot.py diff A B                     เทียบ snapshot สองอัน ว่าไฟล์ไหนเพิ่ม/เปลี่ยน
    python fcbot.py probe -s SERIAL              ช่วยหาไฟล์บัญชี (snapshot ก่อน/หลังล็อกอิน แล้ว diff)
    python fcbot.py backup FILE -s SERIAL [--full]   ดึงเซฟออกมาเป็น .fcsave
    python fcbot.py restore FILE -s SERIAL           ใส่เซฟเข้า emu
    python fcbot.py wipe -s SERIAL               ล้างบัญชีในเครื่อง
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from core.adb import Adb, AdbError
from core.emulator import discover
from core.game import Game
from core.savefile import backup, diff, read_meta, restore, snapshot, wipe, wipe_account
from core.screen import Screen

ROOT = Path(__file__).resolve().parent
SNAP_DIR = ROOT / 'snapshots'

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')


def load_config() -> dict:
    cfg = json.loads((ROOT / 'config.json').read_text(encoding='utf-8'))
    local = ROOT / 'config.local.json'   # ค่าเฉพาะเครื่อง ไม่ขึ้น git
    if local.exists():
        cfg.update(json.loads(local.read_text(encoding='utf-8')))
    return cfg


def pick_targets(args, cfg) -> list[str]:
    if getattr(args, 'serial', None):
        return [args.serial]
    emus = discover(cfg)
    if not emus:
        sys.exit('ไม่เจอ emulator ที่เปิดอยู่')
    if getattr(args, 'all', False) or len(emus) == 1:
        return [e.serial for e in emus]
    sys.exit('มีหลาย emu ระบุ -s SERIAL หรือ --all\n  ' + '\n  '.join(e.serial for e in emus))


def cmd_devices(args, cfg):
    emus = discover(cfg)
    if not emus:
        print('ไม่เจอ emulator ที่เปิดอยู่')
        return
    base = tuple(cfg['base_resolution'])
    print(f'จอฐาน {base[0]}x{base[1]}\n')
    print(f'{"serial":<18} {"name":<10} {"จอจริง":<10} {"scale":<12} {"root":<5} {"game":<10} สถานะ')
    for e in emus:
        adb = Adb(e.serial)
        try:
            scr = Screen(adb, base)
            w, h = scr.measure()
            game = Game(adb, cfg['package'])
            ver = game.installed_version() or '-'
            notes = []
            if not scr.landscape:
                notes.append('แนวตั้งตอนนี้ (ปกติถ้ายังไม่เปิดเกม)')
            if not scr.aspect_ok:
                notes.append(f'⚠ สัดส่วนไม่ใช่ 16:9 ({base[0]}:{base[1]}) ปุ่มชิดขอบอาจกดพลาด')
            if game.google_accounts():
                notes.append('⚠ มีบัญชี Google (สร้างบัญชีใหม่ไม่ได้)')
            if game.is_foreground():
                notes.append('เกมเปิดอยู่')
            print(f'{e.serial:<18} {e.name[:10]:<10} {f"{w}x{h}":<10} '
                  f'{f"{scr.sx:.3f}x{scr.sy:.3f}":<12} {adb.root_mode or "no":<5} {ver:<10} {", ".join(notes)}')
        except AdbError as ex:
            print(f'{e.serial:<18} error: {ex}')


def cmd_launch(args, cfg):
    for s in pick_targets(args, cfg):
        game = Game(Adb(s), cfg['package'])
        if not game.installed_version():
            print(f'{s}: ยังไม่ได้ติดตั้ง {cfg["package"]}')
            continue
        game.launch()
        ok = game.wait_foreground(args.wait)
        print(f'{s}: {"เปิดเกมแล้ว" if ok else "สั่งเปิดแล้ว แต่ยังไม่ขึ้นหน้าเกม"} ({game.focused_window()})')


def cmd_stop(args, cfg):
    for s in pick_targets(args, cfg):
        Game(Adb(s), cfg['package']).stop()
        print(f'{s}: ปิดเกมแล้ว')


def cmd_screenshot(args, cfg):
    for s in pick_targets(args, cfg):
        raw, base = Screen(Adb(s), tuple(cfg['base_resolution'])).save(ROOT / 'screens', args.tag)
        print(f'{s}: {raw}' + (f'\n{" " * len(s)}  {base}' if base else ''))


def cmd_tap(args, cfg):
    for s in pick_targets(args, cfg):
        scr = Screen(Adb(s), tuple(cfg['base_resolution']))
        dx, dy = scr.to_device(args.x, args.y)
        scr.tap(args.x, args.y)
        print(f'{s}: tap ({args.x},{args.y}) บนจอฐาน -> ({dx},{dy}) บนจอ {scr.width}x{scr.height}')


def cmd_touchtest(args, cfg):
    """ดูว่าเครื่องนี้ใช้ multi-touch แบบไหน (sendevent / maatouch) แล้วลองกด 2 นิ้วพร้อมกัน (ถ้าใส่พิกัด)"""
    from core.touch import MultiTouch
    for s in pick_targets(args, cfg):
        scr = Screen(Adb(s), tuple(cfg['base_resolution']))
        scr.measure()
        t = MultiTouch(scr, cfg.get('touch_backend', 'auto'))
        b = t.backend
        extra = f'max {b.max_x}x{b.max_y} contacts {b.contacts}' if t.kind == 'maatouch' else b.dev.path
        print(f'{s}: จอ {scr.width}x{scr.height}  backend={t.kind}  {extra}')
        if args.xy:
            x, y = args.xy[:2]
            g = t.gesture().down('a', x, y)
            if len(args.xy) >= 4:
                g.down('b', *args.xy[2:4])
            g.wait(args.hold).release_all()
            t.run(g)
            print(f'{s}: กด {args.xy} ค้าง {args.hold}s แล้ว -> raw {t.to_raw(x, y)}')
        t.close()


def _save_snapshot(serial, cfg, name) -> Path:
    SNAP_DIR.mkdir(exist_ok=True)
    snap = snapshot(Adb(serial), cfg['package'])
    path = SNAP_DIR / f'{name}.json'
    path.write_text(json.dumps(snap, indent=1, ensure_ascii=False), encoding='utf-8')
    print(f'{serial}: snapshot {len(snap["files"])} ไฟล์ -> {path}')
    return path


def _print_diff(a: dict, b: dict):
    d = diff(a, b)
    files = b['files'] | a['files']
    for kind, mark in (('added', '+'), ('changed', '~'), ('removed', '-')):
        print(f'\n[{kind}] {len(d[kind])} ไฟล์')
        for p in d[kind]:
            print(f'  {mark} {files[p]["size"]:>10,}  {p}')


def cmd_snapshot(args, cfg):
    _save_snapshot(args.serial, cfg, args.name)


def cmd_diff(args, cfg):
    load = lambda n: json.loads((Path(n) if Path(n).exists() else SNAP_DIR / f'{n}.json').read_text(encoding='utf-8'))
    _print_diff(load(args.a), load(args.b))


def cmd_probe(args, cfg):
    s = args.serial
    stamp = time.strftime('%Y%m%d_%H%M%S')
    print('ขั้น 1: เปิดเกมแล้วเล่นไปจนถึงหน้าล็อกอิน/ก่อนเลือกบัญชี (ยังไม่ต้องล็อกอิน)')
    Game(Adb(s), cfg['package']).launch()
    input('   พร้อมแล้วกด Enter... ')
    a = _save_snapshot(s, cfg, f'probe_{stamp}_before')
    print('ขั้น 2: ล็อกอิน/สร้างบัญชีให้เสร็จจนเข้าหน้าหลักของเกม')
    input('   เข้าหน้าหลักแล้วกด Enter... ')
    b = _save_snapshot(s, cfg, f'probe_{stamp}_after')
    _print_diff(*(json.loads(p.read_text(encoding='utf-8')) for p in (a, b)))


def cmd_backup(args, cfg):
    paths = None if args.full else cfg['save_paths']
    out = backup(Adb(args.serial), cfg['package'], args.file, paths, cfg.get('save_exclude'))
    meta = read_meta(out)
    print(f'{args.serial}: backup -> {out} ({out.stat().st_size:,} bytes) paths={meta["paths"]}')


def cmd_restore(args, cfg):
    meta = restore(Adb(args.serial), cfg['package'], args.file)
    print(f'{args.serial}: restore เสร็จ (เซฟจาก {meta.get("serial")} เมื่อ {meta.get("time")}, paths={meta.get("paths")})')
    if args.launch:
        game = Game(Adb(args.serial), cfg['package'])
        game.launch()
        print(f'{args.serial}: เปิดเกมแล้ว: {game.wait_foreground(60)}')


def cmd_wipe(args, cfg):
    if args.full:
        wipe(Adb(args.serial), cfg['package'])
        print(f'{args.serial}: ล้างข้อมูลแอปทั้งหมดแล้ว')
    else:
        wipe_account(Adb(args.serial), cfg['package'], cfg['save_paths'])
        print(f'{args.serial}: ล้างข้อมูลบัญชีแล้ว (resource ยังอยู่)')


def main():
    p = argparse.ArgumentParser(description='FC Mobile bot (MVP)')
    sub = p.add_subparsers(dest='cmd', required=True)

    def target(sp, required=False):
        sp.add_argument('-s', '--serial', required=required)
        if not required:
            sp.add_argument('--all', action='store_true')
        return sp

    sub.add_parser('devices')
    target(sub.add_parser('launch')).add_argument('--wait', type=float, default=60)
    target(sub.add_parser('stop'))
    target(sub.add_parser('screenshot')).add_argument('--tag', default='')
    t = target(sub.add_parser('tap'))
    t.add_argument('x', type=float)
    t.add_argument('y', type=float)
    tt = target(sub.add_parser('touchtest'))
    tt.add_argument('xy', type=float, nargs='*', help='x1 y1 [x2 y2] พิกัดจอฐาน (ไม่ใส่ = แค่ดู backend)')
    tt.add_argument('--hold', type=float, default=0.3)
    target(sub.add_parser('snapshot'), True).add_argument('name')
    d = sub.add_parser('diff')
    d.add_argument('a')
    d.add_argument('b')
    target(sub.add_parser('probe'), True)
    b = target(sub.add_parser('backup'), True)
    b.add_argument('file')
    b.add_argument('--full', action='store_true', help='เอาทุกอย่างใน data dir (ไว้ทดลอง)')
    r = target(sub.add_parser('restore'), True)
    r.add_argument('file')
    r.add_argument('--launch', action='store_true')
    target(sub.add_parser('wipe'), True).add_argument('--full', action='store_true')

    args = p.parse_args()
    cfg = load_config()
    try:
        globals()[f'cmd_{args.cmd}'](args, cfg)
    except AdbError as e:
        sys.exit(f'ผิดพลาด: {e}')


if __name__ == '__main__':
    main()
