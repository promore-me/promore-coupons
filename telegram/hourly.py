#!/usr/bin/env python3
"""Telegram posts to @promoredotme on a peak-aware schedule (Asia/Riyadh).

Slot times come from schedule.json (see schedule.py). No window is faster than
every 15 minutes (min_gap_minutes). Quieter stretches stay at 20 or 30 minutes.
Sun-Thu post 08:00-24:00 and Fri-Sat post 10:00-25:00 (Asia/Riyadh). Thursday
uses the weekday window. Nothing is sent outside those hours.

One post per due slot, and never within min_gap_minutes of the previous post.
What fills the slot, unless --kind forces it:

  1. A new sale-campaign announcement (event_pending.json, or a live campaign in
     active_campaigns.json whose event_id has never been posted). During active
     hours this may cut in without waiting for the slot or the 15-minute gap.
     During sleeping hours it waits until the next active window, so a campaign
     synced at midnight or 03:00 does not ping subscribers. The same event_id
     is never announced twice (event_posted.json). --ignore-schedule does not
     override the sleeping-hours stop.
  2. One midday reminder per live campaign. The window is
     campaign_reminder_window (default 12:00–15:00 Asia/Riyadh). Each campaign
     gets at most campaign_reminders_per_day (default 1) reminder after its
     announcement, and a reminder is skipped when the latest slot is already a
     campaign post, so two campaigns never go out back to back. A brand-new
     announcement is unchanged and is not limited to midday.
  3. A coupon, when coupon_cooldown_minutes (default 60) have passed since the
     last coupon row in slots.json. If nothing is fresh, fall through.
  4. An AliExpress product, when aliexpress_min_gap_minutes (default 45) have
     passed since the last aliexpress row. The product is chosen from the
     secret-free pool at aliexpress/pool_cache.json. If the pool is missing or
     used up, fall through.
  5. An Amazon deal. This fills every remaining slot. A failed coupon or
     AliExpress draft, or a failed send of one, falls through to the next
     kind. A cooldown that has not elapsed is never used as a fallback.

--kind amazon|coupon|aliexpress|event posts only that kind (no fallback).
A late run posts only the most recently due slot, and never the same slot twice.

Campaign files (no secrets), synced to tg-state like event_pending.json:

  telegram/event_pending.json — one immediate announcement
    {"event_id", "caption", "image_url"?, "source"?: "amazon"|"aliexpress",
     "starts_at"?, "ends_at"?}

  telegram/active_campaigns.json — campaigns that stay up for reminders
    {"campaigns": [ same fields, with starts_at and ends_at ]}

  aliexpress/pool_cache.json — see aliexpress/make_product_post.py

Usage:
  python3 hourly.py
  python3 hourly.py --dry-run
  python3 hourly.py --dry-run --ignore-schedule --kind amazon|coupon|aliexpress|event
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE_DIR = Path(os.environ.get("TELEGRAM_STATE_DIR", "/workspace/telegram")).resolve()
CODE_DIR = Path(__file__).resolve().parent
AMAZON_CODE = Path(os.environ.get("AMAZON_CODE_DIR", "/workspace/amazon-deals")).resolve()
COUPONS_CODE = Path(os.environ.get("COUPONS_CODE_DIR", "/workspace/coupons")).resolve()

LOG = Path(os.environ.get("TELEGRAM_LOG", str(STATE_DIR / "hourly.log")))
LOCK = STATE_DIR / "hourly.lock"
ENV_FILE = STATE_DIR / ".env"
ENV_FILE_FALLBACK = Path("/workspace/telegram/.env")
SLOTS_PATH = STATE_DIR / "slots.json"
AMAZON_PY = AMAZON_CODE / "make_post.py"
COUPON_PY = COUPONS_CODE / "make_coupon_post.py"
TG_POST_PY = CODE_DIR / "tg_post.py"
AMAZON_TG_STATE = STATE_DIR / "amazon_posted.json"
COUPON_TG_STATE = STATE_DIR / "coupon_posted.json"
ALIEXPRESS_CODE = Path(os.environ.get("ALIEXPRESS_CODE_DIR", str(CODE_DIR.parent / "aliexpress"))).resolve()
ALIEXPRESS_PY = ALIEXPRESS_CODE / "make_product_post.py"
ALIEXPRESS_TG_STATE = STATE_DIR / "aliexpress_posted.json"
ACTIVE_CAMPAIGNS = STATE_DIR / "active_campaigns.json"

RIYADH = timezone(timedelta(hours=3))
sys.path.insert(0, str(CODE_DIR))
import schedule as sched  # noqa: E402
import team_log  # noqa: E402
import utm  # noqa: E402
import campaign_banner  # noqa: E402

_ROOT = CODE_DIR.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
import promo_ar  # noqa: E402
PYTHON = sys.executable or "/usr/bin/python3"


def now_riyadh() -> datetime:
    return datetime.now(RIYADH)


def load_dotenv() -> None:
    if os.environ.get("TG_BOT_TOKEN"):
        return
    for path in (ENV_FILE, ENV_FILE_FALLBACK):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            if key.strip() == "TG_BOT_TOKEN":
                os.environ["TG_BOT_TOKEN"] = val.strip().strip("'").strip('"')
                return



def _redact(text) -> str:
    s = str(text)
    for env_key in ("TG_BOT_TOKEN", "ALIEXPRESS_APP_SECRET", "ALIEXPRESS_APP_KEY"):
        tok = os.environ.get(env_key) or ""
        if tok:
            s = s.replace(tok, "***")
    s = re.sub(r"bot[0-9]{6,}:[A-Za-z0-9_-]{20,}", "bot***", s)
    return s


def log(msg: str) -> None:
    stamp = now_riyadh().strftime("%Y-%m-%d %H:%M:%S %z")
    line = f"{stamp} {_redact(msg)}"
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    if sys.stderr.isatty() or os.environ.get("GITHUB_ACTIONS"):
        print(line, file=sys.stderr, flush=True)


def acquire_lock():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


def load_json(path: Path, default):
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return default
    if not raw.strip():
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        try:
            import merge_state
            recovered = merge_state._parse_json_text(raw)
            if recovered is not None:
                log(f"recovered JSON from conflicted {path.name}")
                return recovered
        except Exception:
            pass
        log(f"error: {path.name} is not valid JSON; refusing to overwrite it")
        raise


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def parse_dt(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=RIYADH)
    return dt


def last_post(slots: dict) -> tuple[datetime | None, str | None]:
    best_ts, best_kind = None, None
    for entry in (slots.get("posted_slots") or {}).values():
        if not isinstance(entry, dict) or not entry.get("ts"):
            continue
        ts = parse_dt(entry.get("ts"))
        if ts is None:
            continue
        if best_ts is None or ts > best_ts:
            best_ts, best_kind = ts, entry.get("kind")
    return best_ts, best_kind


def last_kind_ts(slots: dict, kind: str) -> datetime | None:
    best = None
    for entry in (slots.get("posted_slots") or {}).values():
        if not isinstance(entry, dict) or entry.get("kind") != kind:
            continue
        ts = parse_dt(entry.get("ts"))
        if ts and (best is None or ts > best):
            best = ts
    return best


def cooldown_elapsed(slots: dict, kind: str, now: datetime, minutes: int) -> bool:
    """True when this kind has never been posted, or the cooldown has fully elapsed."""
    last = last_kind_ts(slots, kind)
    if last is None:
        return True
    return now - last >= timedelta(minutes=int(minutes))


def coupon_cooldown_minutes(cfg: dict) -> int:
    return int(cfg.get("coupon_cooldown_minutes", 60))


def aliexpress_gap_minutes(cfg: dict) -> int:
    return int(cfg.get("aliexpress_min_gap_minutes", 45))


def min_gap_delta(cfg: dict) -> timedelta:
    """Minimum time between two channel posts. No slack: the gap is always at least this long."""
    return timedelta(minutes=int(cfg.get("min_gap_minutes", 15)))


def content_kinds(slots: dict, now: datetime, cfg: dict, forced: str | None = None) -> list[str]:
    """Kinds to try, in order. An explicit kind is alone — no fallback.

    Coupon and AliExpress are included only when their own cooldown has elapsed,
    so a miss on Amazon cannot turn into a coupon or an AliExpress post early.
    Amazon is the fill for every non-forced slot.
    """
    if forced in ("amazon", "coupon", "aliexpress"):
        return [forced]
    kinds = []
    if cooldown_elapsed(slots, "coupon", now, coupon_cooldown_minutes(cfg)):
        kinds.append("coupon")
    if cooldown_elapsed(slots, "aliexpress", now, aliexpress_gap_minutes(cfg)):
        kinds.append("aliexpress")
    kinds.append("amazon")
    return kinds


def normalize_campaign(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    event_id = raw.get("event_id")
    caption = raw.get("caption")
    if not event_id or not caption:
        return None
    source = str(raw.get("source") or raw.get("platform") or "amazon").strip().lower()
    if source in ("ali", "ali_express", "ali-express"):
        source = "aliexpress"
    if source not in ("amazon", "aliexpress"):
        source = "amazon"
    return {
        "event_id": str(event_id),
        "caption": caption,
        "image_url": raw.get("image_url") or "",
        "source": source,
        "starts_at": raw.get("starts_at") or raw.get("start") or "",
        "ends_at": raw.get("ends_at") or raw.get("end") or "",
        "title": str(raw.get("title") or raw.get("name") or "").strip(),
        "url": str(raw.get("url") or raw.get("link") or "").strip(),
    }


def campaigns_from_doc(data) -> list[dict]:
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        if data.get("event_id") and data.get("caption"):
            rows = [data]
        else:
            rows = data.get("campaigns") or []
    else:
        rows = []
    out = []
    for row in rows:
        item = normalize_campaign(row)
        if item:
            out.append(item)
    return out


def campaign_started(campaign: dict, now: datetime) -> bool:
    start = parse_dt(campaign.get("starts_at") or "")
    return start is None or now >= start


def campaign_ended(campaign: dict, now: datetime) -> bool:
    end = parse_dt(campaign.get("ends_at") or "")
    return end is not None and now >= end


def in_reminder_window(campaign: dict, now: datetime) -> bool:
    """Reminders need an end time and a clock that is still inside the campaign."""
    if not parse_dt(campaign.get("ends_at") or ""):
        return False
    return campaign_started(campaign, now) and not campaign_ended(campaign, now)


def campaign_history(slots: dict, posted_rows: list) -> tuple[set[str], dict]:
    """event_ids already announced, and the latest announcement/reminder time of each."""
    ids: set[str] = set()
    last: dict[str, datetime] = {}

    def consider(eid, ts_value) -> None:
        if not eid:
            return
        eid = str(eid)
        ids.add(eid)
        ts = parse_dt(ts_value) if not isinstance(ts_value, datetime) else ts_value
        if ts and (eid not in last or ts > last[eid]):
            last[eid] = ts

    for row in posted_rows or []:
        if isinstance(row, dict):
            consider(row.get("event_id"), row.get("ts"))
    for entry in (slots.get("posted_slots") or {}).values():
        if isinstance(entry, dict) and entry.get("kind") == "event":
            consider(entry.get("event_id"), entry.get("ts"))
    return ids, last


def pick_announcement(pending, active, posted_ids: set[str], now: datetime) -> dict | None:
    """A campaign that has never been announced.

    event_pending.json is an explicit "post now" queue (dates optional).
    A row that exists only in active_campaigns.json waits until its window is open.
    """
    if pending and pending.get("event_id") and pending.get("caption"):
        if str(pending["event_id"]) not in posted_ids:
            return pending
    for campaign in active or []:
        eid = str(campaign.get("event_id") or "")
        if not eid or not campaign.get("caption") or eid in posted_ids:
            continue
        if not campaign_started(campaign, now) or campaign_ended(campaign, now):
            continue
        return campaign
    return None


def reminder_window_minutes(cfg: dict | None) -> tuple[int, int]:
    """Inclusive midday window in minutes from midnight. Default 12:00–15:00."""
    raw = (cfg or {}).get("campaign_reminder_window") or ["12:00", "15:00"]
    try:
        start, end = str(raw[0]), str(raw[1])
        sh, sm = (int(x) for x in start.split(":"))
        eh, em = (int(x) for x in end.split(":"))
        return sh * 60 + sm, eh * 60 + em
    except (ValueError, IndexError, TypeError):
        return 12 * 60, 15 * 60


def in_campaign_reminder_window(now: datetime, cfg: dict | None = None) -> bool:
    minutes = now.hour * 60 + now.minute
    start, end = reminder_window_minutes(cfg)
    return start <= minutes <= end


def reminders_sent_on(slots: dict, event_id: str, now: datetime) -> int:
    """Reminder posts (not the announcement) for this campaign on `now`'s local date."""
    day = now.date()
    n = 0
    for entry in (slots.get("posted_slots") or {}).values():
        if not isinstance(entry, dict) or entry.get("kind") != "event":
            continue
        if str(entry.get("event_id") or "") != str(event_id):
            continue
        if entry.get("role") != "reminder":
            continue
        ts = parse_dt(entry.get("ts"))
        if ts is None:
            continue
        if ts.astimezone(now.tzinfo or RIYADH).date() == day:
            n += 1
    return n


