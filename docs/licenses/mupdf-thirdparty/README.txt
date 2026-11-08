Licences of MuPDF and the libraries and fonts built into it
=============================================================

Copied unchanged on 8 November 2026 from the official MuPDF 1.28.5 source
release (mupdf.com/downloads/archive/mupdf-1.28.5-source.tar.gz), which matches
the MuPDF version inside the PyMuPDF 2.0 wheel used by this app.

File                     Component                         Licence
-----------------------  --------------------------------  -----------------------------
MuPDF-COPYING.txt        MuPDF (Artifex)                   GNU AGPL-3.0 (or Artifex commercial)
brotli.txt               Brotli                            MIT
cmark-gfm.txt            cmark-gfm                         BSD-2-Clause and others (see file)
extract.txt              extract (Artifex)                 GNU AGPL-3.0
freetype.txt             FreeType                          FreeType Licence (FTL) or GPL-2.0
gumbo-parser.txt         Gumbo HTML parser                 Apache-2.0
harfbuzz.txt             HarfBuzz                          "Old MIT"
jbig2dec.txt             jbig2dec (Artifex)                GNU AGPL-3.0
lcms2.txt                Little CMS (lcms2mt)              MIT
leptonica.txt            Leptonica                         BSD-2-Clause style
libjpeg.txt              IJG libjpeg (README holds the     IJG licence
                         licence terms)
mujs.txt                 MuJS (Artifex)                    ISC
openjpeg.txt             OpenJPEG                          BSD-2-Clause
tesseract.txt            Tesseract OCR                     Apache-2.0 (full text)
zint.txt                 Zint barcode library              BSD (backend library)
zlib.txt                 zlib                              zlib licence
zxing-cpp.txt            ZXing-C++                         Apache-2.0
font-Noto-OFL.txt        Noto fonts                        SIL Open Font Licence 1.1
font-SourceHan-OFL.txt   Source Han fonts                  SIL Open Font Licence 1.1
font-Droid-NOTICE.txt    Droid Sans Fallback               Apache-2.0

Charis SIL (also built in) is under the SIL Open Font Licence 1.1; the MuPDF
source has no separate copy of it, and the text is the same as in
font-Noto-OFL.txt.

Not included because they are not built into the library this app ships
(checked by searching the binary): curl and freeglut, which MuPDF uses only for
its own viewer programs. Some listed components (Gumbo, MuJS) may also be
absent from this build; their licences are kept here to be safe.
