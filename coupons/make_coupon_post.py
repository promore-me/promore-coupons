#!/usr/bin/env python3
"""Pick one KSA coupon, write a short Arabic tweet and a coupon image.

Usage:
  python3 /workspace/coupons/make_coupon_post.py
  python3 /workspace/coupons/make_coupon_post.py --mark <store_key>
  python3 /workspace/coupons/make_coupon_post.py --demand-stale
  python3 /workspace/coupons/make_coupon_post.py --update-demand /path/to/counts.json

Every X coupon post appends a short Telegram CTA and https://t.me/promoredotme.
The body is shortened before the CTA is dropped (the CTA is required).
Telegram-only posts (--state coupon_posted.json) never get a Telegram CTA;
about one in three instead append a short X follow CTA.

Prints one JSON object to stdout:
  {"store_key": "...", "text": "...", "image_path": "..."}
  or {"error": "..."}
  --demand-stale prints {"stale": ["store_key", ...]}
  --update-demand merges counts into demand.json and prints {"updated": N, "path": "..."}

--mark records a successful post in posted.json (3-day same-store cooldown).
It does not generate a new post. The JSON from the last run is in last_run.json.

Store choice follows the keyword priority tiers (namshi, then the tier-2
stores, then tier 3, then any other live store). coupon_intent_7d from
demand.json only breaks ties inside the winning tier.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
import promo_ar  # noqa: E402

CODE_DIR = Path(__file__).resolve().parent
DIR = Path(os.environ.get("COUPONS_STATE_DIR", str(CODE_DIR))).resolve()
TG_DIR = Path(os.environ.get("TELEGRAM_STATE_DIR", "/workspace/telegram")).resolve()
COUPONS_JSON = (DIR / "coupons.json") if (DIR / "coupons.json").is_file() else (CODE_DIR / "coupons.json")
LIVE_CACHE = DIR / "cache" / "live_coupons.json"
FETCH_STATE = DIR / "cache" / "fetch_state.json"
POSTED_JSON = DIR / "posted.json"
LAST_RUN_JSON = DIR / "last_run.json"
# Telegram-only hourly posts use a separate state file so they do not burn the
# 3-day X per-store cooldown. X still skips a Telegram store for 12h (dropped
# only if every remaining store would be blocked). Telegram always honors X's
# 3-day marks and never relaxes into them. Telegram does not repost the same
# store offer or the same coupon code within 24 hours (owner, 2026-12-07).
TG_POSTED_JSON = TG_DIR / "coupon_posted.json"
TG_LAST_RUN_JSON = TG_DIR / "coupon_last_run.json"
TG_OWN_COOLDOWN = timedelta(hours=24)
TG_CODE_COOLDOWN = timedelta(hours=24)
TG_CROSS_COOLDOWN = timedelta(hours=12)
LOGOS_DIR = DIR / "logos" / "cache"
OUT_DIR = DIR / "out"
IMAGE_SCRIPT = CODE_DIR / "make_coupon_image.py"
DEMAND_JSON = DIR / "demand.json"
DEMAND_MAX_AGE = timedelta(days=3)

WIDGET_ID = "cf417948-1ae7-4402-8902-a81e303b8cba"
API_URL = (
    "https://coupons.dcmnetwork.com/callwidgetapi"
    f"?widget_id_laraval={WIDGET_ID}&page={{page}}&search_key="
)
PAGE_LINK = "https://www.promore.me/p/discount-codes.html"
TG_CHANNEL_LINK = "https://t.me/+TM1JdLhG35kzN2Y8"  # named invite link "x-posts" (join-source tracking); same card as t.me/promoredotme
X_PROFILE_LINK = "https://x.com/ProMore_Me"
# Appended to every X coupon post (body is shortened so this still fits).
TG_CTA_VARIANTS = [
    "عروض أسرع وأكثر على قناتنا في تيليجرام 👇\n" + TG_CHANNEL_LINK,
    "عروض جديدة وتنوع أكبر على تيليجرام 👇\n" + TG_CHANNEL_LINK,
    "كوبونات وعروض إضافية تتجدد باستمرار على تيليجرام 👇\n" + TG_CHANNEL_LINK,
    "للمزيد من العروض وبشكل أسرع، تيليجرام 👇\n" + TG_CHANNEL_LINK,
    "تنبيه العروض أولًا بأول على تيليجرام 👇\n" + TG_CHANNEL_LINK,
    "عروض أمازون وكوبونات أكثر على تيليجرام 👇\n" + TG_CHANNEL_LINK,
]
# Used only on Telegram-hourly coupon posts (never a Telegram CTA there).
# Telegram-only (HTML): one bold linked X follow line.
X_FOLLOW_CTA_VARIANTS = [
    f'<b><a href="{X_PROFILE_LINK}">🐦 تابعنا على إكس لعروض أكثر</a></b>',
]
USER_AGENT = "Mozilla/5.0 (compatible; promore-coupon-post/1.0)"
RIYADH = timezone(timedelta(hours=3))
COOLDOWN = timedelta(days=3)
API_TIMEOUT = 20

# Keyword tiers (keywords.md when present, else coupons/keyword_priority.json).
# Tier 1 is always preferred to tier 2, then tier 3, then any other live store.
PRIORITY_JSON = CODE_DIR / "keyword_priority.json"
OTHER_WEIGHT = 2
_TIER_WEIGHT = {1: 300, 2: 200, 3: 100}


def parse_keywords_md(text: str) -> dict[int, list[str]]:
    """Read Priority 1/2/3 store lists from a keywords.md file."""
    tiers: dict[int, list[str]] = {1: [], 2: [], 3: []}
    current = None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("<!--"):
            continue
        header = re.match(r"^(?:#+\s*)?Priority\s*(\d+)\b[:\s\-]*(.*)$", line, re.I)
        if header:
            current = int(header.group(1))
            tiers.setdefault(current, [])
            rest = header.group(2).strip()
            if rest:
                for part in re.split(r"[,،]", rest):
                    key = store_key(part.strip(" `\"'"))
                    if key and key not in tiers[current]:
                        tiers[current].append(key)
            continue
        if current is None:
            continue
        bullet = re.match(r"^[-*]\s+(.+)$", line)
        if not bullet:
            continue
        item = bullet.group(1).split("—")[0].split(" - ")[0].strip(" `\"'")
        key = store_key(item)
        if key and key not in tiers[current]:
            tiers[current].append(key)
    return tiers


def _read_keywords_md() -> str:
    candidates = []
    env = os.environ.get("KEYWORDS_MD")
    if env:
        candidates.append(Path(env))
    candidates.extend([
        CODE_DIR / "keywords.md",
        _ROOT / "keywords.md",
        Path("/workspace/keywords.md"),
    ])
    for path in candidates:
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8")
        except OSError:
            continue
    return ""


def load_priority_json(path: Path | None = None) -> dict[int, list[str]]:
    data = load_json(path or PRIORITY_JSON, {})
    raw = data.get("tiers") if isinstance(data, dict) else {}
    tiers: dict[int, list[str]] = {1: [], 2: [], 3: []}
    if isinstance(raw, dict):
        for key, stores in raw.items():
            try:
                n = int(key)
            except (TypeError, ValueError):
                continue
            if isinstance(stores, list):
                tiers[n] = [store_key(str(s)) for s in stores if str(s).strip()]
    return tiers


def load_priority_tiers() -> dict[int, list[str]]:
    """keywords.md wins when it names at least one store; otherwise the JSON map."""
    parsed = parse_keywords_md(_read_keywords_md())
    if any(parsed.values()):
        return parsed
    return load_priority_json()


def priority_stores() -> list[str]:
    tiers = load_priority_tiers()
    out = []
    for n in sorted(tiers):
        for store in tiers.get(n) or []:
            if store not in out:
                out.append(store)
    return out


def priority_tier(store: str, tiers: dict | None = None) -> int:
    tiers = tiers if tiers is not None else load_priority_tiers()
    for n in (1, 2, 3):
        if store in (tiers.get(n) or []):
            return n
    return 99

# Always skipped, even if the API still lists them.
SKIP_STORE_KEYS = {"avantcha", "right-bite-uae", "ticketstodo", "charlotte-tilbury"}

STORE_KEY_ALIASES = {
    "h&m": "hm",
    "h and m": "hm",
    "noon uae ksa": "noon",
    "noon now now - uae ksa": "noon-now",
    "raising canes": "raising-canes",
    "raising cane's": "raising-canes",
    "sun & sand sports": "sun-and-sand-sports",
    "sun and sand sports": "sun-and-sand-sports",
    "under armour": "under-armour",
    "foot locker": "foot-locker",
    "victoria's secret": "victorias-secret",
    "victorias secret": "victorias-secret",
    "fashion.sa": "fashion-sa",
    "styli": "styli",
    "candy more": "candy-more",
    "candymore": "candy-more",
    "shein": "shein",
    "trendyol": "trendyol",
    "lee more": "lee-more",
    "leemore": "lee-more",
    "right bite ksa": "right-bite-ksa",
    "right bite uae": "right-bite-uae",
    "avantcha tea & bar": "avantcha",
    "charlotte tilbury": "charlotte-tilbury",
    "metro brazil": "metro-brazil",
    "new balance": "new-balance",
    "under 500": "under-500",
    "tickets todo": "ticketstodo",
    "ticketstodo": "ticketstodo",
}

STORE_AR = {
    "vogacloset": "فوغا كلوسيت",
    "hm": "إتش آند إم",
    "under-armour": "أندر آرمور",
    "noon": "نون",
    "raising-canes": "ريزنج كينز",
    "sun-and-sand-sports": "صن آند ساند سبورتس",
    "foot-locker": "فوت لوكر",
    "jeeny": "جيني",
    "ubuy": "يوبي",
    "namshi": "نمشي",
    "maje": "ماج",
    "mothercare": "مدركير",
    "new-balance": "نيو بالانس",
    "right-bite-ksa": "رايت بايت",
    "watsons": "واتسونز",
    "victorias-secret": "فيكتوريا سيكريت",
    "crocs": "كروكس",
    "metro-brazil": "مترو برازيل",
    "toyou": "تويو",
    "squatwolf": "سكوات وولف",
    "muji": "موجي",
    "noon-now": "نون ناو",
    "fashion-sa": "فاشن.سا",
    "yola": "يولا",
    "charlotte-tilbury": "شارلوت تيلبوري",
    "estaie": "إستاي",
    "osma": "أوسما",
    "ezhire": "إيزاي هير",
    "under-500": "أندر 500",
    "columbia": "كولومبيا",
    "styli": "ستايلي",
    "candy-more": "كاندي مور",
    "shein": "شي إن",
    "trendyol": "ترينديول",
    "lee-more": "لي مور",
}

# Clean Arabic hashtags only (no & or dots). Used as at most one of the 1–2 tags.
STORE_HASHTAG = {
    "vogacloset": "فوغا_كلوسيت",
    "noon": "نون",
    "jeeny": "جيني",
    "namshi": "نمشي",
    "foot-locker": "فوت_لوكر",
    "under-armour": "أندر_آرمور",
    "raising-canes": "ريزنج_كينز",
    "watsons": "واتسونز",
    "crocs": "كروكس",
    "muji": "موجي",
    "columbia": "كولومبيا",
    "toyou": "تويو",
    "yola": "يولا",
}

GENERIC_TAG = "كوبون_خصم"


# ---------------------------------------------------------------------------
# Logging / JSON
# ---------------------------------------------------------------------------

def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def emit(obj: dict, ok: bool = True) -> int:
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def now_riyadh() -> datetime:
    return datetime.now(RIYADH)


def iso(dt: datetime) -> str:
    return dt.astimezone(RIYADH).strftime("%Y-%m-%dT%H:%M:%S%z")


# ---------------------------------------------------------------------------
# Store keys and coupon normalization
# ---------------------------------------------------------------------------

def store_key(name: str) -> str:
    raw = (name or "").strip()
    lower = raw.lower()
    if lower in STORE_KEY_ALIASES:
        return STORE_KEY_ALIASES[lower]
    slug = lower.replace("&", " and ")
    slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
    return STORE_KEY_ALIASES.get(slug, slug)


def store_ar(key: str, fallback_name: str = "") -> str:
    return STORE_AR.get(key) or (fallback_name or key).strip()


def _strip_html(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()


def normalize_coupon(raw: dict) -> dict | None:
    """Accept either a DCM API item or an entry from coupons.json."""
    if not raw:
        return None
    # Already-normalized live cache
    if raw.get("store_key") and raw.get("code") and raw.get("store_name"):
        out = dict(raw)
        out["store_key"] = store_key(out["store_name"])
        out["terms"] = _strip_html(out.get("terms") or "")
        out["countries"] = out.get("countries") or []
        return out

    name = (raw.get("store_name") or raw.get("store_name_raw") or "").strip()
    code = raw.get("code") or raw.get("coupon")
    if not name or not code:
        return None
    desc = raw.get("campaign_desc") or raw.get("discount_text") or ""
    terms = raw.get("terms") or raw.get("user_term") or ""
    countries = raw.get("countries") or []
    end = raw.get("end_date") or raw.get("end_date_raw")
    logo = raw.get("logo") or raw.get("logo_on_widget") or ""
    return {
        "store_name": name,
        "store_key": store_key(name),
        "code": str(code).strip(),
        "desc": desc.strip(),
        "terms": _strip_html(terms),
        "countries": list(countries),
        "end_date": end,
        "logo": logo,
        "updated_at": raw.get("utime") or raw.get("updated_at_utc") or "",
        "campaign_id": raw.get("campaign_id")
        or (raw.get("idPK") or {}).get("campaignId"),
    }


def parse_end_date(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text or text.lower() == "open":
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def is_expired(coupon: dict, when: datetime | None = None) -> bool:
    when = when or now_riyadh()
    end = parse_end_date(coupon.get("end_date"))
    if end is not None and end <= when:
        return True
    terms = (coupon.get("terms") or "").lower()
    # Catch leftover dated terms like "valid till August 15 2026"
    m = re.search(
        r"(?:valid|expires?|until|till)\s+(?:till\s+)?([a-z]+\s+\d{1,2}\s+\d{4})",
        terms,
    )
    if m:
        for fmt in ("%B %d %Y", "%b %d %Y"):
            try:
                dt = datetime.strptime(m.group(1).title(), fmt).replace(tzinfo=RIYADH)
                if dt <= when:
                    return True
                break
            except ValueError:
                continue
    return False


def is_ksa(coupon: dict) -> bool:
    countries = [c.strip() for c in (coupon.get("countries") or [])]
    if not countries:
        return False
    if "Saudi Arabia" in countries:
        return True
    # Global-only / UAE-only / no KSA
    return False


def is_skipped(coupon: dict) -> bool:
    key = coupon["store_key"]
    if key in SKIP_STORE_KEYS:
        return True
    if not is_ksa(coupon):
        return True
    if is_expired(coupon):
        return True
    return False


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------

def quote_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            urllib.parse.quote(parts.path, safe="/"),
            parts.query,
            parts.fragment,
        )
    )


def http_json(url: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_bytes(url: str) -> bytes:
    req = urllib.request.Request(quote_url(url), headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
        return resp.read()


def load_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log(f"could not read {path}: {exc}")
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def coupons_from_coupons_json(path: Path) -> list[dict]:
    data = load_json(path, None)
    if data is None:
        return []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get("coupons") or data.get("data", {}).get("result") or []
    else:
        rows = []
    out = []
    for row in rows:
        item = normalize_coupon(row)
        if item:
            out.append(item)
    return out


MAX_WIDGET_PAGES = 100


class CouponFetchError(Exception):
    """Live widget fetch failed or returned no coupons; do not use the cache."""


def fetch_all_widget_pages() -> tuple[list[dict], int]:
    """Fetch every DCM widget page until a page returns no rows.

    Raises on HTTP or parse errors. Does not read or write the cache.
    """
    by_id: dict[tuple, dict] = {}
    pages_with_rows = 0
    for page in range(1, MAX_WIDGET_PAGES + 1):
        payload = http_json(API_URL.format(page=page))
        rows = (payload.get("data") or {}).get("result") or []
        incoming = [c for c in (normalize_coupon(r) for r in rows) if c]
        if not incoming:
            break
        pages_with_rows = page
        for row in incoming:
            by_id[(row["store_key"], row["code"].upper())] = row
    else:
        log(f"stopped at widget page cap {MAX_WIDGET_PAGES}")
    return list(by_id.values()), pages_with_rows


def refresh_coupons() -> list[dict]:
    """Replace the coupon cache with a full live fetch. Never fall back to cache."""
    try:
        incoming, pages = fetch_all_widget_pages()
        if not incoming:
            raise CouponFetchError("API returned no coupons")
    except CouponFetchError:
        raise
    except Exception as exc:
        raise CouponFetchError(f"API fetch failed ({exc})") from exc

    save_json(LIVE_CACHE, incoming)
    save_json(
        FETCH_STATE,
        {
            "last_page": pages,
            "fetched_at": iso(now_riyadh()),
            "page_count": pages,
            "coupon_count": len(incoming),
        },
    )
    log(f"API: {pages} page(s), {len(incoming)} coupons; cache replaced")
    return incoming


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------

def load_posted(path: Path | None = None) -> dict:
    data = load_json(path or POSTED_JSON, {})
    if isinstance(data, list):
        data = {"last_template_id": None, "history": data}
    data.setdefault("last_template_id", None)
    data.setdefault("history", [])
    return data


def cooldown_store_keys(
    posted: dict,
    when: datetime | None = None,
    cooldown: timedelta | None = None,
) -> set[str]:
    when = when or now_riyadh()
    cooldown = COOLDOWN if cooldown is None else cooldown
    blocked = set()
    for row in posted.get("history") or []:
        key = row.get("store_key")
        ts = parse_end_date(row.get("posted_at"))
        if not key or ts is None:
            continue
        if when - ts < cooldown:
            blocked.add(key)
    return blocked


def cooldown_code_keys(
    posted: dict,
    when: datetime | None = None,
    cooldown: timedelta | None = None,
) -> set[tuple[str, str]]:
    """(store_key, CODE) pairs posted inside the coupon-code cooldown."""
    when = when or now_riyadh()
    cooldown = TG_CODE_COOLDOWN if cooldown is None else cooldown
    blocked: set[tuple[str, str]] = set()
    for row in posted.get("history") or []:
        key = row.get("store_key")
        code = (row.get("code") or "").strip().upper()
        ts = parse_end_date(row.get("posted_at"))
        if not key or not code or ts is None:
            continue
        if when - ts < cooldown:
            blocked.add((key, code))
    return blocked


def is_telegram_state(path: Path) -> bool:
    return path.resolve() == TG_POSTED_JSON.resolve()


def best_coupon_for_store(coupons: list[dict]) -> dict:
    """One coupon per store: higher % wins; 10% full-price beats 5% all-items."""

    def score(c: dict) -> tuple:
        desc = f"{c.get('desc') or ''} {c.get('terms') or ''}"
        percents = [int(x) for x in re.findall(r"(\d+)\s*%", desc)]
        pct = max(percents) if percents else 0
        full = 1 if re.search(r"full[\s-]*price", desc, re.I) else 0
        # Prefer broader / higher offers. For H&M, 10% full price (10, full=1)
        # ranks above 5% all items (5, full=0).
        return (pct, full)

    return sorted(coupons, key=lambda c: (score(c), c["code"]))[-1]


def group_one_per_store(coupons: list[dict]) -> list[dict]:
    buckets: dict[str, list[dict]] = {}
    for c in coupons:
        buckets.setdefault(c["store_key"], []).append(c)
    return [best_coupon_for_store(v) for v in buckets.values()]


def last_code_for_store(posted: dict, store: str) -> str | None:
    last = None
    for row in posted.get("history") or []:
        if row.get("store_key") == store and row.get("code"):
            last = str(row["code"])
    return last


def rotate_code(coupon: dict, all_coupons: list[dict], posted: dict) -> dict:
    """When a store repeats, prefer a different live code if one exists."""
    key = coupon["store_key"]
    last = last_code_for_store(posted, key)
    if not last:
        return coupon
    alts = [c for c in all_coupons if c.get("store_key") == key]
    others = [c for c in alts if (c.get("code") or "").upper() != last.upper()]
    if others:
        return best_coupon_for_store(others)
    return coupon


def load_demand() -> dict:
    data = load_json(DEMAND_JSON, {})
    return data if isinstance(data, dict) else {}


def priority_weight(store: str) -> int:
    return _TIER_WEIGHT.get(priority_tier(store), OTHER_WEIGHT)


def narrow_to_priority_tier(candidates: list[dict]) -> list[dict]:
    """Keep only the best keyword tier present in this eligible set."""
    if not candidates:
        return candidates
    best = min(priority_tier(c["store_key"]) for c in candidates)
    return [c for c in candidates if priority_tier(c["store_key"]) == best]


def pick_weight(store: str, demand: dict) -> float:
    """Within one keyword tier, coupon_intent_7d breaks the tie.

    If demand.json is missing or the store has no row, fall back to the tier weight.
    """
    pri = priority_weight(store)
    row = demand.get(store) if isinstance(demand.get(store), dict) else None
    if not row:
        return float(pri)
    try:
        intent = max(0, int(row.get("coupon_intent_7d") or 0))
    except (TypeError, ValueError):
        intent = 0
    # Inside the winning keyword tier, demand leads and the tier weight breaks ties.
    return (intent + 1) * 10 + pri


def demand_is_stale_row(row, when: datetime) -> bool:
    if not isinstance(row, dict) or not row.get("checked_at"):
        return True
    ts = parse_end_date(row.get("checked_at"))
    if ts is None:
        return True
    return (when - ts) >= DEMAND_MAX_AGE


def stale_demand_keys(store_keys: list[str], demand: dict, when: datetime | None = None) -> list[str]:
    when = when or now_riyadh()
    stale = []
    for key in store_keys:
        if demand_is_stale_row(demand.get(key), when):
            stale.append(key)
    return stale


def eligible_store_keys() -> list[str]:
    coupons = (
        coupons_from_coupons_json(LIVE_CACHE)
        or coupons_from_coupons_json(COUPONS_JSON)
    )
    usable = [c for c in coupons if not is_skipped(c)]
    keys = sorted({c["store_key"] for c in group_one_per_store(usable)})
    return keys


def pick_coupon(
    candidates: list[dict],
    blocked: set[str],
    demand: dict | None = None,
    hard_blocked: set[str] | None = None,
    posted: dict | None = None,
    allow_relax: bool = True,
) -> dict:
    hard_blocked = hard_blocked or set()
    eligible = [
        c for c in candidates
        if c["store_key"] not in blocked and c["store_key"] not in hard_blocked
    ]
    relaxed = False
    if not eligible and not allow_relax:
        # Telegram: never repeat a store inside its cooldown; the caller skips
        # the coupon or posts an Amazon deal instead.
        raise RuntimeError("all coupon stores are within the cooldown")
    if not eligible:
        # Don't stall a recurring job if every store is in the soft cooldown.
        # hard_blocked (the other channel's marks) is never relaxed.
        eligible = [c for c in candidates if c["store_key"] not in hard_blocked]
        relaxed = True
        log("all eligible stores are within the soft cooldown; picking the least recent")
    if not eligible:
        raise RuntimeError("no eligible KSA coupons to post")

    demand = demand if demand is not None else load_demand()

    def weight(c: dict) -> float:
        return pick_weight(c["store_key"], demand)

    if not relaxed:
        eligible = narrow_to_priority_tier(eligible)

    if relaxed:
        # Least recently posted (or never posted) first, still weighted among ties
        posted = posted if posted is not None else load_posted()
        last_seen: dict[str, datetime] = {}
        for row in posted.get("history") or []:
            ts = parse_end_date(row.get("posted_at"))
            key = row.get("store_key")
            if key and ts is not None:
                last_seen[key] = ts
        epoch = datetime(1970, 1, 1, tzinfo=RIYADH)
        eligible.sort(key=lambda c: last_seen.get(c["store_key"], epoch))
        return eligible[0]

    weights = [weight(c) for c in eligible]
    return random.choices(eligible, weights=weights, k=1)[0]


# ---------------------------------------------------------------------------
# Tweet text
# ---------------------------------------------------------------------------

def discount_ar(coupon: dict) -> str:
    desc = coupon.get("desc") or ""
    terms = coupon.get("terms") or ""
    translated = promo_ar.arabize_conditions(desc)
    if promo_ar.looks_like_offer(translated):
        line = re.sub(r"\s+", " ", translated).strip()
        if 0 < len(line) <= 180:
            return line
    blob = f"{desc} {terms}"
    desc_l = desc.lower()

    upto = re.search(r"up\s*to\s+(\d+)\s*%", desc, re.I)
    pct_m = upto or re.search(r"(?:flat\s+)?(\d+)\s*%", desc, re.I)
    sar_m = re.search(r"(\d+)\s*SAR", desc, re.I)
    pct = int(pct_m.group(1)) if pct_m else None
    cashback = bool(re.search(r"cash\s*back", blob, re.I))
    first = bool(re.search(r"first\s+(order|app)|new\s+user", desc, re.I))
    full = bool(re.search(r"full[\s-]*pric", desc, re.I))
    sitewide = bool(re.search(r"sitewide|everything|all products|all items", desc, re.I))
    delivery = bool(re.search(r"delivery", desc, re.I))

    if pct is None and sar_m:
        return f"خصم {sar_m.group(1)} {promo_ar.SAR_SIGN}"
    if pct is None:
        return "خصم خاص"

    noun = "كاش باك" if cashback else "خصم"
    if upto:
        core = f"{noun} يصل حتى {pct}%"
    else:
        core = f"{noun} {pct}%"

    if first:
        core += " على أول طلب"
    elif full:
        core += " على السعر الكامل"
    elif sitewide and not cashback:
        core += " على الموقع"
    elif delivery and not cashback:
        core += " مع توصيل مجاني" if "free" in desc_l else " على التوصيل"
    return promo_ar.replace_currency(core)


WEIGHT2 = [
    (0x1100, 0x11FF),
    (0x2E80, 0x2FFF),
    (0x3000, 0xA4CF),
    (0xA960, 0xA97F),
    (0xAC00, 0xD7AF),
    (0xF900, 0xFAFF),
    (0xFE10, 0xFE1F),
    (0xFE30, 0xFE4F),
    (0xFF00, 0xFF60),
    (0xFFE0, 0xFFE6),
    (0x1F000, 0x1FFFF),
    (0x20000, 0x2FFFF),
    (0x30000, 0x3FFFF),
]
ZERO_WIDTH = {0x200D, 0xFE0E, 0xFE0F, 0x20E3, *range(0x1F3FB, 0x1F400)}
URL_RE = re.compile(r"https?://[^\s]+")


def _is_w2(cp: int) -> bool:
    return any(a <= cp <= b for a, b in WEIGHT2)


def x_weighted_len(text: str) -> int:
    n = 0
    pos = 0
    for m in URL_RE.finditer(text):
        n += _weighted_run(text[pos:m.start()])
        n += 23
        pos = m.end()
    n += _weighted_run(text[pos:])
    return n


def _weighted_run(s: str) -> int:
    n = 0
    for ch in s:
        cp = ord(ch)
        if cp in ZERO_WIDTH:
            continue
        n += 2 if _is_w2(cp) else 1
    return n


def _templates(p: dict) -> list[str]:
    """Six-plus rotating templates in @ProMore_Me's short-line style.

    The page link is always the last line on its own. 1–2 hashtags max.
    """
    store = p["store"]
    tagged = p["store_tagged"]
    discount = p["discount"]
    code = p["code"]
    link = PAGE_LINK
    extra = f"\n#{GENERIC_TAG}" if p["use_generic_tag"] else ""
    return [
        f"الآن كوبون خصم جديد لـ {tagged} يعطيك {discount}\nالكود: {code}{extra}\nوللمزيد من الكوبونات مثلها:\n{link}",
        f"كوبون خصم جديد من {store}: {discount}، الكود {code}\n#{GENERIC_TAG}\nتفقدو المزيد من هنا:\n{link}",
        f"اللي ناوي على مشتريات حاليا.. كوبون {store} الجديد يعطيك {discount} والكود {code}{extra}\n🎟 اكتشف الكوبونات المتاحة!\n{link}",
        f"كوبون خصم لـ {tagged} يعطيك {discount}\nالكود: {code}\n#{GENERIC_TAG}\n{link}",
        f"للتذكير.. كوبون خصم جديد لدى {store}، {discount}\nالكود {code}{extra}\nلمشاهدة المزيد ⬅️\n{link}",
        f"{discount} من {store} بالكود {code}\n#{GENERIC_TAG}\nكوبونات خصم للعديد من المتاجر\n{link}",
        f"عرض على {store}: {discount}\nالكود: {code}{extra}\nتفقدو المزيد من هنا:\n{link}",
        f"كوبون {tagged} الجديد: {discount}\nالكود {code}\n#{GENERIC_TAG}\nللمزيد زيارة الرابط:\n{link}",
    ]


def _append_cta_if_fits(text: str, cta: str) -> str:
    """Add a CTA only when the result stays within X's 280 weighted characters."""
    candidate = text.rstrip() + "\n" + cta
    if x_weighted_len(candidate) <= 280:
        return candidate
    return text



