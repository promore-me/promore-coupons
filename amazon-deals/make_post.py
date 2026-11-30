#!/usr/bin/env python3
"""Build one ready-to-post deal text from the cached amazon.sa deals pool.

Draft:   python3 /workspace/amazon-deals/make_post.py
Mark:    python3 /workspace/amazon-deals/make_post.py --mark <ASIN>   (run only AFTER the post is live)
Options: --state <file> (default posted.json next to this script)
Output:  JSON {"asin","text","discount_percent","image_url"} or {"error": "..."}

X posts (default state) always append a short Telegram CTA, then the Amazon
affiliate link last so X previews the product image. Telegram-only posts
(--state /workspace/telegram/amazon_posted.json) never get a Telegram CTA.
"""
import argparse, datetime, json, os, random, re, sys, unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import commission
import fetch_deals

# ---------------- thresholds / settings ----------------
TAG = "pmme06-21"
MIN_DISCOUNT = 15
MAX_DISCOUNT = 70
MIN_REVIEWS = 20
REPOST_DAYS = 7
MAX_NAME_WORDS = 8
TOP_POOL = 8            # X: pick randomly (weighted) among the best N candidates
TG_RANK_POOL = 24       # Telegram: diversified top-N, then weighted by commission
MAX_PER_FEE_X = 2       # keep category variety inside the X shortlist
MAX_PER_FEE_TG = 3
MAX_LEN = 280
URL_WEIGHT = 23
def _env_dir(name, default):
    return os.path.abspath(os.environ.get(name, default))

AMAZON_STATE_DIR = _env_dir("AMAZON_STATE_DIR", os.path.dirname(os.path.abspath(__file__)))
TELEGRAM_STATE_DIR = _env_dir("TELEGRAM_STATE_DIR", "/workspace/telegram")
DEFAULT_STATE = os.path.join(AMAZON_STATE_DIR, "posted.json")
# Telegram-only posts use a separate state file so they do not burn the 7-day
# X cooldown. Telegram always honors X's 7-day marks. X skips a Telegram item
# for 24h, dropped only if the live pool would otherwise be empty.
TELEGRAM_STATE = os.path.join(TELEGRAM_STATE_DIR, "amazon_posted.json")
TELEGRAM_OWN_SKIP_HOURS = 24
TELEGRAM_HARD_SKIP_HOURS = 12
TELEGRAM_CROSS_SKIP_HOURS = 24

TG_CHANNEL_LINK = "https://t.me/+TM1JdLhG35kzN2Y8"  # named invite link "x-posts" (join-source tracking); same card as t.me/promoredotme
X_PROFILE_LINK = "https://x.com/ProMore_Me"
# Always appended to X posts, immediately before the Amazon product URL.
TG_CTA_VARIANTS = [
    "عروض أسرع وأكثر على قناتنا في تيليجرام 👇\n" + TG_CHANNEL_LINK,
    "عروض جديدة وتنوع أكبر على تيليجرام 👇\n" + TG_CHANNEL_LINK,
    "الخصومات تتجدد باستمرار على قناتنا في تيليجرام 👇\n" + TG_CHANNEL_LINK,
    "للمزيد من العروض وبشكل أسرع، تيليجرام 👇\n" + TG_CHANNEL_LINK,
    "تنبيه العروض أولًا بأول على تيليجرام 👇\n" + TG_CHANNEL_LINK,
    "عروض أمازون وكوبونات أكثر على تيليجرام 👇\n" + TG_CHANNEL_LINK,
]
# Occasional follow CTA on Telegram-only posts (no t.me link there).
X_FOLLOW_CTA_VARIANTS = [
    "وتابعونا على إكس للمزيد من العروض 👇\n" + X_PROFILE_LINK,
    "عروض وكوبونات جديدة أيضًا على إكس 👇\n" + X_PROFILE_LINK,
    "وللمزيد من العروض، حسابنا على إكس 👇\n" + X_PROFILE_LINK,
]

COUPON_PAGE_LINK = "https://www.promore.me/p/discount-codes.html"
# Prime Saudi browsing windows (Asia/Riyadh). 12–14 and 20–24.
PEAK_HOURS = frozenset({12, 13, 20, 21, 22, 23})
PEAK_MIN_DISCOUNT = 30

