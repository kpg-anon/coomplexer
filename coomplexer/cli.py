"""
coomplexer - one box office for all your mpv screens.

A single CLI suite that bundles three media tools around mpv:

  grid    Tile a grid of mpv players across a monitor. Plays folders, files,
          .m3u playlists and URLs instantly; orientation filtering (-p/-L)
          probes dimensions once and caches them in media_cache.db.

  db      Work with the master media index that grid scans populate: show
          stats, index folders without launching anything, or export fresh
          .m3u playlists by type/orientation straight from the index.

  stop    Close every running grid tile in one go (stack windows too).

  scrape  Scrape a site for video posts. --source reddit (default) takes a
          subreddit (whole or a search term) straight from old.reddit's
          public JSON, falling back to the Arctic Shift archive
          (photon-reddit.com) when reddit blocks the request or has nothing;
          --source kkzz tag-searches kkzz.kr; --source kgirls tag-searches
          kgirls.net (behind Cloudflare, so it needs --flaresolverr). Several
          at once ('--source all' or a comma list) split -n between them, and
          the Korean boards get the search term auto-translated to hangul
          (shuhua -> 슈화) while reddit keeps the English term; a piped term
          ("iroha|이로하") names the per-script alternatives explicitly.
          Results are resolved to live direct media URLs in a .m3u playlist,
          then optionally played, tiled, or downloaded. Use --limit-mode live
          when -n should mean live results instead of candidate posts;
          -a/--append merges existing playlists/folders into a combined
          playlist that --play/-g open.

  stack   Stack 1 or 3 videos into a single mpv window using its filtergraph:
          side by side in a row, or with -V one above the next in a column
          for a portrait monitor. Optional 90/270-degree rotation. Accepts
          local files or a YouTube URL.

  config  Inspect or generate the optional config.toml that supplies
          per-command defaults (e.g. scrape's subreddit) and named
          --profile option bundles.

  doctor  Check the environment in one report: external tools (mpv, yt-dlp,
          deno, ffprobe), optional python packages, the FlareSolverr
          endpoint if configured, and where state files live.

Configuration (all optional):
  A config.toml in the repo root -- or anywhere via --config PATH -- can
  set defaults per command ([grid] / [scrape] / [stack] tables) and
  define [profiles.NAME] bundles applied with '--profile NAME'.
  Precedence: built-ins < [command] table < [profiles.default] for grid
  < --profile < explicit flags.
  Run 'coomplexer config --init' to generate a commented starter file.

External tools (on PATH, per command):
  grid    mpv          [optional: ffprobe / PyAV / Pillow for -p/-L probing]
  scrape  yt-dlp       [mpv for --play/--grid; curl_cffi pip pkg optional]
  stack   mpv, yt-dlp  [yt-dlp only for URL inputs]
"""
from __future__ import annotations

import argparse
import re
import sys
import textwrap

from . import __version__
from . import config, db, doctor, grid, media, playlists, scrape, stack
from .config import config_defaults, has_cli_option, load_config, scan_opt
from .paths import CONFIG_PATH, DEFAULT_PLAYLIST_DIR
from .term import CYAN, GREEN, NC, YELLOW, setup_logging
from .utils import DEFAULT_YTDL_FORMAT

def _quickstart() -> str:
    """What a bare 'coomplexer' prints. An argparse usage error is a poor
    greeting for the one command a new or returning user is most likely to
    type; this answers 'what can I do and what do I type'."""
    return f"""{CYAN}coomplexer{NC} - one box office for all your mpv screens.

{YELLOW}Start here{NC}
  coomplexer grid C:\\videos            tile a folder across the screen
  coomplexer grid --recent             reopen the playlist you made last
  coomplexer scrape karina -g          scrape, then open the results as a wall
  coomplexer stack clip.mp4            one clip, three panes side by side

{YELLOW}While a wall is running{NC}
  coomplexer ctl pause                 also: resume, toggle, next, prev
  coomplexer ctl speed 1.5             also: volume N, mute, unmute
  coomplexer stop                      close it (--all closes every wall)

{YELLOW}Finding things again{NC}
  coomplexer playlists                 saved playlists, newest first
  coomplexer db stats                  what is in the media index

{YELLOW}When something looks wrong{NC}
  coomplexer doctor                    check tools, packages and services
  <any command> --verbose              explain every quietly-handled failure

{GREEN}coomplexer --help{NC} for all seven commands, \
{GREEN}coomplexer <command> --help{NC} for one."""


EXAMPLES = r"""
examples:

  grid - tile mpv players across a monitor:
    coomplexer grid C:\videos                      2x2 grid, everything in folder
    coomplexer grid C:\videos -g 3x2 -s 0.5        3 cols x 2 rows, half speed
    coomplexer grid C:\pics -t images -d 5 -r      recursive images, 5s each
    coomplexer grid C:\videos -S 100               only files of 100 MB or more
    coomplexer grid playlist.m3u -p -v 50          portrait-only, 50% volume
    coomplexer grid -g 2x2 -D 2                    4 empty players to drop files onto
    coomplexer grid C:\a C:\b --dry-run            list what would play, don't launch
    coomplexer grid C:\videos --profile night      apply a config.toml profile
    coomplexer stop                                close all running grid tiles

  db - the master media index (populated by every grid scan):
    coomplexer db                                  what's indexed, at a glance
    coomplexer db index C:\pics -r                 scan a library into the index
    coomplexer db export -t videos -p              portrait videos -> fresh .m3u
    coomplexer db export -t images --db other.db   from a secondary database

  scrape - multi-site video scraper (reddit, kkzz.kr, kgirls.net):
    coomplexer scrape "ive wonyoung"               scrape to a direct-URL .m3u
    coomplexer scrape -n 99 --limit-mode live karina  target 99 live URLs
    coomplexer scrape --play "ive wonyoung"        ...and open the playlist in mpv
    coomplexer scrape -g 3x1 hikaru                ...and tile it with the grid command
    coomplexer scrape -n 25 -d hikaru              download 25 newest matches (yt-dlp)
    coomplexer scrape -s videos -n 50 cats -d      any subreddit works
    coomplexer scrape -s videos -g                 no term: newest from the subreddit
    coomplexer scrape --source kkzz 슈화           tag search on kkzz.kr instead
    coomplexer scrape --source kgirls --flaresolverr URL 슈화  kgirls.net via FlareSolverr
    coomplexer scrape --source all shuhua          all sites at once; the Korean
                                                   boards search 슈화 automatically
    coomplexer scrape --source all "iroha|이로하"  per-script terms: reddit takes
                                                   iroha, the hangul boards 이로하
    coomplexer scrape -g 3x1 -a old.m3u -a C:\pics -t videos -p 이로하
                                                   scrape, then merge an old playlist
                                                   + a folder's portrait videos into
                                                   one combined playlist and grid it

  stack - stack copies/videos into one mpv window, in a row or a column:
    coomplexer stack 1.webm                        one file tripled side-by-side
    coomplexer stack -r 1 1.webm 2.webm 3.webm     three files, rotated 90 degrees
    coomplexer stack -V -D 3 1.mp4 2.mp4 3.mp4     a column of three, filling monitor 3
    coomplexer stack -r 3 https://youtu.be/...     a YouTube link tripled, rotated 270
    coomplexer stack -D 3 -z 1.2 https://youtu...  monitor 3, zoomed 20% into the centre

  config - defaults and profiles (config.toml):
    coomplexer config --init                       generate a commented starter config
    coomplexer config --edit                       open it in your editor
    coomplexer config                              show the active config
    coomplexer scrape hikaru --profile quick-look  apply a [profiles.quick-look] bundle
    coomplexer grid C:\v --config other.toml       use an alternate config file

  doctor - check the environment:
    coomplexer doctor                              verify mpv, yt-dlp, deno, ffprobe,
                                                   optional packages, and state paths
    coomplexer doctor --flaresolverr URL           also ping a FlareSolverr endpoint

run 'coomplexer <command> --help' for the full option list of each command.
"""

