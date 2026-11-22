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
guides/               8 how-to guides + index (4 for the app, 4 for the online editor)
release-notes.html
privacy.html          includes the advertising section AdSense requires
terms.html
assets/style.css      light and dark (follows the visitor's system), phone to desktop
assets/img/           screenshots (webp) and icons
downloads/            NOT committed (gitignored); not used now: the paid installer is
                      delivered by Lemon Squeezy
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
3. **Selling the app (9.90 USD, Lemon Squeezy).** The Windows app is paid
   only; the online editor stays free with ads. The site never hosts the
   installer: Lemon Squeezy stores it and sends the buyer the download link.
   * Open a Lemon Squeezy account and store (identity check and payout details
     are yours to do). Create a product at 9.90 USD, single payment, and upload
     `PDF-Text-Editor-1.1.0-Setup.exe` as its file.
   * Copy the product's checkout link into index.html, replacing
     `https://[your-store].lemonsqueezy.com/buy/[product-id]`.
   * Check the refund (14 days) and "updates to 1.x included" wording in
     terms.html and the FAQ against what you actually offer.
   * Lemon Squeezy is the merchant of record, so it collects VAT and sales
     tax. Fees are about 5% + 0.50 USD per sale (check current rates).
   * Selling an AGPL app is allowed, but every buyer may get the source and
     share it, including for free. A commercial MuPDF licence from Artifex
     avoids that (see point 2).
4. **Domain.** AdSense wants a site on your own domain (about 10–15 USD a year).
5. **Code signing.** Unsigned downloads get SmartScreen warnings, and some ad
   networks and browsers treat unsigned .exe downloads with suspicion. Signing is
   recommended before running ads.
6. **AdSense.**
   * Apply at adsense.google.com once the site is live on the domain. Approval
     needs original, useful content: there are eight guides; more always help.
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
