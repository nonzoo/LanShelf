"""Build assets/lanshelf.ico from assets/lanshelf-logo.png.

The detailed logo is used for 60px and larger. Windows taskbars and title bars
use much smaller sizes, where the bookshelf collapses into a blob, so those
sizes use a simplified Wi-Fi and shelf mark drawn at the target resolution.

Run from anywhere:
    py -3.14 build\\make_icon.py
"""

from __future__ import annotations

import io
import struct
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "assets" / "lanshelf-logo.png"
OUTPUT = ROOT / "assets" / "lanshelf.ico"
SIZES = [
    16, 20, 24, 32, 36, 40, 48, 60, 64, 72, 96, 128, 192, 256
]
WIFI_ONLY_MAX = 24
SHELF_MAX = 48
SUPERSAMPLE = 4
BLUE = "#1f6feb"
WHITE = (255, 255, 255, 255)


def load_logo() -> Image.Image:
    """Return the supplied logo with its transparent border removed."""
    if not SOURCE.is_file():
        raise SystemExit(f"logo not found: {SOURCE}")
    with Image.open(SOURCE) as source:
        image = source.convert("RGBA")
    bbox = image.getchannel("A").getbbox()
    if bbox is None:
        raise SystemExit(f"logo is fully transparent: {SOURCE}")
    return image.crop(bbox)


def _tile(size: int) -> tuple[Image.Image, ImageDraw.ImageDraw, int]:
    total = size * SUPERSAMPLE
    image = Image.new("RGBA", (total, total), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin = max(1, round(size * 0.047)) * SUPERSAMPLE
    radius = max(1, round(size * 0.19)) * SUPERSAMPLE
    draw.rounded_rectangle(
        (margin, margin, total - margin, total - margin),
        radius=radius,
        fill=BLUE,
    )
    return image, draw, total


def _draw_wifi(
    draw: ImageDraw.ImageDraw,
    total: int,
    *,
    arcs: int,
    base_ratio: float,
    start: float,
    step: float,
) -> None:
    center_x = total // 2
    base_y = round(total * base_ratio)
    stroke = max(3, round(total * 0.06))
    dot = max(3, round(total * 0.038))
    for index in range(arcs):
        radius = round(total * (start + index * step))
        draw.arc(
            (center_x - radius, base_y - radius, center_x + radius, base_y + radius),
            start=205,
            end=335,
            fill=WHITE,
            width=stroke,
        )
    draw.ellipse(
        (center_x - dot, base_y - dot, center_x + dot, base_y + dot),
        fill=WHITE,
    )


def _draw_shelf(draw: ImageDraw.ImageDraw, total: int) -> None:
    left = round(total * 0.28)
    right = round(total * 0.72)
    top = round(total * 0.48)
    bottom = round(total * 0.88)
    stroke = max(3, round(total * 0.045))
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=stroke,
        outline=WHITE,
        width=stroke,
    )
    inner_left = left + stroke
    inner_right = right - stroke
    for ratio in (0.36, 0.66):
        y = top + round((bottom - top) * ratio)
        draw.line(
            (inner_left, y, inner_right, y),
            fill=WHITE,
            width=stroke,
        )


def _draw_logo(image: Image.Image, total: int) -> None:
    logo = load_logo()
    box = round(total * 0.82)
    logo.thumbnail((box, box), Image.Resampling.LANCZOS)
    glyph = Image.new("RGBA", logo.size, WHITE)
    glyph.putalpha(logo.getchannel("A"))
    image.alpha_composite(
        glyph,
        ((total - glyph.width) // 2, (total - glyph.height) // 2),
    )


def render(size: int) -> Image.Image:
    """Render one icon size with the detail appropriate for that size."""
    image, draw, total = _tile(size)
    if size <= WIFI_ONLY_MAX:
        _draw_wifi(
            draw,
            total,
            arcs=2 if size <= 16 else 3,
            base_ratio=0.58,
            start=0.15 if size <= 16 else 0.10,
            step=0.15 if size <= 16 else 0.09,
        )
    elif size <= SHELF_MAX:
        _draw_wifi(
            draw,
            total,
            arcs=3,
            base_ratio=0.40,
            start=0.10,
            step=0.09,
        )
        _draw_shelf(draw, total)
    else:
        _draw_logo(image, total)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def _single_entry(image: Image.Image) -> tuple[bytes, bytes]:
    buffer = io.BytesIO()
    image.save(buffer, format="ICO", sizes=[image.size])
    data = buffer.getvalue()
    count = struct.unpack_from("<HHH", data, 0)[2]
    if count != 1:
        raise RuntimeError(f"expected one ICO frame, got {count}")
    entry = data[6:22]
    fields = struct.unpack("<BBBBHHII", entry)
    offset = fields[-1]
    length = fields[-2]
    return entry, data[offset : offset + length]


def write_ico(images: list[Image.Image], path: Path) -> None:
    """Combine independently rendered sizes into one ICO file."""
    entries = []
    blobs = []
    for image in images:
        entry, blob = _single_entry(image)
        entries.append(entry)
        blobs.append(blob)

    offset = 6 + 16 * len(entries)
    directory = bytearray()
    for entry, blob in zip(entries, blobs):
        fields = struct.unpack("<BBBBHHII", entry)
        directory += struct.pack(
            "<BBBBHHII",
            fields[0],
            fields[1],
            fields[2],
            fields[3],
            fields[4],
            fields[5],
            len(blob),
            offset,
        )
        offset += len(blob)

    path.write_bytes(
        struct.pack("<HHH", 0, 1, len(entries))
        + bytes(directory)
        + b"".join(blobs)
    )


def main() -> int:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    write_ico([render(size) for size in SIZES], OUTPUT)
    print(f"wrote {OUTPUT} ({len(SIZES)} sizes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
