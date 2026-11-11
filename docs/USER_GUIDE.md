# PDF Text Editor: user guide

PDF Text Editor changes the text in existing PDFs on Windows. It works fully
offline: nothing is uploaded, and no account is needed.

## The window

* **Mode tabs** along the top: File, Edit, Annotate, Pages, Forms, Tools.
  Ctrl+1 to Ctrl+6 switch between them. Each mode shows its tools in the
  side panel on the left.
* The page is in the middle. The panel on the right shows details for the
  current tool (text properties, comments, page thumbnails, form fields).

## Modes

| Mode | What is in it |
|---|---|
| File | Open…, Save as PDF…, Print…, Protected copy… (password), Document properties…; export pages as images, text as .txt, or chosen pages as a new PDF |
| Edit | Edit text (click a line and type), Add text, Add text block, Find & replace, Text properties; Add image, Redact area; Recognize text… for scanned pages |
| Annotate | Highlight, Underline, Strike out, Note, Draw; Rectangle, Ellipse, Line, Arrow; Comments & colors |
| Pages | Rotate, move up or down, insert a blank page or another PDF, extract, delete, crop and remove crop, page thumbnails |
| Forms | Fill form fields, place a drawn or picture signature, place the date |
| Tools | Redact area, Protected copy…, Recognize text…, Theme… (light or dark), Export diagnostics… |

## Keyboard shortcuts

| Keys | Action |
|---|---|
| Ctrl+O / Ctrl+S / Ctrl+Shift+S | Open / Save / Save as |
| Ctrl+Z / Ctrl+Y (or Ctrl+Shift+Z) | Undo / Redo |
| Ctrl+F / Ctrl+H | Find / Find & replace |
| Ctrl+T | Add text on/off |
| Ctrl+E | Export pages as images |
| Ctrl+P | Print |
| Ctrl++ / Ctrl+- | Zoom in / out |
| Ctrl+0 / Ctrl+9 | Fit width / Fit page |
| Ctrl+1 … Ctrl+6 | File, Edit, Annotate, Pages, Forms, Tools |

## Printing

**File → Print…** (Ctrl+P) opens Windows' print dialog: choose the printer,
all pages or a page range, and the number of copies. What prints is the
document as it is on screen, including changes you have not saved yet,
comments and filled form fields. Each page is turned to match the paper;
pages bigger than the printable area are shrunk to fit, smaller pages print
at their real size. Pages are sent as pictures of up to 300 dpi, so very
fine print may look a little softer than from a dedicated PDF printer
driver, and large jobs take longer to spool.

## Saving and safety

* **Save** verifies the new file before it replaces the old one. If saving
  fails, the original file is not changed, and the message says so.
* If another program changed the file since you opened it, the app asks
  before saving over it.
* Editing a **digitally signed** PDF breaks its signature. The app asks once
  before the first change.
* If a PDF was **damaged** and had to be repaired to open, the app tells you.
  Check the pages before you save.

## Crash recovery

While you have unsaved changes, a recovery copy is kept in the app's own data
folder (`%APPDATA%\PDF Text Editor\recovery`). After a crash, the app offers
it back the next time it starts. The copy is deleted when you save, when you
close normally, or after 7 days. Password-protected PDFs are never copied.

## Getting help

**Tools → Export diagnostics…** saves a zip with the app's logs and basic facts
about your computer. It does not contain your documents, file names or
signature. Attach it to your support request. The app never sends it itself.

## Known limits

No compare, no creating new form fields and no certificate
(digital ID) signatures in this version.