def pick_reminder(
    campaigns,
    posted_ids: set[str],
    last_ts: dict,
    now: datetime,
    slots: dict | None = None,
    cfg: dict | None = None,
) -> dict | None:
    """The live campaign whose last post is the oldest, once a midday reminder is due.

    Due only inside campaign_reminder_window (default 12:00–15:00 Asia/Riyadh),
    at most campaign_reminders_per_day (default 1) after the announcement.
    If the latest slot is already a campaign post, nothing is due: two campaigns
    must not post back to back.
    """
    slots = slots or {}
    cfg = cfg or {}
    if not in_campaign_reminder_window(now, cfg):
        return None
    _prev_ts, prev_kind = last_post(slots)
    if prev_kind == "event":
        return None
    cap = int(cfg.get("campaign_reminders_per_day", 1))
    due = []
    for campaign in campaigns or []:
        eid = str(campaign.get("event_id") or "")
        if not eid or not campaign.get("caption") or not in_reminder_window(campaign, now):
            continue
        if eid not in posted_ids and eid not in last_ts:
            continue  # the announcement path owns the first post
        last = last_ts.get(eid)
        if last is None:
            continue
        if reminders_sent_on(slots, eid, now) >= cap:
            continue
        due.append((last, campaign))
    if not due:
        return None
    due.sort(key=lambda pair: pair[0])
    return due[0][1]


