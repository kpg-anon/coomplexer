"""scrape - subreddit video scraper / player / downloader (was kpf.py)."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import db as media_db
from . import grid as grid_mod
from . import media
from . import sites
from . import solver
from .http import (USER_AGENT, HTTPStatusError, _retryable,  # noqa: F401
                   flaresolverr_get_text, http_get_json, http_get_text)
from .sites.kgirls import _kgirls_get, fetch_page_kgirls  # noqa: F401
from .sites.kkzz import fetch_page_kkzz  # noqa: F401
from .sites.reddit import fetch_page_arctic, fetch_page_reddit  # noqa: F401
from .sites.youtube import fetch_page_youtube  # noqa: F401
from .term import GREEN, NC, PURPLE, RED, YELLOW, log, print_box, tlog
from .translate import (HANGUL_RE, SOURCE_LANGS, TRANSLATE_API,  # noqa: F401
                        split_term, term_for_source, translate_term)
from .utils import (StreamingPlaylist, is_url, launch_detached, load_cookies,
                    playlist_name, slugify)

# Transport lives in coomplexer.http and each site in coomplexer.sites; the
# names above are re-exported because this module is the facade the rest of
# the suite addresses.

# Static images we don't want in a video playlist. Everything else is kept as a
# candidate, then resolved to a direct media URL before the playlist is written.
IMAGE_RE = re.compile(r"\.(jpe?g|png|webp|gif|bmp|tiff)(\?.*)?$", re.IGNORECASE)

# Hosts whose links aren't directly playable: reddit galleries/permalinks need
# a logged-in yt-dlp session, and i.redd.it is static images.
SKIP_HOSTS = {"reddit.com", "www.reddit.com", "i.redd.it"}
GFYCAT_HOSTS = {"gfycat.com", "www.gfycat.com"}

# redgifs v2 API: one anonymous temporary token serves a whole resolution
# batch (the fast path from kpf4.sh); everything else goes through yt-dlp.
REDGIFS_API = "https://api.redgifs.com/v2"
REDGIFS_RE = re.compile(r"redgifs\.com/watch/([A-Za-z0-9]+)", re.IGNORECASE)

# A URL that is already a media file (kkzz's i.imgur.com clips, any bare .mp4
# link) needs no API/yt-dlp round trip -- it resolves to itself.
DIRECT_MEDIA_RE = re.compile(r"\.(mp4|webm|m3u8|mov)(\?.*)?$", re.IGNORECASE)

# yt-dlp output template for scrape -d; override with --output-template.
DEFAULT_OUTPUT_TEMPLATE = "%(title)s [%(id)s].%(ext)s"



def url_host(url):
    return urllib.parse.urlparse(url).netloc.lower().split("@")[-1].split(":")[0]


def is_gfycat_url(url):
    return bool(url and url.startswith("http") and url_host(url) in GFYCAT_HOSTS)


def is_playable(url):
    """True for candidate media links worth resolving."""
    if not url or not url.startswith("http"):
        return False
    host = url_host(url)
    if host in SKIP_HOSTS or host in GFYCAT_HOSTS:
        return False
    return not IMAGE_RE.search(url)


def q_pressed():
    """Best-effort nonblocking 'q' key poll for interactive scrapes."""
    if not sys.stdin or not sys.stdin.isatty():
        return False
    if sys.platform == "win32":
        try:
            import msvcrt
            while msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch and ch.lower() == "q":
                    return True
        except (ImportError, OSError):
            return False
    else:
        try:
            import select
            ready, _, _ = select.select([sys.stdin], [], [], 0)
            if ready:
                return sys.stdin.read(1).lower() == "q"
        except OSError:
            return False
    return False


def scrape_stop_requested(stop_requested=None):
    return stop_requested() if stop_requested else q_pressed()


def _redgifs_token() -> str | None:
    """Fetch redgifs' anonymous temporary API token. It's tied to the client
    fingerprint that requested it, so one token serves the whole batch as
    long as every request goes through http_get_json."""
    try:
        return http_get_json(f"{REDGIFS_API}/auth/temporary", timeout=30).get("token")
    except Exception as exc:
        log.debug(f'Redgifs token request failed ({exc}); '
                  f'resolve_one falls back to yt-dlp', exc_info=True)
        return None


def needs_no_resolver(url) -> bool:
    """True when a URL belongs in the playlist exactly as it is: already a
    media file, or a host whose links mpv resolves itself at play time."""
    if DIRECT_MEDIA_RE.search(url):
        return True
    # which hosts these are is declared by the site modules themselves, so a
    # new passthrough source needs no change here
    return any(pattern.match(url) for pattern in sites.passthrough_patterns())


def resolve_one(url, fmt, token, ytdlp_available=True):
    """One page URL -> direct media URL, or None if the content is gone."""
    if needs_no_resolver(url):
        return url

    m = REDGIFS_RE.search(url)
    if m and token:
        try:
            data = http_get_json(f"{REDGIFS_API}/gifs/{m.group(1).lower()}",
                                 timeout=30, retries=2,
                                 headers={"Authorization": f"Bearer {token}"})
            gif_urls = data.get("gif", {}).get("urls", {})
            direct = gif_urls.get("hd") or gif_urls.get("sd")
            if direct:
                return direct
        except Exception as exc:
            if getattr(exc, "code", None) in (404, 410):
                log.debug(f'Redgifs reports {url} is gone ({exc}); skipping')
                return None  # deleted gif -- no point asking yt-dlp
            # anything else (auth hiccup, rate limit): let yt-dlp try below
            log.debug(f'Redgifs API failed for {url} ({exc}); trying yt-dlp',
                      exc_info=True)

    if not ytdlp_available:
        return None

    try:
        proc = subprocess.run(
            ["yt-dlp", "-g", "--no-warnings", "--no-playlist", "-f", f"{fmt}/best", url],
            capture_output=True, encoding="utf-8", errors="replace", timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        log.debug(f'yt-dlp could not resolve {url}: {exc}')
        return None
    lines = proc.stdout.strip().splitlines()
    if proc.returncode != 0 or not lines:
        log.debug(f'yt-dlp gave up on {url} (exit {proc.returncode}): '
                  f'{proc.stderr.strip()[:200]}')
        return None
    return lines[0]


_AUTO_TOKEN = object()


def _check_direct_resolver_requirements(urls, token, ytdlp_available):
    urls = [u for u in urls if not needs_no_resolver(u)]  # need no resolver
    if not ytdlp_available and any(not (token and REDGIFS_RE.search(u)) for u in urls):
        sys.exit("yt-dlp not found on PATH (needed to resolve non-Redgifs URLs "
                 "or as a Redgifs fallback; use --no-resolve to write page URLs).")


def resolve_url_pairs(urls, fmt="mp4", jobs=8, token=_AUTO_TOKEN, ytdlp_available=None):
    """Resolve page URLs and return (source_url, direct_url) pairs.

    Dead links drop out; duplicate direct URLs are collapsed in source order.
    A caller that resolves multiple batches can pass a shared Redgifs token and
    cached yt-dlp availability.
    """
    if token is _AUTO_TOKEN:
        token = _redgifs_token() if any(REDGIFS_RE.search(u) for u in urls) else None
    if ytdlp_available is None:
        ytdlp_available = bool(shutil.which("yt-dlp"))
    _check_direct_resolver_requirements(urls, token, ytdlp_available)

    total = len(urls)
    results: dict[str, str | None] = {}
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {pool.submit(resolve_one, u, fmt, token, ytdlp_available): u for u in urls}
        for done, future in enumerate(as_completed(futures), 1):
            u = futures[future]
            direct = results[u] = future.result()
            if direct:
                tlog(f"{GREEN}[{done}/{total}] Resolved:{NC} {direct}")
            else:
                tlog(f"{RED}[{done}/{total}] Dead link:{NC} {u}")
    pairs = []
    seen_direct = set()
    for u in urls:  # original order, drop failures, dedupe collisions
        direct = results.get(u)
        if direct and direct not in seen_direct:
            seen_direct.add(direct)
            pairs.append((u, direct))
    return pairs


def resolve_direct_urls(urls, fmt="mp4", jobs=8):
    """Resolve page URLs into live direct media URLs (the original kpf.sh
    methodology): redgifs through its API with one shared temporary token,
    every other host through yt-dlp. Dead links drop out; the result is
    deduplicated with order preserved, ready for mpv to play and precache
    without any yt-dlp round-trip at play time."""
    return [direct for _, direct in resolve_url_pairs(urls, fmt, jobs)]


def _candidate_url(post):
    return post.get("url_overridden_by_dest") or post.get("url")


def scrape_source(fetch, subreddit, search_term, limit, max_pages=8, stop_requested=None,
                  on_url=None, skip_urls=None):
    """Collect up to `limit` unique, playable submission URLs from one source
    (a fetch_page_* callable). A failure on the first page propagates so the
    caller can fall back; a failure mid-pagination keeps what was found.
    URLs in `skip_urls` (e.g. earlier runs' history) are silently skipped."""
    urls = []
    seen = set(skip_urls) if skip_urls else set()
    cursor = None
    page = 0

    while len(urls) < limit and (max_pages is None or page < max_pages):
        if scrape_stop_requested(stop_requested):
            tlog(f"{YELLOW}Stop requested; finishing with links collected so far.{NC}")
            break
        page += 1
        print_box(f"Page #{page}")

        try:
            posts, cursor = fetch(subreddit, search_term, cursor)
        except Exception as exc:
            if not urls:
                raise
            log.debug('Page fetch failed', exc_info=True)
            tlog(f"{RED}Request failed:{NC} {exc}\n", important=True)
            break

        if not posts:
            break

        page_urls = []
        stop_after_page = False
        for post in posts:
            url = _candidate_url(post)
            if is_gfycat_url(url):
                tlog(f"{YELLOW}Gfycat cutoff reached (defunct host):{NC} {url}")
                stop_after_page = True
                break
            if not is_playable(url) or url in seen:
                continue
            seen.add(url)
            page_urls.append(url)
            urls.append(url)
            if on_url:
                on_url(url)
            if len(urls) >= limit:
                break

        if page_urls:
            tlog(f"{GREEN}Found media links:{NC} \n" + "\n".join(page_urls))
        else:
            tlog(f"{RED}No playable links on this page.{NC} \n")

        if not cursor or stop_after_page:  # the fetcher signals the last page
            break

    return urls[:limit]


def scrape_live_source(fetch, subreddit, search_term, limit, fmt, jobs, max_pages=None,
                       stop_requested=None, on_direct=None, skip_urls=None):
    """Collect and resolve pages until `limit` live direct URLs are found or
    the source is exhausted. Returns (direct_urls, source_urls, candidates_seen).
    URLs in `skip_urls` (e.g. earlier runs' history) are silently skipped."""
    direct_urls = []
    source_urls = []
    seen_source = set(skip_urls) if skip_urls else set()
    seen_direct = set()
    candidates_seen = 0
    cursor = None
    page = 0
    token = _redgifs_token()
    ytdlp_available = bool(shutil.which("yt-dlp"))

    while len(direct_urls) < limit and (max_pages is None or page < max_pages):
        if scrape_stop_requested(stop_requested):
            tlog(f"{YELLOW}Stop requested; finishing with live links collected so far.{NC}")
            break
        page += 1
        print_box(f"Page #{page}")

        try:
            posts, cursor = fetch(subreddit, search_term, cursor)
        except Exception as exc:
            if not direct_urls and candidates_seen == 0:
                raise
            log.debug('Page fetch failed', exc_info=True)
            tlog(f"{RED}Request failed:{NC} {exc}\n", important=True)
            break

        if not posts:
            break

        page_urls = []
        stop_after_page = False
        for post in posts:
            url = _candidate_url(post)
            if is_gfycat_url(url):
                tlog(f"{YELLOW}Gfycat cutoff reached (defunct host):{NC} {url}")
                stop_after_page = True
                break
            if not is_playable(url) or url in seen_source:
                continue
            seen_source.add(url)
            candidates_seen += 1
            page_urls.append(url)

        if page_urls:
            tlog(f"{GREEN}Found media links:{NC} \n" + "\n".join(page_urls))
            print_box(f"Resolving page #{page} ({len(page_urls)} links)")
            for source, direct in resolve_url_pairs(
                    page_urls, fmt, jobs, token=token, ytdlp_available=ytdlp_available):
                if direct in seen_direct:
                    continue
                seen_direct.add(direct)
                source_urls.append(source)
                direct_urls.append(direct)
                if on_direct:
                    on_direct(direct)
                if len(direct_urls) >= limit:
                    break
            tlog(f"{PURPLE}Live direct URLs so far:{NC} "
                 f"{min(len(direct_urls), limit)}/{limit}")
            if scrape_stop_requested(stop_requested):
                tlog(f"{YELLOW}Stop requested; finishing with live links collected so far.{NC}")
                break
        else:
            tlog(f"{RED}No playable links on this page.{NC} \n")

        if not cursor or stop_after_page:  # the fetcher signals the last page
            break

    return direct_urls[:limit], source_urls[:limit], candidates_seen


# --source registry: one entry per module in coomplexer/sites. Adding a site
# is adding a file there and a line in that package -- nothing in this file
# needs to know which sites exist.
SOURCES = sites.SITES


def _sources(source="reddit", cookies=None, flaresolverr=None):
    """(label, fetcher) chain for one --source, in fallback order."""
    return sites.chain_for(source, cookies, flaresolverr)


def parse_sources(value):
    """A --source value ('reddit', 'kkzz,kgirls', 'all') -> ordered unique
    source names. Registered as the argparse type for --source, so config
    strings go through it too (argparse converts string defaults)."""
    names = []
    for name in value.split(","):
        name = name.strip().lower()
        if not name:
            continue
        if name != "all" and name not in SOURCES:
            raise argparse.ArgumentTypeError(
                f"unknown source '{name}' (choose from "
                f"{', '.join(sorted(SOURCES))}, or 'all')")
        for expanded in sorted(SOURCES) if name == "all" else [name]:
            if expanded not in names:
                names.append(expanded)
    if not names:
        raise argparse.ArgumentTypeError(
            f"no source given (choose from {', '.join(sorted(SOURCES))}, or 'all')")
    return names


def _split_limit(limit, n):
    """Split the -n target across n sources, earlier sources taking the
    remainder (10 over 3 sources -> 4/3/3)."""
    base, rem = divmod(limit, n)
    return [base + (i < rem) for i in range(n)]


def scrape(subreddit, search_term, limit, max_pages=8, stop_requested=None, on_url=None,
           cookies=None, source="reddit", flaresolverr=None, skip_urls=None):
    """Collect submission URLs from the chosen source's primary site, falling
    down its chain (e.g. reddit.com -> the Arctic Shift archive, which also
    covers banned/removed content) when a site errors out or yields nothing."""
    chain = _sources(source, cookies, flaresolverr)
    for pos, (label, fetch) in enumerate(chain):
        tlog(f"{PURPLE}Source:{NC} {label}")
        try:
            urls = scrape_source(fetch, subreddit, search_term, limit, max_pages,
                                 stop_requested, on_url, skip_urls)
        except Exception as exc:
            log.debug(f'Source {label} raised', exc_info=True)
            tlog(f"{RED}{label} failed:{NC} {exc}", important=True)
            urls = []
        if urls:
            return urls
        if pos + 1 < len(chain):
            tlog(f"{YELLOW}Nothing from {label} -- "
                 f"falling back to {chain[pos + 1][0]}.{NC}")
    return []


def scrape_live(subreddit, search_term, limit, fmt, jobs, max_pages=None, stop_requested=None,
                on_direct=None, cookies=None, source="reddit", flaresolverr=None,
                skip_urls=None):
    """Collect live direct media URLs, falling down the source's chain when a
    site fails or yields no live results."""
    total_candidates = 0
    chain = _sources(source, cookies, flaresolverr)
    for pos, (label, fetch) in enumerate(chain):
        tlog(f"{PURPLE}Source:{NC} {label}")
        try:
            direct_urls, source_urls, candidates_seen = scrape_live_source(
                fetch, subreddit, search_term, limit, fmt, jobs, max_pages,
                stop_requested, on_direct, skip_urls)
        except Exception as exc:
            log.debug(f'Source {label} raised', exc_info=True)
            tlog(f"{RED}{label} failed:{NC} {exc}", important=True)
            direct_urls, source_urls, candidates_seen = [], [], 0
        total_candidates += candidates_seen
        if direct_urls:
            return direct_urls, source_urls, total_candidates
        if pos + 1 < len(chain):
            tlog(f"{YELLOW}Nothing live from {label} -- "
                 f"falling back to {chain[pos + 1][0]}.{NC}")
    return [], [], total_candidates


def download_one(url, target, fmt, template=None, archive=None):
    """Download a single URL with yt-dlp. Returns (url, ok, message).
    `archive` is a yt-dlp download archive file: completed downloads are
    recorded there and skipped on repeat runs (skips count as ok)."""
    cmd = [
        "yt-dlp",
        "-f", fmt,
        "--no-warnings",
        "--no-playlist",
        "-P", target,
        "-o", template or DEFAULT_OUTPUT_TEMPLATE,
    ]
    if archive:
        cmd += ["--download-archive", archive]
    cmd.append(url)
    try:
        # explicit utf-8 with replacement: text=True decodes with the console
        # codepage and strict errors, so a yt-dlp error line carrying a Korean
        # title raises UnicodeDecodeError inside the worker and, through
        # future.result(), takes the whole download batch down with it
        result = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                                errors="replace")
    except FileNotFoundError:
        return url, False, "yt-dlp not found on PATH"
    if result.returncode == 0:
        return url, True, ""
    return url, False, (result.stderr.strip().splitlines() or ["failed"])[-1]