def html_escape(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

SAR_SIGN = "\u20C1"  # official Saudi Riyal symbol

def format_sar(amount):
    """Format a riyal amount with the official symbol, or None if invalid."""
    try:
        val = float(amount)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    if abs(val - round(val)) < 0.005:
        num = str(int(round(val)))
    else:
        num = f"{val:.2f}"
    # LTR-isolate so Telegram RTL captions keep the natural "432 ⃁" order.
    return f"\u2066{num} {SAR_SIGN}\u2069"

def telegram_price_html(price, was_price=None, compact=False):
    """HTML price lines for Telegram. Never invents a was-price."""
    current = format_sar(price)
    if not current:
        return ""
    was = format_sar(was_price)
    show_was = False
    if was:
        try:
            show_was = float(was_price) > float(price)
        except (TypeError, ValueError):
            show_was = False
    if show_was:
        if compact:
            return f"السعر قبل: <s>{was}</s> — بعد الخصم: <b>{current}</b>"
        return f"السعر قبل: <s>{was}</s>\nبعد الخصم: <b>{current}</b>"
    return f"السعر: <b>{current}</b>"

TG_BODY_TEMPLATES = [
    "🔥 <b>خصم {pct}%</b> على <b>{name}</b> من أمازون\nلفترة محدودة 👇",
    "🛒 عرض جديد: <b>{name}</b>\nخصم <b>{pct}%</b> لفترة محدودة على أمازون 👇",
    "💥 <b>{name}</b> بخصم <b>{pct}%</b> لدى أمازون\nالعرض لفترة محدودة فقط!",
    "عرض من أمازون: <b>{name}</b> بخصم <b>{pct}%</b> لفترة محدودة 👇",
    "خصم رائع <b>{pct}%</b> على <b>{name}</b> عبر أمازون\nلفترة محدودة 👇",
]

# product types / categories / title words that are excluded (X paid-partnership barred or risky)
BLOCK_TYPE_SUBSTR = [
    "SUPPLEMENT", "VITAMIN", "NUTRITION", "PROTEIN", "DIET", "WEIGHT_LOSS", "HERB", "CBD",
    "DRUG", "MEDIC", "PHARMA", "REMEDY", "PAIN_RELIEF", "THERMOMETER_MEDICAL",
    "ALCOHOL", "WINE", "BEER", "LIQUOR", "SPIRITS",
    "TOBACCO", "CIGAR", "VAPE", "VAPOR", "VAPORIZER", "E_CIGARETTE", "HOOKAH", "SHISHA",
    "WEAPON", "FIREARM", "GUN", "AMMUNITION", "AIRSOFT", "CROSSBOW", "TASER", "PEPPER_SPRAY",
    "SEXUAL", "ADULT", "CONDOM", "CONTRACEPT", "LUBRICANT", "PERSONAL_LUBRICANT",
    "GAMBL", "LOTTERY", "CASINO",
]
BLOCK_CATEGORIES = {"tobacco", "wine", "beer", "spirits", "adult", "pharmacy", "health_and_beauty_drugs"}
BLOCK_TITLE_WORDS = [
    "مكمل", "مكملات", "فيتامين", "فيتامينات", "بروتين", "كولاجين", "أوميغا", "اوميغا", "دواء", "أدوية",
    "علاج", "مسكن", "حبوب", "كبسولات", "أعشاب", "عشبي", "تخسيس", "كحول", "نبيذ", "بيرة", "سجائر", "سيجارة",
    "تبغ", "فيب", "شيشة", "معسل", "سلاح", "مسدس", "بندقية", "ذخيرة", "جنسي", "واقي ذكري", "مراهنة", "قمار",
    "supplement", "vitamin", "protein", "collagen", "capsule", "tablets", "vape", "tobacco", "cbd",
]

TYPE_AR = {
    "TELEVISION": "تلفزيون", "CELLULAR_PHONE": "جوال", "HEADPHONES": "سماعة", "MONITOR": "شاشة",
    "NOTEBOOK_COMPUTER": "لابتوب", "PERSONAL_COMPUTER": "كمبيوتر", "TABLET_COMPUTER": "تابلت",
    "VIDEO_GAME_CONSOLE": "جهاز ألعاب", "VIDEO_GAME": "لعبة فيديو", "VIDEO_GAME_CONTROLLER": "يد تحكم",
    "ROBOTIC_VACUUM_CLEANER": "مكنسة روبوت", "VACUUM_CLEANER": "مكنسة كهربائية", "HAIR_DRYER": "مجفف شعر",
    "ELECTRIC_SHAVER": "ماكينة حلاقة", "WATCH": "ساعة", "SMARTWATCH": "ساعة ذكية", "BIOMETRIC_MONITOR": "جهاز تتبع",
    "SPEAKERS": "سماعة", "CAMERA_DIGITAL": "كاميرا", "KEYBOARDS": "لوحة مفاتيح", "COMPUTER_INPUT_DEVICE": "ماوس",
    "FLASH_MEMORY": "ذاكرة تخزين", "SOLID_STATE_DRIVE": "قرص SSD", "PORTABLE_ELECTRONIC_DEVICE_STAND": "حامل",
    "POWER_BANK": "باور بانك", "CHARGING_ADAPTER": "شاحن", "ELECTRONIC_CABLE": "كيبل", "ROUTER": "راوتر",
    "COFFEE_MAKER": "ماكينة قهوة", "BLENDER": "خلاط", "AIR_FRYER": "قلاية هوائية", "MICROWAVE_OVEN": "مايكرويف",
    "REFRIGERATOR": "ثلاجة", "WASHER": "غسالة", "AIR_PURIFIER": "منقي هواء", "IRON": "مكواة",
    "AUTO_OIL": "زيت محرك", "LAUNDRY_DETERGENT": "منظف غسيل", "SKIN_MOISTURIZER": "مرطب",
    "SKIN_CLEANING_WIPE": "مناديل", "INCONTINENCE_PROTECTOR": "حفاضات", "PERFUME": "عطر", "SHOES": "حذاء",
    "BACKPACK": "حقيبة ظهر", "LUGGAGE": "حقيبة سفر", "TOY_FIGURE": "لعبة", "TOYS_AND_GAMES": "لعبة",
    "BOOK": "كتاب", "WATER": "مياه", "CEREAL": "",
}

DANGLING = {"من", "مع", "و", "في", "على", "عن", "ب", "بـ", "لـ", "الى", "إلى", "او", "أو", "-", "&", "with", "for", "and", "of"}

# {name} = product name, {pct} = discount. The affiliate URL is always appended last.
TEMPLATES = [
    "🔥 خصم جديد بنسبة {pct}% على {name} من #أمازون لفترة محدودة",
    "الآن وجدنا {name} بخصم رائع على #أمازون بنسبة {pct}% لفترة محدودة، وللتفاصيل شاهد الرابط 👇",
    "💢 {name} بخصم {pct}% لدى #أمازون\n⚠️ لفترة محدودة فقط!",
    "عرض جديد من #أمازون: {name} بخصم {pct}% لفترة محدودة 👇",
    "خصم رائع {pct}% على {name} عبر #أمازون\nالعرض لفترة محدودة 👇",
    "للتذكير.. خصم {pct}% على {name} من #أمازون لفترة محدودة جدا",
    "🔥 {name} الآن بخصم {pct}% من #أمازون\nلفترة محدودة، التفاصيل بالرابط 👇",
]

# ---------------- helpers ----------------
def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)

