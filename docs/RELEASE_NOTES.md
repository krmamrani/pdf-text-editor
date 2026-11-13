# PDF Text Editor 1.1.0: release notes

As with any editor, keep a copy of important PDFs. The Windows build is **not
code-signed**, so Windows SmartScreen will warn the first time it runs.

## Installing

Run `PDF-Text-Editor-1.1.0-Setup.exe`. It installs for your Windows account
only (no administrator prompt) unless you choose all users. It adds a Start menu
entry, and optionally a desktop icon and an "Open with" entry for PDF files; it
does not change your default PDF program. Uninstall from Windows Settings → Apps.
Your settings and any crash-recovery copies in `%APPDATA%\PDF Text Editor` are
kept on uninstall, because a recovery copy may hold unsaved work; delete that
folder by hand if you no longer need it.

## Your work is safer

* **Saving can no longer damage a file.** The app writes to a temporary file in
  the same folder, reads it back, checks the pages and text, and only then
  replaces the original. If anything fails, the original is untouched and the
  message says so.
* **Crash recovery.** Unsaved changes are copied to the app's own data folder
  20 seconds after you stop editing. After a crash or power cut the app offers
  them back at the next start. Password-protected PDFs are never copied.
* **Warnings before harm:** before saving over a file another program changed,
  before the first change to a digitally signed PDF (the change breaks the
  signature), and when a damaged PDF had to be repaired to open.
* **Clear messages** for empty or non-PDF files, locked files, missing folders
  and full disks.
* **Cut-off PDFs can be saved with a password.** A file that lists pages it
  never finished writing now gets real empty pages in their place, so saving
  it (with or without a password) gives a file that opens again.

## Faster

* Turning a page, zooming and editing no longer freeze the window for about
  1.5 seconds. Page turns now take about 50 ms on text documents
  (measurements in `docs/ISSUES.md`).
* Undo steps are kept compressed, so long editing sessions use less memory.
* Long documents: each edit and each Save no longer spend a second or more
  copying the file first (500 pages: about 1.2 s down to under 0.1 s for
  that copy). Find is faster, and the first search of a long document shows
  which page it is reading.
* Large scanned files: adding text, undo and redo are quicker, because the
  undo list no longer rewrites a copy of the document when nothing has
  changed since the last one (on the test file, adding text went from about
  0.4 s to about 0.2–0.3 s; undo and redo saving about 0.1–0.2 s each).
* The window appears much sooner on high-DPI screens: the first layout and paint
  went from about 19 seconds to about 1 second on the test machine.

## Printing

* **File → Print…** (Ctrl+P) with Windows' print dialog: printer, page range
  and copies. It prints the document as it is now, unsaved changes included.

## New layout

* Mode tabs along the top: **File, Edit, Annotate, Pages, Forms, Tools**
  (Ctrl+1 to Ctrl+6). Each shows its tools in the side panel.
* Light and dark themes (Tools → Theme…).

## Support

* **Tools → Export diagnostics…** saves a zip with the app's log files and basic
  system facts for a support request. It never contains your documents, file
  names or signature. Nothing is sent anywhere; you choose where the zip goes.
* Logs record code locations and error types only, never document text or names.

## Known limits

* No comparing two PDFs, no creating new form fields, and no certificate
  (digital ID) signatures.
* Printing sends each page as a picture (up to 300 dpi), so very fine print can
  look slightly softer than from a program that sends the PDF to the printer.
* Saving a very large document (500 pages) takes about 0.8-1 second, because
  each save is written to a temporary file and checked before it replaces the
  original. Documents made of large scanned images take about 1.2 seconds.
* Opening the window takes several seconds on some PCs (see O1 in ISSUES.md).
* See `docs/ISSUES.md` for the full list.
