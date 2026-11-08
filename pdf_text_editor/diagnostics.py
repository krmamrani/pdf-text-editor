"""Diagnostic export: one zip the user can attach to a support request.

It holds the local log files and basic facts about the machine and the app.
It never holds documents, recovery copies, the saved signature or file
names, and it is only written where the user chooses. Nothing is sent.
"""
from __future__ import annotations

import datetime
import json
import os
import platform
import sys
import zipfile

LOG_FILES = ("app.log", "app.log.1", "app.log.2", "app.log.3", "crash.log")


def facts(app_name: str, version: str) -> dict:
    import pymupdf
    import tkinter
    try:
        import ctypes
        dpi = ctypes.windll.user32.GetDpiForSystem()
    except Exception:  # noqa: BLE001
        dpi = None
    return {
        "app": app_name, "version": version,
        "frozen": bool(getattr(sys, "frozen", False)),
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "os": platform.platform(), "machine": platform.machine(),
        "python": sys.version.split()[0], "pymupdf": pymupdf.VersionBind,
        "mupdf": pymupdf.VersionFitz, "tk": tkinter.TkVersion, "system_dpi": dpi,
        "cpu_count": os.cpu_count(),
    }


def export(dest: str, data_folder: str, app_name: str, version: str) -> list:
    """Write the zip to dest; returns the names put in it."""
    names = []
    tmp = dest + ".part"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("system.json", json.dumps(facts(app_name, version), indent=1))
            names.append("system.json")
            for n in LOG_FILES:
                p = os.path.join(data_folder, "logs", n)
                if os.path.isfile(p):
                    z.write(p, "logs/" + n)
                    names.append("logs/" + n)
            z.writestr("README.txt",
                       f"Diagnostics from {app_name} {version}.\n"
                       "Contains log files (code locations and error types only) and system facts.\n"
                       "It contains no documents, file names, recovery copies or signatures.\n")
            names.append("README.txt")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return names
