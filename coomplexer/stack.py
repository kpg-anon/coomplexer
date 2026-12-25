"""stack - stack videos into one mpv window, in a row or a column (was ts.py).

The window is launched detached and recorded as a one-tile session, so it
behaves like a grid wall: the prompt returns immediately, and `coomplexer
ctl` and `coomplexer stop` can drive or close it.
"""
from __future__ import annotations

import os
import subprocess
import sys

from . import grid, media, session
from .paths import PACKAGE_DIR, _user_dir
from .term import log
from .utils import DEFAULT_FORMAT_SORT, DEFAULT_YTDL_FORMAT, cookies_option, is_url

# holds a URL's load until yt-dlp says its media URLs are valid
YTDL_WAIT_SCRIPT = os.path.join(PACKAGE_DIR, 'ytdl_wait.lua')


def stack_reference_size(path: str, rot: int | None, vertical: bool = False) -> int:
    """The first pane's display size on the axis the other panes must match.

    A row is normalized on height and a column on width, because that is the
    axis each stack filter insists on. Rotation is applied first: transpose
    swaps the two axes, so a portrait source feeding a rotated row contributes
    its *width* as the shared height.
    """
    width, height = media.probe_dimensions(path)
    if not width or not height:
        return 0
    if rot:
        width, height = height, width
    return width if vertical else height


def zoom_filter(zoom: float | None) -> str:
    """A centred crop that magnifies the source by `zoom`, or '' for no zoom.

    ffmpeg's crop centres itself when x/y are omitted (x=(iw-ow)/2), so
    dividing both axes by the same factor tightens the framing about the
    middle of the frame. Keeping the divisor equal on both axes preserves the
    aspect ratio, which is what lets the caller scale the pane straight back
    to its original size -- the zoom changes what is in the pane, never the
    shape of the pane or the layout of the row.
    """
    if not zoom or zoom == 1:
        return ''
    # :g so 1.2 stays '1.2' instead of a float-repr tail like 1.2000000000000002
    return f'crop=iw/{zoom:g}:ih/{zoom:g}'


def build_stack_lavfi(rot: int | None, target: int,
                      audio_panes: list[int] | None = None,
                      zoom: float | None = None,
                      vertical: bool = False) -> str:
    """Build a 3-pane stack graph with every video normalized to one size.

    `target` is the shared pane height for a row and the shared pane width for
    a column: hstack requires every input to be the same height and vstack the
    same width, and either one refuses the whole graph when a pane differs.
    The other axis is scaled to -2 so it follows the source aspect and lands
    on an even number of pixels, which yuv420p's half-resolution chroma needs.

    `audio_panes` lists the 1-based panes that actually have an audio stream;
    only those are mixed. Referencing [aidN] for a silent pane leaves the pad
    unconnected, which mpv rejects outright ('Pad aid3 is not connected to
    anything' -> the file never plays). None means all three, unchanged.
    """
    if audio_panes is None:
        audio_panes = [1, 2, 3]
    crop = zoom_filter(zoom)
    scale = f'scale={target}:-2' if vertical else f'scale=-2:{target}'
    stack_filter = 'vstack' if vertical else 'hstack'
    chains = []
    labels = []
    for idx in (1, 2, 3):
        filters = []
        if rot:
            filters.append(f'transpose={rot}')
        if crop:
            # crop first, then scale back up to the shared pane size: the
            # stack keeps its geometry and only the framing tightens
            filters.append(crop)
        filters.extend((scale, 'setsar=1'))
        label = f'[v{idx}]'
        chains.append(f'[vid{idx}]{",".join(filters)}{label}')
        labels.append(label)
    graph = f'{";".join(chains)};{"".join(labels)}{stack_filter}=inputs=3[vo]'

    pads = ''.join(f'[aid{i}]' for i in audio_panes)
    if len(audio_panes) > 1:
        graph += f';{pads}amix=inputs={len(audio_panes)}[ao]'
    elif audio_panes:
        graph += f';{pads}anull[ao]'
    # no audio anywhere: emit no [ao] at all and let mpv play video only
    return graph


