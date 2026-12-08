#!/usr/bin/env python3
"""Sample-data check for the analytics summary. No network and no secrets.

Run: python3 analytics/test_summary.py
"""
from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr
from datetime import date, timedelta
from pathlib import Path

import pull
from google_auth import (
    MISSING_SECRET,
    SCOPES,
    b64url_decode,
    build_assertion,
    load_service_account,
    redact,
)
from report import (
    GA4_KEYS,
    collect,
    draft_exclusions,
    find_coupon_dimension,
    ga4_run_report_url,
    gsc_query_url,
    metrics_by_range,
    parse_ga4_rows,
    parse_gsc_rows,
    resolve_gsc_site,
    resolve_property_id,
)
from summary import (
    COLUMNS,
    aggregate_gsc,
    csv_row,
    format_anomaly_lines,
    format_delta,
    format_summary,
    is_drop,
    range_ending,
    reporting_windows,
    select_opportunities,
    upsert_daily,
)

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 7)
PULLED = "2026-12-07T06:30:00Z"
FAILS: list[str] = []
CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILS.append(msg)


def run_test(fn):
    try:
        fn()
    except Exception as exc:
        FAILS.append(f"{fn.__name__}: {type(exc).__name__}: {exc}")


def _exit(fn, *args):
    buf = io.StringIO()
    with redirect_stderr(buf):
        try:
            fn(*args)
        except SystemExit as exc:
            return exc.code, buf.getvalue()
        else:
            return None, buf.getvalue()


GA_TOTALS = {
    "day": {"totalUsers": 100, "sessions": 90, "screenPageViews": 70},
    "prev_day": {"totalUsers": 200, "sessions": 100, "screenPageViews": 100},
    "wow_day": {"totalUsers": 80, "sessions": 90, "screenPageViews": 100},
    "last7": {"totalUsers": 700, "sessions": 400, "screenPageViews": 1000},
    "prev7": {"totalUsers": 500, "sessions": 800, "screenPageViews": 1000},
}
COUPON_TOTALS = {"day": 10, "prev_day": 100, "wow_day": 10, "last7": 70, "prev7": 50}

PAGE_ROWS = [
    {"pagePath": "/p/discount-codes.html", "hostName": "www.promore.me", "screenPageViews": 500, "totalUsers": 200, "sessions": 220},
    {"pagePath": "/p/noon.html", "hostName": "www.promore.me", "screenPageViews": 100, "totalUsers": 80, "sessions": 90},
    {"pagePath": "/p/amazon.html", "hostName": "www.promore.me", "screenPageViews": 80, "totalUsers": 70, "sessions": 75},
    {"pagePath": "/", "hostName": "www.promore.me", "screenPageViews": 50, "totalUsers": 40, "sessions": 45},
    {"pagePath": "/p/extra.html", "hostName": "www.promore.me", "screenPageViews": 10, "totalUsers": 8, "sessions": 9},
    {"pagePath": "/draft", "hostName": "draft.blogger.com", "screenPageViews": 99999, "totalUsers": 1, "sessions": 1},
    {"pagePath": "https://draft.blogger.com/preview", "hostName": "www.promore.me", "screenPageViews": 88888, "totalUsers": 1, "sessions": 1},
]
SOURCE_ROWS = [
    {"sessionDefaultChannelGroup": "Organic Search", "hostName": "www.promore.me", "sessions": 80, "totalUsers": 70},
    {"sessionDefaultChannelGroup": "Direct", "hostName": "www.promore.me", "sessions": 30, "totalUsers": 25},
    {"sessionDefaultChannelGroup": "Referral", "hostName": "www.promore.me", "sessions": 10, "totalUsers": 9},
    {"sessionDefaultChannelGroup": "Draft", "hostName": "draft.blogger.com", "sessions": 50000, "totalUsers": 1},
]
COUPON_PAGES = [
    {"pagePath": "/p/discount-codes.html", "hostName": "www.promore.me", "eventCount": 7},
    {"pagePath": "/p/noon.html", "hostName": "www.promore.me", "eventCount": 3},
    {"pagePath": "/draft", "hostName": "draft.blogger.com", "eventCount": 77777},
]
TOP_QUERIES = [
    ("كوبون نون", 12, 400, 12 / 400, 6.2),
    ("كود خصم", 8, 300, 8 / 300, 9.0),
    ("noon coupon", 5, 200, 0.025, 4.0),
    ("promore", 3, 150, 0.02, 3.0),
    ("خصم امازون", 2, 100, 0.02, 8.5),
    ("should not show", 1, 10, 0.1, 2.0),
]
OPP_QUERIES = [
    ("both", 2, 200, 0.01, 15.0),
    ("low ctr code", 1, 100, 0.01, 3.0),
    ("pos 20.1", 1, 80, 0.01, 20.1),
    ("page two", 5, 40, 0.125, 12.0),
    ("pos 8 exact", 1, 20, 0.05, 8.0),
    ("pos 20", 1, 20, 0.05, 20.0),
    ("borderline ctr", 1, 50, 0.02, 3.0),
    ("pos 7.9", 1, 500, 0.05, 7.9),
    ("tiny", 0, 10, 0.0, 12.0),
]
GSC_PAGES = [
    ("https://www.promore.me/p/discount-codes.html", 15, 300, 0.05, 7.0),
    ("https://www.promore.me/p/noon.html", 4, 80, 0.05, 9.0),
    ("https://www.promore.me/", 3, 70, 0.04, 5.0),
    ("https://www.promore.me/p/amazon.html", 2, 40, 0.05, 11.0),
    ("https://www.promore.me/p/extra.html", 1, 20, 0.05, 14.0),
]


