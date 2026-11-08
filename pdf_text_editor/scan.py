"""Text recognition (OCR) for scanned pages.

A scanned page is a picture: its words are not text that can be changed.
This module reads them with the text recognition built into Windows 10 and 11
(Windows.Media.Ocr, driven through PowerShell, so nothing has to be installed)
and writes what it read onto the page as invisible text, the same layer a
scanner's OCR adds. The engine edits such text by painting over the scanned
words in the paper colour and drawing the new words in a matching font.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unicodedata
from dataclasses import dataclass

import pymupdf

from .engine import FontManager, _unrotated, fix_to_unicode, is_rtl_char, load_font, system_fonts

_CREATE_NO_WINDOW = 0x08000000
DPI = 300
_MAX_PIXELS = 9900  # Windows OCR refuses images larger than 10000 pixels

# Runs inside "powershell -Command -". The job (a JSON file named by
# PTE_OCR_JOB) says what to do; the answer is written as JSON to job.out.
# One line "page" is printed after each page, for progress. PowerShell runs
# a block read from standard input only once a blank line follows it.
_SCRIPT = r"""& {
$ErrorActionPreference = 'Stop'
$job = [IO.File]::ReadAllText($env:PTE_OCR_JOB, [Text.Encoding]::UTF8) | ConvertFrom-Json
function Save($obj) {
    $json = ConvertTo-Json -InputObject $obj -Depth 8 -Compress
    [IO.File]::WriteAllText($job.out, $json, (New-Object Text.UTF8Encoding $false))
}
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
    $null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
    if ($job.mode -eq 'langs') {
        $langs = @()
        foreach ($l in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) {
            $langs += ,@($l.LanguageTag, $l.DisplayName)
        }
        $default = ''
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
        if ($null -ne $engine) { $default = $engine.RecognizerLanguage.LanguageTag }
        Save @{ langs = $langs; default = $default }
        return
    }
    $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
    function Await($op, [Type]$type) {
        $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
        $t.Wait(-1) | Out-Null
        $t.Result
    }
    $engines = @()
    foreach ($tag in $job.langs) {
        $e = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($tag))
        if ($null -ne $e) { $engines += ,@($tag, $e) }
    }
    if ($engines.Count -eq 0) { throw 'Windows has no text recognition for the chosen language.' }
    $pages = @()
    foreach ($path in $job.images) {
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $page = @{}
        foreach ($pair in $engines) {
            $result = Await ($pair[1].RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            $lines = @()
            foreach ($line in $result.Lines) {
                $words = @()
                foreach ($w in $line.Words) {
                    $r = $w.BoundingRect
                    $words += ,@($w.Text, $r.X, $r.Y, $r.Width, $r.Height)
                }
                $lines += ,@{ words = $words }
            }
            $page[$pair[0]] = @{ angle = $result.TextAngle; lines = $lines }
        }
        $pages += ,$page
        $bitmap.Dispose()
        $stream.Dispose()
        [Console]::Out.WriteLine('page')
        [Console]::Out.Flush()
    }
    Save @{ pages = $pages }
} catch {
    Save @{ error = $_.Exception.Message }
}
}

