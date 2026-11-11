"""Window of PDF Text Editor.

Open a PDF, click any line of text to edit it in place, use Find & Replace
for many changes at once, or "Add text" to write new lines in the look of the
text around them, then save the result as a new PDF. All editing is
done by the engine, which keeps text as real (vector) PDF text. Scanned pages
are read first with text recognition (scan.py), after which their words can be
edited the same way.
"""
from __future__ import annotations

import ctypes
import faulthandler
import logging
import logging.handlers
import math
import os
import re
import sys
import tempfile
import threading
import zlib
import time
import traceback
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass
from tkinter import filedialog, messagebox, simpledialog, ttk

import pymupdf

from . import __version__, native_edit, safeio, scan, ui
from .extras import ExtraTools
from .engine import EditError, Line, PdfTextEngine, is_rtl_char, normalize
from .panels import ToolPanels, data_dir

APP_NAME = "PDF Text Editor"
RECOVERY_DELAY_MS = 20_000    # write a recovery copy this long after the last change

log = logging.getLogger("pdf_text_editor")


def log_exception(what: str, exc, value, tb):
    """Log where an error happened and its type. The message is left out on
    purpose: it can contain file names or document text."""
    frames = "".join(traceback.format_tb(tb)) if tb else ""
    log.error("%s: %s\n%s", what, getattr(exc, "__name__", exc), frames)