def sample_daily_rows():
    rows = []
    day = date(2026, 10, 9)
    end = date(2026, 12, 4)
    while day <= end:
        iso = day.isoformat()
        clicks, impr, pos = 20, 100, 12.0
        if iso == "2026-12-04":
            clicks, impr, pos = 40, 200, 11.2
        elif iso == "2026-12-03":
            clicks, impr, pos = 100, 250, 10.0
        elif iso == "2026-11-27":
            clicks, impr, pos = 50, 100, 9.0
        rows.append({
            "date": iso,
            "clicks": clicks,
            "impressions": impr,
            "ctr": clicks / impr,
            "position": pos,
        })
        day += timedelta(days=1)
    return rows


def _ga_table(dim_names, metric_names, records):
    return {
        "dimensionHeaders": [{"name": name} for name in dim_names],
        "metricHeaders": [{"name": name} for name in metric_names],
        "rows": [
            {
                "dimensionValues": [{"value": str(rec[name])} for name in dim_names],
                "metricValues": [{"value": str(rec[name])} for name in metric_names],
            }
            for rec in records
        ],
    }


def _zero_records(records, metric_names):
    out = []
    for rec in records:
        item = dict(rec)
        for name in metric_names:
            if name in item:
                item[name] = 0
        out.append(item)
    return out


def _gsc_api(rows, key):
    return {
        "rows": [
            {
                "keys": [row[key]],
                "clicks": row["clicks"],
                "impressions": row["impressions"],
                "ctr": row["ctr"],
                "position": row["position"],
            }
            for row in rows
        ]
    }


def _query_rows(items, zero):
    rows = []
    for query, clicks, impr, ctr, pos in items:
        if zero:
            clicks, impr, ctr, pos = 0, 0, 0, 0
        rows.append({
            "query": query,
            "clicks": clicks,
            "impressions": impr,
            "ctr": ctr,
            "position": pos,
        })
    return rows


