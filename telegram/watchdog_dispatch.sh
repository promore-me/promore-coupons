#!/bin/bash
# If no Telegram runner is in_progress or queued, dispatch one.
# Safe to call often from the box (X routines) or from the Actions watchdog job.
# Never prints tokens or Authorization headers. No set -x.
set -euo pipefail
set +x

if [ -z "${WATCHDOG_ALLOW_IN_ACTIONS:-}" ] && [ "${GITHUB_ACTIONS:-}" = "true" ] && [ "${WATCHDOG_FROM_WORKFLOW:-}" != "1" ]; then
  exit 0
fi

TOKEN="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
if [ -z "$TOKEN" ]; then
  echo "watchdog: no token, skip" >&2
  exit 0
fi

REPO="${GITHUB_REPOSITORY:-promore-me/promore-coupons}"
API="${GITHUB_API_URL:-https://api.github.com}"
WORKFLOW="${TG_WORKFLOW_FILE:-telegram.yml}"
REF="${TG_DISPATCH_REF:-main}"

# Writes body to $1, prints HTTP status code on stdout.
api_code() {
  local dest="$1" method="$2" path="$3"
  if [ "$#" -ge 4 ]; then
    curl -sS -o "$dest" -w "%{http_code}" \
      -X "$method" \
      -H "Authorization: Bearer ${TOKEN}" \
      -H "Accept: application/vnd.github+json" \
      -H "X-GitHub-Api-Version: 2022-11-28" \
      -H "User-Agent: promore-telegram-watchdog" \
      -H "Content-Type: application/json" \
      --data-binary @"$4" \
      "${API}${path}" || echo "000"
  else
    curl -sS -o "$dest" -w "%{http_code}" \
      -X "$method" \
      -H "Authorization: Bearer ${TOKEN}" \
      -H "Accept: application/vnd.github+json" \
      -H "X-GitHub-Api-Version: 2022-11-28" \
      -H "User-Agent: promore-telegram-watchdog" \
      "${API}${path}" || echo "000"
  fi
}

runner_active=0
list_ok=0
body="$(mktemp)"
cleanup() { rm -f "$body" "${payload:-}"; }
trap cleanup EXIT

for status in in_progress queued; do
  code="$(api_code "$body" GET "/repos/${REPO}/actions/workflows/${WORKFLOW}/runs?status=${status}&per_page=20")"
  if [ "$code" != "200" ]; then
    echo "watchdog: list runs (${status}) HTTP ${code}" >&2
    continue
  fi
  list_ok=1
  count=$(python3 -c '
import json,sys
data=json.load(open(sys.argv[1], encoding="utf-8"))
n=0
for run in data.get("workflow_runs") or []:
    name=f"{run.get("display_title") or ""} {run.get("name") or ""}".lower()
    event=(run.get("event") or "").lower()
    if "telegram-runner" in name or "telegram runner" in name:
        n+=1
        continue
    if event == "workflow_dispatch":
        if any(tag in name for tag in ("watchdog", "digest", "pin", "oneshot", "telegram-post", "telegram-schedule")):
            continue
        if "runner" in name or name.strip() in ("telegram post", "telegram-post", ""):
            n+=1
print(n)
' "$body")
  if [ "${count:-0}" -gt 0 ]; then
    runner_active=1
    break
  fi
done

if [ "$list_ok" != "1" ]; then
  echo "watchdog: could not list runs; not dispatching" >&2
  exit 0
fi

if [ "$runner_active" -eq 1 ]; then
  echo "watchdog: runner already in progress or queued"
  exit 0
fi

payload="$(mktemp)"
printf '%s' "{\"ref\":\"${REF}\",\"inputs\":{\"job\":\"runner\"}}" > "$payload"
code="$(api_code "$body" POST "/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches" "$payload")"
if [ "$code" = "204" ] || [ "$code" = "200" ]; then
  echo "watchdog: dispatched Telegram runner"
  exit 0
fi
echo "watchdog: dispatch failed HTTP ${code}" >&2
exit 1
