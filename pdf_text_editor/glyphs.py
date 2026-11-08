"""Reading Arabic words back from the glyphs a PDF draws.

Word writes Arabic text in a way PDF readers (MuPDF included) often read
back wrongly. With fonts that build letters from a dotless shape plus
separate dots (Calibri, for example), the PDF's map from glyphs to text is
simply wrong for many shapes: "اقتراح" reads "اقير اح". Each glyph gets the
text of the first word it appeared in.

When the PDF's font is a subset of an installed font, the glyph numbers are
those of the installed font. Shaping text with the installed font (through
MuPDF's HarfBuzz) then gives the very glyphs Word wrote, so the true text of
a word is the text whose shapes match the PDF's glyphs exactly. A table of
the shapes of every letter and letter pair, in every joining context, gives
the candidates; shaping the result again confirms it.
"""
from __future__ import annotations

import html
import itertools
import os
import unicodedata
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher

import pymupdf
from pymupdf import mupdf

ZWJ = "‍"
# the text of a dot or other mark a font builds letters with: invisible, and
# letters join across it (combining grapheme joiner)
MARK = "͏"
LETTERS = [chr(c) for c in range(0x0621, 0x063B)] + [chr(c) for c in range(0x0640, 0x064B)]
HARAKAT = [chr(c) for c in range(0x064B, 0x0653)] + ["ٰ"]
_RIGHT_JOINING = set("آأؤإاةدذرزو")
_NON_JOINING = set("ء")
_JOIN_CAUSING = set("ـ")
_SPECIAL = ["الله", "لله"]  # ligatures of more than two letters


def joins_next(c: str) -> bool:
    """The letter connects to the letter after it."""
    return c in LETTERS and c not in _RIGHT_JOINING and c not in _NON_JOINING


def joins_prev(c: str) -> bool:
    """The letter connects to the letter before it (if that one allows)."""
    return c in LETTERS and c not in _NON_JOINING


def is_letter(c: str) -> bool:
    return c in LETTERS or c in HARAKAT


def plain(text: str) -> str:
    """Arabic presentation forms (pre-shaped letters) as plain letters."""
    if any(0xFB50 <= ord(c) <= 0xFDFF or 0xFE70 <= ord(c) <= 0xFEFE for c in text):
        return unicodedata.normalize("NFKC", text)
    return text


def clusters(glyphs: list, eps: float) -> tuple:
    """Glyphs (gid, x0, x1) of one word as clusters in reading order (right
    to left): each glyph that advances the pen, with the zero-width marks
    (dots, vowel signs) that sit on it. Marks are matched to their glyph by
    position, as programs list them in different orders."""
    bases = sorted((g for g in glyphs if g[2] - g[1] > eps), key=lambda g: -(g[1] + g[2]))
    if not bases:
        return ()
    owned: list = [[] for _ in bases]
    for gid, x, _ in (g for g in glyphs if g[2] - g[1] <= eps):
        best = min(range(len(bases)), key=lambda i: (
            not (bases[i][1] - eps <= x <= bases[i][2] + eps), abs(x - (bases[i][1] + bases[i][2]) / 2)))
        owned[best].append(gid)
    return tuple((b[0], tuple(sorted(o))) for b, o in zip(bases, owned))


@dataclass
class _Unit:
    text: str
    shapes: tuple   # clusters
    cin: bool       # shaped as joined to the letter before it
    cout: bool      # shaped as joined to the letter after it


