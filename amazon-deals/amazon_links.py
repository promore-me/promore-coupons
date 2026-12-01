#!/usr/bin/env python3
"""Amazon link rules (owner rule, 2026-12-01): every Amazon link we publish must
open the ARABIC amazon.sa page and carry the affiliate tag.

Format (verified 2026-12-01: /-/ar/ returns <html lang="ar-ae" dir="rtl"> even for an
English browser, while plain /dp/ opens the English page):
    product: https://www.amazon.sa/-/ar/dp/<ASIN>?tag=pmme06-21
    pages:   https://www.amazon.sa/-/ar/<path>?tag=pmme06-21   (deals, prime, events)

Standalone (stdlib only) so tg_post.py and the Buffer sender can import it.
CLI self-check:  python3 amazon_links.py "text with links"
"""
import re
import sys
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

TAG = "pmme06-21"
HOST = "www.amazon.sa"
AR_PREFIX = ""  # owner rule 2026-12-01 21:05: plain /dp/ links (Arabic /-/ar/ hurt X link previews)

# Any Amazon-ish link: amazon.<tld>, amzn.to/amzn.eu shorteners, a.co.
_AMZ_RE = re.compile(
    r"https?://(?:[A-Za-z0-9-]+\.)*(?:amazon\.[a-z.]{2,8}|amzn\.[a-z]{2,4}|a\.co)(?:/[^\s\"'<>]*)?",
    re.I,
)


def product_url(asin: str) -> str:
    asin = (asin or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{10}", asin):
        raise ValueError(f"bad ASIN: {asin!r}")
    return f"https://{HOST}{AR_PREFIX}/dp/{asin}?tag={TAG}"


def ar_tagged(url: str | None, default_path: str = "/deals") -> str:
    """Rewrite any amazon.sa URL to the Arabic /-/ar/ form with our tag (other tags dropped,
    a non-Arabic language param dropped, ref/tracking params kept)."""
    if not url:
        url = f"https://{HOST}{default_path}"
    p = urlparse(url)
    host = (p.netloc or HOST).lower()
    if host in ("amazon.sa", "m.amazon.sa"):
        host = HOST
    if host != HOST:
        raise ValueError(f"not an amazon.sa link: {url}")
    path = p.path or default_path
    if path == "/":
        path = default_path
    # strip any existing language prefix (/-/en/, /-/ar/) then add /-/ar
    path = re.sub(r"^/-/[a-z]{2}(?:_[A-Z]{2})?(?=/|$)", "", path) or default_path
    path = AR_PREFIX + path
    q = []
    for k, v in parse_qsl(p.query, keep_blank_values=True):
        kl = k.lower()
        if kl == "tag":
            continue
        if kl == "language" and not v.lower().startswith("ar"):
            continue
        q.append((k, v))
    q.append(("tag", TAG))
    return urlunparse(("https", host, path, "", urlencode(q), ""))


def link_problems(url: str) -> list[str]:
    url = url.rstrip(".,;:!?)»”’")
    p = urlparse(url)
    probs = []
    if p.netloc.lower() != HOST:
        probs.append("host is not www.amazon.sa")
    if re.match(r"^/-/[a-z]{2}", p.path):
        probs.append("language prefix in path (use plain amazon.sa/...)")
    tags = [v for k, v in parse_qsl(p.query, keep_blank_values=True) if k.lower() == "tag"]
    if tags != [TAG]:
        probs.append(f"tag must be exactly {TAG} (found {tags or 'none'})")
    return probs


def text_problems(text: str) -> list[str]:
    out = []
    for m in _AMZ_RE.finditer(text or ""):
        u = m.group(0)
        pr = link_problems(u)
        if pr:
            out.append(f"{u}: {'; '.join(pr)}")
    return out


def assert_links_ok(text: str) -> None:
    """Refuse to publish text containing any Amazon link that is not Arabic+tagged."""
    probs = text_problems(text)
    if probs:
        raise ValueError("Amazon link rule violated (need https://www.amazon.sa/...?tag="
                         f"{TAG}): " + " | ".join(probs))


def assert_payload_ok(obj) -> None:
    """Walk a JSON-ish payload (Buffer createPost input) and check every string."""
    if isinstance(obj, str):
        assert_links_ok(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            assert_payload_ok(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            assert_payload_ok(v)


if __name__ == "__main__":
    t = " ".join(sys.argv[1:]) or sys.stdin.read()
    pr = text_problems(t)
    print("OK" if not pr else "\n".join(pr))
    sys.exit(1 if pr else 0)
