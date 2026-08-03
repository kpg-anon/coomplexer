"""YouTube Shorts as a scraping source, searched by #hashtag.

Its links are the one kind that stay unresolved (see PASSTHROUGH_RE).
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request

from ..http import USER_AGENT, HTTPStatusError, _retryable, http_get_text
from ..term import log
from .base import Site

# youtube.com Shorts, by hashtag: /hashtag/<term>/shorts. The page is a JS app,
# but the first batch of results is embedded in the ytInitialData blob, and
# further batches come from the same InnerTube endpoint the page itself calls.
# Video ids are pulled with a regex over the raw JSON rather than by walking
# the response tree: the tree is renamed regularly, the ids are not.
YOUTUBE_BASE = "https://www.youtube.com"
YOUTUBE_HASHTAG_URL = YOUTUBE_BASE + "/hashtag/{tag}/shorts"
YOUTUBE_BROWSE_API = YOUTUBE_BASE + "/youtubei/v1/browse"
YOUTUBE_WATCH_URL = YOUTUBE_BASE + "/shorts/{vid}"
YT_VIDEO_ID_RE = re.compile(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"')
YT_API_KEY_RE = re.compile(r'"INNERTUBE_API_KEY"\s*:\s*"([A-Za-z0-9_-]+)"')
YT_CLIENT_VERSION_RE = re.compile(r'"INNERTUBE_CLIENT_VERSION"\s*:\s*"([\d.]+)"')
YT_CONTINUATION_RE = re.compile(r'"continuationCommand"\s*:\s*\{\s*"token"\s*:\s*"([^"]+)"')
YT_VISITOR_RE = re.compile(r'"visitorData"\s*:\s*"([^"]+)"')
YT_CLIENT_VERSION_FALLBACK = "2.20240101.00.00"
YOUTUBE_RETRIES = 3

# Page URLs that go into the playlist untouched for mpv's ytdl hook to resolve
# when the tile actually reaches them. YouTube's direct media URLs are
# short-lived and bound to the client that asked for them, so resolving at
# scrape time produces a playlist that 403s by the time it is played.
PASSTHROUGH_RE = re.compile(
    r"^https?://(?:www\.|m\.)?(?:youtube\.com|youtu\.be)/", re.IGNORECASE)

def _youtube_browse(state):
    """Ask InnerTube for the next batch of hashtag results. Returns raw JSON
    text, which the caller mines with the same regexes as the first page.

    The client context has to carry `visitorData` and the desktop platform
    fields lifted from the page: a minimal context is answered with HTTP 500
    (measured), while this one is accepted.
    """
    client = {"clientName": "WEB", "clientVersion": state["version"],
              "hl": "en", "gl": "US", "platform": "DESKTOP",
              "userAgent": USER_AGENT + ",gzip(gfe)"}
    if state.get("visitor"):
        client["visitorData"] = state["visitor"]
    payload = json.dumps({"context": {"client": client},
                          "continuation": state["token"]}).encode("utf-8")
    key = state.get("key")
    url = (f"{YOUTUBE_BROWSE_API}?key={key}&prettyPrint=false" if key
           else f"{YOUTUBE_BROWSE_API}?prettyPrint=false")
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT,
               "X-Youtube-Client-Name": "1",
               "X-Youtube-Client-Version": state["version"]}
    def once():
        try:
            from curl_cffi import requests as creq
        except ImportError:
            req = urllib.request.Request(url, data=payload, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read().decode("utf-8", "replace")
        response = creq.post(url, data=payload, headers=headers,
                             impersonate="chrome", timeout=60)
        if response.status_code != 200:
            raise HTTPStatusError(response.status_code)
        return response.text

    # InnerTube answers a perfectly good request with a sporadic 500, so a
    # single failure must not end pagination -- same retry policy as the GETs.
    last = None
    for attempt in range(YOUTUBE_RETRIES):
        try:
            return once()
        except Exception as exc:
            last = exc
            if not _retryable(exc):
                break
            if attempt < YOUTUBE_RETRIES - 1:
                log.debug(f'InnerTube continuation failed ({exc}); '
                          f'retry {attempt + 2}/{YOUTUBE_RETRIES}')
                time.sleep(1.5 * (attempt + 1))
    raise last


def _youtube_posts(blob):
    """Video ids in a page/continuation blob -> posts, newest-first order kept."""
    ids = list(dict.fromkeys(YT_VIDEO_ID_RE.findall(blob)))
    return [{"url": YOUTUBE_WATCH_URL.format(vid=vid), "youtube_id": vid}
            for vid in ids]


def fetch_page_youtube(subreddit, query, cursor=None):
    """One page of https://www.youtube.com/hashtag/<term>/shorts.

    `subreddit` is ignored (a reddit-only concept). The cursor carries the
    InnerTube credentials lifted from the first page plus the continuation
    token for the next batch.

    The links written to the playlist are the Shorts page URLs, deliberately
    left unresolved -- see PASSTHROUGH_RE.
    """
    if not query:
        raise RuntimeError(
            "the youtube source searches hashtags, so it needs a search term "
            "(e.g. coomplexer scrape --source youtube 카즈하)")

    if cursor is None:
        tag = urllib.parse.quote(query.lstrip("#"), safe="")
        html = http_get_text(YOUTUBE_HASHTAG_URL.format(tag=tag), retries=2)
        posts = _youtube_posts(html)
        key = YT_API_KEY_RE.search(html)
        version = YT_CLIENT_VERSION_RE.search(html)
        visitor = YT_VISITOR_RE.search(html)
        token = YT_CONTINUATION_RE.search(html)
        if not (posts and token):
            if posts:
                log.debug('No YouTube continuation token; single page only')
            return posts, None
        return posts, {
            "key": key.group(1) if key else None,
            "version": version.group(1) if version else YT_CLIENT_VERSION_FALLBACK,
            "visitor": visitor.group(1) if visitor else None,
            "token": token.group(1),
        }

    blob = _youtube_browse(cursor)
    posts = _youtube_posts(blob)
    following = YT_CONTINUATION_RE.search(blob)
    if not (posts and following):
        return posts, None
    return posts, {**cursor, "token": following.group(1)}

def _chain(cookies=None, flaresolverr=None):
    return (("youtube.com/shorts", fetch_page_youtube),)


SITE = Site(name="youtube", chain=_chain, passthrough=PASSTHROUGH_RE)
