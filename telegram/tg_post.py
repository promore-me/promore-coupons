#!/usr/bin/env python3
"""Post to Telegram channel @promoredotme.

Usage:
  tg_post.py --text "..." [--photo path] [--html]
  tg_post.py --text-json file [--photo path] [--html]

Never prints the bot token or request URLs (the token lives in the path).
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid


def _redact(text: str) -> str:
    s = str(text)
    tok = os.environ.get("TG_BOT_TOKEN") or ""
    if tok:
        s = s.replace(tok, "***")
    s = re.sub(r"bot[0-9]{6,}:[A-Za-z0-9_-]{20,}", "bot***", s)
    return s


def _call(req, timeout=60):
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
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


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--text")
    p.add_argument("--text-json")
    p.add_argument("--photo")
    p.add_argument("--html", action="store_true", help="Send with parse_mode=HTML")
    a = p.parse_args()
    if not a.text and not a.text_json:
        print(json.dumps({"ok": False, "error": "missing --text or --text-json"}))
        return 1
    text = a.text if a.text else json.load(open(a.text_json, encoding="utf-8"))["text"]
    if not os.environ.get("TG_BOT_TOKEN"):
        print(json.dumps({"ok": False, "error": "TG_BOT_TOKEN missing"}))
        return 1
    tok = os.environ["TG_BOT_TOKEN"]
    chat = "@promoredotme"
    # Token is required in the Bot API path; never log this URL.
    base = f"https://api.telegram.org/bot{tok}/"

    try:
        if a.photo:
            b = uuid.uuid4().hex
            parts = []
            fields = [("chat_id", chat), ("caption", text[:1024])]
            if a.html:
                fields.append(("parse_mode", "HTML"))
            for k, v in fields:
                parts.append(
                    f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
                )
            parts.append(
                f"--{b}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"img.png\"\r\n"
                f"Content-Type: image/png\r\n\r\n".encode()
                + open(a.photo, "rb").read()
                + b"\r\n"
            )
            parts.append(f"--{b}--\r\n".encode())
            req = urllib.request.Request(
                base + "sendPhoto",
                data=b"".join(parts),
                headers={"Content-Type": f"multipart/form-data; boundary={b}"},
            )
        else:
            payload = {"chat_id": chat, "text": text}
            if a.html:
                payload["parse_mode"] = "HTML"
            req = urllib.request.Request(
                base + "sendMessage",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
            )
        r = _call(req)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": _redact(str(exc))}))
        return 1

    result = r.get("result") if isinstance(r.get("result"), dict) else {}
    print(json.dumps({"ok": r.get("ok"), "message_id": result.get("message_id")}))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
