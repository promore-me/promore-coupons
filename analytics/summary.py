#!/usr/bin/env python3
"""Pure formatting for the daily analytics summary and CSV history.

No network, no AI, and no invented numbers: missing values stay blank / "no data".
"""
from __future__ import annotations

import csv
import io
import os
import re
import tempfile
from datetime import date, timedelta
from pathlib import Path

DRAFT_HOST = "draft.blogger.com"
LOW_CTR_MIN_IMPRESSIONS = 50
LOW_CTR = 0.02
POS_MIN = 8.0
POS_MAX = 20.0
POS_MIN_IMPRESSIONS = 20
ANOMALY_DROP = 0.30
MAX_SUMMARY_LINES = 40
TOP_N = 5

GA4_FIELDS = (
    ("users", "users"),
    ("sessions", "sessions"),
    ("pageviews", "pageviews"),
)

COLUMNS = [
    "date",
    "pulled_at_utc",
    "ga4_users",
    "ga4_users_dod_prev",
    "ga4_users_wow_prev",
    "ga4_sessions",
    "ga4_sessions_dod_prev",
    "ga4_sessions_wow_prev",
    "ga4_pageviews",
    "ga4_pageviews_dod_prev",
    "ga4_pageviews_wow_prev",
    "ga4_users_7d",
    "ga4_users_prev7",
    "ga4_sessions_7d",
    "ga4_sessions_prev7",
    "ga4_pageviews_7d",
    "ga4_pageviews_prev7",
    "copy_coupon",
    "copy_coupon_dod_prev",
    "copy_coupon_wow_prev",
    "copy_coupon_7d",
    "copy_coupon_prev7",
    "gsc_date",
    "gsc_data_state",
    "gsc_clicks",
    "gsc_clicks_dod_prev",
    "gsc_clicks_wow_prev",
    "gsc_impressions",
    "gsc_impressions_dod_prev",
    "gsc_impressions_wow_prev",
    "gsc_ctr",
    "gsc_position",
    "gsc_clicks_7d",
    "gsc_clicks_prev7",
    "gsc_impressions_7d",
    "gsc_impressions_prev7",
    "gsc_ctr_7d",
    "gsc_position_7d",
    "gsc_clicks_28d",
    "gsc_impressions_28d",
    "gsc_ctr_28d",
    "gsc_position_28d",
    "top_query",
    "top_ga4_page",
    "top_gsc_page",
    "copy_coupon_top_page",
    "notes",
]


def reporting_windows(today: date) -> dict:
    """Date windows in the GA4 property timezone (Asia/Riyadh).

    `day` is yesterday. DoD compares it with the previous day. WoW compares
    it with the same weekday one week earlier. 7d is the 7 days ending
    yesterday, compared with the 7 days before that.
    """
    day = today - timedelta(days=1)
    prev = day - timedelta(days=1)
    wow = day - timedelta(days=7)
    last7_start = day - timedelta(days=6)
    prev7_end = last7_start - timedelta(days=1)
    prev7_start = prev7_end - timedelta(days=6)
    return {
        "today": today.isoformat(),
        "day": day.isoformat(),
        "prev_day": prev.isoformat(),
        "wow_day": wow.isoformat(),
        "last7_start": last7_start.isoformat(),
        "last7_end": day.isoformat(),
        "prev7_start": prev7_start.isoformat(),
        "prev7_end": prev7_end.isoformat(),
    }


def range_ending(end_iso: str, days: int) -> tuple[str, str]:
    end = date.fromisoformat(end_iso)
    start = end - timedelta(days=days - 1)
    return start.isoformat(), end.isoformat()


def shift_days(iso: str, days: int) -> str:
    return (date.fromisoformat(iso) + timedelta(days=days)).isoformat()


def format_delta(current, previous) -> str:
    """Percent change. None stays n/a. A zero baseline is not reported as infinity."""
    if current is None or previous is None:
        return "n/a"
    if previous == 0:
        if current == 0:
            return "0%"
        return "n/a (prev 0)"
    rounded = round((current - previous) / previous * 100, 1)
    if rounded == 0:
        return "0%"
    sign = "+" if rounded > 0 else ""
    return f"{sign}{rounded:.1f}%"


