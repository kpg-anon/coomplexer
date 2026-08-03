"""Discovery for the generated .m3u playlists.

Playlist filenames are self-describing by design --
260702_scrape_kpopfap_eunha_n99_1782978416.m3u -- which is great for an
archive and terrible for a human trying to reopen the wall they just made.
This reads the shape back out so playlists can be listed, filtered, and
opened by recency instead of by transcribing a name.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass

from .paths import DEFAULT_PLAYLIST_DIR
from .term import CYAN, GREEN, NC, PURPLE, RED, YELLOW, log

# {yymmdd}_{kind}_{tag}..._n{count}_{epoch}.m3u -- see utils.playlist_name
NAME_RE = re.compile(r'^(?P<date>\d{6})_(?P<kind>[a-z]+)_(?P<tags>.*?)'
                     r'_n(?P<count>\d+)_(?P<epoch>\d+)\.m3u$', re.IGNORECASE)
KNOWN_KINDS = ('scrape', 'grid', 'db', 'combined')


@dataclass
class Playlist:
    path: str
    name: str
    mtime: float
    kind: str = ''
    tags: str = ''
    count: int | None = None

    @property
    def when(self) -> str:
        return time.strftime('%Y-%m-%d %H:%M', time.localtime(self.mtime))

    @property
    def label(self) -> str:
        """What the playlist is *of*, in human terms."""
        return self.tags.replace('_', ' ') or self.name


def describe(path: str) -> Playlist:
    """Parse what a playlist filename encodes, falling back to the bare name
    for hand-made playlists that don't follow the convention."""
    name = os.path.basename(path)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    entry = Playlist(path=path, name=name, mtime=mtime)
    m = NAME_RE.match(name)
    if m:
        entry.kind = m.group('kind')
        entry.tags = m.group('tags')
        entry.count = int(m.group('count'))
    return entry


def find(playlist_dir: str | None = None, pattern: str | None = None,
         limit: int | None = None) -> list[Playlist]:
    """Playlists in the directory, newest first."""
    directory = playlist_dir or DEFAULT_PLAYLIST_DIR
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    found = [describe(os.path.join(directory, n)) for n in names
             if n.lower().endswith(('.m3u', '.m3u8'))]
    if pattern:
        needle = pattern.casefold()
        found = [p for p in found if needle in p.name.casefold()]
    found.sort(key=lambda p: p.mtime, reverse=True)
    return found[:limit] if limit else found


def most_recent(playlist_dir: str | None = None,
                pattern: str | None = None) -> Playlist | None:
    matches = find(playlist_dir, pattern, limit=1)
    return matches[0] if matches else None


# ------------------------------------------------------------- interactive

# -g takes a free-form CxR, so there is nothing to enumerate from the parser;
# these are the layouts worth offering.
LAYOUT_SUGGESTIONS = ('3x1', '2x2', '3x2', '2x1', '4x2', '1x1')
QUIT_WORDS = ('q', 'quit', 'exit')


def grid_options() -> dict[str, list[str]]:
    """{flag: [value suggestions]} for every option `grid` accepts.

    Read off the real parser rather than hand-listed, so a flag added to grid
    is offered here without anyone remembering to update a second list.
    """
    from . import cli  # local: cli imports this module, so not at import time
    _, subs = cli.build_parser()
    options: dict[str, list[str]] = {}
    for action in subs['grid']._actions:
        for flag in action.option_strings:
            if flag in ('-h', '--help'):
                continue
            if action.choices:
                options[flag] = [str(choice) for choice in action.choices]
            elif flag in ('-g', '--grid'):
                options[flag] = list(LAYOUT_SUGGESTIONS)
            else:
                options[flag] = []
    return options


def completions_for(text: str, count: int,
                    options: dict[str, list[str]] | None = None) -> list[str]:
    """Suggestions for a partially typed answer.

    Position decides what is offered: the first word is the playlist number,
    everything after it is grid flags, and a flag with a fixed set of values
    offers those values next.
    """
    options = grid_options() if options is None else options
    words = text.split()
    on_fresh_word = text.endswith(' ') or not text
    current = '' if on_fresh_word else (words[-1] if words else '')
    prior = words[:-1] if not on_fresh_word else words

    if not prior:                       # still on the playlist number
        candidates = [str(i) for i in range(1, count + 1)] + ['q']
    else:
        previous = prior[-1]
        values = options.get(previous)
        candidates = values if values else sorted(options)
    return [c for c in candidates if c.startswith(current)]


def parse_selection(answer: str, count: int) -> tuple[int, list[str]] | None:
    """'2 -g 2x2' -> (2, ['-g', '2x2']). None means quit.

    Raises ValueError with a message meant to be shown to the user.
    """
    answer = answer.strip()
    if not answer:
        raise ValueError('Enter a number, or q to quit.')
    if answer.lower() in QUIT_WORDS:
        return None
    try:
        tokens = shlex.split(answer)
    except ValueError as exc:
        raise ValueError(f'Could not read that ({exc}).') from None
    if tokens and tokens[0].lower() in QUIT_WORDS:
        return None
    try:
        index = int(tokens[0])
    except ValueError:
        raise ValueError(f'{tokens[0]!r} is not a playlist number.') from None
    if not 1 <= index <= count:
        raise ValueError(f'Pick a number between 1 and {count}.')
    return index, tokens[1:]


