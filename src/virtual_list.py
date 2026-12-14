"""High-performance virtualized file view widget for BlackExplorer.

Supports Windows Explorer view modes (Details, List, Tiles, Small/Medium/Large/Extra Large Icons),
viewport paging for 1M+ Everything results, async Shell thumbnails, marquee selection,
type-ahead jump, column resizing/toggling, checkboxes, cut dimming, and drag-and-drop.
"""

from __future__ import annotations

from collections import OrderedDict
import datetime
import io
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable, Dict, List, Optional, Set, Tuple

import everything_ipc as ev
import settings as cfg
import shell_utils as su

BG_BLACK = "#000000"
BG_HEADER = "#000000"
BG_HEADER_HOVER = "#0D0D0D"
BG_ROW_HOVER = "#0B0D13"
BG_SELECTED = "#10233F"
BORDER_SUBTLE = "#191919"
TEXT_PRIMARY = "#F5F5F5"
TEXT_SECONDARY = "#8C8C8C"
TEXT_MUTED = "#555555"
ACCENT_BLUE = "#3B82F6"

VIEW_MODES = [
    ("extra_large_icons", "Extra Large Icons"),
    ("large_icons", "Large Icons"),
    ("medium_icons", "Medium Icons"),
    ("small_icons", "Small Icons"),
    ("tiles", "Tiles"),
    ("list", "List"),
    ("details", "Details"),
]

GRID_SPECS: Dict[str, Tuple[int, int, int]] = {
    # mode: (cell_w, cell_h, icon_px)
    "extra_large_icons": (196, 206, 152),
    "large_icons": (132, 146, 96),
    "medium_icons": (104, 108, 48),
    "small_icons": (176, 30, 20),
    "tiles": (240, 62, 40),
    "list": (240, 26, 16),
}


