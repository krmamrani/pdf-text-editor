"""Make the Google Play images for PDF Text Editor.

    python make_store_images.py                 # icon and feature graphic
    python make_store_images.py SHOTS_FOLDER    # also crop phone screenshots

The icon copies res/drawable/ic_launcher_foreground.xml (same shapes, same
colours). Screenshots are 1080 x 2400 captures from the emulator; Play allows
a long side of at most twice the short side, so the status bar and the
navigation bar are cut off.

Needs Pillow. Uses a font that ships with the system (Segoe UI on Windows,
DejaVu Sans elsewhere); no font is bundled.
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
INDIGO = (0x43, 0x38, 0xCA)
INDIGO_DARK = (0x31, 0x2E, 0x81)
FOLD = (0xD4, 0xD0, 0xFA)
LINE = (0xA3, 0xA6, 0xC4)
WHITE = (255, 255, 255)
SS = 4  # supersampling for smooth edges

SHOTS = [  # (file from the emulator, name in store/screenshots)
    ("store-1-start.png", "1-start.png"),
    ("store-3-edit.png", "2-change-line.png"),
    ("store-4-sign.png", "3-sign.png"),
    ("store-5-signed.png", "4-signed.png"),
    ("store-6-dark.png", "5-dark.png"),
]
STATUS_BAR, NAV_BAR = 128, 2274  # rows kept: STATUS_BAR .. NAV_BAR


def font(size, bold=False):
    names = ["segoeuib.ttf", "DejaVuSans-Bold.ttf"] if bold else ["segoeui.ttf", "DejaVuSans.ttf"]
    folders = [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
               "/usr/share/fonts/truetype/dejavu", "/Library/Fonts"]
    for n in names:
        for f in folders:
            p = os.path.join(f, n)
            if os.path.exists(p):
                return ImageFont.truetype(p, size)
    raise SystemExit("No system font found (looked for %s)" % ", ".join(names))


def draw_document(d, ox, oy, s):
    """The launcher glyph; (ox, oy) is the viewport origin, s the scale."""
    def r(x0, y0, x1, y1, fill, radius=0):
        box = [ox + x0 * s, oy + y0 * s, ox + x1 * s, oy + y1 * s]
        if radius:
            d.rounded_rectangle(box, radius * s, fill=fill)
        else:
            d.rectangle(box, fill=fill)

    # Page with a cut corner (M36,28 h28 l10,10 v42 ... rounded 2).
    r(34, 28, 74, 82, WHITE, 2)
    d.polygon([(ox + 64 * s, oy + 27 * s), (ox + 75 * s, oy + 27 * s), (ox + 75 * s, oy + 38 * s)], fill=INDIGO)
    d.polygon([(ox + 64 * s, oy + 28 * s), (ox + 74 * s, oy + 38 * s), (ox + 64 * s, oy + 38 * s)], fill=FOLD)
    for y in (44, 52):
        r(41, y, 67, y + 3, LINE)
    r(41, 68, 61, 71, LINE)
    r(40, 59, 62, 65, INDIGO)  # the line being changed
    r(64, 57, 66.5, 67, INDIGO)  # the text cursor


def icon(path):
    n = 512 * SS
    img = Image.new("RGB", (n, n), INDIGO)
    d = ImageDraw.Draw(img)
    # Show the middle 84 of the 108 viewport: the page fills the icon like the
    # launcher icon does, with room left for Play's rounded corners.
    s = n / 84
    draw_document(d, -12 * s, -12 * s, s)
    img.resize((512, 512), Image.LANCZOS).save(path, optimize=True)


def feature(path):
    w, h = 1024 * SS, 500 * SS
    img = Image.new("RGB", (w, h), INDIGO)
    d = ImageDraw.Draw(img)
    # A soft darker band on the right for depth.
    for i in range(w // 2):
        t = i / (w // 2)
        c = tuple(int(INDIGO[k] + (INDIGO_DARK[k] - INDIGO[k]) * t) for k in range(3))
        d.line([(w // 2 + i, 0), (w // 2 + i, h)], fill=c)
    s = 4.4 * SS
    draw_document(d, 80 * SS - 34 * s, h / 2 - 55 * s, s)
    x = 440 * SS
    d.text((x, 168 * SS), "PDF Text Editor", font=font(64 * SS, True), fill=WHITE)
    d.text((x, 262 * SS), "Change the text in your PDFs.", font=font(32 * SS), fill=WHITE)
    d.text((x, 306 * SS), "Offline. Your original stays unchanged.", font=font(26 * SS), fill=FOLD)
    img.resize((1024, 500), Image.LANCZOS).save(path, optimize=True)


def screenshots(src):
    out = os.path.join(HERE, "screenshots")
    os.makedirs(out, exist_ok=True)
    for name, dest in SHOTS:
        im = Image.open(os.path.join(src, name)).convert("RGB")
        if im.size != (1080, 2400):
            raise SystemExit("%s is %dx%d, expected 1080x2400" % ((name,) + im.size))
        im = im.crop((0, STATUS_BAR, 1080, NAV_BAR))
        assert max(im.size) <= 2 * min(im.size)
        im.save(os.path.join(out, dest), optimize=True)
        print("screenshots/%s %dx%d" % ((dest,) + im.size))


if __name__ == "__main__":
    icon(os.path.join(HERE, "icon-512.png"))
    feature(os.path.join(HERE, "feature-graphic-1024x500.png"))
    print("icon-512.png, feature-graphic-1024x500.png")
    if len(sys.argv) > 1:
        screenshots(sys.argv[1])