def is_drop(current, previous) -> bool:
    """True when the drop is strictly greater than 30% and the baseline is non-zero."""
    if current is None or previous is None or previous == 0:
        return False
    return (current - previous) / previous < -ANOMALY_DROP


def fmt_int(value) -> str:
    if value is None:
        return "no data"
    return str(int(value))


def fmt_ctr(value) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.1f}%"


def fmt_pos(value) -> str:
    if value is None:
        return "n/a"
    return f"{value:.1f}"


def fmt_threshold_pct(frac: float) -> str:
    pct = frac * 100
    if pct == int(pct):
        return f"{int(pct)}%"
    return f"{pct:.1f}%"


def one_line(text, limit: int = 70) -> str:
    s = re.sub(r"\s+", " ", str(text)).strip().replace("|", "/")
    if not s:
        return "(empty)"
    if len(s) > limit:
        return s[: limit - 3] + "..."
    return s


def opportunity_rule() -> str:
    return (
        f"impr>={LOW_CTR_MIN_IMPRESSIONS} and CTR<{fmt_threshold_pct(LOW_CTR)}, "
        f"or pos {int(POS_MIN)}-{int(POS_MAX)} and impr>={POS_MIN_IMPRESSIONS}"
    )


def select_opportunities(rows: list[dict], limit: int = TOP_N) -> list[dict]:
    """High-impression low-CTR queries, and queries sitting in positions 8-20."""
    picked = []
    for row in rows:
        impressions = row.get("impressions")
        ctr = row.get("ctr")
        pos = row.get("position")
        if impressions is None:
            continue
        reasons = []
        if ctr is not None and impressions >= LOW_CTR_MIN_IMPRESSIONS and ctr < LOW_CTR:
            reasons.append("low CTR")
        if (
            pos is not None
            and POS_MIN <= pos <= POS_MAX
            and impressions >= POS_MIN_IMPRESSIONS
        ):
            reasons.append("pos 8-20")
        if not reasons:
            continue
        item = dict(row)
        item["reasons"] = reasons
        picked.append(item)
    picked.sort(key=lambda r: (-int(r["impressions"]), str(r.get("query") or "")))
    return picked[:limit]


def aggregate_gsc(daily_rows: list[dict], start_iso: str, end_iso: str):
    """Sum clicks and impressions over an inclusive range.

    Returns (metrics or None, missing ISO dates). None means no returned row
    fell in the range — missing days are not filled with zeros. Position is
    the impression-weighted average of days that have impressions.
    """
    by_date: dict[str, dict] = {}
    for row in daily_rows:
        iso = row["date"]
        date.fromisoformat(iso)
        if iso in by_date:
            raise RuntimeError(f"Search Console returned duplicate rows for {iso}")
        by_date[iso] = row
    start = date.fromisoformat(start_iso)
    end = date.fromisoformat(end_iso)
    clicks = 0
    impressions = 0
    pos_weight = 0.0
    seen = False
    missing = []
    day = start
    while day <= end:
        iso = day.isoformat()
        row = by_date.get(iso)
        if row is None:
            missing.append(iso)
        else:
            seen = True
            clicks += int(row["clicks"])
            impressions += int(row["impressions"])
            if row["impressions"] and row.get("position") is not None:
                pos_weight += float(row["position"]) * int(row["impressions"])
        day += timedelta(days=1)
    if not seen:
        return None, missing
    return {
        "clicks": clicks,
        "impressions": impressions,
        "ctr": (clicks / impressions) if impressions else None,
        "position": (pos_weight / impressions) if impressions else None,
    }, missing


def missing_note(dates: list[str]) -> str:
    if not dates:
        return ""
    if len(dates) <= 3:
        return "incomplete: missing " + ",".join(dates)
    return f"incomplete: missing {len(dates)}d"


def _metric(block, key):
    if not block:
        return None
    return block.get(key)


def _ga_pair_line(block, prev, wow) -> str:
    parts = []
    for key, label in GA4_FIELDS:
        cur = _metric(block, key)
        parts.append(
            f"{label} {fmt_int(cur)} (DoD {format_delta(cur, _metric(prev, key))}, "
            f"WoW {format_delta(cur, _metric(wow, key))})"
        )
    return " | ".join(parts)


def _ga_period_line(block, prev) -> str:
    parts = []
    for key, label in GA4_FIELDS:
        cur = _metric(block, key)
        parts.append(f"{label} {fmt_int(cur)} ({format_delta(cur, _metric(prev, key))})")
    return " | ".join(parts)


