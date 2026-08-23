"""grid - tile a grid of mpv players across a monitor (was gridshow.py),
plus the stop command that closes every running tile."""
from __future__ import annotations

import argparse
import configparser
import ctypes
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import db as media_db
from . import media
from . import playlists
from . import session
from .paths import CONF_PATH, DEFAULT_PLAYLIST_DIR, _user_dir
from .term import log
from .utils import (DEFAULT_FORMAT_SORT, DEFAULT_YTDL_FORMAT, cookies_option,
                    is_url, playlist_name)

# ----------------------------------------------------------------- layout


@dataclass
class Tile:
    x: int
    y: int
    w: int
    h: int

    @property
    def geometry(self) -> str:
        return f'{self.w}x{self.h}+{self.x}+{self.y}'

    @classmethod
    def parse(cls, geometry: str) -> Tile:
        """The inverse of .geometry, for rebuilding a tile from a manifest."""
        m = re.fullmatch(r'(\d+)x(\d+)\+(-?\d+)\+(-?\d+)', geometry.strip())
        if not m:
            raise ValueError(f'not a tile geometry: {geometry!r}')
        w, h, x, y = (int(g) for g in m.groups())
        return cls(x=x, y=y, w=w, h=h)


def parse_grid(spec: str):
    """'COLSxROWS' -> (cols, rows). A comma list ('3x1,2x2') -> a list of
    (cols, rows) layouts, one per monitor when -D names several."""
    if ',' in spec:
        return [parse_grid(part) for part in spec.split(',')]
    m = re.fullmatch(r'(\d+)x(\d+)', spec.lower())
    if not m or int(m.group(1)) * int(m.group(2)) == 0:
        raise argparse.ArgumentTypeError(f"grid must look like '2x2' or '3x1', got {spec!r}")
    return int(m.group(1)), int(m.group(2))


def parse_display(spec) -> list[int] | str:
    """A -D value -> monitor indices: '2' -> [2], '1,2' -> [1, 2],
    'all' -> 'all' (resolved against the live monitor list at launch)."""
    s = str(spec).strip().lower()
    if s == 'all':
        return 'all'
    try:
        indices = [int(part) for part in s.split(',')]
    except ValueError:
        indices = []
    if not indices or any(i < 1 for i in indices):
        raise argparse.ArgumentTypeError(
            f"display must be a 1-based monitor index, a comma list (1,2), "
            f"or 'all', got {spec!r}")
    return list(dict.fromkeys(indices))


def layout_list(grid) -> list[tuple[int, int]]:
    """Normalize a -g value: a single (cols, rows) or a per-monitor list."""
    return grid if isinstance(grid, list) else [grid]


def format_layouts(grids: list[tuple[int, int]]) -> str:
    return '+'.join(f'{c}x{r}' for c, r in grids)


def match_layouts(grids: list[tuple[int, int]], monitors: int) -> list[tuple[int, int]]:
    """One layout repeats on every monitor; several must pair 1:1 with -D."""
    if len(grids) == 1:
        return grids * monitors
    if len(grids) != monitors:
        sys.exit(f'{len(grids)} grid layouts for {monitors} monitor(s): '
                 f'give -g one layout, or exactly one per -D monitor.')
    return grids


@dataclass
class Area:
    """The rectangle of a monitor a wall may use: either the whole screen or
    the work area (what is left once the taskbar takes its strip)."""
    x: int
    y: int
    width: int
    height: int


def make_tiles(monitor, cols: int, rows: int) -> list[Tile]:
    tiles = []
    for r in range(rows):
        top = monitor.y + monitor.height * r // rows
        bottom = monitor.y + monitor.height * (r + 1) // rows
        for c in range(cols):
            left = monitor.x + monitor.width * c // cols
            right = monitor.x + monitor.width * (c + 1) // cols
            tiles.append(Tile(left, top, right - left, bottom - top))
    return tiles


def pick_monitors(display) -> list:
    """Resolve a -D value ('all', an index list, or a bare config.toml int --
    argparse only type-converts string defaults) to screeninfo monitors."""
    try:
        from screeninfo import get_monitors
    except ImportError:
        sys.exit("The 'grid' command needs the screeninfo package: pip install screeninfo")
    monitors = get_monitors()
    if not monitors:
        sys.exit('No monitors detected.')
    if isinstance(display, str):  # parse_display returned 'all'
        return monitors
    if isinstance(display, int):
        display = [display]
    picked = []
    for index in display:
        if not 1 <= index <= len(monitors):
            names = ', '.join(f'{i + 1}: {m.name} {m.width}x{m.height}'
                              for i, m in enumerate(monitors))
            sys.exit(f'Display {index} not found. Available -> {names}')
        picked.append(monitors[index - 1])
    return picked


def monitor_indices(picked) -> list[int]:
    """1-based indices of the picked monitors, the way -D names them.

    Recorded in the session so a listing can say which screen a wall is on
    without re-detecting monitors (which may have changed since it launched).
    """
    try:
        from screeninfo import get_monitors
        available = get_monitors()
    except Exception as exc:
        log.debug(f'Could not enumerate monitors for the session record: {exc}')
        return []
    indices = []
    for monitor in picked:
        for i, candidate in enumerate(available, 1):
            if (candidate.x, candidate.y, candidate.width, candidate.height) == \
                    (monitor.x, monitor.y, monitor.width, monitor.height):
                indices.append(i)
                break
    return indices


def format_displays(indices) -> str:
    """'display 1' / 'displays 1,2' / '' when nothing was recorded."""
    if not indices:
        return ''
    label = 'display' if len(indices) == 1 else 'displays'
    return f'{label} {",".join(str(i) for i in indices)}'


