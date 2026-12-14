#!/usr/bin/env python3
"""Generate a 1600x900 coupon/ticket image with official store logo and Arabic text.

Usage (positional, as documented):
  python make_coupon_image.py "Store Name" /path/or/url/to/logo.png "خصم حتى 20%" CODE out.png

Optional flags may be mixed in:
  --store --logo --discount --code --output
  --width 1600 --height 900
"""

from __future__ import annotations

import argparse
import re
import io
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, features

W_DEFAULT, H_DEFAULT = 1600, 900

# Bundled first so the GitHub runner and the box render identically.
# Cairo covers Arabic, Latin, digits, and the ASCII percent sign; Noto Kufi
# (the previous runner fallback) does not include U+0025 "%".
FONT_DIR = Path(__file__).resolve().parent / "brand" / "fonts"
BUNDLED_CAIRO = FONT_DIR / "Cairo-VariableFont_slnt,wght.ttf"

def _find_font(*candidates):
    import glob
    for c in candidates:
        if c and os.path.isfile(c):
            return c
        if c and any(ch in c for ch in "*?"):
            hits = sorted(glob.glob(c))
            if hits:
                return hits[0]
    return candidates[0] if candidates else ""

CAIRO_VAR = _find_font(
    str(BUNDLED_CAIRO),
    "/usr/share/fonts/truetype/sand-box/google/Cairo/Cairo-VariableFont_slnt,wght.ttf",
)
# System faces are fallbacks only, after the bundled Cairo.
NASKH_BOLD = _find_font(
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-SemiBold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
    "/usr/share/fonts/truetype/amiri/Amiri-Bold.ttf",
)
NASKH_REG = _find_font(
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
    "/usr/share/fonts/truetype/amiri/Amiri-Regular.ttf",
)
SANS_BOLD = _find_font(
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)
SANS_REG = _find_font(
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)

# Palette — ProMore brand guide (social/brand/DESIGN_SPEC.md, email «ما يتعلق بالتصميم»)
CHARCOAL = (56, 56, 56)        # #383838
BRAND_RED = (193, 39, 45)      # #C1272D
YELLOW = (255, 206, 0)         # #FFCE00
GREY = (77, 80, 85)            # #4D5055
GREY_LIGHT = (215, 215, 213)   # #D7D7D5
BG = CHARCOAL
TICKET = (255, 255, 255)
TICKET_EDGE = GREY_LIGHT
INK = CHARCOAL
INK_SOFT = GREY
GOLD = BRAND_RED               # accent (legacy name)
GOLD_LINE = BRAND_RED
DASH = BRAND_RED
CODE_BOX_BG = (247, 247, 245)
FOOTER = GREY
ICON_PERCENT = Path("/home/talal/ProMore_Project/social/brand/assets/icon_percent.png")

HAS_RAQM = bool(features.check("raqm"))

# User's own mark, shown secondary to the store logo (bottom corner, ~13% of width).
PROMORE_LOGO = Path(__file__).resolve().parent / "brand" / "promore_logo.png"
PROMORE_LOGO_FRACTION = 0.13

def _cairo_font(size: int, weight: str = "ExtraBold") -> ImageFont.FreeTypeFont:
    """Load the bundled Cairo variable font at the given named weight."""
    path = CAIRO_VAR
    if not path or not os.path.isfile(path):
        raise RuntimeError(
            f"Bundled Cairo font is missing (looked for {BUNDLED_CAIRO}). "
            "Refusing to draw coupon text with a face that may lack '%'."
        )
    font = ImageFont.truetype(path, size=size)
    try:
        font.set_variation_by_name(weight)
    except OSError:
        axes = {"ExtraBold": 800, "Bold": 700, "SemiBold": 600, "Medium": 500, "Regular": 400}
        try:
            font.set_variation_by_axes([axes.get(weight, 800), 0])  # Weight, Slant
        except OSError:
            print(f"Warning: could not set Cairo weight {weight!r}; using default.", file=sys.stderr)
    # Keep the path on the object so glyph checks know which file was used.
    try:
        font.path = path  # type: ignore[attr-defined]
    except Exception:
        pass
    return font


