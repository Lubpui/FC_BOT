"""เปิด/ปิด/เช็คสถานะเกม FC Mobile"""
from __future__ import annotations

import re
import time

from .adb import Adb


class Game:
    def __init__(self, adb: Adb, package: str):
        self.adb = adb
        self.package = package

    def installed_version(self) -> str:
        out = self.adb.shell(f'dumpsys package {self.package} | grep -m1 versionName')
        return out.split('=', 1)[1].strip() if '=' in out else ''

    def google_accounts(self) -> int:
        """จำนวนบัญชี Google ใน emu ถ้ามี เกมจะล็อกอิน Play Games เองแล้วได้บัญชีเดิมทุกครั้ง"""
        out = self.adb.shell('dumpsys account | grep -E "Account \\{.*type=com.google\\}"')
        return len([l for l in out.splitlines() if 'type=com.google' in l])

    def launch(self) -> bool:
        res = self.adb.run('shell', 'monkey', '-p', self.package,
                           '-c', 'android.intent.category.LAUNCHER', '1', timeout=20)
        return res.returncode == 0 and 'No activities found' not in res.stdout

    def stop(self):
        self.adb.shell(f'am force-stop {self.package}', timeout=20)

    def is_running(self) -> bool:
        return bool(self.adb.shell(f'pidof {self.package}'))

    def focused_window(self) -> str:
        out = self.adb.shell('dumpsys window | grep -E "mCurrentFocus|mFocusedApp"')
        m = re.search(r'mCurrentFocus=Window\{[^ ]+ [^ ]+ ([^}]+)\}', out)
        if m:
            return m.group(1)
        # ช่วงหน้า splash mCurrentFocus จะเป็น null ใช้ activity ที่โฟกัสแทน
        m = re.search(r'mFocusedApp=ActivityRecord\{[^ ]+ [^ ]+ ([^ }]+)', out)
        return m.group(1) if m else ''

    def is_foreground(self) -> bool:
        return self.package in self.focused_window()

    def wait_foreground(self, timeout: float = 60) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.is_foreground():
                return True
            time.sleep(2)
        return False

    def restart(self, wait: float = 60) -> bool:
        self.stop()
        time.sleep(1)
        self.launch()
        return self.wait_foreground(wait)
