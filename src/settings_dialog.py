"""Pure-black tabbed Settings dialog for BlackExplorer."""

from __future__ import annotations

import copy
import ctypes
import os
import tkinter as tk
from tkinter import filedialog
from typing import Callable, Dict, List

import settings as cfg
import shell_utils as su


class SettingsDialog(tk.Toplevel):
    def __init__(
        self,
        parent: tk.Misc,
        current_settings: cfg.AppSettings,
        on_apply: Callable[[cfg.AppSettings], None],
    ) -> None:
        super().__init__(parent)
        self.title("BlackExplorer Settings")
        self.geometry("660x560")
        self.minsize(600, 480)
        self.transient(parent)
        self.grab_set()

        self.pal = current_settings.get_palette()
        self.configure(bg=self.pal["bg_main"])
        self.working = copy.deepcopy(current_settings)
        self.on_apply = on_apply

        self.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
        su.apply_pure_black_dwm(hwnd)

        # Center over parent
        px = parent.winfo_rootx() + max(0, (parent.winfo_width() - 660) // 2)
        py = parent.winfo_rooty() + max(0, (parent.winfo_height() - 560) // 2)
        self.geometry(f"+{px}+{py}")

        self._vars: Dict[str, tk.Variable] = {}
        self._tab_buttons: Dict[str, tk.Button] = {}
        self._pages: Dict[str, tk.Frame] = {}
        self._swatch_buttons: List[tuple] = []
        self._active_tab_name = "Appearance"

        self._build_layout()
        self._load_into_vars(self.working)
        self._switch_page("Appearance")
        self.bind("<Escape>", lambda e: self.destroy())

    def _build_layout(self) -> None:
        p = self.pal
        # Bottom footer
        footer = tk.Frame(self, bg=p["bg_main"], height=50)
        footer.pack(side="bottom", fill="x", padx=16, pady=(6, 12))
        tk.Frame(self, bg=p["border_subtle"], height=1).pack(side="bottom", fill="x")

        self._btn(footer, "Reset Defaults", self._reset_defaults, bg=p["bg_control"], fg="#FCA5A5").pack(side="left")
        self._btn(footer, "Save", self._save_and_close, bg=p["bg_selected"], fg="#FFFFFF", padx=18).pack(side="right")
        self._btn(footer, "Apply", self._apply_now, bg=p["bg_control"], fg=p["accent_bright"], padx=14).pack(side="right", padx=(0, 8))
        self._btn(footer, "Cancel", self.destroy, bg=p["bg_control"], padx=14).pack(side="right", padx=(0, 8))

        # Body: left category rail + right scrollable content
        body = tk.Frame(self, bg=p["bg_main"])
        body.pack(fill="both", expand=True)

        rail = tk.Frame(body, bg=p["bg_main"], width=165)
        rail.pack(side="left", fill="y", padx=(10, 0), pady=12)
        rail.pack_propagate(False)

        tk.Frame(body, bg=p["border_subtle"], width=1).pack(side="left", fill="y", pady=8)

        self.content_host = tk.Frame(body, bg=p["bg_main"])
        self.content_host.pack(side="left", fill="both", expand=True, padx=16, pady=12)

        for name in ("Appearance", "Layout & Columns", "Search & Behavior", "Quick Access"):
            b = tk.Button(
                rail,
                text=name,
                command=lambda n=name: self._switch_page(n),
                bg=p["bg_main"],
                fg=p["text_secondary"],
                activebackground=p["bg_hover"],
                activeforeground="#FFFFFF",
                anchor="w",
                relief="flat",
                bd=0,
                padx=12,
                pady=8,
                font=("Segoe UI Semibold", 10),
                cursor="hand2",
            )
            b.pack(fill="x", pady=2, padx=4)
            self._tab_buttons[name] = b

        self._build_appearance_page()
        self._build_layout_page()
        self._build_behavior_page()
        self._build_pins_page()

    def _btn(self, parent, text: str, cmd, bg=None, fg=None, padx=12, pady=5) -> tk.Button:
        bg = bg or self.pal["bg_control"]
        fg = fg or self.pal["text_primary"]
        return tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=self.pal["bg_hover"],
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=padx,
            pady=pady,
            font=("Segoe UI", 9),
            cursor="hand2",
        )

    def _section_label(self, parent, text: str) -> None:
        tk.Label(
            parent,
            text=text.upper(),
            bg=self.pal["bg_main"],
            fg=self.pal["accent"],
            font=("Segoe UI", 8, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(10, 6))

    def _check(self, parent, text: str, key: str) -> tk.Checkbutton:
        var = tk.BooleanVar()
        self._vars[key] = var
        cb = tk.Checkbutton(
            parent,
            text=text,
            variable=var,
            bg=self.pal["bg_main"],
            fg=self.pal["text_primary"],
            selectcolor=self.pal["bg_elevated"],
            activebackground=self.pal["bg_main"],
            activeforeground="#FFFFFF",
            font=("Segoe UI", 10),
            anchor="w",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        cb.pack(fill="x", pady=3)
        return cb

    def _option_row(self, parent, label: str, key: str, choices: List[str]) -> None:
        row = tk.Frame(parent, bg=self.pal["bg_main"])
        row.pack(fill="x", pady=4)
        tk.Label(row, text=label, bg=self.pal["bg_main"], fg=self.pal["text_primary"], font=("Segoe UI", 10), width=22, anchor="w").pack(side="left")
        var = tk.StringVar()
        self._vars[key] = var
        om = tk.OptionMenu(row, var, *choices)
        om.configure(
            bg=self.pal["bg_elevated"],
            fg=self.pal["text_primary"],
            activebackground=self.pal["bg_hover"],
            activeforeground="#FFFFFF",
            highlightbackground=self.pal["border_hairline"],
            highlightthickness=1,
            relief="flat",
            bd=0,
            font=("Segoe UI", 9),
            width=18,
            cursor="hand2",
        )
        om["menu"].configure(
            bg=self.pal["bg_elevated"],
            fg=self.pal["text_primary"],
            activebackground=self.pal["bg_selected"],
            activeforeground="#FFFFFF",
            bd=0,
        )
        om.pack(side="left")

    def _build_appearance_page(self) -> None:
        page = tk.Frame(self.content_host, bg=self.pal["bg_main"])
        self._pages["Appearance"] = page

        self._section_label(page, "Theme & Colors")
        self._option_row(page, "Background Shade", "bg_preset", list(cfg.BG_PRESETS.keys()))
        cycle_row = tk.Frame(page, bg=self.pal["bg_main"])
        cycle_row.pack(fill="x", pady=(0, 4))
        tk.Label(cycle_row, text="", bg=self.pal["bg_main"], width=22).pack(side="left")
        self._btn(cycle_row, "Cycle Theme ↻ (Live Preview)", self._cycle_theme, bg=self.pal["bg_control"], fg=self.pal["accent_bright"], padx=10, pady=3).pack(side="left")

        # Accent swatches + custom hex
        acc_row = tk.Frame(page, bg=self.pal["bg_main"])
        acc_row.pack(fill="x", pady=6)
        tk.Label(acc_row, text="Accent Color", bg=self.pal["bg_main"], fg=self.pal["text_primary"], font=("Segoe UI", 10), width=22, anchor="w").pack(side="left")

        swatches = tk.Frame(acc_row, bg=self.pal["bg_main"])
        swatches.pack(side="left")

        acc_var = tk.StringVar()
        self._vars["accent_color"] = acc_var

        for name, hex_col in cfg.ACCENT_PRESETS:
            b = tk.Button(
                swatches,
                text="",
                width=2,
                height=1,
                bg=hex_col,
                activebackground=hex_col,
                relief="flat",
                bd=0,
                highlightthickness=2,
                highlightbackground=self.pal["bg_main"],
                cursor="hand2",
                command=lambda h=hex_col: self._pick_accent(h),
            )
            b.pack(side="left", padx=2)
            self._swatch_buttons.append((b, hex_col))

        hex_entry = tk.Entry(
            acc_row,
            textvariable=acc_var,
            bg=self.pal["bg_elevated"],
            fg=self.pal["text_primary"],
            insertbackground=self.pal["accent"],
            highlightbackground=self.pal["border_hairline"],
            highlightthickness=1,
            relief="flat",
            font=("Consolas", 10),
            width=9,
        )
        hex_entry.pack(side="left", padx=(8, 0), ipady=2)

        self._section_label(page, "Typography & Rows")
        self._option_row(page, "Font Family", "font_family", ["Segoe UI", "Consolas", "Calibri", "Arial"])
        self._option_row(page, "Font Size", "font_size_str", ["9", "10", "11", "12", "13"])
        self._option_row(page, "Row Density", "row_density", ["Compact (23px)", "Normal (27px)", "Comfortable (32px)"])

        self._section_label(page, "Visual Polish")
        self._check(page, "Alternating row shading (subtle zebra stripes)", "alternating_rows")
        self._check(page, "Show horizontal row gridlines", "show_gridlines")

    def _cycle_theme(self) -> None:
        themes = list(cfg.BG_PRESETS.keys())
        cur = self._vars["bg_preset"].get()
        idx = themes.index(cur) if cur in themes else 0
        nxt = themes[(idx + 1) % len(themes)]
        self._vars["bg_preset"].set(nxt)
        self._apply_now()

    def _pick_accent(self, hex_col: str) -> None:
        self._vars["accent_color"].set(hex_col)
        for btn, col in self._swatch_buttons:
            btn.configure(highlightbackground="#FFFFFF" if col.upper() == hex_col.upper() else self.pal["bg_main"])

    def _build_layout_page(self) -> None:
        page = tk.Frame(self.content_host, bg=self.pal["bg_main"])
        self._pages["Layout & Columns"] = page

        self._section_label(page, "Startup")
        self._option_row(page, "Startup Location", "startup_mode", ["Home", "This PC", "Projects", "Downloads", "Last Folder", "Custom"])

        cust_row = tk.Frame(page, bg=self.pal["bg_main"])
        cust_row.pack(fill="x", pady=4)
        tk.Label(cust_row, text="Custom Startup Path", bg=self.pal["bg_main"], fg=self.pal["text_secondary"], font=("Segoe UI", 9), width=24, anchor="w").pack(side="left")
        cvar = tk.StringVar()
        self._vars["custom_startup_path"] = cvar
        tk.Entry(
            cust_row,
            textvariable=cvar,
            bg=self.pal["bg_elevated"],
            fg=self.pal["text_primary"],
            insertbackground=self.pal["accent"],
            highlightbackground=self.pal["border_hairline"],
            highlightthickness=1,
            relief="flat",
            font=("Segoe UI", 9),
        ).pack(side="left", fill="x", expand=True, ipady=2)
        self._btn(cust_row, "...", self._browse_startup, padx=8, pady=2).pack(side="left", padx=(6, 0))

        self._section_label(page, "Panels")
        self._check(page, "Show Explorer Command Bar (New / Cut / Copy / View)", "show_command_bar")
        self._check(page, "Enable DiskLens (Disk Space Analyzer)", "enable_disk_lens")
        self._check(page, "Enable VeraCrypt Integration", "enable_vault_drive")
        self._check(page, "Show Left Sidebar (Ctrl+B)", "show_sidebar")
        self._check(page, "Show Right Preview Pane (Alt+P)", "show_preview")
        self._check(page, "Show Everything Filter Strip", "show_filter_bar")

        self._section_label(page, "Visible Columns & Date Format")
        self._check(page, "Path column", "col_path")
        self._check(page, "Size column", "col_size")
        self._check(page, "Type column", "col_type")
        self._check(page, "Date Modified column", "col_modified")
        self._check(page, "Attributes column (R H S A)", "col_attr")
        self._option_row(page, "Date Format", "date_format", ["YYYY-MM-DD", "MM/DD/YYYY", "Relative"])

    def _browse_startup(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="Select Custom Startup Folder")
        if chosen:
            self._vars["custom_startup_path"].set(os.path.normpath(chosen))
            self._vars["startup_mode"].set("Custom")

    def _build_behavior_page(self) -> None:
        page = tk.Frame(self.content_host, bg=self.pal["bg_main"])
        self._pages["Search & Behavior"] = page

        self._section_label(page, "Browsing & Interaction")
        self._check(page, "Show file name extensions", "show_extensions")
        self._check(page, "Show item check boxes", "show_checkboxes")
        self._check(page, "Show hidden & system files in folders (Ctrl+H)", "show_hidden")
        self._check(page, "Always sort folders before files", "folders_first")
        self._check(page, "Single-click to open files and folders", "single_click_open")
        self._check(page, "Confirm before sending items to Recycle Bin", "confirm_delete")

        self._section_label(page, "Everything Search & Performance")
        self._check(page, "Default search scope to Current Folder", "default_scope_folder")
        self._check(page, "Resolve per-file icons for .exe / .lnk / .ico asynchronously", "resolve_exe_icons")
        self._option_row(page, "Search Debounce (ms)", "search_debounce_str", ["25", "45", "80", "150"])

        self._section_label(page, "Excluded File Types")
        self._check(page, "Exclude specified file types from folder & search views", "exclude_extensions_enabled")
        excl_row = tk.Frame(page, bg=self.pal["bg_main"])
        excl_row.pack(fill="x", pady=4)
        tk.Label(
            excl_row,
            text="Excluded Extensions",
            bg=self.pal["bg_main"],
            fg=self.pal["text_secondary"],
            font=("Segoe UI", 9),
            width=22,
            anchor="w",
        ).pack(side="left")
        excl_var = tk.StringVar()
        self._vars["excluded_extensions"] = excl_var
        tk.Entry(
            excl_row,
            textvariable=excl_var,
            bg=self.pal["bg_elevated"],
            fg=self.pal["text_primary"],
            insertbackground=self.pal["accent"],
            highlightbackground=self.pal["border_hairline"],
            highlightthickness=1,
            relief="flat",
            font=("Consolas", 9),
        ).pack(side="left", fill="x", expand=True, ipady=2)
        tk.Label(
            page,
            text="Separate with commas, semicolons, or spaces (e.g. .jpg, .nfo, .tmp, .part)",
            bg=self.pal["bg_main"],
            fg=self.pal["text_muted"],
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(fill="x", pady=(0, 4))

    def _build_pins_page(self) -> None:
        page = tk.Frame(self.content_host, bg=self.pal["bg_main"])
        self._pages["Quick Access"] = page

        self._section_label(page, "Quick Access Items (Sidebar)")
        tk.Label(
            page,
            text="Add, remove, rename, or reorder every item in the Quick Access sidebar.",
            bg=self.pal["bg_main"],
            fg=self.pal["text_secondary"],
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(fill="x", pady=(0, 8))

        self.pins_listbox = tk.Listbox(
            page,
            bg=self.pal["bg_elevated"],
            fg=self.pal["text_primary"],
            selectbackground=self.pal["bg_selected"],
            selectforeground="#FFFFFF",
            highlightbackground=self.pal["border_hairline"],
            highlightthickness=1,
            relief="flat",
            font=("Segoe UI", 10),
            height=11,
        )
        self.pins_listbox.pack(fill="both", expand=True, pady=(0, 8))

        row = tk.Frame(page, bg=self.pal["bg_main"])
        row.pack(fill="x", pady=(0, 4))
        self._btn(row, "+ Folder...", self._add_pin).pack(side="left", padx=(0, 4))
        self._btn(row, "+ Built-in ▾", self._add_builtin_menu).pack(side="left", padx=(0, 4))
        self._btn(row, "Up ↑", lambda: self._move_qa(-1)).pack(side="left", padx=(0, 4))
        self._btn(row, "Down ↓", lambda: self._move_qa(1)).pack(side="left", padx=(0, 4))
        self._btn(row, "Rename...", self._rename_qa).pack(side="left", padx=(0, 4))
        self._btn(row, "Remove", self._remove_pin).pack(side="left", padx=(0, 4))
        self._btn(row, "Reset", self._reset_qa).pack(side="right")

    def _refresh_qa_listbox(self, select_idx: int = -1) -> None:
        self.pins_listbox.delete(0, "end")
        for it in self.working.quick_access:
            self.pins_listbox.insert("end", f"{it['label']}  ({it['target']})")
        if 0 <= select_idx < len(self.working.quick_access):
            self.pins_listbox.selection_set(select_idx)

    def _add_pin(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="Add Folder to Quick Access")
        if chosen:
            norm = os.path.normpath(chosen)
            lbl = os.path.basename(norm.rstrip("\\")) or norm
            self.working.quick_access.append({"label": lbl, "target": norm})
            self.working.quick_access_customized = True
            self._refresh_qa_listbox(len(self.working.quick_access) - 1)

    def _add_builtin_menu(self) -> None:
        m = tk.Menu(self, tearoff=0, bg=self.pal["bg_elevated"], fg=self.pal["text_primary"], activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF")
        for item in cfg.default_quick_access():
            m.add_command(
                label=item["label"],
                command=lambda it=dict(item): (
                    self.working.quick_access.append(it),
                    setattr(self.working, "quick_access_customized", True),
                    self._refresh_qa_listbox(len(self.working.quick_access) - 1),
                ),
            )
        m.tk_popup(self.winfo_pointerx(), self.winfo_pointery())

    def _move_qa(self, delta: int) -> None:
        sel = self.pins_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        nxt = idx + delta
        if 0 <= nxt < len(self.working.quick_access):
            qa = self.working.quick_access
            qa[idx], qa[nxt] = qa[nxt], qa[idx]
            self.working.quick_access_customized = True
            self._refresh_qa_listbox(nxt)

    def _rename_qa(self) -> None:
        from tkinter import simpledialog
        sel = self.pins_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        cur = self.working.quick_access[idx]["label"]
        new_lbl = simpledialog.askstring("Rename Quick Access", "Display label:", initialvalue=cur, parent=self)
        if new_lbl and new_lbl.strip():
            self.working.quick_access[idx]["label"] = new_lbl.strip()
            self.working.quick_access_customized = True
            self._refresh_qa_listbox(idx)

    def _remove_pin(self) -> None:
        sel = list(self.pins_listbox.curselection())
        for idx in reversed(sel):
            if 0 <= idx < len(self.working.quick_access):
                removed = self.working.quick_access.pop(idx)
                tgt = removed.get("target", "")
                if tgt:
                    self.working.custom_pins = [p for p in self.working.custom_pins if os.path.normcase(p) != os.path.normcase(tgt)]
                self.working.quick_access_customized = True
        self._refresh_qa_listbox()

    def _reset_qa(self) -> None:
        self.working.quick_access = cfg.default_quick_access()
        self.working.custom_pins = []
        self.working.quick_access_customized = False
        self._refresh_qa_listbox()

    def _switch_page(self, name: str) -> None:
        self._active_tab_name = name
        for k, frame in self._pages.items():
            if k == name:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        for k, btn in self._tab_buttons.items():
            active = k == name
            btn.configure(
                bg=self.pal["bg_selected"] if active else self.pal["bg_main"],
                fg="#FFFFFF" if active else self.pal["text_secondary"],
            )

    def _load_into_vars(self, s: cfg.AppSettings) -> None:
        self._vars["bg_preset"].set(s.bg_preset)
        self._pick_accent(s.accent_color)
        self._vars["font_family"].set(s.font_family)
        self._vars["font_size_str"].set(str(s.font_size))
        if s.row_height <= 24:
            self._vars["row_density"].set("Compact (23px)")
        elif s.row_height >= 31:
            self._vars["row_density"].set("Comfortable (32px)")
        else:
            self._vars["row_density"].set("Normal (27px)")

        self._vars["alternating_rows"].set(s.alternating_rows)
        self._vars["show_gridlines"].set(s.show_gridlines)
        self._vars["startup_mode"].set(s.startup_mode)
        self._vars["custom_startup_path"].set(s.custom_startup_path)
        self._vars["show_command_bar"].set(s.show_command_bar)
        self._vars["enable_disk_lens"].set(s.enable_disk_lens)
        self._vars["enable_vault_drive"].set(s.enable_vault_drive)
        self._vars["show_sidebar"].set(s.show_sidebar)
        self._vars["show_preview"].set(s.show_preview)
        self._vars["show_filter_bar"].set(s.show_filter_bar)
        self._vars["show_extensions"].set(s.show_extensions)
        self._vars["show_checkboxes"].set(s.show_checkboxes)
        self._vars["col_path"].set(s.col_path)
        self._vars["col_size"].set(s.col_size)
        self._vars["col_type"].set(s.col_type)
        self._vars["col_modified"].set(s.col_modified)
        self._vars["col_attr"].set(s.col_attr)
        self._vars["date_format"].set(s.date_format)
        self._vars["show_hidden"].set(s.show_hidden)
        self._vars["folders_first"].set(s.folders_first)
        self._vars["single_click_open"].set(s.single_click_open)
        self._vars["confirm_delete"].set(s.confirm_delete)
        self._vars["default_scope_folder"].set(s.default_scope_folder)
        self._vars["resolve_exe_icons"].set(s.resolve_exe_icons)
        self._vars["search_debounce_str"].set(str(s.search_debounce_ms))
        self._vars["exclude_extensions_enabled"].set(s.exclude_extensions_enabled)
        self._vars["excluded_extensions"].set(s.excluded_extensions)

        self._refresh_qa_listbox()

    def _collect_settings(self) -> cfg.AppSettings:
        s = copy.deepcopy(self.working)
        s.bg_preset = self._vars["bg_preset"].get()
        acc = self._vars["accent_color"].get().strip()
        s.accent_color = acc if cfg.is_valid_hex(acc) else "#3B82F6"
        s.font_family = self._vars["font_family"].get()
        try:
            s.font_size = int(self._vars["font_size_str"].get())
        except Exception:
            s.font_size = 10

        dens = self._vars["row_density"].get()
        s.row_height = 23 if "Compact" in dens else (32 if "Comfortable" in dens else 27)

        s.alternating_rows = bool(self._vars["alternating_rows"].get())
        s.show_gridlines = bool(self._vars["show_gridlines"].get())
        s.startup_mode = self._vars["startup_mode"].get()
        s.custom_startup_path = self._vars["custom_startup_path"].get().strip()
        s.show_command_bar = bool(self._vars["show_command_bar"].get())
        s.enable_disk_lens = bool(self._vars["enable_disk_lens"].get())
        s.enable_vault_drive = bool(self._vars["enable_vault_drive"].get())
        s.show_sidebar = bool(self._vars["show_sidebar"].get())
        s.show_preview = bool(self._vars["show_preview"].get())
        s.show_filter_bar = bool(self._vars["show_filter_bar"].get())
        s.show_extensions = bool(self._vars["show_extensions"].get())
        s.show_checkboxes = bool(self._vars["show_checkboxes"].get())
        s.col_path = bool(self._vars["col_path"].get())
        s.col_size = bool(self._vars["col_size"].get())
        s.col_type = bool(self._vars["col_type"].get())
        s.col_modified = bool(self._vars["col_modified"].get())
        s.col_attr = bool(self._vars["col_attr"].get())
        s.date_format = self._vars["date_format"].get()
        s.show_hidden = bool(self._vars["show_hidden"].get())
        s.folders_first = bool(self._vars["folders_first"].get())
        s.single_click_open = bool(self._vars["single_click_open"].get())
        s.confirm_delete = bool(self._vars["confirm_delete"].get())
        s.default_scope_folder = bool(self._vars["default_scope_folder"].get())
        s.resolve_exe_icons = bool(self._vars["resolve_exe_icons"].get())
        try:
            s.search_debounce_ms = int(self._vars["search_debounce_str"].get())
        except Exception:
            s.search_debounce_ms = 45
        s.exclude_extensions_enabled = bool(self._vars["exclude_extensions_enabled"].get())
        s.excluded_extensions = self._vars["excluded_extensions"].get().strip()
        return s

    def _apply_now(self) -> None:
        s = self._collect_settings()
        self.working = s
        cfg.save_settings(s)
        self.on_apply(s)

    def _save_and_close(self) -> None:
        self._apply_now()
        self.destroy()

    def _reset_defaults(self) -> None:
        self.working = cfg.AppSettings(last_folder=self.working.last_folder)
        self._load_into_vars(self.working)
        self._apply_now()
