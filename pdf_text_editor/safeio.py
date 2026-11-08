"""Crash-safe file writing, change detection and recovery copies.

Saving never writes into the destination directly: the bytes go to a temporary
file in the same folder, are flushed to disk and read back, and only then
replace the destination in one atomic step (MoveFileEx on Windows). If anything
fails before that step, the destination is untouched and the temporary file is
removed.
"""
from __future__ import annotations

import errno
import json
import os
import time
import uuid


class SaveError(Exception):
    """A save failed; the message is written for the user. The file on disk is unchanged."""


def _friendly(e: OSError, path: str) -> str:
    name = os.path.basename(path)
    win = getattr(e, "winerror", None)
    if e.errno == errno.ENOSPC or win in (39, 112):
        return f"There is not enough free space to save “{name}”. Free some space or save to another drive."
    if win in (32, 33):
        return (f"“{name}” is open in another program, which is locking it. Close it there, "
                "or save under a different name.")
    if isinstance(e, PermissionError) or e.errno in (errno.EACCES, errno.EPERM):
        return (f"Windows did not allow writing “{name}”. The file or folder may be read-only, "
                "protected, or open in another program. Try saving under a different name or folder.")
    if isinstance(e, FileNotFoundError):
        return f"The folder for “{name}” no longer exists. Choose another place to save."
    return f"Could not save “{name}”: {e.strerror or e}"


def atomic_write(path: str, data: bytes, verify=None) -> None:
    """Write `data` to `path` so that `path` holds either its old content or
    all of `data`, never a mix. `verify(bytes)` may raise to stop the replace."""
    path = os.path.abspath(path)
    folder = os.path.dirname(path)
    tmp = os.path.join(folder, f".~{os.path.basename(path)}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        try:
            with open(tmp, "xb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            with open(tmp, "rb") as fh:
                back = fh.read()
        except OSError as e:
            raise SaveError(_friendly(e, path)) from e
        if back != data:
            raise SaveError(f"The saved copy of “{os.path.basename(path)}” did not read back correctly, "
                            "so the original was left as it was. The disk may be failing.")
        if verify is not None:
            verify(back)
        try:
            os.replace(tmp, path)
        except OSError as e:
            raise SaveError(_friendly(e, path)) from e
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def stamp(path: str | None):
    """What the file on disk looks like now (size and modification time), or None."""
    if not path:
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns)


# ---------------------------------------------------------------------------
# Recovery copies: the unsaved document, kept apart from the user's files
# ---------------------------------------------------------------------------
RETENTION_DAYS = 7


class Recovery:
    """One recovery slot for the document open in this window."""

    def __init__(self, folder: str):
        self.folder = os.path.join(folder, "recovery")
        self.id = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"

    @property
    def pdf(self) -> str:
        return os.path.join(self.folder, self.id + ".pdf")

    @property
    def info(self) -> str:
        return os.path.join(self.folder, self.id + ".json")

    def write(self, data: bytes, meta: dict) -> None:
        os.makedirs(self.folder, exist_ok=True)
        atomic_write(self.pdf, data)
        meta = dict(meta, pid=os.getpid(), time=time.time(), size=len(data))
        atomic_write(self.info, json.dumps(meta, ensure_ascii=False).encode("utf-8"))

    def clear(self) -> None:
        for p in (self.info, self.pdf):
            try:
                os.remove(p)
            except OSError:
                pass

    # ---- after a crash ----------------------------------------------------
    @staticmethod
    def _alive(pid: int) -> bool:
        if pid == os.getpid():
            return True
        try:
            import psutil   # noqa: F401  (optional)
            return psutil.pid_exists(pid)
        except Exception:
            pass
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259     # STILL_ACTIVE
        except Exception:
            return False

    @classmethod
    def orphans(cls, folder: str) -> list:
        """Recovery copies left by windows that did not close normally.
        Copies older than RETENTION_DAYS are deleted."""
        folder = os.path.join(folder, "recovery")
        found = []
        try:
            names = os.listdir(folder)
        except OSError:
            return found
        for name in names:
            if not name.endswith(".json"):
                continue
            info = os.path.join(folder, name)
            pdf = info[:-5] + ".pdf"
            try:
                meta = json.load(open(info, encoding="utf-8"))
            except (OSError, ValueError):
                meta = None
            if meta is None or not os.path.exists(pdf):
                for p in (info, pdf):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                continue
            if time.time() - meta.get("time", 0) > RETENTION_DAYS * 86400:
                for p in (info, pdf):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                continue
            if cls._alive(int(meta.get("pid", 0))):
                continue
            found.append(dict(meta, info_path=info, pdf_path=pdf))
        return sorted(found, key=lambda m: -m.get("time", 0))

    @staticmethod
    def discard(entry: dict) -> None:
        for p in (entry.get("info_path"), entry.get("pdf_path")):
            try:
                if p:
                    os.remove(p)
            except OSError:
                pass

    @staticmethod
    def delete_all(folder: str) -> int:
        folder = os.path.join(folder, "recovery")
        n = 0
        try:
            for name in os.listdir(folder):
                try:
                    os.remove(os.path.join(folder, name))
                    n += name.endswith(".pdf")
                except OSError:
                    pass
        except OSError:
            pass
        return n
