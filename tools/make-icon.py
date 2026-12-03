"""Render chirp's bird mark into app/assets (PNGs + a multi-size .ico).

The mark is drawn from primitives at 4x and downsampled, so the 16 px tray
glyph stays legible. Run: python tools/make-icon.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "app" / "assets"
S = 4  # supersample factor
TEAL = (47, 212, 200)
TEAL_DARK = (24, 150, 143)
TEAL_LIGHT = (120, 236, 227)
INK = (9, 17, 21)
BELLY = (18, 58, 62)


def _box(size: int):
    return round(size * S)


def render(size: int) -> Image.Image:
    """A chubby perched bird facing right, teal on a dark rounded square."""
    n = _box(size)
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = n * 0.04
    radius = n * 0.22
    d.rounded_rectangle((pad, pad, n - pad, n - pad), radius=radius, fill=INK)
    # thin teal rim reads at 24 px and above
    if size >= 24:
        d.rounded_rectangle((pad, pad, n - pad, n - pad), radius=radius,
                            outline=(30, 92, 92), width=max(1, round(n * 0.012)))

    small = size <= 16
    cx = n * 0.47
    cy = n * 0.58
    body_rx = n * (0.29 if small else 0.27)
    body_ry = n * (0.25 if small else 0.23)
    # tail
    d.polygon([(cx - body_rx * 0.85, cy - n * 0.01),
               (n * 0.12, cy - n * 0.12),
               (n * 0.14, cy + n * 0.10),
               (cx - body_rx * 0.75, cy + n * 0.08)], fill=TEAL_DARK)
    # body
    d.ellipse((cx - body_rx, cy - body_ry, cx + body_rx, cy + body_ry), fill=TEAL)
    # belly highlight (costs pixels at 16 px, so skip there)
    if not small:
        d.ellipse((cx - body_rx * 0.55, cy - body_ry * 0.35,
                   cx + body_rx * 0.55, cy + body_ry * 0.75), fill=BELLY)
    # wing
    d.ellipse((cx - body_rx * 0.62, cy - body_ry * 0.55,
               cx + body_rx * 0.28, cy + body_ry * 0.42), fill=TEAL_DARK)
    # head
    head_r = n * (0.19 if small else 0.17)
    hx = cx + body_rx * 0.62
    hy = cy - body_ry * 0.78
    d.ellipse((hx - head_r, hy - head_r, hx + head_r, hy + head_r), fill=TEAL)
    # crest
    crest = 1.35 if small else 1.0
    d.polygon([(hx - head_r * 0.35, hy - head_r * 0.92),
               (hx + head_r * 0.05, hy - head_r * 1.55 * crest),
               (hx + head_r * 0.42, hy - head_r * 0.78)], fill=TEAL_LIGHT)
    # beak (open: two triangles)
    beak_x = hx + head_r * 0.92
    beak = 1.3 if small else 1.0
    upper = [(beak_x, hy - head_r * 0.18),
             (beak_x + head_r * 0.95 * beak, hy + head_r * 0.02),
             (beak_x, hy + head_r * 0.22)]
    lower = [(beak_x, hy + head_r * 0.24),
             (beak_x + head_r * 0.62 * beak, hy + head_r * 0.46),
             (beak_x, hy + head_r * 0.52)]
    d.polygon(upper, fill=(255, 176, 87))
    d.polygon(lower, fill=(214, 128, 48))
    # eye
    if not small:
        er = max(1, n * 0.028)
        ex = hx + head_r * 0.30
        ey = hy - head_r * 0.18
        d.ellipse((ex - er, ey - er, ex + er, ey + er), fill=INK)
    # feet
    if size >= 32:
        for dx in (-body_rx * 0.18, body_rx * 0.18):
            x = cx + dx
            d.line((x, cy + body_ry * 0.92, x, cy + body_ry * 1.22), fill=(214, 128, 48),
                   width=max(1, round(n * 0.018)))
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    sizes = (16, 24, 32, 48, 64, 128, 256)
    for size in sizes:
        render(size).save(OUT / f"chirp-{size}.png")
    master = render(256)
    master.save(OUT / "chirp.ico", sizes=[(s, s) for s in sizes])
    print(f"wrote {len(sizes)} pngs + chirp.ico to {OUT}")


if __name__ == "__main__":
    main()
