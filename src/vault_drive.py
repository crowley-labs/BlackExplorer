"""VeraCrypt Integration for BlackExplorer.

Replaces the custom container format with real VeraCrypt (`VeraCrypt.exe` and
`VeraCrypt Format.exe`), detecting mounted VeraCrypt volumes natively via
Windows `QueryDosDeviceW` and providing mount, dismount, container creation,
and wizard launchers directly inside BlackExplorer.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
import shutil
import string
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Dict, List, Optional

import everything_ipc as ev


def find_veracrypt_exe() -> Optional[str]:
    """Locate VeraCrypt.exe on Windows."""
    candidates = [
        r"C:\Program Files\VeraCrypt\VeraCrypt.exe",
        r"C:\Program Files (x86)\VeraCrypt\VeraCrypt.exe",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return shutil.which("VeraCrypt.exe") or shutil.which("veracrypt")


def find_veracrypt_format_exe() -> Optional[str]:
    """Locate VeraCrypt Format.exe on Windows."""
    candidates = [
        r"C:\Program Files\VeraCrypt\VeraCrypt Format.exe",
        r"C:\Program Files (x86)\VeraCrypt\VeraCrypt Format.exe",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    vc = find_veracrypt_exe()
    if vc:
        sibling = os.path.join(os.path.dirname(vc), "VeraCrypt Format.exe")
        if os.path.isfile(sibling):
            return sibling
    return shutil.which("VeraCrypt Format.exe")


def _query_dos_device(drive_letter: str) -> str:
    """Return the Windows NT device path for a drive letter (e.g. 'V:')."""
    buf = ctypes.create_unicode_buffer(1024)
    rc = ctypes.windll.kernel32.QueryDosDeviceW(f"{drive_letter.upper()}:", buf, 1024)
    return buf.value if rc else ""


def _get_volume_info(root_path: str) -> tuple[str, str]:
    """Return (volume_label, filesystem_name) for a mounted drive root."""
    vol_buf = ctypes.create_unicode_buffer(256)
    fs_buf = ctypes.create_unicode_buffer(256)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        root_path, vol_buf, 256, None, None, None, fs_buf, 256
    )
    if not ok:
        return "", ""
    return vol_buf.value or "", fs_buf.value or ""


def _get_logical_drive_letters() -> set[str]:
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    return {
        letter
        for idx, letter in enumerate(string.ascii_uppercase)
        if mask & (1 << idx)
    }


@dataclass
class MountedVeraCryptVolume:
    """Represents a currently mounted VeraCrypt volume on Windows."""

    letter: str
    root_path: str
    device_name: str
    label: str
    filesystem: str
    total_bytes: int
    free_bytes: int

    @property
    def display_label(self) -> str:
        name = self.label or "VeraCrypt Volume"
        return f"{self.letter}: {name}"


class VaultManager:
    """Manages real VeraCrypt volumes via VeraCrypt CLI & Windows drive inspection."""

    DRIVE_LETTERS = [c for c in string.ascii_uppercase if c not in ("A", "B", "C")]

    def __init__(self) -> None:
        self.volumes: Dict[str, MountedVeraCryptVolume] = {}
        self.refresh()

    @staticmethod
    def is_installed() -> bool:
        return find_veracrypt_exe() is not None

    def refresh(self) -> Dict[str, MountedVeraCryptVolume]:
        """Scan Windows logical drives for mounted VeraCrypt volumes."""
        found: Dict[str, MountedVeraCryptVolume] = {}
        for letter in sorted(_get_logical_drive_letters()):
            dev = _query_dos_device(letter)
            if "VeraCryptVolume" not in dev:
                continue
            root = f"{letter}:\\"
            label, fs = _get_volume_info(root)
            try:
                usage = shutil.disk_usage(root)
                total_b, free_b = usage.total, usage.free
            except Exception:
                total_b, free_b = 0, 0
            found[letter] = MountedVeraCryptVolume(
                letter=letter,
                root_path=root,
                device_name=dev,
                label=label,
                filesystem=fs,
                total_bytes=total_b,
                free_bytes=free_b,
            )
        self.volumes = found
        return found

    def available_drive_letters(self) -> List[str]:
        used = _get_logical_drive_letters()
        return [c for c in self.DRIVE_LETTERS if c not in used]

    def mount(
        self,
        drive_letter: str,
        container_path: str,
        password: str,
        keyfiles: Optional[List[str]] = None,
        pim: int = 0,
        read_only: bool = False,
        silent: bool = True,
    ) -> MountedVeraCryptVolume:
        exe = find_veracrypt_exe()
        if not exe:
            raise FileNotFoundError("VeraCrypt.exe not found. Please install VeraCrypt.")
        letter = drive_letter.rstrip(":\\").upper()
        if letter in _get_logical_drive_letters():
            raise ValueError(f"Drive {letter}: is already in use.")
        container_path = os.path.normpath(os.path.abspath(container_path))
        if not os.path.exists(container_path):
            raise FileNotFoundError(f"Container not found: {container_path}")

        # Security: never pass passwords via /p on the command line (exposed in process lists & audit logs).
        # Delegate passphrase entry to VeraCrypt's native secure-desktop prompt instead.
        _ = password
        args = [exe, "/v", container_path, "/l", letter, "/q"]
        if pim and pim > 0:
            args.extend(["/pim", str(pim)])
        for kf in keyfiles or []:
            if kf:
                args.extend(["/k", os.path.normpath(os.path.abspath(kf))])
        if read_only:
            args.extend(["/m", "ro"])

        res = subprocess.run(args, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.refresh()
        if res.returncode == 0 and letter not in self.volumes:
            import time
            time.sleep(0.3)
            self.refresh()
        if res.returncode != 0 or letter not in self.volumes:
            detail = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(detail or f"VeraCrypt failed to mount (exit code {res.returncode}). Check password, PIM, or keyfiles.")
        return self.volumes[letter]

    def dismount(self, drive_letter: str, force: bool = False) -> None:
        exe = find_veracrypt_exe()
        if not exe:
            raise FileNotFoundError("VeraCrypt.exe not found.")
        letter = drive_letter.rstrip(":\\").upper()
        args = [exe, "/d", letter, "/q", "/s"]
        if force:
            args.append("/f")
        res = subprocess.run(args, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.refresh()
        if res.returncode != 0 and letter in self.volumes:
            detail = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(detail or f"Failed to dismount {letter}: (exit code {res.returncode}). Close open files or use Force.")

    def dismount_all(self, force: bool = False) -> None:
        exe = find_veracrypt_exe()
        if not exe:
            return
        args = [exe, "/d", "/q", "/s"]
        if force:
            args.append("/f")
        subprocess.run(args, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.refresh()

    @staticmethod
    def _format_size_arg(size_value: float, size_unit: str) -> str:
        """Convert a numeric size and unit (KB/MB/GB/TB) into a VeraCrypt /size argument."""
        unit = size_unit.strip().upper()
        if size_value <= 0:
            raise ValueError("Size must be greater than zero.")
        if unit in ("K", "KB"):
            return f"{max(1, int(round(size_value)))}K"
        if unit in ("M", "MB"):
            if float(size_value).is_integer():
                return f"{max(1, int(size_value))}M"
            return f"{max(1, int(round(size_value * 1024)))}K"
        if unit in ("G", "GB"):
            if float(size_value).is_integer():
                return f"{max(1, int(size_value))}G"
            return f"{max(1, int(round(size_value * 1024)))}M"
        if unit in ("T", "TB"):
            if float(size_value).is_integer():
                return f"{max(1, int(size_value))}T"
            return f"{max(1, int(round(size_value * 1024)))}G"
        raise ValueError(f"Unsupported size unit: {size_unit}")

    def create_volume(
        self,
        container_path: str,
        size_value: float,
        password: str,
        keyfiles: Optional[List[str]] = None,
        pim: int = 0,
        filesystem: str = "exFAT",
        encryption: str = "AES",
        hash_alg: str = "sha512",
        quick: bool = True,
        size_unit: str = "MB",
    ) -> None:
        fmt_exe = find_veracrypt_format_exe()
        if not fmt_exe:
            raise FileNotFoundError("VeraCrypt Format.exe not found. Please install VeraCrypt.")
        if pim and 0 < pim < 485 and len(password) < 20:
            raise ValueError(
                "VeraCrypt requires PIM >= 485 when the password is shorter than 20 characters "
                "(leave PIM blank to use the default)."
            )
        container_path = os.path.normpath(os.path.abspath(container_path))
        size_arg = self._format_size_arg(size_value, size_unit)
        parent = os.path.dirname(container_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        # Security: never pass /password on the command line (visible to local processes & Event ID 4688).
        # Launch VeraCrypt Format without /password or /silent so VeraCrypt prompts securely.
        _ = password
        args = [
            fmt_exe,
            "/create", container_path,
            "/size", size_arg,
            "/encryption", encryption,
            "/hash", hash_alg,
            "/filesystem", filesystem,
            "/force",
        ]
        if pim and pim > 0:
            args.extend(["/pim", str(pim)])
        for kf in keyfiles or []:
            if kf:
                args.extend(["/k", os.path.normpath(os.path.abspath(kf))])
        if quick:
            args.append("/quick")

        res = subprocess.run(args, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if res.returncode != 0 or not os.path.isfile(container_path):
            detail = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(
                detail
                or f"VeraCrypt Format failed (exit code {res.returncode}). "
                "Check folder write permissions, available disk space, and that size is valid for the chosen filesystem (e.g. NTFS >= 4 MB)."
            )

    def launch_veracrypt_gui(self) -> None:
        exe = find_veracrypt_exe()
        if not exe:
            raise FileNotFoundError("VeraCrypt.exe not found.")
        subprocess.Popen([exe])

    def launch_creation_wizard(self) -> None:
        fmt_exe = find_veracrypt_format_exe()
        if not fmt_exe:
            raise FileNotFoundError("VeraCrypt Format.exe not found.")
        subprocess.Popen([fmt_exe])


class VaultDrivePanel(tk.Frame):
    """VeraCrypt Volume Manager panel integrated into BlackExplorer."""

    def __init__(
        self,
        master,
        pal: Dict[str, str],
        manager: VaultManager,
        on_open_vault: Callable[[str], None],
        on_vaults_changed: Callable[[], None],
        on_close: Callable[[], None],
        on_before_dismount: Optional[Callable[[Optional[str]], None]] = None,
    ) -> None:
        super().__init__(master, bg=pal["bg_main"], bd=0, highlightthickness=0)
        self.pal = pal
        self.manager = manager
        self.on_open_vault = on_open_vault
        self.on_vaults_changed = on_vaults_changed
        self.on_close = on_close
        self.on_before_dismount = on_before_dismount

        self.selected_letter = "V"
        self._build_ui()
        self._refresh_slots()

    def apply_palette(self, pal: Dict[str, str]) -> None:
        self.pal = pal
        self.configure(bg=pal["bg_main"])

    def _btn(self, parent, text: str, cmd, bg=None, fg=None, padx=10, pady=4) -> tk.Button:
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

    def _build_ui(self) -> None:
        p = self.pal
        top = tk.Frame(self, bg=p["bg_main"], height=40)
        top.pack(fill="x", padx=10, pady=(6, 4))

        tk.Label(top, text="VERACRYPT", bg=p["bg_main"], fg=p["accent"], font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 10))
        self._btn(top, "+ Create Container...", self._create_vault_dlg, bg=p["bg_selected"], fg="#FFFFFF").pack(side="left", padx=2)
        self._btn(top, "Mount...", self._mount_dlg, fg=p["accent_bright"]).pack(side="left", padx=4)
        self._btn(top, "Dismount", self._dismount_selected).pack(side="left", padx=2)
        self._btn(top, "Dismount All", self._dismount_all, fg="#FCA5A5").pack(side="left", padx=2)
        self._btn(top, "Open in Explorer", self._open_selected_slot).pack(side="left", padx=4)
        self._btn(top, "VeraCrypt ▾", self._show_tools_menu).pack(side="left", padx=2)
        self._btn(top, "↻ Refresh", self._refresh_all).pack(side="left", padx=2)
        self._btn(top, "✕ Back to Explorer", self.on_close, fg=p["text_secondary"]).pack(side="right", padx=2)

        vc_path = find_veracrypt_exe()
        status_txt = f"VeraCrypt Ready ({vc_path})" if vc_path else "VeraCrypt not found — install VeraCrypt (IDRIX.VeraCrypt) to mount or create volumes."
        self.status_lbl = tk.Label(self, text=status_txt, bg=p["bg_main"], fg=p["text_secondary"], font=("Segoe UI", 9), anchor="w")
        self.status_lbl.pack(fill="x", padx=12, pady=(0, 6))

        cols = ("drive", "status", "label", "fs", "free", "total", "device")
        self.slot_tree = ttk.Treeview(self, columns=cols, style="Dark.Treeview", show="headings", selectmode="browse")
        for cid, txt, w, anc in [
            ("drive", "Drive", 65, "center"),
            ("status", "Status", 95, "w"),
            ("label", "Volume Label", 160, "w"),
            ("fs", "Filesystem", 90, "center"),
            ("free", "Free", 95, "e"),
            ("total", "Capacity", 95, "e"),
            ("device", "Device", 320, "w"),
        ]:
            self.slot_tree.heading(cid, text=txt, anchor=anc)
            self.slot_tree.column(cid, width=w, anchor=anc)
        self.slot_tree.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.slot_tree.bind("<<TreeviewSelect>>", self._on_slot_select)
        self.slot_tree.bind(
            "<Double-1>",
            lambda _e: self._open_selected_slot() if self.selected_letter in self.manager.volumes else self._mount_dlg(),
        )

    def _refresh_all(self) -> None:
        self._refresh_slots()
        self.on_vaults_changed()

    def _refresh_slots(self) -> None:
        self.manager.refresh()
        self.slot_tree.delete(*self.slot_tree.get_children())
        used_other = _get_logical_drive_letters() - set(self.manager.volumes.keys())
        for letter in self.manager.DRIVE_LETTERS:
            vol = self.manager.volumes.get(letter)
            if vol:
                self.slot_tree.insert("", "end", iid=letter, values=(
                    f"{letter}:",
                    "Mounted",
                    vol.label or "VeraCrypt Volume",
                    vol.filesystem or "—",
                    ev.format_bytes(vol.free_bytes) if vol.total_bytes else "—",
                    ev.format_bytes(vol.total_bytes) if vol.total_bytes else "—",
                    vol.device_name,
                ))
            elif letter not in used_other:
                self.slot_tree.insert("", "end", iid=letter, values=(f"{letter}:", "Available", "", "", "", "", ""))

        if self.slot_tree.exists(self.selected_letter):
            self.slot_tree.selection_set(self.selected_letter)
        else:
            children = self.slot_tree.get_children()
            if children:
                self.selected_letter = children[0]
                self.slot_tree.selection_set(self.selected_letter)

    def _on_slot_select(self, _e) -> None:
        sel = self.slot_tree.selection()
        if sel:
            self.selected_letter = sel[0]

    def _open_selected_slot(self) -> None:
        vol = self.manager.volumes.get(self.selected_letter)
        if vol:
            self.on_open_vault(vol.root_path)

    def _dismount_selected(self) -> None:
        if self.selected_letter not in self.manager.volumes:
            return
        letter = self.selected_letter
        if self.on_before_dismount:
            self.on_before_dismount(letter)
        self.status_lbl.configure(text=f"Dismounting {letter}:...")

        def worker(force: bool = False):
            err = None
            try:
                self.manager.dismount(letter, force=force)
            except Exception as exc:
                err = str(exc)

            def done():
                self._refresh_all()
                if err:
                    if not force and messagebox.askyesno(
                        "Drive In Use",
                        f"Could not dismount {letter}: cleanly (open files or folders).\n\nForce dismount {letter}:?",
                        parent=self,
                    ):
                        self.status_lbl.configure(text=f"Force-dismounting {letter}:...")
                        threading.Thread(target=lambda: worker(force=True), daemon=True).start()
                        return
                    self.status_lbl.configure(text=f"Dismount {letter}: failed")
                    messagebox.showerror("Dismount Failed", err, parent=self)
                else:
                    self.status_lbl.configure(text=f"Dismounted {letter}:")

            self.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def _dismount_all(self) -> None:
        if self.on_before_dismount:
            self.on_before_dismount(None)
        self.status_lbl.configure(text="Dismounting all VeraCrypt volumes...")

        def worker(force: bool = False):
            self.manager.dismount_all(force=force)

            def done():
                self._refresh_all()
                if self.manager.volumes and not force:
                    if messagebox.askyesno(
                        "Volumes In Use",
                        "Some VeraCrypt volumes are still in use.\n\nForce dismount all?",
                        parent=self,
                    ):
                        self.status_lbl.configure(text="Force-dismounting all VeraCrypt volumes...")
                        threading.Thread(target=lambda: worker(force=True), daemon=True).start()
                        return
                    self.status_lbl.configure(text="Some volumes could not be dismounted.")
                else:
                    self.status_lbl.configure(text="Dismounted all VeraCrypt volumes.")

            self.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def _mount_dlg(self) -> None:
        if not find_veracrypt_exe():
            messagebox.showerror("VeraCrypt Not Found", "Install VeraCrypt (IDRIX.VeraCrypt) first.", parent=self)
            return

        dlg = tk.Toplevel(self)
        dlg.title(f"Mount VeraCrypt Volume ({self.selected_letter}:)")
        dlg.geometry("520x330")
        dlg.configure(bg=self.pal["bg_main"])
        dlg.transient(self)
        dlg.grab_set()
        p = self.pal

        avail = self.manager.available_drive_letters()
        default_letter = self.selected_letter if self.selected_letter in avail else (avail[0] if avail else "V")
        letter_v = tk.StringVar(value=default_letter)
        path_v = tk.StringVar()
        pwd_v = tk.StringVar()
        pim_v = tk.StringVar(value="")
        ro_v = tk.BooleanVar(value=False)
        verbose_v = tk.BooleanVar(value=False)
        kf_list: List[str] = []

        def row(lbl, var, show="", browse=False):
            f = tk.Frame(dlg, bg=p["bg_main"])
            f.pack(fill="x", padx=14, pady=5)
            tk.Label(f, text=lbl, bg=p["bg_main"], fg=p["text_secondary"], font=("Segoe UI", 9), width=14, anchor="w").pack(side="left")
            tk.Entry(
                f, textvariable=var, show=show, bg=p["bg_elevated"], fg=p["text_primary"],
                insertbackground=p["accent"], relief="flat", highlightbackground=p["border_hairline"],
                highlightthickness=1, font=("Segoe UI", 9),
            ).pack(side="left", fill="x", expand=True, ipady=3)
            if browse:
                def _pick_vol():
                    chosen = filedialog.askopenfilename(
                        parent=dlg,
                        filetypes=[("VeraCrypt Containers", "*.hc;*.tc;*.vc"), ("All Files", "*.*")],
                    )
                    if chosen:
                        path_v.set(os.path.normpath(chosen))

                self._btn(f, "...", _pick_vol, padx=8, pady=2).pack(side="left", padx=(4, 0))

        drv_row = tk.Frame(dlg, bg=p["bg_main"])
        drv_row.pack(fill="x", padx=14, pady=5)
        tk.Label(drv_row, text="Drive Letter:", bg=p["bg_main"], fg=p["text_secondary"], font=("Segoe UI", 9), width=14, anchor="w").pack(side="left")
        ttk.Combobox(drv_row, textvariable=letter_v, values=avail, state="readonly", width=6).pack(side="left")

        row("Volume File:", path_v, browse=True)
        row("Password:", pwd_v, show="*")
        row("PIM (optional):", pim_v)
        tk.Checkbutton(
            dlg, text="Mount as Read-Only", variable=ro_v, bg=p["bg_main"], fg=p["text_primary"],
            selectcolor=p["bg_elevated"], activebackground=p["bg_main"], activeforeground="#FFFFFF", font=("Segoe UI", 9),
        ).pack(anchor="w", padx=14, pady=2)
        tk.Checkbutton(
            dlg, text="Show VeraCrypt error dialogs (disable silent mode)", variable=verbose_v, bg=p["bg_main"], fg=p["text_secondary"],
            selectcolor=p["bg_elevated"], activebackground=p["bg_main"], activeforeground="#FFFFFF", font=("Segoe UI", 8),
        ).pack(anchor="w", padx=14, pady=2)

        kf_lbl = tk.Label(dlg, text="Keyfiles: (none)", bg=p["bg_main"], fg=p["text_muted"], font=("Segoe UI", 8), anchor="w")
        kf_lbl.pack(fill="x", padx=14, pady=2)

        def add_kf():
            files = filedialog.askopenfilenames(parent=dlg, title="Select VeraCrypt Keyfile(s)")
            if files:
                kf_list.extend(files)
                kf_lbl.configure(text=f"Keyfiles ({len(kf_list)}): " + ", ".join(os.path.basename(x) for x in kf_list))

        def do_mount():
            vp = path_v.get().strip()
            if not vp:
                messagebox.showerror("Missing Volume", "Select a VeraCrypt container file.", parent=dlg)
                return
            try:
                pim = int(pim_v.get().strip()) if pim_v.get().strip() else 0
            except ValueError:
                messagebox.showerror("Invalid PIM", "PIM must be a number (or blank for default).", parent=dlg)
                return
            ltr = letter_v.get().strip()
            pwd = pwd_v.get()
            ro = ro_v.get()
            silent = not verbose_v.get()
            self.status_lbl.configure(text=f"Mounting {os.path.basename(vp)} to {ltr}:...")
            dlg.config(cursor="watch")

            def worker():
                err = None
                vol = None
                try:
                    vol = self.manager.mount(ltr, vp, pwd, kf_list, pim, read_only=ro, silent=silent)
                except Exception as exc:
                    err = str(exc)

                def done():
                    if dlg.winfo_exists():
                        dlg.config(cursor="")
                    self._refresh_all()
                    if err:
                        self.status_lbl.configure(text="Mount failed.")
                        messagebox.showerror("Mount Failed", err, parent=dlg if dlg.winfo_exists() else self)
                    else:
                        self.status_lbl.configure(text=f"Mounted {vol.display_label}")
                        if dlg.winfo_exists():
                            dlg.destroy()

                self.after(0, done)

            threading.Thread(target=worker, daemon=True).start()

        btns = tk.Frame(dlg, bg=p["bg_main"])
        btns.pack(fill="x", padx=14, pady=12)
        self._btn(btns, "+ Keyfiles...", add_kf).pack(side="left")
        self._btn(btns, "Cancel", dlg.destroy).pack(side="right")
        self._btn(btns, "Mount", do_mount, bg=p["bg_selected"], fg="#FFFFFF", padx=16).pack(side="right", padx=(0, 8))

    def _create_vault_dlg(self) -> None:
        if not find_veracrypt_format_exe():
            messagebox.showerror("VeraCrypt Not Found", "Install VeraCrypt (IDRIX.VeraCrypt) first.", parent=self)
            return

        dlg = tk.Toplevel(self)
        dlg.title("Create VeraCrypt Container (.hc)")
        dlg.geometry("540x430")
        dlg.configure(bg=self.pal["bg_main"])
        dlg.transient(self)
        dlg.grab_set()
        p = self.pal

        path_v = tk.StringVar()
        size_v = tk.StringVar(value="100")
        unit_v = tk.StringVar(value="MB")
        pwd_v = tk.StringVar()
        pim_v = tk.StringVar(value="")
        enc_v = tk.StringVar(value="AES")
        hash_v = tk.StringVar(value="sha512")
        fs_v = tk.StringVar(value="exFAT")
        quick_v = tk.BooleanVar(value=True)
        kf_list: List[str] = []

        def row(lbl, var, show="", browse=False):
            f = tk.Frame(dlg, bg=p["bg_main"])
            f.pack(fill="x", padx=14, pady=4)
            tk.Label(f, text=lbl, bg=p["bg_main"], fg=p["text_secondary"], font=("Segoe UI", 9), width=16, anchor="w").pack(side="left")
            tk.Entry(
                f, textvariable=var, show=show, bg=p["bg_elevated"], fg=p["text_primary"],
                insertbackground=p["accent"], relief="flat", highlightbackground=p["border_hairline"],
                highlightthickness=1, font=("Segoe UI", 9),
            ).pack(side="left", fill="x", expand=True, ipady=3)
            if browse:
                def _pick_save():
                    chosen = filedialog.asksaveasfilename(
                        parent=dlg, defaultextension=".hc",
                        filetypes=[("VeraCrypt Container", "*.hc"), ("All Files", "*.*")],
                    )
                    if chosen:
                        path_v.set(os.path.normpath(chosen))

                self._btn(f, "...", _pick_save, padx=8, pady=2).pack(side="left", padx=(4, 0))

        row("Container Path:", path_v, browse=True)

        sz_row = tk.Frame(dlg, bg=p["bg_main"])
        sz_row.pack(fill="x", padx=14, pady=4)
        tk.Label(sz_row, text="Size:", bg=p["bg_main"], fg=p["text_secondary"], font=("Segoe UI", 9), width=16, anchor="w").pack(side="left")
        tk.Entry(
            sz_row, textvariable=size_v, bg=p["bg_elevated"], fg=p["text_primary"],
            insertbackground=p["accent"], relief="flat", highlightbackground=p["border_hairline"],
            highlightthickness=1, font=("Segoe UI", 9), width=12,
        ).pack(side="left", ipady=3)
        ttk.Combobox(sz_row, textvariable=unit_v, values=["KB", "MB", "GB", "TB"], state="readonly", width=5).pack(side="left", padx=(6, 10))
        for val, u in [("100", "MB"), ("1", "GB"), ("5", "GB"), ("20", "GB")]:
            self._btn(
                sz_row, f"{val} {u}",
                lambda v=val, un=u: (size_v.set(v), unit_v.set(un)),
                padx=7, pady=2,
            ).pack(side="left", padx=2)

        row("Password:", pwd_v, show="*")
        row("PIM (optional):", pim_v)

        opts = tk.Frame(dlg, bg=p["bg_main"])
        opts.pack(fill="x", padx=14, pady=6)
        tk.Label(opts, text="Cipher / Hash / FS:", bg=p["bg_main"], fg=p["text_secondary"], font=("Segoe UI", 9), width=16, anchor="w").pack(side="left")
        ttk.Combobox(opts, textvariable=enc_v, values=["AES", "Serpent", "Twofish", "AES(Twofish)", "AES(Twofish(Serpent))"], state="readonly", width=16).pack(side="left", padx=(0, 6))
        ttk.Combobox(opts, textvariable=hash_v, values=["sha512", "sha256", "whirlpool", "blake2s"], state="readonly", width=10).pack(side="left", padx=(0, 6))
        ttk.Combobox(opts, textvariable=fs_v, values=["exFAT", "NTFS", "FAT"], state="readonly", width=8).pack(side="left")

        tk.Checkbutton(
            dlg, text="Quick Format (faster; uncheck for full random wipe)", variable=quick_v,
            bg=p["bg_main"], fg=p["text_primary"], selectcolor=p["bg_elevated"],
            activebackground=p["bg_main"], activeforeground="#FFFFFF", font=("Segoe UI", 9),
        ).pack(anchor="w", padx=14, pady=4)

        kf_lbl = tk.Label(dlg, text="Keyfiles: (none)", bg=p["bg_main"], fg=p["text_muted"], font=("Segoe UI", 8), anchor="w")
        kf_lbl.pack(fill="x", padx=14, pady=2)

        def add_kf():
            files = filedialog.askopenfilenames(parent=dlg, title="Select VeraCrypt Keyfile(s)")
            if files:
                kf_list.extend(files)
                kf_lbl.configure(text=f"Keyfiles ({len(kf_list)}): " + ", ".join(os.path.basename(x) for x in kf_list))

        def do_create():
            vp = path_v.get().strip()
            pwd = pwd_v.get()
            if not vp or not pwd:
                messagebox.showerror("Missing Info", "Provide a container path and password.", parent=dlg)
                return
            try:
                sz_val = float(size_v.get().strip() or "100")
                if sz_val <= 0:
                    raise ValueError("Size must be positive.")
                sz_unit = unit_v.get().strip() or "MB"
                pim = int(pim_v.get().strip()) if pim_v.get().strip() else 0
            except ValueError:
                messagebox.showerror("Invalid Input", "Size must be a positive number and PIM must be an integer.", parent=dlg)
                return

            self.status_lbl.configure(text=f"Creating VeraCrypt container: {os.path.basename(vp)}...")
            dlg.config(cursor="watch")

            def worker():
                err = None
                try:
                    self.manager.create_volume(
                        vp, sz_val, pwd, kf_list, pim,
                        filesystem=fs_v.get(), encryption=enc_v.get(),
                        hash_alg=hash_v.get(), quick=quick_v.get(),
                        size_unit=sz_unit,
                    )
                except Exception as exc:
                    err = str(exc)

                def done():
                    if dlg.winfo_exists():
                        dlg.config(cursor="")
                    if err:
                        self.status_lbl.configure(text="Container creation failed.")
                        messagebox.showerror("Create Failed", err, parent=dlg if dlg.winfo_exists() else self)
                    else:
                        self.status_lbl.configure(text=f"Created VeraCrypt container: {vp}")
                        if dlg.winfo_exists():
                            dlg.destroy()

                self.after(0, done)

            threading.Thread(target=worker, daemon=True).start()

        btns = tk.Frame(dlg, bg=p["bg_main"])
        btns.pack(fill="x", padx=14, pady=12)
        self._btn(btns, "+ Keyfiles...", add_kf).pack(side="left")
        self._btn(btns, "Official Wizard...", self._launch_wizard).pack(side="left", padx=(6, 0))
        self._btn(btns, "Cancel", dlg.destroy).pack(side="right")
        self._btn(btns, "Create", do_create, bg=p["bg_selected"], fg="#FFFFFF", padx=16).pack(side="right", padx=(0, 8))

    def _launch_wizard(self) -> None:
        try:
            self.manager.launch_creation_wizard()
        except Exception as exc:
            messagebox.showerror("VeraCrypt Wizard", str(exc), parent=self)

    def _launch_app(self) -> None:
        try:
            self.manager.launch_veracrypt_gui()
        except Exception as exc:
            messagebox.showerror("VeraCrypt", str(exc), parent=self)

    def _show_tools_menu(self) -> None:
        m = tk.Menu(
            self, tearoff=0, bg="#080808", fg=self.pal["text_primary"],
            activebackground=self.pal["bg_selected"], activeforeground="#FFFFFF",
            bd=1, relief="solid", font=("Segoe UI", 9),
        )
        m.add_command(label="Open VeraCrypt App...", command=self._launch_app)
        m.add_command(label="Open Volume Creation Wizard (Hidden / Standard)...", command=self._launch_wizard)
        m.add_separator()
        m.add_command(label="Force Dismount Selected", command=self._force_dismount_selected)
        m.tk_popup(self.winfo_pointerx(), self.winfo_pointery())

    def _force_dismount_selected(self) -> None:
        if self.selected_letter not in self.manager.volumes:
            return
        try:
            self.manager.dismount(self.selected_letter, force=True)
            self._refresh_all()
            self.status_lbl.configure(text=f"Force-dismounted {self.selected_letter}:")
        except Exception as exc:
            messagebox.showerror("Force Dismount Failed", str(exc), parent=self)
