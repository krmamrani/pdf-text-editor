# Issue register

Severity: **S1** loses or corrupts the user's data, **S2** crash, freeze or
wrong result, **S3** slow or confusing, **S4** cosmetic.

## Fixed in this round

| ID | Sev | Problem | Root cause | Fix | Test |
|---|---|---|---|---|---|
| R1 | S1 | A save that failed half way could leave a damaged file or a stray `.tmp-save` file | Bytes went straight to a temp file and `os.replace`, with no flush to disk, no read-back and no cleanup on error | `safeio.atomic_write`: temp file in the same folder, fsync, read back, reopen and check page count and text, then one atomic replace; temp file always removed | `test_failed_save_keeps_original_intact`, `test_save_roundtrip_independent_readers` (checked with pypdf and pdftotext) |
| R2 | S1 | A crash or power cut lost every unsaved change | No autosave or recovery | Recovery copy written in the background 20 s after the last change, in the app's data folder (never next to the user's file, never for password-protected PDFs); offered at next start; deleted on save and on normal close; expires after 7 days | `test_recovery_after_crash`, `test_recovery_declined_deletes_copy`, `test_save_clears_recovery…`, `test_password_pdf_gets_no_recovery_copy` |
| R3 | S1 | Saving silently overwrote a file another program had changed since | No check of the file on disk | Size and time are remembered after each save; a mismatch asks first | `test_external_change_is_not_overwritten_silently` |
| R4 | S1 | Editing a digitally signed PDF broke the signature without a word | Signed fields were not detected | Signed fields found at open; one confirmation before the first change | `test_signed_pdf_warns_before_first_change` |
| R5 | S2 | Damaged PDFs opened silently with missing content | MuPDF repairs lazily and the app never asked | Every object is touched at open (capped at 20,000; about 155 ms for 15,000 objects); a repaired file shows a warning | `test_damaged_pdf_warns_on_open` |
| R6 | S2 | Empty files, non-PDFs and unreadable files gave raw library errors | No checks before MuPDF | Clear messages for empty, not-a-PDF, too damaged, no pages | `test_damaged_files_fail_cleanly_or_open_repaired` |
| R7 | S2 | Locked file, missing folder or full disk gave a technical error, and the message did not say whether the file was harmed | Generic exception text | `SaveError` with a plain-language reason, plus "Nothing on disk was changed" | `test_save_to_locked_file…`, `test_save_into_missing_folder…`, `test_failed_save_message…` |
| R8 | S2 | Every page turn, zoom step and edit froze the window for about 1.5 s | `update_controls` re-applied the same enabled or disabled state to about 100 ttk widgets, and each re-apply makes Tk redraw (about 10 ms each) | `ui.set_enabled` changes a widget only when its state really changes | Profile: idle redraw on page turn went from 1135 ms to 17 ms |
| R9 | S2 | Memory grew with every open and undo | The replaced document was never closed | `engine.restore` and `open_file` close the old document | `test_restore_closes_previous_document` |
| R10 | S3 | No logs, so field crashes could not be diagnosed | The windowed exe throws stdout away | Rotating `logs/app.log` and `logs/crash.log` (native crashes through faulthandler) in the data folder. Only code locations and error types are logged, never file names or document text. | `test_log_file_has_no_document_names` |
| R11 | S4 | Page images were tied to the first Tk window (broke in-process tests) | `PhotoImage` without `master` | `master=self.root` | whole safety suite |
| R12 | S3 | Undo kept a full uncompressed copy of the document per step (cap 512 MB) | Raw `tobytes()` snapshots | Snapshots are zlib-compressed (level 1) when a sample shows they shrink; scans are kept as is. 500-page text file: 4.6 MB → 1.1 MB per step | `test_undo_pack_roundtrip_text_and_incompressible`, t_box, t_gui_tools |
| R13 | S3 | Undo and save re-ran the damage scan on the app's own clean bytes | `_open` always touched every object | `_open(data, scan=False)` for undo snapshots and save copies; files from disk are still scanned | `test_damaged_pdf_warns_on_open`, reliability suite |
| R14 | S3 | No way to collect logs for support | — | Tools → Export diagnostics… (zip of logs and system facts; no documents or names) | `test_diagnostics_zip_has_logs_and_no_documents` |
| R15 | S3 | Mode tabs did not match the planned structure (Convert, Review) | — | Tabs are now File, Edit, Annotate, Pages, Forms, Tools (Ctrl+1–6) | t_box, t_extras, t_gui_tools |
| R16 | S3 | The window took about 20 s to appear on high-DPI screens (the exe is DPI-aware) | ttk tiles the middle of an "image" element across the whole widget; the 16-pixel rounded boxes behind buttons meant thousands of tiles per button, about 20 s of Tcl time in the first layout and paint | Rounded boxes are painted at 96 px with a stretchable middle, and the element's minimum size is set back to the small size, so buttons look the same (screenshots compared pixel for pixel) | In-process, DPI-aware, this machine: first layout 10.6 s → 0.55–0.72 s, first paint 8.9 s → 0.42–0.51 s; widget build unchanged at 1.3–1.6 s |
| R18 | S3 | Find on long documents was slow (500 pages: about 4 s, window frozen with no sign of progress) | Per-line duplicate check against every line of the page; a Rect object per character for match boxes; per-character Unicode lookups when reading text | Duplicates checked only among lines with the same text and only for lines that match; boxes from plain min/max; right-to-left check skips text below U+0590, number check stops at the first letter. The first search of a long document shows "Reading the text of page N of M" | Best of 6, 40 pages of long500: search 71 → 26 ms, reading text 648 → 548 ms. Results identical on the corpus (81,908 lines, ranges and matches) and on 30,000 random lines; `tests/test_search.py` |
| R19 | S3 | Every edit on a long document took over 1 s before anything happened, and Save was slow | Undo snapshots and saves went through PyMuPDF's `tobytes`, which writes through a Python file object a few bytes per call (about 528,000 calls for 3.8 MB) | `doc_bytes` writes into MuPDF's own buffer with exactly Document.save's options | Snapshot, best of 4: long500 1,192 → 81 ms, heavy_scans 355 → 240 ms. In the app, add text on long500 1.3–1.7 s → 0.28–0.56 s; save 1.6–2.5 s → 0.8–1.3 s (machine under other load, so ranges). Byte-identical output with a fixed ID across the corpus and option sets (`test_fast_writer_matches_pymupdf`) |
| R17 | S3 | No printing | — | File → Print… (Ctrl+P): Windows' print dialog (printer, page range, copies); pages drawn by MuPDF at up to 300 dpi and sent with GDI, turned to match the paper, oversized pages shrunk | `tests/test_printing.py`: prints an unsaved change through Microsoft Print to PDF and checks the page count and that the change is on the paper; the original file is unchanged |
| R20 | S4 | A damaged file (tests/corpus/truncated.pdf) saved with a password could not be read back ("cycle in page tree"); Save's check caught it and the original was kept, but the user only got an error | The file lists 20 pages but only 14 were written. MuPDF shows the missing ones as empty pages, but objects added later (font subsetting, encryption) took their free numbers, so the page tree pointed into itself | At open, a repaired file's links to missing objects are mended: missing pages become real empty pages of the size MuPDF showed, other links are dropped or set to null. Runs only for files MuPDF had to repair; the repair warning is still shown | `test_cut_off_file_saves_with_password` (saves with and without a password; 20 pages, same text and page sizes) |
| R21 | S3 | Every edit, undo and redo wrote a full copy of the document for the undo list, even when nothing had changed since the last copy (heavy_scans.pdf: 160–220 ms per copy) | The copy was always rewritten from MuPDF | The bytes last read or written are given back while MuPDF reports no change since (`doc.is_dirty`); a file that opened repaired, locked or changed gets no such shortcut. heavy_scans.pdf, app level, wall time, 3 runs, 13 Nov 2026: copy 160–220 ms → 0; add text 377–421 → 194–309 ms; undo/redo after the first 489–565 → 297–466 ms. The first undo after an edit still writes one copy | `test_snapshot_reuse_always_matches_the_document` (5 files incl. damaged and password-protected; 25 random edits, rotations, annotations, undos, saves and reads each; the reused bytes must always open to what the document shows) |
| R22 | S2 | Found while testing R21, before release: reading `needs_pass` after a successful password check makes PyMuPDF show password-protected pages with no text | — | The engine reads it only once, before the password check | `test_password_file_shows_its_text` |
| R23 | S4 | The Annotate comment list showed the wrong text for highlights, underlines and strike-outs ("n Monday 2", "Thank you for March at 9:00 i") | The excerpt was read from the annotation's padded rectangle, which also covers letters and words around the marked text | `tools.list_annots` reads only the characters whose centre lies inside the annotation's quads, line by line | `test_markup_comment_shows_only_the_marked_words` (two-line highlight, underline and strike-out, on a normal and a rotated page), t_gui_tools |

