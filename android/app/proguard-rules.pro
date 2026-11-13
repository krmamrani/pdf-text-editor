# MuPDF's native code creates and calls Java objects by name (JNI), so nothing in it may be
# renamed or removed. The library ships no rules of its own.
-keep class com.artifex.mupdf.fitz.** { *; }
-keepclassmembers class * implements com.artifex.mupdf.fitz.StructuredTextWalker { *; }
-keepclassmembers class * implements com.artifex.mupdf.fitz.Font$FontLoader { *; }
