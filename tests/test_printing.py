"""Printing checks, using Windows' "Microsoft Print to PDF" printer with an
output file (so no dialog appears). Skipped when that printer is missing.

    python tests/test_printing.py
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
CORPUS = os.path.join(HERE, "corpus")
os.environ["PDF_TEXT_EDITOR_DATA"] = tempfile.mkdtemp(prefix="pte_print_")

import pymupdf  # noqa: E402

from pdf_text_editor import printing  # noqa: E402

PRINTER = "Microsoft Print to PDF"


def printer_present() -> bool:
    try:
        printing.printer_job(PRINTER, []).close()
        return True
    except printing.PrintError:
        return False


def wait_file(path, timeout=30.0) -> bool:
    end = time.time() + timeout
    last = -1
    while time.time() < end:
        if os.path.exists(path):
            size = os.path.getsize(path)
            if size > 0 and size == last:
                return True
            last = size
        time.sleep(0.3)
    return False


def ink(page) -> float:
    """Share of non-white pixels of a page (a cheap 'something printed' check)."""
    pix = page.get_pixmap(dpi=30, colorspace=pymupdf.csGRAY)
    s = pix.samples
    return sum(1 for v in s if v < 200) / max(1, len(s))


def test_place_shrinks_only_oversized_pages():
    caps = {"width": 4800, "height": 6600, "dpi_x": 600, "dpi_y": 600, "paper_w": 5100, "paper_h": 6600 + 200,
            "off_x": 150, "off_y": 100}
    x, y, w, h = printing._place(300, 300, caps)            # small: real size, centred on the paper
    assert (w, h) == (2500, 2500) and abs((x + caps["off_x"]) - (5100 - 2500) / 2) <= 1
    x, y, w, h = printing._place(2000, 3000, caps)          # big: shrunk into the printable area
    assert w <= caps["width"] and h <= caps["height"] and x >= 0 and y >= 0
    assert abs(w / h - 2000 / 3000) < 0.01


def test_bgr_rows_pads_and_swaps():
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 3, 2), False)
    pix.set_pixel(0, 0, (10, 20, 30))
    bits, row = printing._bgr_rows(pix)
    assert row == 12 and len(bits) == 24          # 3 px * 3 bytes = 9, padded to 12
    assert bits[0:3] == bytes((30, 20, 10))


def test_print_document_with_unsaved_change():
    if not printer_present():
        print("SKIP: no", PRINTER)
        return
    import tkinter as tk
    from tkinter import messagebox
    from pdf_text_editor import app as A
    for k in ("showerror", "showwarning", "showinfo"):
        setattr(messagebox, k, lambda *a, **kw: "ok")
    d = tempfile.mkdtemp(prefix="pte_doc_")
    src = os.path.join(d, "text20.pdf")
    shutil.copy(os.path.join(CORPUS, "text20.pdf"), src)
    before = open(src, "rb").read()
    root = tk.Tk()
    root.geometry("1100x800")
    app = A.App(root, None)
    root.update()
    try:
        assert app.open_file(src)
        n = app.engine.page_count
        # a big black box on page 1, not saved
        page = app.engine.doc[0]
        page.draw_rect(pymupdf.Rect(100, 300, 500, 600), color=(0, 0, 0), fill=(0, 0, 0))
        out = os.path.join(d, "printed.pdf")
        job = printing.printer_job(PRINTER, [0, n - 1], out)
        sent = app.print_dialog(job=job)
        assert sent == 2, sent
        assert job.hdc is None, "the printer DC must be released"
        assert wait_file(out), "no output from the PDF printer"
        printed = pymupdf.open(out)
        assert printed.page_count == 2, printed.page_count
        assert ink(printed[0]) > ink(printed[1]) + 0.05, "the unsaved box is missing from the print"
        assert "Sent 2 pages" in app.status.cget("text"), app.status.cget("text")
        printed.close()
    finally:
        root.destroy()
    assert open(src, "rb").read() == before, "printing must not change the file"


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                failed += 1
                print("FAIL", name, type(e).__name__, e)
    print("failed:", failed)
    sys.exit(1 if failed else 0)