def _headline_font(size: int) -> ImageFont.FreeTypeFont:
    """Headline face: bundled Cairo ExtraBold (Arabic + Latin + digits + %)."""
    return _cairo_font(size, "ExtraBold")


_CMAP_CACHE: dict[str, frozenset[int]] = {}


def _ttf_cmap(path: str) -> frozenset[int]:
    """Read Unicode codepoints from a TTF/OTF cmap (formats 4 and 12)."""
    if path in _CMAP_CACHE:
        return _CMAP_CACHE[path]
    data = Path(path).read_bytes()
    if len(data) < 12:
        _CMAP_CACHE[path] = frozenset()
        return _CMAP_CACHE[path]
    import struct
    scaler, num_tables, _, _, _ = struct.unpack(">IHHHH", data[:12])
    cmap_off = None
    for i in range(num_tables):
        rec = 12 + i * 16
        tag = data[rec:rec + 4]
        off = struct.unpack(">I", data[rec + 8:rec + 12])[0]
        if tag == b"cmap":
            cmap_off = off
            break
    cps: set[int] = set()
    if cmap_off is None or cmap_off + 4 > len(data):
        _CMAP_CACHE[path] = frozenset()
        return _CMAP_CACHE[path]
    _ver, nsub = struct.unpack(">HH", data[cmap_off:cmap_off + 4])
    records = []
    for i in range(nsub):
        plat, enc, off = struct.unpack(">HHI", data[cmap_off + 4 + i * 8:cmap_off + 12 + i * 8])
        records.append((plat, enc, cmap_off + off))
    for plat, enc, off in records:
        if off + 2 > len(data):
            continue
        fmt = struct.unpack(">H", data[off:off + 2])[0]
        if fmt == 4 and off + 14 <= len(data):
            _f, length, _lang, seg_count_x2, _, _, _ = struct.unpack(">HHHHHHH", data[off:off + 14])
            seg_count = seg_count_x2 // 2
            end_off = off + 14
            start_off = end_off + 2 + seg_count * 2  # + reservedPad
            delta_off = start_off + seg_count * 2
            range_off = delta_off + seg_count * 2
            if range_off + seg_count * 2 > len(data):
                continue
            ends = struct.unpack(">" + "H" * seg_count, data[end_off:end_off + seg_count * 2])
            starts = struct.unpack(">" + "H" * seg_count, data[start_off:start_off + seg_count * 2])
            deltas = struct.unpack(">" + "h" * seg_count, data[delta_off:delta_off + seg_count * 2])
            range_offs = struct.unpack(">" + "H" * seg_count, data[range_off:range_off + seg_count * 2])
            for i in range(seg_count):
                start, end = starts[i], ends[i]
                if start == 0xFFFF and end == 0xFFFF:
                    continue
                if range_offs[i] == 0:
                    for cp in range(start, end + 1):
                        glyph = (cp + deltas[i]) & 0xFFFF
                        if glyph:
                            cps.add(cp)
                else:
                    for j, cp in enumerate(range(start, end + 1)):
                        ro = range_off + i * 2 + range_offs[i] + j * 2
                        if ro + 2 > len(data):
                            break
                        glyph_id = struct.unpack(">H", data[ro:ro + 2])[0]
                        if glyph_id:
                            glyph = (glyph_id + deltas[i]) & 0xFFFF
                            if glyph:
                                cps.add(cp)
        elif fmt == 12 and off + 16 <= len(data):
            # reserved, length, language, nGroups
            _f, _res, length, _lang, ng = struct.unpack(">HHIII", data[off:off + 16])
            for i in range(ng):
                rec = off + 16 + i * 12
                if rec + 12 > len(data):
                    break
                start, end, glyph = struct.unpack(">III", data[rec:rec + 12])
                for cp in range(start, end + 1):
                    if glyph or cp == start:
                        # glyph 0 at the start of a group may still be .notdef
                        gid = glyph + (cp - start)
                        if gid:
                            cps.add(cp)
                    elif glyph + (cp - start):
                        cps.add(cp)
    _CMAP_CACHE[path] = frozenset(cps)
    return _CMAP_CACHE[path]