# Flags shared across subcommands, listed once under 'global' in the top-level
# flag reference instead of being repeated in every per-command section.
COMMON_FLAG_DESTS = ('profile', 'config')

# Python 3.14's argparse colorizes help on its own, which stacks escape codes
# on top of ColorHelpFormatter's; turn it off so our scheme is the only one.
_PARSER_KWARGS = {'color': False} if sys.version_info >= (3, 14) else {}


def add_verbosity_flags(parser: argparse.ArgumentParser) -> None:
    """Add --verbose/-q to a subcommand. Verbose is long-only on purpose: -v is
    grid's --volume, and a flag that means different things per subcommand is
    worse than one that is spelled out."""
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--verbose', action='store_true',
                       help='explain what is happening, including the cause of '
                            'every failure that is otherwise handled quietly '
                            '(retries, fallbacks, unreadable files)')
    group.add_argument('-q', '--quiet', action='store_true',
                       help='only warnings, errors and final results; silences '
                            'progress output')


def positive_int(value: str) -> int:
    """An argparse type for counts that must be >= 1. Without it, -j 0 reaches
    ThreadPoolExecutor and dies with 'max_workers must be greater than 0', and
    negative counts silently produce empty selections."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f'{value!r} is not an integer') from None
    if number < 1:
        raise argparse.ArgumentTypeError(f'must be 1 or greater (got {number})')
    return number


def non_negative_int(value: str) -> int:
    """Like positive_int but 0 is allowed (it means 'no cap' for --max-pages)."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f'{value!r} is not an integer') from None
    if number < 0:
        raise argparse.ArgumentTypeError(f'must be 0 or greater (got {number})')
    return number


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f'{value!r} is not a number') from None
    if number <= 0:
        raise argparse.ArgumentTypeError(f'must be greater than 0 (got {number})')
    return number


def zoom_float(value: str) -> float:
    """An argparse type for --zoom. Below 1 the centred crop would ask for a
    region larger than the frame, which ffmpeg rejects mid-playback with an
    opaque 'Invalid too big or non positive size' -- reject it up front."""
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f'{value!r} is not a number') from None
    if number < 1:
        raise argparse.ArgumentTypeError(
            f'must be 1 or greater; 1 = no zoom, 1.2 = 20% closer (got {number})')
    return number


def volume_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f'{value!r} is not an integer') from None
    if not 0 <= number <= 100:
        raise argparse.ArgumentTypeError(f'must be between 0 and 100 (got {number})')
    return number


def _c(text: str, color: str) -> str:
    """Wrap text in an ANSI color (no-op when colors are disabled)."""
    return f'{color}{text}{NC}' if color else text


class ColorHelpFormatter(argparse.RawDescriptionHelpFormatter):
    """Raw-description formatter that colorizes section headings and option
    invocations. Column alignment survives because every invocation carries
    the same escape-code overhead, which the widened help position absorbs."""

    def __init__(self, prog, **kwargs):
        kwargs.setdefault('max_help_position', 24 + len(CYAN) + len(NC))
        super().__init__(prog, **kwargs)

    def start_section(self, heading):
        if heading:
            heading = _c(heading, YELLOW)
        super().start_section(heading)

    def _format_action_invocation(self, action):
        return _c(super()._format_action_invocation(action), CYAN)


def _colorize_examples(text: str) -> str:
    """Highlight the examples block: header, per-command groups, prog name."""
    if not NC:
        return text
    text = re.sub(r'(?m)^examples:$', _c('examples:', YELLOW), text)
    text = re.sub(r'(?m)^  (\w+)( - )',
                  lambda mt: f'  {_c(mt.group(1), GREEN)}{mt.group(2)}', text)
    text = re.sub(r'(?m)^(    )coomplexer(?= )',
                  lambda mt: mt.group(1) + _c('coomplexer', CYAN), text)
    return text


def _flag_invocation(action: argparse.Action) -> str:
    """Render an action the way it is typed on the command line."""
    def metavar() -> str:
        if action.metavar:
            return action.metavar
        if action.choices:
            return '{' + ','.join(str(c) for c in action.choices) + '}'
        return action.dest.upper()

    if not action.option_strings:                       # positional
        name = metavar()
        if action.nargs == '+':
            return f'{name}...'
        if action.nargs == '*':
            return f'[{name}...]'
        if action.nargs == '?':
            return f'[{name}]'
        return name
    invocation = ', '.join(action.option_strings)
    if action.nargs == 0:                               # store_true / bool flags
        return invocation
    if action.nargs == '?':
        return f'{invocation} [{metavar()}]'
    return f'{invocation} {metavar()}'


def _format_flag_lines(entries: list[tuple[str, str]], *,
                       indent: str = '    ', col: int = 32, width: int = 96) -> list[str]:
    """Two-column layout: invocation, then help text wrapped and aligned.
    Padding is computed on the uncolored text so ANSI codes can't skew it."""
    lines = []
    for invocation, help_text in entries:
        plain = indent + invocation
        colored = indent + _c(invocation, CYAN)
        wrapped = textwrap.wrap(' '.join(help_text.split()), width - col) or ['']
        if len(plain) + 2 > col:                        # too long: help on next line
            lines.append(colored)
        else:
            lines.append(colored + ' ' * (col - len(plain)) + wrapped[0])
            wrapped = wrapped[1:]
        lines.extend(' ' * col + w for w in wrapped)
    return lines