def format_display(display) -> str:
    """Inverse of parse_display: serialize a -D value (index list, 'all', or
    a bare config.toml int) back into a flag value for a grid subprocess."""
    if isinstance(display, str):
        return display
    if isinstance(display, int):
        return str(display)
    return ','.join(str(i) for i in display)


def display_tile(display) -> Tile:
    """Resolve a -D value to one monitor's full rect, for the commands that
    open a single mpv window (stack, scrape --play)."""
    monitors = pick_monitors(display)
    if len(monitors) > 1:
        sys.exit('This command opens a single window: give -D one monitor index.')
    m = monitors[0]
    return Tile(m.x, m.y, m.width, m.height)


# ------------------------------------------------- win32 window management

if sys.platform == 'win32':
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception as exc:
        # pre-8.1 Windows, or already set by the host process: tiles may be
        # placed against scaled coordinates, but nothing here is fatal
        log.debug(f'Could not set DPI awareness: {exc}', exc_info=True)

    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    # c_void_p, not a bare -1: these calls go through ctypes with no argtypes
    # declared, so a Python int is marshalled as a 32-bit C int. HWND is 64-bit
    # here, so a bare -1 arrives as 0x00000000FFFFFFFF instead of all-ones --
    # an invalid hWndInsertAfter, and every SetWindowPos below then failed with
    # ERROR_INVALID_WINDOW_HANDLE (1400) and moved nothing. SWP_NOZORDER does
    # not help: Windows validates the handle before honouring the flag.
    HWND_TOPMOST = ctypes.c_void_p(-1)
    GWL_STYLE, GWL_EXSTYLE = -16, -20
    WS_VISIBLE, WS_POPUP = 0x10000000, 0x80000000
    WS_DECOR = 0x00C00000 | 0x00040000 | 0x00020000 | 0x00010000 | 0x00080000
    WS_EX_DECOR = 0x00000001 | 0x00000200 | 0x00020000
    SWP_FLAGS = 0x0010 | 0x0040  # NOACTIVATE | SHOWWINDOW
    SWP_FRAMECHANGED = 0x0020
    DWMWA_EXTENDED_FRAME_BOUNDS = 9

    class RECT(ctypes.Structure):
        _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                    ('right', ctypes.c_long), ('bottom', ctypes.c_long)]

    class POINT(ctypes.Structure):
        _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [('cbSize', ctypes.c_ulong), ('rcMonitor', RECT),
                    ('rcWork', RECT), ('dwFlags', ctypes.c_ulong)]

    # ------------------------------------------------------------ taskbar

    SW_HIDE, SW_SHOW = 0, 5
    MONITOR_DEFAULTTONEAREST = 2
    # the primary taskbar, plus one per additional monitor when the taskbar is
    # shown on all displays
    TASKBAR_CLASSES = ('Shell_TrayWnd', 'Shell_SecondaryTrayWnd')

    def _taskbar_windows() -> list:
        handles = []
        for cls in TASKBAR_CLASSES:
            hwnd = user32.FindWindowExW(None, None, cls, None)
            while hwnd:
                handles.append(hwnd)
                hwnd = user32.FindWindowExW(None, hwnd, cls, None)
        return handles

    SPI_GETWORKAREA, SPI_SETWORKAREA = 0x0030, 0x002F
    SPIF_SENDCHANGE = 0x02

    def get_work_area() -> tuple[int, int, int, int] | None:
        """The primary monitor's work area as (left, top, right, bottom)."""
        r = RECT()
        if not user32.SystemParametersInfoW(SPI_GETWORKAREA, 0,
                                            ctypes.byref(r), 0):
            return None
        return (r.left, r.top, r.right, r.bottom)

    def set_work_area(rect: tuple[int, int, int, int] | None,
                      notify: bool = True) -> bool:
        """Claim (or give back) the strip the shell reserves on the primary
        monitor. Hiding the taskbar window is not enough on its own: Windows
        keeps the work area reserved regardless, and mpv clamps its window to
        it -- which left --hide-taskbar tiles shrunk to the old work area
        instead of filling the screen. Passing None asks Windows to
        recalculate from whatever appbars are actually there.

        `notify` broadcasts WM_SETTINGCHANGE. It must be OFF when claiming the
        strip: the taskbar answers that broadcast by re-registering its appbar
        and taking the space straight back (measured -- with the broadcast the
        work area stayed at the old height, without it the change sticks). It
        should be ON when giving the strip back, so everything else that
        arranges windows finds out.
        """
        flags = SPIF_SENDCHANGE if notify else 0
        if rect is None:
            ok = user32.SystemParametersInfoW(SPI_SETWORKAREA, 0, None, flags)
        else:
            r = RECT(*rect)
            ok = user32.SystemParametersInfoW(SPI_SETWORKAREA, 0,
                                              ctypes.byref(r), flags)
        if not ok:
            log.debug(f'SPI_SETWORKAREA({rect}) failed')
        return bool(ok)

    def set_taskbar_visible(visible: bool) -> int:
        """Show or hide every taskbar. Returns how many were changed.

        ShowWindow rather than the shell's auto-hide setting: auto-hide is a
        persistent user preference that also keeps the taskbar poking back in
        on mouse-over, which is exactly what ruins a wall along that edge.
        """
        count = 0
        for hwnd in _taskbar_windows():
            if bool(user32.IsWindowVisible(hwnd)) != visible:
                user32.ShowWindow(hwnd, SW_SHOW if visible else SW_HIDE)
                count += 1
        return count

    def monitor_work_area(monitor) -> Area | None:
        """The monitor rect minus whatever the shell reserves (taskbar,
        docked toolbars), or None if Windows won't say."""
        point = POINT(monitor.x + monitor.width // 2,
                      monitor.y + monitor.height // 2)
        handle = user32.MonitorFromPoint(point, MONITOR_DEFAULTTONEAREST)
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            log.debug(f'GetMonitorInfo failed for monitor at '
                      f'{monitor.x},{monitor.y}')
            return None
        r = info.rcWork
        return Area(r.left, r.top, r.right - r.left, r.bottom - r.top)

    def _find_window(pid: int, timeout: float = 8.0):
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        deadline = time.time() + timeout
        while time.time() < deadline:
            found = []

            def cb(hwnd, _, found=found):
                if not user32.IsWindowVisible(hwnd):
                    return True
                wpid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
                if wpid.value != pid:
                    return True
                r = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(r))
                if r.right > r.left and r.bottom > r.top:
                    found.append(hwnd)
                    return False
                return True

            user32.EnumWindows(proc_type(cb), 0)
            if found:
                return found[0]
            time.sleep(0.05)
        return None

    def _visible_rect(hwnd) -> RECT:
        r = RECT()
        ok = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS,
                                          ctypes.byref(r), ctypes.sizeof(r))
        if ok == 0 and r.right > r.left and r.bottom > r.top:
            return r
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        return r

    def pin_window(pid: int, tile: Tile) -> None:
        """Strip mpv's window decorations and nail it to the tile rect,
        correcting for the DWM invisible frame."""
        hwnd = _find_window(pid)
        if not hwnd:
            log.warning(f'No window found for mpv pid {pid}')
            return

        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        user32.SetWindowLongW(hwnd, GWL_STYLE, (style & ~WS_DECOR) | WS_POPUP | WS_VISIBLE)
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex & ~WS_EX_DECOR)

        user32.SetWindowPos(hwnd, HWND_TOPMOST, tile.x, tile.y, tile.w, tile.h,
                            SWP_FLAGS | SWP_FRAMECHANGED)
        for _ in range(3):
            time.sleep(0.04)
            vis = _visible_rect(hwnd)
            dx1, dy1 = tile.x - vis.left, tile.y - vis.top
            dx2, dy2 = (tile.x + tile.w) - vis.right, (tile.y + tile.h) - vis.bottom
            if dx1 == dy1 == dx2 == dy2 == 0:
                break
            outer = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(outer))
            user32.SetWindowPos(hwnd, HWND_TOPMOST,
                                outer.left + dx1, outer.top + dy1,
                                (outer.right - outer.left) + dx2 - dx1,
                                (outer.bottom - outer.top) + dy2 - dy1, SWP_FLAGS)
