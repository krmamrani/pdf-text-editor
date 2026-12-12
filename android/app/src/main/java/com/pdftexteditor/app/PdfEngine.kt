package com.pdftexteditor.app

import android.graphics.Bitmap
import com.artifex.mupdf.fitz.DisplayList
import com.artifex.mupdf.fitz.DisplayListDevice
import com.artifex.mupdf.fitz.Document
import com.artifex.mupdf.fitz.Matrix
import com.artifex.mupdf.fitz.PDFAnnotation
import com.artifex.mupdf.fitz.PDFDocument
import com.artifex.mupdf.fitz.PDFObject
import com.artifex.mupdf.fitz.PDFPage
import com.artifex.mupdf.fitz.Page
import com.artifex.mupdf.fitz.Point
import com.artifex.mupdf.fitz.Rect
import com.artifex.mupdf.fitz.Story
import com.artifex.mupdf.fitz.TreeArchive
import com.artifex.mupdf.fitz.android.AndroidDrawDevice
import kotlinx.coroutines.asCoroutineDispatcher
import java.io.File
import java.text.Normalizer
import java.util.Locale
import java.util.concurrent.Executors

/**
 * All MuPDF work. MuPDF objects are not thread safe, so every call here must run on
 * [dispatcher] (one thread). The opened file is a private copy; the user's original is
 * only read once, when it is copied in.
 */
class PdfEngine(private val workDir: File) {

    val dispatcher = Executors.newSingleThreadExecutor { r ->
        Thread(null, r, "mupdf", 16L shl 20).apply { isDaemon = true }
    }.asCoroutineDispatcher()

    enum class OpenResult { OK, NEEDS_PASSWORD, NOT_PDF }

    data class Hit(val page: Int, val rects: List<Rect>)

    private var doc: PDFDocument? = null
    private var password: String? = null
    var pageBounds: List<Rect> = emptyList()
        private set
    private val lineCache = HashMap<Int, List<TextLine>>()

    val isOpen get() = doc != null && pageBounds.isNotEmpty()
    val pageCount get() = pageBounds.size

    init {
        SystemFonts.installFallbacks()
    }

    fun open(file: File): OpenResult {
        close()
        val d = Document.openDocument(file.absolutePath)
        val pdf = d.asPDF()
        if (pdf == null) {
            d.destroy()
            return OpenResult.NOT_PDF
        }
        doc = pdf
        if (pdf.needsPassword()) return OpenResult.NEEDS_PASSWORD
        ready()
        return OpenResult.OK
    }

    fun authenticate(pw: String): Boolean {
        val d = doc ?: return false
        if (!d.authenticatePassword(pw)) return false
        password = pw
        ready()
        return true
    }

    private fun ready() {
        val d = doc!!
        d.enableJournal()
        pageBounds = (0 until d.countPages()).map { i -> page(i).let { p -> Rect(p.bounds).also { p.destroy() } } }
        lineCache.clear()
    }

    fun close() {
        doc?.destroy()
        doc = null
        password = null
        pageBounds = emptyList()
        lineCache.clear()
    }

    private fun page(i: Int): Page = doc!!.loadPage(i)

    // ---- reading -------------------------------------------------------------------------

    fun render(index: Int, widthPx: Int): Bitmap {
        val p = page(index)
        try {
            val b = p.bounds
            val scale = widthPx / (b.x1 - b.x0)
            return AndroidDrawDevice.drawPage(p, Matrix.Scale(scale))
        } finally {
            p.destroy()
        }
    }

    fun lines(index: Int): List<TextLine> = lineCache.getOrPut(index) {
        val p = page(index)
        try {
            val st = p.toStructuredText()
            val c = LineCollector()
            st.walk(c)
            st.destroy()
            c.lines
        } finally {
            p.destroy()
        }
    }

    fun lineAt(index: Int, x: Float, y: Float): TextLine? {
        val all = lines(index)
        all.filter { it.contains(x, y) }.minByOrNull { it.y1 - it.y0 }?.let { return it }
        return all.filter { it.distance(x, y) < 6f }.minByOrNull { it.distance(x, y) }
    }

    fun search(text: String): List<Hit> {
        if (text.isBlank()) return emptyList()
        val hits = ArrayList<Hit>()
        for (i in 0 until pageCount) {
            val p = page(i)
            try {
                p.search(text)?.forEach { quads -> hits.add(Hit(i, quads.map { it.toRect() })) }
            } finally {
                p.destroy()
            }
        }
        return hits
    }

    // ---- editing -------------------------------------------------------------------------

    val canUndo get() = doc?.canUndo() == true
    val canRedo get() = doc?.canRedo() == true
    val hasChanges get() = doc?.let { it.canUndo() || it.hasUnsavedChanges() } == true