def _font_path_of(font) -> str:
    path = getattr(font, "path", None) or CAIRO_VAR
    return path if path and os.path.isfile(path) else CAIRO_VAR


def _is_non_painting(ch: str) -> bool:
    o = ord(ch)
    if ch.isspace():
        return True
    # Bidirectional isolates we insert, ZW*, format, variation selectors, tag chars.
    if 0x200B <= o <= 0x200F or 0x202A <= o <= 0x202E or 0x2060 <= o <= 0x206F:
        return True
    if 0xFE00 <= o <= 0xFE0F or o == 0x034F:
        return True
    import unicodedata
    return unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"}


def _is_optional_pictograph(ch: str) -> bool:
    """Emoji and similar symbols we would rather drop than draw as tofu."""
    if _is_non_painting(ch):
        return False
    o = ord(ch)
    if 0x1F000 <= o <= 0x1FAFF or 0x1F300 <= o <= 0x1F9FF:
        return True
    if 0x2600 <= o <= 0x27BF or 0x2300 <= o <= 0x23FF:
        return True
    if o in {0x200D, 0xFE0F, 0x20E3}:
        return True
    import unicodedata
    return unicodedata.category(ch) == "So" and o >= 0x2000


def _missing_required(path: str, text: str) -> list[str]:
    if not text:
        return []
    cmap = _ttf_cmap(path)
    missing = []
    for ch in text:
        if _is_non_painting(ch) or _is_optional_pictograph(ch):
            continue
        if ord(ch) not in cmap:
            missing.append(ch)
    return missing


def _strip_unrenderable(path: str, text: str, label: str) -> str:
    """Drop optional pictographs the font lacks; fail loudly on required gaps."""
    if not text:
        return text
    cmap = _ttf_cmap(path)
    kept: list[str] = []
    stripped: list[str] = []
    required_missing: list[str] = []
    for ch in text:
        if _is_non_painting(ch) or ord(ch) in cmap:
            kept.append(ch)
            continue
        if _is_optional_pictograph(ch):
            stripped.append(ch)
            continue
        required_missing.append(ch)
    if stripped:
        shown = " ".join(f"U+{ord(c):04X}" for c in stripped)
        print(f"coupon image: stripped unrenderable symbols from {label}: {shown}", file=sys.stderr)
    if required_missing:
        shown = ", ".join(f"{c!r} (U+{ord(c):04X})" for c in required_missing)
        msg = (
            f"coupon image: font {Path(path).name} is missing required glyphs "
            f"in {label}: {shown}. Refusing to draw tofu boxes."
        )
        print(msg, file=sys.stderr)
        raise RuntimeError(msg)
    return "".join(kept)


def _fallback_paths() -> list[str]:
    paths = []
    for p in (CAIRO_VAR, SANS_BOLD, SANS_REG, NASKH_BOLD, NASKH_REG):
        if p and os.path.isfile(p) and p not in paths:
            paths.append(p)
    return paths


def _covering_font_path(text: str, label: str) -> str:
    """Pick a font that covers every required character in text."""
    cleaned_candidates = []
    for path in _fallback_paths():
        try:
            cleaned = _strip_unrenderable(path, text, label)
        except RuntimeError:
            continue
        return path
    # Re-run on the primary so the error message is raised.
    _strip_unrenderable(CAIRO_VAR, text, label)
    return CAIRO_VAR


def _isolate_ltr_runs(text: str) -> str:
    """Keep numbers and % in LTR order inside an RTL sentence (80% not %80)."""
    if not text:
        return text
    return re.sub(
        r"[0-9]+(?:[.,][0-9]+)?%?",
        lambda m: "\u2066" + m.group(0) + "\u2069",
        text,
    )



def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    if path and os.path.isfile(path):
        return ImageFont.truetype(path, size=size)
    return ImageFont.truetype(SANS_REG, size=size)


