# Download website

A plain static site (HTML and CSS, no build step, no JavaScript, no cookies) for
downloading the Windows app, with guides that give AdSense reviewers real content.

```
index.html            home: features, download, FAQ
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
7. **Privacy page.** Remove the Advertising section if you don't run ads.

## Updating for a new version

Change the version and file name in index.html (hero line, Download section,
links) and add the notes to release-notes.html. Screenshots were taken from the
app with a sample letter; retake them if the window changes a lot.
