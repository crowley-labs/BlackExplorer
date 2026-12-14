"""BlackExplorer — Pure OLED Black (#000000) File Explorer powered by Everything 1.5."""

from __future__ import annotations

import ctypes
import hmac
import os
import secrets
import socket
import sys

_SRC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
if os.path.isdir(_SRC_DIR) and _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

IPC_PORT = 49271
IPC_MUTEX_NAME = "Local\\BlackExplorer_SingleInstance_Mutex"
_INSTANCE_MUTEX_HANDLE = None


def _ipc_token_path() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "BlackExplorer", "ipc.token")


def _read_ipc_token() -> str:
    try:
        with open(_ipc_token_path(), "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _try_handoff_existing_instance(raw_arg: str) -> bool:
    """If another BlackExplorer instance is running, send target_path over loopback TCP and return True."""
    global _INSTANCE_MUTEX_HANDLE
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, IPC_MUTEX_NAME)
    last_err = kernel32.GetLastError()
    if handle and last_err != 183:  # ERROR_ALREADY_EXISTS
        _INSTANCE_MUTEX_HANDLE = handle
        return False
    if handle:
        kernel32.CloseHandle(handle)
    target = os.path.abspath(raw_arg) if raw_arg.strip() else ""
    token = _read_ipc_token()
    if not token:
        return False
    payload = f"{token}\t{target}\n".encode("utf-8")
    for _ in range(3):
        try:
            with socket.create_connection(("127.0.0.1", IPC_PORT), timeout=0.5) as conn:
                conn.sendall(payload)
            return True
        except OSError:
            import time
            time.sleep(0.05)
    _INSTANCE_MUTEX_HANDLE = kernel32.CreateMutexW(None, False, IPC_MUTEX_NAME)
    return False


if __name__ == "__main__":
    _startup_arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if _try_handoff_existing_instance(_startup_arg):
        sys.exit(0)

import datetime
import queue
import re
import shutil
import string
import subprocess
import threading
import tkinter as tk
from tkinter import ttk
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

try:
    from PIL import Image, ImageOps, ImageTk
    HAS_PIL = True
except ImportError:
    Image = None
    ImageOps = None
    ImageTk = None
    HAS_PIL = False

import everything_ipc as ev
import settings as cfg
from settings_dialog import SettingsDialog
import shell_utils as su
from clean_sweep import CleanSweepPanel, shred_file, shred_folder
from disk_lens import DiskLensPanel
from vault_drive import VaultDrivePanel, VaultManager
from virtual_list import VirtualFileList

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

# Pure OLED Black + Blue Accents
BG_BLACK = "#000000"
BG_ELEVATED = "#080808"
BG_CONTROL = "#0F0F0F"
BG_HOVER = "#161616"
BG_SELECTED = "#10233F"
BORDER_HAIRLINE = "#1E1E1E"
BORDER_SUBTLE = "#161616"
TEXT_PRIMARY = "#F5F5F5"
TEXT_SECONDARY = "#8C8C8C"
TEXT_MUTED = "#555555"
ACCENT_BLUE = "#3B82F6"
ACCENT_BLUE_BRIGHT = "#60A5FA"
ACCENT_GREEN = "#22C55E"
ACCENT_RED = "#EF4444"

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".ico", ".webp", ".tif", ".tiff"}
TEXT_EXTS = {
    ".txt", ".md", ".json", ".cs", ".py", ".pyw", ".ps1", ".psm1", ".js", ".ts", ".tsx", ".jsx",
    ".html", ".htm", ".css", ".xml", ".xaml", ".ini", ".cfg", ".conf", ".toml", ".yaml", ".yml",
    ".log", ".bat", ".cmd", ".sh", ".c", ".cpp", ".h", ".hpp", ".rs", ".go", ".java", ".sql", ".csv",
}

FILTER_PRESETS = [
    ("All", ""),
    ("Folders", "folder:"),
    ("Files", "file:"),
    ("Docs", "ext:pdf;doc;docx;txt;md;xls;xlsx;csv;ppt;pptx"),
    ("Code", "ext:py;pyw;cs;ts;tsx;js;jsx;ps1;json;yaml;yml;toml;html;css;cpp;h;rs;go;bat;sh"),
    ("Media", "ext:png;jpg;jpeg;webp;gif;svg;mp4;mkv;mov;mp3;flac;wav"),
    ("Archives", "ext:zip;7z;rar;tar;gz;xz"),
    (">10 MB", "size:>10mb"),
    ("Today", "dm:today"),
]


@dataclass
class ExplorerTab:
    current_path: Optional[str] = None  # None = This PC
    back_stack: List[Optional[str]] = field(default_factory=list)
    forward_stack: List[Optional[str]] = field(default_factory=list)
    search_text: str = ""
    scope_folder: bool = False
    match_case: bool = False
    whole_word: bool = False
    match_path: bool = False
    regex: bool = False
    filter_name: str = "All"
    filter_expr: str = ""
    sort_field: int = ev.SORT_NAME
    sort_desc: bool = False

    @property
    def title(self) -> str:
        if self.search_text.strip():
            return f"⌕ {self.search_text.strip()}"
        if not self.current_path:
            return "This PC"
        trimmed = self.current_path.rstrip("\\")
        if len(trimmed) == 2 and trimmed[1] == ":":
            return trimmed + "\\"
        base = os.path.basename(trimmed)
        return base or self.current_path


def get_ready_drives() -> List[str]:
    drives = []
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    for i, letter in enumerate(string.ascii_uppercase):
        if bitmask & (1 << i):
            root = f"{letter}:\\"
            if os.path.exists(root):
                drives.append(root)
    return drives


def get_volume_label(drive_root: str) -> str:
    buf = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        drive_root, buf, 261, None, None, None, None, 0
    )
    return buf.value if ok and buf.value else "Local Disk"


