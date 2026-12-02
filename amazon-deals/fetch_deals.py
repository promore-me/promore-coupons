#!/usr/bin/env python3
"""Fetch current deals from amazon.sa's public deals / White Friday pages.

The main page embeds a 30-item productSearchResponse *and* ~100 collection
carousel cards with official discount badges. Extra White Friday collection
pages are merged in. Results are cached for ~90 minutes so posting jobs do
not hit Amazon on every run.

Usage:
  python3 fetch_deals.py                  # print cached/fresh qualifying-ish list
  python3 fetch_deals.py --refresh        # force a pool refresh
  python3 fetch_deals.py --stats          # print pool counts only
"""
import argparse, json, re, sys, time, datetime, os, urllib.request, gzip

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
KEY = '"productSearchResponse":'
DEFAULT_TAG = "pmme06-21"
def _env_dir(name, default):
    return os.path.abspath(os.environ.get(name, default))

CACHE_PATH = os.path.join(
    _env_dir("AMAZON_STATE_DIR", os.path.dirname(os.path.abspath(__file__))),
    "pool_cache.json",
)
CACHE_MAX_AGE = 90 * 60          # seconds (1.5 hours)
STALE_MAX_AGE = 24 * 3600        # never fall back to deals older than a day
REQUEST_GAP = 2.0                # polite delay between page fetches
MAIN_URL = "https://www.amazon.sa/-/ar/deals?language=ar_AE"
COLLECTION_BUBBLES = [
    "deals-collection-electronics",
    "deals-collection-home",
    "deals-collection-kitchen",
    "deals-collection-beauty",
    "deals-collection-grocery",
    "deals-collection-mobile",
    "deals-collection-highdiscount",
    "deals-collection-computers",
]


def fetch(url, lang, retries=1):
    """GET the page; on a truncated/network error, wait 15s and retry once."""
    import http.client, urllib.error
    for attempt in range(retries + 1):
        try:
            return _fetch_once(url, lang)
        except (http.client.IncompleteRead, urllib.error.URLError, ConnectionError, TimeoutError):
            if attempt >= retries:
                raise
            time.sleep(15)


def _fetch_once(url, lang):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ar-SA,ar;q=0.9,en;q=0.8" if lang == "ar" else "en-US,en;q=0.9",
        "Accept-Encoding": "gzip",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
    return data.decode("utf-8", "replace")


def text_of(node):
    try:
        return "".join(f.get("text", "") for f in node["content"]["fragments"]).strip()
    except Exception:
        return None


def _hires_image(url):
    if not url:
        return None
    # Strip Amazon size suffixes: .../I/41abc._AC_SR240,220_.jpg -> .../I/41abc.jpg
    return re.sub(r"\._[A-Z][A-Z0-9_,]+_\.(jpg|jpeg|png|webp)$", r".\1", url, flags=re.I)


def parse(html, tag):
    """Parse the embedded productSearchResponse JSON (full product fields)."""
    if "validateCaptcha" in html or "captcha" in html.lower()[:20000]:
        raise RuntimeError("Amazon returned a captcha/robot check")
    i = html.find(KEY)
    if i < 0:
        return []
    obj, _ = json.JSONDecoder().raw_decode(html, i + len(KEY))
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    out = []
    for p in obj.get("products", []) or []:
        price = p.get("price") or {}
        pay = (price.get("priceToPay") or {}).get("price")
        was = (price.get("basisPrice") or {}).get("price")
        pay = float(pay) if pay else None
        was = float(was) if was else None
        badge = p.get("dealBadge") or {}
        label = text_of(badge.get("label")) if badge.get("label") else None
        msg = text_of(badge.get("messaging")) if badge.get("messaging") else None
        m = re.search(r"(\d{1,2})\s*%", label or "")
        pct = int(m.group(1)) if m else None
        if pct is None and pay and was and was > pay:
            pct = round((was - pay) / was * 100)
        cat = p.get("productCategory") or {}
        rev = p.get("customerReviews") or {}
        img = (p.get("image") or {}).get("hiRes") or (p.get("image") or {}).get("lowRes") or {}
        asin = p.get("asin")
        if not asin:
            continue
        out.append({
            "asin": asin,
            "title": p.get("title"),
            "category": (cat.get("symbol") or "").replace("gl_", "") or None,
            "product_type": cat.get("productType"),
            "price": pay,
            "was_price": was,
            "currency": "SAR",
            "discount_percent": pct,
            "discount_source": "amazon_badge" if m else ("computed" if pct else None),
            "savings_amount": round(was - pay, 2) if pay and was else None,
            "deal_label": msg or label,
            "deal_state": (p.get("dealDetails") or {}).get("state") or "AVAILABLE",
            "coupon": p.get("coupon"),
            "rating": ((rev.get("rating") or {}).get("shortDisplayString")),
            "reviews": ((rev.get("count") or {}).get("value")),
            "image": _hires_image(f'{img["baseUrl"]}.{img["extension"]}' if img.get("baseUrl") else None),
            "url": f"https://www.amazon.sa/dp/{asin}?tag={tag}",  # plain link (owner rule 2026-12-01)
            "fetched_at": now,
            "source": "psr",
        })
    return out


