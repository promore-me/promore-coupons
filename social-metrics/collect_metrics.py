#!/usr/bin/env python3
"""Daily zero-LLM metrics snapshot for ProMore accounts.

Writes /workspace/social/metrics/YYYY-MM-DD.json and metrics/latest_summary.md.
Never prints tokens or keys. Safe to run from box cron (see cron.txt / run.sh).

Sources:
  Telegram  — Bot API getChatMemberCount + tg-state:telegram/joins.json (via gh)
  Buffer    — GraphQL aggregated + per-post metrics (IG, Threads, X)
  X followers — public fxtwitter profile (no X API key on the box)
Does not call getUpdates (that would steal the GitHub Actions offset).
Does not post, edit, or rotate invite links.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Defaults are the box layout; GitHub Actions overrides them via env (see metrics.yml).
HERE = Path(os.environ.get("SOCIAL_DIR") or "/workspace/social")
TG_DIR = Path(os.environ.get("TG_DIR") or "/workspace/telegram")
X_GROWTH_STATS = Path(os.environ.get("X_GROWTH_STATS") or "/workspace/x-growth/weekly_stats.json")
METRICS = HERE / "metrics"
STATE = HERE / "state"
LOGS = HERE / "logs"
RIYADH = timezone(timedelta(hours=3))

ORG_ID = "6118ebd7632edb47b44f5084"
CH = {
    "instagram": "6118ec14db64ddcba09dc6cd",
    "threads": "6b0db4618541f09ecbf95544",
    "twitter": "6b0c729f8541f09ecbe855db",
}
CH_BY_ID = {v: k for k, v in CH.items()}
TG_CHAT_ID = -1001123125395

# Named invite links from /workspace/telegram/invite_links.json (join-source tracking)
INVITE_ROLES = {
    "digest": "threads_posts",          # used in Threads captions
    "directories": "ig_bio",            # suggested Instagram bio link
    "x-bio": "x_bio",                   # originally X bio; also cited as Threads bio
    "x-posts": "x_replies_and_posts",
    "x-pinned": "x_pinned",
    "website": "website",
    "share-post": "tg_share_post",
    "partners": "partners",
    "username/search": "username_or_search",
    "folder": "folder_invite",
    "join-request": "join_request",
    "unnamed-link": "unnamed_link",
    "x-coupon-a": "x_coupon_ab_arm_a",
    "x-coupon-b": "x_coupon_ab_arm_b",
}

STATE_KIND = {
    "coupon": "coupon",
    "x-coupon": "coupon",
    "amazon": "amazon",
    "x-amazon": "amazon",
    "reel": "reel",
    "roundup": "roundup",
    "cta": "telegram_card",
}


def now() -> datetime:
    return datetime.now(RIYADH)


def today() -> str:
    return now().strftime("%Y-%m-%d")


def redact(s) -> str:
    s = str(s)
    for k in ("TG_BOT_TOKEN", "BUFFER_API_KEY", "GH_TOKEN"):
        v = os.environ.get(k) or ""
        if v:
            s = s.replace(v, "***")
    s = re.sub(r"bot[0-9]{6,}:[A-Za-z0-9_-]{20,}", "bot***", s)
    s = re.sub(r"(Bearer )\S+", r"\1***", s)
    return s


def load_dotenv(path: Path) -> None:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))
    except OSError:
        pass


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


def iso_to_riyadh(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        t = s.replace("Z", "+00:00")
        return datetime.fromisoformat(t).astimezone(RIYADH)
    except Exception:
        return None


# ---------------------------------------------------------------- env / HTTP
def load_env() -> None:
    load_dotenv(HERE / ".env")
    load_dotenv(TG_DIR / ".env")


def tg_api(method: str, params: dict | None = None) -> dict:
    tok = os.environ.get("TG_BOT_TOKEN") or ""
    if not tok:
        return {"ok": False, "error": "TG_BOT_TOKEN missing"}
    url = f"https://api.telegram.org/bot{tok}/{method}"
    data = urllib.parse.urlencode(params or {}).encode() if params else None
    try:
        with urllib.request.urlopen(url, data=data, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"ok": False, "http": e.code, "error": redact(e.read().decode()[:400])}
    except Exception as e:
        return {"ok": False, "error": redact(e)}


def buffer_gql(query: str, variables: dict | None = None) -> dict:
    key = os.environ.get("BUFFER_API_KEY") or ""
    if not key:
        return {"errors": [{"message": "BUFFER_API_KEY missing"}]}
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = urllib.request.Request(
        "https://api.buffer.com",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"errors": [{"message": redact(e.read().decode()[:400]), "http": e.code}]}
    except Exception as e:
        return {"errors": [{"message": redact(e)}]}


# ---------------------------------------------------------------- telegram
def fetch_joins_json() -> tuple[dict | None, str | None]:
    """Read joins.json from the public tg-state branch. Never call getUpdates."""
    repo = "repos/promore-me/promore-coupons/contents/telegram/joins.json?ref=tg-state"
    env = os.environ.copy()
    try:
        p = subprocess.run(
            ["gh", "api", repo],
            capture_output=True,
            text=True,
            timeout=45,
            env=env,
        )
        if p.returncode != 0:
            return None, redact(p.stderr or p.stdout or f"gh exit {p.returncode}")[:300]
        raw = json.loads(p.stdout)
        return json.loads(base64.b64decode(raw["content"])), None
    except Exception as e:
        return None, redact(e)[:300]



def parse_abbr(s: str | None) -> int | None:
    if not s:
        return None
    s = str(s).strip().replace(",", "").replace("\xa0", "").replace(" ", "")
    if not s:
        return None
    mul = 1
    if s[-1] in "Kkك":
        mul, s = 1000, s[:-1]
    elif s[-1] in "Mmم":
        mul, s = 1_000_000, s[:-1]
    try:
        return int(float(s) * mul)
    except ValueError:
        return None


def _http_get(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ar,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def collect_telegram_posts(days: int = 7, max_pages: int = 40) -> dict:
    """Per-post views from the public preview https://t.me/s/promoredotme (not in Bot API)."""
    import html as htmlmod
    import time
    out = {"available": True, "source": "t.me/s/promoredotme", "posts": [], "pages": 0, "errors": []}
    cut = now() - timedelta(days=days)
    before = None
    seen = set()
    try:
        for _ in range(max_pages):
            url = "https://t.me/s/promoredotme" + (f"?before={before}" if before else "")
            html = _http_get(url)
            out["pages"] += 1
            blocks = list(re.finditer(
                r'<div class="tgme_widget_message[^"]*" data-post="([^"]+)"', html))
            if not blocks:
                break
            page_has_recent = False
            oldest = None
            for i, m in enumerate(blocks):
                start = m.start()
                end = blocks[i + 1].start() if i + 1 < len(blocks) else len(html)
                chunk = html[start:end]
                pid = m.group(1)
                if pid in seen:
                    continue
                seen.add(pid)
                mid = pid.split("/")[-1]
                vm = re.search(r'class="tgme_widget_message_views">([^<]+)', chunk)
                views = parse_abbr(vm.group(1) if vm else None)
                dtm = re.search(r'<time datetime="([^"]+)"', chunk)
                sent = iso_to_riyadh(dtm.group(1)) if dtm else None
                if sent and (oldest is None or sent < oldest):
                    oldest = sent
                if sent and sent < cut:
                    continue
                page_has_recent = True
                tm = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', chunk, re.S)
                raw = tm.group(1) if tm else ""
                text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", htmlmod.unescape(raw))).strip()
                kind = classify_text(text)
                out["posts"].append({
                    "id": mid,
                    "platform": "telegram",
                    "kind": kind,
                    "sent_at": sent.isoformat(timespec="seconds") if sent else None,
                    "hour_riyadh": sent.strftime("%H:00") if sent else None,
                    "url": f"https://t.me/{pid}",
                    "metrics": {"views": views},
                    "text80": text[:80],
                })
            bm = re.search(r'data-before="(\d+)"', html)
            if not page_has_recent or not bm or bm.group(1) == before:
                break
            before = bm.group(1)
            time.sleep(0.25)
    except Exception as e:
        out["errors"].append(redact(e)[:300])
    out["posts"].sort(key=lambda p: p.get("sent_at") or "", reverse=True)
    views = [p["metrics"]["views"] for p in out["posts"] if p.get("metrics", {}).get("views") is not None]
    out["totals"] = {
        "posts": len(out["posts"]),
        "views_sum": sum(views) if views else 0,
        "views_max": max(views) if views else 0,
        "views_median": sorted(views)[len(views) // 2] if views else 0,
    }
    return out


def collect_telegram() -> dict:
    out: dict = {
        "username": "promoredotme",
        "chat_id": TG_CHAT_ID,
        "members": None,
        "members_source": None,
        "post_views": {
            "available": True,
            "source": "t.me/s/promoredotme",
            "reason": "Bot API has no views; public channel preview does.",
        },
        "invite_link_counts_via_api": (
            "unavailable: ChatInviteLink has no join-count field; getChatInviteLink is not a Bot API method. "
            "Per-link joins come from chat_member updates already recorded by telegram/joins.py on GitHub Actions."
        ),
        "errors": [],
    }
    r = tg_api("getChatMemberCount", {"chat_id": TG_CHAT_ID})
    if r.get("ok"):
        out["members"] = r["result"]
        out["members_source"] = "getChatMemberCount"
    else:
        out["errors"].append(redact(r.get("error") or r))

    links = load_json(TG_DIR / "invite_links.json", {})
    out["invite_links"] = {
        name: {"url": url, "role": INVITE_ROLES.get(name, name)}
        for name, url in links.items()
    }

    joins, err = fetch_joins_json()
    if err:
        out["errors"].append(f"joins.json: {err}")
        joins = {}
    days = (joins or {}).get("days") or {}
    mc_hist = dict((joins or {}).get("member_count") or {})
    # keep the Actions once-a-day snapshot and also record the live count
    if out["members"] is not None:
        mc_hist[today()] = out["members"]
    out["member_count_history"] = dict(sorted(mc_hist.items())[-40:])
    out["joins_file_members"] = (joins or {}).get("members")
    out["joins_lag"] = (
        "joins.json is written by GitHub Actions and may lag a slot (~15–30 min). "
        "Live member count is from getChatMemberCount on this run."
    )

    def window(n_days: int) -> dict:
        start = (now().date() - timedelta(days=n_days - 1)).isoformat()
        joined: Counter = Counter()
        left = 0
        for d, v in days.items():
            if d >= start:
                joined.update(v.get("joined") or {})
                left += int(v.get("left") or 0)
        total = sum(joined.values())
        return {
            "since": start,
            "by_source": dict(joined.most_common()),
            "total": total,
            "left": left,
            "net": total - left,
        }

    out["joins_by_day_since_2026_12_01"] = {d: v for d, v in sorted(days.items()) if d >= "2026-12-01"}
    out["joins_today"] = window(1)
    out["joins_7d"] = window(7)
    posts = collect_telegram_posts(days=7)
    out["posts_7d"] = posts.get("posts") or []
    out["posts_totals"] = posts.get("totals") or {}
    out["posts_source"] = posts.get("source")
    out["posts_pages"] = posts.get("pages")
    if posts.get("errors"):
        out["errors"].extend(posts["errors"])
    return out


# ---------------------------------------------------------------- buffer + x followers
def metrics_map(items) -> dict:
    if not items:
        return {}
    return {m["type"]: m["value"] for m in items if "type" in m}


def classify_text(text: str) -> str:
    t = text or ""
    tl = t.lower()
    if t.strip().upper() == "TEST":
        return "other"
    if "ريلز" in t or re.search(r"\breels?\b", tl):
        return "reel"
    if "amazon.sa" in tl or "أمازون" in t:
        return "amazon"
    codes = len(re.findall(r"الكود\s*[:：]?\s*\S+", t))
    if codes >= 3 or "تجميعة" in t or "مجموعة كوبونات" in t:
        return "roundup"
    has_code = codes >= 1 or "#كوبون_خصم" in t
    is_tg_cta = ("t.me/" in tl) or (
        ("تيليجرام" in t or "تليجرام" in t)
        and any(w in t for w in ("انضم", "قناتنا", "البايو", "اشترك"))
    )
    if has_code:
        return "coupon"
    if is_tg_cta:
        return "telegram_card"
    if "كوبون" in t:
        return "coupon"
    return "other"


def load_state_events() -> list[dict]:
    events = []
    mapping = {
        "ig_posted.json": "instagram",
        "threads_posted.json": "threads",
    }
    for fname, platform in mapping.items():
        data = load_json(STATE / fname, {})
        for row in data.get("history") or []:
            ts = iso_to_riyadh(row.get("ts"))
            if not ts:
                continue
            events.append({
                "platform": platform,
                "ts": ts,
                "kind": STATE_KIND.get(row.get("kind") or "", row.get("kind") or "other"),
                "key": row.get("key"),
                "variant": row.get("variant"),
            })
    return events


def tag_post(platform: str, sent: datetime | None, text: str, events: list[dict]) -> str:
    if sent:
        best = None
        best_dt = timedelta(minutes=4)
        for ev in events:
            if ev["platform"] != platform:
                continue
            delta = abs(ev["ts"] - sent)
            if delta <= best_dt:
                best, best_dt = ev, delta
        if best:
            return best["kind"]
    return classify_text(text)


def collect_buffer() -> dict:
    out = {
        "available": bool(os.environ.get("BUFFER_API_KEY")),
        "channels": {},
        "aggregates_7d": {},
        "posts_7d": [],
        "metrics_note": (
            "Free Buffer plan: aggregate window last 31 days. Per-post metrics refresh about once a day "
            "and can lag the network by up to ~24h (new posts often show 0 or null until then)."
        ),
        "follower_counts_via_buffer": "unavailable: Channel type has no follower field on the GraphQL API.",
        "errors": [],
    }
    if not out["available"]:
        out["errors"].append("BUFFER_API_KEY missing")
        return out

    end = datetime.now(timezone.utc).replace(microsecond=0)
    start = end - timedelta(days=7)
    start_s, end_s = start.strftime("%Y-%m-%dT%H:%M:%SZ"), end.strftime("%Y-%m-%dT%H:%M:%SZ")

    q_ch = """query($id: OrganizationId!){
      channels(input:{organizationId:$id}){
        id name displayName service type isDisconnected isLocked externalLink timezone
      }
    }"""
    ch = buffer_gql(q_ch, {"id": ORG_ID})
    if ch.get("errors"):
        out["errors"].append(redact(ch["errors"]))
    else:
        for c in (ch.get("data") or {}).get("channels") or []:
            out["channels"][c.get("service") or c["id"]] = {
                "id": c["id"],
                "name": c.get("name"),
                "displayName": c.get("displayName"),
                "type": c.get("type"),
                "disconnected": bool(c.get("isDisconnected")),
                "locked": bool(c.get("isLocked")),
                "url": c.get("externalLink"),
            }

    q_agg = """query($input: AggregatedPostMetricsInput!){
      aggregatedPostMetrics(input:$input){
        metricsUpdatedAt
        metrics { type name unit value }
      }
    }"""
    for label, extra in {
        "all": {},
        "instagram": {"channelIds": [CH["instagram"]]},
        "threads": {"channelIds": [CH["threads"]]},
        "twitter": {"channelIds": [CH["twitter"]]},
    }.items():
        r = buffer_gql(q_agg, {"input": {
            "organizationId": ORG_ID,
            "startDateTime": start_s,
            "endDateTime": end_s,
            **extra,
        }})
        if r.get("errors"):
            out["errors"].append(f"agg {label}: {redact(r['errors'])}")
            continue
        node = (r.get("data") or {}).get("aggregatedPostMetrics") or {}
        out["aggregates_7d"][label] = {
            "metricsUpdatedAt": node.get("metricsUpdatedAt"),
            "metrics": metrics_map(node.get("metrics")),
        }

    q_posts = """query($input: PostsInput!, $after: String, $first: Int){
      posts(input:$input, after:$after, first:$first){
        pageInfo { endCursor hasNextPage }
        edges { node {
          id status text sentAt dueAt channelId channelService externalLink
          metricsUpdatedAt metrics { type unit value }
        } }
      }
    }"""
    events = load_state_events()
    after = None
    raw_posts = []
    for _ in range(5):
        r = buffer_gql(q_posts, {
            "input": {
                "organizationId": ORG_ID,
                "filter": {
                    "status": ["sent"],
                    "dueAt": {"start": start_s, "end": end_s},
                },
                "sort": [{"field": "dueAt", "direction": "desc"}],
            },
            "after": after,
            "first": 100,
        })
        if r.get("errors"):
            out["errors"].append(f"posts: {redact(r['errors'])}")
            break
        conn = (r.get("data") or {}).get("posts") or {}
        for e in conn.get("edges") or []:
            raw_posts.append(e["node"])
        info = conn.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            break
        after = info.get("endCursor")

    cut = now() - timedelta(days=7)
    posts = []
    for n in raw_posts:
        sent = iso_to_riyadh(n.get("sentAt") or n.get("dueAt"))
        if sent and sent < cut:
            continue
        platform = CH_BY_ID.get(n.get("channelId") or "", n.get("channelService") or "unknown")
        if platform == "twitter":
            platform = "x"
        text = n.get("text") or ""
        kind = tag_post(
            "instagram" if platform == "instagram" else "threads" if platform == "threads" else "x",
            sent,
            text,
            # state platforms are instagram/threads only; X is classified from text
            events if platform != "x" else [],
        )
        if platform == "x":
            kind = classify_text(text)
        hour = sent.strftime("%H:00") if sent else None
        posts.append({
            "id": n.get("id"),
            "platform": platform,
            "kind": kind,
            "sent_at": sent.isoformat(timespec="seconds") if sent else n.get("sentAt"),
            "hour_riyadh": hour,
            "url": n.get("externalLink"),
            "metrics_updated_at": n.get("metricsUpdatedAt"),
            "metrics": metrics_map(n.get("metrics")),
            "text80": text.replace("\n", " ")[:80],
        })
    out["posts_7d"] = posts
    return out


def _stale_x_followers() -> dict | None:
    """Last known count from our snapshots or the hand seed, if live fetch fails."""
    hist = []
    if METRICS.is_dir():
        for p in sorted(METRICS.glob("????-??-??.json"), reverse=True):
            data = load_json(p, {})
            fol = (data.get("x") or {}).get("followers")
            src = (data.get("x") or {}).get("followers_source") or ""
            if fol is not None and not str(src).startswith("stale_"):
                return {"followers": int(fol), "source": f"stale_{p.stem}", "error": None}
    seed = load_json(X_GROWTH_STATS, [])
    if isinstance(seed, list):
        for row in reversed(seed):
            if row.get("x_followers") is not None:
                return {
                    "followers": int(row["x_followers"]),
                    "source": f"stale_weekly_stats_{row.get('date')}",
                    "error": None,
                }
    return None


def collect_x_followers() -> dict:
    """No X API credentials on the box. Official per-post metrics come from Buffer.

    Follower count is parsed from the public logged-out x.com profile page
    (relationship_counts.followers). This can break if X changes the HTML.
    Official fallback: the Saturday routine calls user-X get_users_me once a week.
    """
    out = {"handle": "ProMore_Me", "followers": None, "source": None, "error": None}
    url = "https://x.com/ProMore_Me"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,ar;q=0.8",
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            html = r.read().decode("utf-8", "replace")
        m = re.search(r'"relationship_counts"\s*:\s*\{\s*"followers"\s*:\s*(\d+)', html)
        if not m:
            m = re.search(r'followers"?:(\d+)', html)
        if m:
            out["followers"] = int(m.group(1))
            out["source"] = "x.com_public_profile"
            return out
        out["error"] = "public profile HTML had no relationship_counts.followers"
    except Exception as e:
        out["error"] = redact(e)[:200]
    stale = _stale_x_followers()
    if stale:
        stale["error"] = out["error"]
        return {"handle": "ProMore_Me", **stale}
    return out


# ---------------------------------------------------------------- attribution + summary
def slot_label(hour: str | None) -> str:
    if not hour:
        return "unknown"
    h = int(hour.split(":")[0])
    if 0 <= h < 8:
        return "night_00-07"
    if 8 <= h < 12:
        return "morning_08-11"
    if 12 <= h < 17:
        return "afternoon_12-16"
    if 17 <= h < 21:
        return "evening_17-20"
    return "peak_21-23"


AB_TEST = "coupon-link-2026-12"
AB_START, AB_END = "2026-12-01", "2026-12-15"


def ab_test_summary(tg: dict, buf: dict) -> dict:
    """Coupon X link A/B (arm per post in state/x_variants.json). Per-post metrics are kept in
    state/ab_metrics.json because Buffer only lists the last 7 days; joins come from the per-arm
    invite links x-coupon-a / x-coupon-b in joins.json."""
    rows = [r for r in (load_json(STATE / "x_variants.json", {}).get("items") or []) if r.get("test") == AB_TEST]
    store = load_json(STATE / "ab_metrics.json", {})
    by_id = {p.get("id"): p for p in (buf.get("posts_7d") or []) if p.get("platform") == "x"}
    for r in rows:
        bid = r.get("buffer_id")
        if bid and bid in by_id:
            p = by_id[bid]
            store[bid] = {"arm": r.get("arm"), "ts": r.get("ts"), "key": r.get("key"), "url": p.get("url"),
                          "metrics": p.get("metrics") or {}, "metrics_updated_at": p.get("metrics_updated_at")}
    save_json(STATE / "ab_metrics.json", store)
    arms = {a: {"posts": 0, "posts_with_metrics": 0, "impressions": 0, "clicks": 0, "reactions": 0,
                "comments": 0, "reposts": 0, "tg_joins": 0} for a in ("A", "B")}
    for r in rows:
        a = r.get("arm")
        if a not in arms:
            continue
        arms[a]["posts"] += 1
        m = (store.get(r.get("buffer_id") or "") or {}).get("metrics") or {}
        if m:
            arms[a]["posts_with_metrics"] += 1
        for k in ("impressions", "clicks", "reactions", "comments", "reposts"):
            arms[a][k] += int(m.get(k) or 0)
    for d, v in (tg.get("joins_by_day_since_2026_12_01") or {}).items():
        if AB_START <= d <= AB_END:
            j = v.get("joined") or {}
            arms["A"]["tg_joins"] += int(j.get("x-coupon-a") or 0)
            arms["B"]["tg_joins"] += int(j.get("x-coupon-b") or 0)
    for a in arms.values():
        n = a["posts_with_metrics"] or 0
        a["avg_impressions"] = round(a["impressions"] / n, 1) if n else None
        a["ctr_pct"] = round(100 * a["clicks"] / a["impressions"], 2) if a["impressions"] else None
        a["joins_per_post"] = round(a["tg_joins"] / a["posts"], 2) if a["posts"] else None
    return {"test": AB_TEST, "window": f"{AB_START}..{AB_END} (Asia/Riyadh)", "arms": arms,
            "note": ("A = current layout (links in tweet). B = no links in tweet, links in first self-reply. "
                     "Buffer clicks for B count the main tweet only (reply-link clicks may be missing), "
                     "so compare impressions and tg_joins first. After 2026-12-15 code stays on A.")}


def attribution(tg: dict, buf: dict) -> dict:
    joins7 = tg.get("joins_7d") or {}
    by_src = joins7.get("by_source") or {}
    posts = buf.get("posts_7d") or []
    by_plat_kind = defaultdict(lambda: {"posts": 0, "impressions": 0, "clicks": 0, "views": 0, "reactions": 0, "reposts": 0})
    by_slot = defaultdict(lambda: {"posts": 0, "impressions": 0, "clicks": 0, "views": 0})
    for p in posts:
        m = p.get("metrics") or {}
        key = f"{p.get('platform')}:{p.get('kind')}"
        rec = by_plat_kind[key]
        rec["posts"] += 1
        rec["impressions"] += m.get("impressions") or 0
        rec["clicks"] += m.get("clicks") or 0
        rec["views"] += m.get("views") or 0
        rec["reactions"] += m.get("reactions") or 0
        rec["reposts"] += m.get("reposts") or 0
        sl = slot_label(p.get("hour_riyadh"))
        srec = by_slot[sl]
        srec["posts"] += 1
        srec["impressions"] += m.get("impressions") or 0
        srec["clicks"] += m.get("clicks") or 0
        srec["views"] += m.get("views") or 0

    # Map invite-link names to platforms for a simple correlation note
    source_to_platform = {
        "x-pinned": "x",
        "x-posts": "x",
        "x-coupon-a": "x",
        "x-coupon-b": "x",
        "x-bio": "x",
        "digest": "threads",
        "directories": "instagram",
        "website": "website",
        "share-post": "telegram",
        "partners": "partners",
        "username/search": "unknown",
    }
    notes = []
    total = joins7.get("total") or 0
    if total == 0:
        notes.append("لا توجد انضمامات مسجّلة في الأيام السبعة الأخيرة عبر joins.json (أو الملف متأخر).")
    else:
        for src, n in sorted(by_src.items(), key=lambda kv: -kv[1]):
            role = INVITE_ROLES.get(src, src)
            plat = source_to_platform.get(src, "?")
            notes.append(f"{src} ({role} → {plat}): {n} انضمام")
    # Highlight best Buffer posts vs join sources
    scored = []
    for p in posts:
        m = p.get("metrics") or {}
        score = (m.get("clicks") or 0) * 10 + (m.get("impressions") or 0) + (m.get("views") or 0)
        if score:
            scored.append((score, p))
    scored.sort(key=lambda x: -x[0])
    top = []
    for _, p in scored[:5]:
        m = p.get("metrics") or {}
        top.append({
            "platform": p["platform"],
            "kind": p["kind"],
            "sent_at": p["sent_at"],
            "url": p.get("url"),
            "impressions": m.get("impressions") or m.get("views") or 0,
            "clicks": m.get("clicks") or 0,
            "text80": p.get("text80"),
        })
    days_of_data = len({(p.get("sent_at") or "")[:10] for p in posts if p.get("sent_at")})
    if days_of_data < 7:
        notes.append(
            f"تاريخ المنشورات المتاح {days_of_data} يوم فقط؛ علاقة النوع/الساعة بالانضمام تُعتمد بعد أسبوع من اللقطات اليومية."
        )
    return {
        "joins_7d_by_source": by_src,
        "posts_7d_by_platform_kind": dict(by_plat_kind),
        "posts_7d_by_slot": dict(by_slot),
        "top_posts_7d": top,
        "notes": notes,
    }


def previous_snapshots() -> dict[str, dict]:
    out = {}
    if METRICS.is_dir():
        for p in sorted(METRICS.glob("????-??-??.json")):
            data = load_json(p, None)
            if data:
                out[p.stem] = data
    # seed from the older hand snapshot if we have no file for that day
    seed = load_json(X_GROWTH_STATS, [])
    if isinstance(seed, list):
        for row in seed:
            d = row.get("date")
            if d and d not in out:
                out[d] = {
                    "date": d,
                    "telegram": {"members": row.get("tg_members")},
                    "x": {"followers": row.get("x_followers"), "followers_source": "weekly_stats_seed"},
                }
    return out


def delta(curr, prev, label_ok=""):
    if curr is None or prev is None:
        return None
    try:
        return int(curr) - int(prev)
    except Exception:
        return None


def fmt_delta(d) -> str:
    if d is None:
        return "—"
    return f"+{d}" if d > 0 else str(d)



def fmt_post_line(p: dict) -> str:
    m = p.get("metrics") or {}
    if not m:
        mets = "المقاييس لم تُحدَّث بعد (تأخير حتى ~24 ساعة)"
    else:
        order = ["views", "impressions", "reach", "clicks", "reactions", "comments",
                 "reposts", "quotes", "saves", "shares", "follows", "engagementRate"]
        parts = []
        for k in order:
            if k not in m or m[k] is None:
                continue
            val = m[k]
            if k == "engagementRate":
                parts.append(f"معدل {val}%")
            else:
                parts.append(f"{k}={int(val) if isinstance(val, (int, float)) and float(val)==int(val) else val}")
        mets = ", ".join(parts) or "كلها صفر"
    return (
        f"{p.get('sent_at')} | {p.get('kind')} | {mets} | {p.get('url') or ''} | {p.get('text80') or ''}"
    )


def write_summary(snap: dict) -> None:
    d = snap["date"]
    collected = snap["collected_at"]
    tg, x, buf = snap["telegram"], snap["x"], snap["buffer"]
    ig_agg = (buf.get("aggregates_7d") or {}).get("instagram") or {}
    th_agg = (buf.get("aggregates_7d") or {}).get("threads") or {}
    x_agg = (buf.get("aggregates_7d") or {}).get("twitter") or {}
    attr = snap["attribution"]
    hist = previous_snapshots()
    yday = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    wago = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
    y = hist.get(yday) or {}
    w = hist.get(wago) or {}

    def mem(s):
        return (s.get("telegram") or {}).get("members")

    def fol(s):
        return (s.get("x") or {}).get("followers")

    posts = buf.get("posts_7d") or []
    by_p = Counter(p["platform"] for p in posts)
    by_k = Counter(f"{p['platform']}/{p['kind']}" for p in posts)
    ig_posts = [p for p in posts if p["platform"] == "instagram"]
    th_posts = [p for p in posts if p["platform"] == "threads"]
    x_posts = [p for p in posts if p["platform"] == "x"]

    def agg_line(node: dict) -> str:
        m = (node or {}).get("metrics") or {}
        if not m:
            return "لا بيانات"
        parts = []
        for k, ar in [
            ("postCount", "منشورات"),
            ("impressions", "ظهور"),
            ("views", "مشاهدات"),
            ("clicks", "نقرات"),
            ("reactions", "تفاعل"),
            ("comments", "تعليقات"),
            ("reposts", "إعادة نشر"),
            ("saves", "حفظ"),
            ("shares", "مشاركات"),
            ("engagementRate", "معدل تفاعل"),
        ]:
            if k in m and m[k]:
                val = m[k]
                if k == "engagementRate":
                    parts.append(f"{ar} {val}%")
                else:
                    parts.append(f"{ar} {int(val) if float(val)==int(val) else val}")
        return "، ".join(parts) or "كلها صفر أو لم تُحدَّث بعد"

    lines = []
    a = lines.append
    a(f"# ملخص النمو — {d}")
    a("")
    a(f"آخر تحديث: {collected} (توقيت الرياض، Asia/Riyadh). جمع سكربت بدون رصيد ذكاء اصطناعي.")
    a("الملف التفصيلي: `/workspace/social/metrics/%s.json`" % d)
    a("")
    a("## تيليجرام @promoredotme")
    a(f"- الأعضاء الآن: **{tg.get('members')}** (المصدر: {tg.get('members_source')})")
    a(f"- التغيّر عن أمس ({yday}): {fmt_delta(delta(tg.get('members'), mem(y)))} — عن قبل 7 أيام ({wago}): {fmt_delta(delta(tg.get('members'), mem(w)))}")
    jt, j7 = tg.get("joins_today") or {}, tg.get("joins_7d") or {}
    a(f"- اليوم: انضمام {jt.get('total', 0)} / مغادرة {jt.get('left', 0)} / صافٍ {jt.get('net', 0)} — حسب المصدر: {jt.get('by_source') or '{}'}")
    a(f"- آخر 7 أيام (من {j7.get('since')}): انضمام {j7.get('total', 0)} / مغادرة {j7.get('left', 0)} / صافٍ {j7.get('net', 0)}")
    if j7.get("by_source"):
        a("- مصادر الانضمام (7 أيام):")
        for src, n in (j7.get("by_source") or {}).items():
            role = INVITE_ROLES.get(src, src)
            url = ((tg.get("invite_links") or {}).get(src) or {}).get("url") or "—"
            a(f"  - `{src}` ({role}): **{n}** — {url}")
    tot = tg.get("posts_totals") or {}
    tg_posts = tg.get("posts_7d") or []
    if tot:
        a(f"- منشورات 7 أيام (صفحة القناة العامة): {tot.get('posts', 0)} منشور، مجموع المشاهدات {tot.get('views_sum', 0)}، الوسيط {tot.get('views_median', 0)}، الأعلى {tot.get('views_max', 0)} (المصدر: {tg.get('posts_source')})")
    else:
        a("- مشاهدات المنشورات: لم تُجمع في هذه اللقطة.")
    if tg_posts:
        a("- أعلى منشورات تيليجرام حسب المشاهدات (أول 15، القائمة كاملة في ملف JSON):")
        ranked = sorted(tg_posts, key=lambda p: (p.get("metrics") or {}).get("views") or 0, reverse=True)
        for p in ranked[:15]:
            a(f"  - {fmt_post_line(p)}")
    if tg.get("errors"):
        a(f"- تنبيهات: {'; '.join(map(str, tg['errors']))}")
    a("")
    a("## إكس @ProMore_Me")
    src = x.get("source") or x.get("followers_source") or "—"
    followers_now = x.get("followers")
    fol_s = "غير متاح" if followers_now is None else str(followers_now)
    a(f"- المتابعون: **{fol_s}** (المصدر: {src})")
    if x.get("error") and (src or "").startswith("stale_"):
        a(f"- قراءة الصفحة العامة فشلت ({x['error']})؛ الرقم أعلاه قديم. البديل الرسمي: روتين السبت يستدعي `user-X/get_users_me` مرة واحدة.")
    elif x.get("error") and followers_now is None:
        a(f"- تعذّر قراءة المتابعين: {x['error']}. البديل الرسمي: روتين السبت يستدعي `user-X/get_users_me` مرة واحدة.")
    a(f"- التغيّر عن أمس: {fmt_delta(delta(x.get('followers'), fol(y)))} — عن قبل 7 أيام: {fmt_delta(delta(x.get('followers'), fol(w)))}")
    a(f"- آخر 7 أيام عبر Buffer (رسمي، منشورات عبر Buffer فقط): {agg_line(x_agg)}")
    a(f"- عدد منشورات Buffer خلال 7 أيام: {len(x_posts)}")
    if x_posts:
        a("- تفاعل كل منشور على إكس (مرتّبة بالظهور):")
        ranked = sorted(x_posts, key=lambda p: ((p.get("metrics") or {}).get("impressions") or 0, (p.get("metrics") or {}).get("clicks") or 0), reverse=True)
        for p in ranked:
            a(f"  - {fmt_post_line(p)}")
    a("")
    a("## انستجرام promore_me (عبر Buffer)")
    a("- عدد المتابعين: **غير متاح** من خطة Buffer المجانية وواجهة GraphQL (لا حقل متابعين). لا مسار سكربت رخيص موثوق.")
    a(f"- آخر 7 أيام: {agg_line(ig_agg)} — منشورات مرصودة: {len(ig_posts)}")
    for p in ig_posts:
        m = p.get("metrics") or {}
        a(f"  - {fmt_post_line(p)}")
    a("")
    a("## ثريدز promore_me (عبر Buffer)")
    a("- عدد المتابعين: **غير متاح** من Buffer API.")
    a(f"- آخر 7 أيام: {agg_line(th_agg)} — منشورات مرصودة: {len(th_posts)}")
    for p in th_posts:
        m = p.get("metrics") or {}
        a(f"  - {fmt_post_line(p)}")
    a("")
    ab = snap.get("ab_test") or {}
    if ab.get("arms"):
        a("## تجربة A/B: مكان الروابط في تغريدات كوبونات إكس")
        a(f"- الفترة: {ab.get('window')} — A: الروابط داخل التغريدة (الشكل الحالي) | B: بدون روابط، والروابط في أول رد")
        for arm, r in ab["arms"].items():
            a(f"- {arm}: منشورات {r['posts']} (بمقاييس {r['posts_with_metrics']}) | ظهور {r['impressions']} (متوسط {r['avg_impressions']}) "
              f"| نقرات {r['clicks']} (CTR {r['ctr_pct']}%) | ردود {r['comments']} | انضمام تيليجرام {r['tg_joins']} ({r['joins_per_post']}/منشور)")
        a(f"- ملاحظة: {ab.get('note')}")
        a("")
    elif ab.get("error"):
        a(f"## تجربة A/B: خطأ في الحساب: {ab['error'][:160]}")
        a("")
    a("## الإسناد: ما الذي يجلب مشتركي تيليجرام؟")
    for note in attr.get("notes") or []:
        a(f"- {note}")
    if attr.get("top_posts_7d"):
        a("- أقوى منشورات الأسبوع (ظهور/نقرات) للمقارنة مع مصادر الانضمام:")
        for p in attr["top_posts_7d"]:
            a(f"  - {p.get('sent_at')} | {p.get('platform')}/{p.get('kind')} | ظهور/مشاهدات {p.get('impressions')} | نقرات {p.get('clicks')} | {p.get('url') or ''} | {p.get('text80') or ''}")
    if attr.get("posts_7d_by_slot"):
        a("- التوزيع حسب الفترة (توقيت الرياض):")
        for sl, rec in sorted((attr.get("posts_7d_by_slot") or {}).items()):
            a(f"  - {sl}: {rec}")
    a("")
    a("## غير متاح / حدود")
    a("- مشاهدات منشورات تيليجرام: غير موجودة في Bot API؛ تُجمع من الصفحة العامة t.me/s/promoredotme (آخر ~7 أيام).")
    a("- عدّاد انضمام لكل رابط من createChatInviteLink/editChatInviteLink: غير موجود في كائن ChatInviteLink؛ نعتمد joins.py.")
    a("- متابعو انستجرام وثريدز: Buffer لا يعرضهم في الخطة المجانية.")
    a("- متابعو إكس: لا مفتاح X API على الجهاز. السكربت يقرأ العدد من صفحة x.com العامة (قد يتغير شكلها). إن فشل، يُستخدم آخر رقم معروف ويُعلَّم أنه قديم. روتين السبت يستدعي get_users_me مرة واحدة للتحقق. مقاييس منشورات Buffer رسمية.")
    a("- لا تستدعِ أدوات MCP من الكرون؛ إن انقطع عدّاد متابعي إكس، روتين السبت يقرأ `get_users_me` مرة واحدة ويكمل الرقم.")
    a("")
    a("## كيف تقرأ هذا الملف")
    a("هذا الملخص يُحدَّث يوميًا عند 23:50 بتوقيت الرياض. لا تجمع الأرقام بنفسك من المنصات إلا إذا كان الحقل مكتوبًا «غير متاح» وتحتاج رقم إكس الرسمي.")
    METRICS.mkdir(parents=True, exist_ok=True)
    (METRICS / "latest_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    load_env()
    METRICS.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    collected_at = now().isoformat(timespec="seconds")
    errors = []
    try:
        tg = collect_telegram()
    except Exception:
        tg = {"errors": [redact(traceback.format_exc())], "members": None}
        errors.append("telegram failed")
    try:
        buf = collect_buffer()
    except Exception:
        buf = {"errors": [redact(traceback.format_exc())], "posts_7d": [], "aggregates_7d": {}}
        errors.append("buffer failed")
    try:
        xf = collect_x_followers()
    except Exception:
        xf = {"handle": "ProMore_Me", "followers": None, "source": None, "error": redact(traceback.format_exc())[:200]}
        errors.append("x followers failed")

    attr = attribution(tg, buf)
    try:
        ab = ab_test_summary(tg, buf)
    except Exception:
        ab = {"error": redact(traceback.format_exc())[:300]}
    snap = {
        "date": today(),
        "collected_at": collected_at,
        "timezone": "Asia/Riyadh",
        "telegram": tg,
        "x": {
            "handle": "ProMore_Me",
            "followers": xf.get("followers"),
            "followers_source": xf.get("source"),
            "error": xf.get("error"),
        },
        "buffer": buf,
        "attribution": attr,
        "ab_test": ab,
        "collector_errors": errors,
    }
    # Write the daily file first so the summary can include today's numbers as "current"
    # but previous_snapshots would then see today — write after computing deltas against old files.
    # We compute summary before overwriting today, so yday/wago still work if re-run.
    write_summary(snap)
    save_json(METRICS / f"{today()}.json", snap)
    # rewrite summary now that today's file exists (harmless)
    write_summary(snap)

    print(
        "metrics: wrote "
        f"{METRICS / (today() + '.json')} "
        f"members={tg.get('members')} "
        f"x_followers={xf.get('followers')} "
        f"posts7={len(buf.get('posts_7d') or [])} "
        f"errors={len(errors) + len(tg.get('errors') or []) + len(buf.get('errors') or [])}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