class Shaper:
    """Shapes text with an installed font and reads back the glyph ids."""

    SIZE = 40.0

    def __init__(self, path: str):
        self.path = path
        font = pymupdf.Font(fontfile=path)
        self.space = font.has_glyph(32)
        self._table: dict | None = None
        self._alt: dict = {}
        self.harakat: dict = {}   # glyph id -> vowel sign
        self.known: dict = {}     # clusters of a word -> [(text, clusters)] or None

    def shape(self, texts: list) -> list:
        """Clusters of each text (right-to-left), or None where unreadable."""
        out: list = []
        for k in range(0, len(texts), 150):
            out += self._shape(texts[k:k + 150])
        return out

    def _shape(self, chunk: list) -> list:
        fdir, fname = os.path.split(self.path)
        s = self.SIZE
        css = (f"@font-face {{font-family: fx; src: url({fname});}} * {{margin: 0; padding: 0;}} "
               f"p {{font-family: fx; font-size: {s}px; line-height: {2 * s}px; white-space: nowrap;}}")
        longest = max(len(t) for t in chunk)
        doc = pymupdf.open()
        page = doc.new_page(width=s * (longest + 8), height=4 * s * (len(chunk) + 2))
        body = "".join(f'<p dir="rtl">{html.escape(t)}</p>' for t in chunk)
        try:
            spare, _ = page.insert_htmlbox(page.rect, body, css=css, archive=pymupdf.Archive(fdir),
                                           scale_low=1)
            trace = page.get_texttrace() if spare >= 0 else []
        except Exception:
            trace = []
        glyphs = [(gid, o[1], b[0], b[2]) for sp in trace for _, gid, o, b in sp["chars"]
                  if gid >= 0 and gid != self.space]
        # one row per paragraph; the font may raise or lower a letter a little,
        # and marks sit above or below their row's baseline
        rows_y: list = []
        for y in sorted(y for _, y, x0, x1 in glyphs if x1 - x0 > 0.01 * s):
            if rows_y and y - rows_y[-1][-1] < s:
                rows_y[-1].append(y)
            else:
                rows_y.append([y])
        baselines = [max(Counter(ys).items(), key=lambda kv: kv[1])[0] for ys in rows_y]
        if len(baselines) != len(chunk):
            if len(chunk) == 1:
                return [None]
            half = len(chunk) // 2  # find the text that cannot be read
            return self._shape(chunk[:half]) + self._shape(chunk[half:])
        rows: list = [[] for _ in baselines]
        for gid, y, x0, x1 in glyphs:
            rows[min(range(len(baselines)), key=lambda i: abs(baselines[i] - y))].append((gid, x0, x1))
        return [clusters(r, 0.01 * s) for r in rows]

    # ---- table of letter shapes -------------------------------------------
    def _build(self):
        ctx = [(i, o) for i in (False, True) for o in (False, True)]

        def wrap(t, i, o):
            return (ZWJ if i else "") + t + (ZWJ if o else "")
        singles = [(a, i, o) for a in LETTERS for i, o in ctx]
        pairs = [(a + b, i, o) for a in LETTERS for b in LETTERS for i, o in ctx]
        special = [(t, i, o) for t in _SPECIAL for i, o in ctx]
        signs = HARAKAT + ["ّ" + h for h in HARAKAT[:6]]
        marks = [(c + h, False, False) for c in "ـبلا" for h in signs]
        items = singles + pairs + special + marks
        shapes = self.shape([wrap(t, i, o) for t, i, o in items])
        got = {it: sh for it, sh in zip(items, shapes)}
        units = []
        for t, i, o in singles + special:
            if got[(t, i, o)]:
                units.append(_Unit(t, got[(t, i, o)], i, o))
        for t, i, o in pairs:
            a, b = t
            sa, sb = got.get((a, i, joins_prev(b))), got.get((b, joins_next(a), o))
            if got[(t, i, o)] and (sa is None or sb is None or got[(t, i, o)] != sa + sb):
                units.append(_Unit(t, got[(t, i, o)], i, o))
        for c in "ـبلا":
            base = got.get((c, False, False))
            for h in signs:
                sh = got.get((c + h, False, False))
                if base and sh and len(sh) == len(base):
                    new = set(sum((m for _, m in sh), ())) - set(sum((m for _, m in base), ()))
                    if len(new) == 1:
                        self.harakat.setdefault(new.pop(), h)
        table: dict = {}
        for u in units:
            table.setdefault(u.shapes[0], []).append(u)
        self._table = table
        # what each glyph (with its dots) stands for, most often seen first
        seen: dict = {}
        for (t, i, o), sh in got.items():
            if not sh or (t, i, o) in marks:
                continue
            parts = list(t) if len(sh) == len(t) else [t] if len(sh) == 1 else []
            for cl, part in zip(sh, parts):
                seen.setdefault(cl, Counter())[part] += 1
        self._alt = {cl: [t for t, _ in c.most_common()] for cl, c in seen.items()}

    def _split(self, word: tuple) -> tuple:
        """The word's clusters without vowel signs, and the signs of each."""
        signs = ["".join(sorted((self.harakat[m] for m in marks if m in self.harakat),
                                key=lambda h: h[0] != "ّ")) for _, marks in word]
        bare = tuple((g, tuple(m for m in marks if m not in self.harakat)) for g, marks in word)
        return bare, signs

    def _decode(self, bare: tuple) -> list:
        """Spellings whose shapes are the word's clusters by the table of
        letters and letter pairs, as [(letters, n clusters)]."""
        table = self._table
        n = len(bare)
        found: list = []
        dead: set = set()

        def walk(i, after_joining, prev_out, acc):
            if len(found) >= 32:
                return
            if i == n:
                if not prev_out:
                    found.append(list(acc))
                return
            key = (i, after_joining, prev_out)
            if key in dead:
                return
            before = len(found)
            for u in table.get(bare[i], ()):
                k = len(u.shapes)
                if u.cin != after_joining or (prev_out is not None and prev_out != joins_prev(u.text[0])):
                    continue
                if bare[i:i + k] != u.shapes:
                    continue
                acc.append((u.text, k))
                walk(i + k, joins_next(u.text[-1]), u.cout, acc)
                acc.pop()
            if len(found) == before:
                dead.add(key)
        walk(0, False, None, [])
        return found

    def _variants(self, bare: tuple, hints: list, limit: int = 48) -> list:
        """Spellings that keep the PDF's text of most clusters and change the
        others to what their glyphs are known to stand for."""
        opts = []
        for cl, hint in zip(bare, hints):
            o = [hint] if hint else []
            o += [t for t in self._alt.get(cl, ()) if t != hint][:5]
            if not o:
                return []
            opts.append(o)
        out: list = []
        for d in range(4):
            for pos in itertools.combinations(range(len(opts)), d):
                choice = [o[1:] if k in pos else o[:1] for k, o in enumerate(opts)]
                for combo in itertools.product(*choice):
                    out.append([(t, 1) for t in combo])
                    if len(out) >= limit:
                        return out
        return out

    def read(self, words: list) -> list:
        """The text of each word [(clusters, [the PDF's text of each
        cluster])], as [(text, n clusters)], or None when no spelling gives
        exactly the word's glyphs."""
        todo: dict = {}
        for word, hints in words:
            if word not in self.known:
                todo.setdefault(word, hints)
        if todo:
            # the PDF's own text is usually right: confirm it first
            order = list(todo)
            for w, sh in zip(order, self.shape(["".join(todo[w]) for w in order])):
                if sh == w and all(todo[w]):
                    self.known[w] = [(t, 1) for t in todo[w]]
            rest = [w for w in order if w not in self.known]
            if rest and self._table is None:
                self._build()
            flat = []
            for w in rest:
                bare, signs = self._split(w)
                hints = ["".join(c for c in plain(h) if c in LETTERS) for h in todo[w]]
                hint = "".join(hints)
                cands = self._variants(bare, hints) + self._decode(bare)
                cands.sort(key=lambda segs: -SequenceMatcher(
                    None, "".join(t for t, _ in segs), hint, autojunk=False).ratio())
                for segs in cands:
                    out, i = [], 0
                    for t, k in segs:
                        out.append((t + "".join(signs[i:i + k]), k))
                        i += k
                    flat.append((w, out))
            shapes = self.shape(["".join(t for t, _ in segs) for _, segs in flat]) if flat else []
            for (w, segs), sh in zip(flat, shapes):
                if sh == w and w not in self.known:
                    self.known[w] = segs
            for w in rest:
                self.known.setdefault(w, None)
        return [self.known[w] for w, _ in words]