def format_flag_reference(parser: argparse.ArgumentParser,
                          subcommands: dict[str, argparse.ArgumentParser]) -> str:
    """Build the top-level 'flags' reference from the live parsers themselves,
    so the listing can never drift from the real options: global flags first,
    then every subcommand's own positionals and flags."""
    # Collect the shared flags and which commands accept them.
    common: dict[str, tuple[list[argparse.Action], list[str]]] = {}
    for name, sp in subcommands.items():
        for a in sp._actions:
            if a.dest in COMMON_FLAG_DESTS:
                actions, names = common.setdefault(a.dest, ([], []))
                actions.append(a)
                names.append(name)

    global_entries = [(_flag_invocation(a), a.help or '') for a in parser._actions
                      if a.option_strings and a.help is not argparse.SUPPRESS]
    for dest in COMMON_FLAG_DESTS:
        if dest not in common:
            continue
        actions, names = common[dest]
        # Help wording can differ per command; show the shortest (most generic).
        action = min(actions, key=lambda a: len(a.help or ''))
        global_entries.append((_flag_invocation(action),
                               f"{action.help} ({', '.join(names)})"))

    lines = [_c('flags:', YELLOW), '', '  ' + _c('global:', GREEN)]
    lines += _format_flag_lines(global_entries)
    for name, sp in subcommands.items():
        lines += ['', '  ' + _c(f'{name}:', GREEN)]
        entries = [(_flag_invocation(a), a.help or '') for a in sp._actions
                   if a.dest != 'help' and a.dest not in COMMON_FLAG_DESTS
                   and a.help is not argparse.SUPPRESS]
        lines += _format_flag_lines(entries) if entries else ['    (no flags beyond -h)']
    return '\n'.join(lines) + '\n'