def setup_logging():
    """Local log files under the data folder: app.log (rotated) and crash.log
    (Python-level and native crashes). Nothing is sent anywhere."""
    try:
        folder = os.path.join(data_dir(), "logs")
        os.makedirs(folder, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(os.path.join(folder, "app.log"), maxBytes=1_000_000,
                                                       backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        crash = open(os.path.join(folder, "crash.log"), "a", encoding="utf-8")
        faulthandler.enable(crash)

        def hook(exc, value, tb):
            log_exception("unhandled error", exc, value, tb)
            sys.__excepthook__(exc, value, tb)
        sys.excepthook = hook
        threading.excepthook = lambda a: log_exception(f"error in thread {a.thread.name if a.thread else ''}",
                                                       a.exc_type, a.exc_value, a.exc_traceback)
        log.info("start %s %s; Python %s; PyMuPDF %s; Windows %s", APP_NAME, __version__,
                 sys.version.split()[0], pymupdf.VersionBind, sys.getwindowsversion().build
                 if hasattr(sys, "getwindowsversion") else "-")
    except Exception:
        pass


def bench_mark(name: str, root=None):
    """Timing hook for the benchmark (only when PDF_TEXT_EDITOR_BENCH names a file):
    writes when a stage became visible; "page" also closes the window."""
    out = os.environ.get("PDF_TEXT_EDITOR_BENCH")
    if not out:
        return

    def write():
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"{name} {time.time():.4f}\n")
        if name == "page" and root is not None and os.environ.get("PDF_TEXT_EDITOR_BENCH_QUIT"):
            root.after(10, root.destroy)
    if root is None:
        write()
    else:
        root.update_idletasks()
        root.after_idle(write)
MARGIN = 18
VIEW_BG = ui.CANVAS
HOVER = ui.ACCENT
MATCH = "#f9ab00"
CURRENT = "#d93025"
MIN_ZOOM, MAX_ZOOM = 0.1, 5.0
MAX_PIXELS = 30_000_000       # cap on the rendered page size
MAX_UNDO = 30
UNDO_BYTES = 256 * 2**20      # total size of the (compressed) undo snapshots kept in memory


def pack(snapshot: bytes) -> bytes:
    """Undo steps are kept compressed when that pays off. Text-heavy PDFs shrink
    to about a quarter; scans (already-compressed images) do not shrink and would
    only cost time, so a few samples decide first. The first byte says which."""
    n = len(snapshot)
    if n > 3 * 2**20:
        step = 2**18
        sample = b"".join(snapshot[o:o + step] for o in (0, n // 2, n - step))
        if len(zlib.compress(sample, 1)) > 0.8 * len(sample):
            return b"R" + snapshot
    return b"Z" + zlib.compress(snapshot, 1)


def unpack(packed: bytes) -> bytes:
    return zlib.decompress(packed[1:]) if packed[:1] == b"Z" else packed[1:]


def resource_path(name: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


@dataclass
class InlineEditor:
    line: Line | None                        # the line edited; when adding, the one whose look is copied
    box: tk.Entry | native_edit.NativeEdit   # right-to-left lines use Windows' own edit box
    item: int
    adding: tuple | None = None              # (page, point) where new text is being added

    @property
    def native(self) -> bool:
        return isinstance(self.box, native_edit.NativeEdit)


class App(ToolPanels, ExtraTools):
    def __init__(self, root: tk.Tk, path: str | None = None):
        self.root = root
        self.engine: PdfTextEngine | None = None
        self.path: str | None = None        # file that was opened
        self.save_path: str | None = None   # where Save writes; None until "Save As"
        self.pno = 0
        self.zoom = 1.0
        self.fit_width = True
        self.mat = pymupdf.Matrix()         # unrotated page coords -> image pixels
        self.ox = self.oy = 0               # image position on the canvas
        self.photo = None
        self.undo_stack: list = []          # (packed snapshot, version)
        self.redo_stack: list = []
        self.version = self.saved_version = self._last_version = 0
        self.matches: list = []
        self.current = -1
        self._last_search = None            # (pattern, pages) to refresh results after edits
        self.hover_line = None
        self.editor: InlineEditor | None = None
        self._resize_job = None
        self._stamp = None                  # how save_path looked on disk after our last write
        self._signed: list = []             # signature fields with a signature in the open PDF
        self._signed_ok = False             # the user agreed to edit the signed PDF anyway
        self._recovery = safeio.Recovery(data_dir())
        self._rec_job = None
        self._rec_lock = threading.Lock()
        self._rec_gen = 0                   # bumps whenever older recovery writes become stale
        self._preview_job = None
        self._ocr_offered: set = set()      # scanned pages already offered for recognition
        self.add_var = tk.BooleanVar(value=False)   # "Add text" mode: a click writes new text
        self._init_tools()
        self.dpi = root.winfo_fpixels("1i")
        self._build_ui()
        self._bind_keys()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.update_title()
        self.update_controls()
        self.set_status("Open a PDF file to start (Ctrl+O).")
        root.after(100, lambda: self._startup(path))

    def px(self, n: float) -> int:
        """Convert 96-DPI design pixels to screen pixels."""
        return int(round(n * self.dpi / 96))

    MODES = (("file", "File"), ("edit", "Edit"), ("annotate", "Annotate"), ("pages", "Pages"),
             ("forms", "Forms"), ("tools", "Tools"))

    def _build_ui(self):
        root = self.root
        px = self.px
        self.theme = th = ui.Theme(root, self.dpi / 96)
        self.mode_var = tk.StringVar(value="edit")
        self._side_buttons: list = []        # (widget, text or None for a group name) in the left panel
        self._compact = None
        self._search_placeholder = False

        def icon_only(code, color=ui.TEXT, size=16):
            return {"image": th.icon_spec(code, color, size), "compound": "image" if th.has_icons else "text"}

        # ---- header: the document's actions ---------------------------------
        bar = self.toolbar = ttk.Frame(root, style="Header.TFrame", padding=(px(12), px(8), px(12), px(8)))
        bar.pack(side="top", fill="x")
        logo = ttk.Label(bar, image=th.badge(28) or "")
        self.app_name_label = ttk.Label(bar, text=APP_NAME, style="AppName.TLabel")
        self.b_open = ui.tip(ttk.Button(bar, text="Open", image=th.icon_spec(ui.I.OPEN), compound="left",
                                        command=self.open_dialog), "Open a PDF (Ctrl+O)")
        self.b_undo = ui.tip(ttk.Button(bar, text="Undo", style="Tool.TButton", command=self.undo,
                                        **icon_only(ui.I.UNDO)), "Undo (Ctrl+Z)")
        self.b_redo = ui.tip(ttk.Button(bar, text="Redo", style="Tool.TButton", command=self.redo,
                                        **icon_only(ui.I.REDO)), "Redo (Ctrl+Y)")
        self.file_label = ttk.Label(bar, text="", style="FileName.TLabel")
        self.save_chip = ttk.Label(bar, text="", style="ChipNone.TLabel")
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(bar, textvariable=self.search_var, width=24, style="Search.TEntry")
        self.search_entry.bind("<FocusIn>", lambda e: self._search_hint(False))
        self.search_entry.bind("<FocusOut>", lambda e: self._search_hint(True))
        self.search_entry.bind("<Return>", lambda e: self._search_from_header())
        self.search_entry.bind("<Escape>", lambda e: (self.canvas.focus_set(), "break")[1])
        self._search_hint(True)
        ui.tip(self.search_entry, "Find text in this PDF and press Enter (Ctrl+F opens Find & Replace)")
        seps = [ttk.Separator(bar, orient="vertical") for _ in range(2)]
        self.b_save_as = ui.tip(ttk.Button(bar, text="Save as…", image=th.icon_spec(ui.I.SAVE_AS),
                                           compound="left", command=self.save_as),
                                "Save a copy under a new name (Ctrl+Shift+S)")
        self.b_save = ui.tip(ttk.Button(bar, text="Save PDF", style="Primary.TButton",
                                        image=th.icon_spec(ui.I.SAVE, "#ffffff", disabled="#ffffff"),
                                        compound="left", command=self.save), "Save the PDF (Ctrl+S)")
        # packed right to left first, so a narrow window squeezes the file name, not the buttons
        self.b_save.pack(side="right")
        self.b_save_as.pack(side="right", padx=(0, px(8)))
        self.search_entry.pack(side="right", padx=(px(8), px(12)))
        logo.pack(side="left")
        self.app_name_label.pack(side="left", padx=(px(8), px(16)))
        self.b_open.pack(side="left")
        seps[0].pack(side="left", fill="y", padx=px(10), pady=px(4))
        self.b_undo.pack(side="left")
        self.b_redo.pack(side="left", padx=(px(2), 0))
        seps[1].pack(side="left", fill="y", padx=px(10), pady=px(4))
        self.file_label.pack(side="left")
        self.save_chip.pack(side="left", padx=(px(8), 0))
        tk.Frame(root, height=1, background=ui.BORDER).pack(side="top", fill="x")

        # ---- mode bar: Edit, Annotate, Pages, Convert, Review ---------------
        modes = ttk.Frame(root, style="Chrome.TFrame", padding=(px(8), 0))
        modes.pack(side="top", fill="x")
        self.mode_btns = {}
        for i, (key, text) in enumerate(self.MODES):
            b = ttk.Radiobutton(modes, text=text, value=key, variable=self.mode_var, style="Mode.TRadiobutton",
                                command=lambda k=key: self.set_mode(k))
            b.pack(side="left")
            ui.tip(b, f"{text} tools (Ctrl+{i + 1})")
            self.mode_btns[key] = b
        self.b_right_panel = ui.tip(ttk.Button(modes, text="Panel", style="Chrome.Tool.TButton",
                                               command=self.toggle_panel, **icon_only(ui.I.PANEL_R, ui.MUTED)),
                                    "Show or hide the properties panel (F4)")
        self.b_left_panel = ui.tip(ttk.Button(modes, text="Tools", style="Chrome.Tool.TButton",
                                              command=self.toggle_tools, **icon_only(ui.I.PANEL_L, ui.MUTED)),
                                   "Show or hide the tools (F2)")
        self.b_right_panel.pack(side="right", pady=px(3))
        self.b_left_panel.pack(side="right", pady=px(3))
        tk.Frame(root, height=1, background=ui.BORDER).pack(side="top", fill="x")

        # ---- bottom bar: status, pages, zoom ---------------------------------
        bottom = self.bottom_bar = ttk.Frame(root, style="Chrome.TFrame", padding=(0, px(2), px(8), px(2)))
        bottom.pack(side="bottom", fill="x")
        tk.Frame(root, height=1, background=ui.BORDER).pack(side="bottom", fill="x")

        def tool(code, text, command, tiptext):
            b = ttk.Button(bottom, text=text, style="Chrome.Tool.TButton", command=command,
                           **icon_only(code, ui.TEXT, 14))
            ui.tip(b, tiptext)
            return b

        self.b_fit_page = tool(ui.I.FIT_PAGE, "Page", self.set_fit_page, "Fit the whole page (Ctrl+9)")
        self.b_fit = tool(ui.I.FIT_WIDTH, "Fit width", self.set_fit_width, "Fit the page width (Ctrl+0)")
        self.b_zoom_in = tool(ui.I.ZOOM_IN, "+", lambda: self.zoom_by(1.25), "Zoom in (Ctrl++)")
        self.zoom_label = ttk.Label(bottom, width=6, style="Zoom.TLabel")
        self.b_zoom_out = tool(ui.I.ZOOM_OUT, "−", lambda: self.zoom_by(1 / 1.25), "Zoom out (Ctrl+−)")
        self.b_next = tool(ui.I.NEXT, "▶", self.next_page, "Next page (Page Down)")
        self.page_total = ttk.Label(bottom, text="/ 0", style="Chrome.TLabel")
        self.page_var = tk.StringVar()
        self.page_entry = ttk.Entry(bottom, width=4, justify="center", textvariable=self.page_var)
        self.page_entry.bind("<Return>", self._goto_entered_page)
        ui.tip(self.page_entry, "Type a page number and press Enter")
        self.b_prev = tool(ui.I.PREV, "◀", self.prev_page, "Previous page (Page Up)")
        for w in (self.b_fit_page, self.b_fit, self.b_zoom_in, self.zoom_label, self.b_zoom_out):
            w.pack(side="right")
        ttk.Separator(bottom, orient="vertical").pack(side="right", fill="y", padx=px(8), pady=px(4))
        self.b_next.pack(side="right")
        self.page_total.pack(side="right", padx=px(4))
        self.page_entry.pack(side="right")
        self.b_prev.pack(side="right", padx=(0, px(4)))
        self.status = ttk.Label(bottom, style="Status.TLabel", anchor="w")
        self.status.pack(side="left", fill="x", expand=True)

        # ---- body: tools on the left, the page, properties on the right -----
        body = ttk.Frame(root, style="Chrome.TFrame")
        body.pack(side="top", fill="both", expand=True)
        self.side = ttk.Frame(body, style="Side.TFrame", width=px(212))
        self.side.pack(side="left", fill="y")
        self.side.pack_propagate(False)
        self.side_line = tk.Frame(body, width=1, background=ui.BORDER)
        self.side_line.pack(side="left", fill="y")
        self.side_visible = True
        self._side_frames = {key: ttk.Frame(self.side, style="Side.TFrame", padding=(px(8), px(2)))
                             for key, _ in self.MODES}

        self.panes = ttk.PanedWindow(body, orient="horizontal")
        self.panes.pack(side="left", fill="both", expand=True)

        view = ttk.Frame(self.panes, style="Canvas.TFrame")
        self.canvas = c = tk.Canvas(view, bg=ui.CANVAS, highlightthickness=0, bd=0,
                                    xscrollincrement=px(20), yscrollincrement=px(20))
        ys = ttk.Scrollbar(view, orient="vertical", command=c.yview)
        xs = ttk.Scrollbar(view, orient="horizontal", command=c.xview)
        c.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        c.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        view.rowconfigure(0, weight=1)
        view.columnconfigure(0, weight=1)
        self.panes.add(view, weight=1)

        self.panel = ttk.Frame(self.panes, style="Panel.TFrame")
        head = ttk.Frame(self.panel, style="Panel.TFrame", padding=(px(14), px(10), px(8), px(2)))
        head.pack(side="top", fill="x")
        self.panel_title = ttk.Label(head, text="", style="Title.TLabel")
        self.panel_title.pack(side="left")
        ui.tip(ttk.Button(head, text="×", style="Tool.TButton", command=self.toggle_panel,
                          **icon_only(ui.I.CLOSE, ui.MUTED, 12)), "Hide the panel (F4)").pack(side="right")
        nb = self._build_tabs(self.panel)
        nb.configure(style="Props.TNotebook")
        nb.pack(side="top", fill="both", expand=True)
        nb.bind("<<NotebookTabChanged>>", lambda e: self._tab_changed(), add="+")
        self.panes.add(self.panel, weight=0)
        self.panel_visible = True

        self._build_side()
        self.set_mode("edit", show_tab=False)
        self._tab_changed()

        c.bind("<Configure>", self._on_canvas_resize)
        c.bind("<Motion>", self._on_motion)
        c.bind("<Leave>", self._on_leave)
        c.bind("<Button-1>", self._on_click)
        c.bind("<B1-Motion>", self._on_drag)
        c.bind("<ButtonRelease-1>", self._on_release)
        c.bind("<MouseWheel>", self._on_wheel)
        c.bind("<ButtonPress-2>", lambda e: c.scan_mark(e.x, e.y))           # middle button: move the page
        c.bind("<B2-Motion>", lambda e: c.scan_dragto(e.x, e.y, gain=1))
        root.bind("<Configure>", self._on_root_resize, add="+")

    # ---- the left panel ------------------------------------------------------
    def _side_group(self, mode, title):
        lab = ttk.Label(self._side_frames[mode], text=title.upper(), style="Group.TLabel")
        lab.pack(side="top", fill="x")
        self._side_buttons.append((lab, None))
        return lab

    def _side_pack(self, b, code):
        text = b.cget("text")
        b.configure(image=self.theme.icon_spec(code, ui.MUTED, 16, selected=ui.ACCENT), compound="left")
        b.pack(side="top", fill="x", pady=(0, self.px(1)))
        self._side_buttons.append((b, text))
        ui.tip(b, text)
        return b

    def _side_button(self, mode, text, code, command):
        return self._side_pack(ttk.Button(self._side_frames[mode], text=text, style="Side.TButton",
                                          command=command), code)

    def _build_side(self):
        """Tools grouped by task, one list per mode. The Pages and Annotate
        buttons are made with their tabs (panels.py) in these lists."""
        I = ui.I
        # Edit: text editing is the main work
        self._side_group("edit", "Text")
        self.b_edit_tool = self._toolbutton(self._side_frames["edit"], "Edit text", "edit",
                                            style="Side.TCheckbutton")
        self._side_pack(self.b_edit_tool, I.EDIT)
        self.b_add = ttk.Checkbutton(self._side_frames["edit"], text="Add text", style="Side.TCheckbutton",
                                     variable=self.add_var, command=lambda: self.set_add_mode(self.add_var.get()))
        self._side_pack(self.b_add, I.ADD)
        self.b_block = self._side_pack(self._toolbutton(self._side_frames["edit"], "Add text block", "block",
                                                        style="Side.TCheckbutton"), I.ADD)
        self._side_button("edit", "Find & replace", I.FIND, lambda: self.show_panel(self.find_entry))
        self._side_button("edit", "Text properties", I.FONT, lambda: self.show_tab(self.tab_format))
        self._side_group("edit", "Objects")
        tb = self._toolbutton
        self.b_image = self._side_pack(tb(self._side_frames["edit"], "Add image", "image",
                                          style="Side.TCheckbutton"), I.IMAGE)
        self.b_redact = self._side_pack(tb(self._side_frames["edit"], "Redact area", "redact",
                                           style="Side.TCheckbutton"), I.REDACT)
        self._side_group("edit", "Scanned pages")
        self.b_ocr = self._side_button("edit", "Recognize text…", I.OCR, self.recognize_dialog)
        # Annotate
        self._side_group("annotate", "Mark up")
        for b, code in zip(self.comment_btns, (I.HIGHLIGHT, I.UNDERLINE, I.STRIKE, I.NOTE, I.DRAW)):
            self._side_pack(b, code)
        self._side_group("annotate", "Shapes")
        self.shape_btns = [self._side_pack(tb(self._side_frames["annotate"], text, name, style="Side.TCheckbutton"),
                                           code)
                           for text, name, code in (("Rectangle", "rect", I.RECT), ("Ellipse", "ellipse", I.ELLIPSE),
                                                    ("Line", "line", I.LINE), ("Arrow", "arrow", I.ARROW))]
        self._side_group("annotate", "Comments")
        self._side_button("annotate", "Comments & colors", I.COMMENT, lambda: self.show_tab(self.tab_comment))
        # Pages
        pb = self.page_btns
        self._side_group("pages", "Arrange")
        for b, code in zip(pb[:4], (I.ROTATE_L, I.ROTATE_R, I.UP, I.DOWN)):
            self._side_pack(b, code)
        self._side_group("pages", "Insert")
        self._side_pack(pb[4], I.BLANK)
        self._side_pack(pb[6], I.INSERT_FILE)
        self._side_group("pages", "Take out")
        self._side_pack(pb[7], I.EXTRACT)
        self._side_pack(pb[5], I.DELETE)
        self._side_group("pages", "Crop")
        self.b_crop = self._side_pack(tb(self._side_frames["pages"], "Crop pages", "crop",
                                         style="Side.TCheckbutton"), I.CROP)
        self.b_uncrop = self._side_button("pages", "Remove crop", I.UNCROP, self.pages_uncrop)
        self._side_group("pages", "View")
        self._side_button("pages", "Page thumbnails", I.PAGES, lambda: self.show_tab(self.tab_pages))
        # File, Forms and Tools (extras.py)
        self._build_side_extras()
        self.object_btns = [self.b_block, self.b_image, self.b_redact, *self.shape_btns, self.b_crop, self.b_uncrop,
                            self.b_redact_review]

    def set_mode(self, mode: str, show_tab: bool = True):
        """Show one mode's tools on the left (Ctrl+1 to Ctrl+5) and, unless
        a tab of that mode is showing already, its properties tab."""
        self.mode_var.set(mode)
        for key, f in self._side_frames.items():
            if key == mode:
                f.pack(side="top", fill="both", expand=True)
            else:
                f.pack_forget()
        if show_tab:
            tab = {"edit": self.tab_format, "annotate": self.tab_comment, "pages": self.tab_pages,
                   "forms": self.tab_sign}.get(mode)
            if tab is not None and self._tab_modes().get(self.tabs.select()) != mode:
                self.show_tab(tab)

    def _tab_modes(self) -> dict:
        return {str(self.tab_find): "edit", str(self.tab_format): "edit", str(self.tab_pages): "pages",
                str(self.tab_comment): "annotate", str(self.tab_sign): "forms"}

    def _tab_changed(self):
        cur = self.tabs.select()
        titles = {str(self.tab_find): "Find & Replace", str(self.tab_format): "Text properties",
                  str(self.tab_pages): "Pages", str(self.tab_comment): "Comments & markup",
                  str(self.tab_sign): "Fill & Sign"}
        self.panel_title.configure(text=titles.get(cur, ""))
        mode = self._tab_modes().get(cur)
        if mode and mode != self.mode_var.get() and self.panel_visible:
            self.set_mode(mode, show_tab=False)

    def toggle_tools(self):
        if self.side_visible:
            self.side.pack_forget()
            self.side_line.pack_forget()
        else:
            self.side.pack(side="left", fill="y", before=self.panes)
            self.side_line.pack(side="left", fill="y", before=self.panes)
        self.side_visible = not self.side_visible

    def _on_root_resize(self, ev):
        """Below 1100 (design) pixels the left panel shows icons only."""
        if ev.widget is not self.root:
            return
        compact = ev.width < 1100 * self.dpi / 96 and self.theme.has_icons
        if compact == self._compact:
            return
        self._compact = compact
        self.side.configure(width=self.px(52 if compact else 212))
        for w, text in self._side_buttons:
            w.pack_forget()
        for w, text in self._side_buttons:
            if text is None:
                if not compact:
                    w.pack(side="top", fill="x")
                continue
            w.configure(compound="image" if compact else "left")
            w.pack(side="top", fill="x", pady=(0, self.px(1)))
        if compact:
            for f in self._side_frames.values():
                f.configure(padding=(self.px(6), self.px(8)))
        else:
            for f in self._side_frames.values():
                f.configure(padding=(self.px(8), self.px(2)))

    def _search_hint(self, show: bool):
        e = self.search_entry
        if show and not self.search_var.get():
            self._search_placeholder = True
            self.search_var.set("Find text…")
            e.configure(foreground=ui.HINT)
        elif not show and self._search_placeholder:
            self._search_placeholder = False
            self.search_var.set("")
            e.configure(foreground=ui.TEXT)

    def _search_from_header(self):
        text = "" if self._search_placeholder else self.search_var.get()
        if text.strip() and self.engine:
            self.find_var.set(text)
            self.show_tab(self.tab_find)
            self.find_all()
        return "break"

    def set_fit_page(self):
        if not self.engine:
            return
        self.commit_edit()
        self.fit_width = False
        c = self.canvas
        r = self.engine.doc[self.pno].rect
        cw, ch = max(c.winfo_width(), 1), max(c.winfo_height(), 1)
        zw = (cw - 2 * MARGIN) / r.width * 72 / self.dpi
        zh = (ch - 2 * MARGIN) / r.height * 72 / self.dpi
        self.zoom = max(MIN_ZOOM, min(zw, zh))
        self.render()
        self.canvas.yview_moveto(0)

    def _build_panel(self, parent):
        f = ttk.Frame(parent, padding=(self.px(10), self.px(8)))
        ttk.Label(f, text="Find", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.find_var = tk.StringVar()
        self.find_entry = ttk.Entry(f, textvariable=self.find_var, width=36)
        self.find_entry.grid(row=1, column=0, sticky="ew", pady=(2, 8))
        ttk.Label(f, text="Replace with", style="Section.TLabel").grid(row=2, column=0, sticky="w")
        self.repl_var = tk.StringVar()
        self.repl_entry = ttk.Entry(f, textvariable=self.repl_var, width=36)
        self.repl_entry.grid(row=3, column=0, sticky="ew", pady=(2, 8))

        self.match_case = tk.BooleanVar()
        self.whole_word = tk.BooleanVar()
        self.use_regex = tk.BooleanVar()
        self.this_page = tk.BooleanVar()
        self.squeeze = tk.BooleanVar(value=True)
        options = [("Match case", self.match_case),
                   ("Whole words only", self.whole_word),
                   ("Regular expression", self.use_regex),
                   ("Current page only", self.this_page),
                   ("Fit longer text into its space", self.squeeze)]
        for i, (text, var) in enumerate(options):
            ttk.Checkbutton(f, text=text, variable=var).grid(row=4 + i, column=0, sticky="w")

        buttons = ttk.Frame(f)
        buttons.grid(row=9, column=0, sticky="ew", pady=(self.px(10), self.px(6)))
        self.b_find = ttk.Button(buttons, text="Find all", command=self.find_all, style="Primary.TButton")
        self.b_replace = ttk.Button(buttons, text="Replace", command=self.replace_selected)
        self.b_replace_all = ttk.Button(buttons, text="Replace all", command=self.replace_all)
        for i, b in enumerate((self.b_find, self.b_replace, self.b_replace_all)):
            b.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else self.px(4), 0))
            buttons.columnconfigure(i, weight=1)

        self.result_label = ttk.Label(f, text="")
        self.result_label.grid(row=10, column=0, sticky="w")
        box = ttk.Frame(f)
        box.grid(row=11, column=0, sticky="nsew", pady=(self.px(4), 0))
        self.tree = ttk.Treeview(box, columns=("page", "text"), show="headings", selectmode="extended")
        self.tree.heading("page", text="Page")
        self.tree.heading("text", text="Text")
        self.tree.column("page", width=self.px(48), stretch=False, anchor="center")
        self.tree.column("text", width=self.px(250))
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_result_select)

        ttk.Label(f, style="Hint.TLabel", wraplength=self.px(290), justify="left",
                  text="Tip: click any text on the page to edit it directly. "
                       "Enter applies the change, Esc cancels. To write new text, "
                       "press “Add text” (Ctrl+T) and click where it should go.").grid(row=12, column=0, sticky="ew",
                                                                     pady=(self.px(8), 0))
        f.columnconfigure(0, weight=1)
        f.rowconfigure(11, weight=1)
        self.find_entry.bind("<Return>", lambda e: self.find_all())
        self.repl_entry.bind("<Return>", lambda e: self.find_all())
        return f

    def _bind_keys(self):
        def command(fn, in_entries=True):
            def handler(event):
                if not in_entries and isinstance(event.widget, (tk.Entry, ttk.Entry)):
                    return None
                fn()
                return "break"
            return handler

        r = self.root
        r.bind("<Control-o>", command(self.open_dialog))
        r.bind("<Control-s>", command(self.save))
        r.bind("<Control-S>", command(self.save_as))
        r.bind("<Control-z>", command(self.undo, False))
        r.bind("<Control-y>", command(self.redo, False))
        r.bind("<Control-Z>", command(self.redo, False))
        r.bind("<Control-f>", command(lambda: self.show_panel(self.find_entry)))
        r.bind("<F3>", command(self.next_match))
        r.bind("<Shift-F3>", command(self.prev_match))
        r.bind("<Prior>", command(self.prev_page, False))
        r.bind("<Next>", command(self.next_page, False))
        r.bind("<Control-plus>", command(lambda: self.zoom_by(1.25)))
        r.bind("<Control-equal>", command(lambda: self.zoom_by(1.25)))
        r.bind("<Control-minus>", command(lambda: self.zoom_by(1 / 1.25)))
        r.bind("<Control-0>", command(self.set_fit_width))
        r.bind("<Control-9>", command(self.set_fit_page))
        for i, (key, _text) in enumerate(self.MODES):
            r.bind(f"<Control-Key-{i + 1}>", command(lambda k=key: self.set_mode(k)))
        r.bind("<F4>", command(self.toggle_panel))
        r.bind("<F2>", command(self.toggle_tools))
        r.bind("<Control-e>", command(self.export_pages_dialog))
        r.bind("<Control-p>", command(self.print_dialog))
        r.bind("<Control-t>", command(lambda: self.set_add_mode(not self.add_var.get()), False))
        r.bind("<Escape>", command(self._escape, False))
        # Entries treat Ctrl+H as Backspace, so catch it before their class binding.
        replace = command(lambda: self.show_panel(self.repl_entry))
        r.bind("<Control-h>", replace)
        for e in (self.find_entry, self.repl_entry, self.page_entry, self.search_entry):
            e.bind("<Control-h>", replace)
        r.bind_all("<ButtonPress>", self._on_any_press, add="+")

    def _on_any_press(self, ev):
        """While Windows' own edit box has the keyboard, Tk believes the app
        lost the focus and only notes a clicked widget's request for it
        (an entry, a button): grant that request."""
        ed = self.editor
        if ed and ed.native and ev.widget is not self.canvas and self.root.focus_lastfor() is ev.widget:
            ev.widget.focus_force()

    # ------------------------------------------------------------------
    # Status, title, controls
    # ------------------------------------------------------------------
    @property
    def dirty(self) -> bool:
        return self.engine is not None and self.version != self.saved_version

    def display_name(self) -> str:
        p = self.save_path or self.path
        return os.path.basename(p) if p else ""

    def set_status(self, text: str):
        self.status.configure(text=text)

    def update_title(self):
        name = self.display_name()
        self.root.title(f"{'*' if self.dirty else ''}{name} – {APP_NAME}" if name else APP_NAME)
        if not hasattr(self, "file_label"):
            return
        self.file_label.configure(text=name)
        if not name:
            self.save_chip.configure(text="", style="ChipNone.TLabel")
        elif self.dirty:
            self.save_chip.configure(text="Unsaved changes", style="ChipUnsaved.TLabel")
        else:
            self.save_chip.configure(text="Saved", style="ChipSaved.TLabel")

    def update_controls(self):
        has = self.engine is not None

        def enable(widget, on):
            ui.set_enabled(widget, on)

        for w in (self.b_save, self.b_save_as, self.b_zoom_in, self.b_zoom_out, self.b_fit, self.page_entry,
                  self.b_find, self.b_replace, self.b_replace_all, self.b_ocr, self.b_add, self.b_fit_page,
                  self.search_entry, self.b_edit_tool, *self.extra_btns):
            enable(w, has)
        if not has:
            self.add_var.set(False)
        self._tool_controls(has)
        enable(self.b_undo, has and bool(self.undo_stack))
        enable(self.b_redo, has and bool(self.redo_stack))
        enable(self.b_prev, has and self.pno > 0)
        enable(self.b_next, has and self.pno < self.engine.page_count - 1 if has else False)
        self.page_var.set(str(self.pno + 1) if has else "")
        self.page_total.configure(text=f"/ {self.engine.page_count if has else 0}")
        self.zoom_label.configure(text=f"{round(self.zoom * 100)}%" if has else "")

    def _busy(self, on: bool):
        self.root.configure(cursor="watch" if on else "")
        self.canvas.configure(cursor="watch" if on else self._idle_cursor())
        self.root.update_idletasks()

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------
    def open_dialog(self):
        start = os.path.dirname(self.save_path or self.path or "") or os.path.expanduser("~")
        path = filedialog.askopenfilename(parent=self.root, title="Open PDF", initialdir=start,
                                          filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")])
        if path:
            self.open_file(path)

    def _startup(self, path):
        if not self._offer_recovery() and path:
            self.open_file(path)

    def _offer_recovery(self) -> bool:
        """After a crash: offer the unsaved work left by windows that did not close."""
        try:
            found = safeio.Recovery.orphans(data_dir())
        except Exception:
            log_exception("recovery scan failed", *sys.exc_info())
            return False
        for entry in found:
            when = time.strftime("%d %b %Y at %H:%M", time.localtime(entry.get("time", 0)))
            name = entry.get("name") or "Untitled.pdf"
            answer = messagebox.askyesnocancel(
                APP_NAME, f"{APP_NAME} closed unexpectedly while “{name}” had unsaved changes. "
                f"A recovery copy was kept ({when}).\n\n"
                "Yes: open the recovered changes (you then choose where to save them)\n"
                "No: delete the recovery copy\n"
                "Cancel: ask again next time", parent=self.root)
            if answer is None:
                continue
            if answer is False:
                safeio.Recovery.discard(entry)
                continue
            if self.open_file(entry["pdf_path"], _recovered=entry):
                return True
        return False

    def open_file(self, path: str, _recovered: dict | None = None) -> bool:
        if not self.confirm_discard():
            return False
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Could not read the file:\n{e}", parent=self.root)
            return False
        password, prompt = None, "This PDF is password protected.\nEnter the password to open it:"
        while True:
            try:
                engine = PdfTextEngine(data, password)
                break
            except EditError as e:
                if "password" not in str(e).lower():
                    messagebox.showerror(APP_NAME, str(e), parent=self.root)
                    return False
                password = simpledialog.askstring(APP_NAME, prompt, show="•", parent=self.root)
                if password is None:
                    return False
                prompt = "Wrong password. Try again:"
            except Exception as e:
                log_exception("open failed", *sys.exc_info())
                messagebox.showerror(APP_NAME, f"This file could not be opened as a PDF.\n\n{e}", parent=self.root)
                return False
        self._close_editor()
        old, self.engine = self.engine, engine
        if old is not None:
            old.close()             # release the previous document's memory now
        self._clear_recovery()
        self._signed, self._signed_ok = engine.signatures(), False
        self._stamp = None
        self.path, self.save_path = os.path.abspath(path), None
        self.pno, self.fit_width = 0, True
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.version = self.saved_version = self._last_version = 0
        self._last_search = None
        self._ocr_offered = set()
        self._reset_tools()
        self.matches, self.current = [], -1
        self._fill_results()
        self.update_title()
        self.render()
        self.canvas.yview_moveto(0)
        n = engine.page_count
        if _recovered:
            # show it under its old name, unsaved: the first save asks where to write it
            self.path = _recovered.get("path") or os.path.join(os.path.expanduser("~"),
                                                              _recovered.get("name") or "Recovered.pdf")
            self.version = self._last_version = 1
            self.update_title()
            self._write_recovery()          # this window's own copy, then drop the old one
            safeio.Recovery.discard(_recovered)
            self.set_status(f"Recovered the unsaved changes to {self.display_name()}. "
                            "Save them to keep them (the original file was not changed).")
            log.info("recovered a document after a crash")
            return True
        self.set_status(f"Opened {os.path.basename(path)} ({n} page{'s' if n != 1 else ''}). "
                        "Click any text to edit it, or use Find & Replace.")
        self._remember_recent(self.path)
        bench_mark("page", self.root)
        if engine.repaired:
            messagebox.showwarning(APP_NAME, "This PDF is damaged. It was repaired so it could be opened, "
                                   "but some text, images or pages may be missing or wrong.\n\n"
                                   "Check it before you rely on it. Your original file is not changed "
                                   "unless you save over it.", parent=self.root)
        elif self._signed:
            self.set_status(self.status.cget("text") + "   This PDF is digitally signed: "
                            "editing it will break the signature.")
        self._offer_recognition()
        return True

    def save(self) -> bool:
        if not self.engine:
            return False
        self.commit_edit()
        if self.save_path is None:
            return self.save_as()
        return self._write(self.save_path)

    def save_as(self) -> bool:
        if not self.engine:
            return False
        self.commit_edit()
        current = self.save_path or self.path
        base = os.path.splitext(os.path.basename(current))[0]
        if self.save_path is None and not base.endswith("_edited"):
            base += "_edited"
        path = filedialog.asksaveasfilename(parent=self.root, title="Save PDF as", defaultextension=".pdf",
                                            initialdir=os.path.dirname(current), initialfile=base + ".pdf",
                                            filetypes=[("PDF files", "*.pdf")])
        if not path:
            return False
        if self._write(path):
            self.save_path = os.path.abspath(path)
            self.update_title()
            return True
        return False

    def _write(self, path: str) -> bool:
        same = self.save_path and os.path.normcase(os.path.abspath(path)) == os.path.normcase(self.save_path)
        if same and self._stamp is not None and safeio.stamp(path) != self._stamp:
            if not messagebox.askyesno(APP_NAME, f"“{os.path.basename(path)}” was changed by another program "
                                       "after you last saved it here.\n\nReplace it with your version? "
                                       "(No keeps the other version; you can use Save As instead.)",
                                       icon="warning", parent=self.root):
                self.set_status("Not saved: the file on disk was left as the other program wrote it.")
                return False
        self._busy(True)
        try:
            self.engine.save(path)
        except safeio.SaveError as e:
            self._busy(False)
            log.warning("save failed: %s", type(e.__cause__ or e).__name__)
            messagebox.showerror(APP_NAME, f"{e}\n\nNothing on disk was changed.", parent=self.root)
            return False
        except Exception as e:
            self._busy(False)
            log_exception("save failed", *sys.exc_info())
            messagebox.showerror(APP_NAME, f"Could not save the file. Nothing on disk was changed.\n\n{e}",
                                 parent=self.root)
            return False
        self._busy(False)
        self._stamp = safeio.stamp(path)
        self._clear_recovery()
        self.saved_version = self.version
        self.update_title()
        note = " The copy has no password." if self.engine.password else ""
        self.set_status(f"Saved {path}.{note}")
        return True

    def confirm_discard(self) -> bool:
        self.commit_edit()
        if not self.dirty:
            return True
        answer = messagebox.askyesnocancel(APP_NAME, f"Save your changes to “{self.display_name()}”?",
                                           parent=self.root)
        if answer is None:
            return False
        return self.save() if answer else True

    def on_close(self):
        if self.confirm_discard():
            self._clear_recovery()
            if self.engine:
                self.engine.close()
            log.info("closed normally")
            self.root.destroy()

    # ------------------------------------------------------------------
    # Recovery copies (unsaved work survives a crash or power cut)
    # ------------------------------------------------------------------
    def _schedule_recovery(self):
        if self._rec_job:
            self.root.after_cancel(self._rec_job)
        self._rec_job = self.root.after(RECOVERY_DELAY_MS, self._write_recovery)

    def _write_recovery(self):
        """Copy the unsaved document to the data folder, writing in the background."""
        self._rec_job = None
        if not self.engine or not self.dirty:
            self._clear_recovery()
            return
        if self.engine.password:
            return      # never leave an unprotected copy of a password-protected PDF on disk
        try:
            data = self.engine.snapshot()
        except Exception:
            log_exception("recovery snapshot failed", *sys.exc_info())
            return
        self._rec_gen += 1
        gen = self._rec_gen
        meta = {"path": self.save_path or self.path, "name": self.display_name()}

        def work():
            with self._rec_lock:
                if gen != self._rec_gen:
                    return              # saved or closed meanwhile
                try:
                    self._recovery.write(data, meta)
                except Exception as e:
                    log.warning("recovery copy failed: %s", type(e).__name__)
        threading.Thread(target=work, name="recovery", daemon=True).start()

    def _clear_recovery(self):
        if self._rec_job:
            self.root.after_cancel(self._rec_job)
            self._rec_job = None
        self._rec_gen += 1
        with self._rec_lock:
            self._recovery.clear()

    # ------------------------------------------------------------------
    # Page view
    # ------------------------------------------------------------------
    @property
    def scale(self) -> float:
        return self.zoom * self.dpi / 72

    def render(self):
        self._close_editor()
        c = self.canvas
        c.delete("all")
        self.hover_line = None
        cw, ch = max(c.winfo_width(), 1), max(c.winfo_height(), 1)
        if not self.engine:
            self.photo = None
            self._draw_start(cw, ch)
            c.configure(scrollregion=(0, 0, cw, ch))
            self._tool_render()
            self.update_controls()
            return
        page = self.engine.doc[self.pno]
        if self.fit_width:
            avail = max(100, cw - 2 * MARGIN)
            self.zoom = avail / page.rect.width * 72 / self.dpi
        self.zoom = min(MAX_ZOOM, max(MIN_ZOOM, self.zoom))
        area = page.rect.width * page.rect.height * self.scale ** 2
        if area > MAX_PIXELS:
            self.zoom *= (MAX_PIXELS / area) ** 0.5
        s = self.scale
        pix = page.get_pixmap(matrix=pymupdf.Matrix(s, s), alpha=False)
        self.photo = tk.PhotoImage(master=self.root, data=pix.tobytes("ppm"))
        self.mat = page.rotation_matrix * pymupdf.Matrix(s, s)
        self.ox = max(MARGIN, (cw - pix.width) // 2)
        self.oy = max(MARGIN, (ch - pix.height) // 2)
        for i, col in enumerate(reversed(ui.PAGE_SHADOW)):   # a soft shadow: rings fading outwards
            d = len(ui.PAGE_SHADOW) - i
            c.create_rectangle(self.ox - d + 1, self.oy - d + 2, self.ox + pix.width + d - 1,
                               self.oy + pix.height + d + 1, fill=col, outline="")
        c.create_image(self.ox, self.oy, image=self.photo, anchor="nw")
        c.configure(scrollregion=(0, 0, max(cw, pix.width + 2 * MARGIN), max(ch, pix.height + 2 * MARGIN)))
        self.draw_matches()
        self._tool_render()
        self.update_controls()

    def to_screen(self, rect) -> tuple:
        r = pymupdf.Rect(rect) * self.mat
        return r.x0 + self.ox, r.y0 + self.oy, r.x1 + self.ox, r.y1 + self.oy

    def _event_point(self, ev) -> pymupdf.Point:
        x, y = self.canvas.canvasx(ev.x), self.canvas.canvasy(ev.y)
        return pymupdf.Point(x - self.ox, y - self.oy) * ~self.mat

    def show_page(self, pno: int, top: bool = True):
        if not self.engine:
            return
        pno = max(0, min(self.engine.page_count - 1, pno))
        self.commit_edit()
        self.pno = pno
        self.render()
        self.canvas.yview_moveto(0 if top else 1)

    def prev_page(self):
        if self.engine and self.pno > 0:
            self.show_page(self.pno - 1)

    def next_page(self):
        if self.engine and self.pno < self.engine.page_count - 1:
            self.show_page(self.pno + 1)

    def _goto_entered_page(self, _event=None):
        try:
            self.show_page(int(self.page_var.get()) - 1)
        except ValueError:
            self.update_controls()
        self.canvas.focus_set()

    def zoom_by(self, factor: float):
        if not self.engine:
            return
        self.commit_edit()
        self.fit_width = False
        fx, fy = self.canvas.xview()[0], self.canvas.yview()[0]
        self.zoom *= factor
        self.render()
        self.canvas.xview_moveto(fx)
        self.canvas.yview_moveto(fy)

    def set_fit_width(self):
        if not self.engine:
            return
        self.commit_edit()
        self.fit_width = True
        self.render()

    def _on_canvas_resize(self, _event):
        if self._resize_job:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(120, self._resized)

    def _resized(self):
        self._resize_job = None
        if not self.editor:
            fy = self.canvas.yview()[0]
            self.render()
            self.canvas.yview_moveto(fy)

    def _on_wheel(self, ev):
        if not self.engine:
            return None
        if ev.state & 0x4:  # Ctrl: zoom
            self.zoom_by(1.1 if ev.delta > 0 else 1 / 1.1)
            return "break"
        steps = -int(ev.delta / 120) or (-1 if ev.delta > 0 else 1)
        if ev.state & 0x1:  # Shift: scroll sideways
            self.canvas.xview_scroll(steps * 3, "units")
            return "break"
        top, bottom = self.canvas.yview()
        if steps > 0 and bottom >= 0.999 and self.pno < self.engine.page_count - 1:
            self.show_page(self.pno + 1, top=True)
        elif steps < 0 and top <= 0.001 and self.pno > 0:
            self.show_page(self.pno - 1, top=False)
        else:
            self.canvas.yview_scroll(steps * 3, "units")
        return "break"

    def scroll_to(self, rect):
        c = self.canvas
        x0, y0, x1, y1 = self.to_screen(rect)
        _, _, width, height = (float(v) for v in str(c.cget("scrollregion")).split())
        vw, vh = c.winfo_width(), c.winfo_height()
        top, left = c.canvasy(0), c.canvasx(0)
        if y0 < top + 20 or y1 > top + vh - 20:
            c.yview_moveto(max(0.0, ((y0 + y1) / 2 - vh / 2) / height))
        if x0 < left + 20 or x1 > left + vw - 20:
            c.xview_moveto(max(0.0, ((x0 + x1) / 2 - vw / 2) / width))

    # ------------------------------------------------------------------
    # Editing text in place
    # ------------------------------------------------------------------
    def _on_motion(self, ev):
        if self.engine and not self.editor:
            point = self._event_point(ev)
            if self._tool_motion(point):
                return
            self._set_hover(self.engine.line_at(self.pno, point))

    def _on_leave(self, _event=None):
        if not self.engine:
            return
        self._set_hover(None)
        if not self._drag:
            self._hide_ghost()

    def _set_hover(self, line):
        if line is self.hover_line:
            return
        self.hover_line = line
        c = self.canvas
        c.delete("hover")
        if line is None:
            c.configure(cursor=self._idle_cursor())
            return
        x0, y0, x1, y1 = self.to_screen(line.bbox)
        c.create_rectangle(x0 - 3, y0 - 2, x1 + 3, y1 + 2, outline=HOVER, width=1, tags="hover")
        c.configure(cursor="xterm")

    def _on_click(self, ev):
        self.canvas.focus_set()
        if not self.engine:
            self._start_click(ev)
            return
        point = self._event_point(ev)
        if self._tool_press(point):
            return
        self.commit_edit()
        line = self.engine.line_at(self.pno, point)
        if line is not None:
            self.begin_edit(line, point)
        elif self.add_var.get():
            self.begin_add(point)
        elif self.pno not in self._ocr_offered and scan.scanned_pages(self.engine.doc, [self.pno]):
            self._ocr_offered.add(self.pno)
            if messagebox.askyesno(APP_NAME, "This page is a scanned picture, so its words can't be edited yet.\n\n"
                                   "Recognize the text on it now? After that you can click any word "
                                   "to change it.", parent=self.root):
                self.recognize_dialog("page")
            else:
                self.set_status("Scanned pages can be read later with “Recognize text…” in the toolbar.")

    def begin_edit(self, line: Line, point=None):
        self._close_editor()
        self._set_hover(None)
        c = self.canvas
        counts: dict = {}
        for ch in line.chars:
            counts[ch.span] = counts.get(ch.span, 0) + 1
        style = line.spans[max(counts, key=counts.get)]
        x0, y0, x1, y1 = self.to_screen(line.bbox)
        box, window, font = self._make_box(line.text, style, style.size, line.rtl, x1 - x0)
        h = font.metrics("linespace") + 2 * self.px(4)
        w = self._editor_width(font, line.text, x1 - x0)
        m = pymupdf.Matrix(self.mat)
        m.e = m.f = 0
        d = pymupdf.Point(line.dir) * m
        if abs(d.y) < 1e-3 * abs(d.x) and d.x > 0:   # reads left-to-right on screen: edit in place
            yc = (y0 + y1) / 2
            if line.rtl:
                item = c.create_window(x1 + self.px(6), yc, anchor="e", window=window, width=w, height=h)
            else:
                item = c.create_window(x0 - self.px(6), yc, anchor="w", window=window, width=w, height=h)
        else:                                          # rotated text: edit just below it
            item = c.create_window(x0, y1 + self.px(6), anchor="nw", window=window, width=w, height=h)
        c.create_rectangle(x0 - 3, y0 - 2, x1 + 3, y1 + 2, outline=HOVER, width=1, tags="editing")
        self.editor = InlineEditor(line, box, item)
        box.focus_set()
        index = len(line.text) if point is None else self._char_index(line, point)
        if self.editor.native:
            box.set_cursor(index)
        elif line.rtl:
            box.icursor("end")   # Tk can't place the cursor inside right-to-left text
        else:
            box.icursor(index)
        self.editor.font = font
        self._fmt_load(self.engine.line_format(line))
        self._update_font_preview()

    def _make_box(self, text: str, style, size_pt: float, rtl: bool, min_width: float):
        """The box to type in, over the canvas: (box, its window, its font),
        in about the look and size of the text it edits, at least
        `min_width` wide and growing with the text typed."""
        c = self.canvas
        size = max(self.px(12), min(self.px(48), round(size_pt * self.scale)))
        family = ("Consolas" if style and style.mono else "Times New Roman" if style and style.serif
                  else "Segoe UI")
        bold, italic = bool(style and style.bold), bool(style and style.italic)
        font = tkfont.Font(family=family, size=-size, weight="bold" if bold else "normal",
                           slant="italic" if italic else "roman")

        def grow(new):
            ed = self.editor
            if ed and ed.box is box:
                c.itemconfigure(ed.item, width=self._editor_width(font, new, min_width))
                self._schedule_font_preview()

        box = None
        if rtl and native_edit.available():
            # Tk's Entry puts the cursor in the wrong place in right-to-left text
            try:
                box = native_edit.NativeEdit(
                    c, text, family=family, size=size, bold=bold, italic=italic, rtl=True,
                    bg="#fffde7", fg="#000000", border=HOVER, border_width=2,
                    line_height=font.metrics("linespace"), on_change=grow,
                    keys={"Return": self.commit_edit, "Escape": self.cancel_edit, "Control-s": self.save,
                          "Control-f": lambda: self.show_panel(self.find_entry),
                          "Control-h": lambda: self.show_panel(self.repl_entry)})
            except OSError:
                box = None
        if box is None:
            var = tk.StringVar(value=text)
            box = tk.Entry(c, textvariable=var, font=font, relief="flat", bd=2, bg="#fffde7", fg="black",
                           insertbackground="black", highlightthickness=2, highlightcolor=HOVER,
                           highlightbackground=HOVER, justify="right" if rtl else "left")
            box.var = var   # keep the variable alive with the entry
            var.trace_add("write", lambda *_: grow(var.get()))

            def apply(_e):
                self.commit_edit()
                return "break"

            def cancel(_e):
                self.cancel_edit()
                return "break"

            box.bind("<Return>", apply)
            box.bind("<KP_Enter>", apply)
            box.bind("<Escape>", cancel)
            box.bind("<Control-h>", lambda e: (self.show_panel(self.repl_entry), "break")[1])
        window = box.widget if isinstance(box, native_edit.NativeEdit) else box
        return box, window, font

    # ------------------------------------------------------------------
    # Adding new text
    # ------------------------------------------------------------------
    def _idle_cursor(self) -> str:
        return self._tool_cursor()

    def set_add_mode(self, on: bool):
        """Turn "Add text" on or off: while on, a click where there is no
        text opens a box to type new text in."""
        self.set_tool("add" if on else "edit")

    def begin_add(self, point):
        """Open an empty box at page point `point` to type new text in."""
        self._close_editor()
        self._set_hover(None)
        try:
            spot = self.engine.add_spot(self.pno, point)
            like = spot["like"]
            if like is not None and like.rtl:   # in a right-to-left column, the text ends at the click
                spot = self.engine.add_spot(self.pno, point, rtl=True)
        except EditError as e:
            self.set_status(str(e))
            return
        rtl = bool(like is not None and like.rtl)
        box, window, font = self._make_box("", spot["style"], spot["size"], rtl, 0)
        c = self.canvas
        o = spot["origin"] * self.mat
        sx, sy = o.x + self.ox, o.y + self.oy
        m = pymupdf.Matrix(self.mat)
        m.e = m.f = 0
        d = pymupdf.Point(spot["dir"]) * m
        n = math.hypot(d.x, d.y) or 1.0
        d = pymupdf.Point(d.x / n, d.y / n)
        size = spot["size"] * self.scale
        h = font.metrics("linespace") + 2 * self.px(4)
        w = self._editor_width(font, "", 0)
        if abs(d.y) < 1e-3 and d.x > 0:   # reads left-to-right on screen: type where it will be
            yc = sy - 0.35 * size
            if rtl:
                item = c.create_window(sx + self.px(6), yc, anchor="e", window=window, width=w, height=h)
            else:
                item = c.create_window(sx - self.px(6), yc, anchor="w", window=window, width=w, height=h)
        else:                               # rotated text: mark the spot, type just below it
            c.create_line(sx, sy, sx + d.x * 2 * size, sy + d.y * 2 * size, arrow="last", fill=HOVER,
                          width=2, tags="editing")
            item = c.create_window(sx, sy + self.px(10), anchor="nw", window=window, width=w, height=h)
        self.editor = InlineEditor(like, box, item, adding=(self.pno, point))
        self.editor.font = font
        self._fmt_load(PdfTextEngine.style_format(spot["style"], rtl))
        box.focus_set()
        self._update_font_preview()

    def _editor_width(self, font, text: str, line_width: float) -> int:
        """Wide enough for the text being typed, never narrower than the line."""
        pad = 2 * self.px(6) + font.measure("  ")
        return int(max(self.px(120), line_width + pad, font.measure(text) + pad))

    @staticmethod
    def _char_index(line: Line, point) -> int:
        """Index into line.text where a click at `point` puts the cursor."""
        dx, dy = line.dir
        t = (point.x - line.origin.x) * dx + (point.y - line.origin.y) * dy
        chars = line.chars
        if not chars:
            return 0
        if not line.rtl:
            k = next((k for k, ch in enumerate(chars) if t < ch.t + ch.adv / 2), len(chars))
        else:
            # Characters are stored in reading order but right-to-left runs go
            # leftwards: take the character under the click, then the side of
            # it that was clicked, in that character's own direction. Spaces at
            # the ends are skipped: writers often place them outside the run.
            ink = [i for i, ch in enumerate(chars) if not ch.n.isspace()]
            ends = range(ink[0], ink[-1] + 1) if ink else range(len(chars))
            k = min(ends, key=lambda i: max(chars[i].t - t, t - chars[i].t - chars[i].adv, 0))
            ch = chars[k]

            def strong(i, step):   # direction of the nearest strong character
                while 0 <= i < len(chars):
                    c = chars[i].n
                    if is_rtl_char(c):
                        return "r"
                    if c.isalnum():
                        return "l"
                    i += step
                return "r"

            if is_rtl_char(ch.n):
                rtl = True
            elif ch.n.isalnum():
                rtl = False
            else:   # spaces and punctuation follow their neighbours, else the line
                rtl = not (strong(k - 1, -1) == strong(k + 1, 1) == "l")
            right_half = t > ch.t + ch.adv / 2
            if right_half != rtl:
                k += 1
        return len("".join(c.n for c in chars[:k]))

    def _schedule_font_preview(self):
        if self._preview_job:
            self.root.after_cancel(self._preview_job)
        self._preview_job = self.root.after(250, self._update_font_preview)

    def _update_font_preview(self):
        self._preview_job = None
        ed = self.editor
        if not ed:
            return
        label = ""
        text = normalize(ed.box.get())
        if ed.line is not None and not ed.line.rtl and not any(is_rtl_char(ch) for ch in text):
            try:
                label = self.engine.preview_font(ed.line, text) if text.strip() else ""
            except Exception:
                label = ""
        if ed.adding:
            pno = ed.adding[0]
            like = " ".join(ed.line.text.split()) if ed.line is not None else ""
            like = like if len(like) <= 32 else like[:30] + "…"
            self.set_status(f"Adding text on page {pno + 1}"
                            + (f" in the look of “{like}”" if like else "")
                            + ": Enter adds it, Esc cancels." + (f"   Font: {label}" if label else ""))
            return
        self.set_status(f"Editing a line on page {ed.line.pno + 1}: Enter applies, Esc cancels."
                        + (f"   Font: {label}" if label else ""))

    def commit_edit(self):
        ed = self.editor
        if not ed:
            self._flush_ink()
            return
        text = re.sub(r"[\r\n]+", " ", ed.box.get())
        fmt = self._pending_format()
        self._close_editor()
        if ed.adding:
            pno, point = ed.adding
            if not text.strip():
                self.set_status("Nothing was added.")
                return
            self.apply_change(lambda: self.engine.add_text(pno, point, text, squeeze=self.squeeze.get(),
                                                           fmt=fmt),
                              lambda r: f"Added text on page {pno + 1}.")
            return
        same = normalize(text) == ed.line.text
        if same and fmt is None:
            self.set_status("No changes.")
            return
        self.apply_change(lambda: self.engine.edit_line(ed.line, text, squeeze=self.squeeze.get(), fmt=fmt),
                          lambda r: f"{'Formatted' if same else 'Edited'} a line on page {ed.line.pno + 1}.")

    def cancel_edit(self):
        if self.editor:
            adding = self.editor.adding
            self._close_editor()
            self.set_status("Nothing was added." if adding else "Edit cancelled.")

    def _close_editor(self):
        ed, self.editor = self.editor, None
        if ed:
            self._fmt_unload()
        if self._preview_job:
            self.root.after_cancel(self._preview_job)
            self._preview_job = None
        if ed:
            self.canvas.delete(ed.item)
            self.canvas.delete("editing")
            ed.box.destroy()
            if ed.native:   # Tk lost track of the focus while Windows' box had it
                self.canvas.focus_force()
            else:
                self.canvas.focus_set()

    # ------------------------------------------------------------------
    # Changes and undo
    # ------------------------------------------------------------------
    def apply_change(self, action, describe):
        if self._signed and not self._signed_ok:
            names = ", ".join(dict.fromkeys(self._signed))
            if not messagebox.askyesno(APP_NAME, f"This PDF is digitally signed ({names}).\n\n"
                                       "Any change will invalidate the signature, and PDF readers will "
                                       "show it as broken or altered. Edit it anyway?\n\n"
                                       "Your original file stays as it is: the edited copy is saved "
                                       "under a new name.", icon="warning", parent=self.root):
                self.set_status("Nothing changed: the signed PDF was left as it is.")
                return None
            self._signed_ok = True
        snap = self.engine.snapshot()
        self._busy(True)
        try:
            report = action()
        except Exception as e:
            self.engine.restore(snap)
            self._busy(False)
            if isinstance(e, (EditError, re.error)):
                message = str(e)
            else:
                traceback.print_exc()
                log_exception("edit failed", *sys.exc_info())
                message = f"Something went wrong, nothing was changed.\n\n{type(e).__name__}: {e}"
            messagebox.showerror(APP_NAME, message, parent=self.root)
            self.render()
            return None
        self._busy(False)
        if not report.get("replaced"):
            return report
        self.undo_stack.append((pack(snap), self.version))
        while len(self.undo_stack) > MAX_UNDO or (
                len(self.undo_stack) > 1 and sum(len(s) for s, _ in self.undo_stack) > UNDO_BYTES):
            self.undo_stack.pop(0)
        self.redo_stack.clear()
        self._last_version += 1
        self.version = self._last_version
        self._changed()
        message = describe(report)
        if report.get("fonts"):
            message += "   Font: " + "; ".join(report["fonts"])
        self.set_status(message)
        if report.get("warnings"):
            messagebox.showwarning(APP_NAME, "\n".join(dict.fromkeys(report["warnings"])), parent=self.root)
        return report

    def _changed(self):
        self.pno = min(self.pno, self.engine.page_count - 1)
        fx, fy = self.canvas.xview()[0], self.canvas.yview()[0]
        self._refresh_results()
        self.render()
        self.canvas.xview_moveto(fx)
        self.canvas.yview_moveto(fy)
        self.update_title()
        self._schedule_recovery()

    def undo(self):
        self._flush_ink()
        if self.editor:
            self.cancel_edit()
            return
        if not self.engine or not self.undo_stack:
            return
        self.redo_stack.append((pack(self.engine.snapshot()), self.version))
        snap, self.version = self.undo_stack.pop()
        self.engine.restore(unpack(snap))
        self._changed()
        self.set_status("Undone.")

    def redo(self):
        self._flush_ink()
        if self.editor:
            self.cancel_edit()
            return
        if not self.engine or not self.redo_stack:
            return
        self.undo_stack.append((pack(self.engine.snapshot()), self.version))
        snap, self.version = self.redo_stack.pop()
        self.engine.restore(unpack(snap))
        self._changed()
        self.set_status("Redone.")

    # ------------------------------------------------------------------
    # Find & replace
    # ------------------------------------------------------------------
    def toggle_panel(self):
        if self.panel_visible:
            self.panes.forget(self.panel)
        else:
            self.panes.add(self.panel, weight=0)
        self.panel_visible = not self.panel_visible

    def show_panel(self, focus=None):
        if not self.panel_visible:
            self.toggle_panel()
        if focus is not None:
            self.commit_edit()
            self._select_tab_of(focus)
            focus.focus_set()
            focus.select_range(0, "end")

    def _compile(self):
        query = self.find_var.get()
        if not query:
            return None
        try:
            return PdfTextEngine.compile(query, self.match_case.get(), self.whole_word.get(), self.use_regex.get())
        except re.error as e:
            messagebox.showerror(APP_NAME, f"The regular expression is not valid:\n{e}", parent=self.root)
            return None

    def find_all(self, select_first=True) -> bool:
        if not self.engine:
            return False
        self.commit_edit()
        rx = self._compile()
        if rx is None:
            self._last_search, self.matches, self.current = None, [], -1
            self._fill_results()
            self.draw_matches()
            return False
        pages = [self.pno] if self.this_page.get() else None
        self._busy(True)
        try:
            self._read_text_first(pages)
            self.matches = self.engine.search(rx, pages)
        finally:
            self._busy(False)
        self._last_search = (rx, pages)
        self.current = -1
        self._fill_results()
        if self.matches and select_first:
            first = next((i for i, m in enumerate(self.matches) if m.pno >= self.pno), 0)
            self.select_match(first)
        else:
            self.draw_matches()
        return bool(self.matches)

    def _read_text_first(self, pages):
        """The first search of a long document reads the text of every page,
        which takes a while: say how far it has got."""
        todo = [p for p in (pages if pages is not None else range(self.engine.page_count))
                if not self.engine.has_lines(p)]
        if len(todo) < 30:
            return
        before = self.status.cget("text")
        for k, p in enumerate(todo):
            if k % 10 == 0:
                self.set_status(f"Reading the text of page {k + 1} of {len(todo)}…")
                self.root.update_idletasks()
            self.engine.lines(p)
        self.set_status(before)

    def _refresh_results(self):
        if self._last_search is None:
            return
        rx, pages = self._last_search
        self.matches = self.engine.search(rx, pages)
        self.current = -1
        self._fill_results()

    def _fill_results(self):
        self.tree.delete(*self.tree.get_children())
        for i, m in enumerate(self.matches):
            self.tree.insert("", "end", iid=str(i), values=(m.pno + 1, m.context))
        n = len(self.matches)
        if self._last_search is None:
            self.result_label.configure(text="")
        else:
            pages = len({m.pno for m in self.matches})
            self.result_label.configure(
                text="No matches" if not n else
                f"{n} match{'es' if n != 1 else ''} on {pages} page{'s' if pages != 1 else ''}")

    def draw_matches(self):
        c = self.canvas
        c.delete("match")
        if not self.engine:
            return
        for i, m in enumerate(self.matches):
            if m.pno == self.pno:
                x0, y0, x1, y1 = self.to_screen(m.rect)
                c.create_rectangle(x0 - 2, y0 - 1, x1 + 2, y1 + 1, width=2, tags="match",
                                   outline=CURRENT if i == self.current else MATCH)

    def select_match(self, i: int):
        iid = str(i)
        self.tree.selection_set(iid)
        self.tree.focus(iid)
        self.tree.see(iid)
        self._show_match(i)

    def _on_result_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        focus = self.tree.focus()
        i = int(focus if focus in sel else sel[0])
        if i != self.current:
            self._show_match(i)

    def _show_match(self, i: int):
        if not 0 <= i < len(self.matches):
            return
        m = self.matches[i]
        self.current = i
        if m.pno != self.pno:
            self.show_page(m.pno)
        else:
            self.draw_matches()
        self.scroll_to(m.rect)

    def next_match(self):
        if self.matches:
            self.select_match((self.current + 1) % len(self.matches))
        elif self.find_var.get():
            self.find_all()

    def prev_match(self):
        if self.matches:
            self.select_match((self.current - 1) % len(self.matches))

    def replace_selected(self):
        if not self.engine:
            return
        chosen = sorted(int(i) for i in self.tree.selection())
        if not chosen:
            self.find_all()   # first press finds, the next one replaces
            return
        self._replace([self.matches[i] for i in chosen])
        if self.matches:
            self.select_match(min(chosen[0], len(self.matches) - 1))

    def replace_all(self):
        if not self.engine:
            return
        if self.find_all(select_first=False):
            self._replace(list(self.matches))
        elif self._last_search is not None:
            self.set_status("Nothing to replace: no matches found.")

    def _replace(self, matches: list):
        if not matches:
            return
        replacement = self.repl_var.get()
        pages = len({m.pno for m in matches})

        def describe(report):
            n = report["replaced"]
            return f"Replaced {n} occurrence{'s' if n != 1 else ''} on {pages} page{'s' if pages != 1 else ''}."

        if len(matches) > 20:   # big replacements take a few seconds
            self.set_status(f"Replacing {len(matches)} occurrences on {pages} page{'s' if pages != 1 else ''}…")
        self.apply_change(lambda: self.engine.replace_matches(matches, replacement, regex=self.use_regex.get(),
                                                              squeeze=self.squeeze.get()), describe)

    # ------------------------------------------------------------------
    # Text recognition (scanned pages)
    # ------------------------------------------------------------------
    def _offer_recognition(self):
        doc = self.engine.doc
        n = len(doc)
        if not scan.scanned_pages(doc, range(min(5, n))):
            return
        self._busy(True)
        pages = scan.scanned_pages(doc)
        self._busy(False)
        if n == 1:
            what = "This PDF is a scanned page: a picture of paper, so its words"
        elif len(pages) == n:
            what = "This PDF is made of scanned pages: pictures of paper, so their words"
        else:
            what = f"{len(pages)} of the {n} pages in this PDF are scanned: pictures of paper, so their words"
        if messagebox.askyesno(APP_NAME, f"{what} can't be edited yet.\n\n"
                               "The text can be recognized first (OCR). After that you can click any word "
                               "to change it, and the new words are drawn in a matching font.\n\n"
                               "Recognize the text now?", parent=self.root):
            self.recognize_dialog("scanned")

    def _dialog(self, title: str) -> tuple:
        win = tk.Toplevel(self.root)
        win.withdraw()
        win.title(title)
        win.transient(self.root)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=self.px(16))
        body.pack(fill="both", expand=True)
        return win, body

    def _show_dialog(self, win: tk.Toplevel, focus):
        """Show a modal window centred over the main window and wait until it closes."""
        win.update_idletasks()
        root = self.root
        x = root.winfo_rootx() + (root.winfo_width() - win.winfo_reqwidth()) // 2
        y = root.winfo_rooty() + (root.winfo_height() - win.winfo_reqheight()) // 3
        win.geometry(f"+{max(0, x)}+{max(0, y)}")
        win.deiconify()
        win.grab_set()
        focus.focus_set()
        win.wait_window()

    def recognize_dialog(self, scope: str | None = None):
        """Ask which pages to read and in which language, then recognize their text."""
        if not self.engine:
            return
        self.commit_edit()
        self._busy(True)
        try:
            langs, default = scan.ocr_languages()
            scanned = scan.scanned_pages(self.engine.doc)
        except Exception as e:
            self._busy(False)
            message = str(e)
            if not isinstance(e, scan.OcrError):
                traceback.print_exc()
                message = f"Text recognition is not available on this computer.\n\n{type(e).__name__}: {e}"
            messagebox.showerror(APP_NAME, message, parent=self.root)
            return
        self._busy(False)
        names = dict(langs)
        auto = scan.auto_languages(langs, default)
        choices = [(f"Automatic ({', '.join(names[t] for t in auto)})", auto)]
        choices += [(name, [tag]) for tag, name in langs]
        n = self.engine.page_count
        options = [("page", f"This page ({self.pno + 1})", [self.pno]),
                   ("scanned", f"All scanned pages ({len(scanned)})", scanned),
                   ("all", f"All pages ({n})", list(range(n)))]
        if scope != "page":
            scope = "scanned" if scanned else "page"

        win, body = self._dialog("Recognize text")
        wrap = self.px(380)
        ttk.Label(body, text="Read the words on scanned pages, so that they can be edited like any "
                  "other text.", wraplength=wrap).pack(anchor="w")
        ttk.Label(body, text="Language of the text:").pack(anchor="w", pady=(self.px(12), self.px(3)))
        lang_var = tk.StringVar(value=choices[0][0])
        combo = ttk.Combobox(body, textvariable=lang_var, state="readonly", values=[c[0] for c in choices],
                             width=min(60, max(30, max(len(c[0]) for c in choices))))
        combo.pack(anchor="w", fill="x")
        ttk.Label(body, text="Pages:").pack(anchor="w", pady=(self.px(12), self.px(3)))
        page_var = tk.StringVar(value=scope)
        for key, label, pages in options:
            rb = ttk.Radiobutton(body, text=label, value=key, variable=page_var)
            rb.pack(anchor="w", padx=(self.px(8), 0), pady=1)
            if not pages:
                rb.state(["disabled"])
        ttk.Label(body, style="Hint.TLabel", wraplength=wrap,
                  text="Text that can already be edited is kept as it is.").pack(anchor="w", pady=(self.px(10), 0))
        row = ttk.Frame(body)
        row.pack(anchor="e", pady=(self.px(16), 0))
        chosen = []

        def ok(*_):
            pages = next(p for key, _, p in options if key == page_var.get())
            chosen.append((pages, next(c[1] for c in choices if c[0] == lang_var.get())))
            win.destroy()

        go = ttk.Button(row, text="Recognize", command=ok, default="active")
        go.pack(side="left", padx=(0, self.px(6)))
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="left")
        win.bind("<Return>", ok)
        win.bind("<Escape>", lambda _: win.destroy())
        self._show_dialog(win, go)
        if chosen:
            self.recognize(*chosen[0])

    def recognize(self, pages: list, langs: list):
        """Recognize the text of some pages, with a progress window, as one change that can be undone."""
        job = scan.OcrJob(self.engine.doc, pages, langs)
        count = f"{len(pages)} page{'s' if len(pages) != 1 else ''}"
        state = {"cancelled": False, "error": None}
        win, body = self._dialog("Recognize text")
        label = ttk.Label(body, text=f"Reading the text on {count}…", width=48)
        label.pack(anchor="w")
        bar = ttk.Progressbar(body, mode="determinate", length=self.px(380), maximum=job.total)
        bar.pack(fill="x", pady=(self.px(10), self.px(14)))

        def cancel(*_):
            if not state["cancelled"]:
                state["cancelled"] = True
                job.cancel()
                label.configure(text="Cancelling…")
                stop.state(["disabled"])

        stop = ttk.Button(body, text="Cancel", command=cancel)
        stop.pack(anchor="e")
        win.protocol("WM_DELETE_WINDOW", cancel)
        win.bind("<Escape>", cancel)

        def tick():
            try:
                if state["cancelled"] and not job.busy:
                    win.destroy()
                    return
                end = time.monotonic() + 0.05   # render pages for a moment, keeping the window alive
                while not job.busy and time.monotonic() < end:
                    if not job.step():
                        win.destroy()
                        return
            except scan.OcrCancelled:
                state["cancelled"] = True
                win.destroy()
                return
            except Exception as e:
                state["error"] = e
                win.destroy()
                return
            bar.configure(maximum=job.total, value=job.done)
            if job.turning and not state["cancelled"]:
                label.configure(text=f"Reading the text on {count}… (trying pages that are turned)")
            win.after(40, tick)

        win.after(50, tick)
        self._show_dialog(win, stop)
        try:
            if state["cancelled"]:
                self.set_status("Text recognition was cancelled. Nothing was changed.")
                return
            error = state["error"]
            if error is not None:
                if isinstance(error, scan.OcrError):
                    message = str(error)
                else:
                    traceback.print_exception(error)
                    message = f"Text recognition failed, nothing was changed.\n\n{type(error).__name__}: {error}"
                messagebox.showerror(APP_NAME, message, parent=self.root)
                return

            def action():
                lines = job.apply()
                self.engine.invalidate()
                return {"replaced": lines}

            def describe(report):
                n = report["replaced"]
                return f"Recognized {n} line{'s' if n != 1 else ''} of text on {count}. Click any text to edit it."

            report = self.apply_change(action, describe)
            if report is not None and not report.get("replaced"):
                messagebox.showinfo(APP_NAME, f"No text was found on {count}.\n\nThe scan may be too faint or "
                                    "too small to read, or the text is in a language that wasn't chosen.",
                                    parent=self.root)
        finally:
            job.close()


# ----------------------------------------------------------------------
# Start-up
# ----------------------------------------------------------------------
def _set_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor: sharp text on scaled displays
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def selftest(report_path: str) -> int:
    """Edit a generated PDF end to end; write "OK" or the error to report_path."""
    try:
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 100), "Hello quality world", fontname="helv", fontsize=14)
        engine = PdfTextEngine(doc.tobytes())
        matches = engine.search(engine.compile("quality"))
        assert len(matches) == 1, matches
        engine.replace_matches(matches, "vector")
        # new text where the page is free: the next row, lined up with the line above
        engine.add_text(0, (74, 120), "Added below")
        added = [ln for ln in engine.lines(0) if ln.text == "Added below"]
        assert len(added) == 1 and abs(added[0].bbox.x0 - 72) < 1, added
        out = os.path.join(tempfile.gettempdir(), "pdf_text_editor_selftest.pdf")
        engine.save(out)
        with pymupdf.open(out) as check:
            text = check[0].get_text()
        assert "Hello vector world" in text and "Added below" in text, text
        # a scanned page: a picture of text, read by text recognition, then edited
        paper = pymupdf.open()
        paper.new_page(width=420, height=120).insert_text((30, 70), "Scanned invoice total 1250 EUR",
                                                         fontname="tiro", fontsize=22)
        picture = paper[0].get_pixmap(dpi=200)
        doc = pymupdf.open()
        doc.new_page(width=420, height=120).insert_image(doc[0].rect, pixmap=picture)
        engine = PdfTextEngine(doc.tobytes())
        assert scan.scanned_pages(engine.doc) == [0]
        langs, default = scan.ocr_languages()
        job = scan.OcrJob(engine.doc, [0], scan.auto_languages(langs, default))
        try:
            job.run()
            assert job.apply() >= 1, "no text recognized"
        finally:
            job.close()
        engine.invalidate()
        line = next(ln for ln in engine.lines(0) if "1250" in ln.text)
        engine.edit_line(line, line.text.replace("1250", "1975"))
        assert any("1975" in ln.text and not ln.invisible for ln in engine.lines(0)), engine.lines(0)
        os.environ["PDF_TEXT_EDITOR_DATA"] = tempfile.mkdtemp()   # never the user's own signature
        root = tk.Tk()
        root.withdraw()
        app = App(root)
        app.open_file(out)
        root.update()
        app.render()
        # "Add text" in the window: a box opens on free paper, Enter adds the text
        app.set_add_mode(True)
        app.begin_add(pymupdf.Point(300, 400))
        assert app.editor is not None and app.editor.adding, "no box to type in"
        app.editor.box.insert(0, "Typed in the window")
        app.commit_edit()
        assert any(ln.text == "Typed in the window" for ln in app.engine.lines(0)), app.status.cget("text")
        # Format: make that line bold and bigger
        line = next(ln for ln in app.engine.lines(0) if ln.text == "Typed in the window")
        app.set_tool("edit")
        app.begin_edit(line)
        app.fmt_bold.set(True)
        app.fmt_size.set("20")
        app.commit_edit()
        line = next(ln for ln in app.engine.lines(0) if ln.text == "Typed in the window")
        fmt = app.engine.line_format(line)
        assert fmt.bold and abs(fmt.size - 20) < 0.6, fmt
        # Pages: a blank page after page 1, turned, then deleted
        app.pages_insert_blank()
        assert app.engine.page_count == 2, app.engine.page_count
        app.pages_rotate(90)
        assert app.engine.doc[app.pno].rotation == 90, app.engine.doc[app.pno].rotation
        app.pages_delete(confirm=False)
        assert app.engine.page_count == 1, app.engine.page_count
        app.show_page(0)
        # Comment: highlight "Hello vector world" by dragging over it
        hello = next(ln for ln in app.engine.lines(0) if "Hello vector" in ln.text)
        app.set_tool("highlight")
        b = hello.bbox
        app._tool_press(pymupdf.Point(b.x0 + 1, (b.y0 + b.y1) / 2))
        app._drag_to(pymupdf.Point(b.x1 - 1, (b.y0 + b.y1) / 2))
        app._release_at(pymupdf.Point(b.x1 - 1, (b.y0 + b.y1) / 2))
        assert [a.type[1] for a in app.engine.doc[0].annots()] == ["Highlight"], app.status.cget("text")
        # Fill & Sign: a tick
        before = len(app.undo_stack)
        app.set_tool("tick")
        app._tool_press(pymupdf.Point(400, 600))
        assert len(app.undo_stack) == before + 1, app.status.cget("text")
        app.set_tool("edit")
        app.saved_version = app.version
        root.destroy()
        os.remove(out)
        result = "OK"
    except Exception:
        result = traceback.format_exc()
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write(result)
    return 0 if result == "OK" else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    _set_dpi_awareness()
    if argv[:1] == ["--selftest"]:
        target = argv[1] if len(argv) > 1 else os.path.join(tempfile.gettempdir(), "pdf_text_editor_selftest.txt")
        sys.exit(selftest(target))
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PdfTextEditor.App.1")
    except Exception:
        pass
    setup_logging()
    root = tk.Tk()
    root.title(APP_NAME)
    icon = resource_path("icon.ico")
    if os.path.exists(icon):
        try:
            root.iconbitmap(default=icon)
        except tk.TclError:
            pass

    def report_error(exc, value, tb):
        traceback.print_exception(exc, value, tb)
        log_exception("unhandled UI error", exc, value, tb)
        messagebox.showerror(APP_NAME, f"Unexpected error:\n{exc.__name__}: {value}", parent=root)

    root.report_callback_exception = report_error
    k = root.winfo_fpixels("1i") / 96
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    w, h = min(int(1240 * k), sw - 60), min(int(860 * k), sh - 100)
    root.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(0, (sh - h) // 3)}")
    path = next((a for a in argv if not a.startswith("--")), None)
    app = App(root, path)
    root.update_idletasks()
    need = max(int(980 * k), app.toolbar.winfo_reqwidth())     # room for the whole toolbar
    root.minsize(min(need, sw - 40), int(480 * k))
    if w < min(need, sw - 40):
        w = min(need, sw - 40)
        root.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(0, (sh - h) // 3)}")
    bench_mark("shell", root)
    if not path and os.environ.get("PDF_TEXT_EDITOR_BENCH_QUIT"):
        root.after(200, root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
