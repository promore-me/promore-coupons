#!/usr/bin/env python3
"""Zero-AI Arabic promo copy: condition phrases, the Saudi Riyal sign, social posts.

No network calls except ``save_telegram_jpeg`` (product photos). No secrets.
The riyal sign is U+20C1 (⃁). English condition text is rewritten with fixed
patterns; anything still in English is dropped so it cannot leak into a post.
"""
from __future__ import annotations

import hashlib
import html
import os
import random
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

SAR_SIGN = "\u20c1"
RIYADH = timezone(timedelta(hours=3))
CAPTION_LIMIT = 1024
X_LIMIT = 280
THREADS_LIMIT = 500
URL_WEIGHT = 23

COUPON_PAGE = "https://www.promore.me/p/discount-codes.html"

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b[^>]*?>", re.S)
_VOID_TAGS = {"br", "img", "hr", "meta", "link", "wbr"}

_MONTHS = {
    "january": "يناير", "jan": "يناير",
    "february": "فبراير", "feb": "فبراير",
    "march": "مارس", "mar": "مارس",
    "april": "أبريل", "apr": "أبريل",
    "may": "مايو",
    "june": "يونيو", "jun": "يونيو",
    "july": "يوليو", "jul": "يوليو",
    "august": "أغسطس", "aug": "أغسطس",
    "september": "سبتمبر", "sep": "سبتمبر", "sept": "سبتمبر",
    "october": "أكتوبر", "oct": "أكتوبر",
    "november": "نوفمبر", "nov": "نوفمبر",
    "december": "ديسمبر", "dec": "ديسمبر",
}

# Amount as it appears in English promo copy: "SAR 200", "200 SAR", "200 ر.س", "200 ريال".
_AMT = (
    r"(?:(?:SAR|S\.R\.|SR|ر\.س\.?)\s*)?"
    r"(\d+(?:[.,]\d+)?)"
    r"(?:\s*(?:SAR|S\.R\.|SR|ريال(?:اً| سعودي)?|ر\.س\.?))?"
)

_CURRENCY_AFTER = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:SAR|S\.R\.|SR|ر\.س\.?|ريال(?:اً| سعودي)?)\b",
    re.I,
)
_CURRENCY_BEFORE = re.compile(
    r"(?<![A-Za-z])(?:SAR|S\.R\.|SR|ر\.س\.?)\s*(\d+(?:[.,]\d+)?)",
    re.I,
)
_BARE_RIYAL = re.compile(r"(?<![\u0600-\u06FFa-zA-Z])ريال(?:اً| سعودي)?(?![\u0600-\u06FFa-zA-Z])")
_BARE_RS = re.compile(r"ر\.س\.?")


def format_amount(amount, isolate: bool = False) -> str | None:
    """Format a positive riyal amount with ⃁. ``isolate`` wraps it LTR for RTL captions."""
    try:
        val = float(amount)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    if abs(val - round(val)) < 0.005:
        num = str(int(round(val)))
    else:
        num = f"{val:.2f}".rstrip("0").rstrip(".")
    shown = f"{num} {SAR_SIGN}"
    if isolate:
        return f"\u2066{shown}\u2069"
    return shown


def _num(raw: str) -> str:
    s = (raw or "").strip().replace(" ", "")
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", s):
        s = s.replace(",", "")
    elif "," in s and "." not in s:
        s = s.replace(",", ".")
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".", 1)[0]
    return s


def _money(raw: str) -> str:
    return f"{_num(raw)} {SAR_SIGN}"


def replace_currency(text: str) -> str:
    """Swap SAR / ر.س / ريال amounts for ⃁. Leaves AED and words like ايريال alone."""
    if not text:
        return ""

    def work(chunk: str) -> str:
        def after(m: re.Match) -> str:
            return _money(m.group(1))

        def before(m: re.Match) -> str:
            return _money(m.group(1))

        chunk = _CURRENCY_BEFORE.sub(before, chunk)
        chunk = _CURRENCY_AFTER.sub(after, chunk)
        chunk = _BARE_RS.sub(SAR_SIGN, chunk)
        chunk = _BARE_RIYAL.sub(SAR_SIGN, chunk)
        chunk = re.sub(rf"{re.escape(SAR_SIGN)}(?:\s*{re.escape(SAR_SIGN)})+", SAR_SIGN, chunk)
        return chunk

    return _map_outside_markup(text, work)


