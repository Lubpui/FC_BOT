"""หาไฟล์เซฟ/บัญชีของเกม และย้ายเซฟเข้าออก emu

ต่างจาก PES_BOT ที่ push ไฟล์ .dat ไฟล์เดียวทับลงไปตรงๆ:
- เซฟของ FC Mobile น่าจะมีหลายไฟล์ เลยรวมเป็นไฟล์เดียว `.fcsave` (tar.gz + meta)
- ตอน restore จะลบโฟลเดอร์เซฟเดิมก่อน ไม่ให้ไฟล์ของบัญชีเก่าค้างปนกับบัญชีใหม่
- chown ให้เป็นเจ้าของ uid ของแอป และ restorecon คืนค่า SELinux label
  (push ด้วย root จะได้ไฟล์ที่เจ้าของเป็น root ซึ่งแอปอาจอ่านไม่ได้)
"""
from __future__ import annotations

import io
import os
import json
import shlex
import tarfile
import tempfile
import time
from pathlib import Path

from .adb import Adb, AdbError

DEVICE_TMP = '/data/local/tmp/fcbot_save.tgz'
META_NAME = 'fcbot_meta.json'
SKIP_DIRS = {'cache', 'code_cache', 'lib'}


def data_dir(package: str) -> str:
    return f'/data/data/{package}'


def ext_dir(package: str) -> str:
    return f'/sdcard/Android/data/{package}'


# ---------------- snapshot / diff ----------------

def snapshot(adb: Adb, package: str) -> dict:
    """เก็บรายชื่อไฟล์ทั้งหมดของเกม พร้อมขนาด เวลาแก้ไข และ md5 (เฉพาะไฟล์ < 2MB)"""
    files: dict[str, dict] = {}
    for root in (data_dir(package), ext_dir(package)):
        out = adb.sudo(f"[ -d {root} ] && find {root} -type f -exec stat -c '%s|%Y|%n' {{}} +", timeout=120)
        for line in out.splitlines():
            parts = line.split('|', 2)
            if len(parts) == 3 and parts[0].isdigit():
                files[parts[2]] = {'size': int(parts[0]), 'mtime': int(parts[1])}
        out = adb.sudo(f'[ -d {root} ] && find {root} -type f -size -2048k -exec md5sum {{}} +', timeout=180)
        for line in out.splitlines():
            md5, _, path = line.partition('  ')
            if path in files:
                files[path]['md5'] = md5
    return {'serial': adb.serial, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'files': files}


def diff(a: dict, b: dict) -> dict:
    fa, fb = a['files'], b['files']
    added = sorted(set(fb) - set(fa))
    removed = sorted(set(fa) - set(fb))
    changed = sorted(p for p in set(fa) & set(fb)
                     if fa[p].get('md5', fa[p]['size']) != fb[p].get('md5', fb[p]['size'])
                     or (fa[p]['size'] > 2048 * 1024 and fa[p]['mtime'] != fb[p]['mtime']))
    return {'added': added, 'removed': removed, 'changed': changed}


# ---------------- backup / restore ----------------

def list_data_entries(adb: Adb, package: str) -> list[str]:
    out = adb.sudo(f'ls -1 {data_dir(package)}')
    return [n for n in out.split() if n and n not in SKIP_DIRS]


def device_info(adb: Adb, package: str) -> dict:
    return {
        'serial': adb.serial,
        'android_id': adb.shell('settings get secure android_id'),
        'model': adb.shell('getprop ro.product.model'),
        'game_version': adb.shell(f'dumpsys package {package} | grep -m1 versionName').split('=')[-1],
    }


def backup(adb: Adb, package: str, out_file: str | Path, paths: list[str] | None,
           exclude: list[str] | None = None, extra_meta: dict | None = None) -> Path:
    """ดึงเซฟจาก emu มาเป็นไฟล์ .fcsave  (paths=None = เอาทุกอย่างใน data dir ยกเว้น cache/lib)"""
    root = data_dir(package)
    existing = list_data_entries(adb, package)
    if paths is None:
        paths = existing
    else:
        paths = [p for p in paths if p.split('/')[0] in existing]
    if not paths:
        raise AdbError(f'{adb.serial}: ไม่มีไฟล์เซฟให้ backup ใน {root} (เกมยังไม่เคยเปิด/ล็อกอิน?)')

    excl = ' '.join(f'--exclude={shlex.quote(e)}' for e in (exclude or []))
    quoted = ' '.join(shlex.quote(p) for p in paths)
    adb.sudo(f'rm -f {DEVICE_TMP}; tar -czf {DEVICE_TMP} -C {root} {excl} {quoted}',
             timeout=300, check=True)

    out_file = Path(out_file)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / 'raw.tgz'
        adb.pull(DEVICE_TMP, str(raw), timeout=300)
        adb.sudo(f'rm -f {DEVICE_TMP}')
        meta = {**device_info(adb, package), 'package': package, 'paths': paths,
                'exclude': exclude or [], 'time': time.strftime('%Y-%m-%d %H:%M:%S'), **(extra_meta or {})}
        meta_bytes = json.dumps(meta, ensure_ascii=False, indent=2).encode()
        # ห่อใหม่: ใส่ meta ไว้เป็นไฟล์แรก ตามด้วยไฟล์เซฟ
        with tarfile.open(raw, 'r:gz') as src, tarfile.open(out_file, 'w:gz') as dst:
            info = tarfile.TarInfo(META_NAME)
            info.size, info.mtime = len(meta_bytes), int(time.time())
            dst.addfile(info, io.BytesIO(meta_bytes))
            for m in src.getmembers():
                dst.addfile(m, src.extractfile(m) if m.isfile() else None)
    return out_file


