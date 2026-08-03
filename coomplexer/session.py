"""Grid sessions: the record of one launched wall, and the IPC channel to it.

A wall is several independent mpv processes, so anything that acts on "the
wall" (closing it, pausing it, changing its speed) needs to know which
processes belong together. Each launch writes a manifest naming its tiles,
their pids and their mpv IPC endpoints; `stop` and `grid ctl` read it back.

Without this, stop could only sweep for every mpv on the machine carrying the
coomplexer marker -- so a second wall was collateral damage -- and a running
wall could not be controlled at all.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import time

from .paths import _user_dir
from .term import log

SESSION_DIR = os.path.join(_user_dir(), 'sessions')
# A manifest older than this whose processes are gone is swept on the next
# launch; walls do not outlive a reboot, so a week is generous.
SESSION_TTL_SECONDS = 7 * 86400
IPC_TIMEOUT = 2.0


def new_session_id() -> str:
    """Short, sortable, unique enough for one machine's concurrent walls."""
    return f'{int(time.time()):x}{os.getpid():x}'


def ipc_path(session_id: str, index: int) -> str:
    """mpv's --input-ipc-server endpoint for one tile: a named pipe on
    Windows, a unix socket elsewhere."""
    name = f'coomplexer-{session_id}-{index}'
    if sys.platform == 'win32':
        return rf'\\.\pipe\{name}'
    return os.path.join('/tmp', f'{name}.sock')


def manifest_path(session_id: str) -> str:
    return os.path.join(SESSION_DIR, f'{session_id}.json')


def save(session_id: str, tiles: list[dict], meta: dict | None = None) -> str:
    """Record a launched wall. `tiles` is one dict per mpv process:
    {'index', 'pid', 'ipc', 'playlist'}."""
    os.makedirs(SESSION_DIR, exist_ok=True)
    payload = {'id': session_id, 'created': time.time(),
               'tiles': tiles, **(meta or {})}
    path = manifest_path(session_id)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(payload, f, indent=2)
    return path