"""


class OcrError(Exception):
    pass


class OcrCancelled(OcrError):
    pass


def _powershell() -> str:
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                       "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return exe if os.path.exists(exe) else "powershell"


def _rows(value) -> list:
    """PowerShell writes a one-item list as the item itself: undo that."""
    if value is None:
        return []
    if isinstance(value, dict) or (value and not isinstance(value[0], (list, dict))):
        return [value]
    return list(value)


class _Run:
    """One PowerShell process. cancel() may be called from any thread."""

    def __init__(self):
        self._proc = None
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def __call__(self, job: dict, workdir: str, on_page=None) -> dict:
        out = os.path.join(workdir, "ocr-out.json")
        path = os.path.join(workdir, "ocr-job.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(dict(job, out=out), f)
        env = dict(os.environ, PTE_OCR_JOB=path)
        if self.cancelled:
            raise OcrCancelled()
        try:
            self._proc = proc = subprocess.Popen(
                [_powershell(), "-NoProfile", "-NonInteractive", "-Command", "-"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", env=env, creationflags=_CREATE_NO_WINDOW)
        except OSError as e:
            raise OcrError(f"Windows PowerShell could not be started ({e}).") from e
        try:
            proc.stdin.write(_SCRIPT)
            proc.stdin.close()
        except OSError:
            pass
        other = []
        for line in proc.stdout:
            if line.strip() == "page":
                if on_page:
                    on_page()
            elif line.strip():
                other.append(line.strip())
        proc.wait()
        if self.cancelled:
            raise OcrCancelled()
        try:
            with open(out, encoding="utf-8-sig") as f:
                result = json.load(f)
        except (OSError, ValueError):
            detail = " ".join(other)[-300:]
            raise OcrError("Text recognition did not finish." + (f"\n\n{detail}" if detail else ""))
        if result.get("error"):
            raise OcrError(f"Text recognition failed: {result['error']}")
        return result


# --------------------------------------------------------------------------
# Languages and scripts
# --------------------------------------------------------------------------
_languages = None

_LANG_SCRIPT = {
    "ar": "Arab", "fa": "Arab", "ur": "Arab", "ps": "Arab", "ug": "Arab", "ckb": "Arab",
    "he": "Hebr", "yi": "Hebr",
    "ru": "Cyrl", "uk": "Cyrl", "bg": "Cyrl", "be": "Cyrl", "mk": "Cyrl", "sr": "Cyrl",
    "kk": "Cyrl", "ky": "Cyrl", "mn": "Cyrl", "tg": "Cyrl", "tt": "Cyrl",
    "el": "Grek",
    "zh": "CJK", "ja": "CJK", "ko": "CJK",
}


def ocr_languages() -> tuple:
    """The recognition languages installed in Windows: ([(tag, name)], default tag)."""
    global _languages
    if _languages is None:
        workdir = tempfile.mkdtemp(prefix="pte-ocr-")
        try:
            result = _Run()({"mode": "langs"}, workdir)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        langs = [(str(row[0]), str(row[1])) for row in _rows(result.get("langs")) if len(row) >= 2]
        if not langs:
            raise OcrError("Windows has no text recognition languages installed. Add one in "
                           "Settings > Time & language > Language & region (a language with "
                           "\u201cOptical character recognition\u201d).")
        _languages = (langs, str(result.get("default") or ""))
    return _languages


def language_script(tag: str) -> str:
    t = tag.lower()
    if "-cyrl" in t:
        return "Cyrl"
    if "-latn" in t:
        return "Latn"
    return _LANG_SCRIPT.get(t.split("-")[0], "Latn")


def auto_languages(langs: list, default: str) -> list:
    """The default language, plus one installed language for every other script."""
    tags = [t for t, _ in langs]
    first = default if default in tags else tags[0]
    chosen, scripts = [first], {language_script(first)}
    for tag in sorted(tags, key=lambda t: not t.lower().startswith("en-")):
        script = language_script(tag)
        if script not in scripts:
            chosen.append(tag)
            scripts.add(script)
    return chosen


def _char_script(c: str) -> str | None:
    o = ord(c)
    if is_rtl_char(c):
        return "Hebr" if 0x0590 <= o <= 0x05FF or 0xFB1D <= o <= 0xFB4F else "Arab"
    if not c.isalpha():
        return None
    if 0x0370 <= o <= 0x03FF or 0x1F00 <= o <= 0x1FFF:
        return "Grek"
    if 0x0400 <= o <= 0x052F:
        return "Cyrl"
    if o >= 0x2E80 and not 0xFB00 <= o <= 0xFB06 and not 0xFF21 <= o <= 0xFF5A:
        return "CJK"
    return "Latn"


def _reads_rtl(c: str) -> bool:
    """MuPDF reads Hebrew and Arabic script right to left, digits included."""
    o = ord(c)
    return is_rtl_char(c) or 0x0590 <= o <= 0x08FF or 0xFB1D <= o <= 0xFDFF or 0xFE70 <= o <= 0xFEFF


def _bidi(word: str) -> str:
    if any(is_rtl_char(c) for c in word):
        return "R"
    if any(unicodedata.bidirectional(c) == "L" for c in word):
        return "L"
    return "N"


# --------------------------------------------------------------------------
# Pages
# --------------------------------------------------------------------------
def scanned_pages(doc: pymupdf.Document, pages=None) -> list:
    """Pages (of all pages, or of the ones given) that show images but have no text at all."""
    found = []
    for pno in range(len(doc)) if pages is None else pages:
        page = doc[pno]
        if page.get_images(full=True) and not page.get_text("text").strip():
            found.append(pno)
    return found


def render_page(page: pymupdf.Page, path: str, quarter: int = 0) -> dict:
    """Save the page as it is shown, turned clockwise by quarter * 90 degrees,
    in grey at OCR resolution. "inv" maps image pixels to unrotated page points."""
    rect = page.rect
    zoom = min(DPI / 72, _MAX_PIXELS / max(rect.width, rect.height, 1))
    m = pymupdf.Matrix(zoom, zoom).prerotate(90 * quarter)
    pix = page.get_pixmap(matrix=m, colorspace=pymupdf.csGRAY, annots=False)
    pix.save(path)
    return {"path": path, "x": pix.x, "y": pix.y, "w": pix.width, "h": pix.height,
            "inv": tuple(~m * page.derotation_matrix)}


@dataclass
class OcrWord:
    text: str
    t0: float  # extent along the text direction, in the page frame
    t1: float
    v0: float  # extent across it (downwards)
    v1: float


class _Frame:
    """Maps recognition pixels to unrotated page points and those to a frame
    whose first axis runs along the page's text (t) and second downwards (v)."""

    def __init__(self, info: dict, angle: float):
        self.info = info
        self.inv = pymupdf.Matrix(info["inv"])
        cx, cy = info["w"] / 2, info["h"] / 2
        a, b = self.point(cx, cy, angle), self.point(cx + 100, cy, angle)
        d = b - a
        self.d = pymupdf.Point(d.x / abs(d), d.y / abs(d))
        self.n = pymupdf.Point(-self.d.y, self.d.x)
        self.fix = a

    def point(self, x: float, y: float, angle) -> pymupdf.Point:
        info = self.info
        if angle:
            # the boxes are given for the image turned upright: turn them back
            a = math.radians(angle)
            cx, cy = info["w"] / 2, info["h"] / 2
            dx, dy = x - cx, y - cy
            x, y = cx + dx * math.cos(a) - dy * math.sin(a), cy + dx * math.sin(a) + dy * math.cos(a)
        return pymupdf.Point(x + info["x"], y + info["y"]) * self.inv

    def tv(self, p: pymupdf.Point) -> tuple:
        q = p - self.fix
        return q.x * self.d.x + q.y * self.d.y, q.x * self.n.x + q.y * self.n.y

    def page_point(self, t: float, v: float) -> pymupdf.Point:
        return self.fix + self.d * t + self.n * v

    @property
    def identity(self) -> bool:
        return abs(self.d.x - 1) < 1e-6 and abs(self.d.y) < 1e-6


