#!/usr/bin/env python3
"""Generate the original chibi desktop-pet sprites used by pet/desktop_pet.ps1.

The character is an original vector-style chibi drawing inspired by the
user-supplied blue-haired maid reference image (same palette and motifs: long
blue hair with cyan tips, big blue eyes, white frilly maid headband, blue bow,
navy/white maid outfit).  The reference image itself is not copied or
redistributed; every sprite is drawn procedurally with Pillow and supersampled.

Usage (needs Pillow 10+):
    <python-with-pillow> tools/make_pet_sprites.py
Outputs:
    pet/assets/idle.png
    pet/assets/waiting.png, waiting_blink.png
    pet/assets/working.png
    pet/assets/replying_0.png, replying_1.png, replying_2.png
    pet/assets/error.png
    docs/pet-states-preview.png  (contact sheet for the README)
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageFont
except ImportError as exc:  # pragma: no cover - dev tool guidance
    raise SystemExit("This sprite generator needs Pillow: pip install pillow") from exc

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "pet" / "assets"
DOCS_DIR = ROOT / "docs"
BASE = 480
SS = 3
SIZE = BASE * SS

# Palette derived from the reference character.
INK = (27, 36, 68)
SKIN = (255, 233, 222)
SKIN_SHADE = (247, 206, 193)
HAIR_TOP = (31, 47, 104)
HAIR_BOTTOM = (86, 137, 219)
HAIR_LIGHT = (119, 178, 255)
HAIR_TIP = (129, 222, 255)
WHITE = (255, 250, 251)
WHITE_SHADE = (221, 210, 239)
LILAC_LINE = (112, 100, 153)
DRESS_TOP = (48, 68, 125)
DRESS_BOTTOM = (31, 45, 87)
NAVY = (42, 63, 116)
BLUE_BOW = (54, 137, 222)
BLUE_BOW_LIGHT = (122, 196, 249)
GEM = (159, 232, 255)
GOLD = (233, 190, 103)
EYE_DARK = (23, 43, 91)
EYE_MID = (42, 104, 191)
EYE_LIGHT = (95, 214, 255)
MOUTH = (165, 63, 88)
MOUTH_LIGHT = (255, 158, 174)
BLUSH = (255, 173, 187)


def P(points):
    """Scale base-coordinate points to the supersampled canvas."""
    return [(int(round(x * SS)), int(round(y * SS))) for x, y in points]


def S(value):
    return int(round(value * SS))


def rgba(color, alpha=255):
    return (color[0], color[1], color[2], alpha)


def cubic(p0, p1, p2, p3, steps=24):
    """Sample a cubic Bezier curve (base coordinates)."""
    out = []
    for i in range(steps + 1):
        t = i / steps
        u = 1 - t
        x = u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0]
        y = u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1]
        out.append((x, y))
    return out


def path(start, segments, steps=24):
    """Closed path made of cubic segments: path(start, [(c1, c2, end), ...])."""
    pts = [start]
    cur = start
    for c1, c2, end in segments:
        pts.extend(cubic(cur, c1, c2, end, steps)[1:])
        cur = end
    return pts


def mirror_x(points, center=240):
    return [(2 * center - x, y) for x, y in points]


def linear_mask(top_color, bottom_color, bbox):
    """Vertical gradient RGBA image restricted later by putalpha."""
    x0, y0, x1, y1 = bbox
    width, height = max(1, x1 - x0), max(1, y1 - y0)
    gradient = Image.linear_gradient("L").resize((width, height), Image.Resampling.BILINEAR)
    layer = ImageOps.colorize(gradient, black=top_color, white=bottom_color).convert("RGBA")
    full = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    full.paste(layer, (x0, y0))
    return full


def add_mask(image, mask, fill=None, gradient=None, outline=INK, radius=2.2):
    """Composite a flat/gradient shape with an outer ink outline behind it."""
    box = mask.getbbox()
    if box is None:
        return
    if outline is not None:
        r = max(1, int(round(radius * SS)))
        dilated = mask.filter(ImageFilter.MaxFilter(2 * r + 1))
        ring = ImageChops.subtract(dilated, mask)
        layer = Image.new("RGBA", (SIZE, SIZE), rgba(outline))
        layer.putalpha(ring)
        image.alpha_composite(layer)
    if gradient is not None:
        layer = linear_mask(gradient[0], gradient[1], box)
    elif fill is not None:
        layer = Image.new("RGBA", (SIZE, SIZE), rgba(fill))
    else:
        return
    layer.putalpha(mask)
    image.alpha_composite(layer)


def ellipse_mask(box):
    mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(mask).ellipse(P([(box[0], box[1]), (box[2], box[3])]), fill=255)
    return mask


def roundrect_mask(box, radius):
    mask = Image.new("L", (SIZE, SIZE), 0)
    x0, y0, x1, y1 = box
    ImageDraw.Draw(mask).rounded_rectangle(
        [S(x0), S(y0), S(x1), S(y1)], radius=S(radius), fill=255,
    )
    return mask


def polygon_mask(points):
    mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(mask).polygon(P(points), fill=255)
    return mask


def union(*masks):
    result = masks[0]
    for other in masks[1:]:
        result = ImageChops.lighter(result, other)
    return result


def thick_line_draw(draw_obj, points, fill, width):
    draw_obj.line(P(points), fill=fill, width=S(width), joint="curve")
    r = S(width) / 2.0
    for x, y in (points[0], points[-1]):
        draw_obj.ellipse((S(x) - r, S(y) - r, S(x) + r, S(y) + r), fill=fill)


def capsule(draw_obj, points, width, fill, outline=INK, outline_width=2.4):
    thick_line_draw(draw_obj, points, outline, width + outline_width * 2)
    thick_line_draw(draw_obj, points, fill, width)


def line_curve(draw_obj, points, fill, width):
    thick_line_draw(draw_obj, points, fill, width)


def draw_highlight_curve(draw_obj, points, width=5):
    thick_line_draw(draw_obj, points, HAIR_LIGHT, width)


# --------------------------------------------------------------------- pieces
def draw_back_hair(image):
    left_lock = path(
        (134, 164),
        [
            ((84, 196), (55, 272), (76, 352)),
            ((84, 392), (96, 424), (107, 468)),
            ((120, 424), (128, 380), (128, 336)),
            ((144, 300), (160, 258), (169, 211)),
        ],
    )
    right_lock = mirror_x(left_lock)
    main = ellipse_mask((86, 58, 394, 418))
    mask = union(main, polygon_mask(left_lock), polygon_mask(right_lock))
    add_mask(image, mask, gradient=(HAIR_TOP, HAIR_BOTTOM), outline=INK, radius=2.6)

    # Cool cyan glow at the hair ends.
    for box in [(78, 400, 122, 470), (358, 400, 402, 470)]:
        tip = ImageChops.multiply(ellipse_mask(box), mask)
        add_mask(image, tip, fill=HAIR_TIP, outline=None)


def draw_fins(image):
    """Little blue fin / wing hair pieces by the ears (a motif from the reference)."""
    left = path(
        (131, 302),
        [
            ((102, 286), (78, 294), (60, 318)),
            ((78, 322), (88, 334), (96, 352)),
            ((76, 352), (66, 366), (64, 382)),
            ((92, 372), (118, 374), (139, 360)),
        ],
    )
    mask = union(polygon_mask(left), polygon_mask(mirror_x(left)))
    add_mask(image, mask, gradient=((44, 113, 207), (105, 196, 242)), outline=INK, radius=2.0)

    # White scalloped underside of each fin.
    left_white = path(
        (118, 344),
        [
            ((94, 342), (78, 356), (68, 374)),
            ((84, 370), (100, 370), (118, 360)),
        ],
    )
    white_mask = union(polygon_mask(left_white), polygon_mask(mirror_x(left_white)))
    add_mask(image, white_mask, fill=WHITE, outline=INK, radius=1.2)

    # Fin rays.
    d = ImageDraw.Draw(image)
    for sign in (-1, 1):
        for dx, dy in [(20, 30), (32, 44), (48, 58)]:
            x = 240 + sign * (112 + dx)
            line_curve(d, [(x, 320 + dy * 0.2), (x + sign * 12, 328 + dy * 0.55)], (46, 105, 180), 2.2)


def draw_body(image):
    d = ImageDraw.Draw(image)
    torso = ellipse_mask((140, 374, 340, 590))
    add_mask(image, torso, gradient=(DRESS_TOP, DRESS_BOTTOM), outline=INK, radius=2.4)

    # White puffy blouse sleeves at the shoulders.
    for cx in (153, 327):
        sleeve = ellipse_mask((cx - 34, 390, cx + 34, 458))
        add_mask(image, sleeve, fill=WHITE, outline=INK, radius=2.1)
        # soft petal lines on the puff
        for off in (-12, 0, 12):
            line_curve(d, cubic((cx + off * 0.35, 398), (cx + off, 418), (cx + off, 438), (cx + off * 1.3, 452), 10),
                       WHITE_SHADE, 2.4)

    # Neck and collar ruffle.
    neck = roundrect_mask((222, 342, 258, 402), 13)
    add_mask(image, neck, fill=SKIN_SHADE, outline=INK, radius=1.8)

    # White apron / bib panel.
    bib = roundrect_mask((203, 414, 277, 502), 15)
    add_mask(image, bib, fill=WHITE, outline=INK, radius=1.9)
    inner = roundrect_mask((214, 427, 266, 496), 10)
    add_mask(image, inner, fill=(255, 253, 252), outline=WHITE_SHADE, radius=1.0)

    # Scalloped ruffle along both sides of the bib.
    for y in (434, 454, 474, 494):
        for cx in (199, 281):
            scallop = ellipse_mask((cx - 8, y - 8, cx + 8, y + 8))
            add_mask(image, scallop, fill=WHITE, outline=INK, radius=1.0)
    # Tiny apron buttons.
    for cy in (457, 481):
        ellipse = ellipse_mask((237, cy - 4, 245, cy + 4))
        add_mask(image, ellipse, fill=(70, 95, 152), outline=None)

    # White wing collar.
    for pts in [
        [(223, 383), (193, 383), (206, 401), (229, 400)],
        [(257, 383), (287, 383), (274, 401), (251, 400)],
    ]:
        add_mask(image, polygon_mask(pts), fill=WHITE, outline=INK, radius=1.8)

    # Small navy neck bow with a blue jewel.
    left_loop = path((239, 405), [((222, 387), (200, 388), (199, 405)), ((203, 421), (224, 416), (239, 409))])
    right_loop = mirror_x(left_loop)
    add_mask(image, union(polygon_mask(left_loop), polygon_mask(right_loop)),
             gradient=((47, 85, 160), (66, 121, 203)), outline=INK, radius=1.8)
    for sign in (-1, 1):
        tail = [(240, 409), (240 + sign * 24, 428), (240 + sign * 12, 433), (238, 414)]
        add_mask(image, polygon_mask(tail), fill=NAVY, outline=INK, radius=1.4)
    gem = ellipse_mask((229, 396, 251, 418))
    add_mask(image, gem, fill=GEM, outline=GOLD, radius=2.2)
    d.ellipse(P([(234, 401), (240, 408)]), fill=WHITE)
    d.arc(P([(232, 399), (248, 415)]), 200, 320, fill=(255, 255, 255), width=S(2.0))


def draw_face(image, eyes="open", mouth="smile", brows="soft", blush=True):
    d = ImageDraw.Draw(image)
    face = ellipse_mask((145, 153, 335, 369))
    add_mask(image, face, fill=SKIN, outline=INK, radius=2.3)

    # Soft shadow under the fringe.
    fringe = ellipse_mask((152, 160, 328, 255))
    add_mask(image, fringe, fill=(249, 218, 207), outline=None)

    if blush:
        for cx in (183, 297):
            ellipse = ellipse_mask((cx - 24, 303, cx + 24, 323))
            add_mask(image, ellipse, fill=BLUSH, outline=None)

    draw_eyes(image, eyes)
    draw_brows(d, brows)
    draw_mouth(d, mouth)

    # Tiny nose shadow.
    d.arc(P([(234, 311), (246, 314)]), 30, 150, fill=(222, 156, 144), width=S(2.2))


def draw_eye_open(image, cx, cy, flip=1, sparkle=False, tired=False):
    d = ImageDraw.Draw(image)
    sclera = ellipse_mask((cx - 25, cy - 30 + (3 if tired else 0), cx + 25, cy + 30))
    add_mask(image, sclera, fill=(255, 254, 255), outline=INK, radius=1.9)

    iris_box = (cx - 19, cy - 25, cx + 19, cy + 27)
    add_mask(image, ellipse_mask(iris_box), gradient=(EYE_DARK, EYE_LIGHT), outline=(23, 46, 93), radius=1.6)
    # Lower glow and pupil.
    add_mask(image, ellipse_mask((cx - 13, cy + 6, cx + 13, cy + 25)), fill=(133, 234, 255), outline=None)
    add_mask(image, ellipse_mask((cx - 7, cy - 14, cx + 7, cy + 11)), fill=(21, 50, 107), outline=None)
    add_mask(image, ellipse_mask((cx - 8, cy - 8, cx + 8, cy + 4)), fill=(16, 37, 82), outline=None)

    # Catchlights.
    d.ellipse(P([(cx - 15, cy - 20), (cx - 5, cy - 10)]), fill=WHITE)
    d.ellipse(P([(cx + 7, cy + 10), (cx + 13, cy + 16)]), fill=(226, 248, 255))
    if sparkle:
        d.ellipse(P([(cx + 1, cy - 16), (cx + 5, cy - 12)]), fill=WHITE)

    # Thick upper lash with a side wing and a couple of lower lashes.
    lash = cubic((cx - 27, cy - 8), (cx - 20, cy - 34), (cx + 9, cy - 39), (cx + 27, cy - 14), 20)
    thick_line_draw(d, lash, INK, 5.2)
    thick_line_draw(d, [(cx + flip * 25, cy - 18), (cx + flip * 36, cy - 26)], INK, 4.0)
    thick_line_draw(d, [(cx + flip * 26, cy - 10), (cx + flip * 37, cy - 14)], INK, 3.2)
    thick_line_draw(d, [(cx + flip * 19, cy + 27), (cx + flip * 28, cy + 30)], INK, 2.6)


def draw_eye_closed(image, cx, cy, happy=False):
    d = ImageDraw.Draw(image)
    if happy:
        pts = cubic((cx - 24, cy + 4), (cx - 13, cy - 20), (cx + 14, cy - 21), (cx + 25, cy + 3), 18)
    else:
        pts = cubic((cx - 23, cy - 2), (cx - 12, cy + 20), (cx + 12, cy + 20), (cx + 23, cy - 2), 18)
    thick_line_draw(d, pts, INK, 4.8)
    sign = -1 if cx < 240 else 1
    thick_line_draw(d, [(cx + sign * 22, cy - 2), (cx + sign * 32, cy - 8)], INK, 3.2)
    if happy:
        thick_line_draw(d, [(cx - 16, cy + 10), (cx - 21, cy + 16)], INK, 2.4)


def draw_eyes(image, style):
    if style == "closed":
        draw_eye_closed(image, 202, 271, happy=False)
        draw_eye_closed(image, 280, 271, happy=False)
    elif style == "blink":
        draw_eye_closed(image, 202, 271, happy=False)
        draw_eye_closed(image, 280, 271, happy=False)
    elif style == "happy":
        draw_eye_closed(image, 202, 272, happy=True)
        draw_eye_closed(image, 282, 272, happy=True)
    elif style == "tired":
        draw_eye_open(image, 202, 274, flip=-1, tired=True)
        draw_eye_open(image, 280, 274, flip=1, tired=True)
    elif style == "sparkle":
        draw_eye_open(image, 202, 271, flip=-1, sparkle=True)
        draw_eye_open(image, 281, 271, flip=1, sparkle=True)
    else:
        draw_eye_open(image, 202, 271, flip=-1)
        draw_eye_open(image, 280, 271, flip=1)


def draw_brows(d, style):
    if style == "none":
        return
    if style == "worried":
        paths = [
            [(181, 226), (190, 217), (205, 218), (217, 226)],
            [(327, 226), (316, 217), (298, 218), (286, 226)],
        ]
    elif style == "focused":
        paths = [
            [(182, 222), (193, 220), (210, 226), (222, 232)],
            [(322, 220), (309, 222), (294, 227), (281, 232)],
        ]
    elif style == "raised":
        paths = [
            [(184, 217), (194, 208), (211, 210), (222, 219)],
            [(322, 216), (311, 207), (294, 209), (282, 219)],
        ]
    else:
        paths = [
            [(184, 229), (196, 222), (211, 223), (222, 230)],
            [(321, 228), (309, 221), (293, 222), (281, 230)],
        ]
    for pts in paths:
        line_curve(d, cubic(*pts, 16), (47, 58, 109), 3.2)


def draw_mouth(d, style):
    if style == "smile":
        line_curve(d, cubic((230, 330), (235, 338), (246, 338), (251, 330), 16), MOUTH, 3.2)
    elif style == "o":
        ellipse = ellipse_mask((232, 325, 249, 342))
        add_mask(d._image if hasattr(d, "_image") else _CURRENT_IMAGE[0], ellipse, fill=MOUTH, outline=INK, radius=1.3)
        _CURRENT_IMAGE[0].alpha_composite(_layer_ellipse((236, 333, 245, 340), MOUTH_LIGHT))
    elif style == "flat":
        line_curve(d, [(232, 333), (240, 331), (248, 333)], MOUTH, 3.2)
    elif style == "reply_small":
        line_curve(d, cubic((229, 329), (234, 338), (246, 338), (252, 329), 16), MOUTH, 3.2)
    elif style == "reply_mid":
        add_mask(_CURRENT_IMAGE[0], ellipse_mask((227, 324, 253, 344)), fill=MOUTH, outline=INK, radius=1.5)
        add_mask(_CURRENT_IMAGE[0], ellipse_mask((234, 335, 247, 343)), fill=MOUTH_LIGHT, outline=None)
    elif style == "reply_big":
        add_mask(_CURRENT_IMAGE[0], ellipse_mask((223, 322, 257, 347)), fill=MOUTH, outline=INK, radius=1.5)
        add_mask(_CURRENT_IMAGE[0], ellipse_mask((231, 336, 249, 345)), fill=MOUTH_LIGHT, outline=None)
    elif style == "worry":
        line_curve(d, [(230, 333), (236, 330), (242, 336), (248, 331), (252, 333)], MOUTH, 3.2)


_CURRENT_IMAGE = [None]


def _layer_ellipse(box, color):
    layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ImageDraw.Draw(layer).ellipse(P([(box[0], box[1]), (box[2], box[3])]), fill=rgba(color))
    return layer


def draw_front_hair(image):
    d = ImageDraw.Draw(image)

    left_side = path(
        (143, 188),
        [
            ((123, 236), (122, 286), (145, 319)),
            ((156, 281), (168, 238), (184, 197)),
        ],
    )
    add_mask(image, polygon_mask(left_side), gradient=(HAIR_TOP, HAIR_BOTTOM), outline=INK, radius=2.2)
    add_mask(image, polygon_mask(mirror_x(left_side)), gradient=(HAIR_TOP, HAIR_BOTTOM), outline=INK, radius=2.2)

    lobes = [
        path((178, 153), [((167, 199), (177, 240), (207, 259)), ((208, 223), (221, 188), (231, 152))]),
        path((222, 152), [((214, 194), (220, 226), (240, 243)), ((260, 226), (268, 193), (256, 152))]),
        path((301, 153), [((313, 199), (303, 240), (273, 259)), ((272, 223), (259, 188), (249, 152))]),
    ]
    masks = [polygon_mask(p) for p in lobes]
    mask = union(*masks)
    add_mask(image, mask, gradient=((34, 57, 128), (72, 128, 211)), outline=INK, radius=2.2)

    # Glossy streaks across the fringe.
    draw_highlight_curve(d, cubic((194, 190), (201, 182), (211, 179), (221, 181), 12), 5.0)
    draw_highlight_curve(d, cubic((236, 172), (244, 166), (252, 165), (260, 170), 12), 4.4)
    draw_highlight_curve(d, cubic((282, 185), (289, 181), (296, 183), (302, 188), 12), 4.6)
    draw_highlight_curve(d, cubic((131, 268), (139, 253), (151, 238), (161, 225), 12), 4.0)

    # Cool tips on the short side pieces.
    for box in [(136, 286, 155, 321), (325, 286, 344, 321)]:
        add_mask(image, ellipse_mask(box), fill=HAIR_TIP, outline=None)

    # Lift front hair edge a touch with a dark contour under the fringe.
    d.line(P(cubic((181, 236), (207, 247), (220, 224), (231, 220), 16) + cubic((234, 220), (251, 222), (263, 246), (296, 236), 16)),
           fill=INK, width=S(2.0))


def draw_ahoge(image):
    d = ImageDraw.Draw(image)
    pts = cubic((248, 125), (220, 66), (280, 38), (316, 64), 24) + cubic((316, 64), (338, 81), (318, 105), (298, 88), 24)[1:]
    thick_line_draw(d, pts, INK, 12.0)
    thick_line_draw(d, pts, (48, 84, 172), 7.2)


def draw_headband(image):
    d = ImageDraw.Draw(image)
    curve = cubic((120, 176), (226, 56), (270, 58), (360, 172), 36)
    # Soft lavender shadow under the band.
    thick_line_draw(d, [(x, y + 5) for x, y in curve], (201, 187, 231), 23.0)
    thick_line_draw(d, curve, LILAC_LINE, 21.0)
    thick_line_draw(d, curve, WHITE, 15.0)

    # Scalloped lace all along the headband.
    for index in range(1, 14):
        t = index / 14.0
        # de Casteljau point on the same cubic
        p0, p1, p2, p3 = (120, 176), (226, 56), (270, 58), (360, 172)
        u = 1 - t
        x = u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0]
        y = u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1]
        r = 14.5 if 0.12 < t < 0.88 else 13.0
        add_mask(image, ellipse_mask((x - r, y - r - 11, x + r, y + r - 11)), fill=WHITE, outline=LILAC_LINE, radius=1.4)
        d.ellipse(P([(x - 5, y - 10), (x + 5, y - 0)]), outline=(226, 214, 242), width=S(1.4))
    # A small ribbon knot at both headband ends.
    for cx, cy, sign in ((117, 174, -1), (363, 174, 1)):
        add_mask(image, ellipse_mask((cx - 8, cy - 8, cx + 8, cy + 8)), fill=WHITE, outline=LILAC_LINE, radius=1.3)


def draw_hair_bow(image):
    d = ImageDraw.Draw(image)
    left = path((345, 218), [((322, 195), (301, 201), (306, 221)), ((311, 238), (333, 230), (345, 222))])
    right = mirror_x(left, center=345)  # intentionally skewed bow on the right temple
    # Actually mirror around bow centre x=345, keeping the bow on the right side of the head.
    add_mask(image, union(polygon_mask(left), polygon_mask(right)),
             gradient=((38, 105, 197), (95, 178, 242)), outline=INK, radius=1.9)
    for sign in (-1, 1):
        tail = [(346, 222), (346 + sign * 24, 246), (346 + sign * 10, 251), (344, 228)]
        add_mask(image, polygon_mask(tail), fill=(47, 116, 207), outline=INK, radius=1.5)
    add_mask(image, ellipse_mask((333, 206, 357, 230)), fill=GEM, outline=GOLD, radius=2.2)
    d.ellipse(P([(339, 211), (346, 219)]), fill=WHITE)
    # Lighter inner loops.
    line_curve(d, cubic((329, 213), (322, 207), (317, 211), (320, 219), 10), BLUE_BOW_LIGHT, 2.6)
    line_curve(d, cubic((361, 214), (368, 207), (375, 208), (373, 215), 10), BLUE_BOW_LIGHT, 2.6)


def draw_sparkle(d, x, y, size, color):
    pts = []
    for i in range(8):
        angle = -math.pi / 2 + i * math.pi / 4
        r = size if i % 2 == 0 else size * 0.30
        pts.append((x + math.cos(angle) * r, y + math.sin(angle) * r))
    d.polygon(P(pts), fill=color)


def draw_waiting_details(image):
    d = ImageDraw.Draw(image)
    draw_sparkle(d, 323, 228, 11, (134, 227, 255))
    draw_sparkle(d, 120, 232, 8, (255, 235, 168))
    # Small listening arcs near the raised hand.
    for r, width in ((22, 3.0), (33, 2.5)):
        d.arc(P([(332 - r, 292 - r), (332 + r, 292 + r)]), 285, 40, fill=(69, 168, 225), width=S(width))


def draw_wave_arm(image, frame):
    d = ImageDraw.Draw(image)
    hands = {0: (350, 334), 1: (365, 296), 2: (354, 260)}
    hand = hands[frame]
    elbow = (348, 382)
    capsule(d, [(317, 415), elbow, hand], 23.0, NAVY, INK, 2.4)
    # White cuff and little hand.
    cuff = hand[0] * 0.20 + elbow[0] * 0.80, hand[1] * 0.20 + elbow[1] * 0.80
    add_mask(image, ellipse_mask((cuff[0] - 15, cuff[1] - 15, cuff[0] + 15, cuff[1] + 15)),
             fill=WHITE, outline=INK, radius=1.8)
    palm = ellipse_mask((hand[0] - 18, hand[1] - 18, hand[0] + 18, hand[1] + 18))
    add_mask(image, palm, fill=SKIN, outline=INK, radius=2.2)
    # Finger bumps and palm shadow.
    for off in (-8, 4):
        finger = ellipse_mask((hand[0] + off - 5, hand[1] - 22, hand[0] + off + 6, hand[1] - 8))
        add_mask(image, finger, fill=SKIN, outline=INK, radius=1.4)
    d.arc(P([(hand[0] - 7, hand[1] + 1), (hand[0] + 6, hand[1] + 10)]), 20, 150, fill=(213, 151, 144), width=S(2.0))

    # Motion curves when the hand is up.
    if frame >= 1:
        for r in (28, 40):
            d.arc(P([(hand[0] - r + 5, hand[1] - r), (hand[0] + r + 5, hand[1] + r)]), 275, 25,
                  fill=(73, 170, 228), width=S(3.0))
    if frame == 2:
        draw_sparkle(d, hand[0] + 26, hand[1] - 28, 9, (255, 223, 132))


def draw_listening_arm(image):
    d = ImageDraw.Draw(image)
    hand = (348, 320)
    elbow = (344, 381)
    capsule(d, [(317, 415), elbow, hand], 23.0, NAVY, INK, 2.4)
    add_mask(image, ellipse_mask((elbow[0] - 14, elbow[1] - 17, elbow[0] + 14, elbow[1] + 10)),
             fill=WHITE, outline=INK, radius=1.8)
    add_mask(image, ellipse_mask((hand[0] - 18, hand[1] - 18, hand[0] + 18, hand[1] + 18)),
             fill=SKIN, outline=INK, radius=2.2)
    # Cupped fingers toward the ear.
    for off in (-9, 0, 9):
        finger = ellipse_mask((hand[0] - 27 + off, hand[1] - 23, hand[0] - 10 + off, hand[1] - 5))
        add_mask(image, finger, fill=SKIN, outline=INK, radius=1.3)
    d.arc(P([(hand[0] - 8, hand[1] + 2), (hand[0] + 6, hand[1] + 11)]), 20, 150, fill=(213, 151, 144), width=S(2.0))


def draw_laptop(image):
    d = ImageDraw.Draw(image)
    # Arms reaching to the sides of the little laptop.
    for shoulder, hand in [((162, 428), (162, 463)), ((318, 428), (318, 463))]:
        capsule(d, [shoulder, hand], 21.0, NAVY, INK, 2.2)
        add_mask(image, ellipse_mask((hand[0] - 15, hand[1] - 15, hand[0] + 15, hand[1] + 15)),
                 fill=SKIN, outline=INK, radius=2.0)

    screen = roundrect_mask((174, 418, 306, 480), 12)
    add_mask(image, screen, fill=(25, 41, 82), outline=INK, radius=2.4)
    bezel = roundrect_mask((182, 426, 298, 472), 7)
    add_mask(image, bezel, fill=(30, 58, 109), outline=(92, 168, 230), radius=1.8)
    # Code lines on the laptop screen.
    for idx, (width, color) in enumerate([(58, (118, 231, 255)), (80, (255, 205, 125)), (44, (170, 245, 208))]):
        y = 436 + idx * 11
        line_curve(d, [(190, y), (190 + width, y)], color, 3.2)
    line_curve(d, [(253, 444), (270, 444)], (255, 151, 188), 3.2)
    # Keyboard base.
    base = polygon_mask([(165, 478), (315, 478), (325, 490), (155, 490)])
    add_mask(image, base, fill=(230, 236, 247), outline=INK, radius=2.0)
    line_curve(d, [(180, 484), (300, 484)], (150, 164, 190), 2.5)
    # Tiny gold sparkle floating over the screen corner.
    draw_sparkle(d, 305, 418, 10, (255, 225, 143))
    draw_sparkle(d, 168, 413, 7, (142, 229, 255))


def draw_sweat(image):
    d = ImageDraw.Draw(image)
    drop = polygon_mask([(331, 170), (344, 193), (342, 203), (332, 207), (321, 201), (321, 190)])
    add_mask(image, drop, fill=(151, 224, 255), outline=(48, 105, 164), radius=1.8)
    d.ellipse(P([(327, 188), (334, 197)]), fill=WHITE)


def draw_idle_sprite():
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    _CURRENT_IMAGE[0] = image
    draw_back_hair(image)
    draw_fins(image)
    draw_body(image)
    draw_face(image, eyes="closed", mouth="smile", brows="soft")
    draw_front_hair(image)
    draw_ahoge(image)
    draw_headband(image)
    draw_hair_bow(image)
    return finish(image)


def draw_waiting_sprite(blink=False):
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    _CURRENT_IMAGE[0] = image
    draw_back_hair(image)
    draw_fins(image)
    draw_body(image)
    draw_face(image, eyes="blink" if blink else "sparkle", mouth="o", brows="raised")
    draw_front_hair(image)
    draw_ahoge(image)
    draw_headband(image)
    draw_hair_bow(image)
    draw_listening_arm(image)
    draw_waiting_details(image)
    return finish(image)


def draw_working_sprite():
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    _CURRENT_IMAGE[0] = image
    draw_back_hair(image)
    draw_fins(image)
    draw_body(image)
    draw_face(image, eyes="tired", mouth="flat", brows="focused")
    draw_front_hair(image)
    draw_ahoge(image)
    draw_headband(image)
    draw_hair_bow(image)
    draw_laptop(image)
    return finish(image)


def draw_replying_sprite(frame):
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    _CURRENT_IMAGE[0] = image
    draw_back_hair(image)
    draw_fins(image)
    draw_body(image)
    mouth = {0: "reply_small", 1: "reply_mid", 2: "reply_big"}[frame]
    draw_face(image, eyes="sparkle", mouth=mouth, brows="raised")
    draw_front_hair(image)
    draw_ahoge(image)
    draw_headband(image)
    draw_hair_bow(image)
    draw_wave_arm(image, frame)
    return finish(image)


def draw_error_sprite():
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    _CURRENT_IMAGE[0] = image
    draw_back_hair(image)
    draw_fins(image)
    draw_body(image)
    draw_face(image, eyes="open", mouth="worry", brows="worried")
    draw_front_hair(image)
    draw_ahoge(image)
    draw_headband(image)
    draw_hair_bow(image)
    draw_sweat(image)
    return finish(image)


def finish(image):
    small = image.resize((BASE, BASE), Image.Resampling.LANCZOS)
    return small


def save(image, name):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / name
    image.save(path, "PNG", optimize=True)
    print(f"wrote {path.relative_to(ROOT)} ({path.stat().st_size} bytes)")


def make_preview(frames):
    """Contact sheet with state labels for docs/README."""
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    cell_w, cell_h = 320, 390
    canvas = Image.new("RGB", (cell_w * 4, cell_h * 2 + 62), (247, 250, 255))
    draw = ImageDraw.Draw(canvas)
    try:
        title_font = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", 30)
        label_font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 22)
        small_font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 17)
    except OSError:
        title_font = label_font = small_font = ImageFont.load_default()
    draw.text((30, 16), "大肥鱼桌面小人 · 状态预览", font=title_font, fill=(31, 47, 104))
    entries = [
        ("idle.png", "待命中", "不工作 · 等“大肥鱼”", (115, 132, 177)),
        ("waiting.png", "等待中", "在听 · 说完带 over", (26, 166, 183)),
        ("working.png", "工作中", "正在思考，请稍等", (229, 154, 38)),
        ("replying_1.png", "回复中", "正在为你读摘要", (47, 177, 126)),
        ("error.png", "出错了", "看看 DSH 里的提示", (217, 86, 105)),
        ("replying_2.png", "回复中", "挥手 · 逐帧动画", (47, 177, 126)),
        ("replying_0.png", "回复中", "嘴型动画帧", (47, 177, 126)),
        ("waiting_blink.png", "等待中", "眨眼动画帧", (26, 166, 183)),
    ]
    for i, (name, title, sub, accent) in enumerate(entries):
        col, row = i % 4, i // 4
        x0 = col * cell_w
        y0 = 68 + row * cell_h
        card = (x0 + 14, y0 + 6, x0 + cell_w - 14, y0 + cell_h - 12)
        draw.rounded_rectangle(card, radius=22, fill=(255, 255, 255), outline=(224, 232, 245), width=2)
        sprite = frames[name].resize((248, 248), Image.Resampling.LANCZOS)
        canvas.paste(sprite, (x0 + 36, y0 + 12), sprite)
        draw.rounded_rectangle((x0 + 64, y0 + 260, x0 + cell_w - 64, y0 + 300), radius=20, fill=accent)
        bbox = draw.textbbox((0, 0), title, font=label_font)
        draw.text((x0 + cell_w / 2 - (bbox[2] - bbox[0]) / 2, y0 + 264), title, font=label_font, fill=(255, 255, 255))
        bbox2 = draw.textbbox((0, 0), sub, font=small_font)
        draw.text((x0 + cell_w / 2 - (bbox2[2] - bbox2[0]) / 2, y0 + 314), sub, font=small_font, fill=(79, 92, 121))
    out = DOCS_DIR / "pet-states-preview.png"
    canvas.save(out, "PNG", optimize=True)
    print(f"wrote {out.relative_to(ROOT)} ({out.stat().st_size} bytes)")


def main():
    print(f"Rendering pet sprites at {SIZE}x{SIZE} supersampling -> {BASE}x{BASE} ...")
    frames = {
        "idle.png": draw_idle_sprite(),
        "waiting.png": draw_waiting_sprite(blink=False),
        "waiting_blink.png": draw_waiting_sprite(blink=True),
        "working.png": draw_working_sprite(),
        "replying_0.png": draw_replying_sprite(0),
        "replying_1.png": draw_replying_sprite(1),
        "replying_2.png": draw_replying_sprite(2),
        "error.png": draw_error_sprite(),
    }
    for name, image in frames.items():
        save(image, name)
    make_preview(frames)


if __name__ == "__main__":
    main()
