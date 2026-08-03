"""reddit as a scraping source, with the Arctic Shift archive behind it."""
from __future__ import annotations

import functools
import urllib.parse

from ..http import http_get_json
from .base import Site

# Primary source: reddit's own public www.reddit.com JSON (the original
# kpf.sh methodology) -- search.json for a term, new.json for a whole
# subreddit, paginated with the `after` fullname token. No API key needed,
# but reddit now guards these behind a JS challenge (see solver.py) and the
# .json endpoints additionally demand same-origin XHR headers.
REDDIT_JSON_URL = "https://www.reddit.com/r/{sub}/{endpoint}.json"

# reddit's edge serves the .json 403 unless the request looks like an XHR made
# from a reddit page (not a bare navigation). These make it look like one; the
# token_v2 cookie (from the challenge solve or a browser) does the rest.
REDDIT_XHR_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.reddit.com/",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
    "X-Requested-With": "XMLHttpRequest",
}

# Fallback source: the Arctic Shift reddit archive (photon-reddit.com), a
# third-party index on its own infrastructure. Used only when old.reddit
# fails or comes back empty -- it also carries banned/removed content that
# live reddit can no longer serve. Newest-first, paginated with
# `before=<created_utc>`.
ARCTIC_API = "https://arctic-shift.photon-reddit.com/api/posts/search"

PAGE_SIZE = 100

def fetch_page_reddit(subreddit, query, cursor=None, cookies=None):
    """One page straight from reddit's public JSON (kpf.sh methodology):
    search.json for a term, the new.json listing for a whole subreddit.
    Returns (posts, next_cursor); the cursor is reddit's `after` fullname.
    `cookies` (from --cookies) carries the browser's challenge token past
    reddit's JS bot-wall."""
    sub = urllib.parse.quote(subreddit)
    if query:
        url = (REDDIT_JSON_URL.format(sub=sub, endpoint="search")
               + f"?q={urllib.parse.quote(query)}&sort=new&restrict_sr=on"
               + f"&include_over_18=on&limit={PAGE_SIZE}")
    else:
        url = REDDIT_JSON_URL.format(sub=sub, endpoint="new") + f"?limit={PAGE_SIZE}"
    if cursor:
        url += f"&after={cursor}"
    data = http_get_json(url, headers=REDDIT_XHR_HEADERS, cookies=cookies).get("data") or {}
    posts = [child.get("data", {}) for child in data.get("children", [])]
    # a short page is the last page; don't bother asking for another
    return posts, data.get("after") if len(posts) >= PAGE_SIZE else None


def fetch_page_arctic(subreddit, query, cursor=None):
    """One page from the Arctic Shift archive (newest first). An empty query
    must be omitted entirely (the API rejects 'query='), which then returns
    the subreddit's newest submissions unfiltered. Returns (posts,
    next_cursor); the cursor is the oldest created_utc seen, used as
    `before` for the next page."""
    url = f"{ARCTIC_API}?subreddit={urllib.parse.quote(subreddit)}&limit={PAGE_SIZE}&sort=desc"
    if query:
        url += f"&query={urllib.parse.quote(query)}"
    if cursor:
        url += f"&before={cursor}"
    posts = http_get_json(url).get("data", [])
    # a short page is the last page; don't bother asking for another
    next_cursor = posts[-1].get("created_utc") if len(posts) >= PAGE_SIZE else None
    return posts, next_cursor

def _chain(cookies=None, flaresolverr=None):
    """reddit's fetcher carries the browser cookie jar (past its JS
    bot-wall); the Arctic Shift archive fallback needs none."""
    live = (functools.partial(fetch_page_reddit, cookies=cookies)
            if cookies else fetch_page_reddit)
    return (
        ("reddit.com", live),
        ("Arctic Shift archive (photon-reddit.com)", fetch_page_arctic),
    )


SITE = Site(name="reddit", chain=_chain)
