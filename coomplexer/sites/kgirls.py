"""kgirls.net as a scraping source: a self-hosting k-pop gif board whose
search sits behind Cloudflare, so its list pages route through FlareSolverr."""
from __future__ import annotations

import functools
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from ..http import flaresolverr_get_text, http_get_text
from ..term import log
from .base import Site

# kgirls.net (a Rhymix/XE k-pop gif board that hosts its own media). The
# tag-search list sits behind Cloudflare's JS challenge and 403s any plain
# client, so list pages are fetched through FlareSolverr (see below); post
# pages and the media files themselves serve directly (verified via Chrome
# DevTools MCP + curl, 2026-07). Each post page embeds its clips as
# <video src="/files/attach/.../XX.mp4"> (root-relative); made absolute those
# are directly playable, so no resolution step is needed. 22 posts per page;
# an out-of-range page returns empty (unlike kkzz, which clamps).
KGIRLS_BASE = "https://www.kgirls.net"
KGIRLS_POST_RE = re.compile(r'href="(?:https://www\.kgirls\.net)?/mgall/(\d+)')
KGIRLS_VIDEO_RE = re.compile(
    r'<video[^>]+src="(/files/attach/[^"]+\.(?:mp4|webm))"', re.IGNORECASE)
# Cloudflare's interstitial, so a direct fetch that slips through can be
# spotted and retried through FlareSolverr.
CF_CHALLENGE_RE = re.compile(
    r"Just a moment|challenge-platform|cf-browser-verification", re.IGNORECASE)
FLARESOLVERR_TIMEOUT_MS = 60000

def _kgirls_get(url, flaresolverr, allow_direct=True):
    """Fetch a kgirls.net page. Post pages and media serve directly, so those
    try curl_cffi first; the search list is Cloudflare-guarded (403), so it
    goes straight through FlareSolverr. A direct fetch that comes back as the
    challenge interstitial is retried through FlareSolverr too."""
    if allow_direct:
        try:
            html = http_get_text(url, retries=2)
            if not CF_CHALLENGE_RE.search(html[:2000]):
                return html
            log.debug(f'{url} returned the Cloudflare interstitial; '
                      f'retrying through FlareSolverr')
        except Exception as exc:
            log.debug(f'Direct fetch of {url} failed ({exc}); '
                      f'falling back to FlareSolverr', exc_info=True)
    if not flaresolverr:
        raise RuntimeError(
            "kgirls.net is behind Cloudflare; point --flaresolverr at a "
            "FlareSolverr endpoint (or set [scrape] flaresolverr in config.toml).")
    return flaresolverr_get_text(flaresolverr, url)


def _kgirls_list_url(query, page):
    params = {"page": page}
    if query:
        params.update(_filter="search", search_target="title_content",
                      search_keyword=query)
    return f"{KGIRLS_BASE}/mgall?" + urllib.parse.urlencode(params)


def _kgirls_post_media(vid, flaresolverr):
    """Absolute media URLs embedded in one kgirls.net post page, in page order.
    One dead post shouldn't sink the whole list page, so failures yield []."""
    try:
        html = _kgirls_get(f"{KGIRLS_BASE}/mgall/{vid}", flaresolverr)
    except Exception as exc:
        log.debug(f'kgirls post {vid} could not be fetched: {exc}', exc_info=True)
        return []
    urls = []
    for src in KGIRLS_VIDEO_RE.findall(html):
        full = KGIRLS_BASE + src
        if full not in urls:
            urls.append(full)
    return urls


def fetch_page_kgirls(subreddit, query, cursor=None, flaresolverr=None):
    """One kgirls.net tag-search page -> one post dict per embedded clip.
    `subreddit` is ignored; an empty query lists the whole board newest-first.
    The cursor is the next page number; an empty page (past the end) stops
    pagination. Needs a FlareSolverr endpoint for the Cloudflare-guarded list;
    post pages and media then fetch directly."""
    page = cursor or 1
    html = _kgirls_get(_kgirls_list_url(query, page), flaresolverr, allow_direct=False)
    vids = list(dict.fromkeys(KGIRLS_POST_RE.findall(html)))
    if not vids:
        return [], None

    posts = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        media_lists = pool.map(lambda v: _kgirls_post_media(v, flaresolverr), vids)
        for vid, media in zip(vids, media_lists, strict=True):
            posts.extend({"url": url, "kgirls_vid": vid} for url in media)
    return posts, page + 1

def _chain(cookies=None, flaresolverr=None):
    return (("kgirls.net", functools.partial(fetch_page_kgirls,
                                             flaresolverr=flaresolverr)),)


SITE = Site(name="kgirls", chain=_chain, lang="ko")
