"""DiskLens — Disk Space & Storage Analyzer for BlackExplorer."""

from __future__ import annotations

from collections import defaultdict
import csv
import ctypes
from ctypes import wintypes
import datetime
import hashlib
import heapq
import html
import json
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk
from typing import Callable, Dict, List, Optional, Tuple

import everything_ipc as ev
import shell_utils as su

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetCompressedFileSizeW.restype = wintypes.DWORD


def get_allocated_size(path: str, logical_size: int) -> int:
    """Return actual size on disk via Win32 GetCompressedFileSizeW, rounded to 4KB cluster."""
    try:
        hi = wintypes.DWORD(0)
        lo = kernel32.GetCompressedFileSizeW(path, ctypes.byref(hi))
        if lo == 0xFFFFFFFF and ctypes.get_last_error() != 0:
            return ((logical_size + 4095) // 4096) * 4096 if logical_size > 0 else 0
        val = (hi.value << 32) | lo
        return val
    except Exception:
        return logical_size


EXT_COLORS = {
    ".mp4": "#3B82F6", ".mkv": "#3B82F6", ".avi": "#3B82F6", ".mov": "#3B82F6", ".webm": "#3B82F6",
    ".mp3": "#06B6D4", ".flac": "#06B6D4", ".wav": "#06B6D4", ".ogg": "#06B6D4",
    ".png": "#10B981", ".jpg": "#10B981", ".jpeg": "#10B981", ".webp": "#10B981", ".gif": "#10B981",
    ".zip": "#F59E0B", ".7z": "#F59E0B", ".rar": "#F59E0B", ".tar": "#F59E0B", ".gz": "#F59E0B", ".iso": "#F59E0B",
    ".exe": "#EF4444", ".dll": "#EF4444", ".msi": "#EF4444", ".sys": "#EF4444",
    ".py": "#8B5CF6", ".js": "#8B5CF6", ".ts": "#8B5CF6", ".cs": "#8B5CF6", ".cpp": "#8B5CF6", ".json": "#8B5CF6",
    ".pdf": "#EC4899", ".docx": "#EC4899", ".xlsx": "#EC4899", ".txt": "#EC4899", ".md": "#EC4899",
}
FALLBACK_PALETTE = ["#3B82F6", "#06B6D4", "#8B5CF6", "#10B981", "#F59E0B", "#EC4899", "#6366F1", "#14B8A6"]
EXT_CATEGORY_LEGEND = [
    ("Video", "#3B82F6"),
    ("Audio", "#06B6D4"),
    ("Image", "#10B981"),
    ("Archive", "#F59E0B"),
    ("App/Sys", "#EF4444"),
    ("Code", "#8B5CF6"),
    ("Docs", "#EC4899"),
    ("Other", "#6366F1"),
]
AGE_COLORS = {
    "Today": "#10B981",
    "Last 7 days": "#06B6D4",
    "Last 30 days": "#3B82F6",
    "Last 6 months": "#8B5CF6",
    "Last 1 year": "#A855F7",
    "1 - 3 years": "#F59E0B",
    "> 3 years": "#EF4444",
}


def _heat_color(pct: float) -> str:
    if pct >= 40.0:
        return "#DC2626"
    if pct >= 20.0:
        return "#EA580C"
    if pct >= 10.0:
        return "#D97706"
    if pct >= 4.0:
        return "#059669"
    if pct >= 1.0:
        return "#2563EB"
    return "#4F46E5"


def _age_color_for_mtime(mtime: float, now_ts: float) -> str:
    if mtime <= 0:
        return "#64748B"
    age = max(0.0, now_ts - mtime)
    if age <= 86400:
        return AGE_COLORS["Today"]
    if age <= 7 * 86400:
        return AGE_COLORS["Last 7 days"]
    if age <= 30 * 86400:
        return AGE_COLORS["Last 30 days"]
    if age <= 180 * 86400:
        return AGE_COLORS["Last 6 months"]
    if age <= 365 * 86400:
        return AGE_COLORS["Last 1 year"]
    if age <= 3 * 365 * 86400:
        return AGE_COLORS["1 - 3 years"]
    return AGE_COLORS["> 3 years"]


def _darken_hex(hex_col: str, factor: float = 0.68) -> str:
    h = hex_col.lstrip("#")
    r = max(0, min(255, int(int(h[0:2], 16) * factor)))
    g = max(0, min(255, int(int(h[2:4], 16) * factor)))
    b = max(0, min(255, int(int(h[4:6], 16) * factor)))
    return f"#{r:02X}{g:02X}{b:02X}"


def _node_type_color(node: "ScanNode", idx: int = 0) -> str:
    if not node.is_dir:
        ext = os.path.splitext(node.name)[1].lower()
        return EXT_COLORS.get(ext, FALLBACK_PALETTE[idx % len(FALLBACK_PALETTE)])
    # Color folder by its largest child's category, darkened slightly for hierarchy
    for ch in node.children[:6]:
        if not ch.is_dir:
            ext = os.path.splitext(ch.name)[1].lower()
            if ext in EXT_COLORS:
                return _darken_hex(EXT_COLORS[ext], 0.72)
    return _darken_hex(FALLBACK_PALETTE[idx % len(FALLBACK_PALETTE)], 0.72)


class ScanNode:
    __slots__ = (
        "path", "name", "is_dir", "size", "allocated",
        "file_count", "dir_count", "mtime", "children", "parent", "expanded",
    )

    def __init__(self, path: str, name: str, is_dir: bool, parent: Optional["ScanNode"] = None) -> None:
        self.path = path
        self.name = name
        self.is_dir = is_dir
        self.size = 0
        self.allocated = 0
        self.file_count = 0
        self.dir_count = 0
        self.mtime = 0.0
        self.children: List[ScanNode] = []
        self.parent = parent
        self.expanded = False


class ScanResult:
    def __init__(self, root_node: ScanNode) -> None:
        self.root = root_node
        self.ext_stats: Dict[str, List[int]] = {}  # ext -> [count, size, allocated]
        self.top_files: List[Tuple[int, int, float, str]] = []  # (size, alloc, mtime, path)
        self.age_buckets: List[Tuple[str, int, int]] = []  # (label, count, size)
        self.size_groups: Dict[int, List[str]] = {}
        self.empty_folders: List[str] = []
        self.elapsed_sec: float = 0.0


def scan_directory(
    root_path: str,
    cancel_event: threading.Event,
    progress_cb: Optional[Callable[[int, int, int, str], None]] = None,
) -> ScanResult:
    t0 = time.monotonic()
    root_path = os.path.abspath(root_path)
    root_name = root_path if len(root_path) <= 3 else os.path.basename(root_path)
    root_node = ScanNode(root_path, root_name, True, None)
    root_node.expanded = True

    ext_stats: Dict[str, List[int]] = defaultdict(lambda: [0, 0, 0])
    top_heap: List[Tuple[int, int, float, str]] = []
    size_groups: Dict[int, List[str]] = defaultdict(list)
    empty_folders: List[str] = []

    now_ts = time.time()
    age_defs = [
        ("Today", 86400),
        ("Last 7 days", 7 * 86400),
        ("Last 30 days", 30 * 86400),
        ("Last 6 months", 180 * 86400),
        ("Last 1 year", 365 * 86400),
        ("1 - 3 years", 3 * 365 * 86400),
        ("> 3 years", float("inf")),
    ]
    age_counts = [0] * len(age_defs)
    age_sizes = [0] * len(age_defs)

    counters = [0, 0, 0]  # files, dirs, bytes
    last_report = [0.0]

    def walk_node(node: ScanNode) -> None:
        if cancel_event.is_set():
            return
        counters[1] += 1
        try:
            with os.scandir(node.path) as it:
                entries = list(it)
        except Exception:
            return

        if not entries:
            empty_folders.append(node.path)

        local_files = 0
        local_dirs = 0
        local_size = 0
        local_alloc = 0
        max_mtime = 0.0

        for entry in entries:
            if cancel_event.is_set():
                return
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                st = entry.stat(follow_symlinks=False)
            except Exception:
                continue

            if st.st_mtime > max_mtime:
                max_mtime = st.st_mtime

            if is_dir:
                child = ScanNode(entry.path, entry.name, True, node)
                child.mtime = st.st_mtime
                walk_node(child)
                node.children.append(child)
                local_dirs += 1 + child.dir_count
                local_files += child.file_count
                local_size += child.size
                local_alloc += child.allocated
                if child.mtime > max_mtime:
                    max_mtime = child.mtime
            else:
                sz = st.st_size
                alloc = get_allocated_size(entry.path, sz) if sz > 0 else 0
                fnode = ScanNode(entry.path, entry.name, False, node)
                fnode.size = sz
                fnode.allocated = alloc
                fnode.mtime = st.st_mtime
                fnode.file_count = 1
                node.children.append(fnode)

                local_files += 1
                local_size += sz
                local_alloc += alloc
                counters[0] += 1
                counters[2] += sz

                ext = os.path.splitext(entry.name)[1].lower() or "(no ext)"
                es = ext_stats[ext]
                es[0] += 1
                es[1] += sz
                es[2] += alloc

                if sz > 0:
                    size_groups[sz].append(entry.path)
                    if len(top_heap) < 100:
                        heapq.heappush(top_heap, (sz, alloc, st.st_mtime, entry.path))
                    elif sz > top_heap[0][0]:
                        heapq.heapreplace(top_heap, (sz, alloc, st.st_mtime, entry.path))

                age_sec = max(0.0, now_ts - st.st_mtime)
                for i, (_lbl, limit) in enumerate(age_defs):
                    if age_sec <= limit:
                        age_counts[i] += 1
                        age_sizes[i] += sz
                        break

                if progress_cb and (counters[0] & 255) == 0:
                    now_m = time.monotonic()
                    if now_m - last_report[0] >= 0.12:
                        last_report[0] = now_m
                        progress_cb(counters[0], counters[1], counters[2], node.path)

        node.file_count = local_files
        node.dir_count = local_dirs
        node.size = local_size
        node.allocated = local_alloc
        node.mtime = max_mtime
        node.children.sort(key=lambda c: c.size, reverse=True)

    walk_node(root_node)

    res = ScanResult(root_node)
    res.ext_stats = dict(ext_stats)
    res.top_files = sorted(top_heap, key=lambda x: x[0], reverse=True)
    res.age_buckets = [(age_defs[i][0], age_counts[i], age_sizes[i]) for i in range(len(age_defs))]
    res.size_groups = {k: v for k, v in size_groups.items() if len(v) > 1}
    res.empty_folders = empty_folders
    res.elapsed_sec = time.monotonic() - t0
    return res


def find_duplicates(
    size_groups: Dict[int, List[str]],
    cancel_event: threading.Event,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> List[Tuple[int, str, List[str]]]:
    """3-stage duplicate finder: size -> partial hash -> full SHA-256."""
    candidates = [(sz, paths) for sz, paths in size_groups.items() if len(paths) > 1 and sz > 0]
    candidates.sort(key=lambda x: x[0] * (len(x[1]) - 1), reverse=True)
    total = len(candidates)
    out: List[Tuple[int, str, List[str]]] = []

    def partial_hash(p: str, sz: int) -> str:
        h = hashlib.blake2b(digest_size=16)
        with open(p, "rb") as fh:
            h.update(fh.read(4096))
            if sz > 8192:
                fh.seek(max(0, sz - 4096))
                h.update(fh.read(4096))
        return h.hexdigest()

    def full_hash(p: str) -> str:
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            while True:
                if cancel_event.is_set():
                    return ""
                chunk = fh.read(131072)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()

    for idx, (sz, paths) in enumerate(candidates, 1):
        if cancel_event.is_set():
            break
        if progress_cb and (idx % 10 == 0 or idx == total):
            progress_cb(idx, total)

        p_groups: Dict[str, List[str]] = defaultdict(list)
        for p in paths:
            try:
                p_groups[partial_hash(p, sz)].append(p)
            except Exception:
                pass

        for _ph, sub in p_groups.items():
            if len(sub) < 2:
                continue
            f_groups: Dict[str, List[str]] = defaultdict(list)
            for p in sub:
                try:
                    fh_hex = full_hash(p)
                    if fh_hex:
                        f_groups[fh_hex].append(p)
                except Exception:
                    pass
            for fh_hex, dup_paths in f_groups.items():
                if len(dup_paths) > 1:
                    out.append((sz, fh_hex, dup_paths))

    out.sort(key=lambda x: x[0] * (len(x[2]) - 1), reverse=True)
    return out


def squarify_layout(items: List[Tuple[ScanNode, float]], x: float, y: float, w: float, h: float) -> List[Tuple[ScanNode, float, float, float, float]]:
    """Compute squarified treemap rectangles for (node, area) items."""
    if not items or w <= 2 or h <= 2:
        return []
    total_val = sum(v for _, v in items)
    if total_val <= 0:
        return []

    total_area = w * h
    scaled = [(n, (v / total_val) * total_area) for n, v in items if v > 0]
    rects: List[Tuple[ScanNode, float, float, float, float]] = []

    def worst_ratio(row: List[Tuple[ScanNode, float]], side: float) -> float:
        if not row or side <= 0:
            return float("inf")
        s = sum(a for _, a in row)
        if s <= 0:
            return float("inf")
        rmax = max(a for _, a in row)
        rmin = min(a for _, a in row)
        return max((side * side * rmax) / (s * s), (s * s) / (side * side * rmin))

    def layout_row(row: List[Tuple[ScanNode, float]], rx: float, ry: float, rw: float, rh: float) -> Tuple[float, float, float, float]:
        s = sum(a for _, a in row)
        if rw >= rh:
            col_w = s / rh if rh > 0 else 0
            cy = ry
            for n, a in row:
                ch = a / col_w if col_w > 0 else 0
                rects.append((n, rx, cy, col_w, ch))
                cy += ch
            return rx + col_w, ry, max(0.0, rw - col_w), rh
        else:
            row_h = s / rw if rw > 0 else 0
            cx = rx
            for n, a in row:
                cw = a / row_h if row_h > 0 else 0
                rects.append((n, cx, ry, cw, row_h))
                cx += cw
            return rx, ry + row_h, rw, max(0.0, rh - row_h)

    rx, ry, rw, rh = x, y, w, h
    row: List[Tuple[ScanNode, float]] = []
    for item in scaled:
        side = min(rw, rh)
        if not row or worst_ratio(row + [item], side) <= worst_ratio(row, side):
            row.append(item)
        else:
            rx, ry, rw, rh = layout_row(row, rx, ry, rw, rh)
            row = [item]
    if row:
        layout_row(row, rx, ry, rw, rh)
    return rects


class DiskLensPanel(tk.Frame):
    """Embedded DiskLens Storage Analyzer for BlackExplorer."""

    def __init__(
        self,
        master,
        pal: Dict[str, str],
        on_close: Callable[[], None],
        on_open_in_explorer: Callable[[str], None],
    ) -> None:
        super().__init__(master, bg=pal["bg_main"], bd=0, highlightthickness=0)
        self.pal = pal
        self.on_close = on_close
        self.on_open_in_explorer = on_open_in_explorer

        self.scan_result: Optional[ScanResult] = None
        self.treemap_root: Optional[ScanNode] = None
        self._cancel_event = threading.Event()
        self._scanning = False
        self._dups_cache: Optional[List[Tuple[int, str, List[str]]]] = None
        self._treemap_rects: List[Tuple[ScanNode, float, float, float, float]] = []
        self._hovered_node: Optional[ScanNode] = None
        self._hover_outline_id: Optional[int] = None
        self._tm_color_mode: str = "type"  # "type", "heat", "age"
        self._tm_mode_btns: Dict[str, tk.Button] = {}
        self._active_tab = "Tree & Treemap"
        self._tree_row_nodes: Dict[str, ScanNode] = {}
        self._ui_q: "queue.Queue[Callable[[], None]]" = queue.Queue()

        self._build_ui()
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

    def apply_palette(self, pal: Dict[str, str]) -> None:
        self.pal = pal
        self.configure(bg=pal["bg_main"])
        self._redraw_treemap()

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

        # Top Control Bar
        top = tk.Frame(self, bg=p["bg_main"], height=40)
        top.pack(fill="x", padx=10, pady=(6, 4))

        tk.Label(top, text="DISKLENS ANALYZER", bg=p["bg_main"], fg=p["accent"], font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 10))

        self.path_var = tk.StringVar(value="C:\\")
        self.path_entry = tk.Entry(
            top, textvariable=self.path_var, bg=p["bg_elevated"], fg=p["text_primary"],
            insertbackground=p["accent"], relief="flat", highlightbackground=p["border_hairline"],
            highlightthickness=1, font=("Segoe UI", 9), width=36,
        )
        self.path_entry.pack(side="left", padx=(0, 4), ipady=3)
        self.path_entry.bind("<Return>", lambda e: self.start_scan(self.path_var.get()))

        self._btn(top, "Browse...", self._browse_folder).pack(side="left", padx=2)
        self.btn_scan = self._btn(top, "▶ Scan", lambda: self.start_scan(self.path_var.get()), bg=p["bg_selected"], fg="#FFFFFF", padx=12)
        self.btn_scan.pack(side="left", padx=4)
        self.btn_stop = self._btn(top, "■ Stop", self.stop_scan, fg="#FCA5A5")
        self.btn_stop.pack(side="left", padx=2)

        self.btn_export = self._btn(top, "Export ▾", self._show_export_menu)
        self.btn_export.pack(side="right", padx=2)
        self._btn(top, "✕ Back to Explorer", self.on_close, fg=p["text_secondary"]).pack(side="right", padx=(0, 6))

        # Status / Progress Strip
        self.info_lbl = tk.Label(self, text="Select a drive or folder and click Scan.", bg=p["bg_main"], fg=p["text_secondary"], font=("Segoe UI", 9), anchor="w")
        self.info_lbl.pack(fill="x", padx=12, pady=(0, 4))

        # Sub-View Tabs
        tab_bar = tk.Frame(self, bg=p["bg_main"])
        tab_bar.pack(fill="x", padx=10, pady=(0, 4))
        self._sub_tab_btns: Dict[str, tk.Button] = {}
        for name in ("Tree & Treemap", "Extensions", "Top 100 Files", "File Age", "Duplicates", "Empty Folders"):
            b = self._btn(tab_bar, name, lambda n=name: self._switch_sub_tab(n), bg=p["bg_elevated"], padx=10, pady=4)
            b.pack(side="left", padx=2)
            self._sub_tab_btns[name] = b

        tk.Frame(self, bg=p["border_subtle"], height=1).pack(fill="x")

        # Content Host
        self.host = tk.Frame(self, bg=p["bg_main"])
        self.host.pack(fill="both", expand=True)

        self._configure_tree_style()
        self._build_tree_treemap_view()
        self._build_ext_view()
        self._build_top_files_view()
        self._build_age_view()
        self._build_dups_view()
        self._build_empty_view()
        self._switch_sub_tab("Tree & Treemap")

    def _configure_tree_style(self) -> None:
        style = ttk.Style(self)
        p = self.pal
        style.configure(
            "Dark.Treeview",
            background=p["bg_main"],
            foreground=p["text_primary"],
            fieldbackground=p["bg_main"],
            borderwidth=0,
            rowheight=24,
            font=("Segoe UI", 9),
        )
        style.map("Dark.Treeview", background=[("selected", p["bg_selected"])], foreground=[("selected", p["text_selected"])])
        style.configure(
            "Dark.Treeview.Heading",
            background=p["bg_elevated"],
            foreground=p["text_secondary"],
            borderwidth=0,
            font=("Segoe UI Semibold", 9),
        )

    def _switch_sub_tab(self, name: str) -> None:
        self._active_tab = name
        for k, b in self._sub_tab_btns.items():
            active = k == name
            b.configure(
                bg=self.pal["bg_selected"] if active else self.pal["bg_elevated"],
                fg="#FFFFFF" if active else self.pal["text_secondary"],
            )
        for frame in self.host.winfo_children():
            frame.pack_forget()
        self._views[name].pack(fill="both", expand=True)

    def _browse_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="Select Folder or Drive to Analyze")
        if chosen:
            self.path_var.set(os.path.normpath(chosen))
            self.start_scan(chosen)

    def start_scan(self, target_path: str) -> None:
        if not target_path or not os.path.exists(target_path):
            self.info_lbl.configure(text=f"Path not found: {target_path}")
            return
        self.path_var.set(os.path.abspath(target_path))
        self.stop_scan()
        self._cancel_event = threading.Event()
        self._scanning = True
        self._dups_cache = None
        self.info_lbl.configure(text=f"Scanning {target_path}...")

        def progress(f_cnt: int, d_cnt: int, b_cnt: int, cur: str) -> None:
            self._ui_q.put(lambda: self.info_lbl.configure(
                text=f"Scanning... {f_cnt:,} files, {d_cnt:,} folders ({ev.format_bytes(b_cnt)}) — {cur[:75]}"
            ))

        def worker() -> None:
            res = scan_directory(target_path, self._cancel_event, progress)
            self._ui_q.put(lambda: self._on_scan_complete(res))

        threading.Thread(target=worker, daemon=True).start()

    def stop_scan(self) -> None:
        if self._scanning:
            self._cancel_event.set()
            self._scanning = False

    def _on_scan_complete(self, res: ScanResult) -> None:
        self._scanning = False
        self.scan_result = res
        self.treemap_root = res.root
        cancelled = " (stopped)" if self._cancel_event.is_set() else ""
        self.info_lbl.configure(
            text=f"Scanned {res.root.file_count:,} files in {res.root.dir_count:,} folders  •  "
                 f"Size: {ev.format_bytes(res.root.size)}  •  "
                 f"Allocated: {ev.format_bytes(res.root.allocated)}  •  "
                 f"{res.elapsed_sec:.2f}s{cancelled}"
        )
        self._populate_tree()
        self._redraw_treemap()
        self._populate_extensions()
        self._populate_top_files()
        self._populate_age()
        self._populate_empty()
        self.dup_tree.delete(*self.dup_tree.get_children())
        self.dup_info_lbl.configure(text=f"{len(res.size_groups):,} file-size groups ready for SHA-256 duplicate scan.")

    # ---------------- Views ----------------

    def _build_tree_treemap_view(self) -> None:
        self._views: Dict[str, tk.Frame] = {}
        frame = tk.Frame(self.host, bg=self.pal["bg_main"])
        self._views["Tree & Treemap"] = frame

        paned = tk.PanedWindow(frame, orient="horizontal", bg=self.pal["border_subtle"], sashwidth=3, bd=0)
        paned.pack(fill="both", expand=True)

        left = tk.Frame(paned, bg=self.pal["bg_main"])
        paned.add(left, minsize=420, width=660)

        cols = ("size", "alloc", "pct", "files", "folders", "mod")
        self.dir_tree = ttk.Treeview(left, columns=cols, style="Dark.Treeview", selectmode="browse")
        self._configure_tree_color_tags(self.dir_tree)
        self.dir_tree.heading("#0", text="Name", anchor="w")
        self.dir_tree.heading("size", text="Size", anchor="e")
        self.dir_tree.heading("alloc", text="Allocated", anchor="e")
        self.dir_tree.heading("pct", text="% Parent", anchor="w")
        self.dir_tree.heading("files", text="Files", anchor="e")
        self.dir_tree.heading("folders", text="Folders", anchor="e")
        self.dir_tree.heading("mod", text="Modified", anchor="w")

        self.dir_tree.column("#0", width=260, anchor="w")
        self.dir_tree.column("size", width=85, anchor="e")
        self.dir_tree.column("alloc", width=85, anchor="e")
        self.dir_tree.column("pct", width=110, anchor="w")
        self.dir_tree.column("files", width=65, anchor="e")
        self.dir_tree.column("folders", width=65, anchor="e")
        self.dir_tree.column("mod", width=120, anchor="w")

        vsb = ttk.Scrollbar(left, orient="vertical", command=self.dir_tree.yview, style="Black.Vertical.TScrollbar")
        self.dir_tree.configure(yscrollcommand=vsb.set)
        self.dir_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.dir_tree.bind("<<TreeviewOpen>>", self._on_tree_expand)
        self.dir_tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.dir_tree.bind("<Double-1>", self._on_tree_double_click)
        self.dir_tree.bind("<ButtonRelease-3>", lambda e: self._context_menu_for_tree(e, self.dir_tree))

        # Right: Treemap
        right = tk.Frame(paned, bg=self.pal["bg_main"])
        paned.add(right, minsize=280)

        tm_bar = tk.Frame(right, bg=self.pal["bg_main"])
        tm_bar.pack(fill="x", padx=8, pady=4)
        self.tm_title = tk.Label(tm_bar, text="Treemap", bg=self.pal["bg_main"], fg=self.pal["text_secondary"], font=("Segoe UI Semibold", 9), anchor="w")
        self.tm_title.pack(side="left", fill="x", expand=True)
        self._btn(tm_bar, "↑ Up Level", self._treemap_up, padx=8, pady=2).pack(side="right", padx=(6, 0))
        for mode_id, mode_lbl in (("age", "Age"), ("heat", "Heat"), ("type", "Type")):
            mb = self._btn(tm_bar, mode_lbl, lambda m=mode_id: self._set_treemap_color_mode(m), padx=7, pady=2)
            mb.pack(side="right", padx=2)
            self._tm_mode_btns[mode_id] = mb

        self.tm_canvas = tk.Canvas(right, bg=self.pal["bg_main"], highlightthickness=0, bd=0)
        self.tm_canvas.pack(fill="both", expand=True, padx=6, pady=(0, 2))
        self.tm_canvas.bind("<Configure>", lambda e: self._redraw_treemap())
        self.tm_canvas.bind("<Motion>", self._on_treemap_motion)
        self.tm_canvas.bind("<Leave>", lambda e: self._clear_treemap_hover())
        self.tm_canvas.bind("<Double-1>", self._on_treemap_dblclick)
        self.tm_canvas.bind("<ButtonRelease-3>", self._on_treemap_rclick)

        self.tm_legend = tk.Frame(right, bg=self.pal["bg_main"])
        self.tm_legend.pack(fill="x", padx=8, pady=(0, 6))
        self._update_treemap_mode_ui()

    @staticmethod
    def _configure_tree_color_tags(tree: ttk.Treeview) -> None:
        for col in set(EXT_COLORS.values()) | set(FALLBACK_PALETTE) | set(AGE_COLORS.values()):
            tree.tag_configure(f"col_{col}", foreground=col)
        tree.tag_configure("heat_crit", foreground="#F87171")
        tree.tag_configure("heat_high", foreground="#FBBF24")
        tree.tag_configure("heat_med", foreground="#60A5FA")
        tree.tag_configure("heat_low", foreground="#94A3B8")

    def _set_treemap_color_mode(self, mode: str) -> None:
        self._tm_color_mode = mode
        self._update_treemap_mode_ui()
        self._redraw_treemap()

    def _update_treemap_mode_ui(self) -> None:
        for m, btn in self._tm_mode_btns.items():
            active = m == self._tm_color_mode
            btn.configure(
                bg=self.pal["bg_selected"] if active else self.pal["bg_elevated"],
                fg=self.pal["text_selected"] if active else self.pal["text_secondary"],
                activebackground=self.pal["bg_hover"],
                activeforeground=self.pal["text_primary"],
            )
        if not hasattr(self, "tm_legend"):
            return
        self.tm_legend.configure(bg=self.pal["bg_main"])
        for w in self.tm_legend.winfo_children():
            w.destroy()
        if self._tm_color_mode == "type":
            items = EXT_CATEGORY_LEGEND
        elif self._tm_color_mode == "heat":
            items = [(">=40%", "#DC2626"), ("20-40%", "#EA580C"), ("10-20%", "#D97706"), ("4-10%", "#059669"), ("1-4%", "#2563EB"), ("<1%", "#4F46E5")]
        else:
            items = [("Today", "#10B981"), ("7d", "#06B6D4"), ("30d", "#3B82F6"), ("6mo", "#8B5CF6"), ("1yr", "#A855F7"), ("1-3yr", "#F59E0B"), (">3yr", "#EF4444")]
        for lbl, col in items:
            dot = tk.Label(self.tm_legend, text="■", bg=self.pal["bg_main"], fg=col, font=("Segoe UI", 9))
            dot.pack(side="left", padx=(0, 2))
            tk.Label(self.tm_legend, text=lbl, bg=self.pal["bg_main"], fg=self.pal["text_secondary"], font=("Segoe UI", 8)).pack(side="left", padx=(0, 8))

    def apply_theme(self, pal: Dict[str, str]) -> None:
        self.pal = pal
        self.configure(bg=pal["bg_main"])
        self._configure_tree_style()

        def retheme(w: tk.Widget) -> None:
            for ch in w.winfo_children():
                if isinstance(ch, tk.Frame):
                    h = ch.winfo_reqheight()
                    ch.configure(bg=pal["border_subtle"] if h == 1 else pal["bg_main"])
                    retheme(ch)
                elif isinstance(ch, tk.PanedWindow):
                    ch.configure(bg=pal["border_subtle"])
                    retheme(ch)
                elif isinstance(ch, tk.Label):
                    if ch.master is getattr(self, "tm_legend", None):
                        continue
                    cur_fg = ch.cget("fg")
                    fg = pal["accent_bright"] if cur_fg in ("#3B82F6", "#60A5FA") else pal["text_secondary"]
                    ch.configure(bg=pal["bg_main"], fg=fg)
                elif isinstance(ch, tk.Entry):
                    ch.configure(bg=pal["bg_elevated"], fg=pal["text_primary"], insertbackground=pal["accent"], highlightbackground=pal["border_hairline"])
                elif isinstance(ch, tk.Button):
                    if ch in self._tm_mode_btns.values() or ch in self._sub_tab_btns.values():
                        continue
                    ch.configure(bg=pal["bg_elevated"], fg=pal["text_primary"], activebackground=pal["bg_hover"], activeforeground=pal["text_primary"])
                elif isinstance(ch, tk.Canvas):
                    ch.configure(bg=pal["bg_main"])

        retheme(self)
        self._switch_sub_tab(self._active_tab)
        self._update_treemap_mode_ui()
        self._redraw_treemap()

    def _populate_tree(self) -> None:
        self.dir_tree.delete(*self.dir_tree.get_children())
        self._tree_row_nodes.clear()
        if not self.scan_result:
            return
        root = self.scan_result.root
        iid = self._insert_tree_node("", root, root.size)
        self.dir_tree.item(iid, open=True)
        self._insert_children(iid, root)

    def _pct_bar(self, part: int, whole: int) -> str:
        if whole <= 0:
            return "  0.0%"
        pct = min(100.0, (part / float(whole)) * 100.0)
        blocks = int(round(pct / 10.0))
        return ("█" * blocks + "░" * (10 - blocks)) + f" {pct:4.1f}%"

    def _insert_tree_node(self, parent_iid: str, node: ScanNode, parent_size: int) -> str:
        mod_str = datetime.datetime.fromtimestamp(node.mtime).strftime("%Y-%m-%d %H:%M") if node.mtime > 0 else ""
        pct = (node.size / float(parent_size) * 100.0) if parent_size > 0 else 0.0
        if node.is_dir:
            if pct >= 40.0:
                row_tag = "heat_crit"
            elif pct >= 15.0:
                row_tag = "heat_high"
            elif pct >= 5.0:
                row_tag = "heat_med"
            else:
                row_tag = "heat_low"
        else:
            ext = os.path.splitext(node.name)[1].lower()
            col = EXT_COLORS.get(ext)
            row_tag = f"col_{col}" if col else "heat_low"
        iid = self.dir_tree.insert(
            parent_iid, "end",
            text=("📁 " if node.is_dir else "📄 ") + node.name,
            values=(
                ev.format_bytes(node.size),
                ev.format_bytes(node.allocated),
                self._pct_bar(node.size, parent_size),
                f"{node.file_count:,}" if node.is_dir else "1",
                f"{node.dir_count:,}" if node.is_dir else "",
                mod_str,
            ),
            tags=(row_tag,),
        )
        self._tree_row_nodes[iid] = node
        if node.is_dir and node.children:
            self.dir_tree.insert(iid, "end", text="...")  # lazy placeholder
        return iid

    def _insert_children(self, parent_iid: str, node: ScanNode) -> None:
        for ch in self.dir_tree.get_children(parent_iid):
            if ch not in self._tree_row_nodes:
                self.dir_tree.delete(ch)
        if self.dir_tree.get_children(parent_iid):
            return
        for child in node.children[:250]:
            self._insert_tree_node(parent_iid, child, node.size)

    def _on_tree_expand(self, _e) -> None:
        iid = self.dir_tree.focus()
        node = self._tree_row_nodes.get(iid)
        if node and node.is_dir:
            self._insert_children(iid, node)

    def _on_tree_select(self, _e) -> None:
        sel = self.dir_tree.selection()
        if not sel:
            return
        node = self._tree_row_nodes.get(sel[0])
        if node and node.is_dir and node.children:
            self.treemap_root = node
            self._redraw_treemap()

    def _on_tree_double_click(self, _e) -> None:
        sel = self.dir_tree.selection()
        if not sel:
            return
        node = self._tree_row_nodes.get(sel[0])
        if node and not node.is_dir:
            su.open_item(node.path)

    def _treemap_up(self) -> None:
        if self.treemap_root and self.treemap_root.parent:
            self.treemap_root = self.treemap_root.parent
            self._redraw_treemap()

    def _tile_color(self, node: ScanNode, idx: int, parent_size: int, now_ts: float) -> str:
        if self._tm_color_mode == "heat":
            pct = (node.size / float(parent_size) * 100.0) if parent_size > 0 else 0.0
            return _heat_color(pct)
        if self._tm_color_mode == "age":
            return _age_color_for_mtime(node.mtime, now_ts)
        return _node_type_color(node, idx)

    def _redraw_treemap(self) -> None:
        c = self.tm_canvas
        c.delete("all")
        self._treemap_rects.clear()
        self._hover_outline_id = None
        if not self.treemap_root or not self.treemap_root.children:
            return
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        if w < 20 or h < 20:
            return

        self.tm_title.configure(text=f"Treemap: {self.treemap_root.path} ({ev.format_bytes(self.treemap_root.size)})")
        parent_size = self.treemap_root.size
        now_ts = time.time()
        items = [(ch, float(ch.size)) for ch in self.treemap_root.children[:80] if ch.size > 0]
        rects = squarify_layout(items, 2, 2, w - 4, h - 4)
        self._treemap_rects = rects

        for idx, (node, x, y, rw, rh) in enumerate(rects):
            if rw < 2 or rh < 2:
                continue
            color = self._tile_color(node, idx, parent_size, now_ts)
            c.create_rectangle(x, y, x + rw, y + rh, fill=color, outline="#0A0A0A", width=1)

            # Nested 1-level preview inside large folders for vibrant TreeSize look
            if node.is_dir and node.children and rw >= 96 and rh >= 68:
                hdr_h = 20
                c.create_rectangle(x + 1, y + 1, x + rw - 1, y + hdr_h, fill=_darken_hex(color, 0.78), outline="")
                c.create_text(x + 5, y + 3, text=f"📁 {node.name} ({ev.format_bytes(node.size)})",
                              fill="#FFFFFF", font=("Segoe UI Semibold", 8), anchor="nw", width=max(20, int(rw - 10)))
                sub_items = [(sc, float(sc.size)) for sc in node.children[:24] if sc.size > 0]
                if sub_items:
                    sub_rects = squarify_layout(sub_items, x + 3, y + hdr_h + 2, rw - 6, rh - hdr_h - 5)
                    for s_idx, (s_node, sx, sy, srw, srh) in enumerate(sub_rects):
                        if srw < 2 or srh < 2:
                            continue
                        scol = self._tile_color(s_node, idx + s_idx + 1, node.size, now_ts)
                        c.create_rectangle(sx, sy, sx + srw, sy + srh, fill=scol, outline="#0A0A0A", width=1)
                        if srw > 46 and srh > 18:
                            c.create_text(sx + 3, sy + 2, text=s_node.name, fill="#FFFFFF",
                                          font=("Segoe UI", 7), anchor="nw", width=max(16, int(srw - 6)))
            elif rw > 48 and rh > 22:
                lbl = f"{node.name}\n{ev.format_bytes(node.size)}" if rh > 38 else node.name
                c.create_text(x + 5, y + 4, text=lbl, fill="#FFFFFF", font=("Segoe UI", 8), anchor="nw", width=max(20, int(rw - 10)))

    def _clear_treemap_hover(self) -> None:
        self._hovered_node = None
        if self._hover_outline_id is not None:
            self.tm_canvas.delete(self._hover_outline_id)
            self._hover_outline_id = None

    def _node_at_treemap(self, x: int, y: int) -> Optional[ScanNode]:
        for node, rx, ry, rw, rh in self._treemap_rects:
            if rx <= x <= rx + rw and ry <= y <= ry + rh:
                return node
        return None

    def _on_treemap_motion(self, event) -> None:
        node = self._node_at_treemap(event.x, event.y)
        if node is not self._hovered_node:
            self._hovered_node = node
            if self._hover_outline_id is not None:
                self.tm_canvas.delete(self._hover_outline_id)
                self._hover_outline_id = None
            if node and self.treemap_root:
                for r_node, rx, ry, rw, rh in self._treemap_rects:
                    if r_node is node:
                        self._hover_outline_id = self.tm_canvas.create_rectangle(
                            rx, ry, rx + rw, ry + rh, outline="#FFFFFF", width=2
                        )
                        break
                pct = (node.size / float(self.treemap_root.size) * 100.0) if self.treemap_root.size else 0.0
                self.info_lbl.configure(text=f"{node.path}  •  {ev.format_bytes(node.size)} ({pct:.1f}%)")

    def _on_treemap_dblclick(self, event) -> None:
        node = self._node_at_treemap(event.x, event.y)
        if not node:
            return
        if node.is_dir and node.children:
            self.treemap_root = node
            self._redraw_treemap()
        elif not node.is_dir:
            su.open_item(node.path)

    def _on_treemap_rclick(self, event) -> None:
        node = self._node_at_treemap(event.x, event.y)
        if node:
            self._popup_path_menu(event.x_root, event.y_root, [node.path])

    # ---------------- Extensions View ----------------

    def _build_ext_view(self) -> None:
        frame = tk.Frame(self.host, bg=self.pal["bg_main"])
        self._views["Extensions"] = frame
        cols = ("count", "size", "alloc", "pct")
        self.ext_tree = ttk.Treeview(frame, columns=cols, style="Dark.Treeview")
        self._configure_tree_color_tags(self.ext_tree)
        for cid, txt, w, anc in [("#0", "Extension", 160, "w"), ("count", "Files", 90, "e"), ("size", "Size", 110, "e"), ("alloc", "Allocated", 110, "e"), ("pct", "% of Total", 160, "w")]:
            self.ext_tree.heading(cid, text=txt, anchor=anc)
            self.ext_tree.column(cid, width=w, anchor=anc)
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.ext_tree.yview, style="Black.Vertical.TScrollbar")
        self.ext_tree.configure(yscrollcommand=vsb.set)
        self.ext_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

    def _populate_extensions(self) -> None:
        self.ext_tree.delete(*self.ext_tree.get_children())
        if not self.scan_result:
            return
        tot = self.scan_result.root.size
        rows = sorted(self.scan_result.ext_stats.items(), key=lambda kv: kv[1][1], reverse=True)
        for idx, (ext, (cnt, sz, alloc)) in enumerate(rows[:300]):
            col = EXT_COLORS.get(ext.lower(), FALLBACK_PALETTE[idx % len(FALLBACK_PALETTE)])
            self.ext_tree.insert("", "end", text=ext, values=(f"{cnt:,}", ev.format_bytes(sz), ev.format_bytes(alloc), self._pct_bar(sz, tot)), tags=(f"col_{col}",))

    # ---------------- Top 100 Files View ----------------

    def _build_top_files_view(self) -> None:
        frame = tk.Frame(self.host, bg=self.pal["bg_main"])
        self._views["Top 100 Files"] = frame
        cols = ("size", "alloc", "mod", "path")
        self.top_tree = ttk.Treeview(frame, columns=cols, style="Dark.Treeview")
        self._configure_tree_color_tags(self.top_tree)
        for cid, txt, w, anc in [("#0", "File Name", 240, "w"), ("size", "Size", 100, "e"), ("alloc", "Allocated", 100, "e"), ("mod", "Modified", 140, "w"), ("path", "Full Path", 480, "w")]:
            self.top_tree.heading(cid, text=txt, anchor=anc)
            self.top_tree.column(cid, width=w, anchor=anc)
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.top_tree.yview, style="Black.Vertical.TScrollbar")
        self.top_tree.configure(yscrollcommand=vsb.set)
        self.top_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.top_tree.bind("<Double-1>", lambda e: self._open_selected_path_tree(self.top_tree, path_col=3))
        self.top_tree.bind("<ButtonRelease-3>", lambda e: self._context_menu_path_tree(e, self.top_tree, path_col=3))

    def _populate_top_files(self) -> None:
        self.top_tree.delete(*self.top_tree.get_children())
        if not self.scan_result:
            return
        for sz, alloc, mt, p in self.scan_result.top_files:
            mstr = datetime.datetime.fromtimestamp(mt).strftime("%Y-%m-%d %H:%M") if mt else ""
            ext = os.path.splitext(p)[1].lower()
            col = EXT_COLORS.get(ext)
            tags = (f"col_{col}",) if col else ("heat_high",)
            self.top_tree.insert("", "end", text=os.path.basename(p), values=(ev.format_bytes(sz), ev.format_bytes(alloc), mstr, p), tags=tags)

    # ---------------- File Age View ----------------

    def _build_age_view(self) -> None:
        frame = tk.Frame(self.host, bg=self.pal["bg_main"])
        self._views["File Age"] = frame
        cols = ("count", "size", "pct")
        self.age_tree = ttk.Treeview(frame, columns=cols, style="Dark.Treeview")
        self._configure_tree_color_tags(self.age_tree)
        for cid, txt, w, anc in [("#0", "Age Bucket", 180, "w"), ("count", "Files", 100, "e"), ("size", "Total Size", 120, "e"), ("pct", "% of Total", 200, "w")]:
            self.age_tree.heading(cid, text=txt, anchor=anc)
            self.age_tree.column(cid, width=w, anchor=anc)
        self.age_tree.pack(fill="both", expand=True)

    def _populate_age(self) -> None:
        self.age_tree.delete(*self.age_tree.get_children())
        if not self.scan_result:
            return
        tot = self.scan_result.root.size
        for lbl, cnt, sz in self.scan_result.age_buckets:
            col = AGE_COLORS.get(lbl, "#94A3B8")
            self.age_tree.insert("", "end", text=lbl, values=(f"{cnt:,}", ev.format_bytes(sz), self._pct_bar(sz, tot)), tags=(f"col_{col}",))

    # ---------------- Duplicates View ----------------

    def _build_dups_view(self) -> None:
        frame = tk.Frame(self.host, bg=self.pal["bg_main"])
        self._views["Duplicates"] = frame
        bar = tk.Frame(frame, bg=self.pal["bg_main"])
        bar.pack(fill="x", padx=8, pady=6)
        self._btn(bar, "🔍 Find Duplicates (SHA-256)", self._run_dup_scan, bg=self.pal["bg_selected"], fg="#FFFFFF").pack(side="left", padx=(0, 8))
        self._btn(bar, "Select All But Oldest", lambda: self._select_dup_copies(keep="oldest")).pack(side="left", padx=2)
        self._btn(bar, "Select All But Newest", lambda: self._select_dup_copies(keep="newest")).pack(side="left", padx=2)
        self._btn(bar, "Delete Selected (Recycle Bin)", self._delete_selected_dups, fg="#FCA5A5").pack(side="right")
        self.dup_info_lbl = tk.Label(bar, text="Scan a folder first, then click Find Duplicates.", bg=self.pal["bg_main"], fg=self.pal["text_secondary"], font=("Segoe UI", 9))
        self.dup_info_lbl.pack(side="left", padx=10)

        cols = ("size", "hash", "path")
        self.dup_tree = ttk.Treeview(frame, columns=cols, style="Dark.Treeview", selectmode="extended")
        for cid, txt, w, anc in [("#0", "Group / File", 240, "w"), ("size", "Size", 95, "e"), ("hash", "SHA-256", 130, "w"), ("path", "Full Path", 500, "w")]:
            self.dup_tree.heading(cid, text=txt, anchor=anc)
            self.dup_tree.column(cid, width=w, anchor=anc)
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.dup_tree.yview, style="Black.Vertical.TScrollbar")
        self.dup_tree.configure(yscrollcommand=vsb.set)
        self.dup_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.dup_tree.bind("<ButtonRelease-3>", lambda e: self._context_menu_path_tree(e, self.dup_tree, path_col=2))

    def _run_dup_scan(self) -> None:
        if not self.scan_result:
            return
        self.dup_info_lbl.configure(text="Hashing candidate duplicates...")
        cancel = threading.Event()
        sg = self.scan_result.size_groups

        def worker():
            dups = find_duplicates(sg, cancel)
            self._ui_q.put(lambda: self._populate_dups(dups))

        threading.Thread(target=worker, daemon=True).start()

    def _populate_dups(self, dups: List[Tuple[int, str, List[str]]]) -> None:
        self._dups_cache = dups
        self.dup_tree.delete(*self.dup_tree.get_children())
        wasted = sum(sz * (len(ps) - 1) for sz, _h, ps in dups)
        self.dup_info_lbl.configure(text=f"Found {len(dups):,} duplicate groups  •  Wasted space: {ev.format_bytes(wasted)}")
        for idx, (sz, hhex, paths) in enumerate(dups[:300], 1):
            gid = self.dup_tree.insert("", "end", text=f"Group {idx} ({len(paths)} copies)", values=(ev.format_bytes(sz), hhex[:12], ""), open=True)
            for p in paths:
                self.dup_tree.insert(gid, "end", text=os.path.basename(p), values=(ev.format_bytes(sz), hhex[:12], p))

    def _select_dup_copies(self, keep: str) -> None:
        to_select = []
        for gid in self.dup_tree.get_children():
            children = list(self.dup_tree.get_children(gid))
            if len(children) < 2:
                continue
            with_mt = []
            for cid in children:
                p = self.dup_tree.item(cid, "values")[2]
                try:
                    mt = os.path.getmtime(p)
                except Exception:
                    mt = 0.0
                with_mt.append((mt, cid))
            with_mt.sort(key=lambda x: x[0], reverse=(keep == "newest"))
            for _mt, cid in with_mt[1:]:
                to_select.append(cid)
        self.dup_tree.selection_set(to_select)

    def _delete_selected_dups(self) -> None:
        paths = []
        for cid in self.dup_tree.selection():
            vals = self.dup_tree.item(cid, "values")
            if len(vals) >= 3 and vals[2] and os.path.exists(vals[2]):
                paths.append(vals[2])
        if not paths:
            return
        ok, _err = su.delete_to_recycle_bin(paths)
        if ok:
            for cid in self.dup_tree.selection():
                if self.dup_tree.parent(cid):
                    self.dup_tree.delete(cid)

    # ---------------- Empty Folders View ----------------

    def _build_empty_view(self) -> None:
        frame = tk.Frame(self.host, bg=self.pal["bg_main"])
        self._views["Empty Folders"] = frame
        bar = tk.Frame(frame, bg=self.pal["bg_main"])
        bar.pack(fill="x", padx=8, pady=6)
        self._btn(bar, "Delete Selected (Recycle Bin)", self._delete_selected_empty, fg="#FCA5A5").pack(side="left", padx=2)
        self.empty_info_lbl = tk.Label(bar, text="", bg=self.pal["bg_main"], fg=self.pal["text_secondary"], font=("Segoe UI", 9))
        self.empty_info_lbl.pack(side="left", padx=10)

        self.empty_tree = ttk.Treeview(frame, columns=("path",), style="Dark.Treeview", selectmode="extended")
        self.empty_tree.heading("#0", text="Folder Name", anchor="w")
        self.empty_tree.heading("path", text="Full Path", anchor="w")
        self.empty_tree.column("#0", width=220, anchor="w")
        self.empty_tree.column("path", width=650, anchor="w")
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.empty_tree.yview, style="Black.Vertical.TScrollbar")
        self.empty_tree.configure(yscrollcommand=vsb.set)
        self.empty_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

    def _populate_empty(self) -> None:
        self.empty_tree.delete(*self.empty_tree.get_children())
        if not self.scan_result:
            return
        self.empty_info_lbl.configure(text=f"{len(self.scan_result.empty_folders):,} empty folders found")
        for p in self.scan_result.empty_folders[:1000]:
            self.empty_tree.insert("", "end", text=os.path.basename(p) or p, values=(p,))

    def _delete_selected_empty(self) -> None:
        paths = [self.empty_tree.item(cid, "values")[0] for cid in self.empty_tree.selection() if self.empty_tree.item(cid, "values")]
        if paths:
            ok, _ = su.delete_to_recycle_bin(paths)
            if ok:
                for cid in self.empty_tree.selection():
                    self.empty_tree.delete(cid)

    # ---------------- Context Menus & Export ----------------

    def _open_selected_path_tree(self, tree: ttk.Treeview, path_col: int) -> None:
        sel = tree.selection()
        if not sel:
            return
        vals = tree.item(sel[0], "values")
        if len(vals) > path_col and vals[path_col]:
            su.open_item(vals[path_col])

    def _context_menu_for_tree(self, event, tree: ttk.Treeview) -> None:
        iid = tree.identify_row(event.y)
        if iid:
            tree.selection_set(iid)
        node = self._tree_row_nodes.get(iid)
        if node:
            self._popup_path_menu(event.x_root, event.y_root, [node.path])

    def _context_menu_path_tree(self, event, tree: ttk.Treeview, path_col: int) -> None:
        iid = tree.identify_row(event.y)
        if iid and iid not in tree.selection():
            tree.selection_set(iid)
        paths = []
        for sid in tree.selection():
            vals = tree.item(sid, "values")
            if len(vals) > path_col and vals[path_col]:
                paths.append(vals[path_col])
        if paths:
            self._popup_path_menu(event.x_root, event.y_root, paths)

    def _popup_path_menu(self, x: int, y: int, paths: List[str]) -> None:
        p = paths[0]
        m = tk.Menu(self, tearoff=0, bg="#080808", fg=self.pal["text_primary"], activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", bd=1, relief="solid", font=("Segoe UI", 9))
        m.add_command(label="Open", command=lambda: su.open_item(p))
        if os.path.isdir(p):
            m.add_command(label="Open in BlackExplorer", command=lambda: self.on_open_in_explorer(p))
        m.add_command(label="Reveal in Windows Explorer", command=lambda: su.reveal_in_explorer(p))
        m.add_command(label="Copy Full Path", command=lambda: (self.clipboard_clear(), self.clipboard_append("\r\n".join(paths))))
        m.add_separator()
        m.add_command(label="Delete (Recycle Bin)", command=lambda: su.delete_to_recycle_bin(paths))
        m.add_command(label="Properties", command=lambda: su.show_properties(p))
        m.tk_popup(x, y)

    def _show_export_menu(self) -> None:
        if not self.scan_result:
            return
        m = tk.Menu(self, tearoff=0, bg="#080808", fg=self.pal["text_primary"], activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF", bd=1, relief="solid", font=("Segoe UI", 9))
        m.add_command(label="Export CSV...", command=lambda: self._export("csv"))
        m.add_command(label="Export JSON...", command=lambda: self._export("json"))
        m.add_command(label="Export HTML Report...", command=lambda: self._export("html"))
        m.tk_popup(self.btn_export.winfo_rootx(), self.btn_export.winfo_rooty() + self.btn_export.winfo_height() + 2)

    def _export(self, fmt: str) -> None:
        if not self.scan_result:
            return
        ext_map = {"csv": ".csv", "json": ".json", "html": ".html"}
        dst = filedialog.asksaveasfilename(parent=self, defaultextension=ext_map[fmt], initialfile=f"DiskLens_Report{ext_map[fmt]}")
        if not dst:
            return
        root = self.scan_result.root
        if fmt == "csv":
            def safe_csv(val: object) -> object:
                if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
                    return "'" + val
                return val

            with open(dst, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["Path", "Type", "SizeBytes", "AllocatedBytes", "Files", "Folders"])
                def dump(n: ScanNode):
                    w.writerow([safe_csv(n.path), "Folder" if n.is_dir else "File", n.size, n.allocated, n.file_count, n.dir_count])
                    for c in n.children:
                        if c.is_dir:
                            dump(c)
                dump(root)
        elif fmt == "json":
            def to_dict(n: ScanNode, depth: int = 0) -> dict:
                d = {"name": n.name, "path": n.path, "size": n.size, "allocated": n.allocated, "files": n.file_count, "folders": n.dir_count}
                if n.is_dir and depth < 4:
                    d["children"] = [to_dict(c, depth + 1) for c in n.children[:100]]
                return d
            with open(dst, "w", encoding="utf-8") as fh:
                json.dump(to_dict(root), fh, indent=2)
        elif fmt == "html":
            rows_html = "\n".join(
                f"<tr><td>{html.escape(c.path)}</td><td>{ev.format_bytes(c.size)}</td><td>{ev.format_bytes(c.allocated)}</td><td>{c.file_count:,}</td></tr>"
                for c in root.children[:200]
            )
            doc = f"""<!doctype html><html><head><meta charset="utf-8"><title>BlackExplorer DiskLens Report</title>
<style>body{{background:#000;color:#eee;font-family:Segoe UI,sans-serif;padding:20px}}table{{border-collapse:collapse;width:100%}}th,td{{border-bottom:1px solid #222;padding:8px;text-align:left}}</style>
</head><body><h2>DiskLens Report: {html.escape(root.path)}</h2><p>Total: {ev.format_bytes(root.size)} ({root.file_count:,} files)</p>
<table><tr><th>Path</th><th>Size</th><th>Allocated</th><th>Files</th></tr>{rows_html}</table></body></html>"""
            with open(dst, "w", encoding="utf-8") as fh:
                fh.write(doc)
        self.info_lbl.configure(text=f"Exported report to {dst}")