def _gsc_traffic(block, prev, wow) -> str:
    clicks = _metric(block, "clicks")
    impr = _metric(block, "impressions")
    return (
        f"clicks {fmt_int(clicks)} (DoD {format_delta(clicks, _metric(prev, 'clicks'))}, "
        f"WoW {format_delta(clicks, _metric(wow, 'clicks'))}) | "
        f"impr {fmt_int(impr)} (DoD {format_delta(impr, _metric(prev, 'impressions'))}, "
        f"WoW {format_delta(impr, _metric(wow, 'impressions'))}) | "
        f"CTR {fmt_ctr(_metric(block, 'ctr'))} | pos {fmt_pos(_metric(block, 'position'))}"
    )


def _gsc_period(block, prev) -> str:
    clicks = _metric(block, "clicks")
    impr = _metric(block, "impressions")
    return (
        f"clicks {fmt_int(clicks)} ({format_delta(clicks, _metric(prev, 'clicks'))}) | "
        f"impr {fmt_int(impr)} ({format_delta(impr, _metric(prev, 'impressions'))}) | "
        f"CTR {fmt_ctr(_metric(block, 'ctr'))} | pos {fmt_pos(_metric(block, 'position'))}"
    )


def _join_note(line: str, note: str) -> str:
    if not note:
        return line
    return line + " | " + note


def anomaly_pairs(report: dict) -> list[tuple[str, object, object]]:
    ga = report["ga4"]
    gsc = report["gsc"]
    cc = ga["copy_coupon"]
    pairs: list[tuple[str, object, object]] = []

    def add_block(prefix, cur, prev, fields):
        for key, label in fields:
            pairs.append((f"{prefix} {label}", _metric(cur, key), _metric(prev, key)))

    if not ga["totals_empty"]:
        add_block("GA4", ga["day"], ga["prev_day"], ((k, f"{n} DoD") for k, n in GA4_FIELDS))
        add_block("GA4", ga["day"], ga["wow_day"], ((k, f"{n} WoW") for k, n in GA4_FIELDS))
        add_block("GA4", ga["last7"], ga["prev7"], ((k, f"{n} 7d") for k, n in GA4_FIELDS))
    if not cc["empty"]:
        pairs.append(("copy_coupon DoD", cc["day"], cc["prev_day"]))
        pairs.append(("copy_coupon WoW", cc["day"], cc["wow_day"]))
        pairs.append(("copy_coupon 7d", cc["last7"], cc["prev7"]))
    if not gsc["empty"]:
        for key, label in (("clicks", "clicks"), ("impressions", "impr")):
            pairs.append((f"GSC {label} DoD", _metric(gsc["day"], key), _metric(gsc["prev_day"], key)))
            pairs.append((f"GSC {label} WoW", _metric(gsc["day"], key), _metric(gsc["wow_day"], key)))
            pairs.append((f"GSC {label} 7d", _metric(gsc["last7"], key), _metric(gsc["prev7"], key)))
    return pairs


def format_anomaly_lines(found: list[str]) -> list[str]:
    header = "## Anomalies (>30% drop)"
    if not found:
        return [header, "- none"]
    if len(found) <= 4:
        return [header, *found]
    shown = found[:3]
    return [header, *shown, f"- +{len(found) - 3} more"]


def _list_lines(header: str, rows: list[dict], empty: bool, empty_text: str, render) -> list[str]:
    lines = [header]
    if empty or not rows:
        lines.append(empty_text)
        return lines
    for i, row in enumerate(rows[:TOP_N], 1):
        lines.append(f"{i}. {render(row)}")
    return lines