def _arabize_date(raw: str) -> str:
    text = (raw or "").strip().strip(" .")
    m = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", text)
    if not m:
        m = re.fullmatch(r"([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})", text)
        if m:
            month, day, year = m.group(1), m.group(2), m.group(3)
            name = _MONTHS.get(month.lower())
            if name:
                return f"{int(day)} {name} {year}"
            return text
    else:
        day, month, year = m.group(1), m.group(2), m.group(3)
        name = _MONTHS.get(month.lower())
        if name:
            return f"{int(day)} {name} {year}"
    return text


def arabize_conditions(text: str) -> str:
    """Translate English promo/coupon conditions into Arabic and normalize ⃁.

    Unknown English clauses are removed. Arabic text, codes (MEEM20), and URLs stay.
    """
    if not text:
        return ""

    def work(chunk: str) -> str:
        s = chunk
        flags = re.I
        s = re.sub(
            rf"on\s+orders?\s+over\s+{_AMT}\s*,?\s*get\s+{_AMT}\s*off",
            lambda m: f"خصم {_money(m.group(2))} للطلبات فوق {_money(m.group(1))}",
            s,
            flags=flags,
        )
        s = re.sub(
            rf"get\s+(\d+(?:[.,]\d+)?)\s*%\s*off(?:\s+on\s+orders?\s+over\s+{_AMT})?",
            lambda m: (
                f"خصم {_num(m.group(1))}% للطلبات فوق {_money(m.group(2))}"
                if m.group(2)
                else f"خصم {_num(m.group(1))}%"
            ),
            s,
            flags=flags,
        )
        s = re.sub(
            r"flat\s+(\d+(?:[.,]\d+)?)\s*%(?:\s*(?:discount|off))?",
            lambda m: f"خصم ثابت {_num(m.group(1))}%",
            s,
            flags=flags,
        )
        def _pct_off(m: re.Match) -> str:
            tail = m.group(0).lower()
            extra = ""
            if "full" in tail:
                extra = " على السعر الكامل"
            elif "discount" in tail:
                extra = " على المنتجات المخفضة"
            elif "sitewide" in tail or "all product" in tail:
                extra = " على الموقع"
            return f"خصم {_num(m.group(1))}%{extra}"

        s = re.sub(
            r"(\d+(?:[.,]\d+)?)\s*%\s*off(?:\s+on\s+(?:full[\s-]*price(?:d)?(?:\s+items?)?|discounted\s+items|all\s+products|sitewide))?",
            _pct_off,
            s,
            flags=flags,
        )
        s = re.sub(
            r"up\s*to\s+(\d+(?:[.,]\d+)?)\s*%",
            lambda m: f"حتى {_num(m.group(1))}%",
            s,
            flags=flags,
        )
        s = re.sub(
            rf"up\s*to\s+{_AMT}",
            lambda m: f"حتى {_money(m.group(1))}",
            s,
            flags=flags,
        )
        s = re.sub(
            rf"(?:min(?:imum|\.)?\s+spend|minimum\s+cart\s+value|min(?:imum|\.)?\s+order)\s*:?\s*{_AMT}",
            lambda m: f"حد أدنى للطلب {_money(m.group(1))}",
            s,
            flags=flags,
        )
        s = re.sub(
            rf"(?:max(?:imum)?(?:\s+cash\s*back|\s+discount)?(?:\s+is|\s+of)?)\s+{_AMT}",
            lambda m: f"بحد أقصى {_money(m.group(1))}",
            s,
            flags=flags,
        )
        s = re.sub(
            rf"{_AMT}\s*off\b",
            lambda m: f"خصم {_money(m.group(1))}",
            s,
            flags=flags,
        )
        s = re.sub(
            r"valid\s+until\s+([0-9]{4}-[0-9]{2}-[0-9]{2}|\d{1,2}\s+[A-Za-z]+\s+\d{4}|[A-Za-z]+\s+\d{1,2},?\s+\d{4})",
            lambda m: f"ساري حتى {_arabize_date(m.group(1))}",
            s,
            flags=flags,
        )
        s = re.sub(r"(?:for\s+)?new\s+users?\s+only|valid\s+for\s+new\s+users?\s+only|new\s+users?\s*:", "للمستخدمين الجدد فقط", s, flags=flags)
        s = re.sub(r"old\s+users?\s*:", "للمستخدمين الحاليين:", s, flags=flags)
        s = re.sub(r"old\s+users?\b", "المستخدمون الحاليون", s, flags=flags)
        s = re.sub(r"new\s+users?\b", "المستخدمون الجدد", s, flags=flags)
        s = re.sub(r"first\s+(?:order|app|purchase)", "أول طلب", s, flags=flags)
        s = re.sub(r"free\s+shipping", "شحن مجاني", s, flags=flags)
        s = re.sub(r"free\s+delivery", "توصيل مجاني", s, flags=flags)
        s = re.sub(r"applicable\s+sitewide|sitewide", "يسري على الموقع", s, flags=flags)
        s = re.sub(r"valid\s+on\s+all\s+products|on\s+all\s+products", "يسري على جميع المنتجات", s, flags=flags)
        s = re.sub(r"full[\s-]*priced?\s+items?|full[\s-]*price", "السعر الكامل", s, flags=flags)
        s = re.sub(r"discounted\s+items?", "المنتجات المخفضة", s, flags=flags)
        s = re.sub(r"code\s+does\s+not\s+work\s+on\s+المنتجات المخفضة", "الكود لا يعمل على المنتجات المخفضة", s, flags=flags)
        s = re.sub(r"does\s+not\s+work\s+on", "لا يعمل على", s, flags=flags)
        s = re.sub(r"cannot\s+be\s+combined(?:\s+with\s+any\s+other\s+discount)?", "لا يجمع مع خصم آخر", s, flags=flags)
        s = re.sub(r"once\s+per\s+(?:customer|user)", "مرة واحدة لكل عميل", s, flags=flags)
        s = re.sub(r"no\s+minimum(?:\s+(?:cart|order|spend)(?:\s+value)?)?", "بدون حد أدنى", s, flags=flags)
        s = re.sub(r"cash\s*back", "كاش باك", s, flags=flags)
        s = re.sub(r"white\s+friday", "الجمعة البيضاء", s, flags=flags)
        s = re.sub(r"black\s+friday", "البلاك فرايدي", s, flags=flags)
        s = re.sub(r"prime\s+day", "برايم داي", s, flags=flags)
        s = re.sub(r"single'?s?\s+day", "عروض 11.11", s, flags=flags)
        s = re.sub(r"limited\s+time(?:\s+only)?", "لفترة محدودة", s, flags=flags)
        s = re.sub(r"\bapp\s+only\b|\bin\s+the\s+app\b", "عبر التطبيق", s, flags=flags)
        s = replace_currency(s)
        s = _drop_english_clauses(s)
        s = re.sub(r"[ \t]{2,}", " ", s)
        s = re.sub(r"\s+([،,:])", r"\1", s)
        s = re.sub(r"(?:^|\n)\s*[-–—|•]+\s*", "\n", s)
        s = re.sub(r"\n{3,}", "\n\n", s)
        return s.strip(" \t-–—|•,،")

    return _map_outside_markup(text, work).strip()


