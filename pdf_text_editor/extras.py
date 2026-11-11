"""Convert and Review: exporting pages and text, document properties, a
password-protected copy, and the start screen with recent files."""
from __future__ import annotations

import json
import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import pymupdf

from . import printing, ui
from .panels import data_dir

APP_NAME = "PDF Text Editor"
MAX_RECENT = 6


def _settings_path() -> str:
    return os.path.join(data_dir(), "settings.json")


def load_settings() -> dict:
    try:
        with open(_settings_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data: dict):
    try:
        os.makedirs(data_dir(), exist_ok=True)
        tmp = _settings_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, _settings_path())
    except OSError:
        pass


def parse_pages(text: str, count: int) -> list:
    """'1-3, 5' -> [0, 1, 2, 4]; 'all' or '' -> every page. ValueError when wrong."""
    text = text.strip().lower()
    if text in ("", "all"):
        return list(range(count))
    pages = []
    for part in text.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = (s.strip() for s in part.split("-", 1))
            a, b = int(a) if a else 1, int(b) if b else count
        else:
            a = b = int(part)
        if not (1 <= a <= b <= count):
            raise ValueError(f"“{part}” is not a page range of this PDF (1 to {count}).")
        pages.extend(range(a - 1, b))
    if not pages:
        raise ValueError("No pages given.")
    return list(dict.fromkeys(pages))


