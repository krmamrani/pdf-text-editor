"""Start PDF Text Editor (also the entry point of the packaged .exe)."""
import os
import sys

# A windowed .exe has no console: give libraries somewhere harmless to print.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))

from pdf_text_editor.app import main  # noqa: E402

if __name__ == "__main__":
    main()
