"""config.toml - optional per-command defaults and --profile bundles."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

from .grid import parse_grid

SAMPLE_CONFIG = """\
# coomplexer config.toml -- everything here is optional; delete what you
# don't need. Keys are the long option names of each command (dashes and
# underscores both work); run 'coomplexer <command> --help' to see them.
#
# Precedence, lowest to highest:
#   built-in defaults < [command] tables < [profiles.default] for grid
#   < --profile NAME < CLI flags

[scrape]
subreddit = "kpopfap"          # default subreddit
# source = "reddit"            # site(s): reddit | kkzz | kgirls, comma list, or "all"
# no-translate = true          # keep the term verbatim; default translates
#                              # non-hangul terms to Korean for kkzz/kgirls
# limit = 100                  # submissions to collect
# limit-mode = "posts"         # posts = last N candidates, live = N direct URLs
# max-pages = 0                # 0/unset = no page cap in live mode; posts defaults to 8
# jobs = 8                     # concurrent downloads
# format = "mp4"               # yt-dlp format selector
# playlist-dir = "./playlists" # where .m3u playlists are written
# grid-mode = "3x1"            # layout used by scrape -g
# display = 2                  # monitor(s) for -g (index/list/"all") or the --play window
# type = "videos"              # media type filter for -a/--append entries
# recursive = true             # scan -a folders recursively
# no-resolve = true            # archival playlists: write page URLs instead
# solver = "auto"              # clear reddit's JS bot-wall: auto/deno/python/off
# cookies = "firefox"          # use browser cookies instead of the solver
# flaresolverr = "http://HOST:8191/v1"  # FlareSolverr endpoint for Cloudflare
#                              # sources (kgirls); clears the challenge remotely
# new-only = true              # skip URLs already collected by earlier runs
# history = false              # don't record playlist URLs in the media db
# db = "media_cache.db"        # which media db holds the scrape history
# download-archive = ""        # with -d: yt-dlp archive file ("" = archive.txt
#                              # in the download dir) so repeats skip finished files
# output-template = "%(title)s [%(id)s].%(ext)s"  # with -d: yt-dlp filename template

[grid]
index = true                   # index every scanned local file into the media db
# db = "media_cache.db"        # which media index to use (any path = secondary db)
# grid = "3x1"                 # COLSxROWS, or one layout per -D monitor ("3x1,2x2")
# speed = 1.0
# volume = 0                   # 0-100
# duration = 10                # seconds per image
# display = 1                  # 1-based monitor index, a comma list ("1,2"), or "all"
# type = "mixed"               # images | videos | mixed
# recursive = true
# fit = true                   # letterbox instead of crop-to-fill
# no-split = true              # every tile plays the whole playlist instead of
#                              # a round-robin share of it
# size = 100                   # only files of at least N MB (URLs pass through)
# hide-taskbar = true          # Windows: hide the taskbar so tiles fill the
#                              # whole screen; restored by "coomplexer stop"
# cookies = "firefox"          # browser name or cookies.txt path for URL tiles
# mpv-arg = ["--vo=gpu-next"]  # extra raw mpv arguments

[db]                           # the media index (coomplexer db ...)
# db = "media_cache.db"        # default index file; point elsewhere for a secondary db
# type = "videos"              # default filter for db export
# recursive = true             # default for db index

[stack]
# speed = 0.4
# vertical = true              # stack into a column instead of a row
# rotate = 1                   # 1 = 90 degrees, 3 = 270 degrees
# zoom = 1.2                   # centred zoom into the source (1 = off, >= 1)
# display = 2                  # 1-based monitor the stack window fills
# cookies = "firefox"          # browser name or cookies.txt path for URL input
# format = "bestvideo+bestaudio/best"  # yt-dlp selector (default caps at 4K)

# ---------------------------------------------------------------------------
# Profiles: named option bundles applied with '--profile NAME'. A profile's
# keys must be valid for whichever command you use it with. For grid only,
# [profiles.default] is applied automatically when present, so playlist walls
# can launch with preferred defaults without passing '--profile default'.

[profiles.default]             # automatic for: coomplexer grid playlist.m3u
grid = "3x1"
speed = 0.5
volume = 0

[profiles.portrait-wall]       # coomplexer grid PATH --profile portrait-wall
grid = "3x1"
portrait = true
type = "videos"

[profiles.quick-look]          # coomplexer scrape TERM --profile quick-look
limit = 25
play = true
"""


def load_config(path: str) -> dict:
    """Parse a config.toml, or return {} if it doesn't exist."""
    if not os.path.isfile(path):
        return {}
    try:
        import tomllib
    except ModuleNotFoundError:
        sys.exit('config.toml support needs Python 3.11+ (stdlib tomllib). '
                 'Upgrade Python or delete the config file.')
    try:
        with open(path, 'rb') as f:
            data = f.read()
        # utf-8-sig: tolerate the BOM that Notepad/PowerShell like to prepend
        return tomllib.loads(data.decode('utf-8-sig'))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        sys.exit(f'Bad TOML in {path}: {exc}')


def config_defaults(command: str, subparser, table: dict, origin: str) -> dict:
    """Validate a config/profile table against a subcommand's options and
    coerce values, returning kwargs suitable for parser.set_defaults()."""
    dests = {a.dest for a in subparser._actions
             if a.option_strings and a.dest not in ('help', 'profile', 'config')}
    out = {}
    for raw_key, value in table.items():
        key = raw_key.replace('-', '_')
        if isinstance(value, dict) or key not in dests:
            valid = ', '.join(sorted(dests))
            sys.exit(f"{origin}: '{raw_key}' is not a {command} option.\n"
                     f"Valid keys: {valid}")
        if key == 'grid' and command == 'grid' and isinstance(value, str):
            try:
                value = parse_grid(value)
            except argparse.ArgumentTypeError as exc:
                sys.exit(f'{origin}: {exc}')
        out[key] = value
    return out


def scan_opt(argv: list[str], name: str) -> str | None:
    """Find '--name VALUE' or '--name=VALUE' in raw argv (pre-parse)."""
    for i, tok in enumerate(argv):
        if tok == name and i + 1 < len(argv):
            return argv[i + 1]
        if tok.startswith(name + '='):
            return tok.split('=', 1)[1]
    return None


def has_cli_option(argv: list[str], *names: str) -> bool:
    """True if any option appears explicitly in argv."""
    for tok in argv:
        for name in names:
            if tok == name or tok.startswith(name + '='):
                return True
    return False


def cmd_config(args) -> None:
    path = args.config
    if args.path:
        print(path)
        return
    if args.init or args.edit:
        if not os.path.exists(path) or (args.init and args.force):
            os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
            with open(path, 'w', encoding='utf-8', newline='\n') as f:
                f.write(SAMPLE_CONFIG)
            print(f'Wrote sample config to {path}')
        elif args.init:
            sys.exit(f'{path} already exists (use --force to overwrite).')
        if args.edit:
            if sys.platform == 'win32':
                os.startfile(path)
            else:
                editor = os.environ.get('EDITOR',
                                        'open' if sys.platform == 'darwin' else 'xdg-open')
                subprocess.run([editor, path])
        return
    if not os.path.isfile(path):
        print(f"No config file at {path}\n"
              f"Run 'coomplexer config --init' to generate a starter file.")
        return
    load_config(path)  # validate before showing
    print(f'# active config: {path}\n')
    with open(path, encoding='utf-8') as f:
        print(f.read().rstrip())
