"""Make the stand-in GradeCast icon (Robert, 12 Nov 2026, end of alpha M2: "Make a simple GradeCast mark").

    python impressable-pwa/scripts/make_stand_in_icon.py      (needs Pillow; impressable-node's .venv has it)

Writes public/images/pwa-192x192.png and pwa-512x512.png: "GC" in the wordmark's colours (G light, C gold,
slanted like the wordmark) on the app's dark background. The letters sit inside the middle 60% so the icon
survives being cut to a circle or a rounded square on a phone's home screen ("maskable"). It replaces the
LongBox Technologies artwork until real GradeCast artwork exists; run it again only to change the stand-in.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parents[1]
OUT = HERE / "public" / "images"
BACKGROUND = (15, 18, 21)          # #0f1215, the dark theme colour in index.html
LIGHT = (231, 236, 244)            # #e7ecf4, the wordmark's "GRADE"
GOLD = (233, 185, 73)              # #e9b949, the wordmark's "CAST" in the dark theme
FONTS = ("/System/Library/Fonts/Supplemental/Arial Black.ttf", "/Library/Fonts/Arial Black.ttf")
CANVAS = 1024


def font(size: int) -> ImageFont.FreeTypeFont:
    for candidate in FONTS:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    raise SystemExit("Arial Black was not found; set FONTS to a heavy sans-serif font")


def draw() -> Image.Image:
    letters = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    pen = ImageDraw.Draw(letters)
    face = font(430)
    widths = [pen.textbbox((0, 0), letter, font=face) for letter in "GC"]
    gap = -18
    total = sum(box[2] - box[0] for box in widths) + gap
    height = max(box[3] - box[1] for box in widths)
    x = (CANVAS - total) / 2
    y = (CANVAS - height) / 2 - widths[0][1]
    for letter, box, colour in zip("GC", widths, (LIGHT, GOLD)):
        pen.text((x - box[0], y), letter, font=face, fill=colour)
        x += box[2] - box[0] + gap
    # Slant to the right like the italic wordmark, keeping the middle where it was.
    shear = 0.18
    letters = letters.transform(letters.size, Image.AFFINE, (1, shear, -shear * CANVAS / 2, 0, 1, 0), Image.BICUBIC)
    icon = Image.new("RGB", (CANVAS, CANVAS), BACKGROUND)
    icon.paste(letters, (0, 0), letters)
    return icon


def main() -> None:
    big = draw()
    for size in (192, 512):
        path = OUT / f"pwa-{size}x{size}.png"
        big.resize((size, size), Image.LANCZOS).save(path, optimize=True)
        print(f"wrote {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
