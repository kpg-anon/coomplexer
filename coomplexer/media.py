"""Media discovery and inspection: extension classification, folder/playlist
scanning, and dimension probing (Pillow -> PyAV -> ffprobe)."""
from __future__ import annotations

import os
import re
import subprocess

from .term import log
from .utils import is_url

IMAGE_FORMATS = ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.tiff')
VIDEO_FORMATS = ('.mp4', '.mkv', '.webm', '.mov', '.avi', '.m4v', '.ts')
EXIF_ORIENTATION_TAG = 274
PORTRAIT_MAX_RATIO = 0.9  # w/h at or below this counts as portrait
# Absolute on *some* platform: a drive path ('C:\...', 'C:/...'), a UNC share
# ('\\server\share'), or a rooted POSIX path ('/...'). os.path.isabs only
# answers for the platform it runs on, so a playlist written on one OS gets
# silently mangled on the other: a Windows entry read on Linux becomes
# '/tmp/list/C:bs\c.mp4', and since Python 3.13 ntpath.isabs('/a') is False,
# a POSIX entry read on Windows becomes 'C:\a'.
ABS_PATH_RE = re.compile(r'^(?:[A-Za-z]:[\\/]|[\\/])')

try:
    from PIL import Image, UnidentifiedImageError
    Image.MAX_IMAGE_PIXELS = None
    PILLOW_AVAILABLE = True
except ImportError:
    PILLOW_AVAILABLE = False

try:
    import av
    av.logging.set_level(av.logging.ERROR)
    PYAV_AVAILABLE = True
except ImportError:
    PYAV_AVAILABLE = False


def set_native_log_level(verbose: bool = False, quiet: bool = False) -> None:
    """Match ffmpeg's own C-level logging to the requested verbosity.

    PyAV writes straight to stderr from libav, underneath python's logging, so
    a corrupt file used to print 'moov atom not found' even under -q while the
    reason it was skipped was invisible without --verbose. Called by
    setup_logging's caller once the flags are known."""
    if not PYAV_AVAILABLE:
        return
    level = (av.logging.VERBOSE if verbose
             else av.logging.FATAL if quiet
             else av.logging.ERROR)
    av.logging.set_level(level)


def media_kind(path: str) -> str | None:
    """'image' / 'video' by extension, or None if not a media file."""
    ext = os.path.splitext(path.split('?')[0])[1].lower()
    if ext in IMAGE_FORMATS:
        return 'image'
    if ext in VIDEO_FORMATS:
        return 'video'
    return None


def type_ok(kind: str | None, type_filter: str) -> bool:
    if kind is None:
        return False
    return (type_filter == 'mixed'
            or (type_filter == 'images' and kind == 'image')
            or (type_filter == 'videos' and kind == 'video'))


def is_abs_path(line: str) -> bool:
    """os.path.isabs, but a playlist entry that is absolute on the platform it
    was written on stays absolute wherever it is read."""
    return os.path.isabs(line) or bool(ABS_PATH_RE.match(line))


def read_m3u(path: str) -> list[str]:
    base = os.path.dirname(os.path.abspath(path))
    entries = []
    # utf-8-sig: a BOM (Notepad, PowerShell Set-Content) would otherwise glue
    # itself onto the first entry and disqualify it as a URL.
    # errors='replace': a cp1252/euc-kr playlist should lose a character, not
    # take the whole command down with a UnicodeDecodeError.
    with open(path, encoding='utf-8-sig', errors='replace') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if is_url(line):
                entries.append(line)
            elif '://' not in line:
                if is_abs_path(line):
                    # already absolute: abspath would rewrite a foreign-platform
                    # path against this platform's cwd and separator
                    entries.append(line)
                else:
                    entries.append(os.path.abspath(os.path.join(base, line)))
    return entries


def scan_folder(folder: str, type_filter: str, recursive: bool) -> list[str]:
    if recursive:
        walker = os.walk(folder)  # swallows unreadable dirs by design
    else:
        try:
            walker = [(folder, [], os.listdir(folder))]
        except OSError as exc:
            log.warning(f'Cannot read folder: {folder} ({exc})')
            return []
    found = []
    for root, _, names in walker:
        for name in names:
            if type_ok(media_kind(name), type_filter):
                found.append(os.path.abspath(os.path.join(root, name)))
    return found


