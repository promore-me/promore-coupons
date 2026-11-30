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

# Preferred fonts (Noto for Arabic joining via raqm)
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
KUFI_EXTRABOLD = _find_font(
    "/usr/share/fonts/truetype/noto/NotoKufiArabic-ExtraBold.ttf",
    "/usr/share/fonts/truetype/noto/NotoKufiArabic-Bold.ttf",
    NASKH_BOLD,
)
KUFI_BOLD = _find_font(
    "/usr/share/fonts/truetype/noto/NotoKufiArabic-Bold.ttf",
    NASKH_BOLD,
)
CAIRO_VAR = _find_font(
    "/usr/share/fonts/truetype/sand-box/google/Cairo/Cairo-VariableFont_slnt,wght.ttf",
)
SANS_BOLD = _find_font(
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)
SANS_REG = _find_font(
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)

# Palette
BG = (18, 42, 38)          # deep teal backdrop
TICKET = (255, 248, 240)   # warm paper
TICKET_EDGE = (232, 220, 204)
INK = (22, 22, 22)
INK_SOFT = (90, 80, 70)
GOLD = (166, 124, 58)
GOLD_LINE = (184, 146, 78)
DASH = (166, 124, 58)
CODE_BOX_BG = (255, 252, 247)
FOOTER = (120, 110, 98)

HAS_RAQM = bool(features.check("raqm"))

# User's own mark, shown secondary to the store logo (bottom corner, ~13% of width).
PROMORE_LOGO = Path(__file__).resolve().parent / "brand" / "promore_logo.png"
PROMORE_LOGO_FRACTION = 0.13

def _headline_font(size: int) -> ImageFont.FreeTypeFont:
    """Cairo ExtraBold covers Arabic plus the ASCII percent sign."""
    if os.path.isfile(CAIRO_VAR):
        font = ImageFont.truetype(CAIRO_VAR, size=size)
        try:
            font.set_variation_by_name("ExtraBold")
        except OSError:
            try:
                font.set_variation_by_axes([800, 0])  # Weight, Slant
            except OSError:
                pass
        return font
    if os.path.isfile(KUFI_EXTRABOLD):
        return ImageFont.truetype(KUFI_EXTRABOLD, size=size)
    return _font(SANS_BOLD, size)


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

    img = Image.new("RGB", (width, height), BG)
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
    code_text = (code or "").strip()
    code_font = _font(SANS_BOLD, 64)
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
    label_font = _headline_font(28) if os.path.isfile(CAIRO_VAR) else _font(NASKH_REG, 28)
    label = "الكود"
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
        footer_font = _font(SANS_REG, 26)
        draw.text((width // 2, ty1 - 38), "promore.me", font=footer_font, fill=FOOTER, anchor="mm")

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