def build_parser() -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    parser = argparse.ArgumentParser(
        prog='coomplexer',
        description=__doc__,
        formatter_class=ColorHelpFormatter,
        **_PARSER_KWARGS,
    )
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    sub = parser.add_subparsers(dest='command', metavar='COMMAND', required=True)

    # ------------------------------------------------------------- grid
    p_grid = sub.add_parser(
        'grid', help='tile a grid of mpv players across a monitor',
        description='Tile a grid of mpv players across a monitor. Plays folders, '
                    'files, .m3u playlists and URLs instantly; media is only probed '
                    'for dimensions when an orientation filter (-p/-L) is requested, '
                    'and results are cached in media_cache.db for instant repeat runs.',
        epilog='examples:\n'
               '  coomplexer grid C:\\videos -g 3x2 -s 0.5\n'
               '  coomplexer grid C:\\pics -t images -d 5 -r\n'
               '  coomplexer grid playlist.m3u -p -v 50',
        formatter_class=ColorHelpFormatter, **_PARSER_KWARGS)
    p_grid.add_argument('paths', nargs='*', metavar='PATH',
                        help='folders, media files, .m3u playlists, or URLs')
    p_grid.add_argument('-a', '--append', action='append', default=None,
                        metavar='PATH',
                        help='additional input PATH, same as the positionals '
                             '(repeatable); handy when mixing several playlists '
                             'and folders in one wall')
    p_grid.add_argument('--recent', nargs='?', const='', default=None,
                        metavar='TEXT',
                        help='use the most recently saved playlist instead of '
                             'naming one, optionally the newest whose filename '
                             "contains TEXT ('--recent eunha'). See "
                             "'coomplexer playlists'")
    p_grid.add_argument('-g', '--grid', type=grid.parse_grid, default=(3, 1), metavar='CxR',
                        help='grid as COLSxROWS (e.g. 3x1, 2x2), or one layout per '
                             '-D monitor as a comma list, e.g. 3x1,2x2 (default 3x1)')
    p_grid.add_argument('--tiles', type=positive_int, metavar='N',
                        help='open only the first N tiles of the -g layout, keeping '
                             'their cell size: -g 3x1 --tiles 1 gives one portrait '
                             'window holding every file (default: all tiles)')
    p_grid.add_argument('--empty', action='store_true',
                        help='open the tiles with nothing loaded, as drop targets '
                             'for dragging files in by hand (implied when grid is '
                             'given no PATH, -a/--append or --recent)')
    p_grid.add_argument('--no-split', action='store_true',
                        help="don't deal the results round-robin across the "
                             'tiles: every window gets the whole playlist '
                             '(reshuffled per tile unless --no-shuffle)')
    p_grid.add_argument('-s', '--speed', type=positive_float, default=1.0,
                        help='video playback speed (default 1.0)')
    p_grid.add_argument('-v', '--volume', type=volume_int, default=0,
                        help='volume 0-100 (default 0 = muted)')
    p_grid.add_argument('-d', '--duration', type=positive_int, default=10,
                        help='seconds per image (default 10)')
    p_grid.add_argument('-D', '--display', type=grid.parse_display, default=[1],
                        metavar='N',
                        help="monitor(s): a 1-based index, a comma list (1,2), or "
                             "'all' to span every monitor (default 1)")
    p_grid.add_argument('-t', '--type', choices=['images', 'videos', 'mixed'], default='mixed',
                        help='media type filter (default mixed)')
    p_grid.add_argument('-r', '--recursive', action='store_true',
                        help='scan folders recursively')
    orient = p_grid.add_mutually_exclusive_group()
    orient.add_argument('-p', '--portrait', action='store_true',
                        help='portrait media only (probes dimensions, cached)')
    orient.add_argument('-L', '--landscape', action='store_true',
                        help='landscape media only (probes dimensions, cached)')
    p_grid.add_argument('--no-shuffle', action='store_true',
                        help='keep sorted order instead of shuffling')
    p_grid.add_argument('--no-loop', action='store_true',
                        help="don't loop each tile's playlist")
    p_grid.add_argument('--fit', action='store_true',
                        help='letterbox media instead of crop-to-fill')
    p_grid.add_argument('-S', '--size', type=positive_float, metavar='MB',
                        help='keep only files of at least MB megabytes, as a '
                             'cheap stand-in for long or high-quality: -S 100 '
                             'drops anything under 100 MB. URLs have no local '
                             'size and pass through unmeasured')
    p_grid.add_argument('--limit', type=positive_int, metavar='N',
                        help='play at most N files')
    p_grid.add_argument('-o', '--save', nargs='?', const='', default=None,
                        metavar='FILE.m3u',
                        help='also write the final playlist to a file; omit FILE '
                             'for a self-describing auto-name in the playlists dir')
    p_grid.add_argument('-n', '--dry-run', action='store_true',
                        help='list the files that would play, then exit')
    p_grid.add_argument('--name', metavar='NAME', default=None,
                        help='label this wall, so it can be found and '
                             'controlled by name later. Walls sharing a name '
                             'form a group that ctl and stop act on together '
                             "(e.g. 'coomplexer ctl pause -S office')")
    p_grid.add_argument('--hide-taskbar', action=argparse.BooleanOptionalAction,
                        default=False,
                        help='hide the Windows taskbar for the wall, so tiles '
                             'use the whole screen instead of the work area '
                             '(default: off). The taskbar comes back with '
                             "'coomplexer stop'")
    p_grid.add_argument('--log', action='store_true',
                        help='write per-tile mpv log files to the user data dir')
    p_grid.add_argument('--cookies', metavar='BROWSER|FILE',
                        help='cookies for URL resolution (YouTube etc.): a browser '
                             'name whose cookies yt-dlp reads (firefox, chrome, '
                             'edge, ...) or a path to a cookies.txt')
    p_grid.add_argument('--mpv-arg', action='append', metavar='ARG',
                        help='extra raw mpv argument (repeatable)')
    p_grid.add_argument('--index', action=argparse.BooleanOptionalAction, default=True,
                        help='index every scanned local file into the media db '
                             '(default: on)')
    p_grid.add_argument('--db', metavar='FILE', default=None,
                        help='alternate media index database (default: media_cache.db)')
    p_grid.add_argument('--no-profile', action='store_true',
                        help="don't apply the automatic [profiles.default] "
                             'bundle (what scrape -g uses so the wall matches '
                             'the scrape rather than the config file)')
    p_grid.add_argument('--profile', metavar='NAME',
                        help='apply a [profiles.NAME] bundle from config.toml '
                             '(falls back to legacy ss.conf sections)')
    p_grid.add_argument('--config', metavar='PATH', default=CONFIG_PATH,
                        help='alternate config.toml (default: repo root, or the '
                             'user config dir when pip-installed)')
    p_grid.set_defaults(func=grid.cmd_grid)

    # ---------------------------------------------------------------- db
    p_db = sub.add_parser(
        'db', help='inspect the media index, add folders, export playlists',
        description='Work with the master media index (media_cache.db) that grid '
                    'scans populate automatically. "stats" (default) summarizes '
                    'what is indexed; "index" scans folders into it without '
                    'launching anything; "export" generates a fresh .m3u from the '
                    'index using the same filters as grid (-t, -p/-L, --limit) -- '
                    'no rescanning or re-probing needed. "search" finds indexed '
                    'files by path, "info" shows what is recorded for them, and '
                    '"prune" drops entries whose file is gone. "master" keeps a '
                    'stable, reusable playlist for a set of filters, rewriting '
                    'the same file each time so it can be pointed at forever. '
                    'Any export or master can be opened immediately with -g. '
                    'Point --db at another file to keep a secondary index.',
        epilog='examples:\n'
               '  coomplexer db                               index summary\n'
               '  coomplexer db index C:\\pics -r              scan a library into the index\n'
               '  coomplexer db search kazuha                 find indexed files by path\n'
               '  coomplexer db prune -n                      preview what would be dropped\n'
               '  coomplexer db export -t videos -p           portrait videos, auto-named .m3u\n'
               '  coomplexer db export --order random --limit 50\n'
               '  coomplexer db export --min-height 1080      1080p and up\n'
               '  coomplexer db export -t images -o pics.m3u  images to a chosen file\n'
               '  coomplexer db export -L --db other.db       landscape, from a secondary db\n'
               '  coomplexer db export -t videos -p -g 3x1    export and open it as a wall\n'
               '  coomplexer db master -t videos             build/refresh master_videos.m3u\n'
               '  coomplexer db master -g -D all             refresh it and shuffle it everywhere',
        formatter_class=ColorHelpFormatter, **_PARSER_KWARGS)
    p_db.add_argument('action', nargs='?',
                      choices=['stats', 'index', 'export', 'master', 'search',
                               'info', 'prune'],
                      default='stats', help='what to do (default: stats)')
    p_db.add_argument('paths', nargs='*', metavar='PATH',
                      help='folders/files for the index action, or the text to '
                           'look for with search/info')
    p_db.add_argument('-t', '--type', choices=['images', 'videos', 'mixed'],
                      default='mixed', help='media type filter (default mixed)')
    db_orient = p_db.add_mutually_exclusive_group()
    db_orient.add_argument('-p', '--portrait', action='store_true',
                           help='portrait media only')
    db_orient.add_argument('-L', '--landscape', action='store_true',
                           help='landscape media only')
    p_db.add_argument('-r', '--recursive', action='store_true',
                      help='scan folders recursively (index action)')
    p_db.add_argument('--limit', type=positive_int, metavar='N',
                      help='at most N entries (export/search/info)')
    p_db.add_argument('--order', default='path',
                      choices=['path', 'random', 'newest', 'oldest',
                               'largest', 'smallest'],
                      help='export order: path (default), random, newest or '
                           'oldest by file time, largest or smallest by pixel '
                           'count')
    p_db.add_argument('--search', metavar='TEXT', default=None,
                      help='export only entries whose path contains TEXT')
    p_db.add_argument('--min-height', type=positive_int, metavar='N',
                      default=None,
                      help='export only entries at least N pixels tall '
                           '(uses the recorded dimensions, no re-probing)')
    p_db.add_argument('-n', '--dry-run', action='store_true',
                      help='with prune: list what would be dropped, drop nothing')
    p_db.add_argument('-g', '--grid', nargs='?', const=True, default=None,
                      metavar='CxR',
                      help='open the exported playlist as a wall straight away, '
                           'optionally with the layout COLSxROWS (e.g. -g 3x1); '
                           'a bare -g uses your configured default')
    p_db.add_argument('--play', action='store_true',
                      help='open the exported playlist in a single mpv window')
    p_db.add_argument('-D', '--display', type=grid.parse_display, default=None,
                      metavar='N',
                      help="monitor(s) for -g/--play: 1-based index, comma list, "
                           "or 'all'")
    p_db.add_argument('-o', '--save', nargs='?', const='', default=None,
                      metavar='FILE.m3u',
                      help='export output file (default: self-describing auto-name '
                           'in the playlists dir)')
    p_db.add_argument('--db', metavar='FILE', default=None,
                      help='alternate/secondary database file (default: media_cache.db)')
    p_db.add_argument('--profile', metavar='NAME',
                      help='apply a [profiles.NAME] bundle from config.toml')
    p_db.add_argument('--config', metavar='PATH', default=CONFIG_PATH,
                      help='alternate config.toml (default: repo root, or the '
                           'user config dir when pip-installed)')
    p_db.set_defaults(func=db.cmd_db)

    # -------------------------------------------------------------- stop
    p_stop = sub.add_parser(
        'stop', help='close a running wall (the most recent one by default)',
        description='Close the mpv tiles of one grid session. With no flags '
                    'that is the most recently launched wall, so a second wall '
                    'on another monitor keeps playing; --all closes every '
                    'coomplexer tile on the machine. Tiles are asked to quit '
                    'over their IPC channel first and killed only if they '
                    'ignore it.',
        epilog='examples:\n'
               '  coomplexer stop              close the wall you just opened\n'
               '  coomplexer stop --list       show what is running\n'
               '  coomplexer stop --all        close every wall\n'
               '  coomplexer stop -S office    close a whole named group\n'
               '  coomplexer stop -S 68a3f1c   close one session by id',
        formatter_class=ColorHelpFormatter, **_PARSER_KWARGS)
    stop_target = p_stop.add_mutually_exclusive_group()
    stop_target.add_argument('-S', '--session', metavar='NAME|ID',
                             help='close this wall: a group name (closes every '
                                  'wall in it), a session id, or an id prefix')
    stop_target.add_argument('--all', action='store_true',
                             help='close every coomplexer tile on the machine, '
                                  'including walls with no session record')
    stop_target.add_argument('--list', action='store_true',
                             help='list running walls and exit')
    p_stop.set_defaults(func=grid.cmd_stop)

    # --------------------------------------------------------------- ctl
    p_ctl = sub.add_parser(
        'ctl', help='list and control running walls (pause, next, speed, stop)',
        description='Send a command to every tile of a running wall over '
                    "mpv's IPC channel; a stack window is a one-tile wall "
                    "and answers the same commands. 'list' shows what is "
                    'running, grouped '
                    'by the --name each wall was launched with, and which '
                    'display it is on. Targets the most recent wall unless -S '
                    'names another; because -S also takes a group name, one '
                    'command can drive or close several walls at once. Walls '
                    'launched before 1.9 have no control channel and must be '
                    'relaunched.',
        epilog='examples:\n'
               '  coomplexer ctl list              what is running, by group\n'
               '  coomplexer ctl pause\n'
               '  coomplexer ctl toggle            pause/resume in one key\n'
               '  coomplexer ctl next              skip to the next file\n'
               '  coomplexer ctl speed 1.5\n'
               '  coomplexer ctl volume 40 -S office   the whole "office" group\n'
               '  coomplexer ctl stop -S office    close every wall in it\n'
               '  coomplexer ctl pause --all       every wall on the machine\n'
               '\n'
               'rearranging a wall (Windows; playback is never interrupted):\n'
               '  coomplexer ctl swap 1 2          trade two tiles by index\n'
               '  coomplexer ctl swap 2 left       trade with the tile beside it\n'
               '  coomplexer ctl promote 2         move tile 2 to the first slot\n'
               '  coomplexer ctl rotate            shift every tile one place\n'
               '  coomplexer ctl rotate -1         ...the other way',
        formatter_class=ColorHelpFormatter, **_PARSER_KWARGS)
    p_ctl.add_argument('action', choices=sorted(grid.CTL_ACTIONS),
                       help='list, stop, pause, resume, toggle, next, prev, '
                            'speed VALUE, volume VALUE, mute, unmute, '
                            'swap A B|DIRECTION, promote A, rotate [N]')
    p_ctl.add_argument('value', nargs='?', metavar='VALUE',
                       help='the number for speed (e.g. 1.5) or volume '
                            '(0-100); the tile index for swap/promote; the '
                            'number of places for rotate')
    p_ctl.add_argument('value2', nargs='?', metavar='VALUE2',
                       help="swap's second tile: another index, or one of "
                            'left, right, up, down. Tile indices are the '
                            "number shown in each window's title.")
    ctl_target = p_ctl.add_mutually_exclusive_group()
    ctl_target.add_argument('-S', '--session', metavar='NAME|ID',
                            help='a group name, a session id, or an id prefix; '
                                 'a name targets every wall in that group')
    ctl_target.add_argument('--all', action='store_true',
                            help='target every running wall')
    p_ctl.set_defaults(func=grid.cmd_ctl)

    # -------------------------------------------------------- playlists
    p_playlists = sub.add_parser(
        'playlists', help='list saved playlists, newest first',
        description='List the generated .m3u playlists with the date, entry '
                    'count and search term parsed out of their self-describing '
                    'filenames, so a wall can be reopened without retyping a '
                    'name like 260702_scrape_kpopfap_eunha_n99_1782978416.m3u. '
                    'On a terminal it then asks which one to open, taking a '
                    'number plus any grid flags (Tab completes both). '
                    "'grid --recent' opens the newest one without asking.",
        epilog='examples:\n'
               '  coomplexer playlists                   list, then pick one to open\n'
               '  coomplexer playlists -n 5\n'
               '  coomplexer playlists --filter eunha    only matching names\n'
               '  coomplexer playlists --no-interactive  just list and exit\n'
               '  coomplexer playlists --paths           bare paths, for scripts',
        formatter_class=ColorHelpFormatter, **_PARSER_KWARGS)
    p_playlists.add_argument('-n', '--limit', type=positive_int, default=20,
                             metavar='N', help='show at most N (default: 20)')
    p_playlists.add_argument('--filter', metavar='TEXT', default=None,
                             help='only playlists whose filename contains TEXT')
    p_playlists.add_argument('--paths', action='store_true',
                             help='print bare paths only, one per line')
    p_playlists.add_argument('--interactive',
                             action=argparse.BooleanOptionalAction, default=None,
                             help='after listing, ask which one to open and '
                                  'with what grid flags (default: on when '
                                  'stdin is a terminal)')
    p_playlists.add_argument('--playlist-dir', default=DEFAULT_PLAYLIST_DIR,
                             metavar='DIR', help='where to look (default: the '
                                                 'usual playlists dir)')
    p_playlists.set_defaults(func=playlists.cmd_playlists)

    # ------------------------------------------------------------ scrape
    p_scrape = sub.add_parser(
        'scrape', help='scrape a site for videos, then play/tile/download',
        description='Scrape a site for video posts and play or download them. '
                    '--source picks the site. reddit (default): submissions come '
                    "straight from old.reddit's public JSON (search.json / "
                    'new.json); the Arctic Shift archive (photon-reddit.com) is '
                    'used only as a fallback when reddit blocks the request '
                    '(datacenter IPs) or the subreddit is banned/private. '
                    'kkzz: tag search on kkzz.kr (a k-pop gif board); posts embed '
                    'imgur clips that need no resolution, and -s is ignored. '
                    'kgirls: tag search on kgirls.net (self-hosted clips); its '
                    'search is behind Cloudflare, so --flaresolverr is required. '
                    'Several sources can be scraped in one run (--source '
                    'reddit,kkzz,kgirls or --source all): -n is split between '
                    'them, and a non-hangul search term is auto-translated to '
                    'Korean for the Korean boards while reddit keeps the '
                    'original (--no-translate disables this); a pipe-separated '
                    'term ("iroha|이로하") names the per-script alternatives '
                    'explicitly and skips translation. -a/--append merges '
                    'existing .m3u playlists, folders, or files (filtered with '
                    '-t/-p/-L/-r) with the results into one combined playlist, '
                    'which --play/-g then open. '
                    'Submission URLs are resolved up front to live direct media '
                    'URLs before the .m3u is written, so mpv can prefetch without '
                    'a yt-dlp round trip at play time. Scraping stops at Gfycat '
                    'links because the host is defunct; press q during an '
                    'interactive scrape to write links collected so far. '
                    '--no-resolve keeps the old page-URL playlist behavior for '
                    'archival use. Downloads hand page URLs straight to yt-dlp '
                    'across a thread pool.',
        epilog='examples:\n'
               '  coomplexer scrape "ive wonyoung"\n'
               '  coomplexer scrape --play "ive wonyoung"\n'
               '  coomplexer scrape -g 3x1 hikaru\n'
               '  coomplexer scrape -n 99 --limit-mode live karina\n'
               '  coomplexer scrape -n 25 -d hikaru\n'
               '  coomplexer scrape --source kkzz 슈화\n'
               '  coomplexer scrape --source kgirls --flaresolverr http://host:8191/v1 슈화\n'
               '  coomplexer scrape --source all shuhua      reddit gets shuhua, '
               'kkzz/kgirls get 슈화\n'
               '  coomplexer scrape --source all "iroha|이로하"  explicit per-script terms\n'
               '  coomplexer scrape -g 3x1 -a old.m3u -a C:\\pics\\iroha -t videos -p '
               '"iroha|이로하"\n'
               '                                             ...merge an old playlist and '
               'a folder\'s\n'
               '                                             portrait videos into the '
               'grid launch',
        formatter_class=ColorHelpFormatter, **_PARSER_KWARGS)
    p_scrape.add_argument('terms', nargs='*',
                          help='search term (omit to take the newest submissions). '
                               'Pipe-separated alternatives like "iroha|이로하" let '
                               'each source pick its own script: reddit takes the '
                               'non-hangul one, the Korean boards the hangul one '
                               '(no translation request is made)')
    p_scrape.add_argument('--term', metavar='TERM',
                          help='search term as a flag, same as the positional; '
                               'quote multi-word terms ("ive wonyoung")')
    p_scrape.add_argument('--source', type=scrape.parse_sources, default='reddit',
                          metavar='SRC[,SRC...]',
                          help='site(s) to scrape, comma-separated or "all": reddit '
                               '(subreddits, with archive fallback), kkzz (kkzz.kr '
                               'tag search), kgirls (kgirls.net tag search, needs '
                               '--flaresolverr), youtube (Shorts by #hashtag; its '
                               'links stay unresolved for mpv to open on demand). '
                               'Multiple sources split -n between them and '
                               'auto-translate the term per source (default: reddit)')
    p_scrape.add_argument('--no-translate', action='store_true',
                          help='keep the search term verbatim for every source; by '
                               'default a non-hangul term is translated to Korean '
                               '(Google, keyless) for the Korean boards (kkzz, '
                               'kgirls) while reddit always gets the original')
    p_scrape.add_argument('--flaresolverr', metavar='URL', default=None,
                          help='FlareSolverr endpoint (e.g. http://host:8191/v1) used '
                               'to clear Cloudflare for sources that need it (kgirls); '
                               'set it once via [scrape] flaresolverr in config.toml')
    p_scrape.add_argument('-s', '--subreddit', default='kpopfap',
                          help='subreddit to scrape, reddit source only '
                               '(default: kpopfap)')
    p_scrape.add_argument('-n', '--limit', type=positive_int, default=100,
                          help='limit count: candidate posts in posts mode, live direct URLs '
                               'in live mode (default: 100)')
    p_scrape.add_argument('--limit-mode', choices=['posts', 'live'], default='posts',
                          help='posts = inspect the last N candidate posts; live = keep '
                               'scraping/resolving until N live direct URLs or source '
                               'exhaustion (default: posts)')
    p_scrape.add_argument('--max-pages', type=non_negative_int, default=None, metavar='N',
                          help='maximum source pages to inspect; 0 means no cap. Posts mode '
                               'defaults to 8 when unset; live mode is uncapped when unset')
    p_scrape.add_argument('--play', action='store_true',
                          help='open the resulting playlist in mpv')
    p_scrape.add_argument('-g', '--grid', nargs='?', const=True, default=False,
                          metavar='CxR',
                          help='open the resulting playlist in a tiled grid, optionally '
                               'with the layout COLSxROWS (e.g. -g 3x1)')
    p_scrape.add_argument('--grid-mode', default='3x1', metavar='CxR',
                          help='grid layout used by -g when no layout is given inline '
                               '(default: 3x1)')
    p_scrape.add_argument('-D', '--display', type=grid.parse_display, default=None,
                          metavar='N',
                          help='monitor(s) to show the result on: forwarded to the '
                               "grid with -g (1-based index, comma list, or 'all'), "
                               'or the single monitor the --play mpv window fills')
    p_scrape.add_argument('-a', '--append', action='append', default=None,
                          metavar='PATH',
                          help='merge PATH (an .m3u playlist, a folder, or a media '
                               'file) into a combined playlist after the scrape '
                               '(repeatable); the scrape-only .m3u is still written, '
                               'and --play/-g open the combined one')
    p_scrape.add_argument('-t', '--type', choices=['images', 'videos', 'mixed'],
                          default='mixed',
                          help='media type filter for local -a entries (default mixed)')
    scrape_orient = p_scrape.add_mutually_exclusive_group()
    scrape_orient.add_argument('-p', '--portrait', action='store_true',
                               help='keep only portrait local files from -a inputs '
                                    '(probes dimensions, cached in the media db)')
    scrape_orient.add_argument('-L', '--landscape', action='store_true',
                               help='keep only landscape local files from -a inputs')
    p_scrape.add_argument('-r', '--recursive', action='store_true',
                          help='scan -a folders recursively')
    p_scrape.add_argument('-d', '--download', nargs='?', const='', default=None,
                          metavar='TERM',
                          help='download the media (optionally name the search term here)')
    p_scrape.add_argument('-j', '--jobs', type=positive_int, default=8,
                          help='concurrent downloads (default: 8)')
    p_scrape.add_argument('-o', '--output-dir', default=None,
                          help='download destination (default: ./<search term>)')
    p_scrape.add_argument('-f', '--format', default='mp4',
                          help='yt-dlp format selector for resolution/downloads '
                               '(default: mp4)')
    p_scrape.add_argument('--playlist-dir', default=DEFAULT_PLAYLIST_DIR, metavar='DIR',
                          help='where the .m3u playlist is written (default: ./playlists '
                               'in the repo, or the user data dir when pip-installed)')
    p_scrape.add_argument('--no-resolve', action='store_true',
                          help='write original page URLs instead of live direct media URLs '
                               '(archival mode; mpv will resolve lazily)')
    p_scrape.add_argument('--solver', choices=['auto', 'deno', 'python', 'off'],
                          default='auto',
                          help="how to clear reddit's JS bot-wall headlessly: auto "
                               "(deno if installed, else python), deno, python, or off "
                               "(default: auto). Ignored when --cookies is given")
    p_scrape.add_argument('--cookies', metavar='firefox|FILE',
                          help="use a browser's reddit cookies instead of the solver: "
                               "'firefox' (read directly) or a cookies.txt path")
    p_scrape.add_argument('--new-only', action='store_true',
                          help='skip URLs already collected by earlier scrape runs '
                               '(tracked in the media db scrape history)')
    p_scrape.add_argument('--history', action=argparse.BooleanOptionalAction,
                          default=True,
                          help='record playlist URLs in the media db scrape history '
                               'so --new-only can skip them next run (default: on)')
    p_scrape.add_argument('--db', metavar='FILE', default=None,
                          help='alternate media index database for the scrape '
                               'history (default: media_cache.db)')
    p_scrape.add_argument('--download-archive', nargs='?', const='', default=None,
                          metavar='FILE',
                          help='with -d: yt-dlp download archive recording finished '
                               'videos so repeat runs skip them; omit FILE for '
                               'archive.txt inside the download dir')
    p_scrape.add_argument('--output-template', metavar='TMPL', default=None,
                          help='with -d: yt-dlp output filename template (default: '
                               "'%%(title)s [%%(id)s].%%(ext)s')")
    p_scrape.add_argument('--profile', metavar='NAME',
                          help='apply a [profiles.NAME] bundle from config.toml')
    p_scrape.add_argument('--config', metavar='PATH', default=CONFIG_PATH,
                          help='alternate config.toml (default: repo root, or the '
                               'user config dir when pip-installed)')
    p_scrape.set_defaults(func=scrape.cmd_scrape)

    # ------------------------------------------------------------- stack
    p_stack = sub.add_parser(
        'stack', help='stack 1 or 3 videos into one mpv window, in a row or column',
        description="Stack videos into a single window using mpv's built-in "
                    'filtergraph: side by side in a row, or with -V one above the '
                    'next in a column. Takes a single input (tripled across the '
                    'stack) or three inputs, local files or a YouTube URL (resolved '
                    'with yt-dlp). Optionally rotates every pane 90 or 270 degrees.',
        epilog='examples:\n'
               '  coomplexer stack 1.webm\n'
               '  coomplexer stack -r 1 1.webm 2.webm 3.webm\n'
               '  coomplexer stack -V -D 3 1.mp4 2.mp4 3.mp4\n'
               '  coomplexer stack -r 3 https://youtu.be/XXXX\n'
               '  coomplexer stack -D 3 -z 1.2 https://youtu.be/XXXX',
        formatter_class=ColorHelpFormatter, **_PARSER_KWARGS)
    p_stack.add_argument('inputs', nargs='+', metavar='INPUT',
                         help='1 or 3 local files, or a single URL')
    p_stack.add_argument('-V', '--vertical', action='store_true',
                         help='stack the panes into a column instead of a row, '
                              'for a portrait monitor (three 16:9 clips make a '
                              '16:27 column)')
    p_stack.add_argument('-r', '--rotate', type=int, choices=[1, 3], default=None,
                         help='rotate panes: 1 = 90 degrees, 3 = 270 degrees')
    p_stack.add_argument('-z', '--zoom', type=zoom_float, default=None,
                         metavar='FACTOR',
                         help='zoom into the centre of the source before '
                              'stacking: 1.2 keeps the middle 1/1.2 of each '
                              'axis (default: 1, no zoom)')
    p_stack.add_argument('-s', '--speed', type=positive_float, default=0.4,
                         help='playback speed (default 0.4)')
    p_stack.add_argument('-D', '--display', type=grid.parse_display, default=None,
                         metavar='N',
                         help='1-based monitor to fill with the stack window, '
                              'borderless like a grid tile (default: a normal '
                              'mpv window placed by the OS)')
    p_stack.add_argument('-f', '--format', default=DEFAULT_YTDL_FORMAT,
                         help='yt-dlp format selector for URL input '
                              '(default: best streams capped at 4K)')
    p_stack.add_argument('--cookies', metavar='BROWSER|FILE',
                         help='cookies for URL resolution (YouTube etc.): a browser '
                              'name whose cookies yt-dlp reads (firefox, chrome, '
                              'edge, ...) or a path to a cookies.txt')
    p_stack.add_argument('--profile', metavar='NAME',
                         help='apply a [profiles.NAME] bundle from config.toml')
    p_stack.add_argument('--config', metavar='PATH', default=CONFIG_PATH,
                         help='alternate config.toml (default: repo root, or the '
                              'user config dir when pip-installed)')
    p_stack.set_defaults(func=stack.cmd_stack)

    # ------------------------------------------------------------ config
    p_config = sub.add_parser(
        'config', help='inspect or generate the optional config.toml',
        description='Inspect or generate the optional config.toml that supplies '
                    'per-command defaults ([grid] / [scrape] / [stack] tables) and '
                    "named [profiles.NAME] bundles applied with '--profile NAME'. "
                    'Precedence: built-in defaults < [command] table < '
                    '[profiles.default] for grid < --profile < explicit CLI flags. '
                    'With no flags, shows the active config.',
        epilog='examples:\n'
               '  coomplexer config              show the active config file\n'
               '  coomplexer config --init       generate a commented starter file\n'
               '  coomplexer config --path       print the config file location',
        formatter_class=ColorHelpFormatter, **_PARSER_KWARGS)
    p_config.add_argument('--init', action='store_true',
                          help='write a commented sample config.toml')
    p_config.add_argument('--edit', action='store_true',
                          help='open the config in your editor (creates it first if missing)')
    p_config.add_argument('--force', action='store_true',
                          help='with --init, overwrite an existing file')
    p_config.add_argument('--path', action='store_true',
                          help='print the config file path and exit')
    p_config.add_argument('--config', metavar='PATH', default=CONFIG_PATH,
                          help='alternate config.toml (default: repo root, or the '
                               'user config dir when pip-installed)')
    p_config.set_defaults(func=config.cmd_config)

    # ------------------------------------------------------------ doctor
    p_doctor = sub.add_parser(
        'doctor', help='check external tools, packages, services and state',
        description='Check everything the suite depends on in one report: '
                    'external tools on PATH (mpv, yt-dlp, deno, ffprobe), '
                    'optional python packages (screeninfo, curl_cffi, Pillow, '
                    'PyAV), the FlareSolverr endpoint when one is configured, '
                    'and where the config, media index and playlists live. '
                    'Exits nonzero when a required tool is missing.',
        epilog='examples:\n'
               '  coomplexer doctor\n'
               '  coomplexer doctor --flaresolverr http://host:8191/v1',
        formatter_class=ColorHelpFormatter, **_PARSER_KWARGS)
    p_doctor.add_argument('--flaresolverr', metavar='URL', default=None,
                          help='FlareSolverr endpoint to ping (default: the '
                               '[scrape] flaresolverr key from config.toml)')
    p_doctor.add_argument('--config', metavar='PATH', default=CONFIG_PATH,
                          help='alternate config.toml (default: repo root, or the '
                               'user config dir when pip-installed)')
    p_doctor.set_defaults(func=doctor.cmd_doctor)

    subcommands = {'grid': p_grid, 'db': p_db, 'stop': p_stop, 'ctl': p_ctl,
                   'playlists': p_playlists, 'scrape': p_scrape,
                   'stack': p_stack, 'config': p_config, 'doctor': p_doctor}
    for subparser in subcommands.values():
        add_verbosity_flags(subparser)
    parser.epilog = (format_flag_reference(parser, subcommands)
                     + _colorize_examples(EXAMPLES))
    return parser, subcommands


