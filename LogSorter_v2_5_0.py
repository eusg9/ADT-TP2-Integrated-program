#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LogSorter v2.5.0 (Server-select search monitoring)
- 실시간 모니터링: tpapp{1,2,3}/{error,search} 디렉토리 tail -F 감시
- [신규] 메세지타입 표준순서 정렬 (타입 1차 + 시간 2차)
- [신규] 입력 정제(프롬프트/비CSV/중복 라인 제거) 및 다중서버 병합
- [신규] {deviceID}.log 수동 저장 → {기준}/report
- [신규] HTML 진단 리포트 생성 (세션종료 / 미연결 / 추가조사)
- [신규] 에러 패널 더블클릭 → search 자동 필터
- [v2.4.0] 좌측 패널: 사용자 지정 실시간 로그파일 tail (error 폴더 감시 대체)
- [v2.4.0] 실시간 타입정렬을 로그분석 로직과 통합, PyInstaller exe 빌드 지원
"""
import os
import re
import queue
import webbrowser
import tkinter as tk
from datetime import datetime
from tkinter import ttk, filedialog, messagebox
from typing import Dict, List, Iterator, Optional, Tuple
from dataclasses import dataclass, field
import threading
import time

# ===== Rounded Button Helper =====
class RoundedButton(tk.Canvas):
    def __init__(self, parent, text="", command=None, width=120, height=34, radius=10,
                 bg="#4f46e5", fg="#ffffff", hover_bg="#4338ca", font=("Segoe UI", 10, "bold"), **kwargs):
        # Resolve parent background safely (ttk widgets may lack 'bg')
        parent_bg = None
        try:
            parent_bg = parent.cget("background")
        except Exception:
            try:
                st = ttk.Style()
                cls = parent.winfo_class()
                parent_bg = st.lookup(cls, "background") or st.lookup("TFrame", "background")
            except Exception:
                parent_bg = None
        if not parent_bg:
            try:
                parent_bg = parent.master.cget("background")
            except Exception:
                parent_bg = "#F0F0F0"
        super().__init__(parent, width=width, height=height, highlightthickness=0, bd=0, background=parent_bg, **kwargs)
        self._btn_w, self._btn_h, self._btn_r = width, height, radius
        self._bg, self._fg, self._hover_bg = bg, fg, hover_bg
        self._command = command
        # Draw rounded shape
        self._shape = self._draw_round_rect(2, 2, width-2, height-2, radius, fill=bg, outline="")
        self._label = self.create_text(width//2, height//2, text=text, fill=fg, font=font)
        # Bind interactions
        self.bind("<Enter>", lambda e: self.itemconfigure(self._shape, fill=self._hover_bg))
        self.bind("<Leave>", lambda e: self.itemconfigure(self._shape, fill=self._bg))
        self.bind("<Button-1>", self._on_click)
        self.bind("<Key-Return>", self._on_click)
        self.configure(cursor="hand2")

    def _on_click(self, event=None):
        if callable(self._command):
            try:
                self._command()
            except Exception as e:
                try:
                    messagebox.showerror("오류", f"버튼 동작 중 오류: {e}")
                except Exception:
                    pass

    def _draw_round_rect(self, x1, y1, x2, y2, r, **kwargs):
        points = [
            x1+r, y1,
            x2-r, y1,
            x2, y1,
            x2, y1+r,
            x2, y2-r,
            x2, y2,
            x2-r, y2,
            x1+r, y2,
            x1, y2,
            x1, y2-r,
            x1, y1+r,
            x1, y1
        ]
        return self.create_polygon(*points, smooth=True, **kwargs)

import tkinter.font as tkfont

# ===== Treeview copy helpers (드래그 선택 후 Ctrl+C 복사 지원) =====
def tree_copy_selection(tv, include_header: bool = False) -> int:
    """Copy selected Treeview rows to clipboard as tab-separated text.
    Returns number of rows copied."""
    try:
        items = tv.selection()
        if not items:
            return 0
        lines = []
        if include_header:
            lines.append("\t".join(str(c) for c in tv["columns"]))
        for iid in items:
            values = tv.item(iid, "values")
            lines.append("\t".join(str(v) for v in values))
        text = "\n".join(lines)
        tv.clipboard_clear()
        tv.clipboard_append(text)
        try:
            tv.update_idletasks()  # ensure clipboard is flushed
        except Exception:
            pass
        return len(items)
    except Exception:
        return 0

def tree_select_all(tv):
    """Select all rows in a Treeview."""
    try:
        children = tv.get_children("")
        if children:
            tv.selection_set(children)
    except Exception:
        pass

def tree_bind_copy(tv):
    """Bind Ctrl+C / Ctrl+A copy shortcuts to a Treeview."""
    try:
        tv.bind("<Control-c>", lambda e, t=tv: (tree_copy_selection(t), "break")[1])
        tv.bind("<Control-C>", lambda e, t=tv: (tree_copy_selection(t), "break")[1])
        tv.bind("<Control-Insert>", lambda e, t=tv: (tree_copy_selection(t), "break")[1])
        tv.bind("<Control-a>", lambda e, t=tv: (tree_select_all(t), "break")[1])
        tv.bind("<Control-A>", lambda e, t=tv: (tree_select_all(t), "break")[1])
    except Exception:
        pass


# 메세지타입 표준순서 (디바이스 호 흐름 정렬용). 미정의 타입은 99(미분류).
MSG_TYPE_ORDER: Dict[str, int] = {
    "MCON": 1, "MSUB": 2, "MPIN": 3, "ENLIST": 4, "TEL1": 5, "TEL2": 6,
    "REST": 7, "NOTI": 8, "RPCONE": 9, "RPCTWO": 10, "MCLS": 11,
}
SORT_TYPE_LABEL = "메세지타입 순서"

# 실시간 모니터링 대상 서버(hostname) 목록 (폴더명으로 사용)
SERVER_LIST = ["ADT-TPAPP#1", "ADT-TPAPP#2", "ADT-TPAPP#3", "TPAPP#1", "TPAPP#2", "TPAPP#3", "TPSB#1"]


# Configuration
@dataclass
class Config:
    APP_NAME: str = "LogSorter"
    VERSION: str = "2.5.0"
    DEFAULT_CHUNK: int = 50000
    MAX_CHUNK: int = 1000000
    MIN_CHUNK: int = 1000
    COLUMNS: Tuple[str, ...] = ("HOSTNAME", "TYPE", "REQ_TIME", "RSP_TIME", 
                               "DEVICE", "SERVICE", "STATUS", "Session ID", "Error Reason", "Difference Time")
    TYPE_TOKENS: frozenset = frozenset({"REST", "MCON", "MSUB", "SUB", "REP",
                                       "TEL1", "TEL2", "RPCONE", "RPCTWO",
                                       "MPIN", "MCLS", "ETC", "NOTI", "ENLIST", "CTL"})
    TIME_KEYS: Dict[str, str] = field(default_factory=lambda: {"요청시간(3열)": "REQ_TIME", "응답시간(4열)": "RSP_TIME"})
    TYPE_PRIORITY: Dict[str, int] = field(default_factory=lambda: {"MCON": 2, "MSUB": 1})
    SORT_TYPE_LABEL: str = SORT_TYPE_LABEL

# Compiled regex patterns for better performance
class RegexCache:
    _instance = None
    _patterns = {}
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    
    def get_pattern(self, name: str) -> re.Pattern:
        if name not in self._patterns:
            if name == "adt_tpapp":
                self._patterns[name] = re.compile(r'adt[\W_]*tpapp[\W_]*([1-3])(?!\d)', re.IGNORECASE)
            elif name == "tpapp":
                self._patterns[name] = re.compile(r'(?<![a-z0-9])tpapp[\W_]*([1-3])(?!\d)', re.IGNORECASE)
        return self._patterns[name]

regex_cache = RegexCache()

# Data processing utilities
class LogProcessor:
    @staticmethod
    def map_evt_display(evt_text: str) -> str:
        """Extract and normalize host tags with cached regex patterns."""
        if not evt_text:
            return ""
        
        s = str(evt_text).strip()
        if not s:
            return s
        
        # Try ADT-TPAPP pattern first
        match = regex_cache.get_pattern("adt_tpapp").search(s)
        if match:
            return f"ADT-TPAPP{match.group(1)}"
        
        # Try standalone TPAPP pattern
        match = regex_cache.get_pattern("tpapp").search(s)
        if match:
            return f"TPAPP{match.group(1)}"
        
        return evt_text

    @staticmethod
    def fmt_time14(s: str) -> str:
        """Format 14-digit timestamp with validation."""
        if not s or len(s) != 14 or not s.isdigit():
            return s or ""
        return f"{s[0:4]}/{s[4:6]}/{s[6:8]} {s[8:10]}:{s[10:12]}:{s[12:14]}"

    @staticmethod
    def extract_host_tag(text: str) -> str:
        """Extract canonical host tag from text."""
        try:
            mapped = LogProcessor.map_evt_display(text or "")
            if mapped:
                upper = mapped.upper()
                if upper.startswith("ADT-TPAPP") or upper.startswith("TPAPP"):
                    return mapped
        except Exception:
            pass
        return ""

    @staticmethod
    def infer_hostname_from_row(row: Dict[str, str]) -> str:
        """Infer hostname from row data with priority order."""
        try:
            # Check current HOSTNAME first
            current = str(row.get("HOSTNAME", "")).strip()
            tag = LogProcessor.extract_host_tag(current)
            if tag:
                return tag
            
            # Skip if it's a type token
            if current.upper() in Config.TYPE_TOKENS:
                current = ""
            
            # Check other fields in priority order
            for key in ("DEVICE", "SERVICE", "URL", "COL9", "COL10"):
                value = row.get(key, "")
                tag = LogProcessor.extract_host_tag(str(value))
                if tag:
                    return tag
            
            return current
        except Exception:
            return str(row.get("HOSTNAME", ""))

    # ANSI/VT100 이스케이프 코드 제거용 패턴 (XShell 로그에 섞이는 색상 코드 등)
    _ANSI_RE = re.compile(r'\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')

    @staticmethod
    def strip_ansi(s: str) -> str:
        """ANSI 이스케이프 코드 및 제어문자 제거."""
        s = LogProcessor._ANSI_RE.sub('', s)
        # BEL(\x07), BS(\x08), CR(\r) 등 남은 제어문자도 제거
        return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', s).strip()

    @staticmethod
    def parse_line(line: str) -> Dict[str, str]:
        """Parse a single line into a row dictionary."""
        line = LogProcessor.strip_ansi(line)
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < len(Config.COLUMNS):
            parts.extend([""] * (len(Config.COLUMNS) - len(parts)))
        
        row = dict(zip(Config.COLUMNS, parts[:len(Config.COLUMNS)]))
        
        # Normalize hostname
        try:
            row["HOSTNAME"] = LogProcessor.map_evt_display(row.get("HOSTNAME", ""))
            inferred = LogProcessor.infer_hostname_from_row(row)
            if inferred and inferred != row.get("HOSTNAME", ""):
                row["HOSTNAME"] = inferred
        except Exception:
            pass
        
        return row

    @staticmethod
    def msg_type_rank(type_text: str) -> int:
        """메세지타입 표준순서 순위 반환 (미정의=99)."""
        t = str(type_text or "").strip().upper()
        return MSG_TYPE_ORDER.get(t, 99)

    @staticmethod
    def is_valid_log_line(line: str) -> bool:
        """유효 로그 라인 판정: 3열(REQ_TIME)이 14자리 숫자여야 함.
        XShell ANSI 코드 포함 라인도 정제 후 판정."""
        if not line:
            return False
        line = LogProcessor.strip_ansi(line)
        parts = line.split(",")
        if len(parts) < 7:
            return False
        t = parts[2].strip()
        return len(t) == 14 and t.isdigit()

    @staticmethod
    def parse_dt(s: str):
        """14자리 타임스탬프 → datetime (실패 시 None)."""
        digits = re.sub(r"\D", "", str(s or ""))
        if len(digits) != 14:
            return None
        try:
            return datetime.strptime(digits, "%Y%m%d%H%M%S")
        except Exception:
            return None



class ProgressOverlay:
    """Overlay implemented with two Toplevels (dim backdrop + card). Centers on parent and follows moves/resizes."""
    def __init__(self, root):
        self.root = root  # Tk or Toplevel
        self._visible = False

        # Backdrop
        self.backdrop = tk.Toplevel(self.root)
        self.backdrop.withdraw()
        self.backdrop.overrideredirect(True)
        try:
            self.backdrop.attributes("-alpha", 0.35)
        except Exception:
            pass
        self.backdrop.configure(bg="#0b1220")

        # Card
        self.card = tk.Toplevel(self.root)
        self.card.withdraw()
        self.card.overrideredirect(True)
        self.card.configure(bg="#0f172a")

        # Content
        self.msg_var = tk.StringVar(value="")
        self.perc_var = tk.StringVar(value="")

        frm = tk.Frame(self.card, bg="#0f172a")
        frm.pack(padx=18, pady=18)

        self.title_lbl = tk.Label(frm, textvariable=self.msg_var, bg="#0f172a", fg="#e5e7eb",
                                  font=("Segoe UI", 11, "bold"))
        self.title_lbl.pack(padx=8, pady=(4, 10))

        try:
            style = ttk.Style()
            style.layout("Overlay.Horizontal.TProgressbar", style.layout("Horizontal.TProgressbar"))
            style.configure("Overlay.Horizontal.TProgressbar",
                            troughcolor="#1f2937", background="#22c55e",
                            bordercolor="#1f2937", lightcolor="#22c55e", darkcolor="#22c55e",
                            thickness=14)
        except Exception:
            pass

        self.progress_bar = ttk.Progressbar(frm, length=420, maximum=100,
                                            mode="indeterminate",
                                            style="Overlay.Horizontal.TProgressbar")
        self.progress_bar.pack(padx=8, pady=(0, 8))

        self.perc_lbl = tk.Label(frm, textvariable=self.perc_var, bg="#0f172a", fg="#9ca3af",
                                 font=("Segoe UI", 10))
        self.perc_lbl.pack(padx=8, pady=(0, 2))

        # Recenter when parent moves/resizes
        try:
            self.root.bind("<Configure>", self._on_parent_configure, add="+")
        except Exception:
            pass

    def _on_parent_configure(self, event=None):
        if self._visible:
            self._place()

    def _place(self):
        try:
            self.root.update_idletasks()
        except Exception:
            pass
        rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
        rw, rh = self.root.winfo_width(), self.root.winfo_height()
        if rw <= 1 or rh <= 1:
            rw = self.root.winfo_screenwidth()
            rh = self.root.winfo_screenheight()
        # Backdrop covers parent
        try:
            self.backdrop.geometry(f"{rw}x{rh}+{rx}+{ry}")
        except Exception:
            pass
        # Card size and center
        try:
            self.card.update_idletasks()
            cw = max(480, self.card.winfo_reqwidth())
            ch = max(120, self.card.winfo_reqheight())
        except Exception:
            cw, ch = 480, 120
        cx = rx + (rw - cw)//2
        cy = ry + (rh - ch)//2
        try:
            self.card.geometry(f"{cw}x{ch}+{cx}+{cy}")
        except Exception:
            pass

    def show(self, message: str = "파일 처리 중...", indeterminate: bool = None, determinate: bool = None, **kwargs):
        if determinate is not None:
            indeterminate = not bool(determinate)
        if indeterminate is None:
            indeterminate = True

        self._visible = True
        try:
            self.msg_var.set(message or "")
        except Exception:
            pass

        self._place()
        try:
            self.backdrop.deiconify(); self.card.deiconify()
            self.backdrop.lift(); self.card.lift()
            self.backdrop.grab_set()
        except Exception:
            pass

        # Mode
        try:
            if indeterminate:
                self.progress_bar.config(mode="indeterminate", value=0); self.progress_bar.start(10); self.perc_var.set("")
            else:
                self.progress_bar.stop(); self.progress_bar.config(mode="determinate", value=0, maximum=100); self.perc_var.set("0%")
        except Exception:
            pass

    def update(self, percent: int = None, message: str = None):
        if message is not None:
            try:
                self.msg_var.set(str(message))
            except Exception:
                pass
        if percent is not None:
            try:
                p = max(0, min(100, int(percent)))
            except Exception:
                p = 0
            try:
                self.progress_bar.stop()
                self.progress_bar.config(mode="determinate", maximum=100, value=p)
                self.perc_var.set(f"{p}%")
            except Exception:
                pass
        try:
            self.card.update_idletasks()
        except Exception:
            pass

    def hide(self, delay_ms: int = 0):
        def _hide():
            try:
                self.progress_bar.stop()
            except Exception:
                pass
            try:
                self.backdrop.grab_release()
            except Exception:
                pass
            try:
                self.card.withdraw(); self.backdrop.withdraw()
            except Exception:
                pass
            self._visible = False
        if delay_ms > 0:
            self.root.after(delay_ms, _hide)
        else:
            _hide()
class DeviceSearchWindow(tk.Toplevel):
    def _center_on_parent(self):
        try:
            parent = self.master if self.master else self.winfo_toplevel()
            parent.update_idletasks()
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
            self.update_idletasks()
            w, h = max(720, self.winfo_reqwidth()), max(360, self.winfo_reqheight())
            x, y = px + (pw - w)//2, py + (ph - h)//2
            self.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            pass

    def _type_priority(self, t: str) -> int:
        t = (t or '').upper().strip()
        if t == 'MCON': return 2
        if t == 'MSUB': return 1
        return 0
    def _time_to_int(self, s: str) -> int:
        import re as _re
        try:
            return int(_re.sub(r'\D','', str(s)))
        except Exception:
            return 0
    def _sort_with_type_priority(self, rows, sort_key: str, order: str):
        asc = (order == 'asc')
        if sort_key in ('REQ_TIME','RSP_TIME'):
            def k(r):
                p = self._time_to_int(r.get(sort_key,''))
                return (p if asc else -p, -self._type_priority(r.get('TYPE','')))
            rows.sort(key=k)
        else:
            def k(r):
                primary = str(r.get(sort_key, ''))
                if asc:
                    return (primary, -self._type_priority(r.get('TYPE','')))
                else:
                    inv = ''.join(chr(0x10FFFF-ord(c)) for c in primary)
                    return (inv, -self._type_priority(r.get('TYPE','')))
            rows.sort(key=k)
        return rows
    def _tree_bind_toggle(self, tv):
        try:
            tv.bind('<ButtonPress-1>', lambda e, t=tv: self._tree_on_press(e, t), add='+')
            tv.bind('<ButtonRelease-1>', lambda e, t=tv: self._tree_on_release(e, t), add='+')
        except Exception:
            pass
    def _tree_on_press(self, event, tv):
        region = tv.identify('region', event.x, event.y)
        if region in ('heading','separator'):
            return
        tv._last_click_iid = tv.identify_row(event.y)
        tv._last_sel = set(tv.selection())
        tv._last_state = getattr(event, 'state', 0)
    def _tree_on_release(self, event, tv):
        region = tv.identify('region', event.x, event.y)
        if region in ('heading','separator'):
            return
        iid = tv.identify_row(event.y)
        last_iid = getattr(tv, '_last_click_iid', None)
        last_sel = getattr(tv, '_last_sel', set())
        no_mod = not (getattr(event,'state',0) & (0x0001|0x0004))
        if not iid:
            tv.selection_remove(tv.selection()); tv.focus(''); return
        if iid == last_iid and (iid in last_sel) and no_mod:
            tv.selection_remove(iid); tv.focus(''); return 'break'
        return

    def _autosize_columns(self):
        try:
            tv = self.tree
        except Exception:
            return
        try:
            fnt = tkfont.nametofont(tv.cget('font'))
        except Exception:
            try:
                fnt = tkfont.nametofont('TkDefaultFont')
            except Exception:
                fnt = None
        def measure(s):
            s = '' if s is None else str(s)
            return fnt.measure(s) if fnt else (7*len(s)+12)
        pad = 24
        children = tv.get_children('')
        sample = children[:2000]  # 성능 최적화: 측정 행 수 제한
        for col in tv['columns']:
            maxw = measure(col)
            for iid in sample:
                v = tv.set(iid, col)
                maxw = max(maxw, measure(v))
            tv.column(col, width=min(maxw+pad, 1200))

    def __init__(self, parent, device: str, data_source: List[Dict], 
                 columns: Tuple[str, ...], chunk_size: int = Config.DEFAULT_CHUNK):
        super().__init__(parent)
        self.device = device
        self.data_source = data_source
        self.columns = columns
        self.chunk_size = chunk_size
        self._cancelled = False
        
        
        # Sorting state
        self._results = []
        self._sort_key = "REQ_TIME"
        self._sort_order = "asc"
        self._setup_window()
        self._setup_ui()
        self._start_search()
        try:
            self._center_on_parent()
            self.deiconify()
            self.lift()
        except Exception:
            pass


    def _setup_window(self):
        """Configure window properties."""
        self.title(f"DEVICE 검색: {self.device}")
        self.geometry("1200x650+180+120")
        self.minsize(900, 500)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _setup_ui(self):
        """Setup UI components."""
        # Header frame
        header = ttk.Frame(self)
        header.pack(side=tk.TOP, fill=tk.X, padx=10, pady=8)
        
        ttk.Label(header, text=f"검색 대상: {self.device}", 
                 font=("", 10, "bold")).pack(side=tk.LEFT)
        
        self.count_var = tk.StringVar(value="검색 중...")
        ttk.Label(header, textvariable=self.count_var).pack(side=tk.RIGHT)
        
        # Tree view
        self.tree = ttk.Treeview(self, columns=self.columns, show="headings", 
                                height=20, selectmode="extended")
        
        # Configure columns
        for col in self.columns:
            self.tree.heading(col, text=col)
            width = self._get_column_width(col)
            anchor = "w" if col in ("Error Reason", "Session ID", "URL") else "center"
            # prevent tree from squeezing earlier columns when last column is long
            self.tree.column(col, width=width, anchor=anchor, stretch=False)
        
                # Clickable headers for sorting
        try:
            for col in self.columns:
                self.tree.heading(col, text=col, command=lambda c=col: self._on_header_click(c))
        except Exception:
            pass
        # Scrollbar
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        
        # Pack tree and scrollbar
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(10, 0), pady=(0, 10))
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 10), pady=(0, 10))
        
        # Configure tags
        self._setup_tags()
        
        # 드래그 선택 + Ctrl+C 복사 / Ctrl+A 전체선택 / 클릭 토글 해제
        self._tree_bind_toggle(self.tree)
        tree_bind_copy(self.tree)
        
        # Progress overlay
        self.overlay = ProgressOverlay(self)
        
        # Keyboard shortcuts
        self.bind("<Escape>", lambda e: self._on_close())

    def _get_column_width(self, column: str) -> int:
        """Get optimal column width."""
        width_map = {
            "URL": 220,
            "REQ_TIME": 140,
            "RSP_TIME": 140,
            "HOSTNAME": 130,
            "DEVICE": 150,
            "SERVICE": 120,
            "STATUS": 80
        }
        return width_map.get(column, 100)

    def _setup_tags(self):
        """Configure tree view tags."""
        self.tree.tag_configure("mcls", background="#e8f5e8")
        self.tree.tag_configure("error", background="#ffe8e8")
        self.tree.tag_configure("normal", background="")

    def _start_search(self):
        """Start asynchronous search process."""
        self.overlay.show("데이터 검색 중...", determinate=True)
        
        # Use thread for search to keep UI responsive
        def search_thread():
            try:
                results = self._search_data()
                if not self._cancelled:
                    self.after_idle(lambda: self._display_results(results))
            except Exception as e:
                if not self._cancelled:
                    self.after_idle(lambda: self._handle_error(e))
        
        threading.Thread(target=search_thread, daemon=True).start()

    def _search_data(self) -> List[Dict]:
        """Search for matching records."""
        device_lower = self.device.lower()
        results = []
        total = len(self.data_source)
        
        for i, row in enumerate(self.data_source):
            if self._cancelled:
                break
            
            device_value = str(row.get("DEVICE", "")).strip().lower()
            if device_value == device_lower:
                results.append(row)
            
            # Update progress periodically
            if i % 1000 == 0:
                percent = int((i / total) * 100) if total > 0 else 0
                self.after_idle(lambda p=percent: self.overlay.update(percent=p))
        
        return results

    def _display_results(self, results: List[Dict]):
        """Display search results in tree view."""
        self.count_var.set(f"발견: {len(results)}건")

        # 결과 저장 및 즉시 정렬
        self._results = results
        self._sort_and_render()

    
    def _sort_key_func(self, col: str):
        """Return a key function for sorting by column."""
        col = col or "REQ_TIME"
        if col in ("STATUS", "COL9", "COL10"):
            def keyf(r):
                v = str(r.get(col, "")).strip()
                return int(v) if v.isdigit() else -10**9
            return keyf
        else:
            def keyf(r):
                return str(r.get(col, "")).strip()
            return keyf

    def _sort_and_render(self):
        """Sort using chosen key with TYPE tie-breaker (MCON>MSUB)."""
        if not self._results:
            self.tree.delete(*self.tree.get_children())
            self.overlay.hide()
            return
        data = list(self._results)
        self._sort_with_type_priority(data, self._sort_key, self._sort_order)
        self.tree.delete(*self.tree.get_children())
        self._display_chunk(data, 0)
    


    def _on_header_click(self, col: str):
        """Handle header click to toggle sort or change key."""
        if col == self._sort_key:
            # Toggle
            self._sort_order = "desc" if self._sort_order == "asc" else "asc"
        else:
            self._sort_key = col
            self._sort_order = "asc"
        self._sort_and_render()
    
    def _autosize_columns(self):
        """Auto-fit tree columns to content and headers."""
        try:
            tv = self.tree
        except Exception:
            return
        try:
            fnt = tkfont.nametofont(tv.cget("font"))
        except Exception:
            try:
                fnt = tkfont.nametofont("TkDefaultFont")
            except Exception:
                fnt = None
        def measure(s):
            s = "" if s is None else str(s)
            return fnt.measure(s) if fnt else (7 * len(s) + 12)
        pad = 24
        # 성능 최적화: 대용량 데이터에서는 앞쪽 일부 행만 측정 (전수 측정 시 수십만 회 폰트 측정 발생)
        children = tv.get_children("")
        sample = children[:2000]
        for col in tv["columns"]:
            maxw = measure(col)
            for iid in sample:
                v = tv.set(iid, col)
                maxw = max(maxw, measure(v))
            # If Error Reason grows, let it be wide; others follow their content and use h-scrollbar when needed
            cap = 2000 if col == "Error Reason" else 1200
            tv.column(col, width=min(maxw + pad, cap), anchor=("w" if col == "Error Reason" else tv.column(col, option="anchor")))

    def _display_chunk(self, results: List[Dict], start_index: int):
        """Display a chunk of results."""
        end_index = min(start_index + self.chunk_size, len(results))
        
        for i in range(start_index, end_index):
            if self._cancelled:
                return
            
            row = results[i]
            self._insert_tree_item(row)
        
        # Update progress
        percent = int((end_index / len(results)) * 100)
        self.overlay.update(percent=percent, 
                          message=f"표시 중... {end_index}/{len(results)}")
        
        if end_index < len(results):
            # Schedule next chunk
            self.after(10, lambda: self._display_chunk(results, end_index))
        else:
            # Completed
            self.overlay.hide(delay_ms=200)
            try:
                self._autosize_columns()
            except Exception:
                pass

    def _insert_tree_item(self, row: Dict):
        """Insert a single item into tree view."""
        values = [row.get(col, "") for col in self.columns]
        
        # Format values
        # hostname already normalized at parse time; avoid double mapping
        values[0] = str(values[0]) if values[0] is not None else ""
        values[2] = LogProcessor.fmt_time14(values[2])       # REQ_TIME
        values[3] = LogProcessor.fmt_time14(values[3])       # RSP_TIME
        
        # Determine tag
        tag = self._get_row_tag(row)
        
        self.tree.insert("", "end", values=values, tags=(tag,))

    def _get_row_tag(self, row: Dict) -> str:
        """Determine the appropriate tag for a row."""
        status = str(row.get("STATUS", "")).strip().upper()
        row_type = str(row.get("TYPE", "")).upper()
        
        if status and not self._is_success_status(status):
            return "error"
        elif row_type == "MCLS":
            return "mcls"
        else:
            return "normal"

    @staticmethod
    def _is_success_status(status: str) -> bool:
        """Check if status indicates success."""
        return status in ("200", "200OK") or status.startswith("200")

    def _handle_error(self, error: Exception):
        """Handle search errors."""
        self.overlay.hide()
        messagebox.showerror("검색 오류", f"검색 중 오류가 발생했습니다:\n{error}")

    def _on_close(self):
        """Handle window close."""
        self._cancelled = True
        self.destroy()

class DirectoryTailWatcher:
    """
    기준 디렉토리 하위의 {서버}/search 폴더를 tail -F 방식으로 감시.
    파일명과 무관하게 각 폴더 내 모든 파일을 추적한다.

    - 감시 대상 서버(hostname) 목록은 생성 시 전달받는다.
    - 신규 파일 자동 인식
    - 로그 로테이션/트런케이트(크기 감소·inode 변경) 시 처음부터 재읽기
    - include_existing=True면 시작 시 기존 파일 내용도 처음부터 읽는다.
    - 콜백 시그니처: callback(panel, server, line)   (panel은 항상 "search")
    """
    SUBDIR = "search"   # search 폴더만 감시 (grep/error 제거)

    def __init__(self, base_dir: str, servers, callback, poll_interval: float = 0.5,
                 include_existing: bool = True):
        self.base_dir = base_dir
        self.servers = list(servers)               # 감시할 서버(hostname) 목록
        self.callback = callback
        self.poll_interval = poll_interval
        self.include_existing = include_existing
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._offsets: Dict[tuple, int] = {}
        self._started = False
        self.file_count = 0

    def monitored_dirs(self):
        """감시 대상 (server, panel, 절대경로) 목록."""
        return [(s, "search", os.path.join(self.base_dir, s, self.SUBDIR))
                for s in self.servers]

    def existing_dir_count(self) -> int:
        """실제로 존재하는 감시 폴더 수."""
        return sum(1 for _s, _p, d in self.monitored_dirs() if os.path.isdir(d))

    def ensure_dirs(self):
        """{기준}/{서버}/search 폴더 생성. 실패는 무시."""
        for _s, _p, d in self.monitored_dirs():
            try:
                os.makedirs(d, exist_ok=True)
            except Exception:
                pass

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    # --- internals ---
    def _inode_key(self, fp: str):
        try:
            st = os.stat(fp)
            return (st.st_ino, st.st_dev)
        except OSError:
            return None

    def _list_files(self, d: str):
        try:
            return [os.path.join(d, n) for n in os.listdir(d)
                    if os.path.isfile(os.path.join(d, n))]
        except OSError:
            return []

    def _run(self):
        # 시작 시점 오프셋 설정.
        #  - include_existing=False: 기존 파일은 끝으로 맞춰 '신규 라인만'
        #  - include_existing=True : 오프셋을 0으로 두지 않고, _read_new가
        #                            '처음 보는 inode'를 0부터 읽도록 그대로 둔다(아무것도 안 함)
        if not self.include_existing:
            for _s, _p, d in self.monitored_dirs():
                for fp in self._list_files(d):
                    key = self._inode_key(fp)
                    if key is None:
                        continue
                    try:
                        self._offsets[key] = os.path.getsize(fp)
                    except OSError:
                        self._offsets[key] = 0
        self._started = True
        # 폴링 루프
        while not self._stop.is_set():
            try:
                self._poll_once()
            except Exception:
                pass
            self._stop.wait(self.poll_interval)

    def _poll_once(self):
        count = 0
        for server, panel, d in self.monitored_dirs():
            if not os.path.isdir(d):
                continue
            for fp in self._list_files(d):
                count += 1
                self._read_new(server, panel, fp)
        self.file_count = count

    def _read_new(self, server: str, panel: str, fp: str):
        key = self._inode_key(fp)
        if key is None:
            return
        try:
            sz = os.path.getsize(fp)
        except OSError:
            return

        prev = self._offsets.get(key)
        if prev is None:
            # 감시 시작 후 새로 생긴 (inode가 처음 보이는) 파일 → 처음부터 읽음
            prev = 0
        elif sz < prev:
            # 같은 inode인데 크기가 줄었다 → 트런케이트 → 처음부터
            prev = 0

        if sz <= prev:
            self._offsets[key] = sz
            return

        try:
            with open(fp, "rb") as f:        # 바이너리: 오프셋==바이트수 (멀티바이트 안전)
                f.seek(prev)
                data = f.read()
                self._offsets[key] = f.tell()
        except OSError:
            return

        text = data.decode("utf-8", errors="ignore")
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                self.callback(panel, server, line)
            except Exception:
                pass


# Main application class
class LogSorterApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.config = Config()
        self._setup_window()
        self._init_data()
        self._setup_ui()
        self._setup_bindings()

    def _setup_window(self):
        """Configure main window with a clean, modern theme."""
        self.title(f"{self.config.APP_NAME} v{self.config.VERSION}")
        self.geometry("1320x840+100+50")
        self.minsize(1040, 640)

        # ---- Design tokens (clean / slate + indigo) ----
        self.COL_BG       = "#f1f5f9"   # app background (slate-100)
        self.COL_SURFACE  = "#ffffff"   # cards
        self.COL_BORDER   = "#e2e8f0"   # slate-200
        self.COL_TEXT     = "#0f172a"   # slate-900
        self.COL_MUTED    = "#64748b"   # slate-500
        self.COL_PRIMARY  = "#4f46e5"   # indigo-600
        self.COL_PRIMARY_D= "#4338ca"   # indigo-700
        self.COL_DANGER   = "#dc2626"   # red-600
        self.COL_DANGER_D = "#b91c1c"   # red-700
        self.COL_SUCCESS  = "#16a34a"   # green-600

        try:
            style = ttk.Style(self)
            style.theme_use("clam")
            # Base
            style.configure(".", background=self.COL_SURFACE, foreground=self.COL_TEXT)
            style.configure("TFrame", background=self.COL_SURFACE)
            style.configure("Bg.TFrame", background=self.COL_BG)
            style.configure("TLabel", background=self.COL_SURFACE, foreground=self.COL_TEXT,
                            font=("Segoe UI", 10))
            style.configure("Muted.TLabel", background=self.COL_SURFACE, foreground=self.COL_MUTED,
                            font=("Segoe UI", 9))
            style.configure("TLabelframe", background=self.COL_SURFACE, bordercolor=self.COL_BORDER,
                            relief="solid", borderwidth=1)
            style.configure("TLabelframe.Label", background=self.COL_SURFACE, foreground=self.COL_TEXT,
                            font=("Segoe UI", 10, "bold"))
            style.configure("TButton", padding=8)
            style.map("TButton", background=[("active", "#e5e7eb")])
            # Entry / Combobox
            style.configure("TEntry", fieldbackground="#ffffff", bordercolor=self.COL_BORDER)
            style.configure("TCombobox", fieldbackground="#ffffff", bordercolor=self.COL_BORDER)
            # Notebook (tabs)
            style.configure("TNotebook", background=self.COL_BG, borderwidth=0, tabmargins=(8, 8, 8, 0))
            style.configure("TNotebook.Tab", background="#e2e8f0", foreground=self.COL_MUTED,
                            padding=(20, 10), font=("Segoe UI", 10, "bold"), borderwidth=0)
            style.map("TNotebook.Tab",
                      background=[("selected", self.COL_SURFACE)],
                      foreground=[("selected", self.COL_PRIMARY)],
                      expand=[("selected", (0, 0, 0, 0))])
            # Treeview
            style.configure("Treeview", background="#ffffff", fieldbackground="#ffffff",
                            foreground=self.COL_TEXT, rowheight=24, bordercolor=self.COL_BORDER)
            style.configure("Treeview.Heading", background="#f8fafc", foreground=self.COL_TEXT,
                            font=("Segoe UI", 9, "bold"), relief="flat")
            style.map("Treeview.Heading", background=[("active", "#eef2ff")])
            style.map("Treeview", background=[("selected", "#c7d2fe")],
                      foreground=[("selected", "#1e1b4b")])
        except Exception:
            pass
        self.configure(bg=self.COL_BG)

    def _init_data(self):
        """Initialize data structures."""
        self.rows: List[Dict] = []
        self.filter_device = ""
        self.filter_active = False
        self.last_sort_key = "REQ_TIME"
        self.last_sort_order = "asc"
        self.chunk_size = self.config.DEFAULT_CHUNK
        
        # Rendering control
        self._render_sequence = 0
        self._render_job_id = None
        self._scroll_results_end = False

        # ---- Live monitoring state ----
        self.live_base_dir = ""                  # {서버}/search + report 기준 폴더
        self.live_watcher: Optional[DirectoryTailWatcher] = None
        self._live_queue: "queue.Queue" = queue.Queue()
        self._live_drain_job = None
        self._live_rows: List[Dict] = []         # 수신한 search 로그 풀(중복제거됨)
        self._live_seen: set = set()             # 중복 라인 제거용 (server|line)
        self.LIVE_ROW_CAP = 5000
        self._live_total = 0
        # 서버 선택 상태 (BooleanVar는 _create_live_tab에서 생성)
        self.live_server_vars: Dict[str, "tk.BooleanVar"] = {}

    def _selected_servers(self) -> List[str]:
        return [s for s in SERVER_LIST if s in self.live_server_vars and self.live_server_vars[s].get()]

    def _setup_ui(self):
        """Setup user interface (header + tabbed notebook)."""
        self._create_app_header()
        # Status bar first so it is never clipped on resize
        self._create_status_bar()
        self._create_content_card()
        self._create_notebook(parent=self.content_root)

        # Tab 1: 로그 분석 (기존 기능)
        self._create_toolbar(parent=self.tab_analyze)
        self._create_main_area(parent=self.tab_analyze)

        # Tab 2: 실시간 모니터링 (신규)
        self._create_live_tab(parent=self.tab_live)

        self.overlay = ProgressOverlay(self)

    def _create_app_header(self):
        """Clean single-bar header with title, subtitle and version badge."""
        bar = tk.Frame(self, bg=self.COL_SURFACE, highlightthickness=0)
        bar.pack(side=tk.TOP, fill=tk.X)
        # accent strip
        tk.Frame(bar, bg=self.COL_PRIMARY, height=3).pack(side=tk.TOP, fill=tk.X)

        inner = tk.Frame(bar, bg=self.COL_SURFACE)
        inner.pack(side=tk.TOP, fill=tk.X, padx=22, pady=14)

        left = tk.Frame(inner, bg=self.COL_SURFACE)
        left.pack(side=tk.LEFT)
        tk.Label(left, text=self.config.APP_NAME, fg=self.COL_TEXT, bg=self.COL_SURFACE,
                 font=("Segoe UI", 17, "bold")).pack(side=tk.LEFT)
        badge = tk.Label(left, text=f"v{self.config.VERSION}", fg="#ffffff", bg=self.COL_PRIMARY,
                         font=("Segoe UI", 9, "bold"), padx=8, pady=2)
        badge.pack(side=tk.LEFT, padx=(10, 0))

        tk.Label(inner, text="TP2.0 / ADT-CAPS TP2.0  IOMC 로그 분석 · 실시간 모니터링",
                 fg=self.COL_MUTED, bg=self.COL_SURFACE,
                 font=("Segoe UI", 10)).pack(side=tk.LEFT, padx=(16, 0))

        # thin divider
        tk.Frame(self, bg=self.COL_BORDER, height=1).pack(side=tk.TOP, fill=tk.X)

    def _create_notebook(self, parent=None):
        """Create the tabbed notebook hosting analyze + live monitoring tabs."""
        nb = ttk.Notebook(parent or self)
        nb.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        self.notebook = nb

        self.tab_analyze = ttk.Frame(nb, style="TFrame")
        self.tab_live = ttk.Frame(nb, style="TFrame")
        nb.add(self.tab_analyze, text="  로그 분석  ")
        nb.add(self.tab_live, text="  실시간 모니터링  ")

    # ===================== 실시간 모니터링 탭 =====================
    def _create_live_tab(self, parent):
        """실시간 모니터링 탭: 기준 디렉토리 + 서버 선택 → {서버}/search 감시 (단일 패널)."""
        root = ttk.Frame(parent, style="TFrame")
        root.pack(fill=tk.BOTH, expand=True, padx=12, pady=10)

        # ---- 컨트롤 카드 ----
        ctrl = tk.Frame(root, bg=self.COL_SURFACE, highlightthickness=1,
                        highlightbackground=self.COL_BORDER)
        ctrl.pack(side=tk.TOP, fill=tk.X)

        # 기준 디렉토리
        row1 = tk.Frame(ctrl, bg=self.COL_SURFACE)
        row1.pack(side=tk.TOP, fill=tk.X, padx=14, pady=(12, 6))
        tk.Label(row1, text="기준 디렉토리", bg=self.COL_SURFACE, fg=self.COL_MUTED,
                 font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(0, 8))
        self.live_dir_var = tk.StringVar(value="(선택되지 않음)")
        dir_box = tk.Entry(row1, textvariable=self.live_dir_var, state="readonly",
                           readonlybackground="#f8fafc", fg=self.COL_TEXT,
                           relief="solid", bd=1, font=("Consolas", 9))
        dir_box.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8), ipady=4)
        RoundedButton(row1, text="폴더 찾기", command=self._live_browse_dir, width=92).pack(side=tk.LEFT)

        # 서버 선택 (체크박스 7종) + 하위폴더 생성
        srow = tk.Frame(ctrl, bg=self.COL_SURFACE)
        srow.pack(side=tk.TOP, fill=tk.X, padx=14, pady=(0, 6))
        tk.Label(srow, text="서버 선택", bg=self.COL_SURFACE, fg=self.COL_MUTED,
                 font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(0, 8))
        for name in SERVER_LIST:
            var = tk.BooleanVar(value=True)
            self.live_server_vars[name] = var
            tk.Checkbutton(srow, text=name, variable=var, bg=self.COL_SURFACE, fg=self.COL_TEXT,
                           activebackground=self.COL_SURFACE, selectcolor="#ffffff",
                           font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(0, 6))
        RoundedButton(srow, text="📁 하위 폴더 생성", command=self._live_make_subdirs,
                      width=140, height=28, bg="#475569", hover_bg="#334155").pack(side=tk.RIGHT)

        # 실행 컨트롤
        row2 = tk.Frame(ctrl, bg=self.COL_SURFACE)
        row2.pack(side=tk.TOP, fill=tk.X, padx=14, pady=(2, 8))
        self.live_start_btn = RoundedButton(row2, text="▶  시작", command=self._live_start,
                                            width=96, bg=self.COL_SUCCESS, hover_bg="#15803d")
        self.live_start_btn.pack(side=tk.LEFT)
        self.live_stop_btn = RoundedButton(row2, text="■  정지", command=self._live_stop,
                                           width=96, bg=self.COL_DANGER, hover_bg=self.COL_DANGER_D)
        self.live_stop_btn.pack(side=tk.LEFT, padx=(8, 0))
        RoundedButton(row2, text="화면 지우기", command=self._live_clear, width=110,
                      bg="#475569", hover_bg="#334155").pack(side=tk.LEFT, padx=(8, 0))
        RoundedButton(row2, text="📄 리포트 생성", command=self._live_generate_report, width=130,
                      bg=self.COL_PRIMARY, hover_bg=self.COL_PRIMARY_D).pack(side=tk.LEFT, padx=(8, 0))

        status_wrap = tk.Frame(row2, bg=self.COL_SURFACE)
        status_wrap.pack(side=tk.LEFT, padx=(18, 0))
        self.live_dot = tk.Canvas(status_wrap, width=12, height=12, bg=self.COL_SURFACE,
                                  highlightthickness=0)
        self._live_dot_id = self.live_dot.create_oval(2, 2, 11, 11, fill="#94a3b8", outline="")
        self.live_dot.pack(side=tk.LEFT, padx=(0, 6))
        self.live_status_var = tk.StringVar(value="대기 중")
        tk.Label(status_wrap, textvariable=self.live_status_var, bg=self.COL_SURFACE,
                 fg=self.COL_TEXT, font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT)

        self.live_autoscroll = tk.BooleanVar(value=True)
        self.live_include_existing = tk.BooleanVar(value=True)
        tk.Checkbutton(row2, text="자동 스크롤", variable=self.live_autoscroll,
                       bg=self.COL_SURFACE, fg=self.COL_TEXT, activebackground=self.COL_SURFACE,
                       selectcolor="#ffffff", font=("Segoe UI", 9)).pack(side=tk.RIGHT)
        tk.Checkbutton(row2, text="기존 내용 포함", variable=self.live_include_existing,
                       bg=self.COL_SURFACE, fg=self.COL_TEXT, activebackground=self.COL_SURFACE,
                       selectcolor="#ffffff", font=("Segoe UI", 9)).pack(side=tk.RIGHT, padx=(0, 12))

        tk.Label(ctrl, text="감시 대상: {기준}/{선택서버}/search/*  (파일명 무관) · 리포트={기준}/report · DEVICE 비우면 전체(시간순), 지정하면 타입순서",
                 bg=self.COL_SURFACE, fg=self.COL_MUTED, font=("Segoe UI", 8)).pack(
                     side=tk.TOP, anchor="w", padx=14, pady=(0, 10))

        # ---- 단일 모니터링 패널 ----
        srch_frame = ttk.LabelFrame(root, text="  디바이스 검색 (search)  —  DEVICE 지정 시 타입순서 정렬  ")
        srch_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, pady=(10, 0))
        srch_top = ttk.Frame(srch_frame)
        srch_top.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(8, 4))
        ttk.Label(srch_top, text="DEVICE:").pack(side=tk.LEFT)
        self.live_device_var = tk.StringVar()
        dev_entry = ttk.Entry(srch_top, textvariable=self.live_device_var, width=18)
        dev_entry.pack(side=tk.LEFT, padx=(6, 6))
        dev_entry.bind("<Return>", lambda e: self._live_rerender())
        RoundedButton(srch_top, text="적용", command=lambda: self._live_rerender(),
                      width=56, height=28).pack(side=tk.LEFT)
        RoundedButton(srch_top, text="해제", command=self._live_clear_device,
                      width=56, height=28, bg="#475569", hover_bg="#334155").pack(side=tk.LEFT, padx=(6, 0))
        RoundedButton(srch_top, text="💾 {device}.log 저장", command=self._live_export_device_log,
                      width=160, height=28, bg=self.COL_SUCCESS, hover_bg="#15803d").pack(side=tk.LEFT, padx=(10, 0))
        self.live_srch_count = tk.StringVar(value="0 건")
        ttk.Label(srch_top, textvariable=self.live_srch_count, style="Muted.TLabel").pack(side=tk.RIGHT)
        self.live_search_tree = self._live_make_tree(srch_frame)
        # 더블클릭 → 해당 디바이스로 필터
        self.live_search_tree.bind("<Double-Button-1>", self._on_row_double_click)

        self.live_out_var = tk.StringVar(value="저장 위치: {기준}/report  (저장 시 화면 자동 클리어)")
        tk.Label(root, textvariable=self.live_out_var, bg=self.COL_BG, fg=self.COL_MUTED,
                 font=("Segoe UI", 8)).pack(side=tk.TOP, anchor="w", pady=(6, 0))


    def _live_make_tree(self, parent) -> ttk.Treeview:
        """라이브 패널용 트리뷰 + 스크롤바 생성/반환."""
        wrap = ttk.Frame(parent)
        wrap.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))
        tree = ttk.Treeview(wrap, columns=self.config.COLUMNS, show="headings",
                            height=16, selectmode="extended")
        for col in self.config.COLUMNS:
            tree.heading(col, text=col)
            tree.column(col, width=self._get_column_width(col),
                        anchor=("w" if col in ("Error Reason", "Session ID") else "center"),
                        stretch=False)
        ysb = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        xsb = ttk.Scrollbar(wrap, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)
        # 태그(색상) + 복사/선택 바인딩 재사용
        tree.tag_configure("error", background="#fee2e2")
        tree.tag_configure("mcls", background="#dcfce7")
        tree.tag_configure("normal", background="")
        tree_bind_copy(tree)
        return tree

    # ---- 컨트롤 동작 ----
    def _live_browse_dir(self):
        d = filedialog.askdirectory(title="기준 디렉토리 선택 (하위에 {서버}/search 자동 생성)")
        if not d:
            return
        self.live_base_dir = d
        self.live_dir_var.set(d)

    def _live_make_subdirs(self):
        """선택된 서버에 대해 {기준}/{서버}/search 폴더 생성."""
        if not self.live_base_dir:
            messagebox.showinfo("알림", "먼저 기준 디렉토리를 선택해주세요.")
            return
        servers = self._selected_servers()
        if not servers:
            messagebox.showinfo("알림", "서버를 한 개 이상 선택해주세요.")
            return
        made = []
        for s in servers:
            d = os.path.join(self.live_base_dir, s, "search")
            try:
                os.makedirs(d, exist_ok=True)
                made.append(d)
            except Exception as e:
                messagebox.showerror("오류", f"폴더 생성 실패:\n{d}\n{e}")
                return
        messagebox.showinfo("완료", "하위 폴더 생성 완료:\n\n" + "\n".join(made))

    def _live_start(self):
        if self.live_watcher and self.live_watcher.is_running():
            messagebox.showinfo("알림", "이미 감시 중입니다.")
            return
        if not self.live_base_dir:
            messagebox.showinfo("알림", "먼저 기준 디렉토리를 선택해주세요.")
            return
        servers = self._selected_servers()
        if not servers:
            messagebox.showinfo("알림", "감시할 서버를 한 개 이상 선택해주세요.")
            return

        inc = bool(self.live_include_existing.get()) if hasattr(self, "live_include_existing") else True
        w = DirectoryTailWatcher(self.live_base_dir, servers, self._on_live_line,
                                 poll_interval=0.5, include_existing=inc)
        w.ensure_dirs()       # {기준}/{서버}/search 자동 생성
        w.start()
        self.live_watcher = w
        self._live_set_status(running=True)
        if self._live_drain_job is None:
            self._drain_live_queue()

    def _live_stop(self):
        if self.live_watcher:
            self.live_watcher.stop()
        self._live_set_status(running=False)

    def _live_clear(self):
        self._live_rows.clear()
        self._live_seen.clear()
        self._live_total = 0
        try:
            self.live_search_tree.delete(*self.live_search_tree.get_children())
        except Exception:
            pass
        self._live_update_counts()

    def _live_clear_device(self):
        self.live_device_var.set("")
        self._live_rerender()

    def _live_set_status(self, running: bool):
        if running:
            self.live_dot.itemconfigure(self._live_dot_id, fill=self.COL_SUCCESS)
            self.live_status_var.set("감시 중")
        else:
            self.live_dot.itemconfigure(self._live_dot_id, fill="#94a3b8")
            self.live_status_var.set("정지됨")

    # ---- 워커 스레드 콜백 → 큐 ----
    def _on_live_line(self, panel: str, server: str, line: str):
        """DirectoryTailWatcher({서버}/search) 스레드 콜백. 큐에만 적재."""
        self._live_queue.put((server, line))

    def _drain_live_queue(self):
        batch = []
        try:
            for _ in range(2000):
                batch.append(self._live_queue.get_nowait())
        except queue.Empty:
            pass
        if batch:
            self._apply_live_batch(batch)
        if self.live_watcher and self.live_watcher.is_running():
            srv = len(self.live_watcher.servers)
            self.live_status_var.set(f"감시 중 · 서버 {srv} · {self.live_watcher.file_count}개 파일")
        self._live_drain_job = self.after(250, self._drain_live_queue)

    def _apply_live_batch(self, batch):
        added = False
        for server, line in batch:
            if not LogProcessor.is_valid_log_line(line):
                continue
            dedup_key = f"{server}|{line}"
            if dedup_key in self._live_seen:
                continue
            self._live_seen.add(dedup_key)
            try:
                row = LogProcessor.parse_line(line)
            except Exception:
                continue
            row["HOSTNAME"] = server          # 폴더(서버명) 그대로 태깅 (#, - 보존)
            row["_SERVER"] = server
            row["_RAW"] = line
            self._live_total += 1
            self._live_rows.append(row)
            if len(self._live_rows) > self.LIVE_ROW_CAP:
                del self._live_rows[:len(self._live_rows) - self.LIVE_ROW_CAP]
            added = True
        if added:
            self._live_rerender()

    def _msg_type_sorted(self, rows: List[Dict], order: str = "asc") -> List[Dict]:
        """타입 1차 + 시간 2차 정렬 (로그분석·실시간 공통)."""
        data = list(rows)
        data.sort(key=lambda r: self._time_to_int(r.get("REQ_TIME", "")))
        data.sort(key=lambda r: LogProcessor.msg_type_rank(r.get("TYPE", "")),
                  reverse=(order == "desc"))
        return data

    def _live_sort_rows(self, rows: List[Dict]) -> List[Dict]:
        """실시간 타입순서 정렬 — 로그분석 탭과 동일 로직."""
        return self._msg_type_sorted(rows, "asc")

    def _live_view_rows(self) -> List[Dict]:
        """현재 DEVICE 필터에 따른 표시 행 목록.
        - DEVICE 비움: 전체, 시간순
        - DEVICE 지정: 해당 디바이스, 타입순서 정렬"""
        dev = self.live_device_var.get().strip().lower()
        if dev:
            rows = [r for r in self._live_rows if dev in str(r.get("DEVICE", "")).strip().lower()]
            return self._msg_type_sorted(rows, "asc")
        rows = list(self._live_rows)
        rows.sort(key=lambda r: self._time_to_int(r.get("REQ_TIME", "")))
        return rows

    def _live_rerender(self):
        tree = self.live_search_tree
        try:
            tree.delete(*tree.get_children())
        except Exception:
            pass
        for row in self._live_view_rows():
            values = [row.get(col, "") for col in self.config.COLUMNS]
            values[0] = str(values[0]) if values[0] is not None else ""
            values[2] = LogProcessor.fmt_time14(values[2])
            values[3] = LogProcessor.fmt_time14(values[3])
            tree.insert("", "end", values=values, tags=(self._get_row_tag(row),))
        if bool(self.live_autoscroll.get()):
            try:
                tree.yview_moveto(1.0)
            except Exception:
                pass
        self._live_update_counts()

    def _live_update_counts(self):
        shown = len(self.live_search_tree.get_children())
        self.live_srch_count.set(f"\ud45c\uc2dc {shown:,} / \uc218\uc2e0 {self._live_total:,} \uac74")

    def _on_app_close(self):
        try:
            if self.live_watcher:
                self.live_watcher.stop()
        except Exception:
            pass
        try:
            if self._live_drain_job:
                self.after_cancel(self._live_drain_job)
        except Exception:
            pass
        self.destroy()

    # ---- 행 더블클릭 → 해당 디바이스로 필터 ----
    def _on_row_double_click(self, event):
        tree = self.live_search_tree
        iid = tree.identify_row(event.y)
        if not iid:
            return
        vals = tree.item(iid, "values")
        if len(vals) > 4:
            device = str(vals[4]).strip()
            if device:
                self.live_device_var.set(device)
                self._live_rerender()


    # ---- 출력 폴더 ----
    def _report_dir(self) -> Optional[str]:
        if not self.live_base_dir:
            return None
        d = os.path.join(self.live_base_dir, "report")
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
        return d

    @staticmethod
    def _safe_device_name(dev: str) -> str:
        return re.sub(r'[^0-9A-Za-z._\-]', '_', str(dev or "").strip())

    # ---- {deviceID}.log 수동 저장 (저장 후 search 화면 클리어) ----
    def _live_export_device_log(self):
        rdir = self._report_dir()
        if not rdir:
            messagebox.showinfo("알림", "먼저 기준 디렉토리를 선택해주세요.")
            return
        # 대상 디바이스 결정: 필터값 우선, 없으면 패널 내 단일 디바이스 추론
        device = self.live_device_var.get().strip()
        rows = list(self._live_rows)
        if device:
            rows = [r for r in rows if device.lower() in str(r.get("DEVICE", "")).strip().lower()]
        else:
            devs = sorted({str(r.get("DEVICE", "")).strip() for r in rows if r.get("DEVICE")})
            if len(devs) == 1:
                device = devs[0]
            elif len(devs) == 0:
                messagebox.showinfo("알림", "저장할 search 결과가 없습니다.")
                return
            else:
                messagebox.showinfo("알림", "여러 디바이스가 섞여 있습니다.\nDEVICE 필터로 하나를 지정한 뒤 저장하세요.")
                return
        if not rows:
            messagebox.showinfo("알림", f"'{device}' 결과가 없습니다.")
            return

        # 타입 1차 + 시간 2차 정렬, 재구성 CSV(HOSTNAME=서버) 기준 중복 제거
        rows_sorted = self._live_sort_rows(rows)
        seen, out_lines = set(), []
        for r in rows_sorted:
            line = ",".join(str(r.get(c, "")) for c in self.config.COLUMNS)
            if line in seen:
                continue
            seen.add(line)
            out_lines.append(line)

        fname = f"{self._safe_device_name(device)}.log"
        fpath = os.path.join(rdir, fname)
        try:
            with open(fpath, "w", encoding="utf-8") as f:
                f.write("\n".join(out_lines) + "\n")
        except Exception as e:
            messagebox.showerror("저장 오류", f"저장 실패:\n{e}")
            return

        # 저장 후 화면 클리어 (수동 워크플로우)
        self._live_rows.clear()
        self._live_seen.clear()
        self.live_device_var.set("")
        try:
            self.live_search_tree.delete(*self.live_search_tree.get_children())
        except Exception:
            pass
        self._live_update_counts()
        messagebox.showinfo("저장 완료", f"{fname} 저장 ({len(out_lines)}건)\n{fpath}\n\nsearch 화면을 비웠습니다.")

    # ---- 디바이스별 진단 (3분류) ----
    def _diagnose_device(self, rows: List[Dict]) -> Dict:
        """디바이스 호 흐름에서 RPC 실패 원인을 진단한다."""
        def dt(r):
            return LogProcessor.parse_dt(r.get("REQ_TIME", ""))
        device = ""
        service = ""
        servers = set()
        for r in rows:
            if r.get("DEVICE"):
                device = str(r.get("DEVICE")).strip()
            if r.get("SERVICE"):
                service = str(r.get("SERVICE")).strip()
            if r.get("_SERVER"):
                servers.add(str(r.get("_SERVER")))
            elif r.get("HOSTNAME"):
                servers.add(str(r.get("HOSTNAME")).lower())

        def is_fail(r):
            t = str(r.get("TYPE", "")).upper()
            s = str(r.get("STATUS", "")).strip()
            return t in ("RPCONE", "RPCTWO") and not (s == "200" or s.startswith("200"))

        rpc_fails = [r for r in rows if is_fail(r)]
        mcon_times = sorted([d for d in (dt(r) for r in rows if str(r.get("TYPE", "")).upper() == "MCON") if d])
        mcls_times = sorted([d for d in (dt(r) for r in rows if str(r.get("TYPE", "")).upper() == "MCLS") if d])

        result = {
            "device": device, "service": service,
            "servers": sorted(servers),
            "total": len(rows), "fail_count": len(rpc_fails),
            "fail_time": "", "cause": "정상", "verdict": "RPC 실패 없음",
            "last_mcon": "", "last_mcls": "",
        }
        if not rpc_fails:
            return result

        tf = min([d for d in (dt(r) for r in rpc_fails) if d] or [None])
        if tf is None:
            result["cause"] = "추가조사"
            result["verdict"] = "RPC 실패 시각 파싱 불가"
            return result
        result["fail_time"] = tf.strftime("%Y-%m-%d %H:%M:%S")

        mcon_before = [d for d in mcon_times if d <= tf]
        mcls_before = [d for d in mcls_times if d <= tf]
        last_mcon = max(mcon_before) if mcon_before else None
        last_mcls = max(mcls_before) if mcls_before else None
        result["last_mcon"] = last_mcon.strftime("%Y-%m-%d %H:%M:%S") if last_mcon else "-"
        result["last_mcls"] = last_mcls.strftime("%Y-%m-%d %H:%M:%S") if last_mcls else "-"

        if last_mcon is None:
            result["cause"] = "미연결"
            result["verdict"] = "RPC 시점까지 MCON(연결) 없음 → 디바이스 미연결"
        elif last_mcls is not None and last_mcls >= last_mcon:
            delta = int((tf - last_mcls).total_seconds())
            result["cause"] = "세션종료"
            result["verdict"] = f"마지막 MCLS 후 {delta}초 뒤 RPC → 세션 종료 상태(다운채널 없음)"
        else:
            result["cause"] = "추가조사"
            result["verdict"] = "세션 활성(MCON 후 MCLS 없음) 중 RPC 실패 → 추가조사 필요"
        return result

    # ---- 리포트 생성 (HTML) ----
    def _live_generate_report(self):
        rdir = self._report_dir()
        if not rdir:
            messagebox.showinfo("알림", "먼저 기준 디렉토리를 선택해주세요.")
            return
        log_files = [os.path.join(rdir, n) for n in sorted(os.listdir(rdir))
                     if n.lower().endswith(".log") and os.path.isfile(os.path.join(rdir, n))]
        if not log_files:
            messagebox.showinfo("알림", f"{rdir}\n에 저장된 {{deviceID}}.log 파일이 없습니다.\n먼저 디바이스 결과를 저장하세요.")
            return

        diagnoses = []
        for fp in log_files:
            try:
                with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                    raw_lines = [ln.strip() for ln in f if ln.strip()
                                 and LogProcessor.is_valid_log_line(ln.strip())]
            except Exception:
                continue
            rows = []
            for ln in raw_lines:
                r = LogProcessor.parse_line(ln)
                r["_RAW"] = ln
                # 저장된 1열은 서버명(예: TPAPP#1, ADT-TPAPP#1, TPSB#1). 원형 그대로 보존.
                first = ln.split(",", 1)[0].strip()
                if first:
                    r["HOSTNAME"] = first
                    r["_SERVER"] = first
                rows.append(r)
            if not rows:
                continue
            diag = self._diagnose_device(rows)
            diag["_rows"] = self._live_sort_rows(rows)
            diag["_file"] = os.path.basename(fp)
            diagnoses.append(diag)

        if not diagnoses:
            messagebox.showinfo("알림", "리포트로 만들 유효 데이터가 없습니다.")
            return

        html = self._build_report_html(diagnoses)
        out = os.path.join(rdir, f"RPC진단리포트_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html")
        try:
            with open(out, "w", encoding="utf-8") as f:
                f.write(html)
        except Exception as e:
            messagebox.showerror("리포트 오류", f"리포트 저장 실패:\n{e}")
            return
        try:
            webbrowser.open("file://" + os.path.abspath(out))
        except Exception:
            pass
        messagebox.showinfo("리포트 완료",
                            f"디바이스 {len(diagnoses)}건 진단 리포트 생성\n{out}")

    def _build_report_html(self, diagnoses: List[Dict]) -> str:
        import html as _html
        BADGE = {
            "세션종료": ("#fff7ed", "#9a3412", "#fdba74"),
            "미연결":   ("#fef2f2", "#991b1b", "#fca5a5"),
            "추가조사": ("#faf5ff", "#6b21a8", "#d8b4fe"),
            "정상":     ("#f0fdf4", "#166534", "#86efac"),
        }
        total_dev = len(diagnoses)
        total_fail = sum(d["fail_count"] for d in diagnoses)
        cause_cnt = {}
        svc_cnt = {}
        for d in diagnoses:
            cause_cnt[d["cause"]] = cause_cnt.get(d["cause"], 0) + 1
            svc_cnt[d["service"] or "-"] = svc_cnt.get(d["service"] or "-", 0) + 1

        def badge(cause):
            bg, fg, bd = BADGE.get(cause, ("#f1f5f9", "#334155", "#cbd5e1"))
            return (f'<span style="display:inline-block;padding:2px 10px;border-radius:999px;'
                    f'background:{bg};color:{fg};border:1px solid {bd};font-size:12px;'
                    f'font-weight:700">{_html.escape(cause)}</span>')

        rows_html = []
        detail_html = []
        for i, d in enumerate(diagnoses, 1):
            rows_html.append(f"""
              <tr>
                <td style="text-align:center">{i}</td>
                <td><b>{_html.escape(d['device'])}</b></td>
                <td>{_html.escape(d['service'])}</td>
                <td style="text-align:center">{_html.escape(', '.join(d['servers']))}</td>
                <td style="text-align:center">{_html.escape(d['fail_time'])}</td>
                <td style="text-align:center">{d['fail_count']}</td>
                <td style="text-align:center">{_html.escape(d['last_mcon'])}</td>
                <td style="text-align:center">{_html.escape(d['last_mcls'])}</td>
                <td style="text-align:center">{badge(d['cause'])}</td>
                <td>{_html.escape(d['verdict'])}</td>
              </tr>""")
            # 호 흐름 detail
            flow = []
            for r in d["_rows"]:
                st = str(r.get("STATUS", "")).strip()
                err = st and not (st == "200" or st.startswith("200"))
                bgc = "#fef2f2" if err else "#ffffff"
                flow.append(
                    f'<tr style="background:{bgc}">'
                    f'<td>{_html.escape(str(r.get("TYPE","")))}</td>'
                    f'<td>{_html.escape(LogProcessor.fmt_time14(r.get("REQ_TIME","")))}</td>'
                    f'<td style="text-align:center">{_html.escape(st)}</td>'
                    f'<td>{_html.escape(str(r.get("Session ID","")))}</td>'
                    f'<td>{_html.escape(str(r.get("Error Reason","")))}</td>'
                    f'</tr>')
            detail_html.append(f"""
              <details style="margin:8px 0;border:1px solid #e2e8f0;border-radius:8px;padding:8px 12px">
                <summary style="cursor:pointer;font-weight:700">{_html.escape(d['device'])}  ·  {badge(d['cause'])}  ·  호 {d['total']}건</summary>
                <table style="width:100%;border-collapse:collapse;margin-top:8px;font-size:13px">
                  <thead><tr style="background:#f8fafc">
                    <th style="text-align:left;padding:4px 8px">TYPE</th>
                    <th style="text-align:left;padding:4px 8px">REQ_TIME</th>
                    <th style="padding:4px 8px">STATUS</th>
                    <th style="text-align:left;padding:4px 8px">Session</th>
                    <th style="text-align:left;padding:4px 8px">Error Reason</th>
                  </tr></thead>
                  <tbody>{''.join(flow)}</tbody>
                </table>
              </details>""")

        cause_chips = " ".join(
            f'{badge(c)} <b>{n}</b>' for c, n in sorted(cause_cnt.items(), key=lambda x: -x[1]))
        svc_chips = ", ".join(f"{_html.escape(s)}({n})" for s, n in sorted(svc_cnt.items(), key=lambda x: -x[1]))

        return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<title>RPC 진단 리포트</title>
<style>
  body {{ font-family:'Malgun Gothic','Segoe UI',sans-serif; color:#0f172a; margin:0; background:#f1f5f9 }}
  .wrap {{ max-width:1180px; margin:0 auto; padding:28px }}
  .hdr {{ background:#fff; border:1px solid #e2e8f0; border-radius:12px; padding:22px 26px; }}
  .hdr h1 {{ margin:0 0 6px; font-size:22px }}
  .meta {{ color:#64748b; font-size:13px }}
  .cards {{ display:flex; gap:14px; margin:18px 0 }}
  .card {{ flex:1; background:#fff; border:1px solid #e2e8f0; border-radius:12px; padding:16px 18px }}
  .card .n {{ font-size:28px; font-weight:800 }}
  .card .l {{ color:#64748b; font-size:13px }}
  table.main {{ width:100%; border-collapse:collapse; background:#fff; border:1px solid #e2e8f0; border-radius:12px; overflow:hidden; font-size:13px }}
  table.main th {{ background:#4f46e5; color:#fff; padding:9px 8px; font-size:12px }}
  table.main td {{ padding:8px; border-top:1px solid #eef2f7; vertical-align:top }}
  h2 {{ font-size:16px; margin:24px 0 8px }}
</style></head>
<body><div class="wrap">
  <div class="hdr">
    <h1>RPC 제어 실패 진단 리포트</h1>
    <div class="meta">생성: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} &nbsp;·&nbsp; 기준 폴더: {_html.escape(self._report_dir() or '')}</div>
  </div>
  <div class="cards">
    <div class="card"><div class="n">{total_dev}</div><div class="l">진단 디바이스</div></div>
    <div class="card"><div class="n">{total_fail}</div><div class="l">총 RPC 실패 건수</div></div>
    <div class="card"><div class="l" style="margin-bottom:6px">원인 분류</div><div>{cause_chips}</div></div>
    <div class="card"><div class="l" style="margin-bottom:6px">서비스 분포</div><div style="font-size:13px">{_html.escape(svc_chips)}</div></div>
  </div>
  <h2>디바이스별 진단</h2>
  <table class="main">
    <thead><tr>
      <th>#</th><th>DEVICE</th><th>SERVICE</th><th>서버</th><th>RPC 실패시각</th>
      <th>실패</th><th>마지막 MCON</th><th>마지막 MCLS</th><th>원인</th><th>진단</th>
    </tr></thead>
    <tbody>{''.join(rows_html)}</tbody>
  </table>
  <h2>디바이스별 호 흐름 (타입순서)</h2>
  {''.join(detail_html)}
</div></body></html>"""

    # =================== /실시간 모니터링 탭 ===================

    def _create_toolbar(self, parent=None):
        """Create main toolbar (auto-wrapping: groups flow to next row when window narrows)."""
        toolbar = ttk.Frame(parent or self)
        toolbar.pack(side=tk.TOP, fill=tk.X, padx=10, pady=8)
        self._toolbar = toolbar
        self._toolbar_groups = []
        self._toolbar_last_width = -1

        # File operations
        file_frame = ttk.LabelFrame(toolbar, text="파일")
        self._toolbar_groups.append(file_frame)

        RoundedButton(file_frame, text="열기", command=self._open_files).pack(side=tk.LEFT, padx=4, pady=4)
        RoundedButton(file_frame, text="붙여넣기", command=self._paste_data).pack(side=tk.LEFT, padx=4, pady=4)
        RoundedButton(file_frame, text="샘플", command=self._load_sample).pack(side=tk.LEFT, padx=4, pady=4)
        RoundedButton(file_frame, text="초기화", command=self._reset_app).pack(side=tk.LEFT, padx=4, pady=4)

        # Sort operations
        sort_frame = ttk.LabelFrame(toolbar, text="정렬")
        self._toolbar_groups.append(sort_frame)

        ttk.Label(sort_frame, text="기준:").pack(side=tk.LEFT, padx=2, pady=2)
        self.sort_var = tk.StringVar(value="요청시간(3열)")
        self.sort_combo = ttk.Combobox(sort_frame, textvariable=self.sort_var,
                                      values=list(self.config.TIME_KEYS.keys()) + [self.config.SORT_TYPE_LABEL],
                                      state="readonly", width=14)
        self.sort_combo.pack(side=tk.LEFT, padx=2, pady=2)
        self.sort_combo.bind("<<ComboboxSelected>>", self._on_sort_key_changed)

        RoundedButton(sort_frame, text="↑", command=lambda: self._sort_data("asc"), width=36).pack(side=tk.LEFT, padx=4, pady=4)
        RoundedButton(sort_frame, text="↓", command=lambda: self._sort_data("desc"), width=36).pack(side=tk.LEFT, padx=4, pady=4)

        # Filter operations
        filter_frame = ttk.LabelFrame(toolbar, text="필터")
        self._toolbar_groups.append(filter_frame)

        ttk.Label(filter_frame, text="DEVICE:").pack(side=tk.LEFT, padx=2, pady=2)
        self.device_filter_var = tk.StringVar()
        self.device_entry = ttk.Entry(filter_frame, textvariable=self.device_filter_var, width=15)
        self.device_entry.pack(side=tk.LEFT, padx=2, pady=2)
        self.device_entry.bind("<Return>", lambda e: self._apply_filter())

        RoundedButton(filter_frame, text="적용", command=self._apply_filter, width=70).pack(side=tk.LEFT, padx=4, pady=4)
        RoundedButton(filter_frame, text="새창", command=self._open_device_window, width=70).pack(side=tk.LEFT, padx=4, pady=4)
        RoundedButton(filter_frame, text="해제", command=self._clear_filter, width=70).pack(side=tk.LEFT, padx=4, pady=4)

        # Settings
        settings_frame = ttk.LabelFrame(toolbar, text="설정")
        self._toolbar_groups.append(settings_frame)

        ttk.Label(settings_frame, text="청크:").pack(side=tk.LEFT, padx=2, pady=2)
        self.chunk_var = tk.StringVar(value=str(self.chunk_size))
        chunk_combo = ttk.Combobox(settings_frame, textvariable=self.chunk_var,
                                  values=["5000", "10000", "25000", "50000", "100000"],
                                  width=8)
        chunk_combo.pack(side=tk.LEFT, padx=2, pady=2)
        chunk_combo.bind("<<ComboboxSelected>>", self._on_chunk_changed)

        # Initial layout + reflow on resize
        toolbar.bind("<Configure>", self._reflow_toolbar)
        self.after_idle(self._reflow_toolbar)

    def _reflow_toolbar(self, event=None):
        """Re-grid toolbar groups so they wrap to the next row instead of clipping."""
        try:
            toolbar = self._toolbar
            avail = toolbar.winfo_width()
            if avail <= 1:
                avail = max(1, self.winfo_width() - 60)
            # Skip if width unchanged (prevents <Configure> feedback loops)
            if avail == self._toolbar_last_width:
                return
            self._toolbar_last_width = avail

            pad = 10
            row, col, used = 0, 0, 0
            for frame in self._toolbar_groups:
                w = frame.winfo_reqwidth() + pad
                if col > 0 and used + w > avail:
                    row += 1
                    col, used = 0, 0
                frame.grid(row=row, column=col, sticky="w", padx=(0, pad), pady=(0, 4))
                used += w
                col += 1
        except Exception:
            pass

    def _create_main_area(self, parent=None):
        """Create main content area."""
        # Use PanedWindow for resizable panes
        try:
            paned = ttk.Panedwindow(parent or self, orient=tk.HORIZONTAL)  # note: w is lowercase in ttk
        except Exception:
            paned = tk.PanedWindow(parent or self, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
        
        # Left pane - input
        left_frame = ttk.LabelFrame(paned, text="로그 입력")
        paned.add(left_frame, weight=1)
        
        self.text_area = tk.Text(left_frame, height=15, wrap="none", 
                                font=("Consolas", 9))
        text_scroll_y = ttk.Scrollbar(left_frame, orient="vertical", 
                                     command=self.text_area.yview)
        text_scroll_x = ttk.Scrollbar(left_frame, orient="horizontal", 
                                     command=self.text_area.xview)
        self.text_area.configure(yscrollcommand=text_scroll_y.set,
                               xscrollcommand=text_scroll_x.set)
        
        self.text_area.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(5, 0), pady=5)
        text_scroll_y.pack(side=tk.RIGHT, fill=tk.Y, pady=5)
        text_scroll_x.pack(side=tk.BOTTOM, fill=tk.X, padx=(5, 20), pady=(0, 5))
        
        parse_btn = RoundedButton(left_frame, text="파싱 실행", command=self._parse_data, width=110)
        parse_btn.pack(side=tk.BOTTOM, anchor="e", padx=8, pady=(0, 8))
        
        # Right pane - results
        right_frame = ttk.LabelFrame(paned, text="결과")
        paned.add(right_frame, weight=2)
        
        # Tree view
        self.tree = ttk.Treeview(right_frame, columns=self.config.COLUMNS, 
                                show="headings", height=20, selectmode="extended")
        
        # Configure columns
        for col in self.config.COLUMNS:
            self.tree.heading(col, text=col)
            self.tree.column(col, width=self._get_column_width(col), anchor="center")
        
        # Scrollbars
        tree_scroll_y = ttk.Scrollbar(right_frame, orient="vertical", 
                                     command=self.tree.yview)
        tree_scroll_x = ttk.Scrollbar(right_frame, orient="horizontal", 
                                     command=self.tree.xview)
        self.tree.configure(yscrollcommand=tree_scroll_y.set,
                          xscrollcommand=tree_scroll_x.set)
        self._tree_bind_toggle(self.tree)
        tree_bind_copy(self.tree)  # 드래그 선택 후 Ctrl+C 복사 / Ctrl+A 전체선택
        
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(5, 0), pady=5)
        tree_scroll_y.pack(side=tk.RIGHT, fill=tk.Y, pady=5)
        tree_scroll_x.pack(side=tk.BOTTOM, fill=tk.X, padx=(5, 20), pady=(0, 5))
        
        # Configure tree tags
        self._setup_tree_tags()

    def _get_column_width(self, column: str) -> int:
        """Get optimal column width."""
        width_map = {
            "URL": 220,
            "REQ_TIME": 140,
            "RSP_TIME": 140,
            "HOSTNAME": 130,
            "DEVICE": 150,
            "SERVICE": 120,
            "STATUS": 80
        }
        return width_map.get(column, 100)

    def _create_content_card(self):
        """Container hosting the notebook."""
        self.content_root = tk.Frame(self, bg=self.COL_BG)
        self.content_root.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=(6, 10))

    def _setup_tree_tags(self):
        """Configure tree view tags."""
        self.tree.tag_configure("mcls", background="#e8f5e8")
        self.tree.tag_configure("error", background="#ffe8e8")
        self.tree.tag_configure("normal", background="")

    def _create_status_bar(self):
        """Create status bar."""
        status_frame = ttk.Frame(self)
        status_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=(0, 5))
        
        self.status_var = tk.StringVar(value="행: 0")
        ttk.Label(status_frame, textvariable=self.status_var).pack(side=tk.LEFT)
        
        self.filter_status_var = tk.StringVar(value="필터: 없음")
        ttk.Label(status_frame, textvariable=self.filter_status_var).pack(side=tk.LEFT, padx=(20, 0))
        
        self.progress_var = tk.StringVar(value="")
        ttk.Label(status_frame, textvariable=self.progress_var).pack(side=tk.RIGHT)

    def _setup_bindings(self):
        """Setup keyboard bindings and events."""
        # 종료 시 감시 스레드 정리
        try:
            self.protocol("WM_DELETE_WINDOW", self._on_app_close)
        except Exception:
            pass
        # Keyboard shortcuts
        self.bind_all("<Control-o>", lambda e: self._open_files())
        self.bind_all("<Control-s>", lambda e: self._save_data())
        self.bind_all("<Control-f>", lambda e: self.device_entry.focus_set())
        self.bind_all("<Control-r>", lambda e: self._reset_app())
        self.bind("<Escape>", lambda e: self._clear_filter())
        
        # Text area events
        self.text_area.bind("<<Paste>>", self._on_text_paste)
        self.text_area.bind("<Control-v>", self._on_text_paste)
        
        # Tree events
        self.tree.bind("<Button-3>", self._on_tree_right_click)

    # Event handlers
    def _on_sort_key_changed(self, event=None):
        """Handle sort key selection change."""
        selected = self.sort_var.get()
        if selected == self.config.SORT_TYPE_LABEL:
            self.last_sort_key = "MSG_TYPE"
            self._sort_data(self.last_sort_order)
        elif selected in self.config.TIME_KEYS:
            self.last_sort_key = self.config.TIME_KEYS[selected]
            self._sort_data(self.last_sort_order)

    def _on_chunk_changed(self, event=None):
        """Handle chunk size change."""
        try:
            new_size = int(self.chunk_var.get())
            self.chunk_size = max(self.config.MIN_CHUNK, 
                                min(self.config.MAX_CHUNK, new_size))
            messagebox.showinfo("설정", f"청크 크기: {self.chunk_size:,}")
        except Exception:
            self.chunk_size = self.config.DEFAULT_CHUNK

    def _on_text_paste(self, event=None):
        """Handle text paste events (Ctrl+V / 메뉴 붙여넣기)."""
        def after_paste():
            # 요구사항: 붙여넣기 시 입력창을 맨 아래로 이동
            try:
                self.text_area.see(tk.END)
                self.text_area.mark_set("insert", tk.END)
            except Exception:
                pass
            # 결과창도 렌더링 완료 후 맨 아래로 이동
            self._scroll_results_end = True
            self._parse_data()
        self.after(50, after_paste)

    def _on_tree_right_click(self, event):
        """Handle tree right-click context menu."""
        item = self.tree.identify_row(event.y)
        if not item:
            return
        
        # 다중 선택 상태에서 우클릭하면 선택 유지 (단일 항목 우클릭 시에만 선택 변경)
        if item not in self.tree.selection():
            self.tree.selection_set(item)
        self.tree.focus(item)
        
        # Create context menu
        context_menu = tk.Menu(self, tearoff=0)
        context_menu.add_command(label="선택 행 복사 (Ctrl+C)", 
                               command=lambda: tree_copy_selection(self.tree))
        context_menu.add_command(label="선택 행 복사 (헤더 포함)", 
                               command=lambda: tree_copy_selection(self.tree, include_header=True))
        context_menu.add_command(label="전체 선택 (Ctrl+A)", 
                               command=lambda: tree_select_all(self.tree))
        context_menu.add_separator()
        context_menu.add_command(label="DEVICE로 검색", 
                               command=lambda: self._search_by_device_from_selection())
        context_menu.add_command(label="DEVICE 복사", 
                               command=lambda: self._copy_device_from_selection())
        context_menu.add_separator()
        context_menu.add_command(label="필터 해제", command=self._clear_filter)
        
        try:
            context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            context_menu.grab_release()

    def _search_by_device_from_selection(self):
        """Search by device from selected item."""
        selection = self.tree.selection()
        if not selection:
            return
        
        item = selection[0]
        values = self.tree.item(item, "values")
        if len(values) > 4:  # DEVICE is at index 4
            device = str(values[4]).strip()
            if device:
                DeviceSearchWindow(self, device, self.rows, self.config.COLUMNS, self.chunk_size)

    def _copy_device_from_selection(self):
        """Copy device value from selected item."""
        selection = self.tree.selection()
        if not selection:
            return
        
        item = selection[0]
        values = self.tree.item(item, "values")
        if len(values) > 4:  # DEVICE is at index 4
            device = str(values[4]).strip()
            try:
                self.clipboard_clear()
                self.clipboard_append(device)
                messagebox.showinfo("복사", f"DEVICE 값이 복사되었습니다: {device}")
            except Exception as e:
                messagebox.showerror("오류", f"복사 실패: {e}")

    # Main operations
    def _open_files(self):
        """Open and process multiple files."""
        file_paths = filedialog.askopenfilenames(
            title="로그 파일 선택",
            filetypes=[("모든 파일", "*.*"), ("CSV 파일", "*.csv"), ("텍스트 파일", "*.txt")]
        )
        
        if not file_paths:
            return
        
        self._process_files_async(file_paths)

    def _process_files_async(self, file_paths: List[str]):
        """Process files asynchronously."""
        self.overlay.show("파일 처리 중...", determinate=True)
        
        def process_thread():
            try:
                new_rows = []
                total_files = len(file_paths)
                
                for i, file_path in enumerate(file_paths):
                    if self._is_operation_cancelled():
                        break
                    
                    # Extract host tag from filename
                    filename = os.path.basename(file_path)
                    file_host_tag = LogProcessor.extract_host_tag(filename)
                    
                    # Process file
                    file_rows = self._process_single_file(file_path, file_host_tag)
                    new_rows.extend(file_rows)
                    
                    # Update progress
                    progress = int(((i + 1) / total_files) * 100)
                    self.after_idle(lambda p=progress, f=filename: 
                                   self.overlay.update(percent=p, message=f"처리 중: {f}"))
                
                # Update UI on main thread
                if not self._is_operation_cancelled():
                    self.after_idle(lambda: self._finalize_file_processing(new_rows))
                
            except Exception as e:
                self.after_idle(lambda: self._handle_processing_error(e))
        
        threading.Thread(target=process_thread, daemon=True).start()

    def _process_single_file(self, file_path: str, file_host_tag: str) -> List[Dict]:
        """Process a single file and return rows."""
        rows = []
        
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as file:
                buffer = []
                
                for line in file:
                    line = line.strip()
                    if line:
                        buffer.append(line)
                    
                    # Process in batches for memory efficiency
                    if len(buffer) >= 1000:
                        rows.extend(self._parse_lines_batch(buffer, file_host_tag))
                        buffer.clear()
                
                # Process remaining lines
                if buffer:
                    rows.extend(self._parse_lines_batch(buffer, file_host_tag))
        
        except Exception as e:
            messagebox.showwarning("파일 오류", f"파일 처리 실패: {file_path}\n{e}")
        
        return rows

    def _parse_lines_batch(self, lines: List[str], file_host_tag: str) -> List[Dict]:
        """Parse a batch of lines."""
        rows = []
        
        for line in lines:
            try:
                row = LogProcessor.parse_line(line)
                
                # Apply file-based hostname inference
                hostname = str(row.get("HOSTNAME", "")).strip().upper()
                if not hostname or hostname in self.config.TYPE_TOKENS:
                    if file_host_tag:
                        row["HOSTNAME"] = file_host_tag
                else:
                    canonical = LogProcessor.extract_host_tag(hostname)
                    row["HOSTNAME"] = canonical or file_host_tag or hostname
                
                rows.append(row)
                
            except Exception:
                continue  # Skip malformed lines
        
        return rows

    def _finalize_file_processing(self, new_rows: List[Dict]):
        """Finalize file processing on main thread."""
        self.overlay.hide()
        
        if not new_rows:
            messagebox.showinfo("알림", "처리할 데이터가 없습니다.")
            return
        
        self.rows = new_rows
        
        # Update text area with summary
        self.text_area.delete("1.0", tk.END)
        summary = f"[파일에서 {len(new_rows):,}건 로드됨 - 메모리 최적화를 위해 원문은 표시하지 않음]"
        self.text_area.insert("1.0", summary)
        
        # Sort and display
        self._sort_data(self.last_sort_order, from_file=True)

    def _handle_processing_error(self, error: Exception):
        """Handle file processing errors."""
        self.overlay.hide()
        messagebox.showerror("처리 오류", f"파일 처리 중 오류가 발생했습니다:\n{error}")

    def _paste_data(self):
        """Paste data from clipboard."""
        try:
            clipboard_content = self.clipboard_get()
        except Exception:
            messagebox.showinfo("알림", "클립보드에 내용이 없습니다.")
            return
        
        if not clipboard_content.strip():
            messagebox.showinfo("알림", "클립보드가 비어있습니다.")
            return
        
        self.text_area.delete("1.0", tk.END)
        self.text_area.insert("1.0", clipboard_content)
        # 요구사항: 붙여넣기 시 입력창을 맨 아래로 이동
        try:
            self.text_area.see(tk.END)
            self.text_area.mark_set("insert", tk.END)
        except Exception:
            pass
        # 결과창도 렌더링 완료 후 맨 아래로 이동
        self._scroll_results_end = True
        self._parse_data()

    def _load_sample(self):
        """Load sample data."""
        sample_data = """/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240223.0.log:ETC,MSUB,20240223234103,20240223234103,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,,0
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240223.0.log:ETC,MCON,20240223234103,20240223234103,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,dev/iot4svcToken204/iot4svcToken204/Clean,5
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240223.0.log:ETC,MPIN,20240223234303,20240223234303,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,,0
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240223.0.log:ETC,MPIN,20240223234503,20240223234503,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,,0
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp2_tppd.20240223.0.log:CTL,RPCONE,20240223234504,20240223234504,iot4svcDev204,iot4svc,200,mqtt52631,,10
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240223.0.log:REP,TEL2,20240223234639,20240223234639,iot4svcDev204,iot4svc,200,,,3
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240223.0.log:SUB,REST,20240223234639,20240223234639,iot4svcDev204,iot4svc,200,http://60.30.144.20:9000/docs/index.html,,2
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240223.0.log:REP,TEL1,20240223234639,20240223234639,iot4svcDev204,iot4svc,200,mqtt2012,,1
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240223.0.log:CTL,RPCONE,20240223234815,20240223234815,iot4svcDev204,iot4svc,200,mqtt51654,,13
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.4.log:REP,TEL1,20240224020215,20240224020215,iot4svcDev204,iot4svc,200,mqtt2012,,4
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.4.log:ETC,MPIN,20240224020415,20240224020415,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,,0
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.4.log:ETC,MPIN,20240224020615,20240224020615,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,,0
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.4.log:ETC,MPIN,20240224020815,20240224020815,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,,0
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.4.log:REP,TEL2,20240224020939,20240224020939,iot4svcDev204,iot4svc,200,,,5
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.4.log:SUB,REST,20240224020939,20240224020939,iot4svcDev204,iot4svc,200,http://60.30.144.20:9000/docs/index.html,,4
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.4.log:REP,TEL1,20240224020939,20240224020939,iot4svcDev204,iot4svc,200,mqtt2012,,2
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.4.log:ETC,MPIN,20240224021139,20240224021139,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,,0
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.4.log:ETC,MCLS,20240224021139,20240224021139,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,,0
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.5.log:CTL,RPCONE,20240224021300,20240224021300,iot4svcDev204,iot4svc,404,mqtt51654,can't send json-rpc to device no down channel else,31
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.5.log:ETC,MPIN,20240224021339,20240224021339,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,,0
/home/tapp/var/tp2/iomc/total/skttp2.0_total_tpapp1_tppd.20240224.5.log:ETC,MPIN,20240224021539,20240224021539,iot4svcDev204,iot4svc,200,mqtt2012/50.10.29.40:10404,,0
"""
        
        self.text_area.delete("1.0", tk.END)
        self.text_area.insert("1.0", sample_data)
        self._parse_data()

    def _parse_data(self):
        """Parse data from text area."""
        content = self.text_area.get("1.0", tk.END).strip()
        if not content:
            self.rows = []
            self._update_display([])
            self._update_status()
            return
        
        # 입력 정제: 프롬프트 echo / 주석 / 비CSV 라인 제거 (3열 14자리 타임스탬프 검증)
        lines = [line.strip() for line in content.splitlines()
                 if line.strip() and LogProcessor.is_valid_log_line(line.strip())]
        if not lines:
            self.rows = []
            self._update_display([])
            self._update_status()
            messagebox.showinfo("알림", "유효한 로그 라인이 없습니다.\n(3열이 14자리 타임스탬프인 CSV 라인만 처리)")
            return
        
        self._parse_lines_async(lines)

    def _parse_lines_async(self, lines: List[str]):
        """Parse lines asynchronously."""
        self.overlay.show("데이터 파싱 중...", determinate=True)
        
        def parse_thread():
            try:
                rows = []
                total = len(lines)
                
                for i, line in enumerate(lines):
                    try:
                        row = LogProcessor.parse_line(line)
                        rows.append(row)
                    except Exception:
                        continue  # Skip invalid lines
                    
                    # Update progress periodically (과도한 after_idle 호출 방지)
                    if i % 2000 == 0:
                        progress = int((i / total) * 100)
                        self.after_idle(lambda p=progress: 
                                       self.overlay.update(percent=p))
                
                # Finalize on main thread
                self.after_idle(lambda: self._finalize_parsing(rows))
                
            except Exception as e:
                self.after_idle(lambda: self._handle_processing_error(e))
        
        threading.Thread(target=parse_thread, daemon=True).start()

    def _finalize_parsing(self, rows: List[Dict]):
        """Finalize parsing on main thread."""
        self.overlay.hide()
        self.rows = rows
        self._sort_data(self.last_sort_order, from_parse=True)

    def _sort_data(self, order: str = "asc", from_parse: bool = False, from_file: bool = False):
        """Sort data and update display."""
        if not self.rows:
            self._update_display([])
            self._update_status()
            return
        
        self.last_sort_order = order
        
        # Create copy for sorting
        sorted_data = list(self.rows)
        
        if self.last_sort_key == "MSG_TYPE":
            # 타입 1차 + 시간 2차 — 로그분석/실시간 공통 로직
            sorted_data = self._msg_type_sorted(sorted_data, order)
        else:
            # Sort by type priority first, then by selected key
            sorted_data.sort(key=lambda r: -self.config.TYPE_PRIORITY.get(
                r.get("TYPE", "").upper(), 0))
            sorted_data.sort(key=lambda r: r.get(self.last_sort_key, ""),
                            reverse=(order == "desc"))
        
        # Apply current filter if active
        if self.filter_active and self.filter_device:
            filtered_data = [row for row in sorted_data 
                           if self.filter_device == str(row.get("DEVICE", "")).strip().lower()]
            self._update_display(filtered_data)
        else:
            self._update_display(sorted_data)
        
        # Reset filter status if from parse/file
        if from_parse or from_file:
            self.filter_active = False
            self.filter_device = ""
            self.device_filter_var.set("")
            self.filter_status_var.set("필터: 없음")

    def _apply_filter(self):
        """Apply device filter and render results (with messages & robust fallback)."""
        device_filter = self._get_device_filter_value()
        if not device_filter:
            try:
                from tkinter import messagebox
                messagebox.showinfo("알림", "디바이스 ID를 입력해주세요.")
                try:
                    self.device_entry.focus_set()
                except Exception:
                    pass
            finally:
                return

        try:
            filtered_data = [row for row in self.rows
                             if device_filter == str(row.get("DEVICE", "")).strip().lower()]
        except Exception:
            filtered_data = []

        if not filtered_data:
            try:
                from tkinter import messagebox
                messagebox.showinfo("알림", f"'{device_filter}' 결과가 없습니다.")
            except Exception:
                pass
            self._results = []
            try:
                self.tree.delete(*self.tree.get_children())
            except Exception:
                pass
            return

        self.filter_device = device_filter
        self.filter_active = True
        self._results = filtered_data

        try:
            self._sort_and_render()
        except Exception:
            try:
                keyf = self._sort_key_func(self._sort_key)
                data = list(self._results)
                try:
                    data.sort(key=lambda r: -self.config.TYPE_PRIORITY.get(str(r.get("TYPE","")).upper(), 0))
                except Exception:
                    pass
                data.sort(key=keyf, reverse=(self._sort_order=="desc"))
            except Exception:
                data = list(self._results)
            try:
                self.tree.delete(*self.tree.get_children())
                for row in data:
                    values = [row.get(col, "") for col in self.config.COLUMNS]
                    self.tree.insert("", "end", values=values)
            except Exception:
                pass
            try:
                self._autosize_columns()
            except Exception:
                pass

        try:
            self.filter_status_var.set(f"필터: {device_filter}")
        except Exception:
            pass

        
    def _clear_filter(self):
        """Clear current filter."""
        self.filter_device = ""
        self.filter_active = False
        self.device_filter_var.set("")
        self.filter_status_var.set("필터: 없음")
        
        if self.rows:
            self._sort_data(self.last_sort_order)

    def _open_device_window(self):
        """Open device search window."""
        device = self.device_filter_var.get().strip()
        if not device:
            messagebox.showinfo("알림", "DEVICE 값을 입력해주세요.")
            return
        
        if not self.rows:
            messagebox.showinfo("알림", "먼저 데이터를 로드해주세요.")
            return
        
        DeviceSearchWindow(self, device, self.rows, self.config.COLUMNS, self.chunk_size)

    def _save_data(self):
        """Save current tree view data to CSV."""
        items = self.tree.get_children()
        if not items:
            messagebox.showinfo("알림", "저장할 데이터가 없습니다.")
            return
        
        file_path = filedialog.asksaveasfilename(
            title="저장 위치 선택",
            defaultextension=".csv",
            filetypes=[("Excel 파일", "*.xlsx"), ("CSV 파일", "*.csv"), ("모든 파일", "*.*")],
            initialfile="sorted_logs.csv"
        )
        
        if not file_path:
            return
        
        self._save_data_async(file_path, items)

    def _save_data_async(self, file_path: str, items: List):
        """Save data asynchronously (supports .xlsx if openpyxl is installed)."""
        self.overlay.show("데이터 저장 중...", determinate=True)
        
        def save_thread():
            try:
                import os, csv
                ext = os.path.splitext(file_path)[1].lower()
                if ext == ".xlsx":
                    try:
                        from openpyxl import Workbook
                        wb = Workbook(write_only=True)
                        ws = wb.create_sheet("Logs")
                        ws.append(list(self.config.COLUMNS))
                        total = len(items)
                        for i, item in enumerate(items, 1):
                            values = list(self.tree.item(item, "values"))
                            ws.append(values)
                            if total and i % 1000 == 0:
                                p = int((i / total) * 100)
                                self.after_idle(lambda p=p: self.overlay.update(percent=p, message=f"저장 중 (Excel): {p}%"))
                        wb.save(file_path)
                    except Exception as exc:
                        raise RuntimeError("Excel 저장 실패 (openpyxl 필요). 'pip install openpyxl' 실행 후 다시 시도하세요. 원인: " + str(exc))
                else:
                    with open(file_path, "w", encoding="utf-8-sig", newline="") as f:
                        writer = csv.writer(f)
                        writer.writerow(list(self.config.COLUMNS))
                        total = len(items)
                        for i, item in enumerate(items, 1):
                            writer.writerow(list(self.tree.item(item, "values")))
                            if total and i % 5000 == 0:
                                p = int((i / total) * 100)
                                self.after_idle(lambda p=p: self.overlay.update(percent=p, message=f"저장 중 (CSV): {p}%"))
                
                self.after_idle(lambda: self._finalize_save_success(file_path))
            except Exception as e:
                self.after_idle(lambda e=e: self._handle_save_error(e))
        
        threading.Thread(target=save_thread, daemon=True).start()

    def _finalize_save_success(self, file_path: str):
        """Handle successful save."""
        self.overlay.hide()
        messagebox.showinfo("완료", f"데이터가 저장되었습니다:\n{file_path}")

    def _handle_save_error(self, error: Exception):
        """Handle save error."""
        self.overlay.hide()
        messagebox.showerror("저장 오류", f"저장 중 오류가 발생했습니다:\n{error}")

    def _reset_app(self):
        """Reset application to initial state."""
        if not messagebox.askyesno("확인", "모든 데이터를 초기화하시겠습니까?"):
            return
        
        # Cancel any ongoing operations
        self._cancel_operations()
        
        # Reset data
        self.rows = []
        self.filter_device = ""
        self.filter_active = False
        self.last_sort_key = "REQ_TIME"
        self.last_sort_order = "asc"
        
        # Reset UI
        self.text_area.delete("1.0", tk.END)
        self.tree.delete(*self.tree.get_children())
        self.device_filter_var.set("")
        self.sort_var.set("요청시간(3열)")
        
        # Reset status
        self._update_status()
        self.filter_status_var.set("필터: 없음")
        self.progress_var.set("")
        
        messagebox.showinfo("완료", "초기화가 완료되었습니다.")


    # --- Safe getters ---
    def _get_device_filter_value(self) -> str:
        """Return device filter string from available sources (device_var or entry)."""
        val = ""
        # Preferred: StringVar
        try:
            val = str(self.device_var.get())
        except Exception:
            pass
        if not val:
            # Fallback: direct entry widget if present
            try:
                val = str(self.device_entry.get())
            except Exception:
                pass
        return (val or "").strip().lower()


    # --- Sorting helpers ---
    def _type_priority(self, t: str) -> int:
        t = (t or "").upper().strip()
        if t == "MCON": return 2
        if t == "MSUB": return 1
        return 0

    def _time_to_int(self, s: str) -> int:
        try:
            import re as _re
            return int(_re.sub(r"\D", "", str(s)))
        except Exception:
            return 0

    def _sort_with_type_priority(self, rows, sort_key: str, order: str):
        asc = (order == "asc")
        if sort_key in ("REQ_TIME", "RSP_TIME"):
            def k(r):
                primary = self._time_to_int(r.get(sort_key, ""))
                secondary = -self._type_priority(r.get("TYPE", ""))  # MCON>MSUB
                return (primary if asc else -primary, secondary)
            rows.sort(key=k)
        else:
            def k(r):
                primary = str(r.get(sort_key, ""))
                # crude reverse for unicode string if needed
                if asc:
                    return (primary, -self._type_priority(r.get("TYPE","")))
                else:
                    inv = "".join(chr(0x10FFFF-ord(c)) for c in primary)
                    return (inv, -self._type_priority(r.get("TYPE","")))
            rows.sort(key=k)
        return rows


    # --- Selection toggle (click again to deselect) ---
    def _tree_bind_toggle(self, tv):
        try:
            tv.bind("<ButtonPress-1>", lambda e, t=tv: self._tree_on_press(e, t), add="+")
            tv.bind("<ButtonRelease-1>", lambda e, t=tv: self._tree_on_release(e, t), add="+")
        except Exception:
            pass
    def _tree_on_press(self, event, tv):
        region = tv.identify("region", event.x, event.y)
        if region in ("heading", "separator"):
            return
        tv._last_click_iid = tv.identify_row(event.y)
        tv._last_sel = set(tv.selection())
        tv._last_state = getattr(event, "state", 0)
    def _tree_on_release(self, event, tv):
        region = tv.identify("region", event.x, event.y)
        if region in ("heading", "separator"):
            return
        iid = tv.identify_row(event.y)
        last_iid = getattr(tv, "_last_click_iid", None)
        last_sel = getattr(tv, "_last_sel", set())
        no_mod = not (getattr(event, "state", 0) & (0x0001 | 0x0004))
        if not iid:
            tv.selection_remove(tv.selection()); tv.focus(""); return
        if iid == last_iid and (iid in last_sel) and no_mod:
            tv.selection_remove(iid); tv.focus(""); return "break"
        return

    # Display and UI updates
    def _update_display(self, data: List[Dict], is_filtered: bool = None):
        """Update tree view display."""
        # Cancel any pending render
        self._cancel_render()
        
        # Clear current items
        self.tree.delete(*self.tree.get_children())
        
        if not data:
            self._update_status(0, is_filtered)
            return
        
        # Start async rendering
        self._render_data_async(data, is_filtered)

    def _render_data_async(self, data: List[Dict], is_filtered: bool = None):
        """Render data asynchronously in chunks."""
        self._render_sequence += 1
        current_sequence = self._render_sequence
        
        total = len(data)
        chunk_size = int(self.chunk_size)
        
        if total > chunk_size:
            self.overlay.show("데이터 표시 중...", determinate=True)
        
        def render_chunk(start_index: int):
            if current_sequence != self._render_sequence:
                return  # Operation was cancelled
            
            end_index = min(start_index + chunk_size, total)
            
            # Insert items
            for i in range(start_index, end_index):
                row = data[i]
                self._insert_tree_row(row)
            
            # Update progress
            if total > chunk_size:
                progress = int((end_index / total) * 100)
                self.overlay.update(percent=progress, 
                                  message=f"표시 중: {end_index:,}/{total:,}")
            
            # Continue or finish
            if end_index < total:
                self._render_job_id = self.after(10, lambda: render_chunk(end_index))
            else:
                # Rendering complete
                if total > chunk_size:
                    self.overlay.hide(delay_ms=200)
                # 완료 시점에 1회만 컬럼 자동 조정 (기존: 청크마다 2회 호출 → O(n²))
                try:
                    self._autosize_columns()
                except Exception:
                    pass
                # 버그 수정: 기존 코드는 들여쓰기 오류로 상태바가 갱신되지 않았음
                self._update_status(total, is_filtered)
                # 붙여넣기로 트리거된 경우 결과창을 맨 아래로 이동
                if getattr(self, "_scroll_results_end", False):
                    self._scroll_results_end = False
                    try:
                        children = self.tree.get_children()
                        if children:
                            self.tree.see(children[-1])
                            self.tree.yview_moveto(1.0)
                    except Exception:
                        pass
        
        # Start rendering
        render_chunk(0)

    def _insert_tree_row(self, row: Dict):
        """Insert a single row into tree view."""
        values = [row.get(col, "") for col in self.config.COLUMNS]
        
        # Format specific columns
        # hostname already normalized at parse time; avoid double mapping
        values[0] = str(values[0]) if values[0] is not None else ""
        values[2] = LogProcessor.fmt_time14(values[2])       # REQ_TIME  
        values[3] = LogProcessor.fmt_time14(values[3])       # RSP_TIME
        
        # Determine tag
        tag = self._get_row_tag(row)
        
        self.tree.insert("", "end", values=values, tags=(tag,))

    def _get_row_tag(self, row: Dict) -> str:
        """Determine appropriate tag for row."""
        status = str(row.get("STATUS", "")).strip().upper()
        row_type = str(row.get("TYPE", "")).upper()
        
        if status and not self._is_success_status(status):
            return "error"
        elif row_type == "MCLS":
            return "mcls"
        else:
            return "normal"

    @staticmethod
    def _is_success_status(status: str) -> bool:
        """Check if status indicates success."""
        return status in ("200", "200OK") or status.startswith("200")

    def _update_status(self, count: int = None, is_filtered: bool = None):
        """Update status bar."""
        if count is None:
            count = len(self.tree.get_children())
        
        if is_filtered is None:
            is_filtered = self.filter_active
        
        if is_filtered:
            total = len(self.rows)
            self.status_var.set(f"행: {count:,} / 전체: {total:,}")
        else:
            self.status_var.set(f"행: {count:,}")

    # Utility methods
    def _cancel_operations(self):
        """Cancel all ongoing operations."""
        self._cancel_render()
        self.overlay.hide()

    def _cancel_render(self):
        """Cancel current rendering operation."""
        self._render_sequence += 1
        if self._render_job_id:
            try:
                self.after_cancel(self._render_job_id)
            except Exception:
                pass
            self._render_job_id = None

    def _is_operation_cancelled(self) -> bool:
        """Check if current operation should be cancelled."""
        # This can be extended to include actual cancellation logic
        return False