else:
    def pin_window(pid: int, tile: Tile) -> None:
        pass  # --geometry handles placement on non-Windows platforms

    def set_taskbar_visible(visible: bool) -> int:
        return 0        # the panel/dock is the window manager's business

    def monitor_work_area(monitor):
        return None     # screeninfo reports no work area off Windows

    def get_work_area():
        return None

    def set_work_area(rect, notify: bool = True) -> bool:
        return False


def tiling_area(monitor, taskbar_hidden: bool) -> Area:
    """The rect a monitor's tiles are dealt across.

    With the taskbar hidden the whole screen is usable. With it visible the
    tiles must be dealt across the *work area* instead: measuring against the
    full screen pushes the bottom row under the taskbar, which is what left
    the wall looking short a strip and the rows misaligned.
    """
    if not taskbar_hidden:
        area = monitor_work_area(monitor)
        if area and area.width > 0 and area.height > 0:
            return area
    return Area(monitor.x, monitor.y, monitor.width, monitor.height)


def hide_taskbar_for_wall(requested: bool, monitors=()) -> tuple[bool, list | None]:
    """Hide the taskbar if asked.

    Returns (hidden, saved_work_area). The saved work area goes into the
    session record so `stop` can hand the strip back exactly as it was.
    """
    if not requested:
        return False, None
    if sys.platform != 'win32':
        log.warning('--hide-taskbar is Windows-only; '
                    'use your desktop environment to hide the panel.')
        return False, None

    saved = get_work_area()
    set_taskbar_visible(False)
    # ...and take the reserved strip with it, or mpv still clamps to it
    full = _primary_full_rect(monitors)
    if full:
        set_work_area(full, notify=False)
    return True, list(saved) if saved else None


def _primary_full_rect(monitors) -> tuple[int, int, int, int] | None:
    """The whole rect of the monitor the taskbar's work area belongs to."""
    for m in monitors:
        if getattr(m, 'is_primary', False):
            return (m.x, m.y, m.x + m.width, m.y + m.height)
    for m in monitors:      # no primary flag: the one at the origin
        if m.x == 0 and m.y == 0:
            return (m.x, m.y, m.x + m.width, m.y + m.height)
    return None


def restore_work_area(saved) -> None:
    """Give the reserved strip back: the exact rect if we recorded one,
    otherwise let Windows recompute it from the live appbars."""
    set_work_area(tuple(saved) if saved else None)


# ----------------------------------------------------------------- launch

