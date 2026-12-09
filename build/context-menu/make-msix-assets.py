"""Generate the PNG logos required by AppxManifest.xml.

Run from the repository root:
    py -3.14 build\\context-menu\\make-msix-assets.py

The renderer lives in build/make_icon.py so the MSIX tiles use the same
adaptive blue-tile artwork as the application icon.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if not (ROOT / "build" / "make_icon.py").is_file():
    candidate = Path.cwd()
    if (candidate / "build" / "make_icon.py").is_file():
        ROOT = candidate
if not (ROOT / "build" / "make_icon.py").is_file():
    raise SystemExit(
        "Could not find build/make_icon.py. Run this from the repository root."
    )
sys.path.insert(0, str(ROOT / "build"))

from make_icon import render  # noqa: E402

OUTPUT = HERE / "Assets"
TILES = {
    "Square44x44Logo.png": 44,
    "Square150x150Logo.png": 150,
    "StoreLogo.png": 50,
}


def main() -> int:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name, size in TILES.items():
        render(size).save(OUTPUT / name, format="PNG")
        print(f"wrote {OUTPUT / name} ({size}x{size})")

    icon = ROOT / "assets" / "lanshelf.ico"
    if not icon.is_file():
        raise SystemExit(f"icon not found: {icon}")
    shutil.copy2(icon, OUTPUT / "LanShelf.ico")
    print(f"copied {icon} -> {OUTPUT / 'LanShelf.ico'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
