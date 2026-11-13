package com.pdftexteditor.app

import com.artifex.mupdf.fitz.Font
import com.artifex.mupdf.fitz.Point
import com.artifex.mupdf.fitz.Quad
import com.artifex.mupdf.fitz.Rect
import com.artifex.mupdf.fitz.StructuredTextWalker
import java.text.Normalizer

/** One line of text on a page, in page coordinates (points, y down). */
data class TextLine(
    val text: String,
    val x0: Float, val y0: Float, val x1: Float, val y1: Float,
    val size: Float,
    val argb: Int,
    val bold: Boolean, val italic: Boolean, val serif: Boolean, val mono: Boolean,
    val rtl: Boolean,
    /** Left edge of the first glyph on the left, right edge of the last one on the right. */
    val left: Float, val right: Float,
    val baseline: Float,
) {
    fun contains(x: Float, y: Float, pad: Float = 2f) =
        x >= x0 - pad && x <= x1 + pad && y >= y0 - pad && y <= y1 + pad

    fun distance(x: Float, y: Float): Float {
        val dx = if (x < x0) x0 - x else if (x > x1) x - x1 else 0f
        val dy = if (y < y0) y0 - y else if (y > y1) y - y1 else 0f
        return maxOf(dx, dy)
    }
}

object Bidi {
    fun isRtl(c: Int): Boolean =
        (c in 0x0590..0x08FF) || (c in 0xFB1D..0xFDFF) || (c in 0xFE70..0xFEFF)

    fun isStrongLtr(c: Int): Boolean = Character.isLetter(c) && !isRtl(c)

    /** Direction of a string from its first strong character. */
    fun firstStrongRtl(s: String): Boolean {
        var i = 0
        while (i < s.length) {
            val c = s.codePointAt(i)
            if (isRtl(c) && Character.isLetter(c)) return true
            if (isStrongLtr(c)) return false
            i += Character.charCount(c)
        }
        return false
    }

    /** Arabic presentation forms and no-break spaces become plain letters and spaces. */
    fun plain(s: String): String {
        if (s.none { it.code in 0xFB50..0xFDFF || it.code in 0xFE70..0xFEFF || it == ' ' }) return s
        val out = StringBuilder()
        for (ch in s) {
            if (ch.code in 0xFB50..0xFDFF || ch.code in 0xFE70..0xFEFF || ch == ' ')
                out.append(Normalizer.normalize(ch.toString(), Normalizer.Form.NFKC))
            else out.append(ch)
        }
        return out.toString()
    }
}

/** Collects horizontal text lines with the font, size and colour of their first glyph. */
class LineCollector : StructuredTextWalker {
    private class Ch(val c: Int, val q: Rect)

    val lines = ArrayList<TextLine>()
    private var chars = ArrayList<Ch>()
    private var horizontal = true
    private var font: Font? = null
    private var size = 0f
    private var argb = 0xFF000000.toInt()
    private var baseline = 0f

    override fun endTextBlock() {}

    override fun beginLine(bbox: Rect?, wmode: Int, dir: Point?) {
        chars = ArrayList()
        font = null
        horizontal = wmode == 0 && (dir == null || (dir.x > 0.98f && kotlin.math.abs(dir.y) < 0.05f))
    }

    private fun addChar(c: Int, origin: Point?, font: Font?, size: Float, q: Quad?, argb: Int) {
        if (q == null) return
        if (this.font == null && c != ' '.code) {
            this.font = font
            this.size = size
            this.argb = argb
            this.baseline = origin?.y ?: q.toRect().y1
        }
        chars.add(Ch(c, q.toRect()))
    }

    override fun endLine() {
        if (!horizontal || chars.isEmpty() || chars.all { it.c == ' '.code }) return
        val rtlCount = chars.count { Bidi.isRtl(it.c) }
        val ltrCount = chars.count { Bidi.isStrongLtr(it.c) }
        val rtl = rtlCount > ltrCount
        // Logical order from positions: right-to-left lines read from the right, and runs of
        // the other direction inside them are turned back the right way.
        val sorted = if (rtl) chars.sortedByDescending { (it.q.x0 + it.q.x1) / 2 }
        else chars.sortedBy { (it.q.x0 + it.q.x1) / 2 }
        val text = StringBuilder()
        val run = ArrayList<Ch>()
        fun flush() {
            for (k in run.indices.reversed()) text.appendCodePoint(run[k].c)
            run.clear()
        }
        for (ch in sorted) {
            val other = if (rtl) Bidi.isStrongLtr(ch.c) || Character.isDigit(ch.c) else Bidi.isRtl(ch.c)
            val neutralInRun = run.isNotEmpty() && (ch.c == ' '.code || ch.c == '.'.code || ch.c == ','.code)
            if (other || neutralInRun) run.add(ch) else {
                // Trailing neutrals of a run stay outside it.
                val tail = ArrayList<Ch>()
                while (run.isNotEmpty() && !isStrong(run.last().c)) tail.add(0, run.removeAt(run.size - 1))
                flush()
                for (t in tail) text.appendCodePoint(t.c)
                text.appendCodePoint(ch.c)
            }
        }
        flush()
        var x0 = Float.MAX_VALUE; var y0 = Float.MAX_VALUE; var x1 = -Float.MAX_VALUE; var y1 = -Float.MAX_VALUE
        for (ch in chars) {
            x0 = minOf(x0, ch.q.x0); y0 = minOf(y0, ch.q.y0); x1 = maxOf(x1, ch.q.x1); y1 = maxOf(y1, ch.q.y1)
        }
        val visible = chars.filter { it.c != ' '.code }
        val left = visible.minOf { it.q.x0 }
        val right = visible.maxOf { it.q.x1 }
        val f = font
        lines.add(
            TextLine(
                text = Bidi.plain(text.toString()).trim(),
                x0 = x0, y0 = y0, x1 = x1, y1 = y1,
                size = if (size > 0f) size else (y1 - y0),
                argb = argb,
                bold = f?.isBold == true || (f?.name?.contains("Bold", true) == true),
                italic = f?.isItalic == true || (f?.name?.let { it.contains("Italic", true) || it.contains("Oblique", true) } == true),
                serif = f?.isSerif == true,
                mono = f?.isMono == true,
                rtl = rtl,
                left = left, right = right,
                baseline = baseline,
            )
        )
    }

    private fun isStrong(c: Int) = Character.isLetterOrDigit(c)

    override fun onChar(c: Int, origin: Point?, font: Font?, size: Float, q: Quad?, argb: Int, flags: Int, bidi: Int) =
        addChar(c, origin, font, size, q, argb)

    override fun beginTextBlock(bbox: Rect?, flags: Int) {}
    override fun onImageBlock(bbox: Rect?, transform: com.artifex.mupdf.fitz.Matrix?, image: com.artifex.mupdf.fitz.Image?) {}
    override fun beginStruct(standard: String?, raw: String?, index: Int) {}
    override fun endStruct() {}
    override fun onVector(bbox: Rect?, info: StructuredTextWalker.VectorInfo?, argb: Int) {}
}