def build_mpv_command(playlist: str, tile: Tile, args, index: int,
                      session_id: str = '', ipc: str = '') -> list[str]:
    # the session token rides in the window title so a sweep can still find
    # tiles whose manifest was lost, and so one wall's stop spares the others
    session_suffix = f' [{session_id}]' if session_id else ''
    cmd = ['mpv']
    if playlist:
        cmd.append(f'--playlist={playlist}')
    else:
        # --empty: nothing to play, so mpv must be told to sit there instead
        # of exiting the moment it finds an exhausted playlist. The window is
        # a live drop target from the start (mpv's default --drag-and-drop=auto:
        # a plain drop replaces the tile's list, shift+drop appends).
        cmd.append('--idle=yes')
    cmd += [
        f'--geometry={tile.geometry}',
        f'--speed={args.speed}',
        f'--volume={args.volume}',
        f'--image-display-duration={args.duration}',
        '--no-border',
        # immediate: the window exists from startup, so pinning works even
        # while slow URLs resolve, and a tile whose entries all fail still
        # shows an mpv window instead of silently never appearing.
        '--force-window=immediate',
        '--keep-open=yes',
        # ignore watch_later state: a previously played entry would otherwise
        # resume paused at its saved (often final) position
        '--no-resume-playback',
        '--loop-file=no',
        '--loop-playlist=no' if args.no_loop else '--loop-playlist=inf',
        '--prefetch-playlist=yes',
        '--cache=yes', '--cache-secs=30',
        # cap URL tiles at 4K on the smaller dimension (works for portrait
        # and landscape); override via --mpv-arg=--ytdl-format=... plus
        # --mpv-arg=--ytdl-raw-options-append=format-sort=res
        f'--ytdl-format={DEFAULT_YTDL_FORMAT}',
        f'--ytdl-raw-options-append=format-sort={DEFAULT_FORMAT_SORT}',
        '--hwdec=auto-safe',
        '--hidpi-window-scale=no', '--window-scale=1',
        '--osd-playing-msg=',
        '--script-opts=autoload-disabled=yes,modernz-osc_on_start=no',
        f'--title=coomplexer grid {index}{session_suffix}',
    ]
    if ipc:
        # the control channel for 'coomplexer ctl' (pause/next/speed/volume)
        cmd.append(f'--input-ipc-server={ipc}')
    if not args.fit:
        cmd += ['--no-keepaspect-window', '--panscan=1.0']
    if args.cookies:
        # forwarded to yt-dlp by mpv's ytdl hook when a tile plays URLs
        key, value = cookies_option(args.cookies)
        cmd.append(f'--ytdl-raw-options-append={key}={value}')
    if args.log:
        log_dir = os.path.join(_user_dir(), 'logs')
        os.makedirs(log_dir, exist_ok=True)
        cmd.append(f'--log-file={os.path.join(log_dir, f"grid_{index}.log")}')
    cmd += args.mpv_arg or []
    return cmd


def tile_entries(files: list[str], count: int, index: int,
                 split: bool = True, shuffle: bool = True) -> list[str]:
    """What one tile plays.

    Dealing round-robin (the default) gives each tile its own slice, so the
    wall never shows the same file twice. --no-split hands every tile the
    whole list instead: the tiles draw from the same pool, reshuffled per
    tile so they don't run in lockstep -- unless --no-shuffle asked for a
    fixed order, where every tile mirrors the same sequence.
    """
    if split:
        return files[index::count]
    entries = list(files)
    if shuffle:
        random.shuffle(entries)
    return entries


def _session_tmp_dir() -> str:
    """Per-launch playlist dir under a common root; prune week-old sessions
    (their mpv players are long gone) so %TEMP% doesn't accumulate forever."""
    root = os.path.join(tempfile.gettempdir(), 'coomplexer')
    os.makedirs(root, exist_ok=True)
    cutoff = time.time() - 7 * 86400
    # close the scandir handle before touching the tree: on Windows an open
    # directory handle can block the rmtree of that same root
    with os.scandir(root) as entries:
        stale = []
        for entry in entries:
            try:
                if entry.is_dir() and entry.stat().st_mtime < cutoff:
                    stale.append(entry.path)
            except OSError:
                pass
    for path in stale:
        shutil.rmtree(path, ignore_errors=True)
    return tempfile.mkdtemp(prefix='tiles_', dir=root)