def cmd_stack(args) -> None:
    inputs = args.inputs
    rot = args.rotate  # None, 1 (90 deg) or 3 (270 deg)
    vertical = getattr(args, 'vertical', False)
    display = getattr(args, 'display', None)
    tile = grid.display_tile(display) if display is not None else None
    # one window, so one tile: index 0 of a session recorded like a wall's
    session_id = session.new_session_id()
    ipc = session.ipc_path(session_id, 0)

    if is_url(inputs[0]):
        if len(inputs) > 1:
            sys.exit('URL mode takes a single input (it is split into 3 copies).')
        # Hand mpv the page URL and let its ytdl hook resolve it: the hook
        # forwards the HTTP headers yt-dlp reports, which googlevideo demands
        # -- bare 'yt-dlp -g' URLs come back 403 without them.
        prefix = f'transpose={rot},' if rot else ''
        # all three panes are copies of one source, so the zoom crop goes in
        # once ahead of the split. Nothing rescales it back up: the smaller
        # stack output is stretched to the window by mpv's own scaler, which
        # reads as the same centred zoom for less filter work. Copies of one
        # source already share both axes, so neither stack direction needs the
        # per-pane scale the local branch builds.
        crop = zoom_filter(getattr(args, 'zoom', None))
        stack_filter = 'vstack' if vertical else 'hstack'
        graph = (f'{crop + "," if crop else ""}'
                 f'split=3[a][b:lit][c];[a][b:lit][c]{stack_filter}=inputs=3')
        vf = f'{prefix}lavfi=[{graph}]'
        cmd = ['mpv', f'--speed={args.speed}', '--loop=inf',
               # ignore watch_later state: a previously watched video would
               # otherwise resume paused at its saved (often final) position
               '--no-resume-playback',
               f'--script={YTDL_WAIT_SCRIPT}',
               f'--ytdl-format={args.format}', inputs[0], f'--vf={vf}']
        if args.format == DEFAULT_YTDL_FORMAT:
            # the 4K cap rides on the default only: an explicit -f gets
            # exactly what it asked for, 8K included
            cmd.append(f'--ytdl-raw-options-append=format-sort={DEFAULT_FORMAT_SORT}')
        if args.cookies:
            key, value = cookies_option(args.cookies)
            cmd.append(f'--ytdl-raw-options-append={key}={value}')
    else:
        if len(inputs) not in (1, 3):
            sys.exit('Local mode takes exactly 1 input (tripled) or 3 inputs.')
        # 3 video slots total: the main input plus 2 external files (a single
        # input is duplicated), stacked with mixed audio.
        externals = inputs[1:] if len(inputs) == 3 else [inputs[0], inputs[0]]
        target = stack_reference_size(inputs[0], rot, vertical)
        if not target:
            axis = 'width' if vertical else 'height'
            sys.exit(f'Could not determine the first video {axis} for stack scaling. '
                     'Install ffprobe or PyAV, or use a readable local video.')
        panes = [inputs[0], *externals]
        audio_panes = [i for i, path in enumerate(panes, 1) if media.has_audio(path)]
        if not audio_panes:
            log.info('No audio streams found in the inputs; stacking video only.')
        lavfi = build_stack_lavfi(rot, target, audio_panes,
                                  getattr(args, 'zoom', None), vertical)
        cmd = ['mpv', f'--speed={args.speed}', '--loop=inf',
               '--no-resume-playback',
               f'--lavfi-complex={lavfi}', inputs[0],
               f'--external-files={";".join(externals)}']

    # the playback state at load must be deterministic: start at 0 playing,
    # whatever config profiles, scripts or a transiently failing stream would
    # set. --keep-open=no is the load-bearing one: a user mpv.conf with
    # keep-open=yes parks the window paused on the last frame when a stream
    # hits EOF at open, which is exactly the reported 'opens at the end,
    # stopped'. --loop stays loop-PLAYLIST on purpose: with a single-entry
    # playlist (autoload disabled below) it *reloads* the entry at EOF, which
    # re-runs mpv's ytdl hook and mints fresh stream URLs. --loop-file would
    # instead seek the already-open streams back to 0 and keep reusing URLs
    # that a long playthrough may have outlived -- the small audio stream
    # finishes downloading and closes its connection well before the video,
    # so it is the one that comes back silent.
    cmd += ['--start=0', '--pause=no', '--keep-open=no',
            # when every stream fails to open (403s on expired/mismatched
            # googlevideo URLs), mpv would otherwise sit in its idle screen
            # looking like a stopped player parked at the end. Exiting closes
            # the window instead, which reads as 'it did not play'.
            '--idle=no',
            # this window is not a general-purpose player: keep user scripts
            # that rewrite the playlist out of it (grid does the same)
            '--script-opts=autoload-disabled=yes',
            # a private control channel. A shared input-ipc-server in the
            # user's mpv.conf would otherwise let any attached IPC client
            # drive whichever mpv happens to own the pipe -- including this one.
            f'--input-ipc-server={ipc}',
            # the same session marker grid puts on its tiles, so `stop --all`
            # can sweep a stack whose manifest was lost. No tile index: there
            # is only one window, and extras/coomplexer.lua matches
            # 'coomplexer grid N [id]' alone, so it stays disabled here -- a
            # stack has no neighbour to swap places with.
            f'--title=coomplexer stack [{session_id}]']

    if tile:
        # fill the -D monitor like a grid tile: borderless, with the window
        # up from startup so pinning works even while a URL resolves
        cmd += [f'--geometry={tile.geometry}', '--no-border',
                '--force-window=immediate']

    if getattr(args, 'verbose', False):
        # mpv runs detached with its output discarded, so a log file is the
        # only place the reason a window closed itself can be read
        log_dir = os.path.join(_user_dir(), 'logs')
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, 'stack.log')
        cmd.append(f'--log-file={log_path}')
        log.info(f'mpv log: {log_path}')

    displays = display if isinstance(display, list) else []
    where = grid.format_displays(displays)
    shape = 'column' if vertical else 'row'
    log.info(f'Stacking {len(inputs)} input(s) into a {shape}'
             + (f' on {where}' if where else ''))

    try:
        # detached, the way grid launches a wall: the window outlives this
        # command and the prompt comes straight back. stdout and stderr go
        # nowhere because mpv's status line would otherwise keep overwriting
        # the shell prompt in the terminal it was launched from.
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        sys.exit('mpv not found on PATH.')
    if tile:
        grid.pin_window(proc.pid, tile)

    # Recorded as a one-tile session, so `ctl` and `stop` reach this window the
    # same way they reach a wall. 'geom' is only meaningful with -D: without it
    # the OS placed the window and coomplexer does not know where it landed.
    session.prune()
    session.save(session_id,
                 [{'index': 0, 'pid': proc.pid, 'ipc': ipc, 'playlist': '',
                   'geom': tile.geometry if tile else ''}],
                 {'name': '', 'layout': f'stack {"column" if vertical else "row"}',
                  'files': len(inputs), 'monitors': where, 'displays': displays,
                  'taskbar_hidden': False, 'work_area': None})
    log.info(f'Session {session_id} (control it with: coomplexer ctl ...)')