    fun undo() {
        doc?.takeIf { it.canUndo() }?.undo()
        lineCache.clear()
    }

    fun redo() {
        doc?.takeIf { it.canRedo() }?.redo()
        lineCache.clear()
    }

    private inline fun operation(name: String, pageIndex: Int, block: (PDFPage) -> Unit) {
        val d = doc!!
        val p = page(pageIndex) as PDFPage
        d.beginOperation(name)
        try {
            block(p)
            p.update()
            d.endOperation()
        } catch (e: Throwable) {
            d.abandonOperation()
            throw e
        } finally {
            p.destroy()
            lineCache.remove(pageIndex)
        }
    }

    /** Removes the text of [line] and writes [newText] in its place, same baseline and side. */
    fun replaceLine(pageIndex: Int, line: TextLine, newText: String, size: Float) {
        operation("Edit text", pageIndex) { p ->
            val h = line.y1 - line.y0
            val r = p.createAnnotation(PDFAnnotation.TYPE_REDACT)
            // Inset a little so glyphs of the lines above and below are left alone.
            r.setRect(Rect(line.x0, line.y0 + h * 0.12f, line.x1, line.y1 - h * 0.12f))
            r.applyRedaction(
                false, PDFPage.REDACT_IMAGE_NONE, PDFPage.REDACT_LINE_ART_NONE, PDFPage.REDACT_TEXT_REMOVE,
            )
            if (newText.isNotBlank()) {
                val rtl = Bidi.firstStrongRtl(newText)
                placeText(
                    p, newText, size, line.argb, line.bold, line.italic, line.serif, line.mono, rtl,
                    anchorX = if (rtl) line.right else line.left, baseline = line.baseline,
                )
            }
        }
    }

    fun addText(pageIndex: Int, x: Float, baseline: Float, text: String, size: Float, argb: Int) {
        if (text.isBlank()) return
        operation("Add text", pageIndex) { p ->
            val rtl = Bidi.firstStrongRtl(text)
            placeText(p, text, size, argb, false, false, false, false, rtl, x, baseline)
        }
    }

    /** Ink strokes in page coordinates. */
    fun addSignature(pageIndex: Int, strokes: List<List<Point>>, colour: FloatArray, width: Float) {
        if (strokes.isEmpty()) return
        operation("Sign", pageIndex) { p ->
            val a = p.createAnnotation(PDFAnnotation.TYPE_INK)
            a.setColor(colour)
            a.setBorderWidth(width)
            a.setInkList(strokes.map { it.toTypedArray() }.toTypedArray())
            a.update()
            mark(a)
        }
    }

    private fun mark(a: PDFAnnotation) {
        // Written straight into the dictionary so MuPDF does not redraw our appearance.
        a.getObject().put("Subj", doc!!.newString(MARK))
    }

    private class Laid(val list: DisplayList, val width: Float, val height: Float, val baseline: Float)

    /** Lays out one line with MuPDF's HTML engine (HarfBuzz shaping, bidi) into a display list. */
    private fun layout(
        text: String, size: Float, argb: Int,
        bold: Boolean, italic: Boolean, serif: Boolean, mono: Boolean, rtl: Boolean,
    ): Laid {
        val arabic = text.any { Bidi.isRtl(it.code) }
        val file = SystemFonts.pick(arabic, bold, italic, serif, mono)
        val arch = TreeArchive()
        val css = StringBuilder()
        val family: String
        if (file != null) {
            arch.add("f.ttf", SystemFonts.buffer(file))
            css.append("@font-face{font-family:F;src:url(f.ttf);}")
            family = "F"
        } else {
            family = if (serif) "serif" else if (mono) "monospace" else "sans-serif"
        }
        val rgb = String.format(Locale.US, "#%06x", argb and 0xFFFFFF)
        css.append(String.format(Locale.US, "body{margin:0;font-family:%s;font-size:%.2fpt;color:%s;}", family, size, rgb))
        if (file == null && bold) css.append("p{font-weight:bold;}")
        if (file == null && italic) css.append("p{font-style:italic;}")
        val esc = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        val dir = if (rtl) " dir=\"rtl\"" else ""
        val html = "<p$dir style=\"margin:0;white-space:nowrap\">$esc</p>"

        val story = Story(html, css.toString(), size, arch)
        val wide = 4000f
        val filled = Rect()
        story.place(Rect(0f, 0f, wide, size * 3), filled)
        val big = DisplayList(Rect(0f, 0f, wide, filled.y1))
        DisplayListDevice(big).apply { story.draw(this, Matrix.Identity()); close(); destroy() }
        story.destroy()

        var x0 = wide
        var x1 = 0f
        var base = Float.NaN
        val st = big.toStructuredText()
        for (b in st.blocks ?: emptyArray()) {
            for (l in b.lines ?: emptyArray()) {
                x0 = minOf(x0, l.bbox.x0)
                x1 = maxOf(x1, l.bbox.x1)
                if (base.isNaN()) l.chars?.firstOrNull()?.origin?.let { base = it.y }
            }
        }
        st.destroy()
        if (x1 <= x0) { x0 = 0f; x1 = 1f }
        val w = x1 - x0
        val h = filled.y1
        val small = DisplayList(Rect(0f, 0f, w, h))
        DisplayListDevice(small).apply {
            big.run(this, Matrix.Translate(-x0, 0f), Rect(0f, 0f, w, h), null)
            close()
            destroy()
        }
        big.destroy()
        return Laid(small, w, h, if (base.isNaN()) size * 0.8f else base)
    }

