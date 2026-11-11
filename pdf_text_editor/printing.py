"""Printing with Windows' own print dialog and GDI (no extra programs).

Each page is drawn by MuPDF into a picture and sent to the printer with
StretchDIBits, so what prints is exactly what the app shows: the current
document with its unsaved edits, comments and form values. Pages are turned
to match the paper and pages larger than the printable area are shrunk;
smaller pages print at their real size, centred on the paper."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes as wt

# PrintDlg flags
PD_ALLPAGES = 0x0
PD_PAGENUMS = 0x2
PD_NOSELECTION = 0x4
PD_COLLATE = 0x10
PD_RETURNDC = 0x100
PD_USEDEVMODECOPIESANDCOLLATE = 0x40000
# GetDeviceCaps
HORZRES, VERTRES = 8, 10
LOGPIXELSX, LOGPIXELSY = 88, 90
PHYSICALWIDTH, PHYSICALHEIGHT = 110, 111
PHYSICALOFFSETX, PHYSICALOFFSETY = 112, 113

MAX_DPI = 300          # pictures sent to the printer are at most this sharp


class PRINTDLGW(ctypes.Structure):
    _fields_ = [("lStructSize", wt.DWORD), ("hwndOwner", wt.HWND), ("hDevMode", wt.HGLOBAL),
                ("hDevNames", wt.HGLOBAL), ("hDC", wt.HDC), ("Flags", wt.DWORD), ("nFromPage", wt.WORD),
                ("nToPage", wt.WORD), ("nMinPage", wt.WORD), ("nMaxPage", wt.WORD), ("nCopies", wt.WORD),
                ("hInstance", wt.HINSTANCE), ("lCustData", wt.LPARAM), ("lpfnPrintHook", ctypes.c_void_p),
                ("lpfnSetupHook", ctypes.c_void_p), ("lpPrintTemplateName", wt.LPCWSTR),
                ("lpSetupTemplateName", wt.LPCWSTR), ("hPrintTemplate", wt.HGLOBAL),
                ("hSetupTemplate", wt.HGLOBAL)]


class DOCINFOW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_int), ("lpszDocName", wt.LPCWSTR), ("lpszOutput", wt.LPCWSTR),
                ("lpszDatatype", wt.LPCWSTR), ("fwType", wt.DWORD)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class PrintError(Exception):
    pass


_api = None


def _apis():
    global _api
    if _api is None:
        if sys.platform != "win32":
            raise PrintError("Printing is available on Windows only.")
        gdi, comdlg, kernel = ctypes.windll.gdi32, ctypes.windll.comdlg32, ctypes.windll.kernel32
        comdlg.PrintDlgW.argtypes = [ctypes.POINTER(PRINTDLGW)]
        comdlg.PrintDlgW.restype = wt.BOOL
        comdlg.CommDlgExtendedError.restype = wt.DWORD
        gdi.CreateDCW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p]
        gdi.CreateDCW.restype = wt.HDC
        gdi.DeleteDC.argtypes = [wt.HDC]
        gdi.GetDeviceCaps.argtypes = [wt.HDC, ctypes.c_int]
        gdi.StartDocW.argtypes = [wt.HDC, ctypes.POINTER(DOCINFOW)]
        for name in ("StartPage", "EndPage", "EndDoc", "AbortDoc"):
            getattr(gdi, name).argtypes = [wt.HDC]
        gdi.SetStretchBltMode.argtypes = [wt.HDC, ctypes.c_int]
        gdi.SetBrushOrgEx.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        gdi.StretchDIBits.argtypes = [wt.HDC] + [ctypes.c_int] * 8 + [ctypes.c_void_p, ctypes.c_void_p,
                                                                     wt.UINT, wt.DWORD]
        kernel.GlobalFree.argtypes = [wt.HGLOBAL]
        kernel.GlobalFree.restype = wt.HGLOBAL
        _api = (gdi, comdlg, kernel)
    return _api


class Job:
    """What the user chose in the print dialog."""

    def __init__(self, hdc, pages: list, copies: int = 1, output: str | None = None):
        self.hdc = hdc
        self.pages = pages
        self.copies = max(1, copies)
        self.output = output

    def close(self):
        if self.hdc:
            _apis()[0].DeleteDC(self.hdc)
            self.hdc = None


def ask(owner_hwnd: int, page_count: int, current: int = 0) -> Job | None:
    """Show Windows' print dialog. Returns None when the user cancels."""
    gdi, comdlg, kernel = _apis()
    pd = PRINTDLGW()
    pd.lStructSize = ctypes.sizeof(PRINTDLGW)
    pd.hwndOwner = owner_hwnd
    pd.Flags = PD_RETURNDC | PD_NOSELECTION | PD_USEDEVMODECOPIESANDCOLLATE | PD_ALLPAGES
    pd.nMinPage, pd.nMaxPage = 1, max(1, page_count)
    pd.nFromPage = pd.nToPage = current + 1
    pd.nCopies = 1
    ok = comdlg.PrintDlgW(ctypes.byref(pd))
    try:
        if not ok:
            err = comdlg.CommDlgExtendedError()
            if err:
                raise PrintError(f"Windows could not open the print dialog (code {err:#x}). "
                                 "Is a printer installed?")
            return None
        if not pd.hDC:
            raise PrintError("Windows gave no printer to print on.")
        if pd.Flags & PD_PAGENUMS:
            lo, hi = sorted((pd.nFromPage, pd.nToPage))
            pages = list(range(max(lo, 1) - 1, min(hi, page_count)))
        else:
            pages = list(range(page_count))
        # With PD_USEDEVMODECOPIESANDCOLLATE nCopies is 1 when the printer makes the
        # copies itself, and the number to print here when it cannot.
        return Job(pd.hDC, pages, pd.nCopies)
    finally:
        for h in (pd.hDevMode, pd.hDevNames):
            if h:
                kernel.GlobalFree(h)