def plan_post(
    *,
    now: datetime,
    cfg: dict,
    due: bool,
    slot_posted: bool,
    last_post_ts: datetime | None,
    ignore_schedule: bool,
    forced_kind: str | None,
    pending,
    active,
    posted_ids: set[str],
    last_event_ts: dict,
    slots: dict,
) -> dict:
    """Decide the single post for this run.

    Returns action announce | reminder | content | skip.
    Outside the active window every action is skip, including a brand-new
    campaign announcement and a run with --ignore-schedule. Inside the window,
    a new announcement bypasses the slot and the 15-minute gap. Everything else
    (reminder, coupon, AliExpress, Amazon) waits for a free slot and the gap.
    A config with no day grid (cadence unit tests) is not clock-checked.
    """
    if cfg.get("profiles") and cfg.get("days") and not sched.in_active_hours(cfg, now):
        return {
            "action": "skip",
            "reason": "outside active hours",
            "campaign": None,
            "kinds": [],
            "bypass_gap": False,
        }

    forced = forced_kind or ""
    explicit_content = forced in ("amazon", "coupon", "aliexpress")

    if not explicit_content:
        announcement = pick_announcement(pending, active, posted_ids, now)
        if announcement and forced in ("", "event"):
            return {
                "action": "announce",
                "reason": "new campaign",
                "campaign": announcement,
                "kinds": [],
                "bypass_gap": True,
            }
        if forced == "event":
            return {"action": "skip", "reason": "no pending event", "campaign": None, "kinds": [], "bypass_gap": False}

    if not due and not ignore_schedule:
        return {"action": "skip", "reason": "no slot due", "campaign": None, "kinds": [], "bypass_gap": False}
    if slot_posted and not ignore_schedule:
        return {"action": "skip", "reason": "slot already posted", "campaign": None, "kinds": [], "bypass_gap": False}
    if (
        last_post_ts is not None
        and now - last_post_ts < min_gap_delta(cfg)
        and not ignore_schedule
    ):
        return {"action": "skip", "reason": "under the min gap", "campaign": None, "kinds": [], "bypass_gap": False}

    if not explicit_content:
        reminder = pick_reminder(
            active,
            posted_ids,
            last_event_ts,
            now,
            slots,
            cfg,
        )
        if reminder:
            return {
                "action": "reminder",
                "reason": "campaign reminder",
                "campaign": reminder,
                "kinds": [],
                "bypass_gap": False,
            }

    return {
        "action": "content",
        "reason": "slot",
        "campaign": None,
        "kinds": content_kinds(slots, now, cfg, forced or None),
        "bypass_gap": False,
    }


