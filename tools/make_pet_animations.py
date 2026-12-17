"""Build transparent frame strips for the desktop pet from the DSH whale-girl series.

Source sheets are from the DeepSeek whale-girl "蓝毛小女仆" (dsh-pet) animation
series, converted to transparent WebP spritesheets by hunmer/aboutme-pets:
  https://github.com/PC2005-cloud/dsh-pet
  https://github.com/hunmer/aboutme-pets  (pets/dsh/spritesheet/*.webp)
See pet/assets/sheets/README.md for attribution and usage notes.

Each output PNG is a horizontal strip of 60 square RGBA frames (144 px each,
12 fps, every second source frame from the 120-frame/12 fps loops).  The
desktop pet crops one frame at a time with WPF CroppedBitmap.

Usage: python tools/make_pet_animations.py
"""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SHEETS = ROOT / "pet" / "assets" / "sheets"
OUT = ROOT / "pet" / "assets" / "states"

FRAME_SIZE = 144
FPS = 12
SOURCE_FRAME = (640, 360)
COLUMNS = 8
TOTAL_FRAMES = 120
FRAME_STEP = 2
# The error animation is shorter in the upstream sheet (59 frames, 8 rows).
STATE_LAYOUT = {"error": {"rows": 8, "frameCount": 59}}
# Common square crop in the 640x360 source frame, covering the character's
# full motion range for all seven selected actions.
CROP_BOX = (150, 10, 490, 350)

STATE_SOURCES = {
    "idle": ("待机呼吸休闲", "平静的呼吸，待命中"),
    "waiting": ("东张西望", "左右张望，等待说话"),
    "working": ("工作状态-思考冒泡", "头顶冒问号，正在思考"),
    "replying": ("点击回应-开心跃动", "开心跃动、飘小爱心，回复中"),
    "starting": ("超大伸懒腰", "伸懒腰打哈欠，启动中"),
    "error": ("工作状态-垂头叹气冒汗", "垂头叹气冒汗，出错了"),
    "paused": ("原地小憩沉眠", "闭眼打盹冒泡泡，已暂停"),
}


def build() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {
        "frameSize": FRAME_SIZE,
        "fps": FPS,
        "sourceFrame": {"width": SOURCE_FRAME[0], "height": SOURCE_FRAME[1], "columns": COLUMNS, "rows": 15},
        "sourceStep": FRAME_STEP,
        "cropBox": list(CROP_BOX),
        "source": "PC2005-cloud/dsh-pet via hunmer/aboutme-pets (pets/dsh)",
        "states": {},
    }
    for state, (action, purpose) in STATE_SOURCES.items():
        source = SHEETS / f"{state}.webp"
        if not source.exists():
            raise SystemExit(f"missing source sheet: {source}")
        sheet = Image.open(source).convert("RGBA")
        layout = STATE_LAYOUT.get(state, {"rows": 15, "frameCount": TOTAL_FRAMES})
        total_frames = layout["frameCount"]
        expected = (SOURCE_FRAME[0] * COLUMNS, SOURCE_FRAME[1] * layout["rows"])
        if sheet.size != expected:
            raise SystemExit(f"{source.name}: unexpected size {sheet.size}, expected {expected}")
        indices = list(range(0, total_frames, FRAME_STEP))
        strip = Image.new("RGBA", (FRAME_SIZE * len(indices), FRAME_SIZE), (0, 0, 0, 0))
        for j, idx in enumerate(indices):
            col, row = idx % COLUMNS, idx // COLUMNS
            frame = sheet.crop(
                (col * SOURCE_FRAME[0], row * SOURCE_FRAME[1], (col + 1) * SOURCE_FRAME[0], (row + 1) * SOURCE_FRAME[1])
            )
            frame = frame.crop(CROP_BOX).resize((FRAME_SIZE, FRAME_SIZE), Image.Resampling.LANCZOS)
            strip.paste(frame, (j * FRAME_SIZE, 0))
        target = OUT / f"{state}.png"
        strip.save(target, "PNG", optimize=True)
        manifest["states"][state] = {
            "file": f"{state}.png",
            "frames": len(indices),
            "sourceAction": action,
            "purpose": purpose,
            "sourceFile": f"sheets/{state}.webp",
            "sourceFrameCount": total_frames,
            "sourceRows": layout["rows"],
        }
        print(f"{state}: {len(indices)} frames, {target.stat().st_size} bytes  <- {action}")
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    build()
