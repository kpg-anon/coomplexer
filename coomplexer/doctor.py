"""doctor - check the external tools, optional packages, services and state
every command depends on, in one report instead of at failure time."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
from dataclasses import dataclass

from .config import load_config
from .paths import DB_PATH, DEFAULT_PLAYLIST_DIR
from .term import GREEN, NC, RED, YELLOW, log, print_box

# name, version command, required, needed for, install hint. "Required" means
# the suite's core workflows break without it; optional tools only degrade
# a feature and never fail the check.
TOOLS = [
    ('mpv', ['mpv', '--version'], True,
     'grid, stack, scrape --play/--grid', 'https://mpv.io/'),
    ('yt-dlp', ['yt-dlp', '--version'], True,
     'scrape URL resolution and downloads, stack URLs', 'pip install yt-dlp'),
    ('deno', ['deno', '--version'], False,
     "reddit bot-wall solver (--solver auto/deno; a python fallback exists)",
     'https://deno.com/'),
    ('ffprobe', ['ffprobe', '-version'], False,
     'orientation probing fallback for grid/db -p/-L', 'https://ffmpeg.org/'),
]

# import name, pip distribution, required, needed for, install hint
PACKAGES = [
    ('screeninfo', 'screeninfo', True,
     'grid monitor detection', 'pip install screeninfo'),
    ('curl_cffi', 'curl-cffi', False,
     'browser-TLS fetching + the reddit solver', "pip install 'coomplexer[net]'"),
    ('PIL', 'pillow', False,
     'fast image probing for -p/-L', "pip install 'coomplexer[probe]'"),
    ('av', 'av', False,
     'fast video probing for -p/-L', "pip install 'coomplexer[probe]'"),
    ('prompt_toolkit', 'prompt-toolkit', False,
     'tab completion in the playlists picker', "pip install 'coomplexer[tui]'"),
]

FLARESOLVERR_HINT = ('only needed for Cloudflare-guarded sources '
                     '(scrape --source kgirls)')


@dataclass
class Check:
    section: str
    name: str
    ok: bool | None      # True = present, False = missing/unreachable, None = skipped
    required: bool
    detail: str          # version / endpoint / path info
    needed_for: str
    hint: str            # install/fix pointer, shown when not ok

    @property
    def failed(self) -> bool:
        return self.ok is False and self.required


def tool_version(cmd: list[str]) -> str | None:
    """First line of a tool's version output, '' if it runs but says nothing,
    or None when the tool isn't on PATH."""
    if not shutil.which(cmd[0]):
        return None
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=15,
                              encoding='utf-8', errors='replace',
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        lines = (proc.stdout or proc.stderr).strip().splitlines()
        return lines[0][:70] if lines else ''
    except Exception as exc:
        log.debug(f'Could not read the version of {cmd[0]}: {exc}', exc_info=True)
        return ''


def package_version(module: str, dist: str) -> str | None:
    """Version of an installed python package, '' if unknown, None if absent."""
    import importlib
    import importlib.metadata
    try:
        importlib.import_module(module)
    except ImportError:
        return None
    try:
        return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        return ''


def check_flaresolverr(endpoint: str) -> tuple[bool, str]:
    """Ping a FlareSolverr endpoint with its lightweight sessions.list
    command. Returns (reachable, detail)."""
    payload = json.dumps({'cmd': 'sessions.list'}).encode()
    req = urllib.request.Request(endpoint, data=payload,
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.load(resp)
    except Exception as exc:
        return False, str(exc)
    if data.get('status') != 'ok':
        return False, data.get('message') or 'request failed'
    version = data.get('version')
    return True, f'v{version}' if version else 'reachable'


def _db_counts(path: str) -> str:
    """'N files, M scraped URLs' for an existing media index, best-effort."""
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        try:
            counts = []
            for table, label in (('media', 'files'), ('scraped', 'scraped URLs')):
                try:
                    n = conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                    counts.append(f'{n} {label}')
                except sqlite3.OperationalError:
                    pass
            return ', '.join(counts)
        finally:
            conn.close()
    except sqlite3.Error:
        return ''


def run_checks(flaresolverr: str | None = None) -> list[Check]:
    checks = []
    for name, cmd, required, needed_for, hint in TOOLS:
        version = tool_version(cmd)
        checks.append(Check('external tools', name, version is not None, required,
                            version or '', needed_for, hint))
    for module, dist, required, needed_for, hint in PACKAGES:
        version = package_version(module, dist)
        checks.append(Check('python packages', dist, version is not None, required,
                            version or '', needed_for, hint))
    if flaresolverr:
        ok, detail = check_flaresolverr(flaresolverr)
        checks.append(Check('services', 'FlareSolverr', ok, False,
                            f'{flaresolverr} ({detail})', FLARESOLVERR_HINT,
                            'check the endpoint URL and that the service is up'))
    else:
        checks.append(Check('services', 'FlareSolverr', None, False,
                            'not configured', FLARESOLVERR_HINT,
                            'set --flaresolverr or [scrape] flaresolverr in config.toml'))
    return checks


def cmd_doctor(args) -> None:
    print_box('coomplexer doctor')
    endpoint = args.flaresolverr or (
        load_config(args.config).get('scrape', {}).get('flaresolverr'))
    checks = run_checks(endpoint)

    section = None
    for c in checks:
        if c.section != section:
            section = c.section
            print(f'{YELLOW}{section}:{NC}')
        if c.ok:
            mark = f'{GREEN}OK     {NC}'
        elif c.ok is None:
            mark = f'{YELLOW}--     {NC}'
        else:
            mark = f'{RED}MISSING{NC}' if c.required else f'{YELLOW}missing{NC}'
        detail = f'  {c.detail}' if c.detail else ''
        print(f'  {mark} {c.name:<14}{detail}')
        print(f'          {c.needed_for}')
        if c.ok is False:
            print(f'          -> {c.hint}')

    print(f'{YELLOW}state:{NC}')
    config_note = 'found' if os.path.isfile(args.config) else \
        "not found (optional; 'coomplexer config --init' generates one)"
    print(f'  config:       {args.config} ({config_note})')
    if os.path.isfile(DB_PATH):
        counts = _db_counts(DB_PATH)
        print(f'  media index:  {DB_PATH} ({counts or "unreadable"})')
    else:
        print(f'  media index:  {DB_PATH} (not created yet)')
    print(f'  playlists:    {DEFAULT_PLAYLIST_DIR}')

    missing = [c.name for c in checks if c.failed]
    if missing:
        print(f'\n{RED}Missing required tools:{NC} {", ".join(missing)}')
        sys.exit(1)
    print(f'\n{GREEN}All required tools present.{NC}')