def _coupon_line(report: dict) -> str:
    cc = report["ga4"]["copy_coupon"]
    day = report["windows"]["day"]
    if cc["empty"]:
        line = (
            f"copy_coupon {day}: no data: Analytics Data API returned no rows for copy_coupon"
        )
    else:
        line = (
            f"copy_coupon {day}: {fmt_int(cc['day'])} "
            f"(DoD {format_delta(cc['day'], cc['prev_day'])}, "
            f"WoW {format_delta(cc['day'], cc['wow_day'])}) | "
            f"7d: {fmt_int(cc['last7'])} (vs prior {format_delta(cc['last7'], cc['prev7'])})"
        )
    extras = []
    if cc["by_page"]:
        bits = [f"{one_line(p['page'], 60)} {p['count']}" for p in cc["by_page"][:3]]
        extras.append("pages: " + ", ".join(bits))
    elif not cc["empty"]:
        extras.append("pages: no data: Analytics Data API returned no rows")
    if cc["by_coupon"]:
        bits = [f"{one_line(p['coupon'], 40)} {p['count']}" for p in cc["by_coupon"][:3]]
        extras.append("coupons: " + ", ".join(bits))
    elif cc.get("dimension") and cc["by_coupon"] is not None:
        extras.append("coupons: no data: Analytics Data API returned no rows")
    if cc.get("note"):
        extras.append(cc["note"])
    if extras:
        line += " | " + " | ".join(extras)
    return line


def _sources_line(report: dict) -> str:
    ga = report["ga4"]
    day = report["windows"]["day"]
    if not ga["sources"]:
        note = ga.get("sources_note") or "no data: Analytics Data API returned no rows"
        return f"sources {day}: {note}"
    bits = [f"{one_line(s['source'], 40)} {s['sessions']}" for s in ga["sources"][:TOP_N]]
    return f"sources {day} sessions: " + ", ".join(bits)


