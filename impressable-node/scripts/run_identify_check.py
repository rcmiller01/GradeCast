import asyncio
import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

# Ensure project root is on path for service imports
ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

# Load comic_identification without triggering app.api __init__
comic_identification_path = ROOT / "app" / "api" / "comic_identification.py"
loader = importlib.machinery.SourceFileLoader(
    "comic_identification", str(comic_identification_path)
)
spec = importlib.util.spec_from_loader("comic_identification", loader)
comic_identification = importlib.util.module_from_spec(spec)
spec.loader.exec_module(comic_identification)

_ximilar_ocr = comic_identification._ximilar_ocr
_parse_comic_from_ocr = comic_identification._parse_comic_from_ocr

from app.services.unified_comic_search import get_unified_search


async def main() -> None:
    load_dotenv()

    # Use command-line arg for image, or default
    import sys as _sys
    if len(_sys.argv) > 1:
        image_path = Path(_sys.argv[1])
    else:
        image_path = Path(__file__).parents[1] / "data" / "test_images" / "7275439.jpg"
    
    if not image_path.exists():
        print(f"Image not found: {image_path}")
        return

    image_bytes = image_path.read_bytes()

    # Reload module to pick up changes
    import importlib
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "comic_identification_mod",
        ROOT / "app" / "api" / "comic_identification.py"
    )
    comic_identification_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(comic_identification_mod)
    _ximilar_ocr_fn = comic_identification_mod._ximilar_ocr
    _parse_comic_from_ocr_fn = comic_identification_mod._parse_comic_from_ocr

    ocr = await _ximilar_ocr_fn(image_bytes)
    parsed = _parse_comic_from_ocr_fn(ocr)

    print("OCR confidence:", ocr.confidence)
    print("Full text sample:", (ocr.full_text or "")[:200].replace("\n", " "))
    print("Region count:", len(ocr.regions))
    print("Regions with bbox:")
    for i, r in enumerate(ocr.regions[:12]):
        bb = r.bounding_box
        print(f"  [{i}] type={r.type} text='{r.text}' x={bb.x:.0f} y={bb.y:.0f} h={bb.height:.0f}")
    
    # Check if any region contains "comics"
    comics_regions = [r for r in ocr.regions if "comics" in r.text.lower()]
    print(f"Regions with 'comics': {[r.text for r in comics_regions]}")
    
    print("Parsed:", json.dumps(parsed, indent=2))

    search = get_unified_search()
    results = await search.search(
        series_name=parsed.get("title", ""),
        issue_number=parsed.get("issue_number"),
        publisher=None if parsed.get("publisher") == "Unknown" else parsed.get("publisher"),
        year=parsed.get("year"),
        limit=3,
    )

    print(f"Results count: {len(results)}")
    for idx, r in enumerate(results):
        print(f"[{idx}]", json.dumps(r.to_dict(), default=str, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
