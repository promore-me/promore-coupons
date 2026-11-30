#!/usr/bin/env python3
"""Post to Telegram channel @promoredotme.

Usage:
  tg_post.py --text "..." [--photo path] [--html]
  tg_post.py --text-json file [--photo path] [--html]
"""
import sys, os, json, argparse, urllib.request, uuid

p = argparse.ArgumentParser()
p.add_argument("--text")
p.add_argument("--text-json")
p.add_argument("--photo")
p.add_argument("--html", action="store_true", help="Send with parse_mode=HTML")
a = p.parse_args()
text = a.text if a.text else json.load(open(a.text_json))["text"]
tok = os.environ["TG_BOT_TOKEN"]
chat = "@promoredotme"
base = f"https://api.telegram.org/bot{tok}/"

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
r = json.load(urllib.request.urlopen(req))
print(json.dumps({"ok": r.get("ok"), "message_id": r.get("result", {}).get("message_id")}))