class SampleClient:
    def __init__(self, mode="sample"):
        self.mode = mode
        self.ga_bodies = []
        self.gsc_bodies = []

    def ga_metadata(self):
        if self.mode == "empty":
            return {"dimensions": [{"apiName": "hostName"}]}
        return {
            "dimensions": [
                {"apiName": "hostName"},
                {"apiName": "customEvent:coupon_code"},
                {"apiName": "pagePath"},
            ]
        }

    def ga_report(self, body):
        self.ga_bodies.append(body)
        if self.mode == "empty":
            return {"rows": []}
        return self._ga_payload(body)

    def gsc_query(self, body):
        self.gsc_bodies.append(body)
        return self._gsc_payload(body)

    def _ga_payload(self, body):
        zero = self.mode == "zero"
        blob = json.dumps(body.get("dimensionFilter") or {})
        dims = [d["name"] for d in body.get("dimensions") or []]
        metrics = [m["name"] for m in body.get("metrics") or []]
        if "copy_coupon" in blob and any("coupon" in d for d in dims):
            dim = dims[0]
            recs = [{dim: "SAVE10", "eventCount": 0 if zero else 6}, {dim: "WELCOME", "eventCount": 0 if zero else 4}]
            return _ga_table(dims, metrics, recs)
        if "copy_coupon" in blob and "pagePath" in dims:
            recs = COUPON_PAGES if not zero else _zero_records(COUPON_PAGES, metrics)
            return _ga_table(dims, metrics, recs)
        if "copy_coupon" in blob:
            totals = COUPON_TOTALS
            rows = []
            for rng in body["dateRanges"]:
                value = 0 if zero else totals[rng["name"]]
                rows.append({
                    "dimensionValues": [{"value": rng["name"]}],
                    "metricValues": [{"value": str(value)}],
                })
            return {
                "dimensionHeaders": [{"name": "dateRange"}],
                "metricHeaders": [{"name": "eventCount"}],
                "rows": rows,
            }
        if "pagePath" in dims:
            recs = PAGE_ROWS if not zero else _zero_records(PAGE_ROWS, metrics)
            return _ga_table(dims, metrics, recs)
        if "sessionDefaultChannelGroup" in dims:
            recs = SOURCE_ROWS if not zero else _zero_records(SOURCE_ROWS, metrics)
            return _ga_table(dims, metrics, recs)
        rows = []
        for rng in body["dateRanges"]:
            values = GA_TOTALS[rng["name"]]
            rows.append({
                "dimensionValues": [{"value": rng["name"]}],
                "metricValues": [{"value": "0" if zero else str(values[name])} for name in metrics],
            })
        return {
            "dimensionHeaders": [{"name": "dateRange"}],
            "metricHeaders": [{"name": name} for name in metrics],
            "rows": rows,
        }

    def _gsc_payload(self, body):
        if self.mode == "empty":
            return {}
        zero = self.mode == "zero"
        dims = body.get("dimensions") or []
        if dims == ["date"]:
            rows = []
            for row in sample_daily_rows():
                if row["date"] < body["startDate"] or row["date"] > body["endDate"]:
                    continue
                item = dict(row)
                if zero:
                    item["clicks"] = 0
                    item["impressions"] = 0
                    item["ctr"] = 0
                    item["position"] = 0
                rows.append(item)
            return _gsc_api(rows, "date")
        if dims == ["query"] and body["startDate"] == body["endDate"]:
            return _gsc_api(_query_rows(TOP_QUERIES, zero), "query")
        if dims == ["query"]:
            return _gsc_api(_query_rows(OPP_QUERIES, zero), "query")
        if dims == ["page"]:
            rows = []
            for page, clicks, impr, ctr, pos in GSC_PAGES:
                if zero:
                    clicks, impr, ctr, pos = 0, 0, 0, 0
                rows.append({
                    "page": page,
                    "clicks": clicks,
                    "impressions": impr,
                    "ctr": ctr,
                    "position": pos,
                })
            return _gsc_api(rows, "page")
        raise AssertionError("unexpected gsc body %r" % dims)


class AllStateClient(SampleClient):
    def gsc_query(self, body):
        self.gsc_bodies.append(body)
        if (body.get("dimensions") or []) == ["date"] and body.get("dataState") == "final":
            return {}
        return self._gsc_payload(body)


class GapClient(SampleClient):
    def _gsc_payload(self, body):
        resp = super()._gsc_payload(body)
        if (body.get("dimensions") or [None])[0] == "date" and resp.get("rows"):
            resp = dict(resp)
            resp["rows"] = [row for row in resp["rows"] if row["keys"][0] != "2026-12-02"]
        return resp


