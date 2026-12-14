"""ตัวห่อคำสั่ง adb ใช้ร่วมกันทุกส่วนของบอท

ปรับจากของเดิม (PES_BOT adb_run):
- ทุกคำสั่งมี timeout และไม่เด้งหน้าต่าง console บน Windows
- เลือก adb จาก PATH ก่อนเสมอ เพราะถ้าใช้ adb คนละเวอร์ชันกับบอทตัวอื่นที่รันอยู่
  adb server จะถูก kill แล้วต่อใหม่ ทำให้บอทตัวอื่น (PES_BOT) หลุดไปด้วย
- รู้เองว่า emu ตัวนั้น adbd เป็น root หรือต้องใช้ su
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from functools import cached_property

_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
_adb_exe: str | None = None


def find_adb() -> str:
    global _adb_exe
    if _adb_exe:
        return _adb_exe
    exe = os.environ.get('FCBOT_ADB') or shutil.which('adb')
    if not exe:
        # ไม่มี adb ใน PATH ใช้ตัวที่มากับ MuMu แทน
        from .emulator import find_mumu_dir
        d = find_mumu_dir()
        if d and (d / 'adb.exe').exists():
            exe = str(d / 'adb.exe')
    if not exe:
        raise FileNotFoundError('หา adb ไม่เจอ: ใส่ adb ใน PATH หรือตั้ง env FCBOT_ADB')
    _adb_exe = exe
    return exe


def adb_global(*args: str, timeout: float = 20) -> subprocess.CompletedProcess:
    """คำสั่ง adb ที่ไม่ผูกกับเครื่องไหน เช่น devices, connect"""
    return subprocess.run([find_adb(), *args], capture_output=True, text=True,
                          encoding='utf-8', errors='replace',
                          timeout=timeout, creationflags=_NO_WINDOW)


class AdbError(RuntimeError):
    pass


class Adb:
    def __init__(self, serial: str):
        self.serial = serial

    def run(self, *args: str, timeout: float = 20, binary: bool = False,
            check: bool = False) -> subprocess.CompletedProcess:
        cmd = [find_adb(), '-s', self.serial, *args]
        try:
            if binary:
                res = subprocess.run(cmd, capture_output=True, timeout=timeout,
                                     creationflags=_NO_WINDOW)
            else:
                res = subprocess.run(cmd, capture_output=True, text=True,
                                     encoding='utf-8', errors='replace',
                                     timeout=timeout, creationflags=_NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            raise AdbError(f'{self.serial}: timeout {timeout}s: {" ".join(args)}') from e
        if check and res.returncode != 0:
            err = res.stderr if not binary else res.stderr.decode(errors='replace')
            raise AdbError(f'{self.serial}: {" ".join(args)} -> {err.strip()}')
        return res

    def shell(self, command: str, timeout: float = 20, check: bool = False) -> str:
        res = self.run('shell', command, timeout=timeout, check=check)
        return res.stdout.strip()

    @cached_property
    def root_mode(self) -> str:
        """'adbd' = adbd เป็น root อยู่แล้ว, 'su' = ต้องผ่าน su, '' = ไม่มี root"""
        if self.shell('id -u') == '0':
            return 'adbd'
        self.run('root', timeout=10)  # ลองสลับ adbd เป็น root (MuMu ส่วนใหญ่ทำได้)
        self.run('wait-for-device', timeout=15)
        if self.shell('id -u') == '0':
            return 'adbd'
        if self.shell("su -c 'id -u'") == '0':
            return 'su'
        return ''

    def sudo(self, command: str, timeout: float = 30, check: bool = False) -> str:
        """รันคำสั่งแบบ root ไม่ว่า emu จะเป็น root แบบไหน"""
        mode = self.root_mode
        if mode == 'adbd':
            return self.shell(command, timeout=timeout, check=check)
        if mode == 'su':
            return self.shell(f'su -c {shlex.quote(command)}', timeout=timeout, check=check)
        raise AdbError(f'{self.serial}: emu นี้ไม่มี root (ต้องเปิด root ในตั้งค่า MuMu)')

    def push(self, local: str, remote: str, timeout: float = 120):
        self.run('push', local, remote, timeout=timeout, check=True)

    def pull(self, remote: str, local: str, timeout: float = 120):
        self.run('pull', remote, local, timeout=timeout, check=True)