def _drop_english_clauses(text: str) -> str:
    """Remove clauses that are still English promo copy. Keep codes and Arabic."""
    parts = re.split(r"(\n+)", text)
    kept = []
    for part in parts:
        if part.startswith("\n") or not part.strip():
            kept.append(part)
            continue
        clauses = re.split(r"\s*(?:\|\||\||;|•)\s*", part)
        clean = []
        for clause in clauses:
            piece = _strip_english_words(clause).strip(" \t-–—.,،")
            if not piece:
                continue
            if _english_words(piece) and not re.search(r"[\u0600-\u06FF]", piece):
                # A lone promo code (MEEM20) or a number is not a sentence.
                tokens = re.findall(r"[A-Za-z0-9]+", piece)
                if tokens and all(re.search(r"\d", t) or len(t) <= 2 for t in tokens):
                    clean.append(piece)
                continue
            clean.append(piece)
        if clean:
            kept.append(" — ".join(clean))
    return "".join(kept)


_EN_STOP = {
    "the", "and", "for", "with", "from", "this", "that", "only", "off", "get",
    "on", "over", "order", "orders", "valid", "until", "new", "users", "user",
    "min", "minimum", "spend", "cart", "value", "discount", "flat", "up", "to",
    "all", "items", "item", "products", "product", "code", "offer", "sale",
    "above", "below", "per", "each", "when", "your", "you", "are", "not",
    "applicable", "sitewide", "cashback", "cash", "back", "max", "maximum",
    "shipping", "delivery", "free", "full", "price", "priced", "old", "first",
    "app", "purchase", "limited", "time", "using", "use", "cannot", "combined",
    "works", "work", "does", "available", "now", "today", "shop", "store",
    "customers", "customer", "orders", "minimum", "required", "selected",
    "excludes", "excluded", "including", "include", "via", "through",
}


def _english_words(text: str) -> list[str]:
    words = []
    for token in re.findall(r"[A-Za-z][A-Za-z']*", text or ""):
        if len(token) >= 3:
            words.append(token)
    return words


def _strip_english_words(clause: str) -> str:
    """Drop leftover English function words inside an otherwise Arabic clause."""
    if not _english_words(clause):
        return clause

    def repl(m: re.Match) -> str:
        word = m.group(0)
        if word.lower() in _EN_STOP:
            return " "
        return word

    return re.sub(r"[A-Za-z][A-Za-z']*", repl, clause)


