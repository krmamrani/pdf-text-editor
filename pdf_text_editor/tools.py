"""Page tools, comments and mark-up, form filling and signing.

Everything here works on a PdfTextEngine's document and, like the engine,
takes and gives points and rectangles in UNROTATED page coordinates. Each
change returns a report with "replaced" > 0 so the window records it for
undo, like a text edit.
"""
from __future__ import annotations

import math
import os
import re

import pymupdf

from .engine import EditError, Line, PdfTextEngine, _fpoint, _unrotated

YELLOW = (1.0, 0.92, 0.23)
MARKUP_COLORS = {"highlight": YELLOW, "underline": (0.1, 0.35, 0.9), "strike": (0.85, 0.1, 0.1)}
INK = (0.05, 0.15, 0.55)   # dark blue, like a pen


class NeedsPassword(EditError):
    """The PDF to insert is protected by a password."""


def _done(**kw) -> dict:
    report = {"replaced": 1, "fonts": {}, "warnings": []}
    report.update(kw)
    return report


def pages_changed(eng: PdfTextEngine):
    """Forget what was read from the pages after pages were added, removed
    or moved."""
    eng.fonts.reset(eng.doc)
    eng.invalidate()


def _pages(eng: PdfTextEngine, pages) -> list:
    sel = sorted({int(p) for p in pages if 0 <= int(p) < eng.page_count})
    if not sel:
        raise EditError("Select one or more pages first.")
    return sel


# --------------------------------------------------------------------------
# Pages
# --------------------------------------------------------------------------
def rotate_pages(eng: PdfTextEngine, pages, angle: int) -> dict:
    """Turn pages by a multiple of 90 degrees (positive: clockwise)."""
    sel = _pages(eng, pages)
    for pno in sel:
        page = eng.doc[pno]
        page.set_rotation((page.rotation + angle) % 360)
    pages_changed(eng)
    return _done(replaced=len(sel), pages=sel)


def delete_pages(eng: PdfTextEngine, pages) -> dict:
    sel = _pages(eng, pages)
    if len(sel) >= eng.page_count:
        raise EditError("A PDF needs at least one page: you cannot delete them all.")
    eng.doc.delete_pages(sel)
    pages_changed(eng)
    return _done(replaced=len(sel), pages=sel)


def move_pages(eng: PdfTextEngine, pages, before: int) -> dict:
    """Move pages, keeping their order, to just before page index `before`
    of the document as it is now (`before` = page count: to the end).
    The report's "pages" are their new indexes."""
    sel = _pages(eng, pages)
    n = eng.page_count
    before = max(0, min(n, before))
    rest = [p for p in range(n) if p not in sel]
    order = [p for p in rest if p < before] + sel + [p for p in rest if p >= before]
    if order == list(range(n)):
        return _done(replaced=0, pages=sel)
    cur = list(range(n))           # cur[i]: the original page now at i
    for i, want in enumerate(order):
        at = cur.index(want)
        if at != i:
            eng.doc.move_page(at, i)
            cur.insert(i, cur.pop(at))
    assert cur == order
    pages_changed(eng)
    first = order.index(sel[0])
    return _done(replaced=len(sel), pages=list(range(first, first + len(sel))))


def move_up(eng: PdfTextEngine, pages) -> dict:
    sel = _pages(eng, pages)
    return move_pages(eng, sel, max(0, sel[0] - 1))


def move_down(eng: PdfTextEngine, pages) -> dict:
    sel = _pages(eng, pages)
    return move_pages(eng, sel, min(eng.page_count, sel[-1] + 2))


def insert_blank(eng: PdfTextEngine, at: int, ref_pno: int | None = None) -> dict:
    """Insert an empty page at index `at`, the size of page `ref_pno`."""
    n = eng.page_count
    ref = eng.doc[min(max(ref_pno if ref_pno is not None else at - 1, 0), n - 1)]
    w, h, rot = ref.mediabox.width, ref.mediabox.height, ref.rotation
    at = max(0, min(n, at))
    page = eng.doc.new_page(pno=at if at < n else -1, width=w, height=h)
    if rot:
        page.set_rotation(rot)
    pages_changed(eng)
    return _done(pages=[at])