def gather_inputs(paths: list[str], type_filter: str, recursive: bool) -> list[str]:
    """Resolve a mix of folders, files, playlists and URLs into a file list."""
    seen: dict[str, None] = {}  # ordered de-dupe
    for path in paths:
        if is_url(path):
            seen[path] = None
        elif os.path.isdir(path):
            for f in sorted(scan_folder(path, type_filter, recursive), key=str.casefold):
                seen[f] = None
        elif os.path.isfile(path):
            if path.lower().endswith(('.m3u', '.m3u8')):
                for f in read_m3u(path):
                    if is_url(f) or type_ok(media_kind(f), type_filter):
                        seen[f] = None
            elif type_ok(media_kind(path), type_filter):
                seen[os.path.abspath(path)] = None
            else:
                log.warning(f'Skipping unrecognized file: {path}')
        else:
            log.warning(f'Input not found: {path}')
    return list(seen)


MB = 1024 * 1024   # what Explorer and every file manager call a megabyte


def filter_min_size(files: list[str], min_mb: float) -> list[str]:
    """Keep files of at least `min_mb` megabytes.

    A stat, not a probe: this is the cheap stand-in for "long or high quality",
    so it runs before the orientation filter rather than after it.

    URLs pass through unmeasured, as they do for the orientation filter --
    asking a remote server for a length costs a request each and answers for
    the page, not the stream yt-dlp will pick. A local file that cannot be
    stat'd is dropped: it would fail to open in mpv anyway.
    """
    if not min_mb:
        return files
    floor = min_mb * MB
    kept, urls, unreadable = [], 0, 0
    for path in files:
        if is_url(path):
            kept.append(path)
            urls += 1
            continue
        try:
            if os.path.getsize(path) >= floor:
                kept.append(path)
        except OSError as exc:
            unreadable += 1
            log.debug(f'Could not measure {path}: {exc}')
    if urls:
        log.info(f'{urls} URL(s) kept unmeasured: only local files have a size')
    if unreadable:
        log.warning(f'{unreadable} file(s) could not be measured and were dropped')
    return kept


def probe_dimensions(path: str) -> tuple[int, int]:
    """(width, height) corrected for rotation/EXIF, or (0, 0) on failure."""
    kind = media_kind(path)
    if kind == 'image' and PILLOW_AVAILABLE and not is_url(path):
        try:
            with Image.open(path) as img:
                w, h = img.size
                if img.getexif().get(EXIF_ORIENTATION_TAG) in (6, 8):
                    w, h = h, w
                return w, h
        except (UnidentifiedImageError, OSError) as exc:
            log.debug(f'Pillow could not read {path}: {exc}', exc_info=True)
            # fall through to ffprobe/PyAV

    if PYAV_AVAILABLE:
        try:
            with av.open(path) as container:
                stream = container.streams.video[0]
                w, h = stream.width, stream.height
                if abs(int(stream.metadata.get('rotate', '0'))) in (90, 270):
                    w, h = h, w
                return w, h
        except Exception as exc:
            log.debug(f'PyAV could not read {path}: {exc}', exc_info=True)

    cmd = ['ffprobe', '-v', 'error', '-select_streams', 'v:0',
           '-show_entries', 'stream=width,height:stream_tags=rotate:side_data=rotation',
           '-of', 'csv=p=0', path]
    try:
        out = subprocess.run(cmd, capture_output=True, encoding='utf-8',
                             errors='replace', timeout=30,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
        nums = [int(float(x)) for x in re.findall(r'-?\d+(?:\.\d+)?', out)]
        if len(nums) >= 2:
            w, h = nums[0], nums[1]
            if any(abs(n) in (90, 270) for n in nums[2:]):
                w, h = h, w
            return w, h
        log.debug(f'ffprobe returned no dimensions for {path}: {out!r}')
    except Exception as exc:
        log.debug(f'ffprobe could not read {path}: {exc}', exc_info=True)
    return 0, 0


def has_audio(path: str) -> bool:
    """True if the file carries at least one audio stream. Unknown counts as
    False: wiring a filtergraph to an audio pad that isn't there makes mpv
    refuse the whole file, while dropping a pane's audio only loses sound."""
    if PYAV_AVAILABLE:
        try:
            with av.open(path) as container:
                return bool(container.streams.audio)
        except Exception as exc:
            log.debug(f'PyAV could not check audio for {path}: {exc}', exc_info=True)

    cmd = ['ffprobe', '-v', 'error', '-select_streams', 'a',
           '-show_entries', 'stream=index', '-of', 'csv=p=0', path]
    try:
        out = subprocess.run(cmd, capture_output=True, encoding='utf-8',
                             errors='replace', timeout=30,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
        return bool(out.strip())
    except Exception as exc:
        log.debug(f'ffprobe could not check audio for {path}: {exc}', exc_info=True)
        return False
