#!/usr/bin/env python3
"""Build one ready-to-post deal text from the cached amazon.sa deals pool.

Draft:   python3 /workspace/amazon-deals/make_post.py
Mark:    python3 /workspace/amazon-deals/make_post.py --mark <ASIN>   (run only AFTER the post is live)
Options: --state <file> (default posted.json next to this script)
Output:  JSON {"asin","text","discount_percent","image_url"} or {"error": "..."}

X and Threads product posts (default state) use one Amazon link, a before/after
price with ⃁, and a Telegram-in-bio line with no t.me URL. Telegram-only posts
(--state /workspace/telegram/amazon_posted.json) keep the HTML layout and never
get that bio line.
"""
import argparse, datetime, itertools, json, os, random, re, sys, unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
import amazon_links
import promo_ar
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
# Telegram itself never reposts an ASIN inside 72h, unless the live price has
# dropped by at least TELEGRAM_PRICE_DROP_RATIO versus the last Telegram post.
TELEGRAM_STATE = os.path.join(TELEGRAM_STATE_DIR, "amazon_posted.json")
TELEGRAM_OWN_SKIP_HOURS = 72
TELEGRAM_HARD_SKIP_HOURS = 72
TELEGRAM_CROSS_SKIP_HOURS = 24
TELEGRAM_PRICE_DROP_RATIO = 0.10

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
# Telegram-only (HTML): one bold linked X follow line.
X_FOLLOW_CTA_VARIANTS = [
    f'<b><a href="{X_PROFILE_LINK}">🐦 تابعنا على إكس لعروض أكثر</a></b>',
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

def telegram_price_html(price, was_price=None, compact=False, note=True):
    """HTML price lines for Telegram. Never invents a was-price."""
    # Guard: a thousands-separator parse bug once turned 4,199 into 4. Prices
    # under 10 SAR are almost surely broken data; show no price rather than a wrong one.
    try:
        if float(price) < 10 or (was_price is not None and float(was_price) < 10):
            return ""
    except (TypeError, ValueError):
        return ""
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
    note = "<i>السعر وقت النشر وقد يتغير</i>" if note else ""
    if show_was:
        if compact:
            out = f"السعر قبل: <s>{was}</s> — بعد الخصم: <b>{current}</b>"
            return f"{out} ({note})" if note else out
        out = f"السعر قبل: <s>{was}</s>\nبعد الخصم: <b>{current}</b>"
        return f"{out}\n{note}" if note else out
    if compact:
        out = f"السعر: <b>{current}</b>"
        return f"{out} ({note})" if note else out
    out = f"السعر: <b>{current}</b>"
    return f"{out}\n{note}" if note else out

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

def _recover_json_objects(raw):
    found = []
    try:
        found.append(json.loads(raw))
        return found
    except json.JSONDecodeError:
        pass
    chunks = raw.replace("<<<<<<<", "\n---\n").replace("=======", "\n---\n").replace(">>>>>>>", "\n---\n")
    # Split conflict sides and also try the full text with markers stripped.
    for part in chunks.split("\n---\n"):
        part = "\n".join(line for line in part.splitlines() if not line.startswith(">>>>>>>") and not line.startswith("<<<<<<<"))
        part = part.strip()
        if not part:
            continue
        try:
            found.append(json.loads(part))
        except json.JSONDecodeError:
            continue
    return found


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read()
    except FileNotFoundError:
        return {"posted": []}
    if not raw.strip():
        return {"posted": []}
    found = _recover_json_objects(raw)
    s = {}
    posts = []
    seen = set()
    for obj in found:
        if not isinstance(obj, dict):
            continue
        s = {**s, **obj}
        for row in obj.get("posted") or []:
            if not isinstance(row, dict):
                continue
            key = (row.get("asin"), row.get("ts"))
            if key in seen:
                continue
            seen.add(key)
            posts.append(row)
    s["posted"] = posts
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

# ---------------- product naming (owner rule 2026-12-01) ----------------
# A posted name must say clearly what the product is: product type + brand/model,
# taken from the Arabic amazon.sa title. Never lead with a colour/size/variant
# fragment (e.g. "التخفي - المقاس 12 - حدد مقاسك" on Oura Ring 5). If no clean,
# confident name can be built, product_name() returns None and the deal is skipped.
_BIDI_CTRL = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff\u00ad"), None)
_AR = re.compile(r"[\u0600-\u06FF]")
COLOR_WORDS = {
    "أسود", "اسود", "أبيض", "ابيض", "فضي", "ذهبي", "رمادي", "أزرق", "ازرق", "أحمر", "احمر", "أخضر", "اخضر",
    "وردي", "بني", "بيج", "كحلي", "جرافيت", "بنفسجي", "برتقالي", "أصفر", "اصفر", "عاجي", "نحاسي", "برونزي",
    "شفاف", "التخفي", "تخفي", "منتصف", "الليل", "ضوء", "النجوم", "داكن", "فاتح", "غامق", "لامع", "مطفي",
    "black", "white", "silver", "gold", "grey", "gray", "blue", "red", "green", "pink", "graphite", "midnight",
    "starlight", "stealth", "invisibility", "rose", "titanium", "brushed", "matte",
}
_VARIANT_KW = re.compile(r"(?:^|\s)(?:ال|ب|و)?(?:مقاس|مقاسك|مقاسات|قياس|لون|اللون|ألوان|حدد|اختر)(?:\s|$)|\b(?:size|colou?r|select|choose)\b", re.I)
_UNIT = r"(?:ملم|ملليمتر|مليمتر|جيجا(?:بايت)?|تيرا(?:بايت)?|ميجا(?:بايت)?|gb|tb|mb|مل|لتر|ل|كجم|كغ|جم|غرام|جرام|انش|إنش|بوصة|سم|مم|م|واط|w|mah|مللي\s*أمبير|قطعة|حبة|عبوة|كيس)"
_SIZE_ONLY = re.compile(rf"^[\d.,×xX*/\s-]+\s*{_UNIT}?$", re.I)
# Words that begin a spec/feature tail; the name is cut before them (once >=2 words are kept).
STOP_WORDS = {
    "مقاس", "بمقاس", "المقاس", "سعة", "بسعة", "حجم", "بحجم", "بسرعة", "بقوة", "بدون", "مع", "لجميع",
    "متوافق", "متوافقة", "ضمان", "طراز", "موديل", "اصدار", "إصدار", "عبوة", "بعبوة", "يدعم", "تدعم",
    "مناسب", "مناسبة", "مثالي", "مثالية", "حدد", "اللون", "بلون", "لون", "قطعة", "عدد",
    "حزمة", "بحزمة", "وزن", "بوزن", "عدد", "بعدد",
    "with", "for", "compatible", "warranty", "size", "color", "colour",
}
# Latin-only names (e.g. "Oura Ring 5") get an Arabic product word so readers know what it is.
LATIN_TYPE_HINTS = [
    (r"\bring\b", "خاتم ذكي"), (r"\b(?:watch|band)\b", "ساعة ذكية"),
    (r"\b(?:airpods|earbuds|buds|headphones?|headset|earphones?)\b", "سماعات"),
    (r"\bmonitor\b", "شاشة"), (r"\b(?:laptop|notebook|macbook)\b", "لابتوب"),
    (r"\b(?:ipad|tablet|galaxy tab)\b", "تابلت"), (r"\b(?:iphone|galaxy [sazm]\d*|pixel)\b", "جوال"),
    (r"\bssd\b", "قرص"), (r"\b(?:tv|oled tv|qled)\b", "تلفزيون"), (r"\bmouse\b", "ماوس"),
    (r"\bkeyboard\b", "لوحة مفاتيح"), (r"\b(?:speaker|soundbar)\b", "سماعة"), (r"\bcamera\b", "كاميرا"),
    (r"\b(?:playstation|ps5|xbox|nintendo switch)\b", "جهاز ألعاب"), (r"\brouter\b", "راوتر"),
    (r"\bpower ?bank\b", "باور بانك"), (r"\bcharger\b", "شاحن"),
    (r"\becho\b", "سماعة ذكية"), (r"\bkindle\b", "قارئ كتب إلكترونية"),
]
MAX_NAME_CHARS = 70
# words that cannot end a name (they need a complement): "... 27 انش الجيل", "... الفولاذ المقاوم"
TRAIL_INCOMPLETE = {"الجيل", "جيل", "شبكة", "نظام", "بنظام", "تقنية", "بتقنية", "طراز", "إصدار", "الإصدار",
                    "المقاوم", "مقاوم", "قابل", "قابلة", "حتى", "يصل", "تصل", "بدرجة", "درجة", "الغاء", "إلغاء",
                    "سلسلة", "للمنصات", "متعددة"}
# Qualifiers that must stay with the following number + unit ("بقدرة 10 واط"),
# or be dropped as a whole — never left dangling before "من <brand>".
_MEASURE_HEADS = {
    "بقدرة", "بقوة", "بسعة", "بوزن", "بحجم", "بمقاس", "بسرعة", "بعدد",
    "بطول", "بعرض", "بارتفاع", "بقطر", "بسمك", "بعمق", "بدرجة", "بستطاعة",
    "بتيار", "بجهد", "بدقة", "بتردد", "بذاكرة", "بكثافة", "بتدفق", "بضغط",
    "بسماكة", "بمساحة", "بقياس",
}


def _is_unit(tok):
    return bool(re.fullmatch(rf"{_UNIT}", tok, re.I))


def _group_spans(words):
    """Spans that must stay together: [measure head] + number + optional unit."""
    spans, i, n = [], 0, len(words)
    while i < n:
        if words[i] in _MEASURE_HEADS and i + 1 < n and _numeric(words[i + 1]):
            j = i + 2
            if j < n and _is_unit(words[j]):
                j += 1
            spans.append((i, j))
            i = j
            continue
        if _numeric(words[i]) and i + 1 < n and _is_unit(words[i + 1]):
            spans.append((i, i + 2))
            i += 2
            continue
        i += 1
    return spans


def _snap_cut(words, limit):
    """Cut on a word limit without splitting a number+unit (may keep up to 2 extra)."""
    words = list(words)
    if len(words) <= limit:
        return words
    cut = limit
    for a, b in _group_spans(words):
        if a < limit < b:
            cut = b if b <= limit + 2 else a
            break
    return words[:cut]


def _norm_title(title):
    t = unicodedata.normalize("NFC", title or "").translate(_BIDI_CTRL)
    return re.sub(r"\s+", " ", t).strip()


def _is_variant_segment(seg):
    w = seg.split()
    if not w:
        return True
    if all(x.strip(".-").lower() in COLOR_WORDS for x in w):
        return True
    if _SIZE_ONLY.match(seg):
        return True
    if _VARIANT_KW.search(seg) and len(w) <= 5:
        return True
    # a lone Arabic word with no brand/model (colour or style label like "التخفي")
    if len(w) == 1 and _AR.search(seg) and not re.search(r"[A-Za-z0-9]", seg):
        return True
    return False


def _has_ar(s):
    return bool(_AR.search(s or ""))


def _numeric(tok):
    return bool(re.fullmatch(r"[\d.,/×xX+-]+", tok)) and any(c.isdigit() for c in tok)


def _trim_tail(words):
    changed = True
    while words and changed:
        changed = False
        last = words[-1]
        if last in {"x", "×", "*", "+", "/"}:
            words.pop(); changed = True
            if len(words) >= 3 and _numeric(words[-1]):
                words.pop()                      # "... 80 ×" -> "..."
        elif last in DANGLING or last.lower() in STOP_WORDS or last in TRAIL_INCOMPLETE or last in _MEASURE_HEADS:
            words.pop(); changed = True
        elif len(words) >= 3 and _numeric(last) and words[-2] in ("من", "x", "×"):
            words.pop(); words.pop(); changed = True  # "مناديل وجه من 50" -> "مناديل وجه"
        elif len(words) >= 3 and _numeric(last) and _numeric(words[-2]):
            words.pop(); changed = True          # "سلسلة 7000 13" -> "سلسلة 7000"
        elif _is_unit(last) and len(words) >= 3 and _numeric(words[-2]):
            # Keep "بقدرة 10 واط"; only drop a trailing pack size like "13.6 لتر".
            if len(words) >= 4 and words[-3] in _MEASURE_HEADS:
                break
            words.pop(); words.pop(); changed = True
    return words


_KEEP_B_WORDS = {"بلوتوث", "برو", "بلس", "باور", "بيبي", "بيور", "بيسيكس", "بانك", "بوك", "بودز", "براون", "بوز", "بيرين"}


def _trim_cut_tail(words):
    """After a word-limit cut: drop a half-finished feature phrase at the end
    ("... بحركة", "... وشاشة 14.2", "... بتفريغ ذاتي وغسيل")."""
    while len(words) > 2:
        last = words[-1]
        prev = words[-2]
        if _is_unit(last) and _numeric(prev):
            # Keep a complete "بقدرة 10 واط"; drop a bare trailing "... 45 ملم".
            if len(words) >= 3 and words[-3] in _MEASURE_HEADS:
                break
            words.pop(); words.pop(); continue
        if last in {"x", "×", "*", "+", "/"}:
            words.pop()
            if len(words) > 2 and _numeric(words[-1]):
                words.pop()
            continue
        if last in _MEASURE_HEADS:
            words.pop(); continue
        if _numeric(last) and (_numeric(prev) or (_has_ar(prev) and prev[0] in "وب" and prev not in _KEEP_B_WORDS and prev not in _MEASURE_HEADS)):
            words.pop(); continue                    # "... وشاشة 14.2"; keep model numbers like "إيبيل 9"
        if (_has_ar(last) and len(last) > 3 and last[0] in "وب" and last not in _KEEP_B_WORDS and last not in _MEASURE_HEADS) \
                or last in TRAIL_INCOMPLETE or last in DANGLING:
            words.pop(); continue
        break
    return _trim_tail(words)


def _brand_tail(seg):
    """'... من فيفيان ويستوود' at the end of a segment -> ['من','فيفيان','ويستوود']."""
    m = re.search(r"(?:^|\s)من\s+((?:\S+\s?){1,3})$", seg)
    if not m:
        return []
    tail = m.group(1).split()
    if any(re.search(r"\d", x) or x.lower() in STOP_WORDS or x in DANGLING for x in tail):
        return []
    return ["من"] + tail


def clean_name(title, ptype):
    """Best-effort short Arabic product name ('' if nothing usable). Use product_name() to post."""
    t = _norm_title(title)
    if not t:
        return ""
    segs = [x.strip(" -–—.") for x in re.split(r"[،,|(\[\]):؛;]|\.\s|\s[-–—]\s|\s[-–—]$|^[-–—]\s", t)]
    segs = [x for x in segs if x]
    good = [x for x in segs if len(x.split()) >= 2 and not _is_variant_segment(x)]
    if not good:
        good = [x for x in segs if not _is_variant_segment(x) and re.search(r"[A-Za-z]", x)]
    if not good:
        return ""
    seg = good[0]
    # "المكتبي/بدون شاشة" -> cut at an Arabic slash-joined feature
    seg = re.split(r"(?<=[\u0600-\u06FF])/(?=[\u0600-\u06FF])", seg)[0].strip()
    words = seg.split()
    # cut before the first spec/feature word (keep at least 2 words)
    cut = len(words)
    for i, w in enumerate(words):
        if i >= 2 and w.lower() in STOP_WORDS:
            cut = i
            break
    limit_cut = cut > MAX_NAME_WORDS or (cut == len(words) and len(words) > MAX_NAME_WORDS)
    truncated = cut < len(words) or len(words) > MAX_NAME_WORDS
    words = _snap_cut(words, min(cut, MAX_NAME_WORDS))
    words = _trim_cut_tail(words) if limit_cut else _trim_tail(words)
    # keep the brand when truncation dropped a trailing "من <brand>"
    if truncated and "من" not in words:
        bt = _brand_tail(seg)
        if bt and any(x in words for x in bt[1:]):
            bt = []                              # brand already in the name
        if bt:
            keep = max(2, MAX_NAME_WORDS - len(bt))
            words = _trim_cut_tail(words[:keep]) + bt
    while words and (words[0] in DANGLING or words[0].lower() in STOP_WORDS):
        words = words[1:]
    name = " ".join(words).strip(" .-–—")
    # Arabic product word: only when the name has no Arabic at all (avoids "سماعة سماعات ...")
    if name and not _has_ar(name):
        tw = TYPE_AR.get(ptype or "", "")
        if not tw:
            low = name.lower()
            tw = next((ar for rx, ar in LATIN_TYPE_HINTS if re.search(rx, low)), "")
        if tw:
            name = f"{tw} {name}"
    return name


def name_problems(name):
    """Why a name is not safe to post (empty list = OK)."""
    probs = []
    n = (name or "").strip()
    w = n.split()
    if len(w) < 2:
        probs.append("fewer than 2 words")
    if len(w) > MAX_NAME_WORDS + 2 or len(n) > MAX_NAME_CHARS:
        probs.append("too long")
    if not _has_ar(n):
        probs.append("no Arabic product word")
    lipstick = len(w) >= 2 and w[0] in ("أحمر", "احمر") and w[1].startswith("شفا")
    if w and ((w[0].lower() in COLOR_WORDS and not lipstick) or _numeric(w[0]) or w[0] in DANGLING):
        probs.append("starts with colour/size/number")
    if _VARIANT_KW.search(n):
        probs.append("contains size/colour wording")
    if w and (w[-1] in DANGLING or w[-1].lower() in STOP_WORDS or w[-1] in TRAIL_INCOMPLETE or w[-1] in _MEASURE_HEADS):
        probs.append("dangling last word")
    if re.search(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", n):
        probs.append("bidi control chars")
    if n.count("(") != n.count(")") or n.count("[") != n.count("]") or re.search(r"[|:؛;،,]$", n):
        probs.append("broken punctuation")
    bigrams = list(zip(w, w[1:]))
    if len(set(bigrams)) < len(bigrams) - 1:
        probs.append("repeated words")
    type_firsts = {v.split()[0] for v in TYPE_AR.values() if v}
    if len(w) >= 2 and len(w[0]) >= 4 and w[0] in type_firsts and w[1].startswith(w[0][:-1]):
        probs.append("duplicated type word")
    return probs


# ---------------- brand (owner rule 2026-12-01, t150: brand is the most important part) ----------------
# Known brands as they appear in amazon.sa Arabic/English titles. Matching is whole-word.
KNOWN_BRANDS = """
آبل|ابل|أبل|Apple|سامسونج|Samsung|هواوي|Huawei|شاومي|Xiaomi|هونر|HONOR|Honor|بوكو|POCO|اوبو|OPPO|ريلمي|realme|
نوكيا|Nokia|جوجل|Google|فيت بيت|Fitbit|جارمين|Garmin|ووب|WHOOP|Oura|اورا|سوني|Sony|ال جي|LG|اسوس|ASUS|Asus|
ام اس اي|MSI|لينوفو|Lenovo|ديل|Dell|اتش بي|HP|ايسر|Acer|مايكروسوفت|Microsoft|انتل|Intel|إيه إم دي|AMD|
جيجابايت|GIGABYTE|سانديسك|SanDisk|توشيبا|Toshiba|سيجيت|Seagate|كينجستون|Kingston|كورسير|Corsair|لوجيتك|Logitech|
ريزر|Razer|هايبر اكس|HyperX|انكور|Anker|بيلكين|Belkin|تي بي-لينك|TP-Link|نيتجير|Netgear|DJI|اوسمو|كانون|Canon|
نيكون|Nikon|جو برو|GoPro|بوز|Bose|جيه بي ال|JBL|سونوس|Sonos|شوكز|Shokz|بيتس|Beats|هايسنس|هايسينس|Hisense|
تي سي ال|TCL|ماجيستي|كيه تي سي|KTC|اوريجيماجيك|انفني ارك|انفينيارك|كرياليتي|Creality|اورزن|ايزفيز|EZVIZ|
أمازون|امازون|Amazon|كيندل|Kindle|ايكو|Echo|بلاي ستيشن|PlayStation|نينتندو|Nintendo|اكس بوكس|Xbox|
فيليبس|Philips|براون|Braun|دايسون|Dyson|ديلونجي|دي لونجي|De'Longhi|DeLonghi|نيسبريسو|نسبريسو|Nespresso|
سايج|سيج|Sage|بريفيل|Breville|كويزنارت|Cuisinart|نينجا|Ninja|تيفال|Tefal|مولينكس|Moulinex|كينوود|Kenwood|
بوش|Bosch|سميغ|Smeg|بلاك اند ديكر|بلاك + ديكر|Black+Decker|كوركماز|Korkmaz|دبليو ام اف|WMF|ترامونتينا|Tramontina|
روبوروك|Roborock|ايكوفاكس|Ecovacs|دريمي|Dreame|شارك|Shark|بيسيل|Bissell|ليفويت|Levoit|دريو|Dreo|موين|Moen|
هانسجروهي|Hansgrohe|ريمنجتون|Remington|بابليس|BaByliss|جي اتش دي|ghd|ويفي توك|روينتا|Rowenta|نوتري بوليت|نيوتري|
التيس|ستانلي|Stanley|اوالا|Owala|هيدرو فلاسك|ثيرابودي|Therabody|TheraFace|ايرجوميكر|ايفوماو|ستايلش هوم|مردود|
ليغو|LEGO|Lego|ماتيل|Mattel|هاسبرو|Hasbro|نايك|Nike|اديداس|Adidas|بوما|Puma|اون|On|اسكس|ASICS|اندر ارمور|
كولومبيا|Columbia|جيس|GUESS|Guess|كالفن كلاين|Calvin Klein|تومي هيلفيغر|تومي|كوتش|Coach|جيه دبليو باي|JW PEI|
فيفيان ويستوود|Vivienne Westwood|سيكو|Seiko|كاسيو|Casio|فوسيل|Fossil|بوس|BOSS|لوريال|L'Oreal|L'Oréal|
لوريال باريس|لوريال بروفيشنال|كيراتاز|Kerastase|ويلا|Wella|غارنييه|Garnier|ميبيلين|Maybelline|نيفيا|Nivea|
دوف|Dove|لاروش بوزيه|لاروش|La Roche-Posay|فيشي|Vichy|سيرافي|CeraVe|سيتافيل|Cetaphil|يوسيرن|Eucerin|
نيوتروجينا|نيوتريجينا|نيتروجينا|Neutrogena|بيوديرما|Bioderma|فيلورجا|Filorga|أولابلكس|اولابلكس|Olaplex|
لوكسيتان|L'Occitane|شيا|انستيتيت|ذا اورديناري|The Ordinary|فيتو|Phyto|كوزموبلاست|بيبانثين|Bepanthen|
جونسون اند جونسون|جونسون|Johnson's|بيبي جوي|Baby Joy|هجيز|Huggies|بامبرز|Pampers|سانيتا|Sanita|ووتر وايبس|
واتروايبس|WaterWipes|فاين|Fine|كلينكس|Kleenex|هلا|فيري|Fairy|اريال|Ariel|برسيل|Persil|اومو|OMO|ديتول|Dettol|
كلوركس|Clorox|هاربيك|Harpic|فينيش|Finish|كومفورت|Comfort|داوني|Downy|لايف بوى|Lifebuoy|لوكس|Lux|
فريش دايز|سكوتش جارد|3M|إيس ماجيك|ريجين|روجين|بيرين|Perrier|نستله|Nestle|Nestlé|نادك|Nadec|المراعي|Almarai|
الماجد|الشعلان|بنجابي الشعلان|ابو كاس|أبو كاس|صنوايت|العائلة|نخلتين|تاج الهند|لونا|Luna|اروى|ربيع|
الجوف|شل|Shell|موبيل|Mobil|كاسترول|Castrol|توتال|Total|جينتو|هيبريو|ليان|بيكتشر|ستارسيكر|بادريج|بادريغ|
سانيتا كلوب|سانيتا بامبي|نكس|سواير|اوبن سويم|يوريو|ام اي برو|ديلوت|كليف|PUSKILL|
جيه دبليو بي اي اي|جيه دبليو بي إي|جيه دبليو بي|ليسترين|Listerine|جيليت|Gillette|موستيلا|Mustela|كوكا كولا|
Coca-Cola|يوفي|eufy|ريدمي|Redmi|نوثينج|Nothing|إنفنيكس|انفنيكس|Infinix|تكنو|Tecno|ايلي|illy|ايريال|شيل|
كيو في|QV|بيروفارو|ليفيت|نانوليف|Nanoleaf|اوكسيجين-جلو|الكرسي الذهبي|سي اتش سي اتش ديوسا|CHCHDIOSA|
جي دبليو بي اي اي|سي اتش سي اتش ديوزا|جي تي بلاير|توب مارت|إن هاوس|ستي|اسس|بلو|Bloo|فيبا|ويلا بروفيشنلز|سوفت ريتش|ذا اول داي|نانو ليف|بالما|كوماند|Command|
""".split("|")
KNOWN_BRANDS = sorted({b.strip() for b in KNOWN_BRANDS if b.strip()}, key=len, reverse=True)
_AR_FOLD = str.maketrans("أإآٱةىـ", "اااايي_")   # 1:1 so match offsets stay valid


def _fold(x):
    return (x or "").translate(_AR_FOLD)


_BRAND_RE = re.compile(r"(?<!\w)(" + "|".join(re.escape(_fold(b)) for b in KNOWN_BRANDS)
                       + r")(?!\w)", re.I)


def _brand_match(text, search=True):
    """Find a known brand in text (alef/ya-folded); returns the ORIGINAL substring or None."""
    f = _fold(text)
    m = _BRAND_RE.search(f) if search else _BRAND_RE.match(f)
    return text[m.start(1):m.end(1)] if m else None


# "من X" words that are materials/quantities, never brands
_NOT_BRAND = {"القماش", "الجلد", "الفولاذ", "الستانلس", "البلاستيك", "الخشب", "القطن", "الالمنيوم", "الألمنيوم",
              "السيليكون", "الزجاج", "الحرير", "الصوف", "المخمل", "الكروم", "الفرو", "الدرجة", "الجيل", "الجراثيم",
              "الشركة", "المصنع", "ذلك", "الدموع", "الاوزون", "الفيروسات", "القهوة", "الحبوب", "اشعة", "الاستخدام",
              "مهندسي", "الشبح", "الجرانيت", "PTFE", "BPA",
              "خشب", "قماش", "جلد", "بلاستيك", "ستانلس", "الومنيوم", "ألومنيوم", "قطن", "حليب", "زجاج", "فولاذ",
              "اجل", "أجل", "خلال", "بين", "دون", "حيث", "نوع", "أي", "اي", "كل", "جميع", "مجموعة", "عبوة"}


_LETTER_TOKENS = {"جي", "جيه", "دبليو", "سي", "اتش", "إتش", "تي", "بي", "اي", "إي", "ام", "إم", "اف", "إف", "كيه",
                  "كي", "ار", "آر", "اس", "إس", "ايه", "إيه", "دي", "في", "ان", "إن", "او", "يو", "زد", "واي", "اكس", "إكس"}


_COMPONENT_BRANDS = {_fold(x).lower() for x in (
    "انتل", "إنتل", "Intel", "AMD", "إيه إم دي", "انفيديا", "Nvidia", "NVIDIA", "Qualcomm", "ويندوز", "Windows",
    "اندرويد", "Android", "دولبي", "Dolby", "اليكسا", "أليكسا", "Alexa", "جوجل", "Google")}


def _compat_cut(t):
    """Text before 'compatible with ...' (brands after it are other makers' devices)."""
    m = re.search(r"(?:متوافق(?:ة)?|يتوافق|تتوافق|compatible|for use with)", t, re.I)
    return t[:m.start()] if m else t


def product_brand(title):
    """Brand named in the title, or None when no reliable brand is found."""
    t = _norm_title(title)
    if not t:
        return None
    head = _compat_cut(t)
    segs = [x.strip(" -–—.") for x in re.split(r"[،,|(\[\]):؛;]|\.\s|\s[-–—]\s", head) if x.strip(" -–—.")]
    good = [x for x in segs if len(x.split()) >= 2 and not _is_variant_segment(x)]
    first_seg = good[0] if good else head
    # 1) "… من <Brand>" (amazon.sa Arabic convention) inside the product-name segment, known brand
    for m in re.finditer(r"(?:^|\s)من\s+(?=(\S+(?:\s\S+){0,3}))", first_seg):
        km = _brand_match(m.group(1), search=False)
        if km:
            return km
    # 1b) "من <known maker>" anywhere (amazon.sa often ends the title with "… من اسوس")
    for m in re.finditer(r"(?:^|\s)من\s+(?=(\S+(?:\s\S+){0,3}))", head):
        km = _brand_match(m.group(1), search=False)
        if km and _fold(km).lower() not in _COMPONENT_BRANDS:
            return km
    # 2) first known maker anywhere before a 'compatible with' clause (component/platform
    #    names such as Intel/AMD/Windows count only when the title starts with them)
    f = _fold(head)
    for m in _BRAND_RE.finditer(f):
        km = head[m.start(1):m.end(1)]
        if _fold(km).lower() not in _COMPONENT_BRANDS or m.start(1) == 0:
            return km
    # 3) unknown brand after "من" (1-2 words; stops at ل/ب/و-prefixed words, "ال" words, digits)
    for m in itertools.chain(re.finditer(r"(?:^|\s)من\s+(?=(\S+(?:\s\S+)?))", first_seg),
                             re.finditer(r"(?:^|\s)من\s+(?=([^\s،,|(\[\]:؛;]+(?:\s[^\s،,|(\[\]:؛;]+)?))", head)):
        words = []
        for w in m.group(1).split():
            if (re.search(r"\d", w) or w in _NOT_BRAND or w.startswith("ال") or w in DANGLING
                    or w.lower() in STOP_WORDS or (words and w[0] in "لبو" and _has_ar(w))):
                break
            words.append(w)
        if words and not (words[0][0] in "لب" and len(words[0]) > 3 and _has_ar(words[0]) and words[0] not in _KEEP_B_WORDS):
            # spelled-out letter brands ("جي دبليو بي اي اي", "سي اتش سي اتش ديوزا"): keep reading letters
            if all(w in _LETTER_TOKENS for w in words):
                rest = head[m.end(1):].split()
                for w in rest:
                    if w.strip("،,|;:") != w:
                        words.append(w.strip("،,|;:")); break
                    if w in _LETTER_TOKENS or (len(words) >= 2 and _has_ar(w) and w[0] not in "لبو" and not w.startswith("ال")):
                        words.append(w)
                        if w not in _LETTER_TOKENS:
                            break
                    else:
                        break
                    if len(words) >= 5:
                        break
            return " ".join(words)
    # 4) English brand-first title ("MSI PRO …", "Owala FreeSip …")
    first = t.split()[0]
    if re.fullmatch(r"[A-Z][A-Za-z0-9&'+-]{1,15}", first) and first.upper() not in {"THE", "NEW", "PACK", "SET"}:
        return first
    return None


def _has_brand(name, brand):
    if not name or not brand:
        return False
    if _fold(brand).lower() in _fold(name).lower():
        return True
    # Arabic/English aliases of the same maker
    aliases = [{"آبل", "ابل", "أبل", "apple"}, {"ال جي", "lg"}, {"اسوس", "asus"}, {"سامسونج", "samsung"},
               {"اتش بي", "hp"}, {"ام اس اي", "msi"}, {"هونر", "honor"}, {"دي لونجي", "ديلونجي"},
               {"نيسبريسو", "نسبريسو", "nespresso"}, {"جيجابايت", "gigabyte"}, {"ليغو", "lego"}]
    for grp in aliases:
        if brand.lower() in grp and any(a in name.lower() for a in grp):
            return True
    return False


def product_name(d):
    """Validated name for a deal dict that always contains the brand, or None (skip the product)."""
    title = d.get("title")
    brand = product_brand(title)
    if not brand:
        return None
    name = clean_name(title, d.get("product_type"))
    if not name:
        return None
    if not _has_brand(name, brand):
        bw = brand.split()
        words = name.split()
        suffix = ["من"] + bw
        candidate = " ".join(words + suffix)
        if name_problems(candidate):
            # Make room on complete phrase boundaries (never "بقدرة" without "10 واط").
            keep = max(2, MAX_NAME_WORDS - len(suffix))
            words = _trim_cut_tail(_snap_cut(words, keep)) if len(words) > keep else words
            if "من" in words[-3:]:
                # drop a trailing "من X" that is not the brand (e.g. material)
                i = len(words) - 1 - words[::-1].index("من")
                words = _trim_tail(words[:i]) or words
            candidate = " ".join(words + suffix)
        name = candidate
    if name_problems(name) or not _has_brand(name, brand):
        return None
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


# ---- Product-level dedup (owner, 2026-12-08): the same product in another color/size
# has a different ASIN, so ASIN-only dedup let it repost. A "product key" is the
# normalized product name with color/size words removed; no network, no AI.
_PKEY_EXTRA_DROP = {
    "لون", "اللون", "الوان", "ألوان", "color", "colour", "colors", "colours",
    "ذهب", "فضه", "فضة", "صغير", "متوسط", "كبير", "الصغير", "الكبير",
    "xs", "s", "m", "l", "xl", "xxl", "xxxl", "2xl", "3xl",
    "navy", "orange", "purple", "yellow", "brown", "beige",
}
_PKEY_GENERIC = {"من", "في", "مع", "على", "و", "ل", "ب", "the", "for", "with", "and", "of"}
_PKEY_TYPE_WORDS = {"مجفف", "تجفيف"}   # "غسالة" vs "غسالة ومجفف" are different products
_PKEY_MIN_TOKENS = 4
_PKEY_MAX_EXTRA_RATIO = 0.45


def _pkey_drop_words():
    return {m for m in (_norm_tag_text(w) for w in (COLOR_WORDS | _PKEY_EXTRA_DROP))}


def product_key_tokens(text):
    """Normalized, color/size-free token tuple for a product title or stored name."""
    if not text:
        return ()
    drop = _pkey_drop_words()
    t = unicodedata.normalize("NFKC", str(text))
    t = _norm_tag_text(t)
    out = []
    for tok in re.split(r"[^\w]+", t):
        tok = tok.strip("_")
        if not tok or tok in drop:
            continue
        if tok.startswith("و") and len(tok) > 3 and tok[1:] not in drop and tok not in _PKEY_GENERIC:
            tok = tok[1:]
        out.append(tok)
    return tuple(out)


def _pkey_models(tokens):
    return frozenset(t for t in tokens if re.search(r"\d", t))


def _pkey_brands(tokens):
    out = set()
    for i, t in enumerate(tokens):
        if t == "من":
            for k in (1, 2):
                b = _brand_match(" ".join(tokens[i + 1:i + 1 + k]), search=False)
                if b:
                    out.add(_norm_tag_text(b))
    return out


def product_keys_match(a, b):
    """True if two product-key token tuples describe the same product."""
    if not a or not b:
        return False
    sa, sb = set(a), set(b)
    small, big = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    small_c = small - _PKEY_GENERIC
    big_c = big - _PKEY_GENERIC
    if len(small_c) < _PKEY_MIN_TOKENS or not small <= big:
        return False
    extra = big_c - small
    if extra & _PKEY_TYPE_WORDS:
        return False
    if big_c and len(extra) / len(big_c) > _PKEY_MAX_EXTRA_RATIO:
        return False
    if _pkey_models(a) != _pkey_models(b):
        return False
    ba, bb = _pkey_brands(a), _pkey_brands(b)
    if ba and bb and ba != bb:
        return False
    # Same product type/model words must lead both names ("كرسي من ايفوماو…" vs
    # "كرسي مكتب طويل…" are different chairs).
    ca = [t for t in a if t not in _PKEY_GENERIC]
    cb = [t for t in b if t not in _PKEY_GENERIC]
    if ca[:2] != cb[:2]:
        return False
    return True


def deal_product_key(d):
    """Key for a live deal: its validated short name (variant tails already cut), else title."""
    try:
        name = product_name(d)
    except Exception:
        name = None
    return product_key_tokens(name or d.get("title") or "")


def posted_row_product_key(row):
    """Key stored in a posted row, else rebuilt from its stored title/name (old rows)."""
    k = row.get("product_key")
    if isinstance(k, list) and k:
        return tuple(k)
    return product_key_tokens(row.get("title") or row.get("name") or "")


def _window_cutoff(*, days=None, hours=None):
    if hours is not None:
        return now_utc() - datetime.timedelta(hours=hours)
    return now_utc() - datetime.timedelta(days=REPOST_DAYS if days is None else days)


def recent_product_keys(state, *, days=None, hours=None, exclude_asins=None):
    cutoff = _window_cutoff(days=days, hours=hours)
    exclude_asins = exclude_asins or set()
    out = []
    for p in state.get("posted") or []:
        try:
            when = datetime.datetime.fromisoformat(p["ts"])
        except Exception:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        if when < cutoff or p.get("asin") in exclude_asins:
            continue
        k = posted_row_product_key(p)
        if k:
            out.append(k)
    return out


def product_keys_from_state_file(path, *, days=None, hours=None):
    if not path or not os.path.isfile(path):
        return []
    return recent_product_keys(load_state(path), days=days, hours=hours)


def product_key_blocked(key, keys):
    return bool(key) and any(product_keys_match(key, k) for k in keys)


def last_posted_by_asin(state, *, hours=None):
    """Most recent posted row per ASIN, optionally limited to a trailing window."""
    cutoff = None
    if hours is not None:
        cutoff = now_utc() - datetime.timedelta(hours=hours)
    out = {}
    for p in state.get("posted") or []:
        asin = p.get("asin")
        ts = p.get("ts")
        if not asin or not ts:
            continue
        try:
            when = datetime.datetime.fromisoformat(ts)
        except ValueError:
            continue
        if cutoff is not None and when < cutoff:
            continue
        prev = out.get(asin)
        if prev is None or when >= datetime.datetime.fromisoformat(prev["ts"]):
            out[asin] = p
    return out


def price_drop_asins(state, deals, *, hours, ratio=None):
    """ASINs posted in the window whose live price fell by at least `ratio`."""
    ratio = TELEGRAM_PRICE_DROP_RATIO if ratio is None else ratio
    last = last_posted_by_asin(state, hours=hours)
    live = {d.get("asin"): d for d in deals if d.get("asin")}
    ok = set()
    for asin, row in last.items():
        prev = row.get("price")
        cur = (live.get(asin) or {}).get("price")
        try:
            prev = float(prev)
            cur = float(cur)
        except (TypeError, ValueError):
            continue
        if prev <= 0 or cur <= 0:
            continue
        if cur <= prev * (1.0 - ratio) and cur < prev - 0.5:
            ok.add(asin)
    return ok


# ---------------- Amazon.sa promo codes (optional extra line) ----------------
PROMO_STATE_CANONICAL = "/workspace/social/state/amazon_promo_codes.json"


def promo_codes_path():
    env = os.environ.get("AMAZON_PROMO_CODES")
    if env:
        return env
    candidates = [
        PROMO_STATE_CANONICAL,
        os.path.join(AMAZON_STATE_DIR, "amazon_promo_codes.json"),
        os.path.join(TELEGRAM_STATE_DIR, "amazon_promo_codes.json"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "amazon_promo_codes.json"),
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return PROMO_STATE_CANONICAL


def load_promo_state():
    path = promo_codes_path()
    if not os.path.isfile(path):
        return {"rotation_index": 0, "codes": []}, path
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"rotation_index": 0, "codes": []}, path
    data.setdefault("codes", [])
    data.setdefault("rotation_index", 0)
    return data, path


def active_promo_codes():
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).date().isoformat()
    data, _ = load_promo_state()
    out = []
    for c in data.get("codes") or []:
        if not c.get("active") or not c.get("code"):
            continue
        exp = c.get("expires")
        if exp and str(exp) < today:
            continue
        out.append(c)
    return out, int(data.get("rotation_index") or 0)


def pick_promo_codes(n=2):
    """Return up to n active codes, rotating from rotation_index. No file write."""
    active, idx = active_promo_codes()
    if not active:
        return []
    n = min(max(n, 0), len(active))
    start = idx % len(active)
    return [active[(start + i) % len(active)] for i in range(n)]


def format_promo_line(codes, html=False):
    if not codes:
        return ""
    bits = []
    for c in codes:
        code = (c.get("code") or "").strip()
        desc = promo_ar.arabize_conditions((c.get("short_ar") or c.get("conditions") or "").strip())
        desc = promo_ar._URL_RE.sub("", desc).strip()
        if html:
            label = f"<b>{html_escape(code)}</b>"
            if desc:
                label += f" ({html_escape(desc)})"
        else:
            label = f"{code} ({desc})" if desc else code
        bits.append(label)
    return "🎟️ كود إضافي: " + " و".join(bits)


def advance_promo_rotation(used_codes):
    """Advance rotation after a post is marked, so the next post starts at the next code."""
    if not used_codes:
        return
    data, path = load_promo_state()
    if not os.path.isfile(path):
        return
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).date().isoformat()
    active = []
    for c in data.get("codes") or []:
        if not c.get("active") or not c.get("code"):
            continue
        exp = c.get("expires")
        if exp and str(exp) < today:
            continue
        active.append(c)
    if not active:
        return
    first = (used_codes[0] or "").upper()
    start = 0
    for i, c in enumerate(active):
        if (c.get("code") or "").upper() == first:
            start = i
            break
    data["rotation_index"] = (start + 1) % len(active)
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except OSError:
        pass