_shapers: dict = {}


def shaper(path: str) -> Shaper | None:
    if path not in _shapers:
        try:
            _shapers[path] = Shaper(path)
        except Exception:
            _shapers[path] = None
    return _shapers[path]


def glyph_texts(path: str, text: str) -> dict:
    """The letters each glyph stands for when the installed font at `path`
    draws the Arabic words of `text`: {glyph id: letters}. The shapes a
    letter takes inside a word, and ligatures of letters, are glyphs the font
    reaches only through its shaping rules, so a font's map from glyphs to
    text written from its character map leaves them out. Dots and other
    marks a letter is built with stand for no letter of their own and get
    MARK: left out, readers would show the glyph's number as a character.
    A vowel sign's glyph, which may also differ with its letter, gets the sign."""
    sh = shaper(path)
    bare = "".join(c if c in LETTERS else " " for c in text if c not in HARAKAT)
    words = list(dict.fromkeys(bare.split()))
    if sh is None or not words:
        return {}

    def tail(w, i):  # the letters from i on, joined to the one before as in w
        return (ZWJ if i > 0 and joins_next(w[i - 1]) and joins_prev(w[i]) else "") + w[i:]
    whole = dict(zip(words, sh.shape(words)))
    # A letter's shape depends on its neighbours, so the word is the unit.
    # With fewer glyphs than letters some are ligatures: the glyphs of each
    # tail of the word tell which glyph each letter is part of.
    lig = [w for w in words if whole[w] and len(whole[w]) != len(w)]
    tails = list(dict.fromkeys(tail(w, i) for w in lig for i in range(1, len(w))))
    got = dict(zip(tails, sh.shape(tails)))
    out: dict = {}
    # the word with the vowel signs of one letter only: the one mark they add
    # is their glyph (a shadda with its vowel may be a single glyph)
    jobs = []
    for v in dict.fromkeys("".join(c if c in LETTERS or c in HARAKAT else " " for c in text).split()):
        parts: list = []
        for c in v:
            if c not in HARAKAT:
                parts.append([c, ""])
            elif parts:
                parts[-1][1] += c
        w = "".join(c for c, _ in parts)
        for i, (_, s) in enumerate(parts):
            for one in ([s] + (list(s) if len(s) > 1 else [])) if s else []:
                jobs.append((w, "".join(c + (one if j == i else "") for j, (c, _) in enumerate(parts)), one))
    for (w, _, s), cl in zip(jobs, sh.shape([v for _, v, _ in jobs])):
        base = whole.get(w)
        if base and cl and [b for b, _ in cl] == [b for b, _ in base]:
            new = Counter(m for _, ms in cl for m in ms) - Counter(m for _, ms in base for m in ms)
            if sum(new.values()) == 1:
                out.setdefault(next(iter(new)), s)
    for w in words:
        cl = whole[w]
        if not cl:
            continue
        for _, marks in cl:
            for m in marks:
                out.setdefault(m, MARK)
        n = len(cl)
        if n == len(w):
            at = list(range(n))
        else:
            at, k = [0], 0
            for i in range(1, len(w)):
                rest = got[tail(w, i)]
                k = min(max(n - len(rest), k), n - 1) if rest else k
                at.append(k)
            if at[-1] != n - 1 or len(set(at)) != n:
                continue
        for k, (b, _) in enumerate(cl):
            out.setdefault(b, "".join(c for c, a in zip(w, at) if a == k))
    return out