def remember_campaign(slots: dict, campaign: dict, now: datetime) -> None:
    """Keep a dated campaign in the slot ledger so reminders survive deletion of event_pending.json."""
    if not campaign.get("ends_at"):
        return
    saved = dict(campaign)
    saved["updated_at"] = now.isoformat(timespec="seconds")
    slots.setdefault("campaigns", {})[str(campaign["event_id"])] = saved


def slot_key(slot: datetime) -> str:
    return slot.strftime("%Y-%m-%dT%H:%M")


def load_slots() -> dict:
    data = load_json(SLOTS_PATH, {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("posted_slots", {})
    return data


def slot_already_posted(slots: dict, key: str) -> bool:
    return key in (slots.get("posted_slots") or {})


def record_slot(slots: dict, key: str, entry: dict) -> None:
    posted = slots.setdefault("posted_slots", {})
    posted[key] = entry
    # keep ~7 days
    cutoff = (now_riyadh() - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M")
    slots["posted_slots"] = {k: v for k, v in posted.items() if k >= cutoff}
    save_json(SLOTS_PATH, slots)


def run_json(args: list[str], timeout: int = 240) -> dict:
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    raw = (proc.stdout or "").strip()
    if raw:
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            start, end = raw.find("{"), raw.rfind("}")
            if start != -1 and end > start:
                try:
                    return json.loads(raw[start : end + 1])
                except json.JSONDecodeError:
                    pass
    err = (proc.stderr or "").strip() or raw or f"exit {proc.returncode}"
    return {"error": err}


def draft_amazon() -> dict:
    return run_json([PYTHON, str(AMAZON_PY), "--state", str(AMAZON_TG_STATE)], timeout=240)


def draft_coupon() -> dict:
    return run_json([PYTHON, str(COUPON_PY), "--state", str(COUPON_TG_STATE)], timeout=240)


def aliexpress_pool_path() -> Path:
    override = os.environ.get("ALIEXPRESS_POOL")
    if override:
        return Path(override)
    state_dir = os.environ.get("ALIEXPRESS_STATE_DIR")
    if state_dir:
        return Path(state_dir) / "pool_cache.json"
    return STATE_DIR.parent / "aliexpress" / "pool_cache.json"


def draft_aliexpress() -> dict:
    """Read the synced pool. A missing script or pool is 'nothing fresh', not a failed run."""
    if not ALIEXPRESS_PY.is_file():
        return {"error": "not configured", "detail": "aliexpress/make_product_post.py is missing"}
    return run_json(
        [PYTHON, str(ALIEXPRESS_PY), "--state", str(ALIEXPRESS_TG_STATE), "--pool", str(aliexpress_pool_path())],
        timeout=120,
    )


def mark_amazon(asin: str) -> dict:
    return run_json([PYTHON, str(AMAZON_PY), "--state", str(AMAZON_TG_STATE), "--mark", asin])


def mark_coupon(store_key: str) -> dict:
    return run_json([PYTHON, str(COUPON_PY), "--state", str(COUPON_TG_STATE), "--mark", store_key])


def mark_aliexpress(product_id: str) -> dict:
    if not ALIEXPRESS_PY.is_file():
        return {"error": "not configured"}
    return run_json([PYTHON, str(ALIEXPRESS_PY), "--state", str(ALIEXPRESS_TG_STATE), "--mark", product_id])


def post_telegram(text: str, photo: str | None = None) -> dict:
    args = [PYTHON, str(TG_POST_PY), "--text", text, "--html"]
    if photo:
        args.extend(["--photo", photo])
    return run_json(args, timeout=120)


def summarize(kind: str, item: dict) -> str:
    if kind == "amazon":
        return f"amazon asin={item.get('asin')} discount={item.get('discount_percent')}"
    if kind == "aliexpress":
        return f"aliexpress product={item.get('product_id')}"
    if kind == "event":
        return f"event id={item.get('event_id')} source={item.get('source')} role={item.get('role')}"
    return f"coupon store={item.get('store_key')} image={item.get('image_path')}"



EVENT_PENDING = STATE_DIR / "event_pending.json"
EVENT_POSTED = STATE_DIR / "event_posted.json"


def load_event_pending():
    """Return a queued sale-event post, or None if missing / already posted."""
    data = load_json(EVENT_PENDING, None)
    if not data or not data.get("caption") or not data.get("event_id"):
        return None
    posted = load_json(EVENT_POSTED, {"posted": []})
    if any((r or {}).get("event_id") == data["event_id"] for r in (posted.get("posted") or [])):
        try:
            EVENT_PENDING.unlink()
        except Exception:
            pass
        return None
    return data


CAPTION_LIMIT = 1024


def download_photo(url: str, dest: Path) -> str | None:
    """Download an HTTPS image to dest. Returns the path, or None if skipped."""
    if not (url or "").startswith("https://"):
        return None
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    if not data:
        return None
    dest.write_bytes(data)
    return str(dest)


def event_photo(data) -> str | None:
    return download_photo(data.get("image_url") or "", STATE_DIR / "event_tmp.jpg")


def amazon_photo(item) -> str | None:
    return download_photo(item.get("image_url") or "", STATE_DIR / "amazon_tmp.jpg")


def mark_event_posted(data, message_id):
    posted = load_json(EVENT_POSTED, {"posted": []})
    posted.setdefault("posted", []).append({
        "event_id": data.get("event_id"),
        "source": data.get("source"),
        "ts": now_riyadh().isoformat(timespec="seconds"),
        "message_id": message_id,
    })
    posted["posted"] = posted["posted"][-100:]
    save_json(EVENT_POSTED, posted)
    # Only clear the pending file when it is the campaign we just announced.
    pending = load_json(EVENT_PENDING, None)
    if isinstance(pending, dict) and str(pending.get("event_id") or "") == str(data.get("event_id") or ""):
        try:
            EVENT_PENDING.unlink()
        except FileNotFoundError:
            pass


def load_active_campaigns() -> list[dict]:
    return campaigns_from_doc(load_json(ACTIVE_CAMPAIGNS, None))


def merged_campaigns(slots: dict) -> list[dict]:
    """Ledger copies of announced campaigns, overlaid by active_campaigns.json (the file wins)."""
    by_id = {}
    for row in (slots.get("campaigns") or {}).values():
        item = normalize_campaign(row)
        if item:
            by_id[item["event_id"]] = item
    for item in load_active_campaigns():
        by_id[item["event_id"]] = item
    return list(by_id.values())


def _arabic_amazon_links(text: str) -> str:
    """Owner rule 2026-12-01: rewrite amazon.sa links in queued captions to the Arabic
    /-/ar/ page with tag=pmme06-21 (older queued captions used plain /deals, /prime)."""
    try:
        sys.path.insert(0, str(AMAZON_CODE))
        import amazon_links
    except Exception:
        return text
    def fix(m):
        try:
            return amazon_links.ar_tagged(m.group(0))
        except ValueError:
            return m.group(0)
    return re.sub(r"https?://(?:www\.)?amazon\.sa/[^\s<>\"']*", fix, text or "")


def campaign_item(data: dict, role: str) -> dict | None:
    if not data or not data.get("caption") or not data.get("event_id"):
        return None
    text = campaign_banner.build_caption(data, role)
    text = utm.tag_promore_links(_arabic_amazon_links(text))
    text = promo_ar.fit_html_caption(text, CAPTION_LIMIT)
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "-", str(data.get("event_id") or "campaign"))[:80]
    item = {
        "text": text,
        "image_path": None,
        "event_id": data["event_id"],
        "source": data.get("source") or "amazon",
        "role": role,
        "event": data,
    }
    try:
        item["image_path"] = campaign_banner.render(data, STATE_DIR / f"campaign_{safe_id}.jpg")
    except Exception as exc:
        log(f"campaign banner failed, posting text only: {exc}")
    return {"ok": True, "kind": "event", "item": item}


def try_kind(kind: str) -> dict:
    if kind == "amazon":
        item = draft_amazon()
    elif kind == "aliexpress":
        item = draft_aliexpress()
    else:
        item = draft_coupon()
    if item.get("error") or (kind == "amazon" and not item.get("asin")) or (
        kind == "coupon" and not item.get("store_key")
    ) or (kind == "aliexpress" and not item.get("product_id")):
        return {"ok": False, "kind": kind, "error": item.get("error") or "no item", "item": item}
    if kind == "coupon" and not item.get("image_path"):
        return {"ok": False, "kind": kind, "error": "coupon missing image_path", "item": item}
    item["text"] = utm.tag_promore_links(item.get("text") or "", coupon_page_only=(kind == "coupon"))
    if kind == "aliexpress":
        prepared = prepare_aliexpress_photo(item)
        if not prepared:
            return {"ok": False, "kind": kind, "error": "aliexpress product image unavailable", "item": item}
        return {"ok": True, "kind": kind, "item": item}
    if kind == "amazon":
        text = item.get("text") or ""
        if promo_ar.visible_len(text) <= CAPTION_LIMIT and item.get("image_url"):
            try:
                item["image_path"] = amazon_photo(item)
            except Exception as exc:
                log(f"{kind} image download failed, posting text only: {exc}")
                item["image_path"] = None
        else:
            item["image_path"] = None
    return {"ok": True, "kind": kind, "item": item}


def prepare_aliexpress_photo(item: dict) -> str | None:
    """Download a product image to a Telegram JPEG. Never swaps in a campaign banner."""
    item["text"] = promo_ar.fit_html_caption(item.get("text") or "", CAPTION_LIMIT)
    existing = item.get("image_path")
    if existing and Path(existing).is_file():
        try:
            with open(existing, "rb") as handle:
                jpeg = handle.read(3) == b"\xff\xd8\xff"
        except OSError:
            jpeg = False
        if jpeg and Path(existing).stat().st_size > 0:
            item["image_path"] = str(existing)
            return str(existing)
    urls: list[str] = []
    for url in [item.get("image_url"), *(item.get("image_urls") or [])]:
        if url and url not in urls:
            urls.append(url)
    path = promo_ar.save_telegram_jpeg(urls, STATE_DIR / "aliexpress_tmp.jpg")
    item["image_path"] = path
    return path


def publish(kind: str, item: dict) -> dict:
    if kind == "aliexpress":
        item["text"] = promo_ar.fit_html_caption(item.get("text") or "", CAPTION_LIMIT)
        photo = item.get("image_path")
        if not photo or not Path(photo).is_file():
            return {"ok": False, "error": "aliexpress product image missing"}
        result = post_telegram(item["text"], photo)
        if not result.get("ok"):
            return {"ok": False, "error": result.get("error") or result}
        mark_aliexpress(item["product_id"])
        return {"ok": True, "message_id": result.get("message_id")}
    photo = item.get("image_path") if kind in ("coupon", "event", "amazon") else None
    if kind == "amazon" and photo and promo_ar.visible_len(item.get("text") or "") > CAPTION_LIMIT:
        item["text"] = promo_ar.fit_html_caption(item.get("text") or "", CAPTION_LIMIT)
    if photo and not Path(photo).is_file():
        if kind in ("event", "amazon"):
            photo = None  # event/amazon posts can still go out as text
        else:
            return {"ok": False, "error": f"image not found: {photo}"}
    result = post_telegram(item["text"], photo)
    if not result.get("ok") and photo and kind == "amazon":
        log(f"{kind} sendPhoto failed, posting text only: {result.get('error')}")
        result = post_telegram(item["text"], None)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or result}
    if kind == "amazon":
        mark_amazon(item["asin"])
    elif kind == "coupon":
        mark_coupon(item["store_key"])
    elif kind == "event" and item.get("role") != "reminder":
        # Reminders live in the slot ledger. event_posted.json stays the
        # announcement record so the same event_id is not announced again.
        mark_event_posted(item.get("event") or item, result.get("message_id"))
    return {"ok": True, "message_id": result.get("message_id")}


def attempt_content(kinds, draft_fn, publish_fn, *, key: str = "", dry_run: bool = False) -> dict:
    """Fill one slot from kinds, in order.

    A draft miss and a failed send both move on to the next kind. Amazon is
    the last kind, so a coupon cooldown miss or an AliExpress message Telegram
    rejects cannot leave the slot empty. dry_run stops at the first drafted
    kind and does not call publish_fn.

    Returns action post | dry_run | skip | error, plus notes to log.
    """
    notes: list[str] = []
    saw_publish_error = False
    last_draft_error = "no item"
    for index, kind in enumerate(kinds):
        drafted = draft_fn(kind)
        nxt = kinds[index + 1] if index + 1 < len(kinds) else ""
        if not drafted.get("ok"):
            last_draft_error = drafted.get("error") or "no item"
            if nxt:
                notes.append(f"{kind} has nothing fresh for {key} ({last_draft_error}); trying {nxt}")
            continue
        item = drafted["item"]
        if dry_run:
            return {"action": "dry_run", "kind": kind, "item": item, "notes": notes}
        sent = publish_fn(kind, item)
        if sent.get("ok"):
            return {"action": "post", "kind": kind, "item": item, "posted": sent, "notes": notes}
        saw_publish_error = True
        err = sent.get("error") or sent
        label = item.get("product_id") or item.get("asin") or item.get("store_key") or ""
        tail = f"; trying {nxt}" if nxt else ""
        notes.append(f"error posting {kind} {label} slot={key}: {err}{tail}")
    if saw_publish_error:
        return {"action": "error", "error": "publish failed", "notes": notes}
    return {"action": "skip", "error": last_draft_error, "notes": notes}


def _slot_for(decision: dict, scheduled, now: datetime, cfg: dict, slots: dict) -> tuple[datetime, int, str]:
    """Ledger key for this post. A cut-in announcement uses the open slot, or its own key."""
    campaign = decision.get("campaign") or {}
    if decision["action"] == "announce":
        if scheduled is not None and not slot_already_posted(slots, slot_key(scheduled[0])):
            slot, every = scheduled
            return slot, every, slot_key(slot)
        stamp = now.replace(second=0, microsecond=0)
        every = int(cfg.get("min_gap_minutes", 15))
        return stamp, every, f"{slot_key(stamp)}#event:{campaign.get('event_id')}"
    if scheduled is None:
        stamp = now.replace(second=0, microsecond=0)
        every = int(cfg.get("min_gap_minutes", 15))
        return stamp, every, slot_key(stamp)
    slot, every = scheduled
    return slot, every, slot_key(slot)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Peak-aware Telegram poster")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--ignore-schedule",
        action="store_true",
        help="Post even if this slot was already filled. Does not post during sleeping hours.",
    )
    parser.add_argument(
        "--kind",
        choices=("amazon", "coupon", "aliexpress", "event"),
        help="Force kind (no fallback). Still uses the due slot unless --ignore-schedule, except a new event.",
    )
    args = parser.parse_args(argv)

    load_dotenv()
    lock = acquire_lock()
    if lock is None:
        log("skip: another hourly.py is already running")
        return 0

    try:
        now = now_riyadh()
        cfg = sched.load_config()
        scheduled = sched.due_slot(cfg, now)
        slots = load_slots()
        posted_doc = load_json(EVENT_POSTED, {"posted": []})
        posted_rows = posted_doc.get("posted") if isinstance(posted_doc, dict) else []
        posted_ids, last_event_ts = campaign_history(slots, posted_rows)
        pending = normalize_campaign(load_event_pending())
        active = merged_campaigns(slots)
        last_ts, _last_kind = last_post(slots)
        # event_posted.json is the announcement record. Count it toward the gap so a
        # campaign that landed between slots still holds the next deal 15 minutes back.
        for row in posted_rows or []:
            if not isinstance(row, dict):
                continue
            announced = parse_dt(row.get("ts"))
            if announced and (last_ts is None or announced > last_ts):
                last_ts = announced
        slot_posted = bool(scheduled) and slot_already_posted(slots, slot_key(scheduled[0]))
        decision = plan_post(
            now=now,
            cfg=cfg,
            due=scheduled is not None,
            slot_posted=slot_posted,
            last_post_ts=last_ts,
            ignore_schedule=args.ignore_schedule,
            forced_kind=args.kind,
            pending=pending,
            active=active,
            posted_ids=posted_ids,
            last_event_ts=last_event_ts,
            slots=slots,
        )
        if decision["action"] == "skip":
            reason = decision["reason"]
            if reason == "outside active hours":
                log("skip: outside active hours (sleeping); no post, including campaign announcements")
            elif reason == "no slot due":
                log("skip: no slot due (stop window or between slots)")
            elif reason == "slot already posted" and scheduled is not None:
                log(f"skip: slot {slot_key(scheduled[0])} already posted")
            elif reason == "under the min gap" and last_ts is not None:
                key = slot_key(scheduled[0]) if scheduled is not None else slot_key(now)
                log(f"skip: slot {key} last post {last_ts.isoformat(timespec='seconds')} is under the min gap")
            else:
                log(f"skip: {reason}")
            return 0

        slot, every, key = _slot_for(decision, scheduled, now, cfg, slots)
        if not args.dry_run and not os.environ.get("TG_BOT_TOKEN"):
            log("error: TG_BOT_TOKEN is missing (env and .env)")
            return 1

        result = None
        kind = ""
        posted = None
        if decision["action"] in ("announce", "reminder"):
            role = "announcement" if decision["action"] == "announce" else "reminder"
            result = campaign_item(decision["campaign"], role)
            kind = "event"
            if not result:
                log(f"skip: campaign {decision['campaign'].get('event_id')} has no caption")
                return 0
            log(f"slot {key}: {role} {result['item'].get('source')} event {result['item'].get('event_id')}")
        else:
            outcome = attempt_content(
                decision["kinds"], try_kind, publish, key=key, dry_run=args.dry_run,
            )
            for note in outcome["notes"]:
                log(note)
            if outcome["action"] == "skip":
                log(f"skip: nothing fresh for {key} ({outcome.get('error')})")
                return 0
            if outcome["action"] == "error":
                return 1
            result = {"item": outcome["item"]}
            kind = outcome["kind"]
            posted = outcome.get("posted")

        item = result["item"]
        summary = summarize(kind, item)
        if args.dry_run:
            payload = {
                "dry_run": True,
                "kind": kind,
                "slot": key,
                "every_min": every,
                "role": item.get("role"),
                "text": item.get("text"),
                "asin": item.get("asin"),
                "product_id": item.get("product_id"),
                "discount_percent": item.get("discount_percent"),
                "store_key": item.get("store_key"),
                "image_path": item.get("image_path"),
                "event_id": item.get("event_id"),
                "source": item.get("source"),
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            log(f"dry-run would post {summary} slot={key}")
            return 0

        if posted is None:
            posted = publish(kind, item)
            if not posted.get("ok"):
                log(f"error posting {summary} slot={key}: {posted.get('error')}")
                return 1

        if decision["action"] == "announce":
            remember_campaign(slots, decision["campaign"], now)
        record_slot(slots, key, {
            "kind": kind,
            "role": item.get("role"),
            "source": item.get("source"),
            "asin": item.get("asin"),
            "product_id": item.get("product_id"),
            "store_key": item.get("store_key"),
            "code": item.get("code"),
            "message_id": posted.get("message_id"),
            "event_id": item.get("event_id"),
            "ts": now.isoformat(timespec="seconds"),
        })
        try:
            team_log.append_post(kind, posted.get("message_id"), item)
        except Exception as exc:
            log(f"warn: team-log: {exc}")
        log(f"posted {summary} slot={key} message_id={posted.get('message_id')}")
        return 0
    except subprocess.TimeoutExpired:
        log("error: subprocess timed out")
        return 1
    except Exception as exc:
        log(f"error: {exc}")
        return 1
    finally:
        try:
            fcntl.flock(lock, fcntl.LOCK_UN)
        except Exception:
            pass
        lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