def build_text(tpl, name, pct, url, extra_lines=None, mid_lines=None):
    """Shorten the product name until body + optional mid-lines + URL + extras fit in 280.

    mid_lines sit between the offer and the product URL (promo codes).
    extra_lines stay after a blank line following the URL (Telegram CTA).
    """
    extras = [line for line in (extra_lines or []) if line]
    mids = [line for line in (mid_lines or []) if line]
    words = name.split()
    while True:
        parts = [tpl.format(name=" ".join(words), pct=pct)]
        parts.extend(mids)
        parts.append(url)
        if extras:
            parts.append("")
            parts.extend(extras)
        text = "\n".join(parts)
        if x_len(text) <= MAX_LEN or len(words) <= 1:
            return text
        dropped = words[-1]
        words = words[:-1]
        while len(words) > 1 and (words[-1] in DANGLING or words[-1] in _MEASURE_HEADS):
            words = words[:-1]
        if len(words) > 1 and _is_unit(dropped) and _numeric(words[-1]):
            # popped a unit; drop the number (and a measure head) too
            words = words[:-1]
            if len(words) > 1 and words[-1] in _MEASURE_HEADS:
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
        if d.get("title"):
            entry["title"] = d.get("title")
        _pk = product_key_tokens(d.get("name") or d.get("title") or "")
        if _pk:
            entry["product_key"] = list(_pk)
        if d.get("url"):
            entry["url"] = d.get("url")
        if d.get("price") is not None:
            entry["price"] = d.get("price")
        if d.get("was_price") is not None:
            entry["was_price"] = d.get("was_price")
    s["posted"].append(entry)
    if d.get("asin") == asin and d.get("promo_codes"):
        advance_promo_rotation(d.get("promo_codes") or [])
    cutoff = now_utc() - datetime.timedelta(days=30)
    s["posted"] = [p for p in s["posted"] if datetime.datetime.fromisoformat(p["ts"]) >= cutoff]
    save_state(state_path, s)
    if os.path.abspath(state_path) == os.path.abspath(DEFAULT_STATE):
        _sync_github_best_effort()
    print(json.dumps({"marked": asin, "posted_count": len(s["posted"])}, ensure_ascii=False))



