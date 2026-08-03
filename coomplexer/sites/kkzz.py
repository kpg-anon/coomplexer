"""kkzz.kr as a scraping source: a WordPress board of k-pop fancam clips."""
from __future__ import annotations

import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from ..http import http_get_text
from ..term import log
from .base import Site

# kkzz.kr (KKonG's gif workshop): a WordPress board (mangboard plugin) of
# k-pop fancam clips. No JSON API -- the tag-search list and the post pages
# are all server-rendered HTML (verified via Chrome DevTools MCP, 2026-07).
# Each post page embeds its clips as <video src="https://imgur.com/XX.mp4">;
# rewritten to i.imgur.com those are directly playable, so no resolution
# step is needed. 16 posts per list page.
KKZZ_BASE = "https://kkzz.kr/"
KKZZ_PAGE_SIZE = 16
# hrefs are entity-encoded (&#038;vid=123), so match the bare key=value.
KKZZ_VID_RE = re.compile(r"vid=(\d+)")
KKZZ_BOARD_PAGE_RE = re.compile(r"board_page=(\d+)")
KKZZ_VIDEO_TAG_RE = re.compile(r'<video[^>]+src="(https?://[^"]+)"', re.IGNORECASE)
# imgur.com/<id>.mp4 302s to a text/html page for some clients; the i.imgur.com
# CDN host serves the file to anyone (mpv, yt-dlp, curl) -- rewrite up front.
IMGUR_MEDIA_RE = re.compile(
    r"https?://(?:www\.)?imgur\.com/([A-Za-z0-9]+\.(?:mp4|webm|gifv?))", re.IGNORECASE)

def _kkzz_list_url(query, page):
    params = {"board_name": "board1", "mode": "list", "board_page": page}
    if query:
        params.update(search_field="fn_tag", search_text=query, stag=query)
    return KKZZ_BASE + "?" + urllib.parse.urlencode(params)


def _kkzz_post_media(vid):
    """Direct media URLs embedded in one kkzz.kr post page, in page order.
    One dead post shouldn't sink the whole list page, so failures yield []."""
    try:
        html = http_get_text(f"{KKZZ_BASE}?vid={vid}", retries=2)
    except Exception as exc:
        log.debug(f'kkzz post {vid} could not be fetched: {exc}', exc_info=True)
        return []
    urls = []
    for src in KKZZ_VIDEO_TAG_RE.findall(html):
        src = IMGUR_MEDIA_RE.sub(lambda m: f"https://i.imgur.com/{m.group(1)}", src)
        if src not in urls:  # desktop+mobile markup repeats every clip
            urls.append(src)
    return urls


def fetch_page_kkzz(subreddit, query, cursor=None):
    """One kkzz.kr tag-search page -> one post dict per embedded clip.
    `subreddit` is ignored (reddit-only concept); an empty query lists the
    whole board newest-first. The cursor is the next board_page number.

    Requesting past the last page doesn't 404 -- the board clamps to the
    last page and serves it again -- so the end is detected from the
    pagination bar: no link to a higher page means this page is the last."""
    page = cursor or 1
    html = http_get_text(_kkzz_list_url(query, page))
    vids = list(dict.fromkeys(KKZZ_VID_RE.findall(html)))
    if not vids:
        return [], None

    posts = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for vid, media in zip(vids, pool.map(_kkzz_post_media, vids), strict=True):
            posts.extend({"url": url, "kkzz_vid": vid} for url in media)

    last_page = max((int(p) for p in KKZZ_BOARD_PAGE_RE.findall(html)), default=page)
    return posts, page + 1 if page < last_page else None

def _chain(cookies=None, flaresolverr=None):
    return (("kkzz.kr", fetch_page_kkzz),)


SITE = Site(name="kkzz", chain=_chain, lang="ko")