def has_english_leak(text: str) -> bool:
    """True when a condition still contains an English word (codes and URLs ignored)."""
    if not text:
        return False
    bare = _URL_RE.sub(" ", text)
    bare = re.sub(r"<[^>]+>", " ", bare)
    for token in re.findall(r"[A-Za-z][A-Za-z']*", bare):
        if len(token) >= 3 and token.lower() in _EN_STOP:
            return True
        if len(token) >= 4 and token.isalpha() and token.lower() not in _EN_STOP:
            # Brand-like tokens are allowed only when the clause also has Arabic.
            if not re.search(r"[\u0600-\u06FF]", bare):
                return True
    return False


def looks_like_offer(text: str) -> bool:
    if not text or has_english_leak(text):
        return False
    return bool(re.search(r"خصم|كاش باك|حد أدنى|حتى |ساري|للمستخدمين|يسري|شحن مجاني|توصيل مجاني", text))


def _map_outside_markup(text: str, fn) -> str:
    """Apply ``fn`` to text that is neither a URL nor an HTML tag."""
    pieces = re.split(r"(<[^>]+>)", text)
    out = []
    for piece in pieces:
        if piece.startswith("<") and piece.endswith(">"):
            out.append(piece)
            continue
        pos = 0
        for m in _URL_RE.finditer(piece):
            out.append(fn(piece[pos:m.start()]))
            out.append(m.group(0))
            pos = m.end()
        out.append(fn(piece[pos:]))
    return "".join(out)


# ---------------------------------------------------------------------------
# Telegram HTML captions (sendPhoto hard limit is 1024)
# ---------------------------------------------------------------------------

def _html_stack(text: str) -> list[str]:
    stack: list[str] = []
    for m in _TAG_RE.finditer(text or ""):
        closing, name = m.group(1), m.group(2).lower()
        if name in _VOID_TAGS or m.group(0).rstrip().endswith("/>"):
            continue
        if closing:
            for i in range(len(stack) - 1, -1, -1):
                if stack[i] == name:
                    del stack[i:]
                    break
        else:
            stack.append(name)
    return stack


def close_html(text: str) -> str:
    """Drop a truncated tag at the end and append any missing closers."""
    raw = text or ""
    if "<" in raw and raw.rfind("<") > raw.rfind(">"):
        raw = raw[: raw.rfind("<")].rstrip()
    closers = "".join(f"</{name}>" for name in reversed(_html_stack(raw)))
    return raw + closers


def _line_protected(line: str) -> bool:
    low = line.lower()
    if "href=" in low or "<a " in low:
        return True
    if SAR_SIGN in line or "ر.س" in line or re.search(r"(?<![A-Za-z])SAR(?![A-Za-z])", line):
        return True
    if "السعر" in line or "بعد الخصم" in line:
        return True
    if "بدأت عروض" in line or "العروض مستمرة" in line or "اضغط هنا" in line:
        return True
    return False


def _safe_prefix(text: str, n: int) -> str:
    piece = text[:n]
    amp = piece.rfind("&")
    if amp != -1 and amp > piece.rfind(";"):
        piece = piece[:amp]
    return piece.rstrip()


def visible_len(text: str) -> int:
    """Length Telegram counts for a caption: tags and hidden href URLs excluded."""
    import html as _html
    return len(_html.unescape(re.sub(r"<[^>]+>", "", text or "")))


def fit_html_caption(text: str, limit: int = CAPTION_LIMIT) -> str:
    """Fit an HTML caption under ``limit`` without dropping price or link lines.

    Optional lines (hashtags, long specs) go first. A huge title is shortened.
    The result always has balanced tags.
    """
    raw = (text or "").replace("\r\n", "\n").strip()
    if not raw:
        return ""
    closed = close_html(raw)
    if visible_len(closed) <= limit:
        return closed

    lines = raw.split("\n")
    while True:
        closed = close_html("\n".join(lines).strip())
        if visible_len(closed) <= limit:
            return closed
        idx = None
        for i in range(len(lines) - 1, 0, -1):
            if lines[i].strip() and not _line_protected(lines[i]):
                idx = i
                break
        if idx is None:
            break
        del lines[idx]

    flex = [ln for ln in lines if ln.strip() and not _line_protected(ln)]
    prot = [ln for ln in lines if _line_protected(ln)]
    title = flex[0] if flex else ""
    prot_text = "\n".join(prot).strip()

    def assemble(title_line: str) -> str:
        parts = [p for p in (title_line.strip(), prot_text) if p]
        return close_html("\n".join(parts).strip())

    wrapped = re.match(r"^(\s*<(b|strong)>)(.*)(</\2>\s*)$", title, flags=re.I | re.S)
    if wrapped:
        open_t, inner, close_t = wrapped.group(1), wrapped.group(3), wrapped.group(4)
    else:
        open_t, inner, close_t = "", title, ""

    best = assemble("")
    lo, hi = 0, len(inner)
    while lo <= hi:
        mid = (lo + hi) // 2
        piece = _safe_prefix(inner, mid)
        if piece and mid < len(inner):
            piece += "…"
        candidate = assemble(f"{open_t}{piece}{close_t}" if piece else "")
        if visible_len(candidate) <= limit:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    if visible_len(best) <= limit and (_has_href(raw) is False or _has_href(best)):
        return best
    # Protected block itself is the whole caption (a very long link). Hard-cut
    # only after the price/link lines we could not shrink any other way.
    return _hard_fit(prot_text or raw, limit)