def _arabic_kwargs() -> dict:
    # Pillow + libraqm joins Arabic letters and applies RTL.
    if HAS_RAQM:
        return {"language": "ar", "direction": "rtl"}
    return {}


def _load_logo(source: str) -> Image.Image:
    """Load a logo from a local path or URL. SVG is rasterized with rsvg-convert (scale only)."""
    path = source
    tmp = None
    if source.startswith("http://") or source.startswith("https://"):
        req = urllib.request.Request(
            source,
            headers={"User-Agent": "Mozilla/5.0 (compatible; coupon-image/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = resp.read()
        suffix = Path(source.split("?")[0]).suffix or ".bin"
        tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        tmp.write(data)
        tmp.close()
        path = tmp.name
    try:
        if Path(path).suffix.lower() == ".svg":
            out = path + ".png"
            subprocess.run(
                ["rsvg-convert", "-u", "-w", "2000", path, "-o", out],
                check=True,
            )
            im = Image.open(out).convert("RGBA")
            try:
                os.remove(out)
            except OSError:
                pass
            return im
        return Image.open(path).convert("RGBA")
    finally:
        if tmp is not None:
            try:
                os.remove(tmp.name)
            except OSError:
                pass


def _knockout_white_background(im: Image.Image, threshold: int = 248, corner_min: int = 240) -> Image.Image:
    """If all four corners are near-white, make near-white pixels transparent.

    Does not recolor the logo mark itself. Helps JPEG/PNG widget logos sit on the ticket.
    """
    im = im.convert("RGBA")
    w, h = im.size
    if w < 2 or h < 2:
        return im

    def _is_near_white(px, floor):
        r, g, b, a = px
        return a >= 200 and r >= floor and g >= floor and b >= floor

    corners = (
        im.getpixel((0, 0)),
        im.getpixel((w - 1, 0)),
        im.getpixel((0, h - 1)),
        im.getpixel((w - 1, h - 1)),
    )
    if not all(_is_near_white(c, corner_min) for c in corners):
        return im
    r, g, b, a = im.split()
    mask = r.point(lambda p: 255 if p >= threshold else 0)
    mask = ImageChops.multiply(mask, g.point(lambda p: 255 if p >= threshold else 0))
    mask = ImageChops.multiply(mask, b.point(lambda p: 255 if p >= threshold else 0))
    new_a = ImageChops.multiply(a, ImageChops.invert(mask))
    im.putalpha(new_a)
    return im


def _trim_logo(im: Image.Image, alpha_min: int = 12) -> Image.Image:
    """Crop transparent padding only. Does not recolor or redraw the logo."""
    if im.mode != "RGBA":
        im = im.convert("RGBA")
    im = _knockout_white_background(im)
    a = im.getchannel("A")
    # Threshold so faint fringe doesn't keep a huge canvas
    mask = a.point(lambda p: 255 if p >= alpha_min else 0)
    bbox = mask.getbbox()
    if not bbox:
        return im
    return im.crop(bbox)


def _fit_logo(im: Image.Image, max_w: int, max_h: int) -> Image.Image:
    im = _trim_logo(im)
    w, h = im.size
    if w == 0 or h == 0:
        return im
    scale = min(max_w / w, max_h / h)
    nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
    return im.resize((nw, nh), Image.Resampling.LANCZOS)


def _draw_centered_text(draw: ImageDraw.ImageDraw, xy, text, font, fill, **kw):
    kwargs = _arabic_kwargs()
    kwargs.update(kw)
    draw.text(xy, text, font=font, fill=fill, anchor="mm", **kwargs)


def _text_size(draw: ImageDraw.ImageDraw, text, font) -> tuple[int, int]:
    kwargs = _arabic_kwargs()
    bbox = draw.textbbox((0, 0), text, font=font, **kwargs)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _dashed_rounded_rect(draw, box, radius, fill, outline, width, dash=18, gap=12):
    x0, y0, x1, y1 = box
    if fill:
        draw.rounded_rectangle(box, radius=radius, fill=fill)
    # Approximate dashed outline by stroking a path in segments
    # Draw a solid faint under-line then overlay dashes via a mask
    # Simpler: draw the rounded rect outline in gold, then ticket-color gaps
    # We'll walk the perimeter.
    pts = _rounded_rect_points(x0, y0, x1, y1, radius, step=2)
    # Draw dashes along the polyline
    dist = 0.0
    on = True
    seg_len = dash
    i = 0
    while i < len(pts) - 1:
        x_a, y_a = pts[i]
        x_b, y_b = pts[i + 1]
        dx, dy = x_b - x_a, y_b - y_a
        step = (dx * dx + dy * dy) ** 0.5 or 1
        # subdivide
        remain = step
        sx, sy = x_a, y_a
        while remain > 0.01:
            take = min(remain, seg_len - dist)
            t = take / step
            ex = sx + dx * (take / step) if step else sx
            ey = sy + dy * (take / step) if step else sy
            # fix: use remaining of this edge
            ratio = take / remain if remain else 1
            ex = sx + (x_b - sx) * (take / remain)
            ey = sy + (y_b - sy) * (take / remain)
            if on:
                draw.line((sx, sy, ex, ey), fill=outline, width=width)
            dist += take
            remain -= take
            sx, sy = ex, ey
            if dist >= seg_len - 0.01:
                dist = 0.0
                on = not on
                seg_len = dash if on else gap
        i += 1


def _rounded_rect_points(x0, y0, x1, y1, r, step=3):
    import math
    pts = []
    # top edge left to right
    pts.extend([(x, y0) for x in range(int(x0 + r), int(x1 - r) + 1, step)])
    # top-right arc
    for a in range(270, 361, 3):
        rad = math.radians(a)
        pts.append((x1 - r + r * math.cos(rad), y0 + r + r * math.sin(rad)))
    # right edge
    pts.extend([(x1, y) for y in range(int(y0 + r), int(y1 - r) + 1, step)])
    # bottom-right
    for a in range(0, 91, 3):
        rad = math.radians(a)
        pts.append((x1 - r + r * math.cos(rad), y1 - r + r * math.sin(rad)))
    # bottom
    pts.extend([(x, y1) for x in range(int(x1 - r), int(x0 + r) - 1, -step)])
    # bottom-left
    for a in range(90, 181, 3):
        rad = math.radians(a)
        pts.append((x0 + r + r * math.cos(rad), y1 - r + r * math.sin(rad)))
    # left
    pts.extend([(x0, y) for y in range(int(y1 - r), int(y0 + r) - 1, -step)])
    # top-left
    for a in range(180, 271, 3):
        rad = math.radians(a)
        pts.append((x0 + r + r * math.cos(rad), y0 + r + r * math.sin(rad)))
    if pts:
        pts.append(pts[0])
    return pts


def make_coupon_image(store: str, logo_source: str, discount: str, code: str, output: str,
                      width: int = W_DEFAULT, height: int = H_DEFAULT) -> str:
    if not HAS_RAQM:
        print(
            "Warning: Pillow was built without raqm; Arabic letters may not join. "
            "Install libraqm and a raqm-enabled Pillow.",
            file=sys.stderr,
        )

    # Fail early (and strip emoji) for every string that might be drawn.
    store = _strip_unrenderable(CAIRO_VAR, store or "", "store")

    img = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(img)

    # Faint brand % on the charcoal field (DESIGN_SPEC design element)
    if ICON_PERCENT.is_file():
        icon = Image.open(ICON_PERCENT).convert("RGBA")
        th = int(height * 0.9)
        sc = th / icon.height
        icon = icon.resize((max(1, int(icon.width * sc)), th), Image.Resampling.LANCZOS)
        a = icon.split()[-1].point(lambda p: int(p * 0.16))
        icon.putalpha(a)
        layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        layer.paste(icon, (-int(icon.width * 0.12), int(height * 0.08)), icon)
        img = Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")
        draw = ImageDraw.Draw(img)

    # Subtle vignette-like corners
    overlay = Image.new("RGB", (width, height), BG)
    # Ticket geometry
    margin_x, margin_y = 70, 60
    tx0, ty0 = margin_x, margin_y
    tx1, ty1 = width - margin_x, height - margin_y
    radius = 36

    # Drop shadow
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle((tx0 + 8, ty0 + 14, tx1 + 8, ty1 + 14), radius=radius, fill=(0, 0, 0, 90))
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    img = Image.alpha_composite(img.convert("RGBA"), shadow).convert("RGB")
    draw = ImageDraw.Draw(img)

    # Ticket body
    draw.rounded_rectangle((tx0, ty0, tx1, ty1), radius=radius, fill=TICKET)

    # Side notches (ticket punch holes)
    notch_r = 22
    mid_y = (ty0 + ty1) // 2
    draw.ellipse((tx0 - notch_r, mid_y - notch_r, tx0 + notch_r, mid_y + notch_r), fill=BG)
    draw.ellipse((tx1 - notch_r, mid_y - notch_r, tx1 + notch_r, mid_y + notch_r), fill=BG)

    # Vertical perforation between logo panel and content? We'll keep a single stacked layout.
    # Inner gold hairline (solid, slightly inset)
    inset = 22
    draw.rounded_rectangle(
        (tx0 + inset, ty0 + inset, tx1 - inset, ty1 - inset),
        radius=24,
        outline=GOLD_LINE,
        width=2,
    )

    if os.environ.get("COUPON_IMG_V1") == "1":
        # Load and place logo at the top of the ticket
        logo = _fit_logo(_load_logo(logo_source), max_w=780, max_h=190)
        logo_x = (width - logo.width) // 2
        logo_y = ty0 + 58
        img = img.convert("RGBA")
        img.paste(logo, (logo_x, logo_y), logo)
        draw = ImageDraw.Draw(img)

        # Decorative gold rule under the logo
        rule_y = logo_y + logo.height + 28
        rule_w = 280
        draw.line((width // 2 - rule_w // 2, rule_y, width // 2 + rule_w // 2, rule_y), fill=GOLD_LINE, width=2)
        # tiny diamonds at rule ends
        for cx in (width // 2 - rule_w // 2, width // 2 + rule_w // 2):
            draw.polygon([(cx, rule_y - 5), (cx + 5, rule_y), (cx, rule_y + 5), (cx - 5, rule_y)], fill=GOLD)

        # Large Arabic discount. Isolate digits+% so they stay "80%" not "%80".
        # Validate/strip against the bundled Cairo face before drawing anything.
        discount = _strip_unrenderable(CAIRO_VAR, discount, "discount")
        discount_draw = _isolate_ltr_runs(discount)
        discount_font_size = 110
        dfont = _headline_font(discount_font_size)
        max_text_w = (tx1 - tx0) - 200
        while discount_font_size > 64:
            tw, th = _text_size(draw, discount_draw, dfont)
            if tw <= max_text_w:
                break
            discount_font_size -= 4
            dfont = _headline_font(discount_font_size)
        d_w, d_h = _text_size(draw, discount_draw, dfont)
        discount_y = rule_y + 36 + d_h // 2
        _draw_centered_text(draw, (width // 2, discount_y), discount_draw, dfont, INK)

        # Code box — leave a clear gap under the headline for the "الكود" label
        code_text = _strip_unrenderable(CAIRO_VAR, (code or "").strip(), "code")
        code_font = _cairo_font(64, "Bold")
        cbbox = ImageDraw.Draw(Image.new("RGB", (1, 1))).textbbox((0, 0), code_text, font=code_font)
        cw, ch = cbbox[2] - cbbox[0], cbbox[3] - cbbox[1]
        box_w = max(440, cw + 140)
        box_h = max(118, ch + 60)
        box_cx = width // 2
        # ProMore mark sits in a bottom corner, beside the code box (not under it),
        # so we keep a modest footer band and do not push the box up by the logo height.
        promo = None
        promo_max = max(80, int(round(width * PROMORE_LOGO_FRACTION)))
        if PROMORE_LOGO.is_file():
            promo = _fit_logo(_load_logo(str(PROMORE_LOGO)), max_w=promo_max, max_h=promo_max)
        footer_top = ty1 - 72

        label_gap = 64  # space reserved above the box for the Arabic label
        # Preferred: sit the box in the lower half of the ticket, below the headline
        min_box_top = discount_y + d_h // 2 + label_gap + 8
        box_top = min_box_top
        box_bot = box_top + box_h
        if box_bot > footer_top - 8:
            box_bot = footer_top - 8
            box_top = box_bot - box_h
        box_cy = (box_top + box_bot) // 2
        box = (
            box_cx - box_w // 2,
            box_top,
            box_cx + box_w // 2,
            box_bot,
        )
        _dashed_rounded_rect(draw, box, radius=16, fill=CODE_BOX_BG, outline=DASH, width=4, dash=16, gap=10)

        # Small Arabic label "الكود" clearly above the dashed box (no overlap)
        label = _strip_unrenderable(CAIRO_VAR, "الكود", "label")
        label_font = _headline_font(28)
        _draw_centered_text(draw, (box_cx, box[1] - 28), label, label_font, GOLD)

        # Code itself (LTR, centered)
        draw.text((box_cx, box_cy + 2), code_text, font=code_font, fill=INK, anchor="mm")

        # Footer: the user's ProMore logo in the bottom-right corner (~13% of width).
        # It stays secondary to the store logo at the top. The text 'promore.me' is
        # omitted when the mark is present, since the logo already carries the name.
        if promo is not None:
            img = img.convert("RGBA")
            pad_x, pad_y = 28, 22
            px = tx1 - inset - pad_x - promo.width
            py = ty1 - inset - pad_y - promo.height
            img.paste(promo, (px, py), promo)
            draw = ImageDraw.Draw(img)
        else:
            footer = _strip_unrenderable(CAIRO_VAR, "promore.me", "footer")
            footer_font = _cairo_font(26, "Regular")
            draw.text((width // 2, ty1 - 38), footer, font=footer_font, fill=FOOTER, anchor="mm")

    else:
        # ---- V2 layout (default since 2026-12-14; COUPON_IMG_V1=1 restores the old layout): the coupon CODE is the dominant element ----
        # Store logo: kept clear, slightly smaller to free room for the code
        logo = _fit_logo(_load_logo(logo_source), max_w=620, max_h=140)
        logo_x = (width - logo.width) // 2
        logo_y = ty0 + 44
        img = img.convert("RGBA")
        img.paste(logo, (logo_x, logo_y), logo)
        draw = ImageDraw.Draw(img)

        # Details (discount): ~35% smaller and lighter
        discount = _strip_unrenderable(CAIRO_VAR, discount, "discount")
        discount_draw = _isolate_ltr_runs(discount)
        dfs = 72
        dfont = _cairo_font(dfs, "Bold")
        max_text_w = (tx1 - tx0) - 200
        while dfs > 44 and _text_size(draw, discount_draw, dfont)[0] > max_text_w:
            dfs -= 4
            dfont = _cairo_font(dfs, "Bold")
        d_w, d_h = _text_size(draw, discount_draw, dfont)
        discount_y = logo_y + logo.height + 22 + d_h // 2
        _draw_centered_text(draw, (width // 2, discount_y), discount_draw, dfont, INK_SOFT)

        # ProMore mark, bottom-right, secondary
        promo = None
        promo_max = max(80, int(round(width * PROMORE_LOGO_FRACTION)))
        if PROMORE_LOGO.is_file():
            promo = _fit_logo(_load_logo(str(PROMORE_LOGO)), max_w=promo_max, max_h=promo_max)

        # Code: ~2x size, bold high-contrast box (deep teal fill, cream code, gold frame)
        code_text = _strip_unrenderable(CAIRO_VAR, (code or "").strip(), "code")
        cfs = 136
        code_font = _cairo_font(cfs, "ExtraBold")
        meas = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        max_box_w = 900
        while cfs > 80:
            bb = meas.textbbox((0, 0), code_text, font=code_font)
            if bb[2] - bb[0] + 200 <= max_box_w:
                break
            cfs -= 4
            code_font = _cairo_font(cfs, "ExtraBold")
        bb = meas.textbbox((0, 0), code_text, font=code_font)
        cw, ch = bb[2] - bb[0], bb[3] - bb[1]
        box_w = min(max(820, cw + 220), 940)
        box_h = max(250, ch + 120)
        box_cx = width // 2
        top_limit = discount_y + d_h // 2 + 62   # room for the small "الكود" label
        bot_limit = ty1 - inset - 30
        box_cy = (top_limit + bot_limit) // 2
        box_top = box_cy - box_h // 2
        box_bot = box_cy + box_h // 2
        box = (box_cx - box_w // 2, box_top, box_cx + box_w // 2, box_bot)
        # soft shadow under the code box
        sh2 = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        ImageDraw.Draw(sh2).rounded_rectangle((box[0] + 6, box[1] + 12, box[2] + 6, box[3] + 12),
                                              radius=34, fill=(0, 0, 0, 80))
        sh2 = sh2.filter(ImageFilter.GaussianBlur(12))
        img = Image.alpha_composite(img.convert("RGBA"), sh2).convert("RGB")
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle(box, radius=34, fill=BG, outline=GOLD, width=8)
        draw.rounded_rectangle((box[0] + 16, box[1] + 16, box[2] - 16, box[3] - 16),
                               radius=24, outline=GOLD_LINE, width=2)

        label = _strip_unrenderable(CAIRO_VAR, "الكود", "label")
        _draw_centered_text(draw, (box_cx, box_top - 26), label, _cairo_font(22, "Regular"), GOLD)

        draw.text((box_cx, box_cy), code_text, font=code_font, fill=TICKET, anchor="mm",
                  **({"direction": "ltr"} if HAS_RAQM else {}))

        if promo is not None:
            img = img.convert("RGBA")
            px = tx1 - inset - 28 - promo.width
            py = ty1 - inset - 22 - promo.height
            # keep the mark clear of the code box: if they overlap horizontally, it stays in the corner below/right
            img.paste(promo, (px, py), promo)
            draw = ImageDraw.Draw(img)

        else:
            footer = _strip_unrenderable(CAIRO_VAR, "promore.me", "footer")
            footer_font = _cairo_font(26, "Regular")
            draw.text((width // 2, ty1 - 38), footer, font=footer_font, fill=FOOTER, anchor="mm")

    out_path = Path(output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    final = img.convert("RGB")
    final.save(out_path, "PNG", optimize=True)
    return str(out_path)


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Render a 1600x900 Arabic coupon image.")
    p.add_argument("store_pos", nargs="?", help="Store name")
    p.add_argument("logo_pos", nargs="?", help="Logo path or URL")
    p.add_argument("discount_pos", nargs="?", help="Discount text, e.g. خصم حتى 20%%")
    p.add_argument("code_pos", nargs="?", help="Coupon code")
    p.add_argument("output_pos", nargs="?", help="Output PNG path")
    p.add_argument("--store", dest="store_opt")
    p.add_argument("--logo", dest="logo_opt")
    p.add_argument("--discount", dest="discount_opt")
    p.add_argument("--code", dest="code_opt")
    p.add_argument("--output", dest="output_opt")
    p.add_argument("--width", type=int, default=W_DEFAULT)
    p.add_argument("--height", type=int, default=H_DEFAULT)
    args = p.parse_args(argv)
    store = args.store_opt or args.store_pos
    logo = args.logo_opt or args.logo_pos
    discount = args.discount_opt or args.discount_pos
    code = args.code_opt or args.code_pos
    output = args.output_opt or args.output_pos
    missing = [n for n, v in [
        ("store", store), ("logo", logo), ("discount", discount),
        ("code", code), ("output", output),
    ] if not v]
    if missing:
        p.error("missing required arguments: " + ", ".join(missing))
    return store, logo, discount, code, output, args.width, args.height


def main(argv=None):
    store, logo, discount, code, output, width, height = parse_args(argv)
    path = make_coupon_image(store, logo, discount, code, output, width, height)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