def launch_grid(files: list[str], args) -> None:
    monitors = pick_monitors(args.display)
    grids = match_layouts(layout_list(args.grid), len(monitors))
    # hide first, then measure: the work area changes the moment it goes
    taskbar_hidden, saved_work_area = hide_taskbar_for_wall(
        getattr(args, 'hide_taskbar', False), monitors)
    tiles = [tile for monitor, (cols, rows) in zip(monitors, grids, strict=True)
             for tile in make_tiles(tiling_area(monitor, taskbar_hidden),
                                    cols, rows)]
    # --tiles keeps the layout's cell size but opens fewer windows, so a
    # single window can still have a 3x1 tile's portrait shape.
    if getattr(args, 'tiles', None):
        tiles = tiles[:max(1, args.tiles)]
    # --empty: no files at all, so every tile opens as an idle mpv window
    empty = not files
    split = not getattr(args, 'no_split', False)
    # a round-robin deal would leave the extra tiles empty; when every tile
    # gets the whole list, two files can still fill a 3x2 wall
    if split and not empty and len(files) < len(tiles):
        tiles = tiles[:len(files)]

    tmp_dir = _session_tmp_dir()
    session_id = session.new_session_id()
    session.prune()
    procs = []
    records = []
    # Simultaneous URL tiles hammer remote APIs (redgifs answers a burst of
    # metadata requests with bogus 410s), so space the launches out a little.
    stagger = 1.0 if any(is_url(f) for f in files) else 0.0
    where = ', '.join(f'{m.name} {m.width}x{m.height}' for m in monitors)
    dealt = ('with nothing loaded -- drop files onto a tile to play them'
             if empty else f'with {len(files)} files' if split
             else f'each playing all {len(files)} files')
    log.info(f'Launching {len(tiles)} mpv tiles ({format_layouts(grids)}) '
             f'{dealt} on {where}')

    for i, tile in enumerate(tiles):
        playlist = ''
        if not empty:
            playlist = os.path.join(tmp_dir, f'tile_{i}.m3u')
            with open(playlist, 'w', encoding='utf-8') as f:
                f.write('#EXTM3U\n')
                for item in tile_entries(files, len(tiles), i, split,
                                         not getattr(args, 'no_shuffle', False)):
                    f.write(item + '\n')
        if stagger and i:
            time.sleep(stagger)
        ipc = session.ipc_path(session_id, i)
        try:
            # stdout too: several tiles writing mpv's status line into the
            # shared terminal interleaves with coomplexer's own output
            proc = subprocess.Popen(
                build_mpv_command(playlist, tile, args, i, session_id, ipc),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            sys.exit("mpv not found on PATH. Install it or add it to PATH.")
        procs.append((proc, tile))
        # 'geom' is where this tile sits *now*, not where it launched: it is
        # rewritten whenever `ctl swap/rotate/promote` moves the window, so the
        # arrangement survives for the next command.
        records.append({'index': i, 'pid': proc.pid, 'ipc': ipc,
                        'playlist': playlist, 'geom': tile.geometry})

    session.save(session_id, records,
                 {'name': (getattr(args, 'name', None) or '').strip(),
                  'layout': format_layouts(grids), 'files': len(files),
                  'empty': empty,
                  'monitors': where, 'displays': monitor_indices(monitors),
                  'taskbar_hidden': taskbar_hidden,
                  'work_area': saved_work_area})
    label = (getattr(args, 'name', None) or '').strip()
    handle = f'{label!r} ({session_id})' if label else session_id
    log.info(f'Session {handle} (control it with: coomplexer ctl ...)')

    with ThreadPoolExecutor(max_workers=len(procs)) as pool:
        for proc, tile in procs:
            pool.submit(pin_window, proc.pid, tile)


def load_profile(name: str) -> dict:
    """Map a legacy ss.conf profile section onto grid CLI defaults."""
    config = configparser.ConfigParser()
    config.read(CONF_PATH)
    if name not in config:
        sys.exit(f"Profile '{name}' not found: no [profiles.{name}] in config.toml "
                 f"and no [{name}] section in {CONF_PATH}")
    section = config[name]
    defaults: dict = {}
    if 'mode' in section:
        defaults['grid'] = parse_grid(section['mode'])
    for key, getter in (('speed', section.getfloat), ('volume', section.getint),
                        ('display', section.getint), ('duration', section.getint)):
        if key in section:
            defaults[key] = getter(key)
    if 'type' in section:
        defaults['type'] = section['type']
    if 'portrait' in section and section.getboolean('portrait'):
        defaults['portrait'] = True
    if 'recursive' in section and section.getboolean('recursive'):
        defaults['recursive'] = True
    return defaults


def empty_wall(args) -> bool:
    """Whether this launch opens idle tiles instead of playing anything.

    Either asked for outright with --empty, or implied by giving grid no input
    at all -- the case that used to be a usage error.
    """
    if getattr(args, 'empty', False):
        return True
    return not (args.paths or getattr(args, 'append', None)
                or getattr(args, 'recent', None) is not None)


def cmd_grid(args) -> None:
    started = time.time()

    if empty_wall(args):
        # nothing to gather, filter, save or list: the tiles come up idle and
        # the user drops files onto them
        launch_grid([], args)
        log.info(f'Ready in {time.time() - started:.1f}s')
        return

    paths = args.paths + (getattr(args, 'append', None) or [])
    recent = getattr(args, 'recent', None)
    if recent is not None:
        entry = playlists.most_recent(pattern=recent or None)
        if not entry:
            where = f' matching {recent!r}' if recent else ''
            sys.exit(f'No saved playlist{where} to open. '
                     f"'coomplexer playlists' lists what there is.")
        log.info(f'Using {entry.name}')
        paths = [entry.path] + paths
    files = media.gather_inputs(paths, args.type, args.recursive)
    if not files:
        sys.exit('No media found in the given paths.')
    log.info(f'Found {len(files)} files')

    if getattr(args, 'size', None):
        # before the orientation filter: a stat is cheaper than a probe, and
        # every file it drops is one the probe never has to open
        files = media.filter_min_size(files, args.size)
        log.info(f'{len(files)} are {args.size:g} MB or larger')
        if not files:
            sys.exit(f'No files of at least {args.size:g} MB. '
                     f"'coomplexer grid PATH -n' lists what is there.")

    if args.portrait or args.landscape:
        # only local files are probed: opening a remote URL to measure it costs
        # a network round trip each (ffprobe waits up to 30s) and caches a
        # useless mtime=0 row that re-probes on every later run. URLs pass
        # through unfiltered, as they do for scrape -a.
        local = [f for f in files if not is_url(f)]
        keep = set(media_db.filter_orientation(local, want_portrait=args.portrait,
                                               db_path=args.db))
        files = [f for f in files if f in keep or is_url(f)]
        log.info(f'{len(files)} match orientation filter')
        if not files:
            sys.exit('No files left after orientation filter.')
    elif args.index:
        # keep the master media index fresh: every scanned local file goes in
        local = [f for f in files if not is_url(f)]
        if local:
            media_db.index_files(local, db_path=args.db)

    if not args.no_shuffle:
        random.shuffle(files)
    if args.limit:
        files = files[:args.limit]

    if args.save is not None:
        out = args.save
        if not out:  # bare -o: auto-name into the playlists dir
            tags = [os.path.splitext(os.path.basename(os.path.normpath(p)))[0]
                    for p in paths[:2]]
            tags.append(args.type)
            if getattr(args, 'size', None):
                tags.append(f'{args.size:g}mb')
            if args.portrait:
                tags.append('portrait')
            elif args.landscape:
                tags.append('landscape')
            os.makedirs(DEFAULT_PLAYLIST_DIR, exist_ok=True)
            out = os.path.join(DEFAULT_PLAYLIST_DIR,
                               playlist_name('grid', tags, len(files)))
        with open(out, 'w', encoding='utf-8', newline='\n') as f:
            f.write('#EXTM3U\n')
            f.writelines(item + '\n' for item in files)
        log.info(f'Playlist saved to {out}')

    if args.dry_run:
        print('\n'.join(files))
        share = ', whole list in every tile' if args.no_split else ''
        floor = f', at least {args.size:g} MB' if getattr(args, 'size', None) else ''
        print(f'\n{len(files)} files, grid {format_layouts(layout_list(args.grid))}, '
              f'speed {args.speed}, volume {args.volume}{floor}{share}')
        return

    launch_grid(files, args)
    log.info(f'Ready in {time.time() - started:.1f}s')


def describe_session(data: dict) -> str:
    """One-line summary of a recorded wall, for stop/ctl/--list output."""
    live = sum(1 for t in data.get('tiles', []) if session.pid_alive(t.get('pid')))
    total = len(data.get('tiles', []))
    when = time.strftime('%H:%M', time.localtime(data.get('created', 0)))
    bits = [f"{data['id']}", f'{live}/{total} tiles', f'started {when}']
    if data.get('layout'):
        bits.append(str(data['layout']))
    if data.get('files'):
        bits.append(f"{data['files']} file{'s' if data['files'] != 1 else ''}")
    where = format_displays(data.get('displays'))
    if where:
        bits.append(where)
    return '  '.join(bits)


def format_groups(buckets: dict[str, list[dict]]) -> list[str]:
    """The grouped wall listing shared by `stop --list` and `ctl list`."""
    lines = []
    for name, walls in buckets.items():
        tiles = sum(len(w.get('tiles', [])) for w in walls)
        displays = sorted({d for w in walls for d in (w.get('displays') or [])})
        header = name or '(unnamed)'
        summary = [f'{len(walls)} wall{"s" if len(walls) != 1 else ""}',
                   f'{tiles} tile{"s" if tiles != 1 else ""}']
        where = format_displays(displays)
        if where:
            summary.insert(0, where)
        lines.append(f'  {header:<16}  {"  ".join(summary)}')
        for wall in walls:
            lines.append(f'      {describe_session(wall)}')
    return lines


def print_wall_listing() -> bool:
    """Print every running wall, grouped by name. False if none are."""
    buckets = session.groups()
    if not buckets:
        print('No grid sessions are running.')
        return False
    print('Running walls (newest first):')
    for line in format_groups(buckets):
        print(line)
    return True


def resolve_targets(args) -> list[dict]:
    """Which walls a stop/ctl command applies to.

    --all is every live wall; -S is a group name, a session id or an id
    prefix (so a name can address several walls at once); with neither, the
    most recently launched wall.
    """
    if getattr(args, 'all', False):
        return session.live_sessions()
    selector = getattr(args, 'session', None)
    if selector:
        found = session.resolve(selector)
        if not found:
            sys.exit(f"No running wall matches {selector!r}. "
                     f"'coomplexer ctl list' shows what is running.")
        return found
    latest = session.latest_live()
    return [latest] if latest else []


def _sweep_all_tiles() -> int:
    """Kill every coomplexer tile on the machine by its window-title marker,
    whatever session it belongs to. The backstop for tiles whose manifest was
    lost, and what --all does. Returns the count where the platform reports it."""
    if sys.platform == 'win32':
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='mpv.exe'\" | "
              # 'coomplexer ' with the trailing space: grid tiles and stack
              # windows both carry it, and nothing else does
              "Where-Object { $_.CommandLine -like '*--title=coomplexer *' } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
              "-ErrorAction SilentlyContinue; $_.ProcessId }")
        try:
            result = subprocess.run(['powershell', '-NoProfile', '-Command', ps],
                                    capture_output=True, encoding='utf-8',
                                    errors='replace')
        except FileNotFoundError:
            sys.exit('powershell not found on PATH: cannot look for grid tiles.')
        return len(result.stdout.split())
    try:
        result = subprocess.run(['pkill', '-f', r'mpv .*--title=coomplexer '],
                                capture_output=True, encoding='utf-8',
                                errors='replace')
    except FileNotFoundError:
        sys.exit('pkill not found on PATH: install procps to use stop.')
    return -1 if result.returncode == 0 else 0    # pkill reports no count


