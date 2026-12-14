#!/usr/bin/env python3
"""Pick one Saudi AliExpress product from a secret-free pool and write a Telegram post.

The GitHub Actions runner never calls the AliExpress API and never sees app
keys. A script on the Linux PC fills ``aliexpress/pool_cache.json`` (synced to
the ``tg-state`` branch, same idea as ``amazon-deals/pool_cache.json``) with
already-priced SAR rows and pre-generated ``s.click.aliexpress.com`` links.

Pool schema (``aliexpress/pool_cache.json``)::

    {
      "updated_at": "2026-12-11T20:00:00+03:00",
      "products": [
        {
          "product_id": "1005006123456789",
          "title": "سماعة أذن لاسلكية",
          "price": 49.0,
          "original_price": 99.0,
          "discount_percent": 51,
          "currency": "SAR",
          "rating": 4.8,
          "orders": 15230,
          "image_url": "https://ae01.alicdn.com/kf/example.jpg",
          "url": "https://s.click.aliexpress.com/e/example",
          "ship_to": "SA"
        }
      ]
    }

``rating`` is a 0–5 star average. A value above 5 is read as AliExpress
positive-feedback percent (their ``evaluate_rate``). ``orders`` is recent
order volume. Rows need a SAR price, an https aliexpress affiliate URL, and
(when set) ``ship_to`` of SA. This module keeps products at or above
4.5 stars (or 90% positive) and 500 orders, then skips any ``product_id``
already listed in the posted-state file.

Usage:
  python3 aliexpress/make_product_post.py --state telegram/aliexpress_posted.json --pool aliexpress/pool_cache.json
  python3 aliexpress/make_product_post.py --state telegram/aliexpress_posted.json --mark 1005006123456789

Missing pool, or a pool with nothing left to post, prints ``{"error": ...}``
and exits 0 so the Telegram slot can fall back to Amazon.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
import promo_ar  # noqa: E402

RIYADH = timezone(timedelta(hours=3))
MIN_STAR_RATING = 4.5
MIN_POSITIVE_PERCENT = 90.0
MIN_ORDERS = 500
SA_SHIP = {"SA", "SAU", "KSA", "SAUDI ARABIA", "السعودية"}
COUPON_PAGE = "https://www.promore.me/p/discount-codes.html"
POSTED_KEEP = 500


def now_riyadh() -> datetime:
    return datetime.now(RIYADH)


def load_json(path: Path, default):
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return default
    if not raw.strip():
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _num(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("%", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _int(value) -> int:
    n = _num(value)
    if n is None or n < 0:
        return 0
    return int(n)


def product_rows(data) -> list[dict]:
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get("products") or data.get("items") or []
    else:
        rows = []
    return [r for r in rows if isinstance(r, dict)]


def normalize_product(raw: dict) -> dict | None:
    """Map a pool row onto the fields the selector needs. None if it cannot be posted."""
    pid = raw.get("product_id") or raw.get("productId")
    title = (raw.get("title") or raw.get("title_ar") or raw.get("product_title") or "").strip()
    url = (raw.get("url") or raw.get("promotion_link") or raw.get("affiliate_url") or "").strip()
    if not pid or not title or not url.startswith("https://"):
        return None
    host = (urlparse(url).netloc or "").lower()
    if "aliexpress" not in host:
        return None
    currency = str(raw.get("currency") or "").upper()
    price = _num(raw.get("price_sar"))
    if price is None:
        price = _num(raw.get("price") if currency in ("", "SAR") else None)
    if price is None:
        price = _num(raw.get("sale_price") if currency == "SAR" else None)
    if price is None or price <= 0:
        return None
    original = _num(raw.get("original_price_sar"))
    if original is None and currency in ("", "SAR"):
        original = _num(raw.get("original_price"))
    ship = str(raw.get("ship_to") or raw.get("country") or "").strip()
    rating = _num(raw.get("rating"))
    if rating is None:
        rating = _num(raw.get("evaluate_rate"))
    orders = _int(raw.get("orders") if raw.get("orders") is not None else raw.get("order_count") or raw.get("lastest_volume"))
    discount = _int(raw.get("discount_percent") if raw.get("discount_percent") is not None else raw.get("discount"))
    if discount <= 0 and original and original > price:
        discount = int(round((1 - price / original) * 100))
    return {
        "product_id": str(pid),
        "title": title,
        "price": price,
        "original_price": original,
        "discount_percent": discount if discount > 0 else 0,
        "currency": "SAR",
        "rating": rating,
        "orders": orders,
        "image_url": (raw.get("image_url") or raw.get("product_main_image_url") or "").strip(),
        "image_urls": promo_ar.collect_image_urls(raw),
        "url": url,
        "ship_to": ship.upper() if ship.isascii() else ship,
        "promo_code": str(raw.get("promo_code") or raw.get("coupon_code") or "").strip(),
        "promo_note": str(raw.get("promo_note") or raw.get("coupon_desc") or raw.get("promotion") or "").strip(),
        "promo_until": str(raw.get("promo_until") or raw.get("coupon_expires") or "").strip(),
        "category": str(raw.get("category") or raw.get("product_type") or "").strip(),
    }


def ships_to_sa(product: dict) -> bool:
    ship = product.get("ship_to") or ""
    if not ship:
        return True
    return ship.upper() in SA_SHIP or ship in SA_SHIP


def rating_kind(rating: float | None) -> tuple[str, float]:
    """('stars'|'percent'|'', score). Values above 5 are positive-feedback percent."""
    if rating is None or rating <= 0:
        return "", 0.0
    if rating <= 5:
        return "stars", float(rating)
    return "percent", float(rating)


def is_qualified(product: dict) -> bool:
    if not ships_to_sa(product):
        return False
    if product.get("orders", 0) < MIN_ORDERS:
        return False
    kind, score = rating_kind(product.get("rating"))
    if kind == "stars":
        return score >= MIN_STAR_RATING
    if kind == "percent":
        return score >= MIN_POSITIVE_PERCENT
    return False


def posted_ids(state: dict) -> set[str]:
    ids = set()
    for row in state.get("posted") or []:
        if isinstance(row, dict) and row.get("product_id"):
            ids.add(str(row["product_id"]))
    return ids


def select_product(products: list[dict], already: set[str]) -> dict | None:
    """Highest order count, then highest rating, among qualified products not yet posted."""
    fresh = []
    for raw in products:
        item = normalize_product(raw)
        if not item or item["product_id"] in already or not is_qualified(item):
            continue
        fresh.append(item)
    fresh = [p for p in fresh if _tg_demand_ok("tg-aliexpress", p["product_id"], p.get("title"), p.get("category"), None, "ali")]
    if not fresh:
        return None
    fresh.sort(key=lambda p: (p["orders"], rating_kind(p.get("rating"))[1], p["product_id"]), reverse=True)
    return fresh[0]


def _sar(amount: float) -> str:
    shown = promo_ar.format_amount(amount, isolate=True)
    return shown or ""


def _short_title(title: str, limit: int = 180) -> str:
    text = re.sub(r"\s+", " ", (title or "").strip())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def build_text(product: dict, campaigns: list | None = None) -> str:
    """Arabic HTML in the same shape as Amazon deal posts. Prices use ⃁.

    The caption stays under Telegram's 1024-character sendPhoto limit, keeping
    the price and the product link. An active AliExpress campaign adds one
    text line and does not replace the product image.
    """
    title = _short_title(product["title"])
    parts = [f"<b>{html.escape(title)}</b>"]
    kind, score = rating_kind(product.get("rating"))
    orders = int(product.get("orders") or 0)
    if kind == "stars":
        line = f"⭐ التقييم {score:.1f} من 5"
        if orders > 0:
            line += f" ({orders:,} طلب)"
        parts.append(line)
    elif kind == "percent":
        line = f"⭐ نسبة التقييم {score:.0f}%"
        if orders > 0:
            line += f" ({orders:,} طلب)"
        parts.append(line)
    price = product.get("price")
    original = product.get("original_price")
    if price:
        if original and original > price:
            parts.append(f"<s>{html.escape(_sar(original))}</s> <b>{html.escape(_sar(price))}</b>")
        else:
            parts.append(f"<b>{html.escape(_sar(price))}</b>")
    discount = int(product.get("discount_percent") or 0)
    if discount > 0:
        parts.append(f"🔥 خصم {discount}%")
    # The href quote must close. A missing " makes Telegram reject the message
    # ("Empty attribute name in the tag a") and the slot never falls through.
    parts.extend(["", f'<b><a href="{html.escape(product["url"], quote=True)}">👈 اضغط هنا لمشاهدة العرض</a></b>'])
    parts.extend(["", f'<b><a href="{html.escape(COUPON_PAGE, quote=True)}">🎟️ اضغط هنا لأكواد الخصم لمتاجر أكثر</a></b>'])
    note = product.get("promo_note") or ""
    if note:
        note_ar = promo_ar.arabize_conditions(note)
        if note_ar and not promo_ar.has_english_leak(note_ar):
            parts.extend(["", html.escape(note_ar)])
    mention = promo_ar.sale_mention("aliexpress", campaigns=campaigns)
    if mention:
        parts.extend(["", html.escape(mention)])
    parts.extend(["", "التصنيف: #علي_اكسبرس@promoredotme", "#عروض_السعودية #علي_اكسبرس"])
    return promo_ar.fit_html_caption("\n".join(parts), promo_ar.CAPTION_LIMIT)


def build_social(product: dict, destination: str = "x", seed=None) -> str:
    """X or Threads copy: one affiliate link, ⃁ prices, no t.me URL."""
    return promo_ar.build_social_product(
        store="aliexpress",
        title=product.get("title") or "",
        url=product.get("url") or "",
        price=product.get("price"),
        was_price=product.get("original_price"),
        promo_code=product.get("promo_code") or "",
        promo_note=product.get("promo_note") or "",
        promo_until=product.get("promo_until") or "",
        category=product.get("category") or "",
        specs=product.get("title") or "",
        destination=destination,
        seed=seed if seed is not None else product.get("product_id"),
    )


def mark(state_path: Path, product_id: str) -> dict:
    data = load_json(state_path, {})
    if not isinstance(data, dict):
        data = {}
    posted = [r for r in (data.get("posted") or []) if isinstance(r, dict)]
    posted.append({"product_id": str(product_id), "ts": now_riyadh().isoformat(timespec="seconds")})
    data["posted"] = posted[-POSTED_KEEP:]
    save_json(state_path, data)
    return data


def draft(state_path: Path, pool_path: Path | None) -> dict:
    if pool_path is None or not pool_path.is_file():
        return {"error": "not configured", "detail": "aliexpress pool_cache.json is missing"}
    data = load_json(pool_path, None)
    if not isinstance(data, (dict, list)):
        return {"error": "nothing fresh", "detail": "aliexpress pool_cache.json is empty or not valid JSON"}
    state = load_json(state_path, {})
    if not isinstance(state, dict):
        state = {}
    chosen = select_product(product_rows(data), posted_ids(state))
    if not chosen:
        return {"error": "nothing fresh", "detail": "no unseen high-rating AliExpress product in the pool"}
    urls = [u for u in (chosen.get("image_urls") or []) if str(u).startswith("https://")]
    image = chosen.get("image_url") or ""
    if image and not image.startswith("https://"):
        image = ""
    if image and image not in urls:
        urls.insert(0, image)
    return {
        "product_id": chosen["product_id"],
        "text": build_text(chosen),
        "x_text": build_social(chosen, "x"),
        "threads_text": build_social(chosen, "threads"),
        "image_url": image or (urls[0] if urls else None),
        "image_urls": urls,
        "url": chosen["url"],
        "title": chosen["title"],
        "price": chosen["price"],
        "currency": "SAR",
        "rating": chosen.get("rating"),
        "orders": chosen.get("orders"),
        "discount_percent": chosen.get("discount_percent") or None,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Prepare one AliExpress Telegram product post from pool_cache.json")
    parser.add_argument("--state", required=True, help="Posted-product ledger (aliexpress_posted.json)")
    parser.add_argument("--pool", default="", help="Secret-free pool_cache.json (default: next to the telegram state dir)")
    parser.add_argument("--mark", help="Record product_id as posted and exit")
    args = parser.parse_args(argv)
    state = Path(args.state)
    try:
        if args.mark:
            mark(state, args.mark)
            print(json.dumps({"ok": True, "marked": str(args.mark)}, ensure_ascii=False))
            return 0
        pool = Path(args.pool) if args.pool else None
        if pool is None:
            env_pool = os.environ.get("ALIEXPRESS_POOL")
            if env_pool:
                pool = Path(env_pool)
            else:
                state_dir = os.environ.get("ALIEXPRESS_STATE_DIR")
                if state_dir:
                    pool = Path(state_dir) / "pool_cache.json"
                else:
                    tg = Path(os.environ.get("TELEGRAM_STATE_DIR", "/workspace/telegram"))
                    pool = tg.parent / "aliexpress" / "pool_cache.json"
        print(json.dumps(draft(state, pool), ensure_ascii=False))
        return 0
    except Exception as exc:
        # Never include credentials; this path does not read them.
        print(json.dumps({"error": "nothing fresh", "detail": "aliexpress draft failed"}, ensure_ascii=False))
        print(str(exc.__class__.__name__), file=sys.stderr)
        return 0




def _tg_demand_ok(src, pid, title, category=None, product_type=None, store="amazon"):
    """Saudi demand gate for Telegram product picks (2026-12-14). Kill switch DEMAND_GATE_TG_OFF=1. Fail-open."""
    import os as _os
    if _os.environ.get("DEMAND_GATE_TG_OFF"):
        return True
    try:
        import sys as _sys
        _p = "/home/talal/ProMore_Project/social"
        if _p not in _sys.path:
            _sys.path.insert(0, _p)
        import demand_gate
        return demand_gate.gate_tg(src, pid, title, category, product_type, store)
    except Exception:
        return True

if __name__ == "__main__":
    raise SystemExit(main())