CATEGORY_TAGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "category_tags.json")
TG_CHANNEL_HASHTAG = "promoredotme"
_CATEGORY_TAGS_CACHE = None


def _norm_tag_text(s):
    s = (s or "").casefold()
    s = s.translate(str.maketrans({
        "أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي",
    }))
    return re.sub(r"[\u064B-\u0652\u0670\u0640]", "", s)


def load_category_tags():
    global _CATEGORY_TAGS_CACHE
    if _CATEGORY_TAGS_CACHE is not None:
        return _CATEGORY_TAGS_CACHE
    try:
        with open(CATEGORY_TAGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        data = {}
    kws = []
    for row in data.get("title_keywords") or []:
        tag = row.get("tag")
        needles = [_norm_tag_text(n) for n in (row.get("any") or []) if n]
        needles = [n for n in needles if n]
        if tag and needles:
            kws.append((tag, needles))
    data["_kw"] = kws
    data["_types"] = {str(k).upper(): v for k, v in (data.get("product_type") or {}).items()}
    data["_cats"] = {_norm_tag_text(k): v for k, v in (data.get("category") or {}).items()}
    data["_overrides"] = {_norm_tag_text(k): v for k, v in (data.get("category_overrides") or {}).items()}
    data["_allowed"] = set(data.get("tags") or [])
    _CATEGORY_TAGS_CACHE = data
    return data


def category_tag_for(deal):
    """Arabic category slug (e.g. جمال_وعناية), or None when the mapping is uncertain."""
    if not deal:
        return None
    cfg = load_category_tags()
    allowed = cfg.get("_allowed") or set()

    def ok(tag):
        return tag if tag in allowed else None

    cat = _norm_tag_text((deal.get("category") or "").replace("gl_", ""))
    ptype = (deal.get("product_type") or "").strip().upper()
    if cat and cat in cfg["_overrides"]:
        return ok(cfg["_overrides"][cat])
    if ptype and ptype in cfg["_types"]:
        return ok(cfg["_types"][ptype])
    if cat and cat in cfg["_cats"]:
        return ok(cfg["_cats"][cat])
    title = _norm_tag_text(deal.get("title") or "")
    if title:
        for tag, needles in cfg["_kw"]:
            if any(n in title for n in needles):
                return ok(tag)
    return None


def amazon_fallback_tag():
    return load_category_tags().get("amazon_fallback") or "إلكترونيات"


def tg_hashtag_line(tag=None):
    """Closing Telegram hashtag block. Category tag, if any, is on its own labelled line."""
    lines = []
    # Owner 2026-12-08: category line at the end of every Telegram message, channel-scoped
    # hashtag #tag@promoredotme (intentional: filters within our channel).
    channel = (load_category_tags().get("channel") or TG_CHANNEL_HASHTAG).lstrip("@")
    lines.append(f"التصنيف: #{tag or amazon_fallback_tag()}@{channel}")
    lines.append("#أمازون #عروض_السعودية")
    return "\n".join(lines)


TG_OFFER_LINK_LABEL = "👈 اضغط هنا لمشاهدة العرض"


def telegram_offer_link(url):
    """Bold linked call-to-action instead of showing the raw product URL (HTML parse mode)."""
    return f'<b><a href="{html_escape(url)}">{TG_OFFER_LINK_LABEL}</a></b>'


def telegram_saving_line(pct=None, price=None, was_price=None):
    """«🔥 خصم N%» from the deal's discount, else computed from real before/after prices; '' if unknown."""
    try:
        n = int(round(float(pct))) if pct is not None else 0
    except (TypeError, ValueError):
        n = 0
    if n <= 0 and price is not None and was_price is not None:
        try:
            p, w = float(price), float(was_price)
            if p >= 10 and w > p:
                n = int(round((w - p) / w * 100))
        except (TypeError, ValueError):
            n = 0
    return f"🔥 خصم <b>{n}%</b>" if n > 0 else ""


TG_DETAIL_SPLIT=re.compile(r"[،,|؛;:]|\.\s|\s[-–—]\s|\s[-–—]$")
def _tg_fold(w): return re.sub(r"^[^\w]+|[^\w]+$","",w.translate(_AR_FOLD).casefold())
TG_DETAIL_WKEEP={"واي","وحدة","وزن","وقت","ورود","وجه"}
TG_DETAIL_DANG={_tg_fold(x) for x in DANGLING}|{"و","ب"}
TG_DETAIL_REGION=re.compile(r"المملكة|السعودية|سعودية|إصدار|اصدار|نسخة|ضمان")
def _tg_split_top(t):
    out=[];buf=[];depth=0
    i=0
    while i<len(t):
        c=t[i]
        if c in "([": depth+=1
        elif c in ")]": depth=max(0,depth-1)
        if depth==0:
            mm=TG_DETAIL_SPLIT.match(t,i)
            if mm and mm.end()>i:
                out.append("".join(buf));buf=[];i=mm.end();continue
        buf.append(c);i+=1
    out.append("".join(buf))
    return out

def _tg_strip_d(words):
    words=list(words)
    while words and (_tg_fold(words[0]) in TG_DETAIL_DANG or words[0].startswith("و") and len(words[0])>2 and _tg_fold(words[0][1:]) in TG_DETAIL_DANG): words.pop(0)
    while words and _tg_fold(words[-1]) in TG_DETAIL_DANG: words.pop()
    return words
def _tg_balanced(s):
    return s.count("(")==s.count(")") and s.count("[")==s.count("]")
def _tg_cut(words,n):
    s=" ".join(words)
    if len(s)<=n: return words
    # prefer a _tg_cut at a conjunction "و..."
    best=None
    for i in range(1,len(words)):
        if len(" ".join(words[:i]))<=n and (words[i].startswith("و") or _tg_balanced(" ".join(words[:i]))):
            if words[i].startswith("و"): best=i
            elif best is None: best=i
    k=best
    if k is None:
        k=0
        while k<len(words) and len(" ".join(words[:k+1]))<=n: k+=1
    out=words[:k]
    while out and not _tg_balanced(" ".join(out)): out=out[:-1]
    return _tg_strip_d(out)
def telegram_detail_lines(d,name,max_lines=2,max_chars=90):
    if not name: return []
    t=_norm_title(d.get("title"))
    # drop unmatched brackets (some titles open "(" and never close)
    for o,c in (("(",")"),("[","]")):
        if t.count(o)!=t.count(c): t=t.replace(o," ").replace(c," ")
    t=re.sub(r"\s+"," ",t)
    raw=[s.strip(" -–—.\"'") for s in _tg_split_top(t)]
    raw=[s for s in raw if s]
    # split on " و " only inside long segments
    segs=[]
    for s in raw:
        if len(s)>max_chars and " و " in s: segs+= [x.strip() for x in s.split(" و ") if x.strip()]
        else: segs.append(s)
    dang=TG_DETAIL_DANG
    nw={_tg_fold(w) for w in name.split()}-dang
    name_ar=bool(_has_ar(name))
    out=[];seen=set();in_name_zone=True
    for s in segs:
        if name_ar and not _has_ar(s): continue
        if TG_DETAIL_REGION.search(s): continue
        w=s.split()
        if w and all(_tg_fold(x) in COLOR_WORDS or _tg_fold(x) in dang or x.startswith("بلون") or x.startswith("باللون") for x in w): continue
        if w and (w[0].startswith("بلون") or w[0].startswith("باللون")) and len(w)<=3: continue
        content=[x for x in w if _tg_fold(x) not in dang]
        share=(sum(1 for x in content if _tg_fold(x) in nw)/len(content)) if content else 0
        kept=[];removed_any=False
        ni=[_tg_fold(x) for x in name.split()]
        pos=0;pending=[]
        for i,x in enumerate(w):
            f=_tg_fold(x)
            if in_name_zone:
                j=next((k for k in range(pos,len(ni)) if ni[k]==f),None) if f not in dang else None
                if j is not None:
                    pos=j+1; removed_any=True; pending=[]; continue
                if f in dang:
                    pending.append(x); continue
                kept.extend(pending); pending=[]
                in_name_zone=False
            kept.append(x)
        if share<0.34: in_name_zone=False
        else:
            # close the name zone after the last name word if non-name content follows it
            idx=[i for i,x in enumerate(w) if _tg_fold(x) in nw]
            if idx and any(_tg_fold(x) not in nw and _tg_fold(x) not in dang for x in w[idx[-1]+1:]):
                in_name_zone=False
        kept=_tg_strip_d(kept)
        # drop dangling prepositions that lost their object
        cleaned=[]
        for i,x in enumerate(kept):
            if _tg_fold(x) in dang and (i+1==len(kept) or _tg_fold(kept[i+1]) in dang): continue
            cleaned.append(x)
        kept=_tg_strip_d(cleaned)
        while kept and kept[0]=="و": kept=_tg_strip_d(kept[1:])
        if not kept: continue
        if len(kept)==1 and _has_ar(kept[0]) and not re.search(r"\d",kept[0]): continue
        if len(kept)==1 and re.fullmatch(r"[A-Za-z0-9\-/.]+",kept[0].strip("()")) and re.search("[A-Za-z]",kept[0]) and re.search(r"\d",kept[0]): continue
        # "5.0 من قابل للارتداء": a 'من' whose object (brand) was removed from the name
        kept=[x for i,x in enumerate(kept) if not (_tg_fold(x)=="من" and i>0 and re.fullmatch(r"[\d.]+",kept[i-1]))]
        kept=_tg_cut(kept,max_chars)
        if not kept: continue
        if removed_any and kept and kept[0].startswith("و") and len(kept)>1 and len(kept[0])>=4 and _tg_fold(kept[0]) not in TG_DETAIL_WKEEP:
            kept=[kept[0][1:]]+kept[1:]
        if kept and kept[0].startswith("(") and not kept[-1].endswith(")") and kept[0].endswith(")"):
            kept=[kept[0][1:-1]]+kept[1:]
        # drop a trailing "من <brand>" (brand already in the bold name line)
        while len(kept)>=2 and _tg_fold(kept[-2]) in ("من","by") and _tg_fold(kept[-1]) in nw:
            kept=kept[:-2]
        kept=_tg_strip_d(kept)
        if len(kept)==1 and _has_ar(kept[0]) and not re.search(r"\d",kept[0]): continue
        s2=" ".join(kept).strip(" -–—.")
        if s2.startswith("(") and s2.endswith(")") and "(" not in s2[1:-1]: s2=s2[1:-1]
        k=_tg_fold(s2)
        if not s2 or k in seen: continue
        # skip near-duplicates (e.g. 10 كجم / 10 كيلوجرامات)
        nums=set(re.findall(r"\d+(?:\.\d+)?",s2))
        if any(nums and nums==set(re.findall(r"\d+(?:\.\d+)?",o)) for o in out): continue
        seen.add(k); out.append(s2)
        if len(out)>=max_lines: break
    return out


TG_COUPON_CTA_URL = "https://www.promore.me/p/discount-codes.html"  # UTM added at send time by telegram/utm.py (utm_campaign=coupons)


def telegram_coupon_cta():
    """Bottom coupon-page CTA as bold linked text (keeps the existing Telegram UTM, utm_campaign=coupons)."""
    return f'<b><a href="{html_escape(TG_COUPON_CTA_URL)}">🎟️ اضغط هنا لأكواد الخصم لمتاجر أكثر</a></b>'


def telegram_rating_line(rating, reviews=None):
    """«⭐ التقييم 4.5 من 5 (1,234 تقييم)» from real data only; '' when rating is missing."""
    mm = re.search(r"\d+(?:[.,]\d+)?", str(rating or ""))
    if not mm:
        return ""
    try:
        val = float(mm.group(0).replace(",", "."))
    except ValueError:
        return ""
    if not (0 < val <= 5):
        return ""
    line = f"⭐ التقييم {val:.1f} من 5"
    try:
        n = int(reviews) if reviews is not None else 0
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        line += f" ({n:,} تقييم)"
    return line


def build_telegram_text(name, pct, url, follow=False, price=None, was_price=None, promo_line=None, deal=None, category_tag=None, campaigns=None):
    """Tidy Telegram layout (HTML): bold product+brand, before/after prices, saving %,
    bold linked «👈 اضغط هنا لمشاهدة العرض», optional promo code, coupon-page CTA, hashtags.

    Category hashtags are Telegram-only and use the channel-specific form #وسم@promoredotme.
    """
    if category_tag is None:
        category_tag = category_tag_for(deal)
    parts = [f"<b>{html_escape(name)}</b>"]
    if deal:
        rating = telegram_rating_line(deal.get("rating"), deal.get("reviews"))
        if rating:
            parts.append(rating)
        for line in telegram_detail_lines(deal, name):
            parts.append("✨ " + html_escape(line))
    prices = telegram_price_html(price, was_price, note=False)
    if prices:
        parts.append(prices)
    saving = telegram_saving_line(pct, price, was_price)
    if saving:
        parts.append(saving)
    parts.extend(["", telegram_offer_link(url)])
    if promo_line:
        parts.extend(["", promo_line])
    parts.extend(["", telegram_coupon_cta()])
    if follow:
        parts.extend(["", random.choice(X_FOLLOW_CTA_VARIANTS)])
    mention = promo_ar.sale_mention("amazon", campaigns=campaigns)
    if mention:
        parts.extend(["", html_escape(mention)])
    parts.extend(["", tg_hashtag_line(category_tag)])
    return promo_ar.fit_html_caption("\n".join(parts), promo_ar.CAPTION_LIMIT)


def riyadh_hour():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).hour

