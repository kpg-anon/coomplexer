"""Headless bypass for reddit's JS challenge (the js_challenge bot-wall).

reddit answers unauthenticated JSON requests with a tiny HTML page whose
inline script computes a `solution` from a server-issued seed, then submits it
to mint a `token_v2` cookie. We fetch that page, run its script, submit the
solution, and hand back the resulting cookie jar. The .json endpoints then
also demand same-origin XHR headers (see REDDIT_XHR_HEADERS in scrape).

The solution is computed by *executing the actual challenge script* with Deno
under a minimal DOM shim, so it survives reddit changing the computation. When
Deno isn't on PATH we fall back to replicating the current operation (the seed
string repeated), which works today but would break if reddit changes the math.
No browser is required either way.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

from .term import NC, YELLOW, log, tlog

CHALLENGE_TIMEOUT = 30  # seconds per challenge request

# The challenge page inlines one <script> that touches document.forms; grab it.
CHALLENGE_SCRIPT_RE = re.compile(r"<script[^>]*>(.*?document\.forms.*?)</script>", re.S)
SEED_RE = re.compile(r'\)\("([0-9a-fA-F]+)"\)')
TOKEN_RE = re.compile(r'name="token"\s+value="([0-9a-fA-F]+)"')
ACTION_RE = re.compile(r'<form[^>]*action="([^"]+)"')

# Minimal DOM shim: enough of document/forms for the challenge script to run
# and set the solution, which we print. Query string arrives as Deno.args[0].
_DENO_DRIVER = r"""
const QUERY = Deno.args[0] || "";
const solEl = { value: null };
const form = {
  set onsubmit(fn) { this._on = fn; },
  get onsubmit() { return this._on; },
  elements: { namedItem: (n) => (n === "solution" ? solEl : { value: null }) },
  appendChild() {},
  requestSubmit() {},
};
const listeners = {};
globalThis.document = {
  addEventListener: (ev, fn) => { listeners[ev] = fn; },
  forms: [form],
  createElement: () => ({}),
  location: { search: QUERY },
};
__CHALLENGE_SCRIPT__
await (listeners["DOMContentLoaded"] || (() => {}))({});
console.log(solEl.value ?? "");
"""


def deno_available() -> bool:
    return bool(shutil.which("deno"))


def _solve_with_deno(script: str, query: str) -> str:
    driver = _DENO_DRIVER.replace("__CHALLENGE_SCRIPT__", script)
    with tempfile.TemporaryDirectory(prefix="rsolve_") as d:
        path = os.path.join(d, "solve.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(driver)
        # No net/read/write perms are needed by the shim, so none are granted.
        proc = subprocess.run(["deno", "run", "--quiet", "--no-check", path, query],
                              capture_output=True, text=True, timeout=30)
    solution = proc.stdout.strip()
    if not solution:
        raise RuntimeError(f"deno produced no solution ({proc.stderr.strip()[:200]})")
    return solution


def _solve_in_python(script: str) -> str:
    """Replicate the current challenge operation (solution = seed repeated)
    without a JS engine. Best-effort: breaks if reddit changes the math."""
    m = SEED_RE.search(script)
    if not m:
        raise RuntimeError("challenge shape changed; install Deno for a real solver")
    return m.group(1) * 2


def compute_solution(html: str, query: str, method: str = "auto") -> str:
    """Run the challenge script from `html` and return its solution.
    method: 'auto' (Deno if present, else Python), 'deno', or 'python'."""
    m = CHALLENGE_SCRIPT_RE.search(html)
    if not m:
        raise RuntimeError("no challenge script found in reddit response")
    script = m.group(1).strip()
    if method == "python":
        return _solve_in_python(script)
    if method == "deno" and not deno_available():
        sys.exit("--solver deno: deno not found on PATH (install from https://deno.com).")
    if method in ("auto", "deno") and deno_available():
        try:
            return _solve_with_deno(script, query)
        except Exception as exc:
            if method == "deno":
                raise
            log.debug('Deno solve raised', exc_info=True)
            tlog(f"{YELLOW}deno solve failed ({exc}); falling back to python.{NC}",
                 important=True)
    return _solve_in_python(script)


def authenticate(subreddit: str, query: str, method: str = "auto") -> dict | None:
    """Solve reddit's JS challenge headlessly and return a cookie jar (dict)
    carrying token_v2 for the .json endpoints, or None if the bypass can't run
    (caller then falls back to the archive)."""
    try:
        from curl_cffi import requests as creq
    except ImportError:
        tlog(f"{YELLOW}Challenge solver needs curl_cffi "
             f"(pip install 'coomplexer[net]').{NC}")
        return None

    sub = urllib.parse.quote(subreddit)
    if query:
        page = (f"https://www.reddit.com/r/{sub}/search/"
                f"?q={urllib.parse.quote(query)}&sort=new&restrict_sr=1")
    else:
        page = f"https://www.reddit.com/r/{sub}/new/"

    session = creq.Session(impersonate="chrome")
    try:
        # a hung reddit connection would otherwise stall the entire scrape
        # with no way out but Ctrl-C
        html = session.get(page, timeout=CHALLENGE_TIMEOUT).text
        if "js_challenge" in html:
            search = urllib.parse.urlsplit(page).query
            solution = compute_solution(html, f"?{search}" if search else "", method)
            token = TOKEN_RE.search(html)
            action = ACTION_RE.search(html)
            if not (token and action):
                raise RuntimeError("challenge page missing token/action")
            session.get("https://www.reddit.com" + action.group(1),
                        params={"solution": solution, "js_challenge": "1",
                                "token": token.group(1), "jsc_orig_r": "",
                                "q": query, "sort": "new", "restrict_sr": "1"},
                        timeout=CHALLENGE_TIMEOUT)
        jar = {c.name: c.value for c in session.cookies.jar}
    finally:
        session.close()
    if "token_v2" not in jar:
        raise RuntimeError("challenge solve did not mint token_v2")
    return jar
