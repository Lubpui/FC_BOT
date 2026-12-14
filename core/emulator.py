"""หา emulator ที่เปิดอยู่และต่อ adb ให้อัตโนมัติ ไม่ต้องตั้ง port_list เอง

ลำดับการหา:
1. ถาม MuMuManager.exe (MuMu 12) ซึ่งบอก adb_port ของทุก instance ที่เปิดอยู่ตรงๆ
2. ถ้าไม่มี MuMuManager สแกน port มาตรฐานของ MuMu (16384 + 32*i) กับ 5555-5585
3. port ที่ใส่เพิ่มเองใน config.json "extra_ports"
"""
from __future__ import annotations

import json
import socket
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .adb import Adb, adb_global

_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

_MUMU_GUESSES = [
    r'C:\Program Files\Netease\MuMuPlayer\nx_main',
    r'C:\Program Files\Netease\MuMuPlayer-12.0\shell',
    r'C:\Program Files\Netease\MuMu Player 12\shell',
    r'D:\Program Files\Netease\MuMuPlayer\nx_main',
    r'D:\Program Files\Netease\MuMuPlayer-12.0\shell',
]


@dataclass
class Emulator:
    serial: str
    port: int
    name: str = ''
    index: str = ''
    source: str = ''          # 'mumu' | 'scan' | 'config'
    extra: dict = field(default_factory=dict)


def _registry_mumu_dirs() -> list[Path]:
    try:
        import winreg
    except ImportError:
        return []
    found = []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'),
        (winreg.HKEY_CURRENT_USER, r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'),
    ]
    for hive, path in roots:
        try:
            key = winreg.OpenKey(hive, path)
        except OSError:
            continue
        for i in range(winreg.QueryInfoKey(key)[0]):
            try:
                sub = winreg.OpenKey(key, winreg.EnumKey(key, i))
                name = winreg.QueryValueEx(sub, 'DisplayName')[0]
                if 'mumu' not in str(name).lower():
                    continue
                for value in ('InstallLocation', 'UninstallString', 'DisplayIcon'):
                    try:
                        raw = str(winreg.QueryValueEx(sub, value)[0]).strip('"').split('",')[0]
                        p = Path(raw)
                        found.append(p if p.is_dir() else p.parent)
                    except OSError:
                        pass
            except OSError:
                continue
    return found


def find_mumu_manager(config_path: str = '') -> Path | None:
    if config_path and Path(config_path).is_file():
        return Path(config_path)
    for d in [*map(Path, _MUMU_GUESSES), *_registry_mumu_dirs()]:
        for cand in (d / 'MuMuManager.exe', d / 'nx_main' / 'MuMuManager.exe', d / 'shell' / 'MuMuManager.exe'):
            if cand.is_file():
                return cand
    return None


def find_mumu_dir() -> Path | None:
    m = find_mumu_manager()
    return m.parent if m else None


def list_mumu_instances(manager: Path) -> list[Emulator]:
    try:
        res = subprocess.run([str(manager), 'info', '-v', 'all'], capture_output=True,
                             text=True, encoding='utf-8', errors='replace',
                             timeout=20, creationflags=_NO_WINDOW)
        data = json.loads(res.stdout)
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
        return []
    if isinstance(data, dict) and 'index' in data:   # มี instance เดียวจะได้ object เดี่ยว
        data = {data['index']: data}
    emus = []
    for info in data.values():
        port = info.get('adb_port')
        if not info.get('is_android_started') or not port:
            continue
        host = info.get('adb_host_ip', '127.0.0.1')
        emus.append(Emulator(serial=f'{host}:{port}', port=int(port), name=info.get('name', ''),
                             index=str(info.get('index', '')), source='mumu', extra=info))
    return sorted(emus, key=lambda e: e.port)


def _port_open(port: int, host: str = '127.0.0.1', timeout: float = 0.05) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0


def scan_ports(extra_ports=()) -> list[Emulator]:
    candidates = [16384 + 32 * i for i in range(64)] + list(range(5555, 5587, 2)) + [7555]
    emus = []
    for p in candidates:
        if _port_open(p):
            emus.append(Emulator(serial=f'127.0.0.1:{p}', port=p, source='scan'))
    for p in extra_ports:
        if _port_open(int(p)):
            emus.append(Emulator(serial=f'127.0.0.1:{p}', port=int(p), source='config'))
    return emus


def adb_states() -> dict[str, str]:
    """{serial: state} จาก adb devices"""
    res = adb_global('devices')
    states = {}
    for line in res.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            states[parts[0]] = parts[1]
    return states


def ensure_connected(serial: str) -> bool:
    state = adb_states().get(serial)
    if state == 'device':
        return True
    if state in ('offline', 'unauthorized'):
        adb_global('disconnect', serial, timeout=10)
    res = adb_global('connect', serial, timeout=20)
    if 'connected' not in res.stdout:
        return False
    return adb_states().get(serial) == 'device'


def fixed_devices(config: dict) -> list[Emulator]:
    """config "devices": ["10.0.0.135:5555", ...] = ใช้เฉพาะเครื่องเหล่านี้ (เช่น มือถือจริงผ่าน adb wifi)
    ไม่ใส่ port จะใช้ 5555"""
    emus = []
    for i, d in enumerate(config.get('devices') or []):
        serial = str(d).strip()
        if not serial:
            continue
        if ':' not in serial:
            serial += ':5555'
        port = serial.rsplit(':', 1)[1]
        emus.append(Emulator(serial=serial, port=int(port) if port.isdigit() else 0,
                             name=serial.split(':')[0], index=str(i), source='config'))
    return emus


def discover(config: dict, connect: bool = True) -> list[Emulator]:
    fixed = fixed_devices(config)
    if fixed:   # ระบุเครื่องไว้แล้ว ไม่หา MuMu / ไม่สแกน port (กันไปแตะเครื่องของบอทตัวอื่น)
        if not connect:
            return fixed
        ok = []
        for e in fixed:
            if ensure_connected(e.serial):
                ok.append(e)
            else:
                print(f'[!] ต่อ {e.serial} ไม่ได้')
        return ok

    manager = find_mumu_manager(config.get('mumu_manager_path', ''))
    emus = list_mumu_instances(manager) if manager else []
    if not emus:
        emus = scan_ports(config.get('extra_ports', []))
    else:
        known = {e.port for e in emus}
        emus += [e for e in scan_ports(config.get('extra_ports', [])) if e.source == 'config' and e.port not in known]

    if connect:
        ok, seen = [], set()
        for e in emus:
            if not ensure_connected(e.serial):
                if e.source != 'scan':   # port ที่สแกนเจออาจไม่ใช่ adb ก็ได้ ไม่ต้องเตือน
                    print(f'[!] ต่อ {e.serial} ไม่ได้')
                continue
            # emu ตัวเดียวอาจเปิด adb หลาย port (เช่น 16416 กับ 5557) ใช้ boot_id กันนับซ้ำ
            boot_id = Adb(e.serial).shell('cat /proc/sys/kernel/random/boot_id', timeout=10)
            if boot_id and boot_id in seen:
                if e.source == 'scan':
                    adb_global('disconnect', e.serial, timeout=10)
                continue
            seen.add(boot_id)
            ok.append(e)
        emus = ok
    return emus