def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        s = {}
    s.setdefault("posted", [])
    return s

def save_state(path, s):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

def x_len(text):
    """Approximate X weighted length: URLs = 23, BMP chars < U+1100 (incl. Arabic) = 1, others (emoji etc.) = 2."""
    urls = re.findall(r"https?://\S+", text)
    rest = re.sub(r"https?://\S+", "", text)
    n = URL_WEIGHT * len(urls)
    for ch in rest:
        cp = ord(ch)
        if cp <= 0x10FF or 0x2000 <= cp <= 0x200D or 0x2010 <= cp <= 0x201F or 0x2032 <= cp <= 0x2037:
            n += 1
        elif cp == 0xFE0F:  # emoji variation selector: count with its base
            continue
        else:
            n += 2
    return n

def clean_name(title, ptype):
    t = unicodedata.normalize("NFC", title or "").strip()
    t = re.split(r"[،,|(\[:؛;]|\.\s|\s[-–—]\s|\s[-–—]$", t, maxsplit=1)[0].strip()
    words = t.split()
    words = words[:MAX_NAME_WORDS]
    while words and words[-1] in DANGLING:
        words.pop()
    name = " ".join(words).strip(" .")
    tw = TYPE_AR.get(ptype or "", "")
    if tw:
        first = tw.split()[0]
        if first not in name:
            name = f"{tw} {name}"
    return name

