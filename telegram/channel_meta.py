#!/usr/bin/env python3
"""Update @promoredotme title, description, or the pinned welcome message.

  --apply-profile   set title + description + edit pinned welcome (id 1725)
  --refresh-pin     weekly refresh of the pinned welcome (edit + re-pin, silent)

Does not change anything without one of those flags. Never prints the bot token.
--refresh-pin is once per day via once_a_day.json on tg-state.
"""
from __future__ import annotations

import argparse
import re
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import once_a_day
import utm

DIR = Path(__file__).resolve().parent
ENV_FILE = DIR / ".env"
LOG = DIR / "hourly.log"
CHAT = "@promoredotme"
PIN_ID = 1725
RIYADH = timezone(timedelta(hours=3))

OLD_TITLE = "ProMore | عروض أمازون السعودية وكوبونات خصم"
NEW_TITLE = "ProMore | عروض وكوبونات خصم السعودية"

DESCRIPTION = (
    "كوبونات خصم وعروض أمازون السعودية. عروض مستمرة 🔥\n"
    "أكواد خصم: نون، نمشي، فوغا كلوسيت، إتش آند إم والمزيد.\n"
    "Amazon.sa deals, coupons, كود خصم، عروض اليوم.\n"
    "صفحتنا: ProMore.me\n"
    "روابط أمازون بعمولة"
)

WELCOME_HTML = (
    "مرحبًا بكم في قناة <b>ProMore</b> 👋\n"
    "\n"
    "عروض وكوبونات خصم لأشهر المتاجر في السعودية "
    "(نون، نمشي، فوغا كلوزت، إتش آند إم والمزيد).\n"
    "\n"
    "⚡ <b>عروض مستمرة</b> طوال اليوم.\n"
    "\n"
    "• صفحة الكوبونات:\n"
    "https://www.promore.me/p/discount-codes.html\n"
    "\n"
    "• حسابنا على إكس:\n"
    "https://x.com/ProMore_Me\n"
    "\n"
    "ثبّتوا القناة ليصلكم كل عرض جديد."
)


def now_riyadh() -> datetime:
    return datetime.now(RIYADH)


def load_dotenv() -> None:
    if os.environ.get("TG_BOT_TOKEN"):
        return
    if not ENV_FILE.is_file():
        return
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("TG_BOT_TOKEN="):
            os.environ["TG_BOT_TOKEN"] = line.split("=", 1)[1].strip().strip("'").strip('"')
            return


def log(msg: str) -> None:
    stamp = now_riyadh().strftime("%Y-%m-%d %H:%M:%S %z")
    line = f"{stamp} channel_meta: {msg}"
    try:
        LOG.open("a", encoding="utf-8").write(line + "\n")
    except OSError:
        pass
    if sys.stderr.isatty():
        print(line, file=sys.stderr, flush=True)


def _redact(text: str) -> str:
    s = str(text)
    tok = os.environ.get("TG_BOT_TOKEN") or ""
    if tok:
        s = s.replace(tok, "***")
    s = re.sub(r"bot[0-9]{6,}:[A-Za-z0-9_-]{20,}", "bot***", s)
    return s


def api(method: str, **kwargs):
    tok = os.environ["TG_BOT_TOKEN"]
    # Token is required in the Bot API path; never log this URL.
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{tok}/{method}",
        data=json.dumps(kwargs).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace") if exc.fp else ""
        desc = ""
        try:
            desc = (json.loads(body) or {}).get("description") or ""
        except json.JSONDecodeError:
            desc = body[:200]
        raise RuntimeError(_redact(f"HTTP {exc.code}: {desc}")) from None
    except Exception as exc:
        raise RuntimeError(_redact(f"{type(exc).__name__}: {exc}")) from None


def welcome_with_date() -> str:
    # Arabic-indic date in Riyadh, e.g. 29 نوفمبر 2026
    months = {
        1: "يناير", 2: "فبراير", 3: "مارس", 4: "أبريل", 5: "مايو", 6: "يونيو",
        7: "يوليو", 8: "أغسطس", 9: "سبتمبر", 10: "أكتوبر", 11: "نوفمبر", 12: "ديسمبر",
    }
    now = now_riyadh()
    stamp = f"{now.day} {months[now.month]} {now.year}"
    return utm.tag_promore_links(WELCOME_HTML) + f"\n\n<i>آخر تحديث: {stamp}</i>"


def apply_profile() -> dict:
    out = {}
    # Title
    r = api("setChatTitle", chat_id=CHAT, title=NEW_TITLE)
    out["title"] = {"ok": r.get("ok"), "old": OLD_TITLE, "new": NEW_TITLE}
    # Description
    if len(DESCRIPTION) > 255:
        raise SystemExit(f"description is {len(DESCRIPTION)} chars, max 255")
    r = api("setChatDescription", chat_id=CHAT, description=DESCRIPTION)
    out["description"] = {"ok": r.get("ok"), "len": len(DESCRIPTION)}
    # Pinned welcome
    r = api(
        "editMessageText",
        chat_id=CHAT,
        message_id=PIN_ID,
        text=welcome_with_date(),
        parse_mode="HTML",
        disable_web_page_preview=False,
    )
    out["welcome"] = {"ok": r.get("ok"), "message_id": PIN_ID}
    return out


def refresh_pin() -> dict:
    r = api(
        "editMessageText",
        chat_id=CHAT,
        message_id=PIN_ID,
        text=welcome_with_date(),
        parse_mode="HTML",
    )
    out = {"edit": {"ok": r.get("ok"), "message_id": PIN_ID}}
    # Re-pin silently so it stays at the top after a week of new posts.
    r = api(
        "pinChatMessage",
        chat_id=CHAT,
        message_id=PIN_ID,
        disable_notification=True,
    )
    out["pin"] = {"ok": r.get("ok")}
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply-profile", action="store_true")
    parser.add_argument("--refresh-pin", action="store_true")
    parser.add_argument("--print-only", action="store_true", help="Show title/description/welcome, do not call the API")
    args = parser.parse_args(argv)
    if args.print_only:
        print(json.dumps({
            "old_title": OLD_TITLE,
            "new_title": NEW_TITLE,
            "title_len": len(NEW_TITLE),
            "description": DESCRIPTION,
            "description_len": len(DESCRIPTION),
            "welcome": welcome_with_date(),
        }, ensure_ascii=False, indent=2))
        return 0
    if not args.apply_profile and not args.refresh_pin:
        parser.print_help()
        return 2
    load_dotenv()
    if not os.environ.get("TG_BOT_TOKEN"):
        log("error: TG_BOT_TOKEN missing")
        return 1
    try:
        if args.apply_profile:
            result = apply_profile()
            log(f"applied profile {json.dumps(result, ensure_ascii=False)}")
        else:
            with once_a_day.DayLock("pin") as lock:
                prior = lock.already_done()
                if prior:
                    log(f"skip: already refreshed today ts={prior.get('ts')}")
                    result = {"ok": True, "skip": "already refreshed today", "ts": prior.get("ts")}
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                    return 0
                result = refresh_pin()
                lock.mark({"message_id": PIN_ID})
                log(f"refreshed pin {json.dumps(result, ensure_ascii=False)}")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        log(f"error: {_redact(exc)}")
        print(json.dumps({"ok": False, "error": _redact(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
