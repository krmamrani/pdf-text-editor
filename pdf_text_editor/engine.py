"""Text editing engine for PDF files that keeps full (vector) quality.

Nothing is ever rasterized. The original glyphs of the edited text are
removed one by one from the page's content stream (images and vector graphics
are left untouched) and the new text is written back as real PDF text, at
the same place in the content stream so the reading order is kept, using:

1. the PDF's own embedded font, when it contains every needed character,
2. otherwise the installed Windows font of the same family and style,
3. otherwise a close substitute (serif / sans / mono, bold / italic).

Text after an edit on the same line is shifted so nothing overlaps, and text
that no longer fits its space is squeezed horizontally instead of spilling
into neighbouring text.
"""
from __future__ import annotations

import contextlib
import html
import math
import operator
import os
import re
import statistics
import unicodedata
from collections import Counter, deque
from dataclasses import dataclass, field
from difflib import SequenceMatcher

import pymupdf
from pymupdf import mupdf

from . import glyphs as _glyphs

EXTRACT_FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP
_SPACES = "\xa0\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"
_SPACE_TABLE = str.maketrans(_SPACES, " " * len(_SPACES))
_SPACE_SET = frozenset(_SPACES)
_CHAR_FILLED = 16   # FZ_STEXT_FILLED
_CHAR_STROKED = 32  # FZ_STEXT_STROKED
EPS = 0.05
MIN_SQUEEZE = 0.55   # narrowest horizontal condensing of text that must fit
MIN_SHRINK = 0.35    # smallest font scale used on top of that


def content_text(page, flags: int = EXTRACT_FLAGS) -> dict:
    """The "rawdict" text of the page's own content only.

    MuPDF normally also reads what form fields and comments draw on top of the
    page. That text is not in the content stream, so it cannot be edited as page
    text: a filled-in field must not be offered for editing, or lend its look
    to new text placed near it.

    Coordinates are unrotated, as PyMuPDF gives them (it reads with the page's
    rotation set to 0 too)."""
    try:
        with _unrotated(page):
            fz = page.this.super() if isinstance(page.this, mupdf.PdfPage) else page.this
            stp = mupdf.FzStextPage(mupdf.fz_bound_page(fz))
            dev = mupdf.fz_new_stext_device(stp, mupdf.FzStextOptions(flags))
            mupdf.fz_run_page_contents(fz, dev, mupdf.FzMatrix(), mupdf.FzCookie())
            mupdf.fz_close_device(dev)
            tp = pymupdf.TextPage(stp)
            tp.parent = page
            return page.get_text("rawdict", flags=flags, textpage=tp)
    except Exception:
        return page.get_text("rawdict", flags=flags)


# Document.save's defaults (PyMuPDF 1.24 - 2.0)
_WRITE_DEFAULTS = dict(garbage=0, clean=0, deflate=0, deflate_images=0, deflate_fonts=0, ascii=0, expand=0,
                       linear=0, no_new_id=0, appearance=0, pretty=0, encryption=1, permissions=4095,
                       owner_pw=None, user_pw=None, preserve_metadata=1, use_objstms=0,
                       compression_effort=0, reproducible=False)


def doc_bytes(doc: pymupdf.Document, **opts) -> bytes:
    """doc.tobytes(**opts), but written into MuPDF's own memory buffer.

    PyMuPDF writes through a Python file object, a few bytes per call: half a
    million calls and about 1.7 s for a 3.8 MB file, against about 0.1 s here.
    The options and the preparation are Document.save's; anything unusual (an
    option it does not know, a closed or encrypted document, a long password)
    goes to tobytes itself, which also raises its usual errors."""
    o = dict(_WRITE_DEFAULTS)
    if set(opts) - set(o):
        return doc.tobytes(**opts)
    o.update(opts)
    if (doc.is_closed or doc.is_encrypted or not doc.is_pdf or doc.page_count < 1
            or (o["linear"] and o["use_objstms"])
            or any(pw and len(pw) > 40 for pw in (o["user_pw"], o["owner_pw"]))):
        return doc.tobytes(**opts)
    try:
        pdf = pymupdf._as_pdf_document(doc)
        prepare = (pymupdf.JM_embedded_clean, pymupdf.JM_ensure_identity)
    except Exception:
        return doc.tobytes(**opts)
    w = mupdf.PdfWriteOptions()
    w.do_incremental = 0
    w.do_ascii, w.do_compress, w.do_compress_images = o["ascii"], o["deflate"], o["deflate_images"]
    w.do_compress_fonts, w.do_decompress, w.do_garbage = o["deflate_fonts"], o["expand"], o["garbage"]
    w.do_pretty, w.do_linear, w.do_clean, w.do_sanitize = o["pretty"], o["linear"], o["clean"], o["clean"]
    w.dont_regenerate_id, w.do_appearance = o["no_new_id"], o["appearance"]
    w.do_encrypt, w.permissions, w.reproducible = o["encryption"], o["permissions"], o["reproducible"]
    if o["owner_pw"] is not None:
        w.opwd_utf8_set_value(o["owner_pw"])
    elif o["user_pw"] is not None:
        w.opwd_utf8_set_value(o["user_pw"])
    if o["user_pw"] is not None:
        w.upwd_utf8_set_value(o["user_pw"])
    w.do_preserve_metadata, w.do_use_objstms = o["preserve_metadata"], o["use_objstms"]
    w.compression_effort = o["compression_effort"]
    pdf.m_internal.resynth_required = 0
    prepare[0](pdf)
    if not o["no_new_id"]:
        prepare[1](pdf)
    buf = mupdf.fz_new_buffer(1 << 20)
    out = mupdf.FzOutput(buf)
    mupdf.pdf_write_document(pdf, out, w)
    out.fz_close_output()
    return bytes(mupdf.fz_buffer_extract(buf))


def normalize(text: str) -> str:
    """Map exotic spaces to plain spaces (1:1, so indexes stay aligned)."""
    return text.translate(_SPACE_TABLE)


def is_rtl_char(c: str) -> bool:
    return unicodedata.bidirectional(c) in ("R", "AL")


def _first_strong_rtl(text: str) -> bool:
    for c in text:
        bidi = unicodedata.bidirectional(c)
        if bidi in ("R", "AL"):
            return True
        if bidi == "L":
            return False
    return False


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------
@dataclass
class SpanStyle:
    font: str
    size: float
    flags: int
    color: int
    alpha: int
    render_mode: int

    @property
    def bold(self) -> bool:
        return bool(self.flags & 16) or _name_is_bold(self.font)

    @property
    def italic(self) -> bool:
        return bool(self.flags & 2) or _name_is_italic(self.font)

    @property
    def serif(self) -> bool:
        return bool(self.flags & 4)

    @property
    def mono(self) -> bool:
        return bool(self.flags & 8)

    @property
    def rgb(self) -> tuple:
        return pymupdf.sRGB_to_pdf(self.color)


@dataclass
class Char:
    c: str          # character as found in the PDF
    n: str          # normalized character (exotic spaces -> " ")
    origin: tuple   # baseline start point
    bbox: tuple
    span: int       # index into Line.spans
    synthetic: bool
    t: float = 0.0  # position along the baseline, relative to Line.origin
    v: float = 0.0  # offset perpendicular to the baseline (superscripts...)
    adv: float = 0.0
    pts: tuple = ()  # centres of the glyphs drawing it, when they are not its own
                     # (a ligature of several letters, dots drawn separately)


@dataclass
class Line:
    pno: int
    index: int
    dir: tuple
    bbox: pymupdf.Rect
    chars: list
    spans: list
    origin: pymupdf.Point
    text: str = ""

    @property
    def horizontal(self) -> bool:
        return abs(self.dir[0] - 1) < 1e-3 and abs(self.dir[1]) < 1e-3

    @property
    def rtl(self) -> bool:
        t = "".join(c.n for c in self.chars)
        # nothing below U+0590 is right-to-left, so plain Latin text needs no lookups
        return bool(t) and max(t) >= "֐" and any(is_rtl_char(c) for c in t)

    @property
    def invisible(self) -> bool:
        return bool(self.spans) and all(s.render_mode == 3 for s in self.spans)

    def range_rect(self, start: int, end: int) -> pymupdf.Rect:
        # the union MuPDF would give (empty boxes are skipped), without a Rect per char
        x0 = y0 = float("inf")
        x1 = y1 = float("-inf")
        for ch in self.chars[start:end]:
            a, b, c, d = ch.bbox
            if a >= c or b >= d:
                continue
            if a < x0: x0 = a
            if b < y0: y0 = b
            if c > x1: x1 = c
            if d > y1: y1 = d
        return pymupdf.Rect(x0, y0, x1, y1) if x0 <= x1 else pymupdf.Rect()


@dataclass
class Match:
    pno: int
    line: int
    start: int
    end: int
    rect: pymupdf.Rect
    m: re.Match = field(repr=False, default=None)
    context: str = ""


@dataclass
class FontChoice:
    font: pymupdf.Font
    sx: float      # horizontal scaling detected in the original text
    label: str
    quality: int   # 0 = original embedded, 1 = same installed family, 2 = substitute
    scale: float = 1.0  # font size factor that gives a substitute the original's letter height


@dataclass
class Glyph:
    c: str
    t: float
    v: float
    font: pymupdf.Font
    size: float
    color: int
    alpha: int
    render_mode: int
    sx: float
    outline: tuple | None = None   # ((sRGB int, width in points), ...) round the letters, outermost first
    slant: float = 0.0             # drawn leaning right by this (tangent), about its baseline


_FORMAT_FIELDS = ("family", "size", "color", "bold", "italic", "underline", "strike", "align", "spacing",
                  "opacity")


@dataclass
class TextFormat:
    """Formatting for edited or added text, like the Format panel of a PDF
    editor. A field left None keeps what the text has."""
    family: str | None = None     # font family, e.g. "Times New Roman"
    size: float | None = None     # font size in points
    color: int | None = None      # sRGB
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    strike: bool | None = None    # strike-through
    align: str | None = None      # "left", "center" or "right"
    spacing: float | None = None  # letter spacing: points added after each character
    opacity: float | None = None  # 0 (invisible) to 1 (solid)

    def empty(self) -> bool:
        return all(getattr(self, f) is None for f in _FORMAT_FIELDS)


# --------------------------------------------------------------------------
# Fonts
# --------------------------------------------------------------------------
_ALIASES = {
    "helvetica": "arial", "helv": "arial", "arialmt": "arial",
    "times": "timesnewroman", "timesroman": "timesnewroman", "tiro": "timesnewroman",
    "courier": "couriernew", "cour": "couriernew",
    # free clones of Helvetica / Times / Courier, with the same letter widths
    # (MuPDF and Ghostscript embed the URW ones for the standard fonts)
    "nimbussans": "arial", "nimbussanl": "arial", "liberationsans": "arial", "arimo": "arial",
    "nimbusroman": "timesnewroman", "nimbusromno9l": "timesnewroman", "liberationserif": "timesnewroman",
    "tinos": "timesnewroman", "nimbusmono": "couriernew", "nimbusmonops": "couriernew",
    "nimbusmonl": "couriernew", "liberationmono": "couriernew", "cousine": "couriernew",
}
_GENERIC = {"serif": "timesnewroman", "sans": "arial", "mono": "couriernew"}
_BASE14 = {
    ("sans", False, False): "helv", ("sans", True, False): "hebo",
    ("sans", False, True): "heit", ("sans", True, True): "hebi",
    ("serif", False, False): "tiro", ("serif", True, False): "tibo",
    ("serif", False, True): "tiit", ("serif", True, True): "tibi",
    ("mono", False, False): "cour", ("mono", True, False): "cobo",
    ("mono", False, True): "coit", ("mono", True, True): "cobi",
}
_COVERAGE_CHAIN = [
    "arial", "segoeui", "timesnewroman", "segoeuisymbol", "segoeuiemoji",
    "nirmalaui", "ebrima", "gadugi", "leelawadeeui", "microsoftyahei",
    "yugothic", "malgungothic", "segoeuihistoric", "cambriamath",
]
_SERIF_HINTS = ("times", "serif", "roman", "georgia", "garamond", "cambria",
                "bookantiqua", "palatino", "minion", "baskerville", "century")
_MONO_HINTS = ("courier", "mono", "consola", "lucidaconsole", "code")

_system_fonts: dict | None = None
_font_cache: dict = {}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def strip_subset(name: str) -> str:
    return re.sub(r"^[A-Z]{6}\+", "", name)


def _split_font_name(name: str) -> tuple[str, str]:
    name = strip_subset(name)
    parts = re.split(r"[-,]", name, maxsplit=1)
    family = parts[0]
    style = parts[1] if len(parts) > 1 else ""
    if " " in family and not style:
        words = family.split()
        tail = [w for w in words if w.lower() in _STYLE_WORDS]
        if tail:
            family = " ".join(w for w in words if w.lower() not in _STYLE_WORDS)
            style = "".join(tail)
    family = re.sub(r"(PSMT|PS|MT)$", "", family)
    style = re.sub(r"(PSMT|PS|MT)$", "", style)
    return family, style


_STYLE_WORDS = {"bold", "italic", "oblique", "regular", "light", "semibold",
                "black", "medium", "thin", "condensed", "narrow", "demibold"}


def _name_is_bold(name: str) -> bool:
    style = _split_font_name(name)[1].lower()
    return any(w in style for w in ("bold", "black", "heavy")) or style.startswith("bd")


def _name_is_italic(name: str) -> bool:
    style = _split_font_name(name)[1].lower()
    return ("italic" in style or "oblique" in style or style.endswith("it")
            or style.endswith("ital"))


