#!/usr/bin/env python3
"""Peak-aware Telegram slot schedule (reads schedule.json next to this file).

  python3 schedule.py --table              compact table of every profile
  python3 schedule.py --counts             posts/day per day type
  python3 schedule.py --day 2026-12-04     list slots for that service day
  python3 schedule.py --next               next few slots from now
  python3 schedule.py --health [slots.json]  overdue check against the ledger
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("TG_SCHEDULE", Path(__file__).resolve().parent / "schedule.json"))
DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]  # date.weekday() order


def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def load_config(path: Path = CONFIG_PATH) -> dict:
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    validate(cfg)
    return cfg


def tz(cfg: dict) -> timezone:
    return timezone(timedelta(hours=cfg.get("utc_offset_hours", 3)))


def windows(cfg: dict, profile: str) -> list[tuple[int, int, int]]:
    return [(_hm(a), _hm(b), int(e)) for a, b, e in cfg["profiles"][profile]]


def validate(cfg: dict) -> None:
    gap = int(cfg.get("min_gap_minutes", 15))
    for key in DAY_KEYS:
        if cfg["days"].get(key) not in cfg["profiles"]:
            raise ValueError(f"schedule: day {key} has no profile")
    for name in cfg["profiles"]:
        prev_end = None
        for a, b, every in windows(cfg, name):
            if every < gap:
                raise ValueError(f"schedule: {name} window every {every} < min gap {gap}")
            if b <= a:
                raise ValueError(f"schedule: {name} window {a}-{b} empty")
            if prev_end is not None and a < prev_end:
                raise ValueError(f"schedule: {name} windows overlap")
            if a % gap or b % gap:
                raise ValueError(f"schedule: {name} window not on a {gap}-minute boundary")
            prev_end = b
    # Spill past midnight must not overlap the next day's first window.
    for i, key in enumerate(DAY_KEYS):
        nxt = DAY_KEYS[(i + 1) % 7]
        last_end = windows(cfg, cfg["days"][key])[-1][1] - 1440
        first_start = windows(cfg, cfg["days"][nxt])[0][0]
        if last_end > first_start:
            raise ValueError(f"schedule: {key} spills into {nxt}'s first window")


def profile_for(cfg: dict, d: date) -> str:
    return cfg["days"][DAY_KEYS[d.weekday()]]


def day_slots(cfg: dict, d: date) -> list[tuple[datetime, int]]:
    """(slot_time, every_minutes) for one service day, including its after-midnight tail."""
    base = datetime(d.year, d.month, d.day, tzinfo=tz(cfg))
    out = []
    for a, b, every in windows(cfg, profile_for(cfg, d)):
        m = a
        while m < b:
            out.append((base + timedelta(minutes=m), every))
            m += every
    return out


def slots_between(cfg: dict, start: datetime, end: datetime) -> list[tuple[datetime, int]]:
    """Scheduled slots with start <= t <= end."""
    start = start.astimezone(tz(cfg))
    end = end.astimezone(tz(cfg))
    out = []
    d = start.date() - timedelta(days=1)
    while d <= end.date():
        out.extend(s for s in day_slots(cfg, d) if start <= s[0] <= end)
        d += timedelta(days=1)
    out.sort()
    return out


def due_slot(cfg: dict, now: datetime) -> tuple[datetime, int] | None:
    """Most recent slot at or before now, if we are still inside its interval."""
    past = slots_between(cfg, now - timedelta(hours=3), now)
    if not past:
        return None
    slot, every = past[-1]
    if now < slot + timedelta(minutes=every):
        return slot, every
    return None


def next_slot(cfg: dict, now: datetime) -> tuple[datetime, int] | None:
    future = slots_between(cfg, now + timedelta(seconds=1), now + timedelta(days=2))
    return future[0] if future else None


def in_active_hours(cfg: dict, now: datetime) -> bool:
    """True when now is inside a posting window. False during sleeping hours."""
    return window_at(cfg, now) is not None


def window_at(cfg: dict, now: datetime) -> int | None:
    """every_minutes of the window containing now, or None in a stop window."""
    now = now.astimezone(tz(cfg))
    for back in (0, 1):
        d = now.date() - timedelta(days=back)
        base = datetime(d.year, d.month, d.day, tzinfo=tz(cfg))
        mins = (now - base).total_seconds() / 60
        for a, b, every in windows(cfg, profile_for(cfg, d)):
            if a <= mins < b:
                return every
    return None


def health(cfg: dict, last_post: datetime | None, now: datetime) -> dict:
    h = cfg.get("health", {})
    grace = int(h.get("grace_minutes", 15))
    allowed = int(h.get("missed_slots_allowed", 1))
    if last_post is None:
        return {"overdue": True, "reason": "no posts in ledger"}
    missed = slots_between(cfg, last_post + timedelta(minutes=1), now - timedelta(minutes=grace))
    every = window_at(cfg, now)
    return {
        "overdue": len(missed) > allowed,
        "missed_slots": len(missed),
        "last_post": last_post.isoformat(timespec="minutes"),
        "window_every_min": every,
        "in_stop_window": every is None,
    }


def _mix(minutes: list[int], coupon_cd: int, ali_cd: int) -> tuple[int, int, int]:
    """How many slots would be coupon / AliExpress / Amazon if each kind is always available.

    Campaign announcements and reminders are extra and are not counted here.
    """
    last_coupon = None
    last_ali = None
    coupon = ali = amazon = 0
    for m in minutes:
        if last_coupon is None or m - last_coupon >= coupon_cd:
            coupon += 1
            last_coupon = m
        elif last_ali is None or m - last_ali >= ali_cd:
            ali += 1
            last_ali = m
        else:
            amazon += 1
    return coupon, ali, amazon


def counts(cfg: dict) -> dict:
    gap = int(cfg.get("min_gap_minutes", 15))
    coupon_cd = int(cfg.get("coupon_cooldown_minutes", 90))
    ali_cd = int(cfg.get("aliexpress_min_gap_minutes", 45))
    out = {}
    for name in cfg["profiles"]:
        ws = windows(cfg, name)
        slot_minutes = []
        for a, b, every in ws:
            slot_minutes.extend(range(a, b, every))
        total = len(slot_minutes)
        peak = sum(len(range(a, b, e)) for a, b, e in ws if e == gap)
        coupon, ali, amazon = _mix(slot_minutes, coupon_cd, ali_cd)
        out[name] = {
            "slots": total,
            "peak_slots": peak,
            "amazon": amazon,
            "coupon": coupon,
            "aliexpress": ali,
        }
    return out


def table(cfg: dict) -> str:
    def f(m: int) -> str:
        return f"{(m // 60) % 24:02d}:{m % 60:02d}"
    lines = []
    for name in cfg["profiles"]:
        days = ",".join(k for k in ["sun", "mon", "tue", "wed", "thu", "fri", "sat"] if cfg["days"][k] == name)
        parts = [f"{f(a)}-{f(b)}/{e}" for a, b, e in windows(cfg, name)]
        lines.append(f"{name} ({days}): " + "  ".join(parts))
    return "\n".join(lines)


def _last_post_from_ledger(path: Path) -> datetime | None:
    data = json.loads(path.read_text(encoding="utf-8"))
    ts = [v.get("ts") for v in (data.get("posted_slots") or {}).values() if isinstance(v, dict) and v.get("ts")]
    return max(datetime.fromisoformat(t) for t in ts) if ts else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--table", action="store_true")
    ap.add_argument("--counts", action="store_true")
    ap.add_argument("--day")
    ap.add_argument("--next", action="store_true")
    ap.add_argument("--health", nargs="?", const="", default=None)
    args = ap.parse_args(argv)
    cfg = load_config()
    now = datetime.now(tz(cfg))
    if args.table:
        print(table(cfg))
    if args.counts:
        print(json.dumps(counts(cfg), indent=2))
    if args.day:
        d = date.fromisoformat(args.day)
        for t, e in day_slots(cfg, d):
            print(t.strftime("%a %Y-%m-%d %H:%M"), f"every {e}")
    if args.next:
        print(json.dumps({"due": str(due_slot(cfg, now)), "next": str(next_slot(cfg, now)), "window_every": window_at(cfg, now)}))
    if args.health is not None:
        p = Path(args.health or Path(os.environ.get("TELEGRAM_STATE_DIR", "/workspace/telegram")) / "slots.json")
        print(json.dumps(health(cfg, _last_post_from_ledger(p), now), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