class VirtualFileList(tk.Frame):
    """60fps virtualized file table & icon/tile grid supporting 1M+ Everything results."""

    ROW_H = 27
    HEADER_H = 28
    PAGE_SIZE = 200
    MAX_CACHED_PAGES = 30
    MAX_THUMB_CACHE = 400

    def __init__(
        self,
        master,
        on_open: Callable[[ev.FileItem], None],
        on_selection_changed: Callable[[List[ev.FileItem]], None],
        on_context_menu: Callable[[tk.Event, List[ev.FileItem]], None],
        on_sort: Callable[[int], None],
        on_fetch_page: Callable[[int, int, Callable[[int, List[ev.FileItem]], None]], None],
        on_view_mode_changed: Optional[Callable[[str], None]] = None,
        on_columns_changed: Optional[Callable[[Dict[str, bool], Dict[str, int]], None]] = None,
        on_drop_items: Optional[Callable[[List[str], str, bool], None]] = None,
        on_global_drag_drop: Optional[Callable[[List[str], int, int, bool], None]] = None,
    ) -> None:
        super().__init__(master, bg=BG_BLACK, bd=0, highlightthickness=0)

        self.on_open = on_open
        self.on_selection_changed = on_selection_changed
        self.on_context_menu = on_context_menu
        self.on_sort = on_sort
        self.on_fetch_page = on_fetch_page
        self.on_view_mode_changed = on_view_mode_changed
        self.on_columns_changed = on_columns_changed
        self.on_drop_items = on_drop_items
        self.on_global_drag_drop = on_global_drag_drop

        # Columns: [key, title, width, align, sort_field_or_None, visible]
        self.columns = [
            ["name", "Name", 300, "w", ev.SORT_NAME, True],
            ["path", "Path", 310, "w", ev.SORT_PATH, True],
            ["size", "Size", 95, "e", ev.SORT_SIZE, True],
            ["type", "Type", 95, "w", ev.SORT_EXTENSION, True],
            ["modified", "Date Modified", 138, "w", ev.SORT_DATE_MODIFIED, True],
            ["attr", "Attr", 52, "w", None, True],
        ]

        self.pal: Dict[str, str] = cfg.AppSettings().get_palette()
        self.view_mode = "details"
        self.row_h = self.ROW_H
        self.alternating_rows = False
        self.show_gridlines = False
        self.show_extensions = True
        self.show_checkboxes = False
        self.date_format = "YYYY-MM-DD"
        self.single_click_open = False
        self.resolve_exe_icons = True

        self.font_main = tkfont.Font(family="Segoe UI", size=10)
        self.font_sub = tkfont.Font(family="Segoe UI", size=9)
        self.font_mono = tkfont.Font(family="Consolas", size=9)
        self.font_hdr = tkfont.Font(family="Segoe UI Semibold", size=9)

        self.total_count = 0
        self.local_items: Optional[List[ev.FileItem]] = None
        self.pages: "OrderedDict[int, List[ev.FileItem]]" = OrderedDict()
        self.pending_pages: Set[int] = set()
        self.query_gen = 0

        self.top_row_float = 0.0
        self.x_offset = 0
        self.selected_indices: Set[int] = set()
        self.anchor_index: Optional[int] = None
        self.focus_index: Optional[int] = None
        self.hover_row: Optional[int] = None
        self.hover_header_col: Optional[str] = None
        self.cut_paths: Set[str] = set()

        self.sort_field = ev.SORT_NAME
        self.sort_desc = False

        self._resize_col: Optional[list] = None
        self._resize_start_x = 0
        self._resize_start_w = 0
        self._redraw_pending = False
        self._empty_text = ""

        # Marquee / Drag-drop state
        self._press_x = 0
        self._press_y = 0
        self._marquee_active = False
        self._marquee_rect: Optional[Tuple[int, int, int, int]] = None
        self._drag_move_active = False
        self._drop_target_idx: Optional[int] = None
        self._click_on_checkbox = False

        # Type-ahead quick jump
        self._type_buf = ""
        self._type_last_ts = 0.0

        # Async background exact icon + thumbnail loaders
        self._icon_req_q: "queue.Queue[Tuple[str, str]]" = queue.Queue(maxsize=256)
        self._icon_queued_keys: Set[str] = set()
        self._icon_done_q: "queue.Queue[Tuple[str, bytes]]" = queue.Queue()

        self._thumb_req_q: "queue.Queue[Tuple[str, int]]" = queue.Queue(maxsize=256)
        self._thumb_queued_keys: Set[Tuple[str, int]] = set()
        self._thumb_done_q: "queue.Queue[Tuple[str, int, bytes]]" = queue.Queue()
        self._thumb_cache: "OrderedDict[Tuple[str, int], tk.PhotoImage]" = OrderedDict()

        self._page_done_q: "queue.Queue[Tuple[int, int, List[ev.FileItem]]]" = queue.Queue()
        self._stop_threads = False
        threading.Thread(target=self._icon_worker, daemon=True).start()
        threading.Thread(target=self._thumb_worker, daemon=True).start()

        self._build_widgets()
        self._poll_async_results()

    def _build_widgets(self) -> None:
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self.header_canvas = tk.Canvas(
            self,
            height=self.HEADER_H,
            bg=BG_HEADER,
            highlightthickness=0,
            bd=0,
        )
        self.header_canvas.grid(row=0, column=0, sticky="ew")

        self.body_canvas = tk.Canvas(
            self,
            bg=BG_BLACK,
            highlightthickness=0,
            bd=0,
            takefocus=1,
        )
        self.body_canvas.grid(row=1, column=0, sticky="nsew")

        self.vsb = ttk.Scrollbar(
            self,
            orient="vertical",
            command=self._on_vsb,
            style="Black.Vertical.TScrollbar",
        )
        self.vsb.grid(row=0, column=1, rowspan=2, sticky="ns")

        self.hsb = ttk.Scrollbar(
            self,
            orient="horizontal",
            command=self._on_hsb,
            style="Black.Horizontal.TScrollbar",
        )
        self.hsb.grid(row=2, column=0, sticky="ew")

        # Header bindings
        self.header_canvas.bind("<Configure>", lambda e: self._schedule_redraw())
        self.header_canvas.bind("<Motion>", self._on_header_motion)
        self.header_canvas.bind("<Leave>", self._on_header_leave)
        self.header_canvas.bind("<ButtonPress-1>", self._on_header_press)
        self.header_canvas.bind("<B1-Motion>", self._on_header_drag)
        self.header_canvas.bind("<ButtonRelease-1>", self._on_header_release)
        self.header_canvas.bind("<ButtonRelease-3>", self._on_header_right_click)

        # Body bindings
        self.body_canvas.bind("<Configure>", lambda e: self._schedule_redraw())
        self.body_canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.body_canvas.bind("<Motion>", self._on_body_motion)
        self.body_canvas.bind("<Leave>", self._on_body_leave)
        self.body_canvas.bind("<ButtonPress-1>", self._on_body_click)
        self.body_canvas.bind("<B1-Motion>", self._on_body_drag)
        self.body_canvas.bind("<ButtonRelease-1>", self._on_body_release)
        self.body_canvas.bind("<Double-Button-1>", self._on_body_double_click)
        self.body_canvas.bind("<ButtonRelease-3>", self._on_body_right_click)
        self.body_canvas.bind("<Up>", lambda e: self._move_selection_dir(0, -1, e.state))
        self.body_canvas.bind("<Down>", lambda e: self._move_selection_dir(0, 1, e.state))
        self.body_canvas.bind("<Left>", lambda e: self._move_selection_dir(-1, 0, e.state))
        self.body_canvas.bind("<Right>", lambda e: self._move_selection_dir(1, 0, e.state))
        self.body_canvas.bind("<Prior>", lambda e: self._move_selection(-max(1, self._visible_rows() - 1), e.state))
        self.body_canvas.bind("<Next>", lambda e: self._move_selection(max(1, self._visible_rows() - 1), e.state))
        self.body_canvas.bind("<Home>", lambda e: self._jump_to(0, e.state))
        self.body_canvas.bind("<End>", lambda e: self._jump_to(max(0, self.total_count - 1), e.state))
        self.body_canvas.bind("<Control-a>", self._select_all_loaded)
        self.body_canvas.bind("<Escape>", lambda e: self._clear_selection_key())
        self.body_canvas.bind("<Return>", lambda e: self._open_focused())
        self.body_canvas.bind("<KeyPress>", self._on_key_typeahead)

    def destroy(self) -> None:
        self._stop_threads = True
        try:
            self._icon_req_q.put_nowait(("", ""))
            self._thumb_req_q.put_nowait(("", 0))
        except Exception:
            pass
        super().destroy()

    # ---------------- Data & View API ----------------

    def set_view_mode(self, mode: str) -> None:
        if mode not in GRID_SPECS and mode != "details":
            mode = "details"
        if mode == self.view_mode:
            return
        self.view_mode = mode
        self.top_row_float = 0.0
        self.x_offset = 0
        if mode == "details":
            self.header_canvas.grid()
        else:
            self.header_canvas.grid_remove()
        self._schedule_redraw()

    def set_cut_paths(self, paths: Set[str]) -> None:
        self.cut_paths = paths
        self._schedule_redraw()

    def set_local_data(self, items: List[ev.FileItem], sort_field: int, sort_desc: bool, empty_text: str = "") -> None:
        self.query_gen += 1
        self.local_items = items
        self.pages.clear()
        self.pending_pages.clear()
        self.total_count = len(items)
        self.top_row_float = 0.0
        self.selected_indices.clear()
        self.anchor_index = None
        self.focus_index = None
        self.sort_field = sort_field
        self.sort_desc = sort_desc
        self._empty_text = empty_text
        self._schedule_redraw()

    def set_virtual_data(
        self,
        total_count: int,
        first_page_items: List[ev.FileItem],
        sort_field: int,
        sort_desc: bool,
        empty_text: str = "",
    ) -> None:
        self.query_gen += 1
        self.local_items = None
        self.pages.clear()
        self.pending_pages.clear()
        self.total_count = total_count
        if first_page_items:
            self.pages[0] = first_page_items
        self.top_row_float = 0.0
        self.selected_indices.clear()
        self.anchor_index = None
        self.focus_index = None
        self.sort_field = sort_field
        self.sort_desc = sort_desc
        self._empty_text = empty_text
        self._schedule_redraw()

    def get_item(self, idx: int) -> Optional[ev.FileItem]:
        if idx < 0 or idx >= self.total_count:
            return None
        if self.local_items is not None:
            return self.local_items[idx] if idx < len(self.local_items) else None
        page_idx = idx // self.PAGE_SIZE
        in_page = idx % self.PAGE_SIZE
        page = self.pages.get(page_idx)
        if page is not None:
            self.pages.move_to_end(page_idx)
            return page[in_page] if in_page < len(page) else None
        return None

    def get_selected_items(self) -> List[ev.FileItem]:
        out: List[ev.FileItem] = []
        for idx in sorted(self.selected_indices):
            item = self.get_item(idx)
            if item is not None:
                out.append(item)
        return out

    def select_first(self) -> None:
        if self.total_count <= 0:
            return
        self.selected_indices = {0}
        self.anchor_index = 0
        self.focus_index = 0
        self.top_row_float = 0.0
        self.body_canvas.focus_set()
        self._schedule_redraw()
        self._emit_selection()

    def invert_selection(self) -> None:
        if self.total_count <= 0:
            return
        cap = min(self.total_count, 5000)
        all_set = set(range(cap))
        self.selected_indices = all_set - self.selected_indices
        self._schedule_redraw()
        self._emit_selection()

    def _request_page_if_needed(self, page_idx: int) -> None:
        if self.local_items is not None or page_idx in self.pages or page_idx in self.pending_pages:
            return
        if page_idx * self.PAGE_SIZE >= self.total_count:
            return
        self.pending_pages.add(page_idx)
        gen = self.query_gen
        offset = page_idx * self.PAGE_SIZE

        def on_loaded(items: List[ev.FileItem], p_idx=page_idx, loaded_gen=gen) -> None:
            self._page_done_q.put((loaded_gen, p_idx, items))

        self.on_fetch_page(offset, self.PAGE_SIZE, on_loaded)

    # ---------------- Settings & Layout Geometry ----------------

    def apply_settings(self, s: cfg.AppSettings) -> None:
        self.pal = s.get_palette()
        self.row_h = s.row_height
        self.alternating_rows = s.alternating_rows
        self.show_gridlines = s.show_gridlines
        self.show_extensions = s.show_extensions
        self.show_checkboxes = s.show_checkboxes
        self.date_format = s.date_format
        self.single_click_open = s.single_click_open
        self.resolve_exe_icons = s.resolve_exe_icons

        self.font_main.configure(family=s.font_family, size=s.font_size)
        self.font_sub.configure(family=s.font_family, size=max(8, s.font_size - 1))
        self.font_mono.configure(size=max(8, s.font_size - 1))
        self.font_hdr.configure(family=s.font_family, size=max(8, s.font_size - 1), weight="bold")

        vis_map = {
            "name": True,
            "path": s.col_path,
            "size": s.col_size,
            "type": s.col_type,
            "modified": s.col_modified,
            "attr": s.col_attr,
        }
        for col in self.columns:
            col[5] = vis_map.get(col[0], True)
            if col[0] in s.col_widths:
                col[2] = max(44, s.col_widths[col[0]])

        self.set_view_mode(s.view_mode)
        self.configure(bg=self.pal["bg_main"])
        self.header_canvas.configure(bg=self.pal["bg_main"])
        self.body_canvas.configure(bg=self.pal["bg_main"])
        self._schedule_redraw()

    def _visible_columns(self):
        return [c for c in self.columns if c[5]]

    def _display_name(self, item: ev.FileItem) -> str:
        if self.show_extensions or item.is_folder or item.is_root:
            return item.name
        stem, _ext = os.path.splitext(item.name)
        return stem if stem else item.name

    def _is_cut(self, item: ev.FileItem) -> bool:
        if not self.cut_paths:
            return False
        return os.path.normcase(os.path.abspath(item.full_path)) in self.cut_paths

    def _format_date(self, dt: Optional[datetime.datetime]) -> str:
        if not dt:
            return ""
        if self.date_format == "MM/DD/YYYY":
            return dt.strftime("%m/%d/%Y  %I:%M %p")
        if self.date_format == "Relative":
            now = datetime.datetime.now(dt.tzinfo) if dt.tzinfo else datetime.datetime.now()
            sec = max(0, int((now - dt).total_seconds()))
            if sec < 60:
                return "just now"
            if sec < 3600:
                return f"{sec // 60}m ago"
            if sec < 86400:
                return f"{sec // 3600}h ago"
            if sec < 86400 * 30:
                return f"{sec // 86400}d ago"
            return dt.strftime("%Y-%m-%d")
        return dt.strftime("%Y-%m-%d  %H:%M")

    def _grid_dims(self) -> Tuple[int, int, int, int]:
        """Return (cols_per_row, cell_w, cell_h, icon_px) for current view_mode."""
        view_w = max(1, self.body_canvas.winfo_width())
        if self.view_mode == "details":
            return 1, view_w, self.row_h, 16
        cw, ch, ipx = GRID_SPECS.get(self.view_mode, (132, 146, 96))
        cols = max(1, (view_w - 12) // cw)
        return cols, cw, ch, ipx

    def _total_rows(self) -> int:
        if self.total_count <= 0:
            return 0
        cols, _, _, _ = self._grid_dims()
        return (self.total_count + cols - 1) // cols

    def _visible_rows(self) -> int:
        _, _, ch, _ = self._grid_dims()
        h = max(1, self.body_canvas.winfo_height())
        return max(1, h // ch)

    def _max_top_row(self) -> float:
        _, _, ch, _ = self._grid_dims()
        vis = self.body_canvas.winfo_height() / float(ch)
        return max(0.0, self._total_rows() - vis)

    def _total_col_width(self) -> int:
        if self.view_mode != "details":
            return max(1, self.body_canvas.winfo_width())
        return sum(c[2] for c in self._visible_columns())

    def _on_vsb(self, action: str, *args) -> None:
        tot_rows = self._total_rows()
        if tot_rows <= 0:
            return
        _, _, ch, _ = self._grid_dims()
        vis_rows = max(1.0, self.body_canvas.winfo_height() / float(ch))
        max_top = self._max_top_row()
        if action == "moveto":
            frac = float(args[0])
            self.top_row_float = max(0.0, min(max_top, frac * tot_rows))
        elif action == "scroll":
            n = int(args[0])
            what = args[1]
            step = max(1.0, vis_rows - 1.0) if what == "pages" else 1.0
            self.top_row_float = max(0.0, min(max_top, self.top_row_float + n * step))
        self._schedule_redraw()

    def _on_hsb(self, action: str, *args) -> None:
        total_w = self._total_col_width()
        view_w = max(1, self.body_canvas.winfo_width())
        max_x = max(0, total_w - view_w)
        if action == "moveto":
            self.x_offset = int(max(0, min(max_x, float(args[0]) * total_w)))
        elif action == "scroll":
            n = int(args[0])
            step = 120 if args[1] == "pages" else 24
            self.x_offset = int(max(0, min(max_x, self.x_offset + n * step)))
        self._schedule_redraw()

    def _on_mousewheel(self, event) -> None:
        if event.state & 0x0004:  # Ctrl+MouseWheel cycles view mode / icon size
            order = [m[0] for m in VIEW_MODES]
            cur = order.index(self.view_mode) if self.view_mode in order else len(order) - 1
            nxt = max(0, min(len(order) - 1, cur - (1 if event.delta > 0 else -1)))
            new_mode = order[nxt]
            if new_mode != self.view_mode:
                self.set_view_mode(new_mode)
                if self.on_view_mode_changed:
                    self.on_view_mode_changed(new_mode)
            return

        if self.total_count <= 0:
            return
        step = -3.0 if self.view_mode == "details" else -1.0
        delta = step * (event.delta / 120.0)
        self.top_row_float = max(0.0, min(self._max_top_row(), self.top_row_float + delta))
        self._update_hover(event.x, event.y)
        self._schedule_redraw()

    def _ensure_visible(self, idx: int) -> None:
        cols, _, ch, _ = self._grid_dims()
        row = idx // cols
        vis = self.body_canvas.winfo_height() / float(ch)
        if row < self.top_row_float:
            self.top_row_float = float(row)
        elif row >= self.top_row_float + vis - 0.5:
            self.top_row_float = max(0.0, min(self._max_top_row(), row - vis + 1.2))

    # ---------------- Async Exact Icons & Thumbnails ----------------

    def _icon_worker(self) -> None:
        while not self._stop_threads:
            try:
                key, path = self._icon_req_q.get(timeout=0.5)
            except queue.Empty:
                continue
            if self._stop_threads or not key:
                break
            try:
                png = su.extract_icon_png(path, is_folder=False, is_root=False, allow_disk=True)
                if png is not None:
                    self._icon_done_q.put((key, png))
            except Exception:
                pass

    def _thumb_worker(self) -> None:
        while not self._stop_threads:
            try:
                path, sz = self._thumb_req_q.get(timeout=0.5)
            except queue.Empty:
                continue
            if self._stop_threads or not path:
                break
            try:
                png = su.extract_thumbnail_png(path, sz)
                if png is not None:
                    self._thumb_done_q.put((path, sz, png))
            except Exception:
                pass

    def _poll_async_results(self) -> None:
        if not self.winfo_exists():
            return
        updated = False
        processed = 0
        while processed < 24:
            try:
                key, png = self._icon_done_q.get_nowait()
            except queue.Empty:
                break
            su.store_png_icon(key, png)
            updated = True
            processed += 1

        t_proc = 0
        while t_proc < 16:
            try:
                path, sz, png = self._thumb_done_q.get_nowait()
            except queue.Empty:
                break
            try:
                photo = tk.PhotoImage(data=png)
                self._thumb_cache[(path, sz)] = photo
                self._thumb_cache.move_to_end((path, sz))
                while len(self._thumb_cache) > self.MAX_THUMB_CACHE:
                    self._thumb_cache.popitem(last=False)
                updated = True
            except Exception:
                pass
            t_proc += 1

        while True:
            try:
                loaded_gen, page_idx, items = self._page_done_q.get_nowait()
            except queue.Empty:
                break
            self.pending_pages.discard(page_idx)
            if loaded_gen == self.query_gen:
                self.pages[page_idx] = items
                while len(self.pages) > self.MAX_CACHED_PAGES:
                    self.pages.popitem(last=False)
                updated = True

        if updated:
            self._schedule_redraw()
        self.after(20, self._poll_async_results)

    def _maybe_queue_exact_icon(self, item: ev.FileItem) -> None:
        if not su.needs_exact_icon(item.full_path, item.is_folder, item.is_root):
            return
        key = su.icon_cache_key(item.full_path, item.is_folder, item.is_root)
        if key in self._icon_queued_keys or su.get_cached_icon(key) is not None:
            return
        self._icon_queued_keys.add(key)
        if len(self._icon_queued_keys) > 4000:
            self._icon_queued_keys.clear()
        try:
            self._icon_req_q.put_nowait((key, item.full_path))
        except queue.Full:
            pass

    def _get_or_queue_thumb(self, item: ev.FileItem, size: int) -> Optional[tk.PhotoImage]:
        k = (item.full_path, size)
        cached = self._thumb_cache.get(k)
        if cached is not None:
            self._thumb_cache.move_to_end(k)
            return cached
        if k not in self._thumb_queued_keys:
            self._thumb_queued_keys.add(k)
            if len(self._thumb_queued_keys) > 4000:
                self._thumb_queued_keys.clear()
            try:
                self._thumb_req_q.put_nowait(k)
            except queue.Full:
                pass
        return su.get_fast_shell_icon(item.full_path, item.is_folder, item.is_root)

    # ---------------- Drawing ----------------

    def _schedule_redraw(self) -> None:
        if self._redraw_pending:
            return
        self._redraw_pending = True
        self.after_idle(self._redraw)

    def _fit_text(self, text: str, max_px: int, font_obj: tkfont.Font) -> str:
        if not text or max_px <= 12:
            return ""
        if len(text) * 5.2 <= max_px:
            return text
        if font_obj.measure(text) <= max_px:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if font_obj.measure(text[:mid] + "…") <= max_px:
                lo = mid
            else:
                hi = mid - 1
        return (text[:lo] + "…") if lo > 0 else "…"

    def _redraw(self) -> None:
        self._redraw_pending = False
        if not self.winfo_exists():
            return

        w = max(1, self.body_canvas.winfo_width())
        h = max(1, self.body_canvas.winfo_height())
        total_w = self._total_col_width()
        max_x = max(0, total_w - w)
        if self.x_offset > max_x:
            self.x_offset = max_x

        if self.view_mode == "details":
            self._draw_header(w)
            self._draw_details_body(w, h)
        else:
            self._draw_grid_body(w, h)

        if self._marquee_active and self._marquee_rect:
            x0, y0, x1, y1 = self._marquee_rect
            self.body_canvas.create_rectangle(
                x0, y0, x1, y1,
                outline=self.pal["accent"],
                width=1,
                dash=(3, 2),
                fill="",
            )

        self._update_scrollbars(w, h, total_w)

    def _update_scrollbars(self, view_w: int, view_h: int, total_w: int) -> None:
        tot_rows = self._total_rows()
        if tot_rows <= 0:
            self.vsb.set(0.0, 1.0)
        else:
            _, _, ch, _ = self._grid_dims()
            vis = view_h / float(ch)
            first = max(0.0, min(1.0, self.top_row_float / tot_rows))
            last = max(first, min(1.0, (self.top_row_float + vis) / tot_rows))
            self.vsb.set(first, last)

        if total_w <= view_w:
            self.hsb.set(0.0, 1.0)
        else:
            xf = self.x_offset / float(total_w)
            xl = min(1.0, (self.x_offset + view_w) / float(total_w))
            self.hsb.set(xf, xl)

    def _draw_checkbox(self, bc: tk.Canvas, x: int, cy: int, checked: bool) -> None:
        r = 6
        x0, y0, x1, y1 = x - r, cy - r, x + r, cy + r
        if checked:
            bc.create_rectangle(x0, y0, x1, y1, fill=self.pal["accent"], outline=self.pal["accent"])
            bc.create_line(x - 3, cy, x - 1, cy + 3, x + 4, cy - 3, fill="#FFFFFF", width=1.6)
        else:
            bc.create_rectangle(x0, y0, x1, y1, fill="", outline=self.pal["text_muted"])

    def _draw_header(self, view_w: int) -> None:
        hc = self.header_canvas
        hc.delete("all")
        x = -self.x_offset
        for col in self._visible_columns():
            key, title, cw, align, sort_id, _vis = col
            bg = self.pal["bg_control"] if self.hover_header_col == key else self.pal["bg_main"]
            hc.create_rectangle(x, 0, x + cw, self.HEADER_H, fill=bg, outline="")
            hc.create_line(x + cw - 1, 4, x + cw - 1, self.HEADER_H - 4, fill=self.pal["border_subtle"])

            label = title
            if sort_id is not None and sort_id == self.sort_field:
                label = f"{title}  {'▼' if self.sort_desc else '▲'}"
                fg = self.pal["accent"]
            else:
                fg = self.pal["text_primary"] if self.hover_header_col == key else self.pal["text_secondary"]

            if align == "e":
                hc.create_text(x + cw - 10, self.HEADER_H // 2, text=label, fill=fg, font=self.font_hdr, anchor="e")
            else:
                hc.create_text(x + 10, self.HEADER_H // 2, text=label, fill=fg, font=self.font_hdr, anchor="w")
            x += cw

        hc.create_line(0, self.HEADER_H - 1, view_w, self.HEADER_H - 1, fill=self.pal["border_subtle"])

    def _draw_details_body(self, view_w: int, view_h: int) -> None:
        bc = self.body_canvas
        bc.delete("all")

        if self.total_count == 0:
            if self._empty_text:
                bc.create_text(view_w // 2, int(view_h * 0.42), text=self._empty_text, fill=self.pal["text_muted"], font=self.font_main, justify="center")
            return

        rh = self.row_h
        first_row = max(0, int(self.top_row_float))
        y_frac_offset = int((self.top_row_float - first_row) * rh)
        num_vis = (view_h + y_frac_offset) // rh + 2
        last_row = min(self.total_count, first_row + num_vis)

        if self.local_items is None:
            p_start = first_row // self.PAGE_SIZE
            p_end = max(p_start, (last_row - 1) // self.PAGE_SIZE)
            for p in range(p_start, p_end + 1):
                self._request_page_if_needed(p)

        vis_cols = self._visible_columns()
        cb_pad = 22 if self.show_checkboxes else 0

        for idx in range(first_row, last_row):
            y0 = (idx - first_row) * rh - y_frac_offset
            y1 = y0 + rh
            cy = y0 + rh // 2

            is_sel = idx in self.selected_indices
            is_hov = idx == self.hover_row
            is_drop = idx == self._drop_target_idx

            if is_drop:
                bc.create_rectangle(0, y0, view_w, y1, fill=self.pal["bg_selected"], outline=self.pal["accent"])
            elif is_sel:
                bc.create_rectangle(0, y0, view_w, y1, fill=self.pal["bg_selected"], outline="")
                bc.create_rectangle(0, y0, 2, y1, fill=self.pal["accent"], outline="")
            elif is_hov:
                bc.create_rectangle(0, y0, view_w, y1, fill=self.pal["bg_hover"], outline="")
            elif self.alternating_rows and (idx % 2 == 1):
                bc.create_rectangle(0, y0, view_w, y1, fill=self.pal["bg_stripe"], outline="")

            if self.show_gridlines:
                bc.create_line(0, y1 - 1, view_w, y1 - 1, fill=self.pal["gridline"])

            item = self.get_item(idx)
            if item is None:
                bc.create_text(28 - self.x_offset, cy, text="Loading...", fill=self.pal["text_muted"], font=self.font_sub, anchor="w")
                continue

            is_cut = self._is_cut(item)
            x = -self.x_offset
            for col in vis_cols:
                key, _title, cw, _align, _sid, _vis = col
                if key == "name":
                    if self.show_checkboxes:
                        self._draw_checkbox(bc, x + 13, cy, is_sel)
                    icon = su.get_fast_shell_icon(item.full_path, item.is_folder, item.is_root)
                    if self.resolve_exe_icons:
                        self._maybe_queue_exact_icon(item)
                    if icon is not None:
                        bc.create_image(x + cb_pad + 16, cy, image=icon, anchor="center")
                    disp = self._display_name(item)
                    txt = self._fit_text(disp, cw - (34 + cb_pad), self.font_main)
                    fg = self.pal["text_muted"] if is_cut else (self.pal.get("text_selected", "#FFFFFF") if is_sel else self.pal["text_primary"])
                    bc.create_text(x + cb_pad + 30, cy, text=txt, fill=fg, font=self.font_main, anchor="w")
                elif key == "path":
                    txt = self._fit_text(item.parent_path, cw - 14, self.font_sub)
                    bc.create_text(x + 8, cy, text=txt, fill=self.pal.get("text_selected_sub", "#B8C7E0") if is_sel else self.pal["text_secondary"], font=self.font_sub, anchor="w")
                elif key == "size":
                    if item.display_size:
                        bc.create_text(x + cw - 10, cy, text=item.display_size, fill=self.pal.get("text_selected_sub", "#D0D8E8") if is_sel else self.pal["text_secondary"], font=self.font_sub, anchor="e")
                elif key == "type":
                    txt = self._fit_text(item.display_type, cw - 12, self.font_sub)
                    bc.create_text(x + 8, cy, text=txt, fill=self.pal.get("text_selected_sub", "#A5B4CB") if is_sel else self.pal["text_muted"], font=self.font_sub, anchor="w")
                elif key == "modified":
                    dstr = self._format_date(item.date_modified)
                    if dstr:
                        bc.create_text(x + 8, cy, text=dstr, fill=self.pal.get("text_selected_sub", "#B8C7E0") if is_sel else self.pal["text_secondary"], font=self.font_sub, anchor="w")
                elif key == "attr":
                    if item.display_attributes:
                        bc.create_text(x + 8, cy, text=item.display_attributes, fill=self.pal.get("text_selected_sub", "#8BA3C7") if is_sel else self.pal["text_muted"], font=self.font_mono, anchor="w")
                x += cw

    def _draw_grid_body(self, view_w: int, view_h: int) -> None:
        bc = self.body_canvas
        bc.delete("all")

        if self.total_count == 0:
            if self._empty_text:
                bc.create_text(view_w // 2, int(view_h * 0.42), text=self._empty_text, fill=self.pal["text_muted"], font=self.font_main, justify="center")
            return

        cols, cw, ch, ipx = self._grid_dims()
        tot_rows = self._total_rows()
        first_row = max(0, int(self.top_row_float))
        y_frac = int((self.top_row_float - first_row) * ch)
        num_vis_rows = (view_h + y_frac) // ch + 2
        last_row = min(tot_rows, first_row + num_vis_rows)

        first_idx = first_row * cols
        last_idx = min(self.total_count, last_row * cols)
        if self.local_items is None and last_idx > first_idx:
            p_start = first_idx // self.PAGE_SIZE
            p_end = max(p_start, (last_idx - 1) // self.PAGE_SIZE)
            for p in range(p_start, p_end + 1):
                self._request_page_if_needed(p)

        pad_x = 6
        for idx in range(first_idx, last_idx):
            r = idx // cols
            c = idx % cols
            x0 = pad_x + c * cw
            y0 = (r - first_row) * ch - y_frac + 4
            x1 = x0 + cw - 4
            y1 = y0 + ch - 4

            is_sel = idx in self.selected_indices
            is_hov = idx == self.hover_row
            is_drop = idx == self._drop_target_idx

            if is_drop:
                bc.create_rectangle(x0, y0, x1, y1, fill=self.pal["bg_selected"], outline=self.pal["accent"], width=2)
            elif is_sel:
                bc.create_rectangle(x0, y0, x1, y1, fill=self.pal["bg_selected"], outline=self.pal["accent"], width=1)
            elif is_hov:
                bc.create_rectangle(x0, y0, x1, y1, fill=self.pal["bg_hover"], outline=self.pal["border_subtle"], width=1)

            item = self.get_item(idx)
            if item is None:
                bc.create_text((x0 + x1) // 2, (y0 + y1) // 2, text="...", fill=self.pal["text_muted"], font=self.font_sub)
                continue

            if self.show_checkboxes:
                self._draw_checkbox(bc, x0 + 11, y0 + 11, is_sel)

            is_cut = self._is_cut(item)
            fg = self.pal["text_muted"] if is_cut else (self.pal.get("text_selected", "#FFFFFF") if is_sel else self.pal["text_primary"])
            disp = self._display_name(item)
            icon = self._get_or_queue_thumb(item, ipx) if ipx > 16 else su.get_fast_shell_icon(item.full_path, item.is_folder, item.is_root)

            if self.view_mode in ("list", "small_icons"):
                cy = (y0 + y1) // 2
                cb_off = 18 if self.show_checkboxes else 0
                if icon is not None:
                    bc.create_image(x0 + cb_off + 14, cy, image=icon, anchor="center")
                txt = self._fit_text(disp, cw - (36 + cb_off), self.font_main)
                bc.create_text(x0 + cb_off + 28, cy, text=txt, fill=fg, font=self.font_main, anchor="w")
            elif self.view_mode == "tiles":
                cy = (y0 + y1) // 2
                cb_off = 14 if self.show_checkboxes else 0
                if icon is not None:
                    bc.create_image(x0 + cb_off + 26, cy, image=icon, anchor="center")
                tx = x0 + cb_off + 52
                tw = cw - (60 + cb_off)
                bc.create_text(tx, y0 + 18, text=self._fit_text(disp, tw, self.font_main), fill=fg, font=self.font_main, anchor="w")
                sub = item.display_type
                if item.display_size:
                    sub = f"{sub}  •  {item.display_size}" if sub else item.display_size
                bc.create_text(tx, y0 + 38, text=self._fit_text(sub, tw, self.font_sub), fill=self.pal["text_secondary"], font=self.font_sub, anchor="w")
            else:
                # Medium, Large, Extra Large Icons
                cx = (x0 + x1) // 2
                icy = y0 + 8 + ipx // 2
                if icon is not None:
                    bc.create_image(cx, icy, image=icon, anchor="center")
                txt_y = y0 + ipx + 18
                txt = self._fit_text(disp, cw - 14, self.font_sub)
                bc.create_text(cx, txt_y, text=txt, fill=fg, font=self.font_sub, anchor="n")

    # ---------------- Header Mouse & Column Context Menu ----------------

    def _hit_header_divider(self, x_screen: int) -> Optional[list]:
        x = -self.x_offset
        for col in self._visible_columns():
            x += col[2]
            if abs(x_screen - x) <= 4:
                return col
        return None

    def _hit_header_col(self, x_screen: int) -> Optional[list]:
        x = -self.x_offset
        for col in self._visible_columns():
            if x <= x_screen < x + col[2]:
                return col
            x += col[2]
        return None

    def _on_header_motion(self, event) -> None:
        if self._resize_col is not None:
            return
        div = self._hit_header_divider(event.x)
        if div is not None:
            self.header_canvas.configure(cursor="sb_h_double_arrow")
            if self.hover_header_col is not None:
                self.hover_header_col = None
                self._schedule_redraw()
        else:
            self.header_canvas.configure(cursor="")
            col = self._hit_header_col(event.x)
            col_key = col[0] if col is not None else None
            if col_key != self.hover_header_col:
                self.hover_header_col = col_key
                self._schedule_redraw()

    def _on_header_leave(self, _e) -> None:
        self.header_canvas.configure(cursor="")
        if self.hover_header_col is not None:
            self.hover_header_col = None
            self._schedule_redraw()

    def _on_header_press(self, event) -> None:
        div = self._hit_header_divider(event.x)
        if div is not None:
            self._resize_col = div
            self._resize_start_x = event.x
            self._resize_start_w = div[2]
            return
        col = self._hit_header_col(event.x)
        if col is not None and col[4] is not None:
            self.on_sort(col[4])

    def _on_header_drag(self, event) -> None:
        if self._resize_col is None:
            return
        new_w = max(44, self._resize_start_w + (event.x - self._resize_start_x))
        self._resize_col[2] = new_w
        self._schedule_redraw()

    def _on_header_release(self, _e) -> None:
        if self._resize_col is not None:
            self._resize_col = None
            self._emit_columns_changed()

    def _on_header_right_click(self, event) -> None:
        menu = tk.Menu(
            self,
            tearoff=0,
            bg="#080808",
            fg=TEXT_PRIMARY,
            activebackground=self.pal["bg_selected"],
            activeforeground="#FFFFFF",
            bd=1,
            relief="solid",
            font=("Segoe UI", 9),
        )
        for col in self.columns:
            if col[0] == "name":
                continue
            var = tk.BooleanVar(value=col[5])
            menu.add_checkbutton(
                label=col[1],
                variable=var,
                command=lambda c=col: self._toggle_column(c),
            )
        menu.add_separator()
        menu.add_command(label="Size All Columns to Fit", command=self._auto_fit_columns)
        menu.tk_popup(event.x_root, event.y_root)

    def _toggle_column(self, col: list) -> None:
        col[5] = not col[5]
        self._emit_columns_changed()
        self._schedule_redraw()

    def _auto_fit_columns(self) -> None:
        view_w = max(400, self.body_canvas.winfo_width() - 8)
        vis = self._visible_columns()
        if not vis:
            return
        cur_tot = sum(c[2] for c in vis)
        if cur_tot > 0:
            scale = view_w / float(cur_tot)
            for c in vis:
                c[2] = max(48, int(c[2] * scale))
        self._emit_columns_changed()
        self._schedule_redraw()

    def _emit_columns_changed(self) -> None:
        if self.on_columns_changed:
            vis = {c[0]: bool(c[5]) for c in self.columns}
            widths = {c[0]: int(c[2]) for c in self.columns}
            self.on_columns_changed(vis, widths)

    # ---------------- Body Mouse, Marquee, Drag-Drop & Keyboard ----------------

    def _item_at_xy(self, x: int, y: int) -> Optional[int]:
        if self.total_count <= 0 or y < 0 or x < 0:
            return None
        cols, cw, ch, _ = self._grid_dims()
        first_row = max(0, int(self.top_row_float))
        y_frac = int((self.top_row_float - first_row) * ch)
        if self.view_mode == "details":
            idx = first_row + (y + y_frac) // ch
            return idx if 0 <= idx < self.total_count else None
        pad_x = 6
        if x < pad_x:
            return None
        c = (x - pad_x) // cw
        if c >= cols:
            return None
        r = first_row + max(0, (y - 4 + y_frac)) // ch
        idx = r * cols + c
        return idx if 0 <= idx < self.total_count else None

    def _items_in_rect(self, rx0: int, ry0: int, rx1: int, ry1: int) -> Set[int]:
        out: Set[int] = set()
        if self.total_count <= 0:
            return out
        x0, x1 = min(rx0, rx1), max(rx0, rx1)
        y0, y1 = min(ry0, ry1), max(ry0, ry1)
        cols, cw, ch, _ = self._grid_dims()
        first_row = max(0, int(self.top_row_float))
        y_frac = int((self.top_row_float - first_row) * ch)

        r_start = max(0, first_row + (y0 + y_frac) // ch)
        r_end = min(self._total_rows() - 1, first_row + (y1 + y_frac) // ch)
        if self.view_mode == "details":
            for idx in range(r_start, min(self.total_count, r_end + 1)):
                out.add(idx)
                if len(out) >= 5000:
                    break
            return out

        pad_x = 6
        c_start = max(0, (x0 - pad_x) // cw)
        c_end = min(cols - 1, max(0, (x1 - pad_x) // cw))
        for r in range(r_start, r_end + 1):
            for c in range(c_start, c_end + 1):
                idx = r * cols + c
                if 0 <= idx < self.total_count:
                    out.add(idx)
                    if len(out) >= 5000:
                        return out
        return out

    def _update_hover(self, x: int, y: int) -> None:
        idx = self._item_at_xy(x, y)
        if idx != self.hover_row:
            self.hover_row = idx
            if self.single_click_open:
                self.body_canvas.configure(cursor="hand2" if idx is not None else "")
            self._schedule_redraw()

    def _on_body_motion(self, event) -> None:
        self._update_hover(event.x, event.y)

    def _on_body_leave(self, _e) -> None:
        if self.single_click_open:
            self.body_canvas.configure(cursor="")
        if self.hover_row is not None:
            self.hover_row = None
            self._schedule_redraw()

    def _on_body_click(self, event) -> None:
        self.body_canvas.focus_set()
        self._press_x = event.x
        self._press_y = event.y
        self._marquee_active = False
        self._marquee_rect = None
        self._drag_move_active = False
        self._drop_target_idx = None

        idx = self._item_at_xy(event.x, event.y)
        if idx is None:
            if self.selected_indices:
                self.selected_indices.clear()
                self._schedule_redraw()
                self._emit_selection()
            return

        ctrl = (event.state & 0x0004) != 0
        shift = (event.state & 0x0001) != 0

        if self.show_checkboxes and event.x < 26 and not shift:
            ctrl = True

        if shift and self.anchor_index is not None:
            lo, hi = min(self.anchor_index, idx), max(self.anchor_index, idx)
            if not ctrl:
                self.selected_indices.clear()
            for k in range(lo, min(hi + 1, lo + 5000)):
                self.selected_indices.add(k)
            self.focus_index = idx
        elif ctrl:
            if idx in self.selected_indices:
                self.selected_indices.remove(idx)
            else:
                self.selected_indices.add(idx)
            self.anchor_index = idx
            self.focus_index = idx
        else:
            if idx not in self.selected_indices:
                self.selected_indices = {idx}
                self.anchor_index = idx
                self.focus_index = idx

        self._schedule_redraw()
        self._emit_selection()

        if self.single_click_open and not ctrl and not shift:
            item = self.get_item(idx)
            if item is not None:
                self.on_open(item)

    def _on_body_drag(self, event) -> None:
        dx = abs(event.x - self._press_x)
        dy = abs(event.y - self._press_y)
        if not self._marquee_active and not self._drag_move_active:
            if dx < 6 and dy < 6:
                return
            press_idx = self._item_at_xy(self._press_x, self._press_y)
            if press_idx is not None and press_idx in self.selected_indices and self.on_drop_items is not None:
                self._drag_move_active = True
                self.body_canvas.configure(cursor="fleur")
            else:
                self._marquee_active = True

        if self._marquee_active:
            self._marquee_rect = (self._press_x, self._press_y, event.x, event.y)
            self.selected_indices = self._items_in_rect(self._press_x, self._press_y, event.x, event.y)
            self._schedule_redraw()
        elif self._drag_move_active:
            tgt = self._item_at_xy(event.x, event.y)
            if tgt is not None and tgt not in self.selected_indices:
                item = self.get_item(tgt)
                self._drop_target_idx = tgt if (item and item.is_folder) else None
            else:
                self._drop_target_idx = None
            self._schedule_redraw()

    def _on_body_release(self, event) -> None:
        if self._marquee_active:
            self._marquee_active = False
            self._marquee_rect = None
            self._schedule_redraw()
            self._emit_selection()
        elif self._drag_move_active:
            self._drag_move_active = False
            self.body_canvas.configure(cursor="")
            tgt = self._drop_target_idx
            self._drop_target_idx = None
            self._schedule_redraw()
            src_paths = [x.full_path for x in self.get_selected_items() if not x.is_root]
            is_copy = (event.state & 0x0004) != 0
            if tgt is not None and self.on_drop_items is not None:
                dest_item = self.get_item(tgt)
                if dest_item and dest_item.is_folder and src_paths:
                    self.on_drop_items(src_paths, dest_item.full_path, is_copy)
            elif src_paths and self.on_global_drag_drop is not None:
                self.on_global_drag_drop(src_paths, event.x_root, event.y_root, is_copy)

    def _on_body_double_click(self, event) -> None:
        idx = self._item_at_xy(event.x, event.y)
        if idx is None:
            return
        item = self.get_item(idx)
        if item is not None:
            self.on_open(item)

    def _on_body_right_click(self, event) -> None:
        self.body_canvas.focus_set()
        idx = self._item_at_xy(event.x, event.y)
        if idx is not None and idx not in self.selected_indices:
            self.selected_indices = {idx}
            self.anchor_index = idx
            self.focus_index = idx
            self._schedule_redraw()
            self._emit_selection()
        elif idx is None and self.selected_indices:
            self.selected_indices.clear()
            self._schedule_redraw()
            self._emit_selection()
        self.on_context_menu(event, self.get_selected_items())

    def _move_selection_dir(self, dx: int, dy: int, state: int) -> str:
        cols, _, _, _ = self._grid_dims()
        delta = dy * cols + dx
        return self._move_selection(delta, state)

    def _move_selection(self, delta: int, state: int) -> str:
        if self.total_count <= 0:
            return "break"
        cur = 0 if self.focus_index is None else self.focus_index
        nxt = max(0, min(self.total_count - 1, cur + delta))
        self._jump_to(nxt, state)
        return "break"

    def _jump_to(self, idx: int, state: int) -> str:
        if self.total_count <= 0:
            return "break"
        idx = max(0, min(self.total_count - 1, idx))
        shift = (state & 0x0001) != 0
        if shift and self.anchor_index is not None:
            lo, hi = min(self.anchor_index, idx), max(self.anchor_index, idx)
            self.selected_indices = set(range(lo, min(hi + 1, lo + 5000)))
        else:
            self.selected_indices = {idx}
            self.anchor_index = idx
        self.focus_index = idx
        self._ensure_visible(idx)
        self._schedule_redraw()
        self._emit_selection()
        return "break"

    def _select_all_loaded(self, _e=None) -> str:
        if self.total_count <= 0:
            return "break"
        cap = min(self.total_count, 5000)
        self.selected_indices = set(range(cap))
        self._schedule_redraw()
        self._emit_selection()
        return "break"

    def _clear_selection_key(self) -> str:
        if self.selected_indices:
            self.selected_indices.clear()
            self._schedule_redraw()
            self._emit_selection()
        return "break"

    def _on_key_typeahead(self, event) -> None:
        if (event.state & 0x0004) or (event.state & 0x0008):  # Ignore Ctrl/Alt combos
            return
        ch = event.char
        if not ch or len(ch) != 1 or ord(ch) < 32:
            return
        if self.total_count <= 0:
            return
        now = time.monotonic()
        if now - self._type_last_ts > 0.9:
            self._type_buf = ch.lower()
        else:
            self._type_buf += ch.lower()
        self._type_last_ts = now

        start = 0 if self.focus_index is None else (self.focus_index + 1 if len(self._type_buf) == 1 else self.focus_index)
        limit = min(self.total_count, 5000)
        for offset in range(limit):
            idx = (start + offset) % limit
            item = self.get_item(idx)
            if item and item.name.lower().startswith(self._type_buf):
                self._jump_to(idx, 0)
                return

    def _open_focused(self) -> None:
        sel = self.get_selected_items()
        if sel:
            self.on_open(sel[0])

    def _emit_selection(self) -> None:
        self.on_selection_changed(self.get_selected_items())
