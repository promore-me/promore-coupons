#!/usr/bin/env python3
"""Long-running Telegram slot runner for GitHub Actions.

Wakes at each scheduled slot from schedule.json (peak-aware, 15-30 minute
gaps, no slots in stop windows) and posts it via hourly.py (slots.json
ledger). During active hours it also wakes at least every couple of minutes
so a newly synced sale campaign can be announced without waiting for the
next slot. In stop windows (sleeping hours) that poll is off and hourly.py
posts nothing, including a pending campaign announcement. The runner still
re-dispatches its successor on time. Pushes tg-state after every change,
and also runs the daily digest and Friday pin at their times. After about
5h40m it exits so the workflow can
stay under the 6h job limit; a successor is dispatched ~15 minutes
before the deadline.

If another runner (started earlier) is still in progress, this process
waits and does not post, so a pre-dispatched successor can overlap
for setup without double-posting.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

RIYADH = timezone(timedelta(hours=3))
RUN_MINUTES = int(os.environ.get("RUN_MINUTES", "340"))  # 5h40m
REDISPATCH_REMAINING_MIN = int(os.environ.get("REDISPATCH_REMAINING_MIN", "15"))
POLL_OTHERS_SEC = 20
WAKE_GRACE_SEC = 5
REPO = os.environ.get("GITHUB_REPOSITORY", "promore-me/promore-coupons")
API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
RUN_ID = str(os.environ.get("GITHUB_RUN_ID") or "")
REF = os.environ.get("GITHUB_REF_NAME") or "main"
WORKFLOW_FILE = os.environ.get("TG_WORKFLOW_FILE", "telegram.yml")
STATE_ROOT = Path(os.environ.get("TG_STATE_ROOT") or Path(os.environ.get("TELEGRAM_STATE_DIR", "state/telegram")).resolve().parent)
APP_ROOT = Path(os.environ.get("TG_APP_ROOT") or Path(__file__).resolve().parent.parent)
HOURLY = APP_ROOT / "telegram" / "hourly.py"
DIGEST = APP_ROOT / "telegram" / "digest.py"
PIN = APP_ROOT / "telegram" / "channel_meta.py"
SHARE = APP_ROOT / "telegram" / "share_post.py"
JOINS = APP_ROOT / "telegram" / "joins.py"
OPS_PATH = STATE_ROOT / "telegram" / "ops.json"
SLOTS_PATH = STATE_ROOT / "telegram" / "slots.json"
STATE_ADD_PATHS = (
    "telegram", "amazon-deals", "coupons", "README.md", ".gitignore", "team-log.md",
)
MAX_IDLE_SLEEP_SEC = int(os.environ.get("MAX_IDLE_SLEEP_SEC", "1800"))
# A new event_pending.json / active campaign should not wait out a whole slot.
CAMPAIGN_POLL_SEC = int(os.environ.get("CAMPAIGN_POLL_SEC", "120"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import schedule as sched  # noqa: E402
PYTHON = sys.executable or "/usr/bin/python3"


def now_riyadh() -> datetime:
    return datetime.now(RIYADH)


def _redact(text) -> str:
    s = str(text)
    for key in ("TG_BOT_TOKEN", "GITHUB_TOKEN", "GH_TOKEN", "ALIEXPRESS_APP_SECRET", "ALIEXPRESS_APP_KEY"):
        tok = os.environ.get(key) or ""
        if tok:
            s = s.replace(tok, "***")
    s = re.sub(r"bot[0-9]{6,}:[A-Za-z0-9_-]{20,}", "bot***", s)
    s = re.sub(r"\b(ghp_|gho_|ghu_|ghs_|ghr_|github_pat_)[A-Za-z0-9_]+", r"\1***", s)
    return s


def log(msg: str) -> None:
    stamp = now_riyadh().strftime("%Y-%m-%d %H:%M:%S %z")
    print(f"{stamp} runner: {_redact(msg)}", flush=True)


def _token() -> str:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""


def _api(method: str, path: str, body: dict | None = None, timeout: int = 30):
    token = _token()
    if not token:
        raise RuntimeError("GITHUB_TOKEN missing")
    url = f"{API}{path}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "promore-telegram-runner",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
        raise RuntimeError(_redact(f"HTTP {exc.code} {method} {path}: {raw[:200]}")) from None


def _is_runner_run(run: dict) -> bool:
    name = f"{run.get('display_title') or ''} {run.get('name') or ''}".lower()
    if "telegram-runner" in name or "telegram runner" in name:
        return True
    event = (run.get("event") or "").lower()
    # Older run-name values, or a missing display_title, still count as a
    # runner when this is a workflow_dispatch that is not a oneshot job.
    if event == "workflow_dispatch":
        if any(tag in name for tag in ("watchdog", "digest", "pin", "oneshot", "telegram-post", "telegram-schedule")):
            return False
        if "runner" in name:
            return True
        if name.strip() in ("telegram post", "telegram-post", ""):
            return True
    return False


class RunnerListError(RuntimeError):
    pass


def list_runner_runs(statuses: tuple[str, ...] = ("in_progress", "queued")) -> list[dict]:
    found: list[dict] = []
    seen: set[int] = set()
    errors = 0
    for status in statuses:
        path = f"/repos/{REPO}/actions/workflows/{WORKFLOW_FILE}/runs?status={status}&per_page=20"
        try:
            _st, data = _api("GET", path)
        except Exception as exc:
            log(f"warn: list runs ({status}): {exc}")
            errors += 1
            continue
        for run in data.get("workflow_runs") or []:
            rid = run.get("id")
            if rid in seen or not _is_runner_run(run):
                continue
            seen.add(rid)
            found.append(run)
    if errors == len(statuses):
        raise RunnerListError("could not list workflow runs")
    return found


def earlier_runners_exist() -> bool:
    # Fail closed: if we cannot see other runs, do not post (avoids two primaries).
    try:
        runs = list_runner_runs()
    except RunnerListError as exc:
        log(f"warn: {exc}; not posting until listing works")
        return True
    mine = int(RUN_ID) if RUN_ID.isdigit() else 0
    for run in runs:
        rid = int(run.get("id") or 0)
        if mine and rid == mine:
            continue
        # An earlier (or already-running) runner should keep the posting lock.
        if not mine or rid < mine:
            return True
        # A newer queued/in-progress successor should not post either while we are primary.
    return False


def dispatch_successor() -> bool:
    path = f"/repos/{REPO}/actions/workflows/{WORKFLOW_FILE}/dispatches"
    try:
        st, _ = _api("POST", path, {"ref": REF if REF != "tg-state" else "main", "inputs": {"job": "runner"}})
        # 204 No Content
        log(f"dispatched successor runner (HTTP {st})")
        return True
    except Exception as exc:
        log(f"error: successor dispatch failed: {exc}")
        return False


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(STATE_ROOT),
        check=check,
        text=True,
        capture_output=True,
    )


def _union_origin_ledgers() -> list[str]:
    """Merge origin/tg-state ledger JSON into the worktree (union, never wipe)."""
    try:
        import merge_state
        changed = merge_state.union_tree_with_origin(STATE_ROOT, "origin/tg-state")
        if changed:
            log("union-merged ledgers with origin: " + ", ".join(changed))
        return changed
    except Exception as exc:
        log(f"warn: ledger union: {exc}")
        return []


def pull_state() -> None:
    r = _git("fetch", "origin", "tg-state", check=False)
    if r.returncode != 0:
        log(f"warn: git fetch: {_redact(r.stderr or r.stdout)}")
        return
    # Always union ledgers first so a short local copy cannot hide remote history.
    _union_origin_ledgers()
    dirty = _git("status", "--porcelain", check=False)
    if (dirty.stdout or "").strip():
        return
    r = _git("merge", "--ff-only", "origin/tg-state", check=False)
    if r.returncode != 0:
        log(f"warn: git ff: {_redact(r.stderr or r.stdout)}")


def push_state(message: str) -> None:
    _git("add", "--", *STATE_ADD_PATHS, check=False)
    dirty = _git("diff", "--cached", "--quiet", check=False)
    if dirty.returncode == 0:
        return
    c = _git("commit", "-m", message, check=False)
    if c.returncode != 0:
        log(f"warn: git commit: {_redact(c.stderr or c.stdout)}")
        return
    for attempt in range(1, 4):
        _git("fetch", "origin", "tg-state", check=False)
        if _union_origin_ledgers():
            _git("add", "--", *STATE_ADD_PATHS, check=False)
            _git("commit", "--amend", "--no-edit", check=False)
        rb = _git("rebase", "origin/tg-state", check=False)
        if rb.returncode != 0:
            log(f"warn: rebase failed (attempt {attempt}); aborting rebase")
            _git("rebase", "--abort", check=False)
            # Union ledgers, then merge. On conflict, rewrite ledgers from both
            # sides so a short copy can never wipe posted history.
            _union_origin_ledgers()
            merged = _git("merge", "origin/tg-state", "-m", "merge tg-state", check=False)
            if merged.returncode != 0:
                _union_origin_ledgers()
                _git("checkout", "--ours", "--", "telegram/amazon_tmp.jpg", "telegram/event_tmp.jpg", "telegram/coupon_last_run.json", check=False)
                _git("add", "--", *STATE_ADD_PATHS, check=False)
                cm = _git("commit", "-m", "merge tg-state (union ledgers)", check=False)
                if cm.returncode != 0:
                    log(f"warn: merge commit failed: {_redact(cm.stderr or cm.stdout)}")
                    _git("merge", "--abort", check=False)
                    time.sleep(2)
                    continue
        p = _git("push", "origin", "HEAD:tg-state", check=False)
        if p.returncode == 0:
            log("pushed tg-state")
            return
        log(f"warn: git push attempt {attempt}: {_redact(p.stderr or p.stdout)}")
        time.sleep(2)
    log("error: could not push tg-state after retries")


def load_ops() -> dict:
    if not OPS_PATH.is_file():
        return {}
    try:
        data = json.loads(OPS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_ops(data: dict) -> None:
    OPS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OPS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OPS_PATH)


def run_py(script: Path, extra: list[str] | None = None) -> int:
    cmd = [PYTHON, str(script), *(extra or [])]
    proc = subprocess.run(cmd, check=False)
    return proc.returncode


def open_slot_key(now: datetime) -> str | None:
    """Key of the due, still-unfilled schedule slot (digest/share take one so
    they never land within the 15-minute gap of a deal post)."""
    try:
        due = sched.due_slot(sched.load_config(), now)
    except Exception as exc:
        log(f"warn: schedule: {exc}")
        return None
    if not due:
        return None
    key = due[0].strftime("%Y-%m-%dT%H:%M")
    try:
        ledger = json.loads(SLOTS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        ledger = {}
    if key in (ledger.get("posted_slots") or {}):
        return None
    return key


def record_slot(key: str, kind: str, now: datetime) -> None:
    try:
        ledger = json.loads(SLOTS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        ledger = {}
    ledger.setdefault("posted_slots", {})[key] = {"kind": kind, "ts": now.isoformat(timespec="seconds")}
    SLOTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SLOTS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(SLOTS_PATH)


def maybe_digest_or_pin(now: datetime) -> str | None:
    """Run digest/pin when due. Returns a short label if something ran."""
    ops = load_ops()
    day = now.strftime("%Y-%m-%d")
    # Digest: 21:32 Riyadh.
    if now.hour > 21 or (now.hour == 21 and now.minute >= 32):
        digest = ops.setdefault("digest", {})
        slot = open_slot_key(now)
        if day not in digest and slot:
            log(f"running daily digest in slot {slot}")
            rc = run_py(DIGEST)
            digest[day] = {"ts": now.isoformat(timespec="seconds"), "exit": rc}
            save_ops(ops)
            if rc == 0:
                record_slot(slot, "digest", now)
            return "digest"
    # Daily "share the channel" post: first slot between 19:00 and 21:29 Riyadh.
    if now.hour in (19, 20) or (now.hour == 21 and now.minute < 30):
        share = ops.setdefault("share", {})
        slot = open_slot_key(now)
        if day not in share and slot:
            log(f"running daily share post in slot {slot}")
            rc = run_py(SHARE)
            share[day] = {"ts": now.isoformat(timespec="seconds"), "exit": rc}
            save_ops(ops)
            if rc == 0:
                record_slot(slot, "share", now)
            return "share"
    # Friday pin: 09:02 Riyadh, before the 10:00 window. This edits the existing
    # welcome and re-pins it with disable_notification, so it does not ping
    # subscribers. It is not a channel post.
    if now.weekday() == 4 and (now.hour > 9 or (now.hour == 9 and now.minute >= 2)):
        pin = ops.setdefault("pin", {})
        if day not in pin:
            log("running Friday pin refresh")
            rc = run_py(PIN, ["--refresh-pin"])
            pin[day] = {"ts": now.isoformat(timespec="seconds"), "exit": rc}
            save_ops(ops)
            return "pin"
    return None


def seconds_until_next_wake(now: datetime) -> tuple[float, str]:
    """Seconds to the next schedule slot (or Friday 09:02 pin).

    Capped at 30 minutes. During active hours, also capped at CAMPAIGN_POLL_SEC
    so a campaign file synced mid-slot is announced without waiting for the
    next grid time. During sleeping hours that poll stays off: a pending
    announcement waits for the next active slot instead of pinging overnight.
    """
    targets: list[tuple[datetime, str]] = []
    in_hours = False
    try:
        cfg = sched.load_config()
        in_hours = sched.in_active_hours(cfg, now)
        nxt = sched.next_slot(cfg, now)
        if nxt:
            targets.append((nxt[0] + timedelta(seconds=WAKE_GRACE_SEC), f"slot {nxt[0].strftime('%a %H:%M')} (every {nxt[1]}m)"))
    except Exception as exc:
        log(f"warn: schedule: {exc}; falling back to 15-minute wakes")
        minute = (now.minute // 15) * 15
        slot = now.replace(minute=minute, second=0, microsecond=0)
        targets.append((slot + timedelta(minutes=15, seconds=WAKE_GRACE_SEC), "fallback 15m"))
    if now.weekday() == 4:
        pin_at = now.replace(hour=9, minute=2, second=0, microsecond=0)
        if now < pin_at:
            targets.append((pin_at, "Friday pin"))
    if not targets:
        cap = CAMPAIGN_POLL_SEC if in_hours else MAX_IDLE_SLEEP_SEC
        return float(min(MAX_IDLE_SLEEP_SEC, cap)), "idle"
    when, label = min(targets)
    secs = (when - now).total_seconds()
    if secs > MAX_IDLE_SLEEP_SEC:
        secs, label = float(MAX_IDLE_SLEEP_SEC), f"idle check (next {label})"
    if in_hours and secs > CAMPAIGN_POLL_SEC:
        return float(CAMPAIGN_POLL_SEC), f"campaign check (next {label})"
    return max(1.0, secs), label


def configure_git() -> None:
    _git("config", "user.name", "github-actions[bot]", check=False)
    _git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com", check=False)


def main() -> int:
    deadline = time.monotonic() + RUN_MINUTES * 60
    redispatched = False
    configure_git()
    log(f"start run_id={RUN_ID} until {RUN_MINUTES}m (redispactch at {REDISPATCH_REMAINING_MIN}m remaining)")
    pull_state()

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            log("deadline reached, exiting")
            break
        if not redispatched and remaining <= REDISPATCH_REMAINING_MIN * 60:
            redispatched = dispatch_successor()
            if not redispatched:
                # Try once more at the end; keep posting until deadline.
                pass

        if earlier_runners_exist():
            log("another runner is primary; waiting")
            time.sleep(min(POLL_OTHERS_SEC, max(1, remaining)))
            continue

        pull_state()
        # Join-source counts (chat_member updates); never blocks posting.
        try:
            run_py(JOINS)
        except Exception as exc:
            log(f"warn: joins.py: {exc}")
        now = now_riyadh()
        kind = maybe_digest_or_pin(now)
        if kind:
            push_state(f"chore(state): telegram {kind} {now.strftime('%Y-%m-%dT%H:%MZ')}")
        else:
            rc = run_py(HOURLY)
            if rc != 0:
                log(f"hourly.py exit {rc}")
            push_state(f"chore(state): telegram run {now.strftime('%Y-%m-%dT%H:%MZ')}")

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if not redispatched and remaining <= REDISPATCH_REMAINING_MIN * 60:
            redispatched = dispatch_successor()
        wake, label = seconds_until_next_wake(now_riyadh())
        if not redispatched:
            # Wake in time to dispatch the successor even across a long stop window.
            until_redispatch = remaining - REDISPATCH_REMAINING_MIN * 60
            if until_redispatch > 0 and until_redispatch < wake:
                wake, label = until_redispatch, "successor dispatch"
        wake = max(1.0, min(wake, remaining))
        log(f"sleep {int(wake)}s until {label}")
        time.sleep(wake)

    if not redispatched:
        # Final attempt so a failed mid-run dispatch does not leave a gap.
        # The successor waits if this process has not exited yet; we exit now.
        dispatch_successor()
    log("exit")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        log(f"error: {exc}")
        sys.exit(1)
