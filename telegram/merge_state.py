#!/usr/bin/env python3
"""Union-merge Telegram ledger JSON so a short or conflicted copy cannot wipe history.

Used by runner.py on pull/push. Never prints secrets. Safe on missing files.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

LEDGER_FILES = (
    "telegram/slots.json",
    "telegram/amazon_posted.json",
    "telegram/coupon_posted.json",
    "telegram/aliexpress_posted.json",
    "telegram/event_posted.json",
    "telegram/ops.json",
    "amazon-deals/posted.json",
    "coupons/posted.json",
)

CONFLICT_RE = re.compile(r"^<<<<<<<[^\n]*\n(.*?)=======[^\n]*\n(.*?)>>>>>>>[^\n]*$", re.S | re.M)


def _parse_json_text(raw: str):
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # A conflicted file: union every JSON object we can recover from each side.
    parts = []
    for m in CONFLICT_RE.finditer(raw):
        for side in m.groups():
            try:
                parts.append(json.loads(side))
            except json.JSONDecodeError:
                continue
    if not parts:
        return None
    merged = parts[0]
    for extra in parts[1:]:
        merged = union_objects(merged, extra)
    return merged


def load_obj(path: Path):
    try:
        return _parse_json_text(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def save_obj(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _ts(row) -> str:
    if not isinstance(row, dict):
        return ""
    return str(row.get("ts") or row.get("posted_at") or "")


def union_posted_list(a, b) -> list:
    """Merge posted[] entries, unique by (asin or event_id, timestamp)."""
    out = []
    seen = set()
    for row in list(a or []) + list(b or []):
        if not isinstance(row, dict):
            continue
        key = (
            str(row.get("asin") or row.get("event_id") or row.get("store_key") or row.get("product_id") or ""),
            _ts(row),
        )
        if not key[0] and not key[1]:
            key = ("raw", json.dumps(row, sort_keys=True, ensure_ascii=False))
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    out.sort(key=lambda r: _ts(r))
    return out


def union_coupon_history(a, b) -> list:
    out = []
    seen = set()
    for row in list(a or []) + list(b or []):
        if not isinstance(row, dict):
            continue
        key = (
            str(row.get("store_key") or ""),
            str(row.get("code") or "").upper(),
            str(row.get("posted_at") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    out.sort(key=lambda r: str(r.get("posted_at") or ""))
    return out


def union_slots(a: dict, b: dict) -> dict:
    posted = {}
    for src in (a, b):
        if not isinstance(src, dict):
            continue
        for key, entry in (src.get("posted_slots") or {}).items():
            if not key:
                continue
            cur = posted.get(key)
            if cur is None:
                posted[key] = entry
                continue
            if not isinstance(cur, dict):
                posted[key] = entry
                continue
            if not isinstance(entry, dict):
                continue
            # Prefer the record that has a message_id, else the later ts.
            if entry.get("message_id") and not cur.get("message_id"):
                posted[key] = entry
            elif cur.get("message_id") and not entry.get("message_id"):
                continue
            elif str(entry.get("ts") or "") > str(cur.get("ts") or ""):
                posted[key] = entry
    out = {"posted_slots": dict(sorted(posted.items()))}
    campaigns = {}
    for src in (a, b):
        if not isinstance(src, dict):
            continue
        for eid, row in (src.get("campaigns") or {}).items():
            if not eid or not isinstance(row, dict):
                continue
            cur = campaigns.get(eid)
            stamp = str(row.get("updated_at") or row.get("ends_at") or "")
            cur_stamp = str((cur or {}).get("updated_at") or (cur or {}).get("ends_at") or "")
            if cur is None or stamp >= cur_stamp:
                campaigns[eid] = row
    if campaigns:
        out["campaigns"] = campaigns
    return out


def union_posted_file(a, b) -> dict:
    a = a if isinstance(a, dict) else {}
    b = b if isinstance(b, dict) else {}
    # Prefer the later last_draft by ts when both exist.
    draft_a = a.get("last_draft") if isinstance(a.get("last_draft"), dict) else None
    draft_b = b.get("last_draft") if isinstance(b.get("last_draft"), dict) else None
    if draft_a and draft_b:
        draft = draft_b if str(draft_b.get("ts") or "") >= str(draft_a.get("ts") or "") else draft_a
    else:
        draft = draft_a or draft_b
    out = {
        "posted": union_posted_list(a.get("posted"), b.get("posted")),
    }
    if draft:
        out["last_draft"] = draft
    # Carry over rotation keys from the side that owns the chosen draft, else b then a.
    prefer = b if draft is draft_b else a
    other = a if prefer is b else b
    for key in ("last_template", "last_type", "last_cta", "last_fee_bucket"):
        if prefer.get(key) is not None:
            out[key] = prefer[key]
        elif other.get(key) is not None:
            out[key] = other[key]
    return out


def union_coupon_file(a, b) -> dict:
    a = a if isinstance(a, dict) else {}
    b = b if isinstance(b, dict) else {}
    history = union_coupon_history(a.get("history"), b.get("history"))
    last = b.get("last_template_id")
    if last is None:
        last = a.get("last_template_id")
    return {"last_template_id": last, "history": history}


def union_event_file(a, b) -> dict:
    a = a if isinstance(a, dict) else {}
    b = b if isinstance(b, dict) else {}
    return {"posted": union_posted_list(a.get("posted"), b.get("posted"))}


def union_ops(a, b) -> dict:
    """Merge ops.json: dicts of day->record keep any day already marked done."""
    a = a if isinstance(a, dict) else {}
    b = b if isinstance(b, dict) else {}
    out = dict(a)
    for key, val in b.items():
        if key not in out:
            out[key] = val
            continue
        if isinstance(out[key], dict) and isinstance(val, dict):
            merged = dict(out[key])
            merged.update(val)
            out[key] = merged
        else:
            out[key] = val
    return out


def union_objects(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return a if b is None else b if a is None else _union_dispatch(a, b)


def _union_dispatch(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        if "posted_slots" in a or "posted_slots" in b:
            return union_slots(a, b)
        if "history" in a or "history" in b:
            return union_coupon_file(a, b)
        if "posted" in a or "posted" in b:
            # event_posted is only {"posted": [...]}
            if set(a.keys()) <= {"posted"} and set(b.keys()) <= {"posted"}:
                return union_event_file(a, b)
            return union_posted_file(a, b)
        return union_ops(a, b)
    return b if b is not None else a


def union_file(path: Path, incoming) -> bool:
    """Union incoming object into path. Returns True if the file changed."""
    current = load_obj(path)
    merged = union_objects(current, incoming)
    if merged is None:
        return False
    before = json.dumps(current, ensure_ascii=False, sort_keys=True) if current is not None else None
    after = json.dumps(merged, ensure_ascii=False, sort_keys=True)
    if before == after:
        return False
    save_obj(path, merged)
    return True


def show_origin(repo: Path, ref: str, rel: str) -> str | None:
    r = subprocess.run(
        ["git", "show", f"{ref}:{rel}"],
        cwd=str(repo),
        check=False,
        text=True,
        capture_output=True,
    )
    if r.returncode != 0:
        return None
    return r.stdout


def union_tree_with_origin(repo: Path, ref: str = "origin/tg-state") -> list[str]:
    """Fetch is assumed already done. Union each ledger with ref into the worktree."""
    changed = []
    for rel in LEDGER_FILES:
        incoming = _parse_json_text(show_origin(repo, ref, rel) or "")
        if incoming is None:
            continue
        path = repo / rel
        if union_file(path, incoming):
            changed.append(rel)
    if union_team_log_with_origin(repo, ref):
        changed.append("team-log.md")
    return changed


def union_team_log_text(a: str, b: str) -> str:
    """Keep first occurrence of each non-empty line (remote then local)."""
    try:
        import team_log
        return team_log.union_text(a, b)
    except Exception:
        seen = set()
        out = []
        for src in (a or "", b or ""):
            for raw in src.splitlines():
                s = raw.rstrip()
                if not s or s in seen:
                    continue
                seen.add(s)
                out.append(s)
        return ("\n".join(out) + "\n") if out else ""


def union_team_log_with_origin(repo: Path, ref: str) -> bool:
    rel = "team-log.md"
    remote = show_origin(repo, ref, rel) or ""
    path = repo / rel
    try:
        local = path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError:
        local = ""
    merged = union_team_log_text(remote, local)
    if not merged:
        return False
    current = local if local.endswith("\n") or not local else local + "\n"
    if current == merged:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(merged, encoding="utf-8")
    tmp.replace(path)
    return True


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2 or argv[0] != "--into":
        print("usage: merge_state.py --into <repo> [--ref origin/tg-state]", file=sys.stderr)
        return 2
    repo = Path(argv[1]).resolve()
    ref = "origin/tg-state"
    if "--ref" in argv:
        ref = argv[argv.index("--ref") + 1]
    changed = union_tree_with_origin(repo, ref)
    print(json.dumps({"changed": changed}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