def blocked(d):
    pt = (d.get("product_type") or "").upper()
    if any(b in pt for b in BLOCK_TYPE_SUBSTR):
        return True
    if (d.get("category") or "").lower() in BLOCK_CATEGORIES:
        return True
    title = (d.get("title") or "").lower()
    return any(w.lower() in title for w in BLOCK_TITLE_WORDS)

def recent_asins(state, *, days=None, hours=None):
    if hours is not None:
        cutoff = now_utc() - datetime.timedelta(hours=hours)
    else:
        cutoff = now_utc() - datetime.timedelta(days=REPOST_DAYS if days is None else days)
    out = set()
    for p in state.get("posted") or []:
        try:
            if datetime.datetime.fromisoformat(p["ts"]) >= cutoff:
                out.add(p["asin"])
        except Exception:
            pass
    return out

def asins_from_state_file(path, *, days=None, hours=None):
    if not path or not os.path.isfile(path):
        return set()
    return recent_asins(load_state(path), days=days, hours=hours)

def build_text(tpl, name, pct, url, extra_lines=None):
    """Shorten the product name until body + optional extras + URL fit in 280."""
    extras = [line for line in (extra_lines or []) if line]
    words = name.split()
    while True:
        parts = [tpl.format(name=" ".join(words), pct=pct), url]
        if extras:
            parts.append("")
            parts.extend(extras)
        text = "\n".join(parts)
        if x_len(text) <= MAX_LEN or len(words) <= 1:
            return text
        words = words[:-1]
        while len(words) > 1 and words[-1] in DANGLING:
            words = words[:-1]

# ---------------- main ----------------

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

def mark(state_path, asin):
    s = load_state(state_path)
    d = s.get("last_draft") or {}
    entry = {"asin": asin, "ts": now_utc().isoformat(timespec="seconds")}
    if d.get("asin") == asin:
        s["last_template"] = d.get("template")
        s["last_type"] = d.get("product_type")
        if d.get("fee_bucket"):
            s["last_fee_bucket"] = d.get("fee_bucket")
        if d.get("cta") is not None:
            s["last_cta"] = d.get("cta")
        if d.get("discount_percent") is not None:
            entry["discount_percent"] = d.get("discount_percent")
        if d.get("name"):
            entry["name"] = d.get("name")
        if d.get("url"):
            entry["url"] = d.get("url")
        if d.get("price") is not None:
            entry["price"] = d.get("price")
        if d.get("was_price") is not None:
            entry["was_price"] = d.get("was_price")
    s["posted"].append(entry)
    cutoff = now_utc() - datetime.timedelta(days=30)
    s["posted"] = [p for p in s["posted"] if datetime.datetime.fromisoformat(p["ts"]) >= cutoff]
    save_state(state_path, s)
    if os.path.abspath(state_path) == os.path.abspath(DEFAULT_STATE):
        _sync_github_best_effort()
    print(json.dumps({"marked": asin, "posted_count": len(s["posted"])}, ensure_ascii=False))


def build_telegram_text(name, pct, url, follow=False, price=None, was_price=None):
    """HTML body for Telegram: offer, before/after prices, product link, then coupon-page CTA."""
    safe = html_escape(name)
    body = random.choice(TG_BODY_TEMPLATES).format(name=safe, pct=int(pct))
    parts = [body]
    prices = telegram_price_html(price, was_price)
    if prices:
        parts.append(prices)
    parts.extend([url, "", "كوبونات خصم للمزيد من المتاجر 👇", COUPON_PAGE_LINK])
    if follow:
        parts.extend(["", random.choice(X_FOLLOW_CTA_VARIANTS)])
    parts.extend(["", "#أمازون #عروض_السعودية"])
    return "\n".join(parts)

def riyadh_hour():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).hour

def _qualifying(deals, banned):

    out = []
    for d in deals:
        if d.get("deal_state") not in (None, "AVAILABLE"):
            continue
        if d.get("discount_source") != "amazon_badge":
            continue
        if not (MIN_DISCOUNT <= (d.get("discount_percent") or 0) <= MAX_DISCOUNT):
            continue
        # Carousel cards have no review count; keep the review floor only when known.
        if d.get("reviews") is not None and (d.get("reviews") or 0) < MIN_REVIEWS:
            continue
        if d["asin"] in banned:
            continue
        if blocked(d):
            continue
        # Official Table 1: Coach Products earn 0% and are never worth a slot.
        if commission.fee_bucket_for(d)[0] == "coach":
            continue
        out.append(d)
    return out

