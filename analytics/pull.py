#!/usr/bin/env python3
"""Pull GA4 and Search Console into data/analytics. No AI calls.

Reads GOOGLE_SA_JSON (required), GA4_PROPERTY_ID, and GSC_SITE_URL.
Writes summary.md and one daily.csv row. Writes nothing and exits non-zero
when the secret is missing or an API call fails.

  python3 analytics/pull.py
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google_auth import fetch_access_token, load_service_account, redact
from report import GoogleClient, collect, resolve_gsc_site, resolve_property_id
from summary import atomic_write, csv_row, format_summary, upsert_daily

ROOT = Path(__file__).resolve().parent.parent


def riyadh_today():
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Asia/Riyadh")).date()
    except Exception:
        return datetime.now(timezone(timedelta(hours=3))).date()


def out_dir() -> Path:
    raw = os.environ.get("ANALYTICS_OUT_DIR")
    if raw:
        return Path(raw)
    return ROOT / "data" / "analytics"


def _main() -> int:
    sa = load_service_account(os.environ.get("GOOGLE_SA_JSON"))
    property_id = resolve_property_id(os.environ.get("GA4_PROPERTY_ID"))
    site = resolve_gsc_site(os.environ.get("GSC_SITE_URL"))
    token = fetch_access_token(sa)
    client = GoogleClient(token, property_id, site, sa["client_email"])
    today = riyadh_today()
    pulled_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    report = collect(
        client,
        today=today,
        pulled_at=pulled_at,
        property_id=property_id,
        site=site,
    )
    text = format_summary(report)
    row = csv_row(report)
    dest = out_dir()
    upsert_daily(dest / "daily.csv", row)
    atomic_write(dest / "summary.md", text)
    sys.stdout.write(text)
    print(f"wrote {dest / 'summary.md'} and {dest / 'daily.csv'} (as_of {report['as_of']})")
    return 0


def main(argv=None) -> int:
    del argv
    try:
        return _main()
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(redact(str(code)), file=sys.stderr)
        return 1
    except Exception as exc:
        print("ERROR: " + redact(str(exc)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
