"""The side panel's tabs next to Find & Replace, like the tool panes of a
PDF editor: Format (font, size, color, bold / italic / underline /
strike-through, alignment of the text being edited), Pages (turn, move,
insert, delete, extract, combine), Comment (highlight, underline,
strike-through, sticky notes, drawing) and Fill & Sign (form fields,
signature, date, ticks). A mixin for the App window in app.py.

All page points here are UNROTATED page coordinates, like the engine's.
"""
from __future__ import annotations

import datetime
import json
import os
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import colorchooser, filedialog, messagebox, ttk

import pymupdf

from . import tools, ui
from .engine import EditError, TextFormat, _unrotated, family_key, has_family

APP_NAME = "PDF Text Editor"
HOVER = ui.ACCENT
SELECTED = "#d93025"

# tool: (mouse cursor over the page, what the status bar says)
TOOLS = {
    "edit": ("", ""),
    "add": ("crosshair", "Add text: click where the new text should go. It takes the look of the "
                         "text nearest to it. Click existing text to change it; Esc stops adding."),
    "highlight": ("xterm", "Highlight: drag over the text to highlight it (a click marks one word). "
                           "Esc stops."),
    "underline": ("xterm", "Underline: drag over the text to underline it (a click marks one word). "
                           "Esc stops."),
    "strike": ("xterm", "Strike-through: drag over the text to cross it out (a click marks one word). "
                        "Esc stops."),
    "note": ("crosshair", "Sticky note: click where the note should go."),
    "ink": ("pencil", "Draw: drag to draw by hand. Strokes drawn one after another make one drawing. "
                      "Esc stops."),
    "sign": ("crosshair", "Place signature: click where it should go (it is shown under the mouse), "
                          "or drag a box for it. Esc stops."),
    "date": ("crosshair", "Place date: click where the date should go."),
    "tick": ("crosshair", "Tick: click where a tick should go. Esc stops."),
    "cross": ("crosshair", "Cross: click where a cross should go. Esc stops."),
    "dot": ("crosshair", "Dot: click where a dot should go. Esc stops."),
    "rect": ("crosshair", "Rectangle: drag on the page to draw it. Esc stops."),
    "ellipse": ("crosshair", "Ellipse: drag on the page to draw it. Esc stops."),
    "line": ("crosshair", "Line: drag from one end to the other. Esc stops."),
    "arrow": ("crosshair", "Arrow: drag from its tail to its point. Esc stops."),
    "image": ("crosshair", "Add image: drag a box for the picture, or click where it should go."),
    "redact": ("crosshair", "Redact: drag over what to black out. The text and pictures under the box "
                            "are taken out of the file for good when you save."),
    "crop": ("crosshair", "Crop: drag a box around the part of the page to keep."),
    "block": ("crosshair", "Text block: click where the first line should start."),
}
ONE_SHOT = ("note", "sign", "date", "image", "redact", "crop", "block")   # back to editing after one use
MARKUP_SHAPES = ("rect", "ellipse", "line", "arrow")
BOX_TOOLS = ("rect", "ellipse", "line", "arrow", "image", "redact", "crop")   # drag a box or a line
SHAPE_COLOR = (0.85, 0.1, 0.1)
MARKUP = ("highlight", "underline", "strike")
MARKUP_TYPES = ("Highlight", "Underline", "StrikeOut", "Squiggly")
COMMENT_COLORS = ["#ffeb3b", "#8be38b", "#7fd6f5", "#f7a1c4", "#e53935", "#1e5bd8", "#000000"]
INK_DONE_MS = 900                            # a pause this long ends a drawing
DOUBLE_CLICK = 0.5                           # seconds: a second click this soon is part of a double click


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, round(c * 255))) for c in rgb)


def _rgb(hexcolor: str) -> tuple:
    h = hexcolor.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def data_dir() -> str:
    """Where the saved signature is kept: %APPDATA%\\PDF Text Editor (the
    PDF_TEXT_EDITOR_DATA environment variable, when set, for tests)."""
    return os.environ.get("PDF_TEXT_EDITOR_DATA") or os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME)


