"""Isolated Tk process so the picker and overlay never share a Tcl interpreter."""
from pathlib import Path
import os
import sys


def choose_directory(initial: str = "") -> str:
    tcl = Path(sys.executable).parent / "tcl"
    for key, folder in (("TCL_LIBRARY", "tcl8.6"), ("TK_LIBRARY", "tk8.6")):
        if (tcl / folder).is_dir():
            os.environ[key] = str(tcl / folder)

    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    try:
        root.withdraw()
        root.attributes("-topmost", True)
        root.update_idletasks()
        start = Path(initial) if initial else None
        if start and start.is_file():
            start = start.parent
        return filedialog.askdirectory(
            initialdir=str(start) if start and start.is_dir() else "",
            parent=root, title="选择 Unity 游戏文件夹", mustexist=True
        ) or ""
    finally:
        root.destroy()


if __name__ == "__main__":
    sys.stdout.buffer.write(choose_directory(sys.argv[1] if len(sys.argv) > 1 else "").encode("utf-8"))