def run_collect(client):
    return collect(
        client,
        today=TODAY,
        pulled_at=PULLED,
        property_id="375820265",
        site="sc-domain:promore.me",
    )


def _anomaly_text(text):
    return text.split("## Anomalies", 1)[1]


def test_windows_and_math():
    windows = reporting_windows(TODAY)
    check(windows["today"] == "2026-12-07", windows["today"])
    check(windows["day"] == "2026-12-06", windows["day"])
    check(windows["prev_day"] == "2026-12-05", windows["prev_day"])
    check(windows["wow_day"] == "2026-11-29", windows["wow_day"])
    check(windows["last7_start"] == "2026-11-30" and windows["last7_end"] == "2026-12-06", windows)
    check(windows["prev7_start"] == "2026-11-23" and windows["prev7_end"] == "2026-11-29", windows)
    check(range_ending("2026-12-04", 7) == ("2026-11-28", "2026-12-04"), range_ending("2026-12-04", 7))
    check(range_ending("2026-12-04", 28) == ("2026-11-07", "2026-12-04"), range_ending("2026-12-04", 28))
    check(format_delta(100, 200) == "-50.0%", format_delta(100, 200))
    check(format_delta(100, 80) == "+25.0%", format_delta(100, 80))
    check(format_delta(70, 100) == "-30.0%", format_delta(70, 100))
    check(format_delta(5, 0) == "n/a (prev 0)", format_delta(5, 0))
    check(format_delta(0, 0) == "0%", format_delta(0, 0))
    check(format_delta(None, 1) == "n/a" and format_delta(1, None) == "n/a", "none delta")
    check(is_drop(70, 100) is False, "30.0% is not a drop")
    check(is_drop(69, 100) is True, "31% is a drop")
    check(is_drop(100, 0) is False and is_drop(None, 100) is False, "zero baseline")
    rows = [{"date": "2026-12-01", "clicks": 1, "impressions": 2, "ctr": 0.5, "position": 4.0}]
    metrics, missing = aggregate_gsc(rows, "2026-12-01", "2026-12-03")
    check(metrics["clicks"] == 1 and metrics["impressions"] == 2, metrics)
    check(missing == ["2026-12-02", "2026-12-03"], missing)
    empty, missing_all = aggregate_gsc(rows, "2026-12-02", "2026-12-03")
    check(empty is None and missing_all == ["2026-12-02", "2026-12-03"], (empty, missing_all))
    lines = format_anomaly_lines(["- a%d" % i for i in range(6)])
    check(lines[1:4] == ["- a0", "- a1", "- a2"] and lines[4] == "- +3 more", lines)
    check(format_anomaly_lines([])[1] == "- none", "none anomalies")


