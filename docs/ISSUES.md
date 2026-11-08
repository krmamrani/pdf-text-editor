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

## Open

| ID | Sev | Problem | Plan |
|---|---|---|---|
| O1 | S3 | Startup is slow: about 5–7 s to the first window from source (`App` construction is 4.8 s) | Profile the UI build; create rarely used panels lazily |
| O2 | S3 | Undo keeps a whole copy of the document per step (up to 512 MB) | Keep only changed pages, or compress older snapshots |
| O3 | S3 | Pages are rendered on the UI thread; very large pages can stall it | Render in a worker, show a low-resolution preview first |
| O4 | S3 | No printing | Add Print via the Windows shell, or render to the printer |
| O5 | — | No compare, no form-field creation, no certificate signing (see COMPETITORS.md) | Product decision |
| O6 | S2 | UI redesign (ribbon tabs, panels, accessibility, high-DPI review) not started | Next phase |

## Blockers (need you)

* **Licence:** PyMuPDF and MuPDF are AGPL-3.0. Selling a closed-source app needs a
  commercial licence from Artifex, or the full source must be published under the AGPL.
* **Code signing:** no certificate or Trusted Signing account is configured, so the exe and any installer are **unsigned**.
* **Installer tool:** no installer builder (Inno Setup or WiX) is installed. Both are free, but downloading one needs your OK.
