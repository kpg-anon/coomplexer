# Adding a scraping site

A site is one file in this folder plus one name in `__init__.py`. Nothing in
`scrape.py`, the CLI, or the config validator needs to change — they all read
the registry.

## 1. Write the module

```python
# coomplexer/sites/example.py
"""example.com as a scraping source."""
from __future__ import annotations

import re

from ..http import http_get_text
from .base import Site

EXAMPLE_LIST_URL = "https://example.com/search?q={q}&page={page}"
EXAMPLE_MEDIA_RE = re.compile(r'<video[^>]+src="([^"]+)"')


def fetch_page_example(subreddit, query, cursor=None):
    """One page -> (posts, next_cursor).

    `subreddit` is reddit-only; ignore it. `cursor` is whatever your fetcher
    needs to ask for the next page — a page number, a token, a tuple — and it
    comes back to you untouched. Return `None` for it on the last page.
    """
    page = cursor or 1
    html = http_get_text(EXAMPLE_LIST_URL.format(q=query, page=page))
    posts = [{"url": url} for url in EXAMPLE_MEDIA_RE.findall(html)]
    return posts, page + 1 if posts else None


def _chain(cookies=None, flaresolverr=None):
    return (("example.com", fetch_page_example),)


SITE = Site(name="example", chain=_chain)
```

## 2. Register it

```python
# coomplexer/sites/__init__.py
from . import example, kgirls, kkzz, reddit, youtube

SITES = {site.name: site for site in
         (reddit.SITE, kkzz.SITE, kgirls.SITE, youtube.SITE, example.SITE)}
```

`--source example` now works, `--source all` includes it, `config.toml`
validation accepts it, and the error message for an unknown source lists it.

## The contract

**A post** is a dict with a playable `url`. Anything else you put in it is
ignored by the pipeline but useful when debugging. Static images, reddit
permalinks and dead hosts are filtered out for you (`scrape.is_playable`).

**A cursor** is opaque to the pipeline. `None` in means "first page"; `None`
out means "no more pages". Failing on the *first* page propagates so the
chain can fall back; failing later keeps what was already collected.

**A chain** returns fetchers to try in order. Return more than one to give a
site a fallback — reddit falls back to the Arctic Shift archive. Bind
per-run context (`cookies`, `flaresolverr`) with `functools.partial`.

## Optional behaviours

| `Site` field | Effect |
|---|---|
| `lang="ko"` | the search term is auto-translated into this language for this site (`--no-translate` opts out; a piped term like `"iroha\|이로하"` overrides it) |
| `passthrough=RE` | URLs matching this go into the playlist **unresolved**, for mpv's yt-dlp hook to open at play time. Use it when a host's direct media URLs expire or are client-bound, as YouTube's are — and note the pipeline then keeps mpv's ytdl hook enabled for that playlist |

## Transport

Use `..http`: `http_get_text`, `http_get_json` (curl_cffi with a browser TLS
fingerprint, falling back to stdlib urllib) and `flaresolverr_get_text` for a
Cloudflare-guarded page. All of them retry 5xx/429 and raise
`HTTPStatusError` with a `.code`.

## Tests

Put the site's tests next to the existing ones in `tests/test_coomplexer.py`
and patch **the site module**, not `scrape`:

```python
from coomplexer.sites import example as site_example

monkeypatch.setattr(site_example, 'http_get_text', lambda url, **kw: FIXTURE)
```