def _has_href(text: str) -> bool:
    return "href=" in (text or "").lower()


def _hard_fit(text: str, limit: int) -> str:
    raw = text or ""
    for budget in range(len(raw), -1, -1):
        cut = _safe_prefix(raw, budget)
        if "<" in cut and cut.rfind("<") > cut.rfind(">"):
            cut = cut[: cut.rfind("<")].rstrip()
        closed = close_html(cut)
        if visible_len(closed) <= limit:
            return closed
    return ""


# ---------------------------------------------------------------------------
# Active campaign mention (text only; never an image)
# ---------------------------------------------------------------------------

def _parse_dt(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=RIYADH)
    return dt


def campaign_source(row: dict) -> str:
    source = str((row or {}).get("source") or (row or {}).get("platform") or "amazon").strip().lower()
    if source in ("ali", "ali_express", "ali-express"):
        return "aliexpress"
    if source not in ("amazon", "aliexpress"):
        return "amazon"
    return source


def campaign_live(row: dict, now: datetime | None = None) -> bool:
    now = now or datetime.now(RIYADH)
    start = _parse_dt(str(row.get("starts_at") or row.get("start") or ""))
    end = _parse_dt(str(row.get("ends_at") or row.get("end") or ""))
    if start and now < start:
        return False
    if end and now >= end:
        return False
    return True


def load_active_campaigns(path: Path | None = None) -> list[dict]:
    """Read active_campaigns.json. Missing file → no mention, not an error."""
    candidates: list[Path] = []
    if path is not None:
        candidates.append(Path(path))
    env = os.environ.get("TELEGRAM_STATE_DIR")
    if env:
        candidates.append(Path(env) / "active_campaigns.json")
    else:
        candidates.append(Path("/workspace/telegram/active_campaigns.json"))
    candidates.append(Path(__file__).resolve().parent / "telegram" / "active_campaigns.json")
    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
            import json
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict):
            rows = data.get("campaigns") or ([data] if data.get("event_id") else [])
        else:
            rows = []
        return [r for r in rows if isinstance(r, dict)]
    return []