class BlackExplorerApp:
    def __init__(self, startup_path: Optional[str] = None) -> None:
        self.root = tk.Tk()
        self.root.title("BlackExplorer")
        self.root.geometry("1380x840")
        self.root.minsize(900, 540)
        self.root.configure(bg=BG_BLACK)

        ico_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "BlackExplorer.ico")
        if os.path.isfile(ico_path):
            try:
                self.root.iconbitmap(ico_path)
            except Exception:
                pass

        self.settings = cfg.load_settings()
        self.pal = self.settings.get_palette()
        if self.settings.window_geometry:
            try:
                self.root.geometry(self.settings.window_geometry)
            except Exception:
                pass
        if self.settings.window_maximized:
            try:
                self.root.state("zoomed")
            except Exception:
                pass

        self.tabs: List[ExplorerTab] = []
        self.closed_tabs: List[Optional[str]] = []
        self.active_tab: Optional[ExplorerTab] = None
        self._tab_labels: Dict[int, tk.Label] = {}
        self.sidebar_visible = self.settings.show_sidebar
        self.preview_visible = self.settings.show_preview
        self.filter_bar_visible = self.settings.show_filter_bar
        self.cmd_bar_visible = self.settings.show_command_bar
        self.split_visible = False
        self.active_pane = 0
        self.split_tab: Optional[ExplorerTab] = None
        self._split_seq = 0
        self.preview_photo: Optional[tk.PhotoImage] = None
        self.everything_connected = False
        self._suppress_search_event = False
        self._clear_btn_shown = False
        self._debounce_id: Optional[str] = None
        self._search_seq = 0
        self._folder_stat_seq = 0
        self._syntax_win: Optional[tk.Toplevel] = None
        self._settings_dlg: Optional[SettingsDialog] = None
        self._filter_buttons: Dict[str, tk.Button] = {}
        self._cmd_sel_buttons: List[tk.Button] = []
        self._active_query_opts: Optional[ev.SearchOptions] = None
        self._ui_q: "queue.Queue[Callable[[], None]]" = queue.Queue()
        self._expanded_tree_paths: set[str] = set()
        self._undo_stack: List[dict] = []
        self._redo_stack: List[dict] = []
        self._dir_watcher: Optional[su.DirectoryWatcher] = None
        self._watch_debounce_id: Optional[str] = None
        self._ipc_sock: Optional[socket.socket] = None
        self.disk_lens_panel: Optional[DiskLensPanel] = None
        self.disk_lens_active = False
        self.clean_sweep_panel: Optional[CleanSweepPanel] = None
        self.clean_sweep_active = False
        self.vault_manager = VaultManager()
        self.vault_panel: Optional[VaultDrivePanel] = None
        self.vault_active = False
        self.calc_folder_sizes = False

        self._configure_ttk_styles()
        self._build_ui()
        self._bind_shortcuts()
        self.apply_settings(self.settings, save=False, refresh=False)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        su.apply_pure_black_dwm(hwnd)
        su.enable_drop_files(hwnd, lambda files, x, y: self._ui_q.put(lambda: self._on_external_drop_files(files, x, y)))

        self._build_sidebar()
        self._poll_ui_queue()
        self._start_ipc_server()
        self._check_everything_async()

        init_dir = startup_path if (startup_path and os.path.isdir(startup_path)) else self.settings.resolve_startup_path()
        self.create_tab(init_dir, switch=True)

    def _configure_ttk_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")

        style.configure(
            "Black.Vertical.TScrollbar",
            background="#1C1C1C",
            troughcolor=BG_BLACK,
            bordercolor=BG_BLACK,
            arrowcolor="#555555",
            relief="flat",
            width=10,
        )
        style.map("Black.Vertical.TScrollbar", background=[("active", ACCENT_BLUE)])

        style.configure(
            "Black.Horizontal.TScrollbar",
            background="#1C1C1C",
            troughcolor=BG_BLACK,
            bordercolor=BG_BLACK,
            arrowcolor="#555555",
            relief="flat",
            width=10,
        )
        style.map("Black.Horizontal.TScrollbar", background=[("active", ACCENT_BLUE)])

    def _make_btn(self, parent, text: str, cmd, fg=TEXT_PRIMARY, bg=BG_BLACK, padx=8, pady=3, font=("Segoe UI", 9)) -> tk.Button:
        pal = getattr(self, "pal", None)
        if pal:
            if bg == BG_BLACK:
                bg = pal["bg_main"]
            elif bg == BG_ELEVATED:
                bg = pal["bg_elevated"]
            elif bg == BG_CONTROL:
                bg = pal["bg_control"]
            if fg == TEXT_PRIMARY:
                fg = pal["text_primary"]
            elif fg == TEXT_SECONDARY:
                fg = pal["text_secondary"]
            elif fg in (ACCENT_BLUE, ACCENT_BLUE_BRIGHT):
                fg = pal["accent_bright"]

        btn = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=pal["bg_hover"] if pal else BG_HOVER,
            activeforeground=pal["text_primary"] if pal else "#FFFFFF",
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=padx,
            pady=pady,
            font=font,
            cursor="hand2",
        )
        btn._base_bg_role = "elevated" if (bg == BG_ELEVATED or (pal and bg == pal["bg_elevated"])) else ("control" if (bg == BG_CONTROL or (pal and bg == pal["bg_control"])) else "main")
        btn._fg_role = "accent" if (fg in (ACCENT_BLUE, ACCENT_BLUE_BRIGHT) or (pal and fg == pal["accent_bright"])) else ("secondary" if (fg == TEXT_SECONDARY or (pal and fg == pal["text_secondary"])) else "primary")
        btn.bind("<Enter>", lambda e: btn.configure(bg=self.pal["bg_hover"] if btn.cget("bg") == self.pal[f"bg_{btn._base_bg_role}"] else btn.cget("bg")))
        btn.bind("<Leave>", lambda e: btn.configure(bg=self.pal[f"bg_{btn._base_bg_role}"] if btn.cget("bg") == self.pal["bg_hover"] else btn.cget("bg")))
        return btn

    def _build_ui(self) -> None:
        # ROW 0: Tab Strip
        self.tab_bar = tk.Frame(self.root, bg=BG_BLACK, height=36)
        self.tab_bar.pack(fill="x", side="top")
        self.tab_bar.pack_propagate(False)

        brand = tk.Frame(self.tab_bar, bg=BG_BLACK)
        brand.pack(side="left", padx=(10, 8))
        tk.Label(brand, text="BLACK", bg=BG_BLACK, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold")).pack(side="left")
        self.brand_accent_lbl = tk.Label(brand, text="EXPLORER", bg=BG_BLACK, fg=ACCENT_BLUE, font=("Segoe UI", 9, "bold"))
        self.brand_accent_lbl.pack(side="left", padx=(3, 0))

        self.tabs_container = tk.Frame(self.tab_bar, bg=BG_BLACK)
        self.tabs_container.pack(side="left", fill="y", expand=True)

        self.btn_new_tab = self._make_btn(
            self.tab_bar,
            "+",
            lambda: self.create_tab(self.active_tab.current_path if self.active_tab else None, True),
            fg=TEXT_SECONDARY,
            padx=9,
            pady=2,
            font=("Segoe UI", 12),
        )
        self.btn_new_tab.pack(side="left", padx=4, pady=3)

        tk.Frame(self.root, bg=BORDER_SUBTLE, height=1).pack(fill="x", side="top")

        # ROW 1: Nav + Breadcrumb/Path + Everything Search Bar
        self.nav_bar = tk.Frame(self.root, bg=BG_BLACK, height=44)
        self.nav_bar.pack(fill="x", side="top", padx=8, pady=4)
        self.nav_bar.pack_propagate(False)
        nav_bar = self.nav_bar

        nav_btns = tk.Frame(nav_bar, bg=BG_BLACK)
        nav_btns.pack(side="left", padx=(0, 8))
        self.btn_back = self._make_btn(nav_btns, "←", self.go_back, padx=7, pady=3, font=("Segoe UI", 11))
        self.btn_fwd = self._make_btn(nav_btns, "→", self.go_forward, padx=7, pady=3, font=("Segoe UI", 11))
        self.btn_up = self._make_btn(nav_btns, "↑", self.go_up, padx=7, pady=3, font=("Segoe UI", 11))
        self.btn_ref = self._make_btn(nav_btns, "↻", self.refresh_all, padx=7, pady=3, font=("Segoe UI", 11))
        self.btn_home = self._make_btn(nav_btns, "⌂", lambda: self.navigate_to(None, clear_search=True), padx=7, pady=3, font=("Segoe UI", 11))
        for b in (self.btn_back, self.btn_fwd, self.btn_up, self.btn_ref, self.btn_home):
            b.pack(side="left", padx=1)
        self.btn_back.bind("<ButtonRelease-3>", lambda e: self._show_history_menu(e, back=True))
        self.btn_fwd.bind("<ButtonRelease-3>", lambda e: self._show_history_menu(e, back=False))

        split_bar = tk.Frame(nav_bar, bg=BG_BLACK)
        split_bar.pack(side="left", fill="both", expand=True)
        split_bar.columnconfigure(0, weight=5)
        split_bar.columnconfigure(1, weight=4)
        split_bar.rowconfigure(0, weight=1)

        # Breadcrumb / Path Box
        self.path_frame = tk.Frame(split_bar, bg=BG_ELEVATED, highlightbackground=BORDER_HAIRLINE, highlightthickness=1)
        self.path_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=3)
        self.path_frame.bind("<Button-1>", lambda e: self._begin_edit_path())

        self.breadcrumb_inner = tk.Frame(self.path_frame, bg=BG_ELEVATED)
        self.breadcrumb_inner.pack(fill="both", expand=True, padx=4)
        self.breadcrumb_inner.bind("<Button-1>", lambda e: self._begin_edit_path())

        self.path_var = tk.StringVar()
        self.path_entry = tk.Entry(
            self.path_frame,
            textvariable=self.path_var,
            bg=BG_ELEVATED,
            fg=TEXT_PRIMARY,
            insertbackground=ACCENT_BLUE,
            selectbackground=BG_SELECTED,
            relief="flat",
            bd=0,
            font=("Segoe UI", 10),
        )
        self.path_entry.bind("<Return>", self._commit_edit_path)
        self.path_entry.bind("<Tab>", self._autocomplete_path)
        self.path_entry.bind("<Escape>", lambda e: self._end_edit_path())
        self.path_entry.bind("<FocusOut>", lambda e: self._end_edit_path())

        # Everything Live Search Box
        self.search_frame = tk.Frame(split_bar, bg=BG_ELEVATED, highlightbackground=BORDER_HAIRLINE, highlightthickness=1)
        self.search_frame.grid(row=0, column=1, sticky="nsew", pady=3)

        self.btn_scope = tk.Button(
            self.search_frame,
            text="Global",
            command=self._toggle_scope,
            bg=BG_CONTROL,
            fg=TEXT_SECONDARY,
            activebackground=BG_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            font=("Segoe UI Semibold", 9),
            cursor="hand2",
        )
        self.btn_scope.pack(side="left", padx=(4, 4), pady=4)

        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", self._on_search_changed)
        self.search_entry = tk.Entry(
            self.search_frame,
            textvariable=self.search_var,
            bg=BG_ELEVATED,
            fg=TEXT_PRIMARY,
            insertbackground=ACCENT_BLUE,
            selectbackground=BG_SELECTED,
            relief="flat",
            bd=0,
            font=("Segoe UI", 10),
        )
        self.search_entry.pack(side="left", fill="both", expand=True, padx=4)
        self.search_entry.bind("<FocusIn>", lambda e: self.search_frame.configure(highlightbackground=ACCENT_BLUE))
        self.search_entry.bind("<FocusOut>", lambda e: self.search_frame.configure(highlightbackground=BORDER_HAIRLINE))
        self.search_entry.bind("<Escape>", lambda e: self._clear_search(focus_list=True))
        self.search_entry.bind("<Down>", lambda e: self.file_list.select_first())
        self.search_entry.bind("<Return>", lambda e: self.refresh_view())

        self.search_placeholder = tk.Label(
            self.search_entry,
            text="Search Everything... (ext:py  size:>10mb  dm:today)",
            bg=BG_ELEVATED,
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
            cursor="xterm",
        )
        self.search_placeholder.place(x=2, rely=0.5, anchor="w")
        self.search_placeholder.bind("<Button-1>", lambda e: self.search_entry.focus_set())

        flags_box = tk.Frame(self.search_frame, bg=BG_ELEVATED)
        flags_box.pack(side="right", padx=(2, 4))

        self.btn_clear_search = self._make_btn(flags_box, "✕", lambda: self._clear_search(), fg=TEXT_SECONDARY, bg=BG_ELEVATED, padx=5, pady=1, font=("Segoe UI", 9))
        self.btn_case = self._make_flag_btn(flags_box, "Aa", lambda: self._toggle_flag("match_case"))
        self.btn_word = self._make_flag_btn(flags_box, "W", lambda: self._toggle_flag("whole_word"))
        self.btn_path_flag = self._make_flag_btn(flags_box, "P", lambda: self._toggle_flag("match_path"))
        self.btn_regex = self._make_flag_btn(flags_box, ".*", lambda: self._toggle_flag("regex"))
        self.btn_help = self._make_btn(flags_box, "?", self._toggle_syntax_popup, fg=ACCENT_BLUE, bg=BG_ELEVATED, padx=6, pady=1, font=("Segoe UI", 9, "bold"))

        for b in (self.btn_case, self.btn_word, self.btn_path_flag, self.btn_regex, self.btn_help):
            b.pack(side="left", padx=1, pady=3)

        # ROW 1.5: Windows Explorer Command Bar
        self.cmd_bar = tk.Frame(self.root, bg=BG_BLACK, height=34)
        self.cmd_bar.pack(fill="x", side="top", padx=10)
        self.cmd_bar.pack_propagate(False)

        self.btn_new_menu = self._make_btn(self.cmd_bar, "+ New ▾", self._show_new_menu, fg=ACCENT_BLUE_BRIGHT, padx=8, pady=2, font=("Segoe UI Semibold", 9))
        self.btn_new_menu.pack(side="left", padx=(0, 6))
        tk.Frame(self.cmd_bar, bg=BORDER_SUBTLE, width=1, height=18).pack(side="left", padx=4, pady=6)

        self.btn_cmd_cut = self._make_btn(self.cmd_bar, "Cut", lambda: self.copy_selected(True), padx=7, pady=2)
        self.btn_cmd_copy = self._make_btn(self.cmd_bar, "Copy", lambda: self.copy_selected(False), padx=7, pady=2)
        self.btn_cmd_paste = self._make_btn(self.cmd_bar, "Paste", self.paste_here, padx=7, pady=2)
        self.btn_cmd_rename = self._make_btn(self.cmd_bar, "Rename", self.rename_selected, padx=7, pady=2)
        self.btn_cmd_delete = self._make_btn(self.cmd_bar, "Delete", self.delete_selected, padx=7, pady=2)
        for b in (self.btn_cmd_cut, self.btn_cmd_copy, self.btn_cmd_paste, self.btn_cmd_rename, self.btn_cmd_delete):
            b.pack(side="left", padx=1)
        self._cmd_sel_buttons = [self.btn_cmd_cut, self.btn_cmd_copy, self.btn_cmd_rename, self.btn_cmd_delete]

        tk.Frame(self.cmd_bar, bg=BORDER_SUBTLE, width=1, height=18).pack(side="left", padx=6, pady=6)
        self.btn_sort_menu = self._make_btn(self.cmd_bar, "⇅ Sort ▾", self._show_sort_menu, padx=8, pady=2)
        self.btn_sort_menu.pack(side="left", padx=1)
        self.btn_view_menu = self._make_btn(self.cmd_bar, "⊞ View ▾", self._show_view_menu, padx=8, pady=2)
        self.btn_view_menu.pack(side="left", padx=1)
        self.btn_sel_all = self._make_btn(self.cmd_bar, "Select All", self.file_list_select_all, padx=8, pady=2, fg=TEXT_SECONDARY)
        self.btn_sel_all.pack(side="left", padx=1)
        self.btn_disk_lens = self._make_btn(self.cmd_bar, "◔ DiskLens", self.open_disk_lens, padx=9, pady=2, fg=ACCENT_BLUE_BRIGHT)
        self.btn_disk_lens.pack(side="right", padx=2)
        self.btn_clean_sweep = self._make_btn(self.cmd_bar, "✦ CleanSweep", self.open_clean_sweep, padx=9, pady=2, fg=ACCENT_BLUE_BRIGHT)
        self.btn_clean_sweep.pack(side="right", padx=2)
        self.btn_vault = self._make_btn(self.cmd_bar, "⛨ VeraCrypt", self.open_vault_drive, padx=9, pady=2, fg=ACCENT_BLUE_BRIGHT)
        self.btn_vault.pack(side="right", padx=2)
        self.btn_gdrive_toggle = self._make_btn(self.cmd_bar, "☁ Mount Drive", self.toggle_google_drive, padx=9, pady=2, fg=TEXT_SECONDARY)
        if su.find_google_drive_exe():
            self.btn_gdrive_toggle.pack(side="right", padx=2)

        self.cmd_sep = tk.Frame(self.root, bg=BORDER_SUBTLE, height=1)
        self.cmd_sep.pack(fill="x", side="top")

        # ROW 2: Everything Quick Filter Pills + Actions
        self.filter_bar = tk.Frame(self.root, bg=BG_BLACK, height=34)
        self.filter_bar.pack(fill="x", side="top", padx=10)
        self.filter_bar.pack_propagate(False)
        filter_bar = self.filter_bar

        tk.Label(filter_bar, text="FILTER", bg=BG_BLACK, fg=TEXT_MUTED, font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 8))

        pills_frame = tk.Frame(filter_bar, bg=BG_BLACK)
        pills_frame.pack(side="left", fill="y")
        self.pills_frame = pills_frame
        self._rebuild_filter_pills()

        actions_frame = tk.Frame(filter_bar, bg=BG_BLACK)
        actions_frame.pack(side="right")
        self._make_btn(actions_frame, "+ New Folder", self.new_folder, fg=TEXT_PRIMARY, padx=8, pady=2, font=("Segoe UI", 9)).pack(side="left", padx=2)
        self._make_btn(actions_frame, ">_ Terminal", self.open_terminal_here, fg=TEXT_PRIMARY, padx=8, pady=2, font=("Segoe UI", 9)).pack(side="left", padx=2)
        self.btn_win_explorer = self._make_btn(actions_frame, "⊞ Explorer", self.open_native_explorer, fg=TEXT_PRIMARY, padx=8, pady=2, font=("Segoe UI", 9))
        self.btn_win_explorer.pack(side="left", padx=2)
        self._make_btn(actions_frame, "Everything GUI", self.open_in_everything_gui, fg=ACCENT_BLUE_BRIGHT, padx=8, pady=2, font=("Segoe UI", 9)).pack(side="left", padx=2)
        self.btn_preview_toggle = tk.Button(
            actions_frame,
            text="Preview",
            command=self.toggle_preview,
            bg=BG_SELECTED,
            fg=ACCENT_BLUE_BRIGHT,
            activebackground=BG_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=9,
            pady=2,
            font=("Segoe UI Semibold", 9),
            cursor="hand2",
        )
        self.btn_preview_toggle.pack(side="left", padx=(4, 0))
        self.btn_split_toggle = self._make_btn(actions_frame, "◫ Split", self.toggle_split_view, fg=TEXT_SECONDARY, padx=9, pady=2, font=("Segoe UI", 9))
        self.btn_split_toggle.pack(side="left", padx=(4, 0))
        self.btn_settings = self._make_btn(actions_frame, "⚙ Settings", self.open_settings, fg=TEXT_PRIMARY, padx=9, pady=2, font=("Segoe UI", 9))
        self.btn_settings.pack(side="left", padx=(4, 0))

        self.filter_sep = tk.Frame(self.root, bg=BORDER_SUBTLE, height=1)
        self.filter_sep.pack(fill="x", side="top")

        # ROW 4: Status Bar
        self.status_bar = tk.Frame(self.root, bg=BG_BLACK, height=28)
        self.status_bar.pack(fill="x", side="bottom")
        self.status_bar.pack_propagate(False)
        status_bar = self.status_bar
        tk.Frame(self.root, bg=BORDER_SUBTLE, height=1).pack(fill="x", side="bottom")

        self.status_count_lbl = tk.Label(status_bar, text="Ready", bg=BG_BLACK, fg=TEXT_SECONDARY, font=("Segoe UI", 9))
        self.status_count_lbl.pack(side="left", padx=(10, 8))

        self.status_sel_lbl = tk.Label(status_bar, text="", bg=BG_BLACK, fg=ACCENT_BLUE_BRIGHT, font=("Segoe UI", 9))
        self.status_sel_lbl.pack(side="left", padx=(6, 8))

        self.status_prog_lbl = tk.Label(status_bar, text="", bg=BG_BLACK, fg=ACCENT_GREEN, font=("Segoe UI", 9))
        self.status_prog_lbl.pack(side="left", padx=(6, 8))

        self.ev_status_frame = tk.Frame(status_bar, bg=BG_BLACK, cursor="hand2")
        self.ev_status_frame.pack(side="right", padx=10)
        self.ev_status_frame.bind("<Button-1>", lambda e: self._on_everything_status_click())
        self.ev_dot = tk.Label(self.ev_status_frame, text="●", bg=BG_BLACK, fg=ACCENT_GREEN, font=("Segoe UI", 8))
        self.ev_dot.pack(side="left", padx=(0, 5))
        self.ev_dot.bind("<Button-1>", lambda e: self._on_everything_status_click())
        self.ev_status_lbl = tk.Label(self.ev_status_frame, text="Everything 1.5 Connected", bg=BG_BLACK, fg=TEXT_SECONDARY, font=("Segoe UI", 9))
        self.ev_status_lbl.pack(side="left")
        self.ev_status_lbl.bind("<Button-1>", lambda e: self._on_everything_status_click())

        # ROW 3: 3-Pane Workspace
        self.paned = tk.PanedWindow(self.root, orient="horizontal", bg=BORDER_SUBTLE, sashwidth=2, bd=0, relief="flat")
        self.paned.pack(fill="both", expand=True)

        self.sidebar = tk.Frame(self.paned, bg=BG_BLACK, width=210)
        self.paned.add(self.sidebar, minsize=145, width=210)

        self.center_paned = tk.PanedWindow(self.paned, orient="horizontal", bg=BORDER_SUBTLE, sashwidth=2, bd=0, relief="flat")

        self.file_list = VirtualFileList(
            self.center_paned,
            on_open=self._open_item,
            on_selection_changed=self._on_selection_changed,
            on_context_menu=self._on_context_menu,
            on_sort=self._sort_by,
            on_fetch_page=self._fetch_everything_page,
            on_view_mode_changed=self._on_view_mode_changed,
            on_columns_changed=self._on_columns_changed,
            on_drop_items=self._on_drop_items,
            on_global_drag_drop=self._on_global_drag_drop,
        )
        self.center_paned.add(self.file_list, minsize=280)

        self.split_frame = tk.Frame(self.center_paned, bg=BG_BLACK)
        self.split_hdr = tk.Frame(self.split_frame, bg=BG_ELEVATED, height=30)
        self.split_hdr.pack(fill="x")
        self.split_hdr.pack_propagate(False)
        self._make_btn(self.split_hdr, "←", self._split_go_back, bg=BG_ELEVATED, padx=6, pady=1).pack(side="left")
        self._make_btn(self.split_hdr, "↑", self._split_go_up, bg=BG_ELEVATED, padx=6, pady=1).pack(side="left")
        self._make_btn(self.split_hdr, "↻", self._refresh_right_pane, bg=BG_ELEVATED, padx=6, pady=1).pack(side="left")
        self.split_path_lbl = tk.Label(self.split_hdr, text="This PC", bg=BG_ELEVATED, fg=TEXT_PRIMARY, font=("Segoe UI", 9), anchor="w")
        self.split_path_lbl.pack(side="left", fill="x", expand=True, padx=6)
        self._make_btn(self.split_hdr, "✕", self.toggle_split_view, bg=BG_ELEVATED, fg=TEXT_MUTED, padx=6, pady=1).pack(side="right")

        self.file_list_right = VirtualFileList(
            self.split_frame,
            on_open=self._open_item_right,
            on_selection_changed=self._on_selection_changed_right,
            on_context_menu=self._on_context_menu_right,
            on_sort=self._sort_by_right,
            on_fetch_page=lambda o, l, cb: None,
            on_view_mode_changed=self._on_view_mode_changed,
            on_columns_changed=self._on_columns_changed,
            on_drop_items=self._on_drop_items,
            on_global_drag_drop=self._on_global_drag_drop,
        )
        self.file_list_right.pack(fill="both", expand=True)
        self.file_list.body_canvas.bind("<ButtonPress-1>", lambda e: self._set_active_pane(0), add="+")
        self.file_list_right.body_canvas.bind("<ButtonPress-1>", lambda e: self._set_active_pane(1), add="+")

        self.paned.add(self.center_paned, minsize=380)

        self.preview_frame = tk.Frame(self.paned, bg=BG_BLACK, width=300)
        self.paned.add(self.preview_frame, minsize=180, width=300)
        self._build_preview_pane()

    def _make_flag_btn(self, parent, text: str, cmd) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=BG_CONTROL,
            fg=TEXT_SECONDARY,
            activebackground=BG_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=6,
            pady=1,
            font=("Segoe UI Semibold", 8),
            cursor="hand2",
        )

    def _build_preview_pane(self) -> None:
        inner = tk.Frame(self.preview_frame, bg=BG_BLACK)
        inner.pack(fill="both", expand=True, padx=12, pady=12)

        self.prev_title = tk.Label(inner, text="No Selection", bg=BG_BLACK, fg=TEXT_PRIMARY, font=("Segoe UI Semibold", 10), anchor="w", justify="left", wraplength=270)
        self.prev_title.pack(fill="x", pady=(0, 6))

        self.prev_meta = tk.Label(inner, text="Select a file or folder to inspect details and preview contents.", bg=BG_BLACK, fg=TEXT_SECONDARY, font=("Segoe UI", 9), anchor="w", justify="left", wraplength=270)
        self.prev_meta.pack(fill="x", pady=(0, 10))

        self.prev_actions = tk.Frame(inner, bg=BG_BLACK)
        self._make_btn(self.prev_actions, "Open", self._open_selected, bg=BG_CONTROL, padx=8, pady=3, font=("Segoe UI", 9)).pack(side="left", padx=(0, 4))
        self._make_btn(self.prev_actions, "Terminal", self.open_terminal_selected, bg=BG_CONTROL, padx=8, pady=3, font=("Segoe UI", 9)).pack(side="left", padx=(0, 4))
        self._make_btn(self.prev_actions, "Explorer", self.reveal_selected, bg=BG_CONTROL, padx=8, pady=3, font=("Segoe UI", 9)).pack(side="left", padx=(0, 4))
        self._make_btn(self.prev_actions, "Props", self.properties_selected, bg=BG_CONTROL, padx=8, pady=3, font=("Segoe UI", 9)).pack(side="left")

        self.prev_img_lbl = tk.Label(inner, bg="#050505", bd=1, relief="solid", highlightbackground=BORDER_HAIRLINE)

        self.prev_text_box = tk.Text(
            inner,
            bg="#050505",
            fg="#D4D4D4",
            insertbackground=ACCENT_BLUE,
            selectbackground=BG_SELECTED,
            relief="flat",
            highlightbackground=BORDER_HAIRLINE,
            highlightthickness=1,
            font=("Consolas", 9),
            wrap="word",
            state="disabled",
            padx=8,
            pady=8,
        )

    def _build_sidebar(self) -> None:
        for w in self.sidebar.winfo_children():
            w.destroy()

        canvas = tk.Canvas(self.sidebar, bg=self.pal["bg_main"], highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        inner = tk.Frame(canvas, bg=self.pal["bg_main"])
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))

        def _sb_wheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        canvas.bind("<MouseWheel>", _sb_wheel)

        def _bind_wheel(widget):
            widget.bind("<MouseWheel>", _sb_wheel)

        qa_hdr = tk.Frame(inner, bg=self.pal["bg_main"])
        qa_hdr.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(qa_hdr, text="QUICK ACCESS", bg=self.pal["bg_main"], fg=TEXT_MUTED, font=("Segoe UI", 8, "bold"), anchor="w").pack(side="left")
        qa_add_btn = tk.Label(qa_hdr, text="+", bg=self.pal["bg_main"], fg=self.pal["accent_bright"], font=("Segoe UI", 10, "bold"), cursor="hand2", padx=4)
        qa_add_btn.pack(side="right")
        qa_add_btn.bind("<Button-1>", lambda e: self._add_quick_access_folder())

        drive_root = su.get_google_drive_root()
        for qa_idx, qa_item in enumerate(self.settings.quick_access):
            label = qa_item.get("label", "")
            target = qa_item.get("target", "")
            is_recycle = target == "special:recycle_bin"
            is_this_pc = target == "special:this_pc"
            is_gdrive = target == "special:google_drive"

            if is_gdrive:
                if not drive_root:
                    continue
                resolved_path = drive_root
            elif is_this_pc:
                resolved_path = None
            elif is_recycle:
                resolved_path = "shell:RecycleBinFolder"
            else:
                if not target or not os.path.isdir(target):
                    continue
                resolved_path = target

            icon_target = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "shell32.dll") if is_recycle else ("C:\\" if is_this_pc else resolved_path)
            icon = su.get_fast_shell_icon(icon_target, True, is_this_pc)
            cmd = su.open_recycle_bin if is_recycle else (lambda p=resolved_path: self.navigate_to(p, clear_search=True))
            btn = tk.Button(
                inner,
                text=f"  {label}",
                image=icon,
                compound="left",
                command=cmd,
                bg=self.pal["bg_main"],
                fg=self.pal["text_primary"],
                activebackground=self.pal["bg_hover"],
                activeforeground="#FFFFFF",
                anchor="w",
                relief="flat",
                bd=0,
                padx=12,
                pady=4,
                font=("Segoe UI", 10),
                cursor="hand2",
            )
            btn._icon = icon
            if resolved_path and not is_recycle:
                btn._drop_path = resolved_path
            btn.bind("<Enter>", lambda e, b=btn: b.configure(bg=self.pal["bg_hover"]))
            btn.bind("<Leave>", lambda e, b=btn: b.configure(bg=self.pal["bg_main"]))
            btn.bind("<ButtonRelease-3>", lambda e, p=resolved_path, lbl=label, rec=is_recycle, idx=qa_idx: self._on_sidebar_context_menu(e, p, lbl, is_recycle=rec, qa_index=idx))
            _bind_wheel(btn)
            btn.pack(fill="x")

        tk.Frame(inner, bg=self.pal["border_subtle"], height=1).pack(fill="x", padx=10, pady=10)
        tk.Label(inner, text="DRIVES", bg=self.pal["bg_main"], fg=TEXT_MUTED, font=("Segoe UI", 8, "bold"), anchor="w").pack(fill="x", padx=12, pady=(0, 4))

        for drv in get_ready_drives():
            self._render_sidebar_drive(inner, drv, _bind_wheel)

        self.vault_manager.refresh()
        if self.settings.enable_vault_drive and self.vault_manager.volumes:
            tk.Frame(inner, bg=self.pal["border_subtle"], height=1).pack(fill="x", padx=10, pady=8)
            tk.Label(inner, text="VERACRYPT DRIVES", bg=self.pal["bg_main"], fg=self.pal["accent"], font=("Segoe UI", 8, "bold"), anchor="w").pack(fill="x", padx=12, pady=(0, 4))
            for letter, vol in sorted(self.vault_manager.volumes.items()):
                vb = tk.Button(
                    inner,
                    text=f"  ⛨ {vol.display_label}",
                    command=lambda u=vol.root_path: (self.close_vault_drive(), self.navigate_to(u, clear_search=True)),
                    bg=self.pal["bg_main"],
                    fg=self.pal["accent_bright"],
                    activebackground=self.pal["bg_hover"],
                    activeforeground="#FFFFFF",
                    anchor="w",
                    relief="flat",
                    bd=0,
                    padx=12,
                    pady=4,
                    font=("Segoe UI", 9),
                    cursor="hand2",
                )
                _bind_wheel(vb)
                vb.pack(fill="x")

        if su.find_google_drive_exe():
            is_mounted = bool(drive_root)
            mnt_btn = tk.Button(
                inner,
                text="  ⏏ Unmount Google Drive" if is_mounted else "  + Mount Google Drive",
                command=self.toggle_google_drive,
                bg=self.pal["bg_control"],
                fg="#FCA5A5" if is_mounted else self.pal["accent_bright"],
                activebackground=self.pal["bg_hover"],
                activeforeground="#FFFFFF",
                anchor="w",
                relief="flat",
                bd=0,
                padx=10,
                pady=6,
                font=("Segoe UI Semibold", 9),
                cursor="hand2",
            )
            _bind_wheel(mnt_btn)
            mnt_btn.pack(fill="x", padx=10, pady=(8, 4))
        self._update_gdrive_toggle_btn()

    def _render_sidebar_drive(self, parent: tk.Frame, drv: str, bind_wheel) -> None:
        try:
            usage = shutil.disk_usage(drv)
            ratio = (usage.total - usage.free) / usage.total if usage.total else 0.0
            free_str = ev.format_bytes(usage.free) + " free"
        except Exception:
            ratio = 0.0
            free_str = ""
        label = f"{get_volume_label(drv)} ({drv.rstrip(chr(92))})"
        icon = su.get_fast_shell_icon(drv, True, True)
        expanded = drv in self._expanded_tree_paths

        row = tk.Frame(parent, bg=self.pal["bg_main"], cursor="hand2")
        row.pack(fill="x", padx=6, pady=2)

        top = tk.Frame(row, bg=self.pal["bg_main"])
        top.pack(fill="x", padx=2)

        exp_btn = tk.Label(top, text="▾" if expanded else "▸", bg=self.pal["bg_main"], fg=TEXT_MUTED, font=("Segoe UI", 8), width=2, cursor="hand2")
        exp_btn.pack(side="left")
        exp_btn.bind("<Button-1>", lambda e, p=drv: self._toggle_tree_expand(p))

        ic_lbl = tk.Label(top, image=icon, bg=self.pal["bg_main"])
        ic_lbl._icon = icon
        ic_lbl.pack(side="left", padx=(0, 6))
        nm_lbl = tk.Label(top, text=label, bg=self.pal["bg_main"], fg="#E5E5E5", font=("Segoe UI", 9), anchor="w")
        nm_lbl.pack(side="left", fill="x", expand=True)

        bar = tk.Canvas(row, height=3, bg="#181818", highlightthickness=0, bd=0)
        bar.pack(fill="x", padx=(34, 8), pady=(3, 1))
        bar_color = ACCENT_RED if ratio > 0.9 else self.pal["accent"]
        bar.bind("<Configure>", lambda e, c=bar, r=ratio, col=bar_color: (c.delete("all"), c.create_rectangle(0, 0, max(2, int(e.width * r)), 3, fill=col, outline="")))

        fr_lbl = tk.Label(row, text=free_str, bg=self.pal["bg_main"], fg=TEXT_MUTED, font=("Segoe UI", 8), anchor="w")
        fr_lbl.pack(fill="x", padx=(34, 4))

        for w in (row, top, ic_lbl, nm_lbl, bar, fr_lbl):
            w._drop_path = drv
            w.bind("<Button-1>", lambda e, p=drv: self.navigate_to(p, clear_search=True))
            w.bind("<ButtonRelease-3>", lambda e, p=drv, l=label: self._on_sidebar_context_menu(e, p, l))
            bind_wheel(w)
        bind_wheel(exp_btn)

        if expanded:
            self._render_tree_children(parent, drv, depth=1, bind_wheel=bind_wheel)

    def _render_tree_children(self, parent: tk.Frame, folder_path: str, depth: int, bind_wheel) -> None:
        if depth > 4:
            return
        try:
            subs = []
            with os.scandir(folder_path) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    try:
                        attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
                        if not self.settings.show_hidden and ((attrs & 0x02) or (attrs & 0x04) or entry.name.startswith(".")):
                            continue
                    except Exception:
                        pass
                    subs.append(entry.path)
            subs.sort(key=lambda p: os.path.basename(p).lower())
        except Exception:
            return

        pad_left = 14 + depth * 12
        for sub in subs[:80]:
            expanded = sub in self._expanded_tree_paths
            name = os.path.basename(sub)
            f = tk.Frame(parent, bg=self.pal["bg_main"])
            f.pack(fill="x", padx=(pad_left, 4), pady=1)

            exp_lbl = tk.Label(f, text="▾" if expanded else "▸", bg=self.pal["bg_main"], fg=TEXT_MUTED, font=("Segoe UI", 8), width=2, cursor="hand2")
            exp_lbl.pack(side="left")
            exp_lbl.bind("<Button-1>", lambda e, p=sub: self._toggle_tree_expand(p))

            ic = su.get_fast_shell_icon(sub, True, False)
            btn = tk.Button(
                f,
                text=f" {name}",
                image=ic,
                compound="left",
                command=lambda p=sub: self.navigate_to(p, clear_search=True),
                bg=self.pal["bg_main"],
                fg="#CCCCCC",
                activebackground=self.pal["bg_hover"],
                activeforeground="#FFFFFF",
                anchor="w",
                relief="flat",
                bd=0,
                padx=4,
                pady=2,
                font=("Segoe UI", 9),
                cursor="hand2",
            )
            btn._icon = ic
            btn._drop_path = sub
            btn.bind("<Enter>", lambda e, b=btn: b.configure(bg=self.pal["bg_hover"]))
            btn.bind("<Leave>", lambda e, b=btn: b.configure(bg=self.pal["bg_main"]))
            btn.bind("<ButtonRelease-3>", lambda e, p=sub, l=name: self._on_sidebar_context_menu(e, p, l))
            btn.pack(side="left", fill="x", expand=True)
            bind_wheel(f)
            bind_wheel(exp_lbl)
            bind_wheel(btn)

            if expanded:
                self._render_tree_children(parent, sub, depth + 1, bind_wheel)

    def _toggle_tree_expand(self, path: str) -> None:
        if path in self._expanded_tree_paths:
            self._expanded_tree_paths.remove(path)
        else:
            self._expanded_tree_paths.add(path)
        self._build_sidebar()

    def _on_sidebar_context_menu(self, event, path: Optional[str], label: str, is_recycle: bool = False, is_custom_pin: bool = False, qa_index: Optional[int] = None) -> None:
        menu = tk.Menu(
            self.root, tearoff=0, bg="#080808", fg=TEXT_PRIMARY,
            activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF",
            bd=1, relief="solid", font=("Segoe UI", 9),
        )
        if is_recycle:
            menu.add_command(label="Open Recycle Bin", command=su.open_recycle_bin)
            menu.add_command(label="Empty Recycle Bin", command=self._empty_recycle_bin)
        elif path is None:
            menu.add_command(label="Open This PC", command=lambda: self.navigate_to(None, clear_search=True))
            menu.add_command(label="Open in New Tab", command=lambda: self.create_tab(None, True))
        else:
            menu.add_command(label="Open", command=lambda: self.navigate_to(path, clear_search=True))
            menu.add_command(label="Open in New Tab", command=lambda: self.create_tab(path, True))
            if self.settings.enable_disk_lens:
                menu.add_command(label="Analyze Disk Space", command=lambda: self.open_disk_lens(path))
            menu.add_command(label="Open in Windows Terminal", command=lambda: su.open_in_terminal(path, True))
            menu.add_separator()
            if qa_index is None and os.path.isdir(path) and len(path.rstrip("\\")) > 2:
                menu.add_command(label="Pin to Quick Access", command=lambda: self._pin_folder(path))
            drive_root = su.get_google_drive_root()
            if drive_root and os.path.normcase(path) == os.path.normcase(drive_root):
                menu.add_command(label="Unmount Google Drive", command=self._unmount_google_drive)
            menu.add_command(label="Properties", command=lambda: su.show_properties(path))

        if qa_index is not None:
            menu.add_separator()
            if qa_index > 0:
                menu.add_command(label="Move Up in Quick Access", command=lambda: self._move_quick_access(qa_index, -1))
            if qa_index < len(self.settings.quick_access) - 1:
                menu.add_command(label="Move Down in Quick Access", command=lambda: self._move_quick_access(qa_index, 1))
            menu.add_command(label="Rename Quick Access Label...", command=lambda: self._rename_quick_access(qa_index))
            menu.add_command(label="Remove from Quick Access", command=lambda: self._remove_quick_access(qa_index))
            menu.add_separator()
            menu.add_command(label="Add Folder to Quick Access...", command=self._add_quick_access_folder)
            menu.add_command(label="Reset Quick Access to Defaults", command=self._reset_quick_access)

        if menu.index("end") is not None:
            menu.tk_popup(event.x_root, event.y_root)

    def _add_quick_access_folder(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(parent=self.root, title="Add Folder to Quick Access")
        if chosen:
            self._pin_folder(os.path.normpath(chosen))

    def _move_quick_access(self, idx: int, delta: int) -> None:
        nxt = idx + delta
        qa = self.settings.quick_access
        if 0 <= idx < len(qa) and 0 <= nxt < len(qa):
            qa[idx], qa[nxt] = qa[nxt], qa[idx]
            self.settings.quick_access_customized = True
            cfg.save_settings(self.settings)
            self._build_sidebar()

    def _rename_quick_access(self, idx: int) -> None:
        qa = self.settings.quick_access
        if 0 <= idx < len(qa):
            new_lbl = self._prompt_dark("Rename Quick Access", "Display label:", qa[idx]["label"])
            if new_lbl:
                qa[idx]["label"] = new_lbl
                self.settings.quick_access_customized = True
                cfg.save_settings(self.settings)
                self._build_sidebar()

    def _remove_quick_access(self, idx: int) -> None:
        if 0 <= idx < len(self.settings.quick_access):
            removed = self.settings.quick_access.pop(idx)
            tgt = removed.get("target", "")
            if tgt:
                self.settings.custom_pins = [p for p in self.settings.custom_pins if os.path.normcase(p) != os.path.normcase(tgt)]
            self.settings.quick_access_customized = True
            cfg.save_settings(self.settings)
            self._build_sidebar()

    def _reset_quick_access(self) -> None:
        self.settings.quick_access = cfg.default_quick_access()
        self.settings.custom_pins = []
        self.settings.quick_access_customized = False
        cfg.save_settings(self.settings)
        self._build_sidebar()

    def _empty_recycle_bin(self) -> None:
        hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        su.empty_recycle_bin(hwnd)

    def _unmount_google_drive(self) -> None:
        drive_root = su.get_google_drive_root()
        if drive_root:
            drv_prefix = drive_root[:2].lower()
            for tab in self.tabs:
                if tab.current_path and tab.current_path.lower().startswith(drv_prefix):
                    tab.current_path = None
            if self.active_tab and self.active_tab.current_path is None:
                self._render_breadcrumbs()
                self._update_nav_buttons()
        self.status_count_lbl.configure(text="Unmounting Google Drive...")

        def worker():
            su.unmount_google_drive()
            self._ui_q.put(lambda: self._poll_unmount(0))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_unmount(self, attempts: int = 0) -> None:
        if not self.root.winfo_exists():
            return
        if not su.get_google_drive_root() or attempts >= 12:
            self.refresh_all()
            self.status_count_lbl.configure(text="Google Drive unmounted")
            return
        self.root.after(300, lambda: self._poll_unmount(attempts + 1))

    def _update_gdrive_toggle_btn(self) -> None:
        if not hasattr(self, "btn_gdrive_toggle"):
            return
        mounted = bool(su.get_google_drive_root())
        self.btn_gdrive_toggle.configure(
            text="☁ Unmount Drive" if mounted else "☁ Mount Drive",
            fg="#FCA5A5" if mounted else self.pal["accent_bright"],
        )

    def toggle_google_drive(self) -> None:
        if su.get_google_drive_root():
            self._unmount_google_drive()
        else:
            self._mount_and_open_drive()

    def _mount_and_open_drive(self) -> None:
        self.status_count_lbl.configure(text="Mounting Google Drive...")
        if not su.mount_google_drive():
            self._alert_dark("Google Drive", "Google Drive for Desktop executable was not found.")
            return

        def poll_mount(attempts: int = 0) -> None:
            if not self.root.winfo_exists():
                return
            root = su.get_google_drive_root()
            if root:
                self.refresh_all()
                self.status_count_lbl.configure(text=f"Google Drive mounted ({root})")
                return
            if attempts < 20:
                self.root.after(500, lambda: poll_mount(attempts + 1))
            else:
                self.refresh_all()
                self.status_count_lbl.configure(text="Google Drive did not mount yet (check sign-in)")

        self.root.after(600, lambda: poll_mount(0))

    def _bind_shortcuts(self) -> None:
        self.root.bind("<Control-f>", lambda e: self._focus_search())
        self.root.bind("<Control-e>", lambda e: self._focus_search())
        self.root.bind("<Control-Shift-E>", lambda e: self.open_in_everything_gui())
        self.root.bind("<Control-l>", lambda e: self._begin_edit_path())
        self.root.bind("<Alt-d>", lambda e: self._begin_edit_path())
        self.root.bind("<Control-t>", lambda e: self.create_tab(self.active_tab.current_path if self.active_tab else None, True))
        self.root.bind("<Control-Shift-T>", lambda e: self._reopen_closed_tab())
        self.root.bind("<Control-w>", lambda e: self.close_tab(self.active_tab) if self.active_tab else None)
        self.root.bind("<Control-Tab>", lambda e: self._cycle_tab(1))
        self.root.bind("<Control-Shift-Tab>", lambda e: self._cycle_tab(-1))
        self.root.bind("<Control-Shift-N>", lambda e: self.new_folder())
        self.root.bind("<Alt-p>", lambda e: self.toggle_preview())
        self.root.bind("<Control-b>", lambda e: self.toggle_sidebar())
        self.root.bind("<Control-h>", lambda e: self.toggle_hidden_files())
        self.root.bind("<Control-z>", lambda e: self.undo_last())
        self.root.bind("<Control-y>", lambda e: self.redo_last())
        self.root.bind("<Control-Shift-A>", lambda e: self.open_disk_lens())
        self.root.bind("<Control-Shift-W>", lambda e: self.open_clean_sweep())
        self.root.bind("<Control-Shift-V>", lambda e: self.open_vault_drive())
        self.root.bind("<Control-comma>", lambda e: self.open_settings())
        self.root.bind("<Alt-Left>", lambda e: self.go_back())
        self.root.bind("<Alt-Right>", lambda e: self.go_forward())
        self.root.bind("<Alt-Up>", lambda e: self.go_up())
        self.root.bind("<F3>", lambda e: self.toggle_split_view())
        self.root.bind("<F5>", lambda e: self.refresh_all())
        self.root.bind("<Button-4>", lambda e: self.go_back())
        self.root.bind("<Button-5>", lambda e: self.go_forward())

        bc = self.file_list.body_canvas
        bc.bind("<BackSpace>", lambda e: self.go_up())
        bc.bind("<F2>", lambda e: self.rename_selected())
        bc.bind("<Delete>", lambda e: self.delete_selected(permanent=False))
        bc.bind("<Shift-Delete>", lambda e: self.delete_selected(permanent=True))
        bc.bind("<Control-c>", lambda e: self.copy_selected(False))
        bc.bind("<Control-x>", lambda e: self.copy_selected(True))
        bc.bind("<Control-v>", lambda e: self.paste_here())
        bc.bind("<Control-d>", lambda e: self.duplicate_selected())
        bc.bind("<Control-Shift-C>", lambda e: self.copy_selected_paths())
        bc.bind("<Alt-Return>", lambda e: self.properties_selected())

    def _focus_search(self) -> None:
        self.search_entry.focus_set()
        self.search_entry.select_range(0, "end")

    # ---------------- Tabs ----------------

    def create_tab(self, path: Optional[str], switch: bool = True) -> None:
        tab = ExplorerTab(current_path=path, scope_folder=self.settings.default_scope_folder)
        self.tabs.append(tab)
        if switch:
            self.switch_tab(tab)
        else:
            self._render_tabs()

    def switch_tab(self, tab: ExplorerTab) -> None:
        self.active_tab = tab
        self._suppress_search_event = True
        try:
            self.search_var.set(tab.search_text)
        finally:
            self._suppress_search_event = False
        self._sync_search_ui()
        self._restart_dir_watcher(tab.current_path)
        self._render_tabs()
        self._render_breadcrumbs()
        self._update_nav_buttons()
        self.refresh_view()

    def close_tab(self, tab: ExplorerTab) -> None:
        if len(self.tabs) <= 1:
            self._on_close()
            return
        self.closed_tabs.append(tab.current_path)
        if len(self.closed_tabs) > 20:
            self.closed_tabs.pop(0)
        idx = self.tabs.index(tab)
        self.tabs.remove(tab)
        if self.active_tab is tab:
            self.switch_tab(self.tabs[max(0, idx - 1)])
        else:
            self._render_tabs()

    def _reopen_closed_tab(self) -> None:
        if self.closed_tabs:
            self.create_tab(self.closed_tabs.pop(), switch=True)

    def _cycle_tab(self, delta: int) -> None:
        if len(self.tabs) <= 1 or not self.active_tab:
            return
        idx = self.tabs.index(self.active_tab)
        self.switch_tab(self.tabs[(idx + delta) % len(self.tabs)])

    def _render_tabs(self) -> None:
        for w in self.tabs_container.winfo_children():
            w.destroy()
        self._tab_labels.clear()

        p = self.pal
        for tab in self.tabs:
            active = tab is self.active_tab
            bg = p["bg_elevated"] if active else p["bg_main"]
            holder = tk.Frame(self.tabs_container, bg=bg, highlightbackground=p["border_hairline"] if active else p["border_subtle"], highlightthickness=1)
            holder.pack(side="left", fill="y", padx=(1, 1), pady=(4, 0))

            title = tab.title
            lbl = tk.Label(
                holder,
                text=title[:24] + ("…" if len(title) > 24 else ""),
                bg=bg,
                fg=p["text_primary"] if active else p["text_secondary"],
                font=("Segoe UI", 9),
                padx=10,
                cursor="hand2",
            )
            lbl.pack(side="left", fill="y")
            self._tab_labels[id(tab)] = lbl

            cls = tk.Button(
                holder,
                text="✕",
                command=lambda t=tab: self.close_tab(t),
                bg=bg,
                fg=p["text_muted"],
                activebackground=p["bg_hover"],
                activeforeground=p["text_primary"],
                relief="flat",
                bd=0,
                padx=6,
                font=("Segoe UI", 8),
                cursor="hand2",
            )
            cls.pack(side="left", fill="y")

            if active:
                tk.Frame(holder, bg=ACCENT_BLUE, height=2).place(relx=0, rely=1.0, anchor="sw", relwidth=1.0)

            for w in (holder, lbl):
                w.bind("<Button-1>", lambda e, t=tab: self.switch_tab(t))
                w.bind("<Button-2>", lambda e, t=tab: self.close_tab(t))
                w.bind("<ButtonRelease-3>", lambda e, t=tab: self._show_tab_menu(e, t))

    def _update_active_tab_title(self) -> None:
        if not self.active_tab:
            return
        lbl = self._tab_labels.get(id(self.active_tab))
        if lbl and lbl.winfo_exists():
            t = self.active_tab.title
            lbl.configure(text=t[:24] + ("…" if len(t) > 24 else ""))

    # ---------------- Navigation & Breadcrumbs ----------------

    def navigate_to(self, path: Optional[str], record_history: bool = True, clear_search: bool = False) -> None:
        if self.split_visible and self.active_pane == 1 and self.split_tab is not None:
            self._split_navigate_to(path, record_history=record_history)
            return
        if not self.active_tab:
            return
        if path and not os.path.isdir(path):
            return
        if record_history:
            self.active_tab.back_stack.append(self.active_tab.current_path)
            self.active_tab.forward_stack.clear()

        self.active_tab.current_path = os.path.abspath(path) if path else None
        if self.active_tab.current_path:
            self.settings.last_folder = self.active_tab.current_path
            rec = [p for p in self.settings.recent_paths if os.path.normcase(p) != os.path.normcase(self.active_tab.current_path)]
            rec.insert(0, self.active_tab.current_path)
            self.settings.recent_paths = rec[:25]
            cfg.save_settings(self.settings)

        if clear_search and self.active_tab.search_text:
            self._suppress_search_event = True
            self.active_tab.search_text = ""
            self.search_var.set("")
            self._suppress_search_event = False
            self._sync_search_ui()

        self._restart_dir_watcher(self.active_tab.current_path)
        self._render_tabs()
        self._render_breadcrumbs()
        self._update_nav_buttons()
        self.refresh_view()

    def _render_breadcrumbs(self) -> None:
        for w in self.breadcrumb_inner.winfo_children():
            w.destroy()
        if not self.active_tab:
            return

        self._add_crumb("This PC", None)
        if self.active_tab.current_path:
            full = self.active_tab.current_path.rstrip("\\")
            parts = [p for p in full.split("\\") if p]
            acc = ""
            for i, part in enumerate(parts):
                sep = tk.Label(self.breadcrumb_inner, text="›", bg=self.pal["bg_elevated"], fg=TEXT_MUTED, font=("Segoe UI", 10), cursor="hand2", padx=2)
                sep.pack(side="left")
                parent_for_sep = acc if acc else None
                sep.bind("<Button-1>", lambda e, p=parent_for_sep: self._show_crumb_siblings(e, p))
                acc = (part + "\\") if (i == 0 and part.endswith(":")) else os.path.join(acc, part)
                self._add_crumb(part, acc)

    def _show_crumb_siblings(self, event, parent_path: Optional[str]) -> None:
        menu = tk.Menu(
            self.root, tearoff=0, bg="#080808", fg=TEXT_PRIMARY,
            activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF",
            bd=1, relief="solid", font=("Segoe UI", 9),
        )
        if parent_path is None:
            for drv in get_ready_drives():
                lbl = f"{get_volume_label(drv)} ({drv.rstrip(chr(92))})"
                menu.add_command(label=lbl, command=lambda p=drv: self.navigate_to(p, clear_search=True))
        elif os.path.isdir(parent_path):
            try:
                subs = []
                with os.scandir(parent_path) as it:
                    for entry in it:
                        if entry.is_dir(follow_symlinks=False):
                            subs.append(entry.path)
                subs.sort(key=lambda x: os.path.basename(x).lower())
                for sub in subs[:40]:
                    menu.add_command(label=os.path.basename(sub), command=lambda p=sub: self.navigate_to(p, clear_search=True))
            except Exception:
                pass
        if menu.index("end") is not None:
            menu.tk_popup(event.widget.winfo_rootx(), event.widget.winfo_rooty() + event.widget.winfo_height() + 2)

    def _add_crumb(self, text: str, path: Optional[str]) -> None:
        b = self._make_btn(self.breadcrumb_inner, text, lambda p=path: self.navigate_to(p, clear_search=True), fg=self.pal["text_primary"], bg=self.pal["bg_elevated"], padx=5, pady=1, font=("Segoe UI", 10))
        if path:
            b._drop_path = path
        b.pack(side="left")

    def _update_nav_buttons(self) -> None:
        if not self.active_tab:
            return
        self.btn_back.configure(fg=TEXT_PRIMARY if self.active_tab.back_stack else TEXT_MUTED)
        self.btn_fwd.configure(fg=TEXT_PRIMARY if self.active_tab.forward_stack else TEXT_MUTED)
        self.btn_up.configure(fg=TEXT_PRIMARY if self.active_tab.current_path else TEXT_MUTED)

    def go_back(self) -> None:
        if not self.active_tab or not self.active_tab.back_stack:
            return
        self.active_tab.forward_stack.append(self.active_tab.current_path)
        prev = self.active_tab.back_stack.pop()
        self.navigate_to(prev, record_history=False, clear_search=True)

    def go_forward(self) -> None:
        if not self.active_tab or not self.active_tab.forward_stack:
            return
        self.active_tab.back_stack.append(self.active_tab.current_path)
        nxt = self.active_tab.forward_stack.pop()
        self.navigate_to(nxt, record_history=False, clear_search=True)

    def go_up(self) -> None:
        if not self.active_tab or not self.active_tab.current_path:
            return
        trimmed = self.active_tab.current_path.rstrip("\\")
        if len(trimmed) <= 2 and trimmed.endswith(":"):
            self.navigate_to(None, clear_search=True)
        else:
            parent = os.path.dirname(trimmed)
            if len(parent) == 2 and parent.endswith(":"):
                parent += "\\"
            self.navigate_to(parent if parent and parent != trimmed else None, clear_search=True)

    def refresh_all(self) -> None:
        self._build_sidebar()
        self._check_everything_async()
        self.refresh_view()

    def _begin_edit_path(self) -> None:
        self.breadcrumb_inner.pack_forget()
        self.path_var.set(self.active_tab.current_path or "" if self.active_tab else "")
        self.path_entry.pack(fill="both", expand=True, padx=6)
        self.path_entry.focus_set()
        self.path_entry.select_range(0, "end")

    def _commit_edit_path(self, _e=None) -> None:
        raw = os.path.expandvars(self.path_var.get().strip())
        self._end_edit_path()
        low = raw.lower()
        home = os.path.expanduser("~")
        shell_map = {
            "shell:desktop": os.path.join(home, "Desktop"),
            "shell:downloads": os.path.join(home, "Downloads"),
            "shell:documents": os.path.join(home, "Documents"),
            "shell:personal": os.path.join(home, "Documents"),
            "shell:pictures": os.path.join(home, "Pictures"),
            "shell:music": os.path.join(home, "Music"),
            "shell:videos": os.path.join(home, "Videos"),
            "shell:appdata": os.environ.get("APPDATA", ""),
            "shell:localappdata": os.environ.get("LOCALAPPDATA", ""),
            "shell:startup": os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup"),
            "shell:profile": home,
        }
        if low == "shell:recyclebinfolder":
            su.open_recycle_bin()
            return
        if low in shell_map and shell_map[low]:
            raw = shell_map[low]

        if not raw or low == "this pc":
            self.navigate_to(None, clear_search=True)
        elif os.path.isdir(raw):
            self.navigate_to(raw, clear_search=True)
        elif os.path.isfile(raw):
            try:
                su.open_item(raw)
            except Exception as exc:
                self.status_count_lbl.configure(text=f"Open failed: {exc}")
        else:
            self.status_count_lbl.configure(text=f"Path not found: {raw}")

    def _autocomplete_path(self, _e=None) -> str:
        raw = os.path.expandvars(self.path_var.get().strip())
        if not raw:
            return "break"
        parent = os.path.dirname(raw)
        prefix = os.path.basename(raw).lower()
        if os.path.isdir(raw) and raw.endswith("\\"):
            parent = raw
            prefix = ""
        if parent and os.path.isdir(parent):
            try:
                matches = sorted(
                    e.path for e in os.scandir(parent)
                    if e.is_dir(follow_symlinks=False) and e.name.lower().startswith(prefix)
                )
                if matches:
                    self.path_var.set(matches[0])
                    self.path_entry.icursor("end")
            except Exception:
                pass
        return "break"

    def _end_edit_path(self) -> None:
        self.path_entry.pack_forget()
        self.breadcrumb_inner.pack(fill="both", expand=True, padx=4)

    # ---------------- Search & Filters ----------------

    def _sync_search_ui(self) -> None:
        if not self.active_tab:
            return
        has_txt = bool(self.search_var.get())
        if has_txt and not self._clear_btn_shown:
            self.search_placeholder.place_forget()
            self.btn_clear_search.pack(side="left", padx=1, before=self.btn_case)
            self._clear_btn_shown = True
        elif not has_txt and self._clear_btn_shown:
            self.search_placeholder.place(x=2, rely=0.5, anchor="w")
            self.btn_clear_search.pack_forget()
            self._clear_btn_shown = False
        elif not has_txt:
            self.search_placeholder.place(x=2, rely=0.5, anchor="w")

        p = self.pal
        self.btn_scope.configure(
            text="Folder" if self.active_tab.scope_folder else "Global",
            bg=p["bg_selected"] if self.active_tab.scope_folder else p["bg_control"],
            fg=p["accent_bright"] if self.active_tab.scope_folder else p["text_secondary"],
            activebackground=p["bg_hover"],
            activeforeground=p["text_primary"],
        )

        def style_flag(btn: tk.Button, active: bool) -> None:
            btn.configure(
                bg=p["bg_selected"] if active else p["bg_control"],
                fg=p["accent_bright"] if active else p["text_secondary"],
                activebackground=p["bg_hover"],
                activeforeground=p["text_primary"],
            )

        style_flag(self.btn_case, self.active_tab.match_case)
        style_flag(self.btn_word, self.active_tab.whole_word)
        style_flag(self.btn_path_flag, self.active_tab.match_path)
        style_flag(self.btn_regex, self.active_tab.regex)

        for fname, btn in self._filter_buttons.items():
            active = fname == self.active_tab.filter_name
            btn.configure(
                bg=p["bg_selected"] if active else p["bg_elevated"],
                fg=p["text_selected"] if active else p["text_secondary"],
                activebackground=p["bg_hover"],
                activeforeground=p["text_primary"],
            )

        if hasattr(self, "_exclude_btn") and self._exclude_btn.winfo_exists():
            excl_exts = self._excluded_ext_list()
            excl_active = self.settings.exclude_extensions_enabled and bool(excl_exts)
            lbl = f"Exclude ({len(excl_exts)})" if excl_exts else "Exclude"
            self._exclude_btn.configure(
                text=lbl,
                bg=p["bg_selected"] if excl_active else p["bg_control"],
                fg=p["accent_bright"] if excl_active else p["text_secondary"],
                activebackground=p["bg_hover"],
                activeforeground="#FFFFFF",
            )

    def _on_search_changed(self, *_args) -> None:
        if self._suppress_search_event or not self.active_tab:
            return
        self.active_tab.search_text = self.search_var.get()
        self._sync_search_ui()
        self._update_active_tab_title()
        if self._debounce_id:
            self.root.after_cancel(self._debounce_id)
        self._debounce_id = self.root.after(self.settings.search_debounce_ms, self.refresh_view)

    def _clear_search(self, focus_list: bool = False) -> None:
        if not self.active_tab:
            return
        self.search_var.set("")
        if focus_list:
            self.file_list.body_canvas.focus_set()

    def _toggle_scope(self) -> None:
        if not self.active_tab:
            return
        self.active_tab.scope_folder = not self.active_tab.scope_folder
        self._sync_search_ui()
        self.refresh_view()

    def _toggle_flag(self, attr: str) -> None:
        if not self.active_tab:
            return
        setattr(self.active_tab, attr, not getattr(self.active_tab, attr))
        self._sync_search_ui()
        self.refresh_view()

    def _all_filters(self) -> List[Tuple[str, str, bool]]:
        out: List[Tuple[str, str, bool]] = [(n, x, False) for n, x in FILTER_PRESETS]
        for cf in self.settings.custom_filters:
            n = str(cf.get("name", "")).strip()
            x = str(cf.get("expr", "")).strip()
            if n and x:
                out.append((n, x, True))
        return out

    def _rebuild_filter_pills(self) -> None:
        if not hasattr(self, "pills_frame") or not self.pills_frame.winfo_exists():
            return
        p = self.pal
        for w in self.pills_frame.winfo_children():
            w.destroy()
        self._filter_buttons.clear()
        self.pills_frame.configure(bg=p["bg_main"])

        for idx, (fname, fexpr, is_custom) in enumerate(self._all_filters()):
            b = tk.Button(
                self.pills_frame,
                text=fname,
                command=lambda n=fname, x=fexpr: self._select_filter(n, x),
                bg=p["bg_elevated"],
                fg=p["text_secondary"],
                activebackground=p["bg_hover"],
                activeforeground="#FFFFFF",
                relief="flat",
                bd=0,
                padx=9,
                pady=2,
                font=("Segoe UI", 9),
                cursor="hand2",
            )
            b.pack(side="left", padx=2, pady=5)
            if is_custom:
                custom_idx = idx - len(FILTER_PRESETS)
                b.bind("<Button-3>", lambda e, ci=custom_idx: self._show_custom_filter_menu(e, ci))
            self._filter_buttons[fname] = b

        add_btn = tk.Button(
            self.pills_frame,
            text="+ Filter",
            command=lambda: self._open_filter_dialog(),
            bg=p["bg_control"],
            fg=p["accent_bright"],
            activebackground=p["bg_hover"],
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            font=("Segoe UI Semibold", 9),
            cursor="hand2",
        )
        add_btn.pack(side="left", padx=(6, 2), pady=5)
        self._add_filter_btn = add_btn

        excl_btn = tk.Button(
            self.pills_frame,
            text="Exclude",
            command=self._toggle_excluded_extensions,
            bg=p["bg_control"],
            fg=p["text_secondary"],
            activebackground=p["bg_hover"],
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        excl_btn.pack(side="left", padx=2, pady=5)
        excl_btn.bind("<Button-3>", lambda _e: self.open_settings())
        self._exclude_btn = excl_btn

        self._sync_search_ui()

    def _show_custom_filter_menu(self, event, custom_idx: int) -> None:
        menu = tk.Menu(self.root, tearoff=0, bg=self.pal["bg_elevated"], fg=self.pal["text_primary"],
                       activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", bd=0)
        menu.add_command(label="Edit Filter", command=lambda: self._open_filter_dialog(custom_idx))
        menu.add_command(label="Delete Filter", command=lambda: self._delete_custom_filter(custom_idx))
        menu.tk_popup(event.x_root, event.y_root)

    def _delete_custom_filter(self, custom_idx: int) -> None:
        if 0 <= custom_idx < len(self.settings.custom_filters):
            removed = self.settings.custom_filters.pop(custom_idx)
            cfg.save_settings(self.settings)
            if self.active_tab and self.active_tab.filter_name == removed.get("name"):
                self.active_tab.filter_name = "All"
                self.active_tab.filter_expr = ""
            self._rebuild_filter_pills()
            self.refresh_view()

    def _open_filter_dialog(self, existing_idx: Optional[int] = None) -> None:
        p = self.pal
        editing = existing_idx is not None and 0 <= existing_idx < len(self.settings.custom_filters)
        cur = self.settings.custom_filters[existing_idx] if editing else {"name": "", "expr": ""}

        dlg = tk.Toplevel(self.root)
        dlg.title("Edit Filter" if editing else "New Everything Filter")
        dlg.configure(bg=p["bg_main"])
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        w, h = 460, 290
        rx = self.root.winfo_rootx() + max(40, (self.root.winfo_width() - w) // 2)
        ry = self.root.winfo_rooty() + max(40, (self.root.winfo_height() - h) // 2)
        dlg.geometry(f"{w}x{h}+{rx}+{ry}")

        tk.Label(dlg, text="Filter Name", bg=p["bg_main"], fg=p["text_secondary"], font=("Segoe UI", 9)).pack(anchor="w", padx=16, pady=(14, 2))
        name_var = tk.StringVar(value=cur.get("name", ""))
        name_ent = tk.Entry(dlg, textvariable=name_var, bg=p["bg_elevated"], fg=p["text_primary"], insertbackground=p["text_primary"],
                            relief="flat", highlightbackground=p["border_hairline"], highlightthickness=1, font=("Segoe UI", 10))
        name_ent.pack(fill="x", padx=16, ipady=5)

        tk.Label(dlg, text="Everything Filter Expression", bg=p["bg_main"], fg=p["text_secondary"], font=("Segoe UI", 9)).pack(anchor="w", padx=16, pady=(12, 2))
        expr_var = tk.StringVar(value=cur.get("expr", ""))
        expr_ent = tk.Entry(dlg, textvariable=expr_var, bg=p["bg_elevated"], fg=p["text_primary"], insertbackground=p["text_primary"],
                            relief="flat", highlightbackground=p["border_hairline"], highlightthickness=1, font=("Consolas", 10))
        expr_ent.pack(fill="x", padx=16, ipady=5)

        chips = tk.Frame(dlg, bg=p["bg_main"])
        chips.pack(fill="x", padx=16, pady=(8, 4))
        for chip_lbl, snippet in [
            ("ext:", "ext:mp4;mkv"),
            ("folder:", "folder:"),
            ("file:", "file:"),
            (">100MB", "size:>100mb"),
            ("Today", "dm:today"),
            ("This Week", "dm:thisweek"),
            ("Exclude !", "!node_modules"),
            ("!ext:", "!ext:jpg;nfo"),
        ]:
            def insert_chip(s=snippet):
                val = expr_var.get().strip()
                expr_var.set(f"{val} {s}".strip() if val else s)
                expr_ent.focus_set()
                expr_ent.icursor("end")
            tk.Button(chips, text=chip_lbl, command=insert_chip, bg=p["bg_control"], fg=p["text_secondary"],
                      activebackground=p["bg_hover"], activeforeground="#FFFFFF", relief="flat", bd=0,
                      padx=6, pady=2, font=("Segoe UI", 8), cursor="hand2").pack(side="left", padx=(0, 4))

        test_lbl = tk.Label(dlg, text="Tip: Combine modifiers like 'ext:log size:>1mb' (Right-click custom pills to edit/delete)",
                            bg=p["bg_main"], fg=p["text_muted"], font=("Segoe UI", 8), anchor="w")
        test_lbl.pack(fill="x", padx=16, pady=(6, 8))

        def run_test():
            q = expr_var.get().strip()
            if not q:
                test_lbl.configure(text="Enter an expression to test.", fg=p["text_muted"])
                return
            res = ev.search(ev.SearchOptions(query=q, limit=1))
            if res.connected and res.error is None:
                test_lbl.configure(text=f"Everything match count: {res.total_count:,} items", fg=ACCENT_GREEN)
            else:
                test_lbl.configure(text=res.error or "Everything offline (will use local filter)", fg=ACCENT_RED)

        def save_filter():
            fn = name_var.get().strip()
            fx = expr_var.get().strip()
            if not fn or not fx:
                test_lbl.configure(text="Both Filter Name and Expression are required.", fg=ACCENT_RED)
                return
            entry = {"name": fn, "expr": fx}
            if editing:
                self.settings.custom_filters[existing_idx] = entry
            else:
                self.settings.custom_filters = [c for c in self.settings.custom_filters if c.get("name") != fn]
                self.settings.custom_filters.append(entry)
            cfg.save_settings(self.settings)
            self._rebuild_filter_pills()
            self._select_filter(fn, fx)
            dlg.destroy()

        btns = tk.Frame(dlg, bg=p["bg_main"])
        btns.pack(fill="x", padx=16, pady=(6, 14))
        tk.Button(btns, text="Test Query", command=run_test, bg=p["bg_control"], fg=p["text_primary"],
                  relief="flat", padx=10, pady=4, font=("Segoe UI", 9), cursor="hand2").pack(side="left")
        tk.Button(btns, text="Save Filter", command=save_filter, bg=p["accent"], fg="#FFFFFF",
                  relief="flat", padx=12, pady=4, font=("Segoe UI Semibold", 9), cursor="hand2").pack(side="right")
        tk.Button(btns, text="Cancel", command=dlg.destroy, bg=p["bg_elevated"], fg=p["text_secondary"],
                  relief="flat", padx=10, pady=4, font=("Segoe UI", 9), cursor="hand2").pack(side="right", padx=(0, 8))

        name_ent.focus_set()

    def _select_filter(self, name: str, expr: str) -> None:
        if not self.active_tab:
            return
        self.active_tab.filter_name = name
        self.active_tab.filter_expr = expr
        self._sync_search_ui()
        self.refresh_view()

    def _sort_by(self, field: int) -> None:
        if not self.active_tab or field not in ev.VALID_SORT_FIELDS:
            return
        if self.active_tab.sort_field == field:
            self.active_tab.sort_desc = not self.active_tab.sort_desc
        else:
            self.active_tab.sort_field = field
            self.active_tab.sort_desc = field in (ev.SORT_SIZE, ev.SORT_DATE_MODIFIED)
        self.refresh_view()

    def _toggle_syntax_popup(self) -> None:
        if self._syntax_win and self._syntax_win.winfo_exists():
            self._syntax_win.destroy()
            self._syntax_win = None
            return
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.configure(bg="#060606", highlightbackground="#2A2A2A", highlightthickness=1)
        x = self.btn_help.winfo_rootx() - 300
        y = self.btn_help.winfo_rooty() + self.btn_help.winfo_height() + 6
        win.geometry(f"+{x}+{y}")
        tk.Label(win, text="Everything Search Syntax", bg="#060606", fg=ACCENT_BLUE, font=("Segoe UI Semibold", 10), anchor="w").pack(fill="x", padx=12, pady=(10, 4))
        help_txt = (
            "ext:py;ts;json     Match multiple extensions\n"
            "size:>50mb         Files larger than 50 MB\n"
            "dm:today           Modified today (lastweek, 2026)\n"
            "parent:Projects    Direct children of folder\n"
            "child:package.json Folders containing file\n"
            "!node_modules      Exclude matches\n"
            "foo | bar          OR operator\n"
            "\"exact phrase\"     Exact phrase match\n"
            "regex:^app.*\\.py$  Inline regular expression"
        )
        tk.Label(win, text=help_txt, bg="#060606", fg="#D4D4D4", font=("Consolas", 9), justify="left", anchor="w").pack(padx=12, pady=(0, 10))
        win.bind("<FocusOut>", lambda e: win.destroy())
        win.focus_set()
        self._syntax_win = win

    # ---------------- Data Loading & Virtualized Paging ----------------

    @staticmethod
    def _parse_size_token(token: str) -> Optional[Tuple[str, int]]:
        m = re.match(r"^size:\s*(>=|<=|>|<|=)?\s*(\d+(?:\.\d+)?)\s*(b|kb|mb|gb|tb)?$", token.lower())
        if not m:
            return None
        op = m.group(1) or ">="
        num = float(m.group(2))
        unit = m.group(3) or "b"
        mult = {"b": 1, "kb": 1024, "mb": 1024 ** 2, "gb": 1024 ** 3, "tb": 1024 ** 4}[unit]
        return op, int(num * mult)

    @classmethod
    def _matches_filter_local(cls, item: ev.FileItem, filter_expr: str) -> bool:
        if not filter_expr or not filter_expr.strip():
            return True
        now = datetime.datetime.now()
        for raw_tok in filter_expr.strip().split():
            neg = raw_tok.startswith("!") and len(raw_tok) > 1
            tok = raw_tok[1:] if neg else raw_tok
            low = tok.lower()
            matched = True
            if low == "folder:":
                matched = item.is_folder
            elif low == "file:":
                matched = not item.is_folder
            elif low.startswith("ext:"):
                exts = {"." + e.lstrip(".").lower() for e in low[4:].split(";") if e.strip()}
                matched = (not item.is_folder) and (item.extension.lower() in exts)
            elif low.startswith("size:"):
                parsed = cls._parse_size_token(low)
                if parsed is not None:
                    op, target_b = parsed
                    if item.is_folder or item.size_bytes < 0:
                        matched = False
                    elif op == ">":
                        matched = item.size_bytes > target_b
                    elif op == ">=":
                        matched = item.size_bytes >= target_b
                    elif op == "<":
                        matched = item.size_bytes < target_b
                    elif op == "<=":
                        matched = item.size_bytes <= target_b
                    else:
                        matched = item.size_bytes == target_b
            elif low == "dm:today":
                matched = bool(item.date_modified and item.date_modified.date() == now.date())
            elif low == "dm:thisweek":
                matched = bool(item.date_modified and (now.date() - item.date_modified.date()).days <= 7)
            else:
                matched = low in item.name.lower() or low in item.full_path.lower()
            if neg:
                matched = not matched
            if not matched:
                return False
        return True

    def _excluded_ext_list(self) -> List[str]:
        return cfg.parse_excluded_extensions(self.settings.excluded_extensions)

    def _excluded_ext_set(self) -> set[str]:
        if not self.settings.exclude_extensions_enabled:
            return set()
        return {f".{e}" for e in self._excluded_ext_list()}

    def _excluded_ext_everything_clause(self) -> str:
        if not self.settings.exclude_extensions_enabled:
            return ""
        exts = self._excluded_ext_list()
        return f"!ext:{';'.join(exts)}" if exts else ""

    def _toggle_excluded_extensions(self) -> None:
        if not self._excluded_ext_list():
            self.open_settings()
            return
        self.settings.exclude_extensions_enabled = not self.settings.exclude_extensions_enabled
        cfg.save_settings(self.settings)
        self._sync_search_ui()
        self.refresh_view()

    def _build_effective_query(self, tab: ExplorerTab) -> Tuple[str, bool]:
        parts = []
        has_path = bool((tab.scope_folder or not tab.search_text.strip()) and tab.current_path)
        if has_path:
            p = tab.current_path.rstrip("\\") + "\\"
            parts.append(f'"{p}"')
        if tab.filter_expr:
            parts.append(tab.filter_expr)
        excl_clause = self._excluded_ext_everything_clause()
        if excl_clause:
            parts.append(excl_clause)
        s_txt = tab.search_text.strip()
        use_global_regex = tab.regex
        has_prefix = has_path or bool(tab.filter_expr) or bool(excl_clause)
        if s_txt:
            if tab.regex and has_prefix:
                parts.append(f"regex:{s_txt}")
                use_global_regex = False
            else:
                parts.append(s_txt)
        elif tab.regex and has_prefix:
            use_global_regex = False
        return " ".join(parts), use_global_regex

    def refresh_view(self) -> None:
        if not self.active_tab:
            return
        tab = self.active_tab
        self._search_seq += 1
        seq = self._search_seq

        has_search = bool(tab.search_text.strip())
        has_filter = bool(tab.filter_expr)

        if has_search or (has_filter and self.everything_connected):
            query, use_regex = self._build_effective_query(tab)
            self.status_count_lbl.configure(text="Searching Everything...")
            opts = ev.SearchOptions(
                query=query,
                match_case=tab.match_case,
                whole_word=tab.whole_word,
                match_path=tab.match_path,
                regex=use_regex,
                sort_field=tab.sort_field,
                sort_descending=tab.sort_desc,
                folders_first=self.settings.folders_first,
                offset=0,
                limit=VirtualFileList.PAGE_SIZE,
            )
            self._active_query_opts = opts
            threading.Thread(target=self._run_everything_worker, args=(seq, tab, opts), daemon=True).start()
        else:
            self._active_query_opts = None
            threading.Thread(target=self._run_local_worker, args=(seq, tab), daemon=True).start()

    def _start_ipc_server(self) -> None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", IPC_PORT))
            sock.listen(8)
        except OSError:
            return
        self._ipc_sock = sock
        self._ipc_token = secrets.token_hex(32)
        try:
            tok_path = _ipc_token_path()
            os.makedirs(os.path.dirname(tok_path), exist_ok=True)
            with open(tok_path, "w", encoding="utf-8") as fh:
                fh.write(self._ipc_token)
        except OSError:
            pass

        def _accept_loop() -> None:
            while True:
                try:
                    conn, _ = sock.accept()
                except OSError:
                    break
                try:
                    conn.settimeout(0.5)
                    chunks: List[bytes] = []
                    total = 0
                    while total < 4096:
                        data = conn.recv(1024)
                        if not data:
                            break
                        chunks.append(data)
                        total += len(data)
                        if b"\n" in data:
                            break
                    raw = b"".join(chunks).split(b"\n", 1)[0].decode("utf-8", errors="replace").strip("\r\n")
                    if "\t" not in raw:
                        continue
                    recv_tok, recv_path = raw.split("\t", 1)
                    if not hmac.compare_digest(recv_tok, self._ipc_token):
                        continue
                    self._ui_q.put(lambda p=recv_path: self._handle_ipc_open(p))
                except Exception:
                    pass
                finally:
                    try:
                        conn.close()
                    except OSError:
                        pass

        threading.Thread(target=_accept_loop, daemon=True).start()

    def _handle_ipc_open(self, target_path: str) -> None:
        if not self.root.winfo_exists():
            return
        try:
            if self.root.state() == "iconic":
                self.root.deiconify()
            self.root.lift()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            if ctypes.windll.user32.IsIconic(hwnd):
                ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        try:
            self.root.focus_force()
        except Exception:
            pass

        if not target_path:
            return
        # Reject UNC network paths over IPC to prevent forced SMB/NTLM authentication
        if target_path.startswith("\\\\") or target_path.startswith("//"):
            return
        resolved = os.path.abspath(target_path)
        if os.path.isfile(resolved):
            resolved = os.path.dirname(resolved)
        if not os.path.isdir(resolved):
            return
        norm_target = os.path.normcase(resolved)
        for tab in self.tabs:
            if tab.current_path and os.path.normcase(os.path.abspath(tab.current_path)) == norm_target:
                self.switch_tab(tab)
                return
        self.create_tab(resolved, switch=True)

    def _poll_ui_queue(self) -> None:
        if not self.root.winfo_exists():
            return
        for _ in range(32):
            try:
                fn = self._ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass
        self.root.after(15, self._poll_ui_queue)

    def _run_everything_worker(self, seq: int, tab: ExplorerTab, opts: ev.SearchOptions) -> None:
        try:
            res = ev.search(opts, cancel_check=lambda: seq != self._search_seq)
            if seq != self._search_seq:
                return
            if not res.connected:
                items = self._local_fallback_search(tab, seq)
                if seq != self._search_seq:
                    return
                f_cnt = sum(1 for i in items if i.is_folder)
                self._ui_q.put(lambda: self._apply_local_results(seq, tab, items, f_cnt, len(items) - f_cnt, -1, False))
                return
            self._ui_q.put(lambda: self._apply_everything_results(seq, tab, res))
        except Exception:
            pass

    def _fetch_everything_page(self, offset: int, limit: int, callback: Callable[[List[ev.FileItem]], None]) -> None:
        opts = self._active_query_opts
        seq = self._search_seq
        if opts is None:
            return

        def worker():
            try:
                page_opts = ev.SearchOptions(
                    query=opts.query,
                    match_case=opts.match_case,
                    whole_word=opts.whole_word,
                    match_path=opts.match_path,
                    regex=opts.regex,
                    sort_field=opts.sort_field,
                    sort_descending=opts.sort_descending,
                    folders_first=opts.folders_first,
                    offset=offset,
                    limit=limit,
                )
                res = ev.search(page_opts, cancel_check=lambda: seq != self._search_seq)
                if seq == self._search_seq and res.connected:
                    callback(res.items)
            except Exception:
                callback([])

        threading.Thread(target=worker, daemon=True).start()

    def _local_fallback_search(self, tab: ExplorerTab, seq: int) -> List[ev.FileItem]:
        root_dir = tab.current_path or os.path.expanduser("~")
        needle = tab.search_text.strip()
        needle_cmp = needle if tab.match_case else needle.lower()
        excluded_exts = self._excluded_ext_set()
        out: List[ev.FileItem] = []
        for dirpath, dirnames, filenames in os.walk(root_dir):
            if seq != self._search_seq:
                return out
            for d in dirnames:
                cmp_d = d if tab.match_case else d.lower()
                if not needle_cmp or needle_cmp in cmp_d:
                    full = os.path.join(dirpath, d)
                    item = ev.FileItem(d, dirpath, full, "", True)
                    if self._matches_filter_local(item, tab.filter_expr):
                        out.append(item)
                        if len(out) >= 1000:
                            return out
            for f in filenames:
                ext = os.path.splitext(f)[1]
                if excluded_exts and ext.lower() in excluded_exts:
                    continue
                cmp_f = f if tab.match_case else f.lower()
                if not needle_cmp or needle_cmp in cmp_f:
                    full = os.path.join(dirpath, f)
                    try:
                        st = os.stat(full)
                        sz = st.st_size
                        dt = datetime.datetime.fromtimestamp(st.st_mtime)
                    except Exception:
                        sz, dt = -1, None
                    item = ev.FileItem(f, dirpath, full, ext, False, size_bytes=sz, date_modified=dt)
                    if self._matches_filter_local(item, tab.filter_expr):
                        out.append(item)
                        if len(out) >= 1000:
                            return out
        return out

    def _run_local_worker(self, seq: int, tab: ExplorerTab) -> None:
        items: List[ev.FileItem] = []
        folders = 0
        files = 0
        total_size = 0

        if not tab.current_path:
            home = os.path.expanduser("~")
            for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
                p = os.path.join(home, name)
                if os.path.isdir(p):
                    items.append(ev.FileItem(name, "User Folders", p, "", True))
                    folders += 1
            for drv in get_ready_drives():
                try:
                    total = shutil.disk_usage(drv).total
                except Exception:
                    total = -1
                name = f"{get_volume_label(drv)} ({drv.rstrip(chr(92))})"
                items.append(ev.FileItem(name, "Devices and drives", drv, "", True, is_root=True, size_bytes=total))
                folders += 1
        else:
            try:
                show_hidden = self.settings.show_hidden
                excluded_exts = self._excluded_ext_set()
                with os.scandir(tab.current_path) as it:
                    for entry in it:
                        if seq != self._search_seq:
                            return
                        is_dir = entry.is_dir(follow_symlinks=False)
                        try:
                            st = entry.stat(follow_symlinks=False)
                            dt = datetime.datetime.fromtimestamp(st.st_mtime)
                            attrs = getattr(st, "st_file_attributes", 0)
                            sz = -1 if is_dir else st.st_size
                        except Exception:
                            dt, attrs, sz = None, 0, -1

                        if not show_hidden and ((attrs & 0x02) or (attrs & 0x04) or entry.name.startswith(".")):
                            continue

                        ext = "" if is_dir else os.path.splitext(entry.name)[1]
                        if not is_dir and excluded_exts and ext.lower() in excluded_exts:
                            continue

                        item = ev.FileItem(
                            name=entry.name,
                            parent_path=tab.current_path,
                            full_path=entry.path,
                            extension=ext,
                            is_folder=is_dir,
                            size_bytes=sz,
                            date_modified=dt,
                            attributes=attrs,
                        )
                        if not self._matches_filter_local(item, tab.filter_expr):
                            continue

                        if is_dir:
                            folders += 1
                        else:
                            files += 1
                            if sz > 0:
                                total_size += sz

                        items.append(item)
            except PermissionError as exc:
                err_msg = str(exc)
                target_p = tab.current_path
                self._ui_q.put(lambda: self._handle_access_denied(seq, target_p, err_msg))
                return
            except Exception as exc:
                err_msg = str(exc)
                self._ui_q.put(lambda: self._show_error_empty(seq, err_msg))
                return

            items = self._sort_local(items, tab.sort_field, tab.sort_desc, self.settings.folders_first)

        self._ui_q.put(lambda: self._apply_local_results(seq, tab, items, folders, files, total_size, is_local=True))

    @staticmethod
    def _sort_local(items: List[ev.FileItem], field: int, desc: bool, folders_first: bool = True) -> List[ev.FileItem]:
        def key_fn(x: ev.FileItem):
            if field == ev.SORT_SIZE:
                return x.size_bytes
            if field == ev.SORT_DATE_MODIFIED:
                return x.date_modified.timestamp() if x.date_modified else 0.0
            if field == ev.SORT_EXTENSION:
                return x.extension.lower()
            if field == ev.SORT_PATH:
                return x.parent_path.lower()
            return x.name.lower()

        if folders_first:
            folders = [x for x in items if x.is_folder]
            files = [x for x in items if not x.is_folder]
            folders.sort(key=key_fn, reverse=desc)
            files.sort(key=key_fn, reverse=desc)
            return folders + files
        items.sort(key=key_fn, reverse=desc)
        return items

    def _handle_access_denied(self, seq: int, path: str, err: str) -> None:
        self._show_error_empty(seq, err)
        if not su.is_admin() and self._confirm_dark(
            "Administrator Access Required",
            f"Access denied to:\n{path}\n\nReopen BlackExplorer as Administrator?",
        ):
            if su.relaunch_as_admin(os.path.abspath(__file__), path):
                self.root.destroy()

    def _show_error_empty(self, seq: int, err: str) -> None:
        if seq != self._search_seq or not self.root.winfo_exists():
            return
        self.file_list.set_local_data([], self.active_tab.sort_field, self.active_tab.sort_desc, f"Unable to open folder\n{err}")
        self.status_count_lbl.configure(text="0 objects")

    def _apply_local_results(
        self,
        seq: int,
        tab: ExplorerTab,
        items: List[ev.FileItem],
        folder_count: int,
        file_count: int,
        total_size_bytes: int,
        is_local: bool = True,
    ) -> None:
        if seq != self._search_seq or tab is not self.active_tab or not self.root.winfo_exists():
            return
        empty_msg = "This folder is empty" if is_local else "No matches found (Everything offline)"
        self.file_list.set_local_data(items, tab.sort_field, tab.sort_desc, empty_msg)
        txt = f"{folder_count + file_count:,} objects ({folder_count:,} folders, {file_count:,} files)"
        if total_size_bytes > 0:
            txt += f"  •  {ev.format_bytes(total_size_bytes)}"
        self.status_count_lbl.configure(text=txt)
        self.status_sel_lbl.configure(text="")
        self._update_preview(None)
        if is_local and self.calc_folder_sizes and tab.current_path:
            self._compute_folder_sizes_async(seq, items)

    def _compute_folder_sizes_async(self, seq: int, items: List[ev.FileItem]) -> None:
        folders = [it for it in items if it.is_folder and not it.is_root]
        if not folders:
            return

        def worker():
            for f_item in folders:
                if seq != self._search_seq:
                    return
                total = 0
                try:
                    for _dp, _dns, fns in os.walk(f_item.full_path):
                        if seq != self._search_seq:
                            return
                        for fn in fns:
                            try:
                                total += os.path.getsize(os.path.join(_dp, fn))
                            except Exception:
                                pass
                except Exception:
                    continue
                f_item.size_bytes = total
                self._ui_q.put(lambda: self.file_list._schedule_redraw() if seq == self._search_seq else None)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_everything_results(self, seq: int, tab: ExplorerTab, res: ev.SearchResult) -> None:
        if seq != self._search_seq or tab is not self.active_tab or not self.root.winfo_exists():
            return
        self.everything_connected = True
        self.ev_dot.configure(fg=ACCENT_GREEN)
        self.ev_status_lbl.configure(text="Everything Connected", fg=TEXT_SECONDARY)

        self.file_list.set_virtual_data(
            res.total_count,
            res.items,
            tab.sort_field,
            tab.sort_desc,
            "No Everything matches found",
        )

        txt = f"{res.total_count:,} objects ({res.folder_count:,} folders, {res.file_count:,} files)"
        if res.total_size_bytes > 0:
            txt += f"  •  {ev.format_bytes(res.total_size_bytes)}"
        self.status_count_lbl.configure(text=txt)
        self.status_sel_lbl.configure(text="")
        self._update_preview(None)

    def _compute_folder_sizes_async(self, seq: int, items: List[ev.FileItem]) -> None:
        folders = [it for it in items if it.is_folder and not it.is_root]
        if not folders:
            return

        def worker():
            for f_item in folders:
                if seq != self._search_seq:
                    return
                total = 0
                try:
                    for _dp, _dns, fns in os.walk(f_item.full_path):
                        if seq != self._search_seq:
                            return
                        for fn in fns:
                            try:
                                total += os.path.getsize(os.path.join(_dp, fn))
                            except Exception:
                                pass
                except Exception:
                    continue
                f_item.size_bytes = total
                self._ui_q.put(lambda: self.file_list._schedule_redraw() if seq == self._search_seq else None)

        threading.Thread(target=worker, daemon=True).start()

    def _check_everything_async(self) -> None:
        def worker():
            ok, _ = ev.is_available()
            self._ui_q.put(lambda: self._set_ev_status(ok))
        threading.Thread(target=worker, daemon=True).start()

    def _set_ev_status(self, ok: bool) -> None:
        if not self.root.winfo_exists():
            return
        self.everything_connected = ok
        if ok:
            self.ev_dot.configure(fg=ACCENT_GREEN)
            self.ev_status_lbl.configure(text="Everything Connected", fg=TEXT_SECONDARY)
        else:
            self.ev_dot.configure(fg=ACCENT_RED)
            self.ev_status_lbl.configure(text="Everything Offline (Click to Start)", fg=ACCENT_RED)

    def _on_everything_status_click(self) -> None:
        if self.everything_connected:
            self.open_in_everything_gui()
        else:
            su.start_everything_background()
            self.root.after(1200, self._check_everything_async)

    # ---------------- Selection, Preview & Context Menu ----------------

    def _on_selection_changed(self, sel: List[ev.FileItem]) -> None:
        self._update_cmd_bar_state(sel)
        if not sel:
            self.status_sel_lbl.configure(text="")
            self._update_preview(None)
            return
        total = sum(x.size_bytes for x in sel if not x.is_folder and x.size_bytes > 0)
        if len(sel) == 1:
            self.status_sel_lbl.configure(text="1 selected" + (f" ({ev.format_bytes(total)})" if total > 0 else ""))
        else:
            self.status_sel_lbl.configure(text=f"{len(sel)} selected ({ev.format_bytes(total)})")
        self._update_preview(sel[0])

    def _update_cmd_bar_state(self, sel: Optional[List[ev.FileItem]] = None) -> None:
        if sel is None:
            sel = self.file_list.get_selected_items()
        has_sel = any(not x.is_root for x in sel)
        fg_sel = self.pal["text_primary"] if has_sel else self.pal["text_muted"]
        for b in self._cmd_sel_buttons:
            b.configure(fg=fg_sel)
        can_paste = bool(self.active_tab and self.active_tab.current_path and su.has_clipboard_files())
        self.btn_cmd_paste.configure(fg=self.pal["text_primary"] if can_paste else self.pal["text_muted"])

    def _update_preview(self, item: Optional[ev.FileItem]) -> None:
        self._folder_stat_seq += 1
        if not self.preview_visible:
            return
        self.prev_img_lbl.pack_forget()
        self.prev_text_box.pack_forget()
        self.preview_photo = None

        if item is None:
            self.prev_title.configure(text="No Selection")
            self.prev_meta.configure(text="Select a file or folder to inspect details and preview contents.")
            self.prev_actions.pack_forget()
            return

        self.prev_title.configure(text=item.name)
        lines = [item.full_path, f"Type: {item.display_type}"]
        if item.is_root:
            dt_lbl = su.get_drive_type_label(item.full_path)
            fs_lbl = su.get_drive_fs(item.full_path)
            lines.append(f"Drive: {dt_lbl}" + (f" ({fs_lbl})" if fs_lbl else ""))
            try:
                u = shutil.disk_usage(item.full_path)
                lines.append(f"Free: {ev.format_bytes(u.free)} of {ev.format_bytes(u.total)}")
            except Exception:
                pass
        elif not item.is_folder and item.size_bytes >= 0:
            lines.append(f"Size: {ev.format_bytes(item.size_bytes)} ({item.size_bytes:,} bytes)")
        if item.date_modified:
            lines.append(f"Modified: {item.date_modified.strftime('%Y-%m-%d %H:%M:%S')}")
        if item.display_attributes:
            lines.append(f"Attributes: {item.display_attributes}")
        self.prev_meta.configure(text="\n".join(lines))
        self.prev_actions.pack(fill="x", pady=(0, 10))

        if item.is_folder and not item.is_root and os.path.isdir(item.full_path):
            seq = self._folder_stat_seq
            base_lines = list(lines)

            def calc_folder():
                cnt_f, cnt_d, sz = 0, 0, 0
                try:
                    for _dp, dns, fns in os.walk(item.full_path):
                        if seq != self._folder_stat_seq:
                            return
                        cnt_d += len(dns)
                        cnt_f += len(fns)
                        for fn in fns:
                            try:
                                sz += os.path.getsize(os.path.join(_dp, fn))
                            except Exception:
                                pass
                            if cnt_f > 25000:
                                break
                        if cnt_f > 25000:
                            break
                except Exception:
                    return
                if seq != self._folder_stat_seq:
                    return
                cap = "+" if cnt_f > 25000 else ""
                summary = f"Contains: {cnt_f:,}{cap} files, {cnt_d:,} folders ({ev.format_bytes(sz)}{cap})"
                self._ui_q.put(lambda: self.prev_meta.configure(text="\n".join(base_lines + [summary])) if seq == self._folder_stat_seq else None)

            threading.Thread(target=calc_folder, daemon=True).start()
            return

        if item.is_folder or item.is_root or not os.path.isfile(item.full_path):
            return

        ext = os.path.splitext(item.full_path)[1].lower()
        if ext in IMAGE_EXTS:
            try:
                if HAS_PIL:
                    with Image.open(item.full_path) as im:
                        im_t = ImageOps.exif_transpose(im) if ImageOps else im
                        w_px, h_px = im_t.size
                        im_copy = im_t.copy()
                    lines.append(f"Dimensions: {w_px} × {h_px} px")
                    self.prev_meta.configure(text="\n".join(lines))
                    im_copy.thumbnail((270, 260), Image.Resampling.LANCZOS)
                    self.preview_photo = ImageTk.PhotoImage(im_copy)
                    self.prev_img_lbl.configure(image=self.preview_photo)
                    self.prev_img_lbl.pack(fill="x", pady=(0, 8))
                elif ext in (".png", ".gif"):
                    photo = tk.PhotoImage(file=item.full_path)
                    step = max(1, photo.width() // 260, photo.height() // 260)
                    if step > 1:
                        photo = photo.subsample(step, step)
                    self.preview_photo = photo
                    self.prev_img_lbl.configure(image=self.preview_photo)
                    self.prev_img_lbl.pack(fill="x", pady=(0, 8))
            except Exception:
                pass
        elif ext in TEXT_EXTS or (0 <= item.size_bytes <= 65536):
            try:
                with open(item.full_path, "rb") as fh:
                    raw = fh.read(32768)
                if b"\x00" not in raw[:512]:
                    txt = raw.decode("utf-8", errors="replace")
                    self.prev_text_box.configure(state="normal")
                    self.prev_text_box.delete("1.0", "end")
                    self.prev_text_box.insert("1.0", txt)
                    self.prev_text_box.configure(state="disabled")
                    self.prev_text_box.pack(fill="both", expand=True)
            except Exception:
                pass

    def _open_selected(self) -> None:
        sel = self.file_list.get_selected_items()
        if sel:
            self._open_item(sel[0])

    def _open_item(self, item: ev.FileItem) -> None:
        if item.is_folder or item.is_root:
            self.navigate_to(item.full_path, clear_search=True)
            return
        try:
            su.open_item(item.full_path)
        except Exception as exc:
            self.status_count_lbl.configure(text=f"Cannot open \"{item.name}\": {exc}")

    def _on_context_menu(self, event, sel: List[ev.FileItem]) -> None:
        if sel and (event.state & 0x0001):  # Shift+Right-Click -> Native Windows Menu
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            su.show_native_context_menu(hwnd, sel[0].full_path)
            return

        menu = tk.Menu(
            self.root,
            tearoff=0,
            bg="#080808",
            fg=TEXT_PRIMARY,
            activebackground=self.pal["bg_selected"],
            activeforeground="#FFFFFF",
            bd=1,
            relief="solid",
            font=("Segoe UI", 10),
        )
        if sel:
            p = sel[0]
            ext = os.path.splitext(p.full_path)[1].lower()
            menu.add_command(label="Open Folder" if p.is_folder else "Open", accelerator="Enter", command=lambda: self._open_item(p))
            if p.is_folder or p.is_root:
                menu.add_command(label="Open in New Tab", command=lambda: self.create_tab(p.full_path, True))
                if self.settings.enable_disk_lens:
                    menu.add_command(label="Analyze Disk Space", command=lambda: self.open_disk_lens(p.full_path))
                if not p.is_root:
                    if p.full_path in self.settings.custom_pins:
                        menu.add_command(label="Unpin from Quick Access", command=lambda: self._unpin_folder(p.full_path))
                    else:
                        menu.add_command(label="Pin to Quick Access", command=lambda: self._pin_folder(p.full_path))
            else:
                menu.add_command(label="Open With...", command=lambda: su.open_with(p.full_path))
                if ext in {".exe", ".bat", ".cmd", ".ps1", ".msi"}:
                    menu.add_command(label="Run as Administrator", command=lambda: su.run_as_admin(p.full_path))
            if len(sel) == 1 and ext == ".zip":
                menu.add_separator()
                menu.add_command(label="Extract All...", command=lambda: self._extract_zip_item(p.full_path, same_dir=False))
                menu.add_command(label="Extract Here", command=lambda: self._extract_zip_item(p.full_path, same_dir=True))
            menu.add_command(label="Open in Windows Terminal", command=self.open_terminal_selected)
            menu.add_separator()
            menu.add_command(label="Cut", accelerator="Ctrl+X", command=lambda: self.copy_selected(True))
            menu.add_command(label="Copy", accelerator="Ctrl+C", command=lambda: self.copy_selected(False))
            if self.split_visible and not p.is_root:
                menu.add_command(label="Copy to Other Pane", command=lambda: self._transfer_to_other_pane(is_copy=True))
                menu.add_command(label="Move to Other Pane", command=lambda: self._transfer_to_other_pane(is_copy=False))
            menu.add_command(label="Duplicate", accelerator="Ctrl+D", command=self.duplicate_selected)
            menu.add_command(label="Copy Full Path", accelerator="Ctrl+Shift+C", command=self.copy_selected_paths)
            if not p.is_root:
                menu.add_command(label="Compress to ZIP...", command=self._compress_selected_to_zip)
                if len(sel) == 1:
                    menu.add_command(label="Create Shortcut", command=lambda: self._create_shortcut_for(p.full_path))
                menu.add_separator()
                if len(sel) == 1:
                    menu.add_command(label="Rename", accelerator="F2", command=self.rename_selected)
                else:
                    menu.add_command(label=f"Batch Rename ({len(sel)} items)...", accelerator="F2", command=self.rename_selected)
                menu.add_command(label="Delete (Recycle Bin)", accelerator="Del", command=lambda: self.delete_selected(False))
                menu.add_command(label="Delete Permanently", accelerator="Shift+Del", command=lambda: self.delete_selected(True))
                menu.add_command(label="Shred Permanently...", command=self.shred_selected)
            menu.add_separator()
            menu.add_command(label="Reveal in Windows Explorer", command=self.reveal_selected)
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            menu.add_command(label="Windows Context Menu...", accelerator="Shift+RClick", command=lambda: su.show_native_context_menu(hwnd, p.full_path))
            menu.add_command(label="Properties", accelerator="Alt+Enter", command=self.properties_selected)
        elif self.active_tab and self.active_tab.current_path:
            view_sub = tk.Menu(menu, tearoff=0, bg="#080808", fg=TEXT_PRIMARY, activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", font=("Segoe UI", 9))
            self._populate_view_menu(view_sub)
            menu.add_cascade(label="View", menu=view_sub)

            sort_sub = tk.Menu(menu, tearoff=0, bg="#080808", fg=TEXT_PRIMARY, activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", font=("Segoe UI", 9))
            self._populate_sort_menu(sort_sub)
            menu.add_cascade(label="Sort by", menu=sort_sub)

            new_sub = tk.Menu(menu, tearoff=0, bg="#080808", fg=TEXT_PRIMARY, activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", font=("Segoe UI", 9))
            self._populate_new_menu(new_sub)
            menu.add_cascade(label="New", menu=new_sub)

            menu.add_separator()
            if su.has_clipboard_files():
                menu.add_command(label="Paste", accelerator="Ctrl+V", command=self.paste_here)
            if self._undo_stack:
                menu.add_command(label="Undo", accelerator="Ctrl+Z", command=self.undo_last)
            menu.add_command(label="Select All", accelerator="Ctrl+A", command=self.file_list_select_all)
            menu.add_command(label="Invert Selection", command=self.file_list.invert_selection)
            menu.add_separator()
            menu.add_command(label="Open in Windows Terminal", command=self.open_terminal_here)
            menu.add_command(label="Refresh", accelerator="F5", command=self.refresh_all)
            menu.add_command(label="Properties", command=lambda: su.show_properties(self.active_tab.current_path))

        if menu.index("end") is not None:
            menu.tk_popup(event.x_root, event.y_root)

    # ---------------- File Operations ----------------

    def _prompt_dark(self, title: str, prompt: str, initial: str = "") -> Optional[str]:
        dlg = tk.Toplevel(self.root)
        dlg.title(title)
        dlg.geometry("420x145")
        dlg.resizable(False, False)
        dlg.configure(bg=BG_BLACK)
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(dlg.winfo_id()) or dlg.winfo_id()
        su.apply_pure_black_dwm(hwnd)

        px = self.root.winfo_rootx() + (self.root.winfo_width() - 420) // 2
        py = self.root.winfo_rooty() + (self.root.winfo_height() - 145) // 2
        dlg.geometry(f"+{px}+{py}")

        tk.Label(dlg, text=prompt, bg=BG_BLACK, fg=TEXT_SECONDARY, font=("Segoe UI", 10), anchor="w").pack(fill="x", padx=16, pady=(14, 6))
        var = tk.StringVar(value=initial)
        ent = tk.Entry(dlg, textvariable=var, bg=BG_ELEVATED, fg=TEXT_PRIMARY, insertbackground=ACCENT_BLUE, selectbackground=BG_SELECTED, highlightbackground=ACCENT_BLUE, highlightthickness=1, relief="flat", font=("Segoe UI", 10))
        ent.pack(fill="x", padx=16, ipady=4)

        result: Dict[str, Optional[str]] = {"val": None}

        def ok_fn(_e=None):
            result["val"] = var.get().strip()
            dlg.destroy()

        btns = tk.Frame(dlg, bg=BG_BLACK)
        btns.pack(fill="x", padx=16, pady=14)
        self._make_btn(btns, "Cancel", dlg.destroy, bg=BG_CONTROL, padx=14, pady=4).pack(side="right")
        self._make_btn(btns, "OK", ok_fn, bg=BG_SELECTED, fg="#FFFFFF", padx=16, pady=4).pack(side="right", padx=(0, 8))

        ent.bind("<Return>", lambda e: (ok_fn(), "break")[1])
        ent.bind("<KP_Enter>", lambda e: (ok_fn(), "break")[1])
        dlg.bind("<Escape>", lambda e: (dlg.destroy(), "break")[1])
        dlg.focus_force()
        ent.focus_set()
        ent.select_range(0, "end")
        self.root.wait_window(dlg)
        if self.file_list.body_canvas.winfo_exists():
            self.file_list.body_canvas.focus_set()
        return result["val"]

    def _confirm_dark(self, title: str, message: str) -> bool:
        dlg = tk.Toplevel(self.root)
        dlg.title(title)
        dlg.geometry("420x135")
        dlg.resizable(False, False)
        dlg.configure(bg=self.pal["bg_main"])
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(dlg.winfo_id()) or dlg.winfo_id()
        su.apply_pure_black_dwm(hwnd)
        px = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - 420) // 2)
        py = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - 135) // 2)
        dlg.geometry(f"+{px}+{py}")

        tk.Label(dlg, text=message, bg=self.pal["bg_main"], fg=self.pal["text_primary"], font=("Segoe UI", 10), wraplength=388, justify="left", anchor="w").pack(fill="x", padx=16, pady=(18, 12))
        ans = {"ok": False}

        def yes(_e=None):
            ans["ok"] = True
            dlg.destroy()
            return "break"

        def cancel(_e=None):
            dlg.destroy()
            return "break"

        btns = tk.Frame(dlg, bg=self.pal["bg_main"])
        btns.pack(fill="x", padx=16, pady=6)
        self._make_btn(btns, "Cancel", cancel, bg=self.pal["bg_control"], padx=14, pady=4).pack(side="right")
        del_btn = self._make_btn(btns, "Delete", yes, bg="#3B1219", fg="#FCA5A5", padx=14, pady=4)
        del_btn.pack(side="right", padx=(0, 8))
        del_btn.bind("<Return>", yes)
        del_btn.bind("<KP_Enter>", yes)
        dlg.bind("<Return>", yes)
        dlg.bind("<KP_Enter>", yes)
        dlg.bind("<Escape>", cancel)
        dlg.focus_force()
        del_btn.focus_set()
        self.root.wait_window(dlg)
        if self.file_list.body_canvas.winfo_exists():
            self.file_list.body_canvas.focus_set()
        return ans["ok"]

    def _alert_dark(self, title: str, message: str) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title(title)
        dlg.geometry("420x135")
        dlg.resizable(False, False)
        dlg.configure(bg=self.pal["bg_main"])
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(dlg.winfo_id()) or dlg.winfo_id()
        su.apply_pure_black_dwm(hwnd)
        px = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - 420) // 2)
        py = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - 135) // 2)
        dlg.geometry(f"+{px}+{py}")

        tk.Label(dlg, text=message, bg=self.pal["bg_main"], fg=self.pal["text_primary"], font=("Segoe UI", 10), wraplength=388, justify="left", anchor="w").pack(fill="x", padx=16, pady=(18, 12))
        btns = tk.Frame(dlg, bg=self.pal["bg_main"])
        btns.pack(fill="x", padx=16, pady=6)
        ok_btn = self._make_btn(btns, "OK", dlg.destroy, bg=self.pal["bg_selected"], fg="#FFFFFF", padx=16, pady=4)
        ok_btn.pack(side="right")
        ok_btn.bind("<Return>", lambda e: (dlg.destroy(), "break")[1])
        ok_btn.bind("<KP_Enter>", lambda e: (dlg.destroy(), "break")[1])
        dlg.bind("<Return>", lambda e: (dlg.destroy(), "break")[1])
        dlg.bind("<KP_Enter>", lambda e: (dlg.destroy(), "break")[1])
        dlg.bind("<Escape>", lambda e: (dlg.destroy(), "break")[1])
        dlg.focus_force()
        ok_btn.focus_set()
        self.root.wait_window(dlg)
        if self.file_list.body_canvas.winfo_exists():
            self.file_list.body_canvas.focus_set()

    def new_folder(self) -> None:
        if not self.active_tab or not self.active_tab.current_path:
            return
        name = self._prompt_dark("New Folder", "Folder name:", "New Folder")
        if name:
            target = su._unique_dest_path(os.path.join(self.active_tab.current_path, name)) if os.path.exists(os.path.join(self.active_tab.current_path, name)) else os.path.join(self.active_tab.current_path, name)
            try:
                os.makedirs(target, exist_ok=True)
                self._push_undo({"op": "mkdir", "path": target})
                self.refresh_view()
            except PermissionError:
                if su.elevated_mkdir(target):
                    self._push_undo({"op": "mkdir", "path": target})
                    self.refresh_view()
                else:
                    self._alert_dark("New Folder Failed", "Access denied (elevation cancelled or failed).")
            except Exception as exc:
                self._alert_dark("New Folder Failed", str(exc))

    def new_text_file(self) -> None:
        self._create_empty_file("New Text Document.txt", "New Text Document")

    def new_file(self) -> None:
        self._create_empty_file("new_file.txt", "New File")

    def _create_empty_file(self, default_name: str, title: str) -> None:
        if not self.active_tab or not self.active_tab.current_path:
            return
        name = self._prompt_dark(title, "File name:", default_name)
        if not name:
            return
        dst = su._unique_dest_path(os.path.join(self.active_tab.current_path, name))
        try:
            with open(dst, "wb"):
                pass
            self._push_undo({"op": "mkfile", "path": dst})
            self.refresh_view()
        except PermissionError:
            if su.elevated_touch(dst):
                self._push_undo({"op": "mkfile", "path": dst})
                self.refresh_view()
            else:
                self._alert_dark("Create File Failed", "Access denied (elevation cancelled or failed).")
        except Exception as exc:
            self._alert_dark("Create File Failed", str(exc))

    def new_shortcut_here(self) -> None:
        if not self.active_tab or not self.active_tab.current_path:
            return
        target = self._prompt_dark("New Shortcut", "Target path:", "")
        if not target:
            return
        base = os.path.basename(target.rstrip("\\")) or "Shortcut"
        lnk = su._unique_dest_path(os.path.join(self.active_tab.current_path, f"{base}.lnk"))
        if su.create_shortcut(target, lnk):
            self.refresh_view()
        else:
            self._alert_dark("Create Shortcut Failed", "Could not create shortcut.")

    def _create_shortcut_for(self, target_path: str) -> None:
        parent = os.path.dirname(target_path.rstrip("\\"))
        base = os.path.basename(target_path.rstrip("\\")) or "Shortcut"
        lnk = su._unique_dest_path(os.path.join(parent, f"{base} - Shortcut.lnk"))
        if su.create_shortcut(target_path, lnk):
            self.refresh_view()
        else:
            self._alert_dark("Create Shortcut Failed", "Could not create shortcut.")

    def rename_selected(self) -> None:
        sel = [x for x in self.file_list.get_selected_items() if not x.is_root]
        if not sel:
            return
        if len(sel) > 1:
            self._batch_rename_dialog(sel)
            return
        item = sel[0]
        new_name = self._prompt_dark("Rename", "New name:", item.name)
        if new_name and new_name != item.name:
            try:
                dst = os.path.join(os.path.dirname(item.full_path), new_name)
                os.rename(item.full_path, dst)
                self._push_undo({"op": "rename", "pairs": [(item.full_path, dst)]})
                self.refresh_view()
            except PermissionError:
                hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
                if su.shell_rename(item.full_path, dst, hwnd=hwnd):
                    self._push_undo({"op": "rename", "pairs": [(item.full_path, dst)]})
                    self.refresh_view()
            except Exception as exc:
                self._alert_dark("Rename Failed", str(exc))

    def _batch_rename_dialog(self, items: List[ev.FileItem]) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title(f"Batch Rename ({len(items)} items)")
        dlg.geometry("500x360")
        dlg.configure(bg=self.pal["bg_main"])
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(dlg.winfo_id()) or dlg.winfo_id()
        su.apply_pure_black_dwm(hwnd)

        find_v = tk.StringVar()
        repl_v = tk.StringVar()
        pref_v = tk.StringVar()
        suff_v = tk.StringVar()
        num_v = tk.BooleanVar(value=False)

        def row_entry(label: str, var: tk.StringVar):
            r = tk.Frame(dlg, bg=self.pal["bg_main"])
            r.pack(fill="x", padx=14, pady=3)
            tk.Label(r, text=label, bg=self.pal["bg_main"], fg=self.pal["text_secondary"], font=("Segoe UI", 9), width=14, anchor="w").pack(side="left")
            tk.Entry(r, textvariable=var, bg=self.pal["bg_elevated"], fg=self.pal["text_primary"], insertbackground=self.pal["accent"], relief="flat", highlightbackground=self.pal["border_hairline"], highlightthickness=1, font=("Segoe UI", 9)).pack(side="left", fill="x", expand=True, ipady=2)

        row_entry("Find:", find_v)
        row_entry("Replace with:", repl_v)
        row_entry("Prefix:", pref_v)
        row_entry("Suffix (stem):", suff_v)
        tk.Checkbutton(dlg, text="Append sequential number (_01, _02...)", variable=num_v, bg=self.pal["bg_main"], fg=self.pal["text_primary"], selectcolor=self.pal["bg_elevated"], activebackground=self.pal["bg_main"], activeforeground="#FFFFFF", font=("Segoe UI", 9)).pack(anchor="w", padx=14, pady=4)

        preview_box = tk.Listbox(dlg, bg=self.pal["bg_elevated"], fg=self.pal["text_primary"], relief="flat", highlightbackground=self.pal["border_hairline"], highlightthickness=1, font=("Consolas", 9), height=7)
        preview_box.pack(fill="both", expand=True, padx=14, pady=6)

        def compute_names():
            out = []
            f_txt, r_txt = find_v.get(), repl_v.get()
            p_txt, s_txt = pref_v.get(), suff_v.get()
            add_num = num_v.get()
            for idx, it in enumerate(items, 1):
                stem, ext = (it.name, "") if it.is_folder else os.path.splitext(it.name)
                if f_txt:
                    stem = stem.replace(f_txt, r_txt)
                num_part = f"_{idx:02d}" if add_num else ""
                new_name = f"{p_txt}{stem}{s_txt}{num_part}{ext}"
                out.append((it, new_name))
            return out

        def update_preview(*_a):
            preview_box.delete(0, "end")
            for it, nn in compute_names()[:60]:
                preview_box.insert("end", f"{it.name}  ->  {nn}")

        for v in (find_v, repl_v, pref_v, suff_v, num_v):
            v.trace_add("write", update_preview)
        update_preview()

        def apply_batch():
            pairs = []
            for it, nn in compute_names():
                if nn and nn != it.name:
                    dst = os.path.join(os.path.dirname(it.full_path), nn)
                    try:
                        os.rename(it.full_path, dst)
                        pairs.append((it.full_path, dst))
                    except Exception:
                        pass
            if pairs:
                self._push_undo({"op": "rename", "pairs": pairs})
            dlg.destroy()
            self.refresh_view()

        btns = tk.Frame(dlg, bg=self.pal["bg_main"])
        btns.pack(fill="x", padx=14, pady=(2, 12))
        self._make_btn(btns, "Cancel", dlg.destroy, bg=self.pal["bg_control"], padx=14, pady=4).pack(side="right")
        self._make_btn(btns, "Rename All", apply_batch, bg=self.pal["bg_selected"], fg="#FFFFFF", padx=14, pady=4).pack(side="right", padx=(0, 8))
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        self.root.wait_window(dlg)

    def delete_selected(self, permanent: bool = False) -> None:
        sel = [x for x in self.file_list.get_selected_items() if not x.is_root]
        if not sel:
            return
        if permanent:
            msg = f'PERMANENTLY delete "{sel[0].name}"? This cannot be undone.' if len(sel) == 1 else f"PERMANENTLY delete {len(sel)} selected items? This cannot be undone."
            if not self._confirm_dark("Permanent Delete", msg):
                return
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            ok, err = su.delete_permanent([x.full_path for x in sel], hwnd=hwnd)
            if not ok and err:
                self._alert_dark("Delete Failed", err)
        else:
            msg = f'Send "{sel[0].name}" to the Recycle Bin?' if len(sel) == 1 else f"Send {len(sel)} selected items to the Recycle Bin?"
            if not self.settings.confirm_delete or self._confirm_dark("Delete", msg):
                hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
                ok, err = su.delete_to_recycle_bin([x.full_path for x in sel], hwnd=hwnd)
                if not ok and err:
                    self._alert_dark("Delete Failed", err)
        self.refresh_view()
        if self.active_tab and self.active_tab.search_text.strip():
            self.root.after(200, self.refresh_view)

    def copy_selected(self, cut: bool) -> None:
        sel = [x.full_path for x in self.file_list.get_selected_items() if not x.is_root]
        if sel:
            su.copy_files_to_clipboard(sel, cut=cut)
            self.file_list.set_cut_paths(su.get_clipboard_cut_paths() if cut else set())
            self._update_cmd_bar_state()

    def paste_here(self) -> None:
        if not self.active_tab or not self.active_tab.current_path:
            return
        dest_dir = self.active_tab.current_path
        self.status_prog_lbl.configure(text="Pasting files...")

        def worker():
            cnt = su.paste_files_from_clipboard(dest_dir)
            def done():
                self.status_prog_lbl.configure(text="")
                self.file_list.set_cut_paths(su.get_clipboard_cut_paths())
                if cnt > 0:
                    self.refresh_view()
                self._update_cmd_bar_state()
            self._ui_q.put(done)

        threading.Thread(target=worker, daemon=True).start()

    def duplicate_selected(self) -> None:
        sel = [x for x in self.file_list.get_selected_items() if not x.is_root]
        if not sel:
            return
        created = []
        for it in sel:
            parent = os.path.dirname(it.full_path)
            stem, ext = (it.name, "") if it.is_folder else os.path.splitext(it.name)
            dst = su._unique_dest_path(os.path.join(parent, f"{stem} - Copy{ext}"))
            try:
                if it.is_folder:
                    shutil.copytree(it.full_path, dst)
                else:
                    shutil.copy2(it.full_path, dst)
                created.append(dst)
            except PermissionError:
                hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
                if su.shell_transfer(it.full_path, dst, is_move=False, hwnd=hwnd):
                    created.append(dst)
            except Exception:
                pass
        if created:
            self.refresh_view()

    def _on_drop_items(self, src_paths: List[str], dest_dir: str, is_copy: bool) -> None:
        if not src_paths or not os.path.isdir(dest_dir):
            return
        self.status_prog_lbl.configure(text="Copying..." if is_copy else "Moving...")

        def worker():
            moved_pairs = []
            for src in src_paths:
                if os.path.normcase(os.path.dirname(src.rstrip("\\"))) == os.path.normcase(dest_dir.rstrip("\\")):
                    continue
                if os.path.normcase(src.rstrip("\\")) == os.path.normcase(dest_dir.rstrip("\\")):
                    continue
                dst = su._unique_dest_path(os.path.join(dest_dir, os.path.basename(src.rstrip("\\"))))
                try:
                    if is_copy:
                        if os.path.isdir(src):
                            shutil.copytree(src, dst)
                        else:
                            shutil.copy2(src, dst)
                    else:
                        shutil.move(src, dst)
                        moved_pairs.append((src, dst))
                except PermissionError:
                    if su.shell_transfer(src, dst, is_move=not is_copy):
                        if not is_copy:
                            moved_pairs.append((src, dst))
                except Exception:
                    pass

            def done():
                self.status_prog_lbl.configure(text="")
                if moved_pairs:
                    self._push_undo({"op": "rename", "pairs": moved_pairs})
                self.refresh_view()
                if self.split_visible:
                    self._refresh_right_pane()

            self._ui_q.put(done)

        threading.Thread(target=worker, daemon=True).start()

    def _resolve_drop_target_at(self, x_root: int, y_root: int) -> Optional[str]:
        w = self.root.winfo_containing(x_root, y_root)
        if w is None:
            return None
        if w is self.file_list.body_canvas:
            lx = x_root - w.winfo_rootx()
            ly = y_root - w.winfo_rooty()
            idx = self.file_list._item_at_xy(lx, ly)
            if idx is not None:
                it = self.file_list.get_item(idx)
                if it and it.is_folder:
                    return it.full_path
            return self.active_tab.current_path if self.active_tab else None
        if self.split_visible and w is self.file_list_right.body_canvas:
            lx = x_root - w.winfo_rootx()
            ly = y_root - w.winfo_rooty()
            idx = self.file_list_right._item_at_xy(lx, ly)
            if idx is not None:
                it = self.file_list_right.get_item(idx)
                if it and it.is_folder:
                    return it.full_path
            return self.split_tab.current_path if self.split_tab else None

        cur = w
        while cur is not None:
            dp = getattr(cur, "_drop_path", None)
            if dp:
                return dp
            cur = getattr(cur, "master", None)
        return None

    def _on_global_drag_drop(self, src_paths: List[str], x_root: int, y_root: int, is_copy: bool) -> None:
        dest = self._resolve_drop_target_at(x_root, y_root)
        if not dest:
            return
        if os.path.isdir(dest):
            self._on_drop_items(src_paths, dest, is_copy=is_copy)

    def _on_external_drop_files(self, files: List[str], x_root: int, y_root: int) -> None:
        dest = self._resolve_drop_target_at(x_root, y_root)
        if not dest:
            cur_tab = self.split_tab if (self.split_visible and self.active_pane == 1) else self.active_tab
            dest = cur_tab.current_path if cur_tab else None
        if not dest:
            return
        if os.path.isdir(dest):
            self._on_drop_items(files, dest, is_copy=True)

    def _extract_zip_item(self, zip_path: str, same_dir: bool) -> None:
        parent = os.path.dirname(zip_path)
        stem = os.path.splitext(os.path.basename(zip_path))[0]
        dest_dir = parent if same_dir else su._unique_dest_path(os.path.join(parent, stem))
        self.status_prog_lbl.configure(text="Extracting ZIP...")

        def worker():
            try:
                cnt = su.extract_zip(
                    zip_path,
                    dest_dir,
                    progress_cb=lambda i, tot: self._ui_q.put(lambda: self.status_prog_lbl.configure(text=f"Extracting {i}/{tot}...") if i % 10 == 0 or i == tot else None),
                )
                self._ui_q.put(lambda: (self.status_prog_lbl.configure(text=f"Extracted {cnt} items"), self.refresh_view(), self.root.after(2500, lambda: self.status_prog_lbl.configure(text=""))))
            except Exception as exc:
                self._ui_q.put(lambda: (self.status_prog_lbl.configure(text=""), self._alert_dark("Extract Failed", str(exc))))

        threading.Thread(target=worker, daemon=True).start()

    def _compress_selected_to_zip(self) -> None:
        sel = [x for x in self.file_list.get_selected_items() if not x.is_root]
        if not sel:
            return
        parent = os.path.dirname(sel[0].full_path)
        base = os.path.splitext(sel[0].name)[0] if len(sel) == 1 else "Archive"
        dest_zip = su._unique_dest_path(os.path.join(parent, f"{base}.zip"))
        paths = [x.full_path for x in sel]
        self.status_prog_lbl.configure(text="Compressing to ZIP...")

        def worker():
            try:
                cnt = su.create_zip(
                    paths,
                    dest_zip,
                    progress_cb=lambda i, tot: self._ui_q.put(lambda: self.status_prog_lbl.configure(text=f"Zipping {i}/{tot}...") if i % 10 == 0 or i == tot else None),
                )
                self._ui_q.put(lambda: (self.status_prog_lbl.configure(text=f"Created {os.path.basename(dest_zip)} ({cnt} files)"), self.refresh_view(), self.root.after(2500, lambda: self.status_prog_lbl.configure(text=""))))
            except Exception as exc:
                self._ui_q.put(lambda: (self.status_prog_lbl.configure(text=""), self._alert_dark("Compress Failed", str(exc))))

        threading.Thread(target=worker, daemon=True).start()

    def _push_undo(self, action: dict) -> None:
        self._undo_stack.append(action)
        if len(self._undo_stack) > 30:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def undo_last(self) -> None:
        if not self._undo_stack:
            return
        act = self._undo_stack.pop()
        op = act.get("op")
        try:
            if op == "rename":
                for src, dst in reversed(act["pairs"]):
                    if os.path.exists(dst) and not os.path.exists(src):
                        os.rename(dst, src)
                self._redo_stack.append(act)
            elif op == "mkdir":
                p = act["path"]
                if os.path.isdir(p) and not os.listdir(p):
                    os.rmdir(p)
                    self._redo_stack.append(act)
            elif op == "mkfile":
                p = act["path"]
                if os.path.isfile(p) and os.path.getsize(p) == 0:
                    os.remove(p)
                    self._redo_stack.append(act)
            self.refresh_view()
        except Exception as exc:
            self._alert_dark("Undo Failed", str(exc))

    def redo_last(self) -> None:
        if not self._redo_stack:
            return
        act = self._redo_stack.pop()
        op = act.get("op")
        try:
            if op == "rename":
                for src, dst in act["pairs"]:
                    if os.path.exists(src) and not os.path.exists(dst):
                        os.rename(src, dst)
                self._undo_stack.append(act)
            elif op == "mkdir":
                os.makedirs(act["path"], exist_ok=True)
                self._undo_stack.append(act)
            elif op == "mkfile":
                with open(act["path"], "wb"):
                    pass
                self._undo_stack.append(act)
            self.refresh_view()
        except Exception as exc:
            self._alert_dark("Redo Failed", str(exc))

    def _pin_folder(self, path: str) -> None:
        if path and os.path.isdir(path):
            norm = os.path.normpath(path)
            if not any(os.path.normcase(x.get("target", "")) == os.path.normcase(norm) for x in self.settings.quick_access):
                lbl = os.path.basename(norm.rstrip("\\")) or norm
                self.settings.quick_access.append({"label": lbl, "target": norm})
                self.settings.quick_access_customized = True
            if norm not in self.settings.custom_pins:
                self.settings.custom_pins.append(norm)
            cfg.save_settings(self.settings)
            self._build_sidebar()

    def _unpin_folder(self, path: str) -> None:
        self.settings.custom_pins = [p for p in self.settings.custom_pins if os.path.normcase(p) != os.path.normcase(path)]
        self.settings.quick_access = [x for x in self.settings.quick_access if os.path.normcase(x.get("target", "")) != os.path.normcase(path)]
        self.settings.quick_access_customized = True
        cfg.save_settings(self.settings)
        self._build_sidebar()

    def file_list_select_all(self) -> None:
        self.file_list._select_all_loaded()

    def _restart_dir_watcher(self, path: Optional[str]) -> None:
        if self._dir_watcher is not None:
            self._dir_watcher.stop()
            self._dir_watcher = None
        if not path or not os.path.isdir(path):
            return
        drive_root = su.get_google_drive_root()
        if drive_root and path.lower().startswith(drive_root[:2].lower()):
            return  # Avoid polling Google Drive virtual filesystem

        def on_fs_change():
            def schedule():
                if self._watch_debounce_id:
                    self.root.after_cancel(self._watch_debounce_id)
                self._watch_debounce_id = self.root.after(450, self.refresh_view)
            self._ui_q.put(schedule)

        self._dir_watcher = su.DirectoryWatcher(path, on_fs_change)

    # ---------------- Command Bar, View & Sort Menus ----------------

    def _populate_new_menu(self, menu: tk.Menu) -> None:
        menu.add_command(label="Folder", accelerator="Ctrl+Shift+N", command=self.new_folder)
        menu.add_command(label="Text Document (.txt)", command=self.new_text_file)
        menu.add_command(label="Empty File...", command=self.new_file)
        menu.add_command(label="Shortcut (.lnk)...", command=self.new_shortcut_here)

    def _show_new_menu(self) -> None:
        m = tk.Menu(self.root, tearoff=0, bg="#080808", fg=TEXT_PRIMARY, activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", bd=1, relief="solid", font=("Segoe UI", 9))
        self._populate_new_menu(m)
        m.tk_popup(self.btn_new_menu.winfo_rootx(), self.btn_new_menu.winfo_rooty() + self.btn_new_menu.winfo_height() + 2)

    def _populate_sort_menu(self, menu: tk.Menu) -> None:
        cur_f = self.active_tab.sort_field if self.active_tab else ev.SORT_NAME
        cur_d = self.active_tab.sort_desc if self.active_tab else False
        fields = [
            ("Name", ev.SORT_NAME),
            ("Date Modified", ev.SORT_DATE_MODIFIED),
            ("Type", ev.SORT_EXTENSION),
            ("Size", ev.SORT_SIZE),
            ("Path", ev.SORT_PATH),
        ]
        for lbl, fid in fields:
            mark = "● " if cur_f == fid else "   "
            menu.add_command(label=f"{mark}{lbl}", command=lambda f=fid: self._sort_by(f))
        menu.add_separator()
        menu.add_command(label=f"{'● ' if not cur_d else '   '}Ascending", command=lambda: self._set_sort_dir(False))
        menu.add_command(label=f"{'● ' if cur_d else '   '}Descending", command=lambda: self._set_sort_dir(True))
        menu.add_separator()
        ff_var = tk.BooleanVar(value=self.settings.folders_first)
        menu.add_checkbutton(label="Folders First", variable=ff_var, command=self._toggle_folders_first)

    def _show_sort_menu(self) -> None:
        m = tk.Menu(self.root, tearoff=0, bg="#080808", fg=TEXT_PRIMARY, activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", bd=1, relief="solid", font=("Segoe UI", 9))
        self._populate_sort_menu(m)
        m.tk_popup(self.btn_sort_menu.winfo_rootx(), self.btn_sort_menu.winfo_rooty() + self.btn_sort_menu.winfo_height() + 2)

    def _set_sort_dir(self, desc: bool) -> None:
        if self.active_tab:
            self.active_tab.sort_desc = desc
            self.refresh_view()

    def _toggle_folders_first(self) -> None:
        self.settings.folders_first = not self.settings.folders_first
        cfg.save_settings(self.settings)
        self.refresh_view()

    def _populate_view_menu(self, menu: tk.Menu) -> None:
        from virtual_list import VIEW_MODES
        for mode_id, mode_lbl in VIEW_MODES:
            mark = "● " if self.settings.view_mode == mode_id else "   "
            menu.add_command(label=f"{mark}{mode_lbl}", command=lambda mid=mode_id: self._on_view_mode_changed(mid))
        menu.add_separator()
        ext_v = tk.BooleanVar(value=self.settings.show_extensions)
        hid_v = tk.BooleanVar(value=self.settings.show_hidden)
        chk_v = tk.BooleanVar(value=self.settings.show_checkboxes)
        sb_v = tk.BooleanVar(value=self.sidebar_visible)
        pv_v = tk.BooleanVar(value=self.preview_visible)
        flt_v = tk.BooleanVar(value=self.filter_bar_visible)
        menu.add_checkbutton(label="File name extensions", variable=ext_v, command=self._toggle_extensions)
        menu.add_checkbutton(label="Hidden items", variable=hid_v, command=self.toggle_hidden_files)
        menu.add_checkbutton(label="Item check boxes", variable=chk_v, command=self._toggle_checkboxes)
        cfs_v = tk.BooleanVar(value=self.calc_folder_sizes)
        menu.add_checkbutton(label="Calculate folder sizes", variable=cfs_v, command=self._toggle_calc_folder_sizes)
        menu.add_separator()
        menu.add_checkbutton(label="Navigation pane (Sidebar)", variable=sb_v, command=self.toggle_sidebar)
        menu.add_checkbutton(label="Preview pane", variable=pv_v, command=self.toggle_preview)
        sp_v = tk.BooleanVar(value=self.split_visible)
        menu.add_checkbutton(label="Split View (F3)", variable=sp_v, command=self.toggle_split_view)
        menu.add_checkbutton(label="Everything Filter Strip", variable=flt_v, command=self._toggle_filter_bar)

    def _show_view_menu(self) -> None:
        m = tk.Menu(self.root, tearoff=0, bg="#080808", fg=TEXT_PRIMARY, activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", bd=1, relief="solid", font=("Segoe UI", 9))
        self._populate_view_menu(m)
        m.tk_popup(self.btn_view_menu.winfo_rootx(), self.btn_view_menu.winfo_rooty() + self.btn_view_menu.winfo_height() + 2)

    def _on_view_mode_changed(self, mode: str) -> None:
        self.settings.view_mode = mode
        cfg.save_settings(self.settings)
        self.file_list.set_view_mode(mode)

    def _on_columns_changed(self, vis: Dict[str, bool], widths: Dict[str, int]) -> None:
        self.settings.col_path = vis.get("path", self.settings.col_path)
        self.settings.col_size = vis.get("size", self.settings.col_size)
        self.settings.col_type = vis.get("type", self.settings.col_type)
        self.settings.col_modified = vis.get("modified", self.settings.col_modified)
        self.settings.col_attr = vis.get("attr", self.settings.col_attr)
        self.settings.col_widths = widths
        cfg.save_settings(self.settings)

    def _toggle_extensions(self) -> None:
        self.settings.show_extensions = not self.settings.show_extensions
        cfg.save_settings(self.settings)
        self.file_list.apply_settings(self.settings)

    def _toggle_checkboxes(self) -> None:
        self.settings.show_checkboxes = not self.settings.show_checkboxes
        cfg.save_settings(self.settings)
        self.file_list.apply_settings(self.settings)

    def _toggle_calc_folder_sizes(self) -> None:
        self.calc_folder_sizes = not self.calc_folder_sizes
        self.refresh_view()

    def shred_selected(self) -> None:
        sel = [x for x in self.file_list.get_selected_items() if not x.is_root]
        if not sel:
            return
        msg = f'SHRED "{sel[0].name}"? Contents will be overwritten and unrecoverable.' if len(sel) == 1 else f"SHRED {len(sel)} selected items? Contents will be overwritten and unrecoverable."
        if not self._confirm_dark("Secure Shred", msg):
            return
        for it in sel:
            if it.is_folder:
                shred_folder(it.full_path, passes=1)
            else:
                shred_file(it.full_path, passes=1)
        self.refresh_view()

    def open_disk_lens(self, target_path: Optional[str] = None) -> None:
        if not self.settings.enable_disk_lens:
            return
        if self.clean_sweep_active:
            self.close_clean_sweep()
        if self.vault_active:
            self.close_vault_drive()
        path = target_path or (self.active_tab.current_path if self.active_tab and self.active_tab.current_path else "C:\\")
        if self.disk_lens_panel is None:
            self.disk_lens_panel = DiskLensPanel(
                self.root,
                self.pal,
                on_close=self.close_disk_lens,
                on_open_in_explorer=lambda p: (self.close_disk_lens(), self.navigate_to(p, clear_search=True)),
            )
        if not self.disk_lens_active:
            self.paned.pack_forget()
            self.disk_lens_panel.pack(fill="both", expand=True)
            self.disk_lens_active = True
        self.disk_lens_panel.apply_palette(self.pal)
        self.disk_lens_panel.start_scan(path)

    def close_disk_lens(self) -> None:
        if not self.disk_lens_active or self.disk_lens_panel is None:
            return
        self.disk_lens_panel.stop_scan()
        self.disk_lens_panel.pack_forget()
        self.paned.pack(fill="both", expand=True)
        self.disk_lens_active = False

    def open_clean_sweep(self) -> None:
        if self.disk_lens_active:
            self.close_disk_lens()
        if self.vault_active:
            self.close_vault_drive()
        if self.clean_sweep_panel is None:
            self.clean_sweep_panel = CleanSweepPanel(
                self.root,
                self.settings,
                on_save_settings=lambda s: cfg.save_settings(s),
                on_close=self.close_clean_sweep,
            )
        if not self.clean_sweep_active:
            self.paned.pack_forget()
            self.clean_sweep_panel.pack(fill="both", expand=True)
            self.clean_sweep_active = True
        self.clean_sweep_panel.apply_settings(self.settings)

    def close_clean_sweep(self) -> None:
        if not self.clean_sweep_active or self.clean_sweep_panel is None:
            return
        self.clean_sweep_panel.stop_op()
        self.clean_sweep_panel.pack_forget()
        self.paned.pack(fill="both", expand=True)
        self.clean_sweep_active = False

    def open_vault_drive(self) -> None:
        if not self.settings.enable_vault_drive:
            return
        if self.disk_lens_active:
            self.close_disk_lens()
        if self.clean_sweep_active:
            self.close_clean_sweep()
        if self.vault_panel is None:
            self.vault_panel = VaultDrivePanel(
                self.root,
                self.pal,
                self.vault_manager,
                on_open_vault=lambda uri: (self.close_vault_drive(), self.navigate_to(uri, clear_search=True)),
                on_vaults_changed=self._build_sidebar,
                on_close=self.close_vault_drive,
                on_before_dismount=self._release_veracrypt_handles,
            )
        if not self.vault_active:
            self.paned.pack_forget()
            self.vault_panel.pack(fill="both", expand=True)
            self.vault_active = True
        self.vault_panel.apply_palette(self.pal)
        self.vault_panel._refresh_slots()

    def _release_veracrypt_handles(self, drive_letter: Optional[str] = None) -> None:
        """Stop directory watchers and leave any tab viewing a dismounting VeraCrypt drive."""
        letters = {drive_letter.upper()} if drive_letter else set(self.vault_manager.volumes.keys())
        if not letters:
            return
        if self._dir_watcher is not None:
            self._dir_watcher.stop()
            self._dir_watcher = None
        for tab in self.tabs:
            if tab.current_path and len(tab.current_path) >= 2 and tab.current_path[1] == ":" and tab.current_path[0].upper() in letters:
                tab.current_path = None
        if self.split_tab and self.split_tab.current_path and len(self.split_tab.current_path) >= 2 and self.split_tab.current_path[1] == ":" and self.split_tab.current_path[0].upper() in letters:
            self.split_tab.current_path = None
        if self.active_tab:
            self._render_tabs()
            self._render_breadcrumbs()
            self.refresh_view()

    def close_vault_drive(self) -> None:
        if not self.vault_active or self.vault_panel is None:
            return
        self.vault_panel.pack_forget()
        self.paned.pack(fill="both", expand=True)
        self.vault_active = False

    def _toggle_filter_bar(self) -> None:
        self.filter_bar_visible = not self.filter_bar_visible
        self.settings.show_filter_bar = self.filter_bar_visible
        cfg.save_settings(self.settings)
        self._apply_panel_visibility()

    def _show_history_menu(self, event, back: bool) -> None:
        if not self.active_tab:
            return
        stack = self.active_tab.back_stack if back else self.active_tab.forward_stack
        if not stack:
            return
        m = tk.Menu(self.root, tearoff=0, bg="#080808", fg=TEXT_PRIMARY, activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", bd=1, relief="solid", font=("Segoe UI", 9))
        for idx, p in enumerate(reversed(stack[-12:]), 1):
            lbl = p if p else "This PC"
            m.add_command(label=lbl, command=lambda steps=idx, is_back=back: self._jump_history(steps, is_back))
        m.tk_popup(event.widget.winfo_rootx(), event.widget.winfo_rooty() + event.widget.winfo_height() + 2)

    def _jump_history(self, steps: int, back: bool) -> None:
        for _ in range(steps):
            if back:
                self.go_back()
            else:
                self.go_forward()

    def _show_tab_menu(self, event, tab: ExplorerTab) -> None:
        m = tk.Menu(self.root, tearoff=0, bg="#080808", fg=TEXT_PRIMARY, activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", bd=1, relief="solid", font=("Segoe UI", 9))
        m.add_command(label="Duplicate Tab", command=lambda: self.create_tab(tab.current_path, True))
        if self.closed_tabs:
            m.add_command(label="Reopen Closed Tab", accelerator="Ctrl+Shift+T", command=self._reopen_closed_tab)
        m.add_separator()
        m.add_command(label="Close Tab", accelerator="Ctrl+W", command=lambda: self.close_tab(tab))
        if len(self.tabs) > 1:
            m.add_command(label="Close Other Tabs", command=lambda: self._close_other_tabs(tab))
            m.add_command(label="Close Tabs to the Right", command=lambda: self._close_tabs_right(tab))
        m.tk_popup(event.x_root, event.y_root)

    def _close_other_tabs(self, keep: ExplorerTab) -> None:
        self.tabs = [keep]
        self.switch_tab(keep)

    def _close_tabs_right(self, tab: ExplorerTab) -> None:
        idx = self.tabs.index(tab)
        self.tabs = self.tabs[: idx + 1]
        if self.active_tab not in self.tabs:
            self.switch_tab(tab)
        else:
            self._render_tabs()

    def copy_selected_paths(self) -> None:
        sel = [x.full_path for x in self.file_list.get_selected_items()]
        if sel:
            self.root.clipboard_clear()
            self.root.clipboard_append("\r\n".join(sel))

    def open_terminal_here(self) -> None:
        if self.active_tab and self.active_tab.current_path:
            su.open_in_terminal(self.active_tab.current_path, True)

    def open_terminal_selected(self) -> None:
        sel = self.file_list.get_selected_items()
        if sel:
            su.open_in_terminal(sel[0].full_path, sel[0].is_folder)
        else:
            self.open_terminal_here()

    def reveal_selected(self) -> None:
        sel = self.file_list.get_selected_items()
        if sel:
            su.reveal_in_explorer(sel[0].full_path)

    def open_native_explorer(self) -> None:
        import subprocess
        sel = self.file_list.get_selected_items()
        if sel and os.path.exists(sel[0].full_path):
            su.reveal_in_explorer(sel[0].full_path)
            return
        cur = self.active_tab.current_path if self.active_tab else None
        if cur and os.path.isdir(cur):
            subprocess.Popen(["explorer.exe", cur])
        else:
            subprocess.Popen(["explorer.exe", "shell:MyComputerFolder"])

    def properties_selected(self) -> None:
        sel = self.file_list.get_selected_items()
        if sel:
            su.show_properties(sel[0].full_path)

    def open_in_everything_gui(self) -> None:
        q = self._build_effective_query(self.active_tab) if self.active_tab else ""
        su.open_in_everything_gui(q)

    def toggle_preview(self) -> None:
        self.preview_visible = not self.preview_visible
        self.settings.show_preview = self.preview_visible
        cfg.save_settings(self.settings)
        self._apply_panel_visibility()
        if self.preview_visible:
            sel = self.file_list.get_selected_items()
            self._update_preview(sel[0] if sel else None)

    def toggle_sidebar(self) -> None:
        self.sidebar_visible = not self.sidebar_visible
        self.settings.show_sidebar = self.sidebar_visible
        cfg.save_settings(self.settings)
        self._apply_panel_visibility()

    def toggle_hidden_files(self) -> None:
        self.settings.show_hidden = not self.settings.show_hidden
        cfg.save_settings(self.settings)
        self.refresh_view()

    def toggle_split_view(self) -> None:
        self.split_visible = not self.split_visible
        if self.split_visible:
            if self.split_tab is None:
                init_p = self.active_tab.current_path if self.active_tab else None
                self.split_tab = ExplorerTab(current_path=init_p)
            self._apply_panel_visibility()
            self._refresh_right_pane()
        else:
            self.active_pane = 0
            self._apply_panel_visibility()

    def _set_active_pane(self, pane_idx: int) -> None:
        self.active_pane = pane_idx

    def _split_navigate_to(self, path: Optional[str], record_history: bool = True) -> None:
        if self.split_tab is None:
            self.split_tab = ExplorerTab()
        if path and not os.path.isdir(path):
            return
        if record_history:
            self.split_tab.back_stack.append(self.split_tab.current_path)
            self.split_tab.forward_stack.clear()
        self.split_tab.current_path = os.path.abspath(path) if path else None
        self._refresh_right_pane()

    def _split_go_back(self) -> None:
        if self.split_tab and self.split_tab.back_stack:
            self.split_tab.forward_stack.append(self.split_tab.current_path)
            prev = self.split_tab.back_stack.pop()
            self._split_navigate_to(prev, record_history=False)

    def _split_go_up(self) -> None:
        if not self.split_tab or not self.split_tab.current_path:
            return
        cur = self.split_tab.current_path
        trimmed = cur.rstrip("\\")
        if len(trimmed) <= 2 and trimmed.endswith(":"):
            self._split_navigate_to(None)
        else:
            parent = os.path.dirname(trimmed)
            if len(parent) == 2 and parent.endswith(":"):
                parent += "\\"
            self._split_navigate_to(parent if parent and parent != trimmed else None)

    def _refresh_right_pane(self) -> None:
        if not self.split_visible or self.split_tab is None:
            return
        tab = self.split_tab
        self.split_path_lbl.configure(text=tab.current_path or "This PC")
        self._split_seq += 1
        seq = self._split_seq

        def worker():
            items: List[ev.FileItem] = []
            if not tab.current_path:
                for drv in get_ready_drives():
                    name = f"{get_volume_label(drv)} ({drv.rstrip(chr(92))})"
                    items.append(ev.FileItem(name, "Devices and drives", drv, "", True, is_root=True))
            else:
                try:
                    show_hidden = self.settings.show_hidden
                    with os.scandir(tab.current_path) as it:
                        for entry in it:
                            if seq != self._split_seq:
                                return
                            is_dir = entry.is_dir(follow_symlinks=False)
                            try:
                                st = entry.stat(follow_symlinks=False)
                                dt = datetime.datetime.fromtimestamp(st.st_mtime)
                                attrs = getattr(st, "st_file_attributes", 0)
                                sz = -1 if is_dir else st.st_size
                            except Exception:
                                dt, attrs, sz = None, 0, -1
                            if not show_hidden and ((attrs & 0x02) or (attrs & 0x04) or entry.name.startswith(".")):
                                continue
                            items.append(ev.FileItem(entry.name, tab.current_path, entry.path, "" if is_dir else os.path.splitext(entry.name)[1], is_dir, size_bytes=sz, date_modified=dt, attributes=attrs))
                except Exception:
                    items = []
            items = self._sort_local(items, tab.sort_field, tab.sort_desc, self.settings.folders_first)
            self._ui_q.put(lambda: self.file_list_right.set_local_data(items, tab.sort_field, tab.sort_desc, "This folder is empty") if seq == self._split_seq else None)

        threading.Thread(target=worker, daemon=True).start()

    def _open_item_right(self, item: ev.FileItem) -> None:
        if item.is_folder or item.is_root:
            self._split_navigate_to(item.full_path)
            return
        self._open_item(item)

    def _on_selection_changed_right(self, sel: List[ev.FileItem]) -> None:
        self._set_active_pane(1)
        self._on_selection_changed(sel)

    def _on_context_menu_right(self, event, sel: List[ev.FileItem]) -> None:
        self._set_active_pane(1)
        self._on_context_menu(event, sel)

    def _sort_by_right(self, field: int) -> None:
        if not self.split_tab or field not in ev.VALID_SORT_FIELDS:
            return
        if self.split_tab.sort_field == field:
            self.split_tab.sort_desc = not self.split_tab.sort_desc
        else:
            self.split_tab.sort_field = field
            self.split_tab.sort_desc = field in (ev.SORT_SIZE, ev.SORT_DATE_MODIFIED)
        self._refresh_right_pane()

    def _transfer_to_other_pane(self, is_copy: bool) -> None:
        if not self.split_visible or not self.active_tab or not self.split_tab:
            return
        src_list = self.file_list_right if self.active_pane == 1 else self.file_list
        dest_tab = self.active_tab if self.active_pane == 1 else self.split_tab
        dest_dir = dest_tab.current_path
        if not dest_dir or not os.path.isdir(dest_dir):
            return
        src_paths = [x.full_path for x in src_list.get_selected_items() if not x.is_root]
        if src_paths:
            self._on_drop_items(src_paths, dest_dir, is_copy=is_copy)
            self.root.after(400, self._refresh_right_pane)

    def open_settings(self) -> None:
        if self._settings_dlg is not None and self._settings_dlg.winfo_exists():
            self._settings_dlg.lift()
            self._settings_dlg.focus_force()
            return
        self._settings_dlg = SettingsDialog(self.root, self.settings, self.apply_settings)

    def _apply_panel_visibility(self) -> None:
        for pane in list(self.paned.panes()):
            self.paned.forget(pane)
        if self.sidebar_visible:
            self.paned.add(self.sidebar, minsize=145, width=self.settings.sidebar_width)
        self.paned.add(self.center_paned, minsize=380)
        for cp in list(self.center_paned.panes()):
            self.center_paned.forget(cp)
        self.center_paned.add(self.file_list, minsize=240)
        if self.split_visible:
            self.center_paned.add(self.split_frame, minsize=240)
            self.btn_split_toggle.configure(bg=self.pal["bg_selected"], fg=self.pal["accent_bright"])
        else:
            self.btn_split_toggle.configure(bg=self.pal["bg_control"], fg=self.pal["text_secondary"])
        if self.preview_visible:
            self.paned.add(self.preview_frame, minsize=180, width=self.settings.preview_width)
            self.btn_preview_toggle.configure(bg=self.pal["bg_selected"], fg=self.pal["accent_bright"])
        else:
            self.btn_preview_toggle.configure(bg=self.pal["bg_control"], fg=self.pal["text_secondary"])

        if self.cmd_bar_visible:
            self.cmd_bar.pack(fill="x", side="top", padx=10, after=self.nav_bar)
            self.cmd_sep.pack(fill="x", side="top", after=self.cmd_bar)
        else:
            self.cmd_bar.pack_forget()
            self.cmd_sep.pack_forget()

        if self.settings.enable_disk_lens:
            self.btn_disk_lens.pack(side="right", padx=2)
        else:
            self.btn_disk_lens.pack_forget()
            if self.disk_lens_active:
                self.close_disk_lens()

        if self.settings.enable_vault_drive:
            self.btn_vault.pack(side="right", padx=2)
        else:
            self.btn_vault.pack_forget()
            if self.vault_active:
                self.close_vault_drive()

        anchor_after = self.cmd_sep if self.cmd_bar_visible else self.nav_bar
        if self.filter_bar_visible:
            self.filter_bar.pack(fill="x", side="top", padx=10, after=anchor_after)
            self.filter_sep.pack(fill="x", side="top", after=self.filter_bar)
        else:
            self.filter_bar.pack_forget()
            self.filter_sep.pack_forget()

    def apply_settings(self, new_settings: cfg.AppSettings, save: bool = True, refresh: bool = True) -> None:
        self.settings = new_settings
        if save:
            cfg.save_settings(new_settings)
        self.pal = new_settings.get_palette()
        p = self.pal

        self.sidebar_visible = new_settings.show_sidebar
        self.preview_visible = new_settings.show_preview
        self.filter_bar_visible = new_settings.show_filter_bar
        self.cmd_bar_visible = new_settings.show_command_bar

        # Retheme root & bars
        self.root.configure(bg=p["bg_main"])
        self.tab_bar.configure(bg=p["bg_main"])
        self.tabs_container.configure(bg=p["bg_main"])
        self.brand_accent_lbl.configure(bg=p["bg_main"], fg=p["accent"])
        self.nav_bar.configure(bg=p["bg_main"])
        self.cmd_bar.configure(bg=p["bg_main"])
        self.cmd_sep.configure(bg=p["border_subtle"])
        self.filter_bar.configure(bg=p["bg_main"])
        self.filter_sep.configure(bg=p["border_subtle"])
        self._rebuild_filter_pills()
        self.status_bar.configure(bg=p["bg_main"])
        self.status_count_lbl.configure(bg=p["bg_main"], fg=p["text_secondary"])
        self.status_sel_lbl.configure(bg=p["bg_main"], fg=p["accent_bright"])
        self.status_prog_lbl.configure(bg=p["bg_main"])
        self.ev_status_frame.configure(bg=p["bg_main"])
        self.ev_dot.configure(bg=p["bg_main"])
        self.ev_status_lbl.configure(bg=p["bg_main"], fg=p["text_secondary"])
        self.paned.configure(bg=p["border_subtle"])
        self.sidebar.configure(bg=p["bg_main"])
        self.preview_frame.configure(bg=p["bg_main"])
        self.prev_title.configure(bg=p["bg_main"], fg=p["text_primary"])
        self.prev_meta.configure(bg=p["bg_main"], fg=p["text_secondary"])
        self.prev_text_box.configure(bg=p["bg_elevated"], fg=p["text_primary"], highlightbackground=p["border_hairline"])
        self.path_frame.configure(bg=p["bg_elevated"], highlightbackground=p["border_hairline"])
        self.breadcrumb_inner.configure(bg=p["bg_elevated"])
        self.path_entry.configure(bg=p["bg_elevated"], fg=p["text_primary"], insertbackground=p["accent"], selectbackground=p["bg_selected"])
        self.search_frame.configure(bg=p["bg_elevated"], highlightbackground=p["border_hairline"])
        self.search_entry.configure(bg=p["bg_elevated"], fg=p["text_primary"], insertbackground=p["accent"], selectbackground=p["bg_selected"])
        self.search_placeholder.configure(bg=p["bg_elevated"], fg=p["text_muted"])

        def retheme_bar(widget: tk.Widget) -> None:
            for ch in widget.winfo_children():
                if isinstance(ch, tk.Button):
                    if hasattr(ch, "_base_bg_role"):
                        fg_map = {"primary": p["text_primary"], "secondary": p["text_secondary"], "accent": p["accent_bright"]}
                        ch.configure(
                            bg=p[f"bg_{ch._base_bg_role}"],
                            fg=fg_map.get(getattr(ch, "_fg_role", "primary"), p["text_primary"]),
                            activebackground=p["bg_hover"],
                            activeforeground=p["text_primary"],
                        )
                elif isinstance(ch, tk.Label):
                    ch.configure(bg=p["bg_main"], fg=p["text_muted"])
                elif isinstance(ch, tk.Frame):
                    if ch is getattr(self, "pills_frame", None) or ch is self.tabs_container:
                        continue
                    w_px = ch.winfo_reqwidth()
                    h_px = ch.winfo_reqheight()
                    if w_px == 1 or h_px == 1:
                        ch.configure(bg=p["border_subtle"])
                    else:
                        bg_role = "elevated" if ch.master is self.search_frame else "main"
                        ch.configure(bg=p[f"bg_{bg_role}"])
                        retheme_bar(ch)

        for bar in (self.tab_bar, self.nav_bar, self.cmd_bar, self.filter_bar):
            retheme_bar(bar)

        self.btn_preview_toggle.configure(
            bg=p["bg_selected"] if self.preview_visible else p["bg_control"],
            fg=p["text_selected"] if self.preview_visible else p["text_secondary"],
            activebackground=p["bg_hover"],
            activeforeground=p["text_primary"],
        )
        self.btn_split_toggle.configure(
            bg=p["bg_selected"] if self.split_visible else p["bg_main"],
            fg=p["text_selected"] if self.split_visible else p["text_secondary"],
        )
        if self.disk_lens_panel is not None:
            self.disk_lens_panel.apply_theme(p)
        self.path_entry.configure(bg=p["bg_elevated"], fg=p["text_primary"], insertbackground=p["accent"], selectbackground=p["bg_selected"])
        self.search_frame.configure(bg=p["bg_elevated"], highlightbackground=p["border_hairline"])
        self.search_entry.configure(bg=p["bg_elevated"], fg=p["text_primary"], insertbackground=p["accent"], selectbackground=p["bg_selected"])
        self.search_placeholder.configure(bg=p["bg_elevated"], fg=p["text_muted"])
        self.btn_help.configure(fg=p["accent"], bg=p["bg_elevated"])

        style = ttk.Style(self.root)
        style.configure("Black.Vertical.TScrollbar", troughcolor=p["bg_main"], bordercolor=p["bg_main"])
        style.map("Black.Vertical.TScrollbar", background=[("active", p["accent"])])
        style.configure("Black.Horizontal.TScrollbar", troughcolor=p["bg_main"], bordercolor=p["bg_main"])
        style.map("Black.Horizontal.TScrollbar", background=[("active", p["accent"])])

        self.file_list.apply_settings(new_settings)
        self.file_list_right.apply_settings(new_settings)
        self.center_paned.configure(bg=p["border_subtle"])
        self.split_frame.configure(bg=p["bg_main"])
        self.split_hdr.configure(bg=p["bg_elevated"])
        self.split_path_lbl.configure(bg=p["bg_elevated"], fg=p["text_primary"])
        self._apply_panel_visibility()
        self._sync_search_ui()
        self._render_tabs()
        self._render_breadcrumbs()
        self._build_sidebar()
        self._update_cmd_bar_state()
        if refresh:
            self.refresh_view()

    def _on_close(self) -> None:
        global _INSTANCE_MUTEX_HANDLE
        if self._ipc_sock is not None:
            try:
                self._ipc_sock.close()
            except OSError:
                pass
            self._ipc_sock = None
        try:
            tok_path = _ipc_token_path()
            if os.path.isfile(tok_path):
                os.remove(tok_path)
        except OSError:
            pass
        if _INSTANCE_MUTEX_HANDLE:
            try:
                ctypes.windll.kernel32.CloseHandle(_INSTANCE_MUTEX_HANDLE)
            except Exception:
                pass
            _INSTANCE_MUTEX_HANDLE = None
        if self.disk_lens_panel is not None:
            self.disk_lens_panel.stop_scan()
        if self.clean_sweep_panel is not None:
            self.clean_sweep_panel.stop_op()
        if self._dir_watcher is not None:
            self._dir_watcher.stop()
            self._dir_watcher = None
        try:
            state = self.root.state()
            self.settings.window_maximized = (state == "zoomed")
            if not self.settings.window_maximized:
                self.settings.window_geometry = self.root.geometry()
            if self.sidebar_visible and self.sidebar.winfo_width() > 50:
                self.settings.sidebar_width = self.sidebar.winfo_width()
            if self.preview_visible and self.preview_frame.winfo_width() > 50:
                self.settings.preview_width = self.preview_frame.winfo_width()
            cfg.save_settings(self.settings)
        except Exception:
            pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    arg_path = sys.argv[1] if len(sys.argv) > 1 else None
    BlackExplorerApp(arg_path).run()
