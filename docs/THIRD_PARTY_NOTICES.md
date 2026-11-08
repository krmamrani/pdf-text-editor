# Third-party software in PDF Text Editor

The Windows build bundles the components below. This list was made from the
files inside the PyInstaller build folder (`dist/PDF Text Editor/_internal`)
on 8 November 2026. Check it again whenever a dependency is upgraded.

| Component | Version | Licence | Where the licence text is |
|---|---|---|---|
| PyMuPDF and MuPDF (Artifex) | PyMuPDF 2.0, MuPDF 1.28.5 | **GNU AGPL-3.0**, or a commercial licence from Artifex | `licenses/AGPL-3.0.txt` (from gnu.org) and `licenses/mupdf-thirdparty/MuPDF-COPYING.txt` |
| Third-party libraries built into MuPDF (FreeType, HarfBuzz, libjpeg, OpenJPEG, jbig2dec, lcms2, zlib, Gumbo, Tesseract, Leptonica and others) | as shipped in the PyMuPDF 2.0 wheel | Mixed: FTL or GPL-2, MIT, IJG, BSD, ISC, AGPL, zlib, Apache-2.0, SIL OFL (fonts) | `licenses/mupdf-thirdparty/` (copied from the MuPDF 1.28.5 source release; its README lists each one) |
| Python runtime | 3.14.10 | PSF License 2 | `licenses/Python-LICENSE.txt` (also covers the bzip2, libffi and other notices that ship with the Windows build of Python) |
| Tcl/Tk (`tcl90.dll`, `tcl9tk90.dll`) | 9.0 | Tcl/Tk licence (BSD-style) | `licenses/Tcl-Tk-license.terms.txt` (copied from the Python 3.14 install) |
| OpenSSL (`libcrypto-3.dll`, `libssl-3.dll`) | 3.x, as shipped with Python | Apache-2.0 | covered in part by `Python-LICENSE.txt`; the full Apache-2.0 text is in `licenses/mupdf-thirdparty/tesseract.txt` |
| Microsoft Visual C++ runtime (`VCRUNTIME140*.dll`, `MSVCP140.dll`) | as shipped with Python | Microsoft redistributable terms | `Python-LICENSE.txt`, section "Additional Conditions for this Windows binary build" |
| PyInstaller bootloader | 6.22.3 | GPL-2.0-or-later **with an exception** that allows it in programs under any licence | not required to ship |

## Open before any public release

1. **The licence decision comes first.** While the app uses PyMuPDF under the AGPL,
   anyone who receives the app must also be able to get its complete source
   code under the AGPL. Selling it as a closed program requires a commercial
   licence from Artifex. Nothing here changes that.
2. Done on 8 Nov 2026: the AGPL-3.0 text and the licences of MuPDF's bundled
   libraries and fonts are in `licenses/` and are installed with the app.
3. Show this file, or a link to it, from Help → About.
