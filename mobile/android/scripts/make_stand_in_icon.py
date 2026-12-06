"""Make the Android app's stand-in GradeCast icon (alpha plan M4.6; decision 13, Robert, 12 Nov 2026).

    impressable-node/.venv/bin/python mobile/android/scripts/make_stand_in_icon.py      (needs Pillow)

The same mark as the web app's icon (impressable-pwa/scripts/make_stand_in_icon.py, which draws it): "GC"
in the wordmark's colours on the dark background. Android draws launcher icons from two layers (minSdk 29,
so no older PNG icons are needed): the dark colour as the background and this image as the foreground, at
108 dp in each density. The mark is shrunk to 88% so the letters stay inside the 66 dp circle Android
keeps uncut whatever shape the phone gives its icons. Run it again only to change the stand-in.
"""
import importlib.util
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
RES = ROOT / "mobile/android/app/src/main/res"
DENSITIES = {"mdpi": 1.0, "hdpi": 1.5, "xhdpi": 2.0, "xxhdpi": 3.0, "xxxhdpi": 4.0}


def web_mark():
    spec = importlib.util.spec_from_file_location("web_icon", ROOT / "impressable-pwa/scripts/make_stand_in_icon.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> None:
    mark = web_mark()
    # The web mark fills its middle 60%; Android cuts round icons to a 61% circle, so its corners would be
    # clipped. Shrink it to 88% on the same dark ground, which keeps every corner inside the circle.
    drawn = mark.draw()
    big = Image.new("RGB", drawn.size, mark.BACKGROUND)
    inner = round(drawn.size[0] * 0.88)
    offset = (drawn.size[0] - inner) // 2
    big.paste(drawn.resize((inner, inner), Image.LANCZOS), (offset, offset))
    for name, scale in DENSITIES.items():
        size = round(108 * scale)
        folder = RES / f"mipmap-{name}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "ic_launcher_foreground.png"
        big.resize((size, size), Image.LANCZOS).save(path, optimize=True)
        print(f"wrote {path.relative_to(ROOT)} ({size}x{size})")
    background = "#{:02x}{:02x}{:02x}".format(*mark.BACKGROUND)
    (RES / "values").mkdir(parents=True, exist_ok=True)
    (RES / "values/ic_launcher_background.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
        f'    <!-- The dark theme colour behind the stand-in GradeCast mark (scripts/make_stand_in_icon.py). -->\n'
        f'    <color name="ic_launcher_background">{background}</color>\n</resources>\n')
    adaptive = ('<?xml version="1.0" encoding="utf-8"?>\n'
                '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
                '    <background android:drawable="@color/ic_launcher_background" />\n'
                '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
                '</adaptive-icon>\n')
    (RES / "mipmap-anydpi-v26").mkdir(parents=True, exist_ok=True)
    for name in ("ic_launcher", "ic_launcher_round"):
        (RES / f"mipmap-anydpi-v26/{name}.xml").write_text(adaptive)
    print("wrote the adaptive icon (mipmap-anydpi-v26) and its background colour")


if __name__ == "__main__":
    main()
