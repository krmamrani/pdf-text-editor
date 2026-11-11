"""Find checks: what is found, where its box is, and the progress of a long
first search.

    python tests/test_search.py
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
CORPUS = os.path.join(HERE, "corpus")
os.environ["PDF_TEXT_EDITOR_DATA"] = tempfile.mkdtemp(prefix="pte_search_")

import pymupdf  # noqa: E402

from pdf_text_editor import engine as E  # noqa: E402
from pdf_text_editor.engine import PdfTextEngine  # noqa: E402


def _pdf(draw) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    draw(page)
    return doc.tobytes()


def test_text_drawn_twice_is_found_once():
    def draw(page):
        page.insert_text((72, 100), "Total due 120")
        page.insert_text((72, 100), "Total due 120")      # fake bold: the same text again
        page.insert_text((72, 200), "Total due 120")      # a real second line
    eng = PdfTextEngine(_pdf(draw))
    found = eng.search(PdfTextEngine.compile("total"))
    assert len(found) == 2, [(m.line, m.rect) for m in found]
    assert {round(m.rect.y1) // 50 for m in found} == {2, 4}


def test_match_box_ignores_empty_character_boxes():
    def ch(x0, x1):
        return E.Char("a", "a", (x0, 10), (x0, 0, x1, 12), 0, False)
    line = E.Line(0, 0, (1, 0), pymupdf.Rect(), [ch(10, 15), ch(15, 15), ch(15, 22)], [], pymupdf.Point())
    assert tuple(line.range_rect(0, 3)) == (10, 0, 22, 12)
    assert tuple(line.range_rect(1, 2)) == tuple(pymupdf.Rect())   # only an empty box: empty
    assert tuple(line.range_rect(2, 2)) == tuple(pymupdf.Rect())


def test_right_to_left_and_number_pieces():
    def line(text):
        chars = [E.Char(c, c, (i, 0), (i, 0, i + 1, 1), 0, False) for i, c in enumerate(text)]
        return E.Line(0, 0, (1, 0), pymupdf.Rect(), chars, [], pymupdf.Point())
    assert not line("Hello é").rtl and line("abc שלום").rtl and line("مرحبا").rtl and not line("").rtl
    assert E._is_number(line("2026–2027")) and E._is_number(line(" 1,250.00 "))
    assert E._is_number(line("٢٠٢٦"))
    assert not E._is_number(line("12a")) and not E._is_number(line(" - ")) and not E._is_number(line(""))


def test_first_long_search_reports_progress_and_restores_status():
    import tkinter as tk
    from tkinter import messagebox
    from pdf_text_editor import app as A
    for k in ("showerror", "showwarning", "showinfo"):
        setattr(messagebox, k, lambda *a, **kw: "ok")
    root = tk.Tk()
    root.geometry("1100x800")
    app = A.App(root, None)
    root.update()
    app._offer_recognition = lambda: None
    seen = []
    try:
        assert app.open_file(os.path.join(CORPUS, "long500.pdf"))
        app.set_status("before")
        real = app.set_status
        app.set_status = lambda text: (seen.append(text), real(text))
        app.find_var.set("the")
        assert app.find_all()
        assert any(t.startswith("Reading the text of page 1 of ") for t in seen), seen[:3]
        assert app.status.cget("text") == "before", app.status.cget("text")
        n = len(app.matches)
        seen.clear()
        assert app.find_all() and len(app.matches) == n
        assert not any(t.startswith("Reading the text") for t in seen), "pages are read once"
    finally:
        root.destroy()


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
