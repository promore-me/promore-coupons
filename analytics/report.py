#!/usr/bin/env python3
"""Build the analytics report from GA4 and Search Console responses.

`collect` talks to a client with ga_metadata / ga_report / gsc_query.
Numbers come only from those responses. Empty responses stay empty.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import date, timedelta
from urllib.parse import quote

from google_auth import die, redact
from summary import (
    DRAFT_HOST,
    TOP_N,
    aggregate_gsc,
    range_ending,
    reporting_windows,
    select_opportunities,
    shift_days,
)

COPY_EVENT = "copy_coupon"
GSC_ROW_LIMIT = 25000
GSC_TOP_LIMIT = 1000
GA4_METRICS = ("totalUsers", "sessions", "screenPageViews")
GA4_KEYS = {"totalUsers": "users", "sessions": "sessions", "screenPageViews": "pageviews"}
RANGE_NAMES = ("day", "prev_day", "wow_day", "last7", "prev7")


def resolve_property_id(raw: str | None) -> str:
    value = (raw or "").strip() or "375820265"
    if not value.isdigit():
        die(f"GA4_PROPERTY_ID must be digits, got {value!r}. See docs/analytics-setup.md")
    return value


def resolve_gsc_site(raw: str | None) -> str:
    site = (raw or "").strip() or "sc-domain:promore.me"
    if site.startswith("sc-domain:"):
        rest = site[len("sc-domain:") :]
        if not rest or "/" in rest or " " in rest:
            die(
                "GSC_SITE_URL domain property must look like sc-domain:promore.me. "
                "See docs/analytics-setup.md"
            )
        return site
    if site.startswith("https://") or site.startswith("http://"):
        if not site.endswith("/"):
            site += "/"
        return site
    die(
        "GSC_SITE_URL must be a Search Console property: "
        "sc-domain:promore.me or https://www.promore.me/ "
        f"(got {site!r}). See docs/analytics-setup.md"
    )


def ga4_metadata_url(property_id: str) -> str:
    return f"https://analyticsdata.googleapis.com/v1beta/properties/{property_id}/metadata"


def ga4_run_report_url(property_id: str) -> str:
    return f"https://analyticsdata.googleapis.com/v1beta/properties/{property_id}:runReport"


def gsc_query_url(site: str) -> str:
    return (
        "https://searchconsole.googleapis.com/webmasters/v3/sites/"
        + quote(site, safe="")
        + "/searchAnalytics/query"
    )


def _not_contains(field: str, value: str) -> dict:
    return {
        "notExpression": {
            "filter": {
                "fieldName": field,
                "stringFilter": {
                    "matchType": "CONTAINS",
                    "value": value,
                    "caseSensitive": False,
                },
            }
        }
    }


def _exact(field: str, value: str) -> dict:
    return {
        "filter": {
            "fieldName": field,
            "stringFilter": {"matchType": "EXACT", "value": value, "caseSensitive": False},
        }
    }


def draft_exclusions() -> list[dict]:
    return [
        _not_contains("hostName", DRAFT_HOST),
        _not_contains("pagePath", DRAFT_HOST),
    ]


def _filter(extra: list[dict] | None = None) -> dict:
    return {"andGroup": {"expressions": draft_exclusions() + (extra or [])}}


def _ranges(windows: dict) -> list[dict]:
    return [
        {"startDate": windows["day"], "endDate": windows["day"], "name": "day"},
        {"startDate": windows["prev_day"], "endDate": windows["prev_day"], "name": "prev_day"},
        {"startDate": windows["wow_day"], "endDate": windows["wow_day"], "name": "wow_day"},
        {
            "startDate": windows["last7_start"],
            "endDate": windows["last7_end"],
            "name": "last7",
        },
        {
            "startDate": windows["prev7_start"],
            "endDate": windows["prev7_end"],
            "name": "prev7",
        },
    ]


def _ga_num(raw: str):
    try:
        number = float(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"GA4 returned a non-numeric metric {raw!r}") from exc
    if number.is_integer():
        return int(number)
    return number


def parse_ga4_rows(resp: dict) -> list[dict]:
    """Return [] when the API omitted rows or returned an empty list."""
    rows = (resp or {}).get("rows") or []
    if not rows:
        return []
    dim_headers = [h.get("name") for h in resp.get("dimensionHeaders") or []]
    metric_headers = [h.get("name") for h in resp.get("metricHeaders") or []]
    parsed = []
    for row in rows:
        dim_vals = row.get("dimensionValues") or []
        met_vals = row.get("metricValues") or []
        if len(dim_vals) != len(dim_headers) or len(met_vals) != len(metric_headers):
            raise RuntimeError("GA4 row does not match response headers")
        item = {}
        for i, name in enumerate(dim_headers):
            item[name] = (dim_vals[i] or {}).get("value")
        for i, name in enumerate(metric_headers):
            raw = (met_vals[i] or {}).get("value")
            item[name] = None if raw in (None, "") else _ga_num(raw)
        parsed.append(item)
    return parsed


def metrics_by_range(rows: list[dict], metric_map: dict[str, str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not rows:
        return out
    if any("dateRange" not in row for row in rows):
        raise RuntimeError("GA4 response did not label date ranges; refusing to assign numbers")
    for row in rows:
        name = row.get("dateRange")
        if name in out:
            raise RuntimeError(f"GA4 returned multiple rows for date range {name}")
        rec = {}
        for api_name, dest in metric_map.items():
            if api_name not in row or row[api_name] is None:
                raise RuntimeError(f"GA4 response missing metric {api_name}")
            rec[dest] = int(row[api_name])
        out[name] = rec
    known = set(RANGE_NAMES) | {f"date_range_{i}" for i in range(len(RANGE_NAMES))}
    unknown = [key for key in out if key not in known]
    if unknown:
        raise RuntimeError(
            f"GA4 returned unexpected date range labels {unknown}; refusing to assign numbers"
        )
    if "day" in out:
        return out
    remapped = {}
    for i, name in enumerate(RANGE_NAMES):
        alias = f"date_range_{i}"
        if name in out:
            remapped[name] = out[name]
        elif alias in out:
            remapped[name] = out[alias]
    return remapped


def _require_int(row: dict, key: str) -> int:
    if key not in row or row[key] is None:
        raise RuntimeError(f"GA4 row missing {key}")
    return int(row[key])


def _is_draft(row: dict) -> bool:
    host = (row.get("hostName") or "").lower()
    page = (row.get("pagePath") or "").lower()
    return DRAFT_HOST in host or DRAFT_HOST in page


def rollup_pages(rows: list[dict]) -> tuple[list[dict], int]:
    dropped = 0
    acc: dict[str, dict] = {}
    for row in rows:
        if _is_draft(row):
            dropped += 1
            continue
        page = row.get("pagePath") or ""
        slot = acc.setdefault(
            page, {"page": page, "pageviews": 0, "users": 0, "sessions": 0}
        )
        slot["pageviews"] += _require_int(row, "screenPageViews")
        slot["users"] += _require_int(row, "totalUsers")
        slot["sessions"] += _require_int(row, "sessions")
    pages = sorted(acc.values(), key=lambda r: (-r["pageviews"], r["page"]))
    return pages, dropped


def rollup_sources(rows: list[dict]) -> list[dict]:
    acc: dict[str, dict] = {}
    for row in rows:
        if _is_draft(row):
            continue
        name = row.get("sessionDefaultChannelGroup") or ""
        slot = acc.setdefault(name, {"source": name, "sessions": 0, "users": 0})
        slot["sessions"] += _require_int(row, "sessions")
        slot["users"] += _require_int(row, "totalUsers")
    return sorted(acc.values(), key=lambda r: (-r["sessions"], r["source"]))


def rollup_counts(rows: list[dict], dim: str, dest: str) -> list[dict]:
    acc: dict[str, dict] = {}
    for row in rows:
        if _is_draft(row):
            continue
        key = row.get(dim) or ""
        slot = acc.setdefault(key, {dest: key, "count": 0})
        slot["count"] += _require_int(row, "eventCount")
    return sorted(acc.values(), key=lambda r: (-r["count"], r[dest]))


def find_coupon_dimension(metadata: dict) -> str | None:
    names = []
    for dim in (metadata or {}).get("dimensions") or []:
        api_name = dim.get("apiName") or ""
        if "coupon" in api_name.lower():
            names.append(api_name)
    custom = [name for name in names if name.startswith("customEvent:")]
    if custom:
        return custom[0]
    return names[0] if names else None


def parse_gsc_rows(resp: dict, key: str | None) -> list[dict]:
    rows = (resp or {}).get("rows") or []
    parsed = []
    seen = set()
    for row in rows:
        for field in ("clicks", "impressions", "ctr", "position"):
            if field not in row:
                raise RuntimeError(f"Search Console row missing {field}")
        keys = row.get("keys") or []
        if key and not keys:
            raise RuntimeError("Search Console row missing keys")
        label = keys[0] if key else ""
        if key == "date":
            date.fromisoformat(label)
            if label in seen:
                raise RuntimeError(f"Search Console returned duplicate rows for {label}")
            seen.add(label)
        impressions = int(row["impressions"])
        parsed.append(
            {
                key or "value": label,
                "clicks": int(row["clicks"]),
                "impressions": impressions,
                "ctr": None if impressions == 0 else float(row["ctr"]),
                "position": None if impressions == 0 else float(row["position"]),
            }
        )
    return parsed


def _day_metrics(daily_rows: list[dict], iso: str) -> dict | None:
    matches = [row for row in daily_rows if row["date"] == iso]
    if not matches:
        return None
    row = matches[0]
    return {
        "clicks": row["clicks"],
        "impressions": row["impressions"],
        "ctr": row["ctr"],
        "position": row["position"],
    }


def _lag_days(today_iso: str, latest_iso: str | None) -> int | None:
    if not latest_iso:
        return None
    delta = (date.fromisoformat(today_iso) - date.fromisoformat(latest_iso)).days
    if delta < 0:
        return None
    return delta


def _top(rows: list[dict], score_keys: tuple[str, ...], limit: int) -> list[dict]:
    def key(row):
        return tuple(-int(row.get(name) or 0) for name in score_keys) + (str(row.get("query") or row.get("page") or ""),)

    return sorted(rows, key=key)[:limit]


def _ga_body(windows: dict, metrics: list[str], dimensions: list[str] | None = None, extra=None, limit: int | None = None, order: str | None = None, single_day: str | None = None) -> dict:
    if single_day:
        ranges = [{"startDate": single_day, "endDate": single_day, "name": "day"}]
    else:
        ranges = _ranges(windows)
    body = {
        "dateRanges": ranges,
        "metrics": [{"name": name} for name in metrics],
        "dimensionFilter": _filter(extra),
    }
    if dimensions:
        body["dimensions"] = [{"name": name} for name in dimensions]
    if limit is not None:
        body["limit"] = limit
    if order:
        body["orderBys"] = [{"metric": {"metricName": order}, "desc": True}]
    return body


def _gsc_body(start: str, end: str, dimensions: list[str] | None, row_limit: int, data_state: str) -> dict:
    body = {
        "startDate": start,
        "endDate": end,
        "rowLimit": row_limit,
        "dataState": data_state,
    }
    if dimensions:
        body["dimensions"] = dimensions
    return body


def _notes(parts: list[str]) -> str | None:
    cleaned = [part for part in parts if part]
    return "; ".join(cleaned) if cleaned else None


def collect(client, *, today: date, pulled_at: str, property_id: str, site: str) -> dict:
    windows = reporting_windows(today)
    metadata = client.ga_metadata()
    coupon_dim = find_coupon_dimension(metadata)

    totals_resp = client.ga_report(
        _ga_body(windows, list(GA4_METRICS))
    )
    pages_resp = client.ga_report(
        _ga_body(
            windows,
            list(GA4_METRICS),
            ["pagePath", "hostName"],
            limit=GSC_TOP_LIMIT,
            order="screenPageViews",
            single_day=windows["day"],
        )
    )
    sources_resp = client.ga_report(
        _ga_body(
            windows,
            ["sessions", "totalUsers"],
            ["sessionDefaultChannelGroup", "hostName"],
            limit=GSC_TOP_LIMIT,
            order="sessions",
            single_day=windows["day"],
        )
    )
    coupon_filter = [_exact("eventName", COPY_EVENT)]
    coupon_resp = client.ga_report(
        _ga_body(windows, ["eventCount"], extra=coupon_filter)
    )
    coupon_pages_resp = client.ga_report(
        _ga_body(
            windows,
            ["eventCount"],
            ["pagePath", "hostName"],
            extra=coupon_filter,
            limit=100,
            order="eventCount",
            single_day=windows["day"],
        )
    )
    coupon_by = None
    if coupon_dim:
        coupon_note = None
        try:
            coupon_by = client.ga_report(
                _ga_body(
                    windows,
                    ["eventCount"],
                    [coupon_dim],
                    extra=coupon_filter,
                    limit=50,
                    order="eventCount",
                    single_day=windows["day"],
                )
            )
        except Exception as exc:
            coupon_note = (
                f"coupon dimension {coupon_dim} could not be queried ({redact(exc)}); "
                "copy_coupon counts are by page only"
            )
    else:
        coupon_note = (
            "no coupon dimension in GA4 metadata; copy_coupon counts are by page only"
        )

    history_start = (today - timedelta(days=60)).isoformat()
    history_end = windows["day"]
    gsc_note = None
    daily_resp = client.gsc_query(_gsc_body(history_start, history_end, ["date"], GSC_ROW_LIMIT, "final"))
    daily_rows = parse_gsc_rows(daily_resp, "date")
    data_state = "final"
    if not daily_rows:
        daily_resp = client.gsc_query(
            _gsc_body(history_start, history_end, ["date"], GSC_ROW_LIMIT, "all")
        )
        daily_rows = parse_gsc_rows(daily_resp, "date")
        if daily_rows:
            data_state = "all"
            gsc_note = "no final Search Console rows; used dataState=all"

    gsc_empty = not daily_rows
    latest = max((row["date"] for row in daily_rows), default=None)
    queries: list[dict] = []
    pages: list[dict] = []
    opportunities: list[dict] = []
    queries_empty = True
    gsc_pages_empty = True
    opp_empty = True
    queries_capped = False
    pages_capped = False
    opp_capped = False
    queries_scanned = 0
    pages_scanned = 0
    opp_scanned = 0
    day_m = prev_m = wow_m = None
    last7 = prev7 = d28 = None
    last7_missing: list[str] = []
    prev7_missing: list[str] = []
    d28_missing: list[str] = []
    last7_label = ""
    d28_label = ""
    if latest:
        day_m = _day_metrics(daily_rows, latest)
        prev_m = _day_metrics(daily_rows, shift_days(latest, -1))
        wow_m = _day_metrics(daily_rows, shift_days(latest, -7))
        last7_label = "%s..%s" % range_ending(latest, 7)
        prev7_end = shift_days(range_ending(latest, 7)[0], -1)
        prev7_label_start, prev7_label_end = range_ending(prev7_end, 7)
        d28_label = "%s..%s" % range_ending(latest, 28)
        last7, last7_missing = aggregate_gsc(daily_rows, *range_ending(latest, 7))
        prev7, prev7_missing = aggregate_gsc(daily_rows, prev7_label_start, prev7_label_end)
        d28, d28_missing = aggregate_gsc(daily_rows, *range_ending(latest, 28))

        q_resp = client.gsc_query(
            _gsc_body(latest, latest, ["query"], GSC_TOP_LIMIT, data_state)
        )
        q_rows = parse_gsc_rows(q_resp, "query")
        queries_scanned = len(q_rows)
        queries_capped = queries_scanned >= GSC_TOP_LIMIT
        queries_empty = queries_scanned == 0
        queries = _top(q_rows, ("clicks", "impressions"), TOP_N)

        p_resp = client.gsc_query(
            _gsc_body(latest, latest, ["page"], GSC_TOP_LIMIT, data_state)
        )
        p_rows = parse_gsc_rows(p_resp, "page")
        pages_scanned = len(p_rows)
        pages_capped = pages_scanned >= GSC_TOP_LIMIT
        gsc_pages_empty = pages_scanned == 0
        pages = _top(p_rows, ("clicks", "impressions"), TOP_N)

        opp_start, opp_end = range_ending(latest, 28)
        o_resp = client.gsc_query(
            _gsc_body(opp_start, opp_end, ["query"], GSC_ROW_LIMIT, data_state)
        )
        o_rows = parse_gsc_rows(o_resp, "query")
        opp_scanned = len(o_rows)
        opp_capped = opp_scanned >= GSC_ROW_LIMIT
        opp_empty = opp_scanned == 0
        opportunities = select_opportunities(o_rows, TOP_N)

    total_rows = parse_ga4_rows(totals_resp)
    by_range = metrics_by_range(total_rows, GA4_KEYS) if total_rows else {}
    totals_empty = not total_rows

    def period(name: str):
        if totals_empty:
            return None
        return by_range.get(name)

    page_rows = parse_ga4_rows(pages_resp)
    pages_out, excluded = rollup_pages(page_rows) if page_rows else ([], 0)
    ga_pages_empty = not pages_out
    pages_note = None
    if page_rows and not pages_out:
        pages_note = f"no data: all returned rows were {DRAFT_HOST} and were excluded"
    elif not page_rows:
        pages_note = "no data: Analytics Data API returned no rows"

    source_rows = parse_ga4_rows(sources_resp)
    sources = rollup_sources(source_rows) if source_rows else []
    sources_empty = not sources
    sources_note = None
    if source_rows and not sources:
        sources_note = f"no data: all returned rows were {DRAFT_HOST} and were excluded"
    elif not source_rows:
        sources_note = "no data: Analytics Data API returned no rows"

    coupon_rows = parse_ga4_rows(coupon_resp)
    coupon_map = metrics_by_range(coupon_rows, {"eventCount": "eventCount"}) if coupon_rows else {}
    coupon_empty = not coupon_rows

    def coupon_count(name: str):
        if coupon_empty or name not in coupon_map:
            return None
        return coupon_map[name]["eventCount"]

    coupon_page_rows = parse_ga4_rows(coupon_pages_resp)
    by_page = rollup_counts(coupon_page_rows, "pagePath", "page") if coupon_page_rows else []
    by_coupon = None
    if coupon_by is not None and coupon_dim:
        coupon_dim_rows = parse_ga4_rows(coupon_by)
        by_coupon = rollup_counts(coupon_dim_rows, coupon_dim, "coupon") if coupon_dim_rows else []

    note_parts = []
    if totals_empty:
        note_parts.append("ga4 totals: no rows")
    if coupon_empty:
        note_parts.append("copy_coupon: no rows")
    if coupon_note and coupon_note.startswith("no coupon dimension"):
        note_parts.append("no coupon dimension")
    elif coupon_note:
        note_parts.append(coupon_note)
    if gsc_empty:
        note_parts.append("gsc: no rows")
    elif gsc_note:
        note_parts.append(gsc_note)
    if last7_missing:
        note_parts.append("gsc 7d " + ",".join(last7_missing[:5]))
    if d28_missing:
        note_parts.append(f"gsc 28d missing {len(d28_missing)}d")

    return {
        "as_of": windows["day"],
        "today": windows["today"],
        "pulled_at": pulled_at,
        "ga4_property": property_id,
        "gsc_site": site,
        "windows": windows,
        "notes": _notes(note_parts),
        "ga4": {
            "totals_empty": totals_empty,
            "day": period("day"),
            "prev_day": period("prev_day"),
            "wow_day": period("wow_day"),
            "last7": period("last7"),
            "prev7": period("prev7"),
            "pages": pages_out[:TOP_N],
            "pages_empty": ga_pages_empty,
            "pages_note": pages_note,
            "pages_excluded_draft": excluded,
            "sources": sources[:TOP_N],
            "sources_empty": sources_empty,
            "sources_note": sources_note,
            "copy_coupon": {
                "empty": coupon_empty,
                "day": coupon_count("day"),
                "prev_day": coupon_count("prev_day"),
                "wow_day": coupon_count("wow_day"),
                "last7": coupon_count("last7"),
                "prev7": coupon_count("prev7"),
                "by_page": by_page[:10],
                "by_coupon": None if by_coupon is None else by_coupon[:10],
                "dimension": coupon_dim,
                "note": coupon_note,
            },
        },
        "gsc": {
            "empty": gsc_empty,
            "data_state": None if gsc_empty else data_state,
            "latest": latest,
            "lag_days": _lag_days(windows["today"], latest),
            "note": gsc_note,
            "day": day_m,
            "prev_day": prev_m,
            "wow_day": wow_m,
            "last7": last7,
            "prev7": prev7,
            "d28": d28,
            "last7_label": last7_label,
            "d28_label": d28_label,
            "last7_missing": last7_missing,
            "prev7_missing": prev7_missing,
            "d28_missing": d28_missing,
            "queries": queries,
            "queries_empty": queries_empty if latest else True,
            "queries_capped": queries_capped,
            "queries_scanned": queries_scanned,
            "pages": pages,
            "pages_empty": gsc_pages_empty if latest else True,
            "pages_capped": pages_capped,
            "pages_scanned": pages_scanned,
            "opportunities": opportunities,
            "opp_empty": opp_empty if latest else True,
            "opp_capped": opp_capped,
            "opp_scanned": opp_scanned,
        },
    }


class GoogleClient:
    """HTTP client for the two read APIs. Raises RuntimeError with a setup hint."""

    def __init__(self, token: str, property_id: str, site: str, email: str):
        self.token = token
        self.property_id = property_id
        self.site = site
        self.email = email

    def ga_metadata(self) -> dict:
        return self._request(ga4_metadata_url(self.property_id), None)

    def ga_report(self, body: dict) -> dict:
        # GA4 runReport allows at most 4 dateRanges per request; split and merge rows.
        ranges = body.get("dateRanges") or []
        if len(ranges) <= 4:
            return self._request(ga4_run_report_url(self.property_id), body)
        # Balanced chunks (5 -> 3+2) so each request has 2+ ranges and GA4 keeps the dateRange label.
        n_parts = -(-len(ranges) // 4)
        size = -(-len(ranges) // n_parts)
        merged = None
        for i in range(0, len(ranges), size):
            part = dict(body, dateRanges=ranges[i:i + size])
            resp = self._request(ga4_run_report_url(self.property_id), part) or {}
            if merged is None:
                merged = dict(resp)
                merged["rows"] = list(resp.get("rows") or [])
            else:
                merged["rows"].extend(resp.get("rows") or [])
                merged["rowCount"] = int(merged.get("rowCount") or 0) + int(resp.get("rowCount") or 0)
        return merged

    def gsc_query(self, body: dict) -> dict:
        return self._request(gsc_query_url(self.site), body)

    def _hint(self, url: str, status: int) -> str:
        if status not in (401, 403, 404):
            return ""
        if "analyticsdata.googleapis.com" in url:
            return (
                f"Grant {self.email} Viewer on GA4 property {self.property_id} "
                "and enable the Google Analytics Data API. See docs/analytics-setup.md."
            )
        if "searchconsole.googleapis.com" in url:
            return (
                f"Add {self.email} as a user on Search Console property {self.site!r} "
                "and enable the Google Search Console API. The site string must be "
                "sc-domain:promore.me or https://www.promore.me/. See docs/analytics-setup.md."
            )
        return ""

    def _request(self, url: str, body: dict | None) -> dict:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            method="POST" if body is not None else "GET",
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "promore-analytics-pull",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
            hint = self._hint(url, exc.code)
            detail = redact(raw[:400])
            raise RuntimeError(f"HTTP {exc.code} {url}: {detail} {hint}".rstrip()) from None
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"request failed for {url}: {redact(getattr(exc, 'reason', exc))}"
            ) from None