def download_all(urls, target, fmt, jobs, template=None, archive=None):
    """Download all URLs concurrently using a thread pool."""
    os.makedirs(target, exist_ok=True)
    total = len(urls)
    done = 0
    failures = 0
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {pool.submit(download_one, u, target, fmt, template, archive): u
                   for u in urls}
        for future in as_completed(futures):
            url, ok, msg = future.result()
            done += 1
            if ok:
                tlog(f"{GREEN}[{done}/{total}] Downloaded:{NC} {url}")
            else:
                failures += 1
                tlog(f"{RED}[{done}/{total}] Failed:{NC} {url} ({msg})",
                     important=True)
    return failures


def entries_need_ytdl(entries) -> bool:
    """True when something in the playlist still has to be resolved by mpv.

    A resolved playlist is all direct media, so mpv's ytdl hook is switched
    off to save it probing every entry. Passthrough links (YouTube) are the
    exception: they are page URLs precisely so the hook can resolve them at
    play time, and turning it off would make them fail to load.
    """
    return any(is_url(entry) and not DIRECT_MEDIA_RE.search(entry)
               for entry in entries)


def _grid_child_options(args) -> list[str]:
    """Settings this scrape run should hand to the grid it launches with -g.

    The child is a fresh process, so without these it loses this run's
    --config/--profile/--cookies/--db and reshuffles a playlist that -a
    deliberately ordered.

    [profiles.default] is deliberately *not* suppressed: it is the wall's
    house style (speed, volume, layout) and applies to every grid launch,
    including one started on a scrape's behalf. Pass --profile to pick a
    different bundle, or set the value explicitly to override it.
    """
    out: list[str] = []
    config_path = getattr(args, "config", None)
    if config_path:
        out += ["--config", config_path]
    profile = getattr(args, "profile", None)
    if profile:
        out += ["--profile", profile]
    cookies = getattr(args, "cookies", None)
    if cookies:
        out += ["--cookies", cookies]
    db_path = getattr(args, "db", None)
    if db_path:
        out += ["--db", db_path]
    if getattr(args, "append", None):
        # an appended playlist was combined in a deliberate order
        out.append("--no-shuffle")
    return out