class ExtraTools:
    # ------------------------------------------------------------------
    # The left panel's Convert and Review lists
    # ------------------------------------------------------------------
    def _build_side_extras(self):
        I = ui.I
        b = self._side_button
        self.extra_btns = []
        # File: open, save, export, properties
        self._side_group("file", "Document")
        b("file", "Open…", I.OPEN, self.open_dialog)
        self.extra_btns.append(b("file", "Save as PDF…", I.SAVE_AS, self.save_as))
        self.extra_btns.append(b("file", "Print…", I.PRINT, self.print_dialog))
        self.extra_btns.append(b("file", "Protected copy…", I.LOCK, self.protect_dialog))
        self.extra_btns.append(b("file", "Document properties…", I.INFO, self.properties_dialog))
        self._side_group("file", "Export")
        self.extra_btns.append(b("file", "Pages as images…", I.IMAGE, self.export_pages_dialog))
        self.extra_btns.append(b("file", "Text as .txt…", I.TEXT_FILE, self.export_text))
        self.extra_btns.append(b("file", "Pages as PDF…", I.EXTRACT, self.pages_extract))

        # Forms: fill in and sign
        self._side_group("forms", "Fill & Sign")
        self.extra_btns.append(b("forms", "Form fields & signature", I.FORM, lambda: self.show_tab(self.tab_sign)))
        self.b_sign_side = self._toolbutton(self._side_frames["forms"], "Place signature", "sign",
                                            style="Side.TCheckbutton")
        self._side_pack(self.b_sign_side, I.SIGN)
        self.b_date_side = self._toolbutton(self._side_frames["forms"], "Place date", "date",
                                            style="Side.TCheckbutton")
        self._side_pack(self.b_date_side, I.DATE)
        self.extra_btns += [self.b_sign_side, self.b_date_side]

        # Tools: protect, recognize, app settings and help
        self._side_group("tools", "Protect")
        self.b_redact_review = self._side_pack(self._toolbutton(self._side_frames["tools"], "Redact area",
                                                                "redact", style="Side.TCheckbutton"), I.REDACT)
        self.extra_btns.append(b("tools", "Protected copy…", I.LOCK, self.protect_dialog))
        self._side_group("tools", "Scanned pages")
        self.extra_btns.append(b("tools", "Recognize text…", I.OCR, self.recognize_dialog))
        self._side_group("tools", "App")
        self.b_theme = b("tools", "Theme…", I.THEME, self.theme_dialog)
        self.b_diag = b("tools", "Export diagnostics…", I.EXPORT, self.export_diagnostics)

    # ------------------------------------------------------------------
    # Theme: the window's look, used from the next start
    # ------------------------------------------------------------------
    def set_theme(self, name: str) -> bool:
        """Remember a look; True when it differs from the one showing."""
        if name not in ui.THEMES:
            raise ValueError(name)
        data = load_settings()
        data["theme"] = name
        save_settings(data)
        return name != ui.THEME_NAME

    def theme_dialog(self):
        top = tk.Toplevel(self.root)
        top.title("Theme")
        top.transient(self.root)
        top.configure(bg=ui.BG)
        px = self.px
        f = ttk.Frame(top, padding=px(16))
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Choose how the window looks", style="Section.TLabel").pack(anchor="w")
        choice = tk.StringVar(value=load_settings().get("theme", ui.THEME_NAME))
        for key, (label, pal) in ui.THEMES.items():
            row = ttk.Frame(f)
            row.pack(fill="x", pady=(px(6), 0))
            sw = tk.Canvas(row, width=px(54), height=px(20), highlightthickness=1,
                           highlightbackground=ui.BORDER_STRONG, bg=pal.get("CHROME", "#f6f7fb"))
            sw.create_rectangle(px(18), 0, px(54), px(20), fill=pal.get("CANVAS", "#e9ebf1"), width=0)
            sw.create_rectangle(px(26), px(4), px(44), px(20), fill="#ffffff", width=0)
            sw.create_rectangle(px(4), px(6), px(14), px(14), fill=pal.get("ACCENT", "#5146d8"), width=0)
            sw.pack(side="left")
            ttk.Radiobutton(row, text=label, value=key, variable=choice).pack(side="left", padx=(px(10), 0))
        ttk.Label(f, text="The pages keep their own colours. The new look is used when the app starts again.",
                  style="Hint.TLabel", wraplength=px(300), justify="left").pack(anchor="w", pady=(px(12), 0))
        out = {}

        def ok():
            out["name"] = choice.get()
            top.destroy()

        btns = ttk.Frame(f)
        btns.pack(fill="x", pady=(px(14), 0))
        ttk.Button(btns, text="Cancel", command=top.destroy).pack(side="right")
        ttk.Button(btns, text="Use this theme", style="Primary.TButton", command=ok).pack(side="right",
                                                                                        padx=(0, px(6)))
        top.bind("<Escape>", lambda e: top.destroy())
        top.grab_set()
        self.root.wait_window(top)
        name = out.get("name")
        if not name:
            return
        if not self.set_theme(name):
            self.set_status(f"Theme: {ui.THEMES[name][0]}.")
            return
        label = ui.THEMES[name][0]
        if messagebox.askyesno("Theme", f"The {label} theme is saved. Restart the app now to see it?",
                               parent=self.root):
            self.restart()
        else:
            self.set_status(f"The {label} theme will be used the next time the app starts.")

    def restart(self):
        """Start a fresh window (on the same file) and close this one."""
        import subprocess
        import sys
        if not self.confirm_discard():
            return
        path = (self.save_path or self.path) if self.engine else None
        if getattr(sys, "frozen", False):
            cmd = [sys.executable]
        elif sys.argv and os.path.isfile(sys.argv[0]):
            cmd = [sys.executable, os.path.abspath(sys.argv[0])]
        else:
            cmd = [sys.executable, "-m", __package__ + ".app"]
        if path and os.path.exists(path):
            cmd.append(path)
        subprocess.Popen(cmd, close_fds=True)
        self.root.destroy()

    # ------------------------------------------------------------------
    # Start screen and recent files
    # ------------------------------------------------------------------
    def _recent_files(self) -> list:
        files = load_settings().get("recent", [])
        return [f for f in files if isinstance(f, str) and os.path.isfile(f)][:MAX_RECENT]

    def _remember_recent(self, path):
        if not path:
            return
        data = load_settings()
        files = [f for f in data.get("recent", []) if isinstance(f, str)
                 and os.path.normcase(f) != os.path.normcase(path)]
        data["recent"] = [path] + files[:MAX_RECENT * 2]
        save_settings(data)

    def _draw_start(self, cw, ch):
        """No PDF open: a card with Open and the recent files."""
        c = self.canvas
        px = self.px
        recent = self._recent_files()
        w = min(px(460), cw - px(40))
        h = px(190) + (px(30) + len(recent) * px(30) if recent else 0)
        x0, y0 = (cw - w) / 2, max(px(24), (ch - h) / 2.6)
        for i, col in enumerate(reversed(ui.PAGE_SHADOW)):
            d = len(ui.PAGE_SHADOW) - i
            c.create_rectangle(x0 - d, y0 - d + 1, x0 + w + d, y0 + h + d + 1, fill=col, outline="")
        c.create_rectangle(x0, y0, x0 + w, y0 + h, fill=ui.BG, outline=ui.BORDER)
        badge = self.theme.badge(44)
        y = y0 + px(28)
        if badge:
            c.create_image(cw / 2, y + px(22), image=badge)
            y += px(56)
        c.create_text(cw / 2, y, text="Open a PDF to start editing", fill=ui.TEXT, font=(ui.FONT, 14, "bold"))
        y += px(26)
        c.create_text(cw / 2, y, text="Click any text on the page to change it. Ctrl+O opens a file.",
                      fill=ui.MUTED, font=(ui.FONT, 10))
        y += px(26)
        bw, bh = px(150), px(34)
        c.create_rectangle(cw / 2 - bw / 2, y, cw / 2 + bw / 2, y + bh, fill=ui.ACCENT, outline=ui.ACCENT,
                           tags=("start_open", "start_btn"))
        c.create_text(cw / 2, y + bh / 2, text="Open PDF…", fill="#ffffff", font=(ui.FONT, 10, "bold"),
                      tags=("start_open", "start_btn"))
        y += bh + px(22)
        if recent:
            c.create_line(x0 + px(24), y, x0 + w - px(24), y, fill=ui.BORDER)
            y += px(14)
            c.create_text(x0 + px(24), y, text="RECENT FILES", anchor="w", fill=ui.HINT, font=(ui.FONT, 8, "bold"))
            y += px(22)
            for i, f in enumerate(recent):
                tag = f"recent_{i}"
                c.create_rectangle(x0 + px(14), y - px(13), x0 + w - px(14), y + px(13), fill=ui.BG, outline="",
                                   tags=(tag, "start_row"))
                c.create_text(x0 + px(24), y, text=os.path.basename(f), anchor="w", fill=ui.ACCENT,
                              font=(ui.FONT, 10), tags=(tag, "start_row"))
                folder = os.path.dirname(f)
                if len(folder) > 40:
                    folder = "…" + folder[-39:]
                c.create_text(x0 + w - px(24), y, text=folder, anchor="e", fill=ui.HINT, font=(ui.FONT, 8),
                              tags=(tag, "start_row"))
                y += px(30)
        self._start_recent = recent
        c.tag_bind("start_row", "<Enter>", lambda e: self._start_hover(True))
        c.tag_bind("start_row", "<Leave>", lambda e: self._start_hover(False))

    def _start_hover(self, on):
        c = self.canvas
        for item in c.find_withtag("start_row"):
            if c.type(item) == "rectangle":
                c.itemconfigure(item, fill=ui.BG)
        if on:
            tags = [t for t in c.gettags("current") if t.startswith("recent_")]
            for item in c.find_withtag(tags[0]) if tags else ():
                if c.type(item) == "rectangle":
                    c.itemconfigure(item, fill=ui.ACCENT_SOFT)
        c.configure(cursor="hand2" if on else "")

    def _start_click(self, ev) -> None:
        """A click on the start screen: a recent file opens it, anything else asks for a file."""
        c = self.canvas
        item = c.find_overlapping(ev.x - 1, ev.y - 1, ev.x + 1, ev.y + 1)
        for it in reversed(item):
            for t in c.gettags(it):
                if t.startswith("recent_"):
                    i = int(t[7:])
                    recent = getattr(self, "_start_recent", [])
                    if i < len(recent):
                        self.open_file(recent[i])
                        return
        self.open_dialog()

    # ------------------------------------------------------------------
    # Convert
    # ------------------------------------------------------------------
    def _base_name(self) -> tuple:
        current = self.save_path or self.path
        return os.path.dirname(current), os.path.splitext(os.path.basename(current))[0]

    def print_dialog(self, job=None) -> int:
        """Print with Windows' print dialog. What prints is the document as
        it is now, unsaved changes included. Returns the pages sent."""
        if not self.engine:
            return 0
        self.commit_edit()
        n = self.engine.page_count
        if job is None:
            try:
                import ctypes
                owner = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2)
                job = printing.ask(owner, n, self.pno)
            except printing.PrintError as e:
                messagebox.showerror("Print", str(e), parent=self.root)
                return 0
            if job is None:
                return 0
        total = len(job.pages) * job.copies

        def progress(i, _count):
            self.set_status(f"Printing page {i + 1} of {total}…")
            self.root.update_idletasks()

        self._busy(True)
        try:
            sent = printing.print_pages(self.engine.doc, job, self._base_name()[1] + ".pdf", progress)
        except Exception as e:
            self._busy(False)
            self.set_status("Printing failed.")
            messagebox.showerror("Print", "Could not print:\n" + str(e), parent=self.root)
            return 0
        finally:
            job.close()
        self._busy(False)
        self.set_status(f"Sent {sent} page{'s' if sent != 1 else ''} to the printer.")
        return sent

    def export_pages_dialog(self):
        """Save pages as PNG or JPG pictures."""
        if not self.engine:
            return
        self.commit_edit()
        n = self.engine.page_count
        win, body = self._dialog("Export pages as images")
        px = self.px
        ttk.Label(body, text="Pages", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        pages = tk.StringVar(value="all")
        e = ttk.Entry(body, textvariable=pages, width=30)
        e.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(2), 0))
        ttk.Label(body, text=f"“all”, or pages like 1-3, 5 (this PDF has {n}). Current page: {self.pno + 1}.",
                  style="Hint.TLabel").grid(row=2, column=0, columnspan=2, sticky="w")
        ttk.Label(body, text="Format", style="Section.TLabel").grid(row=3, column=0, sticky="w", pady=(px(12), 0))
        fmt = tk.StringVar(value="png")
        row = ttk.Frame(body)
        row.grid(row=4, column=0, columnspan=2, sticky="w")
        for text, value in (("PNG (sharp)", "png"), ("JPG (smaller)", "jpg")):
            ttk.Radiobutton(row, text=text, value=value, variable=fmt).pack(side="left", padx=(0, px(12)))
        ttk.Label(body, text="Quality", style="Section.TLabel").grid(row=5, column=0, sticky="w", pady=(px(12), 0))
        dpi = tk.StringVar(value="150")
        row = ttk.Frame(body)
        row.grid(row=6, column=0, columnspan=2, sticky="w")
        for text, value in (("Screen 96 dpi", "96"), ("Good 150 dpi", "150"), ("Print 300 dpi", "300")):
            ttk.Radiobutton(row, text=text, value=value, variable=dpi).pack(side="left", padx=(0, px(12)))
        result = []

        def ok(_e=None):
            try:
                result.append((parse_pages(pages.get(), n), fmt.get(), int(dpi.get())))
            except ValueError as err:
                messagebox.showerror("Export pages", str(err), parent=win)
                return
            win.destroy()

        buttons = ttk.Frame(body)
        buttons.grid(row=7, column=0, columnspan=2, sticky="e", pady=(px(16), 0))
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(buttons, text="Export…", style="Primary.TButton", command=ok).pack(side="right", padx=(0, px(6)))
        win.bind("<Return>", ok)
        win.bind("<Escape>", lambda e: win.destroy())
        self._show_dialog(win, e)
        if result:
            self.export_pages(*result[0])

    def export_pages(self, pages: list, fmt: str = "png", dpi: int = 150, folder: str | None = None) -> list:
        folder_dir, base = self._base_name()
        if folder is None:
            folder = filedialog.askdirectory(parent=self.root, title="Folder for the pictures",
                                             initialdir=folder_dir)
            if not folder:
                return []
        self._busy(True)
        written = []
        try:
            for p in pages:
                pix = self.engine.doc[p].get_pixmap(dpi=dpi, alpha=False)
                path = os.path.join(folder, f"{base}_page{p + 1}.{fmt}")
                if fmt == "jpg":
                    pix.save(path, jpg_quality=90)
                else:
                    pix.save(path)
                written.append(path)
        except Exception as e:
            self._busy(False)
            messagebox.showerror(APP_NAME, f"Could not save the pictures:\n{e}", parent=self.root)
            return written
        self._busy(False)
        self.set_status(f"Saved {len(written)} picture{'s' if len(written) != 1 else ''} in {folder}.")
        return written

    def export_text(self, path: str | None = None) -> str | None:
        """All the text of the PDF in a UTF-8 .txt file, page by page."""
        if not self.engine:
            return None
        self.commit_edit()
        folder, base = self._base_name()
        if path is None:
            path = filedialog.asksaveasfilename(parent=self.root, title="Save the text as", defaultextension=".txt",
                                                initialdir=folder, initialfile=base + ".txt",
                                                filetypes=[("Text files", "*.txt")])
            if not path:
                return None
        parts = []
        for i, page in enumerate(self.engine.doc):
            parts.append(f"--- Page {i + 1} ---\n" + page.get_text("text", sort=True).rstrip() + "\n")
        try:
            with open(path, "w", encoding="utf-8-sig", newline="\r\n") as fh:
                fh.write("\n".join(parts))
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Could not save the text:\n{e}", parent=self.root)
            return None
        self.set_status(f"Saved the text in {path}.")
        return path

    def protect_dialog(self):
        """Save a copy that needs a password to open."""
        if not self.engine:
            return
        self.commit_edit()
        win, body = self._dialog("Protected copy")
        px = self.px
        ttk.Label(body, text="Save a copy of this PDF that asks for a password when it is opened.\n"
                             "The file you are editing stays as it is.", justify="left").grid(
            row=0, column=0, columnspan=2, sticky="w")
        pw1, pw2 = tk.StringVar(), tk.StringVar()
        ttk.Label(body, text="Password").grid(row=1, column=0, sticky="w", pady=(px(12), 0))
        e1 = ttk.Entry(body, textvariable=pw1, show="•", width=28)
        e1.grid(row=1, column=1, sticky="ew", pady=(px(12), 0), padx=(px(8), 0))
        ttk.Label(body, text="Type it again").grid(row=2, column=0, sticky="w", pady=(px(6), 0))
        e2 = ttk.Entry(body, textvariable=pw2, show="•", width=28)
        e2.grid(row=2, column=1, sticky="ew", pady=(px(6), 0), padx=(px(8), 0))
        no_print = tk.BooleanVar(value=False)
        ttk.Checkbutton(body, text="Do not allow printing or copying text", variable=no_print).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(px(10), 0))
        ttk.Label(body, text="Keep the password safe: it cannot be recovered.", style="Hint.TLabel").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(px(6), 0))
        result = []

        def ok(_e=None):
            if len(pw1.get()) < 4:
                messagebox.showerror("Protected copy", "Use a password of 4 characters or more.", parent=win)
                return
            if pw1.get() != pw2.get():
                messagebox.showerror("Protected copy", "The two passwords are not the same.", parent=win)
                return
            result.append((pw1.get(), no_print.get()))
            win.destroy()

        buttons = ttk.Frame(body)
        buttons.grid(row=5, column=0, columnspan=2, sticky="e", pady=(px(16), 0))
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(buttons, text="Save copy…", style="Primary.TButton", command=ok).pack(side="right",
                                                                                         padx=(0, px(6)))
        win.bind("<Return>", ok)
        win.bind("<Escape>", lambda e: win.destroy())
        self._show_dialog(win, e1)
        if result:
            self.save_protected(*result[0])

    def save_protected(self, password: str, restrict: bool = False, path: str | None = None) -> bool:
        folder, base = self._base_name()
        if path is None:
            path = filedialog.asksaveasfilename(parent=self.root, title="Save the protected copy as",
                                                defaultextension=".pdf", initialdir=folder,
                                                initialfile=base + "_protected.pdf",
                                                filetypes=[("PDF files", "*.pdf")])
            if not path:
                return False
        perms = -1
        if restrict:
            perms = int(pymupdf.PDF_PERM_ACCESSIBILITY)
        self._busy(True)
        try:
            self.engine.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password,
                             owner_pw=password + "•owner" if restrict else password, permissions=perms)
        except Exception as e:
            self._busy(False)
            messagebox.showerror(APP_NAME, f"Could not save the protected copy:\n{e}", parent=self.root)
            return False
        self._busy(False)
        self.set_status(f"Saved a password-protected copy: {path}")
        return True

    # ------------------------------------------------------------------
    # Review
    # ------------------------------------------------------------------
    FIELDS = (("title", "Title"), ("author", "Author"), ("subject", "Subject"), ("keywords", "Keywords"))

    def export_diagnostics(self):
        """Save logs and system facts (no documents, no file names) as a zip."""
        from . import __version__, diagnostics
        dest = filedialog.asksaveasfilename(
            parent=self.root, title="Export diagnostics", defaultextension=".zip",
            initialfile="PDF Text Editor diagnostics.zip", filetypes=[("Zip file", "*.zip")])
        if not dest:
            return
        try:
            diagnostics.export(dest, data_dir(), "PDF Text Editor", __version__)
        except OSError as e:
            messagebox.showerror("Export diagnostics", f"Could not write the file: {e.strerror or e}", parent=self.root)
            return
        messagebox.showinfo("Export diagnostics",
                            "Saved. The file holds the app's log files and basic facts about this computer. "
                            "It holds no documents or file names. Nothing was sent anywhere.", parent=self.root)

    def properties_dialog(self):
        """Show the file's facts and change its title, author, subject and keywords."""
        if not self.engine:
            return
        self.commit_edit()
        doc = self.engine.doc
        meta = doc.metadata or {}
        win, body = self._dialog("Document properties")
        px = self.px
        vars_ = {}
        for i, (key, label) in enumerate(self.FIELDS):
            ttk.Label(body, text=label).grid(row=i, column=0, sticky="w", pady=(0, px(6)))
            v = tk.StringVar(value=meta.get(key) or "")
            ttk.Entry(body, textvariable=v, width=44).grid(row=i, column=1, sticky="ew", pady=(0, px(6)),
                                                           padx=(px(10), 0))
            vars_[key] = v
        r = len(self.FIELDS)
        ttk.Separator(body).grid(row=r, column=0, columnspan=2, sticky="ew", pady=px(8))
        path = self.save_path or self.path or ""
        try:
            size = f"{os.path.getsize(path) / 1024:,.0f} KB"
        except OSError:
            size = "–"
        page = doc[self.pno].rect
        facts = [("File", os.path.basename(path)), ("Pages", str(doc.page_count)),
                 ("Page size", f"{page.width / 72 * 25.4:.0f} × {page.height / 72 * 25.4:.0f} mm"),
                 ("File size", size), ("PDF made by", meta.get("producer") or "–"),
                 ("Created with", meta.get("creator") or "–"),
                 ("Password", "yes" if self.engine.password else "no")]
        for j, (label, value) in enumerate(facts):
            ttk.Label(body, text=label, style="Muted.TLabel").grid(row=r + 1 + j, column=0, sticky="w")
            ttk.Label(body, text=value).grid(row=r + 1 + j, column=1, sticky="w", padx=(px(10), 0))
        result = []

        def ok(_e=None):
            result.append({k: v.get().strip() for k, v in vars_.items()})
            win.destroy()

        buttons = ttk.Frame(body)
        buttons.grid(row=r + 2 + len(facts), column=0, columnspan=2, sticky="e", pady=(px(16), 0))
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(buttons, text="OK", style="Primary.TButton", command=ok).pack(side="right", padx=(0, px(6)))
        win.bind("<Return>", ok)
        win.bind("<Escape>", lambda e: win.destroy())
        self._show_dialog(win, body)
        if result:
            self.set_properties(result[0])

    def set_properties(self, values: dict):
        doc = self.engine.doc
        meta = dict(doc.metadata or {})
        changed = {k: v for k, v in values.items() if (meta.get(k) or "") != v}
        if not changed:
            self.set_status("The document properties are unchanged.")
            return None

        def action():
            meta.update(changed)
            doc.set_metadata({k: v for k, v in meta.items() if k != "format" and k != "encryption"})
            return {"replaced": len(changed)}

        return self.apply_change(action, lambda rep: "Changed the document properties: "
                                 + ", ".join(dict(self.FIELDS)[k].lower() for k in changed) + ".")