def format_summary(report: dict) -> str:
    w = report["windows"]
    ga = report["ga4"]
    gsc = report["gsc"]
    lines = [
        "# ProMore analytics",
        (
            f"as_of: {report['as_of']} Asia/Riyadh | pulled: {report['pulled_at']} | "
            f"ga4_property: {report['ga4_property']} | gsc_site: {report['gsc_site']}"
        ),
        (
            f"ga4_excludes: {DRAFT_HOST} | "
            "deltas: DoD = prior day, WoW = 7 days earlier; 7d vs the previous 7 days"
        ),
    ]
    if ga["totals_empty"]:
        lines.append(
            f"GA4 {w['day']}: no data: Analytics Data API returned no rows"
        )
        lines.append(
            f"GA4 7d {w['last7_start']}..{w['last7_end']}: "
            "no data: Analytics Data API returned no rows"
        )
    else:
        lines.append(f"GA4 {w['day']}: {_ga_pair_line(ga['day'], ga['prev_day'], ga['wow_day'])}")
        lines.append(
            f"GA4 7d {w['last7_start']}..{w['last7_end']} vs prior 7d: "
            f"{_ga_period_line(ga['last7'], ga['prev7'])}"
        )
    lines.append(_coupon_line(report))
    lines.append(_sources_line(report))

    if gsc["empty"]:
        empty_gsc = "no data: Search Console returned no rows (tried dataState final and all)"
        lines.append("GSC day: " + empty_gsc)
        lines.append("GSC 7d: " + empty_gsc)
        lines.append("GSC 28d: " + empty_gsc)
        q_when = "no date"
        p_when = "no date"
        opp_when = "28d"
    else:
        lag = gsc.get("lag_days")
        lag_txt = "n/a" if lag is None else f"{lag}d"
        state = gsc.get("data_state") or "n/a"
        lines.append(
            _join_note(
                f"GSC {gsc['latest']} lag {lag_txt} {state}: "
                f"{_gsc_traffic(gsc['day'], gsc['prev_day'], gsc['wow_day'])}",
                gsc.get("note") or "",
            )
        )
        seven_note = missing_note(gsc.get("last7_missing") or [])
        prior_note = missing_note(gsc.get("prev7_missing") or [])
        if prior_note:
            prior_note = "prior " + prior_note
            seven_note = (seven_note + " | " + prior_note) if seven_note else prior_note
        lines.append(
            _join_note(
                f"GSC 7d {gsc['last7_label']} vs prior 7d: {_gsc_period(gsc['last7'], gsc['prev7'])}",
                seven_note,
            )
        )
        lines.append(
            _join_note(
                f"GSC 28d {gsc['d28_label']}: "
                f"clicks {fmt_int(_metric(gsc['d28'], 'clicks'))} | "
                f"impr {fmt_int(_metric(gsc['d28'], 'impressions'))} | "
                f"CTR {fmt_ctr(_metric(gsc['d28'], 'ctr'))} | "
                f"pos {fmt_pos(_metric(gsc['d28'], 'position'))}",
                missing_note(gsc.get("d28_missing") or []),
            )
        )
        q_when = gsc["latest"]
        p_when = gsc["latest"]
        opp_when = f"28d {gsc['d28_label']}"

    query_header = f"## Top 5 queries (GSC {q_when})"
    if gsc.get("queries_capped"):
        query_header += f"; scanned {gsc['queries_scanned']} (row limit)"
    lines.extend(
        _list_lines(
            query_header,
            gsc["queries"],
            gsc["queries_empty"],
            "no data: Search Console returned no rows",
            lambda row: (
                f"{one_line(row['query'])} | clicks {row['clicks']} | impr {row['impressions']} | "
                f"CTR {fmt_ctr(row['ctr'])} | pos {fmt_pos(row['position'])}"
            ),
        )
    )
    page_header = f"## Top 5 pages (GA4 pageviews {w['day']}"
    if ga.get("pages_excluded_draft"):
        page_header += f"; excluded {ga['pages_excluded_draft']} {DRAFT_HOST} rows"
    page_header += ")"
    if ga["pages_empty"] or not ga["pages"]:
        page_body = ga.get("pages_note") or "no data: Analytics Data API returned no rows"
        lines.extend([page_header, page_body])
    else:
        lines.append(page_header)
        for i, row in enumerate(ga["pages"][:TOP_N], 1):
            lines.append(
                f"{i}. {one_line(row['page'], 70)} | views {row['pageviews']} | "
                f"users {row['users']} | sessions {row['sessions']}"
            )
    gsc_page_header = f"## Top 5 pages (GSC clicks {p_when})"
    if gsc.get("pages_capped"):
        gsc_page_header += f"; scanned {gsc['pages_scanned']} (row limit)"
    lines.extend(
        _list_lines(
            gsc_page_header,
            gsc["pages"],
            gsc["pages_empty"],
            "no data: Search Console returned no rows",
            lambda row: (
                f"{one_line(row['page'], 80)} | clicks {row['clicks']} | impr {row['impressions']} | "
                f"CTR {fmt_ctr(row['ctr'])} | pos {fmt_pos(row['position'])}"
            ),
        )
    )
    opp_header = f"## Opportunities (GSC {opp_when}; {opportunity_rule()})"
    if gsc.get("opp_capped"):
        opp_header += f" | scanned {gsc['opp_scanned']} (row limit)"
    lines.append(opp_header)
    if gsc["empty"] or gsc["opp_empty"]:
        lines.append("no data: Search Console returned no rows")
    elif not gsc["opportunities"]:
        lines.append(f"no matches: no query met {opportunity_rule()}")
    else:
        for i, row in enumerate(gsc["opportunities"][:TOP_N], 1):
            reasons = ", ".join(row.get("reasons") or [])
            lines.append(
                f"{i}. {one_line(row['query'])} | impr {row['impressions']} | "
                f"CTR {fmt_ctr(row['ctr'])} | pos {fmt_pos(row['position'])} | {reasons}"
            )
    found = []
    for label, cur, prev in anomaly_pairs(report):
        if is_drop(cur, prev):
            found.append(f"- {label} {format_delta(cur, prev)} ({fmt_int(cur)} vs {fmt_int(prev)})")
    lines.extend(format_anomaly_lines(found))
    if len(lines) > MAX_SUMMARY_LINES:
        raise RuntimeError(
            f"summary is {len(lines)} lines; cap is {MAX_SUMMARY_LINES}"
        )
    return "\n".join(lines) + "\n"


def csv_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        text = f"{value:.6f}".rstrip("0").rstrip(".")
        return text if text not in ("", "-") else "0"
    return str(value)


def _g(block, key):
    if not block:
        return None
    return block.get(key)