def extract_pages(eng: PdfTextEngine, pages, path: str) -> int:
    """Save the selected pages as a new PDF. The open document is not
    changed. Returns the number of pages saved."""
    sel = _pages(eng, pages)
    new = pymupdf.open()
    for pno in sel:
        new.insert_pdf(eng.doc, from_page=pno, to_page=pno)
    data = new.tobytes()
    new.close()
    PdfTextEngine(data).save(path)
    return len(sel)


def open_other(path: str, password: str | None = None) -> pymupdf.Document:
    """Open a PDF (or a picture, or another document MuPDF reads) to add to
    this one, as a PDF."""
    try:
        src = pymupdf.open(path)
    except Exception as e:
        raise EditError(f"Could not open {path}: {e}") from e
    if src.needs_pass and not src.authenticate(password or ""):
        src.close()
        raise NeedsPassword(f"{path} is protected by a password.")
    if not src.is_pdf:
        try:
            data = src.convert_to_pdf()
        except Exception as e:
            raise EditError(f"Could not turn {path} into PDF pages: {e}") from e
        finally:
            src.close()
        src = pymupdf.open("pdf", data)
    return src


def insert_file(eng: PdfTextEngine, path: str, at: int, password: str | None = None) -> dict:
    """Insert all pages of another PDF (or a picture) before page index
    `at` (page count: at the end). The report's "pages" are their indexes."""
    src = open_other(path, password)
    try:
        k = len(src)
        if not k:
            raise EditError(f"{path} has no pages.")
        n = eng.page_count
        at = max(0, min(n, at))
        eng.doc.insert_pdf(src, start_at=at if at < n else -1)
    finally:
        src.close()
    pages_changed(eng)
    return _done(replaced=k, pages=list(range(at, at + k)))


# --------------------------------------------------------------------------
# Text selection, for mark-up
# --------------------------------------------------------------------------
def _line_dist(line: Line, p: pymupdf.Point) -> float:
    r = line.bbox
    return math.hypot(max(r.x0 - p.x, 0, p.x - r.x1), max(r.y0 - p.y, 0, p.y - r.y1))


def _line_near(eng: PdfTextEngine, pno: int, p: pymupdf.Point):
    best = None
    for line in eng.lines(pno):
        if not line.text.strip():
            continue
        d = _line_dist(line, p)
        if d <= max(4.0, 0.5 * line.bbox.height) and (best is None or d < best[0]):
            best = (d, line)
    return best[1] if best else None


def _t_of(line: Line, p: pymupdf.Point) -> float:
    o, (dx, dy) = line.origin, line.dir
    return (p.x - o.x) * dx + (p.y - o.y) * dy


def _vrange(line: Line):
    """The extent of the line's letters across it, (v0, v1)."""
    o, (dx, dy) = line.origin, line.dir
    vs = []
    for ch in line.chars:
        x0, y0, x1, y1 = ch.bbox
        for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
            vs.append(-(x - o.x) * dy + (y - o.y) * dx)
    return min(vs), max(vs)


def _chars_quad(line: Line, chars: list):
    vis = [c for c in chars if not c.n.isspace()] or chars
    if not vis:
        return None
    t0 = min(c.t for c in vis)
    t1 = max(c.t + c.adv for c in vis)
    v0, v1 = _vrange(line)
    o, d = line.origin, line.dir
    return pymupdf.Quad(_fpoint(o, d, t0, v0), _fpoint(o, d, t1, v0),
                        _fpoint(o, d, t0, v1), _fpoint(o, d, t1, v1))


def _mid_t(c) -> float:
    return c.t + c.adv / 2


