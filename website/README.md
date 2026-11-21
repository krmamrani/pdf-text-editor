# Website: online editor and Windows download

A plain static site (no build step, no cookies) with a free online PDF editor,
the Windows app download, and guides that give AdSense reviewers real content.
Only the editor page uses JavaScript.

```
index.html            home: features, download, FAQ
editor/               free online editor (runs fully in the browser, nothing uploaded)
  editor.js           the editor; pdf.js draws pages, pdf-lib writes the result
  vendor/             pdf.js 4.10.38 (Apache-2.0) and pdf-lib 1.17.1 (MIT), with
                      their licence files; served from this site, no CDN
guides/               4 how-to guides + index
release-notes.html
privacy.html          includes the advertising section AdSense requires
terms.html
assets/style.css      light and dark (follows the visitor's system), phone to desktop
assets/img/           screenshots (webp) and icons
downloads/            NOT committed (gitignored): put the installer here for local preview
```

Preview locally: `python -m http.server 8000` inside `website/`, then open
http://localhost:8000.

## Before publishing (your decisions and your accounts)

Nothing here has been published, registered or signed up for.

1. **Fill in the placeholders.** Search for `EDIT:` and `[`: your name or
   business, contact email, country, the publish date, and the source-code link.
2. **AGPL.** The app uses MuPDF/PyMuPDF (AGPL-3.0). Offering it for download
   means either publishing the app's full source (and linking it from terms.html),
   or buying a commercial licence from Artifex. Decide this before going live.
3. **Hosting the installer.** The installer is about 46 MB. Cloudflare Pages
   allows at most 25 MB per file, so host the site there (or on GitHub Pages /
   Netlify) and put the installer on **GitHub Releases** (up to 2 GB per file).
   Then change the two `downloads/PDF-Text-Editor-1.1.0-Setup.exe` links in
   index.html to the Release asset URL.
4. **Domain.** AdSense wants a site on your own domain (about 10–15 USD a year).
5. **Code signing.** Unsigned downloads get SmartScreen warnings, and some ad
   networks and browsers treat unsigned .exe downloads with suspicion. Signing is
   recommended before running ads.
6. **AdSense.**
   * Apply at adsense.google.com once the site is live on the domain. Approval
     needs original, useful content: the four guides are a start; more guides help.
   * Paste the AdSense script where index.html says `AdSense:` (and in the same
     place on the other pages), and ad units where it says `AdSense slot`.
   * Add an `ads.txt` file at the site root with the line AdSense gives you
     (`google.com, pub-XXXXXXXXXXXXXXXX, DIRECT, f08c47fec0942fa0`).
   * For visitors in the EEA, UK and Switzerland, turn on AdSense's own consent
     message (Privacy & messaging → European regulations). The privacy page
     already says consent is asked there.
   * AdSense policy: never place ads so they look like the download button, and
     never ask people to click ads.
   * On the editor page, put ads only below the editor (where it says
     `AdSense slot`), never in the toolbar or between the pages.
7. **Privacy page.** Remove the Advertising section if you don't run ads.

## Online editor: what it does and doesn't do

It opens a PDF, draws it with pdf.js, and keeps every change as a list of
items. Download rebuilds the file with pdf-lib, checks that it opens with the
right page count, and saves `<name>-edited.pdf`. Tested in the browser with
generated sample files: edit text (font, bold and colour taken from the
original; background colour sampled), add text, highlight, white-out,
signature, rotate, reorder, delete and merge pages, undo and redo, find, zoom,
rotated pages, and a 375 px phone width.

Limits, also stated on the page: changed text is covered and rewritten, so the
old words stay in the file; standard fonts only; Latin characters only for
typing; no password-protected PDFs and no form filling.

## Updating for a new version

Change the version and file name in index.html (hero line, Download section,
links) and add the notes to release-notes.html. Screenshots were taken from the
app with a sample letter; retake them if the window changes a lot.
