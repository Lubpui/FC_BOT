"""FC Mobile Bot — หน้าจอควบคุม (dark mode)

รัน: python gui.py  (หรือดับเบิลคลิก run_fcbot.bat)
ทุก emu ทำงานเป็น thread ใน process เดียว และ GUI อัปเดตจากคิวทุก 200ms จึงเบา RAM
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from core.accounts import STYLES, AccountStore, dirs_from_config
from core.adb import Adb, find_adb
from core.emulator import discover, find_mumu_manager
from core.game import Game
from core.gacha import boxes_from_text, boxes_to_text, parse_boxes
from core.savefile import restore
from core.screen import Screen
from core.worker import MODES, DeviceWorker

ROOT = Path(__file__).resolve().parent
FONT = 'Leelawadee UI'
BG = '#0f1115'
PANEL = '#171a21'
CARD = '#1d212a'
BORDER = '#2a2f3a'
TEXT = '#e6e8ee'
MUTED = '#8a91a1'
ACCENT = '#22c55e'
STATUS_COLORS = {'run': '#22c55e', 'idle': '#8a91a1', 'err': '#ef4444', 'info': '#60a5fa', 'warn': '#f59e0b'}
MAX_LOG_LINES = 600


def _short_serial(serial: str) -> str:
    """ชื่อเครื่องใน log: MuMu (127.0.0.1:16384) ใช้ port / มือถือผ่าน wifi (10.0.0.135:5555) ใช้ IP
    (เดิมใช้ port อย่างเดียว มือถือทุกเครื่องขึ้นเป็น 5555 เหมือนกันหมด แยกไม่ออก)"""
    host, sep, port = serial.rpartition(':')
    if not sep:
        return serial
    return port if host.startswith('127.') or host == 'localhost' else host


def load_config() -> dict:
    cfg = json.loads((ROOT / 'config.json').read_text(encoding='utf-8'))
    local = ROOT / 'config.local.json'
    if local.exists():
        cfg.update(json.loads(local.read_text(encoding='utf-8')))
    return cfg


def save_local_config(changes: dict):
    local = ROOT / 'config.local.json'
    data = json.loads(local.read_text(encoding='utf-8')) if local.exists() else {}
    data.update(changes)
    local.write_text(json.dumps(data, indent=4, ensure_ascii=False), encoding='utf-8')


def f(size=13, weight='normal'):
    return ctk.CTkFont(family=FONT, size=size, weight=weight)


class DeviceCard(ctk.CTkFrame):
    def __init__(self, master, app: 'App', serial: str, name: str):
        super().__init__(master, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
        self.app, self.serial = app, serial
        self.grid_columnconfigure(1, weight=1)

        self.dot = ctk.CTkLabel(self, text='●', text_color=STATUS_COLORS['idle'], font=f(18))
        self.dot.grid(row=0, column=0, rowspan=2, padx=(14, 6), pady=10)
        title = name or serial
        ctk.CTkLabel(self, text=title, font=f(15, 'bold'), text_color=TEXT, anchor='w').grid(
            row=0, column=1, sticky='w', pady=(10, 0))
        self.info = ctk.CTkLabel(self, text=f'{serial}\nกำลังวัดจอ...', font=f(12), text_color=MUTED,
                                 anchor='w', justify='left')
        self.info.grid(row=1, column=1, sticky='w')
        self.status = ctk.CTkLabel(self, text='พร้อม', font=f(12), text_color=MUTED, anchor='w')
        self.status.grid(row=2, column=1, sticky='w', pady=(0, 10))

        btns = ctk.CTkFrame(self, fg_color='transparent')
        btns.grid(row=0, column=2, rowspan=3, padx=12)
        self.btn_start = ctk.CTkButton(btns, text='▶ เริ่ม', width=78, height=30, font=f(13),
                                       fg_color=ACCENT, hover_color='#16a34a', text_color='#06140b',
                                       command=lambda: app.start_device(serial))
        self.btn_start.grid(row=0, column=0, padx=3, pady=2)
        ctk.CTkButton(btns, text='■ หยุด', width=78, height=30, font=f(12), fg_color='#2b303b',
                      hover_color='#3a404d', command=lambda: app.stop_device(serial)).grid(row=0, column=1, padx=3)
        ctk.CTkButton(btns, text='เปิดเกม', width=78, height=28, font=f(12), fg_color='#2b303b',
                      hover_color='#3a404d', command=lambda: app.launch_game(serial)).grid(row=1, column=0, padx=3, pady=2)
        ctk.CTkButton(btns, text='📷 จับจอ', width=78, height=28, font=f(12), fg_color='#2b303b',
                      hover_color='#3a404d', command=lambda: app.screenshot(serial)).grid(row=1, column=1, padx=3)

    def set_status(self, text: str, color: str = 'info'):
        c = STATUS_COLORS.get(color, MUTED)
        self.status.configure(text=text, text_color=c if color != 'idle' else MUTED)
        self.dot.configure(text_color=c)


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode('dark')
        self.cfg = load_config()
        self.store = self._make_store()
        self.store.clear_locks()          # lock ที่ค้างจากการปิดโปรแกรมรอบก่อน
        self.events: queue.Queue = queue.Queue()
        self.workers: dict[str, DeviceWorker] = {}
        self.cards: dict[str, DeviceCard] = {}
        self.mode_key = 'new'
        self.style_key = self.cfg.get('play_style', 'daily') if self.cfg.get('play_style') in STYLES else 'daily'

        self.title('FC Mobile Bot')
        self.geometry('1060x720')
        self.minsize(900, 600)
        self.configure(fg_color=BG)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        self._build_header()
        self._build_tabs()
        self._build_log()
        self.protocol('WM_DELETE_WINDOW', self.on_close)
        self.after(200, self.poll)
        self.after(300, self.scan)

    def _make_store(self) -> AccountStore:
        inp, out = dirs_from_config(self.cfg, ROOT)
        st = AccountStore(inp, out)
        st.use_output_queue = bool(self.cfg.get('daily_from_output', True))
        return st

    # ------------------------------------------------------------------ layout
    def _build_header(self):
        h = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=0, height=64)
        h.grid(row=0, column=0, sticky='ew')
        h.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(h, text='⚽  FC MOBILE BOT', font=f(20, 'bold'), text_color=TEXT).grid(
            row=0, column=0, padx=18, pady=14)
        self.header_info = ctk.CTkLabel(h, text='', font=f(12), text_color=MUTED)
        self.header_info.grid(row=0, column=1, sticky='w')

        ctk.CTkButton(h, text='⟳ สแกน emu', width=100, font=f(12), fg_color='#2b303b', hover_color='#3a404d',
                      command=self.scan).grid(row=0, column=4, padx=4)
        ctk.CTkButton(h, text='▶ เริ่มทั้งหมด', width=130, font=f(13), fg_color=ACCENT,
                      hover_color='#16a34a', text_color='#06140b', command=self.start_all).grid(row=0, column=5, padx=4)
        ctk.CTkButton(h, text='■ หยุดทั้งหมด', width=130, font=f(12), fg_color='#7f1d1d', hover_color='#991b1b',
                      command=self.stop_all).grid(row=0, column=6, padx=(4, 16))

        # เลือกงาน + แบบเล่น ก่อนกดเริ่ม
        bar = ctk.CTkFrame(h, fg_color='transparent')
        bar.grid(row=1, column=0, columnspan=7, sticky='w', padx=18, pady=(0, 10))
        seg = dict(font=f(12), fg_color=CARD, selected_color='#2b303b', selected_hover_color='#353b48',
                   unselected_color=CARD, unselected_hover_color='#262b35', text_color=TEXT)
        ctk.CTkLabel(bar, text='งาน', font=f(12), text_color=MUTED).pack(side='left', padx=(0, 6))
        self.mode_seg = ctk.CTkSegmentedButton(bar, values=list(MODES.values()), command=self._on_mode, **seg)
        self.mode_seg.set(MODES[self.mode_key])
        self.mode_seg.pack(side='left')
        ctk.CTkLabel(bar, text='แบบเล่น', font=f(12), text_color=MUTED).pack(side='left', padx=(18, 6))
        self.style_seg = ctk.CTkSegmentedButton(bar, values=list(STYLES.values()), command=self._on_style, **seg)
        self.style_seg.set(STYLES[self.style_key])
        self.style_seg.pack(side='left')
        self.style_hint = ctk.CTkLabel(bar, text='', font=f(11), text_color=MUTED)
        self.style_hint.pack(side='left', padx=12)
        # sub mode ของโหมดดอง: ติ๊กแล้วสุ่ม Draft ต่อหลังรับของ (ตั้งตู้/รายชื่อนักเตะในแท็บตั้งค่า)
        self.gacha_chk = ctk.CTkCheckBox(bar, text='สุ่มด้วย', font=f(12), text_color=TEXT, fg_color=ACCENT,
                                         hover_color='#16a34a', border_color=BORDER, command=self._on_gacha)
        if self.cfg.get('gacha_enabled'):
            self.gacha_chk.select()
        self._update_style_hint()

    def _build_tabs(self):
        tabs = ctk.CTkTabview(self, fg_color=PANEL, segmented_button_fg_color=CARD,
                              segmented_button_selected_color='#2b303b', segmented_button_unselected_color=CARD,
                              text_color=TEXT, corner_radius=12)
        tabs.grid(row=1, column=0, sticky='nsew', padx=14, pady=(10, 6))
        self.tabs = tabs
        tabs._segmented_button.configure(font=f(13))
        self.tab_dev = tabs.add('อุปกรณ์')
        self.tab_acc = tabs.add('บัญชี')
        self.tab_set = tabs.add('ตั้งค่า')

        # อุปกรณ์
        self.tab_dev.grid_columnconfigure(0, weight=1)
        self.tab_dev.grid_rowconfigure(0, weight=1)
        self.dev_list = ctk.CTkScrollableFrame(self.tab_dev, fg_color='transparent')
        self.dev_list.grid(row=0, column=0, sticky='nsew')
        self.dev_list.grid_columnconfigure((0, 1), weight=1, uniform='c')
        self.empty_label = ctk.CTkLabel(self.dev_list, text='ยังไม่เจอ emulator — เปิด MuMu แล้วกด สแกน emu',
                                        font=f(13), text_color=MUTED)

        self._build_accounts_tab()
        self._build_settings_tab()

    def _build_accounts_tab(self):
        t = self.tab_acc
        t.grid_columnconfigure(0, weight=1)
        t.grid_rowconfigure(1, weight=3)
        t.grid_rowconfigure(3, weight=2)
        top = ctk.CTkFrame(t, fg_color='transparent')
        top.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        self.acc_stats = ctk.CTkLabel(top, text='', font=f(13), text_color=TEXT)
        self.acc_stats.pack(side='left', padx=4)
        btn = dict(font=f(12), fg_color='#2b303b', hover_color='#3a404d')
        ctk.CTkButton(top, text='เปิด output', width=90, command=lambda: os.startfile(self.store.out_dir),
                      **btn).pack(side='right', padx=4)
        ctk.CTkButton(top, text='เปิด input', width=90, command=lambda: os.startfile(self.store.in_dir),
                      **btn).pack(side='right', padx=4)
        ctk.CTkButton(top, text='⟳ รีเฟรช', width=80, command=self.refresh_accounts, **btn).pack(side='right', padx=4)

        self.acc_box = ctk.CTkTextbox(t, fg_color=CARD, font=ctk.CTkFont(family='Consolas', size=12),
                                      text_color=TEXT, corner_radius=10, wrap='none')
        self.acc_box.grid(row=1, column=0, sticky='nsew')

        ctk.CTkLabel(t, text='ถ้ากดเริ่มตอนนี้จะทำอะไร (เรียงตามลำดับที่จะหยิบไปเล่น)', font=f(12),
                     text_color=MUTED, anchor='w').grid(row=2, column=0, sticky='w', padx=4, pady=(8, 2))
        self.plan_box = ctk.CTkTextbox(t, fg_color=CARD, font=f(12), text_color=TEXT, corner_radius=10,
                                       wrap='none', height=110)
        self.plan_box.grid(row=3, column=0, sticky='nsew')
        self.plan_box.configure(state='disabled')

        load = ctk.CTkFrame(t, fg_color=CARD, corner_radius=10)
        load.grid(row=4, column=0, sticky='ew', pady=(8, 0))
        ctk.CTkLabel(load, text='โหลดบัญชีเข้า emu', font=f(13), text_color=TEXT).pack(side='left', padx=12, pady=10)
        self.load_acc = ctk.CTkOptionMenu(load, values=['-'], width=260, font=f(12), fg_color='#2b303b',
                                          button_color='#353b48')
        self.load_acc.pack(side='left', padx=4)
        self.load_dev = ctk.CTkOptionMenu(load, values=['-'], width=170, font=f(12), fg_color='#2b303b',
                                          button_color='#353b48')
        self.load_dev.pack(side='left', padx=4)
        ctk.CTkButton(load, text='โหลด + เปิดเกม', width=120, font=f(13), fg_color=ACCENT,
                      hover_color='#16a34a', text_color='#06140b', command=self.load_account).pack(side='left', padx=8)

    def _build_settings_tab(self):
        t = self.tab_set
        t.grid_columnconfigure(1, weight=1)
        row = 0

        def label(text):
            nonlocal row
            ctk.CTkLabel(t, text=text, font=f(13), text_color=MUTED, anchor='w').grid(
                row=row, column=0, sticky='w', padx=10, pady=8)

        # โฟลเดอร์ input / output วางคู่กันแบบ PES
        folders = ctk.CTkFrame(t, fg_color='transparent')
        folders.grid(row=row, column=0, columnspan=3, sticky='ew', padx=4, pady=(4, 8))
        folders.grid_columnconfigure((0, 1), weight=1, uniform='fd')
        self.set_in = self._folder_picker(folders, 0, 'โฟลเดอร์ดึงไฟล์มาใช้ (input)', self.store.in_dir)
        self.set_out = self._folder_picker(folders, 1, 'โฟลเดอร์ย้ายไฟล์ไปวาง (output/เก็บ)', self.store.out_dir)
        row += 1
        ctk.CTkLabel(t, text='ฟาร์ม: หยิบไฟล์จาก input (เรียงชื่อ) เล่นจบรอบแล้วเซฟไป output และลบจาก input  ·  '
                            'บัญชีใหม่เก็บที่ output  ·  ใช้โฟลเดอร์เดียวกันทั้งสองช่องได้',
                     font=f(11), text_color=MUTED, anchor='w').grid(row=row, column=0, columnspan=3, sticky='w', padx=10)
        row += 1
        self.set_outq = ctk.CTkCheckBox(t, text='บัญชีใน output กลับมาเล่นวันถัดไปด้วย (Kick Off 7 วัน)', font=f(12),
                                        text_color=TEXT, fg_color=ACCENT, hover_color='#16a34a', border_color=BORDER)
        if self.cfg.get('daily_from_output', True):
            self.set_outq.select()
        self.set_outq.grid(row=row, column=0, columnspan=3, sticky='w', padx=10, pady=(4, 8))
        row += 1
        label('port เพิ่มเติม (ถ้าไม่ใช่ MuMu)')
        self.set_ports = ctk.CTkEntry(t, font=f(12), fg_color=CARD, border_color=BORDER,
                                      placeholder_text='เช่น 5555, 21503')
        ports = ', '.join(map(str, self.cfg.get('extra_ports', [])))
        if ports:
            self.set_ports.insert(0, ports)
        self.set_ports.grid(row=row, column=1, sticky='ew', padx=6)
        row += 1
        label('สุ่ม: ตู้ (ตู้:แบบ:ครั้ง)')
        self.set_boxes = ctk.CTkEntry(t, font=f(12), fg_color=CARD, border_color=BORDER,
                                      placeholder_text='เช่น 3:1:5, 6:10:0  = ตู้ 3 กด 1 DRAFT 5 ครั้ง, ตู้ 6 กด 10 DRAFTS จนหมด')
        if parse_boxes(self.cfg):
            self.set_boxes.insert(0, boxes_to_text(parse_boxes(self.cfg)))
        self.set_boxes.grid(row=row, column=1, sticky='ew', padx=6)
        row += 1
        ctk.CTkLabel(t, text='ตู้ = ลำดับในรายการซ้ายของหน้า DRAFT นับจากบน (เปลี่ยนตามอีเวนต์)  ·  แบบ = 1 หรือ 10  ·  '
                            'ครั้ง = กดกี่ครั้ง (0 = จนตั๋ว/เพชรหมด)',
                     font=f(11), text_color=MUTED, anchor='w').grid(row=row, column=0, columnspan=3, sticky='w', padx=10)
        row += 1
        label('สุ่ม: นักเตะที่ต้องการ')
        self.set_wanted = ctk.CTkEntry(t, font=f(12), fg_color=CARD, border_color=BORDER,
                                       placeholder_text='เช่น MARCELO, PETIT  (ได้ตัวไหน ชื่อจะไปอยู่หน้าชื่อไฟล์)')
        if self.cfg.get('gacha_wanted'):
            self.set_wanted.insert(0, ', '.join(self.cfg['gacha_wanted']))
        self.set_wanted.grid(row=row, column=1, sticky='ew', padx=6)
        row += 1
        self.set_buy = ctk.CTkCheckBox(t, text='ตั๋วหมด -> ซื้อตั๋วด้วยเพชร (ใบละ 3,000) ไม่ใช้ FC Points', font=f(12),
                                       text_color=TEXT, fg_color=ACCENT, hover_color='#16a34a', border_color=BORDER)
        if self.cfg.get('gacha_buy_gems', True):
            self.set_buy.select()
        self.set_buy.grid(row=row, column=0, columnspan=3, sticky='w', padx=10, pady=(4, 8))
        row += 1
        ctk.CTkButton(t, text='บันทึก', width=100, font=f(13), fg_color=ACCENT, hover_color='#16a34a',
                      text_color='#06140b', command=self._save_settings).grid(row=row, column=1, sticky='w', padx=6, pady=10)
        row += 1

        mumu = find_mumu_manager(self.cfg.get('mumu_manager_path', ''))
        try:
            adb = find_adb()
        except FileNotFoundError as e:
            adb = str(e)
        from core.vision import tesseract
        info = (f'adb: {adb}\nMuMuManager: {mumu or "ไม่เจอ (จะสแกน port แทน)"}\n'
                f'Tesseract: {tesseract().pytesseract.tesseract_cmd}\n'
                f'จอฐาน: {self.cfg["base_resolution"][0]}x{self.cfg["base_resolution"][1]}  ·  '
                f'เกม: {self.cfg["package"]}\nไฟล์เซฟ: {", ".join(self.cfg["save_paths"])}')
        ctk.CTkLabel(t, text=info, font=f(12), text_color=MUTED, justify='left', anchor='w').grid(
            row=row, column=0, columnspan=3, sticky='w', padx=10, pady=(16, 0))

    def _folder_picker(self, master, col: int, title: str, value) -> ctk.CTkEntry:
        box = ctk.CTkFrame(master, fg_color=CARD, corner_radius=10)
        box.grid(row=0, column=col, sticky='ew', padx=6)
        box.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(box, text=title, font=f(12), text_color=MUTED, anchor='w').grid(
            row=0, column=0, columnspan=2, sticky='w', padx=10, pady=(8, 2))
        e = ctk.CTkEntry(box, font=f(12), fg_color=PANEL, border_color=BORDER)
        e.insert(0, str(value))
        e.grid(row=1, column=0, sticky='ew', padx=(10, 4), pady=(0, 10))
        ctk.CTkButton(box, text='เลือก...', width=64, font=f(12), fg_color='#2b303b', hover_color='#3a404d',
                      command=lambda: self._browse_into(e)).grid(row=1, column=1, padx=(0, 10), pady=(0, 10))
        return e

    def _build_log(self):
        self.log_box = ctk.CTkTextbox(self, height=170, fg_color=PANEL, text_color='#c9cdd6',
                                      font=ctk.CTkFont(family='Consolas', size=12), corner_radius=12)
        self.log_box.grid(row=2, column=0, sticky='ew', padx=14, pady=(0, 14))
        self.log_box.configure(state='disabled')

    # ------------------------------------------------------------------ actions
    def log(self, msg: str, serial: str = ''):
        line = f'{time.strftime("%H:%M:%S")}  {_short_serial(serial) + "  " if serial else ""}{msg}\n'
        self.log_box.configure(state='normal')
        self.log_box.insert('end', line)
        lines = int(self.log_box.index('end-1c').split('.')[0])
        if lines > MAX_LOG_LINES:
            self.log_box.delete('1.0', f'{lines - MAX_LOG_LINES}.0')
        self.log_box.see('end')
        self.log_box.configure(state='disabled')
        try:
            (ROOT / 'logs').mkdir(exist_ok=True)
            with open(ROOT / 'logs' / f'fcbot_{time.strftime("%Y%m%d")}.log', 'a', encoding='utf-8') as fp:
                fp.write(line)
        except OSError:
            pass

    def _on_mode(self, label: str):
        self.mode_key = next(k for k, v in MODES.items() if v == label)
        self._update_style_hint()
        self.refresh_accounts()

    def _on_gacha(self):
        on = bool(self.gacha_chk.get())
        save_local_config({'gacha_enabled': on})
        self.cfg['gacha_enabled'] = on
        self._update_style_hint()
        self.refresh_accounts()

    def _on_style(self, label: str):
        self.style_key = next(k for k, v in STYLES.items() if v == label)
        save_local_config({'play_style': self.style_key})
        self.cfg['play_style'] = self.style_key
        self._update_style_hint()
        self.refresh_accounts()

    def _update_style_hint(self):
        if self.mode_key == 'dong':
            self.style_seg.pack_forget()
            self.gacha_chk.pack(side='left', padx=(0, 8), before=self.style_hint)
            boxes = parse_boxes(self.cfg)
            txt = ('ทุกบัญชีวันละครั้ง: รับของ' + (f' + สุ่ม ตู้ {boxes_to_text(boxes) or "(ยังไม่ตั้ง)"} (ตู้:แบบ:ครั้ง)'
                                                   if self.cfg.get('gacha_enabled') else ''))
            self.style_hint.configure(text=txt)
            return
        self.gacha_chk.pack_forget()
        if not self.style_seg.winfo_ismapped():
            self.style_seg.pack(side='left', before=self.style_hint)
        self.style_hint.configure(text='รอบแรกเล่นจน Kick Off ครบ วันต่อไปรับของอย่างเดียว'
                                  if self.style_key == 'all' else 'H2H วันละ 5 นัด + งานรายวัน ทุกวัน')

    def _bg(self, fn, *args):
        threading.Thread(target=fn, args=args, daemon=True).start()

    def scan(self):
        self.header_info.configure(text='กำลังสแกน...')
        self._bg(self._scan_worker)

    def _scan_worker(self):
        try:
            emus = discover(self.cfg)
        except Exception as e:
            self.events.put(('log', '', f'สแกนไม่ได้: {e}'))
            emus = []
        self.events.put(('scanned', emus))
        for e in emus:
            try:
                scr = Screen(Adb(e.serial), tuple(self.cfg['base_resolution']))
                w, h = scr.measure()
                game = Game(scr.adb, self.cfg['package'])
                ver = game.installed_version() or 'ไม่มีเกม'
                warn = '' if scr.aspect_ok else '  ·  ⚠ จอไม่ใช่ 16:9'
                if game.google_accounts():
                    warn += '\n⚠ มีบัญชี Google (สร้างบัญชีใหม่ไม่ได้)'
                root = scr.adb.root_mode or 'no root'
                self.events.put(('devinfo', e.serial,
                                 f'{e.serial}\n{w}x{h} (x{scr.sx:.2f})  ·  {root}  ·  FC {ver}{warn}'))
            except Exception as ex:
                self.events.put(('devinfo', e.serial, f'{e.serial}  ·  ⚠ {ex}'))

    def _on_scanned(self, emus):
        for e in emus:
            if e.serial in self.cards:
                continue
            card = DeviceCard(self.dev_list, self, e.serial, e.name)
            i = len(self.cards)
            card.grid(row=i // 2, column=i % 2, sticky='ew', padx=6, pady=6)
            self.cards[e.serial] = card
            self.workers[e.serial] = DeviceWorker(e.serial, self.cfg, self.store, self.events)
        if self.cards:
            self.empty_label.grid_forget()
        else:
            self.empty_label.grid(row=0, column=0, columnspan=2, pady=40)
        self.header_info.configure(text=f'เจอ {len(emus)} emu')
        self.load_dev.configure(values=list(self.cards) or ['-'])
        if self.cards:
            self.load_dev.set(next(iter(self.cards)))
        self.refresh_accounts()

    def start_device(self, serial):
        w = self.workers.get(serial)
        if w and not w.running:
            w.start(self.mode_key, self.style_key)
            self.log(f'เริ่ม: {MODES[self.mode_key]} · {STYLES[self.style_key]}', serial)

    def stop_device(self, serial):
        w = self.workers.get(serial)
        if w and w.running:
            w.stop()
            self.cards[serial].set_status('กำลังหยุด...', 'warn')

    def start_all(self):
        for s in self.workers:
            self.start_device(s)

    def stop_all(self):
        for s in self.workers:
            self.stop_device(s)

    def launch_game(self, serial):
        self._bg(lambda: Game(Adb(serial), self.cfg['package']).launch())
        self.log('สั่งเปิดเกม', serial)

    def screenshot(self, serial):
        def job():
            raw, base = Screen(Adb(serial), tuple(self.cfg['base_resolution'])).save(ROOT / 'screens')
            self.events.put(('log', serial, f'จับจอ -> {base or raw}'))
            os.startfile(base or raw)
        self._bg(job)

    def refresh_accounts(self):
        rows = self.store.summary(self.style_key, int(self.cfg.get('h2h_matches', 5)), mode=self.mode_key,
                                  gacha=bool(self.cfg.get('gacha_enabled')))
        done = sum(r['daily_today'] for r in rows)
        n_in = sum('IN' in r['where'] and r['where'] != 'IN=OUT' for r in rows)
        todo = sum(r['plan']['action'] != 'skip' and not r['locked'] for r in rows)
        where = 'โฟลเดอร์เดียว' if self.store.single else f'input {n_in}  ·  output {len(rows) - n_in}'
        self.acc_stats.configure(text=f'บัญชีทั้งหมด {len(rows)} ({where})   ·   ทำวันนี้แล้ว {done}   ·   '
                                      f'รอเล่น {todo}')
        self.acc_box.configure(state='normal')
        self.acc_box.delete('1.0', 'end')
        self.acc_box.insert('end', f'{"#":<4}{"ACCOUNT":<30}{"WHERE":<8}{"STAGE":<16}{"STYLE":<7}{"KICKOFF":<9}'
                                   f'{"H2H":<5}{"LAST DAILY":<12}NOTE\n')
        self.acc_box.insert('end', '─' * 110 + '\n')
        for i, r in enumerate(rows, 1):
            mark = ' 🔒' if r['locked'] else ''
            self.acc_box.insert('end', f'{i:<4}{r["name"] + mark:<30}{r["where"]:<8}{r["stage"]:<16}'
                                       f'{r["style"] or "-":<7}{r["ko"]:<9}{r["h2h"]:<5}'
                                       f'{r["last_daily"]:<12}{r["note"][:40]}\n')
        self.acc_box.configure(state='disabled')
        self.plan_box.configure(state='normal')
        self.plan_box.delete('1.0', 'end')
        if self.mode_key == 'dong':
            dong_done = sum(r['last_dong'] == time.strftime('%Y-%m-%d') for r in rows)
            self.plan_box.insert('end', f'โหลดดอง: ทำแล้ววันนี้ {dong_done}/{len(rows)}  ·  '
                                        f'มีนักเตะที่ต้องการ {sum(bool(r["players"]) for r in rows)} บัญชี\n')
        if self.mode_key == 'new':
            self.plan_box.insert('end', 'งานที่เลือก = สร้างบัญชีใหม่: ไม่แตะบัญชีด้านล่าง บัญชีใหม่จะเก็บที่ output\n'
                                        '(ถ้าเปลี่ยนเป็นฟาร์มบัญชีเดิม จะทำตามนี้)\n')
        for i, r in enumerate(rows, 1):
            self.plan_box.insert('end', f'{i}. {r["name"]}: {r["preview"]}\n')
        if not rows:
            self.plan_box.insert('end', 'ไม่มีไฟล์ .fcsave ในโฟลเดอร์ input/output\n')
        self.plan_box.configure(state='disabled')
        names = sorted(r['name'] for r in rows) or ['-']
        self.load_acc.configure(values=names)
        if self.load_acc.get() not in names:
            self.load_acc.set(names[0])

    def load_account(self):
        name, serial = self.load_acc.get(), self.load_dev.get()
        if name == '-' or serial == '-':
            return
        if self.workers.get(serial) and self.workers[serial].running:
            self.log('emu นี้กำลังทำงานอยู่ หยุดก่อน', serial)
            return

        def job():
            try:
                restore(Adb(serial), self.cfg['package'], self.store.path(name))
                Game(Adb(serial), self.cfg['package']).launch()
                self.events.put(('log', serial, f'โหลดบัญชี {name} แล้ว เปิดเกม'))
            except Exception as e:
                self.events.put(('log', serial, f'โหลดบัญชีไม่สำเร็จ: {e}'))
        self._bg(job)

    def _browse_into(self, entry: ctk.CTkEntry):
        d = filedialog.askdirectory(initialdir=entry.get() or str(ROOT))
        if d:
            entry.delete(0, 'end')
            entry.insert(0, d)

    def _save_settings(self):
        if any(w.running for w in self.workers.values()):
            self.log('มี emu ทำงานอยู่ หยุดก่อนค่อยเปลี่ยนโฟลเดอร์')
            return
        ports = [int(p) for p in self.set_ports.get().replace(' ', '').split(',') if p.isdigit()]
        inp, out = self.set_in.get().strip(), self.set_out.get().strip()
        boxes_txt = self.set_boxes.get().strip()
        boxes = boxes_from_text(boxes_txt)
        if boxes_txt and not boxes:
            self.log('ช่องตู้สุ่มเขียนไม่ถูก ต้องเป็น ตู้:แบบ:ครั้ง เช่น 3:1:5, 6:10:0 (แบบ = 1 หรือ 10)')
            return
        wanted = [w.strip() for w in self.set_wanted.get().split(',') if w.strip()]
        save_local_config({'input_dir': inp, 'output_dir': out or inp, 'extra_ports': ports,
                           'daily_from_output': bool(self.set_outq.get()),
                           'gacha_boxes': boxes, 'gacha_wanted': wanted, 'gacha_buy_gems': bool(self.set_buy.get())})
        self.cfg = load_config()
        self.store = self._make_store()
        for w in self.workers.values():
            w.cfg, w.store = self.cfg, self.store
        self._update_style_hint()
        self.refresh_accounts()
        self.log(f'บันทึกการตั้งค่าแล้ว  input={self.store.in_dir}  output={self.store.out_dir}  '
                 f'สุ่ม={boxes_to_text(boxes) or "-"}  นักเตะ={", ".join(wanted) or "-"}')

    # ------------------------------------------------------------------ event loop
    def poll(self):
        refresh = False
        try:
            for _ in range(200):
                ev = self.events.get_nowait()
                kind = ev[0]
                if kind == 'log':
                    self.log(ev[2], ev[1])
                    refresh = refresh or 'เก็บบัญชี' in ev[2] or 'โหลดบัญชี' in ev[2]
                elif kind == 'status' and ev[1] in self.cards:
                    self.cards[ev[1]].set_status(ev[2], ev[3])
                    refresh = True
                elif kind == 'scanned':
                    self._on_scanned(ev[1])
                elif kind == 'devinfo' and ev[1] in self.cards:
                    self.cards[ev[1]].info.configure(text=ev[2])
        except queue.Empty:
            pass
        if refresh:
            self.refresh_accounts()
        self.after(200, self.poll)

    def on_close(self):
        self.stop_all()
        self.destroy()


def _install_crash_log():
    """pythonw ไม่มีหน้าจอ error: บันทึก exception ทุกแบบลง logs/crash.log"""
    import threading, traceback
    log = ROOT / 'logs' / 'crash.log'

    def write(kind, et, ev, tb):
        log.parent.mkdir(exist_ok=True)
        with open(log, 'a', encoding='utf-8') as fp:
            fp.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {kind}\n{''.join(traceback.format_exception(et, ev, tb))}")
    sys.excepthook = lambda et, ev, tb: write('main', et, ev, tb)
    threading.excepthook = lambda a: write(f'thread {a.thread.name if a.thread else ""}', a.exc_type, a.exc_value,
                                           a.exc_traceback)
    ctk.CTk.report_callback_exception = lambda self, et, ev, tb: write('tk-callback', et, ev, tb)


if __name__ == '__main__':
    _install_crash_log()
    if hasattr(sys.stdout, 'reconfigure') and sys.stdout:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    App().mainloop()
