#!/usr/bin/env python3
"""Add Telegram UTM tags to promore.me links in post text.

Amazon links are left unchanged. Coupon posts can be forced onto the
canonical discount-codes page. Tagging is idempotent (no duplicate params).
"""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

COUPON_PAGE = "https://www.promore.me/p/discount-codes.html"
UTM_PARAMS = (
    ("utm_source", "telegram"),
    ("utm_medium", "social"),
    ("utm_campaign", "coupons"),
)
UTM_KEYS = {k.lower() for k, _ in UTM_PARAMS}
# Capture a promore.me URL; trailing sentence punctuation is split off.
URL_RE = re.compile(r"https?://(?:www\.)?promore\.me[^\s<>\"']*", re.I)
TRAIL_PUNCT = ".,;:!?)"


def tag_url(url: str) -> str:
    """Append (or refresh) Telegram UTM params on a single promore.me URL."""
    p = urlparse(url)
    host = (p.netloc or "").lower()
    if host not in ("promore.me", "www.promore.me"):
        return url
    qs = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if k.lower() not in UTM_KEYS
    ]
    qs.extend(UTM_PARAMS)
    return urlunparse(p._replace(query=urlencode(qs)))


def tag_promore_links(text: str, *, coupon_page_only: bool = False) -> str:
    """Rewrite every promore.me link in text. Amazon and other hosts stay as-is."""

    def repl(m: re.Match) -> str:
        url = m.group(0)
        trail = ""
        while url and url[-1] in TRAIL_PUNCT:
            trail = url[-1] + trail
            url = url[:-1]
        if coupon_page_only:
            url = COUPON_PAGE
        return tag_url(url) + trail

    return URL_RE.sub(repl, text or "")