def validate_args(args, subparser, command_argv: list[str]) -> None:
    """Reject option combinations argparse can parse but the command ignores."""
    if args.command == 'scrape':
        if has_cli_option(command_argv, '--grid-mode') and not args.grid:
            subparser.error(
                "--grid-mode only applies with -g/--grid. Use:\n"
                "  coomplexer scrape -g 3x1 <search terms>\n"
                "or launch an existing playlist manually:\n"
                "  coomplexer grid playlists\\file.m3u -g 3x1"
            )
        if has_cli_option(command_argv, '-D', '--display') and not (args.play or args.grid):
            subparser.error("-D/--display only applies with --play or -g/--grid.")
        if (args.play and not args.grid
                and isinstance(args.display, list) and len(args.display) > 1):
            subparser.error("--play opens one window: give -D a single monitor index.")
        if not args.append:
            if has_cli_option(command_argv, '-p', '--portrait'):
                subparser.error(
                    "-p/--portrait filters local files added with -a/--append.\n"
                    "To open the playlist in mpv (what scrape -p used to do), "
                    "use --play.")
            if has_cli_option(command_argv, '-t', '--type'):
                subparser.error(
                    "-t/--type filters -a/--append entries.\n"
                    "For the search term (what scrape -t used to be), use the "
                    "positional or --term.")
            if has_cli_option(command_argv, '-L', '--landscape'):
                subparser.error("-L/--landscape only applies with -a/--append.")
            if has_cli_option(command_argv, '-r', '--recursive'):
                subparser.error("-r/--recursive only applies with -a/--append.")
        if has_cli_option(command_argv, '-o', '--output-dir') and args.download is None:
            subparser.error("-o/--output-dir only applies with -d/--download.")
        if has_cli_option(command_argv, '--download-archive') and args.download is None:
            subparser.error("--download-archive only applies with -d/--download.")
        if has_cli_option(command_argv, '--output-template') and args.download is None:
            subparser.error("--output-template only applies with -d/--download.")
        if args.no_resolve and args.limit_mode == 'live':
            subparser.error("--limit-mode live requires direct URL resolution; "
                            "remove --no-resolve.")

    if args.command == 'grid':
        empty = args.empty or not (args.paths or args.append
                                   or args.recent is not None)
        if args.empty and (args.paths or args.append or args.recent is not None):
            subparser.error('--empty opens tiles with nothing loaded, so it '
                            'cannot be combined with PATH, -a/--append or '
                            '--recent. Drop the inputs, or drop --empty.')
        if empty:
            # every one of these picks or reshapes the file list, and there is
            # no file list; silently ignoring them would look like a bug
            ignored = [name for names, name in (
                (('-t', '--type'), '-t/--type'),
                (('-r', '--recursive'), '-r/--recursive'),
                (('-p', '--portrait'), '-p/--portrait'),
                (('-L', '--landscape'), '-L/--landscape'),
                (('-S', '--size'), '-S/--size'),
                (('--limit',), '--limit'),
                (('-o', '--save'), '-o/--save'),
                (('-n', '--dry-run'), '-n/--dry-run'),
                (('--no-split',), '--no-split'),
                (('--no-shuffle',), '--no-shuffle'),
            ) if has_cli_option(command_argv, *names)]
            if ignored:
                how = ('--empty' if args.empty
                       else 'grid with no PATH, -a/--append or --recent')
                subparser.error(
                    f'{", ".join(ignored)} {"has" if len(ignored) == 1 else "have"} '
                    f'nothing to act on: {how} loads no files. '
                    f'Give grid an input, or drop the flag'
                    f'{"" if len(ignored) == 1 else "s"}.')

    if args.command == 'db':
        if args.action in ('stats', 'export') and args.paths:
            subparser.error(f"db {args.action} does not take PATH arguments. "
                            "Use 'db index PATH...' to add files.")


