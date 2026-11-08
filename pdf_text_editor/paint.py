"""Pictures for the window, made without any image library: PNG files
written by hand (Tk shows PNG with see-through edges), icons drawn by
Windows from its icon font, and rounded boxes with smooth edges for
buttons, fields and cards."""
from __future__ import annotations

import ctypes
import struct
import sys
import zlib
from ctypes import wintypes as wt

ICON_FONTS = ("Segoe Fluent Icons", "Segoe MDL2 Assets")


def png(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    """PNG file data for `rgba`: width * height * 4 bytes, rows top down."""
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)                                   # filter: none
        raw += rgba[y * stride:(y + 1) * stride]

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def _rgb(color: str) -> tuple:
    h = color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


# --------------------------------------------------------------------------
# Rounded boxes
# --------------------------------------------------------------------------
def _coverage(px: float, py: float, w: float, h: float, r: float) -> float:
    """How much of the pixel whose top left corner is (px, py) lies inside
    a w x h box with corners rounded by r (4 x 4 samples)."""
    inside = 0
    for sy in range(4):
        y = py + (sy + 0.5) / 4
        for sx in range(4):
            x = px + (sx + 0.5) / 4
            cx = min(max(x, r), w - r)
            cy = min(max(y, r), h - r)
            if (x - cx) ** 2 + (y - cy) ** 2 <= r * r:
                inside += 1
    return inside / 16


def rounded_box(size: int, radius: float, fill: str | None, border: str | None = None,
                border_width: float = 1.0, inset: float = 0.0) -> bytes:
    """PNG of a size x size rounded box (for a 9-part stretchable image):
    `fill` inside, a `border` line of `border_width` around it, see-through
    outside. `inset` leaves that much empty space all round."""
    return png(size, size, rounded_rgba(size, radius, fill, border, border_width, inset))


def rounded_rgba(size: int, radius: float, fill: str | None, border: str | None = None,
                 border_width: float = 1.0, inset: float = 0.0) -> bytearray:
    """The pixels of rounded_box()."""
    out = bytearray(size * size * 4)
    w = h = size - 2 * inset
    fr = _rgb(fill) if fill else None
    br = _rgb(border) if border else None
    for y in range(size):
        for x in range(size):
            outer = _coverage(x - inset, y - inset, w, h, radius)
            if outer <= 0:
                continue
            if br is not None and border_width > 0:
                b = border_width
                inner = _coverage(x - inset - b, y - inset - b, w - 2 * b, h - 2 * b, max(radius - b, 0.0)) \
                    if w > 2 * b and h > 2 * b else 0.0
                ring = max(outer - inner, 0.0)
            else:
                inner, ring = outer, 0.0
            # mix: the ring in the border colour over the inside in the fill colour
            a_fill = inner if fr is not None else 0.0
            a = ring + a_fill
            if a <= 0:
                continue
            if fr is not None and br is not None:
                col = tuple((br[i] * ring + fr[i] * a_fill) / a for i in range(3))
            elif br is not None:
                col = br
            else:
                col = fr
            i = (y * size + x) * 4
            out[i:i + 4] = bytes((round(col[0]), round(col[1]), round(col[2]), round(min(a, 1.0) * 255)))
    return out


def underline_bar(width: int, height: int, color: str, thickness: int) -> bytes:
    """PNG of a see-through box with a bar of `color` along its bottom (the
    mark under the chosen tab)."""
    out = bytearray(width * height * 4)
    r, g, b = _rgb(color)
    for y in range(height - thickness, height):
        for x in range(width):
            i = (y * width + x) * 4
            out[i:i + 4] = bytes((r, g, b, 255))
    return png(width, height, out)


# --------------------------------------------------------------------------
# Icons from Windows' icon font
# --------------------------------------------------------------------------
class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", wt.LONG), ("cy", wt.LONG)]


_gdi = None


def _gdi32():
    global _gdi
    if _gdi is None:
        g = ctypes.WinDLL("gdi32")
        g.CreateCompatibleDC.restype = wt.HDC
        g.CreateCompatibleDC.argtypes = [wt.HDC]
        g.CreateDIBSection.restype = wt.HBITMAP
        g.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                       wt.HANDLE, wt.DWORD]
        g.CreateFontW.restype = wt.HFONT
        g.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wt.DWORD] * 8 + [wt.LPCWSTR]
        g.SelectObject.restype = wt.HGDIOBJ
        g.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        g.DeleteObject.argtypes = [wt.HGDIOBJ]
        g.DeleteDC.argtypes = [wt.HDC]
        g.SetTextColor.argtypes = [wt.HDC, wt.DWORD]
        g.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
        g.TextOutW.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, wt.LPCWSTR, ctypes.c_int]
        g.GetTextExtentPoint32W.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(_SIZE)]
        g.GetGlyphIndicesW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.WORD), wt.DWORD]
        g.GetGlyphIndicesW.restype = wt.DWORD
        _gdi = g
    return _gdi