def html_escape(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


COUPON_STORE_CATEGORIES = {
    "hm": "أزياء", "namshi": "أزياء", "vogacloset": "أزياء", "maje": "أزياء", "victorias-secret": "أزياء",
    "fashion-sa": "أزياء", "yola": "أزياء", "metro-brazil": "أزياء", "under-500": "أزياء",
    "foot-locker": "رياضة", "new-balance": "رياضة", "under-armour": "رياضة", "crocs": "رياضة",
    "sun-and-sand-sports": "رياضة", "squatwolf": "رياضة", "columbia": "رياضة",
    "watsons": "جمال_وعناية", "charlotte-tilbury": "جمال_وعناية",
    "osma": "عطور",
    "right-bite-ksa": "بقالة", "right-bite-uae": "بقالة", "avantcha": "بقالة", "raising-canes": "بقالة",
    "mothercare": "أطفال",
    "muji": "البيت",
    "noon": "إلكترونيات", "noon-now": "إلكترونيات", "ubuy": "إلكترونيات",
}
COUPON_CATEGORY_FALLBACK = "أزياء"  # most DCM coupon stores are fashion


def coupon_category_tag(coupon: dict) -> str:
    """Arabic category for a coupon store: category_tags.json coupon_stores, else built-in map, else fallback."""
    key = coupon.get("store_key") or store_key(coupon.get("store_name") or "")
    mapping = {}
    for base in (os.environ.get("AMAZON_CODE_DIR"), str(Path(__file__).resolve().parent.parent / "amazon-deals"), "/workspace/amazon-deals"):
        if base and (Path(base) / "category_tags.json").is_file():
            try:
                mapping = load_json(Path(base) / "category_tags.json", {}).get("coupon_stores") or {}
            except Exception:
                mapping = {}
            break
    return mapping.get(key) or COUPON_STORE_CATEGORIES.get(key) or COUPON_CATEGORY_FALLBACK


def coupon_store_link(coupon: dict) -> str | None:
    """Real store/affiliate (DCM tracking) URL from the coupon data only; None if absent. Never invented."""
    for k in ("affiliate_url", "tracking_url", "dcm_url", "page_store_link"):
        u = (coupon.get(k) or "").strip() if isinstance(coupon.get(k), str) else ""
        if u.startswith("https://") or u.startswith("http://"):
            return u
    return None


def build_telegram_coupon(coupon: dict, last_template_id) -> tuple[str, int]:
    """Tidy HTML layout for Telegram coupon posts (owner 2026-12-08): bold store, discount, tap-to-copy code,
    optional bold linked store link, bold linked coupon-page CTA (UTM added at send time), category line last."""
    key = coupon["store_key"]
    store = html_escape(store_ar(key, coupon["store_name"]))
    discount = html_escape(discount_ar(coupon))
    code = html_escape(coupon["code"])
    parts = [
        f"🛍️ <b>{store}</b>",
        discount,
        f"الكود: <b><code>{code}</code></b> (اضغط على الكود لنسخه)",
    ]
    store_url = coupon_store_link(coupon)
    if store_url:
        parts.extend(["", f'<b><a href="{html_escape(store_url)}">👈 اضغط هنا للتسوق من المتجر</a></b>'])
    # No UTM here: telegram/hourly.py adds the Telegram UTM (utm_campaign=coupons) at send time.
    parts.extend(["", f'<b><a href="{PAGE_LINK}">🎟️ اضغط هنا لأكواد الخصم لمتاجر أكثر</a></b>'])
    if random.random() < 0.33:
        parts.extend(["", X_FOLLOW_CTA_VARIANTS[0]])
    parts.extend(["", f"التصنيف: #{coupon_category_tag(coupon)}@promoredotme", "#كوبون_خصم #عروض_السعودية"])
    text = "\n".join(parts)
    if "discount-codes.html" not in text:
        text += f'\n<b><a href="{PAGE_LINK}">🎟️ اضغط هنا لأكواد الخصم لمتاجر أكثر</a></b>'
    return text, 3


def build_tweet(coupon: dict, last_template_id, destination: str = "x") -> tuple[str, int]:

    """Build a coupon post. destination is 'x' (Buffer) or 'telegram' (hourly)."""
    if destination == "telegram":
        return build_telegram_coupon(coupon, last_template_id)
    key = coupon["store_key"]
    store = store_ar(key, coupon["store_name"])
    hashtag = STORE_HASHTAG.get(key)
    store_tagged = f"#{hashtag}" if hashtag else store
    # If the opening already uses a store hashtag, still allow #كوبون_خصم (2 max).
    use_generic = True
    payload = {
        "store": store,
        "store_tagged": store_tagged,
        "discount": discount_ar(coupon),
        "code": coupon["code"],
        "use_generic_tag": use_generic,
    }
    templates = _templates(payload)
    ids = list(range(len(templates)))
    if last_template_id in ids and len(ids) > 1:
        ids.remove(last_template_id)
    tid = random.choice(ids)
    text = templates[tid].strip()
    # Guarantee the page link is present, then stay within 280 before any extra CTA.
    if PAGE_LINK not in text:
        text = text.rstrip() + "\n" + PAGE_LINK
    if x_weighted_len(text) > 280:
        # Fall back to a shorter template without an extra CTA line.
        text = (
            f"كوبون خصم جديد لـ {store_tagged}: {payload['discount']}\n"
            f"الكود: {coupon['code']}\n"
            f"{PAGE_LINK}"
        )
        tid = -1
    if x_weighted_len(text) > 280:
        raise RuntimeError("generated tweet exceeds 280 weighted characters")
    # Every X post gets a Telegram CTA. Shorten the body before dropping it.
    cta = random.choice(TG_CTA_VARIANTS)
    candidate = text.rstrip() + "\n" + cta
    if x_weighted_len(candidate) > 280:
        text = (
            f"كوبون خصم جديد لـ {store_tagged}: {payload['discount']}\n"
            f"الكود: {coupon['code']}\n"
            f"{PAGE_LINK}"
        )
        tid = -1
        candidate = text.rstrip() + "\n" + cta
    if x_weighted_len(candidate) > 280:
        text = f"كوبون {store}: {payload['discount']}\nالكود {coupon['code']}\n{PAGE_LINK}"
        candidate = text.rstrip() + "\n" + cta
    if x_weighted_len(candidate) > 280:
        raise RuntimeError("generated tweet exceeds 280 weighted characters with CTA")
    text = candidate
    if x_weighted_len(text) > 280:
        raise RuntimeError("generated tweet exceeds 280 weighted characters")
    if "discount-codes.html" not in text:
        text = text.rstrip() + "\n" + PAGE_LINK
    return text, tid


# ---------------------------------------------------------------------------
# Logo + image
# ---------------------------------------------------------------------------

def logo_candidates(url: str) -> list[str]:
    if not url:
        return []
    out = []
    if "/thumbnails_100/" in url:
        out.append(url.replace("/thumbnails_100/", "/"))
    out.append(url)
    # unique, keep order
    seen = set()
    uniq = []
    for u in out:
        if u not in seen:
            seen.add(u)
            uniq.append(u)
    return uniq


def _ext_from_url(url: str, data: bytes) -> str:
    path = urllib.parse.urlsplit(url).path.lower()
    for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"):
        if path.endswith(ext):
            return ".jpg" if ext == ".jpeg" else ext
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if b"<svg" in data[:200].lower():
        return ".svg"
    return ".bin"


def cached_logo_path(store_key_value: str) -> Path | None:
    if not LOGOS_DIR.is_dir():
        return None
    matches = sorted(LOGOS_DIR.glob(f"{store_key_value}.*"))
    for path in matches:
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif"} and path.stat().st_size > 0:
            return path
    return None


def fetch_logo(coupon: dict) -> Path:
    key = coupon["store_key"]
    existing = cached_logo_path(key)
    if existing:
        return existing
    LOGOS_DIR.mkdir(parents=True, exist_ok=True)
    last_err = None
    for url in logo_candidates(coupon.get("logo") or ""):
        try:
            data = http_bytes(url)
            if len(data) < 32:
                continue
            ext = _ext_from_url(url, data)
            dest = LOGOS_DIR / f"{key}{ext}"
            dest.write_bytes(data)
            log(f"cached logo {dest.name} ({len(data)} bytes)")
            return dest
        except Exception as exc:
            last_err = exc
            continue
    raise RuntimeError(f"could not download a logo for {key}: {last_err}")


def render_image(coupon: dict, logo_path: Path) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / f"{coupon['store_key']}.png"
    store_name = coupon["store_name"].strip()
    discount = discount_ar(coupon)
    cmd = [
        sys.executable,
        str(IMAGE_SCRIPT),
        store_name,
        str(logo_path),
        discount,
        coupon["code"],
        str(out_path),
    ]
    import subprocess

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not out_path.is_file():
        err = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"make_coupon_image.py failed: {err}")
    return out_path