def restore_taskbar_if_unused(saved_work_area=None) -> None:
    """Put the taskbar back once no remaining wall wants it hidden. A wall
    outlives the command that launched it, so hiding cannot be undone when
    grid exits -- stop owns the other half of that bargain."""
    if any(s.get('taskbar_hidden') for s in session.live_sessions()):
        return
    restored = set_taskbar_visible(True)
    restore_work_area(saved_work_area)
    if restored:
        log.info('Taskbar restored.')


def _stop_session(data: dict) -> int:
    """Close one wall's tiles. Asks mpv to quit over IPC first so it exits
    cleanly, then kills whatever ignored it."""
    closed = 0
    for tile in data.get('tiles', []):
        pid = tile.get('pid')
        if not session.pid_alive(pid):
            continue
        if tile.get('ipc'):
            session.send(tile['ipc'], ['quit'])
        for _ in range(10):                 # ~1s for a clean exit
            if not session.pid_alive(pid):
                break
            time.sleep(0.1)
        if session.pid_alive(pid):
            _kill_pid(pid)
        closed += 1
    session.remove(data['id'])
    return closed


def _kill_pid(pid: int) -> None:
    try:
        if sys.platform == 'win32':
            subprocess.run(['taskkill', '/F', '/PID', str(pid)],
                           capture_output=True, encoding='utf-8', errors='replace')
        else:
            os.kill(pid, 9)
    except (OSError, FileNotFoundError) as exc:
        log.debug(f'Could not kill pid {pid}: {exc}')


def close_walls(targets: list[dict]) -> int:
    """Close every wall in `targets` and hand back the taskbar if the last
    wall that hid it is going away. Returns the number of tiles closed."""
    closed = 0
    saved = next((t.get('work_area') for t in targets if t.get('work_area')), None)
    wanted_taskbar = any(t.get('taskbar_hidden') for t in targets)
    for data in targets:
        closed += _stop_session(data)
    if wanted_taskbar:
        restore_taskbar_if_unused(saved)
    return closed


