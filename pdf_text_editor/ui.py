"""The look of the window: a bright, calm "Clean Professional" theme.

Colours, the ttk styles every part of the window uses (rounded buttons,
fields with an accent ring while they have the keyboard, tabs marked by a
bar), icons drawn from Windows' icon font, and tooltips. Everything is
drawn by paint.py, so no image library is needed.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from . import paint

# --------------------------------------------------------------------------
# Colours
# --------------------------------------------------------------------------
BG = "#ffffff"              # panels, header
CHROME = "#f6f7fb"          # mode bar, status bar, left panel
CANVAS = "#e9ebf1"          # behind the pages
BORDER = "#e3e5ec"
BORDER_STRONG = "#cfd3dd"
TEXT = "#1f2330"
MUTED = "#5b6172"
HINT = "#646a7a"            # 5.4:1 on white
DISABLED = "#a3a8b5"
ACCENT = "#5146d8"          # 6.5:1 on white
ACCENT_HOVER = "#4338ca"
ACCENT_PRESSED = "#3730a3"
ACCENT_SOFT = "#eeecfd"
ACCENT_SOFT_HOVER = "#e2defb"
HOVER_BG = "#f0f1f5"
PRESSED_BG = "#e4e6ee"
DANGER = "#c62828"
OK_BG, OK_FG = "#e7f6ec", "#1e7b3c"
WARN_BG, WARN_FG = "#fff4e0", "#8a5300"
PAGE_SHADOW = ("#d3d6df", "#dcdfe7", "#e3e5ec")   # from the page outwards

# Other looks, chosen with Review > Theme (saved in settings.json, used from
# the next start). Only the window changes: pages keep their own colours.
THEMES = {
    "light": ("Light", {}),
    "dark": ("Dark", dict(
        BG="#1f2128", CHROME="#17181d", CANVAS="#2a2c34", BORDER="#33363f", BORDER_STRONG="#474b57",
        TEXT="#e8e9ee", MUTED="#b1b5c1", HINT="#a3a8b5", DISABLED="#666b78",
        ACCENT="#8b83ff", ACCENT_HOVER="#a29bff", ACCENT_PRESSED="#7067f0",
        ACCENT_SOFT="#2f2c55", ACCENT_SOFT_HOVER="#3a3666", HOVER_BG="#2b2d35", PRESSED_BG="#353843",
        DANGER="#ff6b6b", OK_BG="#18352a", OK_FG="#7fd8a0", WARN_BG="#3b2f17", WARN_FG="#f2c46d",
        PAGE_SHADOW=("#141519", "#1b1c21", "#222329"))),
    "slate": ("Slate blue", dict(
        BG="#f7f9fc", CHROME="#e8eef6", CANVAS="#d5dde9", BORDER="#d3dbe7", BORDER_STRONG="#b7c3d4",
        TEXT="#17212f", MUTED="#4d5b6e", HINT="#56637a", DISABLED="#9aa6b6",
        ACCENT="#1f66c1", ACCENT_HOVER="#1957a6", ACCENT_PRESSED="#144786",
        ACCENT_SOFT="#e1ecfa", ACCENT_SOFT_HOVER="#d0e1f7", HOVER_BG="#e9eef5", PRESSED_BG="#dce4ef",
        PAGE_SHADOW=("#bcc6d4", "#c8d1dd", "#d0d8e3"))),
    "warm": ("Warm paper", dict(
        BG="#fffdf8", CHROME="#f6f1e7", CANVAS="#e8e0d0", BORDER="#e6dccb", BORDER_STRONG="#d2c5ad",
        TEXT="#2b241b", MUTED="#62574a", HINT="#6b5f50", DISABLED="#b0a593",
        ACCENT="#a4511b", ACCENT_HOVER="#8c4416", ACCENT_PRESSED="#733712",
        ACCENT_SOFT="#f7e8dc", ACCENT_SOFT_HOVER="#f1dccb", HOVER_BG="#f3ede2", PRESSED_BG="#ebe2d3",
        PAGE_SHADOW=("#d2c7b4", "#dbd1c0", "#e3dacb"))),
}


def _saved_theme() -> str:
    import json
    import os
    folder = os.environ.get("PDF_TEXT_EDITOR_DATA") or os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"), "PDF Text Editor")
    try:
        with open(os.path.join(folder, "settings.json"), encoding="utf-8") as fh:
            name = json.load(fh).get("theme", "light")
    except (OSError, ValueError, AttributeError):
        name = "light"
    return name if name in THEMES else "light"


THEME_NAME = _saved_theme()
globals().update(THEMES[THEME_NAME][1])
DARK = THEME_NAME == "dark"
DISABLED_BG = "#24262d" if DARK else ("#f7f8fa" if THEME_NAME == "light" else HOVER_BG)
PRIMARY_DISABLED = "#45407a" if DARK else ("#c9c6f2" if THEME_NAME == "light" else ACCENT_SOFT_HOVER)
FIELD_HOVER = "#5a5f6c" if DARK else "#b5bac7"

FONT = "Segoe UI"
# Side of the stretchable box pictures of buttons (see Theme._box).
BOX_GROW = 96


class I:
    """Icon characters of Segoe Fluent Icons / Segoe MDL2 Assets."""
    OPEN = chr(0xE8E5)
    SAVE = chr(0xE74E)
    SAVE_AS = chr(0xE792)
    UNDO = chr(0xE7A7)
    REDO = chr(0xE7A6)
    FIND = chr(0xE721)
    EDIT = chr(0xE70F)
    FONT = chr(0xE8D2)
    ADD = chr(0xE710)
    HIGHLIGHT = chr(0xE7E6)
    COMMENT = chr(0xE90A)
    DRAW = chr(0xE76D)
    NOTE = chr(0xE70B)
    SIGN = chr(0xEE56)
    ROTATE_L = chr(0xE7AD)
    ROTATE_R = chr(0xE7AD)
    UP = chr(0xE74A)
    DOWN = chr(0xE74B)
    BLANK = chr(0xE8A5)
    INSERT_FILE = chr(0xE8DE)
    EXTRACT = chr(0xE78B)
    DELETE = chr(0xE74D)
    PAGES = chr(0xF0E2)
    ZOOM_IN = chr(0xE8A3)
    ZOOM_OUT = chr(0xE71F)
    FIT_WIDTH = chr(0xE799)
    FIT_PAGE = chr(0xE9A6)
    PREV = chr(0xE76B)
    NEXT = chr(0xE76C)
    CLOSE = chr(0xE711)
    DATE = chr(0xE787)
    TICK = chr(0xE73E)
    OCR = chr(0xEE6F)
    LOCK = chr(0xE72E)
    THEME = chr(0xE790)
    INFO = chr(0xE946)
    EXPORT = chr(0xE72D)
    PRINT = chr(0xE749)
    COMPRESS = chr(0xE73F)
    IMAGE = chr(0xEB9F)
    TEXT_FILE = chr(0xE8A4)
    REDACT = chr(0xED1A)
    RECT = chr(0xE739)
    ELLIPSE = chr(0xEA3A)
    LINE = chr(0xE738)
    ARROW = chr(0xE72A)
    CROP = chr(0xE7A8)
    UNCROP = chr(0xE740)
    PANEL_L = chr(0xE8A0)
    PANEL_R = chr(0xE89F)
    FOLDER = chr(0xE8B7)
    RECENT = chr(0xE81C)
    DOC = chr(0xE8A5)
    UNDERLINE = chr(0xE8DC)
    STRIKE = chr(0xEDE0)
    FORM = chr(0xE8A4)
    ALIGN_L = chr(0xE8E4)
    ALIGN_C = chr(0xE8E3)
    ALIGN_R = chr(0xE8E2)


class Theme:
    """Makes the styles once for the window. `k` is the screen's scale
    (1.0 at 96 DPI)."""

    def __init__(self, root: tk.Misc, k: float):
        self.root = root
        self.k = k
        self._images: dict = {}           # keeps the PhotoImages alive
        self.has_icons = False
        try:
            self.has_icons = paint.icon_font() is not None
        except Exception:
            self.has_icons = False
        self.style = ttk.Style(root)
        self._make()

    def px(self, n: float) -> int:
        return int(round(n * self.k))

    # ------------------------------------------------------------------
    # Pictures
    # ------------------------------------------------------------------
    def _photo(self, key, make):
        img = self._images.get(key)
        if img is None:
            data = make()
            if data is None:
                return None
            img = tk.PhotoImage(master=self.root, data=data, format="png")
            self._images[key] = img
        return img

    def icon(self, code: str, color: str = TEXT, size: int = 16):
        """PhotoImage of an icon, or None when Windows has no icon font."""
        if not self.has_icons or not code:
            return None
        s = self.px(size)
        try:
            return self._photo(("icon", code, color, s), lambda: paint.icon(code, s, color, s))
        except Exception:
            return None

    def icon_spec(self, code: str, color: str = TEXT, size: int = 16, disabled: str = DISABLED,
                  selected: str | None = None):
        """The `image` option of a ttk button: the icon, greyed when the
        button is off, in `selected` colour while it is on."""
        normal = self.icon(code, color, size)
        if normal is None:
            return ""
        spec = [normal]
        if selected:
            spec += [("selected", "!disabled"), self.icon(code, selected, size)]
        spec += ["disabled", self.icon(code, disabled, size)]
        return tuple(spec)

    def badge(self, size: int = 28):
        s = self.px(size)
        try:
            return self._photo(("badge", s), lambda: paint.badge(I.EDIT, s, s * 0.26, ACCENT, "#ffffff",
                                                                 int(s * 0.5)))
        except Exception:
            return None

    def _box(self, fill, border=None, radius=6, width=1.0):
        r = self.px(radius)
        size = 2 * r + 4
        # Painted small, then widened: see paint.rounded_box(grow=...).
        return self._photo(("box", fill, border, r, width),
                           lambda: paint.rounded_box(size, r, fill, border, self.k * width if border else 0,
                                                     grow=max(size, BOX_GROW)))

    def _bar(self, color, thickness=2.5):
        t = max(2, round(self.px(thickness)))
        return self._photo(("bar", color, t), lambda: paint.underline_bar(BOX_GROW, t + 4, color, t))

    # ------------------------------------------------------------------
    # Styles
    # ------------------------------------------------------------------
    def _element(self, name, normal, *states, border, padding=None, size=None):
        try:
            kw = {"border": border, "sticky": "nsew"}
            if size is not None:
                # The pictures are large (BOX_GROW) for speed; the element's
                # smallest size stays that of the small painted box.
                kw["width"], kw["height"] = size
            if padding is not None:
                kw["padding"] = padding
            self.style.element_create(name, "image", normal, *states, **kw)
            return True
        except tk.TclError:
            return False          # made already in this Tk, or images could not be made

    def _make(self):
        st = self.style
        px = self.px
        if "clam" in st.theme_names():
            st.theme_use("clam")
        base = (FONT, 9)
        st.configure(".", background=BG, foreground=TEXT, font=base, bordercolor=BORDER_STRONG,
                     lightcolor=BG, darkcolor=BG, troughcolor=CHROME, focuscolor=ACCENT,
                     selectbackground=ACCENT_SOFT, selectforeground=TEXT, insertcolor=TEXT,
                     fieldbackground=BG, arrowcolor=MUTED)
        st.map(".", foreground=[("disabled", DISABLED)])
        for name, bg in (("TFrame", BG), ("Chrome.TFrame", CHROME), ("Header.TFrame", BG),
                         ("Panel.TFrame", BG), ("Side.TFrame", CHROME), ("Card.TFrame", BG),
                         ("Canvas.TFrame", CANVAS)):
            st.configure(name, background=bg)
        st.configure("Card.TFrame", relief="solid", borderwidth=1, bordercolor=BORDER)

        # labels
        st.configure("TLabel", background=BG, foreground=TEXT)
        st.configure("Chrome.TLabel", background=CHROME, foreground=MUTED)
        st.configure("Hint.TLabel", foreground=HINT, font=(FONT, 9))
        st.configure("Muted.TLabel", foreground=MUTED)
        st.configure("Section.TLabel", foreground=TEXT, font=(FONT, 9, "bold"))
        st.configure("Group.TLabel", background=CHROME, foreground=HINT, font=(FONT, 8, "bold"),
                     padding=(px(10), px(12), px(4), px(4)))
        st.configure("Title.TLabel", font=(FONT, 11, "bold"), foreground=TEXT)
        st.configure("AppName.TLabel", font=(FONT, 11, "bold"), foreground=TEXT)
        st.configure("FileName.TLabel", font=(FONT, 9), foreground=MUTED)
        st.configure("Status.TLabel", background=CHROME, foreground=MUTED, padding=(px(12), px(4)))
        st.configure("Zoom.TLabel", background=CHROME, foreground=TEXT, anchor="center")
        st.configure("Big.TLabel", font=(FONT, 15, "bold"), foreground=TEXT)
        st.configure("ChipSaved.TLabel", background=OK_BG, foreground=OK_FG, font=(FONT, 8, "bold"),
                     padding=(px(8), px(1)))
        st.configure("ChipUnsaved.TLabel", background=WARN_BG, foreground=WARN_FG, font=(FONT, 8, "bold"),
                     padding=(px(8), px(1)))
        st.configure("ChipNone.TLabel", background=BG, foreground=BG, font=(FONT, 8), padding=(0, 0))

        # buttons
        pad = (px(10), px(4))
        ok = self._element("Rounded.border", self._box(BG, BORDER_STRONG),
                           ("disabled", self._box(DISABLED_BG, BORDER)),
                           ("pressed", self._box(PRESSED_BG, BORDER_STRONG)),
                           ("active", self._box(HOVER_BG, BORDER_STRONG)),
                           ("focus", self._box(BG, ACCENT, width=1.5)),
                           border=px(6) + 1, size=(2 * px(6) + 4,) * 2) if self._box(BG) else False
        self._element("Primary.border", self._box(ACCENT),
                      ("disabled", self._box(PRIMARY_DISABLED)),
                      ("pressed", self._box(ACCENT_PRESSED)),
                      ("active", self._box(ACCENT_HOVER)),
                      border=px(6) + 1, size=(2 * px(6) + 4,) * 2)
        self._element("Ghost.border", self._box(None),
                      ("disabled", self._box(None)),
                      ("pressed", self._box(PRESSED_BG)),
                      ("active", self._box(HOVER_BG)),
                      ("focus", self._box(None, ACCENT, width=1.5)),
                      border=px(6) + 1, size=(2 * px(6) + 4,) * 2)
        self._element("Toggle.border", self._box(None),
                      ("disabled", self._box(None)),
                      (("selected", "active"), self._box(ACCENT_SOFT_HOVER)),
                      ("selected", self._box(ACCENT_SOFT)),
                      ("pressed", self._box(PRESSED_BG)),
                      ("active", self._box(HOVER_BG)),
                      ("focus", self._box(None, ACCENT, width=1.5)),
                      border=px(6) + 1, size=(2 * px(6) + 4,) * 2)
        self._element("OutToggle.border", self._box(BG, BORDER_STRONG),
                      ("disabled", self._box(DISABLED_BG, BORDER)),
                      (("selected", "active"), self._box(ACCENT_SOFT_HOVER, ACCENT)),
                      ("selected", self._box(ACCENT_SOFT, ACCENT)),
                      ("pressed", self._box(PRESSED_BG, BORDER_STRONG)),
                      ("active", self._box(HOVER_BG, BORDER_STRONG)),
                      ("focus", self._box(BG, ACCENT, width=1.5)),
                      border=px(6) + 1, size=(2 * px(6) + 4,) * 2)
        self._element("Mode.bar", self._bar(BG),
                      ("selected", self._bar(ACCENT)),
                      ("active", self._bar(BORDER_STRONG)),
                      border=(1, 1, 1, max(2, round(px(2.5)))),
                      size=(6, max(2, round(px(2.5))) + 4))
        self.rounded = ok

        def layout(name, border):
            st.layout(name, [(border, {"sticky": "nswe", "children": [
                ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})]})])

        if ok:
            layout("TButton", "Rounded.border")
            layout("Primary.TButton", "Primary.border")
            layout("Tool.TButton", "Ghost.border")
            layout("Side.TButton", "Ghost.border")
            layout("Toggle.TCheckbutton", "OutToggle.border")
            layout("Side.TCheckbutton", "Toggle.border")
            layout("Tool.TCheckbutton", "OutToggle.border")
            layout("Toolbutton", "Toggle.border")
            layout("Mode.TRadiobutton", "Mode.bar")
            for n in ("B", "I", "U", "S"):
                layout(f"Fmt{n}.Toolbutton", "OutToggle.border")
            layout("Align.Toolbutton", "OutToggle.border")
        st.configure("TButton", padding=pad, anchor="center", foreground=TEXT, background=BG)
        st.map("TButton", foreground=[("disabled", DISABLED)], background=[("active", HOVER_BG)])
        st.configure("Primary.TButton", padding=(px(14), px(5)), foreground="#ffffff", background=ACCENT,
                     font=(FONT, 9, "bold"), anchor="center")
        st.map("Primary.TButton", foreground=[("disabled", "#ffffff")], background=[("active", ACCENT_HOVER)])
        st.configure("Tool.TButton", padding=(px(6), px(4)), anchor="center", background=BG)
        st.configure("Chrome.Tool.TButton", background=CHROME)
        st.configure("Side.TButton", padding=(px(10), px(5)), anchor="w", background=CHROME)
        st.configure("Side.TCheckbutton", padding=(px(10), px(5)), anchor="w", background=CHROME)
        st.map("Side.TCheckbutton", foreground=[("disabled", DISABLED), ("selected", ACCENT)])
        st.configure("Toggle.TCheckbutton", padding=pad, anchor="center", background=BG)
        st.map("Toggle.TCheckbutton", foreground=[("disabled", DISABLED), ("selected", ACCENT)])
        st.configure("Tool.TCheckbutton", padding=(px(6), px(6)), anchor="center", background=BG)
        st.map("Tool.TCheckbutton", foreground=[("disabled", DISABLED), ("selected", ACCENT)])
        st.configure("Toolbutton", padding=(px(8), px(4)), anchor="center", background=BG)
        st.map("Toolbutton", foreground=[("disabled", DISABLED), ("selected", ACCENT)])
        for n, opt in (("B", "bold"), ("I", "italic"), ("U", "underline"), ("S", "overstrike")):
            st.configure(f"Fmt{n}.Toolbutton", font=(FONT, 10, opt), anchor="center", padding=(px(4), px(3)),
                         background=BG)
            st.map(f"Fmt{n}.Toolbutton", foreground=[("disabled", DISABLED), ("selected", ACCENT)])
        st.configure("Align.Toolbutton", anchor="center", padding=(px(6), px(4)), background=BG)
        st.map("Align.Toolbutton", foreground=[("disabled", DISABLED), ("selected", ACCENT)])
        st.configure("Mode.TRadiobutton", padding=(px(12), px(7), px(12), px(8)), background=CHROME,
                     foreground=MUTED, font=(FONT, 9, "bold"), anchor="center")
        st.map("Mode.TRadiobutton", foreground=[("disabled", DISABLED), ("selected", ACCENT), ("active", TEXT)],
               background=[("active", CHROME)])

        # check boxes and radio buttons in forms
        for name in ("TCheckbutton", "TRadiobutton"):
            st.configure(name, background=BG, foreground=TEXT, indicatorbackground=BG,
                         indicatorforeground=ACCENT, upperbordercolor=BORDER_STRONG,
                         lowerbordercolor=BORDER_STRONG, padding=(px(2), px(2)))
            st.map(name, background=[("active", BG)],
                   indicatorbackground=[("disabled", CHROME), ("pressed", ACCENT_SOFT), ("selected", BG)],
                   indicatorforeground=[("disabled", DISABLED)],
                   upperbordercolor=[("selected", ACCENT), ("active", ACCENT)],
                   lowerbordercolor=[("selected", ACCENT), ("active", ACCENT)])

        # fields
        for name in ("TEntry", "TCombobox", "TSpinbox"):
            st.configure(name, fieldbackground=BG, foreground=TEXT, bordercolor=BORDER_STRONG,
                         lightcolor=BG, darkcolor=BG, padding=(px(6), px(4)), insertcolor=TEXT,
                         arrowsize=px(12), background=BG)
            st.map(name, bordercolor=[("focus", ACCENT), ("hover", FIELD_HOVER)],
                   lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)],
                   fieldbackground=[("disabled", CHROME), ("readonly", BG)],
                   foreground=[("disabled", DISABLED)],
                   background=[("active", HOVER_BG), ("pressed", PRESSED_BG)],
                   arrowcolor=[("disabled", DISABLED)])
        st.configure("Search.TEntry", fieldbackground=CHROME, bordercolor=BORDER, padding=(px(8), px(5)))
        st.map("Search.TEntry", fieldbackground=[("focus", BG)])
        self.root.option_add("*TCombobox*Listbox.background", BG)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_SOFT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", TEXT)
        self.root.option_add("*TCombobox*Listbox.font", base)
        self.root.option_add("*TCombobox*Listbox.borderWidth", 0)

        # lists
        st.configure("Treeview", background=BG, fieldbackground=BG, foreground=TEXT, rowheight=px(26),
                     bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER, borderwidth=1)
        st.map("Treeview", background=[("selected", ACCENT_SOFT)], foreground=[("selected", TEXT)])
        st.configure("Treeview.Heading", background=CHROME, foreground=MUTED, font=(FONT, 8, "bold"),
                     relief="flat", bordercolor=BORDER, lightcolor=CHROME, darkcolor=CHROME,
                     padding=(px(6), px(4)))
        st.map("Treeview.Heading", background=[("active", HOVER_BG)])
        st.configure("Thumbs.Treeview", rowheight=px(112))

        # scroll bars: thin and quiet
        thumb, act, prs = (("#4a4e5a", "#5a5f6c", "#6c7180") if DARK else ("#d4d7df", "#bfc3cd", "#a9aebb"))
        for name in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
            st.configure(name, background=thumb, troughcolor=CHROME, bordercolor=CHROME,
                         lightcolor=thumb, darkcolor=thumb, arrowcolor=MUTED, gripcount=0,
                         arrowsize=px(12))
            st.map(name, background=[("pressed", prs), ("active", act)],
                   lightcolor=[("pressed", prs), ("active", act)],
                   darkcolor=[("pressed", prs), ("active", act)])

        # the property panel's pages: no tab headers (the mode bar and the
        # left panel choose them)
        st.configure("Props.TNotebook", background=BG, borderwidth=0, tabmargins=0, padding=0)
        st.layout("Props.TNotebook.Tab", [])
        st.configure("TNotebook", background=BG, bordercolor=BORDER)
        st.configure("TNotebook.Tab", padding=(px(10), px(4)), background=CHROME, bordercolor=BORDER)
        st.map("TNotebook.Tab", background=[("selected", BG)], foreground=[("selected", ACCENT)])

        st.configure("TSeparator", background=BORDER)
        st.configure("TPanedwindow", background=BORDER)
        st.configure("Sash", sashthickness=max(1, px(1)), gripcount=0, background=BORDER,
                     lightcolor=BORDER, bordercolor=BORDER)
        st.configure("TLabelframe", background=BG, bordercolor=BORDER, relief="solid")
        st.configure("TLabelframe.Label", background=BG, foreground=TEXT, font=(FONT, 9, "bold"))
        st.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=CHROME, bordercolor=BORDER,
                     lightcolor=ACCENT, darkcolor=ACCENT)

        # plain Tk widgets (dialogs, text boxes, menus)
        r = self.root
        r.option_add("*Text.background", BG)
        r.option_add("*Text.foreground", TEXT)
        r.option_add("*Text.selectBackground", ACCENT_SOFT)
        r.option_add("*Text.selectForeground", TEXT)
        r.option_add("*Text.insertBackground", TEXT)
        r.option_add("*Text.highlightColor", ACCENT)
        r.option_add("*Text.highlightBackground", BORDER_STRONG)
        r.option_add("*Listbox.background", BG)
        r.option_add("*Listbox.foreground", TEXT)
        r.option_add("*Listbox.selectBackground", ACCENT_SOFT)
        r.option_add("*Listbox.selectForeground", TEXT)
        r.option_add("*Listbox.highlightColor", ACCENT)
        r.option_add("*Listbox.highlightBackground", BORDER_STRONG)
        r.option_add("*Menu.background", BG)
        r.option_add("*Menu.activeBackground", ACCENT_SOFT)
        r.option_add("*Menu.activeForeground", TEXT)
        r.option_add("*Toplevel.background", BG)
        try:
            r.configure(background=BG)
        except tk.TclError:
            pass


class Tooltip:
    """A small label under a widget while the mouse rests on it."""

    def __init__(self, widget: tk.Misc, text: str, delay: int = 500):
        self.widget, self.text, self.delay = widget, text, delay
        self._job = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self._job = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self._job:
            try:
                self.widget.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def _show(self):
        self._job = None
        w = self.widget
        if self._tip or not w.winfo_viewable():
            return
        self._tip = tip = tk.Toplevel(w)
        tip.wm_overrideredirect(True)
        try:
            tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        frame = tk.Frame(tip, background=TEXT, padx=1, pady=1)
        frame.pack()
        tk.Label(frame, text=self.text, background=TEXT, foreground="#ffffff", font=(FONT, 9),
                 padx=8, pady=3, justify="left").pack()
        tip.update_idletasks()
        x = w.winfo_rootx() + (w.winfo_width() - tip.winfo_reqwidth()) // 2
        y = w.winfo_rooty() + w.winfo_height() + 4
        sw = w.winfo_screenwidth()
        x = max(4, min(x, sw - tip.winfo_reqwidth() - 4))
        tip.geometry(f"+{x}+{y}")

    def _hide(self, _event=None):
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None


def tip(widget, text):
    Tooltip(widget, text)
    return widget


def set_enabled(widget, on: bool) -> None:
    """Enable or disable a ttk widget, only when that changes anything.
    (Setting the same state again still makes Tk redraw and re-measure the
    widget, which cost about 10 ms per button and over a second per page turn.)"""
    if widget.instate(["disabled"]) == bool(on):
        widget.state(["!disabled"] if on else ["disabled"])