# Signs that may stand before or after a word without being part of it
_EDGE = "\"'“”‘’«»()[]{}<>.,;:!?¡¿،؛؟…•·*-–—_=+&/\\|~^`ـ"
_VOWELS = set("aeiouyAEIOUYÀÁÂÄÈÉÊËÌÍÎÏÒÓÔÖÙÚÛÜ"
              "àáâäèéêëìíîïòóôöùúûüÿ")
_LATIN_PART = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+\Z")
_NUMBER = re.compile(r"[0-9٠-٩۰-۹]+([.,:/][0-9٠-٩۰-۹]+)*"
                     r"(st|nd|rd|th|s|h|am|pm|%)?\Z")
# Arabic letters that do not join the next one: inside a word, a hamza on
# the line may only follow these
_AR_NON_JOINING = set("اأإآٱدذرزوؤةء")


def _latin_word_ok(core: str) -> bool:
    for part in re.split(r"[-/'’]", core):
        if _NUMBER.match(part):
            continue
        if not _LATIN_PART.match(part):
            return False  # signs inside the letters: read from something else
        if not (part.islower() or part.isupper() or (part[0].isupper() and part[1:].islower())):
            return False  # "tQlk", "iJl": the case changes inside a word
        if len(part) >= 4 and not any(c in _VOWELS for c in part):
            return False
    return True