## Measured (engine level, median of 5, this machine, 8 Nov 2026)

| File | Step | Before this round | After |
|---|---|---|---|
| long500 (500 text pages) | full save | 1820 ms | 780–950 ms |
| heavy_scans (scanned pages, 88 MB) | full save | 1400 ms | 1130–1220 ms |
| heavy_scans | snapshot for undo | 1996 ms (compressing scans) | 447 ms |
| heavy_scans | undo (restore) | 380 ms | 37 ms |
| long500 | undo (restore) | over 390 ms (the damage scan alone took 390 ms) | 9–16 ms |

UI-level timings for page turn, zoom and edit are in `bench/after_source.json`.
Start-up time could not be compared: runs varied from 4.7 to 11.7 s on this
machine, both before and after.

## Open

| ID | Sev | Problem | Plan |
|---|---|---|---|
| O2 | S3 | Undo still reopens a full copy of the document per step. Copies are no longer rewritten when nothing changed (R21), but on heavy_scans.pdf undo and redo still take about 0.3–0.5 s (0.5–0.7 s for the first undo after an edit), mostly reopening the copy and drawing the page | Cache the drawn page; or MuPDF's journalling (undo inside the engine) |
| O3 | S3 | Pages are rendered on the UI thread; very large pages can stall it | Render in a worker, show a low-resolution preview first |
| O5 | — | No compare, no form-field creation, no certificate signing (see COMPETITORS.md) | Product decision |
| O6 | S3 | UI: mode tabs done; keyboard-only and screen-reader review and a 150–200 % DPI check still to do | Next phase |

## Blockers (need you)

* **Licence:** PyMuPDF and MuPDF are AGPL-3.0. Selling a closed-source app needs a
  commercial licence from Artifex, or the full source must be published under the AGPL.
* **Code signing:** no certificate or Trusted Signing account is configured, so the exe and any installer are **unsigned**.
* **Installer:** built with Inno Setup 6.7.3 (`installer/PDF Text Editor.iss`). Its licence allows commercial use free of charge; the authors *request* that commercial users buy a licence (jrsoftware.org/isorder.php). Your call.
* **Licence texts:** added on 8 Nov (AGPL-3.0 from gnu.org; MuPDF and its bundled libraries and fonts from the MuPDF 1.28.5 source). Having the texts does not solve the AGPL obligation above.
