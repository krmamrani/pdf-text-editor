"""Window-level safety checks: crash recovery, signed PDFs, damaged files,
files changed by another program, and failed saves.

    python tests/test_app_safety.py

Runs the real App in this process with message boxes answered by the test.
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
CORPUS = os.path.join(HERE, "corpus")
DATA = tempfile.mkdtemp(prefix="pte_safety_")
os.environ["PDF_TEXT_EDITOR_DATA"] = DATA

import tkinter as tk  # noqa: E402
from tkinter import messagebox, simpledialog  # noqa: E402

from pdf_text_editor import app as A  # noqa: E402
from pdf_text_editor import safeio  # noqa: E402

asked = []          # (kind, message) of every dialog shown
answers = []        # queued answers for ask* dialogs


def _dialog(kind):
    def f(title=None, message=None, **kw):
        asked.append((kind, message or ""))
        if kind.startswith("ask"):
            return answers.pop(0) if answers else None
        return "ok"
    return f


for _k in ("showerror", "showwarning", "showinfo", "askyesno", "askyesnocancel", "askokcancel"):
    setattr(messagebox, _k, _dialog(_k))
simpledialog.askstring = lambda *a, **k: None


def make_app():
    root = tk.Tk()
    root.geometry("1100x800")
    app = A.App(root, None)
    root.update()
    return root, app


def pump(root, n=5):
    for _ in range(n):
        root.update()


def work_copy(name):
    d = tempfile.mkdtemp(prefix="pte_doc_")
    dst = os.path.join(d, name)
    shutil.copy(os.path.join(CORPUS, name), dst)
    return dst


def wait_recovery(app, root):
    import time
    for _ in range(100):
        pump(root, 1)
        if os.path.exists(app._recovery.info):
            return True
        time.sleep(0.05)
    return False


def edit(app, text="Safety marker"):
    def action():
        from pdf_text_editor.engine import EditError
        for y in range(60, 820, 18):               # the first free spot on page 1
            try:
                app.engine.add_text(0, (60, y), text)
                return {"replaced": 1}
            except EditError:
                continue
        raise AssertionError("no free spot")
    return app.apply_change(action, lambda r: "added")


# ------------------------------------------------------------------------------
def test_recovery_after_crash():
    src = work_copy("text20.pdf")
    original = open(src, "rb").read()
    root, app = make_app()
    root.after_cancel  # noqa: B018
    app._startup(src)
    pump(root)
    assert app.engine and app.engine.page_count == 20
    assert edit(app, "Recover me 314")
    app._write_recovery()                          # what the 20-second timer does
    assert wait_recovery(app, root), "no recovery copy written"
    # simulate a crash: the window vanishes without closing, its pid is gone
    meta = json.load(open(app._recovery.info, encoding="utf-8"))
    meta["pid"] = 999999
    open(app._recovery.info, "w", encoding="utf-8").write(json.dumps(meta))
    root.destroy()

    asked.clear()
    answers[:] = [True]                            # "Yes: open the recovered changes"
    root, app = make_app()
    app._startup(None)
    pump(root)
    assert any("closed unexpectedly" in m for _, m in asked), asked
    assert app.engine is not None and app.dirty, "recovered document must be open and unsaved"
    assert app.save_path is None, "the first save must ask where to write"
    assert "Recover me 314" in app.engine.doc[0].get_text()
    assert open(src, "rb").read() == original, "the original file must not be touched"
    left = [m for m in safeio.Recovery.orphans(DATA)]
    assert not left, "the old recovery copy must be gone once reopened"
    app._clear_recovery()
    root.destroy()


def test_recovery_declined_deletes_copy():
    rec = safeio.Recovery(DATA)
    rec.write(open(os.path.join(CORPUS, "text20.pdf"), "rb").read(), {"path": None, "name": "x.pdf"})
    meta = json.load(open(rec.info, encoding="utf-8"))
    meta["pid"] = 999999
    open(rec.info, "w", encoding="utf-8").write(json.dumps(meta))
    answers[:] = [False]                           # "No: delete"
    root, app = make_app()
    app._startup(None)
    pump(root)
    assert app.engine is None
    assert not os.path.exists(rec.pdf)
    root.destroy()


def test_save_clears_recovery_and_close_clears_too():
    src = work_copy("text20.pdf")
    root, app = make_app()
    app.open_file(src)
    edit(app)
    app._write_recovery()
    assert wait_recovery(app, root)
    out = os.path.join(os.path.dirname(src), "saved.pdf")
    assert app._write(out)
    assert not os.path.exists(app._recovery.info), "saving must remove the recovery copy"
    edit(app, "again")
    app._write_recovery()
    assert wait_recovery(app, root)
    answers[:] = [False]                           # "Save changes?" -> No
    app.on_close()
    assert not os.listdir(os.path.join(DATA, "recovery")), "closing normally leaves no recovery copy"


def test_password_pdf_gets_no_recovery_copy():
    root, app = make_app()
    simpledialog.askstring = lambda *a, **k: "test"
    try:
        assert app.open_file(work_copy("password.pdf"))
    finally:
        simpledialog.askstring = lambda *a, **k: None
    edit(app)
    app._write_recovery()
    pump(root)
    assert not os.path.exists(app._recovery.pdf), "no unprotected copy of a protected PDF on disk"
    app.version = app.saved_version
    root.destroy()


def test_signed_pdf_warns_before_first_change():
    root, app = make_app()
    app.open_file(work_copy("signed.pdf"))
    asked.clear()
    answers[:] = [False]                           # "Edit anyway?" -> No
    assert edit(app) is None
    assert not app.dirty and any("digitally signed" in m for _, m in asked)
    answers[:] = [True]
    assert edit(app)
    assert app.dirty
    asked.clear()
    assert edit(app, "second")                     # asked once only
    assert not any("digitally signed" in m for _, m in asked)
    app.version = app.saved_version
    root.destroy()


def test_damaged_pdf_warns_on_open():
    root, app = make_app()
    asked.clear()
    ok = app.open_file(work_copy("corrupted.pdf"))
    assert ok and any(k == "showwarning" and "damaged" in m for k, m in asked), asked
    asked.clear()
    assert not app.open_file(work_copy("not_a_pdf.pdf"))
    assert any(k == "showerror" and "not a PDF" in m for k, m in asked), asked
    asked.clear()
    assert not app.open_file(work_copy("empty.pdf"))
    assert any("empty" in m for _, m in asked), asked
    root.destroy()


def test_external_change_is_not_overwritten_silently():
    src = work_copy("text20.pdf")
    root, app = make_app()
    app.open_file(src)
    edit(app)
    out = os.path.join(os.path.dirname(src), "mine.pdf")
    assert app._write(out)
    app.save_path = os.path.abspath(out)
    other = b"%PDF-1.7 written by another program"
    import time
    time.sleep(0.05)
    open(out, "wb").write(other)
    edit(app, "more")
    asked.clear()
    answers[:] = [False]                           # "Replace it?" -> No
    assert not app._write(out)
    assert open(out, "rb").read() == other
    assert any("changed by another program" in m for _, m in asked)
    answers[:] = [True]
    assert app._write(out)
    assert open(out, "rb").read() != other
    root.destroy()


def test_failed_save_message_says_nothing_changed():
    root, app = make_app()
    app.open_file(work_copy("text20.pdf"))
    edit(app)
    asked.clear()
    assert not app._write(os.path.join(tempfile.mkdtemp(), "missing", "x.pdf"))
    assert any(k == "showerror" and "Nothing on disk was changed" in m for k, m in asked), asked
    assert app.dirty
    app.version = app.saved_version
    root.destroy()


def test_log_file_has_no_document_names():
    A.setup_logging()
    root, app = make_app()
    app.open_file(work_copy("corrupted.pdf"))
    try:
        app.engine.save(os.path.join(tempfile.mkdtemp(), "nope", "secret-name.pdf"))
    except safeio.SaveError:
        A.log.warning("save failed: SaveError")
    root.destroy()
    for h in A.log.handlers:
        h.flush()
    text = open(os.path.join(DATA, "logs", "app.log"), encoding="utf-8").read()
    assert "start PDF Text Editor" in text
    assert "corrupted" not in text and "secret-name" not in text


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