def selection_quads(eng: PdfTextEngine, pno: int, a, b):
    """The text dragged over from (unrotated) page point a to b, as quads
    to mark up and the text itself: ([Quad], text). A drag inside one line
    takes the letters between the two points; one over several lines takes
    the rest of the first, the lines between and the start of the last."""
    a, b = pymupdf.Point(a), pymupdf.Point(b)
    la, lb = _line_near(eng, pno, a), _line_near(eng, pno, b)
    if la is None and lb is None:
        return [], ""
    if la is None or lb is None or la is lb:
        line = la or lb
        ta, tb = sorted((_t_of(line, a), _t_of(line, b)))
        if abs(a - b) < 1.5:
            # a click: the word under it
            k = min(range(len(line.chars)), key=lambda i: abs(_mid_t(line.chars[i]) - ta))
            if line.chars[k].n.isspace():
                return [], ""
            i = j = k
            while i > 0 and not line.chars[i - 1].n.isspace():
                i -= 1
            while j < len(line.chars) - 1 and not line.chars[j + 1].n.isspace():
                j += 1
            ta, tb = sorted((_mid_t(line.chars[i]), _mid_t(line.chars[j])))
        chars = [c for c in line.chars if ta <= _mid_t(c) <= tb]
        q = _chars_quad(line, chars)
        return ([q] if q else []), "".join(c.c for c in chars).strip()
    # across (down the text) and along it, in the frame of the first line
    fo, (fx, fy) = la.origin, la.dir

    def across(line):
        c = (line.bbox.tl + line.bbox.br) / 2
        return -(c.x - fo.x) * fy + (c.y - fo.y) * fx

    def along(line):
        ts = [(x - fo.x) * fx + (y - fo.y) * fy for x in (line.bbox.x0, line.bbox.x1)
              for y in (line.bbox.y0, line.bbox.y1)]
        return min(ts), max(ts)

    if across(la) > across(lb) + 0.5 or (abs(across(la) - across(lb)) <= 0.5 and along(la)[0] > along(lb)[0]):
        la, lb, a, b = lb, la, b, a
    va, vb = across(la), across(lb)
    ta, tb = along(la), along(lb)
    t0, t1 = min(ta[0], tb[0]), max(ta[1], tb[1])
    picked = []
    for line in eng.lines(pno):
        if not line.text.strip() or abs(line.dir[0] - fx) + abs(line.dir[1] - fy) > 0.05:
            continue
        v = across(line)
        lt0, lt1 = along(line)
        if va - 0.5 <= v <= vb + 0.5 and lt1 > t0 and lt0 < t1:
            picked.append(line)
    picked.sort(key=lambda l: (round(across(l), 1), along(l)[0]))
    quads, texts = [], []
    for line in picked:
        chars = line.chars
        rtl = line.rtl
        if line is la:
            ta = _t_of(line, a)
            chars = [c for c in chars if (_mid_t(c) <= ta if rtl else _mid_t(c) >= ta)]
        elif line is lb:
            tb = _t_of(line, b)
            chars = [c for c in chars if (_mid_t(c) >= tb if rtl else _mid_t(c) <= tb)]
        q = _chars_quad(line, chars)
        if q:
            quads.append(q)
            texts.append("".join(c.c for c in chars).strip())
    return quads, "\n".join(t for t in texts if t)


# --------------------------------------------------------------------------
# Comments and mark-up (annotations: they stay separate from the page text,
# and other PDF readers show and edit them)
# --------------------------------------------------------------------------
def add_markup(eng: PdfTextEngine, pno: int, quads: list, kind: str = "highlight", color=None) -> dict:
    if not quads:
        raise EditError("Drag over the text to mark first.")
    page = eng.doc[pno]
    color = tuple(color or MARKUP_COLORS[kind])
    with _unrotated(page):
        make = {"highlight": page.add_highlight_annot, "underline": page.add_underline_annot,
                "strike": page.add_strikeout_annot}[kind]
        annot = make(quads=quads)
        annot.set_colors(stroke=color)
        annot.update()
        xref = annot.xref
    eng.invalidate(pno)
    return _done(xref=xref)


def add_note(eng: PdfTextEngine, pno: int, point, text: str, color=YELLOW) -> dict:
    """A sticky note at an (unrotated) page point."""
    page = eng.doc[pno]
    with _unrotated(page):
        annot = page.add_text_annot(pymupdf.Point(point), text, icon="Note")
        annot.set_colors(stroke=tuple(color))
        annot.set_info(title=_author())
        annot.update()
        xref = annot.xref
    eng.invalidate(pno)
    return _done(xref=xref)


def _author() -> str:
    return os.environ.get("USERNAME") or os.environ.get("USER") or ""


