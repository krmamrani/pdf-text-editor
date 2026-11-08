"""PDF Text Editor: edit and replace text in PDF files without losing quality."""
import sys

__version__ = "1.1.0b1"

# PyMuPDF loads its optional AI layout add-ons (pymupdf.layout, pymupdf4llm)
# whenever they are installed. They take seconds to load and are not used here.
for _name in ("pymupdf.layout", "pymupdf4llm"):
    sys.modules.setdefault(_name, None)