def _qualifying(deals, banned, banned_keys=None, key_exempt=None):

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
        # Owner rule 2026-12-08: same product in another color/size (different ASIN) is a repeat.
        if banned_keys and not (key_exempt and d["asin"] in key_exempt) \
                and product_key_blocked(deal_product_key(d), banned_keys):
            continue
        if blocked(d):
            continue
        # Owner rule: never post a product whose name would be unclear/confusing.
        if not product_name(d):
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
    x_keys = product_keys_from_state_file(DEFAULT_STATE, days=REPOST_DAYS)
    if using_telegram:
        # 72h hard skip, plus X's 7-day marks. A meaningful price drop is the
        # only way to reuse a Telegram ASIN inside the 72h window; never relax
        # just because the remaining pool is small.
        skipped = recent_asins(s, hours=TELEGRAM_OWN_SKIP_HOURS)
        dropped = price_drop_asins(s, deals, hours=TELEGRAM_OWN_SKIP_HOURS)
        banned = (skipped - dropped) | x_marks
        # Product keys: own 72h rows except price-dropped ASINs, plus X's 7-day rows.
        bkeys = recent_product_keys(s, hours=TELEGRAM_OWN_SKIP_HOURS) + x_keys
        # A price-dropped ASIN may repeat; another color of it may not.
        cands = _qualifying(deals, banned, bkeys, key_exempt=dropped)
    else:
        skip = recent_asins(s, days=REPOST_DAYS)
        extra = asins_from_state_file(TELEGRAM_STATE, hours=TELEGRAM_CROSS_SKIP_HOURS)
        own_keys = recent_product_keys(s, days=REPOST_DAYS)
        extra_keys = product_keys_from_state_file(TELEGRAM_STATE, hours=TELEGRAM_CROSS_SKIP_HOURS)
        cands = _qualifying(deals, skip | extra, own_keys + extra_keys)
        if not cands and extra:
            # Relax only the cross-platform ASIN skip; product-level repeats stay blocked.
            cands = _qualifying(deals, skip, own_keys + extra_keys)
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

    if using_telegram:
        cands = [d for d in cands if _tg_demand_ok("tg-amazon", d.get("asin"), d.get("title"), d.get("category"), d.get("product_type"), "amazon")]
        if not cands:
            return {"error": f"no qualifying deal after Saudi demand gate ({len(deals)} fetched)"}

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
    url = amazon_links.product_url(pick["asin"])   # Arabic page + affiliate tag
    name = product_name(pick)
    if not name:
        return {"error": f"no clean product name for {pick['asin']}"}

    extra = []
    cta_i = None
    used_promo = []
    promo_line = ""
    threads_text = ""
    if using_telegram:
        used_promo = pick_promo_codes(2)
        promo_line = format_promo_line(used_promo, html=True)
        follow = random.random() < 0.3
        text = build_telegram_text(
            name, pick["discount_percent"], url, follow=follow,
            price=pick.get("price"), was_price=pick.get("was_price"),
            promo_line=promo_line or None, deal=pick,
        )
    else:
        # Bio CTA is chosen inside the social builder (no t.me URL). Keep an index
        # only so mark() can rotate away from the last hook seed.
        avoid_cta = {s.get("last_cta"), (s.get("last_draft") or {}).get("cta")}
        cta_choices = [i for i in range(len(TG_CTA_VARIANTS)) if i not in avoid_cta] or list(range(len(TG_CTA_VARIANTS)))
        cta_i = random.choice(cta_choices)
        used_promo = pick_promo_codes(1)
        code = used_promo[0] if used_promo else {}
        social_kw = dict(
            store="amazon",
            title=name,
            url=url,
            price=pick.get("price"),
            was_price=pick.get("was_price"),
            promo_code=(code or {}).get("code") or "",
            promo_note=(code or {}).get("short_ar") or (code or {}).get("conditions") or "",
            promo_until=(code or {}).get("expires") or "",
            category=pick.get("product_type") or pick.get("category") or "",
            specs=pick.get("title") or "",
            seed=f"{pick['asin']}:{cta_i}",
        )
        text = promo_ar.build_social_product(destination="x", **social_kw)
        threads_text = promo_ar.build_social_product(destination="threads", **social_kw)
        promo_line = promo_ar.promo_code_line(
            social_kw["promo_code"], social_kw["promo_note"], social_kw["promo_until"] or "",
        ) if social_kw["promo_code"] else ""
        if promo_line and promo_line not in text:
            used_promo, promo_line = [], ""

    s["last_draft"] = {
        "asin": pick["asin"], "template": ti, "cta": cta_i,
        "product_type": pick.get("product_type"),
        "discount_percent": pick["discount_percent"],
        "name": name,
        "title": pick.get("title"),
        "url": url,
        "fee_bucket": fee_info["fee_bucket"],
        "fee_rate": fee_info["fee_rate"],
        "estimated_commission": fee_info["estimated_commission"],
        "ts": now_utc().isoformat(timespec="seconds"),
        "promo_codes": [c.get("code") for c in used_promo if c.get("code")],
        "promo_line": promo_line,
    }
    if using_telegram:
        if pick.get("price") is not None:
            s["last_draft"]["price"] = pick.get("price")
        if pick.get("was_price") is not None:
            s["last_draft"]["was_price"] = pick.get("was_price")
    try:
        amazon_links.assert_links_ok(text)
    except ValueError as e:
        return {"error": str(e)}
    save_state(state_path, s)
    return {
        "asin": pick["asin"],
        "text": text,
        "discount_percent": pick["discount_percent"],
        "image_url": pick.get("image"),
        "x_len": x_len(text),
        "threads_text": threads_text,
        "promo_line": promo_line,
        "promo_codes": [c.get("code") for c in used_promo if c.get("code")],
    }