def text_mask(text: str, size: int, family: str, box: tuple | None = None, weight: int = 400) -> tuple:
    """Windows draws `text` in `family` at `size` pixels: (width, height,
    coverage bytes 0..255 per pixel, whether every character exists in the
    font). The text is centred in `box` (width, height) when given."""
    if sys.platform != "win32":
        raise OSError("Windows only")
    g = _gdi32()
    dc = g.CreateCompatibleDC(None)
    font = g.CreateFontW(-size, 0, 0, 0, weight, 0, 0, 0, 1, 7, 0, 4, 0, family)   # 4: smooth, not ClearType
    old_font = g.SelectObject(dc, font)
    try:
        ext = _SIZE()
        g.GetTextExtentPoint32W(dc, text, len(text), ctypes.byref(ext))
        idx = (wt.WORD * len(text))()
        g.GetGlyphIndicesW(dc, text, len(text), idx, 1)          # 1: missing characters give 0xFFFF
        present = all(i != 0xFFFF for i in idx)
        w, h = box if box else (max(1, ext.cx), max(1, ext.cy))
        bmi = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        bmp = g.CreateDIBSection(dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not bmp:
            raise OSError("CreateDIBSection failed")
        old_bmp = g.SelectObject(dc, bmp)
        try:
            ctypes.memset(bits, 0, w * h * 4)
            g.SetBkMode(dc, 1)                                   # transparent
            g.SetTextColor(dc, 0xFFFFFF)
            g.TextOutW(dc, (w - ext.cx) // 2, (h - ext.cy) // 2, text, len(text))
            data = ctypes.string_at(bits, w * h * 4)
        finally:
            g.SelectObject(dc, old_bmp)
            g.DeleteObject(bmp)
    finally:
        g.SelectObject(dc, old_font)
        g.DeleteObject(font)
        g.DeleteDC(dc)
    return w, h, data[1::4], present


def tinted(width: int, height: int, mask: bytes, color: str) -> bytes:
    """PNG of `mask` in `color`, see-through where the mask is empty."""
    r, g, b = _rgb(color)
    out = bytearray(width * height * 4)
    out[0::4] = bytes([r]) * (width * height)
    out[1::4] = bytes([g]) * (width * height)
    out[2::4] = bytes([b]) * (width * height)
    out[3::4] = mask
    return png(width, height, out)


_icon_font = None


def icon_font(families=None) -> str | None:
    """The icon font Windows has: Segoe Fluent Icons (Windows 11), else
    Segoe MDL2 Assets (Windows 10), else None."""
    global _icon_font
    if _icon_font is None:
        _icon_font = ""
        for fam in ICON_FONTS:
            try:
                if families is not None and fam not in families:
                    continue
                if text_mask(chr(0xE74E), 16, fam)[3]:
                    _icon_font = fam
                    break
            except Exception:
                continue
    return _icon_font or None


def icon(code: str, size: int, color: str, box: int | None = None) -> bytes | None:
    """PNG of the icon `code` (one character of the icon font), `size`
    pixels high, in a `box`-pixel square; None when there is no icon font."""
    fam = icon_font()
    if not fam:
        return None
    box = box or size
    w, h, mask, present = text_mask(code, size, fam, (box, box))
    if not present:
        return None
    return tinted(w, h, mask, color)


def badge(code: str, size: int, radius: float, bg: str, fg: str, glyph: int) -> bytes | None:
    """PNG of an icon (`glyph` pixels high, in `fg`) on a rounded square of
    `bg`: the app's mark in the window. None when there is no icon font."""
    fam = icon_font()
    if not fam:
        return None
    w, h, mask, present = text_mask(code, glyph, fam, (size, size))
    if not present:
        return None
    out = rounded_rgba(size, radius, bg)
    fr = _rgb(fg)
    for i, a in enumerate(mask):
        if a:
            j = i * 4
            for c in range(3):
                out[j + c] = (out[j + c] * (255 - a) + fr[c] * a) // 255
    return png(size, size, out)