def read_meta(save_file: str | Path) -> dict:
    with tarfile.open(save_file, 'r:gz') as t:
        f = t.extractfile(META_NAME)
        return json.loads(f.read()) if f else {}


def update_meta(save_file: str | Path, **updates):
    """แก้ fcbot_meta.json ในไฟล์ .fcsave (เช่น ใส่สถานะบัญชี) โดยไม่แตะไฟล์เซฟข้างใน"""
    save_file = Path(save_file)
    tmp = save_file.with_suffix('.tmp')
    with tarfile.open(save_file, 'r:gz') as src, tarfile.open(tmp, 'w:gz') as dst:
        for m in src.getmembers():
            if m.name == META_NAME:
                meta = json.loads(src.extractfile(m).read())
                meta.update(updates)
                data = json.dumps(meta, ensure_ascii=False, indent=2).encode()
                m.size = len(data)
                dst.addfile(m, io.BytesIO(data))
            else:
                dst.addfile(m, src.extractfile(m) if m.isfile() else None)
    os.replace(tmp, save_file)


def app_uid(adb: Adb, package: str) -> str:
    return adb.sudo(f'stat -c %u {data_dir(package)}')


def restore(adb: Adb, package: str, save_file: str | Path):
    """ใส่เซฟลง emu: ปิดเกม -> ลบเซฟเดิม -> แตกไฟล์ -> chown -> restorecon"""
    meta = read_meta(save_file)
    if meta.get('package') and meta['package'] != package:
        raise AdbError(f'ไฟล์เซฟนี้เป็นของ {meta["package"]} ไม่ใช่ {package}')
    root = data_dir(package)
    uid = app_uid(adb, package)
    if not uid.isdigit():
        raise AdbError(f'{adb.serial}: หา uid ของ {package} ไม่ได้ (ติดตั้งเกมหรือยัง?)')

    adb.shell(f'am force-stop {package}')
    adb.push(str(save_file), DEVICE_TMP, timeout=300)
    paths = [p.strip('/') for p in meta.get('paths', []) if p and '..' not in p]
    if not paths:
        raise AdbError('ไฟล์เซฟไม่มีรายการ paths')
    targets = ' '.join(shlex.quote(f'{root}/{p}') for p in paths)
    # โฟลเดอร์แม่ของ path ซ้อน (เช่น files/ ของ files/Electronic Arts) ถ้า tar สร้างขึ้นใหม่จะเป็นของ root
    parents = sorted({'/'.join(p.split('/')[:i]) for p in paths for i in range(1, p.count('/') + 1)})
    fix_parents = ''.join(
        f'd={shlex.quote(f"{root}/{d}")}; [ "$(stat -c %u "$d")" = 0 ] && chown {uid}:{uid} "$d" && chmod 771 "$d"; '
        for d in parents)
    adb.sudo(
        f'rm -rf {targets}; '
        # ไม่แตก fcbot_meta.json (สถานะบัญชีของบอท) ลงโฟลเดอร์เกม ข้อมูลเกมได้เฉพาะไฟล์เซฟจริง
        f'tar -xzf {DEVICE_TMP} -C {root} --exclude={META_NAME}; rm -f {root}/{META_NAME}; '
        f'chown -R {uid}:{uid} {targets}; {fix_parents}'
        f'restorecon -RF {root} 2>/dev/null; '
        f'rm -f {DEVICE_TMP}',
        timeout=300, check=True)
    return meta


def wipe_account(adb: Adb, package: str, paths: list[str]):
    """ล้างเฉพาะไฟล์บัญชี (save_paths) ไฟล์ resource ที่โหลดแล้วยังอยู่ เปิดเกมครั้งต่อไปจะได้ guest ใหม่เร็ว"""
    root = data_dir(package)
    adb.shell(f'am force-stop {package}')
    targets = ' '.join(shlex.quote(f'{root}/{p.strip("/")}') for p in paths if p and '..' not in p)
    if targets:
        adb.sudo(f'rm -rf {targets}', timeout=60)


def wipe(adb: Adb, package: str):
    """ล้างข้อมูลแอปทั้งหมด (เหมือน 'รีปกติ' ของ PES_BOT) ไฟล์ resource ต้องโหลดใหม่"""
    root = data_dir(package)
    adb.shell(f'am force-stop {package}')
    entries = ' '.join(shlex.quote(f'{root}/{n}') for n in list_data_entries(adb, package))
    if entries:
        adb.sudo(f'rm -rf {entries}; rm -rf {root}/cache/*', timeout=120)