def _thin(points, gap: float = 0.5) -> list:
    out = []
    for p in points:
        p = (float(p[0]), float(p[1]))
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) >= gap:
            out.append(p)
    if len(points) > 1 and out[-1] != tuple(map(float, points[-1])):
        out.append(tuple(map(float, points[-1])))
    return out


def add_ink(eng: PdfTextEngine, pno: int, strokes: list, color=INK, width: float = 1.5) -> dict:
    """Freehand drawing: strokes of (unrotated) page points."""
    strokes = [_thin(s) for s in strokes if s]
    strokes = [s if len(s) > 1 else s + [(s[0][0] + 0.3, s[0][1] + 0.3)] for s in strokes if s]
    if not strokes:
        raise EditError("Nothing was drawn.")
    page = eng.doc[pno]
    with _unrotated(page):
        annot = page.add_ink_annot(strokes)
        annot.set_colors(stroke=tuple(color))
        annot.set_border(width=width)
        annot.update()
        xref = annot.xref
    eng.invalidate(pno)
    return _done(xref=xref)


_KINDS = {"Highlight": "Highlight", "Underline": "Underline", "StrikeOut": "Strike-through",
          "Squiggly": "Squiggly", "Text": "Note", "FreeText": "Text box", "Ink": "Drawing",
          "Square": "Rectangle", "Circle": "Ellipse", "Line": "Line", "Polygon": "Polygon",
          "PolyLine": "Polyline", "Stamp": "Stamp", "FileAttachment": "Attachment",
          "Caret": "Insert mark", "Redact": "Redaction", "Sound": "Sound"}


MARKUP_TYPES = ("Highlight", "Underline", "StrikeOut", "Squiggly")


def _markup_quads(a) -> list:
    """The rects of a text-markup annotation's quads (one per marked line
    piece); falls back to the annotation rect."""
    v = a.vertices or []
    quads = [pymupdf.Quad(v[i:i + 4]).rect for i in range(0, len(v) - 3, 4)]
    return [q for q in quads if not q.is_empty] or [pymupdf.Rect(a.rect)]


def _marked_text(raw: dict, quads: list) -> str:
    """The characters whose centre lies inside one of the quads, in reading
    order, one line piece per line. The annotation rect is padded, so reading
    the whole rect also picks up letters and words around the marked text."""
    pieces = []
    for block in raw.get("blocks", ()):
        for line in block.get("lines", ()):
            got = []
            for span in line.get("spans", ()):
                for ch in span.get("chars", ()):
                    x0, y0, x1, y1 = ch["bbox"]
                    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                    if any(q.x0 <= cx <= q.x1 and q.y0 <= cy <= q.y1 for q in quads):
                        got.append(ch["c"])
            if got:
                pieces.append("".join(got))
    return " ".join(" ".join(pieces).split())


def list_annots(eng: PdfTextEngine, pno: int) -> list:
    """The page's comments: [{"xref", "type", "kind", "rect" (unrotated),
    "content", "author", "color", "marked"}]. "marked" is the text under a
    highlight, underline, strike-out or squiggly ("" for other kinds). Links,
    form fields and pop-ups are left out."""
    page = eng.doc[pno]
    out = []
    raw = None
    with _unrotated(page):
        for a in page.annots():
            typ = a.type[1]
            if typ in ("Popup", "Widget", "Link"):
                continue
            info = a.info or {}
            marked = ""
            if typ in MARKUP_TYPES:
                try:
                    if raw is None:
                        raw = page.get_text("rawdict")
                    marked = _marked_text(raw, _markup_quads(a))
                except Exception:
                    marked = ""
            out.append({"xref": a.xref, "type": typ, "kind": _KINDS.get(typ, typ),
                        "rect": pymupdf.Rect(a.rect), "content": info.get("content", ""),
                        "author": info.get("title", ""), "color": (a.colors or {}).get("stroke"),
                        "marked": marked})
    out.sort(key=lambda d: (round(d["rect"].y0), d["rect"].x0))
    return out


def _annot(page, xref: int):
    for a in page.annots():
        if a.xref == xref:
            return a
    raise EditError("That comment is no longer on the page.")


def delete_annot(eng: PdfTextEngine, pno: int, xref: int) -> dict:
    page = eng.doc[pno]
    with _unrotated(page):
        page.delete_annot(_annot(page, xref))
    eng.invalidate(pno)
    return _done()


