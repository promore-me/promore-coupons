#!/usr/bin/env python3
"""Telegram posts to @promoredotme on a peak-aware schedule (Asia/Riyadh).

Slot times come from schedule.json (see schedule.py): every 5 minutes at peak,
tapering to 10/15/20/30 and stopping off-peak, with separate weekday,
Thursday, Friday and Saturday profiles.

Mix is 1:1: each post alternates Amazon deal / coupon (from the ledger's last
kind). If the wanted kind has nothing fresh (coupon stores/codes all inside their
72h cooldown, or no unposted Amazon deal), the other kind is used; if neither
has anything, the slot is skipped rather than reposting a duplicate.

A late run posts only the most recently due slot (and only while still inside
that slot's interval), never posts the same slot twice (slots.json ledger),
and never posts within min_gap_minutes of the previous post.

Usage:
  python3 hourly.py
  python3 hourly.py --dry-run
  python3 hourly.py --dry-run --ignore-schedule --kind amazon|coupon|event

A pending Amazon sale-event announcement (telegram/event_pending.json, synced
from the box onto tg-state) takes the next due slot in place of amazon/coupon.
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

RIYADH = timezone(timedelta(hours=3))
sys.path.insert(0, str(CODE_DIR))
import schedule as sched  # noqa: E402
import team_log  # noqa: E402
import utm  # noqa: E402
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
    tok = os.environ.get("TG_BOT_TOKEN") or ""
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


def last_post(slots: dict) -> tuple[datetime | None, str | None]:
    best_ts, best_kind = None, None
    for entry in (slots.get("posted_slots") or {}).values():
        if not isinstance(entry, dict) or not entry.get("ts"):
            continue
        try:
            ts = datetime.fromisoformat(entry["ts"])
        except ValueError:
            continue
        if best_ts is None or ts > best_ts:
            best_ts, best_kind = ts, entry.get("kind")
    return best_ts, best_kind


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


def mark_amazon(asin: str) -> dict:
    return run_json([PYTHON, str(AMAZON_PY), "--state", str(AMAZON_TG_STATE), "--mark", asin])


def mark_coupon(store_key: str) -> dict:
    return run_json([PYTHON, str(COUPON_PY), "--state", str(COUPON_TG_STATE), "--mark", store_key])


def post_telegram(text: str, photo: str | None = None) -> dict:
    args = [PYTHON, str(TG_POST_PY), "--text", text, "--html"]
    if photo:
        args.extend(["--photo", photo])
    return run_json(args, timeout=120)


def summarize(kind: str, item: dict) -> str:
    if kind == "amazon":
        return f"amazon asin={item.get('asin')} discount={item.get('discount_percent')}"
    if kind == "event":
        return f"event id={item.get('event_id')}"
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
        "ts": now_riyadh().isoformat(timespec="seconds"),
        "message_id": message_id,
    })
    posted["posted"] = posted["posted"][-100:]
    save_json(EVENT_POSTED, posted)
    try:
        EVENT_PENDING.unlink()
    except FileNotFoundError:
        pass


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


def try_event():
    data = load_event_pending()
    if not data:
        return None
    item = {"text": utm.tag_promore_links(_arabic_amazon_links(data["caption"])), "image_path": None, "event_id": data["event_id"], "event": data}
    try:
        item["image_path"] = event_photo(data)
    except Exception as exc:
        log(f"event image download failed, posting text only: {exc}")
    return {"ok": True, "kind": "event", "item": item}

def try_kind(kind: str) -> dict:
    item = draft_amazon() if kind == "amazon" else draft_coupon()
    if item.get("error") or (kind == "amazon" and not item.get("asin")) or (
        kind == "coupon" and not item.get("store_key")
    ):
        return {"ok": False, "kind": kind, "error": item.get("error") or "no item", "item": item}
    if kind == "coupon" and not item.get("image_path"):
        return {"ok": False, "kind": kind, "error": "coupon missing image_path", "item": item}
    item["text"] = utm.tag_promore_links(item.get("text") or "", coupon_page_only=(kind == "coupon"))
    if kind == "amazon":
        text = item.get("text") or ""
        if len(text) <= CAPTION_LIMIT and item.get("image_url"):
            try:
                item["image_path"] = amazon_photo(item)
            except Exception as exc:
                log(f"amazon image download failed, posting text only: {exc}")
                item["image_path"] = None
        else:
            item["image_path"] = None
    return {"ok": True, "kind": kind, "item": item}


def publish(kind: str, item: dict) -> dict:
    photo = item.get("image_path") if kind in ("coupon", "event", "amazon") else None
    if kind == "amazon" and photo and len(item.get("text") or "") > CAPTION_LIMIT:
        photo = None
    if photo and not Path(photo).is_file():
        if kind in ("event", "amazon"):
            photo = None  # event/amazon can still go out as text
        else:
            return {"ok": False, "error": f"image not found: {photo}"}
    result = post_telegram(item["text"], photo)
    if not result.get("ok") and photo and kind == "amazon":
        log(f"amazon sendPhoto failed, posting text only: {result.get('error')}")
        result = post_telegram(item["text"], None)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or result}
    if kind == "amazon":
        mark_amazon(item["asin"])
    elif kind == "event":
        mark_event_posted(item.get("event") or item, result.get("message_id"))
    else:
        mark_coupon(item["store_key"])
    return {"ok": True, "message_id": result.get("message_id")}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Peak-aware Telegram Amazon/coupon poster")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--ignore-schedule", action="store_true", help="Post even if this slot was already filled")
    parser.add_argument("--kind", choices=("amazon", "coupon", "event"), help="Force kind (still uses the due slot key unless --ignore-schedule)")
    args = parser.parse_args(argv)

    load_dotenv()
    lock = acquire_lock()
    if lock is None:
        log("skip: another hourly.py is already running")
        return 0

    try:
        now = now_riyadh()
        cfg = sched.load_config()
        due = sched.due_slot(cfg, now)
        if due is None:
            if not args.ignore_schedule:
                log("skip: no slot due (stop window or between slots)")
                return 0
            due = (now.replace(second=0, microsecond=0), cfg.get("min_gap_minutes", 5))
        slot, every = due
        key = slot_key(slot)
        slots = load_slots()
        if slot_already_posted(slots, key) and not args.ignore_schedule:
            log(f"skip: slot {key} already posted")
            return 0
        last_ts, last_kind = last_post(slots)
        min_gap = timedelta(minutes=int(cfg.get("min_gap_minutes", 5))) - timedelta(seconds=30)
        if last_ts is not None and now - last_ts < min_gap and not args.ignore_schedule:
            log(f"skip: slot {key} last post {last_ts.isoformat(timespec='seconds')} is under the min gap")
            return 0
        if not args.dry_run and not os.environ.get("TG_BOT_TOKEN"):
            log("error: TG_BOT_TOKEN is missing (env and .env)")
            return 1

        result = None
        kind = args.kind or ""
        if kind not in ("amazon", "coupon"):
            ev = try_event()
            if ev:
                kind, result = "event", ev
                log(f"slot {key}: using pending sale-event {ev['item'].get('event_id')}")
        if result is None:
            kind = kind if kind in ("amazon", "coupon") else ("coupon" if last_kind == "amazon" else "amazon")
            result = try_kind(kind)
            if not result["ok"] and not args.kind:
                other = "amazon" if kind == "coupon" else "coupon"
                log(f"{kind} has nothing fresh for {key} ({result['error']}); trying {other}")
                result = try_kind(other)
                kind = other
            if not result["ok"]:
                log(f"skip: nothing fresh for {key} ({result['error']})")
                return 0

        item = result["item"]
        summary = summarize(kind, item)
        if args.dry_run:
            payload = {
                "dry_run": True,
                "kind": kind,
                "slot": key,
                "every_min": every,
                "text": item.get("text"),
                "asin": item.get("asin"),
                "discount_percent": item.get("discount_percent"),
                "store_key": item.get("store_key"),
                "image_path": item.get("image_path"),
                "event_id": item.get("event_id"),
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            log(f"dry-run would post {summary} slot={key}")
            return 0

        posted = publish(kind, item)
        if not posted.get("ok"):
            log(f"error posting {summary} slot={key}: {posted.get('error')}")
            return 1

        record_slot(slots, key, {
            "kind": kind,
            "asin": item.get("asin"),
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
