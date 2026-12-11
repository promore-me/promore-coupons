#!/usr/bin/env python3
"""Append one short line to team-log.md after a successful Telegram post.

On GitHub Actions the file lives at the root of the tg-state branch.
Never logs tokens or secrets.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

RIYADH = timezone(timedelta(hours=3))
CHANNEL = "promoredotme"


def now_riyadh() -> datetime:
    return datetime.now(RIYADH)


def team_log_path() -> Path:
    explicit = os.environ.get("TG_TEAM_LOG")
    if explicit:
        return Path(explicit)
    root = os.environ.get("TG_STATE_ROOT")
    if root:
        return Path(root) / "team-log.md"
    state_dir = Path(os.environ.get("TELEGRAM_STATE_DIR", "/workspace/telegram")).resolve()
    parent = state_dir.parent
    if state_dir.name == "telegram" and (parent / ".git").is_dir():
        return parent / "team-log.md"
    return state_dir / "team-log.md"


def log_type(kind: str, item: dict | None = None) -> str:
    item = item or {}
    if kind == "coupon":
        store = item.get("store_key") or item.get("store") or "متجر"
        return f"كوبون+{store}"
    if kind == "aliexpress":
        return "علي+منتج"
    if kind == "event":
        source = "علي" if item.get("source") == "aliexpress" else "أمازون"
        role = "تذكير" if item.get("role") == "reminder" else "حملة"
        return f"{role}+{source}"
    return "أمازون"


def post_link(message_id) -> str:
    return f"https://t.me/{CHANNEL}/{message_id}"


def format_line(kind: str, message_id, item: dict | None = None, date: str | None = None) -> str:
    day = date or now_riyadh().strftime("%Y-%m-%d")
    return f"{day} | telegram | {log_type(kind, item)} | {post_link(message_id)}"


def append_post(kind: str, message_id, item: dict | None = None) -> Path | None:
    """Append a line if this post is not already logged. Returns the log path."""
    if not message_id:
        return None
    path = team_log_path()
    line = format_line(kind, message_id, item)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = ""
    if path.is_file():
        existing = path.read_text(encoding="utf-8")
        if line in existing.splitlines():
            return path
    with path.open("a", encoding="utf-8") as fh:
        if existing and not existing.endswith("\n"):
            fh.write("\n")
        fh.write(line + "\n")
    return path


def union_text(a: str, b: str) -> str:
    """Merge two team-log files, keeping first occurrence of each line."""
    seen: set[str] = set()
    out: list[str] = []
    for src in (a or "", b or ""):
        for raw in src.splitlines():
            s = raw.rstrip()
            if not s or s in seen:
                continue
            seen.add(s)
            out.append(s)
    return ("\n".join(out) + "\n") if out else ""
