"""Zero-dependency Win32 shell helpers (pure ctypes + stdlib) for BlackExplorer."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import shutil
import struct
import subprocess
import threading
import tkinter as tk
from typing import Callable, Dict, List, Optional, Set, Tuple
import zipfile
import zlib

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
ole32 = ctypes.WinDLL("ole32", use_last_error=True)

SHGFI_ICON = 0x000000100
SHGFI_SMALLICON = 0x000000001
SHGFI_USEFILEATTRIBUTES = 0x000000010
FILE_ATTRIBUTE_DIRECTORY = 0x00000010
FILE_ATTRIBUTE_NORMAL = 0x00000080

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DI_NORMAL = 0x0003

CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040

FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class SHFILEINFOW(ctypes.Structure):
    _fields_ = [
        ("hIcon", wintypes.HICON),
        ("iIcon", ctypes.c_int),
        ("dwAttributes", wintypes.DWORD),
        ("szDisplayName", wintypes.WCHAR * 260),
        ("szTypeName", wintypes.WCHAR * 80),
    ]


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", wintypes.LPVOID),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIcon", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", wintypes.LPVOID),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


shell32.SHGetFileInfoW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(SHFILEINFOW), wintypes.UINT, wintypes.UINT
]
shell32.SHGetFileInfoW.restype = wintypes.DWORD
shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
shell32.ShellExecuteExW.restype = wintypes.BOOL
shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
shell32.SHFileOperationW.restype = ctypes.c_int
shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
shell32.DragQueryFileW.restype = wintypes.UINT

user32.DestroyIcon.argtypes = [wintypes.HICON]
user32.DestroyIcon.restype = wintypes.BOOL
user32.DrawIconEx.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.HICON,
    ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.HBRUSH, wintypes.UINT,
]
user32.DrawIconEx.restype = wintypes.BOOL
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL
user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
user32.RegisterClipboardFormatW.restype = wintypes.UINT

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalSize.restype = ctypes.c_size_t
kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.restype = wintypes.HGLOBAL

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP

_ICON_CACHE: Dict[str, tk.PhotoImage] = {}


def apply_pure_black_dwm(hwnd: int) -> None:
    if not hwnd:
        return
    try:
        dark = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark), ctypes.sizeof(dark))
        black = ctypes.c_int(0x00000000)
        dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_CAPTION_COLOR, ctypes.byref(black), ctypes.sizeof(black))
        border = ctypes.c_int(0x00242424)
        dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR, ctypes.byref(border), ctypes.sizeof(border))
    except Exception:
        pass


def _bgra_to_png(bgra: bytes, width: int, height: int) -> bytes:
    """Encode raw top-down 32-bit BGRA bytes into a valid RGBA PNG in pure stdlib."""
    stride = width * 4
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # filter type 0
        row = bgra[y * stride : (y + 1) * stride]
        for x in range(0, stride, 4):
            # BGRA -> RGBA
            rows.append(row[x + 2])
            rows.append(row[x + 1])
            rows.append(row[x])
            rows.append(row[x + 3])

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), 6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _hicon_to_png(hicon: int, size: int = 16) -> Optional[bytes]:
    if not hicon:
        return None
    memdc = gdi32.CreateCompatibleDC(None)
    if not memdc:
        return None
    hbmp = None
    old_obj = None
    try:
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = size
        bmi.bmiHeader.biHeight = -size
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0

        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(memdc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            return None

        old_obj = gdi32.SelectObject(memdc, hbmp)
        buf_size = size * size * 4
        ctypes.memset(bits_ptr, 0, buf_size)
        user32.DrawIconEx(memdc, 0, 0, hicon, size, size, 0, None, DI_NORMAL)
        raw = ctypes.string_at(bits_ptr.value, buf_size)
        return _bgra_to_png(raw, size, size)
    except Exception:
        return None
    finally:
        if old_obj:
            gdi32.SelectObject(memdc, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(memdc)


def needs_exact_icon(full_path: str, is_folder: bool, is_root: bool) -> bool:
    if is_root or is_folder:
        return False
    ext = os.path.splitext(full_path)[1].lower()
    return ext in (".exe", ".lnk", ".ico", ".url")


def icon_cache_key(full_path: str, is_folder: bool, is_root: bool) -> str:
    if is_root:
        return f"ROOT:{full_path}"
    if is_folder:
        return "FOLDER"
    ext = os.path.splitext(full_path)[1].lower()
    if ext in (".exe", ".lnk", ".ico", ".url"):
        return f"FILE:{full_path}"
    return f"EXT:{ext}"


def get_cached_icon(key: str) -> Optional[tk.PhotoImage]:
    return _ICON_CACHE.get(key)


def extract_icon_png(full_path: str, is_folder: bool, is_root: bool = False, allow_disk: bool = True) -> Optional[bytes]:
    """Thread-safe: returns PNG bytes without touching Tkinter."""
    shfi = SHFILEINFOW()
    flags = SHGFI_ICON | SHGFI_SMALLICON
    attrs = 0

    if not is_root:
        if is_folder:
            flags |= SHGFI_USEFILEATTRIBUTES
            attrs = FILE_ATTRIBUTE_DIRECTORY
        elif not allow_disk or not needs_exact_icon(full_path, is_folder, is_root) or not os.path.exists(full_path):
            flags |= SHGFI_USEFILEATTRIBUTES
            attrs = FILE_ATTRIBUTE_NORMAL

    res = shell32.SHGetFileInfoW(full_path, attrs, ctypes.byref(shfi), ctypes.sizeof(shfi), flags)
    if not res or not shfi.hIcon:
        return None

    hicon = shfi.hIcon
    try:
        return _hicon_to_png(hicon, 16)
    finally:
        user32.DestroyIcon(hicon)


def store_png_icon(key: str, png_bytes: bytes) -> tk.PhotoImage:
    """Main-thread only: creates tk.PhotoImage from PNG bytes and caches under key."""
    if len(_ICON_CACHE) > 2500:
        for k in [k for k in list(_ICON_CACHE.keys()) if k.startswith("FILE:")][:1000]:
            _ICON_CACHE.pop(k, None)
    photo = tk.PhotoImage(data=png_bytes)
    _ICON_CACHE[key] = photo
    return photo


def get_fast_shell_icon(full_path: str, is_folder: bool, is_root: bool = False) -> Optional[tk.PhotoImage]:
    exact_key = icon_cache_key(full_path, is_folder, is_root)
    cached = _ICON_CACHE.get(exact_key)
    if cached is not None:
        return cached

    ext = "" if is_folder else os.path.splitext(full_path)[1].lower()
    fast_key = f"ROOT:{full_path}" if is_root else ("FOLDER" if is_folder else f"EXT:{ext}")
    cached_fast = _ICON_CACHE.get(fast_key)
    if cached_fast is not None:
        return cached_fast

    png = extract_icon_png(full_path, is_folder, is_root, allow_disk=is_root)
    if png is None:
        return None
    photo = tk.PhotoImage(data=png)
    _ICON_CACHE[fast_key] = photo
    return photo


def get_shell_icon(full_path: str, is_folder: bool, is_root: bool = False) -> Optional[tk.PhotoImage]:
    return get_fast_shell_icon(full_path, is_folder, is_root)


def open_item(path: str) -> None:
    os.startfile(path)


def open_with(path: str) -> None:
    subprocess.Popen(["rundll32.exe", "shell32.dll,OpenAs_RunDLL", path])


def show_properties(path: str) -> None:
    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(sei)
    sei.fMask = 0x0000000C
    sei.lpVerb = "properties"
    sei.lpFile = path
    sei.nShow = 5
    shell32.ShellExecuteExW(ctypes.byref(sei))


def reveal_in_explorer(path: str) -> None:
    clean = os.path.normpath(os.path.abspath(path)).replace('"', "")
    subprocess.Popen(["explorer.exe", f'/select,"{clean}"'])


def open_in_terminal(path: str, is_folder: bool) -> None:
    target = path if is_folder else os.path.dirname(path)
    if not target or not os.path.isdir(target):
        return
    wt = shutil.which("wt.exe") or os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Microsoft\WindowsApps\wt.exe")
    if wt and os.path.isfile(wt):
        subprocess.Popen([wt, "-d", target])
    else:
        escaped = target.replace("'", "''")
        subprocess.Popen(["powershell.exe", "-NoExit", "-Command", f"Set-Location -LiteralPath '{escaped}'"])


def _find_everything_exe() -> Optional[str]:
    for name in ("Everything.exe", "Everything64.exe"):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Everything", "Everything.exe"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Everything 1.5a", "Everything64.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Everything", "Everything.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Everything", "Everything.exe"),
    ]
    for exe in candidates:
        if exe and os.path.isfile(exe):
            return exe
    return None


def open_in_everything_gui(query: str) -> None:
    exe = _find_everything_exe()
    if exe:
        args = [exe] + (["-s", query] if query.strip() else [])
        subprocess.Popen(args)


def start_everything_background() -> None:
    exe = _find_everything_exe()
    if exe:
        subprocess.Popen([exe, "-startup"])


def find_google_drive_exe() -> Optional[str]:
    base = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Google", "Drive File Stream")
    if not os.path.isdir(base):
        return None
    try:
        versions = sorted(os.listdir(base), reverse=True)
        for ver in versions:
            cand = os.path.join(base, ver, "GoogleDriveFS.exe")
            if os.path.isfile(cand):
                return cand
    except Exception:
        pass
    return None


def get_google_drive_root() -> Optional[str]:
    for letter in "GFGHIJKLMNOPQRSTUVWXYZDE":
        cand = f"{letter}:\\My Drive"
        if os.path.isdir(cand):
            return cand
    return None


def mount_google_drive() -> bool:
    exe = find_google_drive_exe()
    if not exe:
        return False
    try:
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        subprocess.Popen(
            [exe, "--startup_mode"],
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
            close_fds=True,
        )
        return True
    except Exception:
        return False


def _alloc_hglobal(data: bytes) -> int:
    h = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(data))
    if not h:
        raise MemoryError("GlobalAlloc failed")
    ptr = kernel32.GlobalLock(h)
    if not ptr:
        kernel32.GlobalFree(h)
        raise MemoryError("GlobalLock failed")
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(h)
    return h


def _open_clipboard(retries: int = 6) -> bool:
    import time
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.015)
    return False


def copy_files_to_clipboard(paths: List[str], cut: bool = False) -> None:
    if not paths:
        return
    files_bytes = ("\0".join(paths) + "\0\0").encode("utf-16le")
    dropfiles = struct.pack("<IiiII", 20, 0, 0, 0, 1)  # pFiles=20, pt=(0,0), fNC=0, fWide=1
    hdrop = _alloc_hglobal(dropfiles + files_bytes)
    heff = _alloc_hglobal(struct.pack("<I", 2 if cut else 5))
    drop_effect_fmt = user32.RegisterClipboardFormatW("Preferred DropEffect")

    if not _open_clipboard():
        kernel32.GlobalFree(hdrop)
        kernel32.GlobalFree(heff)
        return
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_HDROP, hdrop):
            kernel32.GlobalFree(hdrop)
        if not user32.SetClipboardData(drop_effect_fmt, heff):
            kernel32.GlobalFree(heff)
    finally:
        user32.CloseClipboard()


def has_clipboard_files() -> bool:
    try:
        return bool(user32.IsClipboardFormatAvailable(CF_HDROP))
    except Exception:
        return False


def _unique_dest_path(target: str) -> str:
    if not os.path.exists(target):
        return target
    parent = os.path.dirname(target)
    base = os.path.basename(target)
    stem, ext = (base, "") if os.path.isdir(target) else os.path.splitext(base)
    for i in range(1, 1000):
        cand = os.path.join(parent, f"{stem} ({i}){ext}")
        if not os.path.exists(cand):
            return cand
    return target


def paste_files_from_clipboard(dest_dir: str) -> int:
    if not dest_dir or not os.path.isdir(dest_dir):
        return 0
    drop_effect_fmt = user32.RegisterClipboardFormatW("Preferred DropEffect")
    if not _open_clipboard():
        return 0
    files: List[str] = []
    is_cut = False
    try:
        if not user32.IsClipboardFormatAvailable(CF_HDROP):
            return 0
        hdrop = user32.GetClipboardData(CF_HDROP)
        if hdrop:
            cnt = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
            for i in range(cnt):
                nchars = shell32.DragQueryFileW(hdrop, i, None, 0)
                if nchars > 0:
                    buf = ctypes.create_unicode_buffer(nchars + 1)
                    shell32.DragQueryFileW(hdrop, i, buf, nchars + 1)
                    files.append(buf.value)
        if user32.IsClipboardFormatAvailable(drop_effect_fmt):
            heff = user32.GetClipboardData(drop_effect_fmt)
            if heff and kernel32.GlobalSize(heff) >= 4:
                ptr = kernel32.GlobalLock(heff)
                if ptr:
                    try:
                        eff = struct.unpack("<I", ctypes.string_at(ptr, 4))[0]
                        is_cut = (eff & 2) != 0 and (eff & 1) == 0
                    finally:
                        kernel32.GlobalUnlock(heff)
    finally:
        user32.CloseClipboard()

    count = 0
    for src in files:
        if not src or not os.path.exists(src):
            continue
        src_clean = os.path.abspath(src.rstrip("\\"))
        dest_clean = os.path.abspath(dest_dir.rstrip("\\"))
        if is_cut and os.path.normcase(os.path.dirname(src_clean)) == os.path.normcase(dest_clean):
            continue
        dst = _unique_dest_path(os.path.join(dest_clean, os.path.basename(src_clean)))
        try:
            if is_cut:
                shutil.move(src_clean, dst)
            elif os.path.isdir(src_clean):
                shutil.copytree(src_clean, dst)
            else:
                shutil.copy2(src_clean, dst)
            count += 1
        except PermissionError:
            if shell_transfer(src_clean, dst, is_move=is_cut):
                count += 1
        except Exception:
            pass

    if is_cut and count > 0 and _open_clipboard():
        try:
            user32.EmptyClipboard()
        finally:
            user32.CloseClipboard()
    return count


def delete_to_recycle_bin(paths: List[str], hwnd: int = 0) -> tuple[bool, str]:
    if not paths:
        return False, ""
    clean = [os.path.abspath(p.rstrip("\\")) if len(p.rstrip("\\")) > 2 else p for p in paths]
    buf = ctypes.create_unicode_buffer("\0".join(clean) + "\0\0")
    op = SHFILEOPSTRUCTW()
    op.hwnd = hwnd
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
    rc = shell32.SHFileOperationW(ctypes.byref(op))
    if rc == 0 and not op.fAnyOperationsAborted:
        return True, ""
    if op.fAnyOperationsAborted:
        return False, "Delete cancelled."
    return False, f"Shell delete failed (error 0x{rc:X})."


def show_native_context_menu(hwnd: int, path: str) -> None:
    """Invoke the native Windows Explorer shell context menu via pure ctypes COM."""
    if _show_native_context_menu_ctypes(hwnd, [path]):
        return
    show_properties(path)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "_GUID":
        import uuid
        u = uuid.UUID(s)
        b = u.bytes_le
        g = cls()
        ctypes.memmove(ctypes.byref(g), b, 16)
        return g


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class _BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", ctypes.c_void_p),
    ]


class _CMINVOKECOMMANDINFOEX(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.DWORD),
        ("hwnd", wintypes.HWND),
        ("lpVerb", ctypes.c_void_p),
        ("lpParameters", wintypes.LPCSTR),
        ("lpDirectory", wintypes.LPCSTR),
        ("nShow", ctypes.c_int),
        ("dwHotKey", wintypes.DWORD),
        ("hIcon", wintypes.HANDLE),
        ("lpTitle", wintypes.LPCSTR),
        ("lpVerbW", wintypes.LPCWSTR),
        ("lpParametersW", wintypes.LPCWSTR),
        ("lpDirectoryW", wintypes.LPCWSTR),
        ("lpTitleW", wintypes.LPCWSTR),
        ("ptInvoke", wintypes.POINT),
    ]


_IID_IShellFolder = _GUID.from_str("000214E6-0000-0000-C000-000000000046")
_IID_IContextMenu = _GUID.from_str("000214E4-0000-0000-C000-000000000046")
_IID_IShellItemImageFactory = _GUID.from_str("BCC18B79-BA16-442F-80C4-8A59C30C463B")
_CLSID_ShellLink = _GUID.from_str("00021401-0000-0000-C000-000000000046")
_IID_IShellLinkW = _GUID.from_str("000214F9-0000-0000-C000-000000000046")
_IID_IPersistFile = _GUID.from_str("0000010B-0000-0000-C000-000000000046")


def _com_vtable_fn(obj_ptr: ctypes.c_void_p, index: int, restype, *argtypes):
    vtbl = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    fn_addr = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[index]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)


def _com_release(obj_ptr: ctypes.c_void_p) -> None:
    if obj_ptr:
        try:
            rel = _com_vtable_fn(obj_ptr, 2, wintypes.ULONG)
            rel(obj_ptr)
        except Exception:
            pass


def _show_native_context_menu_ctypes(hwnd: int, paths: List[str]) -> bool:
    if not paths:
        return False
    target = paths[0]
    if not os.path.exists(target):
        return False

    ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    pidl = ctypes.c_void_p()
    parent_folder = ctypes.c_void_p()
    rel_pidl = ctypes.c_void_p()
    ctx_menu = ctypes.c_void_p()
    hmenu = None
    try:
        shell32.SHParseDisplayName.argtypes = [
            wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        shell32.SHParseDisplayName.restype = ctypes.c_long
        hr = shell32.SHParseDisplayName(target, None, ctypes.byref(pidl), 0, None)
        if hr != 0 or not pidl:
            return False

        shell32.SHBindToParent.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHBindToParent.restype = ctypes.c_long
        hr = shell32.SHBindToParent(pidl, ctypes.byref(_IID_IShellFolder), ctypes.byref(parent_folder), ctypes.byref(rel_pidl))
        if hr != 0 or not parent_folder:
            return False

        # IShellFolder::GetUIObjectOf is vtable index 10
        get_ui = _com_vtable_fn(
            parent_folder, 10, ctypes.c_long,
            wintypes.HWND, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(_GUID), ctypes.POINTER(wintypes.UINT), ctypes.POINTER(ctypes.c_void_p),
        )
        apidl = (ctypes.c_void_p * 1)(rel_pidl)
        hr = get_ui(parent_folder, hwnd, 1, apidl, ctypes.byref(_IID_IContextMenu), None, ctypes.byref(ctx_menu))
        if hr != 0 or not ctx_menu:
            return False

        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return False

        # IContextMenu::QueryContextMenu is vtable index 3
        query_cm = _com_vtable_fn(
            ctx_menu, 3, ctypes.c_long,
            wintypes.HMENU, wintypes.UINT, wintypes.UINT, wintypes.UINT, wintypes.UINT,
        )
        # CMF_NORMAL | CMF_EXPLORE | CMF_EXTENDEDVERBS = 0x00000000 | 0x00000004 | 0x00000100
        hr = query_cm(ctx_menu, hmenu, 0, 1, 0x7FFF, 0x00000104)
        if hr < 0:
            return False

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(hwnd)
        # TPM_RETURNCMD | TPM_LEFTALIGN | TPM_RIGHTBUTTON = 0x0100 | 0x0000 | 0x0002
        cmd = user32.TrackPopupMenuEx(hmenu, 0x0102, pt.x, pt.y, hwnd, None)
        if cmd > 0:
            ici = _CMINVOKECOMMANDINFOEX()
            ici.cbSize = ctypes.sizeof(_CMINVOKECOMMANDINFOEX)
            ici.fMask = 0x00004000  # CMIC_MASK_UNICODE
            ici.hwnd = hwnd
            ici.lpVerb = ctypes.c_void_p(cmd - 1)
            ici.lpVerbW = ctypes.cast(ctypes.c_void_p(cmd - 1), wintypes.LPCWSTR)
            ici.nShow = 1  # SW_SHOWNORMAL
            ici.ptInvoke = pt
            # IContextMenu::InvokeCommand is vtable index 4
            invoke_cm = _com_vtable_fn(ctx_menu, 4, ctypes.c_long, ctypes.POINTER(_CMINVOKECOMMANDINFOEX))
            invoke_cm(ctx_menu, ctypes.byref(ici))
        return True
    except Exception:
        return False
    finally:
        if hmenu:
            user32.DestroyMenu(hmenu)
        _com_release(ctx_menu)
        _com_release(parent_folder)
        if pidl:
            ole32.CoTaskMemFree(pidl)
        ole32.CoUninitialize()


gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
gdi32.GetObjectW.restype = ctypes.c_int
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.GetDIBits.argtypes = [
    wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
    ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
]
gdi32.GetDIBits.restype = ctypes.c_int
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL


def _hbitmap_to_png(hbmp: int) -> Optional[bytes]:
    if not hbmp:
        return None
    bm = _BITMAP()
    if not gdi32.GetObjectW(hbmp, ctypes.sizeof(bm), ctypes.byref(bm)):
        return None
    w, h = bm.bmWidth, bm.bmHeight
    if w <= 0 or h <= 0:
        return None
    memdc = gdi32.CreateCompatibleDC(None)
    if not memdc:
        return None
    try:
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        rows = gdi32.GetDIBits(memdc, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
        if rows <= 0:
            return None
        return _bgra_to_png(buf.raw, w, h)
    finally:
        gdi32.DeleteDC(memdc)


def extract_thumbnail_png(path: str, size: int = 96) -> Optional[bytes]:
    """Extract a Windows Shell thumbnail or high-res icon via IShellItemImageFactory."""
    if not path:
        return None
    co_hr = ole32.CoInitializeEx(None, 2)
    factory = ctypes.c_void_p()
    hbmp = wintypes.HBITMAP()
    try:
        shell32.SHCreateItemFromParsingName.argtypes = [
            wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
        hr = shell32.SHCreateItemFromParsingName(path, None, ctypes.byref(_IID_IShellItemImageFactory), ctypes.byref(factory))
        if hr != 0 or not factory:
            return None
        # IShellItemImageFactory::GetImage is vtable index 3
        get_img = _com_vtable_fn(
            factory, 3, ctypes.c_long,
            _SIZE, ctypes.c_int, ctypes.POINTER(wintypes.HBITMAP),
        )
        sz = _SIZE(size, size)
        # SIIGBF_RESIZETOFIT = 0x00, fallback SIIGBF_ICONONLY = 0x04
        hr = get_img(factory, sz, 0x00, ctypes.byref(hbmp))
        if (hr != 0 or not hbmp) and not hbmp:
            hr = get_img(factory, sz, 0x04, ctypes.byref(hbmp))
        if hr != 0 or not hbmp:
            return None
        return _hbitmap_to_png(hbmp.value)
    except Exception:
        return None
    finally:
        if hbmp:
            gdi32.DeleteObject(hbmp)
        _com_release(factory)
        if co_hr >= 0:
            ole32.CoUninitialize()


def is_admin() -> bool:
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(script_path: str, target_path: str = "") -> bool:
    import sys
    cmd_args = [os.path.abspath(script_path)]
    if target_path:
        cmd_args.append(os.path.abspath(target_path))
    params = subprocess.list2cmdline(cmd_args)
    rc = shell32.ShellExecuteW(None, "runas", sys.executable, params, os.path.dirname(script_path) or None, 1)
    return rc > 32


def shell_transfer(src: str, dst: str, is_move: bool = False, hwnd: int = 0) -> bool:
    """Copy or move via Windows Shell (SHFileOperationW), triggering native UAC elevation if needed."""
    src_clean = os.path.abspath(src.rstrip("\\"))
    dst_clean = os.path.abspath(dst.rstrip("\\"))
    op = SHFILEOPSTRUCTW()
    op.hwnd = hwnd
    op.wFunc = 0x0001 if is_move else 0x0002  # FO_MOVE / FO_COPY
    op.pFrom = ctypes.cast(ctypes.create_unicode_buffer(src_clean + "\0\0"), wintypes.LPCWSTR)
    op.pTo = ctypes.cast(ctypes.create_unicode_buffer(dst_clean + "\0\0"), wintypes.LPCWSTR)
    op.fFlags = 0x0200  # FOF_NOCONFIRMMKDIR (keeps native UAC/progress UI)
    rc = shell32.SHFileOperationW(ctypes.byref(op))
    return rc == 0 and not op.fAnyOperationsAborted


def shell_rename(src: str, dst: str, hwnd: int = 0) -> bool:
    """Rename via Windows Shell (FO_RENAME), triggering native UAC elevation if needed."""
    src_clean = os.path.abspath(src.rstrip("\\"))
    dst_clean = os.path.abspath(dst.rstrip("\\"))
    op = SHFILEOPSTRUCTW()
    op.hwnd = hwnd
    op.wFunc = 0x0004  # FO_RENAME
    op.pFrom = ctypes.cast(ctypes.create_unicode_buffer(src_clean + "\0\0"), wintypes.LPCWSTR)
    op.pTo = ctypes.cast(ctypes.create_unicode_buffer(dst_clean + "\0\0"), wintypes.LPCWSTR)
    op.fFlags = 0x0200
    rc = shell32.SHFileOperationW(ctypes.byref(op))
    return rc == 0 and not op.fAnyOperationsAborted


def _run_elevated_ps(ps_cmd: str) -> bool:
    import base64
    encoded = base64.b64encode(ps_cmd.encode("utf-16le")).decode("ascii")
    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = "powershell.exe"
    sei.lpParameters = f"-NoProfile -WindowStyle Hidden -EncodedCommand {encoded}"
    sei.nShow = 0
    if not shell32.ShellExecuteExW(ctypes.byref(sei)):
        return False
    if sei.hProcess:
        kernel32.WaitForSingleObject(sei.hProcess, 15000)
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(code))
        kernel32.CloseHandle(sei.hProcess)
        return code.value == 0
    return True


def elevated_mkdir(path: str) -> bool:
    q = path.replace("'", "''")
    return _run_elevated_ps(f"New-Item -ItemType Directory -Path '{q}' -Force | Out-Null")


def elevated_touch(path: str) -> bool:
    q = path.replace("'", "''")
    return _run_elevated_ps(f"New-Item -ItemType File -Path '{q}' -Force | Out-Null")


def run_as_admin(path: str) -> None:
    shell32.ShellExecuteW(None, "runas", path, None, os.path.dirname(path) or None, 1)


def open_recycle_bin() -> None:
    shell32.ShellExecuteW(None, "open", "explorer.exe", "shell:RecycleBinFolder", None, 1)


def empty_recycle_bin(hwnd: int = 0) -> bool:
    try:
        # SHERB_NOCONFIRMATION=1, SHERB_NOPROGRESSUI=2, SHERB_NOSOUND=4
        rc = shell32.SHEmptyRecycleBinW(hwnd, None, 0)
        return rc == 0
    except Exception:
        return False


def delete_permanent(paths: List[str], hwnd: int = 0) -> Tuple[bool, str]:
    if not paths:
        return False, ""
    clean = [os.path.abspath(p.rstrip("\\")) if len(p.rstrip("\\")) > 2 else p for p in paths]
    buf = ctypes.create_unicode_buffer("\0".join(clean) + "\0\0")
    op = SHFILEOPSTRUCTW()
    op.hwnd = hwnd
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
    op.fFlags = FOF_NOCONFIRMATION | FOF_SILENT
    rc = shell32.SHFileOperationW(ctypes.byref(op))
    if rc == 0 and not op.fAnyOperationsAborted:
        return True, ""
    if op.fAnyOperationsAborted:
        return False, "Delete cancelled."
    return False, f"Permanent delete failed (error 0x{rc:X})."


def create_shortcut(target_path: str, lnk_path: str, working_dir: str = "") -> bool:
    ole32.CoInitializeEx(None, 2)
    sl = ctypes.c_void_p()
    pf = ctypes.c_void_p()
    try:
        ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_GUID), ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
        ]
        ole32.CoCreateInstance.restype = ctypes.c_long
        hr = ole32.CoCreateInstance(
            ctypes.byref(_CLSID_ShellLink), None, 1, ctypes.byref(_IID_IShellLinkW), ctypes.byref(sl),
        )
        if hr != 0 or not sl:
            return False
        # IShellLinkW::SetPath = 20, SetWorkingDirectory = 9
        set_path = _com_vtable_fn(sl, 20, ctypes.c_long, wintypes.LPCWSTR)
        set_path(sl, target_path)
        wdir = working_dir or (target_path if os.path.isdir(target_path) else os.path.dirname(target_path))
        if wdir:
            set_wd = _com_vtable_fn(sl, 9, ctypes.c_long, wintypes.LPCWSTR)
            set_wd(sl, wdir)
        # QueryInterface (0) for IPersistFile
        qi = _com_vtable_fn(sl, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))
        hr = qi(sl, ctypes.byref(_IID_IPersistFile), ctypes.byref(pf))
        if hr != 0 or not pf:
            return False
        # IPersistFile::Save = 6
        save_fn = _com_vtable_fn(pf, 6, ctypes.c_long, wintypes.LPCWSTR, wintypes.BOOL)
        return save_fn(pf, lnk_path, True) == 0
    except Exception:
        return False
    finally:
        _com_release(pf)
        _com_release(sl)
        ole32.CoUninitialize()


def get_clipboard_cut_paths() -> Set[str]:
    out: Set[str] = set()
    drop_effect_fmt = user32.RegisterClipboardFormatW("Preferred DropEffect")
    if not _open_clipboard(retries=2):
        return out
    try:
        if not user32.IsClipboardFormatAvailable(CF_HDROP):
            return out
        is_cut = False
        if user32.IsClipboardFormatAvailable(drop_effect_fmt):
            heff = user32.GetClipboardData(drop_effect_fmt)
            if heff and kernel32.GlobalSize(heff) >= 4:
                ptr = kernel32.GlobalLock(heff)
                if ptr:
                    try:
                        eff = struct.unpack("<I", ctypes.string_at(ptr, 4))[0]
                        is_cut = (eff & 2) != 0 and (eff & 1) == 0
                    finally:
                        kernel32.GlobalUnlock(heff)
        if not is_cut:
            return out
        hdrop = user32.GetClipboardData(CF_HDROP)
        if hdrop:
            cnt = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
            for i in range(cnt):
                nchars = shell32.DragQueryFileW(hdrop, i, None, 0)
                if nchars > 0:
                    buf = ctypes.create_unicode_buffer(nchars + 1)
                    shell32.DragQueryFileW(hdrop, i, buf, nchars + 1)
                    out.add(os.path.normcase(os.path.abspath(buf.value)))
    except Exception:
        pass
    finally:
        user32.CloseClipboard()
    return out


def unmount_google_drive() -> bool:
    try:
        res = subprocess.run(
            ["taskkill", "/F", "/IM", "GoogleDriveFS.exe"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
            timeout=5,
        )
        return res.returncode == 0
    except Exception:
        return False


def get_drive_type_label(drive_root: str) -> str:
    try:
        dt = kernel32.GetDriveTypeW(drive_root)
        return {
            2: "Removable Disk",
            3: "Local Disk",
            4: "Network Drive",
            5: "Optical Drive",
            6: "RAM Disk",
        }.get(dt, "Drive")
    except Exception:
        return "Drive"


def get_drive_fs(drive_root: str) -> str:
    try:
        fs_buf = ctypes.create_unicode_buffer(64)
        ok = kernel32.GetVolumeInformationW(drive_root, None, 0, None, None, None, fs_buf, 64)
        return fs_buf.value if ok and fs_buf.value else ""
    except Exception:
        return ""


def extract_zip(zip_path: str, dest_dir: str, progress_cb: Optional[Callable[[int, int], None]] = None) -> int:
    base_dest = os.path.abspath(dest_dir)
    os.makedirs(base_dest, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        total = len(infos)
        for idx, info in enumerate(infos, 1):
            member_dest = os.path.abspath(os.path.join(base_dest, info.filename))
            if member_dest != base_dest and not member_dest.startswith(base_dest + os.sep):
                raise ValueError(f"Unsafe archive path blocked: {info.filename}")
            zf.extract(info, base_dest)
            if progress_cb:
                progress_cb(idx, total)
        return total


def create_zip(paths: List[str], dest_zip: str, progress_cb: Optional[Callable[[int, int], None]] = None) -> int:
    all_files: List[Tuple[str, str]] = []
    for p in paths:
        p = os.path.abspath(p)
        base_parent = os.path.dirname(p)
        if os.path.isdir(p):
            for dirpath, _dirnames, filenames in os.walk(p):
                for fn in filenames:
                    full = os.path.join(dirpath, fn)
                    all_files.append((full, os.path.relpath(full, base_parent)))
        elif os.path.isfile(p):
            all_files.append((p, os.path.basename(p)))
    total = len(all_files)
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, (full, arc) in enumerate(all_files, 1):
            zf.write(full, arc)
            if progress_cb:
                progress_cb(idx, total)
    return total


class DirectoryWatcher:
    """Passive Win32 ReadDirectoryChangesW watcher for automatic folder refresh."""

    def __init__(self, path: str, on_change: Callable[[], None]) -> None:
        self.path = path
        self.on_change = on_change
        self._stop = False
        self._handle = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop = True
        h = self._handle
        if h:
            try:
                kernel32.CancelIoEx(h, None)
            except Exception:
                pass
            try:
                kernel32.CloseHandle(h)
            except Exception:
                pass
            self._handle = None

    def _run(self) -> None:
        FILE_LIST_DIRECTORY = 0x0001
        FILE_SHARE_ALL = 0x0001 | 0x0002 | 0x0004
        OPEN_EXISTING = 3
        FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
        NOTIFY_FILTER = 0x0001 | 0x0002 | 0x0004 | 0x0008 | 0x0010  # name, dir, attr, size, write

        h = kernel32.CreateFileW(
            self.path,
            FILE_LIST_DIRECTORY,
            FILE_SHARE_ALL,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if not h or h == wintypes.HANDLE(-1).value:
            return
        self._handle = h
        buf = ctypes.create_string_buffer(8192)
        bytes_ret = wintypes.DWORD()
        try:
            while not self._stop:
                ok = kernel32.ReadDirectoryChangesW(
                    h,
                    buf,
                    len(buf),
                    False,
                    NOTIFY_FILTER,
                    ctypes.byref(bytes_ret),
                    None,
                    None,
                )
                if self._stop or not ok:
                    break
                if bytes_ret.value > 0:
                    self.on_change()
        except Exception:
            pass
        finally:
            if self._handle:
                try:
                    kernel32.CloseHandle(self._handle)
                except Exception:
                    pass
                self._handle = None


_DROP_HOOKS: Dict[int, tuple] = {}


def enable_drop_files(hwnd: int, on_drop: Callable[[List[str], int, int], None]) -> None:
    """Enable native Windows WM_DROPFILES (Explorer -> BlackExplorer) via ctypes WndProc subclass."""
    if not hwnd or hwnd in _DROP_HOOKS:
        return
    WM_DROPFILES = 0x0233
    GWLP_WNDPROC = -4
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallWindowProcW.restype = LRESULT
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragFinish.argtypes = [wintypes.HANDLE]

    shell32.DragAcceptFiles(hwnd, True)
    prev_proc = ctypes.c_void_p()

    def wnd_proc(h, msg, wp, lp):
        if msg == WM_DROPFILES:
            hdrop = wintypes.HANDLE(wp)
            files: List[str] = []
            try:
                cnt = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
                for i in range(cnt):
                    nc = shell32.DragQueryFileW(hdrop, i, None, 0)
                    if nc > 0:
                        buf = ctypes.create_unicode_buffer(nc + 1)
                        shell32.DragQueryFileW(hdrop, i, buf, nc + 1)
                        files.append(buf.value)
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
            finally:
                shell32.DragFinish(hdrop)
            if files:
                try:
                    on_drop(files, pt.x, pt.y)
                except Exception:
                    pass
            return 0
        return user32.CallWindowProcW(prev_proc.value, h, msg, wp, lp)

    cb = WNDPROC(wnd_proc)
    cb_ptr = ctypes.cast(cb, ctypes.c_void_p).value
    old_ptr = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, cb_ptr)
    prev_proc.value = old_ptr
    _DROP_HOOKS[hwnd] = (cb, old_ptr)
