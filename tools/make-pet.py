"""Build the chirp bird as a Hermes pet (8x9 sprite atlas, 6 frames per state).

The same chubby bird as the app icon, animated: idle bob/blink, run flap (both
directions), wave, jump, failed slump, waiting tilt, review tilt.

  python tools/make-pet.py            # writes app/assets/pet/chirp/{pet.json,spritesheet.webp}
  python tools/make-pet.py --install  # also installs into <HERMES_HOME>/pets/chirp
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
FRAME_W, FRAME_H = 192, 208
COLS, ROWS = 8, 9
SS = 2  # supersample per axis
TEAL = (47, 212, 200)
TEAL_DARK = (24, 150, 143)
TEAL_LIGHT = (120, 236, 227)
INK = (9, 17, 21)
BELLY = (18, 58, 62)
BEAK = (255, 176, 87)
BEAK_DARK = (214, 128, 48)


def draw_bird(*, wing: float = 0.0, bob: float = 0.0, tilt: float = 0.0,
              eye: str = "open", crest: float = 1.0, lean: float = 0.0,
              flip: bool = False, jump: float = 0.0) -> Image.Image:
    """One 192x208 RGBA frame. wing/lean/crest are multipliers, bob/jump px at 1x."""
    w, h = FRAME_W * SS, FRAME_H * SS
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = SS
    cx = 0.48 * w
    cy = 0.60 * h + bob * s + jump * s
    body_rx = 0.29 * w
    body_ry = 0.25 * h
    # tail
    d.polygon([(cx - body_rx * 0.9, cy - 0.01 * h),
               (0.12 * w, cy - 0.11 * h),
               (0.14 * w, cy + 0.09 * h),
               (cx - body_rx * 0.8, cy + 0.08 * h)], fill=TEAL_DARK)
    # body
    d.ellipse((cx - body_rx, cy - body_ry, cx + body_rx, cy + body_ry), fill=TEAL)
    # belly
    d.ellipse((cx - body_rx * 0.53, cy - body_ry * 0.30,
               cx + body_rx * 0.53, cy + body_ry * 0.72), fill=BELLY)
    # wing (lifted by `wing`)
    wx = cx - body_rx * 0.60
    wy = cy - body_ry * (0.55 + 0.45 * wing)
    d.ellipse((wx, wy, wx + body_rx * 0.92, wy + body_ry * 1.02), fill=TEAL_DARK)
    # head
    head_r = 0.18 * w
    hx = cx + body_rx * 0.62
    hy = cy - body_ry * 0.80 - 0.02 * h
    d.ellipse((hx - head_r, hy - head_r, hx + head_r, hy + head_r), fill=TEAL)
    # crest
    d.polygon([(hx - head_r * 0.35, hy - head_r * 0.92),
               (hx + head_r * 0.02, hy - head_r * (1.55 + 0.25 * crest)),
               (hx + head_r * 0.42, hy - head_r * 0.78)], fill=TEAL_LIGHT)
    # beak
    beak_x = hx + head_r * 0.90
    d.polygon([(beak_x, hy - head_r * 0.18),
               (beak_x + head_r * 0.95, hy + head_r * 0.02),
               (beak_x, hy + head_r * 0.22)], fill=BEAK)
    d.polygon([(beak_x, hy + head_r * 0.24),
               (beak_x + head_r * 0.62, hy + head_r * 0.46),
               (beak_x, hy + head_r * 0.52)], fill=BEAK_DARK)
    # eye
    ex = hx + head_r * 0.30
    ey = hy - head_r * 0.18
    if eye == "open":
        er = head_r * 0.16
        d.ellipse((ex - er, ey - er, ex + er, ey + er), fill=INK)
        hr = er * 0.35
        d.ellipse((ex - er * 0.7 - hr, ey - er * 0.7 - hr,
                   ex - er * 0.7 + hr, ey - er * 0.7 + hr), fill=(255, 255, 255))
    elif eye == "closed":
        d.line((ex - head_r * 0.18, ey, ex + head_r * 0.18, ey), fill=INK,
               width=max(1, round(head_r * 0.09)))
    elif eye == "dead":
        d.line((ex - head_r * 0.16, ey - head_r * 0.16, ex + head_r * 0.16, ey + head_r * 0.16),
               fill=INK, width=max(1, round(head_r * 0.11)))
        d.line((ex - head_r * 0.16, ey + head_r * 0.16, ex + head_r * 0.16, ey - head_r * 0.16),
               fill=INK, width=max(1, round(head_r * 0.11)))
    # feet
    for dx in (-body_rx * 0.18, body_rx * 0.18):
        x = cx + dx
        d.line((x, cy + body_ry * 0.92, x, cy + body_ry * 1.20), fill=BEAK_DARK,
               width=max(1, round(0.018 * w)))
    frame = img.resize((FRAME_W, FRAME_H), Image.LANCZOS)
    if abs(lean) > 0.01:
        frame = frame.rotate(-lean, resample=Image.BICUBIC, center=(FRAME_W * 0.48, FRAME_H * 0.74))
    if abs(tilt) > 0.01:
        frame = frame.rotate(-tilt, resample=Image.BICUBIC, center=(FRAME_W * 0.48, FRAME_H * 0.74))
    if flip:
        frame = frame.transpose(Image.FLIP_LEFT_RIGHT)
    return frame


def row_frames(row: int) -> list[Image.Image]:
    frames = []
    for i in range(6):
        phase = i / 6.0 * math.tau
        if row == 0:  # idle
            frames.append(draw_bird(bob=math.sin(phase) * 1.6,
                                    eye="closed" if i == 4 else "open"))
        elif row in (1, 7):  # running-right / running
            frames.append(draw_bird(wing=0.6 + 0.4 * math.sin(phase), bob=math.sin(phase * 2) * 1.5,
                                    lean=4.0))
        elif row == 2:  # running-left
            frames.append(draw_bird(wing=0.6 + 0.4 * math.sin(phase), bob=math.sin(phase * 2) * 1.5,
                                    lean=4.0, flip=True))
        elif row == 3:  # waving
            frames.append(draw_bird(wing=0.75 + 0.25 * math.sin(phase), tilt=-7.0,
                                    bob=math.sin(phase) * 1.2, crest=1.15))
        elif row == 4:  # jumping
            arc = ((-math.cos(phase)) + 1) / 2  # 0..1..0
            frames.append(draw_bird(jump=-22.0 * arc, wing=0.55, crest=1.2))
        elif row == 5:  # failed
            frames.append(draw_bird(bob=5.0, tilt=10.0, eye="dead", crest=0.4, wing=0.1))
        elif row == 6:  # waiting
            frames.append(draw_bird(tilt=-8.0, eye="closed" if i % 3 == 2 else "open",
                                    bob=math.sin(phase) * 0.8, crest=0.8))
        else:  # review
            frames.append(draw_bird(tilt=-10.0, wing=0.35, bob=math.sin(phase) * 1.0, crest=1.05))
    return frames


def build_sheet() -> Image.Image:
    sheet = Image.new("RGBA", (FRAME_W * COLS, FRAME_H * ROWS), (0, 0, 0, 0))
    for row in range(ROWS):
        frames = row_frames(row)
        for col in range(COLS):
            sheet.paste(frames[col if col < 6 else 5], (col * FRAME_W, row * FRAME_H))
    return sheet


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--install", action="store_true")
    args = parser.parse_args()
    out = ROOT / "app" / "assets" / "pet" / "chirp"
    out.mkdir(parents=True, exist_ok=True)
    sheet = build_sheet()
    sheet.save(out / "spritesheet.webp", "WEBP", lossless=True, quality=100, method=6, exact=True)
    meta = {
        "id": "chirp",
        "displayName": "Chirp",
        "description": "The chirp bird: a small teal songbird that sits by the prompt.",
        "spritesheetPath": "spritesheet.webp",
        "createdBy": "generator",
    }
    (out / "pet.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out} ({sheet.width}x{sheet.height})")
    if args.install:
        home = Path(os.environ.get("HERMES_HOME") or "")
        if not home or not home.is_dir():
            raise SystemExit("HERMES_HOME is not set; cannot install")
        target = home / "pets" / "chirp"
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out / "pet.json", target / "pet.json")
        shutil.copy2(out / "spritesheet.webp", target / "spritesheet.webp")
        print(f"installed {target}")


if __name__ == "__main__":
    main()
