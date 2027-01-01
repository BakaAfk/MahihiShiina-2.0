"""Pillow collectible card & x10 showcase renderer for Companion Pets.

Visual hierarchy & frame color grammar:
- Common    -> Lục (Jade Green)     #22C55E
- Rare      -> Lam (Cobalt Blue)    #3B82F6
- Epic      -> Tím (Amethyst)       #A855F7
- Legendary -> Vàng (Imperial Gold) #F59E0B / #FACC15
- Mythic    -> Đỏ (Crimson)         #EF4444 (with warm gold inner filigree)

Design discipline (anti-ui-slop):
- Full-bleed portrait inside ONE sculpted metallic-gradient rarity frame (no nested boxes).
- Seamless dark editorial bottom scrim for high-contrast Vietnamese typography.
- Restrained metadata: zero duplicate rarity copy, clear visual focus on high-tier pulls.
"""

from __future__ import annotations

import io
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from utils.story_pet_data import (
    MYTHIC_UNIQUE_DESCRIPTIONS,
    PET_DEFS,
    PET_TIER_META,
    compute_pet_effects,
    format_stat_entry,
)

ARTWORK_DIR = Path(__file__).resolve().parents[1] / "game_data" / "companions_img"
BUNDLED_FONT_DIR = Path(__file__).resolve().parents[1] / "game_data" / "fonts"

_BOLD_FONT_CANDIDATES: tuple[str, ...] = (
    r"C:\Windows\Fonts\segoeuib.ttf",
    str(BUNDLED_FONT_DIR / "DejaVuSans-Bold.ttf"),
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\calibrib.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
)

_REGULAR_FONT_CANDIDATES: tuple[str, ...] = (
    r"C:\Windows\Fonts\segoeui.ttf",
    str(BUNDLED_FONT_DIR / "DejaVuSans.ttf"),
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\calibri.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
)

# Sculpted metallic frame palette per tier:
# (top_highlight, mid_hue, bottom_shade, inner_rim, studio_tint)
_TIER_FRAME_PALETTE: dict[str, dict[str, tuple[int, int, int]]] = {
    "common": {
        "top": (110, 231, 160),
        "mid": (34, 197, 94),
        "bot": (18, 118, 62),
        "rim": (167, 243, 208),
        "tint": (14, 34, 24),
    },
    "rare": {
        "top": (125, 195, 255),
        "mid": (59, 130, 246),
        "bot": (29, 78, 180),
        "rim": (186, 224, 255),
        "tint": (14, 25, 48),
    },
    "epic": {
        "top": (216, 168, 255),
        "mid": (168, 85, 247),
        "bot": (98, 36, 168),
        "rim": (233, 204, 255),
        "tint": (30, 16, 48),
    },
    "legendary": {
        "top": (254, 240, 138),
        "mid": (245, 178, 24),
        "bot": (168, 98, 10),
        "rim": (254, 249, 195),
        "tint": (44, 30, 10),
    },
    "mythic": {
        "top": (255, 148, 148),
        "mid": (235, 56, 66),
        "bot": (136, 18, 30),
        "rim": (254, 215, 130),
        "tint": (48, 14, 18),
    },
}

FontLike = ImageFont.FreeTypeFont | ImageFont.ImageFont


@lru_cache(maxsize=64)
def _load_font(size: int, *, bold: bool = False) -> FontLike:
    candidates = _BOLD_FONT_CANDIDATES if bold else _REGULAR_FONT_CANDIDATES
    for path_str in candidates:
        path = Path(path_str)
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _find_artwork_path(pet_id: str) -> Path | None:
    for ext in (".webp", ".png", ".jpg", ".jpeg"):
        candidate = ARTWORK_DIR / f"{pet_id}{ext}"
        if candidate.is_file():
            return candidate
    return None


@lru_cache(maxsize=128)
def _load_artwork_rgba(pet_id: str, width: int, height: int) -> Image.Image | None:
    art_path = _find_artwork_path(pet_id)
    if art_path is None:
        return None
    try:
        with Image.open(art_path) as raw:
            im = ImageOps.exif_transpose(raw).convert("RGBA")
            return ImageOps.fit(
                im,
                (width, height),
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.38),
            )
    except OSError:
        return None