def _prompt_with_completion(count: int) -> str:
    """Read an answer with tab completion and inline suggestions.

    prompt_toolkit when it is installed, plain input() otherwise -- the
    feature degrades to something still usable rather than being unavailable,
    the way the probing and scraping extras do.
    """
    message = 'open> '
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
        from prompt_toolkit.completion import Completer, Completion
    except ImportError:
        log.debug('prompt_toolkit not installed; falling back to input()')
        try:                # POSIX: gives line editing and history for free
            import readline  # noqa: F401
        except ImportError:
            pass
        return input(message)

    options = grid_options()

    class LaunchCompleter(Completer):
        def get_completions(self, document, complete_event):
            text = document.text_before_cursor
            word = '' if text.endswith(' ') else text.split(' ')[-1]
            for candidate in completions_for(text, count, options):
                yield Completion(candidate, start_position=-len(word))

    session = PromptSession()
    return session.prompt(message, completer=LaunchCompleter(),
                          auto_suggest=AutoSuggestFromHistory(),
                          complete_while_typing=True)


def choose_playlist(entries: list[Playlist],
                    reader=None) -> tuple[Playlist, list[str]] | None:
    """Ask which playlist to open. None means the user backed out."""
    read = reader or (lambda: _prompt_with_completion(len(entries)))
    print(f'\n{YELLOW}Open which?{NC} a number, plus any grid flags '
          f'{GREEN}(e.g. "2 -g 2x2 -s 0.5"){NC}   {CYAN}Tab{NC} completes, '
          f'{CYAN}q{NC} quits')
    while True:
        try:
            answer = read()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        try:
            selection = parse_selection(answer, len(entries))
        except ValueError as exc:
            print(f'{RED}{exc}{NC}')
            continue
        if selection is None:
            return None
        index, extra = selection
        return entries[index - 1], extra


def run_grid(path: str, extra: list[str], label: str | None = None) -> int:
    """Open a playlist by running `coomplexer grid` as a real command.

    Going back through the CLI rather than calling cmd_grid directly means the
    launch gets config.toml layering, profile handling and flag validation
    exactly as if it had been typed. Shared by the playlists picker and by
    `db export -g` / `db master -g`.
    """
    command = [sys.executable, '-m', 'coomplexer', 'grid', path, *extra]
    shown = label or os.path.basename(path)
    # flush before handing the terminal over, or the child's output lands
    # ahead of the command it came from
    print(f'{GREEN}$ coomplexer grid{NC} {shown} {" ".join(extra)}'.rstrip(),
          flush=True)
    try:
        return subprocess.run(command).returncode
    except FileNotFoundError:
        print(f'{RED}Could not start coomplexer grid.{NC}')
        return 1


def launch_playlist(entry: Playlist, extra: list[str]) -> int:
    """Open a playlist the picker chose."""
    return run_grid(entry.path, extra, label=entry.name)


def cmd_playlists(args) -> None:
    directory = args.playlist_dir or DEFAULT_PLAYLIST_DIR
    found = find(directory, args.filter, args.limit)
    if not found:
        where = f' matching {args.filter!r}' if args.filter else ''
        print(f'No playlists{where} in {directory}')
        return

    if args.paths:
        for entry in found:
            print(entry.path)
        return

    print(f'{PURPLE}Playlists in {directory}{NC} (newest first)\n')
    for i, entry in enumerate(found, 1):
        count = f'{entry.count} entries' if entry.count is not None else '?'
        kind = f'{entry.kind:<7}' if entry.kind else '-      '
        print(f'  {CYAN}{i:>2}{NC}  {entry.when}  {kind}  '
              f'{count:>11}  {GREEN}{entry.label}{NC}')
        print(f'      {entry.name}')

    if not interactive_wanted(args):
        print(f'\nOpen the newest with: {GREEN}coomplexer grid --recent{NC}')
        return

    chosen = choose_playlist(found)
    if chosen is None:
        return
    entry, extra = chosen
    raise SystemExit(launch_playlist(entry, extra))


def interactive_wanted(args) -> bool:
    """Prompt only when someone is there to answer and can see the question.

    An explicit --interactive/--no-interactive wins. Otherwise both streams
    must be a terminal: stdin so an answer can be typed, and stdout because
    `coomplexer playlists | less` would otherwise send the prompt into the
    pipe and appear to hang on a question nobody was shown.
    """
    requested = getattr(args, 'interactive', None)
    if requested is not None:
        return requested
    return bool(sys.stdin and sys.stdin.isatty()
                and sys.stdout and sys.stdout.isatty())
