"""Small shared helpers with no coomplexer-specific dependencies."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from datetime import datetime


# Defaults for playing remote URLs through mpv's ytdl hook: best streams,
# sorted so the smaller dimension caps at 2160 -- landscape (3840x2160) and
# portrait (2160x3840) both top out at 4K, no 8K unless asked. A height
# filter can't do this: it locks portrait video to 1080x1920.
DEFAULT_YTDL_FORMAT = 'bestvideo+bestaudio/best'
DEFAULT_FORMAT_SORT = 'res:2160'


def is_url(s: str) -> bool:
    return s.startswith('http://') or s.startswith('https://')


def launch_detached(cmd):
    """Start a process detached from this terminal so the script can exit;
    returns the Popen handle (the process outlives it)."""
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL)
    if sys.platform == 'win32':
        kwargs['creationflags'] = (subprocess.DETACHED_PROCESS
                                   | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs['start_new_session'] = True
    return subprocess.Popen(cmd, **kwargs)


def cookies_option(value: str) -> tuple[str, str]:
    """Interpret a --cookies value for yt-dlp: an existing file or anything
    path-like is a Netscape cookies.txt -> ('cookies', abspath); everything
    else is a browser name like 'firefox' -> ('cookies-from-browser', value).
    Browser values pass through untouched, so yt-dlp's BROWSER[+KEYRING]
    [:PROFILE] syntax still works."""
    looks_like_path = (os.path.isfile(value) or value.lower().endswith('.txt')
                       or '/' in value or os.sep in value)
    if looks_like_path:
        return 'cookies', os.path.abspath(os.path.expanduser(value))
    return 'cookies-from-browser', value


def _firefox_cookie_db() -> str | None:
    """Path to the most recently used Firefox cookies.sqlite, or None."""
    import glob
    if sys.platform == "win32":
        base = os.path.join(os.environ.get("APPDATA", ""), "Mozilla", "Firefox", "Profiles")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support/Firefox/Profiles")
    else:
        base = os.path.expanduser("~/.mozilla/firefox")
    dbs = glob.glob(os.path.join(base, "*", "cookies.sqlite"))
    return max(dbs, key=os.path.getmtime) if dbs else None


def _cookies_from_firefox(domain: str) -> dict[str, str]:
    """Read cookies for `domain` from Firefox's unencrypted cookie store
    (stdlib sqlite3, no third-party dependency). Includes httpOnly cookies
    -- the whole point, since reddit's anti-bot token_v2 is httpOnly."""
    import shutil
    import sqlite3
    import tempfile
    db = _firefox_cookie_db()
    if not db:
        sys.exit("--cookies firefox: no Firefox cookies.sqlite found. Sign in / "
                 "browse the site in Firefox first, or pass a cookies.txt path.")
    tmp_dir = tempfile.mkdtemp(prefix="ffcookies_")
    try:
        # Firefox keeps the live DB locked; copy it (plus any WAL) and read the copy.
        local = os.path.join(tmp_dir, "cookies.sqlite")
        shutil.copy2(db, local)
        for suffix in ("-wal", "-shm"):
            if os.path.exists(db + suffix):
                shutil.copy2(db + suffix, local + suffix)
        con = sqlite3.connect(local)
        try:
            rows = con.execute(
                "SELECT name, value FROM moz_cookies WHERE host LIKE ?",
                (f"%{domain}%",)).fetchall()
        finally:
            con.close()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return {name: value for name, value in rows}


def _cookies_from_txt(path: str, domain: str) -> dict[str, str]:
    """Read cookies for `domain` from a Netscape cookies.txt file."""
    from http.cookiejar import MozillaCookieJar
    jar = MozillaCookieJar()
    try:
        jar.load(path, ignore_discard=True, ignore_expires=True)
    except OSError as exc:
        sys.exit(f"--cookies {path}: could not read cookies.txt ({exc})")
    return {c.name: c.value for c in jar if domain in (c.domain or "")}


def load_cookies(value: str, domain: str = "reddit.com") -> dict[str, str]:
    """Load a cookie jar for `domain` to send with our own HTTP requests
    (unlike cookies_option, which just formats a value for yt-dlp to consume).
    Accepts a cookies.txt path or the browser name 'firefox'. Only Firefox is
    read directly: its store is plain sqlite, whereas Chrome/Edge cookies are
    DPAPI-encrypted and frequently unreadable -- export a cookies.txt for those."""
    key, target = cookies_option(value)
    if key == "cookies":                       # a cookies.txt path
        cookies = _cookies_from_txt(target, domain)
    elif target.lower() in ("firefox", "librewolf"):
        cookies = _cookies_from_firefox(domain)
    else:
        sys.exit(f"--cookies {value!r}: for scraping, only 'firefox' or a "
                 f"cookies.txt path can be read directly (Chrome's cookie store "
                 f"is encrypted). Export a cookies.txt and pass its path.")
    if not cookies:
        sys.exit(f"--cookies {value!r}: no {domain} cookies found. Visit the "
                 f"site in that browser (pass the challenge) and try again.")
    return cookies


def slugify(text):
    """Make a string safe to use as a filename component."""
    return re.sub(r"[^\w-]+", "_", text).strip("_") or "search"


def playlist_name(kind: str, tags: list[str], count: int) -> str:
    """Self-describing playlist filename:
    {yymmdd}_{kind}_{tag}..._n{count}_{epoch}.m3u -- the tags carry the
    options that shaped the selection (source, media type, orientation,
    search term), n is the entry count, epoch keeps the name unique."""
    parts = [f"{datetime.now():%y%m%d}", kind]
    parts += [slugify(t) for t in tags if t]
    parts += [f"n{count}", str(int(time.time()))]
    return "_".join(parts) + ".m3u"


class StreamingPlaylist:
    """Append playlist entries as they become available and flush to disk."""
    def __init__(self, path: str):
        self.path = path
        self._fh = open(path, "w", encoding="utf-8", newline="\n")
        self._seen: set[str] = set()
        self.count = 0

    def append(self, item: str) -> bool:
        if not item or item in self._seen:
            return False
        self._seen.add(item)
        self._fh.write(item + "\n")
        self._fh.flush()
        try:
            os.fsync(self._fh.fileno())
        except OSError:
            pass
        self.count += 1
        return True

    def append_all(self, items: list[str]) -> None:
        for item in items:
            self.append(item)

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.close()

    def discard(self) -> bool:
        """Close and delete the playlist file. The file is created up front so
        entries can stream into it, so a run that collects nothing (or is
        interrupted) would otherwise leave a 0-byte playlist behind whose
        auto-generated name still advertises the requested entry count."""
        self.close()
        try:
            os.remove(self.path)
            return True
        except OSError:
            return False

    def rename_count(self, count: int) -> str:
        base = os.path.basename(self.path)
        renamed = re.sub(r"_n\d+_", f"_n{count}_", base, count=1)
        final_path = os.path.join(os.path.dirname(self.path), renamed)
        if final_path != self.path:
            os.replace(self.path, final_path)
            self.path = final_path
        return self.path
