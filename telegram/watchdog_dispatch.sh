#!/bin/bash
# If no Telegram runner is in_progress or queued, dispatch one.
# Safe to call often from the box (X routines) or from the Actions watchdog job.
# Never prints tokens or Authorization headers. No set -x.
set -euo pipefail
set +x

if [ -z "${WATCHDOG_ALLOW_IN_ACTIONS:-}" ] && [ "${GITHUB_ACTIONS:-}" = "true" ] && [ "${WATCHDOG_FROM_WORKFLOW:-}" != "1" ]; then
  # Python hooks no-op inside Actions; the workflow watchdog job sets WATCHDOG_FROM_WORKFLOW=1.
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

auth_header() { printf 'Authorization: Bearer %s' "$TOKEN"; }

api() {
  # Usage: api METHOD PATH [data-file]
  # Prints body to stdout, HTTP code to fd 3 when requested via return var.
  local method="$1" path="$2"
  local out code
  out="$(mktemp)"
  if [ "$#" -ge 3 ]; then
    code=$(curl -sS -o "$out" -w "%{http_code}" \
      -X "$method" \
      -H "$(auth_header)" \
      -H "Accept: application/vnd.github+json" \
      -H "X-GitHub-Api-Version: 2022-11-28" \
      -H "User-Agent: promore-telegram-watchdog" \
      -H "Content-Type: application/json" \
      --data-binary @"$3" \
      "$API$path" || true)
  else
    code=$(curl -sS -o "$out" -w "%{http_code}" \
      -X "$method" \
      -H "$(auth_header)" \
      -H "Accept: application/vnd.github+json" \
      -H "X-GitHub-Api-Version: 2022-11-28" \
      -H "User-Agent: promore-telegram-watchdog" \
      "$API$path" || true)
  fi
  HTTP_CODE="$code"
  cat "$out"
  rm -f "$out"
}

is_runner() {
  # stdin: one JSON run object or a display/name string
  python3 -c '
import json,sys
raw=sys.stdin.read()
try:
    obj=json.loads(raw)
    name=f"{obj.get("display_title") or ""} {obj.get("name") or ""}".lower()
except Exception:
    name=raw.lower()
sys.exit(0 if ("telegram-runner" in name or "telegram runner" in name) else 1)
'
}

runner_active=0
for status in in_progress queued; do
  body="$(api GET "/repos/${REPO}/actions/workflows/${WORKFLOW}/runs?status=${status}&per_page=20")"
  if [ "${HTTP_CODE}" != "200" ]; then
    echo "watchdog: list runs (${status}) HTTP ${HTTP_CODE}" >&2
    continue
  fi
  # Count matching runner runs without printing payloads that might be huge
  count=$(printf '%s' "$body" | python3 -c '
import json,sys
data=json.load(sys.stdin)
n=0
for run in data.get("workflow_runs") or []:
    name=f"{run.get("display_title") or ""} {run.get("name") or ""}".lower()
    if "telegram-runner" in name or "telegram runner" in name:
        n+=1
print(n)
')
  if [ "${count:-0}" -gt 0 ]; then
    runner_active=1
    break
  fi
done

if [ "$runner_active" -eq 1 ]; then
  echo "watchdog: runner already in progress or queued"
  exit 0
fi

payload="$(mktemp)"
printf '%s' "{\"ref\":\"${REF}\",\"inputs\":{\"job\":\"runner\"}}" > "$payload"
body="$(api POST "/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches" "$payload")"
rm -f "$payload"
if [ "${HTTP_CODE}" = "204" ] || [ "${HTTP_CODE}" = "200" ]; then
  echo "watchdog: dispatched Telegram runner"
  exit 0
fi
echo "watchdog: dispatch failed HTTP ${HTTP_CODE}" >&2
exit 1