    private fun placeText(
        p: PDFPage, text: String, size: Float, argb: Int,
        bold: Boolean, italic: Boolean, serif: Boolean, mono: Boolean, rtl: Boolean,
        anchorX: Float, baseline: Float,
    ) {
        val laid = layout(text, size, argb, bold, italic, serif, mono, rtl)
        val left = if (rtl) anchorX - laid.width else anchorX
        val top = baseline - laid.baseline
        val a = p.createAnnotation(PDFAnnotation.TYPE_STAMP)
        a.setRect(Rect(left, top, left + laid.width, top + laid.height))
        a.setAppearance(Matrix.Translate(left, top), laid.list)
        mark(a)
        laid.list.destroy()
    }

    // ---- saving --------------------------------------------------------------------------

    /**
     * Writes the edited document to [out]. Our own annotations are drawn into the page
     * content (other annotations stay as they are), the new fonts get searchable text, and
     * the open document is left unchanged so undo keeps working.
     */
    fun saveCopy(out: File) {
        val d = doc!!
        val stage = File(workDir, "stage.pdf")
        d.save(stage.absolutePath, "")
        val copyDoc = Document.openDocument(stage.absolutePath)
        val copy = copyDoc.asPDF()!!
        try {
            if (copy.needsPassword()) copy.authenticatePassword(password ?: "")
            val fonts = LinkedHashMap<Int, PDFObject>()
            var baked = false
            for (i in 0 until copy.countPages()) baked = bakeOurs(copy, i, fonts) || baked
            for (f in fonts.values) fixToUnicode(f)
            if (baked && !copy.hasAcroForm()) copy.subsetFonts()
            copy.save(out.absolutePath, "garbage=deduplicate,compress")
        } finally {
            copy.destroy()
            stage.delete()
        }
    }

    private fun floats(o: PDFObject, n: Int, def: FloatArray): FloatArray {
        if (!o.isArray || o.size() < n) return def
        return FloatArray(n) { o.get(it).asFloat() }
    }

    private fun bakeOurs(pdf: PDFDocument, pageIndex: Int, fonts: MutableMap<Int, PDFObject>): Boolean {
        val pageObj = pdf.findPage(pageIndex)
        val annots = pageObj.get("Annots")
        if (!annots.isArray) return false
        var res = pageObj.getInheritable("Resources")
        if (!res.isDictionary) {
            res = pdf.newDictionary()
            pageObj.put("Resources", res)
        }
        var xo = res.get("XObject")
        if (!xo.isDictionary) {
            xo = pdf.newDictionary()
            res.put("XObject", xo)
        }
        val ops = StringBuilder()
        for (i in annots.size() - 1 downTo 0) {
            val a = annots.get(i)
            val subj = a.get("Subj")
            if (!subj.isString || subj.asString() != MARK) continue
            val ap = a.get("AP").get("N")
            if (ap.isStream) {
                val r = floats(a.get("Rect"), 4, floatArrayOf(0f, 0f, 0f, 0f))
                val bb = floats(ap.get("BBox"), 4, r)
                val m = floats(ap.get("Matrix"), 6, floatArrayOf(1f, 0f, 0f, 1f, 0f, 0f))
                val xs = FloatArray(4)
                val ys = FloatArray(4)
                val corners = arrayOf(floatArrayOf(bb[0], bb[1]), floatArrayOf(bb[2], bb[1]), floatArrayOf(bb[0], bb[3]), floatArrayOf(bb[2], bb[3]))
                for ((k, c) in corners.withIndex()) {
                    xs[k] = m[0] * c[0] + m[2] * c[1] + m[4]
                    ys[k] = m[1] * c[0] + m[3] * c[1] + m[5]
                }
                val tx0 = xs.min(); val tx1 = xs.max(); val ty0 = ys.min(); val ty1 = ys.max()
                val rx0 = minOf(r[0], r[2]); val rx1 = maxOf(r[0], r[2])
                val ry0 = minOf(r[1], r[3]); val ry1 = maxOf(r[1], r[3])
                val sx = if (tx1 > tx0) (rx1 - rx0) / (tx1 - tx0) else 1f
                val sy = if (ty1 > ty0) (ry1 - ry0) / (ty1 - ty0) else 1f
                val name = "PTE" + ap.asIndirect()
                xo.put(name, ap)
                ops.append(
                    String.format(
                        Locale.US, "q %.5f 0 0 %.5f %.4f %.4f cm /%s Do Q\n",
                        sx, sy, rx0 - tx0 * sx, ry0 - ty0 * sy, name,
                    )
                )
                collectFonts(ap.get("Resources"), fonts, 0)
            }
            annots.delete(i)
        }
        if (ops.isEmpty()) return false
        val old = pageObj.get("Contents")
        val arr = pdf.newArray()
        arr.push(pdf.addStream("q\n"))
        if (old.isArray) for (k in 0 until old.size()) arr.push(old.get(k)) else if (!old.isNull) arr.push(old)
        // The old content is wrapped in q/Q so its graphics state cannot change ours.
        arr.push(pdf.addStream("Q\n"))
        arr.push(pdf.addStream(ops.toString()))
        pageObj.put("Contents", arr)
        return true
    }

