"""Open a native folder picker and print the selected path for the caller.

Windows and desktop Linux use Tk.  Android/Termux has no Tk display server, so
the Settings page offers a path field instead (see ``picker_available``).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from platform_support import is_android


def picker_available() -> bool:
    """True when a native Tk folder picker can open on this device."""
    if is_android():
        return False
    if os.name != "nt" and sys.platform != "darwin" and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return False
    try:
        import tkinter  # noqa: F401
    except Exception:
        return False
    return True


def _filedialog():
    try:
        from tkinter import Tk, filedialog
    except Exception as error:  # Termux and minimal installs ship no Tk
        raise RuntimeError(
            "This device has no native folder picker. Type the folder path instead."
        ) from error
    return Tk, filedialog


def select_download_folder(
    initial_directory: str | None = None,
    title: str = "Select Media Download Folder",
) -> str | None:
    Tk, filedialog = _filedialog()

    root = Tk()
    root.withdraw()
    try:
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        return filedialog.askdirectory(
            parent=root,
            title=title,
            initialdir=initial_directory or str(Path.home()),
            mustexist=True,
        ) or None
    finally:
        root.destroy()


def select_cookie_file(
    initial_directory: str | None = None,
    title: str = "Select a Netscape cookie export",
) -> str | None:
    """Open a native file picker for a cookies.txt export."""
    Tk, filedialog = _filedialog()

    root = Tk()
    root.withdraw()
    try:
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        return filedialog.askopenfilename(
            parent=root,
            title=title,
            initialdir=initial_directory or str(Path.home() / "Downloads"),
            filetypes=[("Cookie exports", "*.txt"), ("All files", "*.*")],
        ) or None
    finally:
        root.destroy()


def main(arguments: list[str] | None = None) -> int:
    values = arguments if arguments is not None else sys.argv[1:]
    initial_directory = values[0] if values else None
    selected = select_download_folder(initial_directory)
    if selected:
        print(selected)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
