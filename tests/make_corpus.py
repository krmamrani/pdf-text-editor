"""Build the synthetic test corpus in tests/corpus (all content is generated here).

    python tests/make_corpus.py
"""
import os
import random

import pymupdf

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "corpus")
FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")

EN = ("The quarterly report shows steady growth across all regions. Revenue rose by "
      "twelve percent while costs remained flat. ")
FR = "Le café de l'été est très apprécié. Où êtes-vous allé à Noël ? Garçon, ça coûte cher. "
AR = "مرحبا بكم في هذا المستند التجريبي. نحن نختبر النص العربي من اليمين إلى اليسار."


def text_pages(doc, n, label):
    for i in range(n):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 60), f"{label} - page {i + 1}", fontname="hebo", fontsize=16)
        y = 100
        for k in range(28):
            page.insert_text((72, y), (EN if k % 3 else FR)[:90], fontname="helv", fontsize=10.5)
            y += 24


def save(doc, name, **kw):
    path = os.path.join(OUT, name)
    doc.save(path, garbage=3, deflate=True, **kw)
    doc.close()
    return path


def main():
    os.makedirs(OUT, exist_ok=True)
    random.seed(7)

    d = pymupdf.open(); text_pages(d, 20, "Typical text"); save(d, "text20.pdf")
    d = pymupdf.open(); text_pages(d, 500, "Long document"); save(d, "long500.pdf")

    # high-resolution "scans": text drawn into 300 dpi greyscale images
    d = pymupdf.open()
    for i in range(8):
        src = pymupdf.open(); text_pages(src, 1, f"Scanned page {i + 1}")
        pix = src[0].get_pixmap(dpi=300, colorspace=pymupdf.csGRAY)
        page = d.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=pix.tobytes("png"))
        src.close()
    save(d, "scan_hires.pdf")

    # large: 24 photo-like colour scans (incompressible noise), about 40 MB
    d = pymupdf.open()
    for i in range(24):
        w, h = 1700, 2200
        pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, os.urandom(w * h * 3), False)
        page = d.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=pix.tobytes("jpeg", jpg_quality=70))
        page.insert_text((72, 60), f"Heavy page {i + 1}", fontname="hebo", fontsize=16)
    save(d, "heavy_scans.pdf")

    # mixed text and images
    d = pymupdf.open(); text_pages(d, 6, "Mixed")
    for page in d:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 300), False)
        pix.set_rect(pix.irect, (random.randrange(256), 120, 200))
        page.insert_image(pymupdf.Rect(300, 500, 520, 665), pixmap=pix)
    save(d, "mixed_images.pdf")

    # Arabic, French, English and mixed direction (shaped by insert_htmlbox)
    d = pymupdf.open()
    page = d.new_page(width=595, height=842)
    arch = pymupdf.Archive(FONTS)
    css = "* {font-family: Arial; font-size: 14px;}"
    html = (f"<p>{EN}</p><p>{FR}</p><p dir='rtl'>{AR}</p>"
            f"<p dir='rtl'>السعر 250 دينار (PDF Editor 2.0) هنا</p>")
    page.insert_htmlbox(pymupdf.Rect(60, 60, 535, 780), html, css=css, archive=arch)
    save(d, "multilingual.pdf")

    # forms, annotations, bookmarks and links
    d = pymupdf.open(); text_pages(d, 3, "Interactive")
    p = d[0]
    w = pymupdf.Widget(); w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT; w.field_name = "name"
    w.rect = pymupdf.Rect(72, 720, 300, 740); w.field_value = "Jane"; p.add_widget(w)
    w = pymupdf.Widget(); w.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX; w.field_name = "agree"
    w.rect = pymupdf.Rect(320, 720, 336, 736); w.field_value = True; p.add_widget(w)
    p.add_text_annot((500, 100), "A sticky note")
    p.add_highlight_annot(pymupdf.Rect(72, 90, 300, 106))
    p.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(72, 50, 200, 64), "page": 2})
    p.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 760, 200, 774),
                   "uri": "https://example.com/"})
    d.set_toc([[1, "Start", 1], [1, "Middle", 2], [2, "Detail", 2], [1, "End", 3]])
    save(d, "forms_annots.pdf")

    # password protected (user password "test")
    d = pymupdf.open(); text_pages(d, 2, "Secret")
    save(d, "password.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="test", owner_pw="owner")

    # "signed": a signature field carrying a signature dictionary (not a valid
    # cryptographic signature, but structurally what readers detect)
    d = pymupdf.open(); text_pages(d, 1, "Signed contract")
    w = pymupdf.Widget(); w.field_type = pymupdf.PDF_WIDGET_TYPE_SIGNATURE; w.field_name = "Signature1"
    w.rect = pymupdf.Rect(72, 740, 272, 790); d[0].add_widget(w)
    sig = d.get_new_xref()
    d.update_object(sig, "<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached "
                         "/ByteRange [0 0 0 0] /Contents <00> /Name (Test Signer) >>")
    for xref in d[0].annots(types=[pymupdf.PDF_ANNOT_WIDGET]) or []:
        pass
    for w in d[0].widgets():
        d.xref_set_key(w.xref, "V", f"{sig} 0 R")
    save(d, "signed.pdf")

    # damaged files
    good = open(os.path.join(OUT, "text20.pdf"), "rb").read()
    open(os.path.join(OUT, "truncated.pdf"), "wb").write(good[: len(good) * 6 // 10])
    bad = bytearray(good)
    for k in range(len(bad) // 3, len(bad) // 3 + 4000):
        bad[k] = random.randrange(256)
    open(os.path.join(OUT, "corrupted.pdf"), "wb").write(bytes(bad))
    open(os.path.join(OUT, "not_a_pdf.pdf"), "wb").write(b"PK\x03\x04 this is a zip, not a pdf" * 20)
    open(os.path.join(OUT, "empty.pdf"), "wb").write(b"")

    for name in sorted(os.listdir(OUT)):
        print(f"{name:22s} {os.path.getsize(os.path.join(OUT, name)):>11,d} bytes")


if __name__ == "__main__":
    main()
