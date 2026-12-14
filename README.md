# BlackExplorer

A fast, pure OLED black (`#000000`) Windows File Explorer built with Python's standard library (`tkinter` + `ctypes`), featuring **Everything** instant search, multi-tab browsing, **DiskLens** storage visualization, **CleanSweep** junk cleanup, and optional **VeraCrypt** volume integration.

## Features

- **Pure Black & Customizable Themes** — Live theme switching across tabs, breadcrumbs, command bars, and DiskLens.
- **Instant Global Search** — Native IPC integration with **Everything 1.5 / 1.4** (automatically falls back to fast local search if Everything is not running).
- **Multi-Tab & Virtualized File List** — Smooth scrolling across large directories with collapsible sidebar and preview pane.
- **DiskLens** — Color-oriented TreeSize view and nested folder treemap (Type / Heat / Age modes).
- **CleanSweep** — Built-in temp/cache cleanup tool.
- **VeraCrypt Integration** — Native detection, mounting, and safe dismounting of VeraCrypt volumes (optional; requires VeraCrypt installed).

## Requirements

- **Windows 10 / 11**
- **Python 3.9+** (zero required third-party dependencies — standard library only)
- **Optional:**
  - `pip install -r requirements-optional.txt` (`pillow` for `.jpg`/`.webp`/`.bmp` preview thumbnails, `pywin32` for `Shift+Right-Click` native Explorer shell menus)
  - [Everything](https://www.voidtools.com/) running in the background for instant global search
  - [VeraCrypt](https://www.veracrypt.fr/) for encrypted volume management

## Quick Start

```powershell
git clone https://github.com/crowley-labs/BlackExplorer.git
cd BlackExplorer
pythonw BlackExplorer.pyw
```

Or double-click `scripts\launch.bat`.

### Add Desktop & Start Menu Shortcuts

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install-shortcuts.ps1
```

Then search **Black Explorer** in the Start Menu → Right-click → **Pin to taskbar**.

## Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+F` / `Ctrl+E` | Focus search bar (`Esc` clears) |
| `Ctrl+T` / `Ctrl+W` / `Ctrl+Tab` | New tab / Close tab / Cycle tabs |
| `Ctrl+L` / `Alt+D` | Edit address bar path |
| `Alt+P` | Toggle preview pane |
| `Ctrl+B` | Toggle left sidebar |
| `Ctrl+H` | Toggle hidden & system files |
| `Ctrl+,` | Open settings (`%APPDATA%\BlackExplorer\settings.json`) |
| `Ctrl+Shift+E` | Open current query in Everything GUI |
| `F2` / `Del` / `Ctrl+Shift+N` | Rename / Recycle / New folder |

## Project Structure

```text
BlackExplorer/
├── BlackExplorer.pyw          # Entry point
├── src/                       # Core modules (virtual list, Everything IPC, DiskLens, CleanSweep, VeraCrypt, settings)
├── assets/                    # Application icon
├── scripts/                   # Launcher & Windows shortcut installer
├── requirements-optional.txt  # Optional Pillow & pywin32 enhancements
└── LICENSE                    # MIT
```

## License

[MIT](LICENSE)

*Developed with AI assistance and tested on Windows 11.*
