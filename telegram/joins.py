#!/usr/bin/env python3
"""Count @promoredotme joins/leaves by invite-link name (join-source tracking).

Reads chat_member updates via getUpdates (allowed_updates=["chat_member"]) and
stores COUNTS ONLY in $TELEGRAM_STATE_DIR/joins.json (no user ids or names,
because the state branch is public). Joins through the public @username or
Telegram search have no invite link and are counted as "username/search".

Safe to call every slot; never prints the bot token. Exit 0 on API errors.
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

STATE_DIR = Path(os.environ.get("TELEGRAM_STATE_DIR", "/workspace/telegram")).resolve()
PATH = STATE_DIR / "joins.json"
CHAT_ID = -1001123125395
RIYADH = timezone(timedelta(hours=3))
MEMBER = {"member", "administrator", "creator", "restricted"}


def _redact(s) -> str:
    s = str(s)
    tok = os.environ.get("TG_BOT_TOKEN") or ""
    if tok:
        s = s.replace(tok, "***")
    return re.sub(r"bot[0-9]{6,}:[A-Za-z0-9_-]{20,}", "bot***", s)


def load_token() -> str:
    tok = os.environ.get("TG_BOT_TOKEN") or ""
    if tok:
        return tok
    for p in (STATE_DIR / ".env", Path("/workspace/telegram/.env")):
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.startswith("TG_BOT_TOKEN="):
                    return line.split("=", 1)[1].strip().strip("'\"")
    return ""


def api(tok: str, method: str, params: dict) -> dict:
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/{method}", data, timeout=30) as r:
        return json.load(r)


def is_member(cm: dict) -> bool:
    st = cm.get("status")
    if st == "restricted":
        return bool(cm.get("is_member"))
    return st in MEMBER


def main() -> int:
    tok = load_token()
    if not tok:
        print("joins: TG_BOT_TOKEN missing", file=sys.stderr)
        return 0
    try:
        state = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        state = {}
    state.setdefault("offset", 0)
    days = state.setdefault("days", {})
    changed = False
    try:
        for _ in range(10):
            r = api(tok, "getUpdates", {
                "offset": state["offset"], "limit": 100, "timeout": 0,
                "allowed_updates": json.dumps(["chat_member"]),
            })
            ups = r.get("result") or []
            if not ups:
                break
            for u in ups:
                state["offset"] = max(state["offset"], int(u["update_id"]) + 1)
                changed = True
                cmu = u.get("chat_member")
                if not cmu or (cmu.get("chat") or {}).get("id") != CHAT_ID:
                    continue
                old_in = is_member(cmu.get("old_chat_member") or {})
                new_in = is_member(cmu.get("new_chat_member") or {})
                day = datetime.fromtimestamp(int(cmu.get("date") or 0), RIYADH).strftime("%Y-%m-%d")
                d = days.setdefault(day, {"joined": {}, "left": 0})
                if not old_in and new_in:
                    link = cmu.get("invite_link") or {}
                    if link.get("name"):
                        src = link["name"]
                    elif link:
                        src = "unnamed-link"
                    elif cmu.get("via_chat_folder_invite_link"):
                        src = "folder"
                    elif cmu.get("via_join_request"):
                        src = "join-request"
                    else:
                        src = "username/search"
                    d["joined"][src] = d["joined"].get(src, 0) + 1
                elif old_in and not new_in:
                    d["left"] = d.get("left", 0) + 1
        today = datetime.now(RIYADH).strftime("%Y-%m-%d")
        if (state.get("members") or {}).get("date") != today:
            c = api(tok, "getChatMemberCount", {"chat_id": CHAT_ID})
            if c.get("ok"):
                hist = state.setdefault("member_count", {})
                hist[today] = c["result"]
                state["members"] = {"date": today, "count": c["result"]}
                changed = True
    except Exception as exc:  # network or API error: keep going next slot
        print(f"joins: {_redact(exc)}", file=sys.stderr)
    if changed:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(PATH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
