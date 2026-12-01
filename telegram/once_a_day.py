#!/usr/bin/env python3
"""Once-per-day guard for Telegram jobs, stored in TELEGRAM_STATE_DIR (tg-state).

Whichever process (Actions oneshot or the long-running runner) finishes first
writes today's record; the second acquires the same lock and skips.
"""
from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE_DIR = Path(os.environ.get("TELEGRAM_STATE_DIR", "/workspace/telegram")).resolve()
GUARD_PATH = STATE_DIR / "once_a_day.json"
LOCK_PATH = STATE_DIR / "once_a_day.lock"
RIYADH = timezone(timedelta(hours=3))
KEEP_DAYS = 60


def today_key(now: datetime | None = None) -> str:
    return (now or datetime.now(RIYADH)).strftime("%Y-%m-%d")


def _load() -> dict:
    if not GUARD_PATH.is_file():
        return {}
    try:
        data = json.loads(GUARD_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save(data: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = GUARD_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(GUARD_PATH)


class DayLock:
    """Exclusive lock around check + work + mark for one kind (e.g. digest, pin)."""

    def __init__(self, kind: str):
        self.kind = kind
        self._fh = None

    def __enter__(self) -> "DayLock":
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._fh = open(LOCK_PATH, "a+", encoding="utf-8")
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._fh.close()
                self._fh = None

    def already_done(self) -> dict | None:
        rec = ((_load().get(self.kind) or {}).get(today_key()) or {})
        if rec.get("ok"):
            return rec
        return None

    def mark(self, extra: dict | None = None) -> None:
        data = _load()
        kind = data.setdefault(self.kind, {})
        rec = {"ok": True, "ts": datetime.now(RIYADH).isoformat(timespec="seconds")}
        if extra:
            rec.update(extra)
        kind[today_key()] = rec
        cutoff = (datetime.now(RIYADH) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
        for k in list(kind):
            if k < cutoff:
                kind.pop(k, None)
        _save(data)