def gather_append_entries(paths, type_filter="mixed", recursive=False,
                          portrait=False, landscape=False, db_path=None):
    """Playlist entries from -a/--append inputs (.m3u playlists, folders,
    media files), ready to merge with a scrape's results. -t filters folder
    scans and local playlist entries; -p/-L keep only local files of that
    orientation (probed once, cached in the media db). URLs pass through
    unfiltered -- probing them would cost a network round trip each."""
    entries = media.gather_inputs(paths, type_filter, recursive)
    if portrait or landscape:
        local = [f for f in entries if not is_url(f)]
        keep = set(media_db.filter_orientation(local, want_portrait=portrait,
                                               db_path=db_path))
        entries = [f for f in entries if is_url(f) or f in keep]
    return entries


def _reddit_cookies(args, search_term):
    """Get a reddit cookie jar past the JS bot-wall: an explicit browser jar
    (--cookies) wins; otherwise the headless challenge solver runs (unless
    --solver off). Returns None on failure so the caller falls back to the
    archive."""
    if getattr(args, "cookies", None):
        jar = load_cookies(args.cookies)
        tlog(f"{PURPLE}Reddit cookies:{NC} {len(jar)} loaded from {args.cookies}")
        return jar
    method = getattr(args, "solver", "auto")
    if method == "off":
        return None
    try:
        jar = solver.authenticate(args.subreddit, search_term, method)
    except Exception as exc:
        log.debug('Challenge solver raised', exc_info=True)
        tlog(f"{YELLOW}Challenge solver failed ({exc}); continuing without it.{NC}",
             important=True)
        return None
    if jar:
        how = "deno" if method in ("auto", "deno") and solver.deno_available() else "python"
        tlog(f"{PURPLE}Reddit challenge:{NC} solved headlessly via {how} "
             f"({len(jar)} cookies)")
    return jar