def test_opportunities_and_parsers():
    def q(name, impr, ctr, pos):
        return {"query": name, "clicks": 0, "impressions": impr, "ctr": ctr, "position": pos}

    picked = select_opportunities([
        q("low", 50, 0.019, 1),
        q("ctr-eq", 50, 0.02, 1),
        q("impr-49", 49, 0.0, 1),
        q("pos8", 20, 0.5, 8),
        q("pos7.9", 100, 0.5, 7.9),
        q("pos20", 20, 0.5, 20),
        q("pos20.1", 20, 0.5, 20.1),
        q("pos-low-impr", 19, 0.5, 10),
    ], limit=10)
    check([row["query"] for row in picked] == ["low", "pos20", "pos8"], [row["query"] for row in picked])
    check(picked[0]["reasons"] == ["low CTR"], picked[0]["reasons"])
    check(picked[1]["reasons"] == ["pos 8-20"], picked[1]["reasons"])
    check(parse_ga4_rows({}) == [] and parse_ga4_rows({"rows": []}) == [], "empty ga")
    check(parse_gsc_rows({}, "query") == [] and parse_gsc_rows({"rows": []}, "query") == [], "empty gsc")
    zero = parse_gsc_rows(
        {"rows": [{"keys": ["q"], "clicks": 0, "impressions": 0, "ctr": 0, "position": 0}]},
        "query",
    )[0]
    check(zero["clicks"] == 0 and zero["ctr"] is None and zero["position"] is None, zero)
    parsed = parse_ga4_rows({
        "dimensionHeaders": [{"name": "dateRange"}],
        "metricHeaders": [
            {"name": "totalUsers"},
            {"name": "sessions"},
            {"name": "screenPageViews"},
        ],
        "rows": [{
            "dimensionValues": [{"value": "date_range_0"}],
            "metricValues": [{"value": "0"}, {"value": "3"}, {"value": "4"}],
        }],
    })
    mapped = metrics_by_range(parsed, GA4_KEYS)
    check(mapped["day"]["users"] == 0 and mapped["day"]["sessions"] == 3, mapped)
    check(find_coupon_dimension({"dimensions": [{"apiName": "city"}, {"apiName": "customEvent:coupon_code"}]}) == "customEvent:coupon_code", "dim")
    check(find_coupon_dimension({"dimensions": []}) is None, "no dim")
    filters = json.dumps(draft_exclusions())
    check(filters.count("draft.blogger.com") == 2 and "hostName" in filters and "pagePath" in filters, filters)
    check(
        gsc_query_url("sc-domain:promore.me").endswith("/sites/sc-domain%3Apromore.me/searchAnalytics/query"),
        gsc_query_url("sc-domain:promore.me"),
    )
    check("https%3A%2F%2Fwww.promore.me%2F" in gsc_query_url("https://www.promore.me/"), "url prefix")
    check(ga4_run_report_url("375820265").endswith("properties/375820265:runReport"), "ga url")


def test_config_and_auth():
    check(resolve_property_id("") == "375820265", "default property")
    check(resolve_property_id(None) == "375820265", "none property")
    check(resolve_gsc_site("") == "sc-domain:promore.me", "default site")
    check(resolve_gsc_site("https://www.promore.me") == "https://www.promore.me/", "slash")
    check(resolve_gsc_site("https://www.promore.me/") == "https://www.promore.me/", "slash kept")
    code, text = _exit(resolve_property_id, "12abc")
    check(code == 1 and "GA4_PROPERTY_ID" in text, text)
    code, text = _exit(resolve_gsc_site, "promore.me")
    check(code == 1 and "sc-domain:promore.me" in text and "https://www.promore.me/" in text, text)
    code, text = _exit(load_service_account, None)
    check(code == 1 and "GOOGLE_SA_JSON secret is missing or empty" in text, text)
    check("docs/analytics-setup.md" in text, text)
    code, text = _exit(load_service_account, "not-json SECRETVALUE12345")
    check(code == 1 and "not valid JSON" in text and "SECRETVALUE12345" not in text, text)
    pem_secret = "-----BEGIN PRIVATE KEY-----\nSECRETKEYMATERIAL\n-----END PRIVATE KEY-----"
    code, text = _exit(load_service_account, json.dumps({
        "type": "user",
        "client_email": "a@b.c",
        "private_key": pem_secret,
    }))
    check(code == 1 and "SECRETKEYMATERIAL" not in text and "service_account" in text, text)
    os.environ["GOOGLE_SA_JSON"] = "super-secret-json-value"
    try:
        raw = (
            "super-secret-json-value ya29.abcDEF_123 "
            "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----"
        )
        cleaned = redact(raw)
        check("super-secret-json-value" not in cleaned, cleaned)
        check("ya29.abc" not in cleaned and "BEGIN PRIVATE KEY" not in cleaned, cleaned)
    finally:
        os.environ.pop("GOOGLE_SA_JSON", None)

    pem = subprocess.check_output(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"],
        stderr=subprocess.DEVNULL,
    )
    sa = load_service_account(json.dumps({
        "type": "service_account",
        "client_email": "reader@example.iam.gserviceaccount.com",
        "private_key": pem.decode(),
        "token_uri": "https://evil.example/token",
    }))
    check(sa["token_uri"] == "https://oauth2.googleapis.com/token", sa["token_uri"])
    now = 1700000000
    token = build_assertion(sa, SCOPES, now=now)
    header, payload, sig = token.split(".")
    claim = json.loads(b64url_decode(payload))
    check(claim["iss"] == sa["client_email"], claim)
    check(claim["iat"] == now and claim["exp"] == now + 3600, claim)
    check(claim["scope"] == " ".join(SCOPES), claim["scope"])
    check("PRIVATE KEY" not in token, "jwt leaked key")
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "k.pem"
        pub = Path(tmp) / "pub.pem"
        msg = Path(tmp) / "msg.bin"
        sigf = Path(tmp) / "sig.bin"
        key.write_bytes(pem)
        msg.write_bytes(f"{header}.{payload}".encode())
        sigf.write_bytes(b64url_decode(sig))
        subprocess.check_call(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(pub)], stdout=subprocess.DEVNULL)
        subprocess.check_call(
            ["openssl", "dgst", "-sha256", "-verify", str(pub), "-signature", str(sigf), str(msg)],
            stdout=subprocess.DEVNULL,
        )
    check(True, "signature verified")


