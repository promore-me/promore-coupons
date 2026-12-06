#!/usr/bin/env python3
"""No-AI Telegram posting health check for GitHub Actions.

Exit 0 and stay silent when healthy. Exit 1 with a clear message when not.
Never prints tokens. Use --no-dispatch for a read-only check.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schedule as sched  # noqa: E402

REPO = os.environ.get("GITHUB_REPOSITORY", "promore-me/promore-coupons")
API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
WORKFLOW_FILE = os.environ.get("TG_WORKFLOW_FILE", "telegram.yml")
REF = os.environ.get("TG_DISPATCH_REF", "main")
FAIL_CONCLUSIONS = frozenset({"failure", "timed_out"})
# Two newest completed runner runs both failed.
REPEATED_FAIL_COUNT = 2


def _redact(text) -> str:
    s = str(text)
    for key in ("TG_BOT_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        tok = os.environ.get(key) or ""
        if tok:
            s = s.replace(tok, "***")
    s = re.sub(r"bot[0-9]{6,}:[A-Za-z0-9_-]{20,}", "bot***", s)
    s = re.sub(r"\b(ghp_|gho_|ghu_|ghs_|ghr_|github_pat_)[A-Za-z0-9_]+", r"\1***", s)
    return s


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
            "User-Agent": "promore-telegram-health",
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
    if event == "workflow_dispatch":
        if any(tag in name for tag in ("watchdog", "digest", "pin", "oneshot", "telegram-post", "telegram-schedule")):
            return False
        if "runner" in name:
            return True
        if name.strip() in ("telegram post", "telegram-post", ""):
            return True
    return False


def list_runs(status: str, per_page: int = 20) -> list[dict]:
    path = f"/repos/{REPO}/actions/workflows/{WORKFLOW_FILE}/runs?status={status}&per_page={per_page}"
    _st, data = _api("GET", path)
    return list(data.get("workflow_runs") or [])


def list_runners(statuses: tuple[str, ...] = ("in_progress", "queued", "waiting")) -> list[dict]:
    found: list[dict] = []
    seen: set[int] = set()
    errors = 0
    for status in statuses:
        try:
            runs = list_runs(status)
        except Exception:
            errors += 1
            continue
        for run in runs:
            rid = run.get("id")
            if rid in seen or not _is_runner_run(run):
                continue
            seen.add(rid)
            found.append(run)
    if errors == len(statuses):
        raise RuntimeError("could not list workflow runs")
    return found


def dispatch_runner() -> bool:
    path = f"/repos/{REPO}/actions/workflows/{WORKFLOW_FILE}/dispatches"
    try:
        st, _ = _api("POST", path, {"ref": REF, "inputs": {"job": "runner"}})
        return st in (200, 204)
    except Exception:
        return False


def repeated_runner_failures() -> str | None:
    try:
        runs = [r for r in list_runs("completed", per_page=30) if _is_runner_run(r)]
    except Exception as exc:
        return f"could not list completed runs ({exc})"
    recent = runs[:REPEATED_FAIL_COUNT]
    if len(recent) < REPEATED_FAIL_COUNT:
        return None
    if all((r.get("conclusion") or "") in FAIL_CONCLUSIONS for r in recent):
        parts = []
        for r in recent:
            parts.append(f"{r.get('id')}:{r.get('conclusion')}")
        return ", ".join(parts)
    return None


def _last_post(path: Path) -> datetime | None:
    return sched._last_post_from_ledger(path)


def ledger_path() -> Path:
    env = os.environ.get("TELEGRAM_STATE_DIR")
    if env:
        return Path(env) / "slots.json"
    return Path(__file__).resolve().parent / "slots.json"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Telegram posting health check (no AI)")
    ap.add_argument("--no-dispatch", action="store_true", help="read-only; never start a runner")
    args = ap.parse_args(argv)

    cfg = sched.load_config()
    now = datetime.now(sched.tz(cfg))
    slots = ledger_path()
    if not slots.is_file():
        print(f"UNHEALTHY: ledger not found: {slots}", file=sys.stderr)
        return 1
    last_post = _last_post(slots)

    try:
        active = list_runners()
    except Exception as exc:
        print(f"UNHEALTHY: could not list Telegram runners ({_redact(exc)})", file=sys.stderr)
        return 1

    dispatched = False
    if not active and not args.no_dispatch:
        dispatched = dispatch_runner()
        if not dispatched:
            # Still evaluate posts; missing runner is a problem in a stop window.
            pass

    runner_ok = bool(active) or dispatched
    every = sched.window_at(cfg, now)
    in_stop = every is None
    health = sched.health(cfg, last_post, now)
    stale = (not in_stop) and bool(health.get("overdue"))
    repeated = repeated_runner_failures()

    problems: list[str] = []
    if in_stop and not runner_ok:
        problems.append("stop window: no live or scheduled Telegram runner")
    if stale:
        last = health.get("last_post") or "none"
        missed = health.get("missed_slots")
        problems.append(
            f"stale last post ({last}); {missed} missed slots older than 15m "
            f"in a {every}m window"
        )
    if repeated:
        problems.append(f"repeated runner failures ({repeated})")

    if problems:
        print("UNHEALTHY: " + "; ".join(problems), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