def report_closed(targets: list[dict], closed: int) -> None:
    what = (f'session {targets[0]["id"]}' if len(targets) == 1
            else f'{len(targets)} walls')
    name = session.group_of(targets[0]) if targets else ''
    if name and len(targets) > 1:
        what = f"group {name!r} ({len(targets)} walls)"
    others = len(session.live_sessions())
    note = f' ({others} other wall(s) still running)' if others else ''
    print(f'Closed {closed} tile(s) of {what}{note}.' if closed
          else f'{what.capitalize()} was already closed.')


def cmd_stop(args) -> None:
    """Close mpv tiles. By default only the most recently launched wall, so a
    second wall on another monitor is not collateral damage. -S takes a group
    name as well as a session id, which closes every wall in that group at
    once; --all sweeps every coomplexer tile on the machine."""
    if getattr(args, 'list', False):
        print_wall_listing()
        return

    if getattr(args, 'all', False):
        saved = next((s.get('work_area') for s in session.live_sessions()
                      if s.get('work_area')), None)
        for data in session.live_sessions():
            session.remove(data['id'])
        killed = _sweep_all_tiles()
        # --all is also the escape hatch for a taskbar left hidden by a wall
        # that was closed some other way, so restore unconditionally
        restored = set_taskbar_visible(True)
        restore_work_area(saved)
        if restored:
            log.info('Taskbar restored.')
        if killed < 0:
            print('Grid tiles closed.')
        else:
            print(f'Closed {killed} grid tile(s).' if killed
                  else 'No grid tiles were running.')
        return

    targets = resolve_targets(args)
    if not targets:
        # nothing recorded: fall back to the sweep rather than claim success,
        # since a wall from an older version carries no manifest
        killed = _sweep_all_tiles()
        if killed > 0:
            print(f'Closed {killed} untracked grid tile(s).')
        else:
            print('No grid tiles were running.')
        return

    report_closed(targets, close_walls(targets))


# --------------------------------------------------------------- grid ctl

# What each action sends to mpv over its IPC socket. A value-taking action
# gets the parsed VALUE appended.
CTL_COMMANDS = {
    'pause': ['set_property', 'pause', True],
    'resume': ['set_property', 'pause', False],
    'toggle': ['cycle', 'pause'],
    'next': ['playlist-next', 'force'],
    'prev': ['playlist-prev', 'force'],
    'speed': ['set_property', 'speed'],
    'volume': ['set_property', 'volume'],
    'mute': ['set_property', 'mute', True],
    'unmute': ['set_property', 'mute', False],
}
CTL_NEEDS_VALUE = {'speed', 'volume'}
# Rearranging moves *windows*, not content, so it never touches mpv: the tiles
# keep playing untouched while their frames trade places.
LAYOUT_ACTIONS = ('swap', 'rotate', 'promote')
DIRECTIONS = ('left', 'right', 'up', 'down')
# `list` and `stop` are handled by cmd_ctl itself rather than sent to mpv
CTL_ACTIONS = sorted({*CTL_COMMANDS, *LAYOUT_ACTIONS, 'list', 'stop'})


def build_ctl_command(action: str, value: str | None) -> list:
    """The mpv IPC command for one ctl action, with its value coerced."""
    command = list(CTL_COMMANDS[action])
    if action in CTL_NEEDS_VALUE:
        if value is None:
            sys.exit(f'{action} needs a value, e.g. coomplexer ctl {action} '
                     f'{"1.5" if action == "speed" else "50"}')
        try:
            command.append(float(value) if action == 'speed' else int(value))
        except ValueError:
            sys.exit(f'{action} takes a number, got {value!r}')
    elif value is not None:
        sys.exit(f'{action} takes no value (got {value!r}).')
    return command


# ------------------------------------------------------- rearranging tiles


def live_tiles(data: dict) -> list[tuple[dict, Tile]]:
    """(record, Tile) for every tile of a wall that is still running and has a
    rect recorded. Walls launched before geometry was persisted yield none."""
    pairs = []
    for record in data.get('tiles', []):
        if not record.get('geom') or not session.pid_alive(record.get('pid')):
            continue
        try:
            pairs.append((record, Tile.parse(record['geom'])))
        except ValueError:
            log.debug(f"Tile {record.get('index')} has an unparseable geom "
                      f"{record.get('geom')!r}")
    return pairs


def visual_order(pairs: list[tuple[dict, Tile]]) -> list[tuple[dict, Tile]]:
    """Tiles in reading order: top row left-to-right, then the next row."""
    return sorted(pairs, key=lambda pair: (pair[1].y, pair[1].x))


def neighbour(pairs: list[tuple[dict, Tile]], index: int,
              direction: str) -> int | None:
    """The tile index visually adjacent to `index`, or None at the edge.

    'Adjacent' means nearest along the requested axis among the tiles that
    overlap this one on the other axis -- so 'left' in a 3x2 wall finds the
    tile beside it in its own row, never the one diagonally above.
    """
    mine = next((tile for record, tile in pairs
                 if record['index'] == index), None)
    if mine is None:
        return None
    horizontal = direction in ('left', 'right')
    towards_origin = direction in ('left', 'up')
    best, best_distance = None, None
    for record, tile in pairs:
        if record['index'] == index:
            continue
        if horizontal:
            if not (mine.y < tile.y + tile.h and tile.y < mine.y + mine.h):
                continue                       # not in the same row band
            delta = tile.x - mine.x
        else:
            if not (mine.x < tile.x + tile.w and tile.x < mine.x + mine.w):
                continue                       # not in the same column band
            delta = tile.y - mine.y
        if (delta >= 0) if towards_origin else (delta <= 0):
            continue                           # wrong side
        distance = abs(delta)
        if best_distance is None or distance < best_distance:
            best, best_distance = record['index'], distance
    return best