def _arabic_word_ok(core: str) -> bool:
    letters = [c for c in core if not (0x064B <= ord(c) <= 0x065F or c in "ٰـ")]
    if any(not ("ء" <= c <= "ي" or "ٱ" <= c <= "ۓ") for c in letters):
        return False
    if len(letters) == 1:
        return letters[0] == "و"  # only "and" stands alone as one letter
    for i, c in enumerate(letters):
        last = i == len(letters) - 1
        if c == "ى" and not last:
            return False  # alef maqsura ends a word
        if c == "ة" and not last and letters[i + 1:i + 3] != ["ا", "ل"]:
            return False  # so does ta marbuta (unless a space was missed before "al-")
        if c == "ء" and (i == 0 or (not last and letters[i - 1] not in _AR_NON_JOINING)):
            return False
    return True


def _word_quality(text: str) -> tuple:
    """(script, letters, plausible) for one recognised word; the script is None
    for numbers and signs. Words read from pictures, handwriting or text in
    another script come out as letters that no word is made of."""
    core = text.strip(_EDGE)
    if not core or _NUMBER.match(core):
        return None, 0, True
    counts: dict = {}
    for c in core:
        s = _char_script(c)
        if s:
            counts[s] = counts.get(s, 0) + 1
    if not counts:
        return None, 0, True
    script = max(counts, key=counts.get)
    n = sum(counts.values())
    if len(counts) > 1:
        return script, n, False  # letters of two scripts in one word
    if script == "Latn":
        return script, n, _latin_word_ok(core)
    if script == "Arab":
        return script, n, _arabic_word_ok(core)
    return script, n, True


# Latin letters (and signs) that reach above the x-height or below the line
_ASCENDS = set("bdfhiklt!?0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'\"()[]{}/|\\&%$#@")
_DESCENDS = set("gjpqy()[]{}|")