def load(session_id: str) -> dict | None:
    try:
        with open(manifest_path(session_id), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        log.debug(f'Could not read session {session_id}: {exc}', exc_info=True)
        return None


def remove(session_id: str) -> None:
    try:
        os.remove(manifest_path(session_id))
    except OSError as exc:
        log.debug(f'Could not remove session {session_id}: {exc}')


def all_sessions() -> list[dict]:
    """Every recorded session, newest first."""
    try:
        names = os.listdir(SESSION_DIR)
    except OSError:
        return []
    out = []
    for name in names:
        if not name.endswith('.json'):
            continue
        data = load(name[:-len('.json')])
        if data:
            out.append(data)
    return sorted(out, key=lambda s: s.get('created', 0), reverse=True)


def pid_alive(pid: int) -> bool:
    """Best-effort liveness check, used to tell a finished wall from a live
    one. Never raises: a wrong answer only costs a stale manifest."""
    if not pid:
        return False
    try:
        if sys.platform == 'win32':
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            handle = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                ok = ctypes.windll.kernel32.GetExitCodeProcess(
                    handle, ctypes.byref(code))
                return bool(ok) and code.value == STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        os.kill(pid, 0)          # signal 0: existence check only
        return True
    except (OSError, AttributeError, ValueError) as exc:
        log.debug(f'Liveness check failed for pid {pid}: {exc}')
        return False


def live_sessions() -> list[dict]:
    """Sessions with at least one tile still running, newest first."""
    return [s for s in all_sessions()
            if any(pid_alive(t.get('pid')) for t in s.get('tiles', []))]


def latest_live() -> dict | None:
    sessions = live_sessions()
    return sessions[0] if sessions else None


UNNAMED = ''


def group_of(data: dict) -> str:
    """The group a wall belongs to: its --name, or '' when it was not named."""
    return (data.get('name') or UNNAMED).strip()


def groups(sessions: list[dict] | None = None) -> dict[str, list[dict]]:
    """Live walls bucketed by name, newest group first, unnamed walls last.

    Several walls launched with the same --name are one group, which is what
    makes 'control/close them all at once' a single command instead of one per
    session id.
    """
    sessions = live_sessions() if sessions is None else sessions
    buckets: dict[str, list[dict]] = {}
    for data in sessions:                    # already newest-first
        buckets.setdefault(group_of(data), []).append(data)
    named = {k: v for k, v in buckets.items() if k != UNNAMED}
    if UNNAMED in buckets:
        named[UNNAMED] = buckets[UNNAMED]    # unnamed sinks to the bottom
    return named


def resolve(selector: str, sessions: list[dict] | None = None) -> list[dict]:
    """Walls matching a selector, most specific match first.

    A selector is a group name, a full session id, or an unambiguous id
    prefix. A name can match several walls -- that is the point -- while an id
    matches at most one.
    """
    sessions = live_sessions() if sessions is None else sessions
    selector = selector.strip()
    if not selector:
        return []
    exact_id = [s for s in sessions if s.get('id') == selector]
    if exact_id:
        return exact_id
    by_name = [s for s in sessions if group_of(s).casefold() == selector.casefold()]
    if by_name:
        return by_name
    return [s for s in sessions if str(s.get('id', '')).startswith(selector)]


def prune(ttl: float = SESSION_TTL_SECONDS) -> int:
    """Drop manifests whose tiles are all gone (and which are past the TTL, so
    a wall being launched right now is never swept). Returns the count."""
    cutoff = time.time() - ttl
    dropped = 0
    for data in all_sessions():
        tiles = data.get('tiles', [])
        if any(pid_alive(t.get('pid')) for t in tiles):
            continue
        if data.get('created', 0) > cutoff:
            continue
        remove(data['id'])
        dropped += 1
    return dropped


# ------------------------------------------------------------------- IPC


def _connect(path: str):
    """Open one tile's IPC endpoint. Returns a file-like object with read/write
    or None when the tile is gone (a dead wall is the common case, not an
    error)."""
    try:
        if sys.platform == 'win32':
            # mpv's named pipe behaves like a file; buffering=0 keeps the
            # request/response exchange unbuffered in both directions
            return open(path, 'r+b', buffering=0)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(IPC_TIMEOUT)
        sock.connect(path)
        return sock.makefile('rwb', buffering=0)
    except OSError as exc:
        log.debug(f'Could not connect to {path}: {exc}')
        return None


def send(path: str, command: list) -> dict | None:
    """Send one mpv IPC command and return its reply, or None if unreachable.

    mpv speaks newline-delimited JSON: {"command": [...]} in, {"data":...,
    "error":"success"} out. Replies to a command can be preceded by
    asynchronous event lines, so read until one carries an 'error' key.
    """
    conn = _connect(path)
    if conn is None:
        return None
    try:
        conn.write((json.dumps({'command': command}) + '\n').encode('utf-8'))
        for _ in range(20):      # bounded: skip event lines, not forever
            line = conn.readline()
            if not line:
                return None
            try:
                reply = json.loads(line.decode('utf-8', 'replace'))
            except ValueError:
                continue
            if 'error' in reply:
                return reply
        return None
    except OSError as exc:
        log.debug(f'IPC command {command} to {path} failed: {exc}')
        return None
    finally:
        try:
            conn.close()
        except OSError:
            pass


def broadcast(session: dict, command: list) -> tuple[int, int]:
    """Send one command to every tile of a session.
    Returns (reached, total)."""
    tiles = session.get('tiles', [])
    reached = 0
    for tile in tiles:
        endpoint = tile.get('ipc')
        if not endpoint:
            continue
        reply = send(endpoint, command)
        if reply is not None and reply.get('error') == 'success':
            reached += 1
        elif reply is not None:
            log.debug(f"tile {tile.get('index')} refused {command}: "
                      f"{reply.get('error')}")
    return reached, len(tiles)