def rank_candidates(state_path, limit=12, telegram=False):
    """Return a ranked shortlist. Does not write state or last_draft."""
    s = load_state(state_path)
    cache = fetch_deals.load_pool(tag=TAG)
    deals = cache.get("deals") or []
    if telegram:
        skipped = recent_asins(s, hours=TELEGRAM_OWN_SKIP_HOURS)
        dropped = price_drop_asins(s, deals, hours=TELEGRAM_OWN_SKIP_HOURS)
        skip = (skipped - dropped) | asins_from_state_file(DEFAULT_STATE, days=REPOST_DAYS)
        bkeys = recent_product_keys(s, hours=TELEGRAM_OWN_SKIP_HOURS) \
            + product_keys_from_state_file(DEFAULT_STATE, days=REPOST_DAYS)
    else:
        skip = recent_asins(s, days=REPOST_DAYS)
        skip |= asins_from_state_file(TELEGRAM_STATE, hours=TELEGRAM_CROSS_SKIP_HOURS)
        bkeys = recent_product_keys(s, days=REPOST_DAYS) \
            + product_keys_from_state_file(TELEGRAM_STATE, hours=TELEGRAM_CROSS_SKIP_HOURS)
    cands = _qualifying(deals, skip, bkeys, key_exempt=dropped if telegram else None)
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
    main()