# --------------------------------------------------------------------------
# The glyphs of a line, in reading order
# --------------------------------------------------------------------------
@dataclass
class G:
    """A glyph drawn on the page."""
    text: str       # its text in the PDF (several characters for ligatures)
    gid: int
    x0: float       # advance box along the baseline
    x1: float
    y: float        # baseline
    y0: float
    y1: float
    font: str
    size: float
    stretch: bool = False  # a tatweel that only lengthens a joint (justification)
    seq: int = 0  # its place in the order the page draws its glyphs
    ink: tuple | None = None  # x0, x1 of what a mark draws (it has no advance)

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def centre(self) -> tuple:
        """Where content filters see the glyph."""
        return ((self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2)


def _ink_finder(page):
    """ink(font name, gid): the x0, x1 of the glyph's outline in ems, from
    the fonts the page embeds under that name (several subsets may share
    it), or None when they lack the glyph or do not agree."""
    fonts = None
    cache: dict = {}

    def ink(name, gid):
        nonlocal fonts
        if fonts is None:
            fonts = {}
            for f in page.get_fonts(full=True):
                try:
                    buf = page.parent.extract_font(f[0])[3]
                    if buf:
                        fonts.setdefault(f[3].split("+")[-1], []).append(pymupdf.Font(fontbuffer=buf))
                except Exception:
                    pass
        if (name, gid) not in cache:
            found = set()
            for font in fonts.get(name, ()):
                try:
                    path = mupdf.fz_outline_glyph(font.this, gid, mupdf.FzMatrix())
                    if not path.m_internal:
                        continue
                    r = mupdf.ll_fz_bound_path(path.m_internal, None, mupdf.FzMatrix().internal())
                except Exception:
                    continue
                if r.x0 < r.x1:
                    found.add((round(r.x0, 2), round(r.x1, 2)))
            cache[name, gid] = found.pop() if len(found) == 1 else None
        return cache[name, gid]

    return ink


def page_glyphs(page) -> dict:
    """Glyphs drawn on the page, by origin in quarter points."""
    index: dict = {}
    seq = itertools.count()
    ink = _ink_finder(page)
    for sp in page.get_texttrace():
        last = None
        level = abs(sp["dir"][1]) < 1e-3 and sp["dir"][0] > 0
        for u, gid, o, b in sp["chars"]:
            if gid < 0 and last is not None:
                last.text += chr(u)  # more text for the glyph before
                continue
            last = G(chr(u), gid, b[0], b[2], o[1], b[1], b[3], sp["font"], sp["size"], seq=next(seq))
            if level and b[2] - b[0] <= 0.01 * sp["size"]:
                em = ink(sp["font"], gid)
                if em:
                    last.ink = (o[0] + em[0] * sp["size"], o[0] + em[1] * sp["size"])
            index.setdefault((round(o[0] * 4), round(o[1] * 4)), []).append(last)
    return index


@dataclass
class Item:
    """A glyph that advances the pen, with the marks drawn on it, or a gap
    that reads as a space (base None)."""
    base: G | None
    marks: list
    x0: float
    x1: float
    level: int = 0

    @property
    def text(self) -> str:
        return " " if self.base is None else plain(self.base.text)

    @property
    def arabic(self) -> bool:
        t = self.text
        return bool(t) and all(is_letter(c) for c in t)


def _kind(text: str) -> str:
    for c in text:
        b = unicodedata.bidirectional(c)
        if b in ("R", "AL"):
            return "R"
        if b == "L":
            return "L"
        if b in ("EN", "AN"):
            return "N"
    return ""


def _right_first(row: list, kinds: list, i: int) -> bool:
    """Whether the page draws the number right of row[i] before the one on
    its left, each with its digits from left to right: the numbers then read
    from right to left (Word lays out 2026-2027 so in right-to-left text)."""
    def digits(j, step):
        seqs = []
        while 0 <= j < len(row) and kinds[j] == "N" and row[j].base is not None:
            seqs.append(row[j].base.seq)
            j += step
        return seqs

    left, right = digits(i - 1, -1)[::-1], digits(i + 1, 1)
    forward = all(a < b for seqs in (left, right) for a, b in zip(seqs, seqs[1:]))
    return bool(left and right) and forward and min(right) < min(left)


def reading_order(glyphs: list, size: float) -> list:
    """The glyphs of one horizontal line as Items in reading order: right to
    left for right-to-left text, with numbers and left-to-right words kept
    left to right (a simple form of the Unicode bidi algorithm)."""
    eps = 0.01 * size
    bases = sorted((g for g in glyphs if g.width > eps), key=lambda g: g.x0 + g.x1)
    # a space drawn over letters is no gap between words (Word hangs the
    # spaces that end a line so): it reads at the end of the line
    ink = [g for g in bases if not g.text.isspace()]
    hung = {id(g): g for g in bases if g.text.isspace()
            and any(min(g.x1, h.x1) - max(g.x0, h.x0) > 0.5 * g.width for h in ink)}
    if ink:
        bases = [g for g in bases if id(g) not in hung]
    else:
        hung = {}
    if not bases:
        return []
    items = [Item(g, [], g.x0, g.x1) for g in bases]
    for m in (g for g in glyphs if g.width <= eps):
        x = (m.ink[0] + m.ink[1]) / 2 if m.ink else m.x0
        best = min(items, key=lambda it: (not (it.x0 - eps <= x <= it.x1 + eps), abs(x - (it.x0 + it.x1) / 2)))
        best.marks.append(m)
    # gaps between words that have no space glyph
    row = [items[0]]
    for a, b in zip(items, items[1:]):
        if b.x0 - a.x1 > 0.15 * size and not a.text.isspace() and not b.text.isspace():
            row.append(Item(None, [], a.x1, b.x0))
        row.append(b)
    kinds = [_kind(it.text) for it in row]
    rtl = kinds.count("R") >= kinds.count("L")
    letters = [(i, k) for i, k in enumerate(kinds) if k in ("R", "L")]
    for i, k in enumerate(kinds):
        if k == "R":
            row[i].level = 1
        elif k == "L" or (k == "N" and rtl):
            row[i].level = 2 if rtl else 0
        elif k == "N":
            # a number inside right-to-left words of left-to-right text
            near = [kk for j, kk in letters if j < i][-1:] + [kk for j, kk in letters if j > i][:1]
            row[i].level = 2 if near and all(kk == "R" for kk in near) else 0
    # spaces and punctuation take the direction of the text on both sides
    placed = [i for i, k in enumerate(kinds) if k]
    for i, k in enumerate(kinds):
        if not k:
            near = [j for j in placed if j < i][-1:] + [j for j in placed if j > i][:1]
            ks = [row[j].level for j in near]
            if rtl:
                inside = len(ks) == 2 and min(ks) == 2
                if inside and all(kinds[j] == "N" for j in near):
                    # between two numbers only a separator of one number
                    # (11/10/2026, 10:30) reads with them, not a dash or a space
                    inside = (near == [i - 1, i + 1] and unicodedata.bidirectional(row[i].text[:1]) in ("ES", "CS")
                              and not _right_first(row, kinds, i))
                row[i].level = 2 if inside else 1
            else:
                row[i].level = 1 if len(ks) == 2 and min(ks) >= 1 else 0
    levels = [it.level for it in row]
    order = list(range(len(row)))
    for lvl in range(max(levels), 0, -1):
        i = 0
        while i < len(order):
            if row[order[i]].level >= lvl:
                j = i
                while j < len(order) and row[order[j]].level >= lvl:
                    j += 1
                order[i:j] = order[i:j][::-1]
                i = j
            else:
                i += 1
    items = [row[i] for i in order]
    if hung:
        edge = min(it.x0 for it in items) if rtl else max(it.x1 for it in items)
        items += [Item(g, [], edge, edge) for g in hung.values()]
    return items


def installed_matches(font, glyphs: list) -> bool:
    """The PDF's font has the same glyph numbers and widths as the
    installed `font` (it is a subset of it)."""
    n = ok = 0
    for g in glyphs:
        if g.gid <= 0:
            continue
        n += 1
        try:
            adv = mupdf.fz_advance_glyph(font.this, g.gid, 0) * g.size
        except Exception:
            continue
        ok += abs(adv - g.width) <= 0.02 * g.size
        if n >= 200:
            break
    return n > 0 and ok >= 0.95 * n