def edit_note(eng: PdfTextEngine, pno: int, xref: int, text: str) -> dict:
    page = eng.doc[pno]
    with _unrotated(page):
        a = _annot(page, xref)
        a.set_info(content=text)
        a.update()
    eng.invalidate(pno)
    return _done()


def annot_at(eng: PdfTextEngine, pno: int, point) -> dict | None:
    """The comment under an (unrotated) page point, the smallest first."""
    p = pymupdf.Point(point)
    hits = [d for d in list_annots(eng, pno) if p in d["rect"] + (-2, -2, 2, 2)]
    return min(hits, key=lambda d: d["rect"].get_area()) if hits else None


# --------------------------------------------------------------------------
# Form fields
# --------------------------------------------------------------------------
_FIELD_TYPES = {
    pymupdf.PDF_WIDGET_TYPE_TEXT: "text", pymupdf.PDF_WIDGET_TYPE_CHECKBOX: "checkbox",
    pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON: "radio", pymupdf.PDF_WIDGET_TYPE_COMBOBOX: "combo",
    pymupdf.PDF_WIDGET_TYPE_LISTBOX: "list", pymupdf.PDF_WIDGET_TYPE_SIGNATURE: "signature",
    pymupdf.PDF_WIDGET_TYPE_BUTTON: "button",
}


def _on_state(doc, w) -> str | None:
    """The value a check box or radio button has when it is on."""
    try:
        on = w.on_state()
    except Exception:
        on = None
    if on and on is not True and on != "Off":
        return on
    try:
        typ, val = doc.xref_get_key(w.xref, "AP/N")
        if typ == "xref":
            typ, val = "dict", doc.xref_object(int(val.split()[0]), compressed=True)
        if typ == "dict":
            names = [n for n in re.findall(r"/([^\s/<>\[\]()]+)", val) if n != "Off"]
            if names:
                return names[0]
    except Exception:
        pass
    return "Yes"


def _is_on(doc, xref: int) -> bool:
    typ, val = doc.xref_get_key(xref, "AS")
    return typ == "name" and val not in ("/Off", "")


def _ap_states(doc, xref: int):
    """The appearance states a button has (other than Off), or None when it
    has no appearances of its own."""
    try:
        typ, val = doc.xref_get_key(xref, "AP/N")
        if typ == "xref":
            typ, val = "dict", doc.xref_object(int(val.split()[0]), compressed=True)
        if typ == "dict":
            return [n for n in re.findall(r"/([^\s/<>\[\]()]+)", val) if n != "Off"]
    except Exception:
        pass
    return None


def _kids(doc, parent: int) -> list:
    typ, val = doc.xref_get_key(parent, "Kids")
    if typ == "xref":
        val = doc.xref_object(int(val.split()[0]), compressed=True)
        typ = "array"
    return [int(x) for x in re.findall(r"(\d+)\s+0\s+R", val)] if typ == "array" else []


def _set_buttons(doc, xref: int, on: bool) -> bool:
    """Turn a radio button on (and the others of its group off), the way
    PDF readers do: by the states its appearances are drawn for. False when
    it has no such appearances."""
    mine = _ap_states(doc, xref)
    if not mine:
        return False
    typ, val = doc.xref_get_key(xref, "Parent")
    parent = int(val.split()[0]) if typ == "xref" else None
    group = _kids(doc, parent) if parent else [xref]
    group = [k for k in group if doc.xref_get_key(k, "Subtype")[1] == "/Widget"] or [xref]
    for k in group:
        states = _ap_states(doc, k) or []
        doc.xref_set_key(k, "AS", "/" + states[0] if (on and k == xref and states) else "/Off")
    doc.xref_set_key(parent or xref, "V", "/" + mine[0] if on else "/Off")
    return True