def draft(state_path):
    s = load_state(state_path)
    try:
        cache = fetch_deals.load_pool(tag=TAG)
        deals = cache.get("deals") or []
    except Exception as e:
        return {"error": f"fetch failed: {e}"}
    state_abs = os.path.abspath(state_path)
    using_telegram = state_abs == os.path.abspath(TELEGRAM_STATE)
    x_marks = asins_from_state_file(DEFAULT_STATE, days=REPOST_DAYS)
    if using_telegram:
        soft = recent_asins(s, hours=TELEGRAM_OWN_SKIP_HOURS)
        hard = recent_asins(s, hours=TELEGRAM_HARD_SKIP_HOURS) | x_marks
        cands = _qualifying(deals, soft | hard)
        if not cands:
            # Allow a 12–24h repeat rather than go silent, but never within 12h
            # and never an ASIN X still has in its 7-day window.
            cands = _qualifying(deals, hard)
    else:
        skip = recent_asins(s, days=REPOST_DAYS)
        extra = asins_from_state_file(TELEGRAM_STATE, hours=TELEGRAM_CROSS_SKIP_HOURS)
        cands = _qualifying(deals, skip | extra)
        if not cands and extra:
            cands = _qualifying(deals, skip)
    if not cands:
        return {"error": f"no qualifying deal ({len(deals)} fetched)"}

    if using_telegram:
        hour = riyadh_hour()
        if hour in PEAK_HOURS:
            high = [d for d in cands if (d.get("discount_percent") or 0) >= PEAK_MIN_DISCOUNT]
            if len(high) >= 5:
                cands = high
        else:
            # Hold the steepest discounts for peak hours when the off-peak pool is still healthy.
            rest = [d for d in cands if (d.get("discount_percent") or 0) < 50]
            if len(rest) >= 8:
                cands = rest
        if not cands:
            return {"error": f"no qualifying deal ({len(deals)} fetched)"}

    last_type = s.get("last_type")
    last_fee = s.get("last_fee_bucket")

    def score(d):
        # Primary score = estimated commission (sale price × official category rate).
        # Discount floors (MIN_DISCOUNT / peak) already filtered the pool.
        info = commission.estimated_commission(d)
        sc = info["estimated_commission"]
        if last_type and d.get("product_type") and d.get("product_type") == last_type:
            sc *= 0.4
        if last_fee and info["fee_bucket"] == last_fee:
            sc *= 0.4
        # Tiny deterministic tie-break: prefer the steeper official badge if
        # two estimates are equal, without overshadowing commission.
        sc += (d.get("discount_percent") or 0) / 1e6
        return sc

    cands.sort(key=score, reverse=True)
    def _bucket(d):
        return commission.fee_bucket_for(d)[0]
    # Telegram needs many unique items per day; X stays picky (top N).
    # Both lists are diversified so one fee category cannot fill the pool.
    if using_telegram:
        pool = commission.diversify(
            cands, key=_bucket, limit=TG_RANK_POOL, max_per_bucket=MAX_PER_FEE_TG,
        )
    else:
        pool = commission.diversify(
            cands, key=_bucket, limit=TOP_POOL, max_per_bucket=MAX_PER_FEE_X,
        )
    if not pool:
        return {"error": f"no qualifying deal ({len(deals)} fetched)"}
    pick = random.choices(pool, weights=[max(score(d), 0.01) for d in pool], k=1)[0]
    fee_info = commission.estimated_commission(pick)

    avoid = {s.get("last_template"), (s.get("last_draft") or {}).get("template")}
    choices = [i for i in range(len(TEMPLATES)) if i not in avoid] or list(range(len(TEMPLATES)))
    ti = random.choice(choices)
    url = f"https://www.amazon.sa/dp/{pick['asin']}?tag={TAG}"
    name = clean_name(pick["title"], pick.get("product_type"))

    extra = []
    cta_i = None
    if using_telegram:
        follow = random.random() < 0.3
        text = build_telegram_text(
            name, pick["discount_percent"], url, follow=follow,
            price=pick.get("price"), was_price=pick.get("was_price"),
        )
    else:
        avoid_cta = {s.get("last_cta"), (s.get("last_draft") or {}).get("cta")}
        cta_choices = [i for i in range(len(TG_CTA_VARIANTS)) if i not in avoid_cta] or list(range(len(TG_CTA_VARIANTS)))
        cta_i = random.choice(cta_choices)
        extra = [TG_CTA_VARIANTS[cta_i]]
        text = build_text(TEMPLATES[ti], name, pick["discount_percent"], url, extra_lines=extra)

    s["last_draft"] = {
        "asin": pick["asin"], "template": ti, "cta": cta_i,
        "product_type": pick.get("product_type"),
        "discount_percent": pick["discount_percent"],
        "name": name,
        "url": url,
        "fee_bucket": fee_info["fee_bucket"],
        "fee_rate": fee_info["fee_rate"],
        "estimated_commission": fee_info["estimated_commission"],
        "ts": now_utc().isoformat(timespec="seconds"),
    }
    if using_telegram:
        if pick.get("price") is not None:
            s["last_draft"]["price"] = pick.get("price")
        if pick.get("was_price") is not None:
            s["last_draft"]["was_price"] = pick.get("was_price")
    save_state(state_path, s)
    return {
        "asin": pick["asin"],
        "text": text,
        "discount_percent": pick["discount_percent"],
        "image_url": pick.get("image"),
        "x_len": x_len(text),
    }