def system_fonts() -> dict:
    """Installed Windows fonts: normalized full name -> font file path."""
    global _system_fonts
    if _system_fonts is not None:
        return _system_fonts
    found: dict = {}
    windir = os.environ.get("WINDIR", r"C:\Windows")
    font_dir = os.path.join(windir, "Fonts")
    try:
        import winreg
        roots = [
            (winreg.HKEY_LOCAL_MACHINE, font_dir),
            (winreg.HKEY_CURRENT_USER, os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts")),
        ]
        for root, default_dir in roots:
            try:
                key = winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")
            except OSError:
                continue
            i = 0
            while True:
                try:
                    label, value, _ = winreg.EnumValue(key, i)
                except OSError:
                    break
                i += 1
                if not isinstance(value, str):
                    continue
                path = value if os.path.isabs(value) else os.path.join(default_dir, value)
                if not path.lower().endswith((".ttf", ".otf", ".ttc")) or not os.path.exists(path):
                    continue
                label = re.sub(r"\s*\((TrueType|OpenType)\)\s*$", "", label)
                for part in label.split(" & "):
                    found.setdefault(_norm(part), path)
    except ImportError:  # not on Windows: nothing installed to match
        pass
    _system_fonts = found
    return found


def load_font(path_or_builtin: str) -> pymupdf.Font | None:
    if path_or_builtin not in _font_cache:
        try:
            if os.path.sep in path_or_builtin or "/" in path_or_builtin:
                font = pymupdf.Font(fontfile=path_or_builtin)
            else:
                font = pymupdf.Font(path_or_builtin)
        except Exception:
            font = None
        _font_cache[path_or_builtin] = font
    return _font_cache[path_or_builtin]


def find_installed_font(pdf_font_name: str, bold: bool, italic: bool) -> tuple[str, str] | None:
    """Find the installed font file of the same family/style. Returns (path, name)."""
    fonts = system_fonts()
    family, style = _split_font_name(pdf_font_name)
    fam = _norm(family)
    fam = _ALIASES.get(fam, fam)
    st = _norm(style)
    st = st.replace("oblique", "italic")
    st = re.sub(r"(regular|roman|book|normal)", "", st)
    st = re.sub(r"(?<!ital)it$", "italic", st)
    st = re.sub(r"^bd", "bold", st)
    simple = ("bold" if bold else "") + ("italic" if italic else "")
    for key in (fam + st, fam + simple, fam + st.replace("italic", "") + ("italic" if italic else ""), fam):
        if key and key in fonts:
            return fonts[key], key
    return None


def family_key(name: str) -> str:
    """Normalized font family name, the same for a PDF font name
    ("ABCDEF+TimesNewRomanPS-BoldMT") and an installed family ("Times New
    Roman")."""
    name = strip_subset(name or "")
    fam = _norm(name)
    if fam in _ALIASES:
        return _ALIASES[fam]
    if fam in system_fonts():
        return fam
    fam = _norm(_split_font_name(name)[0])
    return _ALIASES.get(fam, fam)


def has_family(name: str) -> bool:
    """True when the font family is installed (and can be used)."""
    fonts = system_fonts()
    fam = family_key(name)
    return bool(fam) and (fam in fonts or fam + "regular" in fonts)


_BOLD_KEYS = ("bold", "black", "heavy", "semibold", "demi")


def _styled_font(family: str, bold: bool, italic: bool, kind: str | None = None):
    """The installed font of `family` in the given style:
    (font, file path, bold to simulate, italic to simulate, family found).
    A style the family lacks is simulated. With `kind` ("sans", "serif",
    "mono"), the plain font of that kind stands in for a family that is not
    installed; without it, None is returned then."""
    fonts = system_fonts()
    fams = [family_key(family)]
    if kind:
        fams.append(_GENERIC[kind])
    for n, fam in enumerate(dict.fromkeys(f for f in fams if f)):
        if bold and italic:
            keys = ("bolditalic", "boldoblique", "bold", "italic", "", "regular")
        elif bold:
            keys = ("bold", "", "regular")
        elif italic:
            keys = ("italic", "oblique", "", "regular")
        else:
            keys = ("", "regular")
        for k in keys:
            if fam + k not in fonts:
                continue
            font = load_font(fonts[fam + k])
            if font is None:
                continue
            real_bold = any(w in k for w in _BOLD_KEYS)
            real_italic = "italic" in k or "oblique" in k
            return font, fonts[fam + k], bold and not real_bold, italic and not real_italic, n == 0
    if not kind:
        return None
    font = load_font(_BASE14[(kind, bool(bold), bool(italic))])
    return font, None, False, False, False


def _memo(font: pymupdf.Font, kind: str) -> dict:
    """Per-font cache of glyph lookups; each MuPDF call costs microseconds
    and a replace-all asks the same questions thousands of times."""
    name = "_memo_" + kind
    memo = getattr(font, name, None)
    if memo is None:
        memo = {}
        setattr(font, name, memo)
    return memo


def _has(font: pymupdf.Font, c: str) -> bool:
    memo = _memo(font, "has")
    if c not in memo:
        memo[c] = _check_glyph(font, c)
    return memo[c]


def _check_glyph(font: pymupdf.Font, c: str) -> bool:
    cp = ord(c)
    try:
        if not font.has_glyph(cp):
            return False
        if c.isspace():
            return True
        if unicodedata.category(c).startswith(("M", "C")):  # marks / format chars
            return True
        return not pymupdf.Rect(font.glyph_bbox(cp)).is_empty
    except Exception:
        return False


def _advance(font: pymupdf.Font, c: str) -> float:
    """Advance width of `c` for a font size of 1."""
    memo = _memo(font, "adv")
    if c not in memo:
        memo[c] = font.glyph_advance(ord(c))
    return memo[c]


def _ink_right(font: pymupdf.Font, c: str) -> float:
    """Right edge of the ink of `c` from its pen position, for a font size
    of 1 (MuPDF's glyph_bbox gives the whole font's box for some fonts)."""
    memo = _memo(font, "ink")
    if c not in memo:
        spec = _Specimen(font, [c])
        box = spec.boxes[0]
        spec.doc.close()
        memo[c] = box[1] if box else _advance(font, c)
    return memo[c]


_TOUNICODE_MARK = "% Unicode map corrected by PDF Text Editor"


def _is_mark(text: str) -> bool:
    """Combining marks only (vowel signs, accents), not the text an earlier
    edit gave the dots of letters (glyphs.MARK)."""
    return bool(text) and all(unicodedata.category(c) == "Mn" and c != _glyphs.MARK for c in text)


def _is_presentation_form(cp: int) -> bool:
    return 0xFB00 <= cp <= 0xFDFF or 0xFE70 <= cp <= 0xFEFE


def _plain_arabic(text: str) -> str:
    """Arabic presentation forms (fixed letter shapes, which do not join
    when typeset) as the plain letters they stand for."""
    return "".join(unicodedata.normalize("NFKC", c) if 0xFB50 <= ord(c) <= 0xFDFF or 0xFE70 <= ord(c) <= 0xFEFE
                   else c for c in text)


def _glyph_rank(cp: int) -> int:
    if _is_presentation_form(cp):
        return 1 if cp >= 0xFE70 else 3     # basic Arabic letter shapes, then Persian and Urdu ones
    if 0x0671 <= cp <= 0x06FF or 0x0750 <= cp <= 0x077F or 0x08A0 <= cp <= 0x08FF:
        return 2                            # letters added for Persian, Urdu and other languages
    return 0


def _glyph_text(cps: list) -> str:
    """The plainest text for a glyph that several characters share: an
    ordinary character before a presentation form (letter shape, ligature),
    a basic Arabic letter shape before a Persian or Urdu letter (Arial draws
    the Urdu heh with the glyph of a word-initial Arabic heh). Presentation
    forms read back as the plain letters they stand for."""
    cp = min(cps, key=lambda c: (_glyph_rank(c), c))
    ch = chr(cp)
    if _is_presentation_form(cp):
        ch = unicodedata.normalize("NFKC", ch) or ch
    return ch


def _parse_cmap(text: str) -> dict:
    def uni(h):
        if len(h) % 4 == 0:
            with contextlib.suppress(UnicodeDecodeError):
                return bytes.fromhex(h).decode("utf-16-be")
        return chr(int(h, 16))  # MuPDF writes code points beyond U+FFFF as plain hex
    result = {}
    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for src, dst in re.findall(r"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]*)>", block):
            result[int(src, 16)] = uni(dst)
    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for a, b, dst, arr in re.findall(
                r"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>\s*(?:<([0-9a-fA-F]*)>|\[([^\]]*)\])", block):
            a, b = int(a, 16), int(b, 16)
            if arr:
                for i, h in enumerate(re.findall(r"<([0-9a-fA-F]*)>", arr)):
                    result[a + i] = uni(h)
            elif dst:
                base = uni(dst)
                for i in range(min(b, 0xFFFF) - a + 1):
                    result[a + i] = base[:-1] + chr(ord(base[-1]) + i)
    return result


def _build_cmap(mapping: dict) -> bytes:
    out = [_TOUNICODE_MARK, "/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
           "/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def",
           "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def",
           "1 begincodespacerange", "<0000> <FFFF>", "endcodespacerange"]
    items = sorted(mapping.items())
    for i in range(0, len(items), 100):
        chunk = items[i:i + 100]
        out.append(f"{len(chunk)} beginbfchar")
        out += [f"<{gid:04x}> <{text.encode('utf-16-be').hex()}>" for gid, text in chunk]
        out.append("endbfchar")
    out += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end", ""]
    return "\n".join(out).encode("ascii")


def fix_to_unicode(doc: pymupdf.Document, xref: int, extra: dict | None = None) -> bool:
    """Make the text of a font the editor embedded copy and search correctly.

    MuPDF builds a new font's Unicode map from the font's character map, and
    when several characters share one glyph it keeps the last of them: a
    hyphen then reads back as a soft hyphen, a space as a no-break space and
    Arabic letters as presentation forms, so copying or searching the saved
    PDF finds the wrong characters. Prefer the plainest character instead.
    Only glyphs whose current value the font itself maps to are changed.
    `extra` gives the text of glyphs the map has none for ({glyph id: text}).
    """
    try:
        if doc.xref_get_key(xref, "Subtype")[1] != "/Type0":
            return False
        kind, ref = doc.xref_get_key(xref, "ToUnicode")
        if kind != "xref":
            return False
        tu = int(ref.split()[0])
        old = doc.xref_stream(tu) or b""
        if _TOUNICODE_MARK.encode() in old:
            return False
        desc = re.search(r"(\d+) 0 R", doc.xref_get_key(xref, "DescendantFonts")[1])
        if not desc or doc.xref_get_key(int(desc.group(1)), "CIDToGIDMap")[0] == "xref":
            return False  # character ids are not glyph ids
        buf = doc.extract_font(xref)[3]
        if not buf:
            return False
        font = pymupdf.Font(fontbuffer=buf)
        shared: dict = {}
        for cp in font.valid_codepoints():
            gid = font.has_glyph(cp)
            if gid:
                shared.setdefault(gid, []).append(cp)
        mapping = _parse_cmap(old.decode("latin-1"))
        if not mapping:
            return False
        for gid, text in mapping.items():
            cps = shared.get(gid)
            if cps and len(text) == 1 and ord(text) in cps:
                mapping[gid] = _glyph_text(cps)
        for gid, text in (extra or {}).items():
            mapping.setdefault(gid, text)
        doc.update_stream(tu, _build_cmap(mapping))
        return True
    except Exception:
        return False


def _generic_kind(style: SpanStyle) -> str:
    name = _norm(strip_subset(style.font))
    if style.mono or any(h in name for h in _MONO_HINTS):
        return "mono"
    if "sans" in name:   # the name says so, whatever the flags claim
        return "sans"
    if style.serif or any(h in name for h in _SERIF_HINTS):
        return "serif"
    return "sans"


class FontManager:
    def __init__(self, doc: pymupdf.Document):
        self.doc = doc
        self._extracted: dict = {}
        self._page_fonts: dict = {}

    def _xrefs(self, pno: int, name: str) -> list:
        if pno not in self._page_fonts:
            entries = []
            try:
                for xref, ext, ftype, base, *_ in self.doc[pno].get_fonts(full=True):
                    if ext and ext != "n/a" and ftype != "Type3":
                        entries.append((_norm(strip_subset(base)), xref))
            except Exception:
                pass
            self._page_fonts[pno] = entries
        key = _norm(strip_subset(name))
        return [x for b, x in self._page_fonts[pno] if b == key]

    def _extract(self, xref: int):
        if xref not in self._extracted:
            font = None
            try:
                _, _, _, buf = self.doc.extract_font(xref)
                if buf:
                    font = pymupdf.Font(fontbuffer=buf)
            except Exception:
                font = None
            self._extracted[xref] = font
        return self._extracted[xref]

    @staticmethod
    def _width_ratio(font, line: Line, span_idx: int) -> float | None:
        """Compare the font's glyph widths with the widths used in the PDF.

        Returns the horizontal scale the PDF applied (normally 1.0) or None
        when the font does not reproduce the original text faithfully.
        """
        size = line.spans[span_idx].size
        ratios = []
        for ch in line.chars:
            if ch.span != span_idx or ch.synthetic or ch.n.isspace():
                continue
            if not _has(font, ch.n):
                return None
            expected = _advance(font, ch.n) * size
            if expected < 0.05 * size:
                continue
            ratios.append((ch.adv, expected))
        if not ratios:
            return 1.0
        med = statistics.median(a / e for a, e in ratios)
        if not 0.5 < med < 2.0:
            return None
        for actual, expected in ratios:
            if abs(actual - expected * med) > max(0.04 * expected * med, 0.2):
                return None
        return 1.0 if abs(med - 1) < 0.015 else med

    def choose(self, line: Line, span_idx: int, text: str) -> FontChoice:
        """Best font to (re)draw `text` in the style of span `span_idx`."""
        style = line.spans[span_idx]
        needed = [c for c in dict.fromkeys(text) if not c.isspace()]
        shown = strip_subset(style.font)
        for xref in self._xrefs(line.pno, style.font):
            font = self._extract(xref)
            if font is None or not all(_has(font, c) for c in needed):
                continue
            ratio = self._width_ratio(font, line, span_idx)
            if ratio is not None:
                return FontChoice(font, ratio, f"{shown} (original embedded font)", 0)
        hit = find_installed_font(style.font, style.bold, style.italic)
        if hit:
            font = load_font(hit[0])
            if font is not None and all(_has(font, c) for c in needed):
                ratio = self._width_ratio(font, line, span_idx)
                return FontChoice(font, ratio or 1.0, f"{font.name} (installed, same font family)", 1)
        for xref in self._xrefs(line.pno, style.font):
            look = self._lookalike(xref, line, span_idx)
            if look is not None and all(_has(look[0], c) for c in needed):
                return FontChoice(look[0], 1.0, f"{look[0].name} (installed font that looks most like {shown})",
                                  2, look[1])
        if hit:
            # the same family lacks a few letters: they come from a fallback font
            font = load_font(hit[0])
            if font is not None:
                ratio = self._width_ratio(font, line, span_idx)
                return FontChoice(font, ratio or 1.0, f"{font.name} (installed, same font family)", 1)
        kind = _generic_kind(style)
        fonts = system_fonts()
        base = _GENERIC[kind]
        for key in (base + ("bold" if style.bold else "") + ("italic" if style.italic else ""), base):
            if key in fonts:
                font = load_font(fonts[key])
                if font is not None:
                    return FontChoice(font, 1.0, f"{font.name} (substitute for {shown})", 2)
        font = load_font(_BASE14[(kind, style.bold, style.italic)])
        return FontChoice(font, 1.0, f"{font.name} (substitute for {shown})", 2)

    def _lookalike(self, xref: int, line: Line, span_idx: int):
        """The installed font whose letters look most like those of the
        embedded font `xref` (which lacks some letters an edit needs), and
        the size factor that gives its letters the original's height: the
        letters the embedded font has are written in it and in each
        candidate, and their shapes, proportions, slant and weight compared.
        (font, scale), or None when the embedded font cannot be drawn."""
        key = ("look", xref)
        if key in self._extracted:
            return self._extracted[key]
        self._extracted[key] = None
        font = self._extract(xref)
        if font is None:
            return None
        # the letters to compare: those of the line first, then the rest the font has
        own = [ch.n for ch in line.chars if ch.span == span_idx]
        try:
            more = [chr(cp) for cp in font.valid_codepoints()]
        except Exception:
            more = []
        sample = "".join(c for c in dict.fromkeys(own + more)
                         if c.isalnum() and not unicodedata.combining(c) and _has(font, c))[:16]
        if not sample or _first_strong_rtl(sample):
            return None
        ref = _letter_shapes(font, sample)
        if ref is None:
            return None
        widths = [len(g) // _GRID for g in ref[0]]
        ink, lean = sum(map(sum, ref[0])), _font_slant(font, sample)
        fonts = system_fonts()
        kind = _generic_kind(line.spans[span_idx])
        best = None
        for name in dict.fromkeys(_LOOKALIKES):
            cand = load_font(fonts[name]) if name in fonts else None
            if cand is None or not all(_has(cand, c) for c in sample):
                continue
            got = _letter_shapes(cand, sample, widths)
            if got is None:
                continue
            grids, aspects, band = got
            scale = ref[2] / band
            score = (sum(map(_jaccard, ref[0], grids)) / len(grids)
                     - 0.4 * sum(abs(math.log(p / q)) for p, q in zip(ref[1], aspects)) / len(aspects)
                     - 0.1 * abs(math.log(scale))
                     - 0.5 * abs(math.log(max(ink, 1) / max(sum(map(sum, grids)), 1))))
            if name.startswith(_GENERIC[kind]):
                score += 0.02     # the plain substitute wins a tie
            if best is None or score > best[0]:     # (the slant only takes away)
                score -= 0.6 * abs(lean - _font_slant(cand, sample))
            if best is None or score > best[0]:
                best = (score, cand, min(1.35, max(0.75, scale)))
        if best is not None:
            self._extracted[key] = best[1:]
        return self._extracted[key]

    @staticmethod
    def for_char(c: str, primary: pymupdf.Font) -> pymupdf.Font:
        if _has(primary, c):
            return primary
        fonts = system_fonts()
        for key in _COVERAGE_CHAIN:
            if key in fonts:
                font = load_font(fonts[key])
                if font is not None and _has(font, c):
                    return font
        return primary

    def reset(self, doc):
        self.doc = doc
        self._extracted.clear()
        self._page_fonts.clear()


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------
class EditError(Exception):
    pass


def _split_far(line: Line) -> list:
    """Split a line where MuPDF joined text that sits far apart on one row
    (columns, table cells, a label beside right-to-left text). Right-to-left
    text is re-typeset as a whole when edited, so it must not take a
    neighbouring column with it. Left-to-right lines keep such gaps as
    separate segments while editing, so they are left joined."""
    chars, n = line.chars, len(line.chars)
    if n < 2 or not line.rtl:
        return [line]
    size = max(s.size for s in line.spans)
    lo, hi = float("inf"), -float("inf")
    pre = []
    for ch in chars:
        pre.append((lo, hi))
        if not ch.n.isspace():
            lo, hi = min(lo, ch.t), max(hi, ch.t + ch.adv)
    lo, hi = float("inf"), -float("inf")
    cuts = []
    for k in range(n - 1, 0, -1):
        ch = chars[k]
        if not ch.n.isspace():
            lo, hi = min(lo, ch.t), max(hi, ch.t + ch.adv)
            plo, phi = pre[k]
            # the two parts don't interleave (and the first one shows more than spaces)
            if plo <= phi and (phi + 0.8 * size < lo or hi + 0.8 * size < plo):
                cuts.append(k)
    if not cuts:
        return [line]
    pieces = []
    for a, b in zip([0] + cuts[::-1], cuts[::-1] + [n]):
        part = [ch for ch in chars[a:b]]
        while part and part[-1].synthetic:
            part.pop()
        while part and part[0].synthetic:
            part.pop(0)
        if not part:
            continue
        used = sorted({ch.span for ch in part})
        remap = {old: i for i, old in enumerate(used)}
        o = pymupdf.Point(part[0].origin)
        dx, dy = line.dir
        bbox = pymupdf.Rect()
        for ch in part:
            rx, ry = ch.origin[0] - o.x, ch.origin[1] - o.y
            ch.t = rx * dx + ry * dy
            ch.v = -rx * dy + ry * dx
            ch.span = remap[ch.span]
            bbox |= ch.bbox
        piece = Line(line.pno, 0, line.dir, bbox, part, [line.spans[i] for i in used], o)
        piece.text = "".join(ch.n for ch in part)
        pieces.append(piece)
    return pieces


_NUMBER_BIDI = ("EN", "AN", "ES", "ET", "CS")
_RANGE_DASHES = "–—"  # 2026–2027


def _is_number(line: Line) -> bool:
    """A piece holding only numbers (digits, their separators, and the
    dashes of a range)."""
    seen = digit = False
    for ch in line.chars:           # one pass, stopping at the first letter
        c = ch.n
        if c.isspace():
            continue
        seen = True
        k = "ES" if c in _RANGE_DASHES else unicodedata.bidirectional(c)
        if k not in _NUMBER_BIDI:
            return False
        if k in ("EN", "AN"):
            digit = True
    return seen and digit


def _number_reading(line: Line):
    """Put a number piece that joins right-to-left text in its reading
    order: each number left to right, but the numbers, dashes and spaces
    from right to left (2027– drawn left of 2026 reads –2027)."""
    kinds = [unicodedata.bidirectional(ch.n) for ch in line.chars]

    def digit(i):
        return 0 <= i < len(kinds) and kinds[i] in ("EN", "AN")

    runs: list = []
    for i, ch in enumerate(line.chars):
        inner = (digit(i) or (kinds[i] in ("ES", "CS") and digit(i - 1) and digit(i + 1))
                 or (kinds[i] == "ET" and (digit(i - 1) or digit(i + 1))))
        if inner and runs and runs[-1][0]:
            runs[-1][1].append(ch)
        else:
            runs.append((inner, [ch]))
    line.chars = [ch for _, run in reversed(runs) for ch in run]
    line.text = "".join(ch.n for ch in line.chars)


def _numbers_forward(line: Line):
    """Right-to-left typesetting may draw the digits of a number from right
    to left, and MuPDF then reads them backwards as a line of their own.
    Digits read from left to right: put them back in that order."""
    vis = [ch for ch in line.chars if not ch.n.isspace()]
    if len(vis) < 2 or not _is_number(line) or any(b.t >= a.t for a, b in zip(vis, vis[1:])):
        return
    line.chars.reverse()
    while line.chars and line.chars[0].synthetic:
        line.chars.pop(0)
    o = line.origin = pymupdf.Point(line.chars[0].origin)
    dx, dy = line.dir
    for ch in line.chars:
        rx, ry = ch.origin[0] - o.x, ch.origin[1] - o.y
        ch.t = rx * dx + ry * dy
        ch.v = -rx * dy + ry * dx
    line.text = "".join(ch.n for ch in line.chars)


def _merge_collinear(lines: list) -> list:
    """Join pieces of one visual line that the PDF stores separately (text
    written by an earlier edit, or a number in right-to-left text, for
    example), so the line edits as a whole."""
    def along(p, d):
        return p.x * d[0] + p.y * d[1]

    def perp(p, d):
        return -p.x * d[1] + p.y * d[0]

    def extent(line, d):
        a = along(line.origin, d)
        return a + min(ch.t for ch in line.chars), a + max(ch.t + ch.adv for ch in line.chars)

    def join(cur, line, d, start, gap):
        """Append line to cur; a gap (from `start` along the line, relative
        to cur's origin) between separate words reads as a space."""
        last, first = cur.chars[-1], line.chars[0]
        if gap >= 0.15 * max(s.size for s in cur.spans + line.spans) \
                and not last.n.isspace() and not first.n.isspace():
            x, y = cur.origin.x + start * d[0], cur.origin.y + start * d[1]
            b = pymupdf.Rect(last.bbox)
            box = (x, b.y0, x + gap, b.y1) if cur.horizontal else (x, y, x, y)
            cur.chars.append(Char(" ", " ", (x, y), box, last.span, True, start, last.v, gap))
            cur.text += " "
        offset = len(cur.spans)
        for ch in line.chars:
            rx, ry = ch.origin[0] - cur.origin.x, ch.origin[1] - cur.origin.y
            ch.t = rx * d[0] + ry * d[1]
            ch.v = -rx * d[1] + ry * d[0]
            ch.span += offset
        cur.spans += line.spans
        cur.chars += line.chars
        cur.bbox |= line.bbox
        cur.text += line.text
        absorbed.add(id(line))

    groups: dict = {}
    for line in lines:
        groups.setdefault((round(line.dir[0], 3), round(line.dir[1], 3)), []).append(line)
    absorbed = set()
    for d, group in groups.items():
        # cluster by baseline (with tolerance), then walk each cluster left to right
        group.sort(key=lambda l: perp(l.origin, d))
        clusters, base = [], None
        for line in group:
            size = max(s.size for s in line.spans)
            p = perp(line.origin, d)
            if base is None or abs(p - base) > 0.2 * size:
                clusters.append([])
                base = p
            clusters[-1].append(line)
        for cluster in clusters:
            cluster.sort(key=lambda l: along(l.origin, d))
            cur = None
            for line in cluster:
                if cur is not None and not cur.rtl and not line.rtl:
                    size = max(s.size for s in cur.spans + line.spans)
                    last = cur.chars[-1]
                    end = along(cur.origin, d) + last.t + last.adv
                    gap = along(line.origin, d) - end
                    # a wider gap separates columns or table cells: keep them apart
                    if -0.15 * size < gap < 0.8 * size:
                        join(cur, line, d, last.t + last.adv, gap)
                        continue
                cur = line
            # right-to-left text and the numbers in it read from right to left
            rest = [l for l in cluster if id(l) not in absorbed and (l.rtl or _is_number(l))]
            rest.sort(key=lambda l: -extent(l, d)[1])
            cur = None
            for line in rest:
                if cur is not None and (cur.rtl or line.rtl):
                    size = max(s.size for s in cur.spans + line.spans)
                    left = extent(cur, d)[0]
                    gap = left - extent(line, d)[1]
                    if -0.15 * size < gap < 0.8 * size:
                        for piece in (cur, line):
                            if not piece.rtl:
                                _number_reading(piece)
                        join(cur, line, d, left - along(cur.origin, d) - gap, gap)
                        continue
                cur = line
    merged = [l for l in lines if id(l) not in absorbed]
    for i, line in enumerate(merged):
        line.index = i
    return merged


@contextlib.contextmanager
def _unrotated(page: pymupdf.Page):
    rot = page.rotation
    if rot:
        page.set_rotation(0)
    try:
        yield
    finally:
        if rot:
            page.set_rotation(rot)


_MARK = "PTEmark"
_MARK_RX = re.compile(rb"/" + _MARK.encode() + rb"(\d+) MP\n?")
# text and line state back to the PDF defaults, for text moved into place
_STATE_RESET = b"0 Tc 0 Tw 100 Tz 0 TL 0 Ts 0 Tr\n1 w [] 0 d 0 J 0 j 10 M 0 g 0 G\n"


def _alike(a: tuple, b: tuple) -> bool:
    """Two renderings (width, height, samples) look the same, allowing for
    anti-aliasing noise."""
    if a == b:
        return True
    if a[:2] != b[:2]:
        return False
    sa, sb = a[2], b[2]
    bad = sum(1 for x, y in zip(sa, sb) if x - y > 48 or y - x > 48)
    return bad <= len(sa) // 4000


class _GlyphFilter(mupdf.PdfSanitizeFilterOptions2):
    """MuPDF content-filter options that drop every glyph whose centre lies in
    one of the given rectangles (unrotated page coordinates), group by group.
    With `marks`, a `/PTEmarkN MP` marker is written right after the first text
    object that lost glyphs of group N, so the new text can later be put back
    at the same place in the page's reading order."""

    def __init__(self, page, groups: list, marks: bool, mark_stream, paths=None):
        super().__init__()
        self.use_virtual_text_filter()
        if marks:
            self.use_virtual_after_text_object()
        # vector paths to drop too (underlines, strike-through lines): any
        # path lying inside one of these rectangles and covering most of it
        self.paths = [(r.x0, r.y0, r.x1, r.y1) for r in paths or ()]
        if self.paths:
            self.use_virtual_culler()
        t = page.transformation_matrix
        self.page_mat = mupdf.FzMatrix(t.a, t.b, t.c, t.d, t.e, t.f)
        self.grid: dict = {}
        for gi, rects in enumerate(groups):
            for r in rects:
                for row in range(int(r.y0 // 8), int(r.y1 // 8) + 1):
                    self.grid.setdefault(row, []).append((gi, r.x0, r.y0, r.x1, r.y1))
        self.mark_stream = mark_stream
        self.hit: list = []  # groups that lost glyphs in the current text object
        self.marked: set = set()

    def text_filter(self, ctx, ucsbuf, ucslen, trm, ctm, bbox, *rest):
        try:
            b = mupdf.FzRect(bbox)
            m = mupdf.fz_concat(mupdf.fz_concat(mupdf.FzMatrix(trm), mupdf.FzMatrix(ctm)), self.page_mat)
            p = mupdf.fz_transform_point(mupdf.FzPoint((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2), m)
            x, y = p.x, p.y
            for gi, x0, y0, x1, y1 in self.grid.get(int(y // 8), ()):
                if x0 <= x <= x1 and y0 <= y <= y1:
                    if gi not in self.hit:
                        self.hit.append(gi)
                    return 1
        except Exception:
            pass  # the glyph stays; the check after removal catches it
        return 0

    def culler(self, ctx, r, typ):
        try:
            if typ in (1, 2, 3):  # FZ_CULL_PATH_FILL, _STROKE, _FILL_STROKE
                q = mupdf.fz_transform_rect(mupdf.FzRect(r), self.page_mat)
                for x0, y0, x1, y1 in self.paths:
                    if (q.x0 >= x0 - 0.01 and q.y0 >= y0 - 0.01 and q.x1 <= x1 + 0.01 and q.y1 <= y1 + 0.01
                            and max(q.x1 - q.x0, q.y1 - q.y0) >= 0.6 * max(x1 - x0, y1 - y0)):
                        return 1
        except Exception:
            pass
        return 0

    def after_text_object(self, ctx, doc, chain, ctm):
        try:
            for gi in self.hit:
                if gi not in self.marked:
                    self.marked.add(gi)
                    mupdf.ll_pdf_process_raw_contents(chain, doc, self.mark_stream(gi).m_internal, None)
        except Exception:
            pass  # without its marker the group's new text goes to the end
        self.hit = []


class _FilterFactory(mupdf.PdfFilterFactory2):
    def __init__(self, sopts):
        super().__init__()
        self.use_virtual_filter()
        self.sopts = sopts

    def filter(self, ctx, doc, chain, struct_parents, transform, options):
        return mupdf.ll_pdf_new_sanitize_filter(doc, chain, struct_parents, transform, options,
                                                self.sopts.internal())


class _CtmTracker(mupdf.PdfProcessor2):
    """Follows q / Q / cm through a content stream and notes the transform
    in effect at each marker."""

    def __init__(self):
        super().__init__()
        for op in ("q", "Q", "cm", "MP"):
            getattr(self, "use_virtual_op_" + op)()
        self.stack = [pymupdf.Matrix(1, 0, 0, 1, 0, 0)]
        self.marks: dict = {}

    def op_q(self, ctx):
        self.stack.append(pymupdf.Matrix(self.stack[-1]))

    def op_Q(self, ctx):
        if len(self.stack) > 1:
            self.stack.pop()

    def op_cm(self, ctx, a, b, c, d, e, f):
        self.stack[-1] = pymupdf.Matrix(a, b, c, d, e, f) * self.stack[-1]

    def op_MP(self, ctx, tag):
        try:
            if tag.startswith(_MARK):
                self.marks.setdefault(int(tag[len(_MARK):]), pymupdf.Matrix(self.stack[-1]))
        except Exception:
            pass


# --------------------------------------------------------------------------
# Scanned pages
# --------------------------------------------------------------------------
# On a scan the visible words are part of a picture and the text (from OCR)
# is invisible. Editing such a word covers it in the paper colour and draws
# the new word as real text, in the installed font that looks most like the
# scanned letters, at their size, weight and colour.
_SCAN_FONTS = ("arial", "arialbold", "arialitalic", "timesnewroman", "timesnewromanbold",
               "timesnewromanitalic", "calibri", "calibrilight", "calibribold", "cambria",
               "georgia", "georgiabold", "verdana", "verdanabold", "tahoma", "tahomabold",
               "segoeui", "segoeuisemibold", "segoeuibold", "couriernew", "couriernewbold",
               "trebuchetms", "garamond", "bookantiqua", "centurygothic", "arialblack",
               "segoeuiblack", "arialroundedmtbold", "comicsansms", "comicsansmsbold",
               "arialnarrow", "arialnarrowbold", "franklingothicdemicond", "impact")
_SCAN_FONTS_RTL = ("arial", "arialbold", "timesnewroman", "timesnewromanbold", "tahoma",
                   "tahomabold", "segoeui", "sakkalmajalla", "sakkalmajallabold",
                   "traditionalarabic", "simplifiedarabic", "simplifiedarabicbold",
                   "arabictypesetting", "andalus")
# Installed fonts compared with an embedded font that lacks letters an edit
# needs (FontManager._lookalike): the common text faces plus script,
# handwriting and display faces.
_LOOKALIKES = _SCAN_FONTS + (
    "calibrilight", "candara", "candarabold", "corbel", "corbelbold", "constantia",
    "constantiabold", "palatinolinotype", "palatinolinotypebold", "centuryschoolbook",
    "centuryschoolbookbold", "gillsansmt", "gillsansmtbold", "franklingothicbook",
    "franklingothicdemi", "franklingothicheavy", "bahnschrift", "impact", "rockwell",
    "rockwellbold", "cooperblack", "berlinsansfb", "berlinsansfbbold", "twcenmt", "twcenmtbold",
    "segoeuisemibold", "segoeuilight", "segoescript", "segoescriptbold", "segoeprint",
    "segoeprintbold", "inkfree", "brushscriptmtitalic", "monotypecorsiva",
    "lucidahandwritingitalic", "lucidacalligraphyitalic", "gabriola", "freestylescript",
    "mistral", "kristenitc", "bradleyhanditc", "mvboli", "showcardgothic")
_SPEC = 50.0        # size specimens of the candidate fonts are written at
_SPEC_ZOOM = 2.0
_GRID = 24          # rows of the grid word shapes are compared on
_SPEC_INK = bytes(1 if g < 128 else 0 for g in range(256))
_SPEC_SOFT = bytes(min(255, int((255 - g) / 0.8)) for g in range(256))
_SPEC_LIN = bytes(255 - g for g in range(256))
_INK_GAIN = 1.05    # printing and scanning spread the ink a little
_SLANT_MIN = 0.04   # scanned letters leaning less than this are taken as upright


def _weight_penalty(scan_ink: float, font_ink: float) -> float:
    """How far the amount of ink differs from the scan's: it tells regular
    from bold letters of the same shape. Both are sums of darkness measured
    linearly, which a blurred scan keeps (a measure that saturates counts
    the blur round each stroke as ink, and makes regular letters look bold)."""
    return 0.5 * abs(math.log(max(scan_ink, 1) / max(font_ink, 1) / _INK_GAIN))


def _fpoint(o, d, t: float, v: float) -> pymupdf.Point:
    """Page point at (t along, v across) the frame of origin o, direction d."""
    return pymupdf.Point(o.x + t * d[0] - v * d[1], o.y + t * d[1] + v * d[0])


def _frame_matrix(o, d, zx: float, zy: float | None = None) -> pymupdf.Matrix:
    """Page coordinates -> frame coordinates (t, v), scaled by zx, zy."""
    dx, dy = d
    m = pymupdf.Matrix(dx, -dy, dy, dx, -(dx * o.x + dy * o.y), dy * o.x - dx * o.y)
    return m * pymupdf.Matrix(zx, zx if zy is None else zy)


class _Grid:
    """Pixels of a line's frame, zx per unit along it and zy across, their
    edges moved on by (ex, ey) pixels: pixel (i, j) of a picture taken with
    matrix() covers t = (x + i + ex) / zx, v = (y + j + ey) / zy onwards.
    When the edges fall on the scan's own pixels, a piece taken this way is
    the scan's pixels as they are, not a blur of them."""
    __slots__ = ("zx", "zy", "ex", "ey")

    def __init__(self, zx: float, zy: float | None = None, ex: float = 0.0, ey: float = 0.0):
        self.zx, self.zy, self.ex, self.ey = zx, zx if zy is None else zy, ex, ey

    @property
    def z(self) -> float:
        return max(self.zx, self.zy)

    def matrix(self, o, d) -> pymupdf.Matrix:
        return _frame_matrix(o, d, self.zx, self.zy) * pymupdf.Matrix(1, 0, 0, 1, -self.ex, -self.ey)

    def at(self, t: float, v: float) -> tuple:
        """The pixel of the whole frame (x + i, y + j) a frame point is in."""
        return math.floor(t * self.zx - self.ex + 1e-6), math.floor(v * self.zy - self.ey + 1e-6)

    def cut(self, pix, box: tuple) -> tuple:
        """Columns and rows [c0, c1) [r0, r1) of `pix` covering frame box."""
        t0, t1, v0, v1 = box
        zx, zy, ex, ey = self.zx, self.zy, self.ex, self.ey
        return (max(0, math.floor(t0 * zx - ex - pix.x)), min(pix.width, math.ceil(t1 * zx - ex - pix.x)),
                max(0, math.floor(v0 * zy - ey - pix.y)), min(pix.height, math.ceil(v1 * zy - ey - pix.y)))

    def box(self, pix, c0, c1, r0, r1) -> tuple:
        """Frame box of columns and rows [c0, c1) [r0, r1) of `pix`."""
        zx, zy = self.zx, self.zy
        return ((pix.x + c0 + self.ex) / zx, (pix.x + c1 + self.ex) / zx,
                (pix.y + r0 + self.ey) / zy, (pix.y + r1 + self.ey) / zy)


def _frame_clip(o, d, t0, t1, v0, v1) -> pymupdf.Rect:
    pts = [_fpoint(o, d, t, v) for t in (t0, t1) for v in (v0, v1)]
    return pymupdf.Rect(min(p.x for p in pts), min(p.y for p in pts),
                        max(p.x for p in pts), max(p.y for p in pts))


def _rows(pix) -> list:
    w, n, s = pix.width, pix.n, pix.samples
    step = w * n
    return [s[j * step:(j + 1) * step] for j in range(pix.height)]


def _fill_in(w: int, h: int, rgb: list, known: list):
    """Fill the pixels of an RGB picture (rows) that are not marked known
    (rows of 1 and 0) smoothly from the known ones round them: the known
    colours averaged down to smaller and smaller copies until every pixel
    has some, then blended back up, each size filling what the one above
    lacks. Returns the rows, or None if no pixel is known."""
    keep = bytes([0, 255]) + bytes(254)
    p = pymupdf.Pixmap(pymupdf.csRGB, w, h, b"".join(
        bytes(v if k[i // 3] else 0 for i, v in enumerate(row)) for row, k in zip(rgb, known)), False)
    a = pymupdf.Pixmap(pymupdf.csGRAY, w, h, b"".join(k.translate(keep) for k in known), False)
    levels = [(p, a)]
    while b"\x00" in a.samples and (a.width > 1 or a.height > 1):
        nw, nh = (a.width + 1) // 2, (a.height + 1) // 2
        p, a = pymupdf.Pixmap(p, nw, nh, None), pymupdf.Pixmap(a, nw, nh, None)
        levels.append((p, a))
    if b"\x00" in a.samples:
        return None
    ps, al = p.samples, a.samples
    cur = pymupdf.Pixmap(pymupdf.csRGB, p.width, p.height,
                         bytes(min(255, round(v * 255 / al[i // 3])) for i, v in enumerate(ps)), False)
    for p, a in reversed(levels[:-1]):
        # what is known here (weighted by how much of it is) plus the
        # smaller copy's colour for the rest
        up = pymupdf.Pixmap(cur, p.width, p.height, None).samples
        ps, al = p.samples, a.samples
        cur = pymupdf.Pixmap(pymupdf.csRGB, p.width, p.height, bytes(
            min(255, v + (255 - al[i // 3]) * up[i] // 255) for i, v in enumerate(ps)), False)
    return _rows(cur)


_SS = 4   # each cell of a shape grid is the average of _SS x _SS pixels


def _render_box(src, matrix, box, PW: int, PH: int) -> list:
    """Rows of gray pixels of the device box (x0, x1, y0, y1) of a page or
    display list drawn with `matrix`, scaled to exactly PW x PH pixels. The
    drawing is moved by a fraction of a pixel so the box starts on a whole
    one: pixel (i, j) is then the same piece of the box wherever the box
    falls on the page."""
    x0, x1, y0, y1 = box
    sx, sy = PW / max(1e-6, x1 - x0), PH / max(1e-6, y1 - y0)
    X, Y = x0 * sx, y0 * sy
    fx, fy = X - math.floor(X), Y - math.floor(Y)
    m = matrix * pymupdf.Matrix(sx, 0, 0, sy, -fx, -fy)
    X, Y = round(X - fx), round(Y - fy)
    clip = pymupdf.Rect(X - 1, Y - 1, X + PW + 1, Y + PH + 1) * ~m
    pix = src.get_pixmap(matrix=m, clip=clip, colorspace=pymupdf.csGRAY, alpha=False)
    w, h, s = pix.width, pix.height, pix.samples
    c0, r0 = X - pix.x, Y - pix.y
    if c0 >= 0 and r0 >= 0 and c0 + PW <= w and r0 + PH <= h:
        return [s[j * w + c0:j * w + c0 + PW] for j in range(r0, r0 + PH)]
    if not w or not h:
        return [bytes([255]) * PW] * PH
    out = []
    for j in range(r0, r0 + PH):   # (not expected) clamp to the picture
        jj = min(h - 1, max(0, j)) * w
        out.append(bytes(s[jj + min(w - 1, max(0, c0 + i))] for i in range(PW)))
    return out


def _grid(src, matrix, box, table, W: int, H: int, lin: bytes | None = None):
    """The device box (x0, x1, y0, y1) of a page or display list drawn with
    `matrix`, averaged down to W x H, shades mapped through `table`. With a
    second table `lin`, returns (grid, sum of the shades mapped through
    `lin`)."""
    # drawn _SS times as fine and each _SS x _SS block averaged into a cell,
    # a cell is the same piece of the box wherever the box falls on the
    # page's pixels. (Taking the nearest pixel instead moves shapes by up to
    # half a cell, and scans by a whole one as pictures are drawn snapped to
    # whole pixels; that changes how alike two shapes look more than a
    # change of font does.)
    k = _SS
    rows = _render_box(src, matrix, box, k * W, k * H)
    n = k * k
    half = n // 2
    gray = bytearray()
    for r in range(H):
        band = rows[k * r:k * r + k]
        gray.extend((sum(t) + half) // n for t in zip(*[row[i::k] for row in band for i in range(k)]))
    gray = bytes(gray)
    grid = list(gray.translate(table))
    if lin is None:
        return grid
    return grid, sum(gray.translate(lin))


def _page_grid(src, r: pymupdf.Rect, W: int, H: int, ink: bool = False):
    """Dark ink on white in rectangle r, resampled to W x H; with `ink`,
    (grid, linear amount of ink)."""
    zx, zy = W / r.width, H / r.height
    return _grid(src, pymupdf.Matrix(zx, zy), (r.x0 * zx, r.x1 * zx, r.y0 * zy, r.y1 * zy),
                 _SPEC_SOFT, W, H, _SPEC_LIN if ink else None)


def _jaccard(a: list, b: list) -> float:
    return sum(map(min, a, b)) / max(1, sum(map(max, a, b)))



def _letter_shapes(font, sample: str, widths: list | None = None):
    """The letters of `sample` written in `font`, each on a grid _GRID rows
    high that spans all the letters' height (so x-height and capitals keep
    their proportions) and its own ink width (or the given widths, to
    compare with another font). Returns (grids, aspect of each letter,
    band height for a size of 1) or None."""
    try:
        spec = _Specimen(font, list(sample))
    except Exception:
        return None
    try:
        boxes = spec.boxes
        if any(b is None or b[1] - b[0] < 1e-3 for b in boxes):
            return None
        Y0, Y1 = min(b[2] for b in boxes), max(b[3] for b in boxes)
        band = Y1 - Y0
        if band < 1e-3:
            return None
        S = _SPEC
        grids, aspects = [], []
        for i, (x0, x1, _, _) in enumerate(boxes):
            W = widths[i] if widths else max(4, min(96, round(_GRID * (x1 - x0) / band)))
            y = spec.ys[i]
            grids.append(_page_grid(spec.dl, pymupdf.Rect(S + x0 * S, y + Y0 * S, S + x1 * S, y + Y1 * S), W, _GRID))
            aspects.append((x1 - x0) / band)
        return grids, aspects, band
    finally:
        spec.doc.close()


def _font_slant(font, text: str) -> float:
    """How far the letters of `text` written in `font` lean (see _slant)."""
    try:
        spec = _Specimen(font, [text])
    except Exception:
        return 0.0
    try:
        b = spec.boxes[0]
        return 0.0 if b is None or b[1] - b[0] < 1e-3 or b[3] - b[2] < 1e-3 else _slant(spec)
    finally:
        spec.doc.close()

def _slant(spec, i: int = 0) -> float:
    """How far the letters of specimen text i lean to the right (the tangent
    of the angle from upright)."""
    x0, x1, y0, y1 = spec.boxes[i]
    H = 2 * _GRID
    W = min(800, max(16, round(H * (x1 - x0) / (y1 - y0))))
    return _grid_slant(spec.grid(i, W, H), W, H)


_SLANTS: dict = {}


def _key_slant(key: str, font) -> float:
    """How far the letters of the installed font `key` lean."""
    if key not in _SLANTS:
        _SLANTS[key] = _font_slant(font, "Hlhdbk")
    return _SLANTS[key]


def _grid_slant(g: list, W: int, H: int) -> float:
    """How far the letters on a W x H grid lean to the right (the tangent of
    the angle from upright): the shear that makes the columns of ink the
    sharpest."""
    rows = [[(x, v) for x, v in enumerate(g[j * W:(j + 1) * W]) if v] for j in range(H)]
    best = None
    for k in range(-6, 15):
        tan = 0.05 * k
        cols = [0] * (W + 2 * H)
        for j, row in enumerate(rows):
            sh = H - round(tan * (H - j))
            for x, v in row:
                cols[x + sh] += v
        score = sum(c * c for c in cols)
        if best is None or score > best[0]:
            best = (score, tan)
    return best[1]


def _ink_rows_cols(masks: list, r0: int, r1: int, c0: int, c1: int):
    """Box (c0, c1, r0, r1), ends included, of the 1s in masks[r0:r1][c0:c1]."""
    top = bottom = None
    acc = 0
    for j in range(max(0, r0), min(len(masks), r1)):
        m = masks[j]
        if m.find(1, c0, c1) != -1:
            if top is None:
                top = j
            bottom = j
            acc |= int.from_bytes(m[c0:c1], "big")
    if top is None:
        return None
    cols = acc.to_bytes(c1 - c0, "big")
    return c0 + cols.find(1), c0 + cols.rfind(1), top, bottom


def _mean_rgb(pixels: list):
    if not pixels:
        return None
    k = len(pixels)
    return tuple(sum(p[i] for p in pixels) / k / 255 for i in range(3))


def _median_rgb(pixels: list):
    if not pixels:
        return None
    return tuple(statistics.median_low(p[i] for p in pixels) / 255 for i in range(3))


def _add_extgstate(page, name: str, value: str) -> bool:
    """Put a graphics state dictionary in the page's resources."""
    doc = page.parent
    t, v = doc.xref_get_key(page.xref, "Resources")
    if t == "xref":
        rx, path = int(v.split()[0]), "ExtGState"
    elif t == "dict":
        rx, path = page.xref, "Resources/ExtGState"
    else:
        return False
    t2, v2 = doc.xref_get_key(rx, path)
    if t2 == "xref":
        doc.xref_set_key(int(v2.split()[0]), name, value)
    else:
        doc.xref_set_key(rx, path + "/" + name, value)
    return True


def _insert_rgba(page, rect, w: int, h: int, rgb: bytes, alpha: bytes):
    """Lay a picture with see-through parts on the page: its colours and its
    alpha go in as two pictures, as PyMuPDF spoils the colours of a pixmap
    that carries its own alpha."""
    pic = pymupdf.Pixmap(pymupdf.csRGB, w, h, rgb, False)
    mask = pymupdf.Pixmap(pymupdf.csGRAY, w, h, alpha, False)
    page.insert_image(rect, stream=pic.tobytes("png"), mask=mask.tobytes("png"),
                      keep_proportion=False, overlay=True)


def _rgb_int(rgb) -> int:
    r, g, b = (max(0, min(255, round(c * 255))) for c in rgb)
    return (r << 16) | (g << 8) | b


@dataclass
class _Word:
    """A word of a scanned line: characters [a, b) of the line, the extent
    the OCR gave it along the line (c0, c1), how far its ink may reach (lb,
    rb), the box of its ink in the line's frame (t0, t1, v0, v1) and the run
    of words it belongs to (seg; runs are separated by wide gaps and changes
    of size)."""
    a: int
    b: int
    text: str
    c0: float
    c1: float
    size: float = 0.0
    lb: float = 0.0
    rb: float = 0.0
    box: tuple | None = None
    seg: int = 0

    @property
    def start(self) -> float:
        return self.box[0] if self.box else self.c0

    @property
    def end(self) -> float:
        return self.box[1] if self.box else self.c1


class _Band:
    """A strip of the page around a line, rendered in the line's own frame:
    pixel (i, j) covers t = (x + i) / zoom, v = (y + j) / zoom onwards.

    The paper colour is the commonest shade near the line and ink is what
    differs from it by at least half the contrast of the darkest strokes."""

    def __init__(self, page, dl, o, d, t0, t1, v0, v1, zoom):
        self.o, self.d, self.zoom, self.dl, self.page_rect = o, d, zoom, dl, page.rect
        clip = _frame_clip(o, d, t0, t1, v0, v1) & page.rect
        self.ok = False
        if clip.is_empty:
            return
        pix = dl.get_pixmap(matrix=_frame_matrix(o, d, zoom), clip=clip, alpha=False)
        if pix.width < 2 or pix.height < 2:
            return
        gray = pymupdf.Pixmap(pymupdf.csGRAY, pix)
        self.x, self.y, self.w, self.h = pix.x, pix.y, pix.width, pix.height
        self.gray = _rows(gray)
        self.rgb = _rows(pix)
        self.ok = True

    def col(self, t: float) -> int:
        return max(0, min(self.w, math.floor(t * self.zoom - self.x)))

    def row(self, v: float) -> int:
        return max(0, min(self.h, math.floor(v * self.zoom - self.y)))

    def tv(self, c0, c1, r0, r1) -> tuple:
        """Pixel box (ends included) -> frame box (t0, t1, v0, v1)."""
        z = self.zoom
        return (self.x + c0) / z, (self.x + c1 + 1) / z, (self.y + r0) / z, (self.y + r1 + 1) / z

    def measure(self, t0, t1, v0, v1, side: float = 0.0) -> bool:
        """Find the paper shade and the ink contrast in a box. False if the
        box holds no ink (a blank or flat picture).

        The commonest shade is the paper, unless it makes the strips `side`
        wide at both ends of the box mostly ink: then it is the fill of big
        letters (word art) and the commonest shade of the strips is the paper."""
        c0, c1, r0, r1 = self.col(t0), self.col(t1), self.row(v0), self.row(v1)
        if c1 - c0 < 2 or r1 - r0 < 2:
            return False
        hist: Counter = Counter()
        for j in range(r0, r1):
            hist.update(self.gray[j][c0:c1])

        def contrast(bg):
            dh = [0] * 256
            for g, k in hist.items():
                dh[abs(g - bg)] += k
            left = 0.005 * sum(dh)
            for dv in range(255, -1, -1):
                left -= dh[dv]
                if left <= 0:
                    return dv
            return 0
        bg = hist.most_common(1)[0][0]
        d99 = contrast(bg)
        n = self.col(t0 + side) - c0
        if side > 0 and n >= 2 and c1 - c0 > 3 * n:
            strips: Counter = Counter()
            for j in range(r0, r1):
                strips.update(self.gray[j][c0:c0 + n])
                strips.update(self.gray[j][c1 - n:c1])
            T = max(30, 0.5 * d99)
            if sum(k for g, k in strips.items() if abs(g - bg) >= T) > 0.5 * strips.total():
                bg2 = strips.most_common(1)[0][0]
                d2 = contrast(bg2)
                if d2 >= 40:
                    bg, d99 = bg2, d2
        if d99 < 40:
            return False
        self.bg, self.d99 = bg, d99
        self.T = max(30, 0.5 * d99)
        self.dark = (sum(k for g, k in hist.items() if g <= bg - self.T)
                     >= sum(k for g, k in hist.items() if g >= bg + self.T))
        table = bytes(1 if abs(g - bg) >= self.T else 0 for g in range(256))
        self.masks = [r.translate(table) for r in self.gray]
        self.soft = bytes(min(255, int(255 * abs(g - bg) / (0.8 * d99))) for g in range(256))
        self.lin = bytes(min(255, int(255 * abs(g - bg) / d99)) for g in range(256))
        return True

    def line_rows(self, t0, t1, base, size):
        """Rows (first, last) of the ink of the line whose baseline is near
        `base`, without the lines above and below."""
        c0, c1 = self.col(t0), self.col(t1)
        need = 2 if c1 - c0 > 20 else 1
        occ = [m.count(1, c0, c1) for m in self.masks]
        seed = None
        for lo, hi in ((base - 0.45 * size, base - 0.05 * size), (base - 0.8 * size, base + 0.1 * size)):
            r0, r1 = self.row(lo), self.row(hi)
            if r1 > r0:
                j = max(range(r0, r1), key=occ.__getitem__)
                if occ[j] >= need:
                    seed = j
                    break
        if seed is None:
            return None
        top = bottom = seed
        for step, tol in ((-1, 0.12 * size), (1, 0.06 * size)):
            gap, j, limit = 0, seed, max(1, round(tol * self.zoom))
            while 0 <= j + step < self.h:
                j += step
                if occ[j] >= need:
                    gap = 0
                    if step < 0:
                        top = j
                    else:
                        bottom = j
                elif gap + 1 > limit:
                    break
                else:
                    gap += 1
        return top, bottom

    def word_box(self, rows, core0, core1, lb, rb, size):
        """Frame box of the ink of a word whose OCR box is [core0, core1]
        along the line, not reaching past lb and rb. None without ink."""
        c0, c1 = self.col(lb), self.col(rb)
        if c1 <= c0:
            return None
        acc = 0
        for j in range(rows[0], rows[1] + 1):
            acc |= int.from_bytes(self.masks[j][c0:c1], "big")
        cols = acc.to_bytes(c1 - c0, "big")
        k0, k1 = self.col(core0) - c0, self.col(core1) - c0
        first, last = cols.find(1, max(0, k0), k1 + 1), cols.rfind(1, max(0, k0), k1 + 1)
        if first == -1:
            return None
        tol = max(1, round(0.25 * size * self.zoom))
        while True:
            j = cols.rfind(1, max(0, first - tol), first)
            if j == -1:
                break
            first = j
        while True:
            j = cols.find(1, last + 1, last + 1 + tol)
            if j == -1:
                break
            last = j
        box = _ink_rows_cols(self.masks, rows[0], rows[1] + 1, c0 + first, c0 + last + 1)
        return self.tv(*box) if box else None

    def next_ink(self, t: float, v0: float, v1: float, paper):
        """Where the first ink after t starts along the line, between v0 and
        v1: anything whose colour differs from the paper as much as ink does
        (a lone speck does not count). None if the band shows none."""
        pr = [round(255 * x) for x in paper]
        r0, r1, lim = self.row(v0), self.row(v1), self.T
        for i in range(self.col(t), self.w):
            k, p = 0, 3 * i
            for j in range(r0, r1):
                px = self.rgb[j][p:p + 3]
                if max(abs(px[0] - pr[0]), abs(px[1] - pr[1]), abs(px[2] - pr[2])) >= lim:
                    k += 1
                    if k >= 2:
                        return (self.x + i) / self.zoom
        return None

    def ink(self, boxes: list):
        """Colour (RGB 0..1) of the strongest ink in the boxes, or None."""
        bg, found = self.bg, []
        for t0, t1, v0, v1 in boxes:
            c0, c1, r0, r1 = self.col(t0), self.col(t1), self.row(v0), self.row(v1)
            for j in range(r0, r1):
                g, row = self.gray[j], self.rgb[j]
                for i in range(c0, c1):
                    found.append((abs(g[i] - bg), row[3 * i:3 * i + 3]))
        if not found:
            return None
        top = sorted(d for d, _ in found)[int(0.98 * (len(found) - 1))]
        return _mean_rgb([p for d, p in found if d >= 0.7 * top])

    def halo(self, box: tuple, lim: tuple, reach: float) -> tuple:
        """The box grown over the faint edge of its ink (blur, compression
        noise), at most `reach` on each side, never past lim (t0, t1, v0, v1)
        and never onto the full-strength ink of something else."""
        c0, c1 = self.col(box[0]), self.col(box[1]) - 1
        r0, r1 = self.row(box[2]), self.row(box[3]) - 1
        l0, l1 = max(0, self.col(lim[0])), min(self.w, self.col(lim[1])) - 1
        m0, m1 = max(0, self.row(lim[2])), min(self.h, self.row(lim[3])) - 1
        if c1 < c0 or r1 < r0:
            return box
        lo = max(6, 0.1 * self.d99)
        sign = -1 if self.dark else 1
        faint = bytes(1 if sign * (g - self.bg) >= lo else 0 for g in range(256))
        n = max(1, round(reach * self.zoom))

        def col(i):
            rows = range(r0, r1 + 1)
            if any(self.masks[j][i] for j in rows):
                return None
            return any(faint[self.gray[j][i]] for j in rows)

        def row(j):
            if 1 in self.masks[j][c0:c1 + 1]:
                return None
            return 1 in self.gray[j][c0:c1 + 1].translate(faint)

        for step in (-1, 1):
            for _ in range(n):
                i = (c0 if step < 0 else c1) + step
                if not l0 <= i <= l1 or not col(i):
                    break
                c0, c1 = (i, c1) if step < 0 else (c0, i)
        for step in (-1, 1):
            for _ in range(n):
                j = (r0 if step < 0 else r1) + step
                if not m0 <= j <= m1 or not row(j):
                    break
                r0, r1 = (j, r1) if step < 0 else (r0, j)
        t0, t1, v0, v1 = self.tv(c0, c1, r0, r1)
        return min(t0, box[0]), max(t1, box[1]), min(v0, box[2]), max(v1, box[3])

    def outline(self, boxes: list, size: float, paper, ink):
        """The outlines drawn round the letters in the boxes (word art):
        rings of one colour each all round the ink, between it and the paper.
        Returns ((RGB 0..1, width from the letters' edge in points), ...)
        outermost first, or None."""
        sign = -1 if self.dark else 1
        strong = bytes(1 if sign * (g - self.bg) >= self.T else 0 for g in range(256))
        D = max(3, min(24, round(0.25 * size * self.zoom)))
        rings = [[] for _ in range(D + 1)]
        for t0, t1, v0, v1 in boxes:
            c0, c1 = max(0, self.col(t0) - D), min(self.w, self.col(t1) + D)
            r0, r1 = max(0, self.row(v0) - D), min(self.h, self.row(v1) + D)
            W, H = c1 - c0, r1 - r0
            if W < 3 or H < 3 or W * H > 400_000:
                continue
            dist = [-1] * (W * H)
            todo = deque()
            for j in range(H):
                row = self.gray[r0 + j][c0:c1].translate(strong)
                k = row.find(1)
                while k != -1:
                    dist[j * W + k] = 0
                    todo.append(j * W + k)
                    k = row.find(1, k + 1)
            if not todo:
                continue
            while todo:
                i = todo.popleft()
                d = dist[i] + 1
                if d > D:
                    continue
                x, y = i % W, i // W
                for yy in (y - 1, y, y + 1):
                    if 0 <= yy < H:
                        for xx in (x - 1, x, x + 1):
                            if 0 <= xx < W and dist[yy * W + xx] < 0:
                                dist[yy * W + xx] = d
                                todo.append(yy * W + xx)
                                rings[d].append(self.rgb[r0 + yy][3 * (c0 + xx):3 * (c0 + xx) + 3])
        # Going out from the ink: layers of rings of one even colour each,
        # parted by thin blends, until the paper. Word art may have one or
        # more outlines (each a layer); plain text has the paper right away.
        tol = max(16, 0.08 * self.d99)

        def near(p, q):
            return max(abs(p[c] - q[c]) for c in range(3)) <= tol
        meds, even = [None] * (D + 1), [0.0] * (D + 1)
        for d in range(2, D + 1):
            r = rings[d]
            if len(r) >= 20:
                m = tuple(statistics.median_low(p[c] for p in r) for c in range(3))
                even[d] = sum(1 for p in r if near(p, m)) / len(r)
                if even[d] >= 0.5:
                    meds[d] = m
        layers = []                       # [first ring, last ring, colour]
        for d in range(2, D + 1):
            m = meds[d]
            if m is None:
                continue
            if layers and layers[-1][1] == d - 1 and near(m, meds[d - 1]):
                layers[-1][1] = d
            else:
                layers.append([d, d, m])
        for L in layers:
            L[2] = tuple(statistics.median_low(p[c] for d in range(L[0], L[1] + 1) for p in rings[d])
                         for c in range(3))
        # the paper: the last layer, reaching the far end
        if len(layers) < 2 or layers[-1][1] < D - 2 or layers[-1][1] == layers[-1][0] or layers[0][0] > 3:
            return None
        ik = tuple(round(255 * x) for x in ink)
        pr = tuple(round(255 * x) for x in paper)
        out = []
        for k, (d0, d1, m) in enumerate(layers[:-1]):
            nxt = layers[k + 1]
            if (nxt[0] - d1 > 3 or d1 - d0 < 1 or (d1 - d0 + 1) / self.zoom < max(0.5, 0.025 * size)
                    or sum(even[d0:d1 + 1]) < 0.65 * (d1 - d0 + 1)
                    or near(m, nxt[2]) or near(m, ik) or (k == 0 and near(m, pr) and near(nxt[2], pr))):
                return None
            out.append((tuple(v / 255 for v in m), (d1 + 0.5) / self.zoom))
        return tuple(reversed(out)) or None

    def paper(self, box: tuple):
        """Colour (RGB 0..1) of the paper around a box."""
        t0, t1, v0, v1 = box
        pad = (v1 - v0) * 0.3
        c0, c1, r0, r1 = self.col(t0 - pad), self.col(t1 + pad), self.row(v0 - pad), self.row(v1 + pad)
        bg, lim, found = self.bg, self.T / 3, []
        for j in range(r0, r1):
            g, row = self.gray[j], self.rgb[j]
            for i in range(c0, c1):
                if abs(g[i] - bg) < lim:
                    found.append(row[3 * i:3 * i + 3])
        return _median_rgb(found) or (bg / 255,) * 3

    def patch(self, box: tuple, boxes: list, grid: "_Grid", size: float):
        """The paper under a frame box with the old text taken out, for paper
        that is not one flat colour: what is not the text (or its outline,
        its blur) stays as it was and the text is filled in from the paper
        round it. `boxes` are the ink boxes of its words. Returns (frame box,
        RGB pixmap on `grid`), or None when one colour does as well."""
        # a thin margin of the paper round the box (a wider one reaches what
        # lies beyond the paper the text is on)
        z = grid.z
        pad = 2 / z
        t0, t1, v0, v1 = box
        clip = _frame_clip(self.o, self.d, t0 - pad, t1 + pad, v0 - pad, v1 + pad) & self.page_rect
        if clip.is_empty:
            return None
        pix = self.dl.get_pixmap(matrix=grid.matrix(self.o, self.d), clip=clip, alpha=False)
        W, H = pix.width, pix.height
        c0, c1, r0, r1 = grid.cut(pix, box)
        if c1 - c0 < 2 or r1 - r0 < 2 or pix.n != 3:
            return None
        rgb, gray = _rows(pix), _rows(pymupdf.Pixmap(pymupdf.csGRAY, pix))
        bg, lo = self.bg, max(6.0, 0.1 * self.d99)
        full = int.from_bytes(b"\x01" * W, "big")

        def bits(table):
            return [int.from_bytes(r.translate(table), "big") for r in gray]
        faint = bits(bytes(1 if abs(g - bg) >= lo else 0 for g in range(256)))
        mask = bits(bytes(1 if abs(g - bg) >= self.T else 0 for g in range(256)))
        # anything off the paper inside the words' own boxes is theirs too
        for b0, b1, b2, b3 in boxes:
            i0, i1, j0, j1 = grid.cut(pix, (b0, b1, b2, b3))
            if i1 > i0:
                span = int.from_bytes(b"\x01" * (i1 - i0), "big") << 8 * (W - i1)
                for j in range(j0, j1):
                    mask[j] |= faint[j] & span

        def grow(m):
            h = [(r | r << 8 | r >> 8) & full for r in m]
            return [h[j] | (h[j - 1] if j else 0) | (h[j + 1] if j + 1 < H else 0) for j in range(H)]
        # out over what hangs on the text's edge (an outline, a glow, its
        # shadow): the pixels off the paper next to it, a pixel at a time, then
        # two more for the blur where it meets the paper
        for k in range(max(2, round(0.25 * size * z))):
            more = [m | (g & f) for m, g, f in zip(mask, grow(mask), faint)]
            if more == mask:
                break
            mask = more
        mask = [m.to_bytes(W, "big") for m in grow(grow(mask))]
        # one flat colour does when the rest of the box is flat (or, when the
        # text leaves little of it, the margin round it too)
        def paper(j0, j1, i0, i1):
            hist: Counter = Counter()
            for j in range(j0, j1, 2):
                g, m = gray[j], mask[j]
                hist.update(g[i] for i in range(i0, i1, 2) if not m[i])
            return hist
        hist = paper(r0, r1, c0, c1)
        if hist.total() < 0.2 * (c1 - c0) * (r1 - r0) / 4:
            hist = paper(0, H, 0, W)
        n = hist.total()
        if n < 0.05 * W * H / 4:
            return None
        lo_g = hi_g = None
        seen = 0
        for g in sorted(hist):
            seen += hist[g]
            if lo_g is None and seen >= 0.02 * n:
                lo_g = g
            if seen >= 0.98 * n:
                hi_g = g
                break
        if hi_g - lo_g <= 10:
            return None
        flip = bytes([1, 0]) + bytes(254)
        known = [m.translate(flip) for m in mask]
        # ... or when all that spreads it is the grain of the scan: averaged
        # over blocks a few pixels across, the paper is one colour
        B, w, h = 6, c1 - c0, r1 - r0
        if w >= 2 * B and h >= B:
            keep = bytes([0, 255]) + bytes(254)
            v = pymupdf.Pixmap(pymupdf.csGRAY, w, h, b"".join(
                bytes(g * k for g, k in zip(gray[j][c0:c1], known[j][c0:c1])) for j in range(r0, r1)), False)
            a = pymupdf.Pixmap(pymupdf.csGRAY, w, h, b"".join(
                known[j][c0:c1].translate(keep) for j in range(r0, r1)), False)
            v, a = pymupdf.Pixmap(v, w // B, h // B, None).samples, pymupdf.Pixmap(a, w // B, h // B, None).samples
            means = sorted(v[i] * 255 / a[i] for i in range(len(a)) if a[i] >= 160)
            if len(means) >= 4 and means[(95 * (len(means) - 1)) // 100] - means[(5 * (len(means) - 1)) // 100] <= 6:
                return None
        filled = _fill_in(W, H, rgb, known)
        if filled is None:
            return None
        out = b"".join(filled[j][3 * c0:3 * c1] for j in range(r0, r1))
        return (grid.box(pix, c0, c1, r0, r1),
                pymupdf.Pixmap(pymupdf.csRGB, c1 - c0, r1 - r0, out, False))

    def refine(self, dl, box, W, H) -> tuple:
        """A word's frame box found on the band's whole pixels, moved to
        where its ink's edges are to a fraction of a pixel: the half-way
        shade between paper and ink, measured on a picture as fine as the
        W x H grids compared with it. (Whole pixels leave the box up to half
        a pixel out at each side, which changes how alike the word and a
        font's letters look as much as a change of font does.)"""
        t0, t1, v0, v1 = box
        k = _SS
        zx, zy = k * W / max(1e-6, t1 - t0), k * H / max(1e-6, v1 - v0)
        m = 1.5 / self.zoom
        mx, my = math.ceil(m * zx), math.ceil(m * zy)
        PW, PH = k * W + 2 * mx, k * H + 2 * my
        if PW * PH > 600_000:
            return box
        T0, V0 = t0 * zx - mx, v0 * zy - my
        rows = [r.translate(self.lin) for r in _render_box(
            dl, _frame_matrix(self.o, self.d, zx, zy), (T0, T0 + PW, V0, V0 + PH), PW, PH)]
        colmax = [max(c) for c in zip(*rows[my:my + k * H])]
        rowmax = [max(r[mx:mx + k * W]) for r in rows]
        L = 128

        def first(p):
            for i, v in enumerate(p):
                if v >= L:
                    return None if i == 0 else i - 0.5 + (L - p[i - 1]) / (v - p[i - 1])
            return None

        def last(p):
            e = first(p[::-1])
            return None if e is None else len(p) - e
        ends = (first(colmax), last(colmax), first(rowmax), last(rowmax))
        if None in ends:
            return box
        a, b, c, d = ends
        new = ((T0 + a) / zx, (T0 + b) / zx, (V0 + c) / zy, (V0 + d) / zy)
        if any(abs(x - y) > m for x, y in zip(new, box)) or new[1] - new[0] < 0.5 * (t1 - t0)                 or new[3] - new[2] < 0.5 * (v1 - v0):
            return box
        return new

    def grid(self, dl, box, W, H, ink: bool = False):
        """The ink of a frame box resampled to W x H (0 = paper, 255 = ink);
        with `ink`, (grid, linear amount of ink)."""
        t0, t1, v0, v1 = box
        zx, zy = W / (t1 - t0), H / (v1 - v0)
        return _grid(dl, _frame_matrix(self.o, self.d, zx, zy), (t0 * zx, t1 * zx, v0 * zy, v1 * zy),
                     self.soft, W, H, self.lin if ink else None)


class _Specimen:
    """Texts written in a candidate font, one per row, at size _SPEC.
    box(i) is the ink box of text i for a font size of 1, relative to the
    pen and the baseline: (x0, x1, y0, y1), or None if the font lacks some
    of its characters."""

    def __init__(self, font, texts: list, slant: float = 0.0):
        S = _SPEC
        self.doc = pymupdf.open()
        width = max([font.text_length(t, fontsize=S) for t in texts] + [S]) + 2 * S
        page = self.doc.new_page(width=width, height=S * (2 * len(texts) + 1))
        tw = pymupdf.TextWriter(page.rect)
        self.ys, self.boxes = [], []
        drawn = []
        for i, text in enumerate(texts):
            y = S * (1.5 + 2 * i)
            self.ys.append(y)
            ok = bool(text.strip()) and all(_has(font, c) for c in text if not c.isspace())
            if ok and slant:
                # leaning right (morph acts in PDF space, y up) about the pen on the baseline
                one = pymupdf.TextWriter(page.rect)
                one.append((S, y), text, font=font, fontsize=S)
                one.write_text(page, morph=(pymupdf.Point(S, y), pymupdf.Matrix(1, 0, slant, 1, 0, 0)))
            elif ok:
                tw.append((S, y), text, font=font, fontsize=S)
            drawn.append(ok)
        if any(drawn) and not slant:
            tw.write_text(page)
        self.dl = page.get_displaylist(annots=False)
        z = _SPEC_ZOOM
        pix = self.dl.get_pixmap(matrix=pymupdf.Matrix(z, z), colorspace=pymupdf.csGRAY, alpha=False)
        masks = [r.translate(_SPEC_INK) for r in _rows(pix)]
        for y, ok in zip(self.ys, drawn):
            box = _ink_rows_cols(masks, int((y - 1.25 * S) * z), int((y + 0.6 * S) * z), 0, pix.width) if ok else None
            if box is None:
                self.boxes.append(None)
                continue
            c0, c1, r0, r1 = box
            self.boxes.append(((c0 / z - S) / S, ((c1 + 1) / z - S) / S,
                               (r0 / z - y) / S, ((r1 + 1) / z - y) / S))

    def grid(self, i: int, W: int, H: int, ink: bool = False):
        x0, x1, y0, y1 = self.boxes[i]
        S, y = _SPEC, self.ys[i]
        return _page_grid(self.dl, pymupdf.Rect(S + x0 * S, y + y0 * S, S + x1 * S, y + y1 * S),
                          W, H, ink)


def _fallback_font() -> pymupdf.Font:
    path = system_fonts().get("arial")
    return (load_font(path) if path else None) or load_font("helv")


def _label_glyphs(tmp: pymupdf.Document, path: str, text: str):
    """Give the letter shapes and ligatures that MuPDF's HTML engine drew
    `text` with, in the scratch document `tmp`, their letters in the font's
    map from glyphs to text (see glyphs.glyph_texts), before the page is
    copied: otherwise they read back as unknown characters."""
    font = load_font(path)
    if font is None:
        return
    extra = _glyphs.glyph_texts(path, text)
    for f in tmp[0].get_fonts():
        if f[3].split("+")[-1] == font.name:
            fix_to_unicode(tmp, f[0], extra)


def _html_text(path: str, text: str, color: int, S: float):
    """Typeset a line with MuPDF's HTML engine (shaping, joining, bidi) on a
    scratch page. Returns (doc, page, ink box (x0, x1, y0, y1) in page
    points, baseline y) or None."""
    fdir, fname = os.path.split(path)
    rtl = _first_strong_rtl(text) if text.strip() else True
    css = (f"@font-face {{font-family: fx; src: url({fname});}} "
           f"* {{margin: 0; padding: 0;}} "
           f"p {{font-family: fx; font-size: {S:.3f}px; color: #{color:06x}; "
           f"text-align: left; white-space: pre; line-height: 1.2;}}")
    body = f'<p dir="{"rtl" if rtl else "ltr"}">{html.escape(text)}</p>'
    wide = max(2000, len(text) * S * 1.5 + 4 * S)
    tmp = pymupdf.open()
    tp = tmp.new_page(width=wide, height=S * 6)
    tp.insert_htmlbox(pymupdf.Rect(S * 2, 0, wide - S * 2, S * 4), body, css=css,
                      archive=pymupdf.Archive(fdir), scale_low=1)
    ys = [ch["origin"][1] for b in tp.get_text("rawdict")["blocks"] for l in b.get("lines", [])
          for sp in l["spans"] for ch in sp["chars"] if not ch["c"].isspace()]
    if not ys:
        return None
    z = _SPEC_ZOOM
    pix = tp.get_pixmap(matrix=pymupdf.Matrix(z, z), colorspace=pymupdf.csGRAY, alpha=False)
    box = _ink_rows_cols([r.translate(_SPEC_INK) for r in _rows(pix)], 0, pix.height, 0, pix.width)
    if box is None:
        return None
    c0, c1, r0, r1 = box
    return tmp, tp, (c0 / z, (c1 + 1) / z, r0 / z, (r1 + 1) / z), statistics.median(ys)


_REF = re.compile(rb"(?<![\d.])(\d+)\s+(\d+)\s+R\b")


def _mend_dangling(doc: pymupdf.Document) -> bool:
    """Remove links to objects a damaged file no longer has (a cut-off file
    often still lists pages and page contents that were never written).

    MuPDF shows a missing page as an empty page, but any object added later
    (by subsetting fonts or by encryption, say) takes the first free number,
    which is often one of those missing ones: the page tree then points into
    itself and the saved file cannot be opened. Missing pages become real
    empty pages of the size MuPDF showed; any other link to a missing object
    is dropped from an array or set to null. Returns whether anything changed."""
    n = doc.xref_length()
    if n < 2:
        return False

    def gone(m) -> bool:
        return int(m.group(1)) >= n

    # 1. missing pages: remember where they are and how big MuPDF made them
    sizes = {}
    for i in range(doc.page_count):
        x = doc.page_xref(i)
        if x >= n:
            sizes[x] = tuple(doc[i].mediabox)
    # 2. every other link to a missing object
    changed = False
    for x in range(1, n):
        try:
            keys = doc.xref_get_keys(x)
        except Exception:
            continue
        for key in keys:
            if key == "Kids":
                continue
            kind, val = doc.xref_get_key(x, key)
            if kind not in ("xref", "array", "dict") or not any(gone(m) for m in _REF.finditer(val.encode())):
                continue
            raw = val.encode()
            if kind == "xref":
                new = b"null"
            elif kind == "array":
                new = _REF.sub(lambda m: b"" if gone(m) else m.group(0), raw)
            else:
                new = _REF.sub(lambda m: b"null" if gone(m) else m.group(0), raw)
            doc.xref_set_key(x, key, new.decode())
            changed = True
    # 3. Kids lists last: the new pages may take the numbers of the missing ones
    for x in range(1, n):
        try:
            kind, val = doc.xref_get_key(x, "Kids")
        except Exception:
            continue
        if kind != "array" or not any(gone(m) for m in _REF.finditer(val.encode())):
            continue
        kids = []
        for m in _REF.finditer(val.encode()):
            k = int(m.group(1))
            if k < n:
                kids.append(f"{k} 0 R")
                continue
            box = sizes.get(k, (0, 0, 612, 792))
            nx = doc.get_new_xref()
            doc.update_object(nx, "<</Type/Page/Parent %d 0 R/MediaBox[%g %g %g %g]/Resources<<>>>>" % ((x,) + box))
            kids.append(f"{nx} 0 R")
        doc.xref_set_key(x, "Kids", "[" + " ".join(kids) + "]")
        changed = True
    return changed


class PdfTextEngine:
    def __init__(self, data: bytes, password: str | None = None):
        self.password = password
        self.doc = self._open(data)
        # The bytes the document is equal to while MuPDF reports no change
        # since they were read or written (see snapshot). A file from disk
        # counts only when it opened as it is: not repaired, no password.
        self._clean: bytes | None = None
        if not (self.doc.is_repaired or getattr(self, "_was_repaired", False) or self._locked
                or self.doc.is_encrypted or self.doc.is_dirty):
            self._clean = data
        self.fonts = FontManager(self.doc)
        self._lines: dict = {}
        self._rules_cache: dict = {}
        self._images: dict = {}
        self._drawings_cache: dict = {}

    def _open(self, data: bytes, scan: bool = True) -> pymupdf.Document:
        """scan=False for bytes this engine wrote itself (undo snapshots, save copies)."""
        if not data:
            raise EditError("This file is empty (0 bytes), so there is nothing to open.")
        if b"%PDF" not in data[:1024]:
            raise EditError("This file is not a PDF (it does not start like one).")
        try:
            doc = pymupdf.open("pdf", data)
            # MuPDF repairs a broken file only when it trips over the damage, so touch
            # every object once now (about 10 ms per 1000 objects, capped) to find out.
            for x in range(1, min(doc.xref_length(), 20000) if scan else 1):
                try:
                    doc.xref_get_key(x, "Type")
                except Exception:
                    pass
        except Exception as e:
            raise EditError(f"This PDF is too damaged to open.\n\nDetails: {e}") from e
        # Read needs_pass only here, before authenticate: PyMuPDF reading it
        # after a successful authenticate leaves the pages showing no text.
        self._locked = bool(doc.needs_pass)
        if self._locked and not doc.authenticate(self.password or ""):
            doc.close()
            raise EditError("Wrong password.")
        if not doc.is_pdf:
            doc.close()
            raise EditError("Not a PDF file.")
        if doc.page_count < 1:
            doc.close()
            raise EditError("This PDF has no pages that can be read. It may be badly damaged.")
        if scan and doc.is_repaired:
            self._was_repaired = True
            try:
                if _mend_dangling(doc):
                    mended = pymupdf.open("pdf", doc_bytes(doc))
                    if mended.page_count == doc.page_count:
                        doc.close()
                        doc = mended
                    else:
                        mended.close()
            except Exception:
                pass  # keep the document as MuPDF repaired it
        return doc

    @property
    def repaired(self) -> bool:
        """MuPDF had to rebuild a damaged file: some content may be missing."""
        if getattr(self, "_was_repaired", False):
            return True
        try:
            return bool(self.doc.is_repaired)
        except Exception:
            return False

    def close(self):
        """Release the document (the engine is unusable afterwards)."""
        try:
            self.doc.close()
        except Exception:
            pass

    def signatures(self) -> list:
        """Names of signature fields that hold a signature (editing breaks those)."""
        names = []
        try:
            for page in self.doc:
                for w in page.widgets(types=[pymupdf.PDF_WIDGET_TYPE_SIGNATURE]) or []:
                    kind, val = self.doc.xref_get_key(w.xref, "V")
                    if kind not in ("null", None) and val not in ("null", ""):
                        names.append(w.field_name or "Signature")
        except Exception:
            pass
        return names

    # ---- document state -------------------------------------------------
    def snapshot(self) -> bytes:
        """The document as bytes, for undo and save.

        Writing a large file takes a while (a 90 MB scan: about 0.5 s), so the
        bytes last read or written are given back again while MuPDF reports no
        change since. Writing clears that report, so every write of self.doc
        must go through here."""
        if self._clean is not None and not self.doc.is_dirty:
            return self._clean
        data = doc_bytes(self.doc)
        self._clean = data if not self.doc.is_dirty else None
        return data

    def restore(self, data: bytes):
        old, self.doc = self.doc, self._open(data, scan=False)
        self._clean = None if self.doc.is_dirty else data
        self.fonts.reset(self.doc)
        self.invalidate()
        try:
            old.close()     # release the replaced document's native memory now
        except Exception:
            pass

    def invalidate(self, pno: int | None = None):
        """Forget what was read from a page (or from all pages), after the
        document was changed outside the engine."""
        caches = (self._lines, self._images, self._rules_cache, self.fonts._page_fonts,
                  self._drawings_cache)
        for cache in caches:
            if pno is None:
                cache.clear()
            else:
                cache.pop(pno, None)

    def save(self, path: str, compact_fonts: bool = True, verify_hook=None, **save_opts):
        """Write the PDF safely; `save_opts` go to PyMuPDF (a password, for example).

        The new file is built in memory, checked by opening it again, written to
        a temporary file next to `path`, flushed, read back and only then moved
        over `path` in one step. On any failure `path` keeps its old content and
        safeio.SaveError explains why."""
        from . import safeio
        out = self._open(self.snapshot(), scan=False)
        try:
            if compact_fonts:
                try:
                    out.subset_fonts()
                except Exception:
                    out.close()
                    out = self._open(self.snapshot(), scan=False)
            try:
                data = doc_bytes(out, garbage=4, deflate=True, **save_opts)
            except Exception as e:
                raise safeio.SaveError(f"The PDF could not be written: {e}") from e
        finally:
            out.close()
        pages = self.page_count
        password = save_opts.get("user_pw") or save_opts.get("owner_pw")

        def verify(written: bytes):
            try:
                check = pymupdf.open("pdf", written)
                try:
                    if check.needs_pass and not check.authenticate(password or ""):
                        raise ValueError("cannot open with the new password")
                    if check.page_count != pages:
                        raise ValueError(f"{check.page_count} pages instead of {pages}")
                    check[0].get_text("text")
                    check[pages - 1].get_text("text")
                finally:
                    check.close()
            except Exception as e:
                raise safeio.SaveError("The new copy failed its check after writing, so the file on disk "
                                       f"was left as it was. ({e})") from e
            if verify_hook:
                verify_hook(written)
        safeio.atomic_write(path, data, verify=verify)

    @property
    def page_count(self) -> int:
        return len(self.doc)

    # ---- text model -----------------------------------------------------
    def has_lines(self, pno: int) -> bool:
        """Whether the text of the page has been read already."""
        return pno in self._lines

    def lines(self, pno: int) -> list:
        if pno not in self._lines:
            self._lines[pno] = self._extract_lines(pno)
        return self._lines[pno]

    def _extract_lines(self, pno: int) -> list:
        page = self.doc[pno]
        data = content_text(page)
        lines = []
        for block in data["blocks"]:
            if block.get("type", 0) != 0:
                continue
            for ln in block["lines"]:
                if ln.get("wmode", 0):
                    continue  # vertical CJK writing is not supported
                spans, chars = [], []
                for sp in ln["spans"]:
                    cf = sp.get("char_flags", _CHAR_FILLED)
                    filled, stroked = cf & _CHAR_FILLED, cf & _CHAR_STROKED
                    rm = 0 if filled and not stroked else 2 if filled else 1 if stroked else 3
                    spans.append(SpanStyle(sp["font"], sp["size"], sp["flags"], sp["color"],
                                           sp.get("alpha", 255), rm))
                    si = len(spans) - 1
                    for ch in sp["chars"]:
                        c = ch["c"]
                        chars.append(Char(c, c if len(c) == 1 and c not in _SPACE_SET else normalize(c),
                                          tuple(ch["origin"]), tuple(ch["bbox"]), si, ch.get("synthetic", False)))
                # a space MuPDF adds for a gap next to a real space doubles it
                if any(ch.synthetic for ch in chars):
                    chars = [ch for k, ch in enumerate(chars)
                             if not (ch.synthetic and ch.n.isspace() and any(
                                 0 <= j < len(chars) and chars[j].n.isspace() and not chars[j].synthetic
                                 for j in (k - 1, k + 1)))]
                if not chars:
                    continue
                dx, dy = ln["dir"]
                o = pymupdf.Point(chars[0].origin)
                for ch in chars:
                    rx, ry = ch.origin[0] - o.x, ch.origin[1] - o.y
                    ch.t = rx * dx + ry * dy
                    ch.v = -rx * dy + ry * dx
                    w, h = ch.bbox[2] - ch.bbox[0], ch.bbox[3] - ch.bbox[1]
                    ch.adv = w if abs(dy) < 1e-3 else h if abs(dx) < 1e-3 else abs(w * dx) + abs(h * dy)
                line = Line(pno, len(lines), (dx, dy), pymupdf.Rect(ln["bbox"]), chars, spans, o)
                line.text = "".join(c.n for c in chars)
                _numbers_forward(line)
                lines += _split_far(line)
        lines = _merge_collinear(lines)
        if any(line.rtl and line.horizontal for line in lines):
            try:
                self._read_rtl(page, lines)
            except Exception:
                pass  # keep the lines as MuPDF read them
        return lines

    def _read_rtl(self, page, lines: list):
        """Read right-to-left lines again from the glyphs drawn on the page:
        in reading order (some programs write the words of a line in visual
        order), and with the true text of Arabic words whose text the PDF
        gets wrong (see glyphs.py)."""
        index = _glyphs.page_glyphs(page)
        taken: set = set()
        matched = []
        for line in lines:
            # invisible text (from OCR) shows no order of its own: it reads
            # in the order it is written (scan.py writes it for that)
            if line.rtl and line.horizontal and not line.invisible:
                got = self._line_glyphs(line, index, taken)
                if got:
                    matched.append((line, *got))
        # MuPDF puts a vowel sign where its letter is, while the page draws it
        # above or below, and it leaves some dots and signs out altogether
        marks = [g for gs in index.values() for g in gs if g.width <= 0.01 * g.size and id(g) not in taken]
        for line, glyphs, source, narrow in matched:
            size = max(s.size for s in line.spans)
            for ch in narrow:
                x, y = ch.origin
                near = [g for g in marks if id(g) not in taken and g.text[:1] == ch.c
                        and abs(g.x0 - x) < 0.6 * size and abs(g.y - y) < 0.8 * size]
                if near:
                    g = min(near, key=lambda g: abs(g.x0 - x) + abs(g.y - y))
                    taken.add(id(g))
                    source[id(g)] = ch
                    glyphs.append(g)
                # else more text of a ligature, which the ligature's glyph carries
        for g in marks:
            if id(g) in taken:
                continue
            # the letter it is drawn on, in the same font
            on = [(abs(g.y - b.y), glyphs) for _, glyphs, _, _ in matched for b in glyphs
                  if b.font == g.font and b.width > 0.01 * b.size and abs(g.y - b.y) < 0.7 * b.size
                  and b.x0 - 0.01 * b.size <= g.x0 <= b.x1 + 0.01 * b.size]
            if on:
                taken.add(id(g))
                min(on, key=lambda o: o[0])[1].append(g)
        # the installed font file that each of the PDF's fonts is a subset of
        fonts: dict = {}

        def installed(line, ch, glyphs, name):
            st = line.spans[ch.span]
            key = (st.font, st.bold, st.italic)
            if key not in fonts:
                hit = find_installed_font(*key)
                font = load_font(hit[0]) if hit else None
                same = [g for g in glyphs if g.font == name]
                fonts[key] = ((hit[0], font) if font is not None and _glyphs.installed_matches(font, same)
                              else (None, None))
            return fonts[key]

        found = []
        for line, glyphs, source, _ in matched:
            for g in glyphs:
                # Word lengthens the joints of justified Arabic lines with
                # tatweels whose text it gives as spaces
                if g.text.isspace() and id(g) in source:
                    font = installed(line, source[id(g)], glyphs, g.font)[1]
                    if font is not None and g.gid == font.has_glyph(0x640):
                        g.text, g.stretch = "ـ", True
            items = _glyphs.reading_order(glyphs, max(s.size for s in line.spans))
            # Word may draw the space that ends a right-to-left line at its
            # right edge: it still ends the text
            pos = {id(ch): k for k, ch in enumerate(line.chars)}
            ink = max((pos[id(source[id(g)])] for g in glyphs if id(g) in source and not g.text.isspace()),
                      default=-1)
            k = 0
            while (k < len(items) and items[k].base is not None and items[k].text.isspace()
                   and id(items[k].base) in source and pos[id(source[id(items[k].base)])] > ink):
                k += 1
            items = items[k:] + items[:k]
            if items:
                found.append((line, items, source))
        # the words of each installed font, to be read and confirmed together
        jobs: dict = {}
        plans = []
        for line, items, source in found:
            invisible = all(line.spans[source[id(it.base)].span].render_mode == 3
                            for it in items if it.base is not None)
            words, i = [], 0
            while i < len(items):
                j = i
                while (j < len(items) and items[j].base is not None and items[j].arabic
                       and items[j].base.font == items[i].base.font):
                    j += 1
                if j == i:
                    i += 1
                    continue
                cl = tuple((it.base.gid, tuple(sorted(m.gid for m in it.marks))) for it in items[i:j])
                hints = [it.text + "".join(m.text for m in it.marks if _is_mark(m.text)) for it in items[i:j]]
                sample = [g for it in items if it.base is not None for g in [it.base] + it.marks]
                path = installed(line, source[id(items[i].base)], sample, items[i].base.font)[0]
                if invisible:
                    path = None
                words.append((i, j, cl, hints, path))
                if path:
                    jobs.setdefault(path, []).append((cl, hints))
                i = j
            plans.append((line, items, source, words))
        read: dict = {}
        for path, todo in jobs.items():
            shaper = _glyphs.shaper(path)
            if shaper is not None:
                for (cl, _), segs in zip(todo, shaper.read(todo)):
                    read[(path, cl)] = segs
        for line, items, source, words in plans:
            self._rebuild_line(line, items, source, words, read)

    @staticmethod
    def _line_glyphs(line: Line, index: dict, taken: set):
        """The glyphs drawn where MuPDF read the line's characters (`index`
        has the page's glyphs by origin), the character read for each glyph,
        and the zero-width characters without a glyph there; None when the
        line and the glyphs do not match up."""
        source, glyphs, narrow = {}, [], []
        for ch in line.chars:
            if ch.synthetic:
                continue
            gx, gy = round(ch.origin[0] * 4), round(ch.origin[1] * 4)
            wide = ch.bbox[2] - ch.bbox[0] > EPS
            best = None
            for ox, oy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
                for g in index.get((gx + ox, gy + oy), ()):
                    if id(g) in taken:
                        continue
                    if g.text[:1] == ch.c:
                        best = g
                        break
                    if wide and best is None:
                        best = g
                if best is not None and best.text[:1] == ch.c:
                    break
            if best is None:
                if wide:
                    return None
                narrow.append(ch)
                continue
            taken.add(id(best))
            source[id(best)] = ch
            glyphs.append(best)
        return (glyphs, source, narrow) if glyphs else None

    @staticmethod
    def _rebuild_line(line: Line, items: list, source: dict, words: list, read: dict):
        """Replace the line's characters with those read from its glyphs."""
        def glyph_box(it):
            ch = source[id(it.base)]
            return ch.bbox[1], ch.bbox[3], ch.origin[1], ch.span

        chars: list = []

        def put(text, run, x0, x1):
            """Characters of `text` drawn by the Items `run`, spread over
            x0..x1 in reading order (right to left for right-to-left text)."""
            y0, y1, y, span = glyph_box(run[0])
            shared = len(run) > 1 or len(text) > 1 or any(it.marks for it in run)
            pts = tuple(g.centre for it in run for g in [it.base] + it.marks) if shared else ()
            letters = [c for c in text if not _is_mark(c)] or [text[:1]]
            w = (x1 - x0) / len(letters)
            backwards = any(is_rtl_char(c) for c in text)
            k = 0
            last = x1 if backwards else x0
            for c in text:
                if _is_mark(c) and k:
                    a = b = last  # a vowel sign has no width of its own
                else:
                    a, b = (x1 - (k + 1) * w, x1 - k * w) if backwards else (x0 + k * w, x0 + (k + 1) * w)
                    last = a if backwards else b
                    k += 1
                chars.append(Char(c, normalize(c), (a, y), (a, y0, b, y1), span, False, adv=b - a, pts=pts))

        starts = {w[0]: w for w in words}
        i = 0
        while i < len(items):
            it = items[i]
            if i in starts:
                _, j, cl, hints, path = starts[i]
                segs = read.get((path, cl)) if path else None
                if not segs:
                    segs = [(h or other.text, 1) for h, other in zip(hints, items[i:j])]
                # a stretching tatweel is drawn as part of the letter before it
                # (after it at the start of a word) and is not in the text
                kept, k, lead = [], i, 0
                for text, n in segs:
                    if all(it.base.stretch for it in items[k:k + n]):
                        if kept:
                            kept[-1] = (kept[-1][0], kept[-1][1] + n)
                        else:
                            lead += n
                    else:
                        kept.append((text, n + lead))
                        lead = 0
                    k += n
                segs = kept or segs
                k = i
                for text, n in segs:
                    run = items[k:k + n]
                    put(text, run, min(r.x0 for r in run), max(r.x1 for r in run))
                    k += n
                i = j
                continue
            if it.base is None:
                near = items[i - 1] if i > 0 and items[i - 1].base is not None else items[i + 1]
                y0, y1, y, span = glyph_box(near)
                chars.append(Char(" ", " ", (it.x0, y), (it.x0, y0, it.x1, y1), span, True, adv=it.x1 - it.x0))
            else:
                text = it.base.text + "".join(m.text for m in it.marks if _is_mark(m.text))
                put(text, [it], it.x0, it.x1)
            i += 1
        if not chars:
            return
        o = line.origin = pymupdf.Point(next(ch.origin for ch in chars if not ch.synthetic))
        for ch in chars:
            ch.t = ch.origin[0] - o.x
            ch.v = ch.origin[1] - o.y
            line.bbox |= ch.bbox
        line.chars = chars
        line.text = "".join(ch.n for ch in chars)

    def line_at(self, pno: int, point) -> Line | None:
        """Line under an (unrotated) page point, preferring the smallest box."""
        p = pymupdf.Point(point)
        best = None
        for line in self.lines(pno):
            if not line.text.strip():
                continue
            r = pymupdf.Rect(line.bbox)
            r.x0 -= 1; r.x1 += 1
            if p in r and (best is None or r.get_area() < best[0]):
                best = (r.get_area(), line)
        return best[1] if best else None

    # ---- search ---------------------------------------------------------
    @staticmethod
    def compile(query: str, match_case=False, whole_word=False, regex=False) -> re.Pattern:
        pattern = query if regex else re.escape(normalize(query))
        if whole_word:
            pattern = rf"(?<!\w)(?:{pattern})(?!\w)"
        return re.compile(pattern, 0 if match_case else re.IGNORECASE)

    def search(self, rx: re.Pattern, pages=None) -> list:
        results = []
        for pno in (pages if pages is not None else range(self.page_count)):
            lines = self.lines(pno)
            same_text: dict = {}
            for line in lines:
                same_text.setdefault(line.text, []).append(line)
            for line in lines:
                found = [m for m in rx.finditer(line.text) if m.end() > m.start()]
                if not found:
                    continue
                peers = same_text[line.text]
                if len(peers) > 1 and any(t.index < line.index for t in self._twins(peers, line)):
                    continue  # text drawn twice in one place is found once
                for m in found:
                    a, b = max(0, m.start() - 30), min(len(line.text), m.end() + 30)
                    ctx = ("…" if a else "") + line.text[a:b].strip() + ("…" if b < len(line.text) else "")
                    results.append(Match(pno, line.index, m.start(), m.end(),
                                         line.range_rect(m.start(), m.end()), m, ctx))
        return results

    # ---- editing --------------------------------------------------------
    def replace_matches(self, matches: list, replacement: str, regex=False, squeeze=True) -> dict:
        """Replace the given matches. Returns a report (counts, fonts used)."""
        by_line: dict = {}
        for mt in matches:
            by_line.setdefault((mt.pno, mt.line), []).append(mt)
        by_page: dict = {}
        for (pno, li), group in by_line.items():
            line = self.lines(pno)[li]
            group.sort(key=lambda m: m.start)
            pieces, pos = [], 0
            for mt in group:
                if mt.start < pos:
                    continue  # overlapping match
                if mt.start > pos:
                    pieces.append(("keep", pos, mt.start))
                text = mt.m.expand(replacement) if (regex and mt.m) else replacement
                pieces.append(("new", mt.start, mt.end, normalize(text)))
                pos = mt.end
            if pos < len(line.chars):
                pieces.append(("keep", pos, len(line.chars)))
            by_page.setdefault(pno, []).append((line, pieces))
        report = {"replaced": 0, "fonts": {}, "warnings": []}
        for pno, edits in by_page.items():
            self._apply(pno, edits, squeeze, report)
            report["replaced"] += sum(1 for _, p in edits for x in p if x[0] == "new")
        return report

    def edit_line(self, line: Line, new_text: str, squeeze=True, fmt: TextFormat | None = None) -> dict:
        """Change the text of a line and, with `fmt`, its formatting (font,
        size, colour, bold / italic, underline / strike-through, alignment)."""
        new_text = normalize(new_text)
        old = line.text
        if fmt is not None and fmt.empty():
            fmt = None
        if new_text == old and fmt is None:
            return {"replaced": 0, "fonts": {}, "warnings": []}
        pieces = []
        if new_text == old:
            pieces.append(("keep", 0, len(line.chars)))
        else:
            for op, i1, i2, j1, j2 in SequenceMatcher(None, old, new_text, autojunk=False).get_opcodes():
                if op == "equal":
                    pieces.append(("keep", i1, i2))
                else:
                    pieces.append(("new", i1, i2, new_text[j1:j2]))
        report = {"replaced": 1, "fonts": {}, "warnings": []}
        self._apply(line.pno, [(line, pieces)], squeeze, report, fmt)
        return report

    # ---- formatting -------------------------------------------------------
    def line_format(self, line: Line) -> TextFormat:
        """How a line is formatted now, for the Format panel: every field set."""
        st = line.spans[self.main_span(line)] if line.spans else SpanStyle("Helvetica", 11, 0, 0, 255, 0)
        page = self.doc[line.pno]
        with _unrotated(page):
            deco = self._decorations(page, line)
            align = self._guess_align(page, line)
        return TextFormat(_split_font_name(st.font)[0], round(st.size, 1), st.color, st.bold, st.italic,
                          "underline" in deco["full"], "strike" in deco["full"], align, 0.0,
                          round(st.alpha / 255, 2))

    @staticmethod
    def style_format(style: SpanStyle | None, rtl: bool = False) -> TextFormat:
        """The formatting new text written in `style` gets (see add_spot)."""
        if style is None:
            return TextFormat(_split_font_name(_fallback_font().name)[0], 11.0, 0, False, False,
                              False, False, "right" if rtl else "left", 0.0, 1.0)
        return TextFormat(_split_font_name(style.font)[0], round(style.size, 1), style.color, style.bold,
                          style.italic, False, False, "right" if rtl else "left", 0.0,
                          round(style.alpha / 255, 2))

    def _drawings(self, page) -> list:
        """The page's vector paths: (rect, line width, sRGB colour), in
        unrotated page coordinates."""
        pno = page.number
        if pno not in self._drawings_cache:
            out = []
            try:
                with _unrotated(page):
                    paths = page.get_drawings()
            except Exception:
                paths = []
            for p in paths:
                col = p.get("fill") if p.get("fill") is not None else p.get("color")
                width = (p.get("width") or 0) if "s" in (p.get("type") or "") else 0
                out.append((pymupdf.Rect(p["rect"]), width, _rgb_int(col) if col else None))
            self._drawings_cache[pno] = out
        return self._drawings_cache[pno]

    def _decorations(self, page, line: Line) -> dict:
        """Underlines and strike-through lines drawn as thin vector paths
        under or across the letters of `line`: {"underline": [rects],
        "strike": [rects] (page coordinates, padded), "full": {kinds running
        under (nearly) all of the line}, "color": {kind: sRGB}}."""
        out = {"underline": [], "strike": [], "full": set(), "color": {}}
        vis = [c for c in line.chars if not c.n.isspace()]
        if not vis:
            return out
        size = statistics.median(line.spans[c.span].size for c in vis)
        t0, t1 = min(c.t for c in vis), max(c.t + c.adv for c in vis)
        base = statistics.median(c.v for c in vis)
        m = _frame_matrix(line.origin, line.dir, 1)
        cover: dict = {"underline": [], "strike": []}
        for r, width, color in self._drawings(page):
            pts = [pymupdf.Point(x, y) * m for x in (r.x0, r.x1) for y in (r.y0, r.y1)]
            q = pymupdf.Rect(min(p.x for p in pts), min(p.y for p in pts),
                             max(p.x for p in pts), max(p.y for p in pts))
            thick = q.height + width
            if thick > 0.2 * size or q.width < 0.4 * size:
                continue
            if q.x0 < t0 - 0.6 * size or q.x1 > t1 + 0.6 * size:
                continue   # longer than the text: a rule or a table border
            cv = (q.y0 + q.y1) / 2 - base
            if -0.02 * size <= cv <= 0.4 * size:
                kind = "underline"
            elif -0.55 * size <= cv <= -0.1 * size:
                kind = "strike"
            else:
                continue
            pad = max(width, 0.5) / 2 + 0.3
            out[kind].append(pymupdf.Rect(r.x0 - pad, r.y0 - pad, r.x1 + pad, r.y1 + pad))
            cover[kind].append((max(q.x0, t0), min(q.x1, t1)))
            if color is not None:
                out["color"].setdefault(kind, color)
        for kind, parts in cover.items():
            got, end = 0.0, -float("inf")
            for a, b in sorted(parts):
                a = max(a, end)
                if b > a:
                    got += b - a
                    end = b
            if got >= 0.85 * (t1 - t0):
                out["full"].add(kind)
        return out

    def _guess_align(self, page, line: Line) -> str:
        """How a line seems to be aligned in its space: "left", "center" or
        "right"."""
        default = "right" if line.rtl else "left"
        vis = [c for c in line.chars if not c.n.isspace()]
        if not vis:
            return default
        size = max(line.spans[c.span].size for c in vis)
        lo, hi = self._t_limits(page, line, size)
        t0, t1 = min(c.t for c in vis), max(c.t + c.adv for c in vis)
        near_left, near_right = t0 - lo < 1.5 * size, hi - t1 < 1.5 * size
        centred = abs((t0 + t1) / 2 - (lo + hi) / 2) < max(0.75 * size, 0.03 * (hi - lo))
        if near_left and near_right:
            return default
        if near_left:
            return "left"
        if near_right:
            return "right"
        return "center" if centred else default

    def _deco_plan(self, page, line: Line, fmt: TextFormat, cull: list) -> tuple:
        """Which decorations the edited line gets ({"underline": bool,
        "strike": bool}) and their colours; the old ones that go are added to
        `cull`."""
        deco = self._decorations(page, line) if line.chars else {"underline": [], "strike": [],
                                                                 "full": set(), "color": {}}
        want = {}
        for kind, flag in (("underline", fmt.underline), ("strike", fmt.strike)):
            had = kind in deco["full"]
            want[kind] = had if flag is None else bool(flag)
            if deco[kind] and (flag is not None or had):
                cull.extend(deco[kind])
        return want, deco["color"]

    def _plan_styled(self, page, line: Line, pieces: list, fmt: TextFormat, squeeze: bool,
                     report: dict, cull: list, base: FontChoice | None = None, slant: float = 0.0):
        """Redraw a whole left-to-right line with the formatting of `fmt`.
        Fonts: the line's own (as `_plan_ltr` chooses it) when family and
        style stay; else the installed font of the family and style asked
        for, a missing bold or italic face simulated (letters outlined /
        leaning). Kept letters keep their spacing when their font stays.
        The line keeps its alignment (left edge, centre or right edge) unless
        `fmt.align` sets one: then it is aligned in its free space (added
        text: at the point clicked). `base`: the font for text added in the
        look of another line."""
        chars, n = line.chars, len(line.chars)
        spans = line.spans or [SpanStyle("Helvetica", 11, 0, 0, 255, 0)]
        main = self.main_span(line)
        size0 = max((s.size for s in spans), default=10)
        r = (fmt.size / spans[main].size) if fmt.size and spans[main].size > 0 else 1.0
        gap_min = 0.25 * size0
        seg = [0] * n
        for k in range(1, n):
            prev, cur = chars[k - 1], chars[k]
            gap = cur.t - (prev.t + prev.adv)
            big_space = prev.n.isspace() and prev.adv > 1.2 * size0
            seg[k] = seg[k - 1] + (1 if gap > 0.8 * size0 or big_space else 0)

        def style_index(i, j):
            if j > i and i < n:
                return chars[i].span
            if i > 0:
                return chars[i - 1].span
            return chars[0].span if n else main

        def gap_before(k):
            prev = chars[k - 1]
            return chars[k].t - (prev.t + prev.adv)

        # the text each span will hold, for choosing its font
        span_text: dict = {}
        for p in pieces:
            if p[0] == "keep":
                for k in range(p[1], p[2]):
                    span_text.setdefault(chars[k].span, []).append(chars[k].n)
            else:
                span_text.setdefault(style_index(p[1], p[2]), []).extend(p[3])
        looks: dict = {}

        def look(si):
            """(font, sx, size factor, fake bold, slant, keeps spacing)"""
            if si in looks:
                return looks[si]
            st = spans[si]
            text = "".join(span_text.get(si, ()))
            bold = st.bold if fmt.bold is None else bool(fmt.bold)
            italic = st.italic if fmt.italic is None else bool(fmt.italic)
            same_family = fmt.family is None or family_key(fmt.family) == family_key(st.font)
            if same_family and bold == st.bold and italic == st.italic:
                fc = base or self.fonts.choose(line, si, text)
                report["fonts"][fc.label] = fc.quality
                looks[si] = (fc.font, fc.sx, fc.scale, False, slant, True)
                return looks[si]
            got = _styled_font(fmt.family or st.font, bold, italic, _generic_kind(st))
            font, _, fb, fi, exact = got
            if (not exact and fmt.family is None and (bold or not st.bold)
                    and (italic or not st.italic)):
                # the line's own font is not installed: it is kept, the
                # added bold or italic simulated
                fc = base or self.fonts.choose(line, si, text)
                font, sx, scale, quality = fc.font, fc.sx, fc.scale, fc.quality
                fb, fi = bold and not st.bold, italic and not st.italic
                name = strip_subset(fc.label.split(" (")[0])
            else:
                sx, scale, quality = 1.0, 1.0, (1 if exact else 2)
                name = font.name
            extra = [w for w, on in (("bold", fb), ("italic", fi)) if on]
            label = f"{name} (chosen in Format" + (f", {' and '.join(extra)} simulated)" if extra else ")")
            if not exact and fmt.family:
                label = f"{name} (substitute for {fmt.family}, not installed)"
            report["fonts"][label] = quality
            looks[si] = (font, sx, scale, fb, max(slant, 0.2) if fi else slant, False)
            return looks[si]

        vis = [c for c in chars if not c.n.isspace()]
        vbase = statistics.median(c.v for c in vis) if vis else 0.0
        glyphs, advs, gseg = [], [], []
        track = float(fmt.spacing or 0.0)
        alpha_set = None if fmt.opacity is None else max(0, min(255, round(fmt.opacity * 255)))

        def put(c, pen, v, si, keep_adv=None):
            st = spans[si]
            font, sx, scale, fb, sl, keeps = look(si)
            f = FontManager.for_char(c, font)
            if f is not font:
                report["fonts"][f"{f.name} (for missing characters)"] = 2
            gsize = st.size * scale * r
            color = st.color if fmt.color is None else fmt.color
            ow = 0.02 * gsize if fb else 0.0
            if keep_adv is not None and (keeps or c.isspace()):
                adv = keep_adv * r
            else:
                adv = _advance(f, c) * gsize * sx + 2 * ow
            adv += track
            rm = st.render_mode if st.render_mode in (0, 1, 2, 3) else 0
            glyphs.append(Glyph(c, pen + ow, vbase + (v - vbase) * r, f, gsize, color,
                                st.alpha if alpha_set is None else alpha_set, rm, sx,
                                ((color, ow),) if fb else None, sl))
            advs.append(adv)
            return adv

        pen, prev = 0.0, None   # prev: index of the last kept character placed
        for p in pieces:
            if p[0] == "keep":
                for k in range(p[1], p[2]):
                    if k > 0:
                        if prev == k - 1:
                            pen += gap_before(k) * r
                        elif seg[k] != seg[k - 1]:
                            pen += max(gap_before(k), gap_min) * r
                    ch = chars[k]
                    gseg.append(seg[k])
                    pen += put(ch.n, pen, ch.v, ch.span, ch.adv)
                    prev = k
            else:
                _, i, j, text = p
                si = style_index(i, j)
                if 0 < i < n and j > i and seg[i] != seg[i - 1] and prev == i - 1:
                    pen += max(gap_before(i), gap_min) * r
                if i < n:
                    v = chars[i].v if j > i else (chars[i - 1].v if i > 0 else chars[i].v)
                    s = seg[i] if j > i else (seg[i - 1] if i > 0 else 0)
                else:
                    v = chars[i - 1].v if i > 0 else 0.0
                    s = seg[i - 1] if i > 0 else 0
                for c in text:
                    gseg.append(s)
                    pen += put(c, pen, v, si)
                prev = None
        if not glyphs:
            return set(range(n)), None
        want, deco_color = self._deco_plan(page, line, fmt, cull)

        def extent():
            ks = [i for i, g in enumerate(glyphs) if not g.c.isspace()] or range(len(glyphs))
            # the spacing after the last letter is not part of the text
            return min(glyphs[i].t for i in ks), max(glyphs[i].t + advs[i] - track for i in ks)

        def move(dt):
            for g in glyphs:
                g.t += dt

        size_new = spans[main].size * r
        lo, hi = self._t_limits(page, line, size_new)
        L0, L1 = extent()
        width = L1 - L0
        mode = fmt.align or self._guess_align(page, line)
        if not n:     # added text: at the point clicked
            start = {"left": 0.0, "center": -width / 2, "right": -width}[mode]
        elif fmt.align:
            start = {"left": lo, "center": (lo + hi) / 2 - width / 2, "right": hi - width}[mode]
        else:
            O0, O1 = (min(c.t for c in vis), max(c.t + c.adv for c in vis)) if vis else (0.0, 0.0)
            start = {"left": O0, "center": (O0 + O1) / 2 - width / 2, "right": O1 - width}[mode]
        move(start - L0)
        # stay clear of other text, table borders and the margin
        room = {"left": hi - start, "right": start + width - lo, "center": hi - lo}[mode]
        if width > room + 0.25:
            if not squeeze:
                report["warnings"].append(self._OVERLAP_WARNING)
            elif width > 1e-6:
                need = max(room, 0.0) / width
                f = max(need, MIN_SQUEEZE)
                k = need / f
                if k < MIN_SHRINK:
                    raise self._too_long(line)
                pivot = {"left": start, "right": start + width, "center": start + width / 2}[mode]
                for i, g in enumerate(glyphs):
                    g.t = pivot + (g.t - pivot) * f * k
                    g.sx *= f
                    g.size *= k
                    g.v = vbase + (g.v - vbase) * k
                    if g.outline:
                        g.outline = tuple((col, w * k) for col, w in g.outline)
                    advs[i] *= f * k
        if mode == "center" or squeeze:
            a, b = extent()
            if b > hi + 0.25 and a - (b - hi) >= lo - 0.25:
                move(hi - b)
            elif a < lo - 0.25 and b + (lo - a) <= hi + 0.25:
                move(lo - a)

        # underline / strike-through, one bar per run of text (segment)
        bars = []
        sizes = [g.size for g in glyphs if not g.c.isspace()]
        S = statistics.median(sizes) if sizes else size_new
        thick = max(0.05 * S, 0.5)
        main_color = spans[main].color if fmt.color is None else fmt.color
        alpha = spans[main].alpha if alpha_set is None else alpha_set
        for kind, v0 in (("underline", vbase + 0.08 * S), ("strike", vbase - 0.28 * S - thick / 2)):
            if not want[kind]:
                continue
            col = deco_color.get(kind, main_color) if fmt.color is None else main_color
            runs: dict = {}
            for i, g in enumerate(glyphs):
                if not g.c.isspace():
                    a, b = runs.get(gseg[i], (g.t, g.t + advs[i] - track))
                    runs[gseg[i]] = (min(a, g.t), max(b, g.t + advs[i] - track))
            for a, b in runs.values():
                bars.append((a, b, v0, v0 + thick, col, alpha))

        o, d = line.origin, line.dir

        def draw(pg):
            self._draw_glyphs(pg, line, glyphs)
            if bars:
                sh = pg.new_shape()
                for a, b, v0, v1, col, al in bars:
                    pts = [_fpoint(o, d, a, v0), _fpoint(o, d, b, v0), _fpoint(o, d, b, v1), _fpoint(o, d, a, v1)]
                    sh.draw_polyline(pts + pts[:1])
                    sh.finish(fill=pymupdf.sRGB_to_pdf(col), color=None, closePath=True, width=0,
                              fill_opacity=(al / 255) if al < 255 else 1)
                sh.commit()
        # the part of the page the new text covers (checked when it is put in place)
        a, b = extent()
        tall = max(g.size for g in glyphs)
        pts = [_fpoint(o, d, t, v) for t in (a, b) for v in (vbase - 1.2 * tall, vbase + 0.6 * tall)]
        draw.area = pymupdf.Rect(min(p.x for p in pts), min(p.y for p in pts),
                                 max(p.x for p in pts), max(p.y for p in pts))
        return set(range(n)), draw

    def preview_font(self, line: Line, text: str) -> str:
        """Describe which font would be used to write `text` on `line`."""
        if not line.chars:
            return ""
        counts: dict = {}
        for ch in line.chars:
            counts[ch.span] = counts.get(ch.span, 0) + 1
        span = max(counts, key=counts.get)
        if self._over_scan(self.doc[line.pno], line):
            return "An installed font matched to the scanned letters"
        return self.fonts.choose(line, span, text).label

    # ---- adding text ------------------------------------------------------
    @staticmethod
    def main_span(line: Line) -> int:
        """The span most of the line's letters are written in."""
        counts: dict = {}
        for ch in line.chars:
            if not ch.n.isspace():
                counts[ch.span] = counts.get(ch.span, 0) + 1
        return max(counts, key=counts.get) if counts else 0

    def nearest_line(self, pno: int, point) -> Line | None:
        """The line with text nearest an (unrotated) page point, whose look
        new text written there takes. Lines on other rows count as further
        away than lines as far away on the same row."""
        p = pymupdf.Point(point)
        page = self.doc[pno]
        best = None
        for line in self.lines(pno):
            if not line.text.strip():
                continue
            if line.invisible and not self._over_scan(page, line):
                continue
            r = line.bbox
            gx, gy = max(r.x0 - p.x, 0, p.x - r.x1), max(r.y0 - p.y, 0, p.y - r.y1)
            if abs(line.dir[0]) >= abs(line.dir[1]):
                gy *= 1.5
            else:
                gx *= 1.5
            d = math.hypot(gx, gy)
            if best is None or d < best[0]:
                best = (d, line)
        return best[1] if best else None

    def is_scanned(self, line: Line) -> bool:
        """True for a line read from a scanned picture (by OCR)."""
        return self._over_scan(self.doc[line.pno], line)

    def _row_pitch(self, like: Line, size: float) -> float:
        """Distance between the baselines of the lines of `like`'s column
        written like it (same direction, about the same size)."""
        o, (dx, dy) = like.origin, like.dir
        vis = [c for c in like.chars if not c.n.isspace()] or like.chars
        t0, t1 = min(c.t for c in vis), max(c.t + c.adv for c in vis)
        vs = []
        for l in self.lines(like.pno):
            if not l.text.strip() or l.dir[0] * dx + l.dir[1] * dy < 0.999:
                continue
            if abs(max((s.size for s in l.spans), default=0) - size) > 0.25 * size:
                continue
            ux, uy = l.origin.x - o.x, l.origin.y - o.y
            t = ux * dx + uy * dy
            if t + max(c.t + c.adv for c in l.chars) < t0 or t + min(c.t for c in l.chars) > t1:
                continue   # another column
            vs.append(-ux * dy + uy * dx)
        vs.sort()
        gaps = [b - a for a, b in zip(vs, vs[1:]) if 0.9 * size < b - a < 3 * size]
        return statistics.median(gaps) if gaps else 1.2 * size

    def _scan_look(self, page, like: Line):
        """How new text next to the scanned line `like` should look:
        (font, size, horizontal scale, baseline offset, sRGB colour, slant),
        matched to its scanned letters, or None when the picture shows
        nothing under it."""
        got = self._scan_words(page, like, {})
        if got is None:
            return None
        band, dl, words, _, size, base = got
        usable = [wi for wi, w in enumerate(words) if w.box and any(c.isalnum() for c in w.text)
                  and w.box[3] - w.box[2] >= 0.25 * size]
        if not usable:
            return None
        # the longest words show the shape of the letters best
        picks = [(wi, 1) for wi in sorted(usable, key=lambda wi: -len(words[wi].text))[:6]]
        font, s, sx, baseline, _, slant = self._fit_scan_font(band, dl, words, picks, size, base)
        ink = band.ink([w.box for w in words if w.box])
        return font, s, sx, baseline, (_rgb_int(ink) if ink else 0), slant

    @staticmethod
    def _upright(page) -> pymupdf.Point:
        """The (unrotated) page direction that reads upright on the screen."""
        m = pymupdf.Matrix(page.rotation_matrix)
        m.e = m.f = 0
        return pymupdf.Point(1, 0) * ~m

    def _spot(self, pno: int, p, like, size: float, base_off: float, ends_right: bool, level: bool, up):
        """Where text of `size` written at page point `p` starts, and which
        way it runs: (dx, dy, origin of its baseline; its right end when it
        `ends_right`). Next to `like`, on its row or on one that would follow
        it, lined up with its edge when close to it; `base_off` is like's
        baseline in its own frame. `level` sets slightly askew text level.
        Refuses a spot where there is text already."""
        if like is not None:
            dx, dy = like.dir
            o = like.origin
            ux, uy = p.x - o.x, p.y - o.y
            t = ux * dx + uy * dy
            # a click marks the middle of the letters, not their baseline
            v = -ux * dy + uy * dx + 0.35 * size
            pitch = self._row_pitch(like, size)
            k = round((v - base_off) / pitch)
            if abs(k) <= 3 and abs(v - base_off - k * pitch) < 0.3 * pitch:
                v = base_off + k * pitch
            vis = [c for c in like.chars if not c.n.isspace()] or like.chars
            edge = max(c.t + c.adv for c in vis) if ends_right else min(c.t for c in vis)
            if abs(t - edge) < 0.6 * size:
                t = edge
        else:
            dx, dy = up.x, up.y
            o, t, v = p, 0.0, 0.35 * size
        if level and not (abs(dx - 1) < 1e-3 and abs(dy) < 1e-3) and dx > 0 and abs(dy) < 0.05:
            dx, dy = 1.0, 0.0   # a scan a little askew: right-to-left text is set level
        origin = pymupdf.Point(o.x + t * dx - v * dy, o.y + t * dy + v * dx)
        # just inside where the first letter goes, halfway up the letters
        a = -0.5 if ends_right else 0.5
        probe = pymupdf.Point(origin.x + a * dx + 0.3 * size * dy, origin.y + a * dy - 0.3 * size * dx)
        if self.line_at(pno, probe) is not None:
            raise EditError(f"There is already text at that spot on page {pno + 1}. "
                            "Click the text itself to change it, or add the new text where the page is free.")
        return dx, dy, origin

    def add_spot(self, pno: int, point, rtl: bool = False) -> dict:
        """Where text typed at an (unrotated) page point would be written,
        for showing a box to type it in: {"origin", "dir", "size", "like",
        "style"}; for right-to-left text (`rtl`) the origin is its right end.
        Raises EditError where there is text already."""
        p = pymupdf.Point(point)
        page = self.doc[pno]
        like = self.nearest_line(pno, p)
        base_off, style = 0.0, None
        if like is not None:
            style = like.spans[self.main_span(like)]
            size = style.size
            vis = [c for c in like.chars if not c.n.isspace()]
            if vis:
                base_off = statistics.median(c.v for c in vis)
        else:
            size = 11.0
        dx, dy, origin = self._spot(pno, p, like, size, base_off, rtl, rtl, self._upright(page))
        return {"origin": origin, "dir": (dx, dy), "size": size, "like": like, "style": style}

    def add_text(self, pno: int, point, text: str, squeeze: bool = True, like: Line | None = None,
                 fmt: TextFormat | None = None, at: tuple | None = None) -> dict:
        """Write `text` where there was none, at an (unrotated) page point,
        in the look of the nearest line (or `like`): its font, size, colour
        and direction; on a scanned page, the installed font most like its
        scanned letters, in their colour. Near the row of that line, or of
        a line that would follow it at the same spacing, the text sits on
        that row; near its left edge (its right edge, for right-to-left
        text), it lines up with it. Returns a report like `edit_line`'s."""
        report = {"replaced": 0, "fonts": {}, "warnings": []}
        text = normalize(re.sub(r"[\r\n]+", " ", text))
        if not text.strip():
            return report
        page = self.doc[pno]
        p = pymupdf.Point(point) if point is not None else pymupdf.Point(at[2])
        if like is None:
            like = self.nearest_line(pno, p)
        up = self._upright(page)
        rtl_chars = any(is_rtl_char(c) for c in text)
        if fmt is not None and fmt.empty():
            fmt = None
        if fmt is not None and fmt.align:
            ends_right = fmt.align == "right"
        else:
            ends_right = _first_strong_rtl(text)
        fonts_before = {f[0] for f in page.get_fonts()}
        with _unrotated(page):
            look = self._scan_look(page, like) if like is not None and self._over_scan(page, like) else None
            base_off = 0.0
            if look is not None:
                font, size, sx, base_off, color, slant = look
                style = SpanStyle(font.name, size, 0, color, 255, 0)
                choice = FontChoice(font, sx, f"{font.name} (closest match to the scanned text)", 2)
            elif like is not None:
                st = like.spans[self.main_span(like)]
                style = SpanStyle(st.font, st.size, st.flags, st.color, st.alpha,
                                  st.render_mode if st.render_mode in (0, 1, 2) else 0)
                choice = None if rtl_chars else self.fonts.choose(like, self.main_span(like), text)
                slant = 0.0
                vis = [c for c in like.chars if not c.n.isspace()]
                if vis:
                    base_off = statistics.median(c.v for c in vis)
            else:
                font = _fallback_font()
                style = SpanStyle(font.name, 11.0, 0, 0, 255, 0)
                choice = FontChoice(font, 1.0, f"{font.name}", 2)
                slant = 0.0
            size = fmt.size if fmt is not None and fmt.size else style.size
            if at is None:
                dx, dy, origin = self._spot(pno, p, like, size, base_off, ends_right, rtl_chars, up)
            else:      # (dx, dy, origin) given: a following line of a text block
                dx, dy, origin = at
            report["_at"], report["_size"], report["_like"] = (dx, dy, origin), size, like
            top = pymupdf.Point(origin.x + 0.8 * size * dy, origin.y - 0.8 * size * dx)
            low = pymupdf.Point(origin.x - 0.2 * size * dy, origin.y + 0.2 * size * dx)
            box = pymupdf.Rect(top, top) | low
            fake = Line(pno, -1, (dx, dy), box, [], [style], origin, "")
            if rtl_chars:
                _, draw = self._plan_rtl(page, fake, [("new", 0, 0, text)], squeeze, report, fmt, [])
            elif fmt is not None:
                _, draw = self._plan_styled(page, fake, [("new", 0, 0, text)], fmt, squeeze, report, [],
                                            base=choice, slant=slant)
            else:
                report["fonts"][choice.label] = choice.quality
                gsize = size * choice.scale
                glyphs, x = [], 0.0
                for c in text:
                    f = FontManager.for_char(c, choice.font)
                    if f is not choice.font:
                        report["fonts"][f"{f.name} (for missing characters)"] = 2
                    glyphs.append(Glyph(c, x, 0.0, f, gsize, style.color, style.alpha, style.render_mode,
                                        choice.sx, None, slant))
                    x += _advance(f, c) * gsize * choice.sx
                hi = self._t_limits(page, fake, size)[1]
                if x > hi + 0.25:
                    if not squeeze:
                        report["warnings"].append(self._OVERLAP_WARNING)
                    else:
                        need = max(hi, 0.0) / x
                        f = max(need, MIN_SQUEEZE)
                        k = need / f
                        if k < MIN_SHRINK:
                            raise self._too_long(fake)
                        for g in glyphs:
                            g.t *= f * k
                            g.sx *= f
                            g.size *= k

                def draw(pg):
                    self._draw_glyphs(pg, fake, glyphs)
            if draw is None:
                return report
            report["replaced"] = 1
            self._place(page, [(0, draw, fake)], fonts_before)
        self.invalidate(pno)
        return report

    def add_text_block(self, pno: int, point, text: str, line_spacing: float = 1.15, squeeze: bool = True,
                       fmt: TextFormat | None = None) -> dict:
        """Several lines of new text, the first written like `add_text`'s,
        the others under it in the same look, `line_spacing` apart (1 =
        single: 1.2 times the font size from baseline to baseline). Empty
        lines leave a gap."""
        rows = [r.strip(chr(13)) for r in text.split(chr(10))]
        while rows and not rows[-1].strip():
            rows.pop()
        while rows and not rows[0].strip():
            rows.pop(0)
        report = {"replaced": 0, "fonts": {}, "warnings": []}
        if not rows:
            return report
        first = self.add_text(pno, point, rows[0], squeeze, fmt=fmt)
        dx, dy, origin = first.pop("_at", (1.0, 0.0, pymupdf.Point(point)))
        size, like = first.pop("_size", 11.0), first.pop("_like", None)
        pitch = 1.2 * size * max(0.5, min(5.0, float(line_spacing)))
        parts = [first]
        for k, row in enumerate(rows[1:], 1):
            if not row.strip():
                continue
            o = pymupdf.Point(origin.x - k * pitch * dy, origin.y + k * pitch * dx)
            probe = pymupdf.Point(o.x + 0.3 * size * dy, o.y - 0.3 * size * dx)
            if self.line_at(pno, probe) is not None or self.line_at(pno, probe + (dx, dy)) is not None                     or self.line_at(pno, probe - (dx, dy)) is not None:
                raise EditError(f"Line {k + 1} of the text would go over text already on page {pno + 1}. "
                                "Add the block where the page is free, or with less line spacing.")
            got = self.add_text(pno, None, row, squeeze, like=like, fmt=fmt, at=(dx, dy, o))
            for key in ("_at", "_size", "_like"):
                got.pop(key, None)
            parts.append(got)
        for r in parts:
            report["replaced"] += r.get("replaced", 0)
            report["fonts"].update(r.get("fonts", {}))
            report["warnings"].extend(w for w in r.get("warnings", []) if w not in report["warnings"])
        return report

    def _apply(self, pno: int, edits: list, squeeze: bool, report: dict, fmt: TextFormat | None = None):
        page = self.doc[pno]
        old_lines = self.lines(pno)
        fonts_before = {f[0] for f in page.get_fonts()}
        with _unrotated(page):
            plans = []
            scan: dict = {}
            cull: list = []   # underlines / strike-through lines that go
            for line, pieces in edits:
                plan = None
                if self._over_scan(page, line):
                    plan = self._plan_ocr(page, line, pieces, squeeze, report, scan)
                    if plan is not None and fmt is not None and self._SCAN_FORMAT not in report["warnings"]:
                        report["warnings"].append(self._SCAN_FORMAT)
                if plan is None:
                    if line.rtl or any(is_rtl_char(c) for p in pieces if p[0] == "new" for c in p[3]):
                        plan = self._plan_rtl(page, line, pieces, squeeze, report, fmt, cull)
                    elif fmt is not None:
                        plan = self._plan_styled(page, line, pieces, fmt, squeeze, report, cull)
                    else:
                        plan = self._plan_ltr(page, line, pieces, squeeze, report)
                    idx, draw = plan
                    # a drop shadow saved as a picture of the old words
                    # (PowerPoint does that) makes way for one of the new text
                    found = self._shadows(page, line, idx) if draw and idx else []
                    if found:
                        plan = idx, self._with_shadow(line, idx, draw, found)
                plans.append((line, *plan))
            removed = {(line.index, k) for line, idx, _ in plans for k in idx}
            batch = [self._redact_rects(line, idx) for line, idx, _ in plans]
            # text drawn twice in one place (some exporters do that) reads as
            # one line, so the copy goes (all of it when it looks the same,
            # else the glyphs the edit replaces) or the old text shows through
            edited = {line.index for line, _, _ in plans}
            for gi, (line, idx, _) in enumerate(plans):
                look = [(s.color, s.alpha, s.render_mode) for s in line.spans]
                for twin in self._twins(old_lines, line):
                    if twin.index in edited:
                        continue
                    same = [(s.color, s.alpha, s.render_mode) for s in twin.spans] == look
                    ks = range(len(twin.chars)) if same else idx
                    removed |= {(twin.index, k) for k in ks}
                    batch[gi] = batch[gi] + self._redact_rects(twin, ks)
            draws = [draw for _, _, draw in plans if draw]
            if not removed and not draws and not cull:
                return
            expected = [(line, k) for line in old_lines for k, ch in enumerate(line.chars)
                        if (line.index, k) not in removed and not ch.synthetic]
            # MuPDF's glyph removal sometimes shifts the text that follows a
            # removed glyph in the same string. Check every remaining glyph
            # against its original position and redraw the ones that moved.
            restore: dict = {}
            first = True
            for _ in range(5):
                if any(batch) or (first and cull):
                    self._remove(page, batch, marks=first, paths=cull if first else None)
                first = False
                moved, strays = self._verify(page, expected)
                for line, k in moved:
                    restore.setdefault(line.index, (line, []))[1].append(k)
                if moved:
                    gone = {(line.index, k) for line, k in moved}
                    expected = [(l, k) for l, k in expected if (l.index, k) not in gone]
                batch = [strays]
                if not strays:
                    break
            else:
                report["warnings"].append("Some text could not be repositioned exactly.")

            def group_of(line):
                for gi, (pl, _, _) in enumerate(plans):
                    if pl.index == line.index:
                        return gi
                cy = (line.bbox.y0 + line.bbox.y1) / 2
                return min(range(len(plans)),
                           key=lambda gi: abs((plans[gi][0].bbox.y0 + plans[gi][0].bbox.y1) / 2 - cy))

            jobs = [(gi, draw, line) for gi, (line, _, draw) in enumerate(plans) if draw]
            for line, ks in restore.values():
                glyphs = self._original_glyphs(line, ks)
                jobs.append((group_of(line), lambda pg, line=line, glyphs=glyphs:
                             self._draw_glyphs(pg, line, glyphs), line))
            self._place(page, jobs, fonts_before)
        self.invalidate(pno)

    _SCAN_FORMAT = "Formatting is not applied to scanned text (the words are part of the picture)."

    @staticmethod
    def _redact(page, rects):
        for r in rects:
            page.add_redact_annot(r, fill=False, cross_out=False)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                              text=pymupdf.PDF_REDACT_TEXT_REMOVE)

    def _remove(self, page, groups: list, marks: bool = False, paths=None):
        """Remove the glyphs whose centres lie in the rectangles of `groups`
        (one list of rectangles per edited line). With `marks`, a marker is
        left in the content stream after the first text object that lost
        glyphs of each group: `_place` puts the new text there."""
        pdoc = mupdf.pdf_document_from_fz_document(self.doc.this)
        streams: dict = {}

        def mark_stream(gi):
            if gi not in streams:
                buf = mupdf.fz_new_buffer_from_copied_data(f"/{_MARK}{gi} MP\n".encode())
                streams[gi] = mupdf.pdf_add_stream(pdoc, buf, mupdf.PdfObj(), 0)
            return streams[gi]

        try:
            sopts = _GlyphFilter(page, groups, marks, mark_stream, paths)
            factory = _FilterFactory(sopts)
            opts = mupdf.PdfFilterOptions()
            # every field is set: the constructor leaves some uninitialised
            opts.recurse = 1
            opts.instance_forms = 1
            opts.ascii = 0
            opts.no_update = 0
            opts.newlines = 1
            opts.add_factory(factory.internal())
            mupdf.pdf_filter_page_contents(pdoc, mupdf.pdf_page_from_fz_page(page.this), opts)
        except Exception:
            if any(True for _ in page.annots(types=[pymupdf.PDF_ANNOT_REDACT])):
                raise EditError(f"Page {page.number + 1} contains pending redaction marks; "
                                "apply or remove them in another editor first.")
            self._redact(page, [r for rects in groups for r in rects])
            if paths:
                for r in paths:
                    page.add_redact_annot(r, fill=False, cross_out=False)
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                                      graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                                      text=pymupdf.PDF_REDACT_TEXT_NONE)
        finally:
            for s in streams.values():
                with contextlib.suppress(Exception):
                    mupdf.pdf_delete_object(pdoc, mupdf.pdf_to_num(s))

    def _place(self, page, jobs: list, fonts_before: set):
        """Run the drawing jobs [(group, draw, line)] and move what each one
        drew to its group's marker, so new text takes the place of the old
        one in the page's reading order (copy, search, screen readers).

        Drawing code writes for the default coordinate system, so a moved
        drawing is wrapped in the inverse of the transformation in force at
        the marker, plus a reset of the graphics state. If the page then
        looks any different (a clip or a shape later in the page hiding part
        of the new text), the drawings stay at the end of the page instead."""
        doc = self.doc
        bodies: dict = {}
        areas: list = []
        for gi, draw, line in jobs:
            before = set(page.get_contents())
            draw(page)
            for x in page.get_contents():
                if x not in before:
                    s = doc.xref_stream(x) or b""
                    if s.strip() not in (b"q", b"Q", b""):
                        bodies.setdefault(gi, []).append((x, s))
            area = self._strip(page, line)
            extra = getattr(draw, "area", None)
            if extra is not None and extra.width > 0 and extra.height > 0:
                area = (area | extra) & page.rect
            areas.append(area)
        # before anything renders the page: MuPDF caches a font once loaded
        for x in {f[0] for f in page.get_fonts()} - fonts_before:
            fix_to_unicode(doc, x)
        drawn ={x for v in bodies.values() for x, _ in v}
        base = b"\n".join(doc.xref_stream(x) or b"" for x in page.get_contents() if x not in drawn)

        def tidy(s):
            # every filter pass leaves an empty "q Q" after each text object
            return re.sub(rb"ET\n(?:q\nQ\n)+", b"ET\n", s)

        clean = tidy(_MARK_RX.sub(b"", base)) + b"".join(
            b"\n" + s for v in bodies.values() for _, s in v)
        xref = doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, base)
        marks: dict = {}
        if bodies:
            pdoc = mupdf.pdf_document_from_fz_document(doc.this)
            tracker = _CtmTracker()
            with contextlib.suppress(Exception):
                res = mupdf.pdf_page_resources(mupdf.pdf_page_from_fz_page(page.this))
                tracker.pdf_process_contents(pdoc, res, mupdf.pdf_new_indirect(pdoc, xref, 0),
                                             mupdf.FzCookie())
                mupdf.pdf_close_processor(tracker)
                marks = tracker.marks
        done: set = set()

        def splice(m):
            gi = int(m.group(1))
            ctm = marks.get(gi)
            if gi in done or gi not in bodies or ctm is None or abs(ctm.a * ctm.d - ctm.b * ctm.c) < 1e-9:
                return b""
            done.add(gi)
            inv = ~ctm
            return (b"q\n" + " ".join(f"{v:.10g}" for v in inv).encode() + b" cm\n/PTEreset gs\n"
                    + _STATE_RESET + b"\n".join(s for _, s in bodies[gi]) + b"\nQ\n")

        spliced = tidy(_MARK_RX.sub(splice, base)) + b"".join(
            b"\n" + s for gi, v in bodies.items() if gi not in done for _, s in v)
        if not done:
            doc.update_stream(xref, clean)
            page.set_contents(xref)
            return
        self._reset_gs(page)
        clips = self._merge_areas(page, areas)
        looks = [self._render(page, r) for r in clips]
        doc.update_stream(xref, spliced)
        page.set_contents(xref)
        if not all(_alike(a, self._render(page, r)) for a, r in zip(looks, clips)):
            doc.update_stream(xref, clean)

    @staticmethod
    def _strip(page, line: Line):
        """The band of the page an edited line can draw into."""
        if not line.horizontal:
            return page.rect
        h = line.bbox.y1 - line.bbox.y0
        return pymupdf.Rect(page.rect.x0, line.bbox.y0 - 0.5 * h,
                            page.rect.x1, line.bbox.y1 + 0.5 * h) & page.rect

    @staticmethod
    def _merge_areas(page, areas: list) -> list:
        out: list = []
        for r in sorted(areas, key=lambda r: r.y0):
            if out and r.y0 <= out[-1].y1:
                out[-1] = out[-1] | r
            else:
                out.append(pymupdf.Rect(r))
        if sum(r.width * r.height for r in out) > 0.6 * page.rect.width * page.rect.height:
            return [page.rect]
        return out

    @staticmethod
    def _render(page, clip) -> tuple:
        zoom = 1.5 if clip == page.rect else 2.5
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, annots=False)
        return pix.width, pix.height, pix.samples

    def _reset_gs(self, page):
        """Make sure the page has the /PTEreset graphics state (full opacity,
        normal blending, no soft mask) used by text moved into place."""
        pdoc = mupdf.pdf_document_from_fz_document(self.doc.this)
        pobj = mupdf.pdf_page_from_fz_page(page.this).obj()
        res = mupdf.pdf_dict_get_inheritable(pobj, mupdf.pdf_new_name("Resources"))
        if not res.m_internal or not mupdf.pdf_is_dict(res):
            res = mupdf.pdf_dict_put_dict(pobj, mupdf.pdf_new_name("Resources"), 2)
        extg = mupdf.pdf_dict_get(res, mupdf.pdf_new_name("ExtGState"))
        if not extg.m_internal or not mupdf.pdf_is_dict(extg):
            extg = mupdf.pdf_dict_put_dict(res, mupdf.pdf_new_name("ExtGState"), 2)
        if mupdf.pdf_dict_gets(extg, "PTEreset").m_internal:
            return
        x = self.doc.get_new_xref()
        self.doc.update_object(x, "<</Type/ExtGState/CA 1/ca 1/BM/Normal/SMask/None"
                                  "/AIS false/TK true/OP false/op false/OPM 0>>")
        mupdf.pdf_dict_puts(extg, "PTEreset", mupdf.pdf_new_indirect(pdoc, x, 0))

    def _verify(self, page, expected: list) -> tuple:
        """Match the glyphs now on the page with where they should be.

        Returns (expected glyphs that are missing from their place,
        redaction rects for glyphs that ended up somewhere unexpected)."""
        grid: dict = {}
        current = self._extract_lines(page.number)
        for li, line in enumerate(current):
            for k, ch in enumerate(line.chars):
                if ch.synthetic:
                    continue
                key = (ch.n, round(ch.origin[0] * 4), round(ch.origin[1] * 4))
                grid.setdefault(key, []).append((li, k))
        used = set()
        moved = []
        for line, k in expected:
            ch = line.chars[k]
            gx, gy = round(ch.origin[0] * 4), round(ch.origin[1] * 4)
            hit = None
            for ox in (0, -1, 1):
                for oy in (0, -1, 1):
                    for cand in grid.get((ch.n, gx + ox, gy + oy), ()):
                        if cand not in used:
                            hit = cand
                            break
                    if hit:
                        break
                if hit:
                    break
            if hit:
                used.add(hit)
            else:
                moved.append((line, k))
        strays = []
        if moved:
            by_line: dict = {}
            for cands in grid.values():
                for li, k in cands:
                    if (li, k) not in used:
                        by_line.setdefault(li, []).append(k)
            for li, ks in by_line.items():
                strays += self._redact_rects(current[li], ks)
        return moved, strays

    def _original_glyphs(self, line: Line, ks: list) -> list:
        """Glyphs that redraw characters of `line` exactly where they were."""
        text_by_span: dict = {}
        for ch in line.chars:
            text_by_span.setdefault(ch.span, []).append(ch.n)
        glyphs = []
        for k in ks:
            ch = line.chars[k]
            st = line.spans[ch.span]
            fc = self.fonts.choose(line, ch.span, "".join(text_by_span[ch.span]))
            glyphs.append(Glyph(ch.n, ch.t, ch.v, FontManager.for_char(ch.n, fc.font),
                                st.size * fc.scale, st.color, st.alpha, st.render_mode, fc.sx))
        return glyphs

    # ---- drop shadows ---------------------------------------------------
    _SHADOW_SCALE = 4   # pixels per point of a drawn shadow

    def _ink(self, line: Line, ks: list, clip, scale: float):
        """Coverage (alpha) of the line's original glyphs `ks`, drawn alone."""
        tmp = pymupdf.open()
        tp = tmp.new_page(width=self.doc[line.pno].rect.width, height=self.doc[line.pno].rect.height)
        self._draw_glyphs(tp, line, self._original_glyphs(line, ks))
        return tp.get_pixmap(clip=clip, matrix=pymupdf.Matrix(scale, scale), alpha=True)

    @staticmethod
    def _ink_box(alpha: bytes, w: int, h: int, level: int):
        """Pixel box (x0, y0, x1, y1) of the alpha values >= level, or None."""
        rows = [j for j in range(h) if max(alpha[j * w:(j + 1) * w]) >= level]
        if not rows:
            return None
        cols = [i for i in range(w) if max(alpha[i::w]) >= level]
        return cols[0], rows[0], cols[-1] + 1, rows[-1] + 1

    def _image_uses(self, xref: int) -> int:
        n = 0
        for p in self.doc:
            if any(img[0] == xref for img in p.get_images(full=True)):
                n += max(len(p.get_image_rects(xref)), 1)
        return n

    def _shadows(self, page, line: Line, idx) -> list:
        """Drop shadows of replaced text saved as pictures: a one-colour image
        drawn only here, with a soft mask in the shape of the text a little
        offset. Returns [(image xref, rect, (r, g, b), opacity, (dx, dy))]."""
        gone = {k for k in idx if not line.chars[k].n.isspace()}
        if not gone or not line.horizontal:
            return []
        doc = self.doc
        size = max(s.size for s in line.spans)
        near = pymupdf.Rect(line.bbox) + (-size, -size, size, size)
        found = []
        for info in page.get_image_info(xrefs=True):
            xref, r, m = info.get("xref", 0), pymupdf.Rect(info["bbox"]), pymupdf.Matrix(info["transform"])
            if (not xref or r.is_empty or r.height > 2.5 * size or not near.contains(r)
                    or m.b or m.c or m.a <= 0 or m.d <= 0):
                continue
            ks = [k for k, ch in enumerate(line.chars) if not ch.n.isspace()
                  and r.x0 - 0.3 * size <= (ch.bbox[0] + ch.bbox[2]) / 2 <= r.x1 + 0.3 * size]
            if not gone.intersection(ks):
                continue
            kind, val = doc.xref_get_key(xref, "SMask")
            if kind != "xref":
                continue
            try:
                pix = pymupdf.Pixmap(doc, xref)
                if pix.colorspace is None:
                    continue
                if pix.colorspace.n != 3:
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                share, rgb = pix.color_topusage()
                mask = pymupdf.Pixmap(doc, int(val.split()[0]))
            except Exception:
                continue
            colors = {line.spans[line.chars[k].span].color for k in ks}
            if share < 0.97 or mask.n != 1 or int.from_bytes(rgb[:3], "big") in colors:
                continue
            w, h = mask.width, mask.height
            sbox = self._ink_box(mask.samples, w, h, 128)
            if sbox is None:
                continue
            sx0, sy0 = r.x0 + sbox[0] * r.width / w, r.y0 + sbox[1] * r.height / h
            sx1, sy1 = r.x0 + sbox[2] * r.width / w, r.y0 + sbox[3] * r.height / h
            s = self._SHADOW_SCALE
            clip = r + (-size, -size, size, size)
            ink = self._ink(line, ks, clip, s)
            tbox = self._ink_box(ink.samples[ink.n - 1::ink.n], ink.width, ink.height, 128)
            if tbox is None:
                continue
            tx0, ty0, tx1, ty1 = (clip.x0 + tbox[0] / s, clip.y0 + tbox[1] / s,
                                  clip.x0 + tbox[2] / s, clip.y0 + tbox[3] / s)
            # the mask has about one pixel per point: its edges are that rough
            slack = max(r.width / w, r.height / h) + 1
            dx, dy = ((sx0 - tx0) + (sx1 - tx1)) / 2, ((sy0 - ty0) + (sy1 - ty1)) / 2
            if (abs((sx1 - sx0) - (tx1 - tx0)) > 0.06 * (tx1 - tx0) + 2 * slack
                    or abs((sy1 - sy0) - (ty1 - ty0)) > 0.12 * (ty1 - ty0) + 2 * slack
                    or max(abs(dx), abs(dy)) > 0.35 * size or max(abs(dx), abs(dy)) < 0.4
                    or self._image_uses(xref) != 1):
                continue
            found.append((xref, r, tuple(rgb[:3]), max(mask.samples) / 255, (dx, dy)))
        return found

    def _with_shadow(self, line: Line, idx, draw, found: list):
        """`draw`, plus a shadow of what it draws (and of the kept glyphs the
        old shadow pictures fell behind) in place of those pictures."""
        doc = self.doc
        _, _, rgb, opacity, _ = found[0]
        dx = statistics.median(f[4][0] for f in found)
        dy = statistics.median(f[4][1] for f in found)
        size = max(s.size for s in line.spans)
        removed = set(idx)
        kept = [k for k, ch in enumerate(line.chars) if k not in removed and not ch.n.isspace()
                and any(r.x0 - 0.3 * size <= (ch.bbox[0] + ch.bbox[2]) / 2 <= r.x1 + 0.3 * size
                        for _, r, _, _, _ in found)]

        def contents(pg, xrefs):
            doc.xref_set_key(pg.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in xrefs) + "]")

        def run(pg):
            for xref, *_ in found:
                blank = doc.get_new_xref()
                doc.update_object(blank, "<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
                                         "/ColorSpace /DeviceGray /BitsPerComponent 8 >>")
                doc.update_stream(blank, b"\x00")
                doc.xref_set_key(xref, "SMask", f"{blank} 0 R")
            before = pg.get_contents()
            draw(pg)
            after = pg.get_contents()
            new = [x for x in after if x not in before
                   and (doc.xref_stream(x) or b"").strip() not in (b"q", b"Q", b"")]
            if not new:
                return
            s = self._SHADOW_SCALE
            b = pymupdf.Rect(line.bbox)
            clip = pymupdf.Rect(0, b.y0 - size, pg.rect.width, b.y1 + size)
            contents(pg, new)
            try:
                cov = pg.get_pixmap(clip=clip, matrix=pymupdf.Matrix(s, s), alpha=True)
            finally:
                contents(pg, after)
            alpha = bytearray(cov.samples[cov.n - 1::cov.n])
            if kept:
                more = self._ink(line, kept, clip, s)
                if (more.width, more.height) == (cov.width, cov.height):
                    alpha = bytearray(map(max, alpha, more.samples[more.n - 1::more.n]))
            w, h = cov.width, cov.height
            box = self._ink_box(alpha, w, h, 1)
            if box is None:
                return
            x0, y0, x1, y1 = box
            cw, ch = x1 - x0, y1 - y0
            cut = b"".join(bytes(alpha[j * w + x0:j * w + x1]) for j in range(y0, y1))
            where = pymupdf.Rect(clip.x0 + x0 / s + dx, clip.y0 + y0 / s + dy,
                                 clip.x0 + x1 / s + dx, clip.y0 + y1 / s + dy)
            _insert_rgba(pg, where, cw, ch, bytes(rgb) * (cw * ch),
                         cut.translate(bytes(round(v * opacity) for v in range(256))))
            # behind the new text
            last = pg.get_contents()
            pic = [x for x in last if x not in after]
            rest = [x for x in last if x not in pic]
            at = rest.index(new[0])
            contents(pg, rest[:at] + pic + rest[at:])

        return run

    # ---- layout helpers -------------------------------------------------
    @staticmethod
    def _twins(lines: list, line: Line) -> list:
        """Other lines with the same characters at the same places."""
        def same(a, b):
            return (a.n == b.n and abs(a.origin[0] - b.origin[0]) < 0.3
                    and abs(a.origin[1] - b.origin[1]) < 0.3)
        return [o for o in lines
                if o.index != line.index and o.text == line.text and len(o.chars) == len(line.chars)
                and all(same(a, b) for a, b in zip(o.chars, line.chars))]

    @staticmethod
    def _redact_rects(line: Line, indexes) -> list:
        """Tiny rectangles hitting only the given characters' centres."""
        dx, dy = line.dir
        rects, extra = [], []
        for k in sorted(set(indexes)):
            ch = line.chars[k]
            if ch.synthetic:
                continue
            size = line.spans[ch.span].size
            b = pymupdf.Rect(ch.bbox)
            cx, cy = (b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2
            along, perp = max(0.3 * ch.adv, 0.05), 0.12 * size
            hx = abs(dx) * along + abs(dy) * perp
            hy = abs(dy) * along + abs(dx) * perp
            r = pymupdf.Rect(cx - hx, cy - hy, cx + hx, cy + hy)
            prev = rects[-1] if rects else None
            if (prev is not None and line.horizontal and prev[0] == k - 1
                    and abs((prev[1].y0 + prev[1].y1) / 2 - cy) < 0.1 * size):
                rects[-1] = (k, prev[1] | r)
            else:
                rects.append((k, r))
            for x, y in ch.pts:
                extra.append(pymupdf.Rect(x - 0.05, y - 0.12 * size, x + 0.05, y + 0.12 * size))
        return [r for _, r in rects] + extra

    def _rules(self, pno: int) -> list:
        """Vertical rules on the page (table borders, frames, column
        separators) as (x, y0, y1). Fills that are not thin bars are
        backgrounds, which text may run across."""
        if pno not in self._rules_cache:
            found = []
            try:
                paths = self.doc[pno].get_drawings()
            except Exception:
                paths = []
            for path in paths:
                stroked = "s" in (path.get("type") or "")
                for item in path.get("items", ()):
                    if item[0] == "l":
                        p, q = item[1], item[2]
                        if stroked and abs(p.x - q.x) < 1:
                            found.append(((p.x + q.x) / 2, min(p.y, q.y), max(p.y, q.y)))
                    elif item[0] in ("re", "qu"):
                        r = item[1].rect if item[0] == "qu" else item[1]
                        if stroked:
                            found += [(r.x0, r.y0, r.y1), (r.x1, r.y0, r.y1)]
                        elif r.width <= 2 and r.height > 2 * r.width:
                            found.append(((r.x0 + r.x1) / 2, r.y0, r.y1))
            self._rules_cache[pno] = found
        return self._rules_cache[pno]

    def _limits(self, line: Line) -> tuple:
        """How far the line may extend to the left and right (page x
        coordinates) before it runs into other text, a table border or the
        page margin. The original gap is kept, up to one em."""
        page = self.doc[line.pno]
        width = page.rect.width
        size = max((s.size for s in line.spans), default=10)
        others = [l for l in self.lines(line.pno) if l is not line and l.text.strip()]
        left_margin = min([l.bbox.x0 for l in others] + [line.bbox.x0])
        right_margin = width - max([l.bbox.x1 for l in others] + [line.bbox.x1])
        margin = max(min(left_margin, right_margin), 18)  # pages are mostly symmetric
        right = max(width - margin, line.bbox.x1)
        left = min(margin, line.bbox.x0)
        y0, y1 = line.bbox.y0, line.bbox.y1
        mid = (y0 + y1) / 2

        if not line.chars:
            # added text: no gap of its own to keep; written in the margin,
            # it may run to the edge of the paper
            def keep(gap):
                return 0.3 * size
            if line.bbox.x0 > width - margin - size:
                right = width - 0.25 * size
            if line.bbox.x0 < margin + size:
                left = 0.25 * size
        else:
            def keep(gap):
                return max(0.25 * size, min(gap, size))
        for l in others:
            # on the same row: the boxes overlap by a good part of the smaller one
            if min(y1, l.bbox.y1) - max(y0, l.bbox.y0) > 0.4 * min(y1 - y0, l.bbox.height):
                if l.bbox.x0 >= line.bbox.x1 - 1:
                    right = min(right, l.bbox.x0 - keep(l.bbox.x0 - line.bbox.x1))
                elif l.bbox.x1 <= line.bbox.x0 + 1:
                    left = max(left, l.bbox.x1 + keep(line.bbox.x0 - l.bbox.x1))
        for x, r0, r1 in self._rules(line.pno):
            if r0 < mid < r1 and r1 - r0 > 0.5 * (y1 - y0):
                if x >= line.bbox.x1 - 0.5:
                    right = min(right, x - 0.25 * size)
                elif x <= line.bbox.x0 + 0.5:
                    left = max(left, x + 0.25 * size)
        return left, right

    def _right_limit(self, line: Line) -> float:
        """How far (along the baseline) the line may extend before hitting
        other text, a table border or the page margin."""
        if not line.horizontal:
            return float("inf")
        return self._limits(line)[1] - line.origin.x

    def _whole_words_in_substitute(self, line: Line, pieces: list) -> list:
        """A word whose new letters must come from another font than the
        original is redrawn wholly in that font: kept letters in the original
        font next to new ones in a look-alike read as two fonts in one word."""
        chars, n = line.chars, len(line.chars)
        if not n:
            return pieces
        word, w = [0] * n, 0
        for k in range(n):
            if chars[k].n.isspace():
                w += 1
            word[k] = w
        words = set()
        for p in pieces:
            if p[0] == "keep" or not p[3].strip():
                continue
            _, i, j, text = p
            span_idx = chars[i].span if (j > i and i < n) else chars[max(i - 1, 0)].span
            if self.fonts.choose(line, span_idx, text).quality == 0:
                continue
            if i > 0 and not text[0].isspace() and not chars[i - 1].n.isspace():
                words.add(word[i - 1])
            if j < n and not text[-1].isspace() and not chars[j].n.isspace():
                words.add(word[j])
        absorb = {k for k in range(n) if word[k] in words and not chars[k].n.isspace()}
        if not absorb:
            return pieces
        out = []
        for p in pieces:
            if p[0] != "keep":
                out.append(p)
                continue
            a = p[1]
            while a < p[2]:
                b = a
                while b < p[2] and (b in absorb) == (a in absorb):
                    b += 1
                out.append(("new", a, b, "".join(c.n for c in chars[a:b])) if a in absorb else ("keep", a, b))
                a = b
        merged = []
        for p in out:
            if merged and p[0] != "keep" and merged[-1][0] != "keep" and merged[-1][2] == p[1]:
                q = merged.pop()
                p = ("new", q[1], p[2], q[3] + p[3])
            merged.append(p)
        return merged

    def _plan_ltr(self, page, line: Line, pieces: list, squeeze: bool, report: dict):
        pieces = self._whole_words_in_substitute(line, pieces)
        chars, n = line.chars, len(line.chars)
        size0 = max((s.size for s in line.spans), default=10)
        gap_min = 0.25 * size0
        tol = max(EPS, 0.02 * size0)  # smaller moves are invisible
        # segments: runs separated by big gaps (tab stops, columns)
        seg = [0] * n
        for k in range(1, n):
            prev, cur = chars[k - 1], chars[k]
            gap = cur.t - (prev.t + prev.adv)
            big_space = prev.n.isspace() and prev.adv > 1.2 * size0
            seg[k] = seg[k - 1] + (1 if gap > 0.8 * size0 or big_space else 0)
        seg_first = {}
        for k in range(n):
            seg_first.setdefault(seg[k], k)
        nseg = (seg[-1] + 1) if n else 1
        # space to keep before each segment: its original gap, up to one em,
        # so columns stay visibly (and, for text extraction, logically) apart
        seg_gap = {}
        for s, k in seg_first.items():
            if k:
                ink = max((c.t + c.adv for c in chars[:k] if not c.n.isspace()),
                          default=chars[k - 1].t + chars[k - 1].adv)
                seg_gap[s] = max(gap_min, min(chars[k].t - ink, size0))

        def style_index(i, j):
            if j > i and i < n:
                return chars[i].span
            if i > 0:
                return chars[i - 1].span
            return chars[0].span if n else 0

        # group pieces by segment
        seg_ops = [[] for _ in range(nseg)]
        for p in pieces:
            if p[0] == "keep":
                for k in range(p[1], p[2]):
                    seg_ops[seg[k]].append(("keep", k))
            else:
                _, i, j, text = p
                s = seg[i] if (j > i and i < n) else (seg[i - 1] if i > 0 else 0)
                seg_ops[s].append(("new", i, j, text))

        redact, glyphs = set(), []
        choices: dict = {}

        def choice_for(span_idx, text, kept):
            key = (span_idx, text, kept)
            if key not in choices:
                choices[key] = self.fonts.choose(line, span_idx, text)
            return choices[key]

        # words with a change are redrawn whole, unmoved letters too: a letter
        # left in the old text object reads as a separate word ("Sampl" + "e")
        word, w = [0] * n, 0
        for k in range(n):
            if chars[k].n.isspace():
                w += 1
            word[k] = w
        touched = set()
        for p in pieces:
            if p[0] != "keep":
                for k in range(max(0, p[1] - 1), min(n, p[2] + 1)):
                    if not chars[k].n.isspace():
                        touched.add(word[k])

        # font per span for kept-but-moved chars: decided once per span
        kept_text: dict = {}
        for p in pieces:
            if p[0] == "keep":
                for k in range(p[1], p[2]):
                    kept_text.setdefault(chars[k].span, []).append(chars[k].n)

        cursor = None
        right_limit = self._right_limit(line)
        changed_any = False
        for s in range(nseg):
            ops = seg_ops[s]
            if not ops:
                continue
            first_k = seg_first.get(s)
            start_t = chars[first_k].t if first_k is not None else (cursor or 0)
            anchor = start_t if cursor is None or s == 0 else max(start_t, cursor + seg_gap.get(s, gap_min))
            shift = anchor - start_t
            pen = anchor
            seg_glyphs, seg_changed = [], False
            for op in ops:
                if op[0] == "keep":
                    k = op[1]
                    ch = chars[k]
                    pos = ch.t + shift
                    if abs(shift) > tol or (word[k] in touched and not ch.n.isspace()):
                        st = line.spans[ch.span]
                        fc = choice_for(ch.span, "".join(kept_text[ch.span]), True)
                        redact.add(k)
                        seg_glyphs.append(Glyph(ch.n, pos, ch.v, FontManager.for_char(ch.n, fc.font),
                                                st.size * fc.scale, st.color, st.alpha, st.render_mode, fc.sx))
                    pen = pos + ch.adv
                else:
                    _, i, j, text = op
                    seg_changed = changed_any = True
                    redact.update(range(i, j))
                    span_idx = style_index(i, j)
                    st = line.spans[span_idx] if line.spans else SpanStyle("Helvetica", 11, 0, 0, 255, 0)
                    if i < n and seg[i] == s:
                        start = chars[i].t + shift
                        v = chars[i].v if j > i else (chars[i - 1].v if i > 0 else chars[i].v)
                    else:
                        start = pen
                        v = chars[i - 1].v if i > 0 else 0.0
                    fc = choice_for(span_idx, text, False)
                    report["fonts"][fc.label] = fc.quality
                    x = start
                    for c in text:
                        font = FontManager.for_char(c, fc.font)
                        if font is not fc.font:
                            report["fonts"][f"{font.name} (for missing characters)"] = 2
                        seg_glyphs.append(Glyph(c, x, v, font, st.size * fc.scale, st.color, st.alpha,
                                                st.render_mode, fc.sx))
                        x += _advance(font, c) * st.size * fc.scale * fc.sx
                    old_end = (chars[j].t if j < n and seg[j] == s
                               else (chars[j - 1].t + chars[j - 1].adv) if j > i else start - shift)
                    shift = x - old_end
                    pen = x
            # squeeze the redrawn part if it now runs into the next column / margin
            next_first = seg_first.get(s + 1)
            limit = (chars[next_first].t - seg_gap[s + 1]) if next_first is not None else right_limit
            if seg_glyphs and pen > limit + 0.25:
                t0 = min(g.t for g in seg_glyphs)
                if not squeeze:
                    report["warnings"].append(
                        "Some text is longer than its space and may overlap other text "
                        "(“Fit longer text into its space” is off).")
                elif pen - t0 > 1e-6:
                    # condense up to MIN_SQUEEZE, then make the letters smaller too
                    need = (limit - t0) / (pen - t0)
                    f = max(need, MIN_SQUEEZE)
                    k = need / f
                    if k < MIN_SHRINK:
                        raise self._too_long(line)
                    for g in seg_glyphs:
                        g.t = t0 + (g.t - t0) * f * k
                        g.sx *= f
                        g.size *= k
                        g.v *= k  # superscripts stay attached
                    pen = t0 + (pen - t0) * f * k
                    # chars of this segment that were not redrawn stay where they are
            glyphs.extend(seg_glyphs)
            cursor = pen

        def draw(pg):
            self._draw_glyphs(pg, line, glyphs)
        return redact, (draw if glyphs else None)

    @staticmethod
    def _draw_glyphs(page, line: Line, glyphs: list):
        dx, dy = line.dir
        o = line.origin
        # glyphs alike in colour, width and render mode are written together,
        # but only those next to each other: the text is written in the order
        # it reads, which is the order a PDF reader takes it out in
        groups: list = []
        for g in glyphs:
            if g.c.isspace() and g.c != " ":
                continue
            key = (g.color, g.alpha, round(g.sx, 4), g.render_mode, g.outline, round(g.slant, 4))
            if groups and groups[-1][0] == key:
                groups[-1][1].append(g)
            else:
                groups.append((key, [g]))
        for (color, alpha, sx, rm, outline, sl), items in groups:
            tw = pymupdf.TextWriter(page.rect)
            # Glyphs that follow each other at their natural spacing are
            # written as one string: far fewer (slow) TextWriter calls. Every
            # glyph of a run stays within 0.01 pt of its planned position
            # (PDF widths are rounded to 1/1000 em, so exact would split runs).
            run, start, end = "", None, 0.0
            for g in items:
                x = g.t / sx
                if run and (g.font is start.font and g.size == start.size and g.v == start.v
                            and abs(x - end) < 0.01):
                    run += g.c
                else:
                    if run:
                        # (a leaning glyph is placed so its baseline stays where planned)
                        tw.append((o.x + (start.t + sl * start.v) / sx, o.y + start.v), run, font=start.font,
                                  fontsize=start.size)
                    run, start, end = g.c, g, x
                end += _advance(g.font, g.c) * g.size
            if run:
                tw.append((o.x + (start.t + sl * start.v) / sx, o.y + start.v), run, font=start.font,
                          fontsize=start.size)
            # morph matrices act in PDF space (y axis pointing up)
            mat = (pymupdf.Matrix(sx, 0, 0, 1, 0, 0) * pymupdf.Matrix(1, 0, sl, 1, 0, 0)
                   * pymupdf.Matrix(dx, -dy, dy, dx, 0, 0))
            identity = abs(sx - 1) < 1e-6 and not sl and line.horizontal
            for ocolor, owidth in outline or ():
                # outlines first, outermost first: the letters stroked twice
                # as wide as each, the inner half then covered by what follows
                doc = page.parent
                before = {x: doc.xref_stream(x) or b"" for x in page.get_contents()}
                tw.write_text(page, color=pymupdf.sRGB_to_pdf(ocolor),
                              opacity=(alpha / 255) if alpha < 255 else 1,
                              morph=None if identity else (o, mat), render_mode=2)
                # the line width as a graphics state: MuPDF's content filter
                # (run again by later edits) drops a plain "w" before text
                name = "PTEow" + f"{2 * owidth:.2f}".replace(".", "_")
                if _add_extgstate(page, name, f"<</LW {2 * owidth:.3f}/LJ 1>>"):
                    for x in page.get_contents():
                        body, old = doc.xref_stream(x) or b"", before.get(x, b"")
                        if body != old and body.startswith(old):
                            doc.update_stream(x, old + re.sub(rb"\n[0-9.]+ w\n", f"\n/{name} gs\n".encode(),
                                                              body[len(old):]))
            if rm == 0 and outline and len(outline) == 1 and outline[0][0] == color:
                continue   # an outline in the letters' own colour (bold made heavier): written once
            tw.write_text(page, color=pymupdf.sRGB_to_pdf(color),
                          opacity=(alpha / 255) if alpha < 255 else 1,
                          morph=None if identity else (o, mat),
                          render_mode=rm)

    def _plan_rtl(self, page, line: Line, pieces: list, squeeze: bool, report: dict,
                  fmt: TextFormat | None = None, cull: list | None = None):
        """Right-to-left (Arabic, Hebrew) lines are re-typeset as a whole so
        letters are shaped and joined correctly."""
        if fmt is not None and (fmt.spacing or (fmt.opacity is not None and fmt.opacity < 0.995)):
            w = "Letter spacing and opacity apply to left-to-right text only."
            if w not in report["warnings"]:
                report["warnings"].append(w)
        old = line.text
        new = _plain_arabic("".join(old[p[1]:p[2]] if p[0] == "keep" else p[3] for p in pieces))
        if not line.horizontal:
            raise EditError("Rotated right-to-left text cannot be edited.")
        counts: dict = {}
        for ch in line.chars:
            if not ch.n.isspace():
                counts[ch.span] = counts.get(ch.span, 0) + 1
        span_idx = max(counts, key=counts.get) if counts else 0
        st = line.spans[span_idx]
        needed = [c for c in dict.fromkeys(new) if not c.isspace()]
        fonts = system_fonts()
        path = None
        bold, italic = st.bold, st.italic
        if fmt is not None:
            bold = st.bold if fmt.bold is None else bool(fmt.bold)
            italic = st.italic if fmt.italic is None else bool(fmt.italic)
        if fmt is not None and (fmt.family or bold != st.bold or italic != st.italic):
            candidates = []
            for i, fam in enumerate((fmt.family or st.font, "arial", "segoeui", "timesnewroman", "tahoma")):
                got = _styled_font(fam, bold, italic)
                if got and got[1] and got[1] not in (c for c, _, _ in candidates):
                    lacks = [w for w, on in (("bold", got[2]), ("italic", got[3])) if on]
                    if i == 0:
                        note = "chosen in Format"
                    elif fmt.family:
                        note = f"substitute for {fmt.family}"
                    else:
                        note = "substitute"
                    if lacks:
                        note += f"; no {' or '.join(lacks)} style installed"
                    candidates.append((got[1], note, 1 if i == 0 and not lacks else 2))
        else:
            hit = find_installed_font(st.font, st.bold, st.italic)
            candidates = ([(hit[0], "installed, same font family", 1)] if hit else []) + [
                (fonts[k], "substitute", 2) for k in ("arial", "segoeui", "timesnewroman", "tahoma") if k in fonts]
        label = quality = None
        for cand, note, q in candidates:
            font = load_font(cand)
            if font is not None and all(_has(font, c) for c in needed):
                path, label, quality = cand, f"{font.name} ({note})", q
                break
        if path is None:
            raise EditError("No installed font contains the characters of this text.")
        report["fonts"][label] = quality
        rtl = _first_strong_rtl(new) if new.strip() else True
        rects = set(range(len(line.chars)))
        visible = [c for c in line.chars if not c.n.isspace()] or line.chars
        if visible:
            right = max(c.bbox[2] for c in visible)
            left = min(c.bbox[0] for c in visible)
            baseline = statistics.median(c.origin[1] for c in visible)
        else:   # text added where there was none (add_text)
            right = left = line.origin.x
            baseline = line.origin.y
        size = fmt.size if fmt is not None and fmt.size else st.size
        color = "#%06x" % (st.color if fmt is None or fmt.color is None else fmt.color)
        deco = ""
        if fmt is not None:
            want, _ = self._deco_plan(page, line, fmt, cull if cull is not None else [])
            deco = " ".join(k for k, name in (("underline", "underline"), ("line-through", "strike")) if want[name])
            if deco:
                deco = f"text-decoration: {deco}; "
        fdir, fname = os.path.split(path)
        css = (f"@font-face {{font-family: fx; src: url({fname});}} "
               f"* {{margin: 0; padding: 0;}} "
               f"p {{font-family: fx; font-size: {size:.3f}px; color: {color}; {deco}"
               f"text-align: left; white-space: pre; line-height: 1.2;}}")
        body = f'<p dir="{"rtl" if rtl else "ltr"}">{html.escape(new)}</p>'
        if not new.strip():
            return rects, None
        # Typeset on a very wide scratch page (no wrapping, no shrinking) and
        # measure where the glyphs landed. The page is then placed so the text
        # ends at the original right edge (RTL) or starts at the original left
        # edge, condensed and if need be scaled down to stay clear of other
        # text, table borders and the page margin.
        wide = max(page.rect.width * 4, 2000)
        tmp = pymupdf.open()
        tp = tmp.new_page(width=wide, height=size * 6)
        tp.insert_htmlbox(pymupdf.Rect(size * 2, 0, wide - size * 2, size * 4), body, css=css,
                          archive=pymupdf.Archive(fdir), scale_low=1)
        _label_glyphs(tmp, path, new)
        xs, ys = [], []
        for b in tp.get_text("rawdict")["blocks"]:
            for l in b.get("lines", []):
                for sp in l["spans"]:
                    for ch in sp["chars"]:
                        if not ch["c"].isspace():
                            xs.append((ch["bbox"][0], ch["bbox"][2]))
                            ys.append(ch["origin"][1])
        if not xs:
            return rects, None
        x0, x1, base = min(a for a, _ in xs), max(b for _, b in xs), statistics.median(ys)
        lo, hi = self._limits(line)
        align = fmt.align if fmt is not None else None
        if align and line.chars:
            avail = max(hi - lo, 1)
        elif align == "center":
            avail = max(2 * min(left - lo, hi - left), 1)
        elif align:
            avail = max((right - lo) if align == "right" else (hi - left), 1)
        else:
            avail = max((right - lo) if rtl else (hi - left), 1)
        fx = k = 1.0
        if x1 - x0 > avail + 0.25:
            if not squeeze:
                report["warnings"].append(
                    "Some text is longer than its space and may overlap other text "
                    "(“Fit longer text into its space” is off).")
            else:
                need = avail / (x1 - x0)
                fx = max(need, MIN_SQUEEZE)
                k = need / fx
                if k < MIN_SHRINK:
                    raise self._too_long(line)
                fx *= k
        width = (x1 - x0) * fx
        gx = (right - width) if rtl else left  # where the first glyph lands
        if align and line.chars:   # aligned in the line's free space
            gx = {"left": lo, "center": (lo + hi - width) / 2, "right": hi - width}[align]
        elif align:                # added text: at the point clicked
            gx = {"left": left, "center": left - width / 2, "right": left - width}[align]
        clip = pymupdf.Rect(x0 - size, 0, x1 + size, tp.rect.height) & tp.rect
        target = pymupdf.Rect(gx + (clip.x0 - x0) * fx, baseline + (clip.y0 - base) * k,
                              gx + (clip.x1 - x0) * fx, baseline + (clip.y1 - base) * k)

        def draw(pg):
            pg.show_pdf_page(target, tmp, 0, clip=clip, keep_proportion=False, overlay=True)
        return rects, draw

    # ---- scanned pages ----------------------------------------------------
    def _over_scan(self, page, line: Line) -> bool:
        """True for invisible text (from OCR) lying on a picture: editing it
        means changing the words in the picture."""
        if not any(line.spans[ch.span].render_mode == 3 for ch in line.chars if not ch.n.isspace()):
            return False
        if line.pno not in self._images:
            try:
                self._images[line.pno] = [pymupdf.Rect(im["bbox"]) for im in page.get_image_info()]
            except Exception:
                self._images[line.pno] = []
        box = pymupdf.Rect(line.bbox)
        area = box.width * box.height
        return area > 0 and any((box & r).get_area() >= 0.5 * area for r in self._images[line.pno])

    def _t_limits(self, page, line: Line, size: float) -> tuple:
        """`_limits` as distances along the line from its origin."""
        lo, hi = self._limits(line)
        o, (dx, dy) = line.origin, line.dir
        if dx >= 0.9:
            return (lo - o.x) / dx, (hi - o.x) / dx
        if dx <= -0.9:
            return (hi - o.x) / dx, (lo - o.x) / dx
        r = page.rect

        def reach(ux, uy):
            ts = [((b - p) if u > 0 else (a - p)) / u
                  for p, u, a, b in ((o.x, ux, r.x0, r.x1), (o.y, uy, r.y0, r.y1)) if abs(u) > 1e-9]
            return max(0.0, min(ts)) if ts else 0.0
        return -reach(-dx, -dy) + 0.5 * size, reach(dx, dy) - 0.5 * size

    @staticmethod
    def _too_long(line: Line) -> EditError:
        if not line.chars:   # added text
            return EditError(
                f"The new text is too long for the space at that spot on page {line.pno + 1}. "
                "Shorten it, click where there is more room, or turn off "
                "“Fit longer text into its space”.")
        return EditError(
            f"The new text is far too long for its space on page {line.pno + 1} "
            f"(near “{line.text.strip()[:40]}”). Shorten it, or turn off "
            "“Fit longer text into its space” to let it run past its space.")

    _OVERLAP_WARNING = ("Some text is longer than its space and may overlap other text "
                        "(“Fit longer text into its space” is off).")

    def _plan_ocr(self, page, line: Line, pieces: list, squeeze: bool, report: dict, scan: dict):
        """Edit words of a scanned page. The words are part of the picture;
        the text on top (from OCR) is invisible. The edited words are covered
        in the colour of the paper and written again as real text, in the
        installed font that looks most like the scanned letters, at their
        size, width, baseline and colour. Returns None when the picture shows
        nothing under the line: the text then stays invisible."""
        got = self._scan_words(page, line, scan)
        if got is None:
            return None
        band, dl, words, order, size, base = got
        new_rtl = any(is_rtl_char(c) for p in pieces if p[0] == "new" for c in p[3])
        if line.rtl or new_rtl or order != words:
            return self._ocr_line(page, line, pieces, squeeze, report, band, dl, order, size, base)
        return self._ocr_words(page, line, pieces, squeeze, report, band, dl, words, size, base)

    def _scan_words(self, page, line: Line, scan: dict):
        """The scanned words under an OCR line: (band, display list, words in
        the line's order, words along the line, size, baseline offset), or
        None when the picture shows nothing under the line."""
        chars, n = line.chars, len(line.chars)
        vis = [ch for ch in chars if not ch.n.isspace()]
        if not vis:
            return None
        o, d = line.origin, line.dir
        size = statistics.median(line.spans[ch.span].size for ch in vis)
        base = statistics.median(ch.v for ch in vis)
        core0, core1 = min(ch.t for ch in vis), max(ch.t + ch.adv for ch in vis)
        if "dl" not in scan:
            scan["dl"] = page.get_displaylist(annots=False)
        dl = scan["dl"]
        zoom = min(6.0, max(1.5, 40 / size))
        # wider on the right, to see what text that grows would run into
        band = _Band(page, dl, o, d, core0 - 1.5 * size, core1 + 4 * size,
                     base - 1.3 * size, base + 0.6 * size, zoom)
        if not band.ok or not band.measure(core0 - 0.5 * size, core1 + 0.5 * size,
                                           base - 1.05 * size, base + 0.4 * size, 0.5 * size):
            return None
        words: list = []
        k = 0
        while k < n:
            if chars[k].n.isspace():
                k += 1
                continue
            a = k
            while k < n and not chars[k].n.isspace():
                k += 1
            run = chars[a:k]
            words.append(_Word(a, k, "".join(c.n for c in run), min(c.t for c in run),
                               max(c.t + c.adv for c in run),
                               statistics.median(line.spans[c.span].size for c in run)))
        order = sorted(words, key=lambda w: w.c0)
        run_sizes: list = []
        for i, w in enumerate(order):
            w.lb = (order[i - 1].c1 + w.c0) / 2 if i else w.c0 - 0.5 * size
            w.rb = (w.c1 + order[i + 1].c0) / 2 if i + 1 < len(order) else w.c1 + 0.5 * size
            # OCR sizes words by their own letters ('a' smaller than 'little'),
            # so a word is held against the run so far, not just its neighbour
            ratio = w.size / statistics.median(run_sizes) if run_sizes else 1.0
            w.seg = order[i - 1].seg + (w.c0 - order[i - 1].c1 > 0.8 * size
                                        or not 1 / 1.5 < ratio < 1.5) if i else 0
            if i and w.seg != order[i - 1].seg:
                run_sizes = []
            run_sizes.append(w.size)
        for sg in {w.seg for w in words}:
            run = [w for w in words if w.seg == sg]
            vs = [ch.v for w in run for ch in chars[w.a:w.b]]
            sz = statistics.median(w.size for w in run)
            rows = band.line_rows(min(w.c0 for w in run), max(w.c1 for w in run), statistics.median(vs), sz)
            for w in run:
                w.box = band.word_box(rows, w.c0, w.c1, w.lb, w.rb, sz) if rows else None
        if not any(w.box for w in words):
            return None
        return band, dl, words, order, size, base

    @staticmethod
    def _regions(line: Line, pieces: list, words: list) -> list:
        """Group the changes into runs of whole words: [first word, last
        word, set of piece indexes], merged where they meet."""
        chars = line.chars
        word_of = {k: wi for wi, w in enumerate(words) for k in range(w.a, w.b)}

        def before(i):
            return max((wi for wi, w in enumerate(words) if w.a < i), default=None)

        def after(i):
            return min((wi for wi, w in enumerate(words) if w.a >= i), default=None)
        found = []
        for pi, p in enumerate(pieces):
            if p[0] != "new":
                continue
            i, j = p[1], p[2]
            hit = sorted({word_of[k] for k in range(i, j) if k in word_of})
            if not hit and j > i:
                # only spaces change: the words on both sides are joined anew
                hit = [x for x in (before(i), after(j)) if x is not None]
            elif not hit:
                # an insertion belongs to the word it touches
                pw, nw = before(i), after(i)
                if i > 0 and not chars[i - 1].n.isspace() and pw is not None:
                    hit = [pw]
                elif nw is not None:
                    hit = [nw]
                elif pw is not None:
                    hit = [pw]
            if hit:
                found.append([hit[0], hit[-1], {pi}])
        found.sort(key=lambda r: r[0])
        regions: list = []
        for r in found:
            if regions and r[0] <= regions[-1][1] + 1:
                regions[-1][1] = max(regions[-1][1], r[1])
                regions[-1][2] |= r[2]
            else:
                regions.append(r)
        return regions

    @staticmethod
    def _fit_scan_font(band, dl, words: list, picks: list, size: float, base: float):
        """The candidate font whose letters look most like the scanned words
        `picks` [(word index, weight)]: each word is drawn in each font and
        compared with the picture on a common grid. Returns (font, size,
        horizontal scale, baseline, {word index: left side bearing}, slant).
        Handwriting often leans: an upright font is then compared, and
        drawn, leaning as much as the scanned letters."""
        fonts = system_fonts()
        grids, boxes = {}, {}
        lean, n = 0.0, 0
        for wi, wt in picks:
            t0, t1, v0, v1 = words[wi].box
            W = min(400, max(8, round(_GRID * (t1 - t0) / (v1 - v0))))
            boxes[wi] = band.refine(dl, words[wi].box, W, _GRID)
            grids[wi] = (W, *band.grid(dl, boxes[wi], W, _GRID, ink=True))
            if len(words[wi].text) >= 3:
                t0, t1, v0, v1 = boxes[wi]
                H2 = 2 * _GRID
                W2 = min(800, max(16, round(H2 * (t1 - t0) / (v1 - v0))))
                k = wt * len(words[wi].text)
                lean += k * _grid_slant(band.grid(dl, boxes[wi], W2, H2), W2, H2)
                n += k
        lean = lean / n if n else 0.0
        total = sum(wt for _, wt in picks)
        best = None
        texts = [words[wi].text for wi, _ in picks]
        for key in _SCAN_FONTS:
            font = load_font(fonts[key]) if key in fonts else None
            if font is None:
                continue
            # an upright font is also tried leaning like the scanned letters
            tilts = [0.0]
            if abs(lean) >= _SLANT_MIN and abs(_key_slant(key, font)) < 0.1:
                tilts.append(lean)
            for slant in tilts:
                spec = _Specimen(font, texts, slant)
                score, sizes, widths, bases, bearings = 0.0, [], [], [], {}
                ink = [0.0, 0.0]
                for i, (wi, wt) in enumerate(picks):
                    b = spec.boxes[i]
                    if b is None or b[1] - b[0] < 1e-3 or b[3] - b[2] < 1e-3:
                        continue
                    x0, x1, y0, y1 = b
                    t0, t1, v0, v1 = boxes[wi]
                    W, g, g_ink = grids[wi]
                    h, h_ink = spec.grid(i, W, _GRID, ink=True)
                    score += wt * _jaccard(g, h)
                    ink[0] += wt * g_ink
                    ink[1] += wt * h_ink
                    sw = (v1 - v0) / (y1 - y0)
                    sizes.append(sw)
                    widths.append((t1 - t0, (x1 - x0) * sw))
                    bases.append((wt, v1 - y1 * sw))
                    bearings[wi] = x0
                spec.doc.close()
                if not sizes:
                    break
                s = statistics.median(sizes)
                sx = sum(a for a, _ in widths) / sum(b for _, b in widths)
                logs = [math.log(x) for x in sizes]
                mid = statistics.median(logs)
                score = (score / total - 0.15 * abs(math.log(sx))
                         - 0.3 * statistics.median(abs(x - mid) for x in logs) - _weight_penalty(*ink)
                         - 0.1 * abs(slant))   # a font that leans by itself is the better match
                heavy = [v for wt, v in bases if wt > 1] or [v for _, v in bases]
                if best is None or score > best[0]:
                    best = (score, font, s, sx, statistics.median(heavy), bearings, slant)
        if best is None or not 0.5 * size <= best[2] <= 2 * size:
            return _fallback_font(), size, 1.0, base, {}, 0.0
        _, font, s, sx, baseline, bearings, slant = best
        return font, s, min(1.6, max(0.6, sx)), baseline, {wi: x * s for wi, x in bearings.items()}, slant

    @staticmethod
    def _scan_grid(page, line: Line) -> _Grid:
        """The pixels the scan under the line is taken out in: its own, when
        the line runs straight across an upright scan of square pixels (a
        piece moved by whole pixels is then the scan as it was), else at
        least two per point."""
        best, im = 0.0, None
        for info in page.get_image_info():
            r = pymupdf.Rect(info["bbox"])
            area = (r & line.bbox).get_area()
            if area > best and r.width > 0 and r.height > 0:
                best, im = area, info
        if im is None:
            return _Grid(4.0)
        r = pymupdf.Rect(im["bbox"])
        z = max(im["width"], im["height"]) / max(r.width, r.height)
        a, b, c, d = (im.get("transform") or (1, 0, 0, 1, 0, 0))[:4]
        nx, ny = im["width"], im["height"]
        if abs(a) < abs(b):         # turned a quarter
            nx, ny = ny, nx
        zx, zy = nx / r.width, ny / r.height
        upright = min(abs(a), abs(b)) <= 1e-6 * max(abs(a), abs(b)) and             min(abs(c), abs(d)) <= 1e-6 * max(abs(c), abs(d))
        dx, dy = line.dir
        if (upright and abs(dy) <= 1e-9 and dx > 0 and 1.0 <= zx <= 8.0 and 1.0 <= zy <= 8.0
                and abs(zx - zy) <= 0.02 * z):
            o = line.origin
            ex, ey = (r.x0 - o.x) * zx, (r.y0 - o.y) * zy
            return _Grid(zx, zy, ex - math.floor(ex), ey - math.floor(ey))
        return _Grid(min(8.0, max(2.0, z)))

    @staticmethod
    def _scan_piece(page, dl, line: Line, box: tuple, paper, band, grid: _Grid):
        """The scanned ink in a frame box (t0, t1, v0, v1) as an RGBA picture
        in the line's frame, the paper around it transparent, so it can be
        laid on a cover somewhere else. Returns (frame box, (w, h, rgb, alpha))
        or None."""
        o, d = line.origin, line.dir
        t0, t1, v0, v1 = box
        clip = _frame_clip(o, d, t0, t1, v0, v1) & page.rect
        if clip.is_empty:
            return None
        pix = dl.get_pixmap(matrix=grid.matrix(o, d), clip=clip, alpha=False)
        c0, c1, r0, r1 = grid.cut(pix, box)
        if c1 <= c0 or r1 <= r0 or pix.n != 3:
            return None
        rows = _rows(pix)
        rgb = b"".join(rows[j][3 * c0:3 * c1] for j in range(r0, r1))
        # faint differences from the paper (noise, the paper's grain) let the
        # cover show; anything clearer keeps the scanned colour
        lo = max(6.0, 0.1 * band.d99)
        hi = lo + 12
        chans = []
        for c in range(3):
            p = round(paper[c] * 255)
            table = bytes(min(255, max(0, round((abs(v - p) - lo) * 255 / (hi - lo)))) for v in range(256))
            chans.append(rgb[c::3].translate(table))
        return grid.box(pix, c0, c1, r0, r1), (c1 - c0, r1 - r0, rgb, bytes(map(max, *chans)))

    @staticmethod
    def _piece_alpha(pic: tuple, at: tuple, covers: list, band, grid: _Grid) -> tuple:
        """A moved piece (w, h, rgb, alpha) taken from pixel `at` of the scan
        on `grid`: where a cover keeps a picture of the paper
        without the text, the piece shows only how far the scan differs from
        that paper (its ink, outline, shadow), so none of the paper it sat on
        moves with it."""
        w, h, rgb, alpha = pic
        x0, y0 = at
        lo = max(6.0, 0.1 * band.d99)
        ramp = bytes(min(255, max(0, round((v - lo) * 255 / 12))) for v in range(256))
        out = None
        for _, _, fill in covers:
            if fill is None:
                continue
            (f0, _, f2, _), fp = fill
            (fx, fy), fw = grid.at(f0, f2), fp.width
            rows = _rows(fp)
            i0, i1 = max(0, fx - x0), min(w, fx + fw - x0)
            if i1 <= i0:
                continue
            for j in range(max(0, fy - y0), min(h, fy + fp.height - y0)):
                src = rgb[3 * (j * w + i0):3 * (j * w + i1)]
                pap = rows[y0 + j - fy][3 * (x0 + i0 - fx):3 * (x0 + i1 - fx)]
                diff = bytes(max(abs(src[k] - pap[k]), abs(src[k + 1] - pap[k + 1]), abs(src[k + 2] - pap[k + 2]))
                             for k in range(0, len(src), 3))
                if out is None:
                    out = bytearray(alpha)
                out[j * w + i0:j * w + i1] = diff.translate(ramp)
        return w, h, rgb, alpha if out is None else bytes(out)

    def _turn(self, pg, line: Line, before: set):
        """Turn what was drawn since `before` (as if the line were
        horizontal, from its origin) to the line's direction."""
        o, (dx, dy) = line.origin, line.dir
        if abs(dy) <= 1e-6 and dx > 0:
            return
        mu = (pymupdf.Matrix(1, 0, 0, 1, -o.x, -o.y) * pymupdf.Matrix(dx, dy, -dy, dx, 0, 0)
              * pymupdf.Matrix(1, 0, 0, 1, o.x, o.y))
        tm = pg.transformation_matrix
        pre = b"q\n" + " ".join(f"{v:.10g}" for v in tm * mu * ~tm).encode() + b" cm\n"
        for x in pg.get_contents():
            body = self.doc.xref_stream(x) or b""
            if x not in before and body.strip() not in (b"q", b"Q", b""):
                self.doc.update_stream(x, pre + body + b"\nQ")

    def _ocr_words(self, page, line: Line, pieces: list, squeeze: bool, report: dict,
                   band, dl, words: list, size: float, base: float):
        """Left-to-right scanned text: only the changed words are redrawn.
        The words after them that have to move are moved as they are, as
        pieces of the picture."""
        text = line.text
        regions = self._regions(line, pieces, words)
        if not regions:
            return set(), None
        # each run of changed words; any word added to a region later only moves
        changed = {wi for r in regions for wi in range(r[0], r[1] + 1)}
        home = {pi: r[0] for r in regions for pi in r[2]}
        # fit the font on the changed words first, then on their neighbours
        inside = changed
        mid = statistics.mean((words[wi].c0 + words[wi].c1) / 2 for wi in inside)
        usable = [wi for wi, w in enumerate(words) if w.box and any(c.isalnum() for c in w.text)
                  and w.box[3] - w.box[2] >= 0.25 * size]
        picks, count = [], 0
        for wi in sorted(usable, key=lambda wi: (wi not in inside, abs((words[wi].c0 + words[wi].c1) / 2 - mid))):
            if len(picks) >= 6 or (count >= 16 and wi not in inside):
                break
            picks.append((wi, 3 if wi in inside else 1))
            count += len(words[wi].text)
        if picks:
            font, s, sx, baseline, bearings, slant = self._fit_scan_font(band, dl, words, picks, size, base)
        else:
            font, s, sx, baseline, bearings, slant = _fallback_font(), size, 1.0, base, {}, 0.0
        report["fonts"][f"{font.name} (closest match to the scanned text)"] = 2
        t_page = t_right = self._t_limits(page, line, s)[1]
        # nor past the next thing drawn on the scan (a stroke, a frame, a picture)
        boxed = [w.box for w in words if w.box]
        last = max(boxed, key=lambda b: b[1])
        stop = band.next_ink(last[1] + 1 / band.zoom, min(b[2] for b in boxed), max(b[3] for b in boxed),
                             band.paper(last))
        if stop is not None:
            gap = stop - last[1]
            t_right = min(t_right, stop - min(gap, max(0.2 * s, 0.6 * gap)))

        def typed(wi):
            return wi in changed or not words[wi].box

        def type_run(w0, w1, own):
            """Characters [a, b) of words w0..w1 and the glyphs writing them
            anew, from their old place. Returns (a, b, glyphs, pen, ink end)."""
            a = min([words[w0].a] + [pieces[pi][1] for pi in own])
            b = max([words[w1].b] + [pieces[pi][2] for pi in own])
            parts = []
            for pi, p in enumerate(pieces):
                if p[0] == "keep":
                    if min(p[2], b) > max(p[1], a):
                        parts.append(text[max(p[1], a):min(p[2], b)])
                elif pi in own:
                    parts.append(p[3])
            new = "".join(parts).strip()
            first = words[w0]
            pen = first.box[0] - bearings.get(w0, 0.05 * s) if first.box else first.c0
            glyphs, x, ink = [], pen, pen
            for c in new:
                f = FontManager.for_char(c, font)
                if f is not font:
                    report["fonts"][f"{f.name} (for missing characters)"] = 2
                glyphs.append(Glyph(c, x, baseline, f, s, 0, 255, 0, sx, None, slant))
                if not c.isspace():
                    ink = x + _ink_right(f, c) * s * sx
                x += _advance(f, c) * s * sx
            return a, b, glyphs, pen, ink

        def layout(r):
            """The region's runs of changed words typed anew and the words
            after them moved by as much as the text before them grew.
            Returns (a, b, glyphs, [(word, shift)], pen, ink end)."""
            w0, w1, own = r
            glyphs, moved, shift, pen = [], [], 0.0, None
            a, b = words[w0].a, words[w1].b
            k = w0
            while k <= w1:
                if typed(k):
                    k0 = k
                    while k + 1 <= w1 and typed(k + 1):
                        k += 1
                    ra, rb, gl, p0, ink = type_run(k0, k, {pi for pi in own if k0 <= home.get(pi, k0) <= k})
                    a, b = min(a, ra), max(b, rb)
                    for g in gl:
                        g.t += shift
                    glyphs += gl
                    pen = p0 + shift if pen is None else pen
                    shift = ink + shift - words[k].end
                else:
                    moved.append((k, shift))
                k += 1
            if pen is None:
                pen = words[w0].start
            return a, b, glyphs, moved, pen, words[w1].end + shift

        def room(w1):
            """Where text whose last word is w1 has to stop, and whether the
            next word belongs to the same run."""
            if w1 + 1 < len(words):
                nxt = words[w1 + 1]
                gap = max(0.0, nxt.start - words[w1].end)
                return nxt.start - min(gap, max(0.2 * s, 0.6 * gap)), nxt.seg == words[w1].seg
            return t_right, False

        removed, done, hidden, pics = set(), [], [], []
        grid = self._scan_grid(page, line)
        z = grid.z
        ri = 0
        while ri < len(regions):
            r = regions[ri]
            pulled = False
            while True:
                a, b, glyphs, moved, pen, end = layout(r)
                limit, same = room(r[1])
                grow = None
                if same and end > limit + 0.25:
                    grow = r[1] + 1  # longer: push the next word along
                elif same and not pulled and end < words[r[1]].end - 0.1 * s:
                    pulled = True    # shorter: pull the rest of the run back
                    grow = r[1] + 1
                    while grow + 1 < len(words) and words[grow + 1].seg == words[r[1]].seg:
                        grow += 1
                if grow is None:
                    break
                r[1] = grow
                while ri + 1 < len(regions) and regions[ri + 1][0] <= r[1] + 1:
                    r[1] = max(r[1], regions[ri + 1][1])
                    r[2] |= regions.pop(ri + 1)[2]
            # the moved words: their piece of the picture, and their (invisible)
            # text from the scan's text layer, both shifted
            boxes, ghosts = [], []
            for wi, shift in moved:
                # by whole pixels of the scan, so the piece is not blurred by
                # being resampled between them
                shift = round(shift * grid.zx) / grid.zx
                w = words[wi]
                m = max(2 / z, 0.06 * s)
                box = (max(w.box[0] - m, w.lb), min(w.box[1] + m, w.rb), w.box[2] - m, w.box[3] + m)
                piece = self._scan_piece(page, dl, line, box, band.paper(w.box), band, grid)
                if piece is not None:
                    (t0, t1, v0, v1), pix = piece
                    boxes.append([t0 + shift, t1 + shift, v0, v1, pix,
                                      grid.at(t0, v0)])
                # with the spaces next to it, so the words stay apart however
                # close the move brings them
                ks = list(range(w.a, w.b))
                if wi > r[0]:
                    ks = [k for k in range(words[wi - 1].b, w.a) if line.chars[k].n.isspace()] + ks
                if wi < r[1] and typed(wi + 1):
                    ks += [k for k in range(w.b, words[wi + 1].a) if line.chars[k].n.isspace()]
                gl = self._original_glyphs(line, ks)
                for g in gl:
                    g.t += shift
                ghosts += gl
            if (limit < t_page and r[1] == len(words) - 1 and end - pen > 1e-6
                    and (limit - pen) / (end - pen) < 0.7):
                limit = t_page  # rather run over the drawing than squeeze hard
            if (glyphs or boxes) and end > limit + 0.25:
                if not squeeze:
                    report["warnings"].append(self._OVERLAP_WARNING)
                elif end - pen > 1e-6:
                    need = (limit - pen) / (end - pen)
                    f = max(need, MIN_SQUEEZE)
                    k = need / f
                    if k < MIN_SHRINK:
                        raise self._too_long(line)
                    for g in glyphs + ghosts:
                        g.t = pen + (g.t - pen) * f * k
                        g.sx *= f
                        g.size *= k
                    for bx in boxes:
                        bx[0], bx[1] = pen + (bx[0] - pen) * f * k, pen + (bx[1] - pen) * f * k
                        bx[2], bx[3] = baseline + (bx[2] - baseline) * k, baseline + (bx[3] - baseline) * k
            removed.update(range(a, b))
            done.append((r, glyphs))
            hidden += ghosts
            pics += boxes
            ri += 1
        covers, color = self._ocr_covers(band, words, [(r[0], r[1]) for r, _ in done], s, grid)
        for p in pics:
            p[4] = self._piece_alpha(p[4], p[5], covers, band, grid)
        glyphs = [g for _, gl in done for g in gl]
        old = [words[wi].box for r, _ in done for wi in range(r[0], r[1] + 1) if words[wi].box]
        ring = band.outline(old, s, covers[0][1], band.ink(old)) if (old and covers and band.ink(old)) else None
        for g in glyphs:
            g.color = color
            if ring:
                g.outline = tuple((_rgb_int(c), w) for c, w in ring)
        o = line.origin

        def draw(pg):
            self._draw_covers(pg, line, covers)
            if pics:
                before = set(pg.get_contents())
                for t0, t1, v0, v1, pic, _ in pics:
                    _insert_rgba(pg, pymupdf.Rect(o.x + t0, o.y + v0, o.x + t1, o.y + v1), *pic)
                self._turn(pg, line, before)
            if glyphs or hidden:
                self._draw_glyphs(pg, line, glyphs + hidden)
        return removed, draw

    @staticmethod
    def _ocr_covers(band, words: list, regions: list, s: float, grid: _Grid) -> tuple:
        """Boxes hiding the old ink of the word runs [(first, last)], each
        with the colour of the paper around it, and the colour of the ink
        (as an sRGB integer). A run split by a wide gap gets a box per part,
        so what is drawn in the gap stays."""
        margin = max(1.2 / band.zoom, 0.05 * s)
        v_lo, v_hi = band.y / band.zoom, (band.y + band.h) / band.zoom
        parts = []
        for w0, w1 in regions:
            for w in range(w0, w1 + 1):
                if w > w0 and words[w].seg == words[w - 1].seg:
                    parts[-1] = (parts[-1][0], w)
                else:
                    parts.append((w, w))
        covers, inks = [], []
        for w0, w1 in parts:
            boxes = [w.box for w in words[w0:w1 + 1] if w.box]
            if not boxes:
                continue
            lim = (words[w0].lb, words[w1].rb, v_lo, v_hi)
            box = band.halo((min(b[0] for b in boxes), max(b[1] for b in boxes),
                             min(b[2] for b in boxes), max(b[3] for b in boxes)), lim, 0.25 * s)
            cover = (max(box[0] - margin, lim[0]), min(box[1] + margin, lim[1]),
                     max(box[2] - margin, lim[2]), min(box[3] + margin, lim[3]))
            covers.append((cover, band.paper(cover), band.patch(cover, boxes, grid, s)))
            ink = band.ink(boxes)
            if ink:
                inks.append(ink)
        if not inks:
            inks = [band.ink([w.box for w in words if w.box]) or (0.0, 0.0, 0.0)]
        return covers, _rgb_int(tuple(statistics.mean(c[i] for c in inks) for i in range(3)))

    def _draw_covers(self, page, line: Line, covers: list):
        """Paint the covers: one colour each, or a picture of the paper
        without the old text."""
        o, d = line.origin, line.dir
        flat = [(box, paper) for box, paper, fill in covers if fill is None]
        if flat:
            sh = page.new_shape()
            for (t0, t1, v0, v1), paper in flat:
                sh.draw_quad(pymupdf.Quad(_fpoint(o, d, t0, v0), _fpoint(o, d, t1, v0),
                                          _fpoint(o, d, t0, v1), _fpoint(o, d, t1, v1)))
                sh.finish(fill=paper, color=None, width=0)
            sh.commit()
        fills = [(box, fill) for box, _, fill in covers if fill is not None]
        if fills:
            before = set(page.get_contents())
            for _, ((t0, t1, v0, v1), fill) in fills:
                page.insert_image(pymupdf.Rect(o.x + t0, o.y + v0, o.x + t1, o.y + v1),
                                  stream=fill.tobytes("jpeg", jpg_quality=92),
                                  keep_proportion=False, overlay=True)
            self._turn(page, line, before)

    def _ocr_line(self, page, line: Line, pieces: list, squeeze: bool, report: dict,
                  band, dl, words: list, size: float, base: float):
        """Right-to-left scanned text is typeset again as a whole line (so
        letters join), in the font that matches the scanned line best.
        `words` are in order along the line."""
        old = line.text
        new = "".join(old[p[1]:p[2]] if p[0] == "keep" else p[3] for p in pieces).strip()
        boxes = [w.box for w in words if w.box]
        t0, t1 = min(b[0] for b in boxes), max(b[1] for b in boxes)
        v0, v1 = min(b[2] for b in boxes), max(b[3] for b in boxes)
        fonts = system_fonts()
        loaded = [(fonts[k], load_font(fonts[k])) for k in _SCAN_FONTS_RTL if k in fonts]
        loaded = [(p, f) for p, f in loaded if f is not None]
        need_old = {c for c in old if not c.isspace()}
        need_new = {c for c in new if not c.isspace()}
        cands = ([x for x in loaded if all(_has(x[1], c) for c in need_old | need_new)]
                 or [x for x in loaded if all(_has(x[1], c) for c in need_new)])
        if not cands:
            raise EditError("No installed font contains the characters of this text.")
        W = min(400, max(8, round(_GRID * (t1 - t0) / (v1 - v0))))
        g, g_ink = band.grid(dl, (t0, t1, v0, v1), W, _GRID, ink=True)
        S = _SPEC
        best = None
        for path, font in cands:
            res = _html_text(path, old.strip(), 0, S)
            if res is None:
                continue
            tmp, tp, (x0, x1, y0, y1), sbase = res
            h, h_ink = _page_grid(tp, pymupdf.Rect(x0, y0, x1, y1), W, _GRID, ink=True)
            score = _jaccard(g, h) - _weight_penalty(g_ink, h_ink)
            tmp.close()
            s = (v1 - v0) * S / (y1 - y0)
            sx = (t1 - t0) / ((x1 - x0) * s / S)
            score -= 0.15 * abs(math.log(sx))
            if best is None or score > best[0]:
                best = (score, path, font, s, sx, v1 - (y1 - sbase) * s / S)
        if best is None:
            raise EditError("No installed font contains the characters of this text.")
        _, path, font, s, sx, baseline = best
        if not 0.5 * size <= s <= 2 * size:
            s, sx, baseline = size, 1.0, base
        sx = min(1.6, max(0.6, sx))
        report["fonts"][f"{font.name} (closest match to the scanned text)"] = 2
        covers, color = self._ocr_covers(band, words, [(0, len(words) - 1)], s,
                                         self._scan_grid(page, line))
        removed = set(range(len(line.chars)))
        res = _html_text(path, new, color, S) if new else None
        if res is None:
            return removed, lambda pg: self._draw_covers(pg, line, covers)
        tmp, tp, (nx0, nx1, _, _), nbase = res
        _label_glyphs(tmp, path, new)
        kx, k = s * sx / S, s / S
        rtl = _first_strong_rtl(new)
        t_left, t_right = self._t_limits(page, line, s)
        width = (nx1 - nx0) * kx
        avail = max((t1 - t_left) if rtl else (t_right - t0), 1)
        if width > avail + 0.25:
            if not squeeze:
                report["warnings"].append(self._OVERLAP_WARNING)
            else:
                need = avail / width
                f = max(need, MIN_SQUEEZE)
                if need / f < MIN_SHRINK:
                    tmp.close()
                    raise self._too_long(line)
                kx *= need
                k *= need / f

        def tx(X):  # scratch page x -> distance along the line
            return (t1 + (X - nx1) * kx) if rtl else (t0 + (X - nx0) * kx)

        def vy(Y):
            return baseline + (Y - nbase) * k
        o, (dx, dy) = line.origin, line.dir
        clip = pymupdf.Rect(nx0 - S, 0, nx1 + S, tp.rect.height) & tp.rect
        # where the clip would go if the line were horizontal
        target = pymupdf.Rect(o.x + tx(clip.x0), o.y + vy(clip.y0), o.x + tx(clip.x1), o.y + vy(clip.y1))

        def draw(pg):
            self._draw_covers(pg, line, covers)
            before = set(pg.get_contents())
            pg.show_pdf_page(target, tmp, 0, clip=clip, keep_proportion=False, overlay=True)
            self._turn(pg, line, before)
        return removed, draw