def fields(eng: PdfTextEngine, pno: int) -> list:
    """The page's form fields: [{"xref", "name", "type", "value", "rect"
    (unrotated), "options", "on", "readonly", "multiline"}]."""
    page = eng.doc[pno]
    out = []
    with _unrotated(page):
        for w in page.widgets():
            typ = _FIELD_TYPES.get(w.field_type, "other")
            flags = w.field_flags or 0
            d = {"xref": w.xref, "name": w.field_name or "", "type": typ, "value": w.field_value,
                 "rect": pymupdf.Rect(w.rect), "options": list(w.choice_values or []),
                 "on": None, "readonly": bool(flags & 1), "multiline": bool(flags & 4096),
                 "label": w.field_label or ""}
            if typ in ("checkbox", "radio"):
                d["on"] = _on_state(eng.doc, w)
                d["checked"] = _is_on(eng.doc, w.xref)
            out.append(d)
    return out


def field_at(eng: PdfTextEngine, pno: int, point) -> dict | None:
    p = pymupdf.Point(point)
    hits = [f for f in fields(eng, pno) if p in f["rect"] and f["type"] not in ("button", "other")]
    return min(hits, key=lambda f: f["rect"].get_area()) if hits else None


def set_field(eng: PdfTextEngine, pno: int, xref: int, value) -> dict:
    """Fill a field: text for text fields, True/False for a check box,
    True to choose a radio button, an option for a list."""
    page = eng.doc[pno]
    with _unrotated(page):
        w = page.load_widget(xref)
        if w is None:
            raise EditError("That form field is no longer on the page.")
        if (w.field_flags or 0) & 1:
            raise EditError(f"The field “{w.field_name}” is read-only.")
        typ = _FIELD_TYPES.get(w.field_type, "other")
        if typ == "text":
            w.field_value = "" if value is None else str(value)
        elif typ == "checkbox":
            w.field_value = _on_state(eng.doc, w) if value else "Off"
        elif typ == "radio":
            if _set_buttons(eng.doc, xref, bool(value)):
                eng.invalidate(pno)
                return _done()
            w.field_value = _on_state(eng.doc, w) if value else "Off"
        elif typ in ("combo", "list"):
            w.field_value = value
        else:
            raise EditError("This kind of field cannot be filled here.")
        w.update()
    eng.invalidate(pno)
    return _done()


# --------------------------------------------------------------------------
# Signatures, dates and marks (drawn into the page itself)
# --------------------------------------------------------------------------
def _view_fit(page, rect_unrot, aspect: float):
    """The largest box of `aspect` (width / height, as seen on screen)
    centred in an (unrotated) page rect: in view coordinates, plus the
    matrix that takes view points back to unrotated page points."""
    m = pymupdf.Matrix(page.rotation_matrix)
    back = pymupdf.Matrix(page.derotation_matrix)
    v = (pymupdf.Rect(rect_unrot) * m).normalize()
    w, h = v.width, v.height
    if aspect > 0 and w > 0 and h > 0:
        if w / h > aspect:
            nw = h * aspect
            v = pymupdf.Rect(v.x0 + (w - nw) / 2, v.y0, v.x0 + (w + nw) / 2, v.y1)
        else:
            nh = w / aspect
            v = pymupdf.Rect(v.x0, v.y0 + (h - nh) / 2, v.x1, v.y0 + (h + nh) / 2)
    return v, back


def _draw_polylines(page, polylines: list, color, width: float, fill_dots=()):
    """Vector strokes in unrotated page points, round ends."""
    with _unrotated(page):
        sh = page.new_shape()
        for pts in polylines:
            if len(pts) >= 2:
                sh.draw_polyline(pts)
        if any(len(p) >= 2 for p in polylines):
            sh.finish(color=color, width=width, closePath=False, lineCap=1, lineJoin=1)
        for c, r in fill_dots:
            sh.draw_circle(c, r)
            sh.finish(color=color, fill=color, width=0)
        sh.commit()


def place_signature_strokes(eng: PdfTextEngine, pno: int, rect_unrot, strokes: list, aspect: float,
                            color=INK, width: float | None = None) -> dict:
    """A drawn signature: `strokes` of points from 0..1 across and down
    (as drawn, upright), fitted into an (unrotated) page rect."""
    strokes = [s for s in strokes if s]
    if not strokes:
        raise EditError("The signature is empty: draw it first.")
    page = eng.doc[pno]
    v, back = _view_fit(page, rect_unrot, aspect)
    if width is None:
        width = max(0.6, min(3.0, v.height / 40))
    lines, dots = [], []
    for s in strokes:
        pts = [pymupdf.Point(v.x0 + x * v.width, v.y0 + y * v.height) * back for x, y in s]
        pts = [tuple(p) for p in pts]
        pts = _thin(pts, 0.2)
        if len(pts) == 1:
            dots.append((pymupdf.Point(pts[0]), width / 2))
        else:
            lines.append(pts)
    _draw_polylines(page, lines, tuple(color), width, dots)
    eng.invalidate(pno)
    return _done()