def _parse_price(chunk, css_class):
    m = re.search(
        rf'class="[^"]*{re.escape(css_class)}[^"]*"[^>]*>\s*<span class="a-offscreen">[^0-9]*([\d,.]+)',
        chunk,
    )
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def parse_cards(html, tag):
    """Parse White Friday / deals carousel cards (official % badge, no review count)."""
    if "validateCaptcha" in html or "captcha" in html.lower()[:20000]:
        raise RuntimeError("Amazon returned a captcha/robot check")
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    out = []
    parts = re.split(r'<div class="a-cardui dcl-product"', html)
    for part in parts[1:]:
        chunk = part[:5000]
        am = re.search(r"/dp/([A-Z0-9]{10})", chunk)
        if not am:
            continue
        asin = am.group(1)
        tm = re.search(r'class="[^"]*dcl-product-label[^"]*"[^>]*>\s*<span>([^<]+)</span>', chunk)
        title = (tm.group(1).strip() if tm else None) or None
        bm = re.search(
            r"خصم\s*</span>\s*<span class=\"a-size-mini\">\s*(\d{1,2})\s*%",
            chunk,
        ) or re.search(r"خصم\s+(\d{1,2})\s*%", chunk)
        pct = int(bm.group(1)) if bm else None
        pay = _parse_price(chunk, "dcl-product-price-new")
        was = _parse_price(chunk, "dcl-product-price-old")
        img = None
        dyn = re.search(r"https://m\.media-amazon\.com/images/I/[^\s\"&]+_AC_SR480,440_\.jpe?g", chunk)
        if dyn:
            img = dyn.group(0)
        else:
            sm = re.search(r'src="(https://m\.media-amazon\.com/images/I/[^"]+)"', chunk)
            img = sm.group(1) if sm else None
        out.append({
            "asin": asin,
            "title": title,
            "category": None,
            "product_type": None,
            "price": pay,
            "was_price": was,
            "currency": "SAR",
            "discount_percent": pct,
            "discount_source": "amazon_badge" if pct is not None else None,
            "savings_amount": round(was - pay, 2) if pay and was else None,
            "deal_label": None,
            "deal_state": "AVAILABLE",
            "coupon": None,
            "rating": None,
            "reviews": None,
            "image": _hires_image(img),
            "url": f"https://www.amazon.sa/dp/{asin}?tag={tag}",  # plain link (owner rule 2026-12-01)
            "fetched_at": now,
            "source": "card",
        })
    return out


def merge_deals(*groups):
    """PSR rows win over carousel cards for the same ASIN (they carry reviews/type)."""
    by = {}
    # cards first, PSR second so PSR overwrites
    for group in groups:
        for d in group:
            asin = d.get("asin")
            if not asin:
                continue
            prev = by.get(asin)
            if prev is None or (prev.get("source") == "card" and d.get("source") == "psr"):
                by[asin] = d
            elif prev is not None and prev.get("reviews") is None and d.get("reviews") is not None:
                by[asin] = d
    return list(by.values())


def _page_urls():
    urls = [MAIN_URL]
    for bubble in COLLECTION_BUBBLES:
        urls.append(
            f"https://www.amazon.sa/-/ar/whitefriday?language=ar_AE&bubble-id={bubble}"
        )
    return urls


def parse_page(html, tag):
    return merge_deals(parse_cards(html, tag), parse(html, tag))


