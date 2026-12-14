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


def _amazon_link_problems(text: str) -> list:
    """Owner rule: every Amazon link must be the Arabic amazon.sa page with tag=pmme06-21."""
    here = os.path.dirname(os.path.abspath(__file__))
    for d in (os.environ.get("AMAZON_CODE_DIR"), os.path.join(here, "..", "amazon-deals"), "/workspace/amazon-deals"):
        if d and os.path.isfile(os.path.join(d, "amazon_links.py")):
            sys.path.insert(0, os.path.abspath(d))
            break
    try:
        import amazon_links
        return amazon_links.text_problems(text)
    except ImportError:
        bad = []
        for u in re.findall(r"https?://[^\s\"'<>]*(?:amazon\.|amzn\.|a\.co/)[^\s\"'<>]*", text or ""):
            if not (u.startswith("https://www.amazon.sa/") and "/-/" not in u and re.search(r"[?&]tag=pmme06-21(?:&|$)", u)):
                bad.append(u)
        return bad



def _photo_filename_type(path: str) -> tuple[str, str]:
    """Filename + Content-Type from magic bytes, else extension, else octet-stream."""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        head = b""
    if head.startswith(b"\xff\xd8"):
        return "img.jpg", "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "img.png", "image/png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "img.gif", "image/gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "img.webp", "image/webp"
    ext = os.path.splitext(path)[1].lower()
    return {
        ".jpg": ("img.jpg", "image/jpeg"),
        ".jpeg": ("img.jpg", "image/jpeg"),
        ".png": ("img.png", "image/png"),
        ".webp": ("img.webp", "image/webp"),
        ".gif": ("img.gif", "image/gif"),
    }.get(ext, ("image.bin", "application/octet-stream"))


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
    # Owner rule 2026-12-14: banned suggestive phrases (e.g. «كبير وطويل») -> «بحجم ممتاز للاستخدام».
    # List lives in ProMore_Project/social; if unavailable, use the built-in list. Never blocks sending.
    try:
        _social = "/home/talal/ProMore_Project/social"
        if _social not in sys.path:
            sys.path.insert(0, _social)
        try:
            import phrase_filter
            text = phrase_filter.clean(text)
        except ImportError:
            for _p in ("كبير وطويل", "كبير و طويل", "طويل وكبير", "طويل وعريض", "طويل و عريض", "XXL طويل"):
                text = re.sub(r"\s+".join(re.escape(w) for w in _p.split()), "بحجم ممتاز للاستخدام", text, flags=re.IGNORECASE)
    except Exception:
        pass
    import utm
    text = utm.tag_promore_links(text)
    bad_links = _amazon_link_problems(text)
    if bad_links:
        print(json.dumps({"ok": False, "error": "refused: Amazon link not Arabic amazon.sa + tag: " + " | ".join(bad_links)}, ensure_ascii=False))
        return 1
    if not os.environ.get("TG_BOT_TOKEN"):
        print(json.dumps({"ok": False, "error": "TG_BOT_TOKEN missing"}))
        return 1
    tok = os.environ["TG_BOT_TOKEN"]
    chat = "@promoredotme"
    # Token is required in the Bot API path; never log this URL.
    base = f"https://api.telegram.org/bot{tok}/"

    try:
        # sendPhoto captions are capped at 1024. Fit the HTML instead of dropping the photo.
        if a.photo:
            root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
            if root not in sys.path:
                sys.path.insert(0, root)
            import promo_ar
            if promo_ar.visible_len(text) > 1024:
                text = promo_ar.fit_html_caption(text, 1024)
        if a.photo:
            b = uuid.uuid4().hex
            fname, ctype = _photo_filename_type(a.photo)
            parts = []
            fields = [("chat_id", chat), ("caption", text)]
            if a.html:
                fields.append(("parse_mode", "HTML"))
            for k, v in fields:
                parts.append(
                    f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
                )
            parts.append(
                f"--{b}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"{fname}\"\r\n"
                f"Content-Type: {ctype}\r\n\r\n".encode()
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