# ---------------------------------------------------------------------------
# --mark and main
# ---------------------------------------------------------------------------

def _paths_for_state(state_path: Path | None) -> tuple[Path, Path]:
    state_path = (state_path or POSTED_JSON).resolve()
    if is_telegram_state(state_path):
        return state_path, TG_LAST_RUN_JSON
    return state_path, LAST_RUN_JSON



def _sync_github_best_effort() -> None:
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


def cmd_mark(store: str, state_path: Path | None = None) -> int:
    key = store_key(store) if " " in store or store.lower() != store else store.strip()
    # If the user passed a display name, slug it; if they passed a key, keep it.
    if store.strip() in STORE_AR or store.strip() in priority_stores() or re.fullmatch(r"[a-z0-9-]+", store.strip()):
        key = store.strip()
    else:
        key = store_key(store)
    state_path, last_run_path = _paths_for_state(state_path)
    posted = load_posted(state_path)
    last = load_json(last_run_path, {})
    template_id = last.get("template_id") if last.get("store_key") == key else None
    code = last.get("code") if last.get("store_key") == key else None
    entry = {
        "store_key": key,
        "posted_at": iso(now_riyadh()),
        "template_id": template_id,
        "code": code,
    }
    posted.setdefault("history", []).append(entry)
    if template_id is not None:
        posted["last_template_id"] = template_id
    cutoff = now_riyadh() - timedelta(days=30)
    kept = []
    for row in posted.get("history") or []:
        ts = parse_end_date(row.get("posted_at"))
        if ts is None or ts >= cutoff:
            kept.append(row)
    posted["history"] = kept
    save_json(state_path, posted)
    if state_path.resolve() == POSTED_JSON.resolve():
        _sync_github_best_effort()
    return emit({"store_key": key, "marked": True, "posted_at": entry["posted_at"]})


