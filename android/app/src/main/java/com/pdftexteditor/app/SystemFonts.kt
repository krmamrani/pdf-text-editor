package com.pdftexteditor.app

import com.artifex.mupdf.fitz.Buffer
import com.artifex.mupdf.fitz.Font
import java.io.File

/** Fonts that ship with Android, used for new text. Nothing is downloaded. */
object SystemFonts {
    private val dir = File("/system/fonts")
    private val buffers = HashMap<String, Buffer>()

    private fun first(vararg names: String): File? =
        names.map { File(dir, it) }.firstOrNull { it.isFile && it.canRead() }

    fun pick(arabic: Boolean, bold: Boolean, italic: Boolean, serif: Boolean, mono: Boolean): File? {
        if (arabic) {
            return (if (bold) first("NotoNaskhArabic-Bold.ttf", "NotoSansArabic-Bold.ttf") else null)
                ?: first("NotoNaskhArabic-Regular.ttf", "NotoSansArabic-Regular.ttf", "NotoNaskhArabicUI-Regular.ttf")
        }
        if (mono) first("DroidSansMono.ttf", "CutiveMono.ttf")?.let { return it }
        if (serif) {
            val f = when {
                bold && italic -> first("NotoSerif-BoldItalic.ttf")
                bold -> first("NotoSerif-Bold.ttf")
                italic -> first("NotoSerif-Italic.ttf")
                else -> null
            } ?: first("NotoSerif-Regular.ttf")
            if (f != null) return f
        }
        val f = when {
            bold && italic -> first("Roboto-BoldItalic.ttf")
            bold -> first("Roboto-Bold.ttf")
            italic -> first("Roboto-Italic.ttf")
            else -> null
        }
        return f ?: first("Roboto-Regular.ttf", "NotoSans-Regular.ttf", "DroidSans.ttf")
    }

    /** Font file contents as a MuPDF buffer, read once per file. Engine thread only. */
    fun buffer(file: File): Buffer = buffers.getOrPut(file.path) {
        Buffer().apply { writeBytes(file.readBytes()) }
    }

    /** Lets MuPDF find a font for scripts the chosen font lacks (Hebrew, Devanagari, ...). */
    fun installFallbacks() {
        Font.installFontLoader(object : Font.FontLoader {
            override fun loadFont(name: String?, script: String?, bold: Boolean, italic: Boolean): Font? {
                val s = script?.filter { it.isLetter() }?.lowercase()?.replaceFirstChar { it.uppercase() }
                if (s.isNullOrEmpty() || s == "Latin" || s == "Common") return null
                val file = if (s == "Arabic") pick(true, bold, italic, false, false)
                else first("NotoSans$s-Regular.ttf", "NotoSans$s-Regular.otf", "NotoSerif$s-Regular.ttf")
                return try {
                    file?.let { Font(it.path) }
                } catch (e: RuntimeException) {
                    null
                }
            }
        })
    }
}
