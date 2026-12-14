"""Persistent settings schema, presets, and JSON storage for BlackExplorer."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
import re
from typing import Dict, List, Tuple

SETTINGS_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "BlackExplorer")
SETTINGS_PATH = os.path.join(SETTINGS_DIR, "settings.json")

ACCENT_PRESETS: List[Tuple[str, str]] = [
    ("Electric Blue", "#3B82F6"),
    ("Cyan", "#06B6D4"),
    ("Violet", "#8B5CF6"),
    ("Emerald", "#10B981"),
    ("Amber", "#F59E0B"),
    ("Crimson", "#EF4444"),
    ("Pure White", "#E5E5E5"),
]

BG_PRESETS: Dict[str, Tuple[str, str, str, str]] = {
    # name: (bg_main, bg_elevated, bg_control, bg_hover)
    "OLED Pure Black": ("#000000", "#080808", "#0F0F0F", "#161616"),
    "Obsidian": ("#050507", "#0B0C10", "#121318", "#1A1C22"),
    "Charcoal": ("#0C0D10", "#13151A", "#1A1D24", "#232730"),
    "Midnight Navy": ("#050914", "#0A1124", "#101A33", "#182545"),
    "Graphite Slate": ("#121417", "#1A1D22", "#22262D", "#2B303A"),
    "Crimson Night": ("#0B0507", "#14090D", "#1E0E14", "#29141C"),
    "Forest Abyss": ("#040B08", "#09140F", "#0F1E17", "#162A21"),
    "Clean Light": ("#F5F6F8", "#FFFFFF", "#EAECEF", "#DFE3E8"),
}


def is_valid_hex(color: str) -> bool:
    return bool(isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color.strip()))


def parse_excluded_extensions(raw: str) -> List[str]:
    """Normalize a comma/semicolon/space-separated extension list into lowercase names without dots."""
    if not isinstance(raw, str) or not raw.strip():
        return []
    seen = set()
    out: List[str] = []
    for tok in re.split(r"[,;\s]+", raw.strip()):
        ext = tok.strip().lstrip(".*").lower()
        if ext and ext not in seen:
            seen.add(ext)
            out.append(ext)
    return out


def blend_hex(hex_a: str, hex_b: str, t: float) -> str:
    if not is_valid_hex(hex_a) or not is_valid_hex(hex_b):
        return hex_a if is_valid_hex(hex_a) else "#3B82F6"
    t = max(0.0, min(1.0, t))
    ra, ga, ba = int(hex_a[1:3], 16), int(hex_a[3:5], 16), int(hex_a[5:7], 16)
    rb, gb, bb = int(hex_b[1:3], 16), int(hex_b[3:5], 16), int(hex_b[5:7], 16)
    r = int(ra + (rb - ra) * t)
    g = int(ga + (gb - ga) * t)
    b = int(ba + (bb - ba) * t)
    return f"#{r:02X}{g:02X}{b:02X}"


def default_quick_access() -> List[Dict[str, str]]:
    home = os.path.expanduser("~")
    items = [
        {"label": "This PC", "target": "special:this_pc"},
        {"label": "Recycle Bin", "target": "special:recycle_bin"},
        {"label": "Home", "target": home},
        {"label": "3D Prints", "target": os.path.join(home, "3D_Prints")},
        {"label": "Projects", "target": os.path.join(home, "Projects")},
        {"label": "Desktop", "target": os.path.join(home, "Desktop")},
        {"label": "Downloads", "target": os.path.join(home, "Downloads")},
        {"label": "Documents", "target": os.path.join(home, "Documents")},
        {"label": "Pictures", "target": os.path.join(home, "Pictures")},
        {"label": "Music", "target": os.path.join(home, "Music")},
        {"label": "Videos", "target": os.path.join(home, "Videos")},
        {"label": "AppData", "target": os.environ.get("APPDATA", "")},
        {"label": "Google Drive", "target": "special:google_drive"},
    ]
    return [x for x in items if x["target"].startswith("special:") or (x["target"] and os.path.isdir(x["target"]))]


@dataclass
class AppSettings:
    # Appearance
    bg_preset: str = "OLED Pure Black"
    accent_color: str = "#3B82F6"
    font_family: str = "Segoe UI"
    font_size: int = 10
    row_height: int = 27
    alternating_rows: bool = False
    show_gridlines: bool = False

    # Layout & Columns
    startup_mode: str = "Home"  # Home, This PC, Projects, Downloads, Last Folder, Custom
    custom_startup_path: str = ""
    last_folder: str = ""
    view_mode: str = "details"  # details, list, tiles, small_icons, medium_icons, large_icons, extra_large_icons
    show_sidebar: bool = True
    show_preview: bool = False
    show_filter_bar: bool = True
    show_command_bar: bool = True
    enable_disk_lens: bool = True
    enable_vault_drive: bool = True
    show_extensions: bool = True
    show_checkboxes: bool = False
    col_path: bool = True
    col_size: bool = True
    col_type: bool = True
    col_modified: bool = True
    col_attr: bool = True
    col_widths: Dict[str, int] = field(default_factory=dict)
    date_format: str = "YYYY-MM-DD"  # YYYY-MM-DD, MM/DD/YYYY, Relative
    window_geometry: str = ""
    window_maximized: bool = False
    sidebar_width: int = 215
    preview_width: int = 300

    # Behavior & Everything
    show_hidden: bool = False
    folders_first: bool = True
    search_debounce_ms: int = 45
    default_scope_folder: bool = False
    single_click_open: bool = False
    confirm_delete: bool = True
    resolve_exe_icons: bool = True
    custom_pins: List[str] = field(default_factory=list)
    custom_filters: List[Dict[str, str]] = field(default_factory=list)
    exclude_extensions_enabled: bool = True
    excluded_extensions: str = ""
    quick_access: List[Dict[str, str]] = field(default_factory=default_quick_access)
    quick_access_customized: bool = False
    recent_paths: List[str] = field(default_factory=list)
    clean_whitelist: List[str] = field(default_factory=list)
    clean_custom_paths: List[str] = field(default_factory=list)

    def get_palette(self) -> Dict[str, str]:
        bg_main, bg_elevated, bg_control, bg_hover = BG_PRESETS.get(
            self.bg_preset, BG_PRESETS["OLED Pure Black"]
        )
        accent = self.accent_color if is_valid_hex(self.accent_color) else "#3B82F6"
        r, g, b = int(bg_main[1:3], 16), int(bg_main[3:5], 16), int(bg_main[5:7], 16)
        is_light = (0.299 * r + 0.587 * g + 0.114 * b) > 128
        if is_light:
            return {
                "bg_main": bg_main,
                "bg_elevated": bg_elevated,
                "bg_control": bg_control,
                "bg_hover": bg_hover,
                "bg_selected": blend_hex(bg_main, accent, 0.18),
                "bg_stripe": blend_hex(bg_main, "#000000", 0.03),
                "gridline": blend_hex(bg_main, "#000000", 0.08),
                "border_hairline": "#D4D7DD",
                "border_subtle": "#E2E5EA",
                "text_primary": "#111827",
                "text_secondary": "#4B5563",
                "text_muted": "#6B7280",
                "text_selected": "#0F172A",
                "text_selected_sub": "#334155",
                "accent": accent,
                "accent_bright": blend_hex(accent, "#000000", 0.15),
            }
        return {
            "bg_main": bg_main,
            "bg_elevated": bg_elevated,
            "bg_control": bg_control,
            "bg_hover": bg_hover,
            "bg_selected": blend_hex(bg_main, accent, 0.24),
            "bg_stripe": blend_hex(bg_main, "#FFFFFF", 0.025),
            "gridline": blend_hex(bg_main, "#FFFFFF", 0.065),
            "border_hairline": "#1E1E1E" if bg_main == "#000000" else blend_hex(bg_main, "#FFFFFF", 0.12),
            "border_subtle": "#161616" if bg_main == "#000000" else blend_hex(bg_main, "#FFFFFF", 0.08),
            "text_primary": "#F5F5F5",
            "text_secondary": "#8C8C8C",
            "text_muted": "#555555",
            "text_selected": "#FFFFFF",
            "text_selected_sub": "#B8C7E0",
            "accent": accent,
            "accent_bright": blend_hex(accent, "#FFFFFF", 0.28),
        }

    def resolve_startup_path(self) -> str | None:
        home = os.path.expanduser("~")
        if self.startup_mode == "This PC":
            return None
        if self.startup_mode == "Projects":
            p = os.path.join(home, "Projects")
            return p if os.path.isdir(p) else home
        if self.startup_mode == "Downloads":
            p = os.path.join(home, "Downloads")
            return p if os.path.isdir(p) else home
        if self.startup_mode == "Last Folder" and self.last_folder and os.path.isdir(self.last_folder):
            return self.last_folder
        if self.startup_mode == "Custom" and self.custom_startup_path and os.path.isdir(self.custom_startup_path):
            return self.custom_startup_path
        return home


def load_settings() -> AppSettings:
    s = AppSettings()
    if not os.path.isfile(SETTINGS_PATH):
        return s
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            return s
        defaults = asdict(s)
        for k, default_val in defaults.items():
            if k not in raw:
                continue
            val = raw[k]
            if isinstance(default_val, bool):
                setattr(s, k, bool(val))
            elif isinstance(default_val, int):
                try:
                    setattr(s, k, int(val))
                except Exception:
                    pass
            elif isinstance(default_val, list) and isinstance(val, list):
                if k == "quick_access":
                    qa = []
                    for item in val:
                        if isinstance(item, dict) and isinstance(item.get("label"), str) and isinstance(item.get("target"), str):
                            qa.append({"label": item["label"], "target": item["target"]})
                    setattr(s, k, qa)
                else:
                    setattr(s, k, [str(x) for x in val if isinstance(x, str)])
            elif isinstance(default_val, dict) and isinstance(val, dict):
                cleaned = {}
                for dk, dv in val.items():
                    if isinstance(dk, str):
                        try:
                            cleaned[dk] = max(44, min(1200, int(dv)))
                        except Exception:
                            pass
                setattr(s, k, cleaned)
            elif isinstance(default_val, str) and isinstance(val, str):
                setattr(s, k, val)
        # Clamp sensible bounds
        if not s.quick_access_customized and s.custom_pins:
            existing = {os.path.normcase(x.get("target", "")) for x in s.quick_access}
            for cp in s.custom_pins:
                if cp and os.path.isdir(cp) and os.path.normcase(cp) not in existing:
                    s.quick_access.append({"label": os.path.basename(cp.rstrip("\\")) or cp, "target": cp})
                    existing.add(os.path.normcase(cp))
        s.font_size = max(8, min(14, s.font_size))
        s.row_height = max(21, min(40, s.row_height))
        s.search_debounce_ms = max(15, min(500, s.search_debounce_ms))
        s.sidebar_width = max(145, min(480, s.sidebar_width))
        s.preview_width = max(180, min(600, s.preview_width))
        if s.view_mode not in {
            "details", "list", "tiles", "small_icons",
            "medium_icons", "large_icons", "extra_large_icons",
        }:
            s.view_mode = "details"
        if not is_valid_hex(s.accent_color):
            s.accent_color = "#3B82F6"
        if s.bg_preset not in BG_PRESETS:
            s.bg_preset = "OLED Pure Black"
    except Exception:
        pass
    return s


def save_settings(s: AppSettings) -> None:
    os.makedirs(SETTINGS_DIR, exist_ok=True)
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(asdict(s), fh, indent=2)
    os.replace(tmp, SETTINGS_PATH)