def printer_job(printer: str, pages: list, output: str | None = None) -> Job:
    """A job on a printer named directly (used by the tests, with `output`
    set so "Microsoft Print to PDF" writes a file without asking)."""
    gdi = _apis()[0]
    hdc = gdi.CreateDCW("WINSPOOL", printer, None, None)
    if not hdc:
        raise PrintError(f"No printer called {printer!r}.")
    return Job(hdc, pages, 1, output)


def _place(page_w: float, page_h: float, caps: dict) -> tuple:
    """Where a page of page_w x page_h points goes in the printable area,
    in device pixels: (x, y, width, height)."""
    dx, dy = caps["dpi_x"] / 72.0, caps["dpi_y"] / 72.0
    w, h = page_w * dx, page_h * dy
    area_w, area_h = caps["width"], caps["height"]
    scale = min(1.0, area_w / w, area_h / h)          # shrink oversized pages only
    w, h = w * scale, h * scale
    # centre on the paper, then keep inside the printable area
    x = (caps["paper_w"] - w) / 2 - caps["off_x"]
    y = (caps["paper_h"] - h) / 2 - caps["off_y"]
    x = min(max(x, 0), area_w - w)
    y = min(max(y, 0), area_h - h)
    return int(round(x)), int(round(y)), max(1, int(round(w))), max(1, int(round(h)))


def _caps(hdc) -> dict:
    g = _apis()[0].GetDeviceCaps
    caps = {"width": g(hdc, HORZRES), "height": g(hdc, VERTRES), "dpi_x": g(hdc, LOGPIXELSX),
            "dpi_y": g(hdc, LOGPIXELSY), "paper_w": g(hdc, PHYSICALWIDTH), "paper_h": g(hdc, PHYSICALHEIGHT),
            "off_x": g(hdc, PHYSICALOFFSETX), "off_y": g(hdc, PHYSICALOFFSETY)}
    if caps["width"] <= 0 or caps["height"] <= 0 or caps["dpi_x"] <= 0 or caps["dpi_y"] <= 0:
        raise PrintError("The printer did not report its page size.")
    if caps["paper_w"] <= 0:
        caps["paper_w"], caps["off_x"] = caps["width"], 0
    if caps["paper_h"] <= 0:
        caps["paper_h"], caps["off_y"] = caps["height"], 0
    return caps


def _bgr_rows(pix) -> tuple:
    """The pixmap's pixels as 24-bit BGR rows padded to 4 bytes, for a DIB."""
    w, h, stride = pix.width, pix.height, pix.stride
    data = bytearray(pix.samples)
    data[0::3], data[2::3] = data[2::3], data[0::3]          # RGB -> BGR
    row = w * 3
    pad = (-row) % 4
    if pad == 0 and stride == row:
        return bytes(data), row
    out = bytearray()
    zeros = b"\0" * pad
    for y in range(h):
        out += data[y * stride:y * stride + row] + zeros
    return bytes(out), row + pad


def print_pages(doc, job: Job, title: str = "PDF", progress=None) -> int:
    """Print job.pages of a PyMuPDF document. Returns the number of pages
    sent. `progress(i, n)` is called before each page; returning False
    stops the job (it is then cancelled at the printer)."""
    import pymupdf

    gdi = _apis()[0]
    hdc = job.hdc
    caps = _caps(hdc)
    paper_landscape = caps["width"] > caps["height"]
    info = DOCINFOW()
    info.cbSize = ctypes.sizeof(DOCINFOW)
    info.lpszDocName = title[:200] or "PDF"
    info.lpszOutput = job.output
    if gdi.StartDocW(hdc, ctypes.byref(info)) <= 0:
        raise PrintError("The printer did not accept the job (it may be offline or the output was cancelled).")
    sequence = [p for _ in range(job.copies) for p in job.pages]
    sent = 0
    try:
        gdi.SetStretchBltMode(hdc, 4)            # HALFTONE: smooth when shrinking
        gdi.SetBrushOrgEx(hdc, 0, 0, None)
        for i, pno in enumerate(sequence):
            if progress is not None and progress(i, len(sequence)) is False:
                gdi.AbortDoc(hdc)
                return sent
            page = doc[pno]
            rect = page.rect
            turn = (rect.width > rect.height) != paper_landscape and abs(rect.width - rect.height) > 1
            pw, ph = (rect.height, rect.width) if turn else (rect.width, rect.height)
            x, y, w, h = _place(pw, ph, caps)
            zoom = min(w / pw, MAX_DPI / 72.0)
            mat = pymupdf.Matrix(zoom, zoom)
            if turn:
                mat = mat.prerotate(90)
            pix = page.get_pixmap(matrix=mat, alpha=False, colorspace=pymupdf.csRGB)
            bits, _row = _bgr_rows(pix)
            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth, bmi.biHeight = pix.width, -pix.height    # top-down rows
            bmi.biPlanes, bmi.biBitCount = 1, 24
            if gdi.StartPage(hdc) <= 0:
                raise PrintError("The printer stopped the job.")
            done = gdi.StretchDIBits(hdc, x, y, w, h, 0, 0, pix.width, pix.height, bits,
                                     ctypes.byref(bmi), 0, 0x00CC0020)
            if done == 0:
                raise PrintError(f"The printer could not take page {pno + 1}.")
            if gdi.EndPage(hdc) <= 0:
                raise PrintError("The printer stopped the job.")
            sent += 1
    except BaseException:
        gdi.AbortDoc(hdc)
        raise
    if gdi.EndDoc(hdc) <= 0:
        raise PrintError("The printer did not finish the job.")
    return sent