def _cut_words(text: str, limit: int = 200) -> str:
    """Trim to limit chars on a word boundary (never mid-word), adding … when cut."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ،,:—-–") + "…"


def campaign_label(row: dict) -> str:
    title = str(row.get("title") or row.get("name") or "").strip()
    if not title:
        plain = re.sub(r"<[^>]+>", " ", str(row.get("caption") or "").split("\n")[0])
        plain = re.sub(r"https?://\S+", " ", html.unescape(plain))
        plain = re.sub(r"\s+", " ", plain).strip()
        title = plain
    translated = arabize_conditions(title) if title else ""
    translated = re.sub(r"\s+", " ", translated).strip(" :")
    if translated and not has_english_leak(translated):
        return _cut_words(translated)
    if title and re.search(r"[\u0600-\u06FF]", title) and not has_english_leak(title):
        return _cut_words(replace_currency(title))
    return ""


def sale_mention(source: str, campaigns: list[dict] | None = None, now: datetime | None = None) -> str:
    """Short Arabic line for a live campaign of this store. No URL, no image."""
    source = "aliexpress" if source in ("ali", "aliexpress") else "amazon"
    store = "علي إكسبرس" if source == "aliexpress" else "أمازون"
    rows = campaigns if campaigns is not None else load_active_campaigns()
    now = now or datetime.now(RIYADH)
    for row in rows:
        if campaign_source(row) != source or not campaign_live(row, now):
            continue
        title = campaign_label(row).lstrip("🔥 ").strip()
        if title and store not in title:
            return f"🔥 عروض {store} مستمرة: {title}"
        if title:
            return f"🔥 العروض مستمرة: {title}"
        return f"🔥 عروض {store} مستمرة"
    return ""


# ---------------------------------------------------------------------------
# X / Threads product posts (one external URL, no t.me, bio CTA)
# ---------------------------------------------------------------------------

_HOOKS = [
    "لا يفوتكم هذا العرض",
    "لقيته لكم بسعر حلو",
    "شوفوا الفرق بالسعر",
    "عرض يستاهل توقفون عنده",
    "هذا اللي كنت أدور له",
    "سعره اليوم غير",
    "صفقة واضحة بدون لف",
    "قبل لا يخلص، شوفوا السعر",
    "لقيت لكم خيار أوفر",
    "العرض هذا يستاهل",
]

_BIO_CTAS = [
    "العروض أول بأول في البايو",
    "كوبونات وعروض زيادة بتلقونها في البايو",
    "تابعوا العروض من البايو",
    "المزيد من العروض موجود في البايو",
    "لا يفوتكم اللي في البايو",
    "القناة والعروض في البايو",
]

_LINK_LABELS = {
    "amazon": "للطلب من أمازون:",
    "aliexpress": "للطلب من علي إكسبرس:",
}

_BENEFITS = [
    (("سماعة", "ايربود", "ايربودز", "headphone", "earbud", "earbuds"),
     "تبي سماعة ترتاح فيها؟", "صوت واضح وخفيفة للدوام والمشاوير."),
    (("جوال", "هاتف", "ايفون", "جالكسي", "phone", "smartphone"),
     "تدور جوال يمشي معك اليوم؟", "شاشة واضحة وبطارية تكفي الاستخدام اليومي."),
    (("لابتوب", "كمبيوتر", "حاسوب", "laptop", "notebook"),
     "محتاج جهاز للشغل والدراسة؟", "خفيف للتنقل ويغطي الاستخدام اليومي."),
    (("ساعة", "watch", "smartwatch"),
     "تبي ساعة عملية على اليد؟", "متابعة النشاط والتنبيهات بدون تعقيد."),
    (("مكنسة", "vacuum"),
     "تبي تنظيف أسهل بالبيت؟", "توفر الوقت على الأرضيات والسجاد."),
    (("حذاء", "جزمة", "shoe", "shoes", "sneaker"),
     "تبي حذاء مريح للدوام؟", "خامة عملية وتمشي مع المشاوير."),
    (("عطر", "perfume", "fragrance"),
     "تدورون ريحة تثبت؟", "مناسبة للدوام والخروج."),
    (("قهوة", "coffee"),
     "تبي قهوتكم بالبيت أسهل؟", "تجهيز سريع بدون ما تطلعون."),
    (("تلفزيون", "تلفاز", "television", "tv"),
     "تبي شاشة أوضح للبيت؟", "مناسبة للأفلام والمباريات."),
    (("شاحن", "كيبل", "باور", "charger", "cable", "power bank"),
     "جوالكم يخلص بدري؟", "شحن عملي تاخذونه معكم."),
    (("قلاية", "هوائية", "air fryer"),
     "تبي قلي أخف بالبيت؟", "تجهيز أكل سريع بزيت أقل."),
    (("حقيبة", "شنطة", "bag", "backpack"),
     "تدورون حقيبة تمشي معكم؟", "تتسع للدوام والمشاوير."),
    (("لعبة", "العاب", "toy", "game"),
     "تدورون هدية تعجبهم؟", "مناسبة للعب بالبيت."),
    (("كاميرا", "camera"),
     "تبي تصوير أوضح؟", "مناسبة للبيت والسفر."),
    (("عناية", "مرطب", "شعر", "skincare", "moisturizer"),
     "تدورون عناية تستخدمونها كل يوم؟", "خطوة بسيطة بالروتين."),
]


def _fold(text: str) -> str:
    s = (text or "").casefold()
    return s.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي"}))


def _benefit_for(blob: str) -> tuple[str, str]:
    folded = _fold(blob)
    for keys, question, benefit in _BENEFITS:
        if any(_fold(k) in folded for k in keys):
            return question, benefit
    return "تدورون هذا المنتج بسعر أوضح؟", "مناسب للاستخدام اليومي وسهل الطلب."


def _short_name(name: str, words: int) -> str:
    parts = [p for p in re.split(r"\s+", (name or "").strip()) if p]
    if not parts:
        return ""
    out = " ".join(parts[:words])
    if len(parts) > words:
        out = out.rstrip("،,") 
    return out


def _spec_clause(specs: str, name: str) -> str:
    if not specs:
        return ""
    name_fold = _fold(name or "")
    for part in re.split(r"[|،,;/]", specs):
        piece = re.sub(r"\s+", " ", part).strip(" -–—")
        if not (8 <= len(piece) <= 80):
            continue
        if not re.search(r"\d", piece) or not re.search(r"[\u0600-\u06FF]", piece):
            continue
        if _fold(piece) in name_fold:
            continue
        return piece
    return ""


def shopper_paragraph(name: str, category: str = "", specs: str = "", long: bool = False) -> str:
    """Question first, then a practical benefit built only from title/category/specs."""
    blob = " ".join(x for x in (name, category, specs) if x)
    question, benefit = _benefit_for(blob)
    name_bit = _short_name(name, 12 if long else 6)
    sentence = " ".join(p for p in (question, name_bit, benefit) if p)
    sentence = re.sub(r"\s+", " ", sentence).strip()
    if long:
        spec = _spec_clause(specs or "", name or "")
        if spec and spec not in sentence:
            sentence = f"{sentence} {spec}"
    if not sentence.endswith((".", "؟", "!", "🔥")):
        sentence += "."
    return sentence


def price_line(price, was_price=None) -> str:
    current = format_amount(price, isolate=False)
    if not current:
        return ""
    previous = format_amount(was_price, isolate=False)
    try:
        discounted = previous and float(was_price) > float(price)
    except (TypeError, ValueError):
        discounted = False
    if discounted:
        return f"وبدل {previous}، الحين بـ {current} بس 🔥"
    return f"الحين بـ {current} بس 🔥"


def promo_code_line(code: str = "", note: str = "", until: str = "") -> str:
    code = (code or "").strip()
    if not code:
        return ""
    note_ar = arabize_conditions(note or "")
    note_ar = _URL_RE.sub("", note_ar).strip(" -–—")
    until_ar = ""
    if until and str(until).lower() not in ("none", "null"):
        until_ar = arabize_conditions(f"Valid until {until}") if re.search(r"[A-Za-z]", str(until)) else f"ساري حتى {until}"
        if until_ar and not until_ar.startswith("ساري"):
            until_ar = f"ساري حتى {until_ar}"
    bits = [f"كود {code}"]
    if note_ar and code not in note_ar:
        bits.append(note_ar)
    elif note_ar:
        bits = [note_ar if note_ar.startswith("كود") else f"كود {code}: {note_ar}"]
        if until_ar:
            bits.append(until_ar)
        return " — ".join(bits)
    if until_ar:
        bits.append(until_ar)
    if len(bits) == 1:
        return bits[0]
    return bits[0] + ": " + " — ".join(bits[1:])


def social_len(text: str) -> int:
    """X weighted length: each URL counts as 23, the riyal sign counts as 2."""
    urls = re.findall(r"https?://\S+", text or "")
    rest = re.sub(r"https?://\S+", "", text or "")
    n = URL_WEIGHT * len(urls)
    for ch in rest:
        cp = ord(ch)
        if cp <= 0x10FF or 0x2000 <= cp <= 0x200D or 0x2010 <= cp <= 0x201F or 0x2032 <= cp <= 0x2037:
            n += 1
        elif cp == 0xFE0F:
            continue
        else:
            n += 2
    return n


def _chooser(seed):
    if seed is None:
        return random.choice
    return random.Random(str(seed)).choice


def _strip_urls(text: str) -> str:
    return re.sub(r"\s{2,}", " ", _URL_RE.sub("", text or "")).strip()


def build_social_product(
    *,
    store: str,
    title: str,
    url: str,
    price=None,
    was_price=None,
    promo_code: str = "",
    promo_note: str = "",
    promo_until: str = "",
    category: str = "",
    specs: str = "",
    destination: str = "x",
    seed=None,
) -> str:
    """X (280 weighted) or Threads (500 chars). Exactly one external URL, no t.me."""
    store_key = "aliexpress" if store in ("ali", "aliexpress") else "amazon"
    destination = "threads" if destination == "threads" else "x"
    limit = THREADS_LIMIT if destination == "threads" else X_LIMIT
    choose = _chooser(seed if seed is not None else hashlib.sha256((title or url or "").encode()).hexdigest()[:12])
    hook = _strip_urls(choose(_HOOKS))
    cta = _strip_urls(choose(_BIO_CTAS))
    label = _LINK_LABELS[store_key]
    link = (url or "").strip()
    prices = price_line(price, was_price)
    code_line = _strip_urls(promo_code_line(promo_code, promo_note, promo_until))
    long_blurb = _strip_urls(shopper_paragraph(title, category, specs, long=True))
    short_blurb = _strip_urls(shopper_paragraph(title, category, specs, long=False))
    question = short_blurb.split("؟", 1)[0] + "؟ " if "؟" in short_blurb else short_blurb
    blurbs = [long_blurb, short_blurb, question.strip()]
    code_variants = [code_line, f"كود {promo_code.strip()}" if promo_code else "", ""]

    def measure(body: str) -> int:
        return len(body) if destination == "threads" else social_len(body)

    best = ""
    for blurb in blurbs:
        for code in code_variants:
            parts = [hook, "", prices, "", label, link, "", blurb]
            if code:
                parts.extend(["", code])
            parts.extend(["", cta])
            body = "\n".join(parts)
            body = re.sub(r"\n{3,}", "\n\n", body).strip()
            if "t.me/" in body or "telegram.me/" in body:
                continue
            urls = re.findall(r"https?://\S+", body)
            if urls != [link] or not link:
                continue
            if measure(body) <= limit:
                return body
            best = body
    # Last resort: drop the paragraph down to the question and drop the code note.
    tiny = "\n".join(p for p in (hook, "", prices, "", label, link, "", question.strip(), "", cta) if p is not None)
    tiny = re.sub(r"\n{3,}", "\n\n", tiny).strip()
    if measure(tiny) <= limit and re.findall(r"https?://\S+", tiny) == [link]:
        return tiny
    if best and measure(best) <= limit:
        return best
    return tiny


# ---------------------------------------------------------------------------
# AliExpress / product image → Telegram-safe JPEG
# ---------------------------------------------------------------------------

def clean_image_url(url: str) -> str:
    raw = (url or "").strip()
    if raw.startswith("//"):
        raw = "https:" + raw
    if raw.startswith("http://"):
        raw = "https://" + raw[len("http://"):]
    if raw.startswith("https://"):
        return raw
    return ""


def collect_image_urls(raw: dict) -> list[str]:
    """Primary image first, then fallback fields. HTTPS only, de-duplicated."""
    found: list[str] = []

    def add(value) -> None:
        if isinstance(value, str):
            url = clean_image_url(value)
            if url and url not in found:
                found.append(url)
        elif isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str):
                    add(item)
                elif isinstance(item, dict):
                    add(item.get("url") or item.get("image_url") or item.get("src") or "")

    if not isinstance(raw, dict):
        return found
    for key in ("image_url", "product_main_image_url", "product_image", "main_image", "image"):
        add(raw.get(key))
    for key in ("image_urls", "images", "product_small_image_urls", "product_images"):
        add(raw.get(key))
    return found


def image_request(url: str) -> urllib.request.Request:
    return urllib.request.Request(
        url,
        headers={
            "User-Agent": BROWSER_UA,
            "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5",
            "Accept-Language": "ar-SA,ar;q=0.9,en;q=0.8",
            "Referer": "https://www.aliexpress.com/",
        },
    )


def bytes_to_jpeg(data: bytes, dest: Path, max_side: int = 1280, max_bytes: int = 4_500_000) -> bool:
    """Convert PNG/WebP/GIF/JPEG bytes into a Telegram-sized JPEG. False if unreadable."""
    if not data or len(data) < 24:
        return False
    from PIL import Image

    try:
        im = Image.open(BytesIO(data))
        im.load()
    except Exception:
        return False
    if im.mode == "P":
        im = im.convert("RGBA")
    if im.mode in ("RGBA", "LA"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        alpha = im.getchannel("A")
        bg.paste(im.convert("RGB"), mask=alpha)
        im = bg
    else:
        im = im.convert("RGB")
    im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    if im.width < 1 or im.height < 1:
        return False
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    quality = 85
    payload = b""
    while quality >= 40:
        buf = BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=True)
        payload = buf.getvalue()
        if len(payload) <= max_bytes:
            break
        quality -= 15
    if not payload.startswith(b"\xff\xd8"):
        return False
    dest.write_bytes(payload)
    return dest.is_file() and dest.stat().st_size > 0


def save_telegram_jpeg(urls, dest: Path, opener=None) -> str | None:
    """Download the first URL that becomes a JPEG. ``opener`` defaults to urlopen.

    Tries every candidate (primary, then fallbacks). A failure on one URL does
    not stop the next. Returns the destination path, or None.
    """
    dest = Path(dest)
    open_url = opener or urllib.request.urlopen
    seen = []
    for url in urls or []:
        clean = clean_image_url(url) if isinstance(url, str) else ""
        if not clean or clean in seen:
            continue
        seen.append(clean)
        try:
            with open_url(image_request(clean), timeout=25) as resp:
                data = resp.read(8_000_000)
        except Exception:
            continue
        if bytes_to_jpeg(data, dest):
            return str(dest)
    return None
