"""The shape of a scraping site.

Kept in its own module so a site can import it without importing the package
that imports the site.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Site:
    """How the suite treats one scraping source.

    `chain` is `(cookies, flaresolverr) -> ((label, fetch), ...)`, the
    fetchers to try in order, so a site can fall back to a mirror or an
    archive the way reddit falls back to Arctic Shift.

    A `fetch` is `(subreddit, query, cursor) -> (posts, next_cursor)`, where a
    post is a dict carrying a playable `url`, and `next_cursor` is None once
    there are no more pages.
    """
    name: str
    chain: Callable[..., tuple[tuple[str, Callable], ...]]
    #: translate a non-native search term into this language before searching
    lang: str | None = None
    #: URLs matching this go into the playlist unresolved, for mpv's ytdl hook
    passthrough: re.Pattern | None = None