def _blend_rgb(
    a: tuple[int, int, int], b: tuple[int, int, int], t: float
) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(a[0] + (b[0] - a[0]) * t),
        int(a[1] + (b[1] - a[1]) * t),
        int(a[2] + (b[2] - a[2]) * t),
    )


def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return mask


def _draw_vertical_gradient_3(
    width: int,
    height: int,
    top_rgb: tuple[int, int, int],
    mid_rgb: tuple[int, int, int],
    bot_rgb: tuple[int, int, int],
    *,
    mid_pos: float = 0.48,
) -> Image.Image:
    img = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(img)
    denom = max(1, height - 1)
    for y in range(height):
        p = y / denom
        if p <= mid_pos:
            c = _blend_rgb(top_rgb, mid_rgb, p / max(1e-6, mid_pos))
        else:
            c = _blend_rgb(mid_rgb, bot_rgb, (p - mid_pos) / max(1e-6, 1.0 - mid_pos))
        draw.line((0, y, width, y), fill=(*c, 255))
    return img


def _build_studio_backdrop(width: int, height: int, tier: str) -> Image.Image:
    """Subtle radial-lit obsidian studio backdrop behind transparent cutouts."""
    pal = _TIER_FRAME_PALETTE.get(tier, _TIER_FRAME_PALETTE["common"])
    bg = _draw_vertical_gradient_3(
        width,
        height,
        _blend_rgb((18, 22, 32), pal["tint"], 0.72),
        _blend_rgb((13, 16, 24), pal["tint"], 0.50),
        (10, 12, 18),
    )
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    cx, cy = width // 2, int(height * 0.40)
    rx, ry = int(width * 0.42), int(height * 0.32)
    gdraw.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=(*pal["mid"], 75))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=max(16, width // 6)))
    return Image.alpha_composite(bg, glow)


def _build_placeholder_portrait(
    pet_id: str, tier: str, width: int, height: int
) -> Image.Image:
    """Refined astrolabe crest emblem when artwork has not yet been uploaded."""
    pal = _TIER_FRAME_PALETTE.get(tier, _TIER_FRAME_PALETTE["common"])
    img = _build_studio_backdrop(width, height, tier)
    draw = ImageDraw.Draw(img)

    cx, cy = width // 2, int(height * 0.40)
    r_outer = int(min(width, height) * 0.30)
    r_inner = int(r_outer * 0.76)

    # Concentric hairline crest rings + subtle cardinal ticks
    draw.ellipse(
        (cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer),
        outline=(*pal["mid"], 150),
        width=max(2, width // 110),
    )
    draw.ellipse(
        (cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner),
        outline=(*pal["rim"], 95),
        width=1,
    )
    tick = max(6, r_outer // 6)
    for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
        x0 = cx + dx * (r_outer - tick // 2)
        y0 = cy + dy * (r_outer - tick // 2)
        x1 = cx + dx * (r_outer + tick)
        y1 = cy + dy * (r_outer + tick)
        draw.line((x0, y0, x1, y1), fill=(*pal["rim"], 175), width=max(1, width // 140))

    name = str(PET_DEFS.get(pet_id, {}).get("name", pet_id))
    words = [w for w in name.split() if w]
    monogram = (
        (words[0][0] + words[1][0]).upper() if len(words) >= 2 else name[:2].upper()
    )
    font = _load_font(max(22, int(r_inner * 0.92)), bold=True)
    bbox = draw.textbbox((0, 0), monogram, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(
        (cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]),
        monogram,
        font=font,
        fill=(241, 245, 249, 230),
    )
    return img


def _apply_portrait_scrim_and_vignette(
    art: Image.Image,
    *,
    tier: str,
    scrim_start: float,
    compact: bool,
) -> Image.Image:
    """Apply subtle edge vignette (tames white/harsh image edges) and bottom text scrim."""
    w, h = art.size
    pal = _TIER_FRAME_PALETTE.get(tier, _TIER_FRAME_PALETTE["common"])
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    # Top subtle dark wash so top-left rarity pill always stays readable on bright art
    top_h = int(h * (0.20 if compact else 0.16))
    for y in range(top_h):
        t = 1.0 - (y / max(1, top_h))
        alpha = int(135 * (t**1.6))
        odraw.line((0, y, w, y), fill=(8, 10, 16, alpha))

    # Seamless dark bottom scrim transitioning from transparent -> near-opaque obsidian
    start_y = int(h * scrim_start)
    span = max(1, h - start_y)
    base_dark = _blend_rgb((8, 11, 17), pal["tint"], 0.25)
    for y in range(start_y, h):
        t = (y - start_y) / span
        # Reaches full opacity smoothly behind text even on pure-white artwork
        curve = min(1.0, (t / 0.78) ** 1.35)
        alpha = int(250 * curve)
        odraw.line((0, y, w, y), fill=(*base_dark, alpha))

    return Image.alpha_composite(art, overlay)


def _draw_star_polygon(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    outer_r: float,
    fill: tuple[int, int, int, int],
) -> None:
    inner_r = outer_r * 0.43
    pts: list[tuple[float, float]] = []
    for i in range(10):
        angle = -math.pi / 2 + i * (math.pi / 5)
        rad = outer_r if i % 2 == 0 else inner_r
        pts.append((cx + rad * math.cos(angle), cy + rad * math.sin(angle)))
    draw.polygon(pts, fill=fill)


def _fit_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: int,
    start_size: int,
    min_size: int = 12,
    *,
    bold: bool = True,
) -> tuple[str, FontLike]:
    for sz in range(start_size, min_size - 1, -1):
        font = _load_font(sz, bold=bold)
        bbox = draw.textbbox((0, 0), text, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            return text, font
    font = _load_font(min_size, bold=bold)
    clipped = text
    while len(clipped) > 3:
        candidate = clipped + "…"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            return candidate, font
        clipped = clipped[:-1]
    return clipped, font


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    bg_rgba: tuple[int, int, int, int],
    fg_rgba: tuple[int, int, int, int],
    *,
    border_rgba: tuple[int, int, int, int] | None = None,
    font_size: int = 12,
    pad_x: int = 9,
    pad_y: int = 4,
    anchor_right: bool = False,
) -> int:
    font = _load_font(font_size, bold=True)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = int(bbox[2] - bbox[0])
    th = int(bbox[3] - bbox[1])
    w = tw + pad_x * 2
    h = th + pad_y * 2
    left = x - w if anchor_right else x
    draw.rounded_rectangle(
        (left, y, left + w, y + h),
        radius=h // 2,
        fill=bg_rgba,
        outline=border_rgba,
        width=1 if border_rgba else 0,
    )
    draw.text(
        (left + pad_x - bbox[0], y + pad_y - bbox[1]),
        text,
        font=font,
        fill=fg_rgba,
    )
    return w


def _compose_collectible_card(
    pet_id: str,
    *,
    width: int,
    height: int,
    instance_id: int | None = None,
    level: int = 1,
    ascension_stage: int = 0,
    is_new: bool = False,
    locked: bool = False,
    equipped: bool = False,
    compact: bool = False,
    extra_badge: str | None = None,
) -> Image.Image:
    """Build a full-bleed collectible card with a single sculpted rarity-colored frame."""
    info = PET_DEFS[pet_id]
    tier = str(info["tier"])
    name = str(info["name"])
    meta = PET_TIER_META.get(tier, PET_TIER_META["common"])
    pal = _TIER_FRAME_PALETTE.get(tier, _TIER_FRAME_PALETTE["common"])
    order = int(meta["order"])

    outer_radius = 16 if compact else 24
    frame_w = (5 if order >= 4 else 4) if compact else (9 if order >= 4 else 7)
    outer_rim = 1 if compact else 2

    # 1. Sculpted metallic vertical gradient frame shell
    frame_shell = _draw_vertical_gradient_3(
        width, height, pal["top"], pal["mid"], pal["bot"], mid_pos=0.42
    )
    # Dark 1-2px outer matte edge so card edges stay sharp on both Discord dark & light modes
    shell_draw = ImageDraw.Draw(frame_shell)
    shell_draw.rounded_rectangle(
        (0, 0, width - 1, height - 1),
        radius=outer_radius,
        outline=(8, 10, 15, 220),
        width=outer_rim,
    )

    # 2. Inner full-bleed artwork canvas
    inset = outer_rim + frame_w
    inner_w = width - inset * 2
    inner_h = height - inset * 2
    inner_r = max(6, outer_radius - frame_w)

    loaded = _load_artwork_rgba(pet_id, inner_w, inner_h)
    if loaded is not None:
        backdrop = _build_studio_backdrop(inner_w, inner_h, tier)
        art = Image.alpha_composite(backdrop, loaded)
    else:
        art = _build_placeholder_portrait(pet_id, tier, inner_w, inner_h)

    art = _apply_portrait_scrim_and_vignette(
        art,
        tier=tier,
        scrim_start=0.56 if compact else 0.52,
        compact=compact,
    )

    # Paste full-bleed artwork into frame
    inner_mask = _rounded_mask((inner_w, inner_h), inner_r)
    frame_shell.paste(art, (inset, inset), inner_mask)

    draw = ImageDraw.Draw(frame_shell)

    # 3. Crisp inner specular hairline bevel (gives tactile depth without nested-box clutter)
    draw.rounded_rectangle(
        (inset - 1, inset - 1, width - inset, height - inset),
        radius=inner_r + 1,
        outline=(*pal["rim"], 210 if order >= 4 else 145),
        width=1,
    )
    # Mythic crimson-gold engraved center clasp on top & bottom frame edge
    if order >= 5:
        bar_w = int(inner_w * 0.28)
        bx0 = (width - bar_w) // 2
        bar_h = 2 if compact else 3
        top_y = outer_rim + (frame_w - bar_h) // 2
        bot_y = height - inset + (frame_w - bar_h) // 2
        draw.rounded_rectangle(
            (bx0, top_y, bx0 + bar_w, top_y + bar_h),
            radius=1,
            fill=(254, 215, 110, 235),
        )
        draw.rounded_rectangle(
            (bx0, bot_y, bx0 + bar_w, bot_y + bar_h),
            radius=1,
            fill=(254, 215, 110, 215),
        )

    # 4. Top header overlay (minimal, high contrast, zero duplicate text)
    pad = inset + (8 if compact else 16)
    if compact:
        # Compact translucent dark glass star strip on top-left
        star_r = 4.0
        star_step = star_r * 2.25
        pill_w = round(order * star_step) + 14
        pill_h = 20
        draw.rounded_rectangle(
            (pad, pad, pad + pill_w, pad + pill_h),
            radius=10,
            fill=(10, 13, 20, 200),
            outline=(*pal["mid"], 215),
            width=1,
        )
        sy = pad + pill_h / 2.0
        sx0 = pad + 7 + star_r
        for i in range(order):
            _draw_star_polygon(
                draw, sx0 + i * star_step, sy, star_r, (*pal["top"], 255)
            )

        if is_new:
            _draw_pill(
                draw,
                width - pad,
                pad,
                "NEW",
                (250, 204, 21, 245),
                (15, 23, 42, 255),
                font_size=10,
                pad_x=6,
                pad_y=3,
                anchor_right=True,
            )
    else:
        # Single card top-left glass rarity badge (stars + tier name, no redundant color word)
        tier_title = str(meta["name"]).upper()
        font_tier = _load_font(13, bold=True)
        tb = draw.textbbox((0, 0), tier_title, font=font_tier)
        tw, th = int(tb[2] - tb[0]), int(tb[3] - tb[1])
        star_r = 5.0
        star_step = star_r * 2.25
        stars_w = round(order * star_step)
        badge_h = max(28, th + 12)
        badge_w = 12 + stars_w + 8 + tw + 12
        draw.rounded_rectangle(
            (pad, pad, pad + badge_w, pad + badge_h),
            radius=badge_h // 2,
            fill=(10, 13, 20, 210),
            outline=(*pal["mid"], 230),
            width=1,
        )
        sy = pad + badge_h / 2.0
        sx0 = pad + 11 + star_r
        for i in range(order):
            _draw_star_polygon(
                draw, sx0 + i * star_step, sy, star_r, (*pal["top"], 255)
            )
        draw.text(
            (pad + 11 + stars_w + 8 - tb[0], pad + (badge_h - th) / 2.0 - tb[1]),
            tier_title,
            font=font_tier,
            fill=(248, 250, 252, 255),
        )

        # At most ONE clean priority status tag on top-right (avoid pill pile-up)
        right_x = width - pad
        if extra_badge:
            _draw_pill(
                draw,
                right_x,
                pad + 1,
                extra_badge,
                (225, 29, 72, 235),
                (255, 255, 255, 255),
                font_size=12,
                pad_x=10,
                pad_y=5,
                anchor_right=True,
            )
        elif is_new:
            _draw_pill(
                draw,
                right_x,
                pad + 1,
                "NEW",
                (250, 204, 21, 245),
                (15, 23, 42, 255),
                font_size=12,
                pad_x=10,
                pad_y=5,
                anchor_right=True,
            )
        elif equipped:
            _draw_pill(
                draw,
                right_x,
                pad + 1,
                "ĐANG ĐEO",
                (16, 185, 129, 230),
                (255, 255, 255, 255),
                font_size=11,
                pad_x=9,
                pad_y=5,
                anchor_right=True,
            )
        elif locked:
            _draw_pill(
                draw,
                right_x,
                pad + 1,
                "ĐÃ KHÓA",
                (71, 85, 105, 225),
                (248, 250, 252, 255),
                font_size=11,
                pad_x=9,
                pad_y=5,
                anchor_right=True,
            )

    # 5. Seamless editorial bottom typography (directly over dark scrim, zero floating box)
    if compact:
        text_pad = inset + 10
        max_w = inner_w - 20
        # Thin colored accent bar above name
        rule_y = height - inset - 50
        draw.rectangle(
            (text_pad, rule_y, text_pad + 26, rule_y + 2),
            fill=(*pal["mid"], 245),
        )
        fitted_name, name_font = _fit_text(
            draw, name, max_w, start_size=15, min_size=11, bold=True
        )
        nb = draw.textbbox((0, 0), fitted_name, font=name_font)
        draw.text(
            (text_pad - nb[0], rule_y + 7 - nb[1]),
            fitted_name,
            font=name_font,
            fill=(248, 250, 252, 255),
        )
        sub_txt = (
            f"#{instance_id}  •  {meta['name']}"
            if instance_id is not None
            else str(meta["name"])
        )
        sub_font = _load_font(11, bold=False)
        sb = draw.textbbox((0, 0), sub_txt, font=sub_font)
        draw.text(
            (text_pad - sb[0], height - inset - 20 - sb[1]),
            sub_txt,
            font=sub_font,
            fill=(*pal["top"], 220),
        )
    else:
        text_pad = inset + 22
        max_w = inner_w - 44
        has_unique = pet_id in MYTHIC_UNIQUE_DESCRIPTIONS

        # Calculate bottom-up layout so spacing is balanced and never clips
        base_bottom = height - inset - 22
        unique_h = 22 if has_unique else 0
        stat_y = base_bottom - unique_h - 20
        meta_y = stat_y - 26
        name_y = meta_y - 38
        rule_y = name_y - 12

        # Sleek rarity accent bar
        draw.rounded_rectangle(
            (text_pad, rule_y, text_pad + 44, rule_y + 3),
            radius=2,
            fill=(*pal["mid"], 255),
        )

        # Companion name (hero typography)
        fitted_name, name_font = _fit_text(
            draw, name, max_w, start_size=30, min_size=18, bold=True
        )
        nb = draw.textbbox((0, 0), fitted_name, font=name_font)
        draw.text(
            (text_pad - nb[0], name_y - nb[1]),
            fitted_name,
            font=name_font,
            fill=(250, 252, 255, 255),
        )

        # Secondary metadata line (ID • Level)
        cap_lv = 20 * (ascension_stage + 1)
        id_part = f"#{instance_id}  •  " if instance_id is not None else ""
        meta_line = f"{id_part}Lv.{level}/{cap_lv}"
        meta_font = _load_font(14, bold=True)
        mb = draw.textbbox((0, 0), meta_line, font=meta_font)
        draw.text(
            (text_pad - mb[0], meta_y - mb[1]),
            meta_line,
            font=meta_font,
            fill=(*pal["top"], 235),
        )

        # Clean inline stats line (high-contrast muted slate)
        fx = compute_pet_effects(
            {"pet_id": pet_id, "level": level, "ascension_stage": ascension_stage}
        )
        stat_str = "   ·   ".join(
            format_stat_entry(k, v) for k, v in list(fx.items())[:3]
        )
        fitted_stats, stat_font = _fit_text(
            draw, stat_str, max_w, start_size=14, min_size=11, bold=False
        )
        sb = draw.textbbox((0, 0), fitted_stats, font=stat_font)
        draw.text(
            (text_pad - sb[0], stat_y - sb[1]),
            fitted_stats,
            font=stat_font,
            fill=(203, 213, 225, 240),
        )

        if has_unique:
            u_txt = "Kỹ năng Độc Quyền đã kích hoạt"
            u_font = _load_font(12, bold=True)
            ub = draw.textbbox((0, 0), u_txt, font=u_font)
            draw.text(
                (text_pad - ub[0], base_bottom - 16 - ub[1]),
                u_txt,
                font=u_font,
                fill=(254, 215, 110, 240),
            )

    # Apply final rounded corner alpha clip
    card_mask = _rounded_mask((width, height), outer_radius)
    out = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    out.paste(frame_shell, (0, 0), card_mask)
    return out


def render_companion_card(
    pet_id: str,
    *,
    instance_id: int | None = None,
    level: int = 1,
    ascension_stage: int = 0,
    is_new: bool = False,
    locked: bool = False,
    equipped: bool = False,
    extra_badge: str | None = None,
) -> bytes:
    """Render a crisp single collectible companion card PNG (420x560)."""
    tile = _compose_collectible_card(
        pet_id,
        width=420,
        height=560,
        instance_id=instance_id,
        level=level,
        ascension_stage=ascension_stage,
        is_new=is_new,
        locked=locked,
        equipped=equipped,
        compact=False,
        extra_badge=extra_badge,
    )
    buf = io.BytesIO()
    tile.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_roll_grid(
    pulls: list[dict[str, Any]],
    *,
    title: str = "TRIỆU HỒI BẠN ĐỒNG HÀNH",
    subtitle: str = "",
) -> bytes:
    """Render a crisp 5x2 showcase PNG banner with individual sculpted rarity frames."""
    if not pulls:
        raise ValueError("pulls must not be empty")
    if len(pulls) == 1:
        p = pulls[0]
        extra = "ACID ×5" if p.get("acid_triggered") else None
        return render_companion_card(
            str(p["pet_id"]),
            instance_id=p.get("id"),
            level=int(p.get("level", 1)),
            ascension_stage=int(p.get("ascension_stage", 0)),
            is_new=bool(p.get("is_new", False)),
            extra_badge=extra,
        )

    cols = min(5, len(pulls))
    rows = (len(pulls) + cols - 1) // cols
    tile_w, tile_h = 204, 272
    gap_x, gap_y = 20, 20
    margin_x = 32
    header_h = 84
    footer_pad = 30

    canvas_w = margin_x * 2 + cols * tile_w + (cols - 1) * gap_x
    canvas_h = header_h + rows * tile_h + (rows - 1) * gap_y + footer_pad

    best_tier = max(
        (str(p["tier"]) for p in pulls),
        key=lambda t: int(PET_TIER_META.get(t, PET_TIER_META["common"])["order"]),
    )
    best_pal = _TIER_FRAME_PALETTE.get(best_tier, _TIER_FRAME_PALETTE["common"])

    # Clean obsidian stage with subtle top atmospheric radiance from highest rarity pulled
    canvas = _draw_vertical_gradient_3(
        canvas_w,
        canvas_h,
        _blend_rgb((13, 16, 24), best_pal["tint"], 0.45),
        (11, 14, 21),
        (8, 10, 16),
    )
    top_glow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    tg_draw = ImageDraw.Draw(top_glow)
    tg_draw.ellipse(
        (canvas_w // 5, -120, canvas_w - canvas_w // 5, 190),
        fill=(*best_pal["mid"], 52),
    )
    top_glow = top_glow.filter(ImageFilter.GaussianBlur(radius=48))
    canvas = Image.alpha_composite(canvas, top_glow)

    draw = ImageDraw.Draw(canvas)

    # Editorial header: clean title + restrained subtitle on left
    title_font = _load_font(23, bold=True)
    header_txt = f"{title}  •  x{len(pulls)}"
    tb = draw.textbbox((0, 0), header_txt, font=title_font)
    draw.text(
        (margin_x - tb[0], 20 - tb[1]),
        header_txt,
        font=title_font,
        fill=(248, 250, 252, 255),
    )
    if subtitle:
        sub_font = _load_font(13, bold=False)
        sb = draw.textbbox((0, 0), subtitle, font=sub_font)
        draw.text(
            (margin_x - sb[0], 50 - sb[1]),
            subtitle,
            font=sub_font,
            fill=(148, 163, 184, 235),
        )

    # Quiet, high-contrast dot + tier count summary on top-right
    count_font = _load_font(12, bold=True)
    cursor_x = canvas_w - margin_x
    for t_key in ("common", "rare", "epic", "legendary", "mythic"):
        cnt = sum(1 for p in pulls if p["tier"] == t_key)
        if cnt <= 0:
            continue
        t_meta = PET_TIER_META[t_key]
        t_pal = _TIER_FRAME_PALETTE[t_key]
        label = f"{cnt} {t_meta['name']}"
        lb = draw.textbbox((0, 0), label, font=count_font)
        lw, lh = int(lb[2] - lb[0]), int(lb[3] - lb[1])
        tx = cursor_x - lw
        ty = 31
        draw.text(
            (tx - lb[0], ty - lb[1]), label, font=count_font, fill=(226, 232, 240, 240)
        )
        dot_r = 4
        dot_cx = tx - 9
        dot_cy = ty + lh // 2 + 1
        draw.ellipse(
            (dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r),
            fill=(*t_pal["mid"], 255),
        )
        cursor_x = dot_cx - dot_r - 16

    # Subtle 1px header divider line
    draw.line(
        (margin_x, header_h - 12, canvas_w - margin_x, header_h - 12),
        fill=(255, 255, 255, 20),
        width=1,
    )

    # Ambient aura halo behind Legendary (Vàng) & Mythic (Đỏ) hits so eye locks onto jackpots
    aura_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    adraw = ImageDraw.Draw(aura_layer)
    has_aura = False
    for idx, pull in enumerate(pulls):
        tier = str(pull["tier"])
        order = int(PET_TIER_META.get(tier, PET_TIER_META["common"])["order"])
        if order < 4:
            continue
        has_aura = True
        r_idx, c_idx = idx // cols, idx % cols
        tx = margin_x + c_idx * (tile_w + gap_x)
        ty = header_h + r_idx * (tile_h + gap_y)
        pal = _TIER_FRAME_PALETTE[tier]
        spread = 8 if order >= 5 else 5
        alpha = 155 if order >= 5 else 115
        adraw.rounded_rectangle(
            (tx - spread, ty - spread, tx + tile_w + spread, ty + tile_h + spread),
            radius=20,
            fill=(*pal["mid"], alpha),
        )
    if has_aura:
        aura_layer = aura_layer.filter(ImageFilter.GaussianBlur(radius=14))
        canvas = Image.alpha_composite(canvas, aura_layer)

    # Composite all 10 sculpted framed cards
    for idx, pull in enumerate(pulls):
        r_idx, c_idx = idx // cols, idx % cols
        tx = margin_x + c_idx * (tile_w + gap_x)
        ty = header_h + r_idx * (tile_h + gap_y)
        tile = _compose_collectible_card(
            str(pull["pet_id"]),
            width=tile_w,
            height=tile_h,
            instance_id=pull.get("id"),
            level=int(pull.get("level", 1)),
            ascension_stage=int(pull.get("ascension_stage", 0)),
            is_new=bool(pull.get("is_new", False)),
            compact=True,
        )
        canvas.alpha_composite(tile, (tx, ty))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
