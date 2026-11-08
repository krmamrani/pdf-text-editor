"""Windows' own edit box, used to edit right-to-left text in place.

Tk's Entry places its cursor by measuring the characters in the order they
are stored, but Windows draws Arabic and Hebrew right to left (and mixed
text in runs), so in a Tk Entry the cursor and the selection land in the
wrong place. The Windows EDIT control lays bidirectional text out itself:
cursor, mouse selection and arrow keys behave as in Notepad.

The control sits inside a Tk frame. Its window procedures are called by
Windows from inside Tk's event loop but outside Tcl, where calling back into
Tk is not safe, so they only note what happened; a short Tk timer acts on it.
Tk does not know the control: while it has the keyboard, Tk believes the
application lost the focus, so the caller gives the focus back to a Tk
widget with focus_force() when the box closes.
"""
from __future__ import annotations

import ctypes
import sys
import tkinter as tk

__all__ = ["NativeEdit", "available"]

WM_SETFOCUS = 0x0007
WM_SETFONT = 0x0030
WM_ERASEBKGND = 0x0014
WM_KEYDOWN = 0x0100
WM_CHAR = 0x0102
WM_LBUTTONDOWN = 0x0201
WM_CTLCOLOREDIT = 0x0133
EM_SETSEL = 0x00B1
EM_SCROLLCARET = 0x00B7
EM_SETLIMITTEXT = 0x00C5
EM_EMPTYUNDOBUFFER = 0x00CD
EM_SETMARGINS = 0x00D3
EC_LEFTMARGIN, EC_RIGHTMARGIN = 1, 2
WS_CHILD, WS_VISIBLE, WS_CLIPCHILDREN = 0x40000000, 0x10000000, 0x02000000
ES_LEFT, ES_RIGHT, ES_AUTOHSCROLL = 0x0, 0x2, 0x80
WS_EX_NOPARENTNOTIFY, WS_EX_RTLREADING = 0x4, 0x2000
GWLP_WNDPROC = -4
GW_CHILD = 5
GA_ROOT = 2
VK_RETURN, VK_ESCAPE, VK_CONTROL, VK_MENU = 0x0D, 0x1B, 0x11, 0x12
IDC_IBEAM = 32513
CLEARTYPE_QUALITY = 5
DEFAULT_CHARSET = 1
HOST_CLASS = "PdfTextEditorEditHost"
# characters a single-line EDIT would beep at or insert as boxes: Ctrl+A, Tab,
# line feed, Enter, Escape, Ctrl+Backspace
SWALLOWED_CHARS = {0x01, 0x09, 0x0A, 0x0D, 0x1B, 0x7F}
POLL_MS = 30

_api = None        # the Win32 functions, once loaded
_hosts: dict = {}  # host window handle -> NativeEdit, for its colours


def available() -> bool:
    """True when the native box can be used (Windows, and the API loaded)."""
    global _api
    if _api is None:
        try:
            _api = _load()
        except Exception:
            _api = False
    return bool(_api)