def load_signature() -> tuple:
    """(signature or None, pen color name)."""
    d = data_dir()
    try:
        with open(os.path.join(d, "signature.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, ValueError):
        return None, "blue"
    pen = meta.get("pen") if meta.get("pen") in ("blue", "black") else "blue"
    try:
        if meta.get("kind") == "strokes":
            strokes = [[(float(x), float(y)) for x, y in s] for s in meta["strokes"] if s]
            aspect = float(meta["aspect"])
            if strokes and aspect > 0:
                return {"kind": "strokes", "strokes": strokes, "aspect": aspect}, pen
        elif meta.get("kind") == "image":
            with open(os.path.join(d, "signature.png"), "rb") as fh:
                png = fh.read()
            pymupdf.Pixmap(png)   # readable
            return {"kind": "image", "png": png}, pen
    except Exception:
        pass
    return None, pen


def save_signature(sig, pen: str):
    d = data_dir()
    os.makedirs(d, exist_ok=True)
    meta = {"pen": pen}
    png_path = os.path.join(d, "signature.png")
    if sig and sig["kind"] == "strokes":
        meta.update(kind="strokes", aspect=round(sig["aspect"], 4),
                    strokes=[[(round(x, 4), round(y, 4)) for x, y in s] for s in sig["strokes"]])
    elif sig and sig["kind"] == "image":
        meta["kind"] = "image"
        with open(png_path, "wb") as fh:
            fh.write(sig["png"])
    if not (sig and sig["kind"] == "image") and os.path.exists(png_path):
        os.remove(png_path)
    tmp = os.path.join(d, "signature.json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(meta, fh)
    os.replace(tmp, os.path.join(d, "signature.json"))


def normalize_strokes(strokes: list) -> tuple:
    """Strokes drawn in pixels -> (strokes from 0..1 across and down, the
    width / height of the box around them)."""
    pts = [p for s in strokes for p in s]
    if not pts:
        return [], 1.0
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
    y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
    w = max(x1 - x0, 1.0)
    h = max(y1 - y0, 1.0, w / 8)          # a flat scribble keeps some height
    y0 -= (h - (y1 - y0)) / 2
    out = [[((x - x0) / w, (y - y0) / h) for x, y in s] for s in strokes if s]
    return out, w / h


def date_formats(today: datetime.date | None = None) -> list:
    d = today or datetime.date.today()
    month = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
             "October", "November", "December")[d.month - 1]
    return [f"{d.day:02d}/{d.month:02d}/{d.year}", f"{d.month:02d}/{d.day:02d}/{d.year}", d.isoformat(),
            f"{d.day} {month} {d.year}", f"{month} {d.day}, {d.year}", f"{d.day:02d}.{d.month:02d}.{d.year}"]


class _At:
    """Where the mouse is, in canvas window pixels (like a Tk event)."""
    def __init__(self, x, y):
        self.x, self.y = x, y


class ToolPanels:
    """Format, Pages, Comment and Fill & Sign: their tabs and page tools."""

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------
    def _init_tools(self):
        self.tool = "edit"
        self._tool_vars = {"add": self.add_var, "edit": tk.BooleanVar(value=True)}
        for name in TOOLS:
            if name not in ("edit", "add"):
                self._tool_vars[name] = tk.BooleanVar(value=False)
        self._drag = None              # a drag in progress: {"kind", "a", "b"}
        self._ink: list = []           # strokes drawn and not yet put on the page
        self._ink_pno = None
        self._ink_job = None
        self._thumbs: dict = {}        # page index -> (version, PhotoImage)
        self._thumb_job = None
        self._fmt_base: TextFormat | None = None
        self._fmt_loading = False
        self._fmt_color = None
        self._families = None
        self._family_names: dict = {}
        self.comment_color = None      # None: each kind's own color
        self.sig, pen = load_signature()
        self.sig_pen = tk.StringVar(value=pen)
        self.show_fields = tk.BooleanVar(value=True)
        self._page_fields: list = []
        self._page_annots: list = []
        self._field_hover = False
        self._sig_photo = None
        self._sig_canvas = None        # the drawing box while the signature window is open
        self._ghost = None             # the signature shown under the mouse: (look, screen x, y)
        self._ghost_photo = None
        self._placed_at = 0.0          # when a signature, date or note was last placed
        self._tool_on_at = ("", 0.0)   # which tool button was last turned on, and when
        self._image_path = None        # the picture the image tool places

    def _reset_tools(self):
        """A new file was opened."""
        self._cancel_drag()
        if self._ink_job:
            self.root.after_cancel(self._ink_job)
        self._ink, self._ink_pno, self._ink_job = [], None, None
        self._thumbs.clear()
        self.thumb_tree.delete(*self.thumb_tree.get_children())
        self.tool = "edit"
        for v in self._tool_vars.values():
            v.set(False)
        self._tool_vars["edit"].set(True)

    # ------------------------------------------------------------------
    # The tabs
    # ------------------------------------------------------------------
    def _build_tabs(self, parent):
        nb = ttk.Notebook(parent)
        self.tabs = nb
        self.tab_find = self._build_panel(nb)
        self.tab_format = self._build_format_tab(nb)
        self.tab_pages = self._build_pages_tab(nb)
        self.tab_comment = self._build_comment_tab(nb)
        self.tab_sign = self._build_sign_tab(nb)
        for tab, text in ((self.tab_find, "Find"), (self.tab_format, "Format"), (self.tab_pages, "Pages"),
                          (self.tab_comment, "Comment"), (self.tab_sign, "Fill & Sign")):
            nb.add(tab, text=text)
        nb.bind("<<NotebookTabChanged>>", lambda e: self._thumb_schedule())
        self._fmt_unload()
        return nb

    def _tab_shown(self, tab) -> bool:
        return self.panel_visible and self.tabs.select() == str(tab)

    def show_tab(self, tab):
        if not self.panel_visible:
            self.toggle_panel()
        self.tabs.select(tab)

    def show_find_tab(self):
        """The toolbar's Find & Replace: show the Find tab, or hide the
        panel when it is showing already."""
        if self._tab_shown(self.tab_find):
            self.toggle_panel()
        else:
            self.show_tab(self.tab_find)

    def _select_tab_of(self, widget):
        tabs = set(self.tabs.tabs())
        w = widget
        while w is not None:
            if str(w) in tabs:
                self.tabs.select(w)
                return
            w = w.master

    def _section(self, parent, text, row, top=12):
        ttk.Label(parent, text=text, style="Section.TLabel").grid(row=row, column=0, columnspan=4, sticky="w",
                                                                    pady=(self.px(top), self.px(3)))

    def _hint(self, parent, text, row):
        ttk.Label(parent, style="Hint.TLabel", wraplength=self.px(290), justify="left",
                  text=text).grid(row=row, column=0, columnspan=4, sticky="ew", pady=(self.px(10), 0))

    def _toolbutton(self, parent, text, name, **kw):
        var = self._tool_vars[name]

        def pressed():
            if var.get():
                self._tool_on_at = (name, time.monotonic())
                self.set_tool(name)
            elif self._tool_on_at[0] == name and time.monotonic() - self._tool_on_at[1] < DOUBLE_CLICK:
                var.set(True)        # the second click of a double click: the tool stays on
            else:
                self.set_tool("edit")

        kw.setdefault("style", "Toggle.TCheckbutton")
        return ttk.Checkbutton(parent, text=text, variable=var, command=pressed, **kw)

    # ------------------------------------------------------------------
    # Format
    # ------------------------------------------------------------------
    def _build_format_tab(self, nb):
        f = ttk.Frame(nb, style="Panel.TFrame", padding=(self.px(14), self.px(6), self.px(14), self.px(10)))
        px = self.px
        self.fmt_family = tk.StringVar()
        self.fmt_size = tk.StringVar()
        self.fmt_bold, self.fmt_italic = tk.BooleanVar(), tk.BooleanVar()
        self.fmt_underline, self.fmt_strike = tk.BooleanVar(), tk.BooleanVar()
        self.fmt_align = tk.StringVar()
        self.fmt_spacing = tk.StringVar()
        self.fmt_opacity = tk.StringVar()

        ttk.Label(f, text="Font", style="Section.TLabel").grid(row=0, column=0, columnspan=4, sticky="w")
        self.fmt_family_box = ttk.Combobox(f, textvariable=self.fmt_family, width=30,
                                           postcommand=self._fill_families)
        self.fmt_family_box.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(2, px(8)))
        self.fmt_family_box.bind("<<ComboboxSelected>>", lambda e: self._fmt_refocus())
        self.fmt_family_box.bind("<Return>", lambda e: self._fmt_refocus())

        row = ttk.Frame(f)
        row.grid(row=2, column=0, columnspan=4, sticky="ew")
        ttk.Label(row, text="Size").pack(side="left")
        self.fmt_size_box = ttk.Spinbox(row, from_=4, to=144, increment=0.5, width=6, textvariable=self.fmt_size,
                                        command=self._fmt_refocus_later)
        self.fmt_size_box.pack(side="left", padx=(px(6), px(2)))
        self.fmt_size_box.bind("<Return>", lambda e: self._fmt_refocus())
        ttk.Label(row, text="pt").pack(side="left")
        ttk.Label(row, text="Color").pack(side="left", padx=(px(18), px(6)))
        self.fmt_color_btn = tk.Button(row, width=4, relief="flat", bd=0, command=self._fmt_pick_color,
                                       cursor="hand2", highlightthickness=1, highlightbackground=ui.BORDER_STRONG)
        ui.tip(self.fmt_color_btn, "Text color")
        self.fmt_color_btn.pack(side="left")

        styles = ttk.Frame(f)
        styles.grid(row=3, column=0, columnspan=4, sticky="w", pady=(px(10), 0))
        self.fmt_style_btns = []
        for text, var, tip in (("B", self.fmt_bold, "Bold"), ("I", self.fmt_italic, "Italic"),
                               ("U", self.fmt_underline, "Underline"), ("S", self.fmt_strike, "Strike-through")):
            b = ttk.Checkbutton(styles, text=text, style=f"Fmt{text}.Toolbutton", variable=var, width=3,
                                command=self._fmt_refocus)
            ui.tip(b, tip + {"B": " (Ctrl+B)", "I": " (Ctrl+I)", "U": " (Ctrl+U)"}.get(text, ""))
            b.pack(side="left", padx=(0, px(3)))
            self.fmt_style_btns.append(b)
        ttk.Separator(styles, orient="vertical").pack(side="left", fill="y", padx=px(8))
        self.fmt_align_btns = []
        th = self.theme
        for text, value, code in (("Left", "left", ui.I.ALIGN_L), ("Center", "center", ui.I.ALIGN_C),
                                  ("Right", "right", ui.I.ALIGN_R)):
            img = th.icon_spec(code, ui.TEXT, 16, selected=ui.ACCENT)
            b = ttk.Radiobutton(styles, text=text, style="Align.Toolbutton", variable=self.fmt_align, value=value,
                                command=self._fmt_refocus, image=img, compound="image" if img else "text")
            ui.tip(b, f"Align {text.lower()}")
            b.pack(side="left", padx=(0, px(3)))
            self.fmt_align_btns.append(b)

        row2 = ttk.Frame(f)
        row2.grid(row=4, column=0, columnspan=4, sticky="w", pady=(px(10), 0))
        ttk.Label(row2, text="Letter spacing").pack(side="left")
        self.fmt_spacing_box = ttk.Spinbox(row2, from_=-2, to=20, increment=0.5, width=5,
                                           textvariable=self.fmt_spacing, command=self._fmt_refocus_later)
        self.fmt_spacing_box.pack(side="left", padx=(px(6), px(2)))
        self.fmt_spacing_box.bind("<Return>", lambda e: self._fmt_refocus())
        ui.tip(self.fmt_spacing_box, "Space added after each letter, in points (0 = as it is)")
        ttk.Label(row2, text="pt").pack(side="left")
        ttk.Label(row2, text="Opacity").pack(side="left", padx=(px(14), px(6)))
        self.fmt_opacity_box = ttk.Spinbox(row2, from_=5, to=100, increment=5, width=5,
                                           textvariable=self.fmt_opacity, command=self._fmt_refocus_later)
        self.fmt_opacity_box.pack(side="left", padx=(0, px(2)))
        self.fmt_opacity_box.bind("<Return>", lambda e: self._fmt_refocus())
        ui.tip(self.fmt_opacity_box, "100 % is solid; less lets what is behind show through")
        ttk.Label(row2, text="%").pack(side="left")

        buttons = ttk.Frame(f)
        buttons.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(px(14), 0))
        self.b_fmt_apply = ttk.Button(buttons, text="Apply", command=self.commit_edit, style="Primary.TButton")
        self.b_fmt_reset = ttk.Button(buttons, text="Reset", command=self._fmt_reset)
        self.b_fmt_apply.pack(side="left")
        self.b_fmt_reset.pack(side="left", padx=(px(6), 0))
        self.fmt_info = ttk.Label(f, text="", style="Hint.TLabel", wraplength=px(290), justify="left")
        self.fmt_info.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(px(10), 0))
        self._hint(f, "Click a line of text on the page (or add new text), then change how it looks here. "
                      "The box you type in shows the change; Enter or Apply puts it on the page. "
                      "Fonts that are not installed are replaced by the closest installed one.", 7)
        f.columnconfigure(0, weight=1)
        for var in (self.fmt_family, self.fmt_size, self.fmt_bold, self.fmt_italic, self.fmt_underline,
                    self.fmt_strike, self.fmt_align, self.fmt_spacing, self.fmt_opacity):
            var.trace_add("write", lambda *_: self._fmt_changed())
        return f

    def _fill_families(self):
        self.fmt_family_box.configure(values=self._font_families())

    def _font_families(self) -> list:
        """Installed font families the engine can write with, by name."""
        if self._families is None:
            names: dict = {}
            for fam in tkfont.families(self.root):
                if fam.startswith("@"):
                    continue
                try:
                    key = family_key(fam)
                    if key and key not in names and has_family(fam):
                        names[key] = fam
                except Exception:
                    continue
            self._family_names = names
            self._families = sorted(names.values(), key=str.lower)
        return self._families

    def _display_family(self, name: str) -> str:
        self._font_families()
        try:
            return self._family_names.get(family_key(name), name)
        except Exception:
            return name

    def _fmt_widgets(self):
        return [self.fmt_family_box, self.fmt_size_box, *self.fmt_style_btns, *self.fmt_align_btns,
                self.fmt_spacing_box, self.fmt_opacity_box, self.b_fmt_apply, self.b_fmt_reset]

    def _fmt_enable(self, on: bool):
        for w in self._fmt_widgets():
            w.state(["!disabled"] if on else ["disabled"])
        self.fmt_color_btn.configure(state="normal" if on else "disabled")

    def _fmt_set_swatch(self):
        c = "#%06x" % self._fmt_color if self._fmt_color is not None else ui.CHROME
        self.fmt_color_btn.configure(bg=c, activebackground=c)

    def _fmt_load(self, fmt: TextFormat):
        """Show the formatting of the text that is being edited."""
        self._fmt_base = fmt
        self._fmt_loading = True
        try:
            self.fmt_family.set(self._display_family(fmt.family or ""))
            self.fmt_size.set(f"{fmt.size:g}" if fmt.size else "")
            self._fmt_color = int(fmt.color or 0)
            for name in ("bold", "italic", "underline", "strike"):
                getattr(self, "fmt_" + name).set(bool(getattr(fmt, name)))
            self.fmt_align.set(fmt.align or "left")
            self.fmt_spacing.set(f"{fmt.spacing or 0:g}")
            self.fmt_opacity.set(f"{round(100 * (1.0 if fmt.opacity is None else fmt.opacity)):d}")
        finally:
            self._fmt_loading = False
        self._fmt_set_swatch()
        self._fmt_enable(True)
        self.fmt_info.configure(text="")
        if self.panel_visible and self.tabs.select() == str(self.tab_find) and self._last_search is None:
            self.tabs.select(self.tab_format)

    def _fmt_unload(self):
        self._fmt_base = None
        self._fmt_loading = True
        try:
            self.fmt_family.set("")
            self.fmt_size.set("")
            for name in ("bold", "italic", "underline", "strike"):
                getattr(self, "fmt_" + name).set(False)
            self.fmt_align.set("")
            self.fmt_spacing.set("")
            self.fmt_opacity.set("")
        finally:
            self._fmt_loading = False
        self._fmt_color = None
        self._fmt_set_swatch()
        self._fmt_enable(False)
        self.fmt_info.configure(text="")

    def _fmt_reset(self):
        if self._fmt_base is not None and self.editor:
            self._fmt_load(self._fmt_base)
            self._fmt_preview()
            self._fmt_refocus()

    def _fmt_pick_color(self):
        if self._fmt_base is None:
            return
        start = "#%06x" % (self._fmt_color or 0)
        _rgb_value, chosen = colorchooser.askcolor(color=start, parent=self.root, title="Text color")
        if chosen:
            self._fmt_color = int(chosen.lstrip("#"), 16)
            self._fmt_set_swatch()
            self._fmt_changed()
        self._fmt_refocus()

    def _fmt_refocus(self):
        """Back to the box being typed in, so Enter applies."""
        self._fmt_preview()
        ed = self.editor
        if ed:
            ed.box.focus_set()
        return "break"

    def _fmt_refocus_later(self):
        self.root.after_idle(self._fmt_refocus)

    def _fmt_size_value(self):
        try:
            size = float(self.fmt_size.get().replace(",", "."))
        except ValueError:
            return None
        return size if 1 <= size <= 1000 else None

    def _pending_format(self) -> TextFormat | None:
        """What the Format tab changes, compared to the text as it was."""
        base = self._fmt_base
        if base is None or not self.editor:
            return None
        f = TextFormat()
        fam = self.fmt_family.get().strip()
        try:
            if fam and family_key(fam) != family_key(base.family or ""):
                f.family = fam
        except Exception:
            pass
        size = self._fmt_size_value()
        if size is not None and abs(size - (base.size or 0)) > 0.05:
            f.size = size
        if self._fmt_color is not None and self._fmt_color != int(base.color or 0):
            f.color = self._fmt_color
        for name in ("bold", "italic", "underline", "strike"):
            v = bool(getattr(self, "fmt_" + name).get())
            if v != bool(getattr(base, name)):
                setattr(f, name, v)
        align = self.fmt_align.get()
        if align and align != (base.align or "left"):
            f.align = align
        sp = self._fmt_number(self.fmt_spacing, -5, 50)
        if sp is not None and abs(sp - (base.spacing or 0)) > 0.01:
            f.spacing = sp
        op = self._fmt_number(self.fmt_opacity, 1, 100)
        if op is not None and abs(op / 100 - (1.0 if base.opacity is None else base.opacity)) > 0.005:
            f.opacity = round(op / 100, 3)
        return None if f.empty() else f

    @staticmethod
    def _fmt_number(var, lo, hi):
        try:
            v = float(var.get().replace(",", ".").replace("%", "").strip())
        except ValueError:
            return None
        return max(lo, min(hi, v))

    def _fmt_changed(self):
        if self._fmt_loading or self._fmt_base is None:
            return
        self._fmt_preview()

    def _fmt_preview(self):
        """Show the chosen look in the box being typed in."""
        ed = self.editor
        if not ed or self._fmt_base is None:
            return
        fmt = self._pending_format()
        fam = self.fmt_family.get().strip()
        if fam and not has_family(fam):
            self.fmt_info.configure(text=f"“{fam}” is not installed: the closest installed font will be used.")
        else:
            self.fmt_info.configure(text="Not applied yet: press Enter or Apply." if fmt else "")
        font = getattr(ed, "font", None)
        if ed.native or font is None:
            return
        size_pt = self._fmt_size_value() or self._fmt_base.size or 11
        size = max(self.px(12), min(self.px(48), round(size_pt * self.scale)))
        opts = dict(size=-size, weight="bold" if self.fmt_bold.get() else "normal",
                    slant="italic" if self.fmt_italic.get() else "roman",
                    underline=bool(self.fmt_underline.get()), overstrike=bool(self.fmt_strike.get()))
        if fam and has_family(fam):
            opts["family"] = self._display_family(fam)
        try:
            font.configure(**opts)
            ed.box.configure(fg="#%06x" % (self._fmt_color or 0), justify=self.fmt_align.get() or "left")
            c = self.canvas
            h = font.metrics("linespace") + 2 * self.px(4)
            w = max(int(float(c.itemcget(ed.item, "width"))), self._editor_width(font, ed.box.get(), 0))
            c.itemconfigure(ed.item, width=w, height=h)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------------
    def _build_pages_tab(self, nb):
        f = ttk.Frame(nb, style="Panel.TFrame", padding=(self.px(14), self.px(6), self.px(14), self.px(10)))
        px = self.px
        side = self._side_frames["pages"]
        spec = [("Rotate left", lambda: self.pages_rotate(-90)), ("Rotate right", lambda: self.pages_rotate(90)),
                ("Move up", self.pages_move_up), ("Move down", self.pages_move_down),
                ("Insert blank page", self.pages_insert_blank), ("Delete", self.pages_delete),
                ("Insert from file…", self.pages_insert_file), ("Extract…", self.pages_extract)]
        self.page_btns = []
        for text, cmd in spec:
            self.page_btns.append(ttk.Button(side, text=text, command=cmd, style="Side.TButton"))
        ttk.Label(f, text="Click a page to go to it. The tools on the left act on the selected pages.",
                  style="Hint.TLabel", wraplength=px(290), justify="left").grid(row=0, column=0, sticky="ew")

        box = ttk.Frame(f)
        box.grid(row=1, column=0, sticky="nsew", pady=(px(6), 0))
        self.thumb_tree = t = ttk.Treeview(box, show="tree", selectmode="extended", style="Thumbs.Treeview")
        t.column("#0", width=px(200))
        sb = ttk.Scrollbar(box, orient="vertical", command=t.yview)

        def scrolled(*args):
            sb.set(*args)
            self._thumb_schedule()

        t.configure(yscrollcommand=scrolled)
        t.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        t.bind("<<TreeviewSelect>>", self._on_thumb_select)
        t.bind("<Configure>", lambda e: self._thumb_schedule())
        t.bind("<Delete>", lambda e: self.pages_delete())
        self._hint(f, "Ctrl or Shift selects several pages. "
                      "“Insert from file” adds the pages of another PDF, or a picture, after the selection.", 2)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        return f

    def _sel_pages(self) -> list:
        sel = sorted(int(i) for i in self.thumb_tree.selection()) if self.engine else []
        sel = [p for p in sel if 0 <= p < (self.engine.page_count if self.engine else 0)]
        return sel or ([self.pno] if self.engine else [])

    def _thumb_select(self, pages):
        t = self.thumb_tree
        ids = [str(p) for p in pages if t.exists(str(p))]
        if ids:
            t.selection_set(ids)
            t.see(ids[0])

    def _on_thumb_select(self, _event=None):
        sel = self.thumb_tree.selection()
        if self.engine and len(sel) == 1 and int(sel[0]) != self.pno:
            self.show_page(int(sel[0]))

    def _sync_thumbs(self):
        t = self.thumb_tree
        n = self.engine.page_count if self.engine else 0
        items = t.get_children()
        if len(items) != n:
            t.delete(*items)
            for i in range(n):
                t.insert("", "end", iid=str(i), text=f"   Page {i + 1}")
            self._thumbs = {}
        if self.engine and str(self.pno) not in t.selection():
            t.selection_set(str(self.pno))
            t.see(str(self.pno))
        self._thumb_schedule()

    def _thumb_schedule(self):
        if self._thumb_job is None and self.engine and self._tab_shown(self.tab_pages):
            self._thumb_job = self.root.after(30, self._thumb_tick)

    def _visible_thumbs(self) -> range:
        t = self.thumb_tree
        n = len(t.get_children())
        if not n or not t.winfo_ismapped():
            return range(0)
        top = t.identify_row(2)
        bottom = t.identify_row(max(2, t.winfo_height() - 3))
        i0 = int(top) if top else 0
        i1 = int(bottom) if bottom else n - 1
        return range(max(0, i0 - 1), min(n, i1 + 2))

    def _thumb_tick(self):
        """Draw one out-of-date thumbnail in view, then come back for the next."""
        self._thumb_job = None
        if not self.engine or not self._tab_shown(self.tab_pages):
            return
        for pno in self._visible_thumbs():
            have = self._thumbs.get(pno)
            if have and have[0] == self.version:
                continue
            try:
                page = self.engine.doc[pno]
                k = self.px(96) / max(page.rect.width, page.rect.height, 1)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(k, k), alpha=False)
                w, h = pix.width, pix.height
                for edge in ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h)):
                    pix.set_rect(pymupdf.IRect(edge), (150, 150, 150))   # a frame, so white pages show
                photo = tk.PhotoImage(data=pix.tobytes("ppm"))
            except Exception:
                photo = None
            self._thumbs[pno] = (self.version, photo)
            if photo is not None and self.thumb_tree.exists(str(pno)):
                self.thumb_tree.item(str(pno), image=photo)
            self._thumb_job = self.root.after(1, self._thumb_tick)
            return

    def _page_op(self, action, describe, select=None):
        """Change pages, then show and select the pages concerned."""
        if not self.engine:
            return None
        self.commit_edit()
        report = self.apply_change(action, describe)
        if not report or not report.get("replaced"):
            return report
        self._ocr_offered = set()
        pages = select(report) if select else report.get("pages") or [self.pno]
        pages = [p for p in pages if 0 <= p < self.engine.page_count] or [self.pno]
        if pages[0] != self.pno and not (self.pno in pages and len(pages) > 1):
            self.show_page(pages[0])
        self._thumb_select(pages)
        return report

    @staticmethod
    def _plural(n: int, word: str = "page") -> str:
        return f"{n} {word}{'s' if n != 1 else ''}"

    def pages_rotate(self, angle: int):
        sel = self._sel_pages()
        self._page_op(lambda: tools.rotate_pages(self.engine, sel, angle),
                      lambda r: f"Turned {self._plural(len(sel))} {'right' if angle > 0 else 'left'}.")

    def pages_move_up(self):
        sel = self._sel_pages()
        if sel and sel[0] == 0:
            self.set_status("The first page cannot move up.")
            return
        self._page_op(lambda: tools.move_up(self.engine, sel),
                      lambda r: f"Moved {self._plural(len(sel))} up.")

    def pages_move_down(self):
        sel = self._sel_pages()
        if sel and self.engine and sel[-1] == self.engine.page_count - 1:
            self.set_status("The last page cannot move down.")
            return
        self._page_op(lambda: tools.move_down(self.engine, sel),
                      lambda r: f"Moved {self._plural(len(sel))} down.")

    def pages_insert_blank(self):
        sel = self._sel_pages()
        if not sel:
            return
        at = sel[-1] + 1
        self._page_op(lambda: tools.insert_blank(self.engine, at, sel[-1]),
                      lambda r: f"Inserted a blank page after page {at}.")

    def pages_delete(self, confirm: bool = True):
        sel = self._sel_pages()
        if not sel or not self.engine:
            return
        if len(sel) >= self.engine.page_count:
            messagebox.showinfo(APP_NAME, "A PDF needs at least one page: you cannot delete them all.",
                                parent=self.root)
            return
        what = f"page {sel[0] + 1}" if len(sel) == 1 else self._plural(len(sel))
        if confirm and not messagebox.askyesno(APP_NAME, f"Delete {what}?\n\nYou can undo this with Ctrl+Z.",
                                               parent=self.root):
            return
        self._page_op(lambda: tools.delete_pages(self.engine, sel), lambda r: f"Deleted {what}.",
                      select=lambda r: [min(sel[0], self.engine.page_count - 1)])

    def pages_insert_file(self, paths=None):
        """Add the pages of other PDFs (or pictures) after the selected pages."""
        if not self.engine:
            return
        if paths is None:
            start = os.path.dirname(self.save_path or self.path or "") or os.path.expanduser("~")
            paths = filedialog.askopenfilenames(
                parent=self.root, title="Insert pages from", initialdir=start,
                filetypes=[("PDF files and pictures", "*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.bmp *.gif"),
                           ("PDF files", "*.pdf"), ("All files", "*.*")])
        paths = list(paths or [])
        if not paths:
            return
        items = []
        for path in paths:
            password = None
            while True:
                try:
                    tools.open_other(path, password).close()
                    break
                except tools.NeedsPassword:
                    from tkinter import simpledialog
                    password = simpledialog.askstring(
                        APP_NAME, f"“{os.path.basename(path)}” is protected by a password.\nEnter it to "
                                  "insert its pages:", show="•", parent=self.root)
                    if password is None:
                        return
                except EditError as e:
                    messagebox.showerror(APP_NAME, str(e), parent=self.root)
                    return
            items.append((path, password))
        sel = self._sel_pages()
        start = sel[-1] + 1 if sel else self.engine.page_count

        def action():
            at = start
            for path, password in items:
                at += tools.insert_file(self.engine, path, at, password)["replaced"]
            return {"replaced": at - start, "fonts": {}, "warnings": [], "pages": list(range(start, at))}

        names = ", ".join(os.path.basename(p) for p, _ in items)
        self._page_op(action, lambda r: f"Inserted {self._plural(r['replaced'])} from {names} "
                                        f"after page {start}." if start else
                                        f"Inserted {self._plural(r['replaced'])} from {names} at the start.")

    def pages_extract(self, path=None):
        """Save the selected pages as a new PDF; this one stays as it is."""
        if not self.engine:
            return
        self.commit_edit()
        sel = self._sel_pages()
        current = self.save_path or self.path or "document.pdf"
        base = os.path.splitext(os.path.basename(current))[0]
        span = f"page {sel[0] + 1}" if len(sel) == 1 else f"pages {sel[0] + 1}-{sel[-1] + 1}"
        if path is None:
            path = filedialog.asksaveasfilename(parent=self.root, title="Save the selected pages as",
                                                defaultextension=".pdf", initialdir=os.path.dirname(current),
                                                initialfile=f"{base} {span}.pdf", filetypes=[("PDF files", "*.pdf")])
        if not path:
            return
        mine = {os.path.normcase(os.path.abspath(p)) for p in (self.path, self.save_path) if p}
        if os.path.normcase(os.path.abspath(path)) in mine:
            messagebox.showerror(APP_NAME, "Choose another name: that is the file you are editing.",
                                 parent=self.root)
            return
        try:
            n = tools.extract_pages(self.engine, sel, path)
        except Exception as e:
            messagebox.showerror(APP_NAME, f"Could not save the pages:\n{e}", parent=self.root)
            return
        self.set_status(f"Saved {self._plural(n)} to {path}.")

    # ------------------------------------------------------------------
    # Comment
    # ------------------------------------------------------------------
    def _build_comment_tab(self, nb):
        f = ttk.Frame(nb, style="Panel.TFrame", padding=(self.px(14), self.px(6), self.px(14), self.px(10)))
        px = self.px
        side = self._side_frames["annotate"]
        self.comment_btns = [self._toolbutton(side, text, name, style="Side.TCheckbutton")
                             for text, name in (("Highlight", "highlight"), ("Underline", "underline"),
                                                ("Strike-through", "strike"), ("Sticky note", "note"),
                                                ("Draw", "ink"))]
        ttk.Label(f, text="Choose a tool on the left, then select text or click on the page.",
                  style="Hint.TLabel", wraplength=px(290), justify="left").grid(row=0, column=0, sticky="ew")
        row = ttk.Frame(f, style="Panel.TFrame")
        row.grid(row=2, column=0, sticky="ew", pady=(px(8), 0))
        ttk.Label(row, text="Pen width for drawing").pack(side="left", padx=(0, px(6)))
        self.ink_width = tk.StringVar(value="1.5")
        self.ink_width_box = ttk.Spinbox(row, from_=0.5, to=12, increment=0.5, width=4, textvariable=self.ink_width)
        self.ink_width_box.pack(side="left")
        ttk.Label(row, text="pt").pack(side="left", padx=(px(2), 0))

        ttk.Label(f, text="Color", style="Section.TLabel").grid(row=3, column=0, sticky="w",
                                                                 pady=(px(10), px(3)))
        sw = ttk.Frame(f)
        sw.grid(row=4, column=0, sticky="w")
        self.swatches = {}
        flat = dict(relief="flat", bd=0, cursor="hand2", highlightthickness=2, highlightbackground=ui.BG,
                    highlightcolor=ui.BG)
        auto = tk.Button(sw, text="Auto", width=5, bg=ui.CHROME, activebackground=ui.HOVER_BG, fg=ui.TEXT,
                         command=lambda: self._set_comment_color(None), **flat)
        auto.pack(side="left", padx=(0, px(4)))
        self.swatches[None] = auto
        for col in COMMENT_COLORS:
            b = tk.Button(sw, bg=col, activebackground=col, width=2, command=lambda c=col: self._set_comment_color(c),
                          **flat)
            b.pack(side="left", padx=(0, px(3)))
            self.swatches[col] = b
        more = tk.Button(sw, text="…", width=2, bg=ui.CHROME, activebackground=ui.HOVER_BG,
                         command=self._pick_comment_color, **flat)
        ui.tip(more, "Another color…")
        more.pack(side="left")
        self.swatches["more"] = more

        self.comments_label = ttk.Label(f, text="Comments on this page", style="Section.TLabel")
        self.comments_label.grid(row=5, column=0, sticky="w", pady=(px(12), px(3)))
        box = ttk.Frame(f)
        box.grid(row=6, column=0, sticky="nsew")
        self.annot_tree = t = ttk.Treeview(box, columns=("kind", "text"), show="headings", selectmode="browse",
                                           height=8)
        t.heading("kind", text="Type")
        t.heading("text", text="Text")
        t.column("kind", width=px(90), stretch=False)
        t.column("text", width=px(200))
        sb = ttk.Scrollbar(box, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        t.bind("<<TreeviewSelect>>", self._on_annot_select)
        t.bind("<Double-1>", lambda e: self.edit_selected_comment())
        t.bind("<Delete>", lambda e: self.delete_selected_comment())
        row = ttk.Frame(f)
        row.grid(row=7, column=0, sticky="w", pady=(px(6), 0))
        self.b_comment_edit = ttk.Button(row, text="Edit text…", command=self.edit_selected_comment)
        self.b_comment_delete = ttk.Button(row, text="Delete", command=self.delete_selected_comment)
        self.b_comment_edit.pack(side="left")
        self.b_comment_delete.pack(side="left", padx=(px(6), 0))
        self._hint(f, "Comments stay separate from the page text: other PDF readers show them and can remove "
                      "them. Click a note on the page to read or change it.", 8)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(6, weight=1)
        return f

    def _set_comment_color(self, color):
        self.comment_color = color
        for key, b in self.swatches.items():
            ring = ui.ACCENT if key == color else ui.BG
            b.configure(highlightbackground=ring, highlightcolor=ring)
        if color is not None and color not in self.swatches:
            more = self.swatches["more"]
            more.configure(bg=color, activebackground=color, highlightbackground=ui.ACCENT,
                           highlightcolor=ui.ACCENT)
        elif color is None or color in COMMENT_COLORS:
            self.swatches["more"].configure(bg=ui.CHROME, activebackground=ui.HOVER_BG)

    def _pick_comment_color(self):
        _rgb_value, chosen = colorchooser.askcolor(color=self.comment_color or "#ffeb3b", parent=self.root,
                                                   title="Comment color")
        if chosen:
            self._set_comment_color(chosen)

    def _color_for(self, kind: str) -> tuple:
        if self.comment_color:
            return _rgb(self.comment_color)
        if kind in tools.MARKUP_COLORS:
            return tools.MARKUP_COLORS[kind]
        if kind in MARKUP_SHAPES:
            return SHAPE_COLOR
        return tools.YELLOW if kind == "note" else tools.INK

    def _ink_width_value(self) -> float:
        try:
            return max(0.25, min(24.0, float(self.ink_width.get().replace(",", "."))))
        except ValueError:
            return 1.5

    def _annot_text(self, a) -> str:
        text = a["content"] or ""
        if not text and a["type"] in MARKUP_TYPES and self.engine:
            try:
                page = self.engine.doc[self.pno]
                with _unrotated(page):
                    text = page.get_textbox(a["rect"])
            except Exception:
                text = ""
        text = " ".join(text.split())
        return text if len(text) <= 80 else text[:78] + "…"

    def _fill_comments(self):
        t = self.annot_tree
        keep = t.selection()
        t.delete(*t.get_children())
        for a in self._page_annots:
            t.insert("", "end", iid=str(a["xref"]), values=(a["kind"], self._annot_text(a)))
        n = len(self._page_annots)
        self.comments_label.configure(text=f"Comments on page {self.pno + 1}: {n}" if self.engine
                                      else "Comments on this page")
        keep = [i for i in keep if t.exists(i)]
        if keep:
            t.selection_set(keep)
        self._comment_buttons()

    def _comment_buttons(self):
        on = bool(self.engine and self.annot_tree.selection())
        for b in (self.b_comment_edit, self.b_comment_delete):
            b.state(["!disabled"] if on else ["disabled"])

    def _selected_annot(self):
        sel = self.annot_tree.selection()
        if not sel:
            return None
        return next((a for a in self._page_annots if str(a["xref"]) == sel[0]), None)

    def _on_annot_select(self, _event=None):
        self._comment_buttons()
        c = self.canvas
        c.delete("annotsel")
        a = self._selected_annot()
        if a is None:
            return
        x0, y0, x1, y1 = self._screen_rect(a["rect"])
        c.create_rectangle(x0 - 3, y0 - 3, x1 + 3, y1 + 3, outline=SELECTED, width=2, dash=(5, 3),
                           tags="annotsel")
        self.scroll_to(a["rect"])

    def edit_selected_comment(self):
        a = self._selected_annot()
        if a is not None:
            self.edit_comment(a)

    def edit_comment(self, a):
        text = self._ask_text("Comment", f"{a['kind']} on page {self.pno + 1}"
                              + (f" by {a['author']}" if a["author"] else "") + ":", a["content"] or "")
        if text is None or text == (a["content"] or ""):
            return
        pno, xref = self.pno, a["xref"]
        self.commit_edit()
        if self.apply_change(lambda: tools.edit_note(self.engine, pno, xref, text),
                             lambda r: f"Changed a comment on page {pno + 1}."):
            if self.annot_tree.exists(str(xref)):
                self.annot_tree.selection_set(str(xref))

    def delete_selected_comment(self):
        a = self._selected_annot()
        if a is None or not self.engine:
            return
        pno, xref = self.pno, a["xref"]
        self.commit_edit()
        self.apply_change(lambda: tools.delete_annot(self.engine, pno, xref),
                          lambda r: f"Deleted a {a['kind'].lower()} on page {pno + 1}.")

    def place_note(self, point):
        pno = self.pno
        text = self._ask_text("Sticky note", f"Note on page {pno + 1}:", "")
        self.set_tool("edit")
        if text is None or not text.strip():
            self.set_status("Nothing was added.")
            return
        color = self._color_for("note")
        self.apply_change(lambda: tools.add_note(self.engine, pno, point, text, color),
                          lambda r: f"Added a note on page {pno + 1}. Click it to read or change it.")

    def _flush_ink(self):
        """Put what was drawn on the page, as one drawing."""
        if self._ink_job:
            self.root.after_cancel(self._ink_job)
            self._ink_job = None
        strokes, self._ink = self._ink, []
        pno, self._ink_pno = self._ink_pno, None
        if self._drag and self._drag.get("kind") == "ink":
            self._drag = None
        if not strokes or not self.engine or pno is None or pno >= self.engine.page_count:
            return
        color, width = self._color_for("ink"), self._ink_width_value()
        self.apply_change(lambda: tools.add_ink(self.engine, pno, strokes, color, width),
                          lambda r: f"Added a drawing on page {pno + 1}.")

    def _draw_pending_ink(self):
        if not self._ink or self._ink_pno != self.pno:
            return
        color = _hex(self._color_for("ink"))
        w = max(1, round(self._ink_width_value() * self.scale))
        for stroke in self._ink:
            pts = [self._screen_point(p) for p in stroke]
            if len(pts) == 1:
                pts = pts * 2
            self.canvas.create_line(*[v for p in pts for v in p], fill=color, width=w, capstyle="round",
                                    joinstyle="round", tags="ink")

    # ------------------------------------------------------------------
    # Fill & Sign
    # ------------------------------------------------------------------
    def _build_sign_tab(self, nb):
        f = ttk.Frame(nb, style="Panel.TFrame", padding=(self.px(14), self.px(6), self.px(14), self.px(10)))
        px = self.px
        ttk.Label(f, text="Form fields", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.fields_label = ttk.Label(f, text="")
        self.fields_label.grid(row=1, column=0, sticky="w", pady=(px(2), 0))
        ttk.Checkbutton(f, text="Show the form fields", variable=self.show_fields,
                        command=self._draw_fields).grid(row=2, column=0, sticky="w")

        sig = ttk.LabelFrame(f, text="Signature", padding=(px(8), px(6)))
        sig.grid(row=3, column=0, sticky="ew", pady=(px(12), 0))
        self.sig_view = tk.Canvas(sig, width=px(250), height=px(80), bg="white", highlightthickness=1,
                                  highlightbackground=ui.BORDER)
        self.sig_view.grid(row=0, column=0, columnspan=3, sticky="ew")
        self.b_sig_draw = ttk.Button(sig, text="Draw…", command=self.draw_signature_dialog)
        self.b_sig_pic = ttk.Button(sig, text="Picture…", command=self.signature_from_picture)
        self.b_sig_clear = ttk.Button(sig, text="Clear", command=self.clear_signature)
        for i, b in enumerate((self.b_sig_draw, self.b_sig_pic, self.b_sig_clear)):
            b.grid(row=1, column=i, sticky="ew", padx=(0 if i == 0 else px(4), 0), pady=(px(6), 0))
            sig.columnconfigure(i, weight=1)
        pen = ttk.Frame(sig)
        pen.grid(row=2, column=0, columnspan=3, sticky="w", pady=(px(6), 0))
        ttk.Label(pen, text="Ink").pack(side="left")
        for text, value in (("Blue", "blue"), ("Black", "black")):
            ttk.Radiobutton(pen, text=text, variable=self.sig_pen, value=value,
                            command=self._sig_pen_changed).pack(side="left", padx=(px(8), 0))
        self.b_sign = self._toolbutton(sig, "Place signature", "sign", style="Tool.TCheckbutton",
                                       image=self.theme.icon_spec(ui.I.SIGN, ui.TEXT, 16, selected=ui.ACCENT),
                                       compound="left")
        self.b_sign.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(px(6), 0))

        ttk.Label(f, text="Date", style="Section.TLabel").grid(row=4, column=0, sticky="w", pady=(px(12), px(3)))
        row = ttk.Frame(f)
        row.grid(row=5, column=0, sticky="ew")
        formats = date_formats()
        self.date_var = tk.StringVar(value=formats[0])
        self.date_box = ttk.Combobox(row, textvariable=self.date_var, values=formats, width=18)
        self.date_box.pack(side="left")
        self.b_date = self._toolbutton(row, "Place date", "date")
        self.b_date.pack(side="left", padx=(px(6), 0))

        ttk.Label(f, text="Marks", style="Section.TLabel").grid(row=6, column=0, sticky="w", pady=(px(12), px(3)))
        row = ttk.Frame(f)
        row.grid(row=7, column=0, sticky="ew")
        self.mark_btns = []
        for text, name in (("✓ Tick", "tick"), ("✗ Cross", "cross"), ("● Dot", "dot")):
            b = self._toolbutton(row, text, name)
            b.pack(side="left", padx=(0, px(4)))
            self.mark_btns.append(b)
        ttk.Label(row, text="Size").pack(side="left", padx=(px(6), px(4)))
        self.mark_size = tk.StringVar(value="12")
        self.mark_size_box = ttk.Spinbox(row, from_=6, to=48, increment=1, width=4, textvariable=self.mark_size)
        self.mark_size_box.pack(side="left")
        self._hint(f, "Click a form field on the page to fill it in. A signature, date or mark you place "
                      "becomes part of the page. Your signature is kept on this computer for next time.", 8)
        f.columnconfigure(0, weight=1)
        self._show_signature()
        return f

    def _sig_pen_changed(self):
        self._show_signature()
        if self.sig:
            try:
                save_signature(self.sig, self.sig_pen.get())
            except OSError:
                pass

    def _sig_color(self) -> tuple:
        return (0.0, 0.0, 0.0) if self.sig_pen.get() == "black" else tools.INK

    def _show_signature(self):
        v = self.sig_view
        v.delete("all")
        self._sig_photo = None
        v.update_idletasks()
        W = max(int(v.cget("width")), 10)
        H = max(int(v.cget("height")), 10)
        sig, m = self.sig, self.px(8)
        if not sig:
            v.create_text(W / 2, H / 2, text="No signature yet", fill="#9aa0a6", font=("Segoe UI", 10))
        elif sig["kind"] == "strokes":
            a = sig["aspect"]
            w = min(W - 2 * m, (H - 2 * m) * a)
            h = w / a
            x0, y0 = (W - w) / 2, (H - h) / 2
            color = _hex(self._sig_color())
            for s in sig["strokes"]:
                pts = [(x0 + x * w, y0 + y * h) for x, y in s]
                if len(pts) == 1:
                    pts = pts + [(pts[0][0] + 1, pts[0][1] + 1)]
                v.create_line(*[c for p in pts for c in p], fill=color, width=2, capstyle="round",
                              joinstyle="round", smooth=True)
        else:
            try:
                pix = pymupdf.Pixmap(sig["png"])
                k = min((W - 2 * m) / pix.width, (H - 2 * m) / pix.height, 1.0)
                small = pymupdf.Pixmap(pix, max(1, int(pix.width * k)), max(1, int(pix.height * k)), None)
                self._sig_photo = tk.PhotoImage(data=small.tobytes("png"))
                v.create_image(W / 2, H / 2, image=self._sig_photo)
            except Exception:
                v.create_text(W / 2, H / 2, text="Picture signature", fill="#5f6368")
        if hasattr(self, "b_sig_clear"):
            self.b_sig_clear.state(["!disabled"] if sig else ["disabled"])

    def set_signature(self, sig):
        self.sig = sig
        try:
            if sig:
                save_signature(sig, self.sig_pen.get())
            else:
                for name in ("signature.json", "signature.png"):
                    p = os.path.join(data_dir(), name)
                    if os.path.exists(p):
                        os.remove(p)
        except OSError as e:
            messagebox.showwarning(APP_NAME, f"The signature could not be kept for next time:\n{e}",
                                   parent=self.root)
        self._show_signature()

    def draw_signature_dialog(self) -> bool:
        """Let the user sign with the mouse. True when a signature was made."""
        win, body = self._dialog("Draw your signature")
        px = self.px
        ttk.Label(body, text="Sign with the mouse, a pen or your finger in the box below.").pack(anchor="w")
        W, H = px(480), px(180)
        cv = tk.Canvas(body, width=W, height=H, bg="white", highlightthickness=1,
                       highlightbackground="#9aa0a6", cursor="pencil")
        cv.pack(pady=(px(8), 0))
        base = H * 0.72
        cv.create_line(px(24), base, W - px(24), base, fill="#dadce0", dash=(4, 3))
        cv.create_text(px(16), base - px(4), text="✕", fill="#9aa0a6", anchor="sw")
        strokes: list = []
        color = _hex(self._sig_color())
        width = max(2, px(2.5))

        def press(e):
            strokes.append([(e.x, e.y)])
            cv.create_oval(e.x - 1, e.y - 1, e.x + 1, e.y + 1, fill=color, outline=color, tags="ink")

        def drag(e):
            if not strokes:
                return
            x, y = strokes[-1][-1]
            if abs(e.x - x) + abs(e.y - y) < 1:
                return
            strokes[-1].append((e.x, e.y))
            cv.create_line(x, y, e.x, e.y, fill=color, width=width, capstyle="round", tags="ink")

        def clear():
            strokes.clear()
            cv.delete("ink")

        result = []

        def done(_e=None):
            if not any(strokes):
                return
            norm, aspect = normalize_strokes(strokes)
            result.append({"kind": "strokes", "strokes": norm, "aspect": aspect})
            win.destroy()

        cv.bind("<ButtonPress-1>", press)
        cv.bind("<B1-Motion>", drag)
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(px(12), 0))
        ttk.Button(row, text="Clear", command=clear).pack(side="left")
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="right")
        ok = ttk.Button(row, text="Use this signature", command=done, default="active", style="Primary.TButton")
        ok.pack(side="right", padx=(0, px(6)))
        win.bind("<Escape>", lambda e: win.destroy())
        win.bind("<Return>", done)
        self._sig_canvas = cv
        try:
            self._show_dialog(win, cv)
        finally:
            self._sig_canvas = None
        if result:
            self.set_signature(result[0])
            self.set_status("Signature saved. Use “Place signature”, or click a signature field, to sign.")
            return True
        return False

    def signature_from_picture(self, path=None) -> bool:
        if path is None:
            path = filedialog.askopenfilename(
                parent=self.root, title="Picture of your signature",
                filetypes=[("Pictures", "*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff"), ("All files", "*.*")])
        if not path:
            return False
        try:
            with open(path, "rb") as fh:
                data = fh.read()
            png = tools._transparent_png(data)
        except Exception as e:
            messagebox.showerror(APP_NAME, f"That picture could not be read:\n{e}", parent=self.root)
            return False
        self.set_signature({"kind": "image", "png": png})
        self.set_status("Signature picture saved; its white background is made see-through. "
                        "Use “Place signature” to sign.")
        return True

    def clear_signature(self, confirm: bool = True):
        if not self.sig:
            return
        if confirm and not messagebox.askyesno(APP_NAME, "Forget your saved signature?", parent=self.root):
            return
        self.set_signature(None)
        self.set_status("Signature removed.")

    def place_signature(self, rect=None, point=None):
        """Sign in an (unrotated) page rect, or in a box of the usual size
        centred on a point."""
        if not self.engine:
            return
        if not self.sig and not self.draw_signature_dialog():
            self.set_status("No signature yet: draw one, or choose a picture of it, in Fill & Sign.")
            return
        sig, pno = self.sig, self.pno
        rect = pymupdf.Rect(self._sig_default_rect(point) if rect is None else rect)
        if sig["kind"] == "image":
            action = lambda: tools.place_signature_image(self.engine, pno, rect, sig["png"])
        else:
            color = self._sig_color()
            action = lambda: tools.place_signature_strokes(self.engine, pno, rect, sig["strokes"], sig["aspect"],
                                                           color)
        if self.apply_change(action, lambda r: f"Signed page {pno + 1}. Ctrl+Z takes it off again.") is not None:
            if self.pno == pno:
                self._flash(self._sig_fit(rect))

    def _sig_aspect(self) -> float:
        """Width / height of the signature."""
        sig = self.sig
        if sig["kind"] == "strokes":
            return max(sig["aspect"], 0.1)
        cached = getattr(self, "_sig_aspect_cache", None)
        if not cached or cached[0] is not sig["png"]:
            cached = self._sig_aspect_cache = (sig["png"], self._image_aspect(sig["png"]))
        return max(cached[1], 0.1)

    def _sig_default_rect(self, point):
        """The usual signature box centred on an (unrotated) page point:
        150 points (about 5 cm) wide and at most 60 high on a normal
        page, bigger on a big one; upright on the screen."""
        page = self.engine.doc[self.pno]
        aspect = self._sig_aspect()
        k = max(1.0, min(page.rect.width, page.rect.height) / 612)
        w, h = 150.0 * k, 150.0 * k / aspect
        if h > 60.0 * k:
            h = 60.0 * k
            w = h * aspect
        c = pymupdf.Point(point) * page.rotation_matrix
        view = pymupdf.Rect(c.x - w / 2, c.y - h / 2, c.x + w / 2, c.y + h / 2)
        return (view * page.derotation_matrix).normalize()

    def _sig_fit(self, rect):
        """Where the signature really goes inside an (unrotated) page rect."""
        v, back = tools._view_fit(self.engine.doc[self.pno], rect, self._sig_aspect())
        return (v * back).normalize()

    def _sig_drag_box(self, a, b):
        """The box dragged for a signature, or None when it is too small to
        be meant as one: the mouse moved a little during a click (a box that
        small would make a signature too small to see)."""
        r = pymupdf.Rect(a, b).normalize()
        x0, y0, x1, y1 = self._screen_rect(r)
        if x1 - x0 < self.px(40) or y1 - y0 < self.px(14):
            return None
        return r

    def _sig_click_point(self, a, b):
        """A signature click: where the mouse went down, or the middle of a
        short or thin drag (along a line to sign on)."""
        if abs(pymupdf.Point(b) * self.mat - pymupdf.Point(a) * self.mat) < self.px(14):
            return pymupdf.Point(a)
        return (pymupdf.Point(a) + pymupdf.Point(b)) / 2

    def _flash(self, rect, ms=1400):
        """Outline a part of the page for a moment: here is what just changed."""
        c = self.canvas
        c.delete("flash")
        x0, y0, x1, y1 = self._screen_rect(rect)
        p = self.px(4)
        c.create_rectangle(x0 - p, y0 - p, x1 + p, y1 + p, outline=HOVER, width=max(2, self.px(2)), tags="flash")
        self.root.after(ms, lambda: c.delete("flash"))

    # the signature under the mouse while "Place signature" is on ---------------
    def _hide_ghost(self):
        self._ghost = None
        self.canvas.delete("ghost")

    def _sig_ghost(self, point=None, rect=None):
        """Show the signature where a click would put it, at its real size."""
        c = self.canvas
        if not self.engine or not self.sig or self.tool != "sign":
            self._hide_ghost()
            return
        if rect is None:
            rect = self._sig_default_rect(point)
        fit = self._sig_fit(rect)
        x0, y0, x1, y1 = self._screen_rect(fit)
        look = (self.pno, round(x1 - x0, 1), round(y1 - y0, 1), id(self.sig), self.sig_pen.get())
        if self._ghost and self._ghost[0] == look:      # same size: just move it
            c.move("ghost", x0 - self._ghost[1], y0 - self._ghost[2])
            self._ghost = (look, x0, y0)
            c.tag_raise("ghost")
            return
        self._hide_ghost()
        p = self.px(3)
        c.create_rectangle(x0 - p, y0 - p, x1 + p, y1 + p, outline=HOVER, dash=(4, 3), tags="ghost")
        sig = self.sig
        if sig["kind"] == "strokes":
            page = self.engine.doc[self.pno]
            v, back = tools._view_fit(page, rect, self._sig_aspect())
            color = _hex(self._sig_color())
            w = max(1, round(max(0.6, min(3.0, v.height / 40)) * self.scale))
            for s in sig["strokes"]:
                pts = [self._screen_point(pymupdf.Point(v.x0 + x * v.width, v.y0 + y * v.height) * back)
                       for x, y in s]
                if len(pts) == 1:
                    (x, y), r = pts[0], max(1, w / 2)
                    c.create_oval(x - r, y - r, x + r, y + r, fill=color, outline=color, tags="ghost")
                else:
                    c.create_line(*[q for pt in pts for q in pt], fill=color, width=w, capstyle="round",
                                  joinstyle="round", tags="ghost")
        else:
            W, H = max(1, round(x1 - x0)), max(1, round(y1 - y0))
            try:
                pix = pymupdf.Pixmap(sig["png"])     # the page is shown upright, so is the picture
                small = pymupdf.Pixmap(pix, W, H, None) if (W, H) != (pix.width, pix.height) else pix
                self._ghost_photo = tk.PhotoImage(data=small.tobytes("png"))
                c.create_image(x0, y0, image=self._ghost_photo, anchor="nw", tags="ghost")
            except Exception:
                pass
        self._ghost = (look, x0, y0)

    def _ghost_at_pointer(self):
        """The tool was turned on with the mouse already over the page."""
        c = self.canvas
        x, y = c.winfo_pointerx() - c.winfo_rootx(), c.winfo_pointery() - c.winfo_rooty()
        if self.engine and 0 <= x < c.winfo_width() and 0 <= y < c.winfo_height():
            self._sig_ghost(self._event_point(_At(x, y)))

    def _ask_signature_first(self):
        """"Place signature" was turned on with no signature yet: make one now."""
        if self.tool != "sign" or self.sig:
            return
        if self.draw_signature_dialog():
            self.set_status(TOOLS["sign"][1])
            self._ghost_at_pointer()
        else:
            self.set_tool("edit")
            self.set_status("No signature yet: draw one with “Draw…”, or choose a picture of it, to sign.")

    @staticmethod
    def _image_aspect(png: bytes) -> float:
        try:
            pix = pymupdf.Pixmap(png)
            return pix.width / max(pix.height, 1)
        except Exception:
            return 3.0

    def place_date(self, point):
        text = self.date_var.get().strip()
        pno = self.pno
        self.set_tool("edit")
        if not text:
            self.set_status("Choose or type a date first.")
            return
        self.apply_change(lambda: self.engine.add_text(pno, point, text, squeeze=self.squeeze.get()),
                          lambda r: f"Added the date on page {pno + 1}.")

    LINE_SPACINGS = ("1.0", "1.15", "1.5", "2.0", "2.5", "3.0")

    def text_block_dialog(self):
        """Ask for several lines of text and the space between them."""
        top = tk.Toplevel(self.root)
        top.title("Add text block")
        top.transient(self.root)
        top.configure(bg=ui.BG)
        px = self.px
        f = ttk.Frame(top, padding=px(14))
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Text (one line per row; Enter starts a new line)").pack(anchor="w")
        box = tk.Text(f, width=48, height=8, wrap="none", undo=True, relief="solid", bd=1,
                      bg=ui.BG, fg=ui.TEXT,
                      insertbackground=ui.TEXT, font=("Segoe UI", 10))
        box.insert("1.0", getattr(self, "_block_text", ""))
        box.pack(fill="both", expand=True, pady=(px(4), px(10)))
        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Label(row, text="Line spacing").pack(side="left")
        ls = tk.StringVar(value=getattr(self, "_block_spacing", "1.15"))
        cb = ttk.Combobox(row, textvariable=ls, values=self.LINE_SPACINGS, width=6)
        cb.pack(side="left", padx=(px(6), 0))
        ttk.Label(row, text="The look follows the nearest text on the page; change it after with Text "
                            "properties.", style="Hint.TLabel", wraplength=px(260)).pack(side="left", padx=(px(12), 0))
        out = {}

        def ok(_e=None):
            out["text"] = box.get("1.0", "end-1c")
            out["ls"] = ls.get()
            top.destroy()

        btns = ttk.Frame(f)
        btns.pack(fill="x", pady=(px(12), 0))
        ttk.Button(btns, text="Cancel", command=top.destroy).pack(side="right")
        ttk.Button(btns, text="Add", style="Primary.TButton", command=ok).pack(side="right", padx=(0, px(6)))
        top.bind("<Escape>", lambda e: top.destroy())
        top.bind("<Control-Return>", ok)
        box.focus_set()
        top.grab_set()
        self.root.wait_window(top)
        if "text" not in out:
            return None
        try:
            spacing = max(0.5, min(5.0, float(out["ls"].replace(",", "."))))
        except ValueError:
            spacing = 1.15
        self._block_text, self._block_spacing = out["text"], out["ls"]
        return out["text"], spacing

    def place_text_block(self, point, text=None, line_spacing=None):
        """Several lines of new text from a point, at a chosen line spacing."""
        if not self.engine:
            return None
        if text is None:
            got = self.text_block_dialog()
            if not got:
                self.set_status("Cancelled.")
                return None
            text, line_spacing = got
        if not text.strip():
            self.set_status("The text block was empty.")
            return None
        pno, ls = self.pno, float(line_spacing or 1.15)
        n = len([r for r in text.splitlines() if r.strip()])
        res = self.apply_change(
            lambda: self.engine.add_text_block(pno, point, text, ls, squeeze=self.squeeze.get()),
            lambda r: f"Added {n} line{'s' if n != 1 else ''} of text on page {pno + 1} (line spacing {ls:g}).")
        if res is not None:
            self._block_text = ""
        return res

    def place_mark(self, point, kind):
        try:
            size = max(4.0, min(72.0, float(self.mark_size.get().replace(",", "."))))
        except ValueError:
            size = 12.0
        pno = self.pno
        names = {"tick": "a tick", "cross": "a cross", "dot": "a dot"}
        self.apply_change(lambda: tools.add_mark(self.engine, pno, point, kind, size),
                          lambda r: f"Added {names[kind]} on page {pno + 1}.")

    def _update_field_info(self):
        n = len([f for f in self._page_fields if f["type"] not in ("button", "other")])
        if not self.engine:
            text = ""
        elif n:
            text = f"Page {self.pno + 1} has {self._plural(n, 'form field')}: click one to fill it in."
        else:
            text = f"Page {self.pno + 1} has no form fields."
        self.fields_label.configure(text=text)

    def _draw_fields(self):
        c = self.canvas
        c.delete("fields")
        if not self.engine or not self.show_fields.get():
            return
        for f in self._page_fields:
            if f["type"] in ("button", "other"):
                continue
            x0, y0, x1, y1 = self._screen_rect(f["rect"])
            c.create_rectangle(x0, y0, x1, y1, outline="#7baaf7" if f["readonly"] else HOVER, dash=(3, 2),
                               tags="fields")

    def fill_field(self, f):
        """Fill in a form field that was clicked."""
        pno, name = self.pno, f["label"] or f["name"] or "this field"
        if f["readonly"]:
            self.set_status(f"The field “{name}” is read-only.")
            return
        typ = f["type"]
        if typ == "signature":
            self.place_signature(rect=f["rect"])
            return
        if typ == "checkbox":
            value = not f.get("checked")
        elif typ == "radio":
            if f.get("checked"):
                return
            value = True
        elif typ in ("combo", "list"):
            value = self._ask_choice(f"Fill in “{name}”", f"Choose a value for “{name}”:", f["options"],
                                     f["value"])
        elif typ == "text":
            value = self._ask_text(f"Fill in “{name}”", f"{name}:", f["value"] or "",
                                   multiline=f["multiline"])
        else:
            return
        if value is None:
            return
        self.apply_change(lambda: tools.set_field(self.engine, pno, f["xref"], value),
                          lambda r: f"Filled in “{name}” on page {pno + 1}.")

    # ------------------------------------------------------------------
    # Small windows
    # ------------------------------------------------------------------
    def _ask_text(self, title, prompt, initial="", multiline=True):
        """A window to type text in; the text, or None when cancelled."""
        win, body = self._dialog(title)
        px = self.px
        ttk.Label(body, text=prompt, wraplength=px(380), justify="left").pack(anchor="w")
        if multiline:
            box = tk.Text(body, width=46, height=6, wrap="word", font=("Segoe UI", 10), undo=True,
                          relief="solid", bd=1)
            box.insert("1.0", initial)

            def get():
                return box.get("1.0", "end-1c")
        else:
            var = tk.StringVar(value=initial)
            box = ttk.Entry(body, textvariable=var, width=46)
            box.select_range(0, "end")
            get = var.get
        box.pack(fill="both", expand=True, pady=(px(6), 0))
        result = []

        def done(_e=None):
            result.append(get())
            win.destroy()
            return "break"

        row = ttk.Frame(body)
        row.pack(fill="x", pady=(px(12), 0))
        if multiline:
            ttk.Label(row, text="Ctrl+Enter to finish", style="Hint.TLabel").pack(side="left")
            box.bind("<Control-Return>", done)
        else:
            box.bind("<Return>", done)
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(row, text="OK", command=done, default="active").pack(side="right", padx=(0, px(6)))
        win.bind("<Escape>", lambda e: win.destroy())
        self._show_dialog(win, box)
        return result[0] if result else None

    def _ask_choice(self, title, prompt, options, current=None):
        """Pick one of a list field's options; its value, or None."""
        values = [o[0] if isinstance(o, (list, tuple)) else o for o in options]
        labels = [o[1] if isinstance(o, (list, tuple)) and len(o) > 1 else str(v) for o, v in zip(options, values)]
        if not values:
            self.set_status("This list has no choices to pick from.")
            return None
        win, body = self._dialog(title)
        px = self.px
        ttk.Label(body, text=prompt).pack(anchor="w")
        lb = tk.Listbox(body, height=min(12, len(values)), width=40, exportselection=False, font=("Segoe UI", 10))
        for text in labels:
            lb.insert("end", text)
        if current in values:
            i = values.index(current)
            lb.selection_set(i)
            lb.see(i)
        lb.pack(fill="both", expand=True, pady=(px(6), 0))
        result = []

        def done(_e=None):
            sel = lb.curselection()
            if sel:
                result.append(values[sel[0]])
                win.destroy()

        lb.bind("<Double-1>", done)
        lb.bind("<Return>", done)
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(px(12), 0))
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(row, text="OK", command=done, default="active").pack(side="right", padx=(0, px(6)))
        win.bind("<Escape>", lambda e: win.destroy())
        self._show_dialog(win, lb)
        return result[0] if result else None

    # ------------------------------------------------------------------
    # Tools and the mouse
    # ------------------------------------------------------------------
    def _tool_cursor(self) -> str:
        return TOOLS[self.tool][0] if self.engine else ""

    def set_tool(self, name: str):
        """Choose what a click on the page does: edit text ("edit"), add
        text, mark up, write a note, draw, sign, date or tick."""
        if name not in TOOLS or not self.engine:
            name = "edit"
        self._cancel_drag()
        self._flush_ink()
        if self.editor and (self.editor.adding or name != "edit"):
            self.commit_edit()
        old, self.tool = self.tool, name
        for n, v in self._tool_vars.items():
            v.set(n == name)
        self.hover_line = None
        c = self.canvas
        c.delete("hover", "fieldhover")
        self._hide_ghost()
        self._field_hover = False
        c.configure(cursor=self._tool_cursor())
        if name == "image" and not self._image_path:
            self.root.after_idle(self._ask_image_first)
        if name == "sign":
            if self.sig:
                self._ghost_at_pointer()
            else:
                self.root.after_idle(self._ask_signature_first)
        if name != "edit":
            self.set_status(TOOLS[name][1])
        elif old == "add":
            self.set_status("Stopped adding text.")
        elif old != "edit" and self.engine:
            self.set_status("Back to editing: click any text to change it.")

    def _escape(self):
        if self._drag and self._drag.get("kind") != "ink":
            self._cancel_drag()
            self.set_status("Cancelled.")
        elif self.tool != "edit":
            self.set_tool("edit")

    def _cancel_drag(self):
        if self._drag and self._drag.get("kind") != "ink":
            self._drag = None
        self.canvas.delete("drag")

    def _screen_point(self, p) -> tuple:
        q = pymupdf.Point(p) * self.mat
        return q.x + self.ox, q.y + self.oy

    def _screen_rect(self, rect) -> tuple:
        x0, y0, x1, y1 = self.to_screen(rect)
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    def _field_hit(self, point):
        p = pymupdf.Point(point)
        hits = [f for f in self._page_fields if f["type"] not in ("button", "other") and p in f["rect"]]
        return min(hits, key=lambda f: f["rect"].get_area()) if hits else None

    def _note_hit(self, point):
        p = pymupdf.Point(point)
        hits = [a for a in self._page_annots if a["type"] == "Text" and p in a["rect"] + (-2, -2, 2, 2)]
        return min(hits, key=lambda a: a["rect"].get_area()) if hits else None

    def _tool_press(self, point) -> bool:
        """A click on the page with a tool on: True when the tool took it."""
        t = self.tool
        if t in ("edit", "add") and time.monotonic() - self._placed_at < DOUBLE_CLICK:
            return True     # the second click of a double click that placed something: not an edit
        if t in ("edit", "add"):
            f = self._field_hit(point)
            if f is not None:
                self.commit_edit()
                self.fill_field(f)
                return True
            if t == "edit":
                a = self._note_hit(point)
                if a is not None:
                    self.commit_edit()
                    self._select_comment(a["xref"])
                    self.edit_comment(a)
                    return True
            return False
        if t == "ink":
            if self._ink_job:
                self.root.after_cancel(self._ink_job)
                self._ink_job = None
            if self._ink and self._ink_pno != self.pno:
                self._flush_ink()
            self._ink_pno = self.pno
            self._ink.append([(point.x, point.y)])
            self._drag = {"kind": "ink"}
            x, y = self._screen_point(point)
            w = max(1, round(self._ink_width_value() * self.scale))
            col = _hex(self._color_for("ink"))
            self.canvas.create_oval(x - w / 2, y - w / 2, x + w / 2, y + w / 2, fill=col, outline=col, tags="ink")
            return True
        self.commit_edit()
        if t in MARKUP or t == "sign" or t in BOX_TOOLS:
            self._drag = {"kind": t, "a": pymupdf.Point(point), "b": pymupdf.Point(point)}
        elif t == "note":
            self.place_note(point)
            self._placed_at = time.monotonic()
        elif t == "date":
            self.place_date(point)
            self._placed_at = time.monotonic()
        elif t == "block":
            self.set_tool("edit")
            self.place_text_block(point)
            self._placed_at = time.monotonic()
        elif t in ("tick", "cross", "dot"):
            self.place_mark(point, t)
        return True

    def _select_comment(self, xref):
        if self.annot_tree.exists(str(xref)):
            self.annot_tree.selection_set(str(xref))
            self.annot_tree.see(str(xref))

    def _on_drag(self, ev):
        if self.engine and self._drag:
            self._drag_to(self._event_point(ev))

    def _drag_to(self, p):
        d = self._drag
        if not d:
            return
        k, c = d["kind"], self.canvas
        if k == "ink":
            if not self._ink:
                return
            stroke = self._ink[-1]
            last = stroke[-1]
            if abs(p.x - last[0]) + abs(p.y - last[1]) < 0.6 / self.scale:
                return
            stroke.append((p.x, p.y))
            w = max(1, round(self._ink_width_value() * self.scale))
            c.create_line(*self._screen_point(last), *self._screen_point(p), fill=_hex(self._color_for("ink")),
                          width=w, capstyle="round", tags="ink")
            return
        d["b"] = pymupdf.Point(p)
        c.delete("drag")
        if k == "sign":
            box = self._sig_drag_box(d["a"], p)
            if box is None:                  # still a click: the signature stays where it will go
                self._sig_ghost(self._sig_click_point(d["a"], p))
            else:
                x0, y0, x1, y1 = self._screen_rect(box)
                c.create_rectangle(x0, y0, x1, y1, outline=HOVER, width=2, dash=(5, 3), tags="drag")
                self._sig_ghost(rect=box)
            return
        if k in BOX_TOOLS:
            self._box_preview(k, d["a"], p)
            return
        try:
            quads, _text = tools.selection_quads(self.engine, self.pno, d["a"], p)
        except Exception:
            quads = []
        color = _hex(self._color_for(k))
        for q in quads:
            pts = [v for corner in (q.ul, q.ur, q.lr, q.ll) for v in self._screen_point(corner)]
            c.create_polygon(*pts, fill=color, stipple="gray50", outline=color, tags="drag")

    def _on_release(self, ev):
        if self.engine and self._drag:
            self._release_at(self._event_point(ev))

    def _release_at(self, p):
        d, self._drag = self._drag, None
        self.canvas.delete("drag")
        if not d or not self.engine:
            return
        k, pno = d["kind"], self.pno
        if k == "ink":
            if self._ink_job:
                self.root.after_cancel(self._ink_job)
            self._ink_job = self.root.after(INK_DONE_MS, self._flush_ink)
            return
        a = d["a"]
        if k == "sign":
            box = self._sig_drag_box(a, p)
            self.set_tool("edit")
            if box is None:
                self.place_signature(point=self._sig_click_point(a, p))
            else:
                self.place_signature(rect=box)
            self._placed_at = time.monotonic()
            return
        if k in BOX_TOOLS:
            self._box_done(k, pno, a, p)
            return
        quads, text = tools.selection_quads(self.engine, pno, a, p)
        verb = {"highlight": "Highlighted", "underline": "Underlined", "strike": "Struck through"}[k]
        if not quads:
            self.set_status("There is no text there: drag over the words to mark.")
            return
        color = self._color_for(k)
        text = " ".join((text or "").split())      # PDFs often use no-break spaces
        shown = text if len(text) <= 40 else text[:38] + "…"
        self.apply_change(lambda: tools.add_markup(self.engine, pno, quads, k, color),
                          lambda r: f"{verb} “{shown}” on page {pno + 1}.")

    # ------------------------------------------------------------------
    # Shapes, pictures, redaction and cropping: drag a box (or a line)
    # ------------------------------------------------------------------
    def _box_preview(self, k, a, b):
        c = self.canvas
        x0, y0 = self._screen_point(a)
        x1, y1 = self._screen_point(b)
        w = max(1, round(self._ink_width_value() * self.scale))
        if k in ("line", "arrow"):
            c.create_line(x0, y0, x1, y1, fill=_hex(self._color_for(k)), width=w, capstyle="round",
                          arrow="last" if k == "arrow" else "none", arrowshape=(4 * w + 6, 4 * w + 6, 2 * w + 2),
                          tags="drag")
        elif k == "rect":
            c.create_rectangle(x0, y0, x1, y1, outline=_hex(self._color_for(k)), width=w, tags="drag")
        elif k == "ellipse":
            c.create_oval(x0, y0, x1, y1, outline=_hex(self._color_for(k)), width=w, tags="drag")
        elif k == "redact":
            c.create_rectangle(x0, y0, x1, y1, fill="#000000", stipple="gray50", outline="#000000", tags="drag")
        else:          # image, crop: the box
            c.create_rectangle(x0, y0, x1, y1, outline=HOVER, width=2, dash=(5, 3), tags="drag")

    def _box_rect(self, a, b):
        """The dragged box, or None for a click."""
        r = pymupdf.Rect(a, b).normalize()
        if r.width * self.scale < 6 or r.height * self.scale < 6:
            return None
        return r

    def _box_done(self, k, pno, a, p):
        eng = self.engine
        if k in ("line", "arrow"):
            if abs(pymupdf.Point(a) - pymupdf.Point(p)) * self.scale < 6:
                self.set_status(f"Drag on the page to draw the {k}.")
                return
            color, width = self._color_for(k), self._ink_width_value()
            self.apply_change(lambda: tools.add_shape(eng, pno, k, a, p, color, width),
                              lambda r: f"Drew {'an arrow' if k == 'arrow' else 'a line'} on page {pno + 1}.")
            return
        box = self._box_rect(a, p)
        if k == "image":
            self.set_tool("edit")
            self.place_image(rect=box, point=a)
            self._placed_at = time.monotonic()
            return
        if box is None:
            self.set_status("Drag a box on the page" + (" around the part to keep." if k == "crop" else "."))
            return
        if k in ("rect", "ellipse"):
            color, width = self._color_for(k), self._ink_width_value()
            self.apply_change(lambda: tools.add_shape(eng, pno, k, box.tl, box.br, color, width),
                              lambda r: f"Drew {'a rectangle' if k == 'rect' else 'an ellipse'} on page {pno + 1}.")
        elif k == "redact":
            self.set_tool("edit")
            self.apply_change(lambda: tools.redact_area(eng, pno, box),
                              lambda r: f"Redacted an area of page {pno + 1}: what was under it is gone "
                                        "(Ctrl+Z puts it back until you close the file).")
        elif k == "crop":
            self.set_tool("edit")
            self.crop_to(box)

    def crop_to(self, box, all_pages=None):
        """Crop the current page, or every page, to an (unrotated) box."""
        if not self.engine:
            return None
        n = self.engine.page_count
        if all_pages is None:
            all_pages = False
            if n > 1:
                ans = messagebox.askyesnocancel(
                    "Crop", f"Crop all {n} pages to this box?\n\nYes: every page.\nNo: this page only.",
                    parent=self.root)
                if ans is None:
                    self.set_status("Cancelled.")
                    return None
                all_pages = ans
        sel = list(range(n)) if all_pages else [self.pno]
        return self._page_op(lambda: tools.crop_pages(self.engine, sel, box),
                             lambda r: f"Cropped {self._plural(len(r.get('pages', sel)))}. The rest of the "
                                       "page is hidden, not deleted: Remove crop shows it again.")

    def pages_uncrop(self):
        sel = self._sel_pages()
        self._page_op(lambda: tools.uncrop_pages(self.engine, sel),
                      lambda r: f"Showed the whole of {self._plural(len(r.get('pages', sel)))} again.")

    def _ask_image_first(self):
        if self.tool == "image" and not self._image_path and not self.choose_image():
            self.set_tool("edit")

    def choose_image(self, path=None) -> bool:
        if path is None:
            path = filedialog.askopenfilename(
                parent=self.root, title="Choose a picture",
                filetypes=[("Pictures", "*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff"), ("All files", "*.*")])
        if not path:
            return False
        self._image_path = path
        self.set_status(f"Picture: {os.path.basename(path)}. " + TOOLS["image"][1])
        return True

    def place_image(self, rect=None, point=None):
        """Put the chosen picture in a box, or 2 inches wide at a point."""
        if not self.engine or not self._image_path:
            return None
        if rect is None:
            p = pymupdf.Point(point)
            rect = pymupdf.Rect(p.x - 72, p.y - 72, p.x + 72, p.y + 72)
        pno, path = self.pno, self._image_path
        return self.apply_change(lambda: tools.insert_image(self.engine, pno, rect, path),
                                 lambda r: f"Added {os.path.basename(path)} to page {pno + 1}.")

    def _tool_motion(self, point) -> bool:
        """Mouse over the page: True when a tool or a form field takes it
        (no line of text is outlined then)."""
        if self.tool == "sign":
            self._sig_ghost(point)
            return True
        if self.tool not in ("edit", "add"):
            return True
        hit = self._field_hit(point) or (self._note_hit(point) if self.tool == "edit" else None)
        c = self.canvas
        if hit is not None:
            if self.hover_line is not None:
                self._set_hover(None)
            c.delete("fieldhover")
            x0, y0, x1, y1 = self._screen_rect(hit["rect"])
            c.create_rectangle(x0 - 2, y0 - 2, x1 + 2, y1 + 2, outline=HOVER, width=2, tags="fieldhover")
            c.configure(cursor="hand2")
            self._field_hover = True
            return True
        if self._field_hover:
            self._field_hover = False
            c.delete("fieldhover")
            c.configure(cursor=self._idle_cursor())
        return False

    # ------------------------------------------------------------------
    # Keeping the tabs up to date
    # ------------------------------------------------------------------
    def _tool_render(self):
        """After the page was drawn: fields, comments, thumbnails, ink."""
        self._field_hover = False
        self._ghost = None                     # the drawing was cleared
        if self.engine:
            try:
                self._page_fields = tools.fields(self.engine, self.pno)
            except Exception:
                self._page_fields = []
            try:
                self._page_annots = tools.list_annots(self.engine, self.pno)
            except Exception:
                self._page_annots = []
        else:
            self._page_fields, self._page_annots = [], []
        self._draw_fields()
        self._fill_comments()
        self._update_field_info()
        self._sync_thumbs()
        self._draw_pending_ink()
        if self.engine:
            self.canvas.configure(cursor=self._tool_cursor())
            if self.tool == "sign":
                self._ghost_at_pointer()

    def _tool_controls(self, has: bool):
        if not has:
            self.tool = "edit"
            for v in self._tool_vars.values():
                v.set(False)
            self._tool_vars["edit"].set(True)
        widgets = [*self.page_btns, *self.comment_btns, self.b_sign, self.b_date, *self.mark_btns,
                   *getattr(self, "object_btns", [])]
        for w in widgets:
            w.state(["!disabled"] if has else ["disabled"])
        self._comment_buttons()