    private fun dictValues(d: PDFObject): List<PDFObject> {
        if (!d.isDictionary) return emptyList()
        val out = ArrayList<PDFObject>()
        for (k in d) {
            val v = if (k.isName) d.get(k) else k
            if (!v.isNull) out.add(v)
        }
        return out
    }

    private fun collectFonts(res: PDFObject, fonts: MutableMap<Int, PDFObject>, depth: Int) {
        if (!res.isDictionary || depth > 4) return
        for (f in dictValues(res.get("Font"))) {
            val key = if (f.isIndirect) f.asIndirect() else -fonts.size - 1
            fonts[key] = f
        }
        for (x in dictValues(res.get("XObject"))) collectFonts(x.get("Resources"), fonts, depth + 1)
    }

    /** MuPDF maps shaped Arabic glyphs to presentation forms; map them back to plain letters. */
    private fun fixToUnicode(font: PDFObject) {
        val tu = font.get("ToUnicode")
        if (!tu.isStream) return
        val src = String(tu.readStream(), Charsets.ISO_8859_1)
        val maps = java.util.TreeMap<Int, String>()
        val range = Regex("<([0-9A-Fa-f]+)>\\s*<([0-9A-Fa-f]+)>\\s*<([0-9A-Fa-f]+)>")
        val single = Regex("<([0-9A-Fa-f]+)>\\s*<([0-9A-Fa-f]+)>")
        for (blk in Regex("beginbfrange(.*?)endbfrange", RegexOption.DOT_MATCHES_ALL).findAll(src)) {
            for (m in range.findAll(blk.groupValues[1])) {
                val a = m.groupValues[1].toInt(16)
                val b = m.groupValues[2].toInt(16)
                val u = m.groupValues[3].toInt(16)
                if (b - a > 0xFFFF) continue
                for (g in a..b) maps[g] = String(Character.toChars(u + g - a))
            }
        }
        for (blk in Regex("beginbfchar(.*?)endbfchar", RegexOption.DOT_MATCHES_ALL).findAll(src)) {
            for (m in single.findAll(blk.groupValues[1])) {
                val hex = m.groupValues[2]
                val bytes = ByteArray(hex.length / 2) { hex.substring(it * 2, it * 2 + 2).toInt(16).toByte() }
                maps[m.groupValues[1].toInt(16)] = String(bytes, Charsets.UTF_16BE)
            }
        }
        var changed = false
        for ((g, s) in maps) {
            if (s.any { it.code in 0xFB50..0xFDFF || it.code in 0xFE70..0xFEFF || it == ' ' }) {
                val n = Normalizer.normalize(s, Normalizer.Form.NFKC)
                if (n != s) {
                    maps[g] = n
                    changed = true
                }
            }
        }
        if (!changed) return
        val sb = StringBuilder()
        sb.append("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n")
        sb.append("/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def\n")
        sb.append("/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n")
        sb.append("1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n")
        val items = maps.entries.toList()
        for (chunk in items.chunked(100)) {
            sb.append(chunk.size).append(" beginbfchar\n")
            for ((g, s) in chunk) {
                val hex = s.toByteArray(Charsets.UTF_16BE).joinToString("") { String.format(Locale.US, "%02X", it) }
                sb.append(String.format(Locale.US, "<%04X> <%s>\n", g, hex))
            }
            sb.append("endbfchar\n")
        }
        sb.append("endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n")
        tu.writeStream(sb.toString())
    }

    companion object {
        /**
         * Marks annotations this app made; only these are drawn into the page on save.
         * Keep this value after the rename to Redoca: files saved by earlier versions carry it.
         */
        const val MARK = "PDF Text Editor"
    }
}