def _load():
    if sys.platform != "win32":
        return False
    from ctypes import wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32")
    kernel32 = ctypes.WinDLL("kernel32")
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                    ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                    ("lpszClassName", wt.LPCWSTR)]

    def sig(fn, res, *args):
        fn.restype, fn.argtypes = res, list(args)

    sig(user32.CreateWindowExW, wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
    sig(user32.DestroyWindow, wt.BOOL, wt.HWND)
    sig(user32.IsWindow, wt.BOOL, wt.HWND)
    sig(user32.MoveWindow, wt.BOOL, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.BOOL)
    sig(user32.SendMessageW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    sig(user32.CallWindowProcW, LRESULT, ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    sig(user32.DefWindowProcW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    set_proc = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    sig(set_proc, ctypes.c_void_p, wt.HWND, ctypes.c_int, ctypes.c_void_p)
    sig(user32.GetWindowTextLengthW, ctypes.c_int, wt.HWND)
    sig(user32.GetWindowTextW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    sig(user32.SetWindowTextW, wt.BOOL, wt.HWND, wt.LPCWSTR)
    sig(user32.SetFocus, wt.HWND, wt.HWND)
    sig(user32.GetFocus, wt.HWND)
    sig(user32.GetForegroundWindow, wt.HWND)
    sig(user32.GetAncestor, wt.HWND, wt.HWND, wt.UINT)
    sig(user32.GetWindow, wt.HWND, wt.HWND, wt.UINT)
    sig(user32.GetKeyState, ctypes.c_short, ctypes.c_int)
    sig(user32.GetClientRect, wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
    sig(user32.FillRect, ctypes.c_int, wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH)
    sig(user32.LoadCursorW, wt.HANDLE, wt.HINSTANCE, ctypes.c_void_p)
    sig(user32.RegisterClassW, wt.ATOM, ctypes.POINTER(WNDCLASSW))
    sig(gdi32.CreateFontW, wt.HFONT, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR)
    sig(gdi32.CreateSolidBrush, wt.HBRUSH, wt.COLORREF)
    sig(gdi32.DeleteObject, wt.BOOL, wt.HGDIOBJ)
    sig(gdi32.SetBkColor, wt.COLORREF, wt.HDC, wt.COLORREF)
    sig(gdi32.SetTextColor, wt.COLORREF, wt.HDC, wt.COLORREF)
    sig(kernel32.GetModuleHandleW, wt.HMODULE, wt.LPCWSTR)

    def host_proc(hwnd, msg, wparam, lparam):
        """Paints the box's background and gives the edit control its colours."""
        try:
            box = _hosts.get(hwnd)
            if box is not None:
                if msg == WM_CTLCOLOREDIT:
                    gdi32.SetBkColor(wparam, box.bg)
                    gdi32.SetTextColor(wparam, box.fg)
                    return box.brush
                if msg == WM_ERASEBKGND:
                    rc = wt.RECT()
                    user32.GetClientRect(hwnd, ctypes.byref(rc))
                    user32.FillRect(wparam, ctypes.byref(rc), box.brush)
                    return 1
                if msg in (WM_LBUTTONDOWN, WM_SETFOCUS):   # a click beside the text still edits
                    user32.SetFocus(user32.GetWindow(hwnd, GW_CHILD))
                    return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    api = type("Win32", (), {})()
    api.wt, api.user32, api.gdi32, api.WNDPROC, api.set_proc = wt, user32, gdi32, WNDPROC, set_proc
    api.hinst = kernel32.GetModuleHandleW(None)
    api.host_proc = WNDPROC(host_proc)   # kept alive for the life of the process
    wc = WNDCLASSW(lpfnWndProc=api.host_proc, hInstance=api.hinst, lpszClassName=HOST_CLASS,
                   hCursor=user32.LoadCursorW(None, IDC_IBEAM))
    if not user32.RegisterClassW(ctypes.byref(wc)) and ctypes.get_last_error() != 1410:  # 1410: already there
        return False
    api.wndclass = wc
    return api


def _colorref(color: str) -> int:
    r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
    return r | (g << 8) | (b << 16)


class NativeEdit:
    """A one-line Windows edit box inside a Tk frame, with the small part of
    the tk.Entry interface the editor uses: get(), focus_set(), destroy().

    keys maps "Return", "Escape" and "Control-<letter>" to callbacks, which
    run from Tk's event loop; on_change(text) runs after the text changes.
    """

    def __init__(self, master, text: str, *, family: str, size: int, bold: bool = False,
                 italic: bool = False, rtl: bool = True, bg: str = "#ffffff", fg: str = "#000000",
                 border: str = "#000000", border_width: int = 2, line_height: int = 0,
                 keys: dict | None = None, on_change=None):
        if not available():
            raise OSError("The Windows edit box is not available.")
        a = _api
        self.master = master
        self.keys = dict(keys or {})
        self.on_change = on_change
        self.bg, self.fg = _colorref(bg), _colorref(fg)
        self.border_width = border_width
        self.line_height = line_height or size + size // 3
        self._pending: list = []
        self._eat_char = False
        self._job = None
        self._was_active = True
        self._had_focus = True
        self._tk_last = None
        self._refocus = 0
        self.hwnd = self.host = None
        self.brush = self.font = None
        self.frame = tk.Frame(master, bg=border, bd=0, highlightthickness=0, takefocus=0)
        try:
            self.brush = a.gdi32.CreateSolidBrush(self.bg)
            self.host = a.user32.CreateWindowExW(WS_EX_NOPARENTNOTIFY, HOST_CLASS, None,
                                                 WS_CHILD | WS_VISIBLE | WS_CLIPCHILDREN, border_width,
                                                 border_width, 10, 10, self.frame.winfo_id(), None,
                                                 a.hinst, None)
            if not self.host:
                raise ctypes.WinError(ctypes.get_last_error())
            _hosts[self.host] = self
            style = WS_CHILD | WS_VISIBLE | ES_AUTOHSCROLL | (ES_RIGHT if rtl else ES_LEFT)
            self.hwnd = a.user32.CreateWindowExW(WS_EX_NOPARENTNOTIFY | (WS_EX_RTLREADING if rtl else 0), "EDIT",
                                                 None, style, 0, 0, 10, 10, self.host, None, a.hinst, None)
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self.font = a.gdi32.CreateFontW(-size, 0, 0, 0, 700 if bold else 400, int(italic), 0, 0,
                                            DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, family)
            a.user32.SendMessageW(self.hwnd, WM_SETFONT, self.font, 0)
            pad = max(2, size // 4)
            a.user32.SendMessageW(self.hwnd, EM_SETMARGINS, EC_LEFTMARGIN | EC_RIGHTMARGIN, pad | (pad << 16))
            a.user32.SendMessageW(self.hwnd, EM_SETLIMITTEXT, 0, 0)
            a.user32.SetWindowTextW(self.hwnd, text)
            a.user32.SendMessageW(self.hwnd, EM_EMPTYUNDOBUFFER, 0, 0)
            self._text = self.get()
            self._proc = a.WNDPROC(self._edit_proc)
            self._old_proc = a.set_proc(self.hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p))
        except Exception:
            self.destroy()
            raise
        self.top = a.user32.GetAncestor(self.hwnd, GA_ROOT)
        self.frame.bind("<Configure>", self._layout)
        self.frame.bind("<Destroy>", lambda e: self._release() if e.widget is self.frame else None)
        self._job = self.frame.after(POLL_MS, self._poll)

    @property
    def widget(self) -> tk.Frame:
        return self.frame

    # -- the Entry-like interface -----------------------------------------
    def get(self) -> str:
        if not self.hwnd:
            return self._text
        user32 = _api.user32
        n = user32.GetWindowTextLengthW(self.hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(self.hwnd, buf, n + 1)
        return buf.value

    def focus_set(self):
        if self.hwnd:
            self.frame.update_idletasks()   # map the frame first
            _api.user32.SetFocus(self.hwnd)

    def has_focus(self) -> bool:
        return bool(self.hwnd) and _api.user32.GetFocus() == self.hwnd

    def set_cursor(self, index: int):
        """Put the cursor before character `index` of the text (reading order)."""
        if self.hwnd:
            _api.user32.SendMessageW(self.hwnd, EM_SETSEL, index, index)
            _api.user32.SendMessageW(self.hwnd, EM_SCROLLCARET, 0, 0)

    def destroy(self):
        self._release()
        try:
            self.frame.destroy()
        except tk.TclError:
            pass

    # -- internals ----------------------------------------------------------
    def _release(self):
        """Destroy the Windows controls and free their GDI objects (idempotent)."""
        if self._job is not None:
            try:
                self.frame.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        if self.hwnd:
            self._text = self.get()
        a = _api
        if self.hwnd and getattr(self, "_old_proc", None):
            a.set_proc(self.hwnd, GWLP_WNDPROC, self._old_proc)
        if self.host and a.user32.IsWindow(self.host):
            a.user32.DestroyWindow(self.host)   # takes the edit control with it
        _hosts.pop(self.host, None)
        self.hwnd = self.host = None
        for obj in (self.font, self.brush):
            if obj:
                a.gdi32.DeleteObject(obj)
        self.font = self.brush = None

    def _layout(self, _event=None):
        if not self.hwnd:
            return
        b = self.border_width
        w, h = max(1, self.frame.winfo_width() - 2 * b), max(1, self.frame.winfo_height() - 2 * b)
        eh = min(h, self.line_height + 2)
        _api.user32.MoveWindow(self.host, b, b, w, h, True)
        _api.user32.MoveWindow(self.hwnd, 0, (h - eh) // 2, w, eh, True)

    def _edit_proc(self, hwnd, msg, wparam, lparam):
        # Runs inside Windows' message dispatch: no Tk calls here, only notes.
        user32 = _api.user32
        try:
            if msg == WM_KEYDOWN:
                ctrl = user32.GetKeyState(VK_CONTROL) < 0 and not user32.GetKeyState(VK_MENU) < 0
                name = None
                if wparam == VK_RETURN:
                    name = "Return"
                elif wparam == VK_ESCAPE:
                    name = "Escape"
                elif ctrl and wparam == ord("A"):
                    user32.SendMessageW(hwnd, EM_SETSEL, 0, -1)
                    return 0
                elif ctrl and 0x41 <= wparam <= 0x5A and f"Control-{chr(wparam).lower()}" in self.keys:
                    name = f"Control-{chr(wparam).lower()}"
                    self._eat_char = True   # its control character (Ctrl+H is Backspace) must not reach the box
                if name is not None:
                    self._pending.append(name)
                    return 0
            elif msg == WM_CHAR:
                if self._eat_char or wparam in SWALLOWED_CHARS:
                    self._eat_char = False
                    return 0
        except Exception:
            pass
        return user32.CallWindowProcW(self._old_proc, hwnd, msg, wparam, lparam)

    def _poll(self):
        self._job = None
        try:
            self._tick()
        finally:
            if self.hwnd and self._job is None:
                self._job = self.frame.after(POLL_MS, self._poll)

    def _tick(self):
        while self._pending and self.hwnd:
            fn = self.keys.get(self._pending.pop(0))
            if fn is not None:
                fn()            # may close the box
        if not self.hwnd:
            return
        text = self.get()
        if text != self._text:
            self._text = text
            if self.on_change is not None:
                self.on_change(text)
        if self.hwnd:
            self._keep_focus()

    def _keep_focus(self):
        """When the window is activated again (Alt+Tab), Tk gives the keyboard
        to its last focus widget; hand it back to the box, as a Tk Entry would
        get it back, unless the window was activated by a click on another
        widget or the box did not have the keyboard when the window lost it."""
        user32 = _api.user32
        active = user32.GetForegroundWindow() == self.top
        if active and not self._was_active:
            self._refocus = 10 if self._had_focus else 0
        self._was_active = active
        if active and not self._refocus:
            self._had_focus = self.has_focus()
            if self._had_focus:
                self._tk_last = self.frame.winfo_toplevel().focus_lastfor()
        if self._refocus:
            self._refocus -= 1
            try:
                tk_focus = self.frame.focus_get()
            except (KeyError, tk.TclError):
                tk_focus = None
            if tk_focus not in (None, self._tk_last, self.frame.winfo_toplevel()):
                self._refocus = 0       # the user clicked another widget
            elif user32.GetFocus() in (None, self.top, self.master.winfo_id(),
                                       self.master.winfo_toplevel().winfo_id()):
                user32.SetFocus(self.hwnd)
