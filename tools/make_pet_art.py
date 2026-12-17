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

    directions = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))

    def neighbour_union(mask: np.ndarray) -> np.ndarray:
        union = np.zeros_like(mask)
        for dy, dx in directions:
            shifted = np.roll(mask, (dy, dx), axis=(0, 1))
            if dy == 1:
                shifted[0, :] = False
            elif dy == -1:
                shifted[-1, :] = False
            if dx == 1:
                shifted[:, 0] = False
            elif dx == -1:
                shifted[:, -1] = False
            union |= shifted
        return union

    # Trim the anti-aliased white fringe by up to two light pixels.
    for _ in range(2):
        adjacent_light = (
            (arr[..., 0] >= 238)
            & (arr[..., 1] >= 238)
            & (arr[..., 2] >= 238)
            & ((arr.max(axis=2) - arr.min(axis=2)) <= 18)
        )
        removed |= neighbour_union(removed) & adjacent_light

    # Edge colour decontamination: opaque boundary pixels that are still pale are
    # blends of the art's dark outline and the old white background. Replace
    # them with the nearest dark interior pixel (crisp outline), and make
    # unresolved pale edge pixels transparent so no white halo remains.
    opaque = ~removed
    boundary = opaque & neighbour_union(removed)
    lum = arr.mean(axis=2)
    light_edge = boundary & (lum > 150)
    dark_source = opaque & (~boundary) & (lum < 150)
    nearest_y = np.full((height, width), -1, dtype=np.int32)
    nearest_x = np.full((height, width), -1, dtype=np.int32)
    queue = deque()
    for y, x in zip(*np.nonzero(dark_source)):
        nearest_y[y, x] = y
        nearest_x[y, x] = x
        queue.append((y, x))
    while queue:
        y, x = queue.popleft()
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny, nx = y + dy, x + dx
            if 0 <= ny < height and 0 <= nx < width and light_edge[ny, nx] and nearest_y[ny, nx] < 0:
                nearest_y[ny, nx] = nearest_y[y, x]
                nearest_x[ny, nx] = nearest_x[y, x]
                queue.append((ny, nx))
    ys, xs = np.nonzero(light_edge)
    resolved = nearest_y[ys, xs] >= 0
    rgb = arr.copy()
    if np.any(resolved):
        ry, rx = ys[resolved], xs[resolved]
        rgb[ry, rx] = arr[nearest_y[ry, rx], nearest_x[ry, rx]]
    unresolved = (~resolved).astype(np.int32)
    if np.any(unresolved):
        removed[ys[unresolved == 1], xs[unresolved == 1]] = True

    alpha = np.where(removed, 0, 255).astype(np.uint8)
    rgba = np.dstack([np.clip(np.rint(rgb), 0, 255).astype(np.uint8), alpha])
    return Image.fromarray(rgba, "RGBA"), {
        "removed_regions": len(components),
        "removed_fraction": float(removed.mean()),
        "recoloured_edge_pixels": int(resolved.sum()),
        "trimmed_fringe_pixels": int(unresolved.sum()),
    }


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
