"""CleanSweep — System Cleaner, Privacy Shredder & Free-Space Wiper for BlackExplorer."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import glob
import os
import queue
import random
import shutil
import sqlite3
import string
import subprocess
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Dict, List, Optional, Tuple

import everything_ipc as ev
import settings as cfg
import shell_utils as su


@dataclass
class CleanerOption:
    id: str
    category: str
    name: str
    description: str
    default_checked: bool = True
    warning: str = ""
    paths: List[str] = field(default_factory=list)
    globs: List[str] = field(default_factory=list)
    special: str = ""  # "recycle_bin", "clipboard", "dns", "deep_tmp", "vacuum_sqlite", "custom"


@dataclass
class CleanPreviewItem:
    option_id: str
    path: str
    size: int
    action: str  # "Delete", "Truncate", "Vacuum", "System"


def _env(name: str, fallback: str = "") -> str:
    return os.environ.get(name, fallback)


def _chromium_profiles(base_user_data: str) -> List[str]:
    if not base_user_data or not os.path.isdir(base_user_data):
        return []
    out = []
    for name in ("Default", "Profile 1", "Profile 2", "Profile 3", "Guest Profile"):
        p = os.path.join(base_user_data, name)
        if os.path.isdir(p):
            out.append(p)
    return out


def build_cleaner_catalog(custom_paths: Optional[List[str]] = None) -> List[CleanerOption]:
    local = _env("LOCALAPPDATA")
    roaming = _env("APPDATA")
    win = _env("WINDIR", r"C:\Windows")
    temp_dir = _env("TEMP") or os.path.join(local, "Temp")
    home = os.path.expanduser("~")

    opts: List[CleanerOption] = [
        # System
        CleanerOption("sys_temp", "System", "Temporary Files", "User and Windows temporary files.", True, paths=[temp_dir, os.path.join(win, "Temp")]),
        CleanerOption("sys_recycle", "System", "Recycle Bin", "Empty the Windows Recycle Bin.", True, special="recycle_bin"),
        CleanerOption("sys_thumbs", "System", "Thumbnail Cache", "Windows Explorer thumbcache_*.db files.", True, globs=[os.path.join(local, "Microsoft", "Windows", "Explorer", "thumbcache_*.db")]),
        CleanerOption("sys_wer", "System", "Windows Error Reports", "Crash and error reporting logs.", True, paths=[os.path.join(local, "Microsoft", "Windows", "WER"), os.path.join(local, "CrashDumps")]),
        CleanerOption("sys_recent", "System", "Recent Documents & Jump Lists", "Windows Recent items shortcuts.", False, warning="Clears Quick Access recent file history.", paths=[os.path.join(roaming, "Microsoft", "Windows", "Recent")]),
        CleanerOption("sys_clipboard", "System", "Clipboard", "Clear current Windows clipboard contents.", False, special="clipboard"),
        CleanerOption("sys_dns", "System", "DNS Cache", "Flush Windows DNS resolver cache (ipconfig /flushdns).", False, special="dns"),
        CleanerOption("sys_prefetch", "System", "Windows Prefetch", "Prefetch cache files (requires admin for system folder).", False, paths=[os.path.join(win, "Prefetch")]),
        CleanerOption("sys_wu", "System", "Windows Update Cache", "Downloaded Windows Update installers.", False, paths=[os.path.join(win, "SoftwareDistribution", "Download")]),
    ]

    # Browsers (Chromium family)
    chromium_browsers = [
        ("Brave", os.path.join(local, "BraveSoftware", "Brave-Browser", "User Data")),
        ("Chrome", os.path.join(local, "Google", "Chrome", "User Data")),
        ("Edge", os.path.join(local, "Microsoft", "Edge", "User Data")),
    ]
    for bname, udata in chromium_browsers:
        profiles = _chromium_profiles(udata)
        if not profiles:
            continue
        cache_dirs, hist_files, cookie_files, session_dirs, db_files = [], [], [], [], []
        for prof in profiles:
            for sub in ("Cache", "Code Cache", "GPUCache", "GrShaderCache", "ShaderCache"):
                cache_dirs.append(os.path.join(prof, sub))
            for fn in ("History", "History-journal", "Visited Links", "Top Sites", "Top Sites-journal"):
                hist_files.append(os.path.join(prof, fn))
            for fn in ("Network\\Cookies", "Network\\Cookies-journal", "Cookies"):
                cookie_files.append(os.path.join(prof, fn))
            for sub in ("Sessions", "Session Storage"):
                session_dirs.append(os.path.join(prof, sub))
            for fn in ("History", "Favicons", "Web Data"):
                db_files.append(os.path.join(prof, fn))

        bid = bname.lower()
        opts.append(CleanerOption(f"{bid}_cache", f"Browser: {bname}", "Cache & GPU Cache", f"{bname} web and shader caches.", True, paths=cache_dirs))
        opts.append(CleanerOption(f"{bid}_history", f"Browser: {bname}", "History & Top Sites", f"{bname} browsing history.", False, warning=f"Deletes {bname} browsing history.", paths=hist_files))
        opts.append(CleanerOption(f"{bid}_cookies", f"Browser: {bname}", "Cookies", f"{bname} site cookies.", False, warning=f"Logs you out of websites in {bname}.", paths=cookie_files))
        opts.append(CleanerOption(f"{bid}_sessions", f"Browser: {bname}", "Sessions", f"{bname} open tab sessions.", False, warning=f"Clears {bname} saved tabs.", paths=session_dirs))
        opts.append(CleanerOption(f"{bid}_vacuum", f"Browser: {bname}", "Vacuum Databases", f"Compact {bname} SQLite databases.", False, paths=db_files, special="vacuum_sqlite"))

    # Firefox
    ff_root = os.path.join(roaming, "Mozilla", "Firefox", "Profiles")
    ff_local = os.path.join(local, "Mozilla", "Firefox", "Profiles")
    if os.path.isdir(ff_root) or os.path.isdir(ff_local):
        ff_caches = glob.glob(os.path.join(ff_local, "*", "cache2")) + glob.glob(os.path.join(ff_local, "*", "startupCache"))
        ff_hist = glob.glob(os.path.join(ff_root, "*", "places.sqlite"))
        ff_cookies = glob.glob(os.path.join(ff_root, "*", "cookies.sqlite"))
        opts.append(CleanerOption("ff_cache", "Browser: Firefox", "Cache", "Firefox disk cache.", True, paths=ff_caches))
        opts.append(CleanerOption("ff_cookies", "Browser: Firefox", "Cookies", "Firefox cookies.", False, warning="Logs you out of websites in Firefox.", paths=ff_cookies))
        opts.append(CleanerOption("ff_vacuum", "Browser: Firefox", "Vacuum Databases", "Compact Firefox places.sqlite.", False, paths=ff_hist, special="vacuum_sqlite"))

    # Apps & Dev Caches
    app_defs = [
        ("app_pip", "Apps & Dev", "Python pip Cache", "pip downloaded wheel/http cache.", True, [os.path.join(local, "pip", "Cache")]),
        ("app_npm", "Apps & Dev", "npm Cache", "Node.js npm cache.", True, [os.path.join(local, "npm-cache"), os.path.join(roaming, "npm-cache")]),
        ("app_uv", "Apps & Dev", "uv Cache", "Python uv package cache.", False, [os.path.join(local, "uv", "cache")]),
        ("app_discord", "Apps & Dev", "Discord Cache", "Discord media/code/GPU cache.", True, [os.path.join(roaming, "discord", "Cache"), os.path.join(roaming, "discord", "Code Cache"), os.path.join(roaming, "discord", "GPUCache")]),
        ("app_spotify", "Apps & Dev", "Spotify Cache", "Spotify offline storage cache.", True, [os.path.join(local, "Spotify", "Storage"), os.path.join(local, "Spotify", "Data")]),
        ("app_steam", "Apps & Dev", "Steam Web Cache", "Steam browser htmlcache.", True, [os.path.join(local, "Steam", "htmlcache")]),
        ("app_vscode", "Apps & Dev", "VS Code Cache", "VS Code CachedData, Cache, and logs.", True, [os.path.join(roaming, "Code", "Cache"), os.path.join(roaming, "Code", "CachedData"), os.path.join(roaming, "Code", "logs")]),
        ("app_gpu", "Apps & Dev", "NVIDIA / AMD Shader Cache", "DirectX / OpenGL shader caches.", False, [os.path.join(local, "NVIDIA", "DXCache"), os.path.join(local, "NVIDIA", "GLCache"), os.path.join(local, "AMD", "DxCache")]),
    ]
    for oid, cat, name, desc, def_chk, plist in app_defs:
        existing = [p for p in plist if p and os.path.exists(p)]
        if existing:
            opts.append(CleanerOption(oid, cat, name, desc, def_chk, paths=existing))

    # Deep Scan
    opts.append(CleanerOption("deep_tmp", "Deep Scan", "Residual .tmp / .bak / Thumbs.db", "Scan User Profile for .tmp, .bak, .old, Thumbs.db, .DS_Store.", False, warning="Scans your user folder (may take a few seconds).", paths=[home], special="deep_tmp"))

    # Custom user paths
    if custom_paths:
        opts.append(CleanerOption("custom_user", "Custom", "User Custom Paths", "Custom files and folders configured in Exclusions/Custom.", True, paths=list(custom_paths), special="custom"))

    return opts


def _is_whitelisted(path: str, whitelist: List[str]) -> bool:
    if not whitelist:
        return False
    norm = os.path.normcase(os.path.abspath(path))
    for w in whitelist:
        if not w:
            continue
        wn = os.path.normcase(os.path.abspath(w))
        if norm == wn or norm.startswith(wn + os.sep):
            return True
    return False


def _collect_dir_files(root_dir: str, option_id: str, whitelist: List[str], cancel: threading.Event) -> List[CleanPreviewItem]:
    items: List[CleanPreviewItem] = []
    if not os.path.isdir(root_dir) or _is_whitelisted(root_dir, whitelist):
        return items
    for dirpath, _dns, fns in os.walk(root_dir):
        if cancel.is_set():
            return items
        if _is_whitelisted(dirpath, whitelist):
            continue
        for fn in fns:
            full = os.path.join(dirpath, fn)
            if _is_whitelisted(full, whitelist):
                continue
            try:
                sz = os.path.getsize(full)
            except Exception:
                sz = 0
            items.append(CleanPreviewItem(option_id, full, sz, "Delete"))
    return items


def preview_cleaners(
    selected_opts: List[CleanerOption],
    whitelist: List[str],
    cancel: threading.Event,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> List[CleanPreviewItem]:
    results: List[CleanPreviewItem] = []
    seen_paths = set()

    def add_item(item: CleanPreviewItem) -> None:
        key = (item.action, os.path.normcase(item.path))
        if key not in seen_paths:
            seen_paths.add(key)
            results.append(item)

    for opt in selected_opts:
        if cancel.is_set():
            break
        if progress_cb:
            progress_cb(f"Scanning {opt.category}: {opt.name}...")

        if opt.special == "recycle_bin":
            results.append(CleanPreviewItem(opt.id, "Windows Recycle Bin", 0, "System"))
            continue
        if opt.special == "clipboard":
            results.append(CleanPreviewItem(opt.id, "Windows Clipboard", 0, "System"))
            continue
        if opt.special == "dns":
            results.append(CleanPreviewItem(opt.id, "Windows DNS Resolver Cache", 0, "System"))
            continue
        if opt.special == "vacuum_sqlite":
            for p in opt.paths:
                if os.path.isfile(p) and not _is_whitelisted(p, whitelist):
                    try:
                        sz = os.path.getsize(p)
                    except Exception:
                        sz = 0
                    add_item(CleanPreviewItem(opt.id, p, sz, "Vacuum"))
            continue
        if opt.special == "deep_tmp":
            exts = {".tmp", ".bak", ".old"}
            exact_names = {"thumbs.db", ".ds_store"}
            for root_dir in opt.paths:
                for dirpath, _dns, fns in os.walk(root_dir):
                    if cancel.is_set():
                        break
                    if _is_whitelisted(dirpath, whitelist):
                        continue
                    for fn in fns:
                        low = fn.lower()
                        if low in exact_names or os.path.splitext(low)[1] in exts:
                            full = os.path.join(dirpath, fn)
                            if not _is_whitelisted(full, whitelist):
                                try:
                                    sz = os.path.getsize(full)
                                except Exception:
                                    sz = 0
                                add_item(CleanPreviewItem(opt.id, full, sz, "Delete"))
            continue

        for g in opt.globs:
            for m in glob.glob(g):
                if os.path.isfile(m) and not _is_whitelisted(m, whitelist):
                    try:
                        sz = os.path.getsize(m)
                    except Exception:
                        sz = 0
                    add_item(CleanPreviewItem(opt.id, m, sz, "Delete"))

        for p in opt.paths:
            if cancel.is_set():
                break
            if os.path.isdir(p):
                for it in _collect_dir_files(p, opt.id, whitelist, cancel):
                    add_item(it)
            elif os.path.isfile(p) and not _is_whitelisted(p, whitelist):
                try:
                    sz = os.path.getsize(p)
                except Exception:
                    sz = 0
                add_item(CleanPreviewItem(opt.id, p, sz, "Delete"))

    return results


def vacuum_sqlite(db_path: str) -> Tuple[bool, int]:
    """Compact an SQLite database when unlocked. Returns (ok, bytes_saved)."""
    try:
        before = os.path.getsize(db_path)
        con = sqlite3.connect(db_path, timeout=0.5)
        con.execute("VACUUM")
        con.close()
        after = os.path.getsize(db_path)
        return True, max(0, before - after)
    except Exception:
        return False, 0


def _is_reparse_or_link(path: str) -> bool:
    """Return True if path is a symlink or NTFS reparse point (junction/mount point)."""
    try:
        if os.path.islink(path):
            return True
        st = os.lstat(path)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return True


def shred_file(path: str, passes: int = 1) -> bool:
    """Securely overwrite file contents, randomize filename, and unlink (skips symlinks/reparse points)."""
    if _is_reparse_or_link(path) or not os.path.isfile(path):
        return False
    try:
        sz = os.path.getsize(path)
        if sz > 0:
            with open(path, "r+b") as fh:
                for p_idx in range(max(1, passes)):
                    fh.seek(0)
                    rem = sz
                    while rem > 0:
                        blk = min(65536, rem)
                        data = os.urandom(blk) if (p_idx == 0 or passes > 1) else (b"\x00" * blk)
                        fh.write(data)
                        rem -= blk
                    fh.flush()
                    os.fsync(fh.fileno())
        parent = os.path.dirname(path)
        rand_name = "".join(random.choices(string.ascii_lowercase + string.digits, k=14))
        tmp_path = os.path.join(parent, rand_name)
        try:
            os.rename(path, tmp_path)
            os.remove(tmp_path)
        except Exception:
            os.remove(path)
        return True
    except Exception:
        return False


def shred_folder(folder_path: str, passes: int = 1) -> Tuple[int, int]:
    """Recursively shred all files in folder_path and remove empty directories (never follows symlinks/junctions)."""
    if _is_reparse_or_link(folder_path):
        return 0, 0
    ok_cnt, fail_cnt = 0, 0
    for dirpath, _dns, fns in os.walk(folder_path, topdown=False, followlinks=False):
        if _is_reparse_or_link(dirpath):
            continue
        for fn in fns:
            fp = os.path.join(dirpath, fn)
            if _is_reparse_or_link(fp):
                continue
            if shred_file(fp, passes=passes):
                ok_cnt += 1
            else:
                fail_cnt += 1
        try:
            os.rmdir(dirpath)
        except Exception:
            pass
    return ok_cnt, fail_cnt


def wipe_free_space(
    target_dir: str,
    cancel_event: threading.Event,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> int:
    """Overwrite free disk space on target_dir's volume using an exclusively created random temp file."""
    if not os.path.isdir(target_dir) or _is_reparse_or_link(target_dir):
        return 0
    import secrets
    wipe_path = os.path.join(target_dir, f"__cleansweep_wipe_{secrets.token_hex(8)}.tmp")
    written = 0
    try:
        total_free = shutil.disk_usage(target_dir).free
        # Leave 64 MB breathing room so Windows doesn't stall
        target_bytes = max(0, total_free - 64 * 1024 * 1024)
        chunk = b"\x00" * (1024 * 1024)
        with open(wipe_path, "xb") as fh:
            while written < target_bytes and not cancel_event.is_set():
                to_write = min(len(chunk), target_bytes - written)
                fh.write(chunk[:to_write])
                written += to_write
                if progress_cb and (written % (16 * 1024 * 1024) == 0 or written >= target_bytes):
                    progress_cb(written, target_bytes)
        return written
    except Exception:
        return written
    finally:
        try:
            if os.path.exists(wipe_path):
                os.remove(wipe_path)
        except Exception:
            pass


