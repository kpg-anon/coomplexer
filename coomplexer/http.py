"""Shared HTTP transport for the scrapers.

Lives apart from scrape.py so the site modules in coomplexer/sites can use it
without importing the module that imports them.

Two transports, in preference order: curl_cffi (a browser TLS fingerprint,
which defeats the Fastly/Cloudflare edge filters reddit and the archive sit
behind) and stdlib urllib as the no-dependency fallback. FlareSolverr is the
third route, for sites whose challenge needs a real browser.
"""
from __future__ import annotations

import json
import time
import urllib.request

from .term import log

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

FLARESOLVERR_TIMEOUT_MS = 60000


class HTTPStatusError(RuntimeError):
    def __init__(self, code):
        super().__init__(f"HTTP {code}")
        self.code = code


def _retryable(exc) -> bool:
    """Retry server errors and rate limits; a 4xx (blocked, banned, bad
    request) won't change on retry, so fail fast to reach the fallback.
    422 stays retryable: the Arctic Shift API throws it transiently."""
    code = getattr(exc, "code", None)
    return code is None or code >= 500 or code in (408, 422, 429)


def _http_get(url, want, timeout=60, retries=3, headers=None, cookies=None):
    """GET a URL and return parsed JSON or the body text (`want`), preferring
    curl_cffi (browser TLS fingerprint) and falling back to stdlib urllib if
    it isn't installed.

    curl_cffi defeats Fastly/Cloudflare TLS-fingerprint blocks, which makes
    the fetch robust against reddit's and the archive's edge filters. reddit
    additionally gates its JSON behind a JS challenge that mints an httpOnly
    token_v2 cookie; TLS spoofing alone can't earn it, so `cookies` (a jar
    lifted from a browser that already passed the challenge) is forwarded when
    provided. Scoped by the caller to reddit requests only -- never sent to
    redgifs or other hosts.
    """
    try:
        from curl_cffi import requests as creq
        getter = lambda: creq.get(url, impersonate="chrome", timeout=timeout,
                                  headers=headers or {}, cookies=cookies or {})
        is_curl = True
    except ImportError:
        def getter():
            hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
            if cookies:
                hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
            req = urllib.request.Request(url, headers=hdrs)
            return urllib.request.urlopen(req, timeout=timeout)
        is_curl = False

    last = None
    for attempt in range(retries):
        try:
            if is_curl:
                r = getter()
                if r.status_code != 200:
                    raise HTTPStatusError(r.status_code)
                return r.json() if want == "json" else r.text
            with getter() as resp:
                if want == "json":
                    return json.load(resp)
                return resp.read().decode("utf-8", "replace")
        except Exception as exc:  # urllib's HTTPError also carries .code
            last = exc
            if not _retryable(exc):
                log.debug(f'GET {url} failed unretryably: {exc}', exc_info=True)
                break
            if attempt < retries - 1:
                log.debug(f'GET {url} failed ({exc}); '
                          f'retry {attempt + 2}/{retries} in {2 * (attempt + 1)}s')
                time.sleep(2 * (attempt + 1))
    raise last


def http_get_json(url, timeout=60, retries=3, headers=None, cookies=None):
    return _http_get(url, "json", timeout, retries, headers, cookies)


def http_get_text(url, timeout=60, retries=3, headers=None, cookies=None):
    return _http_get(url, "text", timeout, retries, headers, cookies)


def flaresolverr_get_text(endpoint, url, timeout_ms=FLARESOLVERR_TIMEOUT_MS):
    """Fetch `url` through a FlareSolverr instance and return the rendered HTML.

    FlareSolverr drives a headless browser that clears Cloudflare's JS
    challenge, so it reaches sites (kgirls.net's search) that 403 a plain
    client. The cf_clearance cookie it earns is bound to FlareSolverr's own IP
    and browser fingerprint, so it can't be lifted back into a local curl_cffi
    request -- the fetch itself has to route through FlareSolverr. Uses stdlib
    urllib (the endpoint is a plain JSON API, no TLS-fingerprint games)."""
    payload = json.dumps(
        {"cmd": "request.get", "url": url, "maxTimeout": timeout_ms}).encode()
    req = urllib.request.Request(
        endpoint, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout_ms / 1000 + 30) as resp:
        data = json.load(resp)
    if data.get("status") != "ok":
        raise RuntimeError(f"FlareSolverr: {data.get('message') or 'request failed'}")
    return data.get("solution", {}).get("response", "")
