"""Benchmark PDF Text Editor on the synthetic corpus.

    python tests/bench.py [startup|ops|all] [--exe path\\to\\PDF Text Editor.exe] [--out results.json]

startup: launches the app in a new process N times and reads the timing hook
         (PDF_TEXT_EDITOR_BENCH) for "shell" (window ready) and "page" (first page drawn).
ops:     runs the real App in this process and times opening, page changes, zoom,
         search, an edit, undo and save, plus memory over repeated open/close.
"""
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CORPUS = os.path.join(HERE, "corpus")
sys.path.insert(0, ROOT)


def stats(xs):
    xs = sorted(xs)
    if not xs:
        return None
    p95 = xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]
    return {"median_ms": round(statistics.median(xs) * 1000, 1), "p95_ms": round(p95 * 1000, 1),
            "n": len(xs)}


def machine():
    import psutil
    try:
        cpu = subprocess.run(["powershell", "-NoProfile", "-c", "(Get-CimInstance Win32_Processor).Name"],
                             capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception:
        cpu = platform.processor()
    import pymupdf
    return {"os": platform.platform(), "cpu": cpu, "cores": psutil.cpu_count(),
            "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
            "python": platform.python_version(), "pymupdf": pymupdf.__version__}


# ---------------------------------------------------------------------------
def startup(exe=None, runs=7):
    res = {}
    cases = [("no_file", None), ("text20", os.path.join(CORPUS, "text20.pdf")),
             ("long500", os.path.join(CORPUS, "long500.pdf")),
             ("heavy_scans", os.path.join(CORPUS, "heavy_scans.pdf"))]
    for name, pdf in cases:
        shell, page = [], []
        for _ in range(runs):
            mark = os.path.join(tempfile.mkdtemp(), "marks.txt")
            env = dict(os.environ, PDF_TEXT_EDITOR_BENCH=mark, PDF_TEXT_EDITOR_BENCH_QUIT="1",
                       PDF_TEXT_EDITOR_DATA=tempfile.mkdtemp())
            cmd = [exe] if exe else [sys.executable, os.path.join(ROOT, "run_editor.py")]
            if pdf:
                cmd.append(pdf)
            t0 = time.time()
            subprocess.run(cmd, env=env, timeout=180)
            marks = {}
            if os.path.exists(mark):
                for line in open(mark, encoding="utf-8"):
                    k, v = line.split()
                    marks[k] = float(v)
            if "shell" in marks:
                shell.append(marks["shell"] - t0)
            if "page" in marks:
                page.append(marks["page"] - t0)
        res[name] = {"shell": stats(shell), "first_page": stats(page) if pdf else None}
        print(name, res[name], flush=True)
    return res


# ---------------------------------------------------------------------------
def ops():
    import psutil
    import tkinter as tk
    from tkinter import messagebox, simpledialog
    os.environ.setdefault("PDF_TEXT_EDITOR_DATA", tempfile.mkdtemp())
    seen = []
    for fn in ("showerror", "showwarning", "showinfo"):
        setattr(messagebox, fn, lambda *a, _fn=fn, **k: seen.append((_fn, a[:2])))
    messagebox.askyesno = lambda *a, **k: False
    messagebox.askyesnocancel = lambda *a, **k: False
    simpledialog.askstring = lambda *a, **k: "test"
    from pdf_text_editor import app as appmod
    import re

    proc = psutil.Process()
    root = tk.Tk()
    root.geometry("1240x860+20+20")
    a = appmod.App(root)
    a._offer_recognition = lambda *x, **k: None
    root.update()
    out = {}

    def timed(fn, n):
        xs = []
        for _ in range(n):
            t = time.perf_counter(); fn(); root.update(); xs.append(time.perf_counter() - t)
        return xs

    for name in ("text20", "long500", "multilingual", "heavy_scans", "scan_hires"):
        path = os.path.join(CORPUS, name + ".pdf")
        r = {}
        t = time.perf_counter(); a.open_file(path); root.update(); r["open_and_first_page_ms"] = round(
            (time.perf_counter() - t) * 1000, 1)
        n = a.engine.page_count
        r["page_change"] = stats(timed(lambda: a.show_page((a.pno + 1) % n), min(15, n * 2)))
        r["zoom_step"] = stats(timed(lambda: a.zoom_by(1.1), 6) + timed(lambda: a.zoom_by(1 / 1.1), 6))
        a.set_fit_width(); root.update()
        r["search_all_pages"] = stats(timed(lambda: a.engine.search(re.compile("growth|page", re.I)), 3))

        def edit():
            a.apply_change(lambda: a.engine.add_text(0, (100, 400), "Benchmark edit"), lambda rep: "x")
        r["edit"] = stats(timed(edit, 4))
        r["undo"] = stats(timed(a.undo, 4))
        dst = os.path.join(tempfile.mkdtemp(), "saved.pdf")
        r["save"] = stats(timed(lambda: a._write(dst), 3))
        r["rss_mb_after"] = round(proc.memory_info().rss / 2**20, 1)
        out[name] = r
        a.saved_version = a.version
        print(name, r, flush=True)

    # repeated open/edit/save/close
    rss = []
    files = [os.path.join(CORPUS, f) for f in ("text20.pdf", "heavy_scans.pdf", "long500.pdf")]
    dst = os.path.join(tempfile.mkdtemp(), "cycle.pdf")
    for i in range(30):
        a.open_file(files[i % 3]); root.update()
        a.apply_change(lambda: a.engine.add_text(0, (100, 400), "cycle"), lambda rep: "x")
        a._write(dst); root.update()
        rss.append(round(proc.memory_info().rss / 2**20, 1))
    out["open_close_cycles_rss_mb"] = rss
    out["peak_working_set_mb"] = round(getattr(proc.memory_info(), "peak_wset", 0) / 2**20, 1)
    out["dialogs_seen"] = [str(s)[:120] for s in seen]
    print("cycles rss", rss)
    print("peak", out["peak_working_set_mb"], "MB")
    root.destroy()
    return out


def main():
    what = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else "all"
    exe = sys.argv[sys.argv.index("--exe") + 1] if "--exe" in sys.argv else None
    dst = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else None
    res = {"machine": machine(), "date": time.strftime("%Y-%m-%d %H:%M"),
           "build": exe or "source (python run_editor.py)"}
    if what in ("startup", "all"):
        res["startup"] = startup(exe)
    if what in ("ops", "all"):
        res["ops"] = ops()
    if dst:
        with open(dst, "w", encoding="utf-8") as fh:
            json.dump(res, fh, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