def rank_candidates(state_path, limit=12, telegram=False):
    """Return a ranked shortlist. Does not write state or last_draft."""
    s = load_state(state_path)
    cache = fetch_deals.load_pool(tag=TAG)
    deals = cache.get("deals") or []
    if telegram:
        skip = recent_asins(s, hours=TELEGRAM_OWN_SKIP_HOURS)
        skip |= recent_asins(s, hours=TELEGRAM_HARD_SKIP_HOURS)
        skip |= asins_from_state_file(DEFAULT_STATE, days=REPOST_DAYS)
    else:
        skip = recent_asins(s, days=REPOST_DAYS)
        skip |= asins_from_state_file(TELEGRAM_STATE, hours=TELEGRAM_CROSS_SKIP_HOURS)
    cands = _qualifying(deals, skip)
    last_type = s.get("last_type")
    last_fee = s.get("last_fee_bucket")

    def score(d):
        info = commission.estimated_commission(d)
        sc = info["estimated_commission"]
        if last_type and d.get("product_type") and d.get("product_type") == last_type:
            sc *= 0.4
        if last_fee and info["fee_bucket"] == last_fee:
            sc *= 0.4
        sc += (d.get("discount_percent") or 0) / 1e6
        return sc

    cands.sort(key=score, reverse=True)
    cap = TG_RANK_POOL if telegram else TOP_POOL
    per = MAX_PER_FEE_TG if telegram else MAX_PER_FEE_X
    pool = commission.diversify(
        cands, key=lambda d: commission.fee_bucket_for(d)[0],
        limit=cap, max_per_bucket=per,
    )
    rows = []
    for d in pool[:limit]:
        info = commission.estimated_commission(d)
        rows.append({
            "asin": d.get("asin"),
            "title": (d.get("title") or "")[:80],
            "product_type": d.get("product_type"),
            "category": d.get("category"),
            "price": d.get("price"),
            "was_price": d.get("was_price"),
            "discount_percent": d.get("discount_percent"),
            "score": round(score(d), 4),
            **info,
        })
    return {
        "source": commission.FEE_SCHEDULE_URL,
        "telegram": telegram,
        "qualifying": len(cands),
        "items": rows,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mark", metavar="ASIN", help="record ASIN as posted (run after posting)")
    ap.add_argument("--state", default=DEFAULT_STATE)
    ap.add_argument("--rank", action="store_true",
                    help="print a commission-ranked shortlist; do not write state")
    ap.add_argument("--limit", type=int, default=12)
    ap.add_argument("--telegram", action="store_true",
                    help="with --rank, use Telegram skip windows and pool size")
    a = ap.parse_args()
    if a.mark:
        if not re.fullmatch(r"[A-Z0-9]{10}", a.mark):
            print(json.dumps({"error": "invalid ASIN"})); sys.exit(1)
        mark(a.state, a.mark)
        return
    if a.rank:
        print(json.dumps(rank_candidates(a.state, limit=a.limit, telegram=a.telegram),
                         ensure_ascii=False, indent=2))
        return
    print(json.dumps(draft(a.state), ensure_ascii=False))

if __name__ == "__main__":
    main()