def _transparent_png(data: bytes) -> bytes:
    """A signature picture with its paper taken away: white turns
    transparent, dark stays, the colour of the ink is kept. Shrunk when
    very large."""
    pix = pymupdf.Pixmap(data)
    if pix.colorspace is None or pix.colorspace.n not in (1, 3):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    big = max(pix.width, pix.height)
    if big > 1600:
        k = 1
        while big / (1 << k) > 1600:
            k += 1
        pix.shrink(k)
    if pix.alpha:
        return pix.tobytes("png")
    gray = pymupdf.Pixmap(pymupdf.csGRAY, pix)
    # alpha: 255 for ink, 0 for paper, a ramp between (light grey -> faint)
    table = bytes(255 if g < 140 else 0 if g > 235 else int((235 - g) * 255 / 95) for g in range(256))
    alpha = gray.samples.translate(table)
    if gray.stride != gray.width:   # rows are padded: take the pixels only
        rows = [alpha[r * gray.stride:r * gray.stride + gray.width] for r in range(gray.height)]
        alpha = b"".join(rows)
    out = pymupdf.Pixmap(pix, 1)
    out.set_alpha(alpha, premultiply=False)
    return out.tobytes("png")


def place_signature_image(eng: PdfTextEngine, pno: int, rect_unrot, image: bytes,
                          keep_background: bool = False) -> dict:
    """A signature (or any) picture fitted into an (unrotated) page rect,
    upright on the screen."""
    try:
        png = image if keep_background else _transparent_png(image)
        pix = pymupdf.Pixmap(png)
    except Exception as e:
        raise EditError(f"That picture could not be read: {e}") from e
    page = eng.doc[pno]
    v, back = _view_fit(page, rect_unrot, pix.width / max(pix.height, 1))
    unrot = (v * back).normalize()
    rot = page.rotation
    with _unrotated(page):
        page.insert_image(unrot, stream=png, rotate=rot)
    eng.invalidate(pno)
    return _done()


def add_mark(eng: PdfTextEngine, pno: int, point, kind: str = "tick", size: float = 12.0,
             color=(0, 0, 0)) -> dict:
    """A tick, cross or dot centred on an (unrotated) page point, upright
    on the screen."""
    page = eng.doc[pno]
    m = pymupdf.Matrix(page.rotation_matrix)
    back = pymupdf.Matrix(page.derotation_matrix)
    c = pymupdf.Point(point) * m          # in view coordinates
    s = float(size)

    def up(x, y):
        return tuple(pymupdf.Point(c.x + x * s, c.y + y * s) * back)

    if kind == "tick":
        _draw_polylines(page, [[up(-0.4, 0.0), up(-0.1, 0.3), up(0.45, -0.35)]], tuple(color), 0.12 * s)
    elif kind == "cross":
        _draw_polylines(page, [[up(-0.35, -0.35), up(0.35, 0.35)], [up(-0.35, 0.35), up(0.35, -0.35)]],
                        tuple(color), 0.12 * s)
    elif kind == "dot":
        _draw_polylines(page, [], tuple(color), 0, [(pymupdf.Point(up(0, 0)), 0.18 * s)])
    else:
        raise EditError(f"Unknown mark: {kind}")
    eng.invalidate(pno)
    return _done()


# --------------------------------------------------------------------------
# Crop, redact, pictures and shapes
# --------------------------------------------------------------------------
SHAPES = ("rect", "ellipse", "line", "arrow")
MIN_BOX = 4.0      # points: a smaller box is taken for a click


def _box(page, rect_unrot) -> pymupdf.Rect:
    r = pymupdf.Rect(rect_unrot).normalize() & page.rect
    if r.is_empty or r.width < MIN_BOX or r.height < MIN_BOX:
        raise EditError("Drag a larger box on the page.")
    return r


