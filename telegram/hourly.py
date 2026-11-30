#!/usr/bin/env python3
"""Telegram posts to @promoredotme every 10 minutes, 24/7 (Asia/Riyadh).

Slots (1:1):
  :00 :20 :40  Amazon deal (text + affiliate link; product URL first)
  :10 :30 :50  Coupon (generated image + coupon-page link)

No quiet hours. A late run posts only the most recently due slot, and never
posts the same slot twice (slots.json ledger). If nothing qualifies, skip
rather than post a near-duplicate.

Usage:
  python3 hourly.py
  python3 hourly.py --dry-run
  python3 hourly.py --dry-run --ignore-schedule --kind amazon|coupon
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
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
# 1:1 grid: even tens = Amazon, odd = coupon (144/day, 72 of each).
SLOT_KIND_1_1 = {0: "amazon", 10: "coupon", 20: "amazon", 30: "coupon", 40: "amazon", 50: "coupon"}
# Fallback 2:1 when the coupon store pool cannot sustain 72 unique posts/day
# under the 6h per-store cooldown (capacity = stores * 4).
SLOT_KIND_2_1 = {0: "amazon", 10: "amazon", 20: "coupon", 30: "amazon", 40: "amazon", 50: "coupon"}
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
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def due_slot(now: datetime) -> datetime:
    """Most recently due 10-minute slot at or before now (Riyadh)."""
    minute = (now.minute // 10) * 10
    return now.replace(minute=minute, second=0, microsecond=0)


def coupon_daily_capacity() -> int:
    """Unique coupon posts/day the 6h store cooldown can support."""
    state = Path(os.environ.get("COUPONS_STATE_DIR", "/workspace/coupons")).resolve()
    candidates = [
        state / "demand.json",
        state / "cache" / "live_coupons.json",
        COUPONS_CODE / "demand.json",
        COUPONS_CODE / "coupons.json",
    ]
    stores: set[str] = set()
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            if "coupons" in data and isinstance(data["coupons"], list):
                for row in data["coupons"]:
                    if isinstance(row, dict) and row.get("store_key"):
                        stores.add(row["store_key"])
            else:
                stores.update(str(k) for k in data.keys() if k not in {"updated_at", "fetched_at"})
        elif isinstance(data, list):
            for row in data:
                if isinstance(row, dict) and row.get("store_key"):
                    stores.add(row["store_key"])
        if stores:
            break
    return len(stores) * 4  # 6-hour cooldown


def active_grid() -> dict:
    capacity = coupon_daily_capacity()
    if capacity < 72:
        return SLOT_KIND_2_1
    return SLOT_KIND_1_1


def kind_for(slot: datetime) -> str:
    return active_grid()[slot.minute]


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
    return f"coupon store={item.get('store_key')} image={item.get('image_path')}"


def try_kind(kind: str) -> dict:
    item = draft_amazon() if kind == "amazon" else draft_coupon()
    if item.get("error") or (kind == "amazon" and not item.get("asin")) or (
        kind == "coupon" and not item.get("store_key")
    ):
        return {"ok": False, "kind": kind, "error": item.get("error") or "no item", "item": item}
    if kind == "coupon" and not item.get("image_path"):
        return {"ok": False, "kind": kind, "error": "coupon missing image_path", "item": item}
    return {"ok": True, "kind": kind, "item": item}


def publish(kind: str, item: dict) -> dict:
    photo = item.get("image_path") if kind == "coupon" else None
    if photo and not Path(photo).is_file():
        return {"ok": False, "error": f"image not found: {photo}"}
    result = post_telegram(item["text"], photo)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or result}
    if kind == "amazon":
        mark_amazon(item["asin"])
    else:
        mark_coupon(item["store_key"])
    return {"ok": True, "message_id": result.get("message_id")}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="10-minute Telegram Amazon/coupon poster")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--ignore-schedule", action="store_true", help="Post even if this slot was already filled")
    parser.add_argument("--kind", choices=("amazon", "coupon"), help="Force kind (still uses the due slot key unless --ignore-schedule)")
    args = parser.parse_args(argv)

    load_dotenv()
    lock = acquire_lock()
    if lock is None:
        log("skip: another hourly.py is already running")
        return 0

    try:
        now = now_riyadh()
        slot = due_slot(now)
        grid = active_grid()
        kind = args.kind or grid[slot.minute]
        key = slot_key(slot)
        if grid is SLOT_KIND_2_1:
            log(f"grid=2:1 coupon daily capacity {coupon_daily_capacity()} < 72")
        slots = load_slots()
        if slot_already_posted(slots, key) and not args.ignore_schedule:
            log(f"skip: slot {key} already posted")
            return 0
        if not args.dry_run and not os.environ.get("TG_BOT_TOKEN"):
            log("error: TG_BOT_TOKEN is missing (env and .env)")
            return 1

        result = try_kind(kind)
        if not result["ok"]:
            log(f"skip: nothing qualifies for {key} {kind} ({result['error']})")
            return 0

        item = result["item"]
        summary = summarize(kind, item)
        if args.dry_run:
            payload = {
                "dry_run": True,
                "kind": kind,
                "slot": key,
                "text": item.get("text"),
                "asin": item.get("asin"),
                "discount_percent": item.get("discount_percent"),
                "store_key": item.get("store_key"),
                "image_path": item.get("image_path"),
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
            "message_id": posted.get("message_id"),
            "ts": now.isoformat(timespec="seconds"),
        })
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