def cmd_scrape(args) -> None:
    download_flag = args.download is not None
    if args.no_resolve and args.limit_mode == "live":
        sys.exit("--limit-mode live requires direct URL resolution; remove --no-resolve.")

    # -g may carry the grid layout inline (-g 3x1, or 3x1,2x2 per monitor);
    # anything else it swallowed is a search term grabbed by mistake.
    if isinstance(args.grid, str):
        if re.fullmatch(r"\d+x\d+(,\d+x\d+)*", args.grid.lower()):
            args.grid_mode = args.grid
        else:
            args.terms = [args.grid, *args.terms]
        args.grid = True

    # -d and -t may carry the search term; otherwise use the positionals.
    # No term at all is fine: the source's newest submissions are taken.
    search_term = (args.download or args.term or " ".join(args.terms)).strip()

    # reddit gates its JSON behind a JS challenge; clear it with the headless
    # solver (default) or an explicit browser cookie jar (--cookies). Other
    # sources have no bot-wall and never see reddit's cookies.
    raw_source = getattr(args, "source", "reddit")
    sources = list(raw_source) if isinstance(raw_source, (list, tuple)) \
        else parse_sources(raw_source)
    cookies = (_reddit_cookies(args, term_for_source("reddit", search_term))
               if "reddit" in sources else None)
    flaresolverr = getattr(args, "flaresolverr", None)
    translate = not getattr(args, "no_translate", False)

    # scrape history: playlist URLs are recorded in the media db (--no-history
    # opts out) so --new-only runs can skip everything already collected.
    db_path = getattr(args, "db", None)
    record_history = getattr(args, "history", True)
    skip_urls = media_db.scraped_urls(db_path) if getattr(args, "new_only", False) else None
    if skip_urls:
        tlog(f"{PURPLE}History:{NC} skipping {len(skip_urls)} previously scraped URLs")
    # passed as **kwargs so it only reaches scrape()/scrape_live() when set
    skip_kwargs = {"skip_urls": skip_urls} if skip_urls else {}

    start = time.monotonic()
    playlist_dir = os.path.expanduser(args.playlist_dir)
    os.makedirs(playlist_dir, exist_ok=True)

    site = "+".join(args.subreddit if s == "reddit" else s for s in sources)
    what = f"'{search_term}'" if search_term else "newest submissions"
    print_box(f"Scraping {site} for {what}")
    if sys.stdin and sys.stdin.isatty():
        tlog(f"{YELLOW}Press q to stop after the current page/batch "
             f"and write collected links.{NC}")
    max_pages_arg = None if args.max_pages is not None and args.max_pages <= 0 else args.max_pages
    out_file = os.path.join(
        playlist_dir,
        playlist_name("scrape", [site, search_term or "all"], args.limit),
    )
    writer = StreamingPlaylist(out_file)
    print(f"{PURPLE}Streaming playlist:{NC} {out_file}")

    try:
        if args.limit_mode == "live":
            print_box(f"Targeting {args.limit} live direct URLs")

        # each source takes an even share of the limit, searching with its
        # own (auto-translated) term; a source that comes up short passes the
        # leftover on to the next one.
        translations: dict = {}
        scraped_urls: list = []
        playlist_urls: list = []
        candidates_seen = 0
        shortfall = 0
        for src, share in zip(sources, _split_limit(args.limit, len(sources)),
                              strict=True):
            want = share + shortfall
            if want <= 0:
                continue
            term = term_for_source(src, search_term, translations, translate)
            if len(sources) > 1:
                src_site = args.subreddit if src == "reddit" else src
                src_what = f"'{term}'" if term else "newest submissions"
                print_box(f"Scraping {src_site} for {src_what}")
            if args.limit_mode == "live":
                direct, page_urls, cand = scrape_live(
                    args.subreddit, term, want, args.format, args.jobs, max_pages_arg,
                    on_direct=writer.append, cookies=cookies, source=src,
                    flaresolverr=flaresolverr, **skip_kwargs)
                playlist_urls += direct
                scraped_urls += page_urls
                candidates_seen += cand
                shortfall = want - len(direct)
            else:
                max_pages = 8 if args.max_pages is None else max_pages_arg
                urls = scrape(
                    args.subreddit, term, want, max_pages=max_pages,
                    on_url=writer.append if args.no_resolve else None, cookies=cookies,
                    source=src, flaresolverr=flaresolverr, **skip_kwargs)
                scraped_urls += urls
                shortfall = want - len(urls)

        if args.limit_mode == "live":
            # scrape_live returns source and direct URLs in lockstep
            history_pairs = list(zip(scraped_urls, playlist_urls, strict=True))
        else:
            candidates_seen = len(scraped_urls)
            if args.no_resolve:
                playlist_urls = scraped_urls
                history_pairs = [(u, None) for u in playlist_urls]
            else:
                print_box(f"Resolving {len(scraped_urls)} links with {args.jobs} workers")
                history_pairs = resolve_url_pairs(scraped_urls, args.format, args.jobs)
                playlist_urls = [direct for _, direct in history_pairs]
        writer.append_all(playlist_urls)
    except BaseException:
        # Ctrl-C included: an interrupted run that never wrote an entry should
        # not leave an empty playlist behind
        if writer.count == 0:
            writer.discard()
        raise
    finally:
        writer.close()

    if record_history and history_pairs:
        media_db.record_scraped(history_pairs, term=search_term,
                                source="+".join(sources), db_path=db_path)

    def report_elapsed():
        secs = int(time.monotonic() - start)
        print(f"{GREEN}Elapsed:{NC} {secs // 60}m{secs % 60}s")

    if not scraped_urls:
        if writer.count == 0:
            writer.discard()
        print(f"{PURPLE}Links scraped:{NC} 0")
        report_elapsed()
        sys.exit(1)

    if not playlist_urls:
        if writer.count == 0:
            writer.discard()
        print(f"{PURPLE}Candidate links scraped:{NC} {candidates_seen}")
        print(f"{RED}Direct URLs resolved:{NC} 0")
        report_elapsed()
        sys.exit(1)

    out_file = writer.rename_count(len(playlist_urls))
    print(f"{PURPLE}Candidate links scraped:{NC} {candidates_seen}")
    label = "Page URLs written" if args.no_resolve else "Direct URLs written"
    print(f"{PURPLE}{label}:{NC} {len(playlist_urls)}  {GREEN}->{NC} {out_file}")

    # -a/--append: merge existing playlists/folders/files with the scrape's
    # results into one combined playlist; -p and -g open that one instead.
    open_target = out_file
    open_entries = list(playlist_urls)
    if getattr(args, "append", None):
        print_box(f"Appending {len(args.append)} input(s)")
        extra = gather_append_entries(
            args.append, getattr(args, "type", "mixed"),
            getattr(args, "recursive", False), getattr(args, "portrait", False),
            getattr(args, "landscape", False), db_path)
        combined = list(dict.fromkeys(extra + playlist_urls))
        open_target = os.path.join(
            playlist_dir,
            playlist_name("combined", [site, search_term or "all"], len(combined)))
        with open(open_target, "w", encoding="utf-8", newline="\n") as f:
            f.write("#EXTM3U\n")
            f.writelines(item + "\n" for item in combined)
        print(f"{PURPLE}Combined playlist:{NC} {len(extra)} appended + "
              f"{len(playlist_urls)} scraped = {len(combined)} entries  "
              f"{GREEN}->{NC} {open_target}")
        open_entries = combined

    if download_flag:
        target = args.output_dir or os.path.join(".", slugify(search_term or site))
        archive = getattr(args, "download_archive", None)
        if archive is not None:  # bare flag -> archive.txt in the download dir
            archive = os.path.abspath(archive or os.path.join(target, "archive.txt"))
        template = getattr(args, "output_template", None)
        print_box(f"Downloading {len(scraped_urls)} videos with {args.jobs} workers")
        failures = download_all(scraped_urls, target, args.format, args.jobs,
                                template=template, archive=archive)
        if failures:
            print(f"{RED}{failures} download(s) failed.{NC}")

    display = getattr(args, "display", None)

    if args.play:
        print_box("Launching mpv")
        try:
            mpv_cmd = ["mpv", "--prefetch-playlist=yes", "--cache=yes", "--cache-secs=30"]
            if args.no_resolve or entries_need_ytdl(open_entries):
                mpv_cmd.append(f"--ytdl-format={args.format}")
            else:
                mpv_cmd.append("--ytdl=no")
            tile = grid_mod.display_tile(display) if display is not None else None
            if tile:
                mpv_cmd += [f"--geometry={tile.geometry}", "--no-border",
                            "--force-window=immediate"]
            mpv_cmd.append(open_target)
            proc = launch_detached(mpv_cmd)
            if tile:
                grid_mod.pin_window(proc.pid, tile)
        except FileNotFoundError:
            print(f"{RED}mpv not found on PATH.{NC}", file=sys.stderr)

    if args.grid:
        print_box(f"Launching grid ({args.grid_mode})")
        grid_cmd = [sys.executable, "-m", "coomplexer",
                    "grid", open_target, "-g", args.grid_mode]
        if display is not None:
            grid_cmd += ["-D", grid_mod.format_display(display)]
        if not args.no_resolve and not entries_need_ytdl(open_entries):
            grid_cmd.append("--mpv-arg=--ytdl=no")
        # The child is a fresh process, so it re-reads config.toml and applies
        # [profiles.default] on top -- which is how 'scrape -g' silently
        # played at half speed when that profile set one. Hand it this run's
        # own settings so the wall matches the scrape that asked for it.
        grid_cmd += _grid_child_options(args)
        launch_detached(grid_cmd)

    print_box("Finished")
    report_elapsed()