def crop_pages(eng: PdfTextEngine, pages, rect_unrot) -> dict:
    """Show only an (unrotated) rectangle of each page: the crop box. What
    is outside stays in the file, hidden; taking the crop off (undo, or
    `uncrop_pages`) shows it again."""
    sel = _pages(eng, pages)
    first = eng.doc[sel[0]]
    with _unrotated(first):
        want = _box(first, rect_unrot)
    done = []
    for pno in sel:
        page = eng.doc[pno]
        with _unrotated(page):
            r = want & page.rect
            if r.is_empty or r.width < MIN_BOX or r.height < MIN_BOX:
                continue
            # set_cropbox takes media box coordinates; page coordinates start
            # at the crop box's corner
            cb = page.cropbox
            page.set_cropbox(pymupdf.Rect(r.x0 + cb.x0, r.y0 + cb.y0, r.x1 + cb.x0, r.y1 + cb.y0))
        done.append(pno)
    if not done:
        raise EditError("The box is outside the selected pages.")
    pages_changed(eng)
    return _done(pages=done)


def uncrop_pages(eng: PdfTextEngine, pages) -> dict:
    """Show the whole of each page again."""
    sel = _pages(eng, pages)
    done = []
    for pno in sel:
        page = eng.doc[pno]
        if page.cropbox != page.mediabox:
            page.set_cropbox(page.mediabox)
            done.append(pno)
    if not done:
        raise EditError("The selected pages are not cropped.")
    pages_changed(eng)
    return _done(pages=done)


def redact_area(eng: PdfTextEngine, pno: int, rect_unrot, fill=(0, 0, 0)) -> dict:
    """Black out an (unrotated) rectangle for good: the text, pictures and
    drawings under it are taken out of the file, not only covered."""
    page = eng.doc[pno]
    with _unrotated(page):
        r = _box(page, rect_unrot)
        page.add_redact_annot(r, fill=tuple(fill) if fill else None, cross_out=False)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                              text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    eng.fonts.reset(eng.doc)
    eng.invalidate(pno)
    return _done()


def insert_image(eng: PdfTextEngine, pno: int, rect_unrot, path: str) -> dict:
    """A picture from a file, fitted (keeping its shape) into an
    (unrotated) page rect, upright on the screen."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        pix = pymupdf.Pixmap(data)
    except Exception as e:
        raise EditError(f"That picture could not be read: {e}") from e
    page = eng.doc[pno]
    with _unrotated(page):
        _box(page, rect_unrot)
    v, back = _view_fit(page, rect_unrot, pix.width / max(pix.height, 1))
    unrot = (v * back).normalize()
    with _unrotated(page):
        page.insert_image(unrot, stream=data, rotate=page.rotation)
    eng.invalidate(pno)
    return _done()


def add_shape(eng: PdfTextEngine, pno: int, kind: str, a, b, color=(0.85, 0.1, 0.1),
              width: float = 1.5, fill=None) -> dict:
    """A rectangle, ellipse, line or arrow from (unrotated) point `a` to
    `b`, as a comment: other PDF readers show, move and remove it."""
    if kind not in SHAPES:
        raise EditError(f"Unknown shape: {kind}")
    a, b = pymupdf.Point(a), pymupdf.Point(b)
    if abs(a - b) < MIN_BOX:
        raise EditError("Drag on the page to draw the shape.")
    page = eng.doc[pno]
    with _unrotated(page):
        if kind in ("line", "arrow"):
            annot = page.add_line_annot(a, b)
            if kind == "arrow":
                annot.set_line_ends(pymupdf.PDF_ANNOT_LE_NONE, pymupdf.PDF_ANNOT_LE_OPEN_ARROW)
        else:
            r = pymupdf.Rect(a, b).normalize()
            if r.width < 1 or r.height < 1:
                raise EditError("Drag a larger box on the page.")
            make = page.add_rect_annot if kind == "rect" else page.add_circle_annot
            annot = make(r)
        annot.set_colors(stroke=tuple(color), fill=tuple(fill) if fill else None)
        annot.set_border(width=width)
        annot.set_info(title=_author())
        annot.update()
        xref = annot.xref
    eng.invalidate(pno)
    return _done(xref=xref)
