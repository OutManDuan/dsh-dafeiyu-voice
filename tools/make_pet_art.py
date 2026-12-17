#!/usr/bin/env python3
"""Prepare the user-supplied desktop-pet illustration for the transparent WPF window.

This script does NOT redraw or restyle the character.  It copies the original
reference picture to ``pet/assets/reference.png`` (600x600 PNG) and removes the
flat white background to produce ``pet/assets/character.png`` with alpha.

Background removal:
* Pure-white connected regions (RGB >= 250, low saturation) with at least 60
  pixels are cleared.  This removes both the outer background and white pockets
  enclosed by hair curves / the ahoge loop.
* Two 1-pixel cleanup passes grow the transparent mask into immediately adjacent
  light, desaturated anti-aliased fringe pixels.  Dark outlines, the white lace
  headband and clothing are preserved.

Usage (needs Pillow + numpy):
    python tools/make_pet_art.py
    python tools/make_pet_art.py --source C:\\path\\to\\provided-image.bmp
"""
from __future__ import annotations

import argparse
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "pet" / "assets"
REFERENCE = ASSETS / "reference.png"
CHARACTER = ASSETS / "character.png"
TARGET_SIZE = (600, 600)


def clear_background(source: Path) -> tuple[Image.Image, dict]:
    image = Image.open(source).convert("RGB")
    if image.size != TARGET_SIZE:
        image = image.resize(TARGET_SIZE, Image.Resampling.LANCZOS)
    arr = np.asarray(image).astype(np.int16)
    height, width = arr.shape[:2]

    near_white = (
        (arr[..., 0] >= 250)
        & (arr[..., 1] >= 250)
        & (arr[..., 2] >= 250)
        & ((arr.max(axis=2) - arr.min(axis=2)) <= 4)
    )
    seen = np.zeros((height, width), dtype=bool)
    removed = np.zeros((height, width), dtype=bool)
    components = []
    for start_y in range(height):
        for start_x in range(width):
            if not near_white[start_y, start_x] or seen[start_y, start_x]:
                continue
            queue = deque([(start_y, start_x)])
            seen[start_y, start_x] = True
            points = []
            while queue:
                y, x = queue.popleft()
                points.append((y, x))
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < height and 0 <= nx < width and near_white[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        queue.append((ny, nx))
            if len(points) >= 60:
                components.append(len(points))
                for y, x in points:
                    removed[y, x] = True

    # Erode the anti-aliased white fringe by up to two light, low-saturation pixels.
    for _ in range(2):
        previous = removed.copy()
        for axis in (0, 1):
            shifted = np.roll(previous, 1, axis=axis)
            if axis == 0:
                shifted[0, :] = False
            else:
                shifted[:, 0] = False
            adjacent_light = (
                (arr[..., 0] >= 238)
                & (arr[..., 1] >= 238)
                & (arr[..., 2] >= 238)
                & ((arr.max(axis=2) - arr.min(axis=2)) <= 18)
            )
            removed |= shifted & adjacent_light
        # roll-based neighbor in the opposite direction
        for axis in (0, 1):
            shifted = np.roll(previous, -1, axis=axis)
            if axis == 0:
                shifted[-1, :] = False
            else:
                shifted[:, -1] = False
            adjacent_light = (
                (arr[..., 0] >= 238)
                & (arr[..., 1] >= 238)
                & (arr[..., 2] >= 238)
                & ((arr.max(axis=2) - arr.min(axis=2)) <= 18)
            )
            removed |= shifted & adjacent_light

    alpha = np.where(removed, 0, 255).astype(np.uint8)
    rgba = np.dstack([arr.astype(np.uint8), alpha])
    return Image.fromarray(rgba, "RGBA"), {"removed_regions": len(components), "removed_fraction": float(removed.mean())}


def main() -> None:
    parser = argparse.ArgumentParser(description="Matte the user-supplied pet reference image")
    parser.add_argument("--source", help="optional path to the original BMP/PNG; refreshes reference.png")
    args = parser.parse_args()
    ASSETS.mkdir(parents=True, exist_ok=True)
    if args.source:
        source = Path(args.source)
        image = Image.open(source).convert("RGB")
        if image.size != TARGET_SIZE:
            image = image.resize(TARGET_SIZE, Image.Resampling.LANCZOS)
        image.save(REFERENCE, "PNG", optimize=True)
        print(f"reference <- {source} ({REFERENCE.stat().st_size} bytes)")
    if not REFERENCE.exists():
        raise SystemExit(f"missing {REFERENCE}; pass --source once to seed it")
    character, stats = clear_background(REFERENCE)
    character.save(CHARACTER, "PNG", optimize=True)
    print(
        f"character: {character.size}, bbox={character.getbbox()}, "
        f"removed_regions={stats['removed_regions']}, removed={stats['removed_fraction']:.1%}; "
        f"{CHARACTER.stat().st_size} bytes"
    )


if __name__ == "__main__":
    main()