def test_sample_summary():
    client = SampleClient()
    built = run_collect(client)
    text = format_summary(built)
    lines = text.splitlines()
    check(1 <= len(lines) <= 40, "line count %s" % len(lines))
    check(text.endswith("\n"), "trailing newline")
    check("as_of: 2026-12-06 Asia/Riyadh" in text, "as_of")
    check("pulled: 2026-12-07T06:30:00Z" in text, "pulled")
    check("ga4_property: 375820265" in text and "gsc_site: sc-domain:promore.me" in text, "ids")
    check("draft.blogger.com" in text, "draft note")
    check("users 100 (DoD -50.0%, WoW +25.0%)" in text, "users")
    check("sessions 90 (DoD -10.0%, WoW 0%)" in text, "sessions")
    check("pageviews 70 (DoD -30.0%, WoW -30.0%)" in text, "pageviews")
    check("copy_coupon 2026-12-06: 10 (DoD -90.0%, WoW 0%)" in text, "coupon")
    check("/p/discount-codes.html 7" in text and "SAVE10 6" in text, "coupon breakdown")
    check("Organic Search 80" in text, "sources")
    check("lag 3d final" in text, "lag")
    check("clicks 40 (DoD -60.0%, WoW -20.0%)" in text, "gsc clicks")
    check("impr 200 (DoD -20.0%, WoW +100.0%)" in text, "gsc impr")
    check("CTR 20.0%" in text and "pos 11.2" in text, "ctr pos")
    check("1. كوبون نون |" in text, "top query")
    check("should not show" not in text, "6th query")
    check("99999" not in text and "88888" not in text and "50000" not in text and "77777" not in text, "draft rows")
    check("1. /p/discount-codes.html |" in text, "top ga page")
    check("https://www.promore.me/p/discount-codes.html" in text, "top gsc page")
    check("\n1. both |" in text and "low ctr code" in text, "opportunities")
    check("pos 7.9" not in text and "borderline ctr" not in text and "tiny" not in text, "rejected opps")
    check("no data" not in text and "n/a" not in text, "sample should be complete:\n" + text)
    anomalies = _anomaly_text(text)
    check("GA4 users DoD -50.0% (100 vs 200)" in anomalies, anomalies)
    check("GA4 sessions 7d -50.0% (400 vs 800)" in anomalies, anomalies)
    check("copy_coupon DoD -90.0% (10 vs 100)" in anomalies, anomalies)
    check("GSC clicks DoD -60.0% (40 vs 100)" in anomalies, anomalies)
    check("pageviews" not in anomalies, anomalies)
    daily = sample_daily_rows()
    last7, missing7 = aggregate_gsc(daily, *range_ending("2026-12-04", 7))
    d28, missing28 = aggregate_gsc(daily, *range_ending("2026-12-04", 28))
    check(missing7 == [] and missing28 == [], (missing7, missing28))
    check(("clicks %s" % last7["clicks"]) in text, last7["clicks"])
    check(("clicks %s" % d28["clicks"]) in text, d28["clicks"])
    check("incomplete" not in text, "complete windows")
    check(len(client.ga_bodies) == 6, len(client.ga_bodies))
    for body in client.ga_bodies:
        blob = json.dumps(body)
        check(blob.count("draft.blogger.com") >= 2 and "notExpression" in blob, "draft filter")
    coupon_bodies = [body for body in client.ga_bodies if "copy_coupon" in json.dumps(body)]
    check(len(coupon_bodies) == 3, len(coupon_bodies))
    date_bodies = [body for body in client.gsc_bodies if body.get("dimensions") == ["date"]]
    check(len(date_bodies) == 1 and date_bodies[0]["dataState"] == "final", date_bodies)
    row = csv_row(built)
    check(list(row.keys()) == COLUMNS, "csv columns")
    check(row["ga4_users"] == 100 and row["ga4_users_dod_prev"] == 200, row["ga4_users"])
    check(row["gsc_clicks"] == 40 and row["gsc_date"] == "2026-12-04", row["gsc_clicks"])
    check(row["top_query"] == "كوبون نون", row["top_query"])
    check(not row["notes"], row["notes"])
    return text


