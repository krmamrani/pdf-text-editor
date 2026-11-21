"""Reliability tests: damaged input, safe saving, recovery copies, signatures.

    python -m pytest tests/test_reliability.py      (or)    python tests/test_reliability.py

Saved files are checked with pypdf and Poppler's pdftotext (when present), not
only with the engine that wrote them.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
CORPUS = os.path.join(HERE, "corpus")

import pymupdf  # noqa: E402
import pypdf  # noqa: E402

from pdf_text_editor import safeio  # noqa: E402
from pdf_text_editor.engine import EditError, PdfTextEngine  # noqa: E402


def corpus(name):
    with open(os.path.join(CORPUS, name), "rb") as fh:
        return fh.read()


def independent_text(path):
    """Text of a PDF as read by pypdf, and by pdftotext when it is installed."""
    out = ["".join(p.extract_text() or "" for p in pypdf.PdfReader(path).pages)]
    exe = shutil.which("pdftotext")
    if exe:
        r = subprocess.run([exe, "-q", path, "-"], capture_output=True)
        assert r.returncode == 0, r.stderr
        out.append(r.stdout.decode("utf-8", "replace"))
    return out


# ---------------------------------------------------------------- damaged input
def test_damaged_files_fail_cleanly_or_open_repaired():
    for name in ("empty.pdf", "not_a_pdf.pdf"):
        try:
            PdfTextEngine(corpus(name))
        except EditError:
            pass
        else:
            raise AssertionError(f"{name} should be refused with a clear message")
    for name in ("truncated.pdf", "corrupted.pdf"):
        try:
            eng = PdfTextEngine(corpus(name))
        except EditError:
            continue          # refused with a message: acceptable
        assert eng.page_count >= 1
        assert eng.repaired, f"{name}: damage must be reported to the user"
        for pno in range(eng.page_count):     # every page must render or fail inside the engine
            try:
                eng.doc[pno].get_pixmap(dpi=30)
            except Exception:
                pass


def test_password_needs_password():
    try:
        PdfTextEngine(corpus("password.pdf"))
    except EditError as e:
        assert "password" in str(e).lower()
    else:
        raise AssertionError("opened without password")
    eng = PdfTextEngine(corpus("password.pdf"), "test")
    assert eng.page_count == 2


# ---------------------------------------------------------------- saving
def test_save_roundtrip_independent_readers():
    d = tempfile.mkdtemp()
    eng = PdfTextEngine(corpus("text20.pdf"))
    eng.add_text(0, (100, 400), "Roundtrip marker 4711")
    dst = os.path.join(d, "out.pdf")
    eng.save(dst)
    assert len(pypdf.PdfReader(dst).pages) == 20
    for text in independent_text(dst):
        assert "Roundtrip marker 4711" in text
    assert not [f for f in os.listdir(d) if f != "out.pdf"], "temporary files left behind"


def test_failed_save_keeps_original_intact():
    d = tempfile.mkdtemp()
    dst = os.path.join(d, "keep.pdf")
    original = corpus("text20.pdf")
    open(dst, "wb").write(original)
    eng = PdfTextEngine(original)
    eng.add_text(0, (100, 400), "should not land")

    def boom(_data):
        raise safeio.SaveError("simulated failure after writing the temporary file")
    try:
        eng.save(dst, verify_hook=boom)
    except safeio.SaveError:
        pass
    else:
        raise AssertionError("save should have failed")
    assert open(dst, "rb").read() == original, "original changed by a failed save"
    assert os.listdir(d) == ["keep.pdf"], os.listdir(d)


def test_save_into_missing_folder_reports_cleanly():
    eng = PdfTextEngine(corpus("text20.pdf"))
    try:
        eng.save(os.path.join(tempfile.mkdtemp(), "gone", "x.pdf"))
    except safeio.SaveError as e:
        assert "folder" in str(e)
    else:
        raise AssertionError("expected SaveError")


def test_save_to_locked_file_reports_and_keeps_original():
    if os.name != "nt":
        return
    import msvcrt   # noqa: F401
    d = tempfile.mkdtemp()
    dst = os.path.join(d, "locked.pdf")
    original = corpus("text20.pdf")
    open(dst, "wb").write(original)
    # open without FILE_SHARE_DELETE, as Acrobat-style readers do
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wintypes.HANDLE
    h = k32.CreateFileW(dst, 0x80000000, 0x1, None, 3, 0x80, None)   # GENERIC_READ, FILE_SHARE_READ
    assert h != wintypes.HANDLE(-1).value
    try:
        eng = PdfTextEngine(original)
        eng.add_text(0, (100, 400), "x")
        try:
            eng.save(dst)
        except safeio.SaveError as e:
            assert "another program" in str(e) or "did not allow" in str(e), str(e)
        else:
            raise AssertionError("save over a locked file should fail")
    finally:
        k32.CloseHandle(h)
    assert open(dst, "rb").read() == original
    assert os.listdir(d) == ["locked.pdf"], os.listdir(d)


def test_encrypted_save_is_verified():
    d = tempfile.mkdtemp()
    eng = PdfTextEngine(corpus("text20.pdf"))
    dst = os.path.join(d, "enc.pdf")
    eng.save(dst, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw1", owner_pw="pw1")
    assert b"/Encrypt" in open(dst, "rb").read()    # pypdf would need `cryptography` for AES
    chk = pymupdf.open(dst)
    assert chk.needs_pass and not chk.authenticate("wrong") and chk.authenticate("pw1")
    assert chk.page_count == 20


def test_snapshot_reuse_always_matches_the_document():
    """snapshot() hands back the last bytes while MuPDF reports no change:
    after any mix of edits, restores, saves and plain reading, the bytes must
    always hold exactly what the document shows."""
    import random
    from pdf_text_editor.engine import doc_bytes

    def state(doc):
        return [(tuple(p.rect), p.rotation, p.get_text(), len(list(p.annots()))) for p in doc]

    rnd = random.Random(7)
    for name in ("text20.pdf", "scan_hires.pdf", "forms_annots.pdf", "truncated.pdf", "password.pdf"):
        try:
            eng = PdfTextEngine(corpus(name), password="test" if name == "password.pdf" else None)
        except EditError:
            continue
        kept = [eng.snapshot()]
        for step in range(25):
            op = rnd.choice(("text", "rotate", "annot", "restore", "save", "read", "snap"))
            pno = rnd.randrange(eng.page_count)
            if op == "text":
                eng.doc[pno].insert_text((60, 60 + 8 * step), f"step {step}")
            elif op == "rotate":
                eng.doc[pno].set_rotation((eng.doc[pno].rotation + 90) % 360)
            elif op == "annot":
                eng.doc[pno].add_highlight_annot(pymupdf.Rect(50, 50, 120, 62))
            elif op == "restore":
                eng.restore(rnd.choice(kept))
            elif op == "save":
                eng.save(os.path.join(tempfile.mkdtemp(), "s.pdf"))
            elif op == "read":
                eng.lines(pno)
                eng.doc[pno].get_pixmap(dpi=20)
            data = eng.snapshot()
            kept.append(data)
            chk = pymupdf.open("pdf", data)
            if chk.needs_pass:
                chk.authenticate("test")
            assert state(chk) == state(eng.doc), (name, step, op)
            fresh = pymupdf.open("pdf", doc_bytes(eng.doc))
            if fresh.needs_pass:
                fresh.authenticate("test")
            assert state(fresh) == state(chk), (name, step, op)


def test_password_file_shows_its_text():
    """PyMuPDF blanks the pages if needs_pass is read after authenticate."""
    eng = PdfTextEngine(corpus("password.pdf"), password="test")
    assert "Secret - page 1" in eng.doc[0].get_text()
    assert "Secret - page 1" in eng.doc[0].get_text()  # stays after a second read
    assert any("Secret" in ln.text for ln in eng.lines(0))


def test_cut_off_file_saves_with_password():
    """truncated.pdf lists 20 pages but only 14 were written: the missing ones
    become empty pages, so new objects cannot take their numbers (O7)."""
    eng = PdfTextEngine(corpus("truncated.pdf"))
    assert eng.repaired and eng.page_count == 20
    text = [eng.doc[i].get_text() for i in range(20)]
    for opts in ({}, dict(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")):
        dst = os.path.join(tempfile.mkdtemp(), "out.pdf")
        eng.save(dst, **opts)
        chk = pymupdf.open(dst)
        assert not chk.needs_pass or chk.authenticate("pw")
        assert chk.page_count == 20 and [p.get_text() for p in chk] == text
        assert tuple(chk[19].rect) == tuple(eng.doc[19].rect)


# ---------------------------------------------------------------- change detection
def test_stamp_detects_external_change():
    d = tempfile.mkdtemp()
    p = os.path.join(d, "a.pdf")
    open(p, "wb").write(b"one")
    s1 = safeio.stamp(p)
    time.sleep(0.05)
    open(p, "wb").write(b"two!")
    assert safeio.stamp(p) != s1
    assert safeio.stamp(os.path.join(d, "missing.pdf")) is None


# ---------------------------------------------------------------- recovery copies
def test_recovery_roundtrip_and_orphans():
    d = tempfile.mkdtemp()
    rec = safeio.Recovery(d)
    data = corpus("text20.pdf")
    rec.write(data, {"path": "C:/x/report.pdf", "name": "report.pdf"})
    assert safeio.Recovery.orphans(d) == [], "a live window's copy is not an orphan"
    # pretend the window died: rewrite the pid as one that does not exist
    import json
    meta = json.load(open(rec.info, encoding="utf-8"))
    meta["pid"] = 999999
    open(rec.info, "w", encoding="utf-8").write(json.dumps(meta))
    found = safeio.Recovery.orphans(d)
    assert len(found) == 1 and found[0]["name"] == "report.pdf"
    assert open(found[0]["pdf_path"], "rb").read() == data
    safeio.Recovery.discard(found[0])
    assert safeio.Recovery.orphans(d) == []


def test_recovery_expires_old_copies():
    d = tempfile.mkdtemp()
    rec = safeio.Recovery(d)
    rec.write(b"%PDF-old", {"path": None, "name": "old.pdf"})
    import json
    meta = json.load(open(rec.info, encoding="utf-8"))
    meta.update(pid=999999, time=time.time() - 30 * 86400)
    open(rec.info, "w", encoding="utf-8").write(json.dumps(meta))
    assert safeio.Recovery.orphans(d) == []
    assert not os.path.exists(rec.pdf), "expired copy must be deleted"


# ---------------------------------------------------------------- signatures
def test_signed_document_detected():
    eng = PdfTextEngine(corpus("signed.pdf"))
    assert eng.signatures(), "signature field with a value must be reported"
    assert not PdfTextEngine(corpus("text20.pdf")).signatures()


def test_markup_comment_shows_only_the_marked_words():
    """The Annotate list used to read the padded annotation rect and showed
    neighbouring letters ("n Monday 2", "Thank you for March at 9:00 i")."""
    from pdf_text_editor import tools
    for rotation in (0, 90):
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 100), "Thank you. Please come in on Monday 2", fontsize=12)
        page.insert_text((72, 116), "March at 9:00 in room 4, and pay 2,400 MAD, thanks.", fontsize=12)
        page.add_highlight_annot(page.search_for("Monday 2") + page.search_for("March at 9:00"))
        page.add_underline_annot(page.search_for("2,400 MAD"))
        page.add_strikeout_annot(page.search_for("room 4"))
        page.set_rotation(rotation)
        eng = PdfTextEngine(doc.tobytes())
        got = {a["type"]: a["marked"] for a in tools.list_annots(eng, 0)}
        assert got == {"Highlight": "Monday 2 March at 9:00", "Underline": "2,400 MAD",
                       "StrikeOut": "room 4"}, (rotation, got)


# ---------------------------------------------------------------- engine resources
def test_restore_closes_previous_document():
    eng = PdfTextEngine(corpus("text20.pdf"))
    old = eng.doc
    eng.restore(eng.snapshot())
    assert old.is_closed, "undo/redo must release the document it replaces"


def test_undo_pack_roundtrip_text_and_incompressible():
    from pdf_text_editor.app import pack, unpack
    text = PdfTextEngine(corpus("long500.pdf")).snapshot()
    p = pack(text)
    assert unpack(p) == text and len(p) < len(text) // 2, "text PDFs should be compressed"
    noise = os.urandom(5 * 2**20)                     # like already-compressed scan images
    p = pack(noise)
    assert unpack(p) == noise and len(p) == len(noise) + 1, "incompressible data stored as is"
    assert unpack(pack(b"%PDF-1.7 small")) == b"%PDF-1.7 small"


def test_diagnostics_zip_has_logs_and_no_documents():
    import json
    import zipfile
    from pdf_text_editor import diagnostics
    data = tempfile.mkdtemp()
    os.makedirs(os.path.join(data, "logs"))
    os.makedirs(os.path.join(data, "recovery"))
    open(os.path.join(data, "logs", "app.log"), "w").write("start\n")
    open(os.path.join(data, "recovery", "1-a.pdf"), "wb").write(corpus("text20.pdf"))
    dest = os.path.join(tempfile.mkdtemp(), "diag.zip")
    diagnostics.export(dest, data, "PDF Text Editor", "1.0.0")
    with zipfile.ZipFile(dest) as z:
        names = z.namelist()
        assert "logs/app.log" in names and "system.json" in names
        assert not any(n.lower().endswith(".pdf") for n in names)
        assert json.loads(z.read("system.json"))["version"] == "1.0.0"
    assert not os.path.exists(dest + ".part")



def test_fast_writer_matches_pymupdf():
    """Snapshots and saves are written into MuPDF's buffer: same bytes as tobytes."""
    from pdf_text_editor.engine import doc_bytes
    for name in ("text20.pdf", "forms_annots.pdf", "multilingual.pdf", "signed.pdf"):
        data = open(os.path.join(CORPUS, name), "rb").read()
        for opts in ({}, {"garbage": 4, "deflate": True}, {"garbage": 3, "clean": True}):
            a = pymupdf.open("pdf", data).tobytes(no_new_id=True, **opts)
            b = doc_bytes(pymupdf.open("pdf", data), no_new_id=True, **opts)
            assert a == b, (name, opts)
        enc = doc_bytes(pymupdf.open("pdf", data), encryption=pymupdf.PDF_ENCRYPT_AES_256,
                        user_pw="pw", owner_pw="pw", garbage=4, deflate=True)
        d = pymupdf.open("pdf", enc)
        assert d.needs_pass and d.authenticate("pw") and d.page_count == pymupdf.open("pdf", data).page_count
    locked = pymupdf.open(os.path.join(CORPUS, "password.pdf"))
    try:
        doc_bytes(locked)
        raise AssertionError("a locked document must not be written")
    except ValueError:
        pass

if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as e:  # noqa: BLE001
                failed += 1
                print("FAIL", name, type(e).__name__, e)
    print("failed:", failed)
    sys.exit(1 if failed else 0)