def _handwritten(words: list) -> bool:
    """True for a line whose words could not have been printed on one line:
    two words touch with no space between them, and the words' letter sizes
    (box height for the ascenders and descenders they have) disagree. The
    reader does this with slanted handwriting, joining the words of two
    slanted lines."""
    words = sorted(words, key=lambda w: w.t0)
    heights = sorted(w.v1 - w.v0 for w in words)
    middle = heights[len(heights) // 2]
    touch = any(b.t0 - a.t1 < 0.08 * middle
                for a, b in zip(words, words[1:])
                if sum(c.isalpha() for c in a.text) >= 2 and sum(c.isalpha() for c in b.text) >= 2)
    if not touch:
        return False
    sizes = []
    for w in words:
        core = w.text.strip(_EDGE)
        if sum(c.isascii() and c.isalpha() for c in core) < 3 or not core.isascii():
            continue
        units = 1 + 0.45 * any(c in _ASCENDS for c in core) + 0.45 * any(c in _DESCENDS for c in core)
        sizes.append((w.v1 - w.v0) / units)
    return len(sizes) >= 2 and max(sizes) > 1.3 * min(sizes)


def _lines_of(page_result: dict, langs: list, frame: _Frame) -> list:
    """Merge what each language engine read into one list of lines, each a
    list of OcrWord in reading order plus its direction.

    Every engine reads every line, and an engine given text in another script
    (or handwriting, or a photo) still answers with letters. Where the
    engines' lines overlap, the reading made of plausible words wins, each
    script weighted by how much of the page is plausibly written in it."""
    tags = [t for t in langs if t in page_result]
    present = {language_script(t) for t in tags}
    lines = []
    for order, tag in enumerate(tags):
        res = page_result[tag] or {}
        own = language_script(tag)
        angle = res.get("angle") or 0
        for line in _rows(res.get("lines")):
            words = []
            for row in _rows(line.get("words") if isinstance(line, dict) else None):
                if len(row) < 5 or not str(row[0]).strip():
                    continue
                text, x, y, w, h = str(row[0]), *map(float, row[1:5])
                text = unicodedata.normalize("NFC", text)
                if own in ("Arab", "Hebr") and not any(is_rtl_char(c) for c in text):
                    # a right-to-left engine puts the full stop or colon after
                    # a left-to-right word in front of it
                    lead = len(text) - len(text.lstrip(".:;,!?"))
                    if 0 < lead < len(text) and text[-1].isalnum():
                        text = text[lead:] + text[:lead]
                tvs = [frame.tv(frame.point(px, py, angle))
                       for px, py in ((x, y), (x + w, y), (x, y + h), (x + w, y + h))]
                words.append(OcrWord(text, min(p[0] for p in tvs), max(p[0] for p in tvs),
                                     min(p[1] for p in tvs), max(p[1] for p in tvs)))
            if words:
                lines.append((order, own, words, [_word_quality(w.text) for w in words]))
    # how much plausible text each script has on the page, each engine
    # counting only its own script
    seen = dict.fromkeys(present, 0)
    for _, own, _, quality in lines:
        for script, n, ok in quality:
            if ok and script == own:
                seen[own] += n
    top = max(seen.values(), default=0) + 40
    prior = {s: (n + 40) / top for s, n in seen.items()}
    heights = sorted(w.v1 - w.v0 for _, _, words, _ in lines for w in words)
    typical = heights[len(heights) // 2] if heights else 0

    candidates = []
    for order, own, words, quality in lines:
        counts: dict = {}
        for c in "".join(w.text for w in words):
            s = _char_script(c)
            if s:
                counts[s] = counts.get(s, 0) + 1
        good = sum(n for _, n, ok in quality if ok)
        bad = sum(n for _, n, ok in quality if not ok)
        if counts:
            if bad >= good:
                continue  # mostly letters that no word is made of
            if _handwritten(words):
                continue
            main = max(counts, key=counts.get)
            foreign = main != own and main in present
            score = sum((1.0 if s == own else 0.5) * prior.get(s, 1.0) * (n if ok else -n)
                        for s, n, ok in quality if s)
        elif order:
            continue  # digits and signs: take the first language's reading
        else:
            foreign, score = False, 0.0
        rtl = sum(n for s, n in counts.items() if s in ("Arab", "Hebr")) > \
            sum(n for s, n in counts.items() if s not in ("Arab", "Hebr"))
        if rtl:
            # words come in visual order: reverse them, but keep runs of
            # left-to-right words (names, numbers after them) in their order
            words = words[::-1]
            out, i = [], 0
            while i < len(words):
                j = i
                while j < len(words) and _bidi(words[j].text) != "R":
                    j += 1
                if j == i:
                    out.append(words[i])
                    i += 1
                    continue
                group = words[i:j]
                if any(_bidi(w.text) == "L" for w in group):
                    group = group[::-1]
                out += group
                i = j
            words = out
        else:
            words.sort(key=lambda w: w.t0)
        box = (min(w.t0 for w in words), min(w.v0 for w in words),
               max(w.t1 for w in words), max(w.v1 for w in words))
        size = sorted(w.v1 - w.v0 for w in words)[len(words) // 2]
        candidates.append({"score": score, "order": order, "box": box, "words": words, "rtl": rtl,
                           "foreign": foreign, "flawless": bad == 0, "giant": size > 4 * typical})
    candidates.sort(key=lambda c: (c["score"], -c["order"]), reverse=True)
    kept = []
    for c in candidates:
        if any(_overlap(c["box"], other["box"]) > 0.3 for other in kept):
            continue
        rivals = any(o["order"] != c["order"] and _overlap(c["box"], o["box"]) > 0.3 for o in candidates)
        if c["foreign"] and not rivals:
            continue  # an engine's reading of another script only replaces that script's engine
        if c["giant"] and not rivals and not c["flawless"]:
            continue  # huge letters that only one engine saw: a photo or a drawing
        kept.append(c)
    kept.sort(key=lambda k: (k["box"][1], k["box"][0]))
    return [(c["words"], c["rtl"]) for c in kept]


def _overlap(a: tuple, b: tuple) -> float:
    """Shared area as a share of the smaller box."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return w * h / small if small > 0 else 0.0


# --------------------------------------------------------------------------
# The invisible text layer
# --------------------------------------------------------------------------
_DESCENDERS = set("gjpqyQ,;()[]{}|/@$")


def _layer_font() -> pymupdf.Font:
    path = system_fonts().get("arial")
    return (load_font(path) if path else None) or load_font("helv")


def _runs(text: str, primary: pymupdf.Font) -> list:
    runs = []
    for c in text:
        font = FontManager.for_char(c, primary)
        if runs and runs[-1][0] is font:
            runs[-1][1] += c
        else:
            runs.append([font, c])
    return runs


def _width(text: str, primary: pymupdf.Font) -> float:
    return sum(font.text_length(part, fontsize=1) for font, part in _runs(text, primary))


def _baseline(words: list) -> tuple:
    """Baseline and font size of a line, from its word boxes."""
    plain, other = [], []
    for w in words:
        h = w.v1 - w.v0
        if any(is_rtl_char(c) for c in w.text):
            other.append(w.v1 - 0.22 * h)
        elif _DESCENDERS & set(w.text):
            other.append(w.v1 - 0.22 * h)
        else:
            plain.append(w.v1)
    base = sorted(plain or other)[len(plain or other) // 2]
    heights = sorted(base - w.v0 for w in words)
    size = heights[min(len(heights) - 1, int(0.75 * (len(heights) - 1) + 0.5))] / 0.72
    return base, max(size, 2.0)


def _write_line(tw, frame: _Frame, words: list, rtl: bool, primary: pymupdf.Font) -> None:
    base, size = _baseline(words)
    fx, fy = frame.fix.x, frame.fix.y
    space = primary.text_length(" ", fontsize=1)
    for i, w in enumerate(words):
        natural = _width(w.text, primary)
        fs = (w.t1 - w.t0) / natural if natural > 0 else size
        backwards = rtl and any(_reads_rtl(c) for c in w.text)
        if rtl and not backwards:
            # MuPDF reads Latin words and numbers inside right-to-left text
            # in order only while their characters sit at natural spacing
            fs, k = min(max(fs, 0.5 * size), 2.0 * size), 1.0
        else:
            fs = min(max(fs, 0.7 * size), 1.4 * size)
            # spread the characters over the word's whole box, so selections
            # match the image and no gap opens inside the line
            k = (w.t1 - w.t0) / (natural * fs) if natural > 0 else 1.0
        x = w.t1 if backwards else w.t0
        for c in w.text:
            font = FontManager.for_char(c, primary)
            cw = font.text_length(c, fontsize=fs) * k
            if backwards:
                # one character at a time from the right edge, so the text
                # reads back in its logical order
                x -= cw
                tw.append((fx + x, fy + base), c, font=font, fontsize=fs)
            else:
                tw.append((fx + x, fy + base), c, font=font, fontsize=fs)
                x += cw
        if i < len(words) - 1:
            sx = w.t0 - space * fs if rtl else x
            tw.append((fx + sx, fy + base), " ", font=primary, fontsize=fs)


def add_text_layer(doc: pymupdf.Document, pno: int, page_result: dict, info: dict,
                   langs: list, avoid: list = ()) -> int:
    """Write what was read on a page as invisible text. Lines that overlap
    the rectangles in avoid (text the page already has) are left out.
    Returns the number of lines written."""
    page = doc[pno]
    tags = [t for t in langs if t in page_result]
    angle = next(((page_result[t] or {}).get("angle") or 0 for t in tags
                  if _rows((page_result[t] or {}).get("lines"))), 0)
    frame = _Frame(info, angle)
    lines = _lines_of(page_result, tags, frame)
    keep = []
    for words, rtl in lines:
        pts = [frame.page_point(t, v) for w in words for t in (w.t0, w.t1) for v in (w.v0, w.v1)]
        rect = pymupdf.Rect(min(p.x for p in pts), min(p.y for p in pts),
                            max(p.x for p in pts), max(p.y for p in pts))
        if any(_overlap(tuple(rect), tuple(r)) > 0.5 for r in avoid):
            continue
        keep.append((words, rtl))
    if not keep:
        return 0
    primary = _layer_font()
    with _unrotated(page):
        tw = pymupdf.TextWriter(page.rect)
        for words, rtl in keep:
            _write_line(tw, frame, words, rtl, primary)
        before = {f[0] for f in page.get_fonts()}
        d = frame.d
        morph = None if frame.identity else (frame.fix, pymupdf.Matrix(d.x, -d.y, d.y, d.x, 0, 0))
        tw.write_text(page, render_mode=3, morph=morph)
        for xref in {f[0] for f in page.get_fonts()} - before:
            fix_to_unicode(doc, xref)
    return len(keep)


def _score(page_result: dict) -> tuple:
    """How well a page read: the letters in words of three letters or more,
    and the median letters per word, from the language that read best."""
    best = (0, 0)
    for res in page_result.values():
        counts = [sum(c.isalpha() for c in str(w[0]))
                  for line in _rows((res or {}).get("lines"))
                  for w in _rows(line.get("words") if isinstance(line, dict) else None)]
        if counts:
            best = max(best, (sum(n for n in counts if n >= 3), sorted(counts)[len(counts) // 2]))
    return best


class OcrJob:
    """Recognize the text of some pages, a little at a time.

    The owner calls step() on the thread that owns the document (it renders
    pages there) until it returns False; the slow recognition runs on a worker
    thread meanwhile, so step() returns at once while it is busy. A page that
    reads poorly is tried again turned by a quarter, a half and three quarters,
    and the best reading wins. cancel() may be called from any thread."""

    def __init__(self, doc: pymupdf.Document, pages: list, langs: list):
        self.doc = doc
        self.pages = list(pages)
        self.langs = list(langs)
        self.dir = tempfile.mkdtemp(prefix="pte-ocr-")
        self.infos: list = [None] * len(self.pages)
        self.results: list = [None] * len(self.pages)
        self.done = 0                       # progress, in rendered + read images
        self.total = 2 * len(self.pages)
        self.turning = False                # trying poorly read pages in other directions
        self.finished = False
        self._run = _Run()
        self._queue = [(i, 0) for i in range(len(self.pages))]
        self._batch: list = []
        self._thread = None
        self._outcome = None

    def step(self) -> bool:
        """Do the next piece of work. False once the job is finished."""
        if self.finished:
            return False
        if self._thread is not None:
            if self._thread.is_alive():
                return True
            self._thread = None
            outcome, self._outcome = self._outcome, None
            if isinstance(outcome, BaseException):
                raise outcome
            self._collect(outcome)
            return True
        if self._queue:
            i, quarter = self._queue.pop(0)
            path = os.path.join(self.dir, f"page{i + 1}-{quarter}.png")
            self._batch.append((i, quarter, render_page(self.doc[self.pages[i]], path, quarter)))
            self.done += 1
            return True
        if self._batch:
            images = [info["path"] for _, _, info in self._batch]
            self._thread = threading.Thread(target=self._recognize, args=(images,), daemon=True)
            self._thread.start()
            return True
        self.finished = True
        return False

    @property
    def busy(self) -> bool:
        """True while recognition runs on the worker thread."""
        return self._thread is not None and self._thread.is_alive()

    def run(self) -> None:
        """Do the whole job on this thread (for scripts and tests)."""
        while self.step():
            if self._thread is not None:
                self._thread.join()

    def _recognize(self, images: list) -> None:
        def page_done():
            self.done += 1
        try:
            job = {"mode": "recognize", "langs": self.langs, "images": images}
            pages = _rows(self._run(job, self.dir, page_done).get("pages"))
            if len(pages) != len(images):
                raise OcrError("Text recognition did not read every page.")
            self._outcome = pages
        except BaseException as e:  # handed to the owner's thread by step()
            self._outcome = e

    def _collect(self, pages: list) -> None:
        batch, self._batch = self._batch, []
        turned: dict = {}
        for (i, quarter, info), result in zip(batch, pages):
            if quarter == 0:
                self.infos[i], self.results[i] = info, result
                score, median = _score(result)
                if score < 40 or median < 3:
                    # little was read: the page may be sideways or upside down
                    self._queue += [(i, 1), (i, 2), (i, 3)]
                    self.total += 6
                    self.turning = True
            else:
                turned.setdefault(i, []).append((info, result))
        for i, options in turned.items():
            info, result = max(options, key=lambda o: _score(o[1]))
            if _score(result)[0] > 2 * _score(self.results[i])[0] + 10:
                self.infos[i], self.results[i] = info, result

    def cancel(self) -> None:
        self._run.cancel()

    def apply(self, avoid_existing: bool = True) -> int:
        """Write the recognized text into the document. Returns the number of lines."""
        total = 0
        for pno, info, result in zip(self.pages, self.infos, self.results):
            if result is None:
                continue
            avoid = []
            if avoid_existing:
                page = self.doc[pno]
                avoid = [pymupdf.Rect(b[:4]) for b in page.get_text("blocks") if b[6] == 0]
            total += add_text_layer(self.doc, pno, result, info, self.langs, avoid)
        return total

    def close(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)