def test_empty_and_zero():
    empty = format_summary(run_collect(SampleClient("empty")))
    check("no data: Analytics Data API returned no rows" in empty, "empty ga")
    check("no data: Search Console returned no rows" in empty, "empty gsc")
    check("no coupon dimension" in empty, "empty coupon note")
    check("users 0" not in empty and "clicks 0" not in empty, "empty invented zeros")
    check(len(empty.splitlines()) <= 40, "empty lines")
    zero = format_summary(run_collect(SampleClient("zero")))
    check("users 0" in zero and "clicks 0" in zero, "real zeros")
    check("returned no rows" not in zero, "zeros are rows")
    check(len(zero.splitlines()) <= 40, "zero lines")


def test_gap_and_all_state():
    gap = format_summary(run_collect(GapClient()))
    check("incomplete: missing 2026-12-02" in gap, "gap")
    check("clicks 40" in gap, "gap kept real day")
    client = AllStateClient()
    text = format_summary(run_collect(client))
    states = [body["dataState"] for body in client.gsc_bodies]
    check(states[0] == "final" and states[1] == "all", states)
    check(all(state == "all" for state in states[2:]), states)
    check("used dataState=all" in text and "lag 3d all" in text and "clicks 40" in text, text)


def test_csv_and_missing_secret():
    built = run_collect(SampleClient())
    row = csv_row(built)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "daily.csv"
        upsert_daily(path, row)
        older = dict(row)
        older["date"] = "2026-12-05"
        older["ga4_users"] = 7
        upsert_daily(path, older)
        row["ga4_users"] = 111
        upsert_daily(path, row)
        with path.open(newline="", encoding="utf-8") as fh:
            stored = list(csv.DictReader(fh))
        check([item["date"] for item in stored] == ["2026-12-05", "2026-12-06"], [item["date"] for item in stored])
        check(stored[0]["ga4_users"] == "7" and stored[1]["ga4_users"] == "111", stored)
        check(stored[1]["ga4_users_dod_prev"] == "200", stored[1])
        bad = Path(tmp) / "bad.csv"
        bad.write_text("date,other\n2026-12-01,1\n", encoding="utf-8")
        before = bad.read_text(encoding="utf-8")
        code, text = _exit(upsert_daily, bad, {"date": "2026-12-06"})
        check(code == 1 and bad.read_text(encoding="utf-8") == before, text)
        empty_row = csv_row(run_collect(SampleClient("empty")))
        check(empty_row["ga4_users"] is None and empty_row["gsc_clicks"] is None, empty_row)
        check("no rows" in (empty_row["notes"] or ""), empty_row["notes"])
        empty_path = Path(tmp) / "empty.csv"
        upsert_daily(empty_path, empty_row)
        written = empty_path.read_text(encoding="utf-8")
        check("None" not in written, written)
        with empty_path.open(newline="", encoding="utf-8") as fh:
            parsed = list(csv.DictReader(fh))
        check(parsed[0]["ga4_users"] == "" and parsed[0]["gsc_clicks"] == "", parsed[0])

    saved = os.environ.get("GOOGLE_SA_JSON")
    os.environ.pop("GOOGLE_SA_JSON", None)
    out = Path(tempfile.mkdtemp()) / "analytics-out"
    os.environ["ANALYTICS_OUT_DIR"] = str(out)
    os.environ["GA4_PROPERTY_ID"] = "not-digits"
    try:
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = pull.main([])
        check(code == 1, code)
        check(not out.exists(), "missing secret wrote files")
        check("GOOGLE_SA_JSON secret is missing or empty" in buf.getvalue(), buf.getvalue())
        check("docs/analytics-setup.md" in buf.getvalue(), buf.getvalue())
    finally:
        if saved is None:
            os.environ.pop("GOOGLE_SA_JSON", None)
        else:
            os.environ["GOOGLE_SA_JSON"] = saved
        os.environ.pop("ANALYTICS_OUT_DIR", None)
        os.environ.pop("GA4_PROPERTY_ID", None)