def csv_row(report: dict) -> dict:
    ga = report["ga4"]
    gsc = report["gsc"]
    cc = ga["copy_coupon"]
    day = ga["day"] or {}
    prev = ga["prev_day"] or {}
    wow = ga["wow_day"] or {}
    last7 = ga["last7"] or {}
    prev7 = ga["prev7"] or {}
    if ga["totals_empty"]:
        day = prev = wow = last7 = prev7 = {}
    gday = gsc["day"] or {}
    gprev = gsc["prev_day"] or {}
    gwow = gsc["wow_day"] or {}
    g7 = gsc["last7"] or {}
    gp7 = gsc["prev7"] or {}
    g28 = gsc["d28"] or {}
    if gsc["empty"]:
        gday = gprev = gwow = g7 = gp7 = g28 = {}
    return {
        "date": report["as_of"],
        "pulled_at_utc": report["pulled_at"],
        "ga4_users": day.get("users"),
        "ga4_users_dod_prev": prev.get("users"),
        "ga4_users_wow_prev": wow.get("users"),
        "ga4_sessions": day.get("sessions"),
        "ga4_sessions_dod_prev": prev.get("sessions"),
        "ga4_sessions_wow_prev": wow.get("sessions"),
        "ga4_pageviews": day.get("pageviews"),
        "ga4_pageviews_dod_prev": prev.get("pageviews"),
        "ga4_pageviews_wow_prev": wow.get("pageviews"),
        "ga4_users_7d": last7.get("users"),
        "ga4_users_prev7": prev7.get("users"),
        "ga4_sessions_7d": last7.get("sessions"),
        "ga4_sessions_prev7": prev7.get("sessions"),
        "ga4_pageviews_7d": last7.get("pageviews"),
        "ga4_pageviews_prev7": prev7.get("pageviews"),
        "copy_coupon": None if cc["empty"] else cc["day"],
        "copy_coupon_dod_prev": None if cc["empty"] else cc["prev_day"],
        "copy_coupon_wow_prev": None if cc["empty"] else cc["wow_day"],
        "copy_coupon_7d": None if cc["empty"] else cc["last7"],
        "copy_coupon_prev7": None if cc["empty"] else cc["prev7"],
        "gsc_date": None if gsc["empty"] else gsc.get("latest"),
        "gsc_data_state": None if gsc["empty"] else gsc.get("data_state"),
        "gsc_clicks": gday.get("clicks"),
        "gsc_clicks_dod_prev": gprev.get("clicks"),
        "gsc_clicks_wow_prev": gwow.get("clicks"),
        "gsc_impressions": gday.get("impressions"),
        "gsc_impressions_dod_prev": gprev.get("impressions"),
        "gsc_impressions_wow_prev": gwow.get("impressions"),
        "gsc_ctr": gday.get("ctr"),
        "gsc_position": gday.get("position"),
        "gsc_clicks_7d": g7.get("clicks"),
        "gsc_clicks_prev7": gp7.get("clicks"),
        "gsc_impressions_7d": g7.get("impressions"),
        "gsc_impressions_prev7": gp7.get("impressions"),
        "gsc_ctr_7d": g7.get("ctr"),
        "gsc_position_7d": g7.get("position"),
        "gsc_clicks_28d": g28.get("clicks"),
        "gsc_impressions_28d": g28.get("impressions"),
        "gsc_ctr_28d": g28.get("ctr"),
        "gsc_position_28d": g28.get("position"),
        "top_query": gsc["queries"][0]["query"] if gsc["queries"] else None,
        "top_ga4_page": ga["pages"][0]["page"] if ga["pages"] else None,
        "top_gsc_page": gsc["pages"][0]["page"] if gsc["pages"] else None,
        "copy_coupon_top_page": cc["by_page"][0]["page"] if cc["by_page"] else None,
        "notes": report.get("notes") or None,
    }


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(name, path)
    except Exception:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise


def upsert_daily(path: Path, row: dict) -> None:
    """Keep one row per GA4 report date. Older dates are never deleted."""
    path.parent.mkdir(parents=True, exist_ok=True)
    existing: list[dict] = []
    if path.is_file() and path.stat().st_size > 0:
        with path.open(newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            if list(reader.fieldnames or []) != COLUMNS:
                from google_auth import die

                die(
                    f"{path} header does not match this script. "
                    "Refusing to rewrite analytics history."
                )
            for old in reader:
                existing.append(old)
    report_date = row.get("date")
    if not report_date:
        from google_auth import die

        die("analytics CSV row is missing date")
    kept = [r for r in existing if (r.get("date") or "") != report_date]
    kept.append({col: csv_cell(row.get(col)) for col in COLUMNS})
    kept.sort(key=lambda r: r.get("date") or "")
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(kept)
    atomic_write(path, buf.getvalue())