def execute_clean(
    items: List[CleanPreviewItem],
    shred: bool,
    cancel: threading.Event,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> Tuple[int, int, int]:
    """Execute cleaning for previewed items. Returns (deleted_count, skipped_count, bytes_freed)."""
    deleted = 0
    skipped = 0
    freed = 0
    total = len(items)

    for idx, it in enumerate(items, 1):
        if cancel.is_set():
            break
        if progress_cb and (idx % 20 == 0 or idx == total):
            progress_cb(idx, total, it.path)

        if it.action == "System":
            if it.option_id == "sys_recycle":
                su.empty_recycle_bin(0)
                deleted += 1
            elif it.option_id == "sys_clipboard":
                if su._open_clipboard():
                    try:
                        su.user32.EmptyClipboard()
                    finally:
                        su.user32.CloseClipboard()
                deleted += 1
            elif it.option_id == "sys_dns":
                subprocess.run(["ipconfig", "/flushdns"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
                deleted += 1
            continue

        if it.action == "Vacuum":
            ok, saved = vacuum_sqlite(it.path)
            if ok:
                deleted += 1
                freed += saved
            else:
                skipped += 1
            continue

        if it.action == "Delete":
            ok = shred_file(it.path, passes=1) if shred else False
            if not shred:
                try:
                    os.remove(it.path)
                    ok = True
                except Exception:
                    ok = False
            if ok:
                deleted += 1
                freed += it.size
            else:
                skipped += 1

    return deleted, skipped, freed


class CleanSweepPanel(tk.Frame):
    """BleachBit-parity System Cleaner & Privacy Shredder embedded in BlackExplorer."""

    def __init__(
        self,
        master,
        settings: cfg.AppSettings,
        on_save_settings: Callable[[cfg.AppSettings], None],
        on_close: Callable[[], None],
    ) -> None:
        pal = settings.get_palette()
        super().__init__(master, bg=pal["bg_main"], bd=0, highlightthickness=0)
        self.settings = settings
        self.pal = pal
        self.on_save_settings = on_save_settings
        self.on_close = on_close

        self.catalog: List[CleanerOption] = []
        self.opt_vars: Dict[str, tk.BooleanVar] = {}
        self.preview_items: List[CleanPreviewItem] = []
        self._cancel_event = threading.Event()
        self._busy = False
        self._ui_q: "queue.Queue[Callable[[], None]]" = queue.Queue()

        self._build_ui()
        self._reload_catalog()
        self._poll_ui_queue()

    def _poll_ui_queue(self) -> None:
        if not self.winfo_exists():
            return
        for _ in range(16):
            try:
                fn = self._ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass
        self.after(20, self._poll_ui_queue)

    def apply_settings(self, s: cfg.AppSettings) -> None:
        self.settings = s
        self.pal = s.get_palette()
        self.configure(bg=self.pal["bg_main"])

    def _btn(self, parent, text: str, cmd, bg=None, fg=None, padx=9, pady=3) -> tk.Button:
        bg = bg or self.pal["bg_control"]
        fg = fg or self.pal["text_primary"]
        return tk.Button(
            parent, text=text, command=cmd, bg=bg, fg=fg,
            activebackground=self.pal["bg_hover"], activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=padx, pady=pady, font=("Segoe UI", 9), cursor="hand2",
        )

    def _build_ui(self) -> None:
        p = self.pal
        top = tk.Frame(self, bg=p["bg_main"], height=40)
        top.pack(fill="x", padx=10, pady=(6, 4))

        tk.Label(top, text="CLEANSWEEP", bg=p["bg_main"], fg=p["accent"], font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 10))
        self._btn(top, "🔍 Preview", self.run_preview, bg=p["bg_control"], fg=p["accent_bright"], padx=12).pack(side="left", padx=2)
        self._btn(top, "✦ Clean", self.run_clean, bg=p["bg_selected"], fg="#FFFFFF", padx=12).pack(side="left", padx=4)
        self._btn(top, "■ Stop", self.stop_op, fg="#FCA5A5").pack(side="left", padx=2)

        tk.Frame(top, bg=p["border_subtle"], width=1, height=18).pack(side="left", padx=8)
        self.shred_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            top, text="Secure Shred (overwrite)", variable=self.shred_var,
            bg=p["bg_main"], fg=p["text_primary"], selectcolor=p["bg_elevated"],
            activebackground=p["bg_main"], activeforeground="#FFFFFF", font=("Segoe UI", 9),
        ).pack(side="left", padx=4)

        self._btn(top, "Shred Files...", self._shred_files_dlg).pack(side="left", padx=2)
        self._btn(top, "Shred Folder...", self._shred_folder_dlg).pack(side="left", padx=2)
        self._btn(top, "Wipe Free Space...", self._wipe_free_space_dlg).pack(side="left", padx=2)
        self._btn(top, "Exclusions / Custom...", self._exclusions_dlg).pack(side="left", padx=2)
        self._btn(top, "✕ Back to Explorer", self.on_close, fg=p["text_secondary"]).pack(side="right", padx=2)

        self.status_lbl = tk.Label(self, text="Select cleaners on the left and click Preview or Clean.", bg=p["bg_main"], fg=p["text_secondary"], font=("Segoe UI", 9), anchor="w")
        self.status_lbl.pack(fill="x", padx=12, pady=(0, 4))
        tk.Frame(self, bg=p["border_subtle"], height=1).pack(fill="x")

        paned = tk.PanedWindow(self, orient="horizontal", bg=p["border_subtle"], sashwidth=3, bd=0)
        paned.pack(fill="both", expand=True)

        # Left: Categorized Cleaner Checkboxes
        left = tk.Frame(paned, bg=p["bg_main"])
        paned.add(left, minsize=260, width=320)

        preset_bar = tk.Frame(left, bg=p["bg_main"])
        preset_bar.pack(fill="x", padx=8, pady=6)
        self._btn(preset_bar, "Recommended", lambda: self._apply_preset("recommended"), padx=8, pady=2).pack(side="left", padx=2)
        self._btn(preset_bar, "All", lambda: self._apply_preset("all"), padx=8, pady=2).pack(side="left", padx=2)
        self._btn(preset_bar, "None", lambda: self._apply_preset("none"), padx=8, pady=2).pack(side="left", padx=2)

        self.left_canvas = tk.Canvas(left, bg=p["bg_main"], highlightthickness=0, bd=0)
        self.left_canvas.pack(side="left", fill="both", expand=True)
        vsb_l = ttk.Scrollbar(left, orient="vertical", command=self.left_canvas.yview, style="Black.Vertical.TScrollbar")
        self.left_canvas.configure(yscrollcommand=vsb_l.set)
        vsb_l.pack(side="right", fill="y")

        self.left_inner = tk.Frame(self.left_canvas, bg=p["bg_main"])
        self._left_win_id = self.left_canvas.create_window((0, 0), window=self.left_inner, anchor="nw")
        self.left_inner.bind("<Configure>", lambda e: self.left_canvas.configure(scrollregion=self.left_canvas.bbox("all")))
        self.left_canvas.bind("<Configure>", lambda e: self.left_canvas.itemconfigure(self._left_win_id, width=e.width))
        self.left_canvas.bind("<MouseWheel>", lambda e: self.left_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))

        # Right: Preview / Clean Results Table
        right = tk.Frame(paned, bg=p["bg_main"])
        paned.add(right, minsize=400)

        cols = ("action", "size", "path")
        self.res_tree = ttk.Treeview(right, columns=cols, style="Dark.Treeview")
        self.res_tree.heading("#0", text="Cleaner", anchor="w")
        self.res_tree.heading("action", text="Action", anchor="w")
        self.res_tree.heading("size", text="Size", anchor="e")
        self.res_tree.heading("path", text="Target Path", anchor="w")
        self.res_tree.column("#0", width=130, anchor="w")
        self.res_tree.column("action", width=80, anchor="w")
        self.res_tree.column("size", width=95, anchor="e")
        self.res_tree.column("path", width=540, anchor="w")
        vsb_r = ttk.Scrollbar(right, orient="vertical", command=self.res_tree.yview, style="Black.Vertical.TScrollbar")
        self.res_tree.configure(yscrollcommand=vsb_r.set)
        self.res_tree.pack(side="left", fill="both", expand=True)
        vsb_r.pack(side="right", fill="y")

    def _reload_catalog(self) -> None:
        for w in self.left_inner.winfo_children():
            w.destroy()
        self.opt_vars.clear()
        self.catalog = build_cleaner_catalog(self.settings.clean_custom_paths)

        by_cat: Dict[str, List[CleanerOption]] = {}
        for opt in self.catalog:
            by_cat.setdefault(opt.category, []).append(opt)

        p = self.pal
        for cat, items in by_cat.items():
            tk.Label(self.left_inner, text=cat.upper(), bg=p["bg_main"], fg=p["accent"], font=("Segoe UI", 8, "bold"), anchor="w").pack(fill="x", padx=10, pady=(10, 2))
            for opt in items:
                var = tk.BooleanVar(value=opt.default_checked)
                self.opt_vars[opt.id] = var
                cb = tk.Checkbutton(
                    self.left_inner, text=opt.name, variable=var,
                    bg=p["bg_main"], fg=p["text_primary"], selectcolor=p["bg_elevated"],
                    activebackground=p["bg_main"], activeforeground="#FFFFFF",
                    anchor="w", font=("Segoe UI", 9),
                )
                cb.pack(fill="x", padx=14, pady=1)

    def _apply_preset(self, mode: str) -> None:
        for opt in self.catalog:
            if mode == "all":
                self.opt_vars[opt.id].set(True)
            elif mode == "none":
                self.opt_vars[opt.id].set(False)
            else:
                self.opt_vars[opt.id].set(opt.default_checked)

    def _selected_options(self) -> List[CleanerOption]:
        return [o for o in self.catalog if self.opt_vars.get(o.id) and self.opt_vars[o.id].get()]

    def stop_op(self) -> None:
        if self._busy:
            self._cancel_event.set()

    def run_preview(self) -> None:
        if self._busy:
            return
        opts = self._selected_options()
        if not opts:
            self.status_lbl.configure(text="No cleaners selected.")
            return
        self._busy = True
        self._cancel_event = threading.Event()
        self.res_tree.delete(*self.res_tree.get_children())
        self.status_lbl.configure(text="Running dry-run preview...")

        def worker():
            items = preview_cleaners(
                opts,
                self.settings.clean_whitelist,
                self._cancel_event,
                progress_cb=lambda msg: self._ui_q.put(lambda m=msg: self.status_lbl.configure(text=m)),
            )
            self._ui_q.put(lambda: self._on_preview_done(items))

        threading.Thread(target=worker, daemon=True).start()

    def _on_preview_done(self, items: List[CleanPreviewItem]) -> None:
        self._busy = False
        self.preview_items = items
        tot_bytes = sum(x.size for x in items)
        self.res_tree.delete(*self.res_tree.get_children())
        for it in items[:1500]:
            self.res_tree.insert("", "end", text=it.option_id, values=(it.action, ev.format_bytes(it.size) if it.size > 0 else "", it.path))
        cap = " (showing first 1,500)" if len(items) > 1500 else ""
        self.status_lbl.configure(text=f"Preview: {len(items):,} items • {ev.format_bytes(tot_bytes)} recoverable{cap}")

    def run_clean(self) -> None:
        if self._busy:
            return
        opts = self._selected_options()
        if not opts:
            return
        warnings = [f"- {o.category}: {o.name} ({o.warning})" for o in opts if o.warning]
        msg = f"Clean {len(opts)} selected categories?"
        if self.shred_var.get():
            msg += "\n\nSecure Shred is ON: deleted files will be overwritten and unrecoverable."
        if warnings:
            msg += "\n\nWarnings:\n" + "\n".join(warnings[:6])
        if not messagebox.askyesno("Confirm Clean", msg, parent=self):
            return

        self._busy = True
        self._cancel_event = threading.Event()
        shred = self.shred_var.get()
        self.status_lbl.configure(text="Scanning & cleaning...")

        def worker():
            items = preview_cleaners(opts, self.settings.clean_whitelist, self._cancel_event)
            deleted, skipped, freed = execute_clean(
                items,
                shred=shred,
                cancel=self._cancel_event,
                progress_cb=lambda i, tot, p: self._ui_q.put(lambda: self.status_lbl.configure(text=f"Cleaning {i}/{tot}: {p[:70]}")),
            )
            self._ui_q.put(lambda: self._on_clean_done(items, deleted, skipped, freed))

        threading.Thread(target=worker, daemon=True).start()

    def _on_clean_done(self, items: List[CleanPreviewItem], deleted: int, skipped: int, freed: int) -> None:
        self._busy = False
        self.preview_items = items
        self.res_tree.delete(*self.res_tree.get_children())
        for it in items[:1000]:
            self.res_tree.insert("", "end", text=it.option_id, values=(it.action, ev.format_bytes(it.size) if it.size > 0 else "", it.path))
        self.status_lbl.configure(text=f"Cleaned {deleted:,} items • Freed {ev.format_bytes(freed)} • Skipped/locked: {skipped:,}")

    def _shred_files_dlg(self) -> None:
        paths = filedialog.askopenfilenames(parent=self, title="Select Files to Securely Shred")
        if not paths:
            return
        if not messagebox.askyesno("Shred Files", f"Permanently overwrite and shred {len(paths)} file(s)? This cannot be undone.", parent=self):
            return
        ok = sum(1 for p in paths if shred_file(p, passes=1))
        self.status_lbl.configure(text=f"Shredded {ok}/{len(paths)} file(s).")

    def _shred_folder_dlg(self) -> None:
        folder = filedialog.askdirectory(parent=self, title="Select Folder to Securely Shred")
        if not folder:
            return
        if not messagebox.askyesno("Shred Folder", f"Permanently overwrite and shred ALL files in:\n{folder}\n\nThis cannot be undone.", parent=self):
            return
        ok, fail = shred_folder(folder, passes=1)
        self.status_lbl.configure(text=f"Shredded folder: {ok} files removed, {fail} failed.")

    def _wipe_free_space_dlg(self) -> None:
        if self._busy:
            return
        folder = filedialog.askdirectory(parent=self, title="Select Drive or Folder for Free Space Wipe")
        if not folder:
            return
        if not messagebox.askyesno("Wipe Free Space", f"Overwrite unallocated free space on:\n{folder}\n\nClick Stop anytime to cancel safely.", parent=self):
            return
        self._busy = True
        self._cancel_event = threading.Event()
        self.status_lbl.configure(text=f"Wiping free space on {folder}...")

        def worker():
            written = wipe_free_space(
                folder,
                self._cancel_event,
                progress_cb=lambda w, tot: self._ui_q.put(lambda: self.status_lbl.configure(text=f"Wiping free space: {ev.format_bytes(w)} / {ev.format_bytes(tot)}")),
            )
            self._ui_q.put(lambda: (setattr(self, "_busy", False), self.status_lbl.configure(text=f"Free space wipe finished ({ev.format_bytes(written)} overwritten).")))

        threading.Thread(target=worker, daemon=True).start()

    def _exclusions_dlg(self) -> None:
        dlg = tk.Toplevel(self)
        dlg.title("CleanSweep Exclusions & Custom Paths")
        dlg.geometry("540x420")
        dlg.configure(bg=self.pal["bg_main"])
        dlg.transient(self)
        dlg.grab_set()

        p = self.pal
        tk.Label(dlg, text="WHITELIST (NEVER DELETE)", bg=p["bg_main"], fg=p["accent"], font=("Segoe UI", 8, "bold"), anchor="w").pack(fill="x", padx=14, pady=(12, 4))
        wl_box = tk.Listbox(dlg, bg=p["bg_elevated"], fg=p["text_primary"], relief="flat", height=6)
        wl_box.pack(fill="x", padx=14)
        for w in self.settings.clean_whitelist:
            wl_box.insert("end", w)

        wl_btns = tk.Frame(dlg, bg=p["bg_main"])
        wl_btns.pack(fill="x", padx=14, pady=4)
        self._btn(wl_btns, "+ Add Folder", lambda: self._add_list_path(wl_box, self.settings.clean_whitelist)).pack(side="left", padx=(0, 4))
        self._btn(wl_btns, "Remove", lambda: self._rm_list_path(wl_box, self.settings.clean_whitelist)).pack(side="left")

        tk.Label(dlg, text="CUSTOM CLEAN TARGETS", bg=p["bg_main"], fg=p["accent"], font=("Segoe UI", 8, "bold"), anchor="w").pack(fill="x", padx=14, pady=(12, 4))
        cp_box = tk.Listbox(dlg, bg=p["bg_elevated"], fg=p["text_primary"], relief="flat", height=6)
        cp_box.pack(fill="x", padx=14)
        for c in self.settings.clean_custom_paths:
            cp_box.insert("end", c)

        cp_btns = tk.Frame(dlg, bg=p["bg_main"])
        cp_btns.pack(fill="x", padx=14, pady=4)
        self._btn(cp_btns, "+ Add Folder", lambda: self._add_list_path(cp_box, self.settings.clean_custom_paths)).pack(side="left", padx=(0, 4))
        self._btn(cp_btns, "Remove", lambda: self._rm_list_path(cp_box, self.settings.clean_custom_paths)).pack(side="left")

        def save_close():
            self.on_save_settings(self.settings)
            self._reload_catalog()
            dlg.destroy()

        self._btn(dlg, "Done", save_close, bg=p["bg_selected"], fg="#FFFFFF", padx=16).pack(side="right", padx=14, pady=10)

    def _add_list_path(self, lb: tk.Listbox, lst: List[str]) -> None:
        chosen = filedialog.askdirectory(parent=self, title="Select Folder")
        if chosen:
            chosen = os.path.normpath(chosen)
            if chosen not in lst:
                lst.append(chosen)
                lb.insert("end", chosen)

    def _rm_list_path(self, lb: tk.Listbox, lst: List[str]) -> None:
        sel = list(lb.curselection())
        for idx in reversed(sel):
            val = lb.get(idx)
            lb.delete(idx)
            if val in lst:
                lst.remove(val)