def cmd_generate(state_path: Path | None = None) -> int:
    state_path, last_run_path = _paths_for_state(state_path)
    try:
        coupons = refresh_coupons()
    except CouponFetchError as exc:
        log(f"{exc}; skipping coupon post (not using cache)")
        return emit({"skipped": True, "reason": str(exc)}, ok=True)
    usable = [c for c in coupons if not is_skipped(c)]
    if not usable:
        return emit({"error": "no KSA, unexpired coupons available"}, ok=False)
    grouped = group_one_per_store(usable)
    posted = load_posted(state_path)
    if is_telegram_state(state_path):
        # Telegram-only: 24h store + code skip (hard) + X's 3-day marks.
        blocked = cooldown_store_keys(posted, cooldown=TG_OWN_COOLDOWN)
        hard_blocked = cooldown_store_keys(load_posted(POSTED_JSON), cooldown=TG_OWN_COOLDOWN)
        log_label = "telegram"
    else:
        # X / default: 3-day own skip (soft among itself) + 12h Telegram marks
        # (12h; dropped only if nothing else is left).
        blocked = cooldown_store_keys(posted, cooldown=COOLDOWN)
        hard_blocked = cooldown_store_keys(
            load_posted(TG_POSTED_JSON), cooldown=TG_CROSS_COOLDOWN
        )
        log_label = "x"
    if blocked:
        log(f"{log_label} soft cooldown stores: " + ", ".join(sorted(blocked)))
    if hard_blocked:
        log(f"{log_label} hard cooldown stores: " + ", ".join(sorted(hard_blocked)))
    demand = load_demand()
    if not demand:
        log("demand.json missing or empty; falling back to priority weights only")
    try:
        coupon = pick_coupon(
            grouped, blocked, demand, hard_blocked=hard_blocked, posted=posted,
            allow_relax=not is_telegram_state(state_path),
        )
    except RuntimeError:
        if is_telegram_state(state_path):
            raise
        log("dropping telegram 12h skip so X still has a coupon")
        coupon = pick_coupon(grouped, blocked, demand, hard_blocked=set(), posted=posted)
    destination = "telegram" if is_telegram_state(state_path) else "x"
    if destination == "telegram":
        coupon = rotate_code(coupon, usable, posted)
        blocked_codes = cooldown_code_keys(posted, cooldown=TG_CODE_COOLDOWN)
        pair = (coupon["store_key"], (coupon.get("code") or "").strip().upper())
        if pair[1] and pair in blocked_codes:
            alts = [
                c for c in usable
                if c.get("store_key") == coupon["store_key"]
                and (c.get("code") or "").strip().upper()
                and (c["store_key"], (c.get("code") or "").strip().upper()) not in blocked_codes
            ]
            if alts:
                coupon = best_coupon_for_store(alts)
            else:
                retry = [
                    c for c in grouped
                    if c["store_key"] not in blocked
                    and c["store_key"] not in hard_blocked
                    and c["store_key"] != coupon["store_key"]
                ]
                if not retry:
                    raise RuntimeError("all coupon stores are within the cooldown")
                coupon = pick_coupon(
                    retry, blocked, demand, hard_blocked=hard_blocked, posted=posted,
                    allow_relax=False,
                )
                coupon = rotate_code(coupon, usable, posted)
    text, template_id = build_tweet(coupon, posted.get("last_template_id"), destination=destination)
    logo_path = fetch_logo(coupon)
    image_path = render_image(coupon, logo_path)
    result = {
        "store_key": coupon["store_key"],
        "text": text,
        "image_path": str(image_path),
    }
    save_json(
        last_run_path,
        {
            **result,
            "template_id": template_id,
            "code": coupon["code"],
            "generated_at": iso(now_riyadh()),
        },
    )
    log(
        f"picked {coupon['store_key']} code={coupon['code']} "
        f"template={template_id} x_len={x_weighted_len(text)}"
    )
    return emit(result)


