"""Make the Google Play images for PDF Text Editor.

    python make_store_images.py                 # icon and feature graphic
    python make_store_images.py SHOTS_FOLDER    # also crop phone screenshots

The icon copies res/drawable/ic_launcher_foreground.xml (same shapes, same
colours). Screenshots are 1080 x 2400 captures from the emulator. The status
bar and the navigation bar are cut off, and the rest is fitted into 1080 x 1920
(Play accepts only 16:9 or 9:16 phone screenshots).

Needs Pillow. Uses a font that ships with the system (Segoe UI on Windows,
DejaVu Sans elsewhere); no font is bundled.
"""
import math
import os
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
INDIGO = (0x43, 0x38, 0xCA)
GRAD_START = (0x63, 0x66, 0xF1)  # ic_launcher_background.xml, top left
GRAD_END = (0x37, 0x30, 0xA3)  # bottom right
FOLD = (0xC7, 0xD2, 0xFE)
LINE = (0xB4, 0xB8, 0xD6)
WHITE = (255, 255, 255)
SHADOW = (0, 0, 0, 0x33)
PENCIL = {  # colour: polygon, in viewport units
    (0xFD, 0xE6, 0x8A): [(52, 58), (60.13, 59.77), (53.77, 66.13)],  # wood
    (0x1E, 0x1B, 0x4B): [(52, 58), (54.91, 58.63), (52.63, 60.91)],  # lead
    (0xF5, 0x9E, 0x0B): [(60.13, 59.77), (73.56, 73.2), (70.38, 76.38), (56.95, 62.95)],
    (0xD9, 0x77, 0x06): [(56.95, 62.95), (70.38, 76.38), (67.2, 79.56), (53.77, 66.13)],
    (0xFB, 0x71, 0x85): [(73.56, 73.2), (76.39, 76.03), (70.03, 82.39), (67.2, 79.56)],  # eraser
}
SS = 4  # supersampling for smooth edges

SHOTS = [  # (file from the emulator, name in store/screenshots)
    ("store-1-start.png", "1-start.png"),
    ("store-3-edit.png", "2-change-line.png"),
    ("store-4-sign.png", "3-sign.png"),
    ("store-5-signed.png", "4-signed.png"),
    ("store-6-dark.png", "5-dark.png"),
]
STATUS_BAR, NAV_BAR = 128, 2274  # rows kept: STATUS_BAR .. NAV_BAR
SHOT_SIZE = (1080, 1920)  # Play: phone screenshots must be 16:9 or 9:16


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


def gradient(w, h, x_of, y_of, span):
    """Diagonal gradient; x_of/y_of map pixels to the unit used by span."""
    sw, sh = max(2, w // 16), max(2, h // 16)  # small, then scaled up smoothly
    g = Image.new("RGB", (sw, sh))
    px = g.load()
    for j in range(sh):
        for i in range(sw):
            t = min(1, max(0, (x_of(i * w / sw) + y_of(j * h / sh)) / span))
            px[i, j] = tuple(int(GRAD_START[k] + (GRAD_END[k] - GRAD_START[k]) * t) for k in range(3))
    return g.resize((w, h), Image.BICUBIC)


def page_outline(dx=0, dy=0):
    """M33,24 h27 l10,10 v43 a3,3 ... (ic_launcher_foreground.xml), as points."""
    def arc(cx, cy, a0, a1):
        return [(cx + dx + 3 * math.cos(math.radians(a)), cy + dy + 3 * math.sin(math.radians(a)))
                for a in range(a0, a1 + 1, 10)]
    return ([(33 + dx, 24 + dy), (60 + dx, 24 + dy), (70 + dx, 34 + dy)]
            + arc(67, 77, 0, 90) + arc(33, 77, 90, 180) + arc(33, 27, 180, 270))


def draw_document(img, ox, oy, s):
    """The launcher glyph on img; (ox, oy) is the viewport origin, s the scale."""
    def pt(points):
        return [(ox + x * s, oy + y * s) for x, y in points]

    def r(x0, y0, x1, y1, fill):
        d.rectangle(pt([(x0, y0), (x1, y1)]), fill=fill)

    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).polygon(pt(page_outline(1, 2)), fill=SHADOW)
    img.paste(Image.alpha_composite(img.convert("RGBA"), shadow).convert("RGB"))
    d = ImageDraw.Draw(img)
    d.polygon(pt(page_outline()), fill=WHITE)
    d.polygon(pt([(60, 24), (70, 34), (63, 34)] + [(60, 31)]), fill=FOLD)
    for y in (42, 49):
        r(36, y, 62, y + 3, LINE)
    r(36, 66, 52, 69, LINE)
    r(36, 56, 51, 61, INDIGO)  # the line being changed
    for colour, poly in PENCIL.items():
        d.polygon(pt(poly), fill=colour)


def icon(path):
    n = 512 * SS
    # Show the middle 84 of the 108 viewport: the page fills the icon like the
    # launcher icon does, with room left for Play's rounded corners.
    s = n / 84
    img = gradient(n, n, lambda x: x / s + 12, lambda y: y / s + 12, 216)
    draw_document(img, -12 * s, -12 * s, s)
    img.resize((512, 512), Image.LANCZOS).save(path, optimize=True)


def feature(path):
    w, h = 1024 * SS, 500 * SS
    img = gradient(w, h, lambda x: x, lambda y: y, w + h)
    s = 4.4 * SS
    draw_document(img, 80 * SS - 30 * s, h / 2 - 53 * s, s)
    d = ImageDraw.Draw(img)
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
        # Play wants exactly 9:16. Keep the whole screen: scale it to 1920 high
        # and fill the side margins with the colour of the screen's own edge.
        h = SHOT_SIZE[1]
        w = round(im.width * h / im.height)
        edge = im.crop((0, 0, 1, im.height)).resize((1, 1), Image.BOX).getpixel((0, 0))
        canvas = Image.new("RGB", SHOT_SIZE, edge)
        canvas.paste(im.resize((w, h), Image.LANCZOS), ((SHOT_SIZE[0] - w) // 2, 0))
        im = canvas
        im.save(os.path.join(out, dest), optimize=True)
        print("screenshots/%s %dx%d" % ((dest,) + im.size))


if __name__ == "__main__":
    icon(os.path.join(HERE, "icon-512.png"))
    feature(os.path.join(HERE, "feature-graphic-1024x500.png"))
    print("icon-512.png, feature-graphic-1024x500.png")
    if len(sys.argv) > 1:
        screenshots(sys.argv[1])
