#!/usr/bin/env python3
"""Daily 'best deals of the day' recap for @promoredotme, around 21:30 Asia/Riyadh.

Prefers Amazon deals already posted to Telegram today (no new overlap).
If fewer than 3 are on record, fills from the cached live pool (skipping X's
7-day marks and today's Telegram posts) and marks any fillers used.

A once-per-day guard in once_a_day.json (tg-state) stops a second run
(the Actions oneshot or the runner) from posting twice.

Usage:
  python3 /workspace/telegram/digest.py
  python3 /workspace/telegram/digest.py --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("TELEGRAM_STATE_DIR", "/workspace/telegram")).resolve()
sys.path.insert(0, os.environ.get("AMAZON_CODE_DIR", "/workspace/amazon-deals"))
sys.path.insert(0, str(CODE_DIR))
import fetch_deals  # noqa: E402
import make_post  # noqa: E402
import once_a_day  # noqa: E402
import team_log  # noqa: E402
import utm  # noqa: E402

RIYADH = timezone(timedelta(hours=3))
TAG = "pmme06-21"
PAGE_LINK = "https://www.promore.me/p/discount-codes.html"
ENV_FILE = STATE_DIR / ".env"
LOG = Path(os.environ.get("TELEGRAM_LOG", str(STATE_DIR / "hourly.log")))
AMAZON_TG_STATE = STATE_DIR / "amazon_posted.json"
TOP_N = 5


def now_riyadh() -> datetime:
    return datetime.now(RIYADH)


def load_dotenv() -> None:
    if os.environ.get("TG_BOT_TOKEN"):
        return
    env_file = ENV_FILE if ENV_FILE.is_file() else Path("/workspace/telegram/.env")
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("TG_BOT_TOKEN="):
            os.environ["TG_BOT_TOKEN"] = line.split("=", 1)[1].strip().strip("'").strip('"')
            return



def _redact(text) -> str:
    s = str(text)
    tok = os.environ.get("TG_BOT_TOKEN") or ""
    if tok:
        s = s.replace(tok, "***")
    s = re.sub(r"bot[0-9]{6,}:[A-Za-z0-9_-]{20,}", "bot***", s)
    return s


def log(msg: str) -> None:
    stamp = now_riyadh().strftime("%Y-%m-%d %H:%M:%S %z")
    line = f"{stamp} digest: {_redact(msg)}"
    try:
        LOG.open("a", encoding="utf-8").write(line + "\n")
    except OSError:
        pass
    if sys.stderr.isatty():
        print(line, file=sys.stderr, flush=True)


def html_escape(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def todays_posts(state: dict, today) -> list[dict]:
    out = []
    for row in state.get("posted") or []:
        try:
            ts = datetime.fromisoformat(row["ts"])
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts.astimezone(RIYADH).date() == today:
                out.append(row)
        except Exception:
            continue
    return out


def enrich_from_pool(rows: list[dict], deals_by_asin: dict) -> list[dict]:
    filled = []
    for row in rows:
        deal = deals_by_asin.get(row["asin"]) or {}
        filled.append({
            "asin": row["asin"],
            "discount_percent": row.get("discount_percent") or deal.get("discount_percent") or 0,
            # Owner rule 2026-12-01: recompute a validated name; Arabic page link always.
            # brand-checked name from the live title only (old stored names may lack the brand)
            "name": make_post.product_name(deal) if deal.get("title") else None,
            "url": make_post.amazon_links.product_url(row["asin"]),
            "price": deal["price"] if deal.get("price") is not None else row.get("price"),
            "was_price": deal["was_price"] if deal.get("was_price") is not None else row.get("was_price"),
            "title": deal.get("title"),
            "rating": deal.get("rating"),
            "reviews": deal.get("reviews"),
            "category": deal.get("category"),
            "product_type": deal.get("product_type"),
        })
    return [f for f in filled if f.get("name")]   # never list a product with an unclear name


def fill_from_pool(already: list[dict], deals: list[dict], needed: int) -> list[dict]:
    used = {r["asin"] for r in already}
    x_skip = make_post.asins_from_state_file(make_post.DEFAULT_STATE, days=make_post.REPOST_DAYS)
    # Owner rule 2026-12-08: also skip the same product in another color/size.
    bkeys = make_post.product_keys_from_state_file(make_post.DEFAULT_STATE, days=make_post.REPOST_DAYS)
    bkeys += [make_post.product_key_tokens(r.get("name") or "") for r in already]
    cands = make_post._qualifying(deals, used | x_skip, [k for k in bkeys if k])
    cands.sort(
        key=lambda d: (
            make_post.commission.estimated_commission(d)["estimated_commission"],
            d.get("discount_percent") or 0,
        ),
        reverse=True,
    )
    cands = make_post.commission.diversify(
        cands,
        key=lambda d: make_post.commission.fee_bucket_for(d)[0],
        limit=None,
        max_per_bucket=2,
    )
    added = []
    added_keys = []
    for d in cands:
        if len(already) + len(added) >= needed:
            break
        k = make_post.deal_product_key(d)
        if make_post.product_key_blocked(k, added_keys):
            continue   # another color/size of a product already in this digest
        added_keys.append(k)
        added.append({
            "asin": d["asin"],
            "discount_percent": d["discount_percent"],
            "name": make_post.product_name(d),
            "url": make_post.amazon_links.product_url(d["asin"]),
            "price": d.get("price"),
            "was_price": d.get("was_price"),
            "title": d.get("title"),
            "rating": d.get("rating"),
            "reviews": d.get("reviews"),
            "category": d.get("category"),
            "product_type": d.get("product_type"),
            "filler": True,
        })
    return added


def build_text(items: list[dict], today) -> str:
    date_ar = today.strftime("%Y-%m-%d")
    lines = [f"🌙 <b>أفضل عروض اليوم على أمازون</b>", f"<i>{date_ar}</i>", ""]
    for i, it in enumerate(items, 1):
        name = html_escape(it.get("name") or it["asin"])
        lines.append(f"{i}. <b>{name}</b>")
        rating = make_post.telegram_rating_line(it.get("rating"), it.get("reviews"))
        if rating:
            lines.append(rating)
        if it.get("name"):
            for dl in make_post.telegram_detail_lines(it, it.get("name"))[:1]:
                lines.append("✨ " + html_escape(dl))
        prices = make_post.telegram_price_html(it.get("price"), it.get("was_price"), compact=True, note=False)
        if prices:
            lines.append(prices)
        saving = make_post.telegram_saving_line(it.get("discount_percent"), it.get("price"), it.get("was_price"))
        if saving:
            lines.append(saving)
        lines.append(make_post.telegram_offer_link(it["url"]))
        lines.append("")
    lines.append("عروض مستمرة على القناة 👇")
    lines.append(make_post.telegram_coupon_cta())
    lines.append("")
    tags = []
    for it in items:
        t = make_post.category_tag_for(it)
        if t and t not in tags:
            tags.append(t)
    if not tags:
        tags = [make_post.amazon_fallback_tag()]
    lines.append("التصنيف: " + " ".join(f"#{t}@promoredotme" for t in tags))
    lines.append("#أمازون #عروض_السعودية")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    load_dotenv()
    today = now_riyadh().date()
    state = make_post.load_state(str(AMAZON_TG_STATE))
    cache = fetch_deals.load_pool(tag=TAG)
    deals = cache.get("deals") or []
    deals_by = {d["asin"]: d for d in deals}
    items = enrich_from_pool(todays_posts(state, today), deals_by)
    def _item_score(r):
        src = deals_by.get(r["asin"], r)
        merged = dict(src)
        for k in ("price", "was_price", "discount_percent", "title", "product_type", "category"):
            if r.get(k) is not None:
                merged[k] = r.get(k)
        est = make_post.commission.estimated_commission(merged)["estimated_commission"]
        return (est, r.get("discount_percent") or 0)
    items.sort(key=_item_score, reverse=True)
    # unique ASINs, keep highest first
    seen = set()
    uniq = []
    for it in items:
        if it["asin"] in seen:
            continue
        seen.add(it["asin"])
        uniq.append(it)
    items = uniq
    fillers = []
    if len(items) < 3:
        fillers = fill_from_pool(items, deals, TOP_N)
        items = items + fillers
    items = items[:TOP_N]
    if not items:
        log("skip: no deals to recap")
        return 0
    text = utm.tag_promore_links(build_text(items, today))
    if args.dry_run:
        print(json.dumps({
            "dry_run": True,
            "kind": "digest",
            "count": len(items),
            "asins": [i["asin"] for i in items],
            "text": text,
        }, ensure_ascii=False, indent=2))
        log(f"dry-run would post digest of {len(items)} deals")
        return 0
    if not os.environ.get("TG_BOT_TOKEN"):
        log("error: TG_BOT_TOKEN missing")
        return 1
    import subprocess
    with once_a_day.DayLock("digest") as lock:
        prior = lock.already_done()
        if prior:
            log(f"skip: already posted today message_id={prior.get('message_id')}")
            print(json.dumps({"ok": True, "skip": "already posted today", "message_id": prior.get("message_id")}, ensure_ascii=False))
            return 0
        proc = subprocess.run(
            [sys.executable, str(CODE_DIR / "tg_post.py"), "--html", "--text", text],
            capture_output=True, text=True, timeout=120,
        )
        raw = (proc.stdout or "").strip()
        try:
            result = json.loads(raw) if raw else {"error": proc.stderr}
        except json.JSONDecodeError:
            result = {"error": raw or proc.stderr}
        if not result.get("ok"):
            log(f"error posting digest: {result}")
            return 1
        for it in fillers:
            make_post.mark(str(AMAZON_TG_STATE), it["asin"])
        lock.mark({"message_id": result.get("message_id")})
        try:
            team_log.append_post("amazon", result.get("message_id"))
        except Exception as exc:
            log(f"warn: team-log: {exc}")
        log(f"posted digest n={len(items)} message_id={result.get('message_id')}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
