"""The scraping sites, one module each.

Adding a site is adding a file here and one line in SITES. A site module
defines its own URLs, regexes and page fetchers, then exports a `SITE`
describing how the rest of the suite should treat it:

    SITE = Site(
        name="example",                  # the --source value
        chain=_example_chain,            # (cookies, flaresolverr) -> ((label, fetch), ...)
        lang="ko",                       # optional: translate the term for this site
        passthrough=EXAMPLE_URL_RE,      # optional: links go in unresolved
    )

A `fetch` is `(subreddit, query, cursor) -> (posts, next_cursor)`, where a
post is a dict carrying a playable `url` and `next_cursor` is None on the last
page. `chain` returns fetchers to try in order, so a site can fall back to a
mirror or an archive (reddit does).

Everything the CLI, the config validator and the scrape pipeline need about
sites comes from this registry, so none of them carry a hard-coded site list.
"""
from __future__ import annotations

import re

from . import kgirls, kkzz, reddit, youtube
from .base import Site

SITES: dict[str, Site] = {
    site.name: site
    for site in (reddit.SITE, kkzz.SITE, kgirls.SITE, youtube.SITE)
}


def names() -> list[str]:
    """Every --source value, sorted, as the CLI and its errors list them."""
    return sorted(SITES)


def chain_for(name: str, cookies=None, flaresolverr=None):
    """(label, fetcher) pairs for one source, in fallback order."""
    return SITES[name].chain(cookies, flaresolverr)


def langs() -> dict[str, str]:
    """{source: language} for the sites whose search term gets translated."""
    return {name: site.lang for name, site in SITES.items() if site.lang}


def passthrough_patterns() -> tuple[re.Pattern, ...]:
    """Patterns for links that belong in the playlist exactly as scraped."""
    return tuple(site.passthrough for site in SITES.values() if site.passthrough)