def test_repo_files():
    # Committed outputs are placeholders until the first pull, then real rows.
    # Either shape is valid; neither may depend on today's date or metric values.
    summary = (ROOT / "data/analytics/summary.md").read_text(encoding="utf-8")
    lines = summary.splitlines()
    check(summary.endswith("\n") and lines and lines[0] == "# ProMore analytics", lines[:1])
    check(len(lines) <= 40, "summary lines %s" % len(lines))
    if "not pulled yet" in summary:
        check("no data" in summary, summary)
        check("users " not in summary, summary)
    else:
        head = lines[1] if len(lines) > 1 else ""
        check("as_of:" in head and "Asia/Riyadh" in head and "pulled:" in head, head)
        check("ga4_property:" in summary and "gsc_site:" in summary, "summary ids")
        check("## Anomalies" in summary, "anomalies")
    with (ROOT / "data/analytics/daily.csv").open(newline="", encoding="utf-8") as fh:
        parsed = list(csv.reader(fh))
    check(bool(parsed) and parsed[0] == COLUMNS, parsed[:1])
    for item in parsed[1:]:
        check(len(item) == len(COLUMNS), "csv width %s" % len(item))
    check(len(COLUMNS) == len(set(COLUMNS)), "duplicate columns")
    workflow = (ROOT / ".github/workflows/analytics.yml").read_text(encoding="utf-8")
    for needle in (
        'cron: "30 6 * * *"',
        "workflow_dispatch",
        "GOOGLE_SA_JSON",
        "GA4_PROPERTY_ID",
        "GSC_SITE_URL",
        "python3 analytics/test_summary.py",
        "python3 analytics/pull.py",
        "data/analytics/summary.md",
        "data/analytics/daily.csv",
        "docs/analytics-setup.md",
        "GOOGLE_SA_JSON secret is missing or empty",
    ):
        check(needle in workflow, "workflow missing " + needle)
    lowered = workflow.lower()
    for banned in ("tg_bot_token", "openai", "anthropic", "generativelanguage"):
        check(banned not in lowered, "workflow contains " + banned)
    check(MISSING_SECRET.startswith("GOOGLE_SA_JSON secret is missing or empty"), MISSING_SECRET)
    docs = (ROOT / "docs/analytics-setup.md").read_text(encoding="utf-8")
    for needle in (
        "GOOGLE_SA_JSON",
        "GA4_PROPERTY_ID",
        "GSC_SITE_URL",
        "375820265",
        "sc-domain:promore.me",
        "https://www.promore.me/",
        "Google Analytics Data API",
        "Google Search Console API",
        "Viewer",
        "copy_coupon",
        "draft.blogger.com",
    ):
        check(needle in docs, "docs missing " + needle)


def main():
    for fn in (
        test_windows_and_math,
        test_opportunities_and_parsers,
        test_config_and_auth,
        test_sample_summary,
        test_empty_and_zero,
        test_gap_and_all_state,
        test_csv_and_missing_secret,
        test_repo_files,
    ):
        run_test(fn)
    if FAILS:
        print("FAILED %s checks" % len(FAILS), file=sys.stderr)
        for item in FAILS:
            print("- " + item, file=sys.stderr)
        return 1
    print("ok %s checks" % CHECKS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
