"""Pure Python client for Everything 1.5 IPC named pipe (Everything3 protocol)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import datetime
import io
import os
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
kernel32.CreateFileW.restype = wintypes.HANDLE

kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
kernel32.WaitNamedPipeW.restype = wintypes.BOOL

kernel32.ReadFile.argtypes = [
    wintypes.HANDLE,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
kernel32.ReadFile.restype = wintypes.BOOL

kernel32.WriteFile.argtypes = [
    wintypes.HANDLE,
    wintypes.LPCVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]
kernel32.WriteFile.restype = wintypes.BOOL

kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

user32 = ctypes.WinDLL("user32", use_last_error=True)

EVERYTHING14_WNDCLASS = "EVERYTHING_TASKBAR_NOTIFICATION"
WM_USER = 0x0400
WM_COPYDATA = 0x004A
WM_DESTROY = 0x0002
HWND_MESSAGE = wintypes.HWND(-3)

EVERYTHING14_IPC_IS_DB_LOADED = 401
EVERYTHING14_COPYDATA_QUERY2W = 18
EVERYTHING14_REPLY_MSG_ID = 0x4245  # 'BE'

EV14_REQ_NAME = 0x00000001
EV14_REQ_PATH = 0x00000002
EV14_REQ_EXTENSION = 0x00000008
EV14_REQ_SIZE = 0x00000010
EV14_REQ_DATE_MODIFIED = 0x00000040
EV14_REQ_ATTRIBUTES = 0x00000100

EV14_SORT_MAP = {
    (0, False): 1,   # SORT_NAME_ASCENDING
    (0, True): 2,    # SORT_NAME_DESCENDING
    (1, False): 3,   # SORT_PATH_ASCENDING
    (1, True): 4,    # SORT_PATH_DESCENDING
    (2, False): 5,   # SORT_SIZE_ASCENDING
    (2, True): 6,    # SORT_SIZE_DESCENDING
    (3, False): 7,   # SORT_EXTENSION_ASCENDING
    (3, True): 8,    # SORT_EXTENSION_DESCENDING
    (5, False): 13,  # SORT_DATE_MODIFIED_ASCENDING
    (5, True): 14,   # SORT_DATE_MODIFIED_DESCENDING
}


class COPYDATASTRUCT(ctypes.Structure):
    _fields_ = [
        ("dwData", ctypes.c_size_t),
        ("cbData", wintypes.DWORD),
        ("lpData", ctypes.c_void_p),
    ]


WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", getattr(wintypes, "HCURSOR", wintypes.HANDLE)),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
user32.UnregisterClassW.restype = wintypes.BOOL
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE

CMD_SEARCH = 7
CMD_IS_DB_LOADED = 8

RESP_OK_MORE_DATA = 100
RESP_OK = 200

FLAG_MATCH_CASE = 0x00000001
FLAG_MATCH_WHOLEWORD = 0x00000002
FLAG_MATCH_PATH = 0x00000004
FLAG_REGEX = 0x00000008
FLAG_FOLDERS_FIRST_ALWAYS = 0x00000200
FLAG_SORT_MIX = 0x00002000
FLAG_TOTAL_SIZE = 0x00000800
FLAG_64BIT = 0x00004000
FLAG_FORCE = 0x00008000

PROP_NAME = 0
PROP_PATH = 1
PROP_SIZE = 2
PROP_EXTENSION = 3
PROP_DATE_MODIFIED = 5
PROP_ATTRIBUTES = 8

SORT_NAME = 0
SORT_PATH = 1
SORT_SIZE = 2
SORT_EXTENSION = 3
SORT_DATE_MODIFIED = 5
VALID_SORT_FIELDS = {SORT_NAME, SORT_PATH, SORT_SIZE, SORT_EXTENSION, SORT_DATE_MODIFIED}

CANDIDATE_PIPES = [
    r"\\.\pipe\Everything IPC",
    r"\\.\pipe\Everything IPC (1.5a)",
]

_PIPE_LOCK = threading.Lock()

FILETIME_EPOCH = datetime.datetime(1601, 1, 1, tzinfo=datetime.timezone.utc)


def format_bytes(size_bytes: int) -> str:
    if size_bytes < 0:
        return ""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    kb = size_bytes / 1024.0
    if kb < 1024:
        return f"{kb:.1f} KB" if kb < 100 else f"{kb:.0f} KB"
    mb = kb / 1024.0
    if mb < 1024:
        return f"{mb:.2f} MB" if mb < 10 else f"{mb:.1f} MB"
    gb = mb / 1024.0
    if gb < 1024:
        return f"{gb:.2f} GB"
    tb = gb / 1024.0
    return f"{tb:.2f} TB"


def filetime_to_local_dt(ft: int) -> Optional[datetime.datetime]:
    if ft <= 0 or ft == 0xFFFFFFFFFFFFFFFF:
        return None
    try:
        utc_dt = FILETIME_EPOCH + datetime.timedelta(microseconds=ft // 10)
        return utc_dt.astimezone()
    except Exception:
        return None


def format_attributes(attrs: int) -> str:
    if attrs <= 0:
        return ""
    chars = []
    if attrs & 0x01:
        chars.append("R")
    if attrs & 0x02:
        chars.append("H")
    if attrs & 0x04:
        chars.append("S")
    if attrs & 0x20:
        chars.append("A")
    return "".join(chars)


@dataclass
class FileItem:
    name: str
    parent_path: str
    full_path: str
    extension: str
    is_folder: bool
    is_root: bool = False
    size_bytes: int = -1
    date_modified: Optional[datetime.datetime] = None
    attributes: int = 0

    @property
    def display_size(self) -> str:
        if self.size_bytes < 0:
            return ""
        return format_bytes(self.size_bytes)

    @property
    def display_type(self) -> str:
        if self.is_root:
            return "Drive"
        if self.is_folder:
            return "Folder"
        if not self.extension:
            return "File"
        return f"{self.extension.lstrip('.').upper()} File"

    @property
    def display_modified(self) -> str:
        if not self.date_modified:
            return ""
        return self.date_modified.strftime("%Y-%m-%d  %H:%M")

    @property
    def display_attributes(self) -> str:
        return format_attributes(self.attributes)


@dataclass
class SearchOptions:
    query: str = ""
    match_case: bool = False
    whole_word: bool = False
    match_path: bool = False
    regex: bool = False
    sort_field: int = SORT_NAME
    sort_descending: bool = False
    folders_first: bool = True
    offset: int = 0
    limit: int = 1500


@dataclass
class SearchResult:
    connected: bool = False
    pipe_name: Optional[str] = None
    error: Optional[str] = None
    folder_count: int = 0
    file_count: int = 0
    total_size_bytes: int = -1
    items: List[FileItem] = field(default_factory=list)

    @property
    def total_count(self) -> int:
        return self.folder_count + self.file_count


def _encode_vlq(value: int) -> bytes:
    if value < 0xFF:
        return struct.pack("<B", value)
    out = bytearray([0xFF])
    value -= 0xFF
    if value < 0xFFFF:
        out.extend(struct.pack("<H", value))
        return bytes(out)
    out.extend(b"\xff\xff")
    value -= 0xFFFF
    if value < 0xFFFFFFFF:
        out.extend(struct.pack("<I", value))
        return bytes(out)
    out.extend(b"\xff\xff\xff\xff")
    value -= 0xFFFFFFFF
    out.extend(struct.pack("<Q", value))
    return bytes(out)


def _read_bytes_exact(bio: io.BytesIO, count: int) -> bytes:
    if count <= 0:
        return b""
    data = bio.read(count)
    if len(data) != count:
        raise EOFError(f"Unexpected end of Everything IPC stream (wanted {count}, got {len(data)})")
    return data


def _read_vlq(bio: io.BytesIO) -> int:
    start = 0
    b = _read_bytes_exact(bio, 1)[0]
    if b < 0xFF:
        return b
    start += 0xFF
    w = struct.unpack("<H", _read_bytes_exact(bio, 2))[0]
    if w < 0xFFFF:
        return start + w
    start += 0xFFFF
    d = struct.unpack("<I", _read_bytes_exact(bio, 4))[0]
    if d < 0xFFFFFFFF:
        return start + d
    start += 0xFFFFFFFF
    q = struct.unpack("<Q", _read_bytes_exact(bio, 8))[0]
    return start + q


def _open_pipe(pipe_name: str):
    handle = kernel32.CreateFileW(
        pipe_name,
        GENERIC_READ | GENERIC_WRITE,
        0,
        None,
        OPEN_EXISTING,
        0,
        None,
    )
    if not handle or handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        if err == 231:  # ERROR_PIPE_BUSY
            if kernel32.WaitNamedPipeW(pipe_name, 500):
                handle = kernel32.CreateFileW(
                    pipe_name,
                    GENERIC_READ | GENERIC_WRITE,
                    0,
                    None,
                    OPEN_EXISTING,
                    0,
                    None,
                )
    if not handle or handle == INVALID_HANDLE_VALUE:
        return None
    return handle


def _write_all(handle, data: bytes) -> bool:
    total = 0
    length = len(data)
    written = wintypes.DWORD(0)
    while total < length:
        chunk = data[total:]
        buf = (ctypes.c_char * len(chunk)).from_buffer_copy(chunk)
        ok = kernel32.WriteFile(handle, buf, len(chunk), ctypes.byref(written), None)
        if not ok or written.value == 0:
            return False
        total += written.value
    return True


def _read_exact(handle, count: int) -> Optional[bytes]:
    if count == 0:
        return b""
    out = bytearray()
    read_n = wintypes.DWORD(0)
    while len(out) < count:
        need = min(65536, count - len(out))
        buf = ctypes.create_string_buffer(need)
        ok = kernel32.ReadFile(handle, buf, need, ctypes.byref(read_n), None)
        if not ok or read_n.value == 0:
            return None
        out.extend(buf.raw[: read_n.value])
    return bytes(out)


def _send_and_recv(handle, cmd: int, payload: bytes) -> Tuple[bool, bytes]:
    hdr = struct.pack("<II", cmd, len(payload))
    if not _write_all(handle, hdr + payload):
        return False, b""

    chunks = bytearray()
    while True:
        rhdr = _read_exact(handle, 8)
        if not rhdr:
            return False, b""
        code, size = struct.unpack("<II", rhdr)
        if code not in (RESP_OK, RESP_OK_MORE_DATA):
            if size > 0:
                _read_exact(handle, size)
            return False, b""
        if size > 0:
            data = _read_exact(handle, size)
            if data is None:
                return False, b""
            chunks.extend(data)
        if code == RESP_OK:
            break
    return True, bytes(chunks)


def _find_ev14_hwnd() -> Optional[int]:
    hwnd = user32.FindWindowW(EVERYTHING14_WNDCLASS, None)
    return int(hwnd) if hwnd else None


def _is_ev14_available() -> bool:
    hwnd = _find_ev14_hwnd()
    if not hwnd:
        return False
    try:
        return bool(user32.SendMessageW(hwnd, WM_USER, EVERYTHING14_IPC_IS_DB_LOADED, 0))
    except Exception:
        return False


def _search_ev14(opts: SearchOptions, cancel_check: Optional[Callable[[], bool]] = None) -> SearchResult:
    res = SearchResult()
    ev_hwnd = _find_ev14_hwnd()
    if not ev_hwnd:
        res.connected = False
        res.error = "Everything IPC not found."
        return res

    res.connected = True
    res.pipe_name = EVERYTHING14_WNDCLASS
    captured_bytes: Optional[bytes] = None
    done = False

    def wnd_proc(hwnd, msg, wparam, lparam):
        nonlocal captured_bytes, done
        if msg == WM_COPYDATA and lparam:
            cds = ctypes.cast(lparam, ctypes.POINTER(COPYDATASTRUCT)).contents
            if cds.dwData == EVERYTHING14_REPLY_MSG_ID and cds.cbData > 0 and cds.lpData:
                captured_bytes = ctypes.string_at(cds.lpData, cds.cbData)
                done = True
                return 1
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    proc_cb = WNDPROC(wnd_proc)
    hinst = kernel32.GetModuleHandleW(None)
    cls_name = f"BlackExplorerEv14Reply_{threading.get_ident()}_{os.getpid()}"

    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = proc_cb
    wc.hInstance = hinst
    wc.lpszClassName = cls_name
    user32.UnregisterClassW(cls_name, hinst)
    user32.RegisterClassExW(ctypes.byref(wc))

    reply_hwnd = user32.CreateWindowExW(
        0, cls_name, "", 0, 0, 0, 0, 0, HWND_MESSAGE, None, hinst, None
    )
    if not reply_hwnd:
        user32.UnregisterClassW(cls_name, hinst)
        res.error = "Failed to create Everything 1.4 reply window."
        return res

    try:
        search_flags = 0
        if opts.match_case:
            search_flags |= FLAG_MATCH_CASE
        if opts.whole_word:
            search_flags |= FLAG_MATCH_WHOLEWORD
        if opts.match_path:
            search_flags |= FLAG_MATCH_PATH
        if opts.regex:
            search_flags |= FLAG_REGEX

        req_flags = (
            EV14_REQ_NAME
            | EV14_REQ_PATH
            | EV14_REQ_EXTENSION
            | EV14_REQ_SIZE
            | EV14_REQ_DATE_MODIFIED
            | EV14_REQ_ATTRIBUTES
        )
        sort_id = opts.sort_field if opts.sort_field in VALID_SORT_FIELDS else SORT_NAME
        sort_type = EV14_SORT_MAP.get((sort_id, bool(opts.sort_descending)), 1)

        q_utf16 = ((opts.query or "") + "\0").encode("utf-16-le")
        header = struct.pack(
            "<IIIIIII",
            int(reply_hwnd) & 0xFFFFFFFF,
            EVERYTHING14_REPLY_MSG_ID,
            search_flags,
            max(0, int(opts.offset)),
            max(1, int(opts.limit)),
            req_flags,
            sort_type,
        )
        payload = header + q_utf16
        buf = ctypes.create_string_buffer(payload, len(payload))
        cds = COPYDATASTRUCT()
        cds.dwData = EVERYTHING14_COPYDATA_QUERY2W
        cds.cbData = len(payload)
        cds.lpData = ctypes.cast(buf, ctypes.c_void_p)

        ok = user32.SendMessageW(ev_hwnd, WM_COPYDATA, int(reply_hwnd), ctypes.addressof(cds))
        if not ok:
            res.error = "Everything 1.4 WM_COPYDATA query failed."
            return res

        msg = wintypes.MSG()
        deadline = time.monotonic() + 3.0
        while not done and time.monotonic() < deadline:
            if cancel_check and cancel_check():
                break
            if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE = 1
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            else:
                time.sleep(0.002)
    finally:
        user32.DestroyWindow(reply_hwnd)
        user32.UnregisterClassW(cls_name, hinst)

    if cancel_check and cancel_check():
        return res

    if not captured_bytes or len(captured_bytes) < 28:
        res.error = "No Everything 1.4 reply data received."
        return res

    _parse_ev14_response(captured_bytes, res)
    return res


def _parse_ev14_response(raw: bytes, res: SearchResult) -> None:
    totitems, numitems, _offset, _req_flags, _sort_type = struct.unpack_from("<IIIII", raw, 0)

    items: List[FileItem] = []
    item_base = 20
    for i in range(numitems):
        flags, data_offset = struct.unpack_from("<II", raw, item_base + i * 8)
        is_folder = (flags & 0x0001) != 0
        is_root = (flags & 0x0006) != 0

        pos = data_offset

        def read_wstr() -> str:
            nonlocal pos
            slen = struct.unpack_from("<I", raw, pos)[0]
            pos += 4
            sval = raw[pos : pos + slen * 2].decode("utf-16-le", errors="replace") if slen else ""
            pos += (slen + 1) * 2
            return sval

        name = read_wstr()
        parent_path = read_wstr()
        ext = read_wstr()

        raw_size = struct.unpack_from("<Q", raw, pos)[0]
        pos += 8
        size_bytes = -1 if raw_size == 0xFFFFFFFFFFFFFFFF else raw_size

        raw_ft = struct.unpack_from("<Q", raw, pos)[0]
        pos += 8
        date_modified = filetime_to_local_dt(raw_ft)

        raw_attr = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        attrs = 0 if raw_attr == 0xFFFFFFFF else raw_attr

        if not parent_path:
            full_path = f"{name}\\" if (is_root and name and not name.endswith("\\")) else name
        else:
            full_path = f"{parent_path}{name}" if parent_path.endswith("\\") else f"{parent_path}\\{name}"

        if not ext and not is_folder and name:
            _, ext = os.path.splitext(name)

        items.append(
            FileItem(
                name=name,
                parent_path=parent_path,
                full_path=full_path,
                extension=ext,
                is_folder=is_folder,
                is_root=is_root,
                size_bytes=size_bytes,
                date_modified=date_modified,
                attributes=attrs,
            )
        )

    if items and all(it.is_folder for it in items):
        res.folder_count = totitems
        res.file_count = 0
    elif items and all(not it.is_folder for it in items):
        res.folder_count = 0
        res.file_count = totitems
    else:
        page_folders = sum(1 for it in items if it.is_folder)
        res.folder_count = page_folders
        res.file_count = max(0, totitems - page_folders)
    res.items = items


def is_available() -> Tuple[bool, Optional[str]]:
    with _PIPE_LOCK:
        for pipe_name in CANDIDATE_PIPES:
            h = _open_pipe(pipe_name)
            if not h:
                continue
            try:
                ok, data = _send_and_recv(h, CMD_IS_DB_LOADED, b"")
                if ok and len(data) >= 4:
                    loaded = struct.unpack("<I", data[:4])[0] != 0
                    return loaded, pipe_name
            except Exception:
                pass
            finally:
                kernel32.CloseHandle(h)
        if _is_ev14_available():
            return True, EVERYTHING14_WNDCLASS
    return False, None


def search(opts: SearchOptions, cancel_check: Optional[Callable[[], bool]] = None) -> SearchResult:
    res = SearchResult()
    with _PIPE_LOCK:
        if cancel_check and cancel_check():
            res.connected = True
            return res
        for pipe_name in CANDIDATE_PIPES:
            if cancel_check and cancel_check():
                res.connected = True
                return res
            h = _open_pipe(pipe_name)
            if not h:
                continue
            try:
                res.connected = True
                res.pipe_name = pipe_name

                flags = FLAG_64BIT | FLAG_TOTAL_SIZE | FLAG_FORCE
                flags |= FLAG_FOLDERS_FIRST_ALWAYS if opts.folders_first else FLAG_SORT_MIX
                if opts.match_case:
                    flags |= FLAG_MATCH_CASE
                if opts.whole_word:
                    flags |= FLAG_MATCH_WHOLEWORD
                if opts.match_path:
                    flags |= FLAG_MATCH_PATH
                if opts.regex:
                    flags |= FLAG_REGEX

                q_bytes = (opts.query or "").encode("utf-8")
                payload = bytearray()
                payload.extend(struct.pack("<I", flags))
                payload.extend(_encode_vlq(len(q_bytes)))
                payload.extend(q_bytes)
                payload.extend(struct.pack("<QQ", opts.offset, opts.limit))

                # Sort: 1 field (guard against unindexed sort IDs that stall Everything)
                sort_id = opts.sort_field if opts.sort_field in VALID_SORT_FIELDS else SORT_NAME
                payload.extend(_encode_vlq(1))
                payload.extend(struct.pack("<II", sort_id, 1 if opts.sort_descending else 0))

                # Property requests
                props = [PROP_NAME, PROP_PATH, PROP_SIZE, PROP_EXTENSION, PROP_DATE_MODIFIED, PROP_ATTRIBUTES]
                payload.extend(_encode_vlq(len(props)))
                for pid in props:
                    payload.extend(struct.pack("<II", pid, 0))

                ok, raw = _send_and_recv(h, CMD_SEARCH, bytes(payload))
                if not ok:
                    res.error = "Everything IPC search failed."
                    return res

                if cancel_check and cancel_check():
                    return res

                _parse_response(raw, res)
                return res
            except Exception as exc:
                res.error = str(exc)
                return res
            finally:
                kernel32.CloseHandle(h)

        if _find_ev14_hwnd():
            return _search_ev14(opts, cancel_check=cancel_check)

    res.connected = False
    res.error = "Everything IPC not found."
    return res


def _parse_response(raw: bytes, res: SearchResult) -> None:
    bio = io.BytesIO(raw)
    valid_flags = struct.unpack("<I", _read_bytes_exact(bio, 4))[0]
    is64 = (valid_flags & FLAG_64BIT) != 0
    sz_fmt = "<Q" if is64 else "<I"
    sz_len = 8 if is64 else 4

    res.folder_count = struct.unpack(sz_fmt, _read_bytes_exact(bio, sz_len))[0]
    res.file_count = struct.unpack(sz_fmt, _read_bytes_exact(bio, sz_len))[0]
    if valid_flags & FLAG_TOTAL_SIZE:
        total_sz = struct.unpack("<Q", _read_bytes_exact(bio, 8))[0]
        res.total_size_bytes = -1 if total_sz == 0xFFFFFFFFFFFFFFFF else total_sz

    _viewport_offset = struct.unpack(sz_fmt, _read_bytes_exact(bio, sz_len))[0]
    viewport_count = struct.unpack(sz_fmt, _read_bytes_exact(bio, sz_len))[0]

    sort_count = _read_vlq(bio)
    if sort_count:
        _read_bytes_exact(bio, sort_count * 8)

    prop_count = _read_vlq(bio)
    prop_meta = []
    for _ in range(prop_count):
        pid, pflags, vtype = struct.unpack("<IIB", _read_bytes_exact(bio, 9))
        prop_meta.append((pid, pflags, vtype))

    items: List[FileItem] = []
    for _ in range(viewport_count):
        item_flags = _read_bytes_exact(bio, 1)[0]
        is_folder = (item_flags & 0x01) != 0
        is_root = (item_flags & 0x02) != 0

        name = ""
        parent_path = ""
        ext = ""
        size_bytes = -1
        date_modified = None
        attrs = 0

        for pid, pflags, vt in prop_meta:
            if (pflags & 0x03) or vt in (8, 9, 10, 14, 15):
                slen = _read_vlq(bio)
                sval = _read_bytes_exact(bio, slen).decode("utf-8", errors="replace") if slen else ""
                if pid == PROP_NAME:
                    name = sval
                elif pid == PROP_PATH:
                    parent_path = sval
                elif pid == PROP_EXTENSION:
                    ext = sval
            elif vt == 5:  # UINT64
                val = struct.unpack("<Q", _read_bytes_exact(bio, 8))[0]
                if pid == PROP_SIZE:
                    size_bytes = -1 if val == 0xFFFFFFFFFFFFFFFF else val
                elif pid == PROP_DATE_MODIFIED:
                    date_modified = filetime_to_local_dt(val)
            elif vt in (3, 4, 17):  # DWORD
                val = struct.unpack("<I", _read_bytes_exact(bio, 4))[0]
                if pid == PROP_ATTRIBUTES and val != 0xFFFFFFFF:
                    attrs = val
            elif vt in (1, 20):
                _read_bytes_exact(bio, 1)
            elif vt in (2, 18):
                _read_bytes_exact(bio, 2)
            elif vt in (12, 13):
                _read_bytes_exact(bio, 4)
            elif vt == 11:
                _read_bytes_exact(bio, sz_len)
            elif vt == 6:
                _read_bytes_exact(bio, 16)
            elif vt == 7:
                _read_bytes_exact(bio, 8)
            elif vt == 16:
                blen = _read_bytes_exact(bio, 1)[0]
                if blen:
                    _read_bytes_exact(bio, blen)
            elif vt == 19:
                blen = struct.unpack("<H", _read_bytes_exact(bio, 2))[0]
                if blen:
                    _read_bytes_exact(bio, blen)

        if not parent_path:
            full_path = f"{name}\\" if (is_root and name and not name.endswith("\\")) else name
        else:
            full_path = f"{parent_path}{name}" if parent_path.endswith("\\") else f"{parent_path}\\{name}"

        if not ext and not is_folder and name:
            _, ext = os.path.splitext(name)

        items.append(
            FileItem(
                name=name,
                parent_path=parent_path,
                full_path=full_path,
                extension=ext,
                is_folder=is_folder,
                is_root=is_root,
                size_bytes=size_bytes,
                date_modified=date_modified,
                attributes=attrs,
            )
        )

    res.items = items