def cmd_demand_stale() -> int:
    keys = eligible_store_keys()
    stale = stale_demand_keys(keys, load_demand())
    return emit({"stale": stale, "eligible": len(keys)})


def cmd_update_demand(source: str) -> int:
    path = Path(source)
    incoming = load_json(path, None)
    if not isinstance(incoming, dict):
        return emit({"error": f"could not read demand JSON from {path}"}, ok=False)
    demand = load_demand()
    checked = iso(now_riyadh())
    updated = 0
    for key, val in incoming.items():
        if key.startswith("_") or not isinstance(val, dict):
            continue
        row = dict(demand.get(key) or {})
        changed = False
        for field in ("total_7d", "coupon_intent_7d"):
            if field in val and val[field] is not None:
                try:
                    row[field] = int(val[field])
                    changed = True
                except (TypeError, ValueError):
                    return emit({"error": f"invalid {field} for {key}"}, ok=False)
        if "checked_at" in val and val["checked_at"]:
            row["checked_at"] = str(val["checked_at"])
            changed = True
        elif changed or key not in demand:
            row["checked_at"] = checked
            changed = True
        if changed:
            row.setdefault("total_7d", 0)
            row.setdefault("coupon_intent_7d", 0)
            demand[key] = row
            updated += 1
    save_json(DEMAND_JSON, demand)
    return emit({"updated": updated, "path": str(DEMAND_JSON)})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Prepare one coupon tweet + image (does not post).")
    parser.add_argument(
        "--state",
        metavar="FILE",
        help="posted.json path (default: this folder's posted.json). "
             "Telegram hourly posting uses /workspace/telegram/coupon_posted.json.",
    )
    parser.add_argument(
        "--mark",
        metavar="STORE_KEY",
        help="Record STORE_KEY as posted now (starts the 3-day cooldown). Does not generate a post.",
    )
    parser.add_argument(
        "--demand-stale",
        action="store_true",
        help="Print eligible store keys whose demand.json row is missing or older than 3 days.",
    )
    parser.add_argument(
        "--update-demand",
        metavar="JSON",
        help="Merge a JSON object of {store_key: {total_7d, coupon_intent_7d, checked_at?}} into demand.json.",
    )
    args = parser.parse_args(argv)
    try:
        state_path = Path(args.state).resolve() if args.state else None
        if args.mark:
            return cmd_mark(args.mark, state_path=state_path)
        if args.demand_stale:
            return cmd_demand_stale()
        if args.update_demand:
            return cmd_update_demand(args.update_demand)
        return cmd_generate(state_path=state_path)
    except Exception as exc:
        return emit({"error": str(exc)}, ok=False)


if __name__ == "__main__":
    raise SystemExit(main())
