#!/usr/bin/env python3
"""Branded Arabic campaign card for Amazon and AliExpress sale posts.

Uses the ProMore logo and the Cairo font already shipped in coupons/brand.
Pillow only — no external image API and no secrets. The banner is the photo
for both the first announcement and the once-a-day midday reminder.
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import promo_ar  # noqa: E402

BRAND = ROOT / "coupons" / "brand"
LOGO = BRAND / "promore_logo.png"
FONT = BRAND / "fonts" / "Cairo-VariableFont_slnt,wght.ttf"
COUPON_PAGE = promo_ar.COUPON_PAGE

W, H = 1200, 675
BG = (18, 42, 38)
PANEL = (255, 248, 240)
INK = (22, 22, 22)
GOLD = (166, 124, 58)
TEAL = (14, 92, 82)

_URL_RE = re.compile(r"https?://[^\s<>\"']+")


def store_name(source: str) -> str:
    return "علي إكسبرس" if promo_ar.campaign_source({"source": source}) == "aliexpress" else "أمازون"


def campaign_title(campaign: dict) -> str:
    label = promo_ar.campaign_label(campaign or {})
    if label:
        return label[:80]
    return store_name((campaign or {}).get("source") or "amazon")


def campaign_url(campaign: dict) -> str:
    raw = (campaign or {}).get("url") or (campaign or {}).get("link") or ""
    if isinstance(raw, str) and raw.startswith("https://"):
        return raw
    caption = (campaign or {}).get("caption") or ""
    # Prefer a store link over the coupon page when the caption has both.
    found = _URL_RE.findall(caption)
    for url in found:
        if "promore.me" not in url and "t.me/" not in url:
            return url.rstrip(").,،")
    for url in found:
        if "t.me/" not in url:
            return url.rstrip(").,،")
    return ""


def _detail(campaign: dict, title: str) -> str:
    caption = (campaign or {}).get("caption") or ""
    plain = re.sub(r"<[^>]+>", " ", caption)
    plain = html.unescape(plain)
    plain = _URL_RE.sub(" ", plain)
    plain = promo_ar.arabize_conditions(plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    for prefix in ("بدأت عروض", "تذكير: العروض مستمرة", "تذكير:"):
        if plain.startswith(prefix):
            plain = plain[len(prefix):].strip(" :")
    if not plain or plain == title:
        return ""
    if title and title in plain and len(plain) < len(title) + 8:
        return ""
    if len(plain) > 320:
        plain = plain[:319].rstrip() + "…"
    return plain


def build_caption(campaign: dict, role: str) -> str:
    """Announcement opens with «بدأت عروض». Reminder opens with «تذكير: العروض مستمرة»."""
    title = campaign_title(campaign)
    store = store_name((campaign or {}).get("source") or "")
    if role == "reminder":
        if title and title != store:
            opener = f"تذكير: العروض مستمرة: {title}"
        else:
            opener = f"تذكير: العروض مستمرة على {store}"
    else:
        if title and title != store:
            opener = f"بدأت عروض {title}"
        else:
            opener = f"بدأت عروض {store}"
    parts = [f"<b>{html.escape(opener)}</b>"]
    detail = _detail(campaign, title)
    if detail and detail not in opener:
        parts.append(html.escape(detail))
    url = campaign_url(campaign)
    if url:
        parts.extend(["", f'<b><a href="{html.escape(url, quote=True)}">اضغط هنا</a></b>'])
    else:
        parts.extend(["", f'<b><a href="{html.escape(COUPON_PAGE, quote=True)}">اضغط هنا</a></b>'])
    if COUPON_PAGE not in (url or ""):
        parts.extend(["", f'<b><a href="{html.escape(COUPON_PAGE, quote=True)}">🎟️ أكواد الخصم لمتاجر أكثر</a></b>'])
    return promo_ar.fit_html_caption("\n".join(parts), promo_ar.CAPTION_LIMIT)


def _font(size: int, weight: str = "ExtraBold"):
    from PIL import ImageFont

    if not FONT.is_file():
        raise RuntimeError(f"Cairo font missing: {FONT}")
    font = ImageFont.truetype(str(FONT), size=size)
    try:
        font.set_variation_by_name(weight)
    except OSError:
        axes = {"ExtraBold": 800, "Bold": 700, "SemiBold": 600, "Medium": 500, "Regular": 400}
        try:
            font.set_variation_by_axes([axes.get(weight, 700), 0])
        except OSError:
            pass
    return font


def _arabic_kwargs() -> dict:
    from PIL import features

    if features.check("raqm"):
        return {"language": "ar", "direction": "rtl"}
    return {}


def _fit_line(draw, text: str, font, max_w: int, *, fill, y: int):
    kwargs = _arabic_kwargs()
    size = font.size
    face = font
    while size >= 28:
        bbox = draw.textbbox((0, 0), text, font=face, **kwargs)
        if bbox[2] - bbox[0] <= max_w:
            break
        size -= 4
        face = _font(size, "Bold" if size < 64 else "ExtraBold")
    draw.text((W / 2, y), text, font=face, fill=fill, anchor="mm", **kwargs)
    return face


def render(campaign: dict, dest) -> str:
    """Write a branded JPEG and return its path."""
    from PIL import Image, ImageDraw

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    margin = 48
    draw.rounded_rectangle((margin, margin, W - margin, H - margin), radius=36, fill=PANEL)
    draw.rounded_rectangle((margin, margin, W - margin, margin + 14), radius=8, fill=GOLD)

    if LOGO.is_file():
        logo = Image.open(LOGO).convert("RGBA")
        logo.thumbnail((168, 168), Image.Resampling.LANCZOS)
        lx = (W - logo.width) // 2
        img.paste(logo, (lx, 78), logo)

    source = store_name((campaign or {}).get("source") or "amazon")
    title = campaign_title(campaign)
    kicker = _font(36, "Bold")
    _fit_line(draw, "برومور", kicker, W - 220, fill=GOLD, y=270)
    headline = _font(64, "ExtraBold")
    _fit_line(draw, f"عروض {source}", headline, W - 180, fill=TEAL, y=360)
    if title and title != source:
        sub = _font(42, "SemiBold")
        _fit_line(draw, title, sub, W - 200, fill=INK, y=450)
    foot = _font(32, "Medium")
    _fit_line(draw, "لفترة محدودة", foot, W - 220, fill=GOLD, y=560)

    out = dest if dest.suffix.lower() in (".jpg", ".jpeg") else dest.with_suffix(".jpg")
    img.save(out, format="JPEG", quality=88, optimize=True)
    return str(out)