def _load_cache(path=CACHE_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def _save_cache(data, path=CACHE_PATH):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def cache_age_seconds(cache):
    if not cache or not cache.get("fetched_at"):
        return None
    try:
        ts = datetime.datetime.fromisoformat(cache["fetched_at"])
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=datetime.timezone.utc)
        return (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
    except Exception:
        return None



def _sync_github_best_effort():
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return
    script = "/workspace/telegram/sync_to_github.sh"
    if not os.path.isfile(script) or not os.environ.get("GH_TOKEN"):
        return
    try:
        import subprocess
        subprocess.run([script], timeout=90, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass

def refresh_pool(tag=DEFAULT_TAG, path=CACHE_PATH, log=None):
    """Fetch the main deals page plus a few collection pages. On total failure, keep the old cache."""
    log = log or (lambda m: print(m, file=sys.stderr))
    old = _load_cache(path)
    deals = []
    sources = []
    fails = 0
    for i, url in enumerate(_page_urls()):
        if fails >= 2 and not deals:
            # Amazon unreachable from this network: stop early so cron callers (300s budget) don't time out.
            log("pool: 2 consecutive page failures; giving up this refresh")
            break
        if i:
            time.sleep(REQUEST_GAP)
        t0 = time.time()
        try:
            html = fetch(url, "ar", retries=1)
            page = parse_page(html, tag)
            before = len({d["asin"] for d in deals})
            deals = merge_deals(deals, page)
            after = len({d["asin"] for d in deals})
            sources.append({
                "url": url,
                "ok": True,
                "n": len(page),
                "added": after - before,
                "seconds": round(time.time() - t0, 1),
            })
            log(f"pool: {url.split('bubble-id=')[-1] if 'bubble-id=' in url else 'main'} "
                f"+{after - before} (page {len(page)}, union {after})")
            # Checkpoint after each successful page so an interrupt keeps what we have.
            if deals:
                _save_cache({
                    "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                    "tag": tag,
                    "sources": sources,
                    "deals": deals,
                    "partial": True,
                }, path)
        except Exception as e:
            fails += 1
            sources.append({"url": url, "ok": False, "error": str(e)})
            log(f"pool: fetch failed ({e})")
    if not deals:
        age = cache_age_seconds(old) if old else None
        if old and old.get("deals") and age is not None and age < STALE_MAX_AGE:
            log(f"pool: all fetches failed; using stale cache ({int(age)}s old)")
            return old
        raise RuntimeError("Amazon pool refresh failed and no cache is available")
    data = {
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "tag": tag,
        "sources": sources,
        "deals": deals,
    }
    _save_cache(data, path)
    log(f"pool: saved {len(deals)} unique deals")
    _sync_github_best_effort()
    return data


def load_pool(tag=DEFAULT_TAG, path=CACHE_PATH, max_age=CACHE_MAX_AGE, force=False, log=None):
    """Return the cached pool, refreshing if missing, stale, or force=True."""
    log = log or (lambda m: print(m, file=sys.stderr))
    cache = _load_cache(path)
    age = cache_age_seconds(cache)
    if not force and cache and cache.get("deals") and age is not None and age < max_age:
        log(f"pool: cache hit ({int(age)}s old, {len(cache['deals'])} deals)")
        return cache
    return refresh_pool(tag=tag, path=path, log=log)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="ar", choices=["ar", "en"])
    ap.add_argument("--min-discount", type=int, default=0)
    ap.add_argument("--tag", default=DEFAULT_TAG)
    ap.add_argument("--limit", type=int, default=0, help="0 = no limit")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args()
    cache = load_pool(tag=a.tag, force=a.refresh)
    deals = cache.get("deals") or []
    deals = [d for d in deals
             if d.get("deal_state") in (None, "AVAILABLE")
             and (d.get("discount_percent") or 0) >= a.min_discount]
    if a.stats:
        json.dump({
            "fetched_at": cache.get("fetched_at"),
            "unique": len(cache.get("deals") or []),
            "available_min_discount": len(deals),
            "sources": cache.get("sources"),
        }, sys.stdout, ensure_ascii=False, indent=2)
        print()
        return
    if a.limit:
        deals = deals[: a.limit]
    json.dump(deals, sys.stdout, ensure_ascii=False, indent=2)
    print()


if __name__ == "__main__":
    main()