# Sample data
SAMPLE_DATA = """skttp2.0_total_adt-tpapp2,MPIN,20250626005511,20250626005511,354481100805765,AMTELECOM,200,mqtts68777315/223.33.15,0,0
skttp2.0_total_adt-tpapp1,MSUB,20250626010729,20250626010729,354481100805765,AMTELECOM,200,mqtts75175083/223.33.15,4,0
skttp2.0_total_adt-tpapp1,MCON,20250626010729,20250626010729,354481100805765,AMTELECOM,404,mqtts75175083/223.33.15,0,0
skttp2.0_total_tpapp3,MCLS,20250626010728,20250626010728,354481100805765,AMTELECOM,200,mqtts68777315/223.33.15,byServer,0"""

def main():
    """Main application entry point."""
    try:
        app = LogSorterApp()
        app.mainloop()
    except Exception as e:
        # Error logging
        import traceback
        error_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "log_sorter_error.log")
        try:
            with open(error_file, "w", encoding="utf-8") as f:
                f.write("Fatal Application Error:\n")
                f.write(f"Error: {e}\n")
                f.write("Traceback:\n")
                f.write(traceback.format_exc())
        except Exception:
            pass
        
        # Show error dialog
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("Fatal Error", 
                               f"Application encountered a fatal error:\n{e}\n\n"
                               f"Error details saved to: {error_file}")
            root.destroy()
        except Exception:
            print(f"Fatal error: {e}")

if __name__ == "__main__":
    main()