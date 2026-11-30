#!/usr/bin/env python3
"""Once-a-day 'share the channel with a friend' post for @promoredotme.

Rotates short Arabic texts by day and adds a share button that opens
Telegram's share sheet with the tracked "share-post" invite link.
Called by runner.py between 19:00 and 21:29 Asia/Riyadh (once per day, ops.json).

  python3 share_post.py            # post
  python3 share_post.py --dry-run  # print only
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

CHAT = "@promoredotme"
SHARE_LINK = "https://t.me/+iBhdtij0IZs5NjM8"  # invite link named "share-post"
RIYADH = timezone(timedelta(hours=3))
SHARE_TEXT = "قناة عروض وكوبونات خصم السعودية، تنزل أول بأول 👇"
TEXTS = [
    "عندك أحد يحب العروض؟ 🛍️\nشاركه قناة <b>ProMore</b>، كوبونات خصم وعروض أمازون السعودية أول بأول.",
    "وفّر على أهلك وربعك 💸\nأرسل لهم القناة عشان يوصلهم كل كود خصم جديد.",
    "استفدت من عرض اليوم؟ 🤝\nشارك القناة مع شخص يستاهل يوفّر.",
    "قروب العائلة أو الدوام يحب الخصومات؟ 😄\nشاركهم القناة بضغطة زر.",
    "الكوبونات تنفع أكثر لما تنتشر 🎁\nأرسل القناة لصديق يتسوّق أونلاين.",
]


def load_token() -> str:
    tok = os.environ.get("TG_BOT_TOKEN") or ""
    if tok:
        return tok
    p = Path("/workspace/telegram/.env")
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.startswith("TG_BOT_TOKEN="):
                return line.split("=", 1)[1].strip().strip("'\"")
    return ""


def build() -> tuple[str, dict]:
    now = datetime.now(RIYADH)
    body = TEXTS[now.toordinal() % len(TEXTS)]
    text = f"{body}\n\nرابط القناة 👇\n{SHARE_LINK}"
    share_url = "https://t.me/share/url?" + urllib.parse.urlencode(
        {"url": SHARE_LINK, "text": SHARE_TEXT}, quote_via=urllib.parse.quote)
    markup = {"inline_keyboard": [[{"text": "📤 شارك القناة مع صديق", "url": share_url}]]}
    return text, markup


def main(argv: list[str]) -> int:
    text, markup = build()
    if "--dry-run" in argv:
        print(text)
        print(json.dumps(markup, ensure_ascii=False))
        return 0
    tok = load_token()
    if not tok:
        print(json.dumps({"ok": False, "error": "TG_BOT_TOKEN missing"}))
        return 1
    payload = {
        "chat_id": CHAT, "text": text, "parse_mode": "HTML",
        "reply_markup": markup, "disable_notification": True,
        "link_preview_options": {"is_disabled": True},
    }
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{tok}/sendMessage",
        data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.load(r)
    except Exception as exc:
        msg = re.sub(r"bot[0-9]{6,}:[A-Za-z0-9_-]{20,}", "bot***", str(exc)).replace(tok, "***")
        print(json.dumps({"ok": False, "error": msg}))
        return 1
    print(json.dumps({"ok": res.get("ok"), "message_id": (res.get("result") or {}).get("message_id")}))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