def apply_arrangement(data: dict, assignment: dict[int, str]) -> int:
    """Move each named tile to its new rect and persist the result.

    `assignment` maps a tile index to the geometry it should now occupy.
    Tiles already in the right place are skipped, so a no-op costs nothing.
    """
    by_index = {record['index']: record for record in data.get('tiles', [])}
    moves = [(by_index[index], geom) for index, geom in assignment.items()
             if index in by_index and by_index[index].get('geom') != geom]
    if not moves:
        return 0
    with ThreadPoolExecutor(max_workers=len(moves)) as pool:
        for record, geom in moves:
            pool.submit(pin_window, record['pid'], Tile.parse(geom))
    for record, geom in moves:
        record['geom'] = geom
    # keep 'created': it orders the session list and gates pruning, and
    # rearranging a wall does not make it a newer wall
    meta = {k: v for k, v in data.items() if k not in ('id', 'tiles')}
    session.save(data['id'], data['tiles'], meta)
    return len(moves)


def _tile_index(value: str | None, pairs: list[tuple[dict, Tile]],
                what: str) -> int:
    """Parse a tile index from the command line and check it is on this wall."""
    if value is None:
        sys.exit(f'{what} needs a tile index, e.g. coomplexer ctl swap 1 2')
    try:
        index = int(value)
    except ValueError:
        sys.exit(f'{what} takes a tile index (a number), got {value!r}')
    known = sorted(record['index'] for record, _ in pairs)
    if index not in known:
        sys.exit(f'No live tile {index} on this wall. Tiles are '
                 f'{", ".join(str(i) for i in known)} -- the number in each '
                 f"window's title.")
    return index


def plan_arrangement(args, pairs: list[tuple[dict, Tile]]) -> dict[int, str]:
    """What each tile's rect should become, for one wall."""
    order = visual_order(pairs)
    slots = [tile.geometry for _, tile in order]
    indices = [record['index'] for record, _ in order]

    if args.action == 'rotate':
        try:
            step = int(args.value) if args.value is not None else 1
        except ValueError:
            sys.exit(f'rotate takes a number of places, got {args.value!r}')
        if args.value2 is not None:
            sys.exit(f'rotate takes one value (got {args.value2!r})')
        count = len(slots)
        # the tile `step` places further along takes this slot, so a positive
        # step shifts the wall towards its start
        return {indices[(i + step) % count]: slots[i] for i in range(count)}

    if args.action == 'promote':
        if args.value2 is not None:
            sys.exit(f'promote takes one tile index (got {args.value2!r})')
        first = _tile_index(args.value, pairs, 'promote')
        second = indices[0]
    else:                                       # swap
        first = _tile_index(args.value, pairs, 'swap')
        if args.value2 is None:
            sys.exit('swap needs a second tile index or a direction, e.g. '
                     "'coomplexer ctl swap 1 2' or 'coomplexer ctl swap 2 left'")
        if args.value2.lower() in DIRECTIONS:
            found = neighbour(pairs, first, args.value2.lower())
            if found is None:
                sys.exit(f'Tile {first} has no neighbour to the '
                         f'{args.value2.lower()}.')
            second = found
        else:
            second = _tile_index(args.value2, pairs, 'swap')

    if first == second:
        return {}
    geoms = {record['index']: tile.geometry for record, tile in pairs}
    return {first: geoms[second], second: geoms[first]}


def cmd_layout(args, targets: list[dict]) -> None:
    """swap / rotate / promote: rearrange a wall without disturbing playback."""
    if sys.platform != 'win32':
        sys.exit('Rearranging tiles is Windows-only; on other platforms the '
                 'window manager owns tile placement.')
    moved = walls = 0
    for data in targets:
        pairs = live_tiles(data)
        if not pairs:
            log.warning(f"Session {data['id']} has no tile geometry recorded "
                        f'(it predates this feature) -- relaunch it to '
                        f'rearrange it.')
            continue
        count = apply_arrangement(data, plan_arrangement(args, pairs))
        if count:
            walls += 1
            moved += count
    if not moved:
        print('Nothing moved.')
        return
    where = f'{walls} walls' if walls > 1 else f'session {targets[0]["id"]}'
    print(f'{args.action} -> moved {moved} tile(s) of {where}')


def cmd_ctl(args) -> None:
    """Control running walls over mpv's IPC channel.

    `list` shows what is running, grouped by name. `stop` closes the targeted
    walls. Everything else is an mpv command broadcast to every tile of every
    targeted wall, so naming a group acts on all of its walls at once.
    """
    if args.action == 'list':
        if not print_wall_listing():
            return
        hint = next(iter(session.groups()), None) or '<id>'
        print(f'\nControl one with: coomplexer ctl pause -S {hint}')
        return

    targets = resolve_targets(args)
    if not targets:
        sys.exit('No grid session is running. Walls launched before 1.9 have '
                 'no control channel; relaunch to control them.')

    if args.action == 'stop':
        report_closed(targets, close_walls(targets))
        return

    if args.action in LAYOUT_ACTIONS:
        cmd_layout(args, targets)
        return

    if getattr(args, 'value2', None) is not None:
        sys.exit(f'{args.action} takes at most one value '
                 f'(got {args.value2!r}).')
    command = build_ctl_command(args.action, args.value)
    reached = total = 0
    for data in targets:
        got, count = session.broadcast(data, command)
        reached += got
        total += count
    if not reached:
        sys.exit(f'None of the {total} targeted tile(s) answered. '
                 f'The wall may have been closed.')

    where = f'{reached}/{total} tiles' if reached != total else f'all {total} tiles'
    if len(targets) == 1:
        scope = f'session {targets[0]["id"]}'
    else:
        name = session.group_of(targets[0])
        scope = (f'group {name!r} ({len(targets)} walls)' if name
                 else f'{len(targets)} walls')
    value = f' {args.value}' if args.value else ''
    print(f'{args.action}{value} -> {where} of {scope}')