def main() -> None:
    # Windows pipes default to cp1252, which crashes on printing filenames
    # with e.g. Korean characters; force UTF-8 and never die on encoding.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8' if sys.platform == 'win32' else None,
                               errors='replace')
        except (AttributeError, OSError):
            pass

    parser, subcommands = build_parser()
    argv = sys.argv[1:]

    if not argv:
        print(_quickstart())
        return

    # config.toml values must become parser defaults *before* parsing so that
    # explicit CLI flags still win. Pre-scan raw argv for the subcommand (the
    # first non-flag token) plus --config / --profile, then layer defaults:
    # [command] table first, grid's automatic default profile next, explicit
    # profile bundle on top.
    command = next((tok for tok in argv if not tok.startswith('-')), None)
    if command in subcommands and command != 'config':
        subparser = subcommands[command]
        config_path = scan_opt(argv, '--config') or CONFIG_PATH
        cfg = load_config(config_path)

        defaults: dict = {}
        if command in cfg:
            defaults.update(config_defaults(command, subparser, cfg[command],
                                            f'{config_path} [{command}]'))
        profiles = cfg.get('profiles', {})
        if command == 'grid' and 'default' in profiles and '--no-profile' not in argv:
            defaults.update(config_defaults(command, subparser, profiles['default'],
                                            "profile 'default'"))
        profile = scan_opt(argv, '--profile')
        if profile:
            if profile in profiles:
                defaults.update(config_defaults(command, subparser, profiles[profile],
                                                f"profile '{profile}'"))
            elif command == 'grid':
                defaults.update(grid.load_profile(profile))  # legacy ss.conf fallback
            else:
                sys.exit(f"Profile '{profile}' not found: no [profiles.{profile}] "
                         f"in {config_path}")
        if defaults:
            subparser.set_defaults(**defaults)

    args, extras = parser.parse_known_args(argv)
    # argparse consumes a list positional at its first opportunity, so
    # positionals that follow later options ('scrape -n 99 shuhua') come
    # back as extras: fold them into the command's trailing list.
    trailing_dest = {'scrape': 'terms', 'grid': 'paths'}.get(args.command)
    if extras and trailing_dest and all(not tok.startswith('-') for tok in extras):
        getattr(args, trailing_dest).extend(extras)
    elif extras:
        parser.error('unrecognized arguments: ' + ' '.join(extras))
    subparser = subcommands.get(args.command)
    if subparser:
        command_argv = argv[1:] if argv and argv[0] == args.command else argv
        validate_args(args, subparser, command_argv)

    verbose = getattr(args, 'verbose', False)
    quiet = getattr(args, 'quiet', False)
    setup_logging(verbose=verbose, quiet=quiet)
    media.set_native_log_level(verbose=verbose, quiet=quiet)
    try:
        args.func(args)
    except KeyboardInterrupt:
        # a multi-thread traceback is not a useful answer to Ctrl-C
        sys.exit('\nInterrupted.')
