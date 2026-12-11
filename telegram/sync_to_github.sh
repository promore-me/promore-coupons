#!/bin/bash
# Push X marks (amazon-deals/posted.json, coupons/posted.json), the Amazon
# pool cache, and amazon_promo_codes.json to the tg-state branch of promore-me/promore-coupons.
# Safe to run after an X --mark or a pool refresh. Never prints tokens.
# Skips itself when running inside GitHub Actions.
set -euo pipefail

if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
  exit 0
fi
if [ -z "${GH_TOKEN:-}" ]; then
  echo "sync_to_github.sh: GH_TOKEN not set, skip" >&2
  exit 0
fi

# If this script exits later (success, clone fail, or no-op), still ping the runner watchdog.
_SYNC_DIR="$(cd "$(dirname "$0")" && pwd)"
_watchdog_on_exit() {
  if [ -x "$_SYNC_DIR/watchdog_dispatch.sh" ]; then
    "$_SYNC_DIR/watchdog_dispatch.sh" >/dev/null 2>&1 || true
  fi
}
trap _watchdog_on_exit EXIT


REPO="${TG_STATE_REPO:-promore-me/promore-coupons}"
BRANCH="${TG_STATE_BRANCH:-tg-state}"
AMAZON_SRC="${AMAZON_STATE_DIR:-/workspace/amazon-deals}"
COUPONS_SRC="${COUPONS_STATE_DIR:-/workspace/coupons}"
WORKDIR=$(mktemp -d)
cleanup() { rm -rf "$WORKDIR"; }
trap cleanup EXIT

export GIT_TERMINAL_PROMPT=0
# Use gh so the token never appears in a remote URL in logs.
if ! gh repo clone "$REPO" "$WORKDIR" -- --branch "$BRANCH" --depth 1 --quiet >/dev/null 2>&1; then
  echo "sync_to_github.sh: could not clone $REPO@$BRANCH" >&2
  exit 0
fi

mkdir -p "$WORKDIR/amazon-deals" "$WORKDIR/coupons"
copy_if() {
  local src="$1" dest="$2"
  if [ -f "$src" ]; then
    mkdir -p "$(dirname "$dest")"
    cp -f "$src" "$dest"
  fi
}
copy_if "$AMAZON_SRC/posted.json" "$WORKDIR/amazon-deals/posted.json"
copy_if "$AMAZON_SRC/pool_cache.json" "$WORKDIR/amazon-deals/pool_cache.json"
# Active Amazon.sa promo codes for deal posts (no secrets). Canonical file lives on the box.
PROMO_SRC="${AMAZON_PROMO_CODES:-/workspace/social/state/amazon_promo_codes.json}"
copy_if "$PROMO_SRC" "$WORKDIR/amazon-deals/amazon_promo_codes.json"
copy_if "$COUPONS_SRC/posted.json" "$WORKDIR/coupons/posted.json"
copy_if "$COUPONS_SRC/demand.json" "$WORKDIR/coupons/demand.json"
# Secret-free AliExpress product pool (affiliate links already generated on the PC).
ALI_SRC="${ALIEXPRESS_STATE_DIR:-/workspace/aliexpress}"
copy_if "$ALI_SRC/pool_cache.json" "$WORKDIR/aliexpress/pool_cache.json"

# Sale-event announcements: pull runner marks, push a pending caption only if not yet posted.
TG_SRC="${TELEGRAM_STATE_DIR:-/workspace/telegram}"
mkdir -p "$TG_SRC" "$WORKDIR/telegram"
if [ -f "$WORKDIR/telegram/event_posted.json" ]; then
  cp -f "$WORKDIR/telegram/event_posted.json" "$TG_SRC/event_posted.json"
fi
if [ -f "$TG_SRC/event_pending.json" ]; then
  already=0
  if [ -f "$TG_SRC/event_posted.json" ]; then
    eid=$(python3 -c 'import json,sys; print((json.load(open(sys.argv[1],encoding="utf-8")) or {}).get("event_id") or "")' "$TG_SRC/event_pending.json" 2>/dev/null || true)
    if [ -n "$eid" ] && python3 -c 'import json,sys
rows=(json.load(open(sys.argv[1],encoding="utf-8")) or {}).get("posted") or []
sys.exit(0 if any((r or {}).get("event_id")==sys.argv[2] for r in rows) else 1)' "$TG_SRC/event_posted.json" "$eid" 2>/dev/null; then
      already=1
    fi
  fi
  if [ "$already" -eq 0 ]; then
    cp -f "$TG_SRC/event_pending.json" "$WORKDIR/telegram/event_pending.json"
  else
    rm -f "$TG_SRC/event_pending.json"
  fi
fi
# Live sale campaigns (Amazon and AliExpress). Kept after the first announcement
# so hourly.py can post reminders until ends_at. No secrets in this file.
copy_if "$TG_SRC/active_campaigns.json" "$WORKDIR/telegram/active_campaigns.json"

cd "$WORKDIR"
git config user.name "ProMore sync"
git config user.email "promore-me@users.noreply.github.com"
git add amazon-deals/posted.json amazon-deals/pool_cache.json amazon-deals/amazon_promo_codes.json coupons/posted.json coupons/demand.json telegram/event_pending.json telegram/active_campaigns.json aliexpress/pool_cache.json 2>/dev/null || true
if git diff --cached --quiet; then
  exit 0
fi
git commit -m "sync: X marks and pool cache from box $(date -u +%Y-%m-%dT%H:%MZ)" >/dev/null
git push origin "$BRANCH" >/dev/null
echo "sync_to_github.sh: pushed X marks / pool cache to $BRANCH"
