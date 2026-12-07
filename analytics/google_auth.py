#!/usr/bin/env python3
"""Google service-account auth for the analytics pull.

Signs a JWT with openssl (RS256) and exchanges it for an access token.
No third-party packages and no AI calls. The private key is never printed.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import NoReturn

TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = (
    "https://www.googleapis.com/auth/analytics.readonly",
    "https://www.googleapis.com/auth/webmasters.readonly",
)
MISSING_SECRET = (
    "GOOGLE_SA_JSON secret is missing or empty. "
    "Add the Google service account JSON key as repository secret GOOGLE_SA_JSON. "
    "Enable the Google Analytics Data API and the Google Search Console API, "
    "grant the service account Viewer on GA4 property 375820265, and add it as a Search Console user. "
    "Steps: docs/analytics-setup.md"
)


def die(msg: str) -> NoReturn:
    text = msg if str(msg).startswith("ERROR:") else "ERROR: " + str(msg)
    print(redact(text), file=sys.stderr, flush=True)
    raise SystemExit(1)


def redact(text: str) -> str:
    s = str(text)
    for key in ("GOOGLE_SA_JSON", "TG_BOT_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(key) or ""
        if len(val) >= 8:
            s = s.replace(val, "***")
    s = re.sub(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----",
        "***",
        s,
    )
    s = re.sub(r"ya29\.[0-9A-Za-z_\-]+", "ya29.***", s)
    return s


def load_service_account(raw: str | None) -> dict:
    """Parse the service account key from the GOOGLE_SA_JSON secret."""
    if raw is None or not str(raw).strip():
        die(MISSING_SECRET)
    text = str(raw).strip().lstrip("\ufeff")
    try:
        data = json.loads(text)
        if isinstance(data, str):
            data = json.loads(data)
    except json.JSONDecodeError:
        die(
            "GOOGLE_SA_JSON is not valid JSON. Paste the full service account key file. "
            "See docs/analytics-setup.md"
        )
    if not isinstance(data, dict):
        die("GOOGLE_SA_JSON must be a JSON object. See docs/analytics-setup.md")
    if data.get("type") != "service_account":
        die(
            "GOOGLE_SA_JSON type is %r, expected 'service_account'. See docs/analytics-setup.md"
            % (data.get("type"),)
        )
    email = data.get("client_email") or ""
    key = data.get("private_key") or ""
    if "@" not in email:
        die("GOOGLE_SA_JSON is missing client_email. See docs/analytics-setup.md")
    if "PRIVATE KEY" not in key:
        die("GOOGLE_SA_JSON is missing private_key. See docs/analytics-setup.md")
    out = dict(data)
    # Always exchange the assertion at Google. Ignore any other token_uri.
    out["token_uri"] = TOKEN_URL
    return out


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def sign_rs256(private_key_pem: str, message: bytes) -> bytes:
    if "PRIVATE KEY" not in private_key_pem:
        die("GOOGLE_SA_JSON private_key is not a PEM private key")
    fd = None
    path = None
    try:
        fd, path = tempfile.mkstemp(prefix="promore-ga-", suffix=".pem")
        os.write(fd, private_key_pem.encode("utf-8"))
        os.close(fd)
        fd = None
        os.chmod(path, 0o600)
        try:
            proc = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", path],
                input=message,
                capture_output=True,
                check=False,
                timeout=20,
            )
        except FileNotFoundError:
            die("openssl is required to sign the Google service account JWT and was not found")
        if proc.returncode != 0 or not proc.stdout:
            err = proc.stderr.decode("utf-8", "replace")[:300]
            die("openssl could not sign the Google JWT (" + redact(err) + ")")
        return proc.stdout
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if path and os.path.exists(path):
            os.remove(path)


def build_assertion(sa: dict, scopes: tuple[str, ...] = SCOPES, now: int | None = None) -> str:
    issued = int(time.time()) if now is None else int(now)
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claim = {
        "iss": sa["client_email"],
        "scope": " ".join(scopes),
        "aud": TOKEN_URL,
        "iat": issued,
        "exp": issued + 3600,
    }
    payload = b64url(json.dumps(claim, separators=(",", ":")).encode())
    signing_input = header + "." + payload
    sig = sign_rs256(sa["private_key"], signing_input.encode("ascii"))
    return signing_input + "." + b64url(sig)


def fetch_access_token(sa: dict) -> str:
    assertion = build_assertion(sa, SCOPES)
    data = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode()
    req = urllib.request.Request(
        TOKEN_URL,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "promore-analytics-pull",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
        desc = raw[:300]
        try:
            parsed = json.loads(raw)
            desc = parsed.get("error_description") or parsed.get("error") or desc
        except json.JSONDecodeError:
            pass
        die(
            "Google token request failed (HTTP %s: %s). "
            "The service account JSON key may be invalid or revoked. "
            "See docs/analytics-setup.md" % (exc.code, redact(desc))
        )
    except urllib.error.URLError as exc:
        die(
            "Google token request failed (%s). See docs/analytics-setup.md"
            % redact(getattr(exc, "reason", exc))
        )
    token = payload.get("access_token") if isinstance(payload, dict) else None
    if not token:
        die("Google token response had no access_token. See docs/analytics-setup.md")
    return token
